"""往上滑看家對話剪掉的部分（ADR-0302 修訂）：``GET /ui/sessions/{id}/earlier-messages``.

靈魂拿出來看的是哪一張照片（ADR-0277 修訂）：``GET /ui/sessions/{id}/photos/{message_ref}``。

誰看得到：和打開這段對話同一條（``can_access_session``），而且要是真人；靈魂自己有查對話的工具。
這些訊息只給畫面看：不寫回對話、不送給模型。
"""

import base64
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response

from src.core.exceptions import ErrorCode, ToukaException
from src.models.earlier_messages import EarlierMessagesResponse
from src.models.identity import AgentIdentity
from src.routers.ui_sessions import SessionPersistenceRoute
from src.services import earlier_messages
from src.services.authorization_gateway import can_access_session, require_human_requester
from src.services.conversation_beside import photo_of
from src.utils.async_db import SessionPersistenceError, refuse_during_restore, session_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ui/sessions", tags=["UI Sessions"], route_class=SessionPersistenceRoute)
_require_human_requester = require_human_requester


async def _opened(session_id: str, identity: AgentIdentity) -> dict[str, Any]:
    """這個人打得開的這段對話；打不開、讀不到都是錯誤."""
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
    return session


@router.get("/{session_id}/photos/{message_ref}", response_class=Response)
async def get_looked_at_photo(
    session_id: str,
    message_ref: str,
    identity: AgentIdentity = Depends(_require_human_requester),  # noqa: B008
) -> Response:
    """這段對話的靈魂用 ``message_ref`` 拿出來看的那張；它看不到的、這個人打不開的都沒有."""
    session = await _opened(session_id, identity)
    soul = earlier_messages.soul_of(session)
    photo = await photo_of(soul, identity, message_ref) if soul else None
    if photo is None:
        raise ToukaException(ErrorCode.SESSION_NOT_FOUND)
    return Response(
        base64.b64decode(photo.data), media_type=photo.media_type,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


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
    session = await _opened(session_id, identity)
    try:
        page = await earlier_messages.read_page(session, before, limit)
    except Exception:
        logger.exception("The trimmed messages of %s could not be read", session_id)
        raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None
    refuse_during_restore()  # 讀完再看一次：讀的時候資料庫可能正被換掉
    return page
