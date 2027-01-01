"""他的記憶頁（ADR-0403）：誰看得到、組出一整頁、做他按的那一下.

看得到哪幾件，和放在靈魂眼前的是同一個規則（``memory_teller``）；日誌不寫內容。
"""

import asyncio
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any

from fastapi import Depends
from memory_server.factual import PartKind, SupersedeTargetError
from memory_server.models.teller import ORIGIN_LABELS, Teller
from memory_server.services.front import compose, read_all
from memory_server.services.lifecycle import forget_note, update_note
from memory_server.services.notes import Note, is_hidden, locate
from memory_server.tools import get_manager
from memory_server.utils.legacy_time import format_taipei, to_epoch_ms
from memory_server.utils.memory_worker import run_memory_job_to_end

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.soul_notes import NotePart, SoulNote, SoulNotes
from src.services.agent_service import agent_service
from src.services.authorization_gateway import require_authenticated
from src.services.memory_teller import teller_in_view, with_his_old_notes
from src.services.notes_in_view import drop_copies
from src.services.sliding_window_config import notes_in_view
from src.utils.agent_spellings import owns
from src.utils.time_utils import get_current_epoch_ms

logger = logging.getLogger(__name__)


def his_soul(
    soul: str, person: Annotated[AgentIdentity, Depends(require_authenticated)]
) -> AgentIdentity:
    """網址上的 ``soul`` 是他的靈魂，回正式的 ID；名冊與網址都可能還是舊寫法（端點掛 ``Depends``）.

    不是主人的人與管理員、管理員代打、靈魂自己、Debugger、沒有的靈魂都是同一個 403。
    """
    if person.is_human and owns(person.owned_agents, soul):
        passport = agent_service.identify_agent(soul)
        if passport and passport["is_toukasoul"]:
            return AgentIdentity(agent_id=passport["agent_id"])
    raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)


async def page(soul: AgentIdentity, person: AgentIdentity) -> SoulNotes:
    """這個人看得到的一整頁；``soul`` 是 ``his_soul`` 回的。只讀，不排記憶工作者的隊."""
    with _store_errors():
        return await asyncio.to_thread(_read, soul, await _his_view(soul, person), notes_in_view())


async def act(soul: AgentIdentity, person: AgentIdentity, fact_id: str, action: str) -> SoulNotes:
    """``put_away`` 或 ``bring_back``，回新的整頁；沒有的、他看不到的、剛被改掉的是同一個 404."""
    with _store_errors():
        who = await _his_view(soul, person)
        try:
            await run_memory_job_to_end(_change, soul, who, fact_id, action)
        finally:  # 開著的對話下一句就換；沒做成的也丟，只是多重算一次
            drop_copies(soul)
        return await page(soul, person)


@contextmanager
def _store_errors() -> Iterator[None]:
    """讀不到、寫不進去是錯誤，不是空的一頁；例外的訊息可能有筆記的字，只記哪一種."""
    try:
        yield
    except ToukaException:
        raise
    except SupersedeTargetError:
        raise ToukaException(ErrorCode.RESOURCE_NOT_FOUND) from None
    except Exception as exc:
        logger.warning("Own notes page failed: %s", type(exc).__name__)
        raise ToukaException(ErrorCode.PERSISTENCE_ERROR) from None


async def _his_view(soul: AgentIdentity, person: AgentIdentity) -> Teller:
    """他看得到哪幾段；分不出來就不給看."""
    who = await teller_in_view(soul, {"human_principal_id": person.agent_id}, None, None)
    if who is None:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    return await with_his_old_notes(soul, who)


@_store_errors()  # 他關掉頁面之後才失敗的，記憶工作者會把例外整個寫進日誌
def _change(soul: AgentIdentity, who: Teller, fact_id: str, action: str) -> None:
    """在記憶工作者上做：看過再改，中間插不進別的.

    他收的是整件。那一句剛被靈魂改掉時，照舊編號只會收到舊的那一句，所以當成沒有，請他重新看過。
    """
    manager = get_manager()
    note, part = locate(read_all(manager.get_factual_store(), soul, who), fact_id)
    if action == "bring_back":
        update_note(manager, soul, fact_id, action, teller=who)
    elif note.current and part["archived"] and not is_hidden(part):
        raise SupersedeTargetError("replaced")
    else:
        forget_note(manager, soul, fact_id, he_asked=True, teller=who)
    logger.warning("AUDIT: %s used %s on note %r of %s", who.person, action, fact_id, soul.agent_id)


def _read(soul: AgentIdentity, who: Teller, room: int) -> SoulNotes:
    """清單和眼前那一份是同一次讀到的；``room``：眼前最多幾個字，0 是關著."""
    notes = read_all(get_manager().get_factual_store(), soul, who)
    seen = ""
    if notes and room:
        view = compose(notes, shared=who.shared, now_ms=get_current_epoch_ms(), room=room)
        seen = view.manner + view.rest
    return SoulNotes(in_view_on=bool(room), in_view_text=seen, notes=[_one(one) for one in notes])


def _one(note: Note) -> SoulNote:
    counts = note.current or note.put_away  # 整條收起來的：放回時會回來的那幾句
    titles = (str(part.get("title") or "").strip() for part in reversed(counts))
    return SoulNote(
        id=counts[-1]["id"],
        ids=[part["id"] for part in note.parts],
        title=next(filter(None, titles), ""),
        away=not note.current,
        parts=[_line(part, first=at == 0) for at, part in enumerate(note.told)],
    )


def _line(part: dict[str, Any], *, first: bool) -> NotePart:
    """一句；看不懂的欄位當成沒記。第一句不寫怎麼接的：前面可能有他看不到的."""
    origin, joined, at = (part.get(one) for one in ("origin", "part_kind", "created_at"))
    state = "replaced" if part["archived"] else "counts"
    return NotePart(
        id=part["id"],
        text=str(part["content"] or ""),
        origin=origin if origin in ORIGIN_LABELS else None,
        at=to_epoch_ms(at) if format_taipei(at, unknown="") else None,
        state=part["status"].replace("hidden", "away") if is_hidden(part) else state,
        joined=joined if joined in [*PartKind] and not first else None,
    )
