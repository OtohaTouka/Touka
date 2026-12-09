"""本人驗證服務（ADR-0352）：TOTP 登記與核對、恢復碼、暫停、關閉、當下驗證的單次票。

所有寫入都經 ``AuthService._atomic_users_write``（禁令 21），驗證時間存在每處的
``RefreshSession``，關閉時才能在同一次寫入裡清乾淨。密碼核對（bcrypt）在鎖外做，鎖內再比對
密碼雜湊有沒有變（照 ``authenticate_user``）。判斷不過時先把失敗次數寫回，寫完才丟錯誤。

讀 users.json 出錯一律往外丟（拒絕）；這裡沒有「讀不到就當作沒登記」的函式。
"""

from __future__ import annotations

import hmac
import logging
import threading
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING

from src.core.exceptions import ErrorCode, ToukaException
from src.core.security import AuthSecretManager
from src.models.step_up import (
    FreshTicket,
    PendingTotp,
    StepUpStatus,
    StepUpVerifyResult,
    TotpConfirmResult,
    TotpCredential,
    TotpEnrollmentStart,
)
from src.services.auth_service import AuthService
from src.utils import step_up_policy as policy
from src.utils.time_utils import get_current_epoch
from src.utils.totp import generate_secret, match_counter, otpauth_uri

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable

    from src.models.step_up import PendingPurpose
    from src.models.user import RefreshSession, User

logger = logging.getLogger(__name__)

# 經 Touka 的還原正在跑：這段時間 users.json 可能已被蓋回，一律當作沒驗證（ADR-0352）。
# 行程中斷時旗標跟著消失，那時靠還原腳本解出 users.json 當下就清掉的那一道。
_restore_running = threading.Event()


def mark_restore_running() -> None:
    """經 Touka 的還原開始跑子程序前呼叫。"""
    _restore_running.set()


def clear_restore_running() -> None:
    """還原失敗、行程繼續服務時呼叫（成功會重啟行程）。"""
    _restore_running.clear()


def restore_running() -> bool:
    """經 Touka 的還原正在跑。"""
    return _restore_running.is_set()


@dataclass(frozen=True)
class FreshVerification:
    """``require_fresh_verification`` 的結果：這個請求有沒有用掉一張當下驗證的票。"""

    consumed: bool


def is_step_up_enrolled(user: User) -> bool:
    """這個帳號打開了本人驗證（登記了至少一種方式）。"""
    return user.step_up.totp is not None


def any_user_enrolled(users: Iterable[User]) -> bool:
    """有任何使用者打開了本人驗證。"""
    return any(is_step_up_enrolled(u) for u in users)


def may_manage_user(actor: User | None, target: User) -> bool:
    """帳號之間：登記了的使用者，只有同樣登記了的人類能改（ADR-0352）。"""
    if not is_step_up_enrolled(target):
        return True
    return actor is not None and is_step_up_enrolled(actor)


_ENROLL_YOURSELF_FIRST = "Turn on your own step-up verification first."


def _actor(users: Iterable[User], actor_id: str | None) -> User | None:
    return next((u for u in users if actor_id is not None and u.id == actor_id), None)


def check_may_manage(users: Iterable[User], target: User, actor_id: str | None) -> None:
    """``may_manage_user`` 的拒絕版；找不到執行者（沒有、剛被刪）一律當作沒登記。"""
    if not may_manage_user(_actor(users, actor_id), target):
        raise ToukaException(
            ErrorCode.AUTH_PERMISSION_DENIED, detail_override=_ENROLL_YOURSELF_FIRST
        )


def check_global_change(users: list[User], actor_id: str | None) -> None:
    """影響所有人的動作（還原、換認證金鑰、寫 .env）：有任何人登記了，執行者自己也要登記。"""
    if not any_user_enrolled(users):
        return
    actor = _actor(users, actor_id)
    if actor is None or not is_step_up_enrolled(actor):
        raise ToukaException(
            ErrorCode.AUTH_PERMISSION_DENIED, detail_override=_ENROLL_YOURSELF_FIRST
        )


@dataclass(frozen=True)
class FreshRequest:
    """當下驗證要看的請求欄位（``require_fresh_verification`` 從 Request 取出）。

    ``principal`` 是 Bearer 的（``sub``, ``sid``），沒有卡或卡不對時是 ``None``。
    ``agent_header`` 是 X-Agent-ID 標頭的原字串，只拿來算摘要，不是身分。
    """

    principal: tuple[str, str | None] | None
    method: str
    path: str
    query: str
    agent_header: str | None
    content_type: str | None
    ticket: str | None


def _fresh_required(digest: str | None) -> ToukaException:
    return ToukaException(
        ErrorCode.AUTH_STEP_UP_REQUIRED, step_up={"level": "fresh", "digest": digest}
    )


async def check_fresh_request(
    request: FreshRequest, read_body: Callable[[], Awaitable[bytes]]
) -> FreshVerification:
    """當下驗證的判斷（ADR-0352）；``authorization_gateway.require_fresh_verification`` 的內容.

    人看 Bearer 的 ``sub``（admin 用 X-Agent-ID 代打時仍是 admin 自己那處）。沒有人類（代理卡）
    時，有任何人打開了就拒絕。沒有 ``sid`` 的舊卡回 401 讓前端續期換新卡。表單請求拒絕（FastAPI
    已先讀走內容，算不出摘要）。不通過回 403 ``AUTH_STEP_UP_REQUIRED``，附伺服器算好的摘要。
    讀 users.json 出錯一律往外丟（拒絕）。
    """
    users = AuthService().get_all_users()
    anyone_enrolled = any_user_enrolled(users)
    if anyone_enrolled and restore_running():
        raise ToukaException(ErrorCode.AUTH_STEP_UP_UNAVAILABLE)
    principal = request.principal
    user = _actor(users, principal[0] if principal is not None else None)
    if user is None:
        if anyone_enrolled:
            raise _fresh_required(None)
        return FreshVerification(consumed=False)
    if not is_step_up_enrolled(user):
        return FreshVerification(consumed=False)
    sid = principal[1] if principal is not None else None
    if sid is None:
        raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN)
    if policy.is_form_content_type(request.content_type):
        raise ToukaException(ErrorCode.VALIDATION_ERROR)
    try:
        body = await read_body()
    except RuntimeError:
        raise ToukaException(ErrorCode.VALIDATION_ERROR) from None
    digest = policy.request_digest(
        method=request.method,
        path=request.path,
        query=request.query,
        agent_id=request.agent_header,
        body=body,
    )
    ticket = request.ticket
    if ticket and StepUpService().consume_fresh_ticket(user.id, sid, ticket=ticket, digest=digest):
        return FreshVerification(consumed=True)
    raise _fresh_required(digest)


class _Outcome(Enum):
    OK = "ok"
    INVALID_SESSION = "invalid_session"
    LOCKED = "locked"
    REAUTH_FAILED = "reauth_failed"
    FAILED = "failed"
    REQUIRED = "required"
    UNAVAILABLE = "unavailable"


@dataclass
class _Result:
    outcome: _Outcome = _Outcome.INVALID_SESSION
    retry_after: int = 0
    start: TotpEnrollmentStart | None = None
    confirm: TotpConfirmResult | None = None
    verify: StepUpVerifyResult | None = None
    codes: list[str] = field(default_factory=list)
    consumed: bool = False


_OUTCOME_ERRORS = {
    _Outcome.INVALID_SESSION: ErrorCode.AUTH_INVALID_TOKEN,
    _Outcome.REAUTH_FAILED: ErrorCode.AUTH_REAUTH_FAILED,
    _Outcome.FAILED: ErrorCode.AUTH_STEP_UP_FAILED,
    _Outcome.REQUIRED: ErrorCode.AUTH_STEP_UP_REQUIRED,
    _Outcome.UNAVAILABLE: ErrorCode.AUTH_STEP_UP_UNAVAILABLE,
}


def _raise_for(result: _Result) -> None:
    if result.outcome is _Outcome.OK:
        return
    if result.outcome is _Outcome.LOCKED:
        raise ToukaException(ErrorCode.AUTH_STEP_UP_LOCKED, retry_after=result.retry_after)
    raise ToukaException(_OUTCOME_ERRORS[result.outcome])


def _now() -> int:
    return int(get_current_epoch())


def _find(users: list[User], user_id: str, sid: str) -> tuple[User, RefreshSession] | None:
    user = next((u for u in users if u.id == user_id), None)
    if user is None or not user.is_active:
        return None
    session = next((s for s in user.refresh_sessions if s.sid == sid), None)
    return None if session is None else (user, session)


def _session_retry_after(session: RefreshSession, now: int) -> int:
    return policy.lock_remaining(session.step_up_locked_at, session.step_up_lock_sec, now)


def _account_retry_after(user: User, now: int) -> int:
    return policy.lock_remaining(user.step_up.locked_at, user.step_up.lock_sec, now)


def _record_session_failure(session: RefreshSession, now: int) -> None:
    session.step_up_failures += 1
    lock = policy.next_lock_sec(
        session.step_up_failures,
        threshold=policy.SESSION_FAILURE_THRESHOLD,
        base=policy.SESSION_LOCK_BASE_SEC,
        maximum=policy.SESSION_LOCK_MAX_SEC,
    )
    if lock:
        session.step_up_locked_at, session.step_up_lock_sec = now, lock


def _record_account_failure(user: User, now: int) -> None:
    state = user.step_up
    if policy.window_expired(state.failure_window_start, now, policy.ACCOUNT_FAILURE_WINDOW_SEC):
        state.failure_window_start, state.failures = now, 0
    state.failures += 1
    lock = policy.next_lock_sec(
        state.failures,
        threshold=policy.ACCOUNT_FAILURE_THRESHOLD,
        base=policy.ACCOUNT_LOCK_BASE_SEC,
        maximum=policy.ACCOUNT_LOCK_MAX_SEC,
    )
    if lock:
        state.locked_at, state.lock_sec = now, lock


def _reset_session_failures(session: RefreshSession) -> None:
    session.step_up_failures = 0
    session.step_up_locked_at, session.step_up_lock_sec = None, 0


def _reset_account_failures(user: User) -> None:
    state = user.step_up
    state.failures, state.failure_window_start = 0, None
    state.locked_at, state.lock_sec = None, 0


def _clear_verification(user: User, *, keep: RefreshSession | None = None) -> None:
    """清掉每處的驗證時間與單次票（``keep`` 那處除外）。"""
    for session in user.refresh_sessions:
        if session is not keep:
            session.verified_at = None
            session.fresh_ticket = None


def _new_pending(
    user: User, sid: str, purpose: PendingPurpose, now: int
) -> TotpEnrollmentStart:
    secret = generate_secret()
    token = policy.new_token()
    user.step_up.pending_totp = PendingTotp(
        secret_sealed=policy.seal_secret(AuthSecretManager.get_secret(), user.id, secret),
        sid=sid,
        purpose=purpose,
        issued_at=now,
        token_hash=policy.token_hash(token),
    )
    return TotpEnrollmentStart(
        secret_base32=secret,
        otpauth_uri=otpauth_uri(secret, user.email),
        pending_token=token,
        expires_in=policy.PENDING_TOTP_TTL_SEC,
    )


def _new_recovery_codes(user: User) -> list[str]:
    codes = policy.generate_recovery_codes()
    user.step_up.recovery_code_hashes = [
        AuthService.hash_recovery_code(user.id, policy.normalize_recovery_code(code) or "")
        for code in codes
    ]
    return codes


def _purpose_still_holds(user: User, purpose: PendingPurpose) -> bool:
    enrolled = is_step_up_enrolled(user)
    return not enrolled if purpose == "enable" else enrolled


class StepUpService:
    """本人驗證的流程；``auth_service`` 可注入（測試用沙盒 users.json）。"""

    def __init__(self, auth_service: AuthService | None = None) -> None:
        self.auth = auth_service or AuthService()

    def _write(self, mutate: Callable[[list[User], _Result], None]) -> _Result:
        """在 users.json 的鎖裡跑 ``mutate``，回傳它填好的結果（判斷不過時也照樣寫回失敗次數）。"""
        result = _Result()
        self.auth._atomic_users_write(lambda users: mutate(users, result))  # noqa: SLF001
        return result

    # ── 狀態 ─────────────────────────────────────────────────────────

    def status(self, user_id: str, sid: str) -> StepUpStatus:
        """這個帳號與這處的狀態（不含秘密）；這處不存在回 401。"""
        now = _now()
        found = _find(self.auth.get_all_users(), user_id, sid)
        if found is None:
            raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN)
        user, session = found
        verified = session.verified_at
        age = now - verified if verified is not None and now >= verified else None
        return StepUpStatus(
            enrolled=is_step_up_enrolled(user),
            totp=user.step_up.totp is not None,
            recovery_codes_left=len(user.step_up.recovery_code_hashes),
            verified_at_age_sec=age,
            retry_after_sec=max(
                _session_retry_after(session, now), _account_retry_after(user, now)
            ),
        )

    # ── 開始登記 ─────────────────────────────────────────────────────

    def begin_totp(
        self, user_id: str, sid: str, *, current_password: str | None, fresh_consumed: bool
    ) -> TotpEnrollmentStart:
        """關閉的帳號要密碼（``enable``）；已登記的要當下驗證過的票（``replace``，換手機）。"""
        snapshot = self.auth.get_user_by_id(user_id)
        if snapshot is None:
            raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN)
        enabling = not is_step_up_enrolled(snapshot)
        if enabling and not AuthSecretManager.is_persistent():
            raise ToukaException(ErrorCode.AUTH_STEP_UP_UNAVAILABLE)
        password_ok = bool(current_password) and self.auth.verify_password(
            current_password or "", snapshot.hashed_password
        )
        pw_snapshot = snapshot.hashed_password

        def _mutate(users: list[User], result: _Result) -> None:
            now = _now()
            found = _find(users, user_id, sid)
            if found is None:
                return
            user, session = found
            if is_step_up_enrolled(user):
                if not fresh_consumed:
                    result.outcome = _Outcome.REQUIRED
                    return
                purpose: PendingPurpose = "replace"
            else:
                retry = _session_retry_after(session, now)
                if retry:
                    result.outcome, result.retry_after = _Outcome.LOCKED, retry
                    return
                if not password_ok or user.hashed_password != pw_snapshot:
                    _record_session_failure(session, now)
                    result.outcome = _Outcome.REAUTH_FAILED
                    return
                purpose = "enable"
            result.start = _new_pending(user, sid, purpose, now)
            result.outcome = _Outcome.OK

        result = self._write(_mutate)
        _raise_for(result)
        logger.warning("AUDIT: user %s started TOTP enrollment", user_id)
        if result.start is None:
            raise ToukaException(ErrorCode.SYSTEM_ERROR)
        return result.start

    # ── 確認登記 ─────────────────────────────────────────────────────

    def confirm_totp(
        self, user_id: str, sid: str, *, pending_token: str, code: str
    ) -> TotpConfirmResult:
        """要登記憑證；憑證不對不算任何失敗，碼錯也不算（持有憑證的人本來就知道秘密）。"""

        def _mutate(users: list[User], result: _Result) -> None:
            now = _now()
            found = _find(users, user_id, sid)
            if found is None:
                return
            user, session = found
            pending = user.step_up.pending_totp
            result.outcome = _Outcome.FAILED
            if (
                pending is None
                or pending.sid != sid
                or not policy.within_ttl(pending.issued_at, now, policy.PENDING_TOTP_TTL_SEC)
                or not policy.token_matches(pending_token, pending.token_hash)
            ):
                return
            if not _purpose_still_holds(user, pending.purpose):
                user.step_up.pending_totp = None
                return
            key = AuthSecretManager.get_secret()
            secret = policy.open_secret(key, user.id, pending.secret_sealed)
            if secret is None:
                user.step_up.pending_totp = None
                result.outcome = _Outcome.UNAVAILABLE
                return
            counter = match_counter(secret, code, now)
            if counter is None:
                return
            self._apply_confirm(user, session, pending, counter, now, result)

        result = self._write(_mutate)
        _raise_for(result)
        if result.confirm is None:
            raise ToukaException(ErrorCode.SYSTEM_ERROR)
        logger.warning("AUDIT: user %s confirmed TOTP enrollment", user_id)
        return result.confirm

    @staticmethod
    def _apply_confirm(
        user: User,
        session: RefreshSession,
        pending: PendingTotp,
        counter: int,
        now: int,
        result: _Result,
    ) -> None:
        state = user.step_up
        state.totp = TotpCredential(
            secret_sealed=pending.secret_sealed, created_at=now, last_counter=counter
        )
        state.pending_totp = None
        codes: list[str] | None = None
        if pending.purpose in ("enable", "recovery"):
            codes = _new_recovery_codes(user)
        if pending.purpose == "enable":
            state.enabled_at, state.disabled_at = now, None
            _reset_account_failures(user)
        _clear_verification(user, keep=session)
        session.verified_at = now
        session.fresh_ticket = None
        _reset_session_failures(session)
        result.confirm = TotpConfirmResult(enrolled=True, verified_at=now, recovery_codes=codes)
        result.outcome = _Outcome.OK

    # ── 驗證 ─────────────────────────────────────────────────────────

    def verify(
        self, user_id: str, sid: str, *, code: str, digest: str | None
    ) -> StepUpVerifyResult:
        """核對 TOTP；成功設這處的驗證時間，帶摘要時另發一張單次票。"""

        def _mutate(users: list[User], result: _Result) -> None:
            now = _now()
            found = _find(users, user_id, sid)
            if found is None:
                return
            user, session = found
            totp = user.step_up.totp
            if totp is None or restore_running():
                result.outcome = _Outcome.UNAVAILABLE
                return
            retry = max(_session_retry_after(session, now), _account_retry_after(user, now))
            if retry:
                result.outcome, result.retry_after = _Outcome.LOCKED, retry
                return
            key = AuthSecretManager.get_secret()
            secret = policy.open_secret(key, user.id, totp.secret_sealed)
            if secret is None:
                result.outcome = _Outcome.UNAVAILABLE
                return
            counter = match_counter(secret, code, now)
            if counter is None or (totp.last_counter is not None and counter <= totp.last_counter):
                _record_session_failure(session, now)
                _record_account_failure(user, now)
                result.outcome = _Outcome.FAILED
                return
            totp.last_counter = counter
            session.verified_at = now
            _reset_session_failures(session)
            ticket = None
            if digest is not None:
                ticket = policy.new_token()
                session.fresh_ticket = FreshTicket(
                    ticket_hash=policy.token_hash(ticket), digest=digest, issued_at=now
                )
            result.verify = StepUpVerifyResult(verified_at=now, ticket=ticket)
            result.outcome = _Outcome.OK

        result = self._write(_mutate)
        if result.outcome is _Outcome.FAILED:
            logger.warning("AUDIT: user %s failed step-up verification", user_id)
        _raise_for(result)
        if result.verify is None:
            raise ToukaException(ErrorCode.SYSTEM_ERROR)
        return result.verify

    def consume_fresh_ticket(self, user_id: str, sid: str, *, ticket: str, digest: str) -> bool:
        """這處的票對得上這個摘要、還在期限內，就作廢並回 True（只能用一次）。"""

        def _mutate(users: list[User], result: _Result) -> None:
            now = _now()
            found = _find(users, user_id, sid)
            if found is None:
                return
            _, session = found
            stored = session.fresh_ticket
            if (
                stored is not None
                and policy.token_matches(ticket, stored.ticket_hash)
                and hmac.compare_digest(stored.digest, digest)
                and policy.within_ttl(stored.issued_at, now, policy.FRESH_TICKET_TTL_SEC)
            ):
                session.fresh_ticket = None
                result.consumed = True

        return self._write(_mutate).consumed

    # ── 恢復 ─────────────────────────────────────────────────────────

    def recover(
        self, user_id: str, sid: str, *, current_password: str, code: str
    ) -> TotpEnrollmentStart:
        """密碼＋恢復碼：不受暫停影響（只受這處的嘗試上限），成功後兩層歸零並直接開始重新登記。"""
        snapshot = self.auth.get_user_by_id(user_id)
        if snapshot is None:
            raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN)
        password_ok = self.auth.verify_password(current_password, snapshot.hashed_password)
        pw_snapshot = snapshot.hashed_password
        normalized = policy.normalize_recovery_code(code)
        code_hash = AuthService.hash_recovery_code(user_id, normalized) if normalized else None

        def _mutate(users: list[User], result: _Result) -> None:
            now = _now()
            found = _find(users, user_id, sid)
            if found is None:
                return
            user, session = found
            if restore_running():
                result.outcome = _Outcome.UNAVAILABLE
                return
            window_start = session.recovery_window_start
            if policy.window_expired(window_start, now, policy.RECOVERY_WINDOW_SEC):
                session.recovery_window_start, session.recovery_attempts = now, 0
            if session.recovery_attempts >= policy.RECOVERY_ATTEMPTS_PER_WINDOW:
                start = session.recovery_window_start or now
                result.outcome = _Outcome.LOCKED
                result.retry_after = max(1, start + policy.RECOVERY_WINDOW_SEC - now)
                return
            session.recovery_attempts += 1
            hashes = user.step_up.recovery_code_hashes
            matched = [
                h for h in hashes if code_hash is not None and hmac.compare_digest(h, code_hash)
            ]
            password_holds = password_ok and user.hashed_password == pw_snapshot
            if not (is_step_up_enrolled(user) and password_holds and matched):
                result.outcome = _Outcome.FAILED
                return
            user.step_up.recovery_code_hashes = [h for h in hashes if h not in matched]
            _clear_verification(user)
            _reset_account_failures(user)
            _reset_session_failures(session)
            session.recovery_attempts, session.recovery_window_start = 0, None
            result.start = _new_pending(user, sid, "recovery", now)
            result.outcome = _Outcome.OK

        result = self._write(_mutate)
        logger.warning(
            "AUDIT: user %s recovery attempt %s", user_id,
            "succeeded" if result.outcome is _Outcome.OK else "failed",
        )
        _raise_for(result)
        if result.start is None:
            raise ToukaException(ErrorCode.SYSTEM_ERROR)
        return result.start

    # ── 重發恢復碼、關閉 ─────────────────────────────────────────────

    def regenerate_recovery_codes(
        self, user_id: str, sid: str, *, fresh_consumed: bool
    ) -> list[str]:
        """重發 10 組恢復碼（舊的作廢）；要當下驗證過的票。"""

        def _mutate(users: list[User], result: _Result) -> None:
            found = _find(users, user_id, sid)
            if found is None:
                return
            user, _ = found
            if not is_step_up_enrolled(user):
                result.outcome = _Outcome.UNAVAILABLE
                return
            if not fresh_consumed:
                result.outcome = _Outcome.REQUIRED
                return
            result.codes = _new_recovery_codes(user)
            result.outcome = _Outcome.OK

        result = self._write(_mutate)
        _raise_for(result)
        logger.warning("AUDIT: user %s regenerated recovery codes", user_id)
        return result.codes

    def disable(self, user_id: str, sid: str, *, fresh_consumed: bool) -> None:
        """移除最後一個驗證方式＝關閉：同一次寫入清掉方式、恢復碼、每處的驗證時間與票。"""

        def _mutate(users: list[User], result: _Result) -> None:
            now = _now()
            found = _find(users, user_id, sid)
            if found is None:
                return
            user, _ = found
            if not is_step_up_enrolled(user):
                result.outcome = _Outcome.UNAVAILABLE
                return
            if not fresh_consumed:
                result.outcome = _Outcome.REQUIRED
                return
            state = user.step_up
            state.totp = None
            state.pending_totp = None
            state.recovery_code_hashes = []
            state.enabled_at, state.disabled_at = None, now
            _reset_account_failures(user)
            _clear_verification(user)
            result.outcome = _Outcome.OK

        result = self._write(_mutate)
        _raise_for(result)
        logger.warning("AUDIT: user %s turned off step-up verification", user_id)
