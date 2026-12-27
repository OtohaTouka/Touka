"""依日期、內容與角色查自己的 UI／legacy 對話，或讀查到的一則全文；結果包在歷史資料界線裡。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from memory_server.config_utils import get_resource_proxy
from memory_server.models.conversation_search import ConversationSearchError, sort_conversations
from memory_server.utils.historical_data import wrap_historical_data
from memory_server.utils.legacy_time import format_taipei, seconds_range_to_ms
from memory_server.utils.memory_worker import run_memory_job

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity

    from memory_server.models.conversation_search import ConversationPage, ConversationRow
    from memory_server.services.manager import MemoryManager

LEGACY_CONVERSATION_SOURCE = "legacy_conversation"
# 每則只給開頭一段；標題另外截短
PREVIEW_CHARS = 300
TITLE_CHARS = 80
# 讀全文一段幾個字：加上說明、界線標記全部中和後，仍在給模型的工具結果上限（4 萬字）以內
FULL_TEXT_PART_CHARS = 20_000
# 合併查詢向每個來源要 offset＋page_size 筆；夾在 SQLite 整數上限內，極大 offset 回空頁而不是錯誤。
SQLITE_MAX_INTEGER = 2**63 - 1
_SOURCE_TAGS = {
    "legacy": LEGACY_CONVERSATION_SOURCE,
    "ui": "chat_conversation",
    "all": "conversation_search",
}
_ROLE_LABELS = {"user": "使用者", "assistant": "你"}
_TIME_NOTE = "時間說明：舊對話庫裡原本沒有時間的訊息，時間記成匯入那天。"
_UI_NOTE = "UI 時間來自對話紀錄，可能是裝置時鐘。按對話歸屬整理，不代表逐則作者已驗證。"


async def search_conversations(
    identity: AgentIdentity,
    manager: MemoryManager,
    query: str = "",
    date_start: str | None = None,
    date_end: str | None = None,
    role: str | None = None,
    page_size: int = 10,
    offset: int = 0,
    source: str | None = None,
    message_ref: str | None = None,
    part: int = 1,
    **kwargs: Any,
) -> str:
    """每來源先取足候選，合併後才套公開 offset；任一來源失敗不回部分結果。

    有 ``message_ref`` 時從同一個查詢看得到的全部訊息裡挑出那一則，回它的第 ``part`` 段。
    """
    _ = kwargs
    source = source or "all"
    start_s, end_s = manager.normalize_time_range(date_start, date_end)
    start_ms, end_ms = seconds_range_to_ms(start_s, end_s)
    oldest_first = bool(date_start or date_end)
    limit = offset + page_size if source == "all" else page_size
    if message_ref is not None:
        limit = SQLITE_MAX_INTEGER
    parameters = {
        "query": query,
        "role": role,
        "date_start": start_ms,
        "date_end": end_ms,
        "oldest_first": oldest_first,
        "limit": min(limit, SQLITE_MAX_INTEGER),
        "offset": 0 if source == "all" else offset,
    }
    pages = []
    if source != "legacy":
        pages.append(await get_resource_proxy().query_ui_conversations(identity, **parameters))
    # 合併查詢時，聊天對話裡已有的同一則不再從舊對話庫算一次（ADR-0305）；只查舊對話庫時照實全列。
    # 讀一則不去重：文字一樣編號就一樣，先讀到聊天對話那份；文字不同的，帶條件的查詢本來就會列出
    merged = source == "all" and message_ref is None
    exclude = pages[0].matched_keys if merged else frozenset()
    if source != "ui":
        pages.append(  # 舊對話庫在記憶工作者上讀；UI 對話要 await，留在主迴圈
            await run_memory_job(
                lambda: manager.get_legacy_sync_service()
                .get_store(identity)
                .query_messages(**parameters, exclude_keys=exclude, ref=message_ref)
            )
        )
    if message_ref is not None:
        return _format_part(pages, source, message_ref, part)
    total = sum(page.total for page in pages)
    unknown = sum(page.unknown_time_count for page in pages)
    rows = sort_conversations([row for page in pages for row in page.rows], oldest_first)
    if source == "all":
        rows = rows[offset : offset + page_size]
    span = f"{date_start or '最早'}～{date_end or '最新'}（Asia/Taipei）"
    order = "舊到新" if oldest_first else "新到舊"
    label = {
        "legacy": "舊對話庫（legacy）",
        "ui": "聊天對話（ui）",
        "all": "舊對話庫（legacy）與聊天對話（ui）",
    }[source]
    notes = [_TIME_NOTE] if source == "legacy" else [_UI_NOTE]
    if source == "all":
        notes.append(_TIME_NOTE)
    if oldest_first:
        notes.append(f"可見且符合 role／query，但無法按日期判定：{unknown}")
    header = f"已查：{label}｜日期：{span}｜共 {total} 則，{order}\n" + "\n".join(notes)
    if not rows:
        if total == 0:
            return f"{header}\n沒有符合的{'舊對話' if source == 'legacy' else '對話'}。"
        return f"{header}\n這一頁沒有訊息（offset={offset} 超過總數）。"
    lines = [_format_row(offset + number, row) for number, row in enumerate(rows, 1)]
    body = wrap_historical_data(_SOURCE_TAGS[source], "\n".join(lines))
    end = offset + len(rows)
    more = f"\n還有 {total - end} 則：用 offset={end} 看下一頁。" if total > end else ""
    if any(len(row.content) > PREVIEW_CHARS for row in rows):
        more += (
            '\n附 message_ref 的只列出開頭；要讀全文，再用一次 action="conversations"，'
            f"帶那一則的 message_ref{_scope(source)}，其他條件都不給。"
        )
    return f"{header}\n這頁是第 {offset + 1}–{end} 則。\n{body}{more}"


def _format_part(pages: list[ConversationPage], source: str, ref: str, part: int) -> str:
    """查得到的訊息裡編號是 ``ref`` 的那一則的第 ``part`` 段；沒有這一則時不說原因。"""
    row = next((row for page in pages for row in page.rows if row.ref == ref), None)
    if row is None:
        raise ConversationSearchError("resource_not_found")
    total = len(row.content)
    parts = -(-total // FULL_TEXT_PART_CHARS)
    header = f"全文共 {total} 字，分 {parts} 段"
    if part > parts:
        return f"{header}；沒有第 {part} 段。"
    start = (part - 1) * FULL_TEXT_PART_CHARS
    text = row.content[start : start + FULL_TEXT_PART_CHARS]
    header += f"，這是第 {part} 段（第 {start + 1}–{start + len(text)} 字）。"
    if part > 1:  # 附件標記只在它開始的那一段，後面的段光看說話的人會以為是他自己寫的
        header += "這一段從中間接續，可能是附件或引用的內容，不一定是說話的人自己寫的。"
    note = _TIME_NOTE if row.source == "legacy" else _UI_NOTE
    body = wrap_historical_data(_SOURCE_TAGS[row.source], f"{_row_heading(row)}\n{text}")
    more = "這是最後一段。"
    if part < parts:
        more = f'還沒完：用 message_ref="{ref}"{_scope(source)}、part={part + 1} 讀下一段。'
    return f"{header}\n{note}\n{body}\n{more}"


def _scope(source: str) -> str:
    """接著讀時要給一樣的 ``source``；查全部來源的不用寫."""
    return "" if source == "all" else f'、source="{source}"'


def _format_row(number: int, row: ConversationRow) -> str:
    """一則：開頭那行與內容開頭；截短的另附全文字數與編號."""
    content = row.content
    if len(content) <= PREVIEW_CHARS:
        return f"{number}. {_row_heading(row)}\n   「{content}」"
    return (
        f"{number}. {_row_heading(row)}\n   「{content[:PREVIEW_CHARS]}…」"
        f"（全文 {len(content)} 字，message_ref={row.ref}）"
    )


def _row_heading(row: ConversationRow) -> str:
    """時間（台北）、誰說的、來源、所屬對話標題."""
    when = format_taipei(row.timestamp_ms, unknown="未知時間")
    speaker = (
        "助理"
        if row.source == "ui" and row.role == "assistant"
        else _ROLE_LABELS.get(row.role, row.role)
    )
    title = str(row.title or "未命名")[:TITLE_CHARS]
    return f"({when}) [{speaker}] [{row.source}] 對話「{title}」"
