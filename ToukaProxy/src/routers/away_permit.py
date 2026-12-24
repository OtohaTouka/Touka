"""離開許可的端點（ADR-0374）：看、開（同時算你離開了）、結束.

三個都只收對話主人本人：管理員看別人的、管理員代打、靈魂都是 403。開啟要當下驗證，結束不用
（``step_up_routes``）。能不能開的判斷在 ``services/away_permits.py``；改目標沒有端點，結束再重開。
"""

from collections.abc import Iterator
from contextlib import contextmanager

import aiosqlite
from fastapi import APIRouter, Depends, Request, Response

from src.core.exceptions import ErrorCode, ToukaException
from src.models.away_permit import AwayPermitOpenRequest, AwayPermitStatus, AwayPermitView
from src.models.identity import AgentIdentity
from src.routers.ui_interjections import _ensure_current_stream
from src.routers.ui_sessions import SessionPersistenceRoute, ensure_own_session
from src.services.authorization_gateway import require_human_requester
from src.services.away_permits import away_permits
from src.services.stream_buffer_service import stream_buffer_service
from src.utils.csrf_guard import verify_origin

_require_human_requester = require_human_requester

router = APIRouter(prefix="/ui/sessions", tags=["UI Sessions"], route_class=SessionPersistenceRoute)


@contextmanager
def _database() -> Iterator[None]:
    """資料庫忙或讀不到：回錯誤碼，不當成沒有許可."""
    try:
        yield
    except aiosqlite.Error:
        raise ToukaException(ErrorCode.PERSISTENCE_ERROR) from None


@router.get("/{session_id}/away-permit")
async def get_away_permit(
    session_id: str,
    response: Response,
    identity: AgentIdentity = Depends(_require_human_requester),  # noqa: B008
) -> AwayPermitStatus:
    """現在能不能開、最多多少，和這段對話目前或上一張許可；時間是 epoch 秒."""
    response.headers["Cache-Control"] = "no-store"
    await ensure_own_session(session_id, identity)
    stream_id = stream_buffer_service.active_stream_id(session_id)
    turn = stream_buffer_service.away_turn(session_id, stream_id)
    with _database():
        return await away_permits.status(
            session_id, identity.agent_id, turn, replying=stream_id is not None
        )


@router.post("/{session_id}/away-permit", status_code=201)
async def open_away_permit(
    session_id: str,
    stream_id: str,
    req: AwayPermitOpenRequest,
    http_request: Request,
    identity: AgentIdentity = Depends(_require_human_requester),  # noqa: B008
) -> AwayPermitView:
    """開一張並立刻離開；寫好之前那一輪結束或被取代了，就結束這一張、回 404."""
    verify_origin(http_request)
    await ensure_own_session(session_id, identity)
    await _ensure_current_stream(session_id, stream_id, identity, active=True)
    turn = stream_buffer_service.away_turn(session_id, stream_id)
    with _database():
        opened = await away_permits.open_permit(session_id, identity, req, turn)
        if stream_buffer_service.note_owner_left(session_id, stream_id, identity) is None:
            await away_permits.end(session_id, "stopped", permit_id=opened.permit_id)
            raise ToukaException(ErrorCode.STREAM_NOT_FOUND)
    return AwayPermitView.model_validate(opened)


@router.delete("/{session_id}/away-permit")
async def end_away_permit(
    session_id: str,
    http_request: Request,
    identity: AgentIdentity = Depends(_require_human_requester),  # noqa: B008
) -> dict[str, str]:
    """結束許可；沒有開著的也回成功。那一輪繼續，照沒人在場、沒有許可的規則."""
    verify_origin(http_request)
    await ensure_own_session(session_id, identity)
    with _database():
        await away_permits.end(session_id, "closed")
    return {"status": "success"}
