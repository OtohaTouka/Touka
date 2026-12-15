"""小幫手自己的驗證（ADR-0353 PR 3c-1）：登記、核對、證明、打錯限制、移除、重設、讀不懂。"""

from __future__ import annotations

import base64
import json
from typing import TYPE_CHECKING

import pytest
from touka_local import helper_stepup as stepup_module
from touka_local.errors import Refused
from touka_local.fsops import durable_write_text
from touka_local.helper_stepup import (
    LOCK_SECONDS,
    MAX_WRONG_CODES,
    PROOF_SECONDS,
    STEP_UP_BROKEN,
    STEP_UP_FILE,
    STEP_UP_NEWER,
    STEP_UP_OK,
    STEP_UP_UNAVAILABLE,
    HelperStepUp,
    LeaseProof,
)
from touka_local.lease import EnrollmentUnknown
from touka_local.protocol import NONCE
from touka_local.totp import TOTP_PERIOD_SECONDS, code_at, time_step

if TYPE_CHECKING:
    from pathlib import Path

T0 = 1_800_000_000


class Clock:
    def __init__(self) -> None:
        self.wall = float(T0)
        self.mono = 500.0

    def tick(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds


class FakeProtector:
    """把位元組倒過來加個標記；解不開時丟 OSError，像 DPAPI。"""

    def __init__(self) -> None:
        self.size_override: int | None = None

    def protect(self, data: bytes) -> bytes:
        return b"P" + data[::-1]

    def unprotect(self, data: bytes) -> bytes:
        if not data.startswith(b"P"):
            raise OSError(13, "bad blob")
        plain = data[1:][::-1]
        return plain[: self.size_override] if self.size_override else plain


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def protector() -> FakeProtector:
    return FakeProtector()


def _stepup(tmp_path: Path, clock: Clock, protector: FakeProtector) -> HelperStepUp:
    helper = HelperStepUp(
        tmp_path / STEP_UP_FILE, protector, wall=lambda: clock.wall, mono=lambda: clock.mono
    )
    helper.load()
    return helper


def _code(secret: bytes, clock: Clock, steps: int = 0) -> str:
    return code_at(secret, time_step(clock.wall) + steps)


def _registered(tmp_path: Path, clock: Clock, protector: FakeProtector):
    helper = _stepup(tmp_path, clock, protector)
    pending = helper.begin_totp()
    helper.register_totp(pending, _code(pending.secret, clock))
    clock.tick(TOTP_PERIOD_SECONDS)
    return helper, pending.secret


def _stored(tmp_path: Path) -> dict[str, object]:
    return json.loads((tmp_path / STEP_UP_FILE).read_text(encoding="utf-8"))


# --- 沒登記 ---


def test_nothing_registered_means_no_lease(tmp_path, clock, protector) -> None:
    helper = _stepup(tmp_path, clock, protector)
    status = helper.status()
    assert (status.state, status.registered) == (STEP_UP_OK, False)
    assert helper.enrollment() is None
    with pytest.raises(Refused) as caught:
        helper.verify_for_lease("123456")
    assert caught.value.code == "stepup_missing"


# --- 登記 ---


def test_registering_stores_only_the_protected_secret(tmp_path, clock, protector) -> None:
    helper, secret = _registered(tmp_path, clock, protector)
    stored = _stored(tmp_path)
    assert stored["v"] == 1
    assert NONCE.fullmatch(str(stored["enrollment"]))
    assert helper.enrollment() == stored["enrollment"]
    totp = stored["totp"]
    assert isinstance(totp, dict)
    assert base64.b64decode(totp["secret"]) == protector.protect(secret)
    text = (tmp_path / STEP_UP_FILE).read_text(encoding="utf-8")
    assert base64.b32encode(secret).decode("ascii").rstrip("=") not in text
    assert base64.b64encode(secret).decode("ascii") not in text
    assert (tmp_path / STEP_UP_FILE).read_bytes().isascii()
    assert helper.status().registered is True


def test_the_registration_code_cannot_open_a_lease(tmp_path, clock, protector) -> None:
    helper = _stepup(tmp_path, clock, protector)
    pending = helper.begin_totp()
    code = _code(pending.secret, clock)
    helper.register_totp(pending, code)
    with pytest.raises(Refused) as caught:
        helper.verify_for_lease(code)
    assert caught.value.code == "stepup_wrong"


def test_a_wrong_registration_code_registers_nothing(tmp_path, clock, protector) -> None:
    helper = _stepup(tmp_path, clock, protector)
    pending = helper.begin_totp()
    right = _code(pending.secret, clock)
    with pytest.raises(Refused) as caught:
        helper.register_totp(pending, f"{(int(right) + 1) % 1_000_000:06d}")
    assert caught.value.code == "stepup_wrong"
    assert helper.status().registered is False
    assert not (tmp_path / STEP_UP_FILE).exists()


def test_registering_again_needs_a_reset_first(tmp_path, clock, protector) -> None:
    helper, _ = _registered(tmp_path, clock, protector)
    with pytest.raises(Refused) as caught:
        helper.begin_totp()
    assert caught.value.code == "stepup_registered"


def test_only_the_latest_pending_registration_counts(tmp_path, clock, protector) -> None:
    helper = _stepup(tmp_path, clock, protector)
    first = helper.begin_totp()
    helper.begin_totp()
    with pytest.raises(Refused) as caught:
        helper.register_totp(first, _code(first.secret, clock))
    assert caught.value.code == "stepup_pending"


def test_cancelling_forgets_the_pending_secret(tmp_path, clock, protector) -> None:
    helper = _stepup(tmp_path, clock, protector)
    pending = helper.begin_totp()
    helper.cancel_totp()
    with pytest.raises(Refused):
        helper.register_totp(pending, _code(pending.secret, clock))


def test_the_pending_secret_is_not_in_its_repr(tmp_path, clock, protector) -> None:
    pending = _stepup(tmp_path, clock, protector).begin_totp()
    assert pending.shown.replace(" ", "") not in repr(pending)
    assert repr(pending.secret) not in repr(pending)


# --- 核對與證明 ---


def test_a_right_code_gives_a_proof_once(tmp_path, clock, protector) -> None:
    helper, secret = _registered(tmp_path, clock, protector)
    proof = helper.verify_for_lease(_code(secret, clock))
    assert helper.consume_proof(proof) == helper.enrollment()
    assert helper.consume_proof(proof) is None


def test_the_used_step_is_saved_before_the_proof(tmp_path, clock, protector) -> None:
    helper, secret = _registered(tmp_path, clock, protector)
    helper.verify_for_lease(_code(secret, clock))
    totp = _stored(tmp_path)["totp"]
    assert isinstance(totp, dict)
    assert totp["last_step"] == time_step(clock.wall)


def test_a_replayed_code_is_wrong(tmp_path, clock, protector) -> None:
    helper, secret = _registered(tmp_path, clock, protector)
    code = _code(secret, clock)
    helper.verify_for_lease(code)
    with pytest.raises(Refused) as caught:
        helper.verify_for_lease(code)
    assert caught.value.code == "stepup_wrong"


def test_a_replay_survives_a_restart(tmp_path, clock, protector) -> None:
    helper, secret = _registered(tmp_path, clock, protector)
    code = _code(secret, clock)
    helper.verify_for_lease(code)
    again = _stepup(tmp_path, clock, protector)
    with pytest.raises(Refused):
        again.verify_for_lease(code)


def test_a_proof_made_elsewhere_is_refused(tmp_path, clock, protector) -> None:
    helper, secret = _registered(tmp_path, clock, protector)
    real = helper.verify_for_lease(_code(secret, clock))
    forged = LeaseProof(real.nonce, real.expires, real.enrollment)
    assert helper.consume_proof(forged) is None
    assert helper.consume_proof(object()) is None


def test_a_proof_expires(tmp_path, clock, protector) -> None:
    helper, secret = _registered(tmp_path, clock, protector)
    proof = helper.verify_for_lease(_code(secret, clock))
    clock.mono += PROOF_SECONDS
    assert helper.consume_proof(proof) is None


def test_a_proof_from_before_a_reset_is_refused(tmp_path, clock, protector) -> None:
    helper, secret = _registered(tmp_path, clock, protector)
    proof = helper.verify_for_lease(_code(secret, clock))
    helper.reset_helper_stepup()
    assert helper.consume_proof(proof) is None


def test_a_proof_for_an_enrollment_replaced_on_disk_is_refused(tmp_path, clock, protector) -> None:
    """登記在檔案裡被換掉、重新載入後，之前的證明不能用（核銷自己也比登記編號，不只靠清空）。"""
    helper, secret = _registered(tmp_path, clock, protector)
    proof = helper.verify_for_lease(_code(secret, clock))
    other = _stepup(tmp_path, clock, protector)
    other.reset_helper_stepup()
    helper.load()
    assert helper.consume_proof(proof) is None


def test_a_failed_save_gives_no_proof(tmp_path, clock, protector, monkeypatch) -> None:
    helper, secret = _registered(tmp_path, clock, protector)

    def broken(path, text):
        raise OSError("disk")

    monkeypatch.setattr(stepup_module, "durable_write_text", broken)
    with pytest.raises(Refused) as caught:
        helper.verify_for_lease(_code(secret, clock))
    assert caught.value.code == "stepup_write"


# --- 打錯的限制 ---


def _wrong(secret: bytes, clock: Clock) -> str:
    return f"{(int(_code(secret, clock)) + 1) % 1_000_000:06d}"


def test_five_wrong_codes_lock_it_for_five_minutes(tmp_path, clock, protector) -> None:
    helper, secret = _registered(tmp_path, clock, protector)
    for _ in range(MAX_WRONG_CODES):
        with pytest.raises(Refused):
            helper.verify_for_lease(_wrong(secret, clock))
    with pytest.raises(Refused) as caught:
        helper.verify_for_lease(_code(secret, clock))
    assert caught.value.code == "stepup_locked"
    assert helper.status().locked_seconds == LOCK_SECONDS
    clock.mono += LOCK_SECONDS
    clock.wall += TOTP_PERIOD_SECONDS
    assert helper.verify_for_lease(_code(secret, clock))


def test_the_lock_uses_the_monotonic_clock(tmp_path, clock, protector) -> None:
    helper, secret = _registered(tmp_path, clock, protector)
    for _ in range(MAX_WRONG_CODES):
        with pytest.raises(Refused):
            helper.verify_for_lease(_wrong(secret, clock))
    clock.wall += LOCK_SECONDS
    with pytest.raises(Refused) as caught:
        helper.verify_for_lease(_code(secret, clock))
    assert caught.value.code == "stepup_locked"


def test_removing_shares_the_wrong_code_count(tmp_path, clock, protector) -> None:
    helper, secret = _registered(tmp_path, clock, protector)
    for _ in range(MAX_WRONG_CODES - 1):
        with pytest.raises(Refused):
            helper.verify_for_lease(_wrong(secret, clock))
    with pytest.raises(Refused):
        helper.remove_totp(_wrong(secret, clock))
    with pytest.raises(Refused) as caught:
        helper.remove_totp(_code(secret, clock))
    assert caught.value.code == "stepup_locked"


def test_a_right_code_clears_the_count(tmp_path, clock, protector) -> None:
    helper, secret = _registered(tmp_path, clock, protector)
    for _ in range(MAX_WRONG_CODES - 1):
        with pytest.raises(Refused):
            helper.verify_for_lease(_wrong(secret, clock))
    helper.verify_for_lease(_code(secret, clock))
    clock.tick(TOTP_PERIOD_SECONDS)
    with pytest.raises(Refused) as caught:
        helper.verify_for_lease(_wrong(secret, clock))
    assert caught.value.code == "stepup_wrong"


# --- 移除與重設 ---


def test_removing_needs_a_code_and_changes_the_enrollment(tmp_path, clock, protector) -> None:
    helper, secret = _registered(tmp_path, clock, protector)
    before = helper.enrollment()
    helper.remove_totp(_code(secret, clock))
    assert helper.status().registered is False
    assert helper.enrollment() not in (None, before)
    assert _stored(tmp_path)["totp"] is None


def test_resetting_needs_no_code_and_leaves_a_trace(tmp_path, clock, protector) -> None:
    helper, _ = _registered(tmp_path, clock, protector)
    before = helper.enrollment()
    helper.reset_helper_stepup()
    status = helper.status()
    assert status.registered is False
    assert status.reset_at == int(clock.wall)
    assert helper.enrollment() not in (None, before)
    assert _stored(tmp_path)["reset_at"] == int(clock.wall)
    assert _stepup(tmp_path, clock, protector).status().reset_at == int(clock.wall)


def test_resetting_clears_a_broken_file(tmp_path, clock, protector) -> None:
    (tmp_path / STEP_UP_FILE).write_text("{", encoding="utf-8")
    helper = _stepup(tmp_path, clock, protector)
    assert helper.status().state == STEP_UP_BROKEN
    helper.reset_helper_stepup()
    assert helper.status().state == STEP_UP_OK
    assert helper.begin_totp()


# --- 讀不懂與讀不到 ---


def _write(tmp_path: Path, data: object) -> None:
    durable_write_text(tmp_path / STEP_UP_FILE, json.dumps(data))


def _good(protector: FakeProtector) -> dict[str, object]:
    secret = base64.b64encode(protector.protect(bytes(20))).decode("ascii")
    return {
        "v": 1,
        "enrollment": "e" * 22,
        "totp": {"secret": secret, "last_step": 1},
        "reset_at": None,
    }


def test_a_good_file_is_read(tmp_path, clock, protector) -> None:
    _write(tmp_path, _good(protector))
    helper = _stepup(tmp_path, clock, protector)
    assert helper.status().registered is True
    assert helper.enrollment() == "e" * 22


def test_a_newer_file_asks_for_an_update(tmp_path, clock, protector) -> None:
    data = _good(protector)
    data["v"] = 2
    data["passkeys"] = []
    _write(tmp_path, data)
    helper = _stepup(tmp_path, clock, protector)
    assert helper.status().state == STEP_UP_NEWER
    assert helper.enrollment() is None
    with pytest.raises(Refused) as caught:
        helper.verify_for_lease("123456")
    assert caught.value.code == "stepup_newer"
    with pytest.raises(Refused):
        helper.begin_totp()


def test_a_newer_file_is_not_reset(tmp_path, clock, protector) -> None:
    """新版小幫手寫的檔不碰，重設也不行：請人更新（Gemini 審查）。"""
    data = _good(protector)
    data["v"] = 2
    data["passkeys"] = []
    _write(tmp_path, data)
    before = (tmp_path / STEP_UP_FILE).read_bytes()
    helper = _stepup(tmp_path, clock, protector)
    with pytest.raises(Refused) as caught:
        helper.reset_helper_stepup()
    assert caught.value.code == "stepup_newer"
    assert (tmp_path / STEP_UP_FILE).read_bytes() == before
    assert helper.status().state == STEP_UP_NEWER


@pytest.mark.parametrize(
    "change",
    [
        {"v": True},
        {"v": 0},
        {"enrollment": "short"},
        {"reset_at": "yesterday"},
        {"extra": 1},
        {"totp": {"secret": "!!", "last_step": 1}},
        {"totp": {"secret": "UA==", "last_step": True}},
        {"totp": {"secret": "UA==", "last_step": -1}},
        {"totp": {"secret": "AAAA", "last_step": 1}},
        {"totp": []},
    ],
)
def test_odd_files_are_broken(tmp_path, clock, protector, change) -> None:
    data = _good(protector)
    data.update(change)
    _write(tmp_path, data)
    helper = _stepup(tmp_path, clock, protector)
    assert helper.status().state == STEP_UP_BROKEN
    assert helper.enrollment() is None
    with pytest.raises(Refused) as caught:
        helper.begin_totp()
    assert caught.value.code == "stepup_broken"


def test_a_secret_of_the_wrong_size_is_broken(tmp_path, clock, protector) -> None:
    _write(tmp_path, _good(protector))
    protector.size_override = 19
    assert _stepup(tmp_path, clock, protector).status().state == STEP_UP_BROKEN


def test_undecodable_text_is_broken(tmp_path, clock, protector) -> None:
    (tmp_path / STEP_UP_FILE).write_bytes(b"\xff\xfe{")
    assert _stepup(tmp_path, clock, protector).status().state == STEP_UP_BROKEN


def test_a_file_that_cannot_be_read_only_pauses(tmp_path, clock, protector, monkeypatch) -> None:
    _write(tmp_path, _good(protector))

    def locked(path):
        raise PermissionError(13, "locked")

    monkeypatch.setattr(stepup_module, "read_durable_text", locked)
    helper = _stepup(tmp_path, clock, protector)
    assert helper.status().state == STEP_UP_UNAVAILABLE
    with pytest.raises(EnrollmentUnknown):
        helper.enrollment()
    monkeypatch.undo()
    helper.retry_load()
    assert helper.enrollment() == "e" * 22


def test_a_step_far_ahead_suggests_the_clock_was_moved(tmp_path, clock, protector) -> None:
    data = _good(protector)
    data["totp"] = {"secret": data["totp"]["secret"], "last_step": time_step(clock.wall) + 100}
    _write(tmp_path, data)
    assert _stepup(tmp_path, clock, protector).status().clock_suspect is True
