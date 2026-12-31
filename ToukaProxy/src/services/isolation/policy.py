"""政策當下的隔離層級與專案根的唯一來源（iso-c2）.

專案根只來自 ``ctx["project_id"]`` 或 session 綁定的專案，絕不讀模型給的 ``args``；
``args`` 只用來算同意帳本的 subject。終端、驗證指令與 profile 都經 ``session_project_root``；
工具執行器給檔案工具的專案編號經 ``session_project_id``（ADR-0304）；Auto 審查員的專案規則
經 ``session_project_id_strict``（ADR-0340 E3，讀不到不當成沒有專案）。
還沒接上 runner 的隔離必要工具（``ISOLATION_WIRED_ACTIONS`` 以外）一律 ``none``。
"""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.models.identity import AgentIdentity
from src.models.safety import (
    PROJECT_SPACE_DENY_PREFIX,
    SUBAGENT_COMMANDS_NEED_EXECUTOR,
    SUBAGENT_COMMANDS_NOT_ALLOWED,
    SUBAGENT_DENY_PREFIX,
)
from src.sandbox_kernel.spec import RELAY_FAILURE_CODES
from src.services.isolation.consent import (
    ConsentKey,
    consent_ledger,
    consent_subject,
)
from src.services.isolation.profiles import configured_projects_root
from src.services.isolation.project_space import structural_scope
from src.services.isolation.status import (
    BLOCK_PORTS_INCOMPLETE,
    CHECK_FAILED,
    EXECUTOR_UNREACHABLE,
    PROBE_PENDING,
    PROJECT_NOT_IN_EXECUTOR,
    LevelDecision,
    isolation_monitor,
)
from src.services.project_place import (
    PARENT_REFUSAL,
    PLACE_REFUSALS,
    PROJECT_PLACE_UNREAD,
    REQUESTED_PROJECT,
    Place,
    place_of,
    turn_place,
)
from src.services.resource_manager import bypasses_project_jail, resource_manager
from src.services.tool_errors import PERMISSION_DENIED, build_tool_error
from src.utils.async_db import PLACEHOLDER_PROJECT_ID, session_service
from src.utils.away_permit import AWAY_PERMIT, PermitUnknownError, permit_rules
from src.utils.isolation_policy import (
    GIT_WRITE_TOOL,
    ISOLATION_REQUIRED_TOOLS,
    ISOLATION_WIRED_ACTIONS,
    NOT_IN_PROJECT_SPACE,
    RUNNER_NOT_WIRED,
    TERMINAL_TOOLS,
    VERIFY_ACTION,
)
from src.utils.presence import (
    PARENT_PRESENCE_LAPSED,
    PARENT_TURN_ENDED,
    commands_attended,
    no_human_followup,
)
from src.utils.project_rules_db import read_project_owner, read_session_project
from src.utils.time_utils import get_current_epoch
from src.utils.touka_dirs import SCAN_LIMIT

if TYPE_CHECKING:
    from collections.abc import Mapping

    from src.models.context import PipelineContext
    from src.utils.away_permit import PermitRules
    from src.utils.isolation_policy import IsolationLevel

logger = logging.getLogger(__name__)

# 會在專案裡執行的指令（終端、互審的驗證指令與 git 寫入工具）
PROJECT_TOOLS = TERMINAL_TOOLS | {VERIFY_ACTION, GIT_WRITE_TOOL}
_GENERIC_DENIAL_SUGGESTION = (
    "Do not retry this tool; explain the restriction to the user or use an allowed alternative."
)
# 專用空間被拒絕（ADR-0332）：這幾種通常會自己好（掃描、探測、封鎖埠、執行器重啟、判定出錯），
# 其他的要人處理
_TEMPORARY_REFUSALS = frozenset(
    {SCAN_LIMIT, PROBE_PENDING, BLOCK_PORTS_INCOMPLETE, EXECUTOR_UNREACHABLE, CHECK_FAILED}
    | RELAY_FAILURE_CODES
)
# 對話綁的專案這一輪不能用（ADR-0377、0378）：原因 →（說明、建議）
PROJECT_NOT_YOURS = "project_of_another_user"
PROJECT_OWNER_UNREAD = "project_owner_unread"
_PROJECT_REFUSALS = {
    **PLACE_REFUSALS,
    PROJECT_NOT_YOURS: (
        "This conversation's project belongs to another user, so this turn cannot use it.",
        "Do not retry or do it somewhere else; tell the user to use a project of their own.",
    ),
    PROJECT_OWNER_UNREAD: (
        "Touka could not check whose project this conversation uses, so nothing was done.",
        "This is usually temporary; try once more, then tell the user.",
    ),
}
# 子代理的指令被拒絕的原因（ADR-0333）
_SUBAGENT_DENIALS = {
    SUBAGENT_COMMANDS_NOT_ALLOWED: (
        "a sub-agent may run commands only for a project in the dedicated project space, "
        "dispatched from a conversation where someone is present, in Auto or YOLO mode, and "
        "not as read-only."
    ),
    PARENT_TURN_ENDED: (
        "the turn that dispatched you has ended, so no more commands run for you."
    ),
    PARENT_PRESENCE_LAPSED: (
        "the user stepped away from the conversation that dispatched you, or has not done anything "
        "there for over an hour, so no more commands run for you until they do."
    ),
    SUBAGENT_COMMANDS_NEED_EXECUTOR: (
        "sub-agent commands only run in the isolated executor, and it is not available now."
    ),
}


async def session_project_id(
    ctx: Mapping[str, Any] | PipelineContext, session_id: str | None
) -> str | None:
    """這次執行的專案：ctx 的專案優先，否則 session 綁定的專案；沒有就是 None。

    檔案工具、終端與驗證指令共用（ADR-0304）；不讀模型給的參數。session 綁定專案時
    已檢查過擁有權（``ui_sessions.save_session``）。心跳建家用的佔位編號不是專案，
    回 None（就算有人搶建了同名的列也不用；ADR-0304 2026-11-16 補記）。專案主人每次都核對
    （``usable_project``），不能用或讀不到都是 None；要說得出原因的用 ``project_refusal``。
    """
    project_id = ctx.get("project_id")
    if not project_id and session_id:
        session = await session_service.get_session_by_id(session_id)
        project_id = session.get("project_id") if session else None
    try:
        return await usable_project(ctx, project_id)
    except Exception:
        logger.exception("Project owner lookup failed; no project is used")
        return None


async def session_project_id_strict(
    ctx: Mapping[str, Any] | PipelineContext, session_id: str | None
) -> str | None:
    """這段對話綁的專案，不管開口的人能不能用；讀不到（資料庫錯誤）時丟例外。

    Auto 審查員的專案規則檢查用（ADR-0340 E3）：``get_session_by_id`` 出錯時回 None，當成沒有
    專案會略過規則、直接放行；丟出去由審查員轉人。規則只讓審查變嚴，所以別人開口的那一輪也要照
    樣檢查（ADR-0377）；要拿專案來用的，再過一次 ``usable_project``。
    """
    project_id = ctx.get("project_id")
    if not project_id and session_id:
        project_id = await read_session_project(session_id)
    return _real_project(project_id)


async def usable_project(
    ctx: Mapping[str, Any] | PipelineContext, project_id: object
) -> str | None:
    """對話能一起用，專案不一定：開口的人不是專案主人就當成沒有專案（ADR-0377）.

    聊天入口、重新觸發、記得是誰排的排程（ADR-0398）寫 ``session_project_requester``；沒寫（其他
    心跳、SNS、管理員）不核對。每次用都查，這一輪開始之後才綁上或換掉的專案也一樣。沒有主人的專案
    照舊：能用這段對話就能用。
    """
    project = _real_project(project_id)
    requester = ctx.get("session_project_requester")
    if project is None or requester is None:
        return project
    owner = await read_project_owner(project)
    if not owner or owner == requester:
        return project
    logger.info("The project of this conversation belongs to someone else; not used this turn")
    return None


async def owner_refusal(
    ctx: Mapping[str, Any] | PipelineContext, session_id: str | None
) -> str | None:
    """對話綁的專案是別人的，或當下讀不到是誰的（ADR-0377）；沒綁、能用、不用核對是 None."""
    if ctx.get("session_project_requester") is None:
        return None
    try:
        bound = await session_project_id_strict(ctx, session_id)
        if bound is None or await usable_project(ctx, bound):
            return None
    except Exception:
        logger.exception("Could not check whose project this conversation uses")
        return PROJECT_OWNER_UNREAD
    return PROJECT_NOT_YOURS


async def _lost_project(
    caller: AgentIdentity, bound: str | None, project_id: str | None, root: Path | str | None
) -> bool:
    """對話綁了專案，剛才卻沒查到編號或專案根，而且不是因為位置在工作區外（那種照舊）."""
    if bound is None or (project_id and root):
        return False
    place = await place_of(bound)
    if place.kind != Place.IN_TOUKA:
        return place.refusal is not None
    return bypasses_project_jail(caller) or await resource_manager.is_within_workspace(
        place.registered
    )


async def project_refusal(
    ctx: Mapping[str, Any] | PipelineContext,
    session_id: str | None,
    *,
    found: tuple[str | None, Path | str | None] | None = None,
    caller: AgentIdentity | None = None,
) -> str | None:
    """這一輪的專案不能在 Touka 裡用的原因；沒有專案、能用是 None（ADR-0377、0378）.

    對話綁的和請求帶來、伺服器核對過的都看：無痕對話不存檔，資料庫裡沒有它的專案。先濾掉不是開口
    的人的，只問剩下的在哪裡：別人的專案不說它的位置。讀不到不能當成沒有專案，那樣指令會改在靈魂
    的個人空間裡跑。

    ``found`` 是呼叫端剛查到、接著要用的（專案編號, 專案根）：那兩個查詢讀不到時都回 ``None``，
    只有那一次讀不到的話，在這裡和讀得到的對一遍。查的時候用的不是 ``ctx`` 的身分就給 ``caller``。
    """
    if told := ctx.get(PARENT_REFUSAL):  # 子代理：派出那一刻就不能用
        return str(told)
    asked = ctx.get(REQUESTED_PROJECT)
    try:
        bound = await session_project_id_strict(ctx, session_id)
        mine = await usable_project(ctx, bound)
        asked = mine if asked == bound else await usable_project(ctx, asked)
    except Exception:
        logger.exception("Could not read which project this conversation uses, or whose it is")
        checks_owner = ctx.get("session_project_requester") is not None
        return PROJECT_OWNER_UNREAD if checks_owner else PROJECT_PLACE_UNREAD
    refused = (await turn_place(mine, asked)).refusal
    if refused is None and bound and not mine:
        return PROJECT_NOT_YOURS
    if refused is None and found is not None:
        lost = await _lost_project(caller or _caller(ctx), mine, *found)
        return PROJECT_PLACE_UNREAD if lost else None
    return refused


async def project_error(
    ctx: Mapping[str, Any] | PipelineContext,
    session_id: str | None,
    *,
    found: tuple[str | None, Path | str | None] | None = None,
) -> str | None:
    """``project_refusal`` 的工具錯誤：要說原因（禁令 59），不能改在靈魂的個人空間做."""
    reason = await project_refusal(ctx, session_id, found=found)
    if reason is None:
        return None
    return refusal_error(reason, ctx)


def refusal_error(reason: str, ctx: Mapping[str, Any] | PipelineContext) -> str:
    """已經知道 ``project_refusal`` 的原因時用，不再查一次."""
    message, suggestion = refusal_told(reason, subagent=ctx.get("subagent_run") is True)
    return build_tool_error(PERMISSION_DENIED, message, suggestion=suggestion, reason=reason)


def refusal_told(reason: str, *, subagent: bool = False) -> tuple[str, str]:
    """``project_refusal`` 的原因：（說明, 建議）；子代理碰不到使用者的電腦，只能交回給主代理."""
    message, suggestion = _PROJECT_REFUSALS[reason]
    if subagent:
        suggestion = "Do not retry; say this in your report to the agent that dispatched you."
    return message, suggestion


def _caller(ctx: Mapping[str, Any] | PipelineContext) -> AgentIdentity:
    """拿專案根用的身分；沒有的話照 ``get_project_path`` 退回系統身分（受限）."""
    identity = ctx.get("identity")
    return identity if isinstance(identity, AgentIdentity) else AgentIdentity(agent_id="System")


def _real_project(project_id: object) -> str | None:
    """心跳建家用的佔位編號不是專案（ADR-0304 2026-11-16 補記）."""
    if not project_id or project_id == PLACEHOLDER_PROJECT_ID:
        return None
    return str(project_id)


async def session_project_root(
    ctx: Mapping[str, Any] | PipelineContext, session_id: str | None
) -> Path | None:
    """這次執行的專案根：``session_project_id`` 的專案；沒有就是 None。"""
    project_id = await session_project_id(ctx, session_id)
    if not project_id:
        return None
    root = await resource_manager.get_project_path(project_id, _caller(ctx))
    return Path(root) if root else None


async def away_rules(
    ctx: Mapping[str, Any] | PipelineContext, project_root: Path | None, now: float
) -> PermitRules | None:
    """離開許可（ADR-0374）：主人不在、要跑的資料夾就是許可的那個專案才算；在場時不問.

    只有終端指令用，政策與執行前各問一次。專案根和許可是兩個時間點讀的，中間換專案時不能在別的
    專案裡跑，所以要比資料夾；不同只是這一次用不到，許可照舊。
    """
    try:
        rules = None if commands_attended(ctx, now) else await permit_rules(ctx, now)
    except PermitUnknownError:
        return None
    if rules is None:
        return None
    scope = structural_scope(project_root, configured_projects_root())
    return rules if scope.kind == "ok" and str(scope.path) == rules.folder else None


def _records_consent(tool: str, builtin: bool) -> bool:
    # MCP 等外部工具不經 runner：和隔離動作同名也不進隔離判定、不記帳本
    return builtin and (tool in PROJECT_TOOLS or tool in ISOLATION_REQUIRED_TOOLS)


async def _decide(
    identity: AgentIdentity,
    ctx: Mapping[str, Any] | PipelineContext,
    session_id: str | None,
    tool: str,
    builtin: bool,
) -> tuple[LevelDecision, Path | None]:
    """層級與這次用到的專案根（審批卡要用專案根算降級去處）。"""
    await isolation_monitor.ensure_ready()
    if not _records_consent(tool, builtin):
        snap = isolation_monitor.snapshot()
        return LevelDecision(snap.level, snap.reason), None
    # 排在每一個提早回傳的前面；不跳卡、不送審（ADR-0377、0378）。專案是別人的，這一輪就用不到它：
    # 不在專案裡跑的（建立 MCP 等）照舊
    refused = await project_refusal(ctx, session_id)
    if refused and (tool in PROJECT_TOOLS or refused != PROJECT_NOT_YOURS):
        return LevelDecision("none", refused, refused=True), None
    if tool not in ISOLATION_WIRED_ACTIONS:
        return LevelDecision("none", RUNNER_NOT_WIRED), None
    if tool == "create_mcp":
        snap = isolation_monitor.snapshot()
        return LevelDecision(snap.level, snap.reason), None
    if tool == "scaffold_mcp":
        return isolation_monitor.local_level(), None
    project_root = await session_project_root(ctx, session_id) if tool in PROJECT_TOOLS else None
    projects = configured_projects_root()
    if ctx.get("subagent_run") is True and not structural_scope(project_root, projects).dedicated:
        # 子代理只在專用空間的專案裡跑指令，不退回自己的個人空間（ADR-0333）
        return LevelDecision("none", PROJECT_NOT_IN_EXECUTOR), project_root
    if tool == GIT_WRITE_TOOL and not structural_scope(project_root, projects).dedicated:
        # git 寫入只在專用空間（ADR-0341）：其他專案任何模式都拒絕，不跳卡、不送審
        return LevelDecision("none", NOT_IN_PROJECT_SPACE, refused=True), project_root
    terminal = tool in TERMINAL_TOOLS
    away = await away_rules(ctx, project_root, get_current_epoch()) if terminal else None
    attended = away is not None or commands_attended(ctx, get_current_epoch())
    try:
        decision = await isolation_monitor.level_for(identity, project_root, attended=attended)
    except Exception:
        # 專用空間的專案判定出錯也直接拒絕、不跳卡（ADR-0332）；其他照舊交給外層當成 none
        if not structural_scope(project_root, projects).dedicated:
            raise
        logger.exception("Isolation level check failed for a project space command (%s)", tool)
        return LevelDecision("none", CHECK_FAILED, refused=True), project_root
    return replace(decision, away=away if decision.level == "executor" else None), project_root


async def policy_level(
    identity: AgentIdentity,
    ctx: Mapping[str, Any] | PipelineContext,
    session_id: str | None,
    call_id: str | None,
    *,
    tool: str,
    args: Mapping[str, Any] | None,
    builtin: bool = True,
) -> LevelDecision:
    """政策評估用的層級；隔離必要的內建工具同時把「層級＋subject」記進同意帳本。"""
    project_root: Path | None = None
    eligible = False
    try:
        decision, project_root = await _decide(identity, ctx, session_id, tool, builtin)
        # 審批卡在之後才組，手上沒有身分：這次在不在執行器範圍在這裡就記下
        if builtin and tool in {"create_mcp", "scaffold_mcp"}:
            eligible = tool == "create_mcp"
        else:
            eligible = isolation_monitor.executor_scope_issue(identity, project_root) is None
    except Exception:
        # 每個工具呼叫都會經過這裡：判定出錯不能讓呼叫卡住，照 none 處理（fail-closed）
        logger.exception("Isolation level check failed for %s; treating it as none", tool)
        decision = LevelDecision("none", CHECK_FAILED)
    if _records_consent(tool, builtin):
        consent_ledger.record_policy(
            ConsentKey.of(identity, session_id, call_id),
            level=decision.level,
            subject=consent_subject(tool, args),
            reason=AWAY_PERMIT if decision.away else decision.reason,
            project_root=project_root,
            executor_eligible=eligible,
        )
    return decision


def _subagent_denial_text(code: str) -> tuple[str, str]:
    """子代理的指令被拒絕（ADR-0333）：說原因，叫它交回派它的主代理."""
    why = _SUBAGENT_DENIALS.get(code, _SUBAGENT_DENIALS[SUBAGENT_COMMANDS_NOT_ALLOWED])
    return (
        f"Commands cannot run here ({code}): {why}",
        f"Do not retry the command; {no_human_followup({'subagent_run': True})}.",
    )


def denial_text(tool: str, role: str, reason: str | None) -> tuple[str, str]:
    """政策拒絕給模型的（說明、建議）；專用空間被拒絕時說原因，暫時的說可以稍後再試."""
    if (reason or "").startswith(SUBAGENT_DENY_PREFIX):
        return _subagent_denial_text((reason or "").removeprefix(SUBAGENT_DENY_PREFIX))
    refused = (reason or "").removeprefix(PROJECT_SPACE_DENY_PREFIX)
    if not reason or refused == reason:
        return f"Tool '{tool}' was denied by policy for role '{role}'.", _GENERIC_DENIAL_SUGGESTION
    if refused in _PROJECT_REFUSALS:
        return refusal_told(refused, subagent=role == "Subagent")
    if refused == NOT_IN_PROJECT_SPACE:
        return (
            f"Tool '{tool}' only works for projects in the dedicated project space.",
            "Do not retry; read git state with other tools, or tell the user.",
        )
    message = (
        f"Commands in this project cannot run ({refused}): projects in the dedicated project "
        "space only run in the isolated executor, and this one did not pass its checks."
    )
    if role == "Subagent":  # 子代理碰不到使用者，交回派它的主代理（ADR-0333）
        return message, f"Do not retry the command; {no_human_followup({'subagent_run': True})}."
    if refused in _TEMPORARY_REFUSALS:
        return message, (
            "This is usually temporary; you may try again in a few minutes. "
            "It will not be run in any other way."
        )
    return message, "Do not retry the same command; tell the user the reason so they can fix it."


def reviewer_level(tool: str, decision: LevelDecision, *, builtin: bool) -> IsolationLevel:
    """審查員看的層級：只有經 runner 的內建工具給政策層級，其餘（含所有 MCP 工具）一律 none。

    只改給審查員看的，決策表用的層級不變；MCP 工具可能和已接 runner 的名稱同名，所以要看內建。
    """
    return decision.level if builtin and tool in ISOLATION_WIRED_ACTIONS else "none"
