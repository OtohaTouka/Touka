"""本人驗證端點 ``/auth/step-up/*``（ADR-0352）。

PR 2a 起掛在正式 app 的 ``CORE_ROUTERS``（``/v1`` 對等）。驗證閘不檢查這些端點（等級 ``SELF``），
要票的已掛 ``require_fresh_verification``。PR 2c 合併前不能從關閉打開
（``STEP_UP_ENROLLMENT_OPEN``）。

每個端點都要 Bearer 的 access token 而且要帶 ``sid``（``get_current_user_session``）。
會改東西的端點先查來源（``verify_origin``，掛成路由的依賴、排在當下驗證之前：來源不對的請求
不會把票作廢）；回傳秘密、登記憑證、恢復碼、票或 challenge 的回應不給快取。通行密鑰的
options、verify 與 TOTP 的 confirm、verify 依 sid 共用一份限速（PR 2a D9；限速讓同一處不能拿
大量請求反覆重寫 users.json）。
"""

from fastapi import APIRouter, Depends, Request, Response

from src.core.exceptions import ErrorCode, ToukaException
from src.models.step_up import (
    PendingTokenRequest,
    ReconfirmBeginRequest,
    ReconfirmConfirmRequest,
    ReconfirmStart,
    RecoveryCodesResult,
    StepUpRecoveryRequest,
    StepUpStatus,
    StepUpVerifyRequest,
    StepUpVerifyResult,
    TotpBeginRequest,
    TotpConfirmRequest,
    TotpConfirmResult,
    TotpEnrollmentStart,
    WebAuthnAssertionOptions,
    WebAuthnBeginRequest,
    WebAuthnConfirmRequest,
    WebAuthnRegistrationStart,
)
from src.routers.auth import UserSession, get_current_user_session
from src.services.authorization_gateway import require_fresh_verification
from src.services.step_up_reconfirm_service import StepUpReconfirmService
from src.services.step_up_service import FreshVerification, StepUpService
from src.services.step_up_webauthn_service import StepUpWebAuthnService
from src.utils import step_up_policy as policy
from src.utils.csrf_guard import verify_origin
from src.utils.rate_limiter import RateLimiter
from src.utils.time_utils import get_current_epoch

router = APIRouter(prefix="/auth/step-up", tags=["auth"])

_step_up_attempts = RateLimiter(
    max_attempts=policy.STEP_UP_ATTEMPTS_PER_WINDOW, window_sec=policy.STEP_UP_ATTEMPT_WINDOW_SEC
)


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def _check_origin(request: Request) -> None:
    verify_origin(request)


def _count_attempt(sid: str) -> None:
    at = int(get_current_epoch())
    if not _step_up_attempts.is_allowed(sid, at):
        raise ToukaException(
            ErrorCode.AUTH_STEP_UP_LOCKED, retry_after=policy.STEP_UP_ATTEMPT_WINDOW_SEC
        )
    _step_up_attempts.record(sid, at)


# 路由裝飾器的依賴先於參數裡的依賴解算
_ORIGIN_FIRST = [Depends(_check_origin)]


@router.get("/status", response_model=StepUpStatus)
async def step_up_status(
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
) -> StepUpStatus:
    """這個帳號有沒有打開本人驗證、有哪些方式、這處多久前驗證過；不含任何秘密。"""
    return StepUpService().status(session.user.id, session.sid)


@router.post("/totp/begin", response_model=TotpEnrollmentStart, dependencies=_ORIGIN_FIRST)
async def step_up_totp_begin(
    body: TotpBeginRequest,
    response: Response,
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
    fresh: FreshVerification = Depends(require_fresh_verification),  # noqa: B008
) -> TotpEnrollmentStart:
    """開始登記驗證碼 App：關閉時要密碼；已打開（換手機、加一種）要當下驗證的票。"""
    _no_store(response)
    _count_attempt(session.sid)  # 每次要跑 bcrypt、整份寫 users.json（DEV-B 資安 L2）
    return StepUpService().begin_totp(
        session.user.id, session.sid, current_password=body.current_password, fresh=fresh
    )


@router.post("/totp/confirm", response_model=TotpConfirmResult, dependencies=_ORIGIN_FIRST)
async def step_up_totp_confirm(
    body: TotpConfirmRequest,
    response: Response,
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
) -> TotpConfirmResult:
    """用登記憑證＋App 上的碼確認；從關閉打開或用恢復碼換掉時附上新的恢復碼。依 sid 限速。"""
    _no_store(response)
    _count_attempt(session.sid)
    return StepUpService().confirm_totp(
        session.user.id, session.sid, pending_token=body.pending_token, code=body.code
    )


@router.post(
    "/webauthn/register/begin", response_model=WebAuthnRegistrationStart,
    dependencies=_ORIGIN_FIRST,
)
async def step_up_webauthn_begin(
    body: WebAuthnBeginRequest,
    response: Response,
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
    fresh: FreshVerification = Depends(require_fresh_verification),  # noqa: B008
) -> WebAuthnRegistrationStart:
    """開始登記通行密鑰：關閉時要密碼；已打開要當下驗證的票，最多 10 把。"""
    _no_store(response)
    _count_attempt(session.sid)
    return StepUpWebAuthnService().begin(
        session.user.id, session.sid, current_password=body.current_password, fresh=fresh
    )


@router.post(
    "/webauthn/register/confirm", response_model=TotpConfirmResult, dependencies=_ORIGIN_FIRST
)
async def step_up_webauthn_confirm(
    body: WebAuthnConfirmRequest,
    response: Response,
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
) -> TotpConfirmResult:
    """用登記憑證＋瀏覽器的回應確認；從關閉打開或用恢復碼重新開始時附上新的恢復碼。依 sid 限速。"""
    _no_store(response)
    _count_attempt(session.sid)
    return StepUpWebAuthnService().confirm(
        session.user.id, session.sid, pending_token=body.pending_token,
        credential=body.credential, name=body.name,
    )


@router.post(
    "/webauthn/options", response_model=WebAuthnAssertionOptions, dependencies=_ORIGIN_FIRST
)
async def step_up_webauthn_options(
    response: Response,
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
) -> WebAuthnAssertionOptions:
    """驗證用的選項（列這個帳號能用的每一把）；依 sid 限速。"""
    _no_store(response)
    _count_attempt(session.sid)
    return StepUpWebAuthnService().options(session.user.id, session.sid)


@router.post("/verify", response_model=StepUpVerifyResult, dependencies=_ORIGIN_FIRST)
async def step_up_verify(
    body: StepUpVerifyRequest,
    response: Response,
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
) -> StepUpVerifyResult:
    """驗證這處（TOTP 碼或通行密鑰）；帶 ``digest``（403 回應給的摘要）時另發一張單次票.

    依 sid 限速。
    """
    _no_store(response)
    _count_attempt(session.sid)
    if body.method == "webauthn" and body.credential is not None:
        return StepUpWebAuthnService().verify(
            session.user.id, session.sid, credential=body.credential, digest=body.digest
        )
    return StepUpService().verify(
        session.user.id, session.sid, code=body.code or "", digest=body.digest
    )


@router.post("/recovery", response_model=TotpEnrollmentStart, dependencies=_ORIGIN_FIRST)
async def step_up_recovery(
    body: StepUpRecoveryRequest,
    response: Response,
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
) -> TotpEnrollmentStart:
    """密碼＋一組恢復碼：重新登記驗證碼 App（不受暫停影響，只受這處的嘗試上限）。"""
    _no_store(response)
    _count_attempt(session.sid)
    return StepUpService().recover(
        session.user.id, session.sid, current_password=body.current_password, code=body.code
    )


@router.post(
    "/recovery/webauthn", response_model=WebAuthnRegistrationStart, dependencies=_ORIGIN_FIRST
)
async def step_up_recovery_webauthn(
    body: StepUpRecoveryRequest,
    response: Response,
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
) -> WebAuthnRegistrationStart:
    """密碼＋一組恢復碼：改用通行密鑰重新開始。"""
    _no_store(response)
    _count_attempt(session.sid)
    return StepUpWebAuthnService().recover(
        session.user.id, session.sid, current_password=body.current_password, code=body.code
    )


@router.post(
    "/recovery/webauthn/retry", response_model=WebAuthnRegistrationStart,
    dependencies=_ORIGIN_FIRST,
)
async def step_up_recovery_webauthn_retry(
    body: PendingTokenRequest,
    response: Response,
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
) -> WebAuthnRegistrationStart:
    """通行密鑰的恢復登記失敗後重拿選項，不必再用一組恢復碼。依 sid 限速。"""
    _no_store(response)
    _count_attempt(session.sid)
    return StepUpWebAuthnService().retry_recovery(
        session.user.id, session.sid, pending_token=body.pending_token
    )


@router.post("/recovery-codes", response_model=RecoveryCodesResult, dependencies=_ORIGIN_FIRST)
async def step_up_regenerate_codes(
    response: Response,
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
    fresh: FreshVerification = Depends(require_fresh_verification),  # noqa: B008
) -> RecoveryCodesResult:
    """重發 10 組恢復碼（舊的作廢）；要當下驗證。"""
    _no_store(response)
    codes = StepUpService().regenerate_recovery_codes(session.user.id, session.sid, fresh=fresh)
    return RecoveryCodesResult(recovery_codes=codes)


@router.post("/reconfirm/begin", response_model=ReconfirmStart, dependencies=_ORIGIN_FIRST)
async def step_up_reconfirm_begin(
    body: ReconfirmBeginRequest,
    response: Response,
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
    fresh: FreshVerification = Depends(require_fresh_verification),  # noqa: B008
) -> ReconfirmStart:
    """重新確認還原帶回來的方式，第一步：當下驗證的票＋密碼＋指定哪一個.

    依 sid 限速，在比對密碼之前。
    """
    _no_store(response)
    _count_attempt(session.sid)
    return StepUpReconfirmService().begin(
        session.user.id, session.sid, current_password=body.current_password,
        method=body.method, credential_id=body.credential_id, fresh=fresh,
    )


@router.post("/reconfirm/confirm", response_model=StepUpStatus, dependencies=_ORIGIN_FIRST)
async def step_up_reconfirm_confirm(
    body: ReconfirmConfirmRequest,
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
) -> StepUpStatus:
    """第二步：那個方式本身的證明；成功後它就能用了。依 sid 限速。"""
    _count_attempt(session.sid)
    StepUpReconfirmService().confirm(
        session.user.id, session.sid, reconfirm_token=body.reconfirm_token,
        code=body.code, credential=body.credential,
    )
    return StepUpService().status(session.user.id, session.sid)


@router.delete("/totp", response_model=StepUpStatus, dependencies=_ORIGIN_FIRST)
async def step_up_totp_remove(
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
    fresh: FreshVerification = Depends(require_fresh_verification),  # noqa: B008
) -> StepUpStatus:
    """移除驗證碼 App；之後沒有能用的方式就是關閉本人驗證。要當下驗證。"""
    service = StepUpService()
    service.remove_totp(session.user.id, session.sid, fresh=fresh)
    return service.status(session.user.id, session.sid)


@router.delete("/webauthn/{credential_id}", response_model=StepUpStatus, dependencies=_ORIGIN_FIRST)
async def step_up_webauthn_remove(
    credential_id: str,
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
    fresh: FreshVerification = Depends(require_fresh_verification),  # noqa: B008
) -> StepUpStatus:
    """移除一把通行密鑰；之後沒有能用的方式就是關閉本人驗證。要當下驗證。"""
    StepUpWebAuthnService().remove_key(session.user.id, session.sid, credential_id, fresh=fresh)
    return StepUpService().status(session.user.id, session.sid)


@router.delete("", response_model=StepUpStatus, dependencies=_ORIGIN_FIRST)
async def step_up_turn_off(
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
    fresh: FreshVerification = Depends(require_fresh_verification),  # noqa: B008
) -> StepUpStatus:
    """關閉本人驗證：清掉所有方式與恢復碼、每處的驗證狀態。要當下驗證。"""
    service = StepUpService()
    service.disable(session.user.id, session.sid, fresh=fresh)
    return service.status(session.user.id, session.sid)
