"""``<approval_context>`` 裡「這一輪會停在哪裡、哪些做不了」的那幾句（ADR-0316 修訂，第 371 項）.

靈魂原本要撞到才知道。每一句只在對得上這一輪時出現：做不了的名單從政策算（和工具執行時同一份），
數字從真正執行它的常數帶。同一段對話裡不放時間與輪數；隔離環境變了，那一句才會變。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from src.models.policy import PolicyContext
from src.models.safety import ToolRiskEntry
from src.services.auto_reviewer import MAX_CONSECUTIVE_BLOCKS, MAX_TOTAL_BLOCKS
from src.services.autonomy import autonomy_service
from src.services.command_place import PROJECT_SPACE, every_command_asks
from src.services.isolation.status import PROBE_PENDING, isolation_monitor
from src.services.parent_turn import parent_turn_active
from src.services.permission_service import permission_service
from src.services.project_place import PROJECT_ELSEWHERE
from src.services.rhythm_service import HEADLESS_FALLBACK_ROUNDS
from src.utils.isolation_policy import LOCAL_TERMINAL_TOOL, TERMINAL_TOOLS
from src.utils.presence import SUBAGENT_PROJECT_COMMANDS, is_human_present

if TYPE_CHECKING:
    from src.models.advertised_tools import AdvertisedTools
    from src.models.identity import AgentIdentity

_COMMAND_TOOL: Final = "execute_command"
_WHEN_THEY_LEAVE: Final = (
    "If they do nothing here for an hour, or press the stepping-away button, this turn goes on "
    "as if nobody were present: {capped}approval cards are withdrawn, whatever needs approval or "
    "review is refused, new commands{unless} and tools on their computer included (what is "
    f"already running keeps going), and at most {HEADLESS_FALLBACK_ROUNDS} more tool rounds run. "
    "A permit they leave can change this. Do the steps that need them first."
)
_ALWAYS_A_PERSON: Final = (
    "In every mode, shell commands that change Touka data, permission settings or Touka source "
    "code, touch secrets, damage the system, or commit, merge, push, clone or configure "
    "with git run only if a human approves."
)
_ON_THEIR_COMPUTER: Final = (
    f"{LOCAL_TERMINAL_TOOL} is the exception: what needs a person is approved in the local "
    "helper's own window on the user's computer, not on a card in this chat."
)
_REVIEWER_STOPS: Final = (
    f"If the reviewer does not allow {MAX_CONSECUTIVE_BLOCKS} actions in a row, everything it "
    "would judge needs a human until the user approves one of those cards; after "
    f"{MAX_TOTAL_BLOCKS} in one turn, that lasts for the rest of the turn. Do not keep rewording "
    "a blocked action; tell the user what you need."
)


def turn_limits(
    ctx: Any, identity: AgentIdentity, offered: AdvertisedTools, mode: str
) -> list[str]:
    """這一輪要先說的限制，照順序；``offered`` 是真的列出的工具，``mode`` 已經正規化."""
    present = is_human_present(ctx)
    lines: list[str] = []
    if mode == "Auto" and not present:
        lines += _refused_lines(ctx, identity, offered)
    if _COMMAND_TOOL in offered.native and mode != "Manual":
        lines.append(_ALWAYS_A_PERSON)
        lines += _unisolated_lines(ctx, offered, present=present)
    if LOCAL_TERMINAL_TOOL in offered.native:
        lines.append(_ON_THEIR_COMPUTER)
    if mode == "Auto" and present:
        lines.append(_REVIEWER_STOPS)
    if present:
        capped = "YOLO becomes Auto, " if mode == "YOLO" else ""
        unless = "" if mode == "Manual" else _unless_allowed(ctx)
        lines.append(_WHEN_THEY_LEAVE.format(capped=capped, unless=unless))
    if (cap := autonomy_service.turn_cap_usd()) is not None:
        shared = " and the turn that dispatched you have" if ctx.get("subagent_run") else " has"
        lines.append(
            f"Touka ends this turn at once, with no wrap-up, when it{shared} cost about US${cap:g} "
            "(sub-agents, the Auto reviewer and compaction included). In long work, save files "
            "and report progress as you go."
        )
    return lines


def _unisolated() -> bool:
    """沒有隔離環境；還沒檢查完的不算，跑指令前會先檢查."""
    snapshot = isolation_monitor.snapshot()
    return snapshot.level == "none" and snapshot.reason != PROBE_PENDING


def _unless_allowed(ctx: Any) -> str:
    """沒人在場時的指令，管理員可以開放；開放了也跑不了的（專案不行、沒有隔離環境）是空字串."""
    space = ctx.get(PROJECT_SPACE)
    barred = every_command_asks(ctx) or ctx.get(PROJECT_ELSEWHERE) or _unisolated()
    if barred or (space is not None and space.dedicated):
        return ""
    return " (unless an administrator allowed them)"


def _unisolated_lines(ctx: Any, offered: AdvertisedTools, *, present: bool) -> list[str]:
    """沒有隔離環境時每一條指令都要人按；專案不在這邊的一律拒絕，專案說明講過了."""
    if ctx.get(PROJECT_ELSEWHERE) or not _unisolated():
        return []
    result = "needs a human to approve it" if present else "is refused in this run"
    text = (
        "No isolated environment was available for commands when this turn started: each "
        f"{_COMMAND_TOOL} call {result}, and commands in a touka-projects project are refused."
    )
    if LOCAL_TERMINAL_TOOL in offered.native:
        text += f" {LOCAL_TERMINAL_TOOL} is not affected."
    return [text]


def _refused_lines(ctx: Any, identity: AgentIdentity, offered: AdvertisedTools) -> list[str]:
    """沒人在場的 Auto：審查員只審指令，其他要審的一律被拒（``auto_reviewer``）."""
    subagent = ctx.get("subagent_run") is True
    names = [
        shown
        for name in sorted(offered.native - TERMINAL_TOOLS)
        if (shown := _refused_part(name, ctx, identity))
    ]
    lines = []
    if names:
        lines.append(f"Refused in this run, so do not plan on them: {', '.join(names)}.")
    if offered.mcp:
        lines.append(
            "MCP tools are refused too, even ones that only read, unless an administrator classed "
            "them as low-risk."
        )
    if _COMMAND_TOOL in offered.native and not subagent:
        lines.append(f"Commands are refused too{_unless_allowed(ctx)}.")
    if not subagent:
        lines.append("Write your report in your reply; it stays in this conversation.")
    return lines


def _refused_part(name: str, ctx: Any, identity: AgentIdentity) -> str:
    """這個工具做不了的部分：整個、``名稱 (動作)``，或空字串（都做得了，或政策讀不到）."""
    policies = permission_service.policies
    if not policies:
        return ""

    def refused(action: str | None) -> bool:
        context = PolicyContext(
            actor=identity,
            resource=name,
            action="tool_call",
            environment={
                "auth_level": "Auto",
                "human_present": False,
                "tool_action": action,
                "read_only_run": bool(ctx.get("subagent_read_only")),
                "subagent_run": ctx.get("subagent_run") is True,
                "subagent_project_commands": ctx.get(SUBAGENT_PROJECT_COMMANDS) is True,
                "parent_turn_active": parent_turn_active(ctx),
            },
        )
        return policies.evaluate(context).effect != "ALLOW"

    entry = policies.tool_risk.tools.get(name)
    if not isinstance(entry, ToolRiskEntry):
        return name if refused(None) else ""
    blocked = [action for action in sorted(entry.actions) if refused(action)]
    if len(blocked) == len(entry.actions):
        return name
    return f"{name} ({', '.join(blocked)})" if blocked else ""
