"""本人驗證端點 ``/auth/step-up/*``（ADR-0352）。

PR 1a 只有測試掛這個 router，正式 app 的 ``CORE_ROUTERS`` 到 PR 2（前端）才加：
``/auth/register`` 是公開的，先掛上的話，任何人都能自己註冊、直接打 API 登記，沒登記的
管理員就不能停權或刪除那個帳號。

每個端點都要 Bearer 的 access token 而且要帶 ``sid``（``get_current_user_session``）。
會改東西的端點先查來源（``verify_origin``，掛成路由的依賴、排在當下驗證之前：來源不對的請求
不會把票作廢）；回傳秘密、登記憑證、恢復碼或票的回應不給快取。
"""

from fastapi import APIRouter, Depends, Request, Response

from src.models.step_up import (
    RecoveryCodesResult,
    StepUpRecoveryRequest,
    StepUpStatus,
    StepUpVerifyRequest,
    StepUpVerifyResult,
    TotpBeginRequest,
    TotpConfirmRequest,
    TotpConfirmResult,
    TotpEnrollmentStart,
)
from src.routers.auth import UserSession, get_current_user_session
from src.services.authorization_gateway import require_fresh_verification
from src.services.step_up_service import FreshVerification, StepUpService
from src.utils.csrf_guard import verify_origin

router = APIRouter(prefix="/auth/step-up", tags=["auth"])


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def _check_origin(request: Request) -> None:
    verify_origin(request)


# 路由裝飾器的依賴先於參數裡的依賴解算
_ORIGIN_FIRST = [Depends(_check_origin)]


@router.get("/status", response_model=StepUpStatus)
async def step_up_status(
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
) -> StepUpStatus:
    """這個帳號有沒有打開本人驗證、這處多久前驗證過；不含任何秘密。"""
    return StepUpService().status(session.user.id, session.sid)


@router.post("/totp/begin", response_model=TotpEnrollmentStart, dependencies=_ORIGIN_FIRST)
async def step_up_totp_begin(
    body: TotpBeginRequest,
    response: Response,
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
    fresh: FreshVerification = Depends(require_fresh_verification),  # noqa: B008
) -> TotpEnrollmentStart:
    """開始登記驗證碼 App：關閉時要密碼；已打開（換手機）要當下驗證的票。"""
    _no_store(response)
    return StepUpService().begin_totp(
        session.user.id, session.sid,
        current_password=body.current_password, fresh_consumed=fresh.consumed,
    )


@router.post("/totp/confirm", response_model=TotpConfirmResult, dependencies=_ORIGIN_FIRST)
async def step_up_totp_confirm(
    body: TotpConfirmRequest,
    response: Response,
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
) -> TotpConfirmResult:
    """用登記憑證＋App 上的碼確認；從關閉打開或用恢復碼換掉時附上新的恢復碼。"""
    _no_store(response)
    return StepUpService().confirm_totp(
        session.user.id, session.sid, pending_token=body.pending_token, code=body.code
    )


@router.post("/verify", response_model=StepUpVerifyResult, dependencies=_ORIGIN_FIRST)
async def step_up_verify(
    body: StepUpVerifyRequest,
    response: Response,
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
) -> StepUpVerifyResult:
    """驗證這處；帶 ``digest``（403 回應給的摘要）時另發一張單次票。"""
    _no_store(response)
    return StepUpService().verify(
        session.user.id, session.sid, code=body.code, digest=body.digest
    )


@router.post("/recovery", response_model=TotpEnrollmentStart, dependencies=_ORIGIN_FIRST)
async def step_up_recovery(
    body: StepUpRecoveryRequest,
    response: Response,
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
) -> TotpEnrollmentStart:
    """密碼＋一組恢復碼：直接開始重新登記（不受暫停影響，只受這處的嘗試上限）。"""
    _no_store(response)
    return StepUpService().recover(
        session.user.id, session.sid, current_password=body.current_password, code=body.code
    )


@router.post("/recovery-codes", response_model=RecoveryCodesResult, dependencies=_ORIGIN_FIRST)
async def step_up_regenerate_codes(
    response: Response,
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
    fresh: FreshVerification = Depends(require_fresh_verification),  # noqa: B008
) -> RecoveryCodesResult:
    """重發 10 組恢復碼（舊的作廢）；要當下驗證。"""
    _no_store(response)
    codes = StepUpService().regenerate_recovery_codes(
        session.user.id, session.sid, fresh_consumed=fresh.consumed
    )
    return RecoveryCodesResult(recovery_codes=codes)


@router.delete("/totp", response_model=StepUpStatus, dependencies=_ORIGIN_FIRST)
async def step_up_totp_remove(
    session: UserSession = Depends(get_current_user_session),  # noqa: B008
    fresh: FreshVerification = Depends(require_fresh_verification),  # noqa: B008
) -> StepUpStatus:
    """移除驗證碼 App；它是最後一個方式時就是關閉本人驗證。要當下驗證。"""
    service = StepUpService()
    service.disable(session.user.id, session.sid, fresh_consumed=fresh.consumed)
    return service.status(session.user.id, session.sid)
