"""本人驗證服務（ADR-0352）：登記、確認、驗證、恢復、暫停、關閉、單次票。

全在沙盒 users.json，時間用假時鐘。
"""

from __future__ import annotations

import jwt
import pytest
from src.core.exceptions import ToukaException
from src.core.security import AuthSecretManager
from src.services import auth_service as auth_module
from src.services import step_up_core
from src.services import step_up_service as step_module
from src.services.auth_service import AuthService
from src.services.step_up_service import StepUpService, is_step_up_enrolled
from src.services.user_service import UserService
from src.utils import step_up_policy as policy
from src.utils.totp import totp_code

from tests.helpers.step_up_users import NO_TICKET, isolated_users, ticket_for

PW = "StepUpPass123!"
T0 = 1_800_000_000
DIGEST = "a" * 64


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> float:
        return float(self.now)

    def tick(self, seconds: int) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch) -> Clock:
    c = Clock()
    monkeypatch.setattr(auth_module, "get_current_epoch", c)
    monkeypatch.setattr(step_up_core, "get_current_epoch", c)
    return c


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    with isolated_users():
        monkeypatch.setattr(AuthSecretManager, "is_persistent", classmethod(lambda cls: True))
        step_module.clear_restore_running()
        yield
        step_module.clear_restore_running()


@pytest.fixture
def auth() -> AuthService:
    return AuthService()


@pytest.fixture
def svc(auth) -> StepUpService:
    return StepUpService(auth)


def _sid(tokens: dict[str, str]) -> str:
    payload = jwt.decode(
        tokens["access_token"], AuthSecretManager.get_secret(), algorithms=["HS256"],
        options={"verify_iat": False, "verify_exp": False},  # 測試用假時鐘
    )
    return payload["sid"]


def _login(auth: AuthService, email: str) -> tuple[str, str]:
    tokens = auth.authenticate_user(email, PW)
    return auth.get_user_by_email(email).id, _sid(tokens)


def _user(auth: AuthService, user_id: str):
    return auth.get_user_by_id(user_id)


def _session(auth: AuthService, user_id: str, sid: str):
    return next(s for s in _user(auth, user_id).refresh_sessions if s.sid == sid)


def _code(secret: str, clock: Clock, offset_steps: int = 0) -> str:
    return totp_code(secret, clock.now // policy.TOTP_PERIOD_SEC + offset_steps)


def _enroll(auth, svc, clock, email="owner@test.com"):
    """建帳號、登入、登記 TOTP；回傳 (user_id, sid, secret, recovery_codes)。"""
    auth.create_user(email, PW)
    user_id, sid = _login(auth, email)
    start = svc.begin_totp(user_id, sid, current_password=PW, fresh=NO_TICKET)
    done = svc.confirm_totp(
        user_id, sid, pending_token=start.pending_token, code=_code(start.secret_base32, clock)
    )
    return user_id, sid, start.secret_base32, done.recovery_codes


def _err(exc_info) -> str:
    return exc_info.value.code.value


# ── 開始登記與確認 ───────────────────────────────────────────────────


def test_enable_requires_the_password(auth, svc, clock):
    auth.create_user("a@test.com", PW)
    user_id, sid = _login(auth, "a@test.com")
    with pytest.raises(ToukaException) as exc:
        svc.begin_totp(user_id, sid, current_password="wrong-password", fresh=NO_TICKET)
    assert _err(exc) == "AUTH_REAUTH_FAILED"
    with pytest.raises(ToukaException) as exc:
        svc.begin_totp(user_id, sid, current_password=None, fresh=NO_TICKET)
    assert _err(exc) == "AUTH_REAUTH_FAILED"
    assert _session(auth, user_id, sid).step_up_failures == 2


def test_wrong_enable_passwords_lock_this_session(auth, svc, clock):
    auth.create_user("a@test.com", PW)
    user_id, sid = _login(auth, "a@test.com")
    for _ in range(policy.SESSION_FAILURE_THRESHOLD):
        with pytest.raises(ToukaException):
            svc.begin_totp(user_id, sid, current_password="wrong-password", fresh=NO_TICKET)
    with pytest.raises(ToukaException) as exc:
        svc.begin_totp(user_id, sid, current_password=PW, fresh=NO_TICKET)
    assert _err(exc) == "AUTH_STEP_UP_LOCKED"


def test_enable_is_refused_while_the_auth_secret_may_change(auth, svc, clock, monkeypatch):
    monkeypatch.setattr(AuthSecretManager, "is_persistent", classmethod(lambda cls: False))
    auth.create_user("a@test.com", PW)
    user_id, sid = _login(auth, "a@test.com")
    with pytest.raises(ToukaException) as exc:
        svc.begin_totp(user_id, sid, current_password=PW, fresh=NO_TICKET)
    assert _err(exc) == "AUTH_STEP_UP_UNAVAILABLE"


def test_begin_returns_secret_uri_and_one_time_token_and_stores_only_hashes(auth, svc, clock):
    auth.create_user("a@test.com", PW)
    user_id, sid = _login(auth, "a@test.com")
    start = svc.begin_totp(user_id, sid, current_password=PW, fresh=NO_TICKET)
    assert start.otpauth_uri.startswith("otpauth://totp/")
    assert start.expires_in == policy.PENDING_TOTP_TTL_SEC
    pending = _user(auth, user_id).step_up.pending_totp
    assert pending.purpose == "enable" and pending.sid == sid
    raw = auth.users_file_path.read_text(encoding="utf-8")
    assert start.secret_base32 not in raw
    assert start.pending_token not in raw
    assert not is_step_up_enrolled(_user(auth, user_id))


def test_confirm_enables_issues_codes_and_resets_other_sessions(auth, svc, clock):
    auth.create_user("a@test.com", PW)
    user_id, sid = _login(auth, "a@test.com")
    _, other_sid = _login(auth, "a@test.com")
    start = svc.begin_totp(user_id, sid, current_password=PW, fresh=NO_TICKET)
    done = svc.confirm_totp(
        user_id, sid, pending_token=start.pending_token, code=_code(start.secret_base32, clock)
    )
    user = _user(auth, user_id)
    assert done.enrolled and done.verified_at == clock.now
    assert len(done.recovery_codes) == policy.RECOVERY_CODE_COUNT
    assert len(user.step_up.recovery_code_hashes) == policy.RECOVERY_CODE_COUNT
    assert is_step_up_enrolled(user)
    assert user.step_up.enabled_at == clock.now and user.step_up.disabled_at is None
    assert user.step_up.pending_totp is None
    assert _session(auth, user_id, sid).verified_at == clock.now
    assert _session(auth, user_id, other_sid).verified_at is None
    raw = auth.users_file_path.read_text(encoding="utf-8")
    assert all(code not in raw for code in done.recovery_codes)


def test_confirm_needs_the_one_time_token_and_bad_tokens_count_nothing(auth, svc, clock):
    auth.create_user("a@test.com", PW)
    user_id, sid = _login(auth, "a@test.com")
    start = svc.begin_totp(user_id, sid, current_password=PW, fresh=NO_TICKET)
    good = _code(start.secret_base32, clock)
    for token in ["", "x" * 43, start.pending_token + "x"]:
        with pytest.raises(ToukaException) as exc:
            svc.confirm_totp(user_id, sid, pending_token=token, code=good)
        assert _err(exc) == "AUTH_STEP_UP_FAILED"
    user = _user(auth, user_id)
    assert user.step_up.failures == 0
    assert _session(auth, user_id, sid).step_up_failures == 0
    assert not is_step_up_enrolled(user)


def test_confirm_from_another_session_or_after_expiry_is_refused(auth, svc, clock):
    auth.create_user("a@test.com", PW)
    user_id, sid = _login(auth, "a@test.com")
    _, other_sid = _login(auth, "a@test.com")
    start = svc.begin_totp(user_id, sid, current_password=PW, fresh=NO_TICKET)
    with pytest.raises(ToukaException):
        svc.confirm_totp(
            user_id, other_sid, pending_token=start.pending_token,
            code=_code(start.secret_base32, clock),
        )
    clock.tick(policy.PENDING_TOTP_TTL_SEC + 1)
    with pytest.raises(ToukaException):
        svc.confirm_totp(
            user_id, sid, pending_token=start.pending_token, code=_code(start.secret_base32, clock)
        )
    assert not is_step_up_enrolled(_user(auth, user_id))


def test_wrong_confirm_codes_do_not_void_the_pending_or_count_failures(auth, svc, clock):
    auth.create_user("a@test.com", PW)
    user_id, sid = _login(auth, "a@test.com")
    start = svc.begin_totp(user_id, sid, current_password=PW, fresh=NO_TICKET)
    for _ in range(10):
        with pytest.raises(ToukaException) as exc:
            svc.confirm_totp(user_id, sid, pending_token=start.pending_token, code="000000")
        assert _err(exc) == "AUTH_STEP_UP_FAILED"
    assert _session(auth, user_id, sid).step_up_failures == 0
    done = svc.confirm_totp(
        user_id, sid, pending_token=start.pending_token, code=_code(start.secret_base32, clock)
    )
    assert done.enrolled


def test_enrolled_account_cannot_begin_without_a_fresh_ticket(auth, svc, clock):
    user_id, sid, _, _ = _enroll(auth, svc, clock)
    with pytest.raises(ToukaException) as exc:
        svc.begin_totp(user_id, sid, current_password=PW, fresh=NO_TICKET)
    assert _err(exc) == "AUTH_STEP_UP_REQUIRED"
    assert _session(auth, user_id, sid).step_up_failures == 0


def test_replace_swaps_the_secret_and_resets_other_sessions(auth, svc, clock):
    user_id, sid, old_secret, codes = _enroll(auth, svc, clock)
    _, other_sid = _login(auth, "owner@test.com")
    clock.tick(30)
    svc.verify(user_id, other_sid, code=_code(old_secret, clock), digest=None)
    start = svc.begin_totp(user_id, sid, current_password=None, fresh=ticket_for(auth, user_id))
    assert _user(auth, user_id).step_up.pending_totp.purpose == "replace"
    clock.tick(30)
    done = svc.confirm_totp(
        user_id, sid, pending_token=start.pending_token, code=_code(start.secret_base32, clock)
    )
    assert done.recovery_codes is None
    assert len(_user(auth, user_id).step_up.recovery_code_hashes) == len(codes)
    assert _session(auth, user_id, other_sid).verified_at is None
    assert _session(auth, user_id, sid).verified_at == clock.now
    clock.tick(30)
    with pytest.raises(ToukaException):
        svc.verify(user_id, sid, code=_code(old_secret, clock), digest=None)
    svc.verify(user_id, sid, code=_code(start.secret_base32, clock), digest=None)


def test_confirm_rechecks_the_purpose(auth, svc, clock):
    auth.create_user("a@test.com", PW)
    user_id, sid = _login(auth, "a@test.com")
    first = svc.begin_totp(user_id, sid, current_password=PW, fresh=NO_TICKET)
    # 另一處搶先打開了本人驗證：原本 enable 的 pending 不能再拿來蓋掉
    _, other_sid = _login(auth, "a@test.com")
    second = svc.begin_totp(user_id, other_sid, current_password=PW, fresh=NO_TICKET)
    svc.confirm_totp(
        user_id, other_sid, pending_token=second.pending_token,
        code=_code(second.secret_base32, clock),
    )
    with pytest.raises(ToukaException):
        svc.confirm_totp(
            user_id, sid, pending_token=first.pending_token, code=_code(first.secret_base32, clock)
        )


# ── 驗證、單次票、暫停 ───────────────────────────────────────────────


def test_verify_sets_verified_at_and_a_code_cannot_be_reused(auth, svc, clock):
    user_id, sid, secret, _ = _enroll(auth, svc, clock)
    _, other_sid = _login(auth, "owner@test.com")
    clock.tick(30)
    code = _code(secret, clock)
    result = svc.verify(user_id, other_sid, code=code, digest=None)
    assert result.verified_at == clock.now and result.ticket is None
    assert _session(auth, user_id, other_sid).verified_at == clock.now
    with pytest.raises(ToukaException) as exc:
        svc.verify(user_id, sid, code=code, digest=None)
    assert _err(exc) == "AUTH_STEP_UP_FAILED"


def test_the_enrolment_code_cannot_be_replayed_for_verify(auth, svc, clock):
    auth.create_user("a@test.com", PW)
    user_id, sid = _login(auth, "a@test.com")
    start = svc.begin_totp(user_id, sid, current_password=PW, fresh=NO_TICKET)
    code = _code(start.secret_base32, clock)
    svc.confirm_totp(user_id, sid, pending_token=start.pending_token, code=code)
    with pytest.raises(ToukaException):
        svc.verify(user_id, sid, code=code, digest=None)


def test_verify_with_digest_issues_a_single_use_ticket(auth, svc, clock):
    user_id, sid, secret, _ = _enroll(auth, svc, clock)
    clock.tick(30)
    result = svc.verify(user_id, sid, code=_code(secret, clock), digest=DIGEST)
    assert result.ticket
    assert result.ticket not in auth.users_file_path.read_text(encoding="utf-8")
    assert svc.consume_fresh_ticket(user_id, sid, ticket=result.ticket, digest="b" * 64) is None
    assert svc.consume_fresh_ticket(user_id, sid, ticket=result.ticket, digest=DIGEST) is not None
    assert svc.consume_fresh_ticket(user_id, sid, ticket=result.ticket, digest=DIGEST) is None


def test_ticket_is_bound_to_its_session_and_expires(auth, svc, clock):
    user_id, sid, secret, _ = _enroll(auth, svc, clock)
    _, other_sid = _login(auth, "owner@test.com")
    clock.tick(30)
    ticket = svc.verify(user_id, sid, code=_code(secret, clock), digest=DIGEST).ticket
    assert svc.consume_fresh_ticket(user_id, other_sid, ticket=ticket, digest=DIGEST) is None
    clock.tick(policy.FRESH_TICKET_TTL_SEC + 1)
    assert svc.consume_fresh_ticket(user_id, sid, ticket=ticket, digest=DIGEST) is None


def test_ticket_issued_in_the_future_is_refused(auth, svc, clock):
    user_id, sid, secret, _ = _enroll(auth, svc, clock)
    clock.tick(30)
    ticket = svc.verify(user_id, sid, code=_code(secret, clock), digest=DIGEST).ticket
    clock.tick(-10)
    assert svc.consume_fresh_ticket(user_id, sid, ticket=ticket, digest=DIGEST) is None


def test_session_lock_kicks_in_at_threshold_and_locked_attempts_are_not_checked(auth, svc, clock):
    user_id, sid, secret, _ = _enroll(auth, svc, clock)
    for _ in range(policy.SESSION_FAILURE_THRESHOLD):
        with pytest.raises(ToukaException) as exc:
            svc.verify(user_id, sid, code="000000", digest=None)
        assert _err(exc) == "AUTH_STEP_UP_FAILED"
    clock.tick(10)
    # 暫停中：碼對不對都不核對、也不算失敗
    with pytest.raises(ToukaException) as exc:
        svc.verify(user_id, sid, code=_code(secret, clock, 1), digest=None)
    assert _err(exc) == "AUTH_STEP_UP_LOCKED"
    assert exc.value.detail["retry_after"] == policy.SESSION_LOCK_BASE_SEC - 10
    assert _session(auth, user_id, sid).step_up_failures == policy.SESSION_FAILURE_THRESHOLD
    clock.tick(policy.SESSION_LOCK_BASE_SEC)
    svc.verify(user_id, sid, code=_code(secret, clock), digest=None)
    assert _session(auth, user_id, sid).step_up_failures == 0


def test_account_layer_counts_across_sessions_and_success_does_not_reset_it(auth, svc, clock):
    user_id, _, secret, _ = _enroll(auth, svc, clock)
    sids = [_login(auth, "owner@test.com")[1] for _ in range(4)]
    failures = 0
    for s in sids:
        for _ in range(policy.SESSION_FAILURE_THRESHOLD - 1):
            with pytest.raises(ToukaException):
                svc.verify(user_id, s, code="000000", digest=None)
            failures += 1
    assert _user(auth, user_id).step_up.failures == failures
    clock.tick(30)
    svc.verify(user_id, sids[0], code=_code(secret, clock), digest=None)
    assert _user(auth, user_id).step_up.failures == failures


def test_account_lock_blocks_every_session(auth, svc, clock):
    user_id, sid, secret, _ = _enroll(auth, svc, clock)
    sids = [_login(auth, "owner@test.com")[1] for _ in range(6)]
    count = 0
    for s in sids:
        for _ in range(policy.SESSION_FAILURE_THRESHOLD - 1):
            if count == policy.ACCOUNT_FAILURE_THRESHOLD:
                break
            with pytest.raises(ToukaException):
                svc.verify(user_id, s, code="000000", digest=None)
            count += 1
    clock.tick(30)
    with pytest.raises(ToukaException) as exc:
        svc.verify(user_id, sid, code=_code(secret, clock), digest=None)
    assert _err(exc) == "AUTH_STEP_UP_LOCKED"


def test_account_window_restarts_after_a_day_or_a_clock_jump(auth, svc, clock):
    user_id, sid, _, _ = _enroll(auth, svc, clock)
    with pytest.raises(ToukaException):
        svc.verify(user_id, sid, code="000000", digest=None)
    clock.tick(policy.ACCOUNT_FAILURE_WINDOW_SEC + 1)
    with pytest.raises(ToukaException):
        svc.verify(user_id, sid, code="000000", digest=None)
    assert _user(auth, user_id).step_up.failures == 1
    clock.tick(-(policy.ACCOUNT_FAILURE_WINDOW_SEC + 100))
    with pytest.raises(ToukaException):
        svc.verify(user_id, sid, code="000000", digest=None)
    assert _user(auth, user_id).step_up.failures == 1


def test_verify_is_refused_while_a_restore_runs(auth, svc, clock):
    user_id, sid, secret, _ = _enroll(auth, svc, clock)
    step_module.mark_restore_running()
    clock.tick(30)
    with pytest.raises(ToukaException) as exc:
        svc.verify(user_id, sid, code=_code(secret, clock), digest=None)
    assert _err(exc) == "AUTH_STEP_UP_UNAVAILABLE"


def test_verify_fails_closed_when_the_auth_secret_changed(auth, svc, clock):
    user_id, sid, secret, _ = _enroll(auth, svc, clock)
    user = _user(auth, user_id)
    sealed = user.step_up.totp.secret_sealed
    assert policy.open_secret("x" * 64, user_id, sealed) is None
    clock.tick(30)
    real_secret = AuthSecretManager.get_secret()
    AuthSecretManager._secret = "x" * 64
    try:
        with pytest.raises(ToukaException) as exc:
            svc.verify(user_id, sid, code=_code(secret, clock), digest=None)
        assert _err(exc) == "AUTH_STEP_UP_UNAVAILABLE"
    finally:
        AuthSecretManager._secret = real_secret


def test_verify_without_enrollment_is_refused(auth, svc, clock):
    auth.create_user("a@test.com", PW)
    user_id, sid = _login(auth, "a@test.com")
    with pytest.raises(ToukaException) as exc:
        svc.verify(user_id, sid, code="123456", digest=None)
    assert _err(exc) == "AUTH_STEP_UP_UNAVAILABLE"


# ── 恢復 ─────────────────────────────────────────────────────────────


def test_recovery_needs_both_password_and_code_with_one_error(auth, svc, clock):
    user_id, sid, _, codes = _enroll(auth, svc, clock)
    errors = set()
    for password, code in [("wrong-password", codes[0]), (PW, "0" * 20), ("wrong-password", "x")]:
        with pytest.raises(ToukaException) as exc:
            svc.recover(user_id, sid, current_password=password, code=code)
        errors.add(_err(exc))
    assert errors == {"AUTH_STEP_UP_FAILED"}
    assert len(_user(auth, user_id).step_up.recovery_code_hashes) == len(codes)


def test_recovery_attempts_are_limited_per_session(auth, svc, clock):
    user_id, sid, _, codes = _enroll(auth, svc, clock)
    for _ in range(policy.RECOVERY_ATTEMPTS_PER_WINDOW):
        with pytest.raises(ToukaException):
            svc.recover(user_id, sid, current_password=PW, code="0" * 20)
    with pytest.raises(ToukaException) as exc:
        svc.recover(user_id, sid, current_password=PW, code=codes[0])
    assert _err(exc) == "AUTH_STEP_UP_LOCKED"
    _, other_sid = _login(auth, "owner@test.com")
    svc.recover(user_id, other_sid, current_password=PW, code=codes[0])


def test_recovery_works_while_locked_and_resets_both_layers(auth, svc, clock):
    user_id, sid, _, codes = _enroll(auth, svc, clock)
    sids = [_login(auth, "owner@test.com")[1] for _ in range(6)]
    count = 0
    for s in sids:
        for _ in range(policy.SESSION_FAILURE_THRESHOLD - 1):
            if count == policy.ACCOUNT_FAILURE_THRESHOLD:
                break
            with pytest.raises(ToukaException):
                svc.verify(user_id, s, code="000000", digest=None)
            count += 1
    assert policy.lock_active(
        _user(auth, user_id).step_up.locked_at, _user(auth, user_id).step_up.lock_sec, clock.now
    )
    start = svc.recover(user_id, sid, current_password=PW, code=codes[0].lower())
    user = _user(auth, user_id)
    assert user.step_up.failures == 0 and user.step_up.lock_sec == 0
    assert user.step_up.pending_totp.purpose == "recovery"
    assert len(user.step_up.recovery_code_hashes) == len(codes) - 1
    assert all(s.verified_at is None for s in user.refresh_sessions)
    done = svc.confirm_totp(
        user_id, sid, pending_token=start.pending_token, code=_code(start.secret_base32, clock)
    )
    assert len(done.recovery_codes) == policy.RECOVERY_CODE_COUNT
    assert _session(auth, user_id, sid).verified_at == clock.now
    with pytest.raises(ToukaException):
        svc.recover(user_id, sid, current_password=PW, code=codes[1])


def test_a_used_recovery_code_cannot_be_used_again(auth, svc, clock):
    user_id, sid, _, codes = _enroll(auth, svc, clock)
    svc.recover(user_id, sid, current_password=PW, code=codes[0])
    with pytest.raises(ToukaException):
        svc.recover(user_id, sid, current_password=PW, code=codes[0])


def test_another_session_cannot_take_over_a_recovery_without_its_token(auth, svc, clock):
    # 恢復確認不綁那一處（ADR-0352 R3-M2），所以登記憑證是唯一的防線：它只在恢復的回應裡出現
    user_id, sid, _, codes = _enroll(auth, svc, clock)
    _, thief_sid = _login(auth, "owner@test.com")
    start = svc.recover(user_id, sid, current_password=PW, code=codes[0])
    with pytest.raises(ToukaException):
        svc.confirm_totp(
            user_id, thief_sid, pending_token="stolen-guess",
            code=_code(start.secret_base32, clock),
        )
    with pytest.raises(ToukaException) as exc:
        svc.begin_totp(user_id, thief_sid, current_password=PW, fresh=NO_TICKET)
    assert _err(exc) == "AUTH_STEP_UP_UNAVAILABLE"
    assert _user(auth, user_id).step_up.pending_totp.sid == sid


# ── 重發恢復碼、關閉 ─────────────────────────────────────────────────


def test_regenerating_codes_needs_a_fresh_ticket_and_voids_old_ones(auth, svc, clock):
    user_id, sid, _, codes = _enroll(auth, svc, clock)
    with pytest.raises(ToukaException) as exc:
        svc.regenerate_recovery_codes(user_id, sid, fresh=NO_TICKET)
    assert _err(exc) == "AUTH_STEP_UP_REQUIRED"
    new_codes = svc.regenerate_recovery_codes(user_id, sid, fresh=ticket_for(auth, user_id))
    assert len(new_codes) == policy.RECOVERY_CODE_COUNT and set(new_codes).isdisjoint(codes)
    with pytest.raises(ToukaException):
        svc.recover(user_id, sid, current_password=PW, code=codes[0])


def test_disable_needs_a_fresh_ticket_and_clears_everything_at_once(auth, svc, clock):
    user_id, sid, secret, _ = _enroll(auth, svc, clock)
    _, other_sid = _login(auth, "owner@test.com")
    clock.tick(30)
    ticket = svc.verify(user_id, other_sid, code=_code(secret, clock), digest=DIGEST).ticket
    with pytest.raises(ToukaException) as exc:
        svc.disable(user_id, sid, fresh=NO_TICKET)
    assert _err(exc) == "AUTH_STEP_UP_REQUIRED"
    svc.disable(user_id, sid, fresh=ticket_for(auth, user_id))
    user = _user(auth, user_id)
    assert not is_step_up_enrolled(user)
    assert user.step_up.recovery_code_hashes == []
    assert user.step_up.pending_totp is None
    assert user.step_up.disabled_at == clock.now and user.step_up.enabled_at is None
    assert all(s.verified_at is None and s.fresh_ticket is None for s in user.refresh_sessions)
    assert svc.consume_fresh_ticket(user_id, other_sid, ticket=ticket, digest=DIGEST) is None


# ── 和登入狀態的關係 ─────────────────────────────────────────────────


def test_refresh_keeps_verified_at_new_login_starts_unverified(auth, svc, clock):
    auth.create_user("a@test.com", PW)
    tokens = auth.authenticate_user("a@test.com", PW)
    user_id, sid = auth.get_user_by_email("a@test.com").id, _sid(tokens)
    start = svc.begin_totp(user_id, sid, current_password=PW, fresh=NO_TICKET)
    svc.confirm_totp(
        user_id, sid, pending_token=start.pending_token, code=_code(start.secret_base32, clock)
    )
    verified = _session(auth, user_id, sid).verified_at
    clock.tick(60)
    rotated = auth.refresh_access_token(tokens["refresh_token"])
    assert _sid(rotated) == sid
    assert _session(auth, user_id, sid).verified_at == verified
    _, new_sid = _login(auth, "a@test.com")
    assert _session(auth, user_id, new_sid).verified_at is None


def test_logout_everywhere_removes_verification(auth, svc, clock):
    auth.create_user("a@test.com", PW)
    tokens = auth.authenticate_user("a@test.com", PW)
    user_id, sid = auth.get_user_by_email("a@test.com").id, _sid(tokens)
    start = svc.begin_totp(user_id, sid, current_password=PW, fresh=NO_TICKET)
    svc.confirm_totp(
        user_id, sid, pending_token=start.pending_token, code=_code(start.secret_base32, clock)
    )
    auth.logout_with_refresh_token(tokens["refresh_token"], everywhere=True)
    assert _user(auth, user_id).refresh_sessions == []
    with pytest.raises(ToukaException) as exc:
        svc.verify(user_id, sid, code=_code(start.secret_base32, clock, 1), digest=None)
    assert _err(exc) == "AUTH_INVALID_TOKEN"


def test_reuse_detection_removes_verification(auth, svc, clock):
    auth.create_user("a@test.com", PW)
    tokens = auth.authenticate_user("a@test.com", PW)
    user_id, sid = auth.get_user_by_email("a@test.com").id, _sid(tokens)
    start = svc.begin_totp(user_id, sid, current_password=PW, fresh=NO_TICKET)
    svc.confirm_totp(
        user_id, sid, pending_token=start.pending_token, code=_code(start.secret_base32, clock)
    )
    assert _session(auth, user_id, sid).verified_at is not None
    auth.refresh_access_token(tokens["refresh_token"])
    clock.tick(auth_module.AUTH_REFRESH_GRACE_PERIOD_SEC + 1)
    with pytest.raises(ToukaException):
        auth.refresh_access_token(tokens["refresh_token"])  # 換掉的舊卡又被拿來用
    assert _user(auth, user_id).refresh_sessions == []


def test_admin_password_change_removes_verification(auth, svc, clock):
    user_id, sid, _, _ = _enroll(auth, svc, clock)
    assert _session(auth, user_id, sid).verified_at is not None
    UserService(auth).admin_update_user(user_id, {"password": "AnotherPass123!"}, actor_id=user_id)
    assert _user(auth, user_id).refresh_sessions == []


def test_password_changed_outside_the_lock_voids_begin(auth, svc, clock, monkeypatch):
    auth.create_user("a@test.com", PW)
    user_id, sid = _login(auth, "a@test.com")
    real_verify = AuthService.verify_password

    def verify_then_change(self, plain, hashed):
        ok = real_verify(self, plain, hashed)

        def _change(users):
            for u in users:
                if u.id == user_id:
                    u.hashed_password = self.hash_password("AnotherPass123!")

        self._atomic_users_write(_change)
        return ok

    monkeypatch.setattr(AuthService, "verify_password", verify_then_change)
    with pytest.raises(ToukaException) as exc:
        svc.begin_totp(user_id, sid, current_password=PW, fresh=NO_TICKET)
    assert _err(exc) == "AUTH_REAUTH_FAILED"
    assert _user(auth, user_id).step_up.pending_totp is None


def test_status_reports_without_secrets(auth, svc, clock):
    user_id, sid, _, codes = _enroll(auth, svc, clock)
    clock.tick(42)
    status = svc.status(user_id, sid)
    assert status.enrolled and status.totp
    assert status.recovery_codes_left == len(codes)
    assert status.verified_at_age_sec == 42
    assert status.retry_after_sec == 0
