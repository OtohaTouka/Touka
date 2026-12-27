"""靈魂想不起來的舊對話（ADR-0277）：``/ui/closed-talks``，只有對話的主人本人看得到、打得開.

管理員也只看得到自己聊的；管理員代打、靈魂、Debugger 都是 403（``services/closed_talks.py`` 擋）。
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from src.models.closed_talks import ClosedTalksResponse, OpenTalksRequest, OpenTalksResponse
from src.models.identity import AgentIdentity
from src.services import closed_talks
from src.services.authorization_gateway import require_authenticated
from src.utils.csrf_guard import verify_origin

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ui/closed-talks", tags=["UI Sessions"])
_require_authenticated = require_authenticated


@router.get("")
async def list_closed_talks(
    identity: Annotated[AgentIdentity, Depends(_require_authenticated)],
) -> ClosedTalksResponse:
    """他和他的靈魂聊過、靈魂想不起來的對話."""
    found = await closed_talks.closed_talks(identity)
    return ClosedTalksResponse(session_ids=[*dict(found.ready)], left_out=found.left_out)


@router.post("/open")
async def open_closed_talks(
    body: OpenTalksRequest,
    request: Request,
    identity: Annotated[AgentIdentity, Depends(_require_authenticated)],
) -> OpenTalksResponse:
    """讓靈魂查得到、想得起來這幾段；不能打開的跳過."""
    verify_origin(request)
    opened = await closed_talks.open_talks(identity, frozenset(body.session_ids))
    logger.warning(
        "AUDIT: %s opened %d of %d old conversations for recall",
        identity.agent_id, opened, len(body.session_ids),
    )
    return OpenTalksResponse(opened=opened)
