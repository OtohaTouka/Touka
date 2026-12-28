"""以前的一則不只有文字：附件、插話、用過的工具，和它前後的幾則（ADR-0277 修訂）.

由記憶閘道交給 ``memory_tools(action="conversations")``。靈魂查得到的那一則才輪到這裡：對話走
``SessionService.searchable``、舊對話庫走它自己那一份，沒有第二套權限。完整紀錄（ADR-0382 決定 16）
也一樣：先在這兩個地方找到那一則才讀，找不到就當沒有；那段對話現在查不到，紀錄就不讀。
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from memory_server.models.conversation_search import (
    BRANCHES_SUFFIX,
    ConversationRow,
    base_message_id,
    base_session_id,
)
from memory_server.tools import get_manager
from memory_server.utils.legacy_time import to_epoch_ms

from src.services.earlier_messages import read_trims, read_trunk
from src.services.ui_conversation_reader import UNCHOSEN, open_talk
from src.utils.async_db import SessionService, get_async_db
from src.utils.conversation_sections import sections
from src.utils.turn_records_db import of_message

if TYPE_CHECKING:
    import aiosqlite
    from memory_server.models.conversation_search import Section
    from memory_server.services.legacy_store import LegacyStore

    from src.models.identity import AgentIdentity
    from src.services.earlier_messages import Trims
    from src.services.ui_conversation_reader import Talk

logger = logging.getLogger(__name__)


def _store(identity: AgentIdentity) -> LegacyStore:
    return get_manager().get_legacy_sync_service().get_store(identity)


async def _talk(db: aiosqlite.Connection, identity: AgentIdentity, session_id: str) -> Talk | None:
    """現在查得到的那一段；查不到是 None."""
    rows = [row async for row in SessionService.searchable(db, identity, only=session_id)]
    return await asyncio.to_thread(open_talk, rows[0]) if rows else None


class ConversationBeside:
    """讀一則時多帶的、前後幾則；都不丟例外，沒做成回 None 讓呈現那邊寫明."""

    async def read(self, identity: AgentIdentity, row: ConversationRow) -> list[Section] | None:
        """那一則的文字以外的每一份."""
        try:
            session_id = base_session_id(row.session_id)
            name = base_message_id(row.message_id)
            async with get_async_db() as db:
                talk = await _talk(db, identity, session_id)
                records = await of_message(db, session_id, name) if talk else []
            if row.source == "legacy":
                (held,) = await asyncio.to_thread(_store(identity).read_whole, [row.message_id], 0)
                node = held["metadata"]
            else:
                node = talk.extras(name) if talk else {}
            return await asyncio.to_thread(sections, node, row.content, records)
        except Exception as exc:  # 例外的內文可能有對話原文，只記種類
            logger.warning("Could not read what goes with a past message: %s", type(exc).__name__)
            return None

    async def around(
        self, identity: AgentIdentity, row: ConversationRow, count: int
    ) -> tuple[list[ConversationRow], list[ConversationRow]] | None:
        """同一條線上它前面與後面各 ``count`` 則，由舊到新；剪掉的也接得回去."""
        try:
            session_id = base_session_id(row.session_id)
            async with get_async_db() as db:
                talk = await _talk(db, identity, session_id)
            trims = await read_trims(session_id)
            return await asyncio.to_thread(_beside, talk, _store(identity), trims, row, count)
        except Exception as exc:
            logger.warning("Could not read around a past message: %s", type(exc).__name__)
            return None


def _beside(
    talk: Talk | None, store: LegacyStore, trims: Trims, row: ConversationRow, count: int
) -> tuple[list[ConversationRow], list[ConversationRow]]:
    """``row`` 所在那條線上前後各 ``count`` 則：剪掉的主幹接現在的對話；沒走的分支先往上接回主線."""
    session_id, name = base_session_id(row.session_id), base_message_id(row.message_id)
    nodes = talk.nodes if talk else {}
    here = {one.message_id: one for one in (*talk.line, *talk.others)} if talk else {}
    kept, above = {}, {}
    for place in (session_id, session_id + BRANCHES_SUFFIX):
        for row_id, up, _ in store.session_links(place):
            one = base_message_id(row_id)
            kept[one], above[one] = (row_id, place), up or above.get(one)
    trunk, _ = read_trunk(store, session_id, nodes, trims)
    cut = {base_message_id(row_id): (row_id, session_id) for row_id in reversed(trunk)}
    # 剪過的對話裡沒有上一則的（留下的第一則，和它的別的版本）：前面是剪掉的最後一則
    last = next(reversed(cut), None)
    above |= {key: node.parentId or last for key, node in nodes.items()}
    # 只存了文字的舊列沒記上一則；不在剪掉的主幹、也不在對話裡的（重建以前的）照存進去的先後
    loose = [
        one
        for one, (_, place) in kept.items()
        if place == session_id and not above[one] and one not in cut and one not in nodes
    ]
    kept |= cut  # 沒剪成又換過版本的兩邊都存過：主線上的用主線那一份
    order = [*cut, *(one.message_id for one in (talk.line if talk else []))]
    if name not in order:
        order = _through(name, order, above) or (loose if name in loose else [name])
    at = order.index(name)
    wanted = order[max(0, at - count) : at], order[at + 1 : at + 1 + count]
    texts = {
        one["id"]: one
        for one in store.read_texts(kept[key][0] for part in wanted for key in part if key in kept)
    }

    def shown(key: str) -> ConversationRow:
        if key in here:
            return here[key]
        row_id, place = kept[key]
        one = texts[row_id]
        at_ms, pasted = to_epoch_ms(one["timestamp"]), one["attachment"]["text"] or ""
        title = UNCHOSEN * (place != session_id) + (row.title or "").removeprefix(UNCHOSEN)
        return ConversationRow(
            "legacy", row_id, place, at_ms, one["role"], one["content"], title, len(pasted)
        )

    before, after = ([shown(key) for key in part if key in here or key in kept] for part in wanted)
    return before, after


def _through(name: str, order: list[str], above: dict[str, str | None]) -> list[str]:
    """經過 ``name`` 的那條線：往上到主線或最前面，往下到底；前後都沒有記錄時回空的."""
    path, top, line = [name], above.get(name), set(order)
    while top in above and top not in line and top not in path:
        path.insert(0, top)
        top = above[top]
    below = {up: key for key, up in above.items() if key not in line}
    while (down := below.get(path[-1])) is not None and down not in path:
        path.append(down)
    path = [*order[: order.index(top) + 1], *path] if top in line else path
    return path if len(path) > 1 else []
