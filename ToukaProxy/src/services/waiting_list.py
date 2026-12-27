"""「等你回來」清單：你離開之後，這一輪被擋下的動作記一列（ADR-0374）.

只記錄，不影響判斷：能不能做、模型看到什麼都在呼叫端決定好了才叫這裡，任何錯誤只寫 log。

- 只記網頁會存檔的那一輪，而且要已經降級（``presence.turn_lapsed``）。在場時的拒絕你當下就看得到；
  無痕、群聊、子代理、心跳、派工都不記。按了停止、黑名單這類你在場也一樣被拒的也不記。
- 存工具名、遮過金鑰的開頭與固定的原因碼；不存審查員寫的理由（可能引用指令內容）。
- 預覽是靈魂寫的字：不能餵回審查員當成人說的話。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Final

from src.services import tool_errors
from src.services.parent_turn import own_turn_over
from src.utils.async_db import session_service
from src.utils.command_preview import shown_command
from src.utils.isolation_policy import LOCAL_TERMINAL_TOOL, TERMINAL_TOOLS
from src.utils.mcp_request_identity import GROUP_MEMBER_FLAG, USER_SCOPED_MCP_UNAVAILABLE
from src.utils.presence import PRESENCE_LAPSED, turn_lapsed
from src.utils.review_codes import (
    HUMAN_ONLY_UNISOLATED,
    human_only_detail,
    normalize_review_code,
)
from src.utils.time_utils import get_current_epoch

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from src.models.policy import PolicyDecision
    from src.models.waiting_list import WaitingReason
    from src.services.auto_reviewer import ReviewOutcome
    from src.utils.review_codes import ReviewCode

logger = logging.getLogger(__name__)

# 審查員沒放行的碼 → 清單的原因；None＝不記。每一個碼都要有（測試核對）
REVIEW_REASONS: Final[dict[ReviewCode, WaitingReason | None]] = {
    "headless_tool": "presence_lapsed",
    "headless_terminal": "presence_lapsed",
    "p7_breaker": "breaker",
    "p7_breaker_total": "breaker",
    "unconfigured": "review_unavailable",
    "unwired": "review_unavailable",
    "busy": "review_unavailable",
    "failed_timeout": "review_unavailable",
    "failed_unparseable": "review_unavailable",
    "failed_other": "review_unavailable",
    "failed_not_sent": "review_unavailable",
    "failed_unknown": "review_unavailable",
    "project_rules_unreadable": "review_unavailable",
    "project_rules_failed": "review_unavailable",
    "p7_no_parent_turn": "review_unavailable",
    "model": "review_escalated",
    "project_rules": "review_escalated",
    "action_too_large": "review_escalated",
    "interjected": "review_escalated",
    "scope_changed": "review_escalated",
    "other": "review_escalated",
    "stopped": None,
}
_COMMAND_TOOLS: Final = TERMINAL_TOOLS | {LOCAL_TERMINAL_TOOL}
# 其他內建工具只看這幾欄：不記內容、訊息、交辦的文字
_SHOWN_FIELDS: Final = ("action", "scope", "path")


def lists_refusals(ctx: Any, now: float) -> bool:
    """這一輪的拒絕要不要記：網頁會存檔的那一輪、已經降級、確定不是無痕、不是群聊."""
    return (
        turn_lapsed(ctx, now)
        and ctx.get("incognito") is False
        and ctx.get("ui_persistent_turn") is True
        and not ctx.get(GROUP_MEMBER_FLAG)
    )


def waiting_reason(
    decision: PolicyDecision, *, hook: bool, review: ReviewOutcome | None
) -> WaitingReason | None:
    """核准段最後拒絕時的原因：底線 ＞ hook ＞ 審查員 ＞ 其他；None＝不記.

    專用空間單純降級時，指令是先被政策改判成 HUMAN_ONLY（沒有隔離）才拒絕的：真正的原因是你
    離開了，不能寫成「只有你能核准」。
    """
    human_only = decision.effect == "HUMAN_ONLY"
    unisolated = human_only and human_only_detail(decision.metadata) == HUMAN_ONLY_UNISOLATED
    if human_only and not unisolated:
        return "human_only"
    if hook:
        return "hook"
    if unisolated:
        return "presence_lapsed"
    if review is None:
        return "approval_required"
    if review.verdict == "deny":
        return "review_denied"
    return REVIEW_REASONS.get(normalize_review_code(review.code), "review_escalated")


def _stored(text: str) -> str:
    """遮過金鑰、截短；落單的 surrogate 換成 ``?``（SQLite 存不進去，那一列就沒了）."""
    return shown_command(text).encode("utf-8", errors="replace").decode("utf-8")


def _preview(tool: str, args: Mapping[str, Any]) -> str:
    fields = ("command",) if tool in _COMMAND_TOOLS else _SHOWN_FIELDS
    values = (args.get(name) for name in fields)
    return _stored(" ".join(value for value in values if isinstance(value, str)))


async def note(
    ctx: Any,
    *,
    tool: str,
    code: WaitingReason | Callable[[], WaitingReason | None] | None,
    args: Mapping[str, Any] | None = None,
) -> None:
    """記一列；不該記的、記不進去的都安靜略過。``args`` 是 None（MCP）就只記名稱.

    ``code`` 要算的給函式：確定要記才算，算的時候出錯也不影響拒絕。
    """
    try:
        if code is None or not lists_refusals(ctx, get_current_epoch()) or own_turn_over(ctx):
            return
        reason = code() if callable(code) else code
        if reason is None:
            return
        preview = "" if args is None else _preview(tool, args)
        await session_service.note_waiting(ctx["session_id"], _stored(tool), preview, reason)
    except Exception:
        logger.warning("An entry of the waiting list was not saved", exc_info=True)


async def note_early_refusal(ctx: Any, tool: str, args: Mapping[str, Any], refusal: str) -> None:
    """執行器在政策之前就擋下的，只有兩種和離開有關：你自己授權的 MCP、你電腦上的指令."""
    reason = tool_errors.extract_field(refusal, "reason")
    if reason == USER_SCOPED_MCP_UNAVAILABLE:
        await note(ctx, tool=tool, code="presence_lapsed")
    elif reason == PRESENCE_LAPSED:
        await note(ctx, tool=tool, code="presence_lapsed", args=args)
