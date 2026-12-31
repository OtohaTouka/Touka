"""已授權對話的純投影：目前祖先鏈的 user／assistant 文字，和旁邊的附件、插話、沒走的分支."""

import json
from typing import Any, Final, NamedTuple

from memory_server.models.conversation_search import (
    BRANCHES_SUFFIX,
    Beside,
    ConversationPage,
    ConversationRow,
    ConversationSearchError,
    conversation_key,
    sort_conversations,
)
from memory_server.utils.legacy_time import to_epoch_ms

from src.models.history import MessageNode, TreeHistory
from src.utils.conversation_sections import ascii_lower, look_through
from src.utils.environment_note import may_be_kept
from src.utils.turn_notices import NOTICE_ENVIRONMENT_CHANGED

UNCHOSEN: Final = "（沒走的版本）"  # 剪裁搬進舊對話庫時標題也加這個
_PATTERN_CHARS: Final = 1000  # 挑對話只比前面這麼多字：太長的樣式 SQLite 會拒絕


def like_patterns(query: str) -> tuple[str, str, str]:
    """存檔裡可能有這串字的對話才要解開：中文原樣存的、寫成跳脫的、只存了參數的各一個樣式.

    最後一種不可能有時是「-」：存檔不會只有這個字，一比就知道，不用把整段再掃一遍。
    """
    said = query[:_PATTERN_CHARS]
    raw, escaped = (json.dumps(said, ensure_ascii=one)[1:-1] for one in (False, True))
    kept = [one.translate({92: r"\\", 37: r"\%", 95: r"\_"}) for one in (raw, escaped)]
    told = f'%"{NOTICE_ENVIRONMENT_CHANGED}"%' if may_be_kept(query) else "-"
    return f"%{kept[0]}%", f"%{kept[1]}%", told


def _row(row: dict[str, Any], node: MessageNode, session_id: str) -> ConversationRow:
    attachment = (node.model_extra or {}).get("attachment")
    attachment = attachment if isinstance(attachment, dict) else {}
    text = attachment.get("text")
    return ConversationRow(
        source="ui",
        message_id=node.id,
        session_id=session_id,
        timestamp_ms=to_epoch_ms(node.timestamp),
        role=node.role,
        content=node.content or "",
        title=UNCHOSEN * (session_id != row["id"]) + (row["title"] or ""),
        attached=len(text) if isinstance(text, str) else 0,
        photo=attachment.get("type") == "image",
    )


def _said(node: MessageNode) -> bool:
    return node.role in {"user", "assistant"} and isinstance(node.content, str)


def _chain(tree: TreeHistory) -> list[MessageNode]:
    """目前這條線，由新到舊；斷鏈、循環及節點 ID 矛盾都不能當成空."""
    current, seen = tree.currentId, {}
    while current is not None:
        node = tree.messages.get(current)
        if current in seen or node is None or node.id != current:
            raise ConversationSearchError("internal_error")
        seen[current] = node
        current = node.parentId
    return [*seen.values()]


def project_conversation(row: dict[str, Any]) -> list[ConversationRow]:
    """先驗樹型別，再驗目前鏈；由舊到新."""
    return open_talk(row).line


class Talk(NamedTuple):
    """解開的一段對話：目前這條線由舊到新，沒走的分支另放；``nodes`` 是每一則存著的全部."""

    line: list[ConversationRow]
    others: list[ConversationRow]
    nodes: dict[str, MessageNode]
    owner: str | None = None  # 這段對話的主人（帳號）

    def extras(self, name: str) -> dict[str, Any]:
        """這一則的附件、插話、步驟；不在這段對話裡是空的."""
        return (self.nodes[name].model_extra or {}) if name in self.nodes else {}

    def held(self, *dates: int | None) -> list[tuple[ConversationRow, dict[str, Any]]]:
        """這幾天的每一則和它的附件、插話、步驟，由新到舊；沒走的分支也算."""
        every = [one for one in (*self.line, *self.others) if in_dates(one.timestamp_ms, *dates)]
        return [(one, self.extras(one.message_id)) for one in sort_conversations(every, False)]


def open_talk(row: dict[str, Any]) -> Talk:
    """樹讀不懂、斷鏈、循環都往上拋，不當成沒有."""
    tree = TreeHistory.model_validate(json.loads(row["messages"]))
    line = [_row(row, node, row["id"]) for node in reversed(_chain(tree)) if _said(node)]
    chosen, apart = {one.message_id for one in line}, row["id"] + BRANCHES_SUFFIX
    others = [
        _row(row, node, apart)
        for key, node in tree.messages.items()
        if key not in chosen and node.id == key and _said(node)
    ]
    return Talk(line, others, tree.messages, row.get("owner_user_id"))


def look_in(
    row: dict[str, Any], query: str, role: str | None, start: int | None, end: int | None,
    ref: str | None,
) -> tuple[list[ConversationRow], tuple[Beside, ...]]:
    """一段對話目前這條線，和附件、插話、步驟、沒走的分支裡有整句的；``ref``：只要這一則，分支也算."""
    talk = open_talk(row)
    if ref is not None:
        return [one for one in (*talk.line, *talk.others) if one.ref == ref], ()
    held = talk.held(start, end) if query else ()
    return talk.line, look_through(held, ascii_lower(query), role)


def in_dates(at: int | None, start: int | None, end: int | None) -> bool:
    """沒有給日期的都算；時間不明的，給了日期就不算."""
    if start is None and end is None:
        return True
    return at is not None and (start is None or at >= start) and (end is None or at <= end)


def conversation_page(
    rows: list[ConversationRow],
    query: str,
    role: str | None,
    date_start: int | None,
    date_end: int | None,
    oldest_first: bool,
    limit: int,
    offset: int,
) -> ConversationPage:
    """文字比對沿 SQLite LIKE 的 ASCII 大小寫語意，先篩完整文字再切頁。"""
    needle = ascii_lower(query)
    matching = [
        row
        for row in rows
        if role in (None, row.role) and (not needle or needle in ascii_lower(row.content))
    ]
    selected = [row for row in matching if in_dates(row.timestamp_ms, date_start, date_end)]
    ordered = sort_conversations(selected, oldest_first)
    return ConversationPage(
        len(ordered),
        ordered[offset : offset + limit],
        sum(row.timestamp_ms is None for row in matching),
        # 文字與角色符合的全部訊息（不套日期），給舊對話庫去重（ADR-0305）
        frozenset(conversation_key(row.session_id, row.message_id) for row in matching),
    )
