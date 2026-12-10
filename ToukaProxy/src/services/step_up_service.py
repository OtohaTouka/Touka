"""本人驗證服務（ADR-0352）：TOTP 登記與核對、恢復碼、暫停、移除與關閉、當下驗證的單次票、狀態.

所有寫入都經 ``AuthService._atomic_users_write``（禁令 21），驗證時間存在每處的
``RefreshSession``，方式組合改變時才能在同一次寫入裡照失效規則清乾淨（``step_up_core``）。
密碼核對（bcrypt）在鎖外做，鎖內再比對密碼雜湊有沒有變（照 ``authenticate_user``）。
判斷不過時先把失敗次數寫回，寫完才丟錯誤。通行密鑰在 ``step_up_webauthn_service``。

讀 users.json 出錯一律往外丟（拒絕）；這裡沒有「讀不到就當作沒登記」的函式。

PR 2a 起也放驗證閘（``authorization_gateway.step_up_gate``）要的判斷：時間窗（``require_recent``）、
當下驗證（``require_fresh_now``）、有管理員登記後沒打開的帳號受限（``enrollment_blocks``，D6）。
"""

from __future__ import annotations

import hmac
import logging
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.core.exceptions import ErrorCode, ToukaException
from src.core.security import AuthSecretManager
from src.models.step_up import (
    PendingTotp,
    StepUpMethod,
    StepUpStatus,
    TotpConfirmResult,
    TotpCredential,
    TotpEnrollmentStart,
)
from src.services import step_up_core as core
from src.services.auth_service import AuthService
from src.services.step_up_core import FreshVerification, Outcome, is_step_up_enrolled
from src.utils import step_up_policy as policy
from src.utils.step_up_routes import StepUpLevel
from src.utils.totp import generate_secret, match_counter, otpauth_uri
from src.utils.ui_origin import UI_ORIGIN_POLICY

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable

    from src.models.step_up import FreshTicket, PendingPurpose, StepUpVerifyResult
    from src.models.user import User
    from src.services.step_up_core import Result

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


def any_user_enrolled(users: Iterable[User]) -> bool:
    """有任何使用者打開了本人驗證。"""
    return any(is_step_up_enrolled(u) for u in users)


def has_usable_method(user: User) -> bool:
    """現在有能用的方式：待確認的不算，恢復進行中都不算，沒登記也是 False（ADR-0353 決定 8）。"""
    return core.has_usable(user, core.current_time())


def any_admin_enrolled(users: Iterable[User]) -> bool:
    """有啟用中的管理員打開了本人驗證（PR 2a D6 的觸發條件；只剩待確認方式的也算）."""
    return any(u.role == "admin" and u.is_active and is_step_up_enrolled(u) for u in users)


def _actor(users: Iterable[User], actor_id: str | None) -> User | None:
    return next((u for u in users if actor_id is not None and u.id == actor_id), None)


def enroll_first() -> ToukaException:
    """沒打開本人驗證、要先打開才能做（1126，PR 2a D6）."""
    return ToukaException(ErrorCode.AUTH_STEP_UP_ENROLL_FIRST)


def enrollment_blocks(
    level: StepUpLevel, actor: User, users: Iterable[User], *, self_only: bool
) -> bool:
    """有管理員登記之後，沒打開本人驗證的執行者能不能做這個等級的事（PR 2a D6，Owner 第 203 項甲）.

    沒打開的管理員只能看與做保護動作（擋 ``ACTION``、``FRESH``）；沒打開的一般使用者擋
    ``FRESH``；「只影響自己」的路由不擋。執行者是 Bearer 那位使用者，不看 X-Agent-ID 換出的身分。
    """
    if self_only or is_step_up_enrolled(actor) or not any_admin_enrolled(users):
        return False
    if actor.role == "admin":
        return level in (StepUpLevel.ACTION, StepUpLevel.FRESH)
    return level is StepUpLevel.FRESH


def check_global_change(users: list[User], actor_id: str | None) -> None:
    """帳號之間的規則（ADR-0352 決定 9，PR 2a 改看管理員）：有管理員登記了，執行者自己也要登記.

    管理員對使用者的寫入（建立、修改、刪除）、還原、下載備份、換認證金鑰、寫 .env 都用它（在
    同一次原子寫入或原本的呼叫處；驗證閘是第一道，這是第二道）。找不到執行者一律拒絕（1126）。
    """
    if not any_admin_enrolled(users):
        return
    actor = _actor(users, actor_id)
    if actor is None or not is_step_up_enrolled(actor):
        raise enroll_first()


def refuse_first_install_card(users: Iterable[User]) -> None:
    """首裝卡在有人打開了本人驗證時拒絕（PR 2a D3-6；驗證閘用）."""
    if any_user_enrolled(users):
        raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN)


def require_recent(user: User, sid: str | None, level: StepUpLevel) -> None:
    """``VIEW``／``ACTION``：這處在時間窗內驗證過（PR 2a D2、D4、D10）.

    還原中回 409 ``AUTH_STEP_UP_UNAVAILABLE``；沒有 ``sid`` 的舊卡或這處已不在回 401（前端續期
    換卡）；超過時間窗回 403 ``AUTH_STEP_UP_REQUIRED``，``step_up.level`` 是 ``view`` 或
    ``action``。
    """
    if restore_running():
        raise ToukaException(ErrorCode.AUTH_STEP_UP_UNAVAILABLE)
    session = next((s for s in user.refresh_sessions if sid is not None and s.sid == sid), None)
    if session is None:
        raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN)
    window = policy.VIEW_WINDOW_SEC if level is StepUpLevel.VIEW else policy.ACTION_WINDOW_SEC
    if not policy.within_ttl(session.verified_at, core.current_time(), window):
        raise ToukaException(ErrorCode.AUTH_STEP_UP_REQUIRED, step_up={"level": level.value})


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
    context_headers: tuple[str | None, ...] = ()


def _fresh_required(digest: str | None) -> ToukaException:
    return ToukaException(
        ErrorCode.AUTH_STEP_UP_REQUIRED, step_up={"level": "fresh", "digest": digest}
    )


async def require_fresh_now(
    request: FreshRequest,
    read_body: Callable[[], Awaitable[bytes]],
    *,
    users: list[User] | None = None,
    self_only: bool = False,
) -> FreshVerification:
    """當下驗證的判斷（ADR-0352）；驗證閘、``require_fresh_verification`` 與端點裡的升級共用.

    人看 Bearer 的 ``sub``（admin 用 X-Agent-ID 代打時仍是 admin 自己那處）。沒有人類（代理卡）
    時，有管理員打開了就拒絕（和 D6 同一個觸發條件：公開註冊的一般帳號打開不影響別人）。
    沒打開的人照 D6 判斷（有管理員登記時可能回 1126；``self_only`` 不擋）。沒有 ``sid`` 的
    舊卡回 401 讓前端續期換新卡。表單請求拒絕（FastAPI 已先讀走內容，算不出摘要）。不通過回 403
    ``AUTH_STEP_UP_REQUIRED``，附伺服器算好的摘要。讀 users.json 出錯一律往外丟（拒絕）；
    驗證閘把它已讀到的 ``users`` 傳進來，同一個請求只讀一次。
    """
    users = users if users is not None else AuthService().get_all_users()
    anyone_enrolled = any_user_enrolled(users)
    if anyone_enrolled and restore_running():
        raise ToukaException(ErrorCode.AUTH_STEP_UP_UNAVAILABLE)
    principal = request.principal
    user = _actor(users, principal[0] if principal is not None else None)
    if user is None:
        if any_admin_enrolled(users):
            raise _fresh_required(None)
        return FreshVerification(consumed=False)
    if not is_step_up_enrolled(user):
        if enrollment_blocks(StepUpLevel.FRESH, user, users, self_only=self_only):
            raise enroll_first()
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
        user_id=user.id,
        sid=sid,
        method=request.method,
        path=request.path,
        query=request.query,
        agent_id=request.agent_header,
        body=body,
        context_headers=request.context_headers,
    )
    ticket = request.ticket
    # 先用這個請求已讀到的那份比對：對不上就不進寫入（亂填的票不會每次都重寫 users.json）
    if ticket and fresh_ticket_matches(users, user.id, sid, ticket=ticket, digest=digest):
        epoch = StepUpService().consume_fresh_ticket(user.id, sid, ticket=ticket, digest=digest)
        if epoch is not None:
            return FreshVerification(consumed=True, epoch=epoch)
    raise _fresh_required(digest)


def _ticket_valid(stored: FreshTicket | None, ticket: str, digest: str, at: int) -> bool:
    return (
        stored is not None
        and policy.token_matches(ticket, stored.ticket_hash)
        and hmac.compare_digest(stored.digest, digest)
        and policy.within_ttl(stored.issued_at, at, policy.FRESH_TICKET_TTL_SEC)
    )


def fresh_ticket_matches(
    users: list[User], user_id: str, sid: str, *, ticket: str, digest: str
) -> bool:
    """不寫檔的預查：這處的票在已讀到的那份裡對得上（作廢仍在鎖裡重驗）."""
    found = core.find(users, user_id, sid)
    if found is None:
        return False
    return _ticket_valid(found[1].fresh_ticket, ticket, digest, core.current_time())


def _new_pending(user: User, sid: str, purpose: PendingPurpose, at: int) -> TotpEnrollmentStart:
    secret = generate_secret()
    token = policy.new_token()
    user.step_up.pending_totp = PendingTotp(
        secret_sealed=policy.seal_secret(AuthSecretManager.get_secret(), user.id, secret),
        sid=sid,
        purpose=purpose,
        issued_at=at,
        token_hash=policy.token_hash(token),
        epoch=user.step_up.methods_epoch,
    )
    ttl = policy.RECOVERY_PENDING_TTL_SEC if purpose == "recovery" else policy.PENDING_TOTP_TTL_SEC
    return TotpEnrollmentStart(
        secret_base32=secret,
        otpauth_uri=otpauth_uri(secret, user.email),
        pending_token=token,
        expires_in=ttl,
    )


def _methods(user: User) -> list[StepUpMethod]:
    state = user.step_up
    found = []
    if state.totp is not None:
        found.append(StepUpMethod(
            type="totp", created_at=state.totp.created_at,
            needs_reconfirm=state.totp.needs_reconfirm,
        ))
    found.extend(
        StepUpMethod(
            type="webauthn", id=key.credential_id, name=key.name, created_at=key.created_at,
            last_used_at=key.last_used_at, backed_up=key.backed_up,
            needs_reconfirm=key.needs_reconfirm,
        )
        for key in state.webauthn
    )
    return found


class StepUpService:
    """本人驗證的流程；``auth_service`` 可注入（測試用沙盒 users.json）。"""

    def __init__(self, auth_service: AuthService | None = None) -> None:
        self.auth = auth_service or AuthService()

    # ── 狀態 ─────────────────────────────────────────────────────────

    def status(self, user_id: str, sid: str) -> StepUpStatus:
        """這個帳號與這處的狀態（不含秘密）；這處不存在回 401。"""
        at = core.current_time()
        found = core.find(self.auth.get_all_users(), user_id, sid)
        if found is None:
            raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN)
        user, session = found
        verified = session.verified_at
        age = at - verified if verified is not None and at >= verified else None
        return StepUpStatus(
            enrolled=is_step_up_enrolled(user),
            totp=user.step_up.totp is not None,
            recovery_codes_left=len(user.step_up.recovery_code_hashes),
            verified_at_age_sec=age,
            retry_after_sec=max(
                core.session_retry_after(session, at), core.account_retry_after(user, at)
            ),
            methods=_methods(user),
            usable=core.has_usable(user, at),
            recovery_in_progress_until=core.recovery_until(user, at),
            recovery_codes_issued_at=user.step_up.recovery_codes_issued_at,
            webauthn_origins=policy.webauthn_origins(UI_ORIGIN_POLICY),
            temp_password_pending=user.step_up.temp_password_set_at is not None,
        )

    # ── 開始登記 ─────────────────────────────────────────────────────

    def begin_totp(
        self, user_id: str, sid: str, *, current_password: str | None, fresh: FreshVerification
    ) -> TotpEnrollmentStart:
        """關閉的帳號要密碼（``enable``）；已登記的要票（有 TOTP 是 ``replace``，否則 ``add``）."""
        snapshot = self.auth.get_user_by_id(user_id)
        if snapshot is None:
            raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN)
        if not is_step_up_enrolled(snapshot) and not AuthSecretManager.is_persistent():
            raise ToukaException(ErrorCode.AUTH_STEP_UP_UNAVAILABLE)
        password_ok = bool(current_password) and self.auth.verify_password(
            current_password or "", snapshot.hashed_password
        )

        def _mutate(users: list[User], result: Result) -> None:
            at = core.current_time()
            found = core.find(users, user_id, sid)
            if found is None:
                return
            user, session = found
            if core.recovery_until(user, at) is not None:
                result.outcome = Outcome.UNAVAILABLE
                return
            if is_step_up_enrolled(user):
                if not core.fresh_holds(fresh, user):
                    result.outcome = Outcome.REQUIRED
                    return
                purpose: PendingPurpose = "replace" if user.step_up.totp is not None else "add"
            else:
                if not core.can_enable(user):
                    result.outcome = Outcome.UNAVAILABLE
                    return
                if not core.check_password(
                    session, user, password_ok=password_ok,
                    pw_snapshot=snapshot.hashed_password, result=result,
                ):
                    return
                purpose = "enable"
            result.value = _new_pending(user, sid, purpose, at)
            result.outcome = Outcome.OK

        start = core.value_or_error(core.write(self.auth, _mutate))
        logger.warning("AUDIT: user %s started TOTP enrollment", user_id)
        return start

    # ── 確認登記 ─────────────────────────────────────────────────────

    def confirm_totp(
        self, user_id: str, sid: str, *, pending_token: str, code: str
    ) -> TotpConfirmResult:
        """要登記憑證；憑證不對不算任何失敗，碼錯也不算（持有憑證的人本來就知道秘密）.

        ``recovery`` 不綁那一處（ADR-0352 R3-M2）：同一個帳號的任何一處加上登記憑證即可。
        """

        def _mutate(users: list[User], result: Result) -> None:
            at = core.current_time()
            found = core.find(users, user_id, sid)
            if found is None:
                return
            user, session = found
            state = user.step_up
            pending = state.pending_totp
            result.outcome = Outcome.FAILED
            if pending is None:
                return
            recovery = pending.purpose == "recovery"
            ttl = policy.RECOVERY_PENDING_TTL_SEC if recovery else policy.PENDING_TOTP_TTL_SEC
            if (
                (not recovery and pending.sid != sid)
                or not policy.within_ttl(pending.issued_at, at, ttl)
                or not policy.token_matches(pending_token, pending.token_hash)
            ):
                return
            if not core.purpose_holds(user, pending.purpose, totp=True) or (
                not recovery and pending.epoch != state.methods_epoch
            ):
                state.pending_totp = None
                return
            key = AuthSecretManager.get_secret()
            secret = policy.open_secret(key, user.id, pending.secret_sealed)
            if secret is None:
                state.pending_totp = None
                result.outcome = Outcome.UNAVAILABLE
                return
            counter = match_counter(secret, code, at)
            if counter is None:
                return
            state.totp = TotpCredential(
                secret_sealed=pending.secret_sealed, created_at=at, last_counter=counter
            )
            if recovery:
                state.webauthn = []
            codes = core.finish_enrollment(user, session, pending.purpose, at)
            result.value = TotpConfirmResult(enrolled=True, verified_at=at, recovery_codes=codes)
            result.outcome = Outcome.OK

        confirmed = core.value_or_error(core.write(self.auth, _mutate))
        logger.warning("AUDIT: user %s confirmed TOTP enrollment", user_id)
        return confirmed

    # ── 驗證 ─────────────────────────────────────────────────────────

    def verify(
        self, user_id: str, sid: str, *, code: str, digest: str | None
    ) -> StepUpVerifyResult:
        """核對 TOTP；成功設這處的驗證時間，帶摘要時另發一張單次票。"""

        def _mutate(users: list[User], result: Result) -> None:
            at = core.current_time()
            found = core.find(users, user_id, sid)
            if found is None:
                return
            user, session = found
            totp = core.usable_totp(user, at)
            if totp is None or restore_running():
                result.outcome = Outcome.UNAVAILABLE
                return
            retry = max(core.session_retry_after(session, at), core.account_retry_after(user, at))
            if retry:
                result.outcome, result.retry_after = Outcome.LOCKED, retry
                return
            key = AuthSecretManager.get_secret()
            secret = policy.open_secret(key, user.id, totp.secret_sealed)
            if secret is None:
                result.outcome = Outcome.UNAVAILABLE
                return
            counter = match_counter(secret, code, at)
            if counter is None or (totp.last_counter is not None and counter <= totp.last_counter):
                core.record_session_failure(session, at)
                core.record_account_failure(user, at)
                result.outcome = Outcome.FAILED
                return
            totp.last_counter = counter
            result.value = core.grant(session, at, digest, user.step_up.methods_epoch)
            result.outcome = Outcome.OK

        result = core.write(self.auth, _mutate)
        if result.outcome is Outcome.FAILED:
            logger.warning("AUDIT: user %s failed step-up verification", user_id)
        return core.value_or_error(result)

    def consume_fresh_ticket(
        self, user_id: str, sid: str, *, ticket: str, digest: str
    ) -> int | None:
        """這處的票對得上這個摘要、還在期限內，就作廢並回發票時的方式版本（只能用一次）。"""

        def _mutate(users: list[User], result: Result) -> None:
            found = core.find(users, user_id, sid)
            if found is None:
                return
            _, session = found
            stored = session.fresh_ticket
            if stored is not None and _ticket_valid(stored, ticket, digest, core.current_time()):
                session.fresh_ticket = None
                result.epoch = stored.epoch

        return core.write(self.auth, _mutate).epoch

    # ── 恢復 ─────────────────────────────────────────────────────────

    def recover(
        self, user_id: str, sid: str, *, current_password: str, code: str
    ) -> TotpEnrollmentStart:
        """密碼＋恢復碼，直接開始重新登記 TOTP（見 ``step_up_core.recover``）。"""
        result = core.recover(
            self.auth, user_id, sid, current_password=current_password, code=code,
            restoring=restore_running(),
            start=lambda user, pending_sid, at: _new_pending(user, pending_sid, "recovery", at),
        )
        logger.warning(
            "AUDIT: user %s recovery attempt %s", user_id,
            "succeeded" if result.outcome is Outcome.OK else "failed",
        )
        return core.value_or_error(result)

    # ── 重發恢復碼、移除、關閉 ───────────────────────────────────────

    def regenerate_recovery_codes(
        self, user_id: str, sid: str, *, fresh: FreshVerification
    ) -> list[str]:
        """重發 10 組恢復碼（舊的作廢）；要當下驗證過的票。"""

        def _mutate(users: list[User], result: Result) -> None:
            found = core.find(users, user_id, sid)
            if found is None:
                return
            user, _ = found
            if not is_step_up_enrolled(user):
                result.outcome = Outcome.UNAVAILABLE
                return
            if not core.fresh_holds(fresh, user):
                result.outcome = Outcome.REQUIRED
                return
            result.value = core.new_recovery_codes(user, core.current_time())
            result.outcome = Outcome.OK

        codes = core.value_or_error(core.write(self.auth, _mutate))
        logger.warning("AUDIT: user %s regenerated recovery codes", user_id)
        return codes

    def remove_totp(self, user_id: str, sid: str, *, fresh: FreshVerification) -> None:
        """移除驗證碼 App；之後沒有能用的方式就等於關閉。要票."""

        def _mutate(users: list[User], result: Result) -> None:
            found = core.find(users, user_id, sid)
            if found is None:
                return
            user, session = found
            if user.step_up.totp is None:
                result.outcome = Outcome.UNAVAILABLE
                return
            if not core.fresh_holds(fresh, user):
                result.outcome = Outcome.REQUIRED
                return
            user.step_up.totp = None
            core.remove_or_turn_off(user, session, core.current_time())
            result.outcome = Outcome.OK

        core.raise_for(core.write(self.auth, _mutate))
        logger.warning("AUDIT: user %s removed the authenticator app", user_id)

    def disable(self, user_id: str, sid: str, *, fresh: FreshVerification) -> None:
        """關閉：同一次寫入清掉所有方式、恢復碼、每處的驗證狀態。要票."""

        def _mutate(users: list[User], result: Result) -> None:
            found = core.find(users, user_id, sid)
            if found is None:
                return
            user, _ = found
            if not is_step_up_enrolled(user):
                result.outcome = Outcome.UNAVAILABLE
                return
            if not core.fresh_holds(fresh, user):
                result.outcome = Outcome.REQUIRED
                return
            core.turn_off(user, core.current_time())
            result.outcome = Outcome.OK

        core.raise_for(core.write(self.auth, _mutate))
        logger.warning("AUDIT: user %s turned off step-up verification", user_id)
