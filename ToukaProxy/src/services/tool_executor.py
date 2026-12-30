"""工具執行引擎 (ToolExecutor) 模組.

負責 Touka 系統中所有工具的尋址、授權驗證、非同步執行、SSE 事件推送
以及針對終端指令的自動修復邏輯 (Autonomy). 這是 ReAct 循環的物理執行層.
"""

from __future__ import annotations

import itertools
import json
import logging
from collections import OrderedDict
from contextlib import nullcontext
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, get_args

from src.models.advertised_tools import AdvertisedTools
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.protocols.manager import McpToolArgumentRefusal, McpToolCatalogRefusal, ToolDisabledError
from src.protocols.mcp.canonical import (
    McpCompleteOutcome,
    McpErrorKind,
    McpOperationException,
)
from src.protocols.mcp.error_mapping import map_mcp_error
from src.protocols.mcp.interaction import (
    McpInteractionSink,
    bind_mcp_interaction,
)
from src.protocols.mcp.mrtr import McpMrtrAuthorizationError
from src.services import (
    approval_flow,
    mcp_vault_jail,
    tool_errors,
    tool_previews,
    waiting_list,
)
from src.services.approval_stats import CardStatsTag, approval_stats, skip_for
from src.services.attended_review import ActionFacts, attended_context_for
from src.services.auto_reviewer import (
    CODE_HEADLESS_TERMINAL,
    CODE_STOPPED,
    NO_REVIEW_USAGE,
    REVIEW_USAGE_CTX,
    ReviewRequest,
    ReviewUsage,
    attended_cell,
    auto_reviewer,
    breaker_cell_for,
    unattended_breakers,
)
from src.services.autonomy import autonomy_service
from src.services.command_notices import take_and_attach
from src.services.hooks.events import attach_to_tool_result, legacy_aliases
from src.services.hooks.lifecycle import run_elicitation_hooks
from src.services.hooks.notifications import notify_approval_card, notify_mcp_input
from src.services.hooks.tool_hooks import (
    HOOK_DENIED_REASON,
    PERSON_FIRST_REASON,
    STOPPED_REASON,
    ToolCall,
    hook_ask_unavailable_error,
    notify_permission_denied,
    run_permission_request_hooks,
    run_post_tool_failure_hooks,
    run_post_tool_hooks,
    run_pre_tool_hooks,
)
from src.services.human_voice import said_this_turn
from src.services.isolation.policy import (
    denial_text,
    policy_level,
    reviewer_level,
    session_project_id,
    session_project_id_strict,
)
from src.services.local_bridge import ACTION_NEEDING_CONFIRM
from src.services.local_execution import NOT_CHECKED, prepare_local_call, why_ask
from src.services.mission_conversation import board_conversation
from src.services.parent_turn import (
    on_web_stream,
    own_turn_over,
    parent_turn_active,
    person_waiting,
    review_should_stop,
)
from src.services.permission_service import permission_service
from src.services.project_rules_context import attach_rules, rules_for_call
from src.services.review_grants import words_taken_back
from src.services.skill_files import open_skill_folders
from src.services.soul_service import soul_service
from src.services.turn_spend import bind_turn_spend
from src.tools.builtin import BUILTIN_EXECUTION_BINDINGS, LEGACY_ADVERTISED_SUCCESSORS
from src.tools.builtin.creation import system_tool_refusal, writes_system_settings
from src.tools.builtin.schemas import LEGACY_SHIM_SCHEMAS, missing_required_error
from src.tools.contracts import (
    has_native_contract,
    validate_native_arguments,
)
from src.tools.execution_context import APPROVED_BY_AUTO_REVIEWER, build_execution_context_kwargs
from src.tools.execution_policy import ToolExecutionClass, classify_registered_tool
from src.utils.auth_mode import AUTO_MODES, normalize_auth_mode
from src.utils.command_safety import DynamicShellKind, effective_shell
from src.utils.dynamic_shell import DYNAMIC_SHELL_REVIEW, plain_forms
from src.utils.hard_floor import floor_tool_action
from src.utils.isolation_policy import LOCAL_TERMINAL_TOOL
from src.utils.mcp_request_identity import USER_SCOPED_MCP_UNAVAILABLE, user_scoped_mcp_allowed
from src.utils.mcp_request_identity import mcp_request_context as build_mcp_request_context
from src.utils.presence import (
    AWAY_PERMIT_COMMAND,
    PRESENCE_LAPSED,
    RELAXABLE_TURN,
    SUBAGENT_PROJECT_COMMANDS,
    TURN_STREAM_ID,
    attended_now,
    attended_turn,
    blocked_call_suggestion,
    effective_auth_level,
    is_project_subagent,
    presence_lapsed,
    project_subagent_parent,
    relaxable_turn,
    take_breaker_reset,
    turn_lapsed,
)
from src.utils.progress_events import repair_event, review_usage_event
from src.utils.readonly_command import READONLY_COMMAND_REASON, READONLY_COMMANDS, SKILL_FOLDERS
from src.utils.review_codes import card_reason, human_only_detail, normalize_review_code
from src.utils.schema_fields import declared_fields
from src.utils.secret_text import sanitize_error_text
from src.utils.task_list_bookkeeping import own_task_list_bookkeeping
from src.utils.time_utils import (
    get_current_epoch,
    get_monotonic_ms,
    get_taipei_time_info,
    inject_time_to_result,
)
from src.utils.tool_events import (
    ToolCallEvent,
    tool_error_event,
    tool_start_event,
)
from src.utils.tool_outcome import (
    TERMINAL_EXIT_CODE,
    TERMINAL_REPAIR_TOOLS,
    result_counts_as_success,
    unstructured_failure,
)
from src.utils.tool_result_cap import cap_for_screen, cap_tool_result
from src.utils.tool_usage import record_tool_executed, record_tool_succeeded, record_tool_usage
from src.utils.turn_notices import (
    NOTICE_APPROVAL_BLOCKED,
    NOTICE_HOOK_DENIED,
    NOTICE_REVIEW_DENIED,
    NOTICE_TOOL_BLOCKED,
    NOTICE_TOOL_FAILED,
    NOTICE_TOOL_FINISHED,
    review_grant_notice,
    tool_exception_notice,
    turn_notice_event,
)
from src.utils.user_intent import away_permit_intent

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Awaitable, Callable, Mapping

    from src.models.policy import PolicyDecision
    from src.models.waiting_list import WaitingReason
    from src.services.approval_service import ApprovalResolution
    from src.services.auto_reviewer import ReviewOutcome
    from src.services.hooks.tool_hooks import PreToolOutcome
    from src.services.isolation.status import LevelDecision
    from src.services.local_execution import LocalCall
    from src.services.tool_images import ToolImages
    from src.services.tool_previews import ToolPreview

logger = logging.getLogger(__name__)

# 沒給工具編號時的備用編號：同一毫秒叫兩次也不重複（畫面靠編號把小提示對到工具那一列）
_FALLBACK_CALL_SEQ = itertools.count(1)


def fallback_call_id() -> str:
    """廠商沒給編號時補一個；畫面事件、審批卡與步驟都靠編號對上."""
    return f"call_{int(get_current_epoch() * 1000)}_{next(_FALLBACK_CALL_SEQ)}"


# 空參數即拒（validation_error）的工具名單——這些工具無參數呼叫必然無意義。
# 模組級常數：供測試與擴充引用（Tier 3 統一動詞與專屬寫入/發送一併納入）。
CRITICAL_TOOLS = frozenset(
    {
        "memory_tools",
        "vault_tools",
        "project_tools",
        "update_my_soul",
        "connect_mcp_server",
        # Tier 3：統一檔案動詞（皆至少需 scope）＋專屬寫入／發送
        "read",
        "list",
        "find",
        "grep",
        "write",
        "edit",
        "insert",
        "undo",
        "delete",
        "edit_soul",
        "send_message",
        "local_files",
        "dev_channel",
        # 非同步指令執行（ADR-0119 遞延項）：皆有必填參數
        "bash",
        "execute_command",
        "get_command_result",
        "stop_command",  # P2b：長指令 during 監控（execution_id 必填）
        # 演化管線 4→2：皆有必填參數
        "evolution_define",
        "evolution_implement_and_verify",
    }
)

# 有 ``action``、但政策檔沒有列動詞參數名的內建工具：執行前一樣要求是文字。
ACTION_NOT_IN_POLICY = frozenset({"edit_soul", "update_my_soul", "sns_control"})

# get_command_result 對同一個 execution_id 每次都回同一份結果：只計第一次。記住已計過的
# (session, execution_id)，超過上限淘汰最舊的（行程記憶體、不落地）。
MAX_TRACKED_REPAIR_RESULTS = 1024
_counted_repair_results: OrderedDict[tuple[str, str], None] = OrderedDict()


def _counts_as_tool_failure(name: str, result_text: str) -> bool:
    """工具跑了之後算不算失敗（PostToolUseFailure 用）.

    結構化錯誤為準，工具自己回權限拒絕（含自帶審批被拒）照 Claude Code 不算；MCP 標了
    ``isError`` 的已經轉成結構化錯誤。沒有結構的結果和畫面用同一條規則。
    """
    if tool_errors.is_tool_error(result_text):
        return tool_errors.extract_error_class(result_text) != tool_errors.PERMISSION_DENIED
    if tool_errors.is_tool_success(result_text):
        return False
    return unstructured_failure(name, result_text)


def _first_repair_report(session_id: str, name: str, args: dict[str, Any]) -> bool:
    """這份終端結果是否第一次被計入修復次數（只有 get_command_result 會重複回同一份）。"""
    execution_id = args.get("execution_id") if name == "get_command_result" else None
    if not isinstance(execution_id, str):
        return True
    key = (session_id, execution_id)
    if key in _counted_repair_results:
        return False
    _counted_repair_results[key] = None
    if len(_counted_repair_results) > MAX_TRACKED_REPAIR_RESULTS:
        _counted_repair_results.popitem(last=False)
    return True


# ADR-0148：自帶審批 UI 的工具——本體有比 broker 更豐富的審批卡（如
# request_skill_install 的 EvolutionModal 收 env 輸入）。這類 CONFIRM 不經 broker
# 雙重審批（否則 Manual/Auto 下上下各一張卡＝混淆／逾時空等）；由工具本體自行
# gate（互動→自帶卡、headless→fail-closed，據 _interactive kwarg）。
#
# ADR-0149：演化部署的 request_mcp_creation 自帶 skill_creation_approval_request 審批卡
# （呈現 source_code 供審），可被模型獨立調用（雙軌 shim），本體 headless fail-closed。
# evolution_implement_and_verify 原本也在本名單；ADR-0254 起改為一般分類（建 venv、
# pip、匯入代理人寫的 server.py 先過一般審批卡，無人在場由 executor 拒絕），
# submit_for_deploy=True 時仍委派 request_mcp_creation 的部署卡。名單只在
# tools/builtin/__init__.py 的 BUILTIN_EXECUTION_BINDINGS 註冊（ADR-0229）。
# Compatibility export for existing callers; the executor uses handler bindings.
_SELF_APPROVING_TOOLS = frozenset(
    name
    for name, binding in BUILTIN_EXECUTION_BINDINGS.items()
    if binding.kind == ToolExecutionClass.SELF_APPROVING
)


def _unknown_tool_error(name: str) -> str:
    """任何 registry／MCP 皆查無此工具 → resource_not_found（與政策拒絕明確分流）."""
    return tool_errors.build_tool_error(
        tool_errors.RESOURCE_NOT_FOUND,
        f"Unknown tool '{name}' — it is not registered in any tool registry.",
        suggestion="Only call tools from the provided tools list.",
    )


def _render_mcp_complete(outcome: McpCompleteOutcome, images: ToolImages | None = None) -> str:
    """Canonical complete → 模型可讀文字；projection 只發生在 ToolExecutor 最末端。

    圖片放進 ``images``，文字裡只留一行；收不了的二進位資料說一聲，不把 base64 當文字；
    其他種類（連結等）照原樣附上（ADR-0363 PR 3a）。
    """
    parts = []
    for item in outcome.content:
        resource = item.get("resource")
        holder = resource if isinstance(resource, dict) else item
        text, data = holder.get("text"), holder.get("blob", holder.get("data"))
        if isinstance(text, str):
            parts += [text] if text else []
        elif isinstance(data, str):
            parts.append(images.take_encoded(data) if images else "[binary content not shown]")
        else:
            parts.append(json.dumps(item, ensure_ascii=False))
    if outcome.structured_content_present or outcome.structured_content is not None:
        parts.append(json.dumps(outcome.structured_content, ensure_ascii=False))
    if parts:
        return "\n".join(parts)
    return json.dumps(outcome.content, ensure_ascii=False)


def _mcp_error_result(
    *,
    message: str,
    source_protocol_version: str,
    kind: McpErrorKind,
) -> str:
    """Canonical MCP error → 模型面結構化錯誤；ErrorCode 對映只走單一 mapper。"""
    mapped = map_mcp_error(
        kind,
        message,
        source_protocol_version=source_protocol_version,
    )
    return tool_errors.build_tool_error(
        mapped.tool_error_class,
        f"MCP operation failed: {mapped.message}",
        suggestion=(
            "Correct the tool input if possible; otherwise report the upstream "
            "failure to the user instead of treating it as success."
        ),
        touka_error_code=mapped.touka_error_code,
        mcp_error_kind=mapped.kind.value,
    )


def _approval_note(
    name: str,
    args: Mapping[str, Any],
    *,
    failed: bool,
    person: bool,
    reviewer: bool,
    review_reason: str | None,
) -> str:
    """誰放行的（ADR-0318）。

    小幫手的 propose 成功時自己寫了誰核准，只補審查員轉人的理由；失敗時沒有，照一般附。
    ``local_terminal`` 自己寫（審查員放行的，小幫手仍可能問人）；只有網頁的卡按過的照一般附。
    """
    if name == LOCAL_TERMINAL_TOOL and not person:
        return ""
    if not failed and name == "local_files" and args.get("action") == ACTION_NEEDING_CONFIRM:
        return (approval_flow.escalation_note(review_reason) or "") if person else ""
    return approval_flow.approval_note(
        person=person, reviewer=reviewer, review_reason=review_reason
    )


# 舊名的審批卡一律用舊工具自己的欄位（靜態 SSOT），不用後繼工具的欄位（ADR-0345）
_LEGACY_CARD_FIELDS: dict[str, tuple[str, ...]] = {
    schema["function"]["name"]: declared_fields(schema["function"].get("parameters"))
    for schema in LEGACY_SHIM_SCHEMAS
}


def _card_fields(
    name: str, advertised: object, server: str | None, tool: str | None
) -> tuple[str, ...] | None:
    """審批卡逐一列出的欄位：舊名用自己的，其他照這一輪列給模型的定義；拿不到 → None。"""
    if not server and name in _LEGACY_CARD_FIELDS:
        return _LEGACY_CARD_FIELDS[name] or None
    if not isinstance(advertised, AdvertisedTools):
        return None
    return advertised.fields_of(name, server=server, tool=tool)


def _card_reserved(server: str | None) -> frozenset[str]:
    """執行時系統會蓋掉的鍵：MCP 只補 ``agent_id``，內建與記憶工具是注入的中繼參數。"""
    return approval_flow.MCP_CARD_RESERVED if server else approval_flow.NATIVE_CARD_RESERVED


@dataclass(frozen=True)
class _ApprovalCall:
    """核准段要看的這一次呼叫（唯讀）；``execute_to_queue`` 在政策、hook 與預覽之後組好。"""

    name: str
    args: dict[str, Any]  # 模型送來、還沒驗證的原始參數（卡片照這份顯示）
    call_id: str
    request_id: str
    identity: AgentIdentity
    session_id: str | None
    ctx: dict[str, Any]
    queue: asyncio.Queue[dict[str, Any] | None]
    hook_call: ToolCall
    decision: PolicyDecision
    pre_hooks: PreToolOutcome
    tool_action: str | None
    preview: ToolPreview | None
    execution_class: ToolExecutionClass
    is_terminal: bool
    isolation: LevelDecision
    builtin: bool
    # 審批卡逐一列出的欄位（這一輪的定義；None 走保守規則）與執行時系統會蓋掉的鍵（ADR-0345）
    card_fields: tuple[str, ...] | None = None
    card_reserved: frozenset[str] = approval_flow.NATIVE_CARD_RESERVED
    local: LocalCall | None = None  # 在使用者電腦上跑的指令（ADR-0353）：核對過的那一份
    # 政策評估的那一份情境（套過 ``seen_by_policy``）：核准那一刻重跑政策用（C4）
    policy_context: PolicyContext | None = None


def _role_allows(
    identity: AgentIdentity, name: str, server: str | None = None, bare: str | None = None
) -> bool:
    """角色現在能不能呼叫這個工具（``bare`` 是 MCP 的裸工具名）；跳卡前與核准那一刻共用（C4）."""
    if server:
        return permission_service.is_mcp_tool_allowed(server, bare or name, identity)
    return permission_service.resolve_grants(identity.agent_role).tools.allows(name)


@dataclass(frozen=True)
class _Clearance:
    """核准段的結果。

    ``blocked`` 不是 None 時工具不跑：錯誤事件、結束記號與 PermissionDenied 都已經送完，
    ``execute_to_queue`` 直接回傳它。其餘欄位是放行時交給後段的可信值。
    """

    blocked: str | None = None
    hitl_preapproved: bool = False
    card_complete: bool = False  # 審批卡沒截斷任何參數（IDE「由人核准」標記的前提）
    approved_by: str | None = None
    escalated_reason: str | None = None  # 審查員轉人時的理由（ADR-0318）
    resolution: ApprovalResolution | None = None  # 人按卡片的解算（預覽決定要看誰決定的）
    ask_in_helper: str | None = None  # 本機指令要人在小幫手的視窗按：為什麼（代碼）
    # 這次放行用的是在場的審查標準（送審時有人在場、審查員放行）；執行前已降級的就不跑
    reviewed_attended: bool = False
    # 照哪一張離開許可、主人哪一次離開審完放行的（ADR-0374）：終端只在兩個都一樣時跑
    away_permit_id: tuple[str, int] | None = None


def _readonly_level(call: _ApprovalCall, clearance: _Clearance) -> object:
    """靠政策免審放行的只看不改指令記下的模式（ADR-0371）；不是的、人按過核准卡的回 None."""
    by_policy = call.is_terminal and not clearance.hitl_preapproved
    return call.decision.metadata.get(READONLY_COMMAND_REASON) if by_policy else None


def _note_readonly_auto_allow(call: _ApprovalCall, clearance: _Clearance) -> None:
    """Auto 下只看不改、沒問審查員就放行的終端指令記一次（ADR-0371）.

    hook 要人確認而跳了卡的算卡，不算這個。
    """
    if _readonly_level(call, clearance) == "Auto":
        approval_stats.record_auto_allow(call.name, "readonly_command", skip=skip_for(call.ctx))


def _subagent_commands(ctx: dict[str, Any]) -> bool:
    """窄開關打開的子代理（ADR-0333；判斷在 ``presence``，和存下的指令輸出共用）。"""
    return is_project_subagent(ctx)


def _review_identity(call: _ApprovalCall) -> AgentIdentity:
    """審查員的費用與上限記在誰身上：窄開關的子代理記在派它的靈魂，其他是呼叫者本人。"""
    return project_subagent_parent(call.ctx) or call.identity


def _review_denied_suggestion(ctx: dict[str, Any]) -> str | None:
    """審查員判 deny 時的建議：子代理交回派它的主代理（ADR-0333），其他用預設說法。"""
    return blocked_call_suggestion(ctx) if ctx.get("subagent_run") is True else None


async def _own_task_list(
    name: str, action: Any, args: dict[str, Any], identity: AgentIdentity, ctx: dict[str, Any]
) -> bool:
    """Manual、有人在場、四個記帳動作之一而且參數是自己的清單時，才查這段對話的清單（ADR-0354）.

    對不上對話（會寫到不屬於任何對話的那張）或查詢出錯都不算，照舊跳卡。
    """
    # 只是省查詢：要不要放行由政策決定（看 environment 的 auth_level）
    if normalize_auth_mode(ctx.get("auth_level")) in AUTO_MODES or not attended_turn(ctx):
        return False
    if not own_task_list_bookkeeping(name, action, args, identity.agent_id):
        return False
    try:
        return await board_conversation(ctx, identity) is not None
    except Exception:
        logger.warning("Task list conversation lookup failed; the card stays", exc_info=True)
        return False


def _clear_consecutive_blocks(
    ctx: dict[str, Any], review: ReviewOutcome | None, *, human_only: bool
) -> None:
    """人核准了審查員轉人（或熔斷）造成的卡：這一輪的連續被擋歸零（ADR-0354）.

    底線、hook 要求的、Manual 的卡核准不動計數（那些卡沒有審查結果）；只清有人在場那一輪的
    ``main``，累計不動。核准已經過隔離確認（``approval_flow``）。
    """
    if review is None or human_only:
        return
    cell = attended_cell(ctx, unattended_breakers)
    if cell is not None:
        cell.human_approved()


async def _prepared_by_class(
    execution_class: ToolExecutionClass, name: str, args: dict[str, Any], ctx: Any, model: Any,
    verb_param: str | None,
) -> LocalCall | str | None:
    """政策之前照執行類別先看一次：要擋的回錯誤文字，其他工具回 None.

    ``verb_param`` 是動詞所在的參數名；給了就要是文字，終端看的是 ``command``。
    在使用者電腦上跑的（ADR-0353 PR 6a）在這裡核對好，之後每一關看的都是這一份。
    """
    if execution_class == ToolExecutionClass.MISMATCH:
        return tool_errors.build_tool_error(
            tool_errors.PERMISSION_DENIED,
            "Registered handler does not match its trusted execution classification.",
            suggestion="Report the registration mismatch; do not retry this call.",
            denied_tool=name,
            reason="execution_classification_mismatch",
        )
    text_param = "command" if execution_class == ToolExecutionClass.TERMINAL else verb_param
    # 政策、審查員、hook 與審批卡看的都是文字（ADR-0254 2026-12-23 修訂）
    if text_param and not isinstance(args.get(text_param, ""), str):
        return tool_errors.build_tool_error(
            tool_errors.VALIDATION_ERROR,
            f"{name} was not run: {text_param} must be one text string.",
            suggestion=f"Call it again with {text_param} as a single string.",
            param=text_param,
        )
    if execution_class != ToolExecutionClass.LOCAL:
        return None
    try:
        return await prepare_local_call(args, ctx, ctx.get("session_id"), model=model)
    except Exception:
        logger.exception("A local command could not be checked, so it does not run")
        return NOT_CHECKED


def _human_only_suggestion(call: _ApprovalCall) -> str:
    """只有人能核准、又沒有人在場時的建議：預設不要重試、不要繞過.

    照離開許可、看不懂的動態 shell 換個寫法就能送審（ADR-0374 D4c），先說怎麼換；底線與黑名單
    （看得懂、用變數拼出來的也是）換了一樣不行，照舊不說；hook 要人確認時也是.
    """
    blocked = blocked_call_suggestion(call.ctx)
    kind = human_only_detail(call.decision.metadata)
    reviewable = call.isolation.away and autonomy_service.relaxations().dynamic_shell_review
    if call.pre_hooks.ask or not reviewable or kind not in get_args(DynamicShellKind):
        return blocked
    if call.policy_context is None or plain_forms(call.policy_context.resource) is not None:
        return blocked
    return (
        "If it can be written so the reviewer can read it (> only to a relative path in the "
        "project, only variables set in the same command; see the tool description), call it "
        f"again that way. Otherwise: {blocked}"
    )


def _unattended_denial(
    call: _ApprovalCall, review: ReviewOutcome | None, *, human_only: bool
) -> str | None:
    """要人核准、但沒人在場時的拒絕文字；回 None＝終端走 terminal.py 的遺留通道照跑。

    這一輪超過 1 小時沒操作（ADR-0366）放在最前面：模型看得到原因，終端也不落到遺留通道。照離開許可
    審過的（ADR-0374）說真正的原因。
    專用空間降級後改判的 HUMAN_ONLY 也走這裡，所以排在底線那一關之前（碰到底線的也說降級，
    結果一樣是拒絕，統計照舊記原本的原因碼）。
    """
    name, ctx = call.name, call.ctx
    lapsed = turn_lapsed(ctx, get_current_epoch())
    if lapsed and call.isolation.away is None:
        return approval_flow.presence_lapsed_error(name, ctx)
    if human_only:
        # H1 錨（headless fail-closed）：HUMAN_ONLY 連終端也直接拒絕
        return approval_flow.human_only_unavailable_error(
            name, call.decision.reason, suggestion=_human_only_suggestion(call)
        )
    if call.pre_hooks.ask:
        # hook 要求人核准：無人在場一律拒絕，終端也不落到遺留通道（ADR-0292）
        return hook_ask_unavailable_error(name, call.pre_hooks.ask_reason)
    if review is not None:
        return approval_flow.auto_review_no_human_error(
            name,
            review.reason,
            headless_terminal=review.code == CODE_HEADLESS_TERMINAL,
            suggestion=blocked_call_suggestion(ctx),
        )
    if not call.is_terminal:
        # 非終端工具無審批通道＝零執行（終端維持 terminal.py 遺留通道）
        return tool_errors.build_tool_error(
            tool_errors.PERMISSION_DENIED,
            f"Tool '{name}' requires human approval under auth level "
            f"'{ctx.get('auth_level', 'Manual')}', and no approval channel is "
            "available in this session.",
            suggestion=blocked_call_suggestion(ctx),
            denied_tool=name,
            reason="approval_required",
        )
    return approval_flow.presence_lapsed_error(name, ctx) if lapsed else None


async def _note_waiting(
    call: _ApprovalCall, code: WaitingReason | Callable[[], WaitingReason | None] | None
) -> None:
    """已經拒絕之後記進「等你回來」清單（ADR-0374）；MCP 只記名稱，不看參數."""
    args = None if call.hook_call.mcp_server else call.args
    await waiting_list.note(call.ctx, tool=call.name, code=code, args=args)


async def _report_review_usage(call: _ApprovalCall, usage: ReviewUsage) -> None:
    """有送出去的審查才算：加進這一回合的累計，送 ``review_usage`` 給畫面（每次送累計值）.

    不加進 ``token_usage``、不另外記帳（``complete_once`` 已經記在被審的靈魂身上）。
    同一輪的工具會同時送審：讀、加、存回之間沒有 await，佇列也不設上限（put 不會讓出），
    所以累計不會互蓋，畫面收到的累計值一路往上。
    """
    if usage == NO_REVIEW_USAGE:
        return
    before = call.ctx.get(REVIEW_USAGE_CTX)
    total = (before if isinstance(before, ReviewUsage) else NO_REVIEW_USAGE).plus(usage)
    call.ctx[REVIEW_USAGE_CTX] = total
    await call.queue.put(review_usage_event(total.tokens, total.cost_usd))


async def _emit_held(call: _ApprovalCall, denied_text: str, log_reason: str | None) -> str:
    """沒有卡片可按就拒絕的出口：錯誤事件 → 小提示 → 結束記號 → PermissionDenied。"""
    name = call.name
    logger.warning(
        "🖐️ HITL Hold (fail-closed): %s -> %s | Reason: %s",
        call.identity.agent_id,
        name,
        log_reason,
    )
    await call.queue.put(
        ToolCallEvent(
            call_id=call.call_id,
            tool_name=name,
            arguments=call.args,
            status="error",
            error_class=tool_errors.extract_error_class(denied_text),
            result_text=denied_text,
        ).to_result_sse()
    )
    denied_reason = tool_errors.extract_field(denied_text, "reason")
    notice: dict[str, Any] | None
    if denied_reason == HOOK_DENIED_REASON:
        notice = turn_notice_event(
            NOTICE_HOOK_DENIED, f"🚫 hook 拒絕: {name}", tool=name, call_id=call.call_id
        )
    elif denied_reason == approval_flow.AUTO_REVIEW_DENIED_REASON:
        notice = turn_notice_event(
            NOTICE_REVIEW_DENIED, f"🚫 審查員不准: {name}", tool=name, call_id=call.call_id
        )
    elif denied_reason in (STOPPED_REASON, PERSON_FIRST_REASON):
        notice = None  # 使用者按了停止、心跳讓人先：不是攔截，不另外提示
    else:
        notice = turn_notice_event(
            NOTICE_APPROVAL_BLOCKED,
            f"🖐️ 待審批攔截（fail-closed）: {name}",
            tool=name,
            call_id=call.call_id,
        )
    if notice is not None:
        await call.queue.put(notice)
    await call.queue.put(None)
    notify_permission_denied(call.ctx, call.hook_call, denied_reason)
    return denied_text


def _card_stats(
    call: _ApprovalCall, *, human_only: bool, review: ReviewOutcome | None
) -> CardStatsTag:
    """這張工具卡的統計分類（ADR-0355）：底線 ＞ hook ＞ 審查員轉人 ＞ 其他；無痕不記."""
    return CardStatsTag(
        reason=card_reason(
            human_only=human_only, hook=call.pre_hooks.ask, reviewed=review is not None
        ),
        surface="tool",
        skip=skip_for(call.ctx),
        review_code=normalize_review_code(review.code) if review is not None else None,
        detail=human_only_detail(call.decision.metadata) if human_only else None,
    )


class ToolExecutor:
    """統一工具執行中樞.

    協調不同來源的工具 (Builtin, Memory, Projects, MCP), 並在執行前強制
    通過 Gate 2 安全攔截與身分主權鎖定.
    """

    def __init__(
        self,
        protocol_manager: Any,
        tool_registry: dict[str, Any],
        memory_tool_registry: dict[str, Any],
        *,
        enforce_advertised: bool = True,
    ) -> None:
        """初始化執行器並掛載工具註冊表.

        Args:
            protocol_manager: MCP 協議管理者.
            tool_registry: 核心工具註冊表.
            memory_tool_registry: 記憶工具註冊表.
            enforce_advertised: 只執行這一輪列給模型的工具；預設開（舊審查報告甲-3），
                只有人按的 ``/debug/execute`` 明寫關；建立後不能改.
        """
        self.protocol_manager = protocol_manager
        self.tool_registry = tool_registry
        self.memory_tool_registry = memory_tool_registry
        self._enforce_advertised = enforce_advertised

    @property
    def enforce_advertised(self) -> bool:
        """是否核對這一輪列給模型的工具（唯讀）."""
        return self._enforce_advertised

    def _offer_denial(
        self, name: str, advertised: Any, handler: str | None, server: str | None, tool: str | None
    ) -> str | None:
        """核對這一輪的清單；放行回 None，否則回結構化錯誤（不進 PaC／審查員／審批卡）.

        ``advertised`` 是 ``execute_to_queue`` 從 ctx 讀的那一份（只讀一次，審批卡也用它）。
        """
        available = isinstance(advertised, AdvertisedTools)
        if handler is None:  # 不是 builtin／memory：MCP 核對 (伺服器, 裸工具名)
            if available and server and advertised.permits_mcp(server, tool or ""):
                return None
            registry = getattr(self.protocol_manager, "registry", None)
            known = bool(server) and (
                (registry is not None and registry.get_server(server) is not None)
                or (available and advertised.has_server(server))
            )
            if not known:
                return _unknown_tool_error(name)
        if not available:  # 接線問題：一律擋下，和「沒列出」分開回報
            logger.error("Advertised tool list unavailable; blocked %s", name)
            return tool_errors.build_tool_error(
                tool_errors.INTERNAL_ERROR,
                "This turn's tool list is unavailable; tool calls are blocked.",
                suggestion="Report this to the user; do not retry.",
                denied_tool=name,
                reason="advertised_tools_unavailable",
            )
        if handler is not None and advertised.permits_native(name, LEGACY_ADVERTISED_SUCCESSORS):
            return None
        return tool_errors.build_tool_error(
            tool_errors.PERMISSION_DENIED,
            f"Tool '{name}' was not offered to you in this turn.",
            suggestion="Only call tools from this turn's tool list; tools of a server connected "
            "via connect_mcp_server become available on the next turn.",
            denied_tool=name,
            reason="not_advertised",
        )

    def _server_config(self, server: str | None) -> Any:
        """這台 MCP 現在的設定；不是 MCP 或沒有這台是 None."""
        registry = getattr(self.protocol_manager, "registry", None)
        return registry.get_server(server) if server and registry is not None else None

    def _user_scope_denial(self, name: str, ctx: dict[str, Any], server: str | None) -> str | None:
        """使用者各自授權的 MCP 只給人在場、和靈魂的前景對話（ToolLayer 之外的第二層防線）."""
        config = self._server_config(server)
        if getattr(config, "auth_mode", None) != "oauth_user" or user_scoped_mcp_allowed(
            ctx, now=get_current_epoch()
        ):
            return None
        return tool_errors.build_tool_error(
            tool_errors.PERMISSION_DENIED,
            f"Tool '{name}' uses the user's own authorization, which only works in a foreground "
            "conversation with a soul while the user is present.",
            suggestion="Do not retry this tool in this run.",
            denied_tool=name,
            reason=USER_SCOPED_MCP_UNAVAILABLE,
        )

    def _system_settings_denial(
        self, name: str, args: dict[str, Any], identity: AgentIdentity
    ) -> str | None:
        """寫進全系統設定的內建工具看主人是誰；擋下時不跳卡、不送審（ADR-0377 決定 14）."""
        if name not in self.tool_registry or not writes_system_settings(name, args):
            return None
        return system_tool_refusal(identity)

    async def _await_human_approval(
        self,
        *,
        stats: CardStatsTag,
        name: str,
        args: dict[str, Any],
        call_id: str,
        agent_id: str,
        session_id: str | None,
        tool_action: str | None,
        queue: asyncio.Queue[dict[str, Any] | None],
        review_reason: str | None = None,
        hook_reason: str | None = None,
        human_only: bool = False,
        on_card_shown: Callable[[], None] | None = None,
        tool_preview: ToolPreview | None = None,
        on_resolved: Callable[[ApprovalResolution], Awaitable[None]] | None = None,
        stopped: Callable[[], bool] | None = None,
        card_fields: tuple[str, ...] | None = None,
        card_reserved: frozenset[str] = approval_flow.NATIVE_CARD_RESERVED,
        on_card_truncated: Callable[[bool], None] | None = None,
        lapsed: Callable[[], bool] | None = None,
        waits_for_owner: bool = False,
        recheck: Callable[[], Awaitable[str | None]] | None = None,
    ) -> str:
        """統一審批 broker（H2）：委派 ``approval_flow.await_human_approval``。

        回 "approved"|"rejected"|"cancelled"|"timeout"|"queue_full"|"card_unshowable"。
        風險章在此依本模組的政策 SSOT 求出。卡上的參數照 ``card_fields``／``card_reserved`` 排
        （ADR-0345）。``stats`` 是這張卡的統計分類（ADR-0355），原樣交下去。
        """
        risk = "dangerous"
        if permission_service.policies:
            risk = permission_service.policies.tool_risk.class_for(name, tool_action)
        return await approval_flow.await_human_approval(
            stats=stats,
            name=name,
            args=args,
            call_id=call_id,
            agent_id=agent_id,
            session_id=session_id,
            risk=risk,
            emit=queue.put,
            review_reason=review_reason,
            hook_reason=hook_reason,
            human_only=human_only,
            on_card_shown=on_card_shown,
            tool_preview=tool_preview,
            on_resolved=on_resolved,
            stopped=stopped,
            card_fields=card_fields,
            card_reserved=card_reserved,
            on_card_truncated=on_card_truncated,
            lapsed=lapsed,
            waits_for_owner=waits_for_owner,
            recheck=recheck,
        )

    async def _card_target(self, call: _ApprovalCall) -> tuple[object, object]:
        """卡片講的專案（含資料夾）與那一台 MCP 的設定：送審前讀一次，核准那一刻再比（C4）."""
        project = await approval_flow.card_project(call.ctx, call.session_id)
        return project, self._server_config(call.hook_call.mcp_server)

    async def _card_recheck(self, call: _ApprovalCall, target: object) -> str | None:
        """核准那一刻重算（C4）：專案與 MCP 沒換、角色還有授權，再重記帳本、重跑政策.

        政策（底線、黑名單、隔離）只看變嚴：變成拒絕、或新變成「只有人能核准」就作廢。
        只換會隨時間變的兩個隔離欄位，在場與模式照政策時（請求者本人按核准會先重新計時；
        到點的情況在核准判斷的第一步處理）。
        """
        now = await self._card_target(call)
        if now[0] is approval_flow.PROJECT_UNREAD or now != target:
            return "project or MCP server"
        server, bare = call.hook_call.mcp_server, call.hook_call.mcp_tool
        if not _role_allows(call.identity, call.name, server, bare):
            return "role"
        level = await policy_level(  # 同時重記帳本：卡片的隔離紀錄、執行時的 grant 都是新的
            call.identity, call.ctx, call.session_id, call.call_id,
            tool=call.name, args=call.args, builtin=call.builtin,
        )
        if call.policy_context is None:
            return "policy_missing"
        changed = {"isolation": level.level, "isolation_refused": level.refused_reason}
        environment = {**call.policy_context.environment, **changed}
        decision = permission_service.evaluate_policy(
            call.policy_context.model_copy(update={"environment": environment})
        )
        if decision.effect == "DENY":
            return "policy_deny"
        if decision.effect == "HUMAN_ONLY" and call.decision.effect != "HUMAN_ONLY":
            return "human_only"
        return None

    async def _clear_unless_stopped(self, call: _ApprovalCall) -> _Clearance:
        """核准段放行之後再看一次停止：還沒開始的工具不開始（ADR-0318 2026-12-16 修訂）。

        不管是誰放行的（審查員、人、YOLO）；之後到交給工具之間只剩參數檢查與查專案。
        用在場的審查標準放行的呼叫（終端、git 寫入、派子代理等都算），到這裡已降級的也不跑
        （ADR-0366）；靠「有人在場」才免審的只看不改指令也一樣（ADR-0371）。用沒人在場的標準審的
        （心跳、``headless_terminal``）不受影響。
        """
        clearance = await self._clear_for_execution(call)
        if clearance.blocked is not None:
            return clearance
        if own_turn_over(call.ctx):  # 停止優先：和卡片收回同一個順序（ADR-0292）
            stopped = approval_flow.turn_stopped_error(
                call.name, suggestion=_review_denied_suggestion(call.ctx)
            )
            return _Clearance(blocked=await _emit_held(call, stopped, CODE_STOPPED))
        if person_waiting(call.ctx):  # 心跳：有人說了話，還沒開始的先不做（ADR-0393）
            later = approval_flow.person_first_error(call.name)
            return _Clearance(blocked=await _emit_held(call, later, PERSON_FIRST_REASON))
        attended_basis = (
            clearance.reviewed_attended or _readonly_level(call, clearance) in AUTO_MODES
        )
        if attended_basis and turn_lapsed(call.ctx, get_current_epoch()):
            lapsed = approval_flow.presence_lapsed_error(call.name, call.ctx)
            blocked = await _emit_held(call, lapsed, PRESENCE_LAPSED)
            await _note_waiting(call, PRESENCE_LAPSED)
            return _Clearance(blocked=blocked)
        _note_readonly_auto_allow(call, clearance)
        return clearance

    async def _clear_for_execution(self, call: _ApprovalCall) -> _Clearance:
        """政策、hook 與預覽之後，決定這次呼叫能不能跑（審查員、審批卡、沒人在場的拒絕）。

        刻意不包錯誤處理：審查員或 hook 的例外、停止的取消照舊往外傳。
        """
        # H2（hitl-unification）：CONFIRM 的統一 HITL 處置。
        # - 互動會話（resumable_stream＝UI 聊天）：審批卡走**當前聊天 SSE**（統一
        #   broker），人類 approve/reject 後才續行——「未決不執行」的 H1 錨永遠成立。
        # - headless（heartbeat／派工／SNS 等）：無人可問 → fail-closed 拒絕（H1 行為
        #   保持）；終端例外——維持 terminal.py 內部遺留通道（ToukaUI 訂閱者或
        #   ui_unavailable fail-closed），互動會話則同走 broker 並以 _hitl_preapproved
        #   告知 terminal 跳過自帶審批。
        # HUMAN_ONLY（硬地板，ADR-0246）：同一張人類審批卡；無人在場一律拒絕，終端也不
        # 落到遺留通道；自帶審批工具也先過這張卡（審查員與模式都不能代替人）。
        # 在場判斷（U2c-2）：子代理、派工、心跳都算無人在場——子代理的卡只會被子 loop 吞掉。
        # REVIEW（Auto 審查員，U2c-3）：allow 以可信 kwarg _approved_by 交給工具（terminal 只
        # 重驗地板、不再審）；escalate 跳同一張人類卡、卡上帶審查理由（無人在場拒絕，終端也
        # 不落到遺留通道）；deny 直接拒絕。審查員的 allow 只滿足 REVIEW，不能代替人核准。
        decision, pre_hooks = call.decision, call.pre_hooks
        approved_by: str | None = None
        human_only = decision.effect == "HUMAN_ONLY"
        needs_human = (
            human_only
            or pre_hooks.ask
            or (
                decision.effect == "CONFIRM"
                and call.execution_class != ToolExecutionClass.SELF_APPROVING
            )
        )
        # 有人在場而且沒降級（ADR-0366）：降級後照沒人在場的規則
        interactive = attended_now(call.ctx, get_current_epoch())
        away = None if interactive else call.isolation.away  # 剛好回來就照在場的標準，不用許可
        may_ask = interactive and (needs_human or decision.effect == "REVIEW")
        target = await self._card_target(call) if may_ask else None
        review: ReviewOutcome | None = None
        escalated_reason: str | None = None  # 審查員轉人時的理由（ADR-0318）
        denied_text: str | None = None
        if decision.effect == "REVIEW" and not pre_hooks.ask:
            review = await self._run_auto_review(call, interactive)
            await _report_review_usage(call, review.usage)
            for notice in filter(None, map(review_grant_notice, review.grant_changes)):
                await call.queue.put(notice)
            if review.verdict == "allow":
                approved_by = APPROVED_BY_AUTO_REVIEWER
            elif review.verdict == "deny":
                denied_text = approval_flow.auto_review_denied_error(
                    call.name, review.reason, suggestion=_review_denied_suggestion(call.ctx)
                )
            elif review.code == CODE_STOPPED:
                # 已按停止或這一輪已結束（ADR-0354）：不跳一張馬上又被收掉的卡
                denied_text = approval_flow.turn_stopped_error(
                    call.name, suggestion=_review_denied_suggestion(call.ctx)
                )
            else:
                needs_human = True
                escalated_reason = review.reason
        # ADR-0292：PermissionRequest hook——要跳卡之前（無人在場沒有卡，也不問 hook）。只能拒絕。
        if needs_human and interactive and denied_text is None:
            denied_text = await run_permission_request_hooks(call.ctx, call.hook_call)
        if needs_human and denied_text is None and call.local and call.local.command:
            # 不建立審批卡：網頁的核准對使用者電腦上的指令一律無效（ADR-0353、禁令 64 ②）。
            # 看輸出、停止不是指令：hook 要人確認時照一般跳卡
            return _Clearance(
                escalated_reason=escalated_reason,
                ask_in_helper=why_ask(decision, hook=pre_hooks.ask, reviewed=review is not None),
            )
        if needs_human and denied_text is None:
            if interactive:
                return await self._ask_human(
                    call,
                    human_only=human_only,
                    review=review,
                    approved_by=approved_by,
                    escalated_reason=escalated_reason,
                    target=target,
                )
            denied_text = _unattended_denial(call, review, human_only=human_only)
        if denied_text is not None:
            blocked = await _emit_held(
                call, denied_text, review.code if review is not None else decision.reason
            )
            await _note_waiting(
                call,
                lambda: waiting_list.waiting_reason(decision, hook=pre_hooks.ask, review=review),
            )
            return _Clearance(blocked=blocked)
        return _Clearance(
            approved_by=approved_by,
            escalated_reason=escalated_reason,
            reviewed_attended=interactive and review is not None,
            away_permit_id=(away.permit_id, away.absence) if away and approved_by else None,
        )

    async def _run_auto_review(self, call: _ApprovalCall, interactive: bool) -> ReviewOutcome:
        """REVIEW 送 Auto 審查員；``interactive`` 由呼叫端在送審前算好（只算一次）。

        窄開關打開的子代理（ADR-0333）：指令照樣送審（不看全域 ``headless_terminal``），費用記在
        派它的靈魂身上。擋下次數算在哪一格見 ``auto_reviewer.breaker_cell_for``（ADR-0354：
        子代理算在派它那一輪的另一格）；同一格前面還有審查在問時，先送一個等待審查的狀態。
        能不能用新標準（預設放行、有風險才轉人）只在這裡問一次 ``attended_review``；照離開許可審的
        （ADR-0374）一律用平常的標準，不問。
        """
        args, session_id = call.args, call.session_id
        # 在使用者電腦上跑的指令有自己的標準，看的是核對過的那一份（ADR-0353）
        local = call.local.command if call.local is not None else None
        is_local = local is not None
        if local is not None:
            args = local.shown()
        away, ctx = None if interactive else call.isolation.away, call.ctx
        user_intent, refused = ctx.get("user_intent"), False
        if away:  # 離開之前在這一輪裡說的也要看得到，標準不變（ADR-0374）
            said, refused = said_this_turn(session_id, ctx.get(TURN_STREAM_ID))
            user_intent = away_permit_intent(away.goal, user_intent, said)
        facts = ActionFacts(call.name, args, builtin=call.builtin, terminal=call.is_terminal)
        attended = (
            None
            if is_local or away
            else await attended_context_for(call.ctx, facts, session_id, now=get_current_epoch())
        )
        cell = breaker_cell_for(call.ctx, unattended_breakers)
        if cell is not None and cell.lock.locked():
            await call.queue.put({"type": "touka_status", "status": f"waiting_review: {call.name}"})
        return await auto_reviewer.review(
            _review_identity(call),
            ReviewRequest(
                tool_name=call.name,
                arguments=args,
                is_command=call.is_terminal,
                # 和 terminal._execute_core 共用：非 Windows 一律 bash
                shell_kind=effective_shell(args.get("env")) if call.is_terminal else None,
                human_present=interactive,
                user_intent=user_intent,
                session_id=session_id,
                breaker=cell,
                stopped=lambda: review_should_stop(call.ctx),
                isolation=reviewer_level(call.name, call.isolation, builtin=call.builtin),
                subagent_command=call.is_terminal and _subagent_commands(call.ctx),
                away_permit_command=away is not None,
                refused_this_turn=refused,
                take_reset=lambda: away is not None and take_breaker_reset(ctx),
                # E3：這一輪的專案（ctx 優先，子代理的 session_id 是 None；不看模型參數）；
                # 讀不到時丟例外、由審查員轉人，不當成沒有專案
                project_lookup=lambda: session_project_id_strict(call.ctx, session_id),
                attended_context=attended,
                is_local=is_local,
                local=local.review if local is not None else None,
                taken_back=lambda: words_taken_back(call.ctx, session_id),
            ),
        )

    async def _ask_human(
        self,
        call: _ApprovalCall,
        *,
        human_only: bool,
        review: ReviewOutcome | None,
        approved_by: str | None,
        escalated_reason: str | None,
        target: object,
    ) -> _Clearance:
        """跳審批卡等人決定；沒核准時送錯誤事件與結束記號（不送小提示）再發 PermissionDenied。"""
        name, args, ctx = call.name, call.args, call.ctx
        resolutions: list[ApprovalResolution] = []
        card_truncated: list[bool] = []  # 卡上參數有沒有截斷（和卡片同一次計算）

        async def settled(done: ApprovalResolution) -> None:
            resolutions.append(done)
            await approval_flow.note_human_rejection(ctx, call.session_id, done)

        verdict = await self._await_human_approval(
            stats=_card_stats(call, human_only=human_only, review=review),
            name=name,
            args=args,
            call_id=call.call_id,
            agent_id=call.identity.agent_id,
            session_id=call.session_id,
            tool_action=call.tool_action,
            queue=call.queue,
            review_reason=review.reason if review is not None else None,
            hook_reason=(call.pre_hooks.ask_reason or "") if call.pre_hooks.ask else None,
            human_only=human_only,
            on_card_shown=lambda: notify_approval_card(ctx, name),
            tool_preview=call.preview,
            on_resolved=settled,
            stopped=lambda: own_turn_over(ctx),
            card_fields=call.card_fields,
            card_reserved=call.card_reserved,
            on_card_truncated=card_truncated.append,
            lapsed=lambda: turn_lapsed(ctx, get_current_epoch()),
            # 小幫手的清單號碼 9 分鐘就過期（ADR-0317）：等更久的核准不算數，照舊逾時
            waits_for_owner=call.preview is None and approval_flow.card_waits_for_owner(ctx),
            recheck=lambda: self._card_recheck(call, target),
        )
        resolution = resolutions[-1] if resolutions else None
        if verdict == "approved":
            _clear_consecutive_blocks(ctx, review, human_only=human_only)
            return _Clearance(
                hitl_preapproved=True,
                card_complete=bool(card_truncated) and not card_truncated[-1],
                approved_by=approved_by,
                escalated_reason=escalated_reason,
                resolution=resolution,
            )
        lapsed = verdict == approval_flow.PRESENCE_LAPSED_VERDICT
        result_text = (
            approval_flow.presence_lapsed_error(name, ctx)
            if lapsed
            else approval_flow.approval_denied_error(name, verdict, review_reason=escalated_reason)
        )
        logger.warning("🖐️ HITL %s: %s -> %s", verdict, call.identity.agent_id, name)
        await call.queue.put(
            ToolCallEvent(
                call_id=call.call_id,
                tool_name=name,
                arguments=args,
                status="error",
                error_class=tool_errors.extract_error_class(result_text),
                result_text=result_text,
            ).to_result_sse()
        )
        await call.queue.put(None)
        # 使用者按停止不算被拒（ADR-0292）：停止收掉的卡（和已停止而沒跳的卡）不發
        # PermissionDenied；看解算者，卡片被關（/v1/tools/cancel）照舊發
        denied_reason = tool_errors.extract_field(result_text, "reason")
        closer = resolution.resolver_id if resolution else approval_flow.STOPPED_RESOLVER
        if verdict == "cancelled" and closer == approval_flow.STOPPED_RESOLVER:
            denied_reason = STOPPED_REASON
        notify_permission_denied(ctx, call.hook_call, denied_reason)
        await _note_waiting(call, PRESENCE_LAPSED if lapsed else None)
        return _Clearance(blocked=result_text)

    async def execute_to_queue(
        self,
        name: str,
        args: dict[str, Any],
        request_id: str,
        ctx: dict[str, Any],
        queue: asyncio.Queue[dict[str, Any] | None],
        call_id: str | None = None,
        actually_used_tools: set[str] | None = None,
        *,
        for_model: bool = False,
        images: ToolImages | None = None,
        notices: list[str] | None = None,
    ) -> str:
        """執行工具並推送到隊列.

        ``for_model``：回傳值給模型迴圈時，太長的工具輸出只截這一份（核准說明與 hook 輸出照接），
        畫面事件與成功判定拿完整版（ADR-0323）；``/debug/execute`` 不指定、拿完整版。

        Args:
            name: 工具名稱.
            args: 參數.
            request_id: 請求 ID.
            ctx: 上下文.
            queue: 隊列.
            call_id: 調用 ID.
            actually_used_tools: 工具追蹤.
            for_model: 回傳給模型迴圈時為 True（太長的輸出只截這一份）.
            images: 收圖盒；工具帶回的圖放進去，文字結果裡只有一行.
            notices: 接上的背景指令通知也放一份進去；這個結果被清掉時留著（ADR-0368）.

        Returns:
            str: 最終回傳文字.
        """
        record_tool_usage(actually_used_tools, name, args)
        bind_turn_spend(ctx)  # 審查員、互審、評分的花費記進這一輪（ADR-0372）
        model_text: str | None = None  # for_model 時給模型的那一份

        call_id = call_id or fallback_call_id()

        # 提取身分實體 (Identity SSOT)
        identity: AgentIdentity | None = ctx.get("identity")
        if not isinstance(identity, AgentIdentity):
            # 門禁失敗：若無身分物件，嚴禁執行
            logger.error("🚫 Identity Missing in ToolExecutor for request %s", request_id)
            result_text = tool_errors.build_tool_error(
                tool_errors.INTERNAL_ERROR,
                "Tool execution requires a verified agent identity, but none was provided.",
                suggestion="Report this to the user; the session context is missing identity.",
            )
            await queue.put(
                ToolCallEvent(
                    call_id=call_id,
                    tool_name=name,
                    arguments=args,
                    status="error",
                    error_class=tool_errors.extract_error_class(result_text),
                    result_text=result_text,
                ).to_result_sse()
            )
            await queue.put(None)
            return result_text

        agent_id = identity.agent_id
        session_id = ctx.get("session_id")
        model = ctx.get("model")

        # Resolve the same native branch used below (builtin wins duplicates).
        # Advertised schemas and PaC risk levels never substitute for role grants.
        if name in self.tool_registry:
            handler_source, resolved_handler = "builtin", self.tool_registry[name]
        elif name in self.memory_tool_registry:
            handler_source, resolved_handler = "memory", self.memory_tool_registry[name]
        else:
            handler_source, resolved_handler = None, None
        is_native = handler_source in {"builtin", "memory"}
        if is_native and not _role_allows(identity, name):
            result_text = tool_errors.build_tool_error(
                tool_errors.PERMISSION_DENIED,
                "Native tool is not granted to the verified role.",
                suggestion="Use a tool granted to this identity.",
                denied_tool=name,
                reason="native_tool_rbac",
            )
            await queue.put(
                ToolCallEvent(
                    call_id=call_id,
                    tool_name=name,
                    arguments={},
                    status="error",
                    error_class=tool_errors.PERMISSION_DENIED,
                    result_text=result_text,
                ).to_result_sse()
            )
            await queue.put(None)
            return result_text

        # 0. 執行前身份與政策核對 (Gate 2 - Execution Layer Guard)
        mcp_server = None
        mcp_tool_name = None
        if (
            name not in self.tool_registry
            and name not in self.memory_tool_registry
            and self.protocol_manager
            and hasattr(self.protocol_manager, "resolve_tool")
        ):
            mcp_server, mcp_tool_name = self.protocol_manager.resolve_tool(name)

        # 這一輪清單核對（模型迴圈）：角色權限之後、軸 B／PaC／審查員／審批卡之前；使用者各自授權
        # 的 MCP 另外再核一次在場條件（ADR-0281 T1）。清單只在這裡讀一次，審批卡的欄位也從它查
        advertised = ctx.get("advertised_tools")
        offer_denial = (
            (
                self._offer_denial(name, advertised, handler_source, mcp_server, mcp_tool_name)
                or self._user_scope_denial(name, ctx, mcp_server)
            )
            if self._enforce_advertised
            else None
        ) or self._system_settings_denial(name, args, identity)
        if offer_denial is not None:
            await queue.put(
                ToolCallEvent(
                    call_id=call_id,
                    tool_name=name,
                    arguments={},
                    status="error",
                    error_class=tool_errors.extract_error_class(offer_denial),
                    result_text=offer_denial,
                ).to_result_sse()
            )
            await queue.put(None)
            await waiting_list.note_early_refusal(ctx, name, args, offer_denial)
            return offer_denial

        # vault-jailed MCP（如 docgen）：不再交出任何根，工具在這裡就以固定原因拒絕、不送出；
        # 放在審批卡與 hook 之前，人不會核准一個不會執行的呼叫（ADR-0293）
        if mcp_server:
            try:
                mcp_vault_jail.apply(self.protocol_manager.registry, mcp_server)
            except mcp_vault_jail.VaultJailedToolUnavailableError as refused:
                result_text = tool_errors.build_tool_error(
                    tool_errors.PERMISSION_DENIED,
                    str(refused),
                    suggestion="Do not retry this tool; tell the user it is switched off for now. "
                    'Plain-text files, PDFs and images can be read with the read tool '
                    '(scope "personal").',
                    denied_tool=name,
                    reason=refused.reason,
                )
                logger.warning("🛡️ Vault-jailed MCP tool refused: %s -> %s", agent_id, name)
                await queue.put(
                    ToolCallEvent(
                        call_id=call_id,
                        tool_name=name,
                        arguments={},
                        status="error",
                        error_class=tool_errors.PERMISSION_DENIED,
                        result_text=result_text,
                    ).to_result_sse()
                )
                await queue.put(None)
                return result_text

        # Gate 2a（ADR-0195 軸 B）：MCP 工具面 RBAC。模型迴圈裡廣告面（這一輪的清單）也是
        # 執行條件（上面的核對），但列出不等於有權限：角色授權仍在這裡獨立核對，執行面
        # 才是執法。
        mcp_rbac_denied = bool(mcp_server) and not _role_allows(
            identity, name, mcp_server, mcp_tool_name
        )

        execution_class = (
            classify_registered_tool(name, resolved_handler, BUILTIN_EXECUTION_BINDINGS)
            if handler_source == "builtin"
            else ToolExecutionClass.ORDINARY
        )
        action_param = permission_service.get_tool_action_param(name)
        named = action_param or ("action" if name in ACTION_NOT_IN_POLICY else None)
        verb_param = named if is_native else None
        prepared = await _prepared_by_class(execution_class, name, args, ctx, model, verb_param)
        if isinstance(prepared, str):
            await queue.put(
                ToolCallEvent(
                    call_id=call_id,
                    tool_name=name,
                    arguments={},
                    status="error",
                    error_class=tool_errors.extract_error_class(prepared),
                    result_text=prepared,
                ).to_result_sse()
            )
            await queue.put(None)
            await waiting_list.note_early_refusal(ctx, name, args, prepared)
            return prepared
        local: LocalCall | None = prepared
        is_terminal = execution_class == ToolExecutionClass.TERMINAL

        # 構建 PaC 上下文（聚合工具抽動詞進 tool_action——審計只記動詞、不記整包 args）
        policy_action = args.get(action_param) if action_param else None
        # 隔離層級只由身分、ctx／session 的專案與 monitor 決定（args 只用來算同意 subject）
        isolation = await policy_level(
            identity,
            ctx,
            session_id,
            call_id,
            tool=name,
            args=args,
            builtin=handler_source == "builtin",
        )
        # 「在場」看最後一次操作（ADR-0366）：降級後 YOLO 封頂成 Auto，在場的判斷照沒人在場
        now = get_current_epoch()
        level = effective_auth_level(ctx, now)
        policy_context = PolicyContext(
            actor=identity,
            resource=args.get("command", name) if is_terminal else name,
            action="terminal_execute" if is_terminal else "tool_call",
            environment={
                "auth_level": level,
                "session_id": session_id,
                "mcp_server": mcp_server,
                "tool": name,
                "tool_action": policy_action,
                "floor_action": floor_tool_action(name, args),  # F5 動詞，不看設定檔
                "isolation": isolation.level,
                "isolation_refused": isolation.refused_reason,  # 專用空間（ADR-0332）
                "human_present": attended_now(ctx, now),
                "read_only_run": bool(ctx.get("subagent_read_only")),
                # 子代理的指令（ADR-0333）：窄開關與派它的那一輪還在不在、有沒有降級
                "subagent_run": ctx.get("subagent_run") is True,
                "subagent_project_commands": ctx.get(SUBAGENT_PROJECT_COMMANDS) is True,
                "parent_turn_active": parent_turn_active(ctx),
                "parent_present": not presence_lapsed(ctx, now),
                # Manual 下不跳卡的內部記帳（ADR-0354）：有人在場的聊天那一輪、只改自己的清單
                "attended_turn": attended_turn(ctx),
                # C 段的放寬（ADR-0371、ADR-0375）：可以放寬的這一輪與各自的開關（只由伺服器算）
                RELAXABLE_TURN: relaxable_turn(ctx, now, web_turn=on_web_stream(ctx)),
                AWAY_PERMIT_COMMAND: isolation.away is not None,  # 這一條照離開許可（ADR-0374）
                READONLY_COMMANDS: autonomy_service.relaxations().readonly_commands,
                SKILL_FOLDERS: open_skill_folders(ctx),  # 讀開著的技能附的檔（ADR-0394）
                DYNAMIC_SHELL_REVIEW: autonomy_service.relaxations().dynamic_shell_review,
                "own_task_list": await _own_task_list(name, policy_action, args, identity, ctx),
            },
        )

        policy_context = local.seen_by_policy(policy_context) if local else policy_context

        # 執行策略評估
        decision = permission_service.evaluate_policy(policy_context)

        # 給 hook 的工具呼叫資料：hook 只看模型送來的參數（MCP 分支送出的是另一份補上 agent_id
        # 的複本），這裡也複製一份，hook 端改不到。舊工具名稱也比對它對應的新名稱（規則寫
        # execute_command，模型叫 bash 也要比得到）（ADR-0292）
        hook_call = ToolCall(
            name=name,
            args=dict(args),
            call_id=call_id,
            mcp_server=mcp_server,
            mcp_tool=mcp_tool_name,
            aliases=() if mcp_server else legacy_aliases(name, args, LEGACY_ADVERTISED_SUCCESSORS),
        )

        if mcp_rbac_denied or decision.effect == "DENY":
            deny_reason = "mcp_tool_rbac" if mcp_rbac_denied else (decision.reason or "policy")
            denied_message, denied_suggestion = denial_text(
                name, identity.display_role, deny_reason
            )
            result_text = tool_errors.build_tool_error(
                tool_errors.PERMISSION_DENIED,
                denied_message,
                suggestion=denied_suggestion,
                denied_tool=name,
                reason=deny_reason,
            )
            logger.warning("🛡️ Security Block: %s -> %s | Reason: %s", agent_id, name, deny_reason)
            await queue.put(
                ToolCallEvent(
                    call_id=call_id,
                    tool_name=name,
                    arguments=args,
                    status="error",
                    error_class=tool_errors.extract_error_class(result_text),
                    result_text=result_text,
                ).to_result_sse()
            )
            await queue.put(
                turn_notice_event(
                    NOTICE_TOOL_BLOCKED, f"🚫 攔截未授權調用: {name}", tool=name, call_id=call_id
                )
            )
            await queue.put(None)
            # 政策的原因可能是規則文字，hook 只收固定的代碼
            notify_permission_denied(
                ctx, hook_call, "mcp_tool_rbac" if mcp_rbac_denied else "policy"
            )
            return result_text

        # 一定要參數的工具完全沒帶參數：不會成功，在 hook、審查員與審批卡之前就回錯誤，省人的
        # 注意力與審查員的額度。有帶參數、只是少了必填的，照舊在核准之後才檢查（ADR-0229）。
        # 沒有 tool_start：畫面與存下的步驟把結果建成「沒有執行」的一列（chat-readability A2），
        # 另外照舊送一則失敗小提示（舊畫面與 VS Code 擴充靠它）。
        if name in CRITICAL_TOOLS and not args and name != "connect_mcp_server":
            result_text = tool_errors.build_tool_error(
                tool_errors.VALIDATION_ERROR,
                f"Tool '{name}' was called with no arguments; "
                "it requires a JSON object of parameters.",
                suggestion="Retry with the tool's required parameters.",
            )
            await queue.put(
                ToolCallEvent(
                    call_id=call_id,
                    tool_name=name,
                    arguments={},
                    status="error",
                    error_class=tool_errors.VALIDATION_ERROR,
                    result_text=result_text,
                ).to_result_sse()
            )
            await queue.put(
                turn_notice_event(NOTICE_TOOL_FAILED, "❌ 工具執行失敗", tool=name, call_id=call_id)
            )
            await queue.put(None)
            return result_text

        # ADR-0292：PreToolUse hook——政策沒拒絕之後、審查員與審批卡之前。只能擋下或要求人
        # 核准（跳下面同一張人類卡，無人在場拒絕）；不能放行、不能改參數。
        pre_hooks = await run_pre_tool_hooks(ctx, hook_call)
        if pre_hooks.denied_text is not None:
            logger.warning("🪝 Not run (PreToolUse hook or stop): %s -> %s", agent_id, name)
            await queue.put(
                ToolCallEvent(
                    call_id=call_id,
                    tool_name=name,
                    arguments=args,
                    status="error",
                    error_class=tool_errors.PERMISSION_DENIED,
                    result_text=pre_hooks.denied_text,
                ).to_result_sse()
            )
            await queue.put(None)
            return pre_hooks.denied_text

        # ADR-0317：核准前先預覽（目前只有小幫手的搬移與刪除清單）。卡片給人看整份清單，
        # 小幫手之後比對指紋。預覽失敗就不跳卡、不問審查員，直接回錯；這不是政策拒絕，
        # 不觸發 PermissionDenied hook。
        async def _announce_preview() -> None:
            await queue.put({"type": "touka_status", "status": f"previewing: {name}"})

        previewed = await tool_previews.tool_preview(
            name,
            args,
            ctx,
            request_model=model,
            builtin=handler_source == "builtin",
            announce=_announce_preview,
        )
        if isinstance(previewed, str):
            logger.warning("🔎 Preview failed: %s -> %s", agent_id, name)
            await queue.put(
                ToolCallEvent(
                    call_id=call_id,
                    tool_name=name,
                    arguments=args,
                    status="error",
                    error_class=tool_errors.extract_error_class(previewed),
                    result_text=previewed,
                ).to_result_sse()
            )
            await queue.put(None)
            return previewed
        preview: ToolPreview | None = previewed

        # 核准段（審查員、審批卡、沒人在場的拒絕）：不跑時事件與 hook 都已送完，直接回傳
        clearance = await self._clear_unless_stopped(
            _ApprovalCall(
                name=name,
                args=args,
                call_id=call_id,
                request_id=request_id,
                identity=identity,
                session_id=session_id,
                ctx=ctx,
                queue=queue,
                hook_call=hook_call,
                decision=decision,
                pre_hooks=pre_hooks,
                tool_action=policy_context.environment.get("tool_action"),
                preview=preview,
                execution_class=execution_class,
                is_terminal=is_terminal,
                isolation=isolation,
                builtin=handler_source == "builtin",
                card_fields=_card_fields(name, advertised, mcp_server, mcp_tool_name),
                card_reserved=_card_reserved(mcp_server),
                local=local,
                policy_context=policy_context,
            )
        )
        if clearance.blocked is not None:
            return clearance.blocked
        hitl_preapproved = clearance.hitl_preapproved
        card_complete = clearance.card_complete
        approved_by = clearance.approved_by
        escalated_reason = clearance.escalated_reason
        local = local and local.cleared(
            clearance.ask_in_helper,
            approved_by,
            escalated_reason,
            allowed=decision.effect == "ALLOW",
        )

        # ADR-0317：誰決定的只看這裡的可信值；回 None 的工具不送決定，小幫手改跳視窗
        if preview is not None:
            preview = tool_previews.decide(
                preview,
                hitl_preapproved=hitl_preapproved,
                resolution=clearance.resolution,
                approved_by=approved_by,
                auth_level=level,
            )

        # Validate only selected native public calls after policy/approval, before
        # project fallback or trusted metadata injection can consume model values.
        # 有合約的舊名（LEGACY_TOOL_CONTRACTS）也在這裡驗證，照後繼工具的共同欄位。
        # 其他內建工具只核對廣告 schema 列的必要參數（缺了會在工具裡變成 TypeError）。
        validation_error: str | None = None
        if has_native_contract(name) and (
            name in self.tool_registry or name in self.memory_tool_registry
        ):
            args, validation_error = validate_native_arguments(name, args)
        elif handler_source == "builtin":
            validation_error = missing_required_error(name, args)
        if validation_error is not None:
            await queue.put(
                ToolCallEvent(
                    call_id=call_id,
                    tool_name=name,
                    arguments={},
                    status="error",
                    error_class=tool_errors.VALIDATION_ERROR,
                    result_text=validation_error,
                ).to_result_sse()
            )
            await queue.put(None)
            return validation_error

        # 1. 發送 tool_start 事件
        await queue.put(tool_start_event(call_id=call_id, tool=name, args=args))
        await queue.put({"type": "touka_status", "status": f"tool_use: {name}"})

        result_text = ""
        is_success = False
        ran_tool = False  # 工具真的開始跑了（PostToolUseFailure 只看這種失敗）
        post_hooks_ran = False  # 之後才出錯時不要再觸發一次
        duration_ms: float | None = None  # 僅在工具實際執行的路徑設值（早退不設）

        try:
            # 取得執行參數與上下文鎖定
            is_toukasoul = soul_service.is_toukasoul(identity)

            # 專案只來自系統（ctx 或 session 綁定的專案），不收模型在參數裡填的編號
            # （ADR-0304）；注入的 project_id 在 call_kwargs 裡蓋過 args
            project_id = await session_project_id(ctx, session_id)
            # 核准可能等了很久：執行用的模式與在場重新算（ADR-0366）
            now = get_current_epoch()
            level = effective_auth_level(ctx, now)

            async def _emit_event(event: dict[str, Any]) -> None:
                """供工具把結構化事件（tool_stream / 進度）推到本次 SSE 佇列。"""
                await queue.put(event)

            execution_context_kwargs = build_execution_context_kwargs(
                request_id=request_id,
                identity=identity,
                session_id=session_id,
                project_id=project_id,
                model=model,
                is_toukasoul=is_toukasoul,
                auth_level=level,
                # H2：統一 broker 已核准（互動會話 CONFIRM）——終端據此跳過自帶
                # 審批（遺留 ToukaUI 通道）；其他工具照例忽略本 kwarg。request_review
                # 不採用：verification_cmd 逐條跳卡（B2，approval_flow.CommandApprover）。
                hitl_preapproved=hitl_preapproved,
                # U2c-3：Auto 審查員放行 REVIEW 的可信標記（模型自帶的同名參數會被覆寫）
                approved_by=approved_by,
                away_permit_id=clearance.away_permit_id,
                # ADR-0317：核准前的預覽與誰決定的（同上，模型送不進來）
                tool_preview=preview,
                local_call=local,
                tool_images=images,
                # ADR-0148：本 run 是否為互動會話（有人在場可回答審批）——自帶審批
                # 的工具（request_skill_install）據此決定 headless fail-closed。
                interactive=attended_now(ctx, now),
                # P2b/P2d：可選的事件 emit 通道（工具以 **kwargs 取用、不需要者忽略）
                emit_event=_emit_event,
                call_id=call_id,
                # Phase 1（in-process 子代理）：父 PipelineContext——dispatch_subagent
                # 據此衍生子 loop ctx（同慣例：不需要者忽略）
                context=ctx,
            )
            call_kwargs = {
                **args,
                **execution_context_kwargs,
                "identity": identity,
            }

            # --- [工具尋址與執行 - SSOT via ProtocolManager] ---
            # 真正交給 handler 才算「執行過」（T3）；前面任何一關擋下都不算
            record_tool_executed(actually_used_tools, name, args)
            ran_tool = True
            t0_monotonic = get_monotonic_ms()  # 單調時鐘：量測純執行耗時
            if is_native:
                res_data = await resolved_handler(**call_kwargs)
                result_text = str(res_data)
            elif self.protocol_manager and hasattr(self.protocol_manager, "resolve_tool"):
                server_id, actual_tool = mcp_server, mcp_tool_name
                if server_id:
                    # 補 agent_id 只放在送出去的複本：args 和寫回歷史的那份呼叫可能是同一個
                    # dict（Claude、Gemini），改它的話下一輪模型看到自己的呼叫多一個欄位
                    mcp_args = {**args, "agent_id": identity.agent_id}
                    human_present = attended_now(ctx, now)
                    mcp_request_context = build_mcp_request_context(
                        ctx,
                        identity,
                        request_id=request_id,
                        installation_id=server_id,
                        policy_context=policy_context,
                        auth_level=level,
                        # U2c-7：只有人類卡片核准、且卡上參數沒被截斷；審查員與 YOLO 放行不帶
                        human_approved=hitl_preapproved and card_complete,
                    )
                    try:
                        interaction_scope = (
                            bind_mcp_interaction(
                                McpInteractionSink(
                                    queue=queue,
                                    call_id=call_id,
                                    tool_name=name,
                                    agent_id=agent_id,
                                    session_id=session_id,
                                    on_shown=lambda: notify_mcp_input(ctx, name),
                                    before_shown=lambda message, schema: run_elicitation_hooks(
                                        ctx, server_id, message, schema
                                    ),
                                )
                            )
                            if human_present
                            else nullcontext()
                        )
                        with interaction_scope:
                            res_data = await self.protocol_manager.call_tool_on_server(
                                server_id,
                                actual_tool,
                                mcp_args,
                                request_context=mcp_request_context,
                            )
                    except (ToolDisabledError, McpMrtrAuthorizationError) as disabled:
                        # 軸 A（ADR-0195）：供給面把這個工具關掉了。回結構化
                        # PERMISSION_DENIED 而非讓它掉進泛用例外處理——模型才分得出
                        # 「政策關閉」與「伺服器故障」，不會換個名字重試。
                        permission_revoked = isinstance(
                            disabled,
                            McpMrtrAuthorizationError,
                        )
                        result_text = tool_errors.build_tool_error(
                            tool_errors.PERMISSION_DENIED,
                            str(disabled),
                            suggestion=(
                                "Authorization changed while waiting for human "
                                "input. Do not retry without a new user request."
                                if permission_revoked
                                else "This tool is switched off for this server "
                                "installation. Do not retry; use another tool "
                                "or tell the user to re-enable it in settings."
                            ),
                            denied_tool=name,
                            reason=(
                                "mcp_permission_revoked"
                                if permission_revoked
                                else "mcp_tool_disabled"
                            ),
                        )
                        logger.warning("🛡️ Install policy block: %s -> %s", agent_id, name)
                    except McpToolArgumentRefusal as refusal:
                        # 參數放進標頭後超過上限：模型縮短參數即可重試，不是上游故障。
                        ran_tool = False
                        result_text = tool_errors.build_tool_error(
                            tool_errors.VALIDATION_ERROR,
                            str(refusal),
                            suggestion="These arguments are sent as HTTP headers; non-ASCII "
                            "text is base64-encoded (about 4 bytes per CJK character). "
                            "Shorten the argument values and retry.",
                            denied_tool=name,
                            reason=refusal.reason,
                        )
                    except McpToolCatalogRefusal as refusal:
                        # ADR-0203 dep1：伺服器當下清單不允許（隔離／不在清單），不是上游故障。
                        ran_tool = False
                        result_text = tool_errors.build_tool_error(
                            tool_errors.PERMISSION_DENIED
                            if refusal.quarantined
                            else tool_errors.RESOURCE_NOT_FOUND,
                            str(refusal),
                            suggestion="Do not retry this tool; tell the user the MCP "
                            "server's current tool list does not allow it.",
                            denied_tool=name,
                            reason=refusal.reason,
                        )
                    except McpOperationException as exc:
                        result_text = tool_errors.build_tool_error(
                            exc.error.tool_error_class,
                            f"MCP operation failed: {exc.error.message}",
                            suggestion=(
                                "Report the upstream failure to the user; retry only "
                                "when the operation is known to be safe."
                            ),
                            touka_error_code=exc.error.touka_error_code,
                            mcp_error_kind=exc.error.kind.value,
                            protocol_code=exc.error.protocol_code,
                        )
                    else:
                        if not isinstance(res_data, McpCompleteOutcome):
                            msg = "MCP manager returned a non-canonical tool outcome."
                            raise TypeError(msg)
                        if res_data.is_error:
                            upstream_message = _render_mcp_complete(res_data)
                            result_text = _mcp_error_result(
                                message=upstream_message,
                                source_protocol_version=(res_data.source_protocol_version),
                                kind=McpErrorKind.TOOL_RESULT,
                            )
                        else:
                            result_text = _render_mcp_complete(res_data, images)
                else:
                    ran_tool = False
                    result_text = _unknown_tool_error(name)
            else:
                ran_tool = False
                result_text = _unknown_tool_error(name)

            duration_ms = get_monotonic_ms() - t0_monotonic  # 純執行耗時（additive）

            # 結構化 payload（錯誤或狀態 JSON，如 approval_pending）不注入
            # 時間尾綴——保持 JSON 可解析。
            if not tool_errors.is_structured_payload(result_text):
                result_text = inject_time_to_result(result_text, name)
            # P2a-2：結構化結果為準（結構化的權限拒絕也算失敗）；沒有結構的和 hook 用
            # 同一條規則（終端看結束碼、其他看開頭），中段出現 ❌／Error: 不算失敗。
            is_success = result_counts_as_success(name, result_text)

            # --- [終端機自動修復邏輯] ---
            if name in TERMINAL_REPAIR_TOOLS:
                exit_code_match = TERMINAL_EXIT_CODE.search(result_text)
                if exit_code_match and session_id and _first_repair_report(session_id, name, args):
                    exit_code = int(exit_code_match.group(1))
                    if exit_code != 0 and session_id:
                        repair_instr = autonomy_service.get_repair_instruction(
                            session_id, exit_code
                        )
                        if repair_instr:
                            result_text += repair_instr
                            # P1 結構化進度：終端自我修復第 attempt/max 次
                            attempt, max_attempts = autonomy_service.get_repair_state(session_id)
                            await queue.put(
                                repair_event(attempt=attempt, max_attempts=max_attempts)
                            )
                    elif exit_code == 0 and session_id:
                        autonomy_service.reset_repair_attempts(session_id)

            # ADR-0292：PostToolUseFailure 在工具跑了卻失敗時執行，成功時執行 PostToolUse（兩邊
            # 和畫面用同一條規則；工具自己回的權限拒絕兩個都不執行）。hook 的補充說明（含
            # PreToolUse 的）當成資料接在結果後面，畫面上的成功與否照上面的判定不變。
            hook_outputs = list(pre_hooks.outputs)
            if ran_tool and _counts_as_tool_failure(name, result_text):
                hook_outputs += await run_post_tool_failure_hooks(ctx, hook_call, result_text)
            elif is_success:
                hook_outputs += await run_post_tool_hooks(ctx, hook_call, result_text)
            post_hooks_ran = True
            note = _approval_note(
                name,
                args,
                failed=tool_errors.is_tool_error(result_text),
                person=hitl_preapproved,
                reviewer=approved_by == APPROVED_BY_AUTO_REVIEWER,
                review_reason=escalated_reason,
            )
            # 靈魂第一次碰到的子資料夾：它的 AGENTS.md 接在截短之後（ADR-0363 PR 4）
            rules = await rules_for_call(ctx, name, args, project_id, worked=is_success)
            if for_model:
                model_text = attach_rules(
                    attach_to_tool_result(
                        approval_flow.with_approval_note(cap_tool_result(result_text), note),
                        hook_outputs,
                    ),
                    rules,
                )
                result_text = cap_for_screen(name, result_text)
            result_text = attach_rules(
                attach_to_tool_result(
                    approval_flow.with_approval_note(result_text, note), hook_outputs
                ),
                rules,
            )

            # 2. 發送 tool_result 事件（封套 SSOT：success/error 投影 ＋ additive
            #    duration_ms／error_class；失敗才抬 error_class、成功不帶）
            if is_success:
                record_tool_succeeded(actually_used_tools, name, args)
            await queue.put(
                ToolCallEvent(
                    call_id=call_id,
                    tool_name=name,
                    arguments=args,
                    status="ok" if is_success else "error",
                    error_class=(
                        None if is_success else tool_errors.extract_error_class(result_text)
                    ),
                    duration_ms=duration_ms,
                    result_text=result_text,
                ).to_result_sse()
            )

            # 3. 畫面上的小提示（ADR-0322 PR 2b：不再混進回覆文字）
            time_str, weekday = get_taipei_time_info()
            finished_at = f"{time_str} ({weekday})"
            await queue.put(
                turn_notice_event(
                    NOTICE_TOOL_FINISHED,
                    f"✅ 時間記錄：{finished_at}",
                    tool=name,
                    time=finished_at,
                    call_id=call_id,
                )
                if is_success
                else turn_notice_event(
                    NOTICE_TOOL_FAILED, "❌ 工具執行失敗", tool=name, call_id=call_id
                )
            )

        except Exception as e:
            logger.exception("Error executing tool %s", name)
            model_text = None  # 例外時回傳的是錯誤，不是先前算好的那份
            # P5b：把真正的錯誤類別＋訊息帶到前端，取代籠統 "Execution failed"。先遮金鑰與
            # 本機路徑再截短（禁令 23）：先截的話，跨過截斷處的機密只剩半段、遮不到
            detail = sanitize_error_text(f"{type(e).__name__}: {e}")
            await queue.put(tool_error_event(call_id=call_id, message=f"工具執行失敗：{detail}"))
            await queue.put(tool_exception_notice(name, detail, call_id))
            result_text = approval_flow.with_approval_note(
                tool_errors.from_exception(e, detail),
                _approval_note(
                    name,
                    args,
                    failed=True,
                    person=hitl_preapproved,
                    reviewer=approved_by == APPROVED_BY_AUTO_REVIEWER,
                    review_reason=escalated_reason,
                ),
            )
            hook_outputs = list(pre_hooks.outputs)
            if ran_tool and not post_hooks_ran and _counts_as_tool_failure(name, result_text):
                hook_outputs += await run_post_tool_failure_hooks(ctx, hook_call, result_text)
            result_text = attach_to_tool_result(result_text, hook_outputs)

        finally:
            await queue.put(None)

        # 背景指令結束的通知只接在真的回給模型的那一份（ADR-0365）：取走與回傳之間沒有 await；
        # 接上的那一段也交給呼叫端，這個結果被清掉時留著（ADR-0368）
        return (
            result_text
            if model_text is None
            else take_and_attach(model_text, identity, ctx, session_id, notices)
        )
