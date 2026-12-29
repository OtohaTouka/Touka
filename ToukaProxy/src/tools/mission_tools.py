"""自主任務看板工具 (Autonomous Mission Board Tools).

作為代理人的「外部執行記憶 (External Executive Memory)」，
負責任務樹的分解、狀態追蹤與產出物連結。
此工具確保 Agent 在長期任務中具備進度感知能力，並能解決多輪對話中的專注力流失問題。

ADR-0051 擴充：
  - initialize + notify_on_complete=True → 為每個 task 生成 callback_token
  - await_dispatch_result → 在同一個 ReAct loop 內等待 DispatchAgent 回呼結果

ADR-0343 PR 2：每個動作一個函式，都回 ``ActionOutcome``；``mission_tools`` 只做字面比對分派
（守衛 #45 只看它的本體）、錯誤包裝與無條件的收尾（``_finish_action``）。新動作 add_tasks、
edit_task、remove_task 調整還沒開始的步驟。PR 3：收尾時把寫好的清單推到這段對話的畫面。
"""

import json
import logging
from dataclasses import dataclass
from typing import Any

from memory_server.models.mission import MissionState, TaskStatus
from memory_server.services.mission_manager import (
    DISPATCH_AGENT_ID,
    STALE_OPEN_BOARD_DAYS,
    MissionBookUnreadableError,
    MissionManager,
    MissionPersistenceError,
    TaskListRuleError,
)
from memory_server.utils.no_follow import LINK_REFUSED_MESSAGE, LinkRefusedError
from memory_server.utils.zone_paths import ZonePath, ZoneSegmentError
from src.core.exceptions import ErrorCode
from src.models.identity import AgentIdentity
from src.services import continuity_events
from src.services.approval_flow import CommandApprover
from src.services.auto_reviewer import auto_reviewer
from src.services.autonomy import autonomy_service
from src.services.command_ownership import call_owner
from src.services.dispatch_callback_store import get_callback_store
from src.services.hooks.lifecycle import notify_task_completed, notify_tasks_created
from src.services.hooks.tool_hooks import STOPPED_REASON
from src.services.interjection_queue import interjection_waiting
from src.services.isolation.policy import (
    PROJECT_NOT_YOURS,
    project_refusal,
    refusal_error,
    session_project_id,
    session_project_id_strict,
    session_project_root,
)
from src.services.mission_conversation import ConversationLookupError, board_conversation
from src.services.mission_status import PLAIN_PROGRESS_WORDS, board_text, task_status_parts
from src.services.parent_turn import review_should_stop
from src.services.project_place import PROJECT_ON_COMPUTER
from src.services.resource_manager import resource_manager
from src.services.running_commands import running_commands
from src.services.subagent_registry import subagent_registry
from src.services.subagent_slots import STOP_CHECK_SECONDS
from src.services.tool_errors import (
    INTERNAL_ERROR,
    PERMISSION_DENIED,
    VALIDATION_ERROR,
    build_tool_error,
)
from src.tools.contracts import (
    EXTERNAL_DISPATCH_NOTE,
    MAX_AWAIT_SECONDS,
    SUBAGENT_TIMEOUT_SECONDS,
    limit_minutes,
    native_parameters,
)
from src.tools.execution_context import EventEmitter
from src.utils.presence import attended_now, effective_auth_level, is_human_present
from src.utils.task_list_events import task_list_event
from src.utils.time_utils import get_current_epoch, get_monotonic_ms

logger = logging.getLogger(__name__)

_INTERJECTED = "INTERJECTED"
_AWAIT_STOP_HINT = "先做別的事或先回報，不要連續重複等。"
# 這次寫入為了騰出空間清掉了其他對話很久沒動、沒做完的清單：失效不沉默（ADR-0078、0343）
IDLE_LISTS_CLEARED_NOTE = (
    "Note: to make room, {count} unfinished task list(s) of other conversations, not updated "
    f"for over {STALE_OPEN_BOARD_DAYS} days, were cleared and cannot be restored. Tell the user; "
    "those conversations are still there and their task lists can be rebuilt."
)
# 規則擋下（TaskListRuleError）時給模型的建議：照訊息改這次的呼叫，不要原樣重試
RULE_REFUSED_SUGGESTION = (
    "Change the call as the message says (get_board shows the current task list); "
    "retrying the same call gives the same answer."
)
_REVIEW_HINTS = {
    "APPROVED": "審查通過——可 update_status DONE。",
    "APPROVED_LOW_CONFIDENCE": "同模型審查放行但不背書——建議人工複核後再 DONE。",
    "REVISING": "退回修正——依 critic 意見修改產出後再 request_review。",
    "BLOCKED_FOR_HUMAN": "轉人工——需 human-ack 或改任務狀態。",
}


@dataclass(frozen=True)
class ActionOutcome:
    """一個動作的結果：給模型的文字；寫入類動作成功時帶寫好的那張清單（只讀類 ``None``）."""

    text: str
    board: MissionState | None = None


@dataclass(frozen=True)
class MissionCall:
    """這次呼叫各動作共用的東西：清單擁有者的目標、``board_conversation`` 核對過的這段對話."""

    manager: MissionManager
    identity: AgentIdentity
    target_agent_id: str | None
    conversation: str | None
    ctx: Any
    emit: EventEmitter | None = None  # 這一輪串流的事件通道（工具執行器注入；沒有就不推畫面）

    @property
    def hook_ctx(self) -> Any:
        """給 hook 與活動紀錄的 ctx；沒有請求 ctx 時至少帶身分."""
        return self.ctx or {"identity": self.identity}


def _agent_artifact_root(identity: AgentIdentity) -> ZonePath | None:
    """互審蒐證的 artifact 檢查根＝看板擁有者的個人空間（相對路徑 base；ADR-0293 區內路徑）.

    與檔案動詞（read/write scope=personal）同一個沙盒根，也是 verification_cmd 的 cwd。
    解析不到時回 None（呼叫端 fail-closed），**不得**退回 Proxy 行程的 cwd。
    v1：以呼叫者身分的 vault 為準（主 agent 擁看板＋產出）。
    """
    return resource_manager.agent_drive(identity)


def _normalize_task_keys(task: dict[str, Any]) -> dict[str, Any]:
    """Schema 扁平鍵（task_id/dependency_task_ids）→ 引擎鍵（id/dependencies）正規化.

    Tier 2 壓平：schema 廣告自我說明的鍵名（與 update_status 的 task_id 一致）；
    引擎（MissionManager）維持既有鍵。舊鍵直通（向後相容既有 prompt／錄製案例）；
    兩者並存時以既有引擎鍵優先。
    """
    out = {k: v for k, v in task.items() if k not in ("task_id", "dependency_task_ids")}
    if "id" not in out and task.get("task_id"):
        out["id"] = task["task_id"]
    if "dependencies" not in out and task.get("dependency_task_ids") is not None:
        out["dependencies"] = task["dependency_task_ids"]
    return out


def _task_inputs(raw: Any) -> list[Any]:
    """initialize／add_tasks 的步驟清單：扁平鍵換成引擎鍵."""
    return [_normalize_task_keys(t) if isinstance(t, dict) else t for t in raw or []]


def _render_board(mission: Any) -> str:
    """``get_board`` 的 Markdown（從 ``mission_tools`` 拆出，複雜度棘輪）.

    清單文字是模型寫的（外部派工的工人也寫得到）：每個欄位經 ``board_text`` 壓成一行、中和區塊
    標籤，換行不能假裝成另一步（ADR-0343 PR 3）。
    """
    res = [f"## 📋 Mission: {board_text(mission.goal)}"]
    res.append(f"**Overall Status:** {mission.status}")
    res.append("\n**Tasks:**")
    for t in mission.tasks:
        # 原因本來就逐項印在下面的 Test Log 與 Blocker，這裡只寫狀態（ADR-0316 PR 2）
        icon, word = task_status_parts(t.status)
        dep = f" (Needs: {', '.join(map(board_text, t.dependencies))})" if t.dependencies else ""

        art_list = []
        if t.artifact_ref:
            art_list.append(f"Art: {board_text(t.artifact_ref)}")
        if getattr(t, "artifact_refs", None):
            art_list.append(f"Arts: {', '.join(map(board_text, t.artifact_refs))}")
        art_str = f" [{'; '.join(art_list)}]" if art_list else ""

        verification = (
            f" (Verify: {board_text(t.verification_cmd)})"
            if getattr(t, "verification_cmd", None)
            else ""
        )
        t_log = f" — *Test Log:* {board_text(t.test_log)}" if getattr(t, "test_log", None) else ""
        b_detail = (
            f" — *Blocker:* {board_text(t.blocker_detail)}"
            if getattr(t, "blocker_detail", None)
            else ""
        )

        res.append(
            f"{icon} **{board_text(t.id)}** [{word}]: {board_text(t.description)}"
            f"{dep}{art_str}{verification}{t_log}{b_detail}"
        )

    return "\n".join(res)


# --------------------------------------------------------------------------- #
# 各動作（每個都回 ActionOutcome）
# --------------------------------------------------------------------------- #


async def _initialize(call: MissionCall, kwargs: dict[str, Any]) -> ActionOutcome:
    """建立這段對話的清單；做到一半的不能整張換新（MissionManager 擋）."""
    goal = kwargs.get("goal")
    if not goal:
        return ActionOutcome("Error: 'goal' is required to initialize a mission.")
    mission = await call.manager.initialize_mission(
        identity=call.identity,
        goal=goal,
        initial_tasks=_task_inputs(kwargs.get("tasks")),
        target_agent_id=call.target_agent_id,
        conversation=call.conversation,
    )
    continuity_events.record_mission_started(call.identity, mission, call.ctx)
    notify_tasks_created(call.hook_ctx, mission)
    if kwargs.get("notify_on_complete") and call.target_agent_id == "DispatchAgent":
        return ActionOutcome(await _register_callbacks(call, mission, goal), mission)
    return ActionOutcome(
        f"✅ Mission Initialized: '{goal}' with {len(mission.tasks)} tasks.", mission
    )


async def _register_callbacks(call: MissionCall, mission: MissionState, goal: str) -> str:
    """ADR-0051：外部派工的每個 task 生成 callback_token，存進 metadata."""
    store = get_callback_store()
    callback_tokens: dict[str, str] = {}
    for task in mission.tasks:
        token = store.generate_token()
        store.register(token)
        callback_tokens[task.id] = token
    mission.metadata["dispatch_callbacks"] = callback_tokens
    await call.manager.save_mission(
        call.identity, mission, call.target_agent_id, conversation=call.conversation
    )
    token_lines = "\n".join(f"  {tid}: {tok}" for tid, tok in callback_tokens.items())
    return (
        f"✅ Mission Initialized: '{goal}' with {len(mission.tasks)} tasks.\n"
        f"Callback tokens:\n{token_lines}\n"
        f"注意：{EXTERNAL_DISPATCH_NOTE}。"
    )


async def _await_dispatch_result(call: MissionCall, kwargs: dict[str, Any]) -> ActionOutcome:
    """等子代理或外部派工的結果（不碰清單）."""
    callback_token: str = kwargs.get("callback_token", "")
    timeout: float = float(kwargs.get("timeout", 300))
    if not callback_token:
        return ActionOutcome("Error: 'callback_token' is required for await_dispatch_result.")

    # Phase 4（需求 3 韌性）：耐久優先——結果已算完（含跨重啟：記憶體 Event
    # 沒了、但耐久落盤還在）即直接重讀、不空等到 TIMEOUT。
    from src.services.subagent_results import read_result  # noqa: LOCAL_IMPORT_BAN

    result = read_result(call.identity, callback_token)
    if result is None:
        result = await _wait_for_result(callback_token, timeout, call.ctx or {})
        # 等待期間（或剛好在等）才落盤者，超時再撈一次耐久（跨重啟窗）。
        if result.get("status") in ("TIMEOUT", "UNKNOWN_TOKEN"):
            durable = read_result(call.identity, callback_token)
            if durable is not None:
                result = durable
    # 站內憑證逾時不作廢（ADR-0318）：再等就接著等；憑證不明表示結果不會來了。
    # 寫明什麼時候該停，免得模型連續重複等
    if result.get("status") == _INTERJECTED:
        return ActionOutcome(
            f"有人插話，先回來處理。{_subagent_progress(callback_token)}，"
            "之後再等同一個憑證會接著等。"
        )
    if result.get("status") == "TIMEOUT":
        return ActionOutcome(
            f"Error: 等了 {timeout:g} 秒還沒有結果。{_subagent_progress(callback_token)}，"
            "之後再等同一個憑證會接著等：這一輪就要用到結果的話，"
            f"timeout 給到 {MAX_AWAIT_SECONDS:g}；不然先回報，結果會留著。"
            f"{_AWAIT_STOP_HINT}"
        )
    if result.get("status") == "UNKNOWN_TOKEN":
        return ActionOutcome(
            "Error: Unknown callback token（憑證不明）："
            "可能已經拿過結果、太久沒來拿被清掉，"
            "或 Touka 重啟過；這個憑證不會再有結果，需要的話重新派工或回報。"
            f"{_AWAIT_STOP_HINT}"
        )
    subagent_registry.mark_read(callback_token)  # 下一輪「最近結束」標成讀過（ADR-0319）
    return ActionOutcome(_render_dispatch_result(result))


async def _wait_for_result(token: str, timeout: float, ctx: Any) -> dict[str, Any]:  # noqa: ASYNC109
    """站內憑證一小段一小段等，有人插話就先回來；外部派工的一逾時就作廢，只能整段等."""
    store = get_callback_store()
    if not store.is_in_process(token):
        return await store.wait_for_result(token, timeout=timeout)
    until_ms = get_monotonic_ms() + timeout * 1000
    while True:
        left = max(0.0, (until_ms - get_monotonic_ms()) / 1000)
        result = await store.wait_for_result(token, timeout=min(left, STOP_CHECK_SECONDS))
        if result.get("status") != "TIMEOUT" or left <= STOP_CHECK_SECONDS:
            return result
        if interjection_waiting(ctx):
            return {"status": _INTERJECTED}


def _subagent_progress(token: str) -> str:
    entry = subagent_registry.with_token(token)
    if entry is None:
        longest = limit_minutes(SUBAGENT_TIMEOUT_SECONDS)
        return f"若這是 dispatch_subagent 的憑證，子代理可能還在跑（最長約 {longest} 分鐘）"
    if entry.waiting:
        return "子代理還在排隊、沒有開始（同時跑的數量滿了）"
    ran = limit_minutes(get_current_epoch() - entry.started_at)
    return f"子代理還在跑：已經約 {ran} 分鐘，最長約 {limit_minutes(entry.time_limit)} 分鐘"


def _render_dispatch_result(result: dict[str, Any]) -> str:
    lines = [
        "✅ Dispatch result received.",
        f"Task: {result.get('task_id', 'unknown')}",
        f"Status: {result.get('status', 'unknown')}",
    ]
    # Phase 2：結構化回報渲染（in-process 子代理 deliver 攜帶；缺欄位＝舊格式直通）
    report_status = result.get("report_status")
    if report_status:
        conf = result.get("confidence")
        conf_str = f", confidence {conf}" if conf is not None else ""
        struct_str = "structured" if result.get("structured") else "unstructured"
        lines.append(f"Report: {report_status} ({struct_str}{conf_str})")
    claims = result.get("claims") or []
    if claims:
        lines.append("Claims:")
        lines.extend(f"  - {c}" for c in claims[:8])
    artifact_refs = result.get("artifact_refs") or []
    if artifact_refs:
        lines.append(f"Artifacts: {', '.join(artifact_refs[:10])}")
    # 子代理被拒答、被擋或提到沒呼叫的工具（系統寫的，不是子代理說的；ADR-0323）
    lines.extend(f"System note: {note}" for note in result.get("system_notes") or [])
    full = result.get("full_output")  # 太長只放了結尾：全文怎麼讀（ADR-0359）
    if full:
        size, output_id = full["total_chars"], full["output_id"]
        lines.append(f"Full output: {size} chars, output_id={output_id}（{full['note']}）")
    lines.append(f"Result: {result.get('result_summary', '')}")
    return "\n".join(lines)


def _review_approver(call: MissionCall, kwargs: dict[str, Any]) -> CommandApprover | None:
    """B2：有人在場才建 approver——每條需要核准的 verification_cmd 各跳一張卡.

    步驟 id＝<本次 id>:verify:<n>。無人在場或子代理（卡會被子 loop 吞掉）＝None＝不跳卡、
    不執行，本輪等人確認（B1）。
    """
    ctx = call.ctx or {}
    if not (
        kwargs.get("_interactive")
        and kwargs.get("_emit_event")
        and kwargs.get("_call_id")
        and not ctx.get("subagent_run")
    ):
        return None
    return CommandApprover(
        emit=kwargs["_emit_event"],
        parent_call_id=kwargs["_call_id"],
        agent_id=call.identity.agent_id,
        session_id=kwargs.get("session_id"),
        identity=call.identity,
        ctx=ctx,
    )


def _not_checked_reply(task_id: str, review_status: str) -> str:
    """專案在使用者的電腦上（ADR-0378）：不算過也不算失敗，請代理人告訴使用者."""
    return build_tool_error(
        PERMISSION_DENIED,
        f"Task '{task_id}' was not checked: its files are on the project owner's computer, where "
        "Touka cannot run or read anything by itself. It now waits for a person.",
        suggestion="Tell the user what was done and how they can check it. Do not say it passed.",
        reason=PROJECT_ON_COMPUTER,
        review_status=review_status,
        review_locked=False,
    )


def _human_gate_reply(task_id: str, outcome: Any) -> str:
    """B1：卡在人類這一關——不叫代理人自己繞去跑指令；與永鎖（一般審查結果）區分."""
    if outcome.human_gate == PROJECT_ON_COMPUTER:
        return _not_checked_reply(task_id, outcome.review_status)
    what = "was not run"
    if outcome.human_gate == "human_rejected_command":
        suggestion = (
            "Ask the human how this task should be verified (for example, a "
            "different verification command) before running request_review again."
        )
    elif outcome.human_gate == "agent_busy":  # ADR-0293 R11
        suggestion = "Try request_review again after the reset or deletion ends."
    elif outcome.human_gate == STOPPED_REASON:  # 可能已經跑到一半（ADR-0318 2026-12-16 修訂）
        what = "did not finish"
        suggestion = "Do not retry; wait for the user's next message."
    elif outcome.human_gate == "approval_card_unshowable":  # ADR-0346
        suggestion = (
            "Tell the user the verification command has characters the approval card cannot "
            "show (a line break other than LF, or a '#' or line-end backslash next to an "
            "invisible, emoji or full-width character); it has to be rewritten before "
            "request_review can run it. Do not run the command another way."
        )
    elif outcome.human_gate == "approval_card_stale":  # C4：人按了核准，但情況變了
        suggestion = (
            "Run request_review once more so a new card shows the current situation. "
            "Do not run the command another way."
        )
    else:
        suggestion = (
            "Wait for the human to come back, then run request_review again "
            "in the chat. Do not run the command another way."
        )
    return build_tool_error(
        PERMISSION_DENIED,
        f"The verification command of task '{task_id}' {what}: {outcome.note}.",
        suggestion=suggestion,
        reason=outcome.human_gate,
        review_status=outcome.review_status,
        review_locked=False,
        evidence=outcome.evidence_digest,
    )


async def _request_review(call: MissionCall, kwargs: dict[str, Any]) -> ActionOutcome:
    """Phase 3（ADR-0137）：對一個 task 跑一輪證據接地互審，結論落板.

    完整往返由主 agent 依回傳的 review_status 決策（APPROVED→可 DONE；REVISING→修正後再
    request_review；BLOCKED_FOR_HUMAN→human-ack）。已做完的步驟在蒐證、跑驗證指令、呼叫審查
    模型之前就擋（不先花錢才失敗；ADR-0343 PR 2）。
    """
    since = running_commands.mark()  # 讀專案之前（ADR-0363）
    task_id = kwargs.get("task_id")
    if not task_id:
        return ActionOutcome("Error: 'task_id' is required for request_review.")
    mission = await call.manager.get_current_mission(
        call.identity, call.target_agent_id, conversation=call.conversation
    )
    task = next((t for t in mission.tasks if t.id == task_id), None) if mission else None
    if task is None:
        return ActionOutcome(f"Error: task '{task_id}' not found on the mission board.")
    if task.status == TaskStatus.DONE:
        return ActionOutcome(
            build_tool_error(
                VALIDATION_ERROR,
                f"Task '{task_id}' is already done; it cannot be reviewed again.",
                suggestion="Review tasks before marking them DONE.",
            )
        )
    artifact_root = _agent_artifact_root(call.identity)
    if artifact_root is None:
        return ActionOutcome(
            "Error: personal vault is unavailable; review evidence cannot be collected safely."
        )

    # 延遲載入：破 review→services 匯入鏈於 tool 熱路徑（builtin/__init__）
    from src.services.review.review_loop import (  # noqa: LOCAL_IMPORT_BAN
        build_critic_completer,
        run_review_round,
    )

    producer_model = kwargs.get("model")
    critic_model = kwargs.get("critic_model") or producer_model
    # critic 走 complete_once：記帳到本工具的已驗證身分（ADR-0244）
    completer = build_critic_completer(call.identity, critic_model) if critic_model else None
    approver = _review_approver(call, kwargs)
    # U2c-3：Auto 下 REVIEW 級驗證指令先由審查員決定（allow 才跑、escalate 再問人）
    session_id = kwargs.get("session_id")
    run_ctx = call.ctx or {}
    reviewer = auto_reviewer.command_reviewer(
        call.identity,
        user_intent=run_ctx.get("user_intent"),
        human_present=approver is not None,
        session_id=session_id,
        ctx=run_ctx,  # 擋下次數和這一輪的工具呼叫同一格（ADR-0354）
        # E3：驗證指令在這一輪的專案根跑，也照專案規則檢查（讀不到就轉人）
        project_lookup=lambda: session_project_id_strict(run_ctx, session_id),
        still_attended=lambda: attended_now(run_ctx, get_current_epoch()),
    )

    # 驗證指令的專案根只來自 session（不讀 project_id kwarg）
    project_id = await session_project_id(run_ctx, session_id)
    project_root = await session_project_root(run_ctx, session_id)
    # 讀完才問，同終端；不改在個人空間跑（ADR-0377、0378）。在電腦上就等人確認；別人的專案沒有要跑
    # 驗證指令時照常審；讀不到時不審
    found = (project_id, project_root)
    refused = await project_refusal(run_ctx, session_id, found=found)
    goes_on = refused == PROJECT_ON_COMPUTER or (
        refused == PROJECT_NOT_YOURS and not task.verification_cmd
    )
    if refused and not goes_on:
        return ActionOutcome(refusal_error(refused, run_ctx))
    owner = call_owner(call.identity, run_ctx, session_id, project_id, project_root, since)

    def _stopped() -> bool:
        return review_should_stop(run_ctx) or running_commands.called_off(owner) is not None

    outcome = None
    try:
        outcome = await run_review_round(
            task=task,
            goal=mission.goal,
            producer_claims=str(kwargs.get("producer_claims", "")),
            artifact_root=artifact_root,
            parent_identity=call.identity,
            mission_id=mission.mission_id,
            manager=call.manager,
            completer=completer,
            critic_model=critic_model,
            producer_model=producer_model,
            # 掃描缺口 E76（ADR-0175）：接上 autonomy config——cost_ceiling_exceeded
            # （互審成本閘、無視 cap.enabled 不可關）與 review.max_attempts 收緊都
            # 吃這個 config；漏傳＝恆 None＝成本天花板在生產永不觸發。
            config=autonomy_service.config,
            # verification_cmd 與 execute_command 同一套指令政策；不採用 request_review
            # 卡的 _hitl_preapproved（卡上看不到指令，B2）。
            auth_level=kwargs.get("auth_level", "Manual"),
            approver=approver,
            reviewer=reviewer,
            project_root=project_root,
            on_computer=refused == PROJECT_ON_COMPUTER,
            # 讀和寫審查結論用同一組「目標＋對話」（ADR-0343）
            target_agent_id=call.target_agent_id,
            conversation=call.conversation,
            session_id=session_id,
            stopped=_stopped,
            # 在場與模式逐條重算（ADR-0366）：開始後才降級的驗證指令照沒人在場的規則
            still_attended=lambda: attended_now(run_ctx, get_current_epoch()),
            mode=lambda: effective_auth_level(
                run_ctx, get_current_epoch(), level=kwargs.get("auth_level", "Manual")
            ),
        )
    finally:
        # 核准後審查若中途拋例外，已開的 verify 步驟以 internal_error 收尾
        if approver is not None:
            await approver.finish(outcome.evidence_digest if outcome is not None else None)
    if outcome.human_gate:
        return ActionOutcome(_human_gate_reply(task_id, outcome))
    return ActionOutcome(
        f"🔎 Review [{task_id}] → {outcome.review_status}\n"
        f"{outcome.note}\n"
        f"Evidence: {outcome.evidence_digest}\n"
        f"{_REVIEW_HINTS.get(outcome.review_status, '')}"
    )


async def _finalize(call: MissionCall, kwargs: dict[str, Any]) -> ActionOutcome:
    """Phase 2（需求 5 閉環）：mission 級最終驗收原語.

    無 verdict → 驗收清單（不記錄、不執行 verification_cmd——證據執行屬 Phase 3）；
    帶 verdict → 經 manager.finalize_mission 記錄（僅全 DONE 可記，鎖內原子）。
    """
    verdict = kwargs.get("verdict")
    mission = await call.manager.get_current_mission(
        call.identity, call.target_agent_id, conversation=call.conversation
    )
    if not mission:
        return ActionOutcome("Error: no active mission to finalize.")
    if verdict is not None and str(verdict).strip():
        state = await call.manager.finalize_mission(
            call.identity, str(verdict), call.target_agent_id, conversation=call.conversation
        )
        continuity_events.record_mission_finalized(call.identity, state, call.ctx)
        return ActionOutcome(
            f"✅ Mission finalized: '{state.goal}'\nVerdict: {state.final_verdict}", state
        )
    if mission.status != TaskStatus.DONE:
        incomplete = [t.id for t in mission.tasks if t.status != TaskStatus.DONE]
        return ActionOutcome(
            "Error: mission not complete — finalize 前所有任務須 DONE。"
            f" 未完成: {', '.join(incomplete)}"
        )
    return ActionOutcome(_render_checklist(mission))


def _render_checklist(mission: MissionState) -> str:
    res = [
        "## 🏁 Finalize 驗收清單",
        f"**原始目標 (goal)**: {mission.goal}",
        "",
        "**逐任務產出面（請對照原始 goal 逐項確認）：**",
    ]
    for t in mission.tasks:
        arts = ", ".join(t.artifact_refs) if t.artifact_refs else (t.artifact_ref or "—")
        t_log = "test_log ✔" if t.test_log else "test_log ✘"
        verify = (
            f" | Verify: `{t.verification_cmd}`（系統未代跑，請自行確認）"
            if t.verification_cmd
            else ""
        )
        res.append(f"- **{t.id}** {t.description} | Artifacts: {arts} | {t_log}{verify}")
    res.append("")
    res.append(
        "逐項確認達成後，以 mission_tools(action='finalize', "
        "verdict='你的驗收結論') 記錄收案；未達成請如實改回任務狀態。"
    )
    return "\n".join(res)


async def _update_status(call: MissionCall, kwargs: dict[str, Any]) -> ActionOutcome:
    """改一步的狀態與產出；沒有真的寫入（已做完的那步再標完成）就不發 hook、不記活動.

    有沒有寫在 ``MissionManager`` 的鎖裡決定（``last_update_written``），並行兩次標完成也只發
    一次（ADR-0343 PR 2 審查修正）。
    """
    task_id = kwargs.get("task_id")
    status_str = kwargs.get("status")
    if not task_id or not status_str:
        return ActionOutcome("Error: 'task_id' and 'status' are required.")
    try:
        status = TaskStatus(status_str.upper())
    except ValueError:
        return ActionOutcome(f"Error: Invalid status '{status_str}'.")

    state = await call.manager.update_task(
        identity=call.identity,
        task_id=task_id,
        status=status,
        artifact_ref=kwargs.get("artifact_ref"),
        artifact_refs=kwargs.get("artifact_refs"),
        test_log=kwargs.get("test_log"),
        blocker_detail=kwargs.get("blocker_detail"),
        target_agent_id=call.target_agent_id,
        conversation=call.conversation,
    )
    text = f"✅ Task '{task_id}' updated to {status_str}."
    if not call.manager.last_update_written:
        return ActionOutcome(text)
    continuity_events.record_task_update(call.identity, state, task_id, status, call.ctx)
    if status == TaskStatus.DONE:
        notify_task_completed(call.hook_ctx, state, task_id)
    return ActionOutcome(text, state)


async def _get_board(call: MissionCall, kwargs: dict[str, Any]) -> ActionOutcome:
    """這段對話的清單（Markdown）."""
    _ = kwargs
    mission = await call.manager.get_current_mission(
        call.identity, call.target_agent_id, conversation=call.conversation
    )
    if not mission:
        return ActionOutcome("No active mission board found. Use 'initialize' to start one.")
    return ActionOutcome(_render_board(mission))


def _missing(message: str) -> ActionOutcome:
    """新動作缺參數：結構化的 VALIDATION_ERROR（禁令 59；ADR-0343 PR 2 審查修正）."""
    return ActionOutcome(build_tool_error(VALIDATION_ERROR, message))


async def _add_tasks(call: MissionCall, kwargs: dict[str, Any]) -> ActionOutcome:
    """加步驟：接在最後，或插在 ``after_task_id`` 後面；每個新步驟發一次 TaskCreated."""
    tasks = _task_inputs(kwargs.get("tasks"))
    if not tasks:
        return _missing("'tasks' is required for add_tasks.")
    state = await call.manager.add_tasks(
        call.identity,
        tasks,
        kwargs.get("after_task_id"),
        call.target_agent_id,
        conversation=call.conversation,
    )
    added = [t.get("id") for t in tasks if isinstance(t, dict)]
    notify_tasks_created(call.hook_ctx, state, task_ids=added)
    return ActionOutcome(f"✅ Added {len(added)} task(s): {', '.join(added)}.", state)


async def _edit_task(call: MissionCall, kwargs: dict[str, Any]) -> ActionOutcome:
    """改寫還沒開始的步驟：文字與「要先做完哪幾步」."""
    task_id = kwargs.get("task_id")
    description = kwargs.get("description")
    dependencies = kwargs.get("dependency_task_ids")
    if not task_id:
        return _missing("'task_id' is required for edit_task.")
    if description is None and dependencies is None:
        return _missing("edit_task needs 'description' or 'dependency_task_ids'.")
    state = await call.manager.edit_task(
        call.identity,
        task_id,
        description=description,
        dependencies=dependencies,
        target_agent_id=call.target_agent_id,
        conversation=call.conversation,
    )
    return ActionOutcome(f"✅ Task '{task_id}' edited.", state)


async def _remove_task(call: MissionCall, kwargs: dict[str, Any]) -> ActionOutcome:
    """拿掉還沒開始的步驟（記進「已拿掉的步驟」）."""
    task_id = kwargs.get("task_id")
    if not task_id:
        return _missing("'task_id' is required for remove_task.")
    state = await call.manager.remove_task(
        call.identity, task_id, call.target_agent_id, conversation=call.conversation
    )
    return ActionOutcome(f"✅ Task '{task_id}' removed from the task list.", state)


# --------------------------------------------------------------------------- #
# 分派、錯誤包裝、收尾
# --------------------------------------------------------------------------- #


async def _prepare_call(
    action: str, identity: AgentIdentity, kwargs: dict[str, Any]
) -> MissionCall:
    """每段對話一張（ADR-0343）：核對過的這段對話，對不上是不屬於任何對話的那張.

    外部派工（DispatchAgent）的看板一律用 ""，由 MissionManager 決定。查不到這段對話綁給誰就丟
    ``ConversationLookupError``、整個拒絕，不落到別張（DEV-B 修正）；等子代理結果不碰清單，不查。
    """
    ctx = kwargs.get("_ctx")
    conversation = (
        None if action == "await_dispatch_result" else await board_conversation(ctx, identity)
    )
    return MissionCall(
        manager=MissionManager(),
        identity=identity,
        target_agent_id=kwargs.get("target_agent_id"),
        conversation=conversation,
        ctx=ctx,
        emit=kwargs.get("_emit_event"),
    )


def _error_result(exc: Exception) -> str:
    """錯誤包裝一處：清單寫了沒有不確定、讀不懂、查不到對話、連結、區段；其他的照舊回訊息."""
    if isinstance(exc, MissionPersistenceError):
        return build_tool_error(
            INTERNAL_ERROR,
            "Mission persistence could not be confirmed.",
            error_code=ErrorCode.PERSISTENCE_ERROR.value,
            outcome="unknown",
            suggestion="Read the current mission before deciding whether to save again.",
        )
    if isinstance(exc, MissionBookUnreadableError):  # 確定沒寫；重試也一樣讀不懂
        return build_tool_error(
            INTERNAL_ERROR,
            MissionBookUnreadableError.MESSAGE,
            suggestion="Tell the user. Do not retry and do not start a new task list.",
            reason="task_list_unreadable",
        )
    if isinstance(exc, ConversationLookupError):
        return build_tool_error(
            INTERNAL_ERROR,
            ConversationLookupError.MESSAGE,
            suggestion="Retry once later; do not start a new task list in the meantime.",
        )
    if isinstance(exc, LinkRefusedError):  # 看板的資料夾被換成連結（ADR-0293）
        return build_tool_error(PERMISSION_DENIED, f"Mission board: {LINK_REFUSED_MESSAGE}")
    if isinstance(exc, ZoneSegmentError):
        return build_tool_error(VALIDATION_ERROR, f"Mission board: {ZoneSegmentError.MESSAGE}")
    if isinstance(exc, TaskListRuleError):  # 規則擋下（模型可修正），不是程式錯誤（禁令 59）
        logger.info("mission_tools refused by a task list rule")
        return build_tool_error(VALIDATION_ERROR, str(exc), suggestion=RULE_REFUSED_SUGGESTION)
    if isinstance(exc, PermissionError) and exc.errno is None:  # 我們自己擋的；系統的有 errno
        logger.warning("mission_tools refused: %s", exc)
        return build_tool_error(
            PERMISSION_DENIED, str(exc),
            suggestion="Do not retry. Go on without it, or tell the user what is not allowed.",
        )
    logger.exception("🔥 Error in mission_tools logic execution")
    return f"Error: executing mission operation: {exc!s}"


def _with_note(text: str, note: str) -> str:
    """結果後面加一句；結構化的結果（JSON 物件）加成 ``note`` 欄位，照樣解析得了."""
    try:
        payload = json.loads(text)
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        return f"{text}\n{note}"
    payload["note"] = note
    return json.dumps(payload, ensure_ascii=False)


def _shows_on_screen(call: MissionCall) -> bool:
    """這次的清單推不推到畫面.

    串流請求（``resumable_stream``：網頁、IDE、直接打聊天端點）而且有人在場（子代理、外部派工、
    排程叫醒都不算）、核對過的這段對話、清單擁有者不是外部派工（不然最新訊息下面會出現
    DispatchAgent 那張）。
    """
    owner = call.target_agent_id or call.identity.agent_id
    return (
        call.ctx is not None
        and is_human_present(call.ctx)
        and bool(call.conversation)
        and owner != DISPATCH_AGENT_ID
    )


async def _push_task_list(call: MissionCall, board: MissionState | None) -> None:
    """寫好的清單推到這段對話的畫面（ADR-0343 PR 3）；送失敗只記 log，不影響工具結果.

    只讀的動作、沒有真的寫入的動作（再標同一個狀態、互審）沒有 ``board``，不送；精簡版沒有審查
    狀態，畫面打開完整版時要重讀讀取入口。
    """
    emit, conversation = call.emit, call.conversation
    if board is None or emit is None or conversation is None or not _shows_on_screen(call):
        return
    try:
        await emit(task_list_event(conversation, board))
    except Exception:
        logger.warning("Task list event was not sent", exc_info=True)


async def _finish_action(call: MissionCall, outcome: ActionOutcome) -> Any:
    """每個動作結束後無條件呼叫：寫好的清單推到畫面（判斷都在 ``_push_task_list``）；回給模型的文字.

    這次的寫入清掉了其他對話很久沒動、沒做完的清單時，寫明張數、請靈魂告訴使用者。
    """
    await _push_task_list(call, outcome.board)
    cleared = call.manager.idle_lists_cleared
    if not cleared:
        return outcome.text
    return _with_note(outcome.text, IDLE_LISTS_CLEARED_NOTE.format(count=cleared))


async def mission_tools(action: str, **kwargs: Any) -> Any:
    """任務看板分發器：管理任務生命週期與狀態追蹤.

    SSOT: 任務資料實體儲存於 ToukaMemory (memory_server).

    Args:
        action (str): 執行的動作類型（initialize、update_status、get_board、add_tasks、
            edit_task、remove_task、finalize、request_review、await_dispatch_result）.
        **kwargs (Any): 包含身份實體 (identity) 與具體動作參數（公開合約見
            ``src.tools.contracts.MISSION_ACTION_CONTRACTS``）.

    Returns:
        str: 執行結果訊息或格式化後的 Markdown 看板.
    """
    # --- 身分錨定 (Security Identity Anchoring) ---
    identity = kwargs.get("identity")
    if not isinstance(identity, AgentIdentity):
        return "Error: Missing or invalid authentication identity."

    # --- 字面比對分派（守衛 #45 看這裡）；錯誤包裝一處 ---
    try:
        call = await _prepare_call(action, identity, kwargs)
        if action == "initialize":
            outcome = await _initialize(call, kwargs)
        elif action == "update_status":
            outcome = await _update_status(call, kwargs)
        elif action == "get_board":
            outcome = await _get_board(call, kwargs)
        elif action == "add_tasks":
            outcome = await _add_tasks(call, kwargs)
        elif action == "edit_task":
            outcome = await _edit_task(call, kwargs)
        elif action == "remove_task":
            outcome = await _remove_task(call, kwargs)
        elif action == "finalize":
            outcome = await _finalize(call, kwargs)
        elif action == "request_review":
            outcome = await _request_review(call, kwargs)
        elif action == "await_dispatch_result":
            outcome = await _await_dispatch_result(call, kwargs)
        else:
            outcome = ActionOutcome(f"Error: Unknown action '{action}' for mission_tools.")
    except Exception as exc:
        return _error_result(exc)
    return await _finish_action(call, outcome)


# --- [Schema Definition] ---

MISSION_TOOLS_SCHEMA = {
    "type": "function",
    "function": {
        "name": "mission_tools",
        "description": (
            "任務清單：把多步驟目標拆解為子任務並追蹤進度（你的外部執行記憶）。每段對話一張。"
            "何時使用：使用者給出需要多個步驟完成的目標時，直接以 initialize 建立"
            "清單（可依合理假設拆解，毋須先追問細節）；執行中以 update_status 回報、"
            "get_board 查看。計畫要調整時用 add_tasks 加步驟、edit_task 改寫或 remove_task "
            "拿掉還沒開始的步驟，不要為了改一步重建整張：做到一半的清單不能整張換新。"
            f"{PLAIN_PROGRESS_WORDS}。身分由系統自動注入。"
        ),
        "parameters": native_parameters("mission_tools"),
    },
}
