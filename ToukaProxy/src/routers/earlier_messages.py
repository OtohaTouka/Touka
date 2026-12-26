"""往上滑看家對話剪掉的部分（ADR-0302 修訂）：``GET /ui/sessions/{id}/earlier-messages``.

誰看得到：和打開這段對話同一條（``can_access_session``），而且要是真人；靈魂自己有查對話的工具。
這些訊息只給畫面看：不寫回對話、不送給模型。
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from src.core.exceptions import ErrorCode, ToukaException
from src.models.earlier_messages import EarlierMessagesResponse
from src.models.identity import AgentIdentity
from src.routers.ui_sessions import SessionPersistenceRoute
from src.services import earlier_messages
from src.services.authorization_gateway import can_access_session, require_human_requester
from src.utils.async_db import SessionPersistenceError, refuse_during_restore, session_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ui/sessions", tags=["UI Sessions"], route_class=SessionPersistenceRoute)
_require_human_requester = require_human_requester


@router.get("/{session_id}/earlier-messages")
async def list_earlier_messages(
    session_id: str,
    response: Response,
    before: str | None = None,
    limit: Annotated[
        int, Query(ge=1, le=earlier_messages.PAGE_MAX_MESSAGES)
    ] = earlier_messages.PAGE_MAX_MESSAGES,
    identity: AgentIdentity = Depends(_require_human_requester),  # noqa: B008
) -> EarlierMessagesResponse:
    """剪掉的部分裡，``before`` 那則之前的一頁（由舊到新）；``before`` 省略是最新的一頁.

    讀不到（資料庫忙、壞了、正在還原）一律是錯誤，畫面可以再試；空的一頁只代表真的沒有了。
    """
    response.headers["Cache-Control"] = "no-store"
    refuse_during_restore()
    try:
        current = await session_service.read_persistence_snapshot(session_id, identity)
    except SessionPersistenceError:
        raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None
    session = current.session
    if session is None:
        raise ToukaException(ErrorCode.SESSION_NOT_FOUND)
    if not can_access_session(identity, session.get("agent_id"), session.get("owner_user_id")):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    try:
        page = await earlier_messages.read_page(session, before, limit)
    except Exception:
        logger.exception("The trimmed messages of %s could not be read", session_id)
        raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None
    refuse_during_restore()  # 讀完再看一次：讀的時候資料庫可能正被換掉
    return page
