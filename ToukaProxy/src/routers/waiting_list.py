"""「等你回來」清單（ADR-0374）：``/ui/sessions/{id}/waiting``，看與清掉.

只有對話主人本人看得到、清得掉：管理員、管理員代打、靈魂（含這段對話的靈魂）、Debugger 都是 403，
沒有主人的對話誰都看不到。清單裡是靈魂想做的事，和「看得到這段對話」不是同一個權限。
"""

import logging
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Query, Request, Response

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.waiting_list import WaitingListResponse
from src.routers.ui_sessions import SessionPersistenceRoute, ensure_own_session
from src.services.authorization_gateway import require_human_requester
from src.utils.async_db import SessionPersistenceError, session_service
from src.utils.csrf_guard import verify_origin

logger = logging.getLogger(__name__)

_MAX_ROW_ID: Final = 2**63 - 1  # SQLite 的 INTEGER 上限；更大的數綁定時會丟 OverflowError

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
    await ensure_own_session(session_id, identity)
    try:
        items = await session_service.waiting_items(session_id, identity.agent_id)
    except SessionPersistenceError:
        raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None
    return WaitingListResponse(items=items)


@router.delete("/{session_id}/waiting")
async def clear_waiting_items(
    session_id: str,
    http_request: Request,
    through_id: Annotated[int, Query(ge=1, le=_MAX_ROW_ID)],
    identity: AgentIdentity = Depends(_require_human_requester),  # noqa: B008
) -> dict[str, str]:
    """清掉看過的（編號到 ``through_id`` 為止）；之後才進來的留著，沒有可清的也回成功."""
    verify_origin(http_request)
    await ensure_own_session(session_id, identity)
    try:
        cleared = await session_service.clear_waiting(session_id, identity.agent_id, through_id)
    except SessionPersistenceError:
        raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None
    logger.warning(
        "AUDIT: %s cleared %d waiting entries of conversation %s",
        identity.agent_id,
        cleared,
        session_id,
    )
    return {"status": "success"}
