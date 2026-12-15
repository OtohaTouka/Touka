"""每天的租約（ADR-0353 PR 3c-1）：開始要證明、變成無效就是終點、結束一定落盤。"""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from touka_local import lease as lease_module
from touka_local.errors import Refused
from touka_local.fsops import durable_write_text, remove_official, temporary_path
from touka_local.helper_stepup import (
    STEP_UP_BROKEN,
    STEP_UP_NEWER,
    STEP_UP_OK,
    StepUpStatus,
)
from touka_local.lease import (
    CLOCK_TOLERANCE_SECONDS,
    EVENT_ENDING_SOON,
    LEASE_FILE,
    REASON_CLOCK,
    REASON_EXPIRED,
    REASON_PAIRING,
    REASON_STEP_UP,
    REASON_STOPPED,
    REASON_TOUKA,
    REASON_TOUKA_STEP_UP,
    SEEN_EVERY_SECONDS,
    EnrollmentUnknown,
    LeaseBook,
    LeaseStatus,
)
from touka_local.protocol import MAX_LEASE_SECONDS, NONCE
from touka_local.view import (
    LEASE_REVOKE_PENDING_NOTICE,
    TRAY_NOTICE_LIMIT,
    lease_event_text,
    lease_revoke_pending_text,
    lease_status_text,
    step_up_status_text,
)

if TYPE_CHECKING:
    from pathlib import Path

T0 = 1_800_000_000
PROOF = object()


class Clock:
    def __init__(self) -> None:
        self.wall = float(T0)
        self.mono = 1000.0

    def tick(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds


class Context:
    def __init__(self) -> None:
        self.pairing: str | None = "pair-1"
        self.enrolled: str | None = "enrol-1"
        self.unknown = False
        self.allowed = True
        self.proofs = {PROOF}

    def pairing_fingerprint(self) -> str | None:
        return self.pairing

    def enrollment(self) -> str | None:
        if self.unknown:
            raise EnrollmentUnknown
        return self.enrolled

    def may_lease(self) -> bool:
        return self.allowed

    def consume_proof(self, proof: object) -> str | None:
        if proof not in self.proofs:
            return None
        self.proofs.discard(proof)
        return self.enrolled


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def context() -> Context:
    return Context()


def _book(tmp_path: Path, clock: Clock, context: Context) -> LeaseBook:
    book = LeaseBook(
        tmp_path / LEASE_FILE, context, wall=lambda: clock.wall, mono=lambda: clock.mono
    )
    book.load()
    return book


def _stored(tmp_path: Path) -> dict[str, object]:
    return json.loads((tmp_path / LEASE_FILE).read_text(encoding="utf-8"))


def _started(tmp_path: Path, clock: Clock, context: Context) -> LeaseBook:
    book = _book(tmp_path, clock, context)
    book.start_lease(PROOF)
    return book


def _reasons(book: LeaseBook) -> list[str]:
    return [event.kind for event in book.take_events()]


# --- 開始 ---


def test_a_verified_start_writes_the_lease_and_reports_it(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    reported = book.report()
    assert reported is not None
    lease_id, remaining = reported
    assert NONCE.fullmatch(lease_id)
    assert remaining == MAX_LEASE_SECONDS
    stored = _stored(tmp_path)
    assert stored["id"] == lease_id
    assert (stored["start"], stored["end"]) == (T0, T0 + MAX_LEASE_SECONDS)
    assert (stored["pairing"], stored["stepup"]) == ("pair-1", "enrol-1")


def test_no_proof_no_lease(tmp_path, clock, context) -> None:
    book = _book(tmp_path, clock, context)
    with pytest.raises(Refused) as caught:
        book.start_lease(object())
    assert caught.value.code == "lease_proof"
    assert book.report() is None
    assert not (tmp_path / LEASE_FILE).exists()


def test_a_proof_works_once(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    with pytest.raises(Refused):
        book.start_lease(PROOF)


@pytest.mark.parametrize("blocker", ["allowed", "pairing"])
def test_no_lease_while_exposed_unmounted_or_unpaired(tmp_path, clock, context, blocker) -> None:
    if blocker == "allowed":
        context.allowed = False
    else:
        context.pairing = None
    book = _book(tmp_path, clock, context)
    with pytest.raises(Refused) as caught:
        book.start_lease(PROOF)
    assert caught.value.code == "lease_unavailable"
    assert PROOF in context.proofs, "擋下時不吃掉證明"


def test_restarting_gives_a_new_id(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    first = book.report()
    second_proof = object()
    context.proofs.add(second_proof)
    clock.tick(60)
    book.start_lease(second_proof)
    second = book.report()
    assert first is not None
    assert second is not None
    assert second[0] != first[0]
    assert second[1] == MAX_LEASE_SECONDS


def test_a_failed_start_write_leaves_no_lease(tmp_path, clock, context, monkeypatch) -> None:
    book = _book(tmp_path, clock, context)

    def broken(path, text):
        temporary_path(path).write_text(text, encoding="utf-8")
        raise OSError("disk")

    monkeypatch.setattr(lease_module, "durable_write_text", broken)
    with pytest.raises(Refused) as caught:
        book.start_lease(PROOF)
    assert caught.value.code == "lease_write"
    assert book.report() is None
    assert not temporary_path(tmp_path / LEASE_FILE).exists()


# --- 到期與時鐘 ---


def test_it_expires_after_a_day_and_says_so(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    book.take_events()
    clock.tick(MAX_LEASE_SECONDS)
    assert book.report() is None
    assert _stored(tmp_path)["ended"] is True
    assert _reasons(book) == [REASON_EXPIRED]


def test_the_monotonic_clock_caps_it_too(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    clock.mono += MAX_LEASE_SECONDS
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_EXPIRED


def test_remaining_is_the_earlier_of_the_two_clocks(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    clock.mono += 3600
    reported = book.report()
    assert reported is not None
    assert reported[1] == MAX_LEASE_SECONDS - 3600


def test_moving_the_clock_before_the_start_ends_it(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    clock.wall -= CLOCK_TOLERANCE_SECONDS + 1
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_CLOCK


def test_a_time_sync_right_after_the_start_is_fine(tmp_path, clock, context) -> None:
    """剛開租約就被時間同步往回校正幾秒，不算撥時鐘。"""
    book = _started(tmp_path, clock, context)
    clock.wall -= 2
    assert book.report() is not None


def test_a_time_sync_and_a_restart_still_leave_at_most_a_day(tmp_path, clock, context) -> None:
    """剛開租約就往回校正幾秒、小幫手又重開：剩下的最多一天，之後照單調時鐘走（Gemini 審查）。"""
    _started(tmp_path, clock, context)
    clock.wall -= 5
    clock.mono = 50.0
    book = _book(tmp_path, clock, context)
    reported = book.report()
    assert reported is not None
    assert reported[1] == MAX_LEASE_SECONDS
    clock.tick(10)
    status = book.status()
    assert status is not None
    assert status.remaining == MAX_LEASE_SECONDS - 10


def test_a_restart_after_a_small_correction_counts_from_the_time_seen(
    tmp_path, clock, context
) -> None:
    """記下 seen 之後往回校正一百秒再重開：剩下的從 seen 算，不多給（Gemini 修正的小審查）。"""
    book = _started(tmp_path, clock, context)
    clock.tick(3 * 3600)
    book.tick()
    assert _stored(tmp_path)["seen"] == T0 + 3 * 3600
    clock.wall -= 100
    clock.mono = 50.0
    reported = _book(tmp_path, clock, context).report()
    assert reported is not None
    assert reported[1] == MAX_LEASE_SECONDS - 3 * 3600


def test_moving_the_clock_back_a_lot_ends_it(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    clock.tick(3 * 3600)
    book.tick()
    clock.wall -= 2 * 3600
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_CLOCK


def test_moving_the_clock_back_between_seen_writes_ends_it(tmp_path, clock, context) -> None:
    """seen 每 10 分鐘才記一次；行程內看過的最晚時間也算（一般 DEV-B LOW-3）。"""
    book = _started(tmp_path, clock, context)
    clock.tick(5 * 60)
    assert book.report() is not None
    clock.wall -= 3 * 60
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_CLOCK


def test_a_failed_restart_keeps_the_latest_time_seen(tmp_path, clock, context, monkeypatch) -> None:
    """重新開始寫不進去、退回舊租約：舊租約看過的最晚時間照舊算（Gemini 審查）。"""
    book = _started(tmp_path, clock, context)
    clock.tick(5 * 60)
    assert book.report() is not None
    book.take_events()
    second = object()
    context.proofs.add(second)
    _failing_writes(monkeypatch)
    with pytest.raises(Refused):
        book.start_lease(second)
    clock.wall -= 3 * 60
    assert book.report() is None
    assert _reasons(book) == [REASON_CLOCK]


def test_a_new_lease_after_a_clock_end_starts_fresh(tmp_path, clock, context) -> None:
    """時鐘被撥回結束之後，從現在開的新租約不會因為之前看過的時間馬上結束。"""
    book = _started(tmp_path, clock, context)
    clock.tick(3600)
    assert book.report() is not None
    clock.wall -= 1800
    assert book.report() is None
    second = object()
    context.proofs.add(second)
    book.start_lease(second)
    assert book.report() is not None


def test_a_small_clock_correction_is_fine(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    clock.tick(3600)
    book.tick()
    clock.wall -= 60
    assert book.report() is not None


def test_an_ended_lease_stays_ended_when_the_clock_comes_back(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    clock.wall += MAX_LEASE_SECONDS
    assert book.report() is None
    clock.wall -= MAX_LEASE_SECONDS
    assert book.report() is None
    reopened = _book(tmp_path, clock, context)
    assert reopened.report() is None


def test_seen_is_written_every_ten_minutes(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    clock.tick(SEEN_EVERY_SECONDS - 1)
    book.tick()
    assert _stored(tmp_path)["seen"] == T0
    clock.tick(1)
    book.tick()
    assert _stored(tmp_path)["seen"] == T0 + SEEN_EVERY_SECONDS


def test_a_restart_checks_seen(tmp_path, clock, context) -> None:
    _started(tmp_path, clock, context)
    clock.tick(SEEN_EVERY_SECONDS)
    book = _book(tmp_path, clock, context)
    book.tick()
    clock.wall -= SEEN_EVERY_SECONDS
    reopened = _book(tmp_path, clock, context)
    assert reopened.report() is None
    assert _stored(tmp_path)["reason"] == REASON_CLOCK


def test_ending_soon_is_said_once(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    book.take_events()
    clock.tick(MAX_LEASE_SECONDS - 600)
    book.tick()
    book.tick()
    assert _reasons(book) == [EVENT_ENDING_SOON]


# --- 配對、驗證、暫停 ---


def test_a_new_pairing_ends_it_even_without_writing(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    context.pairing = "pair-2"
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_PAIRING


def test_a_changed_enrollment_ends_it(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    context.enrolled = "enrol-2"
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_STEP_UP


def test_an_unknown_enrollment_only_pauses(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    context.unknown = True
    assert book.report() is None
    assert "ended" not in _stored(tmp_path)
    context.unknown = False
    assert book.report() is not None


def test_exposed_or_unmounted_only_pauses(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    context.allowed = False
    assert book.report() is None
    assert "ended" not in _stored(tmp_path)
    context.allowed = True
    assert book.report() is not None


def test_it_survives_a_restart(tmp_path, clock, context) -> None:
    first = _started(tmp_path, clock, context).report()
    clock.tick(60)
    again = _book(tmp_path, clock, context).report()
    assert first is not None
    assert again is not None
    assert again[0] == first[0]


# --- 結束 ---


def test_touka_ends_the_lease_it_was_told_about(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    reported = book.report()
    assert reported is not None
    book.take_events()
    assert book.end_if(reported[0], REASON_TOUKA) is True
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_TOUKA
    assert _reasons(book) == [REASON_TOUKA]


def test_another_id_does_not_end_it(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    assert book.end_if("x" * 22, REASON_TOUKA_STEP_UP) is False
    assert book.report() is not None


def test_ending_twice_says_it_once(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    reported = book.report()
    assert reported is not None
    book.take_events()
    book.end_if(reported[0], REASON_TOUKA_STEP_UP)
    book.end_if(reported[0], REASON_TOUKA_STEP_UP)
    book.end_now(REASON_STOPPED)
    assert _reasons(book) == [REASON_TOUKA_STEP_UP]


def test_stopping_ends_it(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    book.end_now(REASON_STOPPED)
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_STOPPED


def _failing_writes(monkeypatch) -> list[bool]:
    real = lease_module.durable_write_text
    failing = [True]

    def flaky(path, text):
        if failing[0]:
            raise OSError
        real(path, text)

    monkeypatch.setattr(lease_module, "durable_write_text", flaky)
    return failing


@pytest.mark.parametrize("reason", [REASON_STOPPED, REASON_TOUKA, REASON_CLOCK])
def test_an_end_that_cannot_be_written_removes_the_file(
    tmp_path, clock, context, monkeypatch, reason
) -> None:
    """寫不進結束紀錄時刪掉正式檔：之後重開也不會復活（對抗式 DEV-B MEDIUM-2）。"""
    book = _started(tmp_path, clock, context)
    _failing_writes(monkeypatch)
    book.end_now(reason)
    assert book.write_problem() is None
    assert not (tmp_path / LEASE_FILE).exists()
    assert _book(tmp_path, clock, context).report() is None


def test_a_failed_end_write_is_retried(tmp_path, clock, context, monkeypatch) -> None:
    """寫不進去、正式檔也刪不掉（被鎖住）：常駐顯示路徑、每個 tick 重試。"""
    book = _started(tmp_path, clock, context)
    failing = _failing_writes(monkeypatch)

    def locked(path):
        if failing[0]:
            raise PermissionError("locked")

    monkeypatch.setattr(lease_module, "remove_official", locked)
    book.end_now(REASON_STOPPED)
    assert book.report() is None, "記憶體先標成結束"
    assert book.write_problem() == str(tmp_path / LEASE_FILE)
    assert "ended" not in _stored(tmp_path)
    failing[0] = False
    book.tick()
    assert book.write_problem() is None
    assert _stored(tmp_path)["reason"] == REASON_STOPPED


def _unreadable(monkeypatch) -> list[bool]:
    real = lease_module.read_official_text
    blocked = [True]

    def read(path):
        if blocked[0]:
            raise PermissionError
        return real(path)

    monkeypatch.setattr(lease_module, "read_official_text", read)
    return blocked


def test_an_unreadable_file_is_unknown_and_retried(tmp_path, clock, context, monkeypatch) -> None:
    """讀不到（不是不存在）：不回報、不准開、顯示路徑；讀得到後照檔案內容（對抗式 MEDIUM-1）。"""
    _started(tmp_path, clock, context)
    blocked = _unreadable(monkeypatch)
    book = _book(tmp_path, clock, context)
    assert book.report() is None
    assert book.write_problem() == str(tmp_path / LEASE_FILE)
    assert not book.can_start()
    with pytest.raises(Refused, match="lease_unavailable"):
        book.start_lease(PROOF)
    blocked[0] = False
    book.tick()
    assert book.report() is not None
    assert book.write_problem() is None


def test_revoking_an_unreadable_lease_removes_the_file(
    tmp_path, clock, context, monkeypatch
) -> None:
    _started(tmp_path, clock, context)
    blocked = _unreadable(monkeypatch)
    book = _book(tmp_path, clock, context)
    book.end_now(REASON_STOPPED)
    assert not (tmp_path / LEASE_FILE).exists()
    assert book.write_problem() is None
    blocked[0] = False
    assert _book(tmp_path, clock, context).report() is None


def _never_removable(monkeypatch) -> list[bool]:
    tries: list[bool] = []

    def locked(_path) -> None:
        tries.append(True)
        raise PermissionError

    monkeypatch.setattr(lease_module, "remove_official", locked)
    return tries


def test_a_revoke_while_the_file_is_locked_is_kept(tmp_path, clock, context, monkeypatch) -> None:
    """讀不到也刪不掉時按收回：記住，讀得到時把開著的那筆結束（對抗式第 2 輪 MEDIUM）。"""
    _started(tmp_path, clock, context)
    blocked = _unreadable(monkeypatch)
    tries = _never_removable(monkeypatch)
    book = _book(tmp_path, clock, context)
    book.end_now(REASON_STOPPED)
    assert book.unreadable()
    assert book.write_problem() == str(tmp_path / LEASE_FILE)
    book.tick()
    assert len(tries) == 2, "讀不到的期間每個 tick 再試著刪"
    blocked[0] = False
    book.tick()
    assert book.report() is None
    assert book.status() is None
    assert _stored(tmp_path)["reason"] == REASON_STOPPED
    assert [event.kind for event in book.take_events()] == [REASON_STOPPED]
    assert _book(tmp_path, clock, context).report() is None


def test_a_revoke_is_done_once_the_file_can_be_removed(
    tmp_path, clock, context, monkeypatch
) -> None:
    _started(tmp_path, clock, context)
    blocked = _unreadable(monkeypatch)
    tries = _never_removable(monkeypatch)
    book = _book(tmp_path, clock, context)
    book.end_now(REASON_STOPPED)
    monkeypatch.setattr(lease_module, "remove_official", remove_official)
    book.tick()
    assert not (tmp_path / LEASE_FILE).exists()
    blocked[0] = False
    book.tick()
    assert tries == [True]
    assert not (tmp_path / LEASE_FILE).exists()
    assert not book.unreadable()
    assert _book(tmp_path, clock, context).report() is None


def test_a_locked_file_that_turns_out_ended_needs_nothing_more(
    tmp_path, clock, context, monkeypatch
) -> None:
    book = _started(tmp_path, clock, context)
    book.end_now(REASON_STOPPED)
    blocked = _unreadable(monkeypatch)
    _never_removable(monkeypatch)
    reopened = _book(tmp_path, clock, context)
    reopened.end_now(REASON_STOPPED)
    blocked[0] = False
    reopened.tick()
    assert not reopened.unreadable()
    assert reopened.report() is None
    assert reopened.take_events() == []


@pytest.mark.parametrize("field", ["start", "end", "seen"])
def test_absurd_times_are_not_a_lease(tmp_path, clock, context, field) -> None:
    _started(tmp_path, clock, context)
    stored = _stored(tmp_path)
    stored[field] = 10**400
    (tmp_path / LEASE_FILE).write_text(json.dumps(stored), encoding="utf-8")
    assert _book(tmp_path, clock, context).report() is None


def test_a_start_whose_write_was_rolled_back_elsewhere_fails(
    tmp_path, clock, context, monkeypatch
) -> None:
    """別的執行緒替這筆寫檔失敗、退回了：start_lease 不能說開始了（對抗式 DEV-B LOW-5）。"""
    book = _book(tmp_path, clock, context)
    real_flush = book._flush

    def other_thread_rolled_back() -> bool:
        with book._state_lock:
            memory = book._memory
        book._write_failed_for(memory)
        return real_flush()

    monkeypatch.setattr(book, "_flush", other_thread_rolled_back)
    with pytest.raises(Refused, match="lease_write"):
        book.start_lease(PROOF)
    assert book.report() is None


def test_a_failed_restart_keeps_the_lease_that_was_open(
    tmp_path, clock, context, monkeypatch
) -> None:
    """已經開著 A 時重新開始，寫不進去就退回 A，不是退成沒有（一般 DEV-B MEDIUM-3）。"""
    book = _started(tmp_path, clock, context)
    first = book.report()
    assert first is not None
    second = object()
    context.proofs.add(second)
    _failing_writes(monkeypatch)
    with pytest.raises(Refused, match="lease_write"):
        book.start_lease(second)
    again = book.report()
    assert again is not None
    assert again[0] == first[0]
    assert _stored(tmp_path)["id"] == first[0]


def test_touka_cannot_end_a_restart_by_the_old_number(
    tmp_path, clock, context, monkeypatch
) -> None:
    """重新開始寫到一半時，poll 執行緒照舊編號要求結束，不能收掉新的租約（一般 DEV-B MEDIUM-3）。"""
    book = _started(tmp_path, clock, context)
    old = book.report()
    assert old is not None
    real = lease_module.durable_write_text
    writing = threading.Event()
    release = threading.Event()

    def slow(path, text):
        writing.set()
        assert release.wait(5)
        real(path, text)

    monkeypatch.setattr(lease_module, "durable_write_text", slow)
    second = object()
    context.proofs.add(second)
    starter = threading.Thread(target=book.start_lease, args=(second,))
    starter.start()
    assert writing.wait(5)
    # 寫檔鎖在 starter 手上（PENDING 中）：這時比對編號；之後的寫檔交給 starter 那一次
    book._flush = lambda: True  # type: ignore[method-assign]
    answers = [book.end_if(old[0], REASON_TOUKA)]
    del book._flush
    release.set()
    starter.join(5)
    assert answers == [False]
    now = book.report()
    assert now is not None
    assert now[0] != old[0]
    assert _stored(tmp_path)["id"] == now[0]


def test_a_stale_open_write_cannot_overwrite_the_end(tmp_path, clock, context, monkeypatch) -> None:
    book = _started(tmp_path, clock, context)
    reported = book.report()
    assert reported is not None
    real = lease_module.durable_write_text
    writing = threading.Event()
    release = threading.Event()

    def slow(path, text):
        if '"ended"' not in text:
            writing.set()
            release.wait(5)
        real(path, text)

    monkeypatch.setattr(lease_module, "durable_write_text", slow)
    clock.tick(SEEN_EVERY_SECONDS)
    seen_writer = threading.Thread(target=book.tick)
    seen_writer.start()
    assert writing.wait(5)
    ender = threading.Thread(target=book.end_if, args=(reported[0], REASON_TOUKA))
    ender.start()
    release.set()
    seen_writer.join(5)
    ender.join(5)
    assert _stored(tmp_path)["ended"] is True
    assert _book(tmp_path, clock, context).report() is None


# --- 讀檔 ---


def test_a_half_written_start_is_not_a_lease(tmp_path, clock, context) -> None:
    file = tmp_path / LEASE_FILE
    record = {
        "v": 1,
        "id": "a" * 22,
        "start": T0,
        "end": T0 + 60,
        "pairing": "pair-1",
        "stepup": "enrol-1",
        "seen": T0,
    }
    temporary_path(file).write_text(json.dumps(record), encoding="utf-8")
    book = _book(tmp_path, clock, context)
    assert book.report() is None
    assert not temporary_path(file).exists()


@pytest.mark.parametrize(
    "change",
    [
        {"start": True},
        {"end": T0 + MAX_LEASE_SECONDS + 1},
        {"id": "short"},
        {"extra": 1},
        {"v": 2},
        {"seen": float("nan")},
    ],
)
def test_odd_files_are_no_lease(tmp_path, clock, context, change) -> None:
    record = {
        "v": 1,
        "id": "a" * 22,
        "start": T0,
        "end": T0 + 60,
        "pairing": "pair-1",
        "stepup": "enrol-1",
        "seen": T0,
    }
    record.update(change)
    durable_write_text(tmp_path / LEASE_FILE, json.dumps(record))
    assert _book(tmp_path, clock, context).report() is None


def test_unreadable_text_is_no_lease(tmp_path, clock, context) -> None:
    (tmp_path / LEASE_FILE).write_bytes(b"\xff\xfe{")
    assert _book(tmp_path, clock, context).report() is None


def test_the_file_is_ascii(tmp_path, clock, context) -> None:
    _started(tmp_path, clock, context)
    assert (tmp_path / LEASE_FILE).read_bytes().isascii()


def test_status_for_the_window(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    status = book.status()
    assert status is not None
    assert (status.end, status.remaining) == (T0 + MAX_LEASE_SECONDS, MAX_LEASE_SECONDS)
    book.end_now(REASON_STOPPED)
    assert book.status() is None


# --- 給人看的字（view.py） ---

ALL_EVENTS = (
    EVENT_ENDING_SOON,
    REASON_EXPIRED,
    REASON_CLOCK,
    REASON_TOUKA,
    REASON_TOUKA_STEP_UP,
    REASON_PAIRING,
    REASON_STEP_UP,
)


@pytest.mark.parametrize("kind", ALL_EVENTS)
def test_every_lease_event_has_a_short_notice(kind: str) -> None:
    text = lease_event_text(kind)
    assert text
    assert len(text) <= TRAY_NOTICE_LIMIT


def test_the_pending_revoke_notice_is_short() -> None:
    assert len(LEASE_REVOKE_PENDING_NOTICE) <= TRAY_NOTICE_LIMIT


def test_the_pending_revoke_text_names_the_actual_problem() -> None:
    """讀不到與存不進去是兩件事，說法分開（DEV-B 第 3 輪）。"""
    unreadable = lease_revoke_pending_text("p", unreadable=True)
    not_saved = lease_revoke_pending_text("p", unreadable=False)
    assert "讀不到" in unreadable
    assert "讀不到" not in not_saved
    assert "存不進去" in not_saved


def test_a_kept_revoke_is_never_reported(tmp_path, clock, context, monkeypatch) -> None:
    """讀得到時開著的那筆在同一段鎖裡結束：load 之後的狀態從來不是開著（DEV-B 第 3 輪）。"""
    _started(tmp_path, clock, context)
    blocked = _unreadable(monkeypatch)
    _never_removable(monkeypatch)
    book = _book(tmp_path, clock, context)
    book.end_now(REASON_STOPPED)
    seen: list[str] = []
    real_set = book._set_loaded

    def watched(record, *, revoked=None):
        real_set(record, revoked=revoked)
        seen.append(book._memory.state)

    monkeypatch.setattr(book, "_set_loaded", watched)
    blocked[0] = False
    book.tick()
    assert seen == ["ended"]


def test_the_two_touka_endings_say_different_things() -> None:
    assert lease_event_text(REASON_TOUKA) != lease_event_text(REASON_TOUKA_STEP_UP)


def test_a_stop_the_person_pressed_is_not_notified() -> None:
    assert lease_event_text(REASON_STOPPED) is None


def test_the_lease_line_shows_the_end_and_what_is_left() -> None:
    assert lease_status_text(None) == "租約：沒有。"
    status = LeaseStatus(end=T0 + 3600, remaining=2 * 3600 + 5 * 60 + 1, paused=False)
    assert lease_status_text(status) == "租約：還剩 2 小時 6 分"
    paused = LeaseStatus(end=T0, remaining=30, paused=True)
    text = lease_status_text(paused)
    assert text.startswith("租約：還剩 0 小時 1 分")
    assert "先不讓 Touka 用" in text


def test_the_step_up_line_explains_each_state() -> None:
    plain = StepUpStatus(
        state=STEP_UP_OK, registered=False, reset_at=None, locked_seconds=0, clock_suspect=False
    )
    assert "還沒登記" in step_up_status_text(plain, None)
    registered = replace(plain, registered=True)
    assert step_up_status_text(registered, None) == "已登記驗證碼 App。"
    busy = replace(registered, locked_seconds=61, clock_suspect=True)
    text = step_up_status_text(busy, 3 * 3600 + 5)
    assert "2 分鐘後" in text
    assert "往回調過" in text
    assert "3 小時前被重設過" in text
    assert "新版小幫手" in step_up_status_text(replace(plain, state=STEP_UP_NEWER), None)
    assert "讀不懂" in step_up_status_text(replace(plain, state=STEP_UP_BROKEN), None)
