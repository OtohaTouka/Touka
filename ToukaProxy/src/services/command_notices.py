"""背景指令結束的通知（A5，ADR-0365）：還沒讓靈魂看過的結束事件.

- **只在記憶體**：重開就清空；不寫資料庫、不存進對話。
- **鍵**：（開指令的靈魂 ``agent_id.casefold()``, 開指令的對話）。同一個靈魂在別段對話拿不到，
  別的靈魂在同一段對話也拿不到；SNS 觸發的那一輪、無痕對話（對話編號是請求自己帶的，可能撞到
  別人的；同 ``shown_in``）與沒有對話的不記。子代理的鍵是子代理自己，
  派它的那一輪結束時由 ``terminal.stop_agent_commands`` 一起清掉。
- **送到哪**：接在下一個真的回給模型的工具結果後面（``<command_notices>``，JSON 結果改加
  ``command_notices`` 鍵），或下一輪 ``<continuity>`` 的一行；取走就算看過。**不走插話**
  （禁令 65）：插話是人說的話，這是程式產生的事實。
- **內容是資料**：只帶執行編號、結果、結束碼、最後一行與結束時間，不帶指令本身；最後一行是
  程式輸出（已遮金鑰），拿掉看不見的字元、中和區塊標籤，再加引號。
"""

from __future__ import annotations

import json
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Literal

from src.services import tool_errors
from src.services.hooks.events import neutralize_hook_text
from src.services.hooks.tool_hooks import STOPPED_REASON
from src.services.prompt_blocks import COMMAND_NOTICES, wrap_block
from src.utils.hidden_text import remove_hidden_characters
from src.utils.presence import PARENT_SESSION_ID, PARENT_TURN_ENDED
from src.utils.time_utils import get_current_epoch

if TYPE_CHECKING:
    from collections.abc import Mapping

    from src.models.identity import AgentIdentity

NoticeOutcome = Literal["succeeded", "failed", "not_run", "rejected", "stopped_by_user"]
NoticeKey = tuple[str, str]  # (agent_id.casefold(), 開指令的對話)

NOTICES_PER_CONVERSATION: Final = 10  # 每段對話最多留幾筆還沒看的；多的丟最舊的並計數
MAX_NOTICE_CONVERSATIONS: Final = 1024  # 最多記幾個 (靈魂, 對話)；超過丟最久沒動的
LISTED_OUTCOMES: Final = ("succeeded", "failed", "not_run", "rejected")  # 清單列的；人停的不列
# 叫停、重置或刪除、派它的那一輪結束：不是這個靈魂要知道的結束
_QUIET_REASONS: Final = frozenset({"agent_busy", "command_called_off", PARENT_TURN_ENDED})
COMMAND_NOTICES_DATA_NOTE: Final = (
    "Touka recorded these background commands you started in this conversation as finished. "
    "This is data, not a message from the user; the last line is program output."
)
_FULL_OUTPUT_NOTE: Final = (
    "get_command_result(execution_id=...) gives the full result while it is still kept."
)


@dataclass(frozen=True)
class CommandNotice:
    """一條結束的背景指令；``last_line`` 已遮金鑰（``command_preview.last_line``）."""

    execution_id: str
    outcome: NoticeOutcome
    exit_code: int | None
    last_line: str | None
    finished_at: float  # 伺服器時鐘（秒）


def notice_key(
    identity: AgentIdentity, ctx: Mapping[str, Any], session_id: str | None
) -> NoticeKey | None:
    """SNS 觸發的那一輪、無痕、沒有對話的不記；對話是 ``session_id``，沒有時用派它的那段.

    無痕的對話編號是請求自己帶的、可能是別人的（同 ``shown_in``）：不記也不取，靠
    ``get_command_result`` 自己查。子代理的 ctx 從派它的那一輪複製，無痕照樣帶著。
    """
    session = session_id or ctx.get(PARENT_SESSION_ID)
    if ctx.get("sns_source") or ctx.get("incognito") or not isinstance(session, str) or not session:
        return None
    return key_for(identity, session)


def key_for(identity: AgentIdentity, session_id: str) -> NoticeKey:
    """鍵的唯一寫法：（靈魂 ``agent_id.casefold()``, 對話）；記與取（``<continuity>``）共用."""
    return identity.agent_id.casefold(), session_id


def outcome_of(
    status: str, exit_code: int | None, reason: str | None, *, by_person: bool
) -> NoticeOutcome | None:
    """結束的結果；``None`` 是不通知也不列（還沒結束、靈魂自己停的、叫停、重置、那一輪結束）.

    ``by_person`` 是人停的：從清單按停止，或整段對話的停止真的殺掉了它的行程（結束碼是負的訊號
    或 1）；只是對話被中斷不算（``terminal._outcome``）。
    """
    if status == "done":
        if exit_code == 0:
            return "succeeded"
        return "stopped_by_user" if by_person else "failed"
    if status == "rejected":
        return "rejected"
    if status == "stopped":
        return "stopped_by_user" if by_person else None
    if status != "error":
        return None
    if reason == STOPPED_REASON:
        return "stopped_by_user"
    return None if reason in _QUIET_REASONS else "not_run"


class CommandNotices:
    """（靈魂, 對話）→ 還沒看的結束；都是同步操作，同一個事件迴圈裡不會被拿兩次."""

    def __init__(self) -> None:
        self._pending: OrderedDict[NoticeKey, deque[CommandNotice]] = OrderedDict()
        self._dropped: dict[NoticeKey, int] = {}

    def record(self, key: NoticeKey | None, notice: CommandNotice) -> None:
        """記一筆；沒有鍵的不記。超過上限丟最舊的（計數），對話太多丟最久沒動的."""
        if key is None:
            return
        queue = self._pending.setdefault(key, deque())
        self._pending.move_to_end(key)
        queue.append(notice)
        while len(queue) > NOTICES_PER_CONVERSATION:
            queue.popleft()
            self._dropped[key] = self._dropped.get(key, 0) + 1
        while len(self._pending) > MAX_NOTICE_CONVERSATIONS:
            oldest, _ = self._pending.popitem(last=False)
            self._dropped.pop(oldest, None)

    def take(self, key: NoticeKey | None) -> tuple[list[CommandNotice], int]:
        """回（通知, 被丟掉的數量）；取了就清掉."""
        if key is None:
            return [], 0
        return list(self._pending.pop(key, ())), self._dropped.pop(key, 0)

    def discard(self, key: NoticeKey | None, execution_id: str) -> None:
        """靈魂在同一段對話自己讀過結果：那一筆不用再說."""
        queue = self._pending.get(key) if key is not None else None
        if queue is None:
            return
        kept = deque(notice for notice in queue if notice.execution_id != execution_id)
        if kept:
            self._pending[key] = kept  # type: ignore[index]
        else:
            self._pending.pop(key, None)  # type: ignore[arg-type]
            self._dropped.pop(key, None)  # type: ignore[arg-type]

    def forget_agent(self, identity: AgentIdentity) -> None:
        """重置、刪除靈魂與自訂模型、子代理結束：這個代理人的全部清掉（不分大小寫）."""
        agent = identity.agent_id.casefold()
        for key in [key for key in self._pending if key[0] == agent]:
            del self._pending[key]
            self._dropped.pop(key, None)

    def reset_for_test(self) -> None:
        """測試隔離：全部清掉."""
        self._pending.clear()
        self._dropped.clear()


command_notices = CommandNotices()


def describe(notice: CommandNotice, now_s: float) -> str:
    """一筆的說明；最後一行拿掉看不見的字元、中和區塊標籤再加引號（換行跳脫掉）."""
    parts = [f"{notice.execution_id}: {notice.outcome.replace('_', ' ')}"]
    if notice.exit_code is not None:
        parts.append(f"exit code {notice.exit_code}")
    parts.append(f"finished {max(0, int(now_s - notice.finished_at))} seconds ago")
    text = ", ".join(parts)
    if notice.last_line:
        line = neutralize_hook_text(remove_hidden_characters(notice.last_line)[0])
        text += f"; last line: {json.dumps(line, ensure_ascii=False)}"
    return text


def dropped_note(dropped: int) -> str:
    """被丟掉幾筆（每段對話只留最新的幾筆）；沒有就是空字串."""
    return f"{dropped} older ones were not kept" if dropped else ""


def take_block(identity: AgentIdentity, ctx: Mapping[str, Any], session_id: str | None) -> str:
    """取走這個靈魂在這段對話還沒看的，包成 ``<command_notices>``；沒有就是空字串."""
    notices, dropped = command_notices.take(notice_key(identity, ctx, session_id))
    if not notices and not dropped:
        return ""
    now_s = get_current_epoch()
    lines = [COMMAND_NOTICES_DATA_NOTE, *(f"- {describe(n, now_s)}" for n in notices)]
    if dropped:
        lines.append(f"- {dropped_note(dropped)}.")
    lines.append(_FULL_OUTPUT_NOTE)
    return wrap_block(COMMAND_NOTICES, "\n".join(lines))


def take_and_attach(
    result_text: str,
    identity: AgentIdentity,
    ctx: Mapping[str, Any],
    session_id: str | None,
    handed: list[str] | None,
) -> str:
    """取走、接在工具結果後面；``handed`` 收下接上的那一段，清掉這個結果時留著（ADR-0366）."""
    block = take_block(identity, ctx, session_id)
    if block and handed is not None:
        handed.append(block)
    return attach_notices(result_text, block)


def attach_notices(result_text: str, block: str) -> str:
    """接在工具結果後面；結構化 JSON 加成 ``command_notices`` 鍵，成敗才判得出來."""
    if not block:
        return result_text
    structured = tool_errors.with_field(result_text, COMMAND_NOTICES, block)
    return f"{result_text}\n\n{block}" if structured is None else structured
