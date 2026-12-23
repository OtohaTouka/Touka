"""「等你回來」清單的讀取（ADR-0374）：``GET /ui/sessions/{id}/waiting``，只讀.

只有對話主人本人看得到：管理員、管理員代打、靈魂（含這段對話的靈魂）、Debugger 都是 403，沒有主人
的對話誰都看不到。清單裡是靈魂想做的事，和「看得到這段對話」不是同一個權限。
"""

from fastapi import APIRouter, Depends, Response

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.waiting_list import WaitingListResponse
from src.routers.ui_sessions import SessionPersistenceRoute
from src.services.authorization_gateway import require_human_requester
from src.utils.async_db import SessionPersistenceError, session_service

router = APIRouter(prefix="/ui/sessions", tags=["UI Sessions"], route_class=SessionPersistenceRoute)
_require_human_requester = require_human_requester


@router.get("/{session_id}/waiting")
async def list_waiting_items(
    session_id: str,
    response: Response,
    identity: AgentIdentity = Depends(_require_human_requester),  # noqa: B008
) -> WaitingListResponse:
    """你離開之後，這段對話裡被擋下的動作（最近 30 天，新的在前）."""
    response.headers["Cache-Control"] = "no-store"
    try:
        bound = await session_service.session_binding(session_id)
        if bound is None:
            raise ToukaException(ErrorCode.SESSION_NOT_FOUND)
        if not identity.is_human or bound.owner_user_id != identity.agent_id:
            raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
        items = await session_service.waiting_items(session_id, identity.agent_id)
    except SessionPersistenceError:
        raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None
    return WaitingListResponse(items=items)
