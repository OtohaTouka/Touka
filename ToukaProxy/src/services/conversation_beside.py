"""以前的一則不只有文字：附件、插話、用過的工具，和它前後的幾則（ADR-0277 修訂）.

由記憶閘道交給 ``memory_tools(action="conversations")``。靈魂查得到的那一則才輪到這裡：對話走
``SessionService.searchable``、舊對話庫走它自己那一份，沒有第二套權限。完整紀錄（ADR-0382 決定 16）
也一樣：先在這兩個地方找到那一則才讀，找不到就當沒有；那段對話現在查不到，紀錄就不讀。
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Final

from memory_server.models.conversation_search import (
    BRANCHES_SUFFIX,
    Beside,
    ConversationRow,
    Further,
    base_message_id,
    base_session_id,
)
from memory_server.tools import get_manager
from memory_server.utils.legacy_time import to_epoch_ms

from src.services.earlier_messages import read_trims, read_trunk
from src.services.ui_conversation_reader import UNCHOSEN, in_dates, like_patterns, open_talk
from src.utils.async_db import SessionService, get_async_db
from src.utils.conversation_sections import (
    MOST,
    WANTED,
    ascii_lower,
    look_through,
    newest,
    own_words,
    recorded,
    sections,
)
from src.utils.time_utils import get_monotonic_ms
from src.utils.turn_record_body import unpack
from src.utils.turn_records_db import newest_records, of_message

if TYPE_CHECKING:
    from collections.abc import Sequence

    import aiosqlite
    from memory_server.models.conversation_search import Section
    from memory_server.services.legacy_store import LegacyStore

    from src.models.identity import AgentIdentity
    from src.services.earlier_messages import Trims
    from src.services.ui_conversation_reader import Talk

logger = logging.getLogger(__name__)

SEARCH_MS: Final = 5_000  # 完整紀錄最多找這麼久：要一筆一筆解開，三萬步、每步兩千字約 1 秒
ARCHIVE_MS: Final = 3_000  # 舊對話庫的附註：讀的時候別人寫不進去，寫的人最多等 5 秒
_KINDS: Final = {False: ("file",), True: ("step", "report")}


class _Limit:
    """每一筆比內容之前先問：日期在不在、時間到了沒；``until``：沒找的裡面最晚的時間，找完是 0."""

    def __init__(self, most_ms: int, start: int | None, end: int | None) -> None:
        self._stop_at, self._dates, self.until = get_monotonic_ms() + most_ms, (start, end), 0

    def __call__(self, timestamp: Any) -> bool:
        at = to_epoch_ms(timestamp)
        if not in_dates(at, *self._dates):
            return False
        if get_monotonic_ms() <= self._stop_at:
            return True
        self.until = max(self.until, at or 1)
        return False


def _store(identity: AgentIdentity) -> LegacyStore:
    return get_manager().get_legacy_sync_service().get_store(identity)


async def _talk(db: aiosqlite.Connection, identity: AgentIdentity, session_id: str) -> Talk | None:
    """現在查得到的那一段；查不到是 None."""
    rows = [row async for row in SessionService.searchable(db, identity, only=session_id)]
    return await asyncio.to_thread(open_talk, rows[0]) if rows else None


class ConversationBeside:
    """讀一則時多帶的、另外找到的、前後幾則；都不丟例外，沒做成回 None 讓呈現那邊寫明."""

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

    async def find(
        self,
        identity: AgentIdentity,
        query: str,
        role: str | None,
        start: int | None,
        end: int | None,
        source: str,
        near: Sequence[Beside],
    ) -> Further | None:
        """``near``（對話裡找到的）加上舊對話庫的附註與完整紀錄，各取最近的幾則."""
        try:
            needle, found, until = ascii_lower(query), [*near], 0
            if source != "ui":
                limit, patterns = _Limit(ARCHIVE_MS, start, end), like_patterns(query)
                found += await asyncio.to_thread(  # 連線在同一個執行緒開與關
                    lambda: look_through(
                        _store(identity).search_metadata(limit, *patterns), needle, role
                    )
                )
                until = limit.until
            if source != "legacy":
                limit = _Limit(SEARCH_MS, start, end)
                found += await _in_records(identity, needle, role, limit)
                until = max(until, limit.until)
            return Further(newest(found), until or None)
        except Exception as exc:
            logger.warning("Could not search beside past messages: %s", type(exc).__name__)
            return None


async def _in_records(
    identity: AgentIdentity, needle: bytes, role: str | None, limit: _Limit
) -> list[Beside]:
    """完整紀錄裡有整句的，附上的檔與工具各取最近幾則；找不到屬於哪一則的（他刪掉的）不算."""
    found: list[Beside] = []
    opened: dict[str, dict[str, ConversationRow]] = {}
    async with get_async_db() as db:
        talks = SessionService.searchable(db, identity, ("", ""))  # 只核對，不拿內容
        titles = {talk["id"]: talk["title"] async for talk in talks}
        await db.create_function("wanted", 1, limit)
        await db.create_function(
            "holds", 2, lambda size, body: needle in own_words(unpack(body, size) or {})
        )
        for tool in WANTED[role]:
            tried, enough = set(), len(found) + MOST
            async for one in newest_records(db, _KINDS[tool], [*titles]):
                key = one["session_id"], one["node_id"]
                if key in tried:
                    continue
                tried.add(key)
                row = await _row(db, identity, opened, one, titles[key[0]])
                if row is not None and needle not in ascii_lower(row.content):
                    hit = await asyncio.to_thread(recorded, one, {})
                    found.append(Beside(row, hit, one["created_at_ms"], tool))
                    if len(found) == enough:
                        break
    return found


async def _row(
    db: aiosqlite.Connection,
    identity: AgentIdentity,
    opened: dict[str, dict[str, ConversationRow]],
    record: dict[str, Any],
    title: str | None,
) -> ConversationRow | None:
    """紀錄屬於哪一則；對話與舊對話庫都沒有的（他刪掉的）是 None.

    ``opened``：這一次查詢解開過的對話。常見的詞會對到同一段的很多則，每則都重解要十幾秒。
    """
    session_id, name = record["session_id"], record["node_id"]
    if session_id not in opened:
        talk = await _talk(db, identity, session_id)
        rows = (*talk.line, *talk.others) if talk else ()
        opened[session_id] = {row.message_id: row for row in rows}
    if name in opened[session_id]:
        return opened[session_id][name]
    kept = await asyncio.to_thread(_store(identity).get_message, name)
    if kept is None or base_session_id(kept["session_id"]) != session_id:
        return None
    title = UNCHOSEN * (kept["session_id"] != session_id) + (title or "")
    at, role, content = record["created_at_ms"], kept["role"], kept["content"]
    return ConversationRow("legacy", name, kept["session_id"], at, role, content, title)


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
