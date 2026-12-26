"""手動切分（ADR-0264）：擋下與失敗時對話沒動；只有 ``SESSION_SAVE_FAILED`` 可能是結果不明."""

from fastapi import APIRouter, Depends

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.session_persistence import SplitSessionRequest, SplitSessionResponse
from src.routers.ui_sessions import SessionPersistenceRoute
from src.services import session_split
from src.services.authorization_gateway import require_authenticated
from src.utils.async_db import SessionPersistenceError

router = APIRouter(prefix="/ui/sessions", tags=["UI Split"], route_class=SessionPersistenceRoute)

_require_authenticated = require_authenticated


@router.post("/{session_id}/split")
async def split_session(
    session_id: str,
    req: SplitSessionRequest,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> SplitSessionResponse:
    """切一次這段對話；回搬走幾輪、留下幾輪，或說不需要切、切了也放不下."""
    if not identity.is_human:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    try:
        return await session_split.split_session(identity, session_id, req.pending_bytes)
    except SessionPersistenceError as exc:  # 讀不到存檔：什麼都還沒做
        raise ToukaException(ErrorCode.SYSTEM_ERROR) from exc
