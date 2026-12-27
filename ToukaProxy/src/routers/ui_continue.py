"""「繼續」被 Touka 重開打斷的那一輪（ADR-0367；第二批 A2）.

- 這裡只替你在被打斷那則底下接一則伺服器寫的提示（固定文字，不收你的字）；那一輪由畫面接著照
  一般網頁串流開始（``/v1/chat/completions``），有人在場、照對話現在的模式，伺服器不另開入口。
- 只限對話主人本人：代理身分、admin 代打、別人的對話（包括管理員）都 403。
- 驗證錯誤一律回 ``VALIDATION_ERROR``（沿用 ``SessionPersistenceRoute``；多帶欄位也一樣）。
- 按「繼續」不算你說話：不寫送出紀錄、不記開口（開始那一輪時照「沒有紀錄的一輪」記）。
"""

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.session_persistence import (
    ContinueTurnRequest,
    ContinueTurnResponse,
    FailedResult,
    SavedResult,
    UnknownResult,
)
from src.routers.ui_sessions import SessionPersistenceRoute
from src.services.authorization_gateway import require_authenticated
from src.utils.async_db import SessionSnapshot, session_service

router = APIRouter(prefix="/ui/sessions", tags=["UI Continue"], route_class=SessionPersistenceRoute)

_require_authenticated = require_authenticated


@router.post(
    "/{session_id}/continue",
    response_model=ContinueTurnResponse,
    responses={409: {"model": FailedResult}, 503: {"model": UnknownResult}},
)
async def continue_interrupted_turn(
    session_id: str,
    req: ContinueTurnRequest,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> ContinueTurnResponse | JSONResponse:
    """在被打斷那則底下接「繼續」的提示；回提示那則的編號，畫面用它開始一般的一輪."""
    if not identity.is_human:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    result = await session_service.continue_interrupted_turn(
        session_id, req.revision, req.interrupted_node_id, identity
    )
    if isinstance(result, SessionSnapshot) and result.session is not None:
        return ContinueTurnResponse(
            session_id=session_id,
            user_parent_id=result.session["messages"]["currentId"],
            persistence=SavedResult(
                status="saved", representation="full", revision=result.revision
            ),
        )
    if isinstance(result, FailedResult):
        return JSONResponse(status_code=409, content={"persistence": result.model_dump()})
    unknown = (
        result
        if isinstance(result, UnknownResult)
        else UnknownResult(
            status="unknown",
            error_code=ToukaException(ErrorCode.SESSION_SAVE_FAILED).error_id,
        )
    )
    return JSONResponse(status_code=503, content={"persistence": unknown.model_dump()})
