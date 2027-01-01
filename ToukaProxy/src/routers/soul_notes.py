"""他的記憶頁（ADR-0403）：``/ui/soul-notes``，看靈魂記了他什麼，收起來、放回.

只有這個靈魂的人類主人本人（``soul_notes_page.his_soul``），其他人都是同一個 403。
還原還沒收尾時讀寫都回 409：讀到的可能是備份裡的、也可能是空的，不能說成沒有記。
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from src.models.identity import AgentIdentity
from src.models.soul_notes import SoulNoteAction, SoulNotes
from src.services import soul_notes_page
from src.services.authorization_gateway import require_authenticated
from src.utils.async_db import refuse_during_restore
from src.utils.csrf_guard import verify_origin

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ui/soul-notes", tags=["Soul notes"])
_require_authenticated = require_authenticated


@router.get("/{soul}")
async def read_soul_notes(
    response: Response,
    soul: Annotated[AgentIdentity, Depends(soul_notes_page.his_soul)],
    person: Annotated[AgentIdentity, Depends(_require_authenticated)],
) -> SoulNotes:
    """他看得到的全部、現在放在靈魂眼前的字；讀不到是錯誤，不是空的一頁."""
    refuse_during_restore()
    response.headers["Cache-Control"] = "no-store"
    return await soul_notes_page.page(soul, person)


@router.post("/{soul}/{fact_id}")
async def change_soul_note(
    fact_id: str,
    body: SoulNoteAction,
    request: Request,
    response: Response,
    soul: Annotated[AgentIdentity, Depends(soul_notes_page.his_soul)],
    person: Annotated[AgentIdentity, Depends(_require_authenticated)],
) -> SoulNotes:
    """收起來或放回那一件，回新的整頁；別人的和不存在的是同一個 404."""
    verify_origin(request)
    refuse_during_restore()
    response.headers["Cache-Control"] = "no-store"
    page = await soul_notes_page.act(soul, person, fact_id, body.action)
    logger.warning(
        "AUDIT: %s used %s on note %r of %s",
        person.agent_id, body.action, fact_id, soul.agent_id,
    )
    return page
