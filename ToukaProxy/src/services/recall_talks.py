"""自動想起讀哪些對話、哪幾則（ADR-0385）：建索引和放出去之前的核對用同一套規則.

能放給這個人看的只有：綁在這個靈魂、範圍標記有效、不是社群頻道、主人是他（主人不明的，只有這個靈魂
沒有別的擁有者時才算）的對話，目前這條線上的每一則，加上剪掉的主幹（``trimmed_trunk``，和往上滑看到的
一樣）。沒走的分支、別人的那一輪、系統寫的、工具結果都不收。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from memory_server.models.conversation_search import base_message_id, conversation_ref
from memory_server.tools import get_manager
from memory_server.utils.legacy_time import to_epoch_ms

from src.models.identity import AgentIdentity
from src.services.agent_service import agent_service
from src.services.authorization_gateway import has_another_owner
from src.services.earlier_messages import read_trims, read_trunk
from src.utils.async_db import (
    PLACEHOLDER_PROJECT_ID,
    get_async_db,
    refuse_during_restore,
    soul_session_agents,
)
from src.utils.history_manager import get_linear_messages_from_tree
from src.utils.interjection_notes import without_notes
from src.utils.owner_message import content_fingerprint
from src.utils.sent_messages_db import authors_of
from src.utils.session_scope import (
    is_retired_session,
    is_searchable_session,
    is_sns_channel,
    made_here,
)
from src.utils.turn_notices import NOTICE_RECALLED
from src.utils.user_intent import HEARTBEAT_INIT_PREFIX, PULSE_NUDGE_PREFIX, said_in

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence

    from memory_server.services.legacy_store import LegacyStore

    from src.services.earlier_messages import Trims

HIM, PASTED, UNSURE, SOUL = "he", "pasted", "unsure", "you"  # 誰說的：他、他貼的、不確定、靈魂
REPLY = "reply"  # 主人打開的舊對話裡的回覆：可能是別的靈魂或一般模型說的
WOKE = "woke"  # 靈魂自己醒來時說的（心跳）：那一輪沒有人說話
_WAKING: Final = (HEARTBEAT_INIT_PREFIX, PULSE_NUDGE_PREFIX)  # 心跳叫醒靈魂的那幾種開頭
_SESSIONS: Final = (
    "SELECT id, owner_user_id, session_scope_version FROM user_sessions "
    "WHERE agent_id IN (?, ?) AND session_scope_version IN (1, 2) "
    "ORDER BY COALESCE(last_activity_at, updatedAt) DESC"
)
_THESE: Final = (
    "SELECT id, owner_user_id, session_scope_version FROM user_sessions "
    "WHERE agent_id IN (?, ?) AND id IN (SELECT value FROM json_each(?))"
)
_PAIRS: Final = (
    "SELECT agent_id, owner_user_id FROM user_sessions "
    "WHERE session_scope_version IN (1, 2) AND agent_id IS NOT NULL AND owner_user_id IS NOT NULL "
    "GROUP BY agent_id, owner_user_id ORDER BY MAX(COALESCE(last_activity_at, updatedAt)) DESC"
)
_SESSION: Final = (
    "SELECT s.id, s.title, s.messages, s.owner_user_id, s.session_scope_version, "
    "p.id AS project_id, p.name AS project FROM user_sessions s "
    "LEFT JOIN projects p ON p.id = s.project_id AND p.id != ? "
    "AND (p.owner_user_id IS NULL OR p.owner_user_id = ?) "  # 別人的專案他看不到，當成沒有專案
    "WHERE s.id = ? AND s.agent_id IN (?, ?)"
)
_IN_PROJECT: Final = "SELECT id FROM user_sessions WHERE project_id = ?"
# 不看綁在哪個靈魂：對話換綁了，仍要知道它的主人是誰
_SOURCES: Final = (
    "SELECT id, owner_user_id, session_scope_version FROM user_sessions "
    "WHERE id IN (SELECT value FROM json_each(?))"
)


@dataclass(frozen=True, slots=True)
class Viewer:
    """誰在對哪個靈魂說話；``shared``：這個靈魂還有別的擁有者（一次操作只查一次帳號檔）."""

    soul: AgentIdentity
    person: str
    shared: bool

    def owns(self, owner: str | None) -> bool:
        """這段對話的主人是不是他；主人不明的，要這個靈魂沒有別的擁有者才算."""
        return owner == self.person or (owner is None and not self.shared)

    def may_see(self, row: Any) -> bool:
        """這一列對話能不能放給他看."""
        found = is_searchable_session(row) and not is_sns_channel(row["id"])
        return found and self.owns(row["owner_user_id"])


async def viewer_of(soul: AgentIdentity, person: str) -> Viewer:
    """現在的樣子；換主人、多一位擁有者，下一次就看得到."""
    return Viewer(soul, person, await asyncio.to_thread(has_another_owner, soul, person))


@dataclass(frozen=True, slots=True)
class Line:
    """以前的一則裡，一個人說的那段字（一則可能有好幾段：打的字、貼上的長文、插話）."""

    node_id: str
    who: str
    text: str
    at: int  # 毫秒；不明是 0
    ref: str  # ``memory_tools`` 讀全文用的 message_ref
    moved: bool  # 已經搬進舊對話庫
    recalled: bool  # 那一輪系統想起過東西

    @property
    def by_him(self) -> bool:
        """確定是他送的；貼上的長文、不確定誰說的都不算."""
        return self.who == HIM


@dataclass(frozen=True, slots=True)
class Moved:
    """剪掉的主幹算到哪：之後沒有新存的、剪點沒變、當時還在對話裡的也都在，就不用重算（家可能有好幾萬則）."""

    last: int  # 舊對話庫裡這段的最後一列
    trims: Trims  # 從哪一列開始算、每次剪到哪一則
    beside: frozenset[str]  # 存過、對話裡也還有的
    rows: dict[str, str]  # 列編號 → 它在哪一則 user 底下；由舊到新


@dataclass(frozen=True, slots=True)
class Talk:
    """一段能放給這個人看的對話；``moved`` 就是傳進來的 ``known`` 時，``lines`` 不含剪掉的部分."""

    session_id: str
    title: str
    lines: tuple[Line, ...]
    moved: Moved
    project_id: str | None = None  # 現在屬於他看得到的哪個專案；專案刪掉以後就是沒有
    project: str = ""  # 專案現在的名稱


async def recallable_sessions(viewer: Viewer, among: Iterable[str] | None = None) -> list[str]:
    """能放給這個人看的對話，最近用過的在前；``among`` 有給就只看這幾段。還原中丟例外."""
    refuse_during_restore()
    agents = soul_session_agents(viewer.soul)
    found = (_SESSIONS, agents) if among is None else (_THESE, (*agents, json.dumps([*among])))
    async with get_async_db() as db:
        rows = await db.execute_fetchall(*found)
    return [row["id"] for row in rows if viewer.may_see(dict(row))]


async def sessions_in(project_id: str) -> set[str]:
    """這個專案的對話；只拿來排先後，能不能放另外核對."""
    async with get_async_db() as db:
        return {row["id"] for row in await db.execute_fetchall(_IN_PROJECT, (project_id,))}


async def may_bring_up(
    viewer: Viewer, notes: Mapping[str, Sequence[Sequence[Mapping[str, Any]] | None]]
) -> set[str]:
    """靈魂記下的事（編號 → 每一版的來源）裡，能放給這個人看的：每一版都要有一個來源能放.

    同一版的來源都是一字不差的同一句（ADR-0401），有一個就夠。來源要是能放給他看的對話，而且叫它記的
    那一則不是別人親手送的。分不出是誰的（沒有來源、那段對話已經刪掉、那一則沒有送出紀錄、記的時候字
    已經不是他送出的），和主人不明的對話一樣，這個靈魂沒有別的擁有者才放。
    """
    refuse_during_restore()
    told = [sources for versions in notes.values() for sources in versions]
    named = {one["session_id"] for sources in told for one in sources or ()}
    async with get_async_db() as db:
        rows = await db.execute_fetchall(_SOURCES, (json.dumps([*named]),))
        talks = {row["id"]: dict(row) for row in rows if viewer.may_see(dict(row))}
        gone = named - {row["id"] for row in rows}
        authors = {key: await authors_of(db, key) for key in talks}

    def his(source: Mapping[str, Any]) -> bool:
        key = source["session_id"]
        if key in gone:
            return viewer.owns(None) and not (is_sns_channel(key) or is_retired_session(key))
        node_id = base_message_id(source["message_id"])
        author, words = authors.get(key, {}).get(node_id, (None, None))
        if author == viewer.person and words != source["content_sha256"]:
            author = None  # 他送出以後字被改過：和決定 6 一樣，分不出是誰說的
        return key in talks and viewer.owns(author)

    return {
        key for key, versions in notes.items()
        if all(any(map(his, one)) if one else viewer.owns(None) for one in versions)
    }


async def recent_pairs(most: int) -> list[tuple[AgentIdentity, str]]:
    """最近說過話的（靈魂, 人），最近的在前；一般模型的對話不算，同一個靈魂的兩種寫法算一個."""
    refuse_during_restore()
    async with get_async_db() as db:
        rows = await db.execute_fetchall(_PAIRS)
    pairs: dict[tuple[str, str], None] = {}
    for row in rows:
        passport = agent_service.identify_agent(row["agent_id"])
        if passport and passport.get("is_toukasoul"):
            pairs[passport["agent_id"], row["owner_user_id"]] = None
    return [(AgentIdentity(agent_id=agent), person) for agent, person in [*pairs][:most]]


async def read_talk(
    viewer: Viewer,
    session_id: str,
    *,
    known: Moved | None = None,
    only: Collection[str] | None = None,
) -> Talk | None:
    """讀一段現在的樣子；不在了、換綁了、不是他的回 None，讀取失敗往外丟.

    ``known``：上次的 ``Talk.moved``，沒變就不重算、也不重讀剪掉的部分。``only``：放之前核對用，
    剪掉的部分只讀這幾則（還在對話裡的本來就整棵讀）。
    """
    refuse_during_restore()
    async with get_async_db() as db:
        agents = soul_session_agents(viewer.soul)
        asked = (PLACEHOLDER_PROJECT_ID, viewer.person, session_id, *agents)
        cursor = await db.execute(_SESSION, asked)
        row = await cursor.fetchone()
        if row is None or not viewer.may_see(dict(row)):
            return None
        authors = await authors_of(db, session_id)
    trims = await read_trims(session_id)
    store = get_manager().get_legacy_sync_service().get_store(viewer.soul)
    return await asyncio.to_thread(_talk, viewer, dict(row), authors, store, trims, known, only)


def _under(messages: Iterable[tuple[str, Any]], asked: str = "") -> dict[str, str]:
    """每一則在哪一則 user 底下：靈魂的回覆和裡面的插話，看它前面最近的那則."""
    found = {}
    for name, role in messages:
        asked = name if role == "user" else asked
        found[name] = asked
    return found


def _moved(
    store: LegacyStore, session_id: str, in_tree: list[str], trims: Trims, known: Moved | None
) -> Moved:
    last, here = store.last_row(session_id), set(in_tree)
    if known and (known.last, known.trims) == (last, trims) and known.beside <= here:
        return known
    trunk, roles = read_trunk(store, session_id, in_tree, trims)
    beside = here.intersection(map(base_message_id, roles))
    under = _under((row, roles[row]) for row in reversed(trunk))
    return Moved(last, trims, frozenset(beside), under)


def _talk(
    viewer: Viewer,
    row: dict[str, Any],
    authors: dict[str, tuple[str, str]],
    store: LegacyStore,
    trims: Trims,
    known: Moved | None,
    only: Collection[str] | None,
) -> Talk:
    session_id, tree = row["id"], json.loads(row["messages"] or "{}")
    moved = _moved(store, session_id, [*(tree.get("messages") or ())], trims, known)
    here = get_linear_messages_from_tree(tree)
    asked = next(reversed(moved.rows.values()), "")
    under = moved.rows | _under(((str(node.get("id")), node.get("role")) for node in here), asked)
    if only is not None:  # 連上面那一則一起讀，才知道是不是靈魂自己醒來的那一輪
        both = {*only, *(under.get(row_id) for row_id in only)}
        wanted = [row_id for row_id in moved.rows if row_id in both]
    else:
        wanted = [] if moved is known else [*moved.rows]
    nodes = [(str(node.get("id")), node, True) for node in store.read_texts(wanted)]
    nodes += [(str(node.get("id")), node, False) for node in here]
    soul, woke = (SOUL, WOKE) if made_here(row) else (REPLY, REPLY)
    woken = {
        key for key, node, _ in nodes
        if node.get("role") == "user" and str(node.get("content")).startswith(_WAKING)
    }
    lines = [
        line
        for key, node, gone in nodes if only is None or not gone or key in only
        for line in _lines(viewer, session_id, node, authors, under, gone=gone,
                           soul=woke if under[key] in woken else soul)
    ]
    of = row.get("project_id"), row.get("project") or ""
    return Talk(session_id, row["title"] or "", tuple(lines), moved, *of)


def _dicts(node: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """存檔的樹是前端寫的：不是清單、不是物件的都跳過."""
    items = node.get(key)
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _lines(
    viewer: Viewer,
    session_id: str,
    node: dict[str, Any],
    authors: dict[str, tuple[str, str]],
    under: dict[str, str],
    *,
    gone: bool,
    soul: str,
) -> Iterator[Line]:
    """一則裡能收的字：他送的、他貼上的長文、插話、靈魂說的.

    別人送的那一輪整輪不收，連靈魂的回覆與插話（只有開始那一輪的人能插話）。這個靈魂有別的擁有者時，
    他們也存得了這段對話：有送出紀錄、字也和送出時一樣的才算他說的，其他的（紀錄 2026-12 才開始有、
    還原後會清空；插話和貼上的長文沒有指紋可以核對）標成不確定。
    """
    node_id, role, content = str(node.get("id")), node.get("role"), node.get("content")
    author, sent = authors.get(base_message_id(under[node_id]), (None, None))
    if not isinstance(content, str) or author not in (None, viewer.person):
        return
    his = not viewer.shared or (role == "user" and content_fingerprint(content) == sent)
    sender = HIM if his else UNSURE
    if role == "user":
        attachment = node.get("attachment")
        pasted = attachment.get("text") if isinstance(attachment, dict) else None
        source = UNSURE if viewer.shared else PASTED
        parts = [(sender, said_in(node)), (source, pasted if isinstance(pasted, str) else "")]
    elif role == "assistant":
        said = without_notes(node)["content"] if gone else content  # 換家存的已經併過插話與記號
        added = [one for one in _dicts(node, "interjections") if one.get("status") == "delivered"]
        parts = [(soul, said), *((sender, str(one.get("text") or "")) for one in added)]
    else:
        return
    ref = conversation_ref(session_id, node_id, role, content)
    at = to_epoch_ms(node.get("timestamp")) or 0
    recalled = any(notice.get("kind") == NOTICE_RECALLED for notice in _dicts(node, "notices"))
    for who, text in parts:
        if text := text.strip():
            yield Line(node_id, who, text, at, ref, gone, recalled)
