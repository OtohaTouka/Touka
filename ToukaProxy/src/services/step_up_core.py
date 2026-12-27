"""本人驗證服務共用的內部函式（ADR-0352）：寫入、找那一處、失敗與暫停、方式組合改變的失效規則.

``step_up_service``（TOTP 與共通流程）、``step_up_webauthn_service``（通行密鑰與重新確認）、
``step_up_reset_service``（管理員重設）共用；其他模組不直接用。

名詞（ADR-0352 決定 13）：
- 已登記：有 TOTP 或至少一把通行密鑰，不論要不要重新確認。帳號之間的規則與當下驗證的閘道看這個。
- 能用的：不用重新確認，而且帳號沒有恢復進行中。只有能用的方式能驗證、能發票。
- 恢復進行中：有 ``recovery`` 用途、還沒過期的登記。
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any

from src.core.exceptions import ErrorCode, ToukaException
from src.models.step_up import FreshTicket, StepUpVerifyResult
from src.services.auth_service import AuthService
from src.utils import step_up_policy as policy
from src.utils.time_utils import get_current_epoch

if TYPE_CHECKING:
    from collections.abc import Callable

    from src.models.step_up import PendingPurpose, TotpCredential, WebAuthnCredential
    from src.models.user import RefreshSession, User


@dataclass(frozen=True)
class FreshVerification:
    """``require_fresh_verification`` 的結果：有沒有用掉一張票，以及那張票發出時的方式版本."""

    consumed: bool
    epoch: int | None = None


class Outcome(Enum):
    """一次寫入的結果；不是 OK 時由 ``raise_for`` 轉成錯誤碼."""

    OK = "ok"
    INVALID_SESSION = "invalid_session"
    LOCKED = "locked"
    REAUTH_FAILED = "reauth_failed"
    FAILED = "failed"
    REQUIRED = "required"
    UNAVAILABLE = "unavailable"


@dataclass
class Result:
    """``mutate`` 填的結果；``value`` 是成功時要回給呼叫端的東西."""

    outcome: Outcome = Outcome.INVALID_SESSION
    retry_after: int = 0
    value: Any = None
    codes: list[str] = field(default_factory=list)
    epoch: int | None = None


_OUTCOME_ERRORS = {
    Outcome.INVALID_SESSION: ErrorCode.AUTH_INVALID_TOKEN,
    Outcome.REAUTH_FAILED: ErrorCode.AUTH_REAUTH_FAILED,
    Outcome.FAILED: ErrorCode.AUTH_STEP_UP_FAILED,
    Outcome.REQUIRED: ErrorCode.AUTH_STEP_UP_REQUIRED,
    Outcome.UNAVAILABLE: ErrorCode.AUTH_STEP_UP_UNAVAILABLE,
}


def raise_for(result: Result) -> None:
    """結果不是 OK 就丟對應的錯誤."""
    if result.outcome is Outcome.OK:
        return
    if result.outcome is Outcome.LOCKED:
        raise ToukaException(ErrorCode.AUTH_STEP_UP_LOCKED, retry_after=result.retry_after)
    raise ToukaException(_OUTCOME_ERRORS[result.outcome])


def value_or_error(result: Result) -> Any:
    """``raise_for`` 之後取值；OK 卻沒有值是程式錯誤."""
    raise_for(result)
    if result.value is None:
        raise ToukaException(ErrorCode.SYSTEM_ERROR)
    return result.value


def write(auth: AuthService, mutate: Callable[[list[User], Result], None]) -> Result:
    """在 users.json 的鎖裡跑 ``mutate``（判斷不過時也照樣寫回失敗次數與清掉的一次性東西）.

    什麼都沒改就不寫：被拒的請求（沒打開、票不對、找不到那一處）不會每次都重寫 users.json。
    """
    result = Result()
    auth._atomic_users_write(  # noqa: SLF001
        lambda users: mutate(users, result), skip_unchanged=True
    )
    return result


def current_time() -> int:
    """現在的 epoch 秒."""
    return int(get_current_epoch())


def find(users: list[User], user_id: str, sid: str) -> tuple[User, RefreshSession] | None:
    """這個帳號（要是啟用中的）與這一處；找不到回 ``None``."""
    user = next((u for u in users if u.id == user_id), None)
    if user is None or not user.is_active:
        return None
    session = next((s for s in user.refresh_sessions if s.sid == sid), None)
    return None if session is None else (user, session)


# ── 失敗與暫停 ───────────────────────────────────────────────────────


def session_retry_after(session: RefreshSession, at: int) -> int:
    """這處還要暫停幾秒."""
    return policy.lock_remaining(session.step_up_locked_at, session.step_up_lock_sec, at)


def account_retry_after(user: User, at: int) -> int:
    """帳號層還要暫停幾秒."""
    return policy.lock_remaining(user.step_up.locked_at, user.step_up.lock_sec, at)


def record_session_failure(session: RefreshSession, at: int) -> None:
    """這處失敗一次；到門檻就暫停."""
    session.step_up_failures += 1
    lock = policy.next_lock_sec(
        session.step_up_failures,
        threshold=policy.SESSION_FAILURE_THRESHOLD,
        base=policy.SESSION_LOCK_BASE_SEC,
        maximum=policy.SESSION_LOCK_MAX_SEC,
    )
    if lock:
        session.step_up_locked_at, session.step_up_lock_sec = at, lock


def record_account_failure(user: User, at: int) -> None:
    """帳號層失敗一次（24 小時窗）；到門檻就暫停."""
    state = user.step_up
    if policy.window_expired(state.failure_window_start, at, policy.ACCOUNT_FAILURE_WINDOW_SEC):
        state.failure_window_start, state.failures = at, 0
    state.failures += 1
    lock = policy.next_lock_sec(
        state.failures,
        threshold=policy.ACCOUNT_FAILURE_THRESHOLD,
        base=policy.ACCOUNT_LOCK_BASE_SEC,
        maximum=policy.ACCOUNT_LOCK_MAX_SEC,
    )
    if lock:
        state.locked_at, state.lock_sec = at, lock


def reset_session_failures(session: RefreshSession) -> None:
    """這處失敗歸零."""
    session.step_up_failures = 0
    session.step_up_locked_at, session.step_up_lock_sec = None, 0


def reset_account_failures(user: User) -> None:
    """帳號層失敗歸零."""
    state = user.step_up
    state.failures, state.failure_window_start = 0, None
    state.locked_at, state.lock_sec = None, 0


def check_password(
    session: RefreshSession, user: User, *, password_ok: bool, pw_snapshot: str, result: Result
) -> bool:
    """鎖外核對過的密碼在鎖內確認雜湊沒變.

    這處暫停中或密碼錯就填好結果回 False（錯了算這處失敗）。
    """
    at = current_time()
    retry = session_retry_after(session, at)
    if retry:
        result.outcome, result.retry_after = Outcome.LOCKED, retry
        return False
    if not password_ok or user.hashed_password != pw_snapshot:
        record_session_failure(session, at)
        result.outcome = Outcome.REAUTH_FAILED
        return False
    return True


# ── 已登記、能用的、恢復進行中 ───────────────────────────────────────


def is_step_up_enrolled(user: User) -> bool:
    """這個帳號打開了本人驗證（有 TOTP 或至少一把通行密鑰，含待確認的）."""
    return user.step_up.totp is not None or bool(user.step_up.webauthn)


def recovery_until(user: User, at: int) -> int | None:
    """恢復進行中到什麼時候；不在恢復中回 ``None``."""
    ends = [
        pending.issued_at + policy.RECOVERY_PENDING_TTL_SEC
        for pending in (user.step_up.pending_totp, user.step_up.pending_webauthn)
        if pending is not None
        and pending.purpose == "recovery"
        and policy.within_ttl(pending.issued_at, at, policy.RECOVERY_PENDING_TTL_SEC)
    ]
    return max(ends) if ends else None


def usable_totp(user: User, at: int) -> TotpCredential | None:
    """能用的 TOTP；待確認或恢復進行中回 ``None``."""
    totp = user.step_up.totp
    if totp is None or totp.needs_reconfirm or recovery_until(user, at) is not None:
        return None
    return totp


def usable_keys(user: User, at: int) -> list[WebAuthnCredential]:
    """能用的通行密鑰."""
    if recovery_until(user, at) is not None:
        return []
    return [key for key in user.step_up.webauthn if not key.needs_reconfirm]


def has_usable(user: User, at: int) -> bool:
    """有沒有能用的方式."""
    return usable_totp(user, at) is not None or bool(usable_keys(user, at))


def can_enable(user: User) -> bool:
    """能不能從關閉打開本人驗證（ADR-0352 PR 2a D3-7）.

    PR 2c 合併前一律不行（``STEP_UP_ENROLLMENT_OPEN``，呼叫時才讀）；執行者不能是暫時密碼。
    系統還沒認領時只有暫時密碼的帳號，所以這一條也擋住了「還沒認領」。
    """
    return policy.STEP_UP_ENROLLMENT_OPEN and not user.is_temp_password


def fresh_holds(fresh: FreshVerification, user: User) -> bool:
    """用掉了票，而且那張票發出後方式組合沒變."""
    return fresh.consumed and fresh.epoch == user.step_up.methods_epoch


def purpose_holds(user: User, purpose: PendingPurpose, *, totp: bool) -> bool:
    """確認登記時用途是否仍成立（``totp`` 說登記的是哪一種）."""
    state = user.step_up
    enrolled = is_step_up_enrolled(user)
    if purpose == "enable":
        return not enrolled
    if purpose == "replace":
        return state.totp is not None
    if purpose == "add":
        room = state.totp is None if totp else len(state.webauthn) < policy.WEBAUTHN_MAX_CREDENTIALS
        return enrolled and room
    return enrolled


# ── 失效規則 ─────────────────────────────────────────────────────────


def clear_session(session: RefreshSession) -> None:
    """清掉一處的驗證時間、票、驗證用的 challenge 與重新確認的登記."""
    session.verified_at = None
    session.fresh_ticket = None
    session.webauthn_challenge = None
    session.pending_reconfirm = None


def methods_changed(user: User, keep: RefreshSession | None = None) -> None:
    """方式組合改變（ADR-0352 失效規則表）：版本加一、清掉兩種登記與每處的驗證狀態.

    ``keep`` 那處保留驗證時間（還要繼續操作），其他東西照樣清。
    """
    state = user.step_up
    state.methods_epoch += 1
    state.pending_totp = None
    state.pending_webauthn = None
    for session in user.refresh_sessions:
        verified = session.verified_at
        clear_session(session)
        if session is keep:
            session.verified_at = verified


def turn_off(user: User, at: int) -> None:
    """關閉本人驗證：同一次寫入清掉所有方式、恢復碼、登記、每處（含這處）的驗證狀態與帳號層暫停."""
    state = user.step_up
    state.totp = None
    state.webauthn = []
    state.recovery_code_hashes = []
    state.recovery_codes_issued_at = None
    state.enabled_at, state.disabled_at = None, at
    reset_account_failures(user)
    methods_changed(user)


def remove_or_turn_off(user: User, session: RefreshSession, at: int) -> None:
    """移除一種方式或一把之後：沒有能用的方式就等於關閉，否則照失效規則（這處保留驗證時間）."""
    if has_usable(user, at):
        methods_changed(user, keep=session)
    else:
        turn_off(user, at)


def new_recovery_codes(user: User, at: int) -> list[str]:
    """發 10 組新的恢復碼（舊的作廢），只存雜湊."""
    codes = policy.generate_recovery_codes()
    user.step_up.recovery_code_hashes = [
        AuthService.hash_recovery_code(user.id, policy.normalize_recovery_code(code) or "")
        for code in codes
    ]
    user.step_up.recovery_codes_issued_at = at
    return codes


def finish_enrollment(
    user: User, session: RefreshSession, purpose: PendingPurpose, at: int
) -> list[str] | None:
    """新方式已放進帳號之後：照失效規則處理，這處設成剛驗證；打開或恢復時回新的恢復碼."""
    codes = new_recovery_codes(user, at) if purpose in ("enable", "recovery") else None
    if purpose == "enable":
        user.step_up.enabled_at, user.step_up.disabled_at = at, None
        reset_account_failures(user)
    methods_changed(user, keep=session)
    session.verified_at = at
    reset_session_failures(session)
    return codes


def grant(session: RefreshSession, at: int, digest: str | None, epoch: int) -> StepUpVerifyResult:
    """驗證通過：這處設驗證時間、失敗歸零；帶摘要時另發一張記著方式版本的單次票."""
    session.verified_at = at
    reset_session_failures(session)
    ticket = None
    if digest is not None:
        ticket = policy.new_token()
        session.fresh_ticket = FreshTicket(
            ticket_hash=policy.token_hash(ticket), digest=digest, issued_at=at, epoch=epoch
        )
    return StepUpVerifyResult(verified_at=at, ticket=ticket)


# ── 恢復（兩種方式共用的前半段） ─────────────────────────────────────


def recover(
    auth: AuthService,
    user_id: str,
    sid: str,
    *,
    current_password: str,
    code: str,
    restoring: bool,
    start: Callable[[User, str, int], Any],
) -> Result:
    """密碼＋恢復碼：不受暫停影響（只受這處的嘗試上限），成功後兩層歸零，用 ``start`` 開始重新登記.

    開始恢復照失效規則表：版本加一、清掉兩種登記與所有處（含這處）的驗證狀態，再存這次的登記。
    """
    snapshot = auth.get_user_by_id(user_id)
    if snapshot is None:
        raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN)
    password_ok = is_step_up_enrolled(snapshot) and auth.verify_password(
        current_password, snapshot.hashed_password
    )
    pw_snapshot = snapshot.hashed_password
    normalized = policy.normalize_recovery_code(code)
    code_hash = AuthService.hash_recovery_code(user_id, normalized) if normalized else None

    def _mutate(users: list[User], result: Result) -> None:
        at = current_time()
        found = find(users, user_id, sid)
        if found is None:
            return
        user, session = found
        if restoring:
            result.outcome = Outcome.UNAVAILABLE
            return
        if policy.window_expired(session.recovery_window_start, at, policy.RECOVERY_WINDOW_SEC):
            session.recovery_window_start, session.recovery_attempts = at, 0
        if session.recovery_attempts >= policy.RECOVERY_ATTEMPTS_PER_WINDOW:
            begun = session.recovery_window_start or at
            result.outcome = Outcome.LOCKED
            result.retry_after = max(1, begun + policy.RECOVERY_WINDOW_SEC - at)
            return
        session.recovery_attempts += 1
        hashes = user.step_up.recovery_code_hashes
        matched = [
            h for h in hashes if code_hash is not None and hmac.compare_digest(h, code_hash)
        ]
        password_holds = password_ok and user.hashed_password == pw_snapshot
        if not (is_step_up_enrolled(user) and password_holds and matched):
            result.outcome = Outcome.FAILED
            return
        user.step_up.recovery_code_hashes = [h for h in hashes if h not in matched]
        methods_changed(user)
        reset_account_failures(user)
        reset_session_failures(session)
        session.recovery_attempts, session.recovery_window_start = 0, None
        result.value = start(user, sid, at)
        result.outcome = Outcome.OK

    return write(auth, _mutate)
