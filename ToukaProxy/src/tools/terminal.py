"""終端機指令執行閘道 (Terminal Command Gateway).

負責在 Agent 的私有沙盒 (personal_drive) 中執行物理系統指令。
支援 Windows (PowerShell) 與 Linux (WSL Bash) 環境切換，具備路徑自動轉譯與
人機協商 (Human-In-The-Loop) 安全審核機制。

ADR-0119 遞延項落地：``bash`` → ``execute_command`` **非同步審批**——CONFIRM 不再
阻塞 ReAct 迴圈（原同步等待最多 180 秒），改為立即回傳 ``approval_pending``（含
execution_id），審批等待與核准後執行移入背景任務；``get_command_result`` 取回結果
（依 agent 隔離）。``bash`` 保留為 shim（可執行、不再廣告、同享非同步語義）。
審批端點／SSE／前端（/terminal/approve、bash_approval_request 事件）完全不變。

ADR-0293：個人空間是 ``ZonePath``；cwd 經 ``zone_handoff`` 交出到 spawn 回來，路上有連結就不執行。
行程帶 ``agent_id`` 登記，背景與待審批工作登記在 ``running_commands``，重置與刪除時由
``stop_agent_commands`` 全部停掉；代理人正在重置或刪除時不開新指令（R11）。

ADR-0363：前景最長 10 分鐘、背景最長 8 小時。每條指令登記它屬於誰（``running_commands``），刪專案、
換資料夾、刪對話、停權、登出所有地方、改密碼、靈魂換主人、系統還原時會被停掉；開行程之前與登記之後
各看一次。輸出只留頭尾（``CommandOutput``），即時輸出照時間合併送（``LiveOutput``）。
"""

import asyncio
import codecs
import contextlib
import json
import logging
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from pathlib import Path
from typing import Any

from memory_server.utils.no_follow import LINK_REFUSED_MESSAGE, LinkRefusedError
from memory_server.utils.zone_paths import HandoffKind, ZonePath, ZoneSegmentError
from src.models.identity import AgentIdentity  # noqa: TC001, TC002
from src.services import destructive_ops, tool_errors, waiting_list
from src.services.approval_flow import (
    human_only_unavailable_error,
    presence_lapsed_error,
    window_unshowable,
)
from src.services.approval_stats import approval_stats, skip_for
from src.services.autonomy import autonomy_service
from src.services.command_notices import (
    LISTED_OUTCOMES,
    CommandNotice,
    NoticeOutcome,
    command_notices,
    notice_key,
    outcome_of,
)
from src.services.command_output_store import (
    SAVE_OUTPUT_NOT_BOOL,
    OutputTarget,
    resolve_target,
    save_command_output,
    wait_for_saves,
)
from src.services.command_ownership import call_owner, shown_in
from src.services.evolution_security import EvolutionPathGuard
from src.services.execution_broker import spawn_exec
from src.services.hooks.stopping import request_stopped, stop_marks
from src.services.hooks.tool_hooks import STOPPED_REASON
from src.services.interjection_queue import interjection_queue
from src.services.isolation.agent_command import (
    CommandScope,
    command_scope,
    prepare_command,
    take_grant,
)
from src.services.isolation.policy import (
    away_rules,
    project_error,
    session_project_id,
    session_project_root,
)
from src.services.isolation.runners import (
    ISOLATION_UNAVAILABLE,
    IsolationUnavailableError,
    executor_max_seconds,
)
from src.services.parent_turn import (
    ParentTurnEndedError,
    on_web_stream,
    own_turn_over,
    subagent_turn_over,
)
from src.services.permission_service import permission_service
from src.services.process_registry import (
    process_registry,
    reap_cancelled_process,
    reap_process_tree,
    terminate_process_tree,
)
from src.services.prompt_blocks import YOLO_CHAIN_RULE
from src.services.resource_manager import resource_manager
from src.services.running_commands import (
    CalledOffError,
    CommandOwner,
    RunningCommand,
    running_commands,
)
from src.services.skill_files import open_skill_folders
from src.services.turn_spend import follow_permit, turn_spend
from src.tools.execution_context import APPROVED_BY_AUTO_REVIEWER
from src.utils import approval_window
from src.utils import command_output_file as cof
from src.utils.command_limits import (
    BACKGROUND_DEFAULT_SECONDS,
    FOREGROUND_DEFAULT_SECONDS,
    MAX_RUNNING_IN_BACKGROUND,
    time_limit,
)
from src.utils.command_output_buffer import CommandOutput, LiveOutput
from src.utils.command_preview import READ_CHARS, last_line
from src.utils.command_safety import (
    RUNNABLE_STRATEGIES,
    effective_shell,
    has_chaining_metacharacters,
    shell_note,
)
from src.utils.dynamic_shell import DYNAMIC_SHELL_REVIEW, YOLO_CHAINS
from src.utils.isolation_policy import IsolationLevel
from src.utils.presence import (
    AWAY_PERMIT_COMMAND,
    PARENT_IDENTITY,
    PARENT_PRESENCE_LAPSED,
    PARENT_TURN_ENDED,
    PRESENCE_LAPSED,
    RELAXABLE_TURN,
    TURN_STREAM_ID,
    blocked_call_suggestion,
    commands_attended,
    commands_lapsed,
    effective_auth_level,
    is_subagent_run,
    no_human_followup,
    relaxable_turn,
    turn_lapsed,
)
from src.utils.readonly_command import READONLY_COMMANDS, SKILL_FOLDERS
from src.utils.time_utils import get_current_epoch
from src.utils.tool_events import tool_stream_event

logger = logging.getLogger(__name__)


def _has_chaining_metacharacters(command: str) -> bool:
    """C5 串接字元偵測（SSOT：``src.utils.command_safety``）。"""
    return has_chaining_metacharacters(command)


def _classify_command_strategy(
    command: str,
    identity: AgentIdentity,
    auth_level: str = "Manual",
    isolation: IsolationLevel | None = None,
    relaxation: Mapping[str, object] | None = None,
) -> str:
    """終端指令政策（SSOT：``permission_service.classify_command``，含 C5 升級）。

    ``isolation`` 是這次執行取回的 grant 層級；沒給才退回代理人層級（全域預設）。
    ``relaxation`` 是這裡當下算的放寬值（ADR-0371）：這一輪、照不照離開許可（ADR-0374）、
    各自的開關（ADR-0375、0379）與開著的技能的資料夾（ADR-0388）。
    """
    return permission_service.classify_command(
        command, identity, auth_level, isolation=isolation, relaxation=relaxation
    )


class AgentBusyError(Exception):
    """這個代理人正在重置或刪除：不開新指令（ADR-0293 R11）."""


class CommandStoppedError(Exception):
    """使用者按了停止：指令不啟動，或剛啟動就收掉（ADR-0318 2026-12-16 修訂）."""


def _get_agent_drive_path(identity: AgentIdentity) -> ZonePath:
    """代理人的個人空間（指令的 cwd；ADR-0293）；ID 不能當成一段時丟 ``ZoneSegmentError``."""
    drive = resource_manager.agent_drive(identity)
    if drive is None:
        raise ZoneSegmentError
    return drive


def win_to_wsl_path(win_path: str) -> str:
    r"""將 Windows 絕對路徑轉譯為 WSL 格式的 Linux 路徑.

    例如: 'C:\\Workspace' -> '/mnt/c/Workspace'

    Args:
        win_path (str): 原始 Windows 路徑字串.

    Returns:
        str: 轉譯後的 WSL 相容路徑.
    """
    path = win_path.replace("\\", "/")
    if len(path) > 1 and path[1] == ":":
        drive = path[0].lower()
        rest = path[2:]
        return f"/mnt/{drive}{rest}"
    return path


def _is_touka_ui_available() -> bool:
    """診斷 ToukaUI 是否有活躍的 SSE 訂閱者.

    Returns:
        bool: 若有至少一個訂閱者則為 True.
    """
    try:
        from src.routers.terminal import sse_subscribers
        return len(sse_subscribers) > 0
    except (ImportError, AttributeError):
        return False


# ── 非同步審批狀態（行程內；重啟即清） ────────────────────────────────────────
# 以 execution_id 為鍵；每筆記下 status、agent_id、command、result 與 _task
# status: approval_pending → running → done | rejected | error | stopped
# 結束時（_on_finished）再記 outcome、exit_code、finished_at、last_line（ADR-0365）
_ASYNC_RESULTS: dict[str, dict[str, Any]] = {}
_MAX_ASYNC_RESULTS = 100  # 每個靈魂已經結束的最多留幾筆（子代理算派它的；ADR-0365）
_MAX_ASYNC_RESULTS_TOTAL = 1000  # 全系統的安全上限；同樣只淘汰已經結束的
# 全系統留著的結果合計最多幾個字：一筆最多約 5 MB，1000 筆全滿會吃掉幾 GB 記憶體（ADR-0365）
_MAX_ASYNC_RESULT_CHARS_TOTAL = 64 * 1024 * 1024
_MAX_EVICTED_IDS = 1000  # 記得幾個被淘汰的編號（查的時候分得出「被淘汰」和「找不到」）
_EVICTED: OrderedDict[str, str] = OrderedDict()  # 執行編號 → 開它的 agent_id
_UNFINISHED = ("approval_pending", "running")
_RESULT_POLL_INTERVAL = 0.05
_MAX_WAIT_SECONDS = 600
# 子代理整段最多 SUBAGENT_TIMEOUT_SECONDS（600），等待中通常也沒有提早回的理由：一次最多等這麼久，
# 總時限到之前一定交回控制權，報告才寫得出來（ADR-0365 決定 7）
_SUBAGENT_MAX_WAIT_SECONDS = 60
_FINISHED_LISTED_SECONDS = 600  # 結束的在畫面清單上多留多久

# P2b 長指令 during 監控：
_FOREGROUND_TIMEOUT = FOREGROUND_DEFAULT_SECONDS  # 沒給 timeout_seconds 時（ADR-0363）
_BACKGROUND_TIMEOUT = BACKGROUND_DEFAULT_SECONDS
_READ_BYTES = 64 * 1024       # 一次讀多少輸出（不靠換行切段，一行再長也不會出錯）
_STALL_THRESHOLD_S = 20       # 閒置（無新輸出）達此秒數 → 諮詢訊號 "stalled"
_RUNAWAY_BYTES = 256 * 1024   # 累積輸出達此位元組 → 諮詢訊號 "runaway_output"
_PARTIAL_TAIL_CHARS = 2000    # get_command_result 回傳的部分輸出尾段長度
_LISTED_COMMAND_CHARS = 200   # 背景指令到上限時，列出正在跑的指令各多長
_SAVE_WAIT_SECONDS = 10       # stop_command 等背景工作存好已收到的輸出（第 22 項 E2）


def _output_so_far(record: Mapping[str, Any]) -> CommandOutput:
    """這筆紀錄到目前為止的輸出；還沒開始跑的是空的."""
    output = record.get("output")
    return output if isinstance(output, CommandOutput) else CommandOutput()


def listed_commands() -> dict[str, dict[str, Any]]:
    """畫面上可以列的（``shown_in``）：還沒結束的，與 10 分鐘內結束、成功或失敗的（ADR-0365）.

    使用者停的、叫停的不列。是紀錄本身，只給 ``background_commands`` 用。
    """
    now = get_current_epoch()
    return {
        exec_id: record
        for exec_id, record in _ASYNC_RESULTS.items()
        if record.get("_shown_in") and _still_listed(record, now)
    }


def _still_listed(record: Mapping[str, Any], now: float) -> bool:
    if record["status"] in _UNFINISHED or _finishing(record):
        return True
    finished_at = record.get("finished_at")
    return (
        record.get("outcome") in LISTED_OUTCOMES
        and finished_at is not None
        and now - finished_at <= _FINISHED_LISTED_SECONDS
    )


def _finishing(record: Mapping[str, Any]) -> bool:
    """跑完了、還在存檔（``_on_finished`` 還沒記下結果）：照舊列著，清單才不會消失又出現."""
    return record.get("_task") is not None and "finished_at" not in record


def reset_async_state_for_test() -> None:
    """測試隔離：取消未完成的背景任務並清空結果存放區與通知。"""
    for record in _ASYNC_RESULTS.values():
        task = record.get("_task")
        if task is not None and not task.done():
            task.cancel()
    _ASYNC_RESULTS.clear()
    _EVICTED.clear()
    command_notices.reset_for_test()
    running_commands.reload_all()


def _soul_key(identity: AgentIdentity, ctx: Mapping[str, Any]) -> str:
    """結果存放區算在哪個靈魂頭上：子代理的身分每次都是新的，算派它的（同 ``shown_in``）."""
    dispatcher = ctx.get(PARENT_IDENTITY)
    soul = dispatcher if isinstance(dispatcher, AgentIdentity) else identity
    return soul.agent_id.casefold()


def _record_base(
    identity: AgentIdentity, ctx: Mapping[str, Any], session_id: str | None, command: str
) -> dict[str, Any]:
    """背景與等核准的紀錄共用的欄位：誰開的、畫面列在哪、算誰的上限、通知給誰."""
    return {
        "agent_id": identity.agent_id,
        "command": command,
        "result": None,
        "_shown_in": shown_in(identity, ctx, session_id),
        "_soul": _soul_key(identity, ctx),
        "_notify": notice_key(identity, ctx, session_id),
    }


def _in_background(
    exec_id: str,
    record: dict[str, Any],
    running: RunningCommand,
    work: Coroutine[Any, Any, None],
) -> None:
    """登記結果紀錄並開始背景工作；被停掉時紀錄先改成「已停止」，工作結束才取消登記."""

    def _stopped(reason: Exception) -> None:
        if record["status"] in _UNFINISHED:
            record["status"] = "stopped"
            record["result"] = _not_run(record["command"], reason)

    def _done(_task: asyncio.Task[None]) -> None:
        running_commands.forget(running)
        _on_finished(exec_id, record, running)

    record["_turn"] = running.owner.turn
    _remember_result(exec_id, record)
    running.on_stop = _stopped
    running.task = record["_task"] = asyncio.create_task(work)
    running.task.add_done_callback(_done)


def _on_finished(exec_id: str, record: dict[str, Any], running: RunningCommand) -> None:
    """背景工作收掉時（存檔已結束）：記下結束時間、結果、最後一行；該讓靈魂知道的記成通知.

    之後一定放掉輸出緩衝（最多約 5 MB）：結果已經定案，還沒結束的才要看輸出（ADR-0365）。
    """
    record["finished_at"] = get_current_epoch()
    record["last_line"] = last_line(_output_so_far(record).tail(READ_CHARS))
    record["outcome"] = _outcome(record, running)
    record["output"] = None
    _evict_over_budget()  # 結果定案了才知道多大；先淘汰，被淘汰的就不說「讀得到全文」
    if (
        record["outcome"] is not None
        and _ASYNC_RESULTS.get(exec_id) is record  # 沒被淘汰、沒被重置清掉
        and not record.get("_seen")  # 靈魂已經在同一段對話讀過結果
    ):
        command_notices.record(
            record.get("_notify"),
            CommandNotice(
                execution_id=exec_id,
                outcome=record["outcome"],
                exit_code=record.get("exit_code"),
                last_line=record["last_line"],
                finished_at=record["finished_at"],
            ),
        )


def _outcome(record: Mapping[str, Any], running: RunningCommand) -> NoticeOutcome | None:
    """結束結果的唯一來源（通知、清單、畫面都看它）；叫停的一律 None.

    人停的只算真的停到它的：從清單按停止，或整段對話的停止殺掉了它的行程。只是對話的停止次數變多
    （例如刪靈魂被心跳擋下、行程已經自己結束才按停止）不算，自己失敗的照樣是失敗（ADR-0365）。
    """
    if running_commands.called_off(running.owner) is not None:
        return None
    reason = tool_errors.extract_field(str(record.get("result") or ""), "reason")
    by_person = record.get("_notify_stop") is True or process_registry.stopped_by_session(
        record.get("_proc")
    )
    return outcome_of(record["status"], record.get("exit_code"), reason, by_person=by_person)


async def stop_agent_commands(identity: AgentIdentity, *, error: Exception | None = None) -> int:
    """停掉這個代理人的全部指令（ADR-0293 R11；重置、刪除靈魂與自訂模型在動手前呼叫）.

    還沒結束的背景與待審批工作：紀錄改成 ``stopped``、取消並等它們收掉自己的行程；再殺掉其他登記的
    行程（前景指令、互審驗證指令）。之後到操作結束之間，新指令由 ``destructive_ops.is_held`` 擋下。
    回傳送出終止訊號的行程數。
    子代理結束時也呼叫（ADR-0318、ADR-0333）：那時沒有 hold，子代理身分之後也不再用。
    ``error`` 是寫進紀錄的原因，預設是「正在重置或刪除」；派子代理的那一輪結束時用
    ``ParentTurnEndedError``（ADR-0333）。
    """
    await running_commands.stop_agent(identity, error if error is not None else AgentBusyError())
    terminated = await asyncio.to_thread(process_registry.terminate_agent, identity)
    # 已經在寫這個個人空間的存檔（前景指令、它派的子代理）先寫完，
    # 清除之後才不會被寫回去（第 22 項 E2）
    try:
        await asyncio.wait_for(wait_for_saves(identity), timeout=_SAVE_WAIT_SECONDS)
    except TimeoutError:
        logger.warning("Saved command output still writing for %s", identity.agent_id)
    command_notices.forget_agent(identity)  # 還沒看的結束通知也不再說（ADR-0365）
    return terminated


def _remember_result(exec_id: str, record: dict[str, Any]) -> None:
    """寫入結果存放區並維持上限：淘汰最舊的、已經結束的.

    上限算每個靈魂各自的（子代理算派它的），另有全系統安全上限與字數預算（ADR-0365）。
    還在跑的不淘汰（ADR-0363）：跑 8 小時的指令被擠掉的話，靈魂就再也查不到、也停不了它。數量由
    ``MAX_RUNNING_IN_BACKGROUND`` 與等核准的時限管著。
    """
    _ASYNC_RESULTS[exec_id] = record
    soul = record.get("_soul")
    mine = [key for key, kept in _ASYNC_RESULTS.items() if kept.get("_soul") == soul]
    _evict_finished(mine, len(mine) - _MAX_ASYNC_RESULTS)
    _evict_finished(list(_ASYNC_RESULTS), len(_ASYNC_RESULTS) - _MAX_ASYNC_RESULTS_TOTAL)
    _evict_over_budget()


def _evict_over_budget() -> None:
    """全系統留著的結果合計超過字數預算時，從最舊的、已經結束的開始淘汰（ADR-0365）.

    結果在結束時才定案，所以登記時與結束時（``_on_finished``）各看一次。
    """
    total = sum(len(str(kept.get("result") or "")) for kept in _ASYNC_RESULTS.values())
    for key in [k for k, kept in _ASYNC_RESULTS.items() if kept["status"] not in _UNFINISHED]:
        if total <= _MAX_ASYNC_RESULT_CHARS_TOTAL:
            return
        total -= len(str(_ASYNC_RESULTS[key].get("result") or ""))
        _evict_finished([key], 1)


def _evict_finished(keys: list[str], count: int) -> None:
    """``keys`` 裡最舊的 ``count`` 筆已經結束的拿掉；編號留在墓碑裡（有上限）."""
    finished = [key for key in keys if _ASYNC_RESULTS[key]["status"] not in _UNFINISHED]
    for key in finished[: max(0, count)]:
        _EVICTED[key] = _ASYNC_RESULTS.pop(key)["agent_id"]
    while len(_EVICTED) > _MAX_EVICTED_IDS:
        _EVICTED.popitem(last=False)


def _too_many_running(owner: CommandOwner) -> str | None:
    """這個代理人的背景指令（含等核准的）已經到上限：列出正在跑的，讓它等或停掉一個.

    只列同一個人在同一段對話裡開的：別段對話（可能是無痕的，或別人的）只說有幾條。
    """
    mine = [
        (exec_id, record)
        for exec_id, record in _ASYNC_RESULTS.items()
        if record["agent_id"].casefold() == owner.agent and record["status"] in _UNFINISHED
    ]
    if len(mine) < MAX_RUNNING_IN_BACKGROUND:
        return None
    now = get_current_epoch()
    here = [(exec_id, record) for exec_id, record in mine if record["_turn"] == owner.turn]
    return tool_errors.build_tool_error(
        tool_errors.VALIDATION_ERROR,
        f"Command was not run: {len(mine)} background commands are already running or waiting "
        f"for approval, and {MAX_RUNNING_IN_BACKGROUND} is the most at one time.",
        suggestion=(
            "Wait for one to finish with get_command_result, or end one with stop_command. Ones "
            "from other conversations can only be ended there."
        ),
        reason="too_many_background_commands",
        in_other_conversations=len(mine) - len(here),
        running=[
            {
                "execution_id": exec_id,
                "command": record.get("command", "")[:_LISTED_COMMAND_CHARS],
                "elapsed_seconds": int(now - record.get("started_at", now)),
            }
            for exec_id, record in here
        ],
    )


def _pending_payload(exec_id: str, command: str, note: str) -> str:
    """approval_pending 的結構化回覆（非錯誤；executor 不注入時間尾綴）。"""
    return json.dumps(
        {
            "status": "approval_pending",
            "execution_id": exec_id,
            "command": command,
            "message": note,
            "next_step": (
                f"You may continue with other work; call "
                f"get_command_result(execution_id='{exec_id}') later to fetch the outcome."
            ),
        },
        ensure_ascii=False,
    )


def _running_handle_payload(exec_id: str, command: str, seconds: int) -> str:
    """背景執行的 running handle（P2b；非錯誤——executor 不注入時間尾綴）。"""
    return json.dumps(
        {
            "status": "running",
            "execution_id": exec_id,
            "command": command,
            "message": (
                "Started in the background; it is running now and did NOT block you. "
                f"It is stopped if it is still running after {seconds} seconds."
            ),
            "next_step": (
                f"Call get_command_result(execution_id='{exec_id}') to see progress and "
                f"partial output (with stall/runaway signals), or "
                f"stop_command(execution_id='{exec_id}') to terminate it."
            ),
        },
        ensure_ascii=False,
    )


def _legacy_channel_refusal(command: str, scope: Any, ctx: Any, auth_level: str) -> str | None:
    """舊終端通道不能問人時的拒絕；沒跳卡就被擋的都記進核准卡統計（ADR-0355 第二批 A3）。

    YOLO 的終端基礎決策只有 ALLOW、HUMAN_ONLY、DENY，所以會走到這裡（CONFIRM）的 YOLO 指令
    一定是串接字元升級（C5）。
    """
    if scope.grant.policy_level == "none":
        # 舊通道的卡片顯示不出「未隔離」、也記不了同意：none 時直接拒絕
        approval_stats.record_block("execute_command", "legacy_unisolated", skip=skip_for(ctx))
        return _isolation_unavailable(command, "legacy_approval_channel")
    # 子代理不走舊通道：派它的那一輪結束後才按的核准不會再檢查（ADR-0333）
    if ctx.get("subagent_run") is True or not _is_touka_ui_available():
        chained = auth_level == "YOLO" and _has_chaining_metacharacters(command)
        attended = relaxable_turn(ctx, get_current_epoch(), web_turn=on_web_stream(ctx))
        on = attended and autonomy_service.relaxations().yolo_chains
        rule = chained and on and scope.grant.policy_level == "executor"
        approval_stats.record_block(
            "execute_command",
            "yolo_chained" if chained else "no_approval_channel",
            skip=skip_for(ctx),
        )
        why = (
            "in YOLO mode a command that chains or substitutes commands needs a human approval"
            if chained
            else "it needs a human approval"
        )
        return tool_errors.build_tool_error(
            tool_errors.PERMISSION_DENIED,
            f"Command was not run: {why}, and this run has no approval card for it: {command}",
            suggestion=YOLO_CHAIN_RULE if rule else blocked_call_suggestion(ctx),
            reason="ui_unavailable",
        )
    # 外部程式看到的指令畫不出 shell 讀法就不送出（和聊天卡同一條規則，ADR-0347）
    return window_unshowable(
        "execute_command", approval_window.value_problems(command, executed=True)
    )


def _isolation_unavailable(command: str, reason: str) -> str:
    """拿不到可用的隔離 runner：指令沒有執行（upstream_error，原因 isolation_unavailable）。"""
    return tool_errors.build_tool_error(
        tool_errors.UPSTREAM_ERROR,
        f"Command was not run: no isolated execution environment is available: {command}",
        suggestion=(
            "Do not run it another way; tell the user isolation is unavailable "
            f"({reason}) and ask them to approve it in the chat or fix the deployment."
        ),
        reason=ISOLATION_UNAVAILABLE,
        isolation_reason=reason,
    )


# 指令沒有執行的原因（spawn 前拋出；由呼叫端轉成結構化回覆）
_NOT_RUN = (
    IsolationUnavailableError, LinkRefusedError, AgentBusyError, ZoneSegmentError,
    CommandStoppedError, CalledOffError,
)  # fmt: skip


def _not_run(command: str, exc: Exception) -> str:
    """指令沒有執行的結構化回覆：隔離不可用、路上有連結、代理人正在重置或刪除、被停止."""
    if isinstance(exc, IsolationUnavailableError):
        return _isolation_unavailable(command, exc.reason)
    if isinstance(exc, AgentBusyError):
        return tool_errors.build_tool_error(
            tool_errors.PERMISSION_DENIED,
            f"Command was stopped or not run: this agent is being reset or deleted: {command}",
            suggestion="Run it again after the reset or deletion ends.",
            reason="agent_busy",
        )
    if isinstance(exc, ParentTurnEndedError):
        return _turn_ended(command)
    if isinstance(exc, CalledOffError):
        return tool_errors.build_tool_error(
            tool_errors.PERMISSION_DENIED,
            f"Command was stopped or not run because {exc.why}: {command}",
            suggestion=(
                "Say that it was stopped and why. Run it again only if it still makes sense after "
                "that change."
            ),
            reason="command_called_off",
        )
    if isinstance(exc, CommandStoppedError):
        return tool_errors.build_tool_error(
            tool_errors.PERMISSION_DENIED,
            f"Command was stopped or not run: the user pressed stop: {command}",
            suggestion="Do not retry it; wait for the user's next message.",
            reason=STOPPED_REASON,
        )
    if isinstance(exc, ZoneSegmentError):
        return tool_errors.build_tool_error(
            tool_errors.VALIDATION_ERROR,
            f"Command was not run: this agent's ID cannot be used as a folder name: {command}",
            suggestion="Tell the user; the agent's personal drive cannot be located.",
        )
    return tool_errors.build_tool_error(
        tool_errors.PERMISSION_DENIED,
        f"Command was not run in the personal drive: {LINK_REFUSED_MESSAGE} Command: {command}",
        suggestion="Do not run it another way; tell the user the personal drive needs checking.",
        reason="drive_link_refused",
    )


def _turn_ended(command: str) -> str:
    """派子代理的那一輪已經結束：指令沒開，或開著的被收掉（ADR-0333）."""
    return tool_errors.build_tool_error(
        tool_errors.PERMISSION_DENIED,
        f"Command was stopped or not run: the turn that dispatched you has ended: {command}",
        suggestion=f"Do not retry it; {no_human_followup({'subagent_run': True})}.",
        reason=PARENT_TURN_ENDED,
    )


def _lapsed(command: str, ctx: Any) -> str:
    """這一輪（子代理看派它那一輪）降級（ADR-0366）：說降級，不說是危險指令."""
    if ctx.get("subagent_run") is not True:
        return presence_lapsed_error("execute_command", ctx)
    if subagent_turn_over(ctx):  # 同時結束了：結束優先，和政策的順序一樣
        return _turn_ended(command)
    return tool_errors.build_tool_error(
        tool_errors.PERMISSION_DENIED,
        "Command was not run: the user stepped away, or has not done anything in the "
        f"conversation that dispatched you for over an hour: {command}",
        suggestion=f"Do not retry it; {no_human_followup({'subagent_run': True})}.",
        reason=PARENT_PRESENCE_LAPSED,
    )


def _command_drive(identity: AgentIdentity, ctx: Any) -> ZonePath:
    """指令的個人空間；子代理不建（只在專用空間的專案裡跑，起點是專案根；ADR-0333）."""
    drive = _get_agent_drive_path(identity)
    if ctx.get("subagent_run") is not True:
        resource_manager.zone_make_dir(drive)  # 個人空間路上有連結就拒絕
    return drive


def _foreground_result(
    command: str,
    ctx: Any,
    exit_code: int,
    output: str,
    duration_ms: int,
    dangerous: bool,
    owner: CommandOwner,
) -> str:
    """前景指令跑完的回覆；被停掉的改說原因（那一輪結束 ADR-0333、叫停 ADR-0363）."""
    if exit_code < 0:
        if subagent_turn_over(ctx):
            return _turn_ended(command)
        called_off = running_commands.called_off(owner)
        if called_off is not None:
            return _not_run(command, called_off)
    return _wrap_output(
        command,
        f"[EXIT_CODE: {exit_code}]\n" + output,
        exit_code=exit_code,
        duration_ms=duration_ms,
        dangerous=dangerous,
        _approved=True,
    )


def _running_signals(record: dict[str, Any]) -> list[str]:
    """由 record 計算諮詢訊號（P2b）——**僅供模型判斷、絕不自動 kill**。

    - ``stalled``：閒置（無新輸出）≥ 門檻 → 疑似掛住／等輸入。
    - ``runaway_output``：累積輸出 ≥ 門檻 → 疑似無窮迴圈狂噴。
    """
    now = get_current_epoch()
    signals: list[str] = []
    last_out = record.get("last_output_at", record.get("started_at", now))
    if now - last_out >= _STALL_THRESHOLD_S:
        signals.append("stalled")
    if _output_so_far(record).total_bytes >= _RUNAWAY_BYTES:
        signals.append("runaway_output")
    return signals


def _running_status_payload(execution_id: str, record: dict[str, Any]) -> str:
    """Running 狀態的結構化回覆：部分輸出＋諮詢訊號＋耗時／閒置秒數（P2b）。"""
    now = get_current_epoch()
    started = record.get("started_at", now)
    last_out = record.get("last_output_at", started)
    return json.dumps(
        {
            "status": "running",
            "execution_id": execution_id,
            "command": record.get("command", ""),
            "partial_output": _output_so_far(record).tail(_PARTIAL_TAIL_CHARS),
            "signals": _running_signals(record),
            "elapsed_seconds": int(now - started),
            "idle_seconds": int(now - last_out),
            "time_limit_seconds": record.get("time_limit"),
            "message": (
                "Still running; the signals never stop it, only the time limit does. You may keep "
                "waiting, poll again later, or call "
                f"stop_command(execution_id='{execution_id}') if the signals suggest it is stuck "
                "(stalled) or looping (runaway_output)."
            ),
        },
        ensure_ascii=False,
    )


# ── 存下指令輸出（第 22 項 E2）────────────────────────────────────────────────
# 開始執行時在紀錄放 ``_save``（存到哪、執行編號、指令、開始時間）；``_saving`` 是唯一一次寫檔的
# future：正常結束、被取消時都等同一個，不會存兩份；寫檔用 shield 包住，取消打斷不了。


def _requested_save_target(
    save_output: object, identity: AgentIdentity, ctx: dict[str, Any]
) -> OutputTarget | cof.NotSaved | None:
    """沒要求存回 None；只認布林 true，其他值（例如字串 "true"）回原因，模型看得到沒存."""
    if save_output is True:
        return resolve_target(identity, ctx)
    if save_output is False or save_output is None:
        return None
    return cof.NotSaved(SAVE_OUTPUT_NOT_BOOL)


def _save_plan(target: Any, exec_id: str, command: str) -> dict[str, Any]:
    """開始執行時放進紀錄的 ``_save``；沒要求存（None）就什麼都不放."""
    if target is None:
        return {}
    started_at = get_current_epoch()
    plan = {"target": target, "exec_id": exec_id, "command": command, "started_at": started_at}
    return {"_save": plan}


def _settled(note: cof.SaveNote) -> asyncio.Future[cof.SaveNote]:
    future: asyncio.Future[cof.SaveNote] = asyncio.get_running_loop().create_future()
    future.set_result(note)
    return future


def _kept(output: CommandOutput, text: str) -> CommandOutput:
    """要存的輸出：收到的那一份；什麼都沒收到時用回覆的文字（例如沒開成的說明）."""
    return output if output.total_bytes else CommandOutput(text)


async def _save_once(
    holder: dict[str, Any],
    *,
    output: CommandOutput,
    exit_code: int | None,
    stopped: bool,
    attach: bool = False,
) -> cof.SaveNote | None:
    """這次指令要存就存一次；沒要求存回 None.

    ``attach`` 時由存檔本身在寫完時把位置附到紀錄的結果上：等它的工作被第二次取消（例如停止之後
    又碰上重置）也照樣附上。
    """
    plan = holder.get("_save")
    if plan is None:
        return None
    pending = holder.get("_saving")
    if pending is None:
        target = plan["target"]
        if isinstance(target, cof.NotSaved):
            pending = _settled(target)
        else:
            pending = asyncio.ensure_future(
                save_command_output(
                    target,
                    exec_id=plan["exec_id"],
                    command=plan["command"],
                    exit_code=exit_code,
                    stopped=stopped,
                    started_at=plan["started_at"],
                    finished_at=get_current_epoch(),
                    output=output,
                )
            )
        if attach:
            pending.add_done_callback(
                lambda done: None if done.cancelled() else _attach_note(holder, done.result())
            )
        holder["_saving"] = pending
    note = await asyncio.shield(pending)
    if attach:
        _attach_note(holder, note)
    return note


async def _wait_for_save(record: dict[str, Any]) -> None:
    """結果已經定案、存檔還在寫：最多等 ``_SAVE_WAIT_SECONDS`` 讓位置附上."""
    pending = record.get("_saving")
    if pending is not None and not pending.done():
        await asyncio.wait({pending}, timeout=_SAVE_WAIT_SECONDS)


def _with_note(result: str, note: cof.SaveNote | None) -> str:
    return result if note is None else cof.attach_save_note(result, note)


def _attach_note(record: dict[str, Any], note: cof.SaveNote | None) -> None:
    """把存檔位置附到紀錄已定案的結果上（只附一次；結果還沒定案時不附）."""
    if note is None or record.get("_note_attached") or record.get("result") is None:
        return
    record["_note_attached"] = True
    record["result"] = cof.attach_save_note(str(record.get("result") or ""), note)


def _called_off(
    identity: AgentIdentity | None, marks: Mapping[str, Any], running: RunningCommand | None
) -> Exception | None:
    """該不該停：代理人正在重置、按了停止，或它屬於的人、對話、專案變了（ADR-0363）."""
    if identity is not None and destructive_ops.is_held(identity):
        return AgentBusyError()
    if request_stopped(marks):
        return CommandStoppedError()
    return running_commands.called_off(running.owner) if running is not None else None


async def _end_if_called_off(
    proc: Any,
    identity: AgentIdentity | None,
    marks: Mapping[str, Any],
    running: RunningCommand | None,
) -> None:
    """登記之後再看一次：檢查之後、登記之前開始的重置、停止或叫停沒看到這個行程，自己收掉."""
    error = _called_off(identity, marks, running)
    if error is None:
        return
    await reap_process_tree(proc, terminate_process_tree)
    raise error


async def _collect(
    proc: Any,
    output: CommandOutput,
    record: dict[str, Any] | None,
    send: Callable[[str], Awaitable[Any]] | None,
) -> None:
    """讀 stdout（含合併的 stderr）到結束：收進 ``output``，有 ``send`` 時照時間合併送到畫面."""
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    live, clock, more = LiveOutput(), asyncio.get_running_loop().time, True
    while more:
        data = None
        try:
            async with asyncio.timeout(live.due_in(clock())):
                data = await proc.stdout.read(_READ_BYTES)
        except TimeoutError:  # 一陣子沒有新的輸出，先送累積的
            pass
        if data is not None:
            more = bool(data)
            text = decoder.decode(data, final=not more)
            output.append(text)
            if send is not None:
                live.add(text)
            if record is not None and more:  # get_command_result 的停滯偵測
                record["last_output_at"] = get_current_epoch()
        wait = live.due_in(clock())
        if send is not None and wait is not None and (wait == 0 or not more):
            await send(live.take(clock()))
    await proc.wait()


def _shell_argv(shell: str, command: str, cwd: str) -> list[str]:
    """依平台／環境決定實際命令（三分支收斂為單一 async exec 呼叫）."""
    if shell == "bash":
        return ["/bin/bash", "-c", command]
    if shell == "powershell":
        return ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command]
    # --exec：不經發行版的預設 shell，指令只被 bash 讀一次（和審批卡的讀法相同）；
    # --cd 要在它前面（--exec 之後 wsl.exe 不再解析選項）。ADR-0346 修訂。
    return ["wsl", "--cd", win_to_wsl_path(cwd), "--exec", "bash", "-c", command]


async def _execute_core(
    command: str,
    env: str,
    drive: ZonePath,
    session_id: str | None,
    emit: Any = None,
    call_id: str | None = None,
    timeout: int = _FOREGROUND_TIMEOUT,
    record: dict[str, Any] | None = None,
    *,
    scope: CommandScope | None = None,
    output: CommandOutput | None = None,
    marks: Mapping[str, Any] | None = None,
    running: RunningCommand | None = None,
) -> tuple[int, str, int]:
    """實體指令執行核心（非阻塞 async 子進程：可被 /stop 硬終止）。

    ``timeout`` 為硬逾時秒數（``command_limits``）。``record`` 非 None（背景模式）時放進
    ``output``、更新 ``last_output_at`` 並存 ``_proc``，供 get_command_result 回部分輸出＋
    停滯偵測、stop_command 硬終止。
    spawn 前才依 ``scope`` 選隔離 runner（沒有 scope＝層級 none、沒有同意）；拿不到就拋
    ``IsolationUnavailableError``，不執行。回傳 ``(exit_code, output, duration_ms)``。

    ``drive`` 是個人空間（ADR-0293）：cwd 經 ``zone_handoff`` 交出到 spawn 回來，路上有連結就拋
    ``LinkRefusedError``、不執行。行程帶 scope 的代理人登記；代理人正在重置或刪除時拋
    ``AgentBusyError``（spawn 前查一次；登記後再查一次，被持有就停掉這個行程）。

    ``output`` 給了就把輸出收進它：被取消時呼叫端還拿得到已收到的（第 22 項 E2）。它只留頭尾，
    回傳的文字是它組出來的（ADR-0363）。

    ``marks``（``stopping.stop_marks``）是這次執行的停止起點：準備期間按了停止就拋
    ``CommandStoppedError``（spawn 前看一次；登記後再看一次）。登記之後按的停止由停止端點殺。
    ``running`` 是這條指令的登記：它屬於的人、對話、專案變了就拋 ``CalledOffError``（同樣看兩次）。
    """
    t_start = get_current_epoch()
    # Secret-leakage fix: child shells must NOT inherit Touka credentials
    # (TOUKA_AUTH_SECRET / DISPATCH_TOKEN / HEARTBEAT_TOKEN / provider API keys).
    # Reuse the sandbox SSOT clean-env (strips secret-named + runtime-control vars).
    clean_env = EvolutionPathGuard.get_clean_env()

    shell = effective_shell(env)
    if shell not in ("bash", "powershell", "wsl"):
        return (-1, f"Error: Unknown environment '{env}'. Supported: 'powershell', 'wsl'.", 0)
    identity = scope.identity if scope is not None else None
    agent_id = identity.agent_id if identity is not None else None
    if identity is not None and destructive_ops.is_held(identity):
        raise AgentBusyError

    collected = output if output is not None else CommandOutput()
    if record is not None:
        record["output"] = collected
    exit_code = 0
    proc = None

    async def _send(chunk: str) -> None:  # P2b：前端 ToolStepTracker 即時 append
        await emit(tool_stream_event(call_id=call_id, chunk=chunk))

    with contextlib.ExitStack() as handoff:
        cwd = handoff.enter_context(
            resource_manager.zone_handoff(drive, HandoffKind.SUBPROCESS_CWD)
        )
        prepared = await prepare_command(
            scope, _shell_argv(shell, command, cwd), clean_env, Path(cwd),
            max_seconds=executor_max_seconds(timeout),
        )
        plan = prepared.plan
        try:
            # P5d：以新行程群組啟動，讓逾時／`/stop` 能連坐殺掉衍生的孫進程（避免殘留孤兒）。
            # 群組 kwargs 由 ExecutionBroker 單一入口提供（ADR-0239）。
            try:
                called_off = _called_off(None, marks or {}, running)
                if called_off is not None:
                    raise called_off
                proc = await spawn_exec(
                    *plan.argv,
                    new_process_group=True,
                    cwd=None if shell == "wsl" else str(plan.cwd),  # wsl 以 --cd 指定工作目錄
                    env=plan.env,
                    pass_fds=plan.pass_fds,
                    stdin=asyncio.subprocess.DEVNULL,  # 不繼承 proxy 的 stdin（TTY 時可 TIOCSTI）
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                )
            finally:
                plan.release()  # spawn 成功或失敗都關掉 runner 為這次開的 fd
                handoff.close()  # 個人空間的 cwd 只交出到 spawn 回來（R7）
            # 登記到「執行中子進程登記表」：/stop 依 session、重置與刪除依代理人硬終止
            process_registry.register(session_id, proc, agent_id=agent_id)
            try:
                if running is not None:
                    running.proc = proc
                await _end_if_called_off(proc, identity, marks or {}, running)
                # P2b：背景模式把 proc 存進 record，讓 stop_command 能硬終止「這一筆」執行
                if record is not None:
                    record["_proc"] = proc
                send = _send if emit and call_id else None
                await asyncio.wait_for(_collect(proc, collected, record, send), timeout=timeout)
            finally:
                process_registry.unregister(session_id, proc, agent_id=agent_id)
            exit_code = proc.returncode if proc.returncode is not None else -1
        except (AgentBusyError, CommandStoppedError, CalledOffError):
            prepared.report()
            raise
        except asyncio.CancelledError:
            # 呼叫端取消（/stop、背景任務收束、重置）時子進程不能被遺棄：在執行緒裡連坐殺整個
            # 行程群組並有界等待回收（Windows taskkill 是同步的，不能卡事件迴圈）。
            if proc is not None and proc.returncode is None:
                await reap_cancelled_process(proc, terminate_process_tree)
            prepared.report()  # 狀態 fd 的讀端照樣讀完關掉
            raise
        except TimeoutError:
            if proc is not None:
                # P5d：連坐殺整個行程群組（含孫進程）；在執行緒裡殺、有界等待回收，被取消時照樣拋出
                await reap_process_tree(proc, terminate_process_tree)
            collected.append(f"\nError: Command timed out after {timeout} seconds.")
            exit_code = -1
        except Exception as e:
            logger.exception("🔥 Terminal execution exception")
            if proc is not None and proc.returncode is None:  # 讀到一半出錯，行程不能留著
                await reap_process_tree(proc, terminate_process_tree)
            collected.append(f"Unexpected Error: {str(e)}")
            exit_code = -1

    prepared.report()
    hint = prepared.port_hint(exit_code, f"{command}\n{collected.text()}")
    if hint:
        collected.append(f"\n{hint}\n")
    duration_ms = int((get_current_epoch() - t_start) * 1000)
    return (exit_code, collected.text(), duration_ms)


def _push_result_safely(
    exec_id: str,
    identity: AgentIdentity,
    command: str,
    exit_code: int,
    output: str,
    duration_ms: int,
) -> None:
    """廣播結果 SSE（Terminal 面板）；失敗僅記 debug。"""
    try:
        from src.routers.terminal import push_bash_result
        push_bash_result(exec_id, identity, command, exit_code, output, duration_ms)
    except (ImportError, Exception):
        logger.debug("Failed to push bash_result to SSE")


async def _approve_then_execute(
    exec_id: str,
    command: str,
    env: str,
    identity: AgentIdentity,
    drive: ZonePath,
    session_id: str | None,
    scope: CommandScope,
    marks: Mapping[str, Any],
    seconds: int,
    running: RunningCommand,
    lapsed: Callable[[], bool],
) -> None:
    """背景任務：等待審批（沿用既有 request_approval），核准才執行並存結果。

    ``marks`` 是派它的那次執行的停止起點：等待時按了停止，申請收掉、指令不跑。
    ``lapsed`` 說這一輪超過 1 小時沒操作（ADR-0366）：申請一樣收掉，之後誰按的核准都不算。
    """
    record = _ASYNC_RESULTS.get(exec_id)
    if record is None:  # 已被淘汰／重置
        return
    output = CommandOutput()
    try:
        import src.routers.terminal as terminal_router
        # 送出畫好的指令（看不見的字變記號，ADR-0347）；核准後執行的仍是原字串
        approved, _payload = await terminal_router.request_approval(
            exec_id,
            identity,
            f"{approval_window.shown(command, multiline=True)}\n# Stops after {seconds} seconds.",
            stopped=lambda: request_stopped(marks) or lapsed(),
            session_id=session_id,
        )
        if request_stopped(marks):  # 停止之後才按的核准不算
            record["status"] = "error"
            record["result"] = _not_run(command, CommandStoppedError())
            return
        if lapsed():  # 等核准時降級：別的管理員按的核准也不算（ADR-0366）
            record["status"] = "error"
            record["result"] = presence_lapsed_error("execute_command", {})
            return
        if not approved:
            record["status"] = "rejected"
            record["result"] = tool_errors.build_tool_error(
                tool_errors.PERMISSION_DENIED,
                f"Command was rejected by the user or the approval timed out: {command}",
                suggestion=(
                    "Do not retry the same command; explain the situation to the user "
                    "or propose a safer alternative."
                ),
                execution_id=exec_id,
            )
            _push_result_safely(exec_id, identity, command, -1, "rejected or timed out", 0)
            return

        now = get_current_epoch()
        record.update(status="running", started_at=now, last_output_at=now, time_limit=seconds)
        record.update(_save_plan(record.get("_save_target"), exec_id, command))
        exit_code, text, duration_ms = await _execute_core(
            command, env, drive, session_id, timeout=seconds, record=record, scope=scope,
            output=output, marks=marks, running=running,
        )
        _push_result_safely(exec_id, identity, command, exit_code, text, duration_ms)
        header = f"[EXIT_CODE: {exit_code}]\n"
        record.update(status="done", exit_code=exit_code)
        record["result"] = _wrap_output(
            command,
            header + text,
            exit_code=exit_code,
            duration_ms=duration_ms,
            dangerous=True,
            _approved=True,
        )
        # 結果先定案再存（第 22 項 E2）：存檔途中按停止，跑完的指令不會變成「已停止」
        saved = _kept(output, text)
        await _save_once(record, output=saved, exit_code=exit_code, stopped=False, attach=True)
    except asyncio.CancelledError:
        # 被停止（stop_command、重置、派它的那一輪結束、叫停）：存下已收到的輸出（第 22 項 E2）
        await _save_once(record, output=output, exit_code=None, stopped=True, attach=True)
        raise
    except _NOT_RUN as exc:
        record["status"] = "error"
        record["result"] = _not_run(command, exc)
    except Exception as exc:
        logger.exception("🔥 Async approval/execution failed for %s", exec_id)
        record["status"] = "error"
        record["result"] = tool_errors.from_exception(exc, "async command execution")


async def _run_background(
    exec_id: str,
    command: str,
    env: str,
    identity: AgentIdentity,
    drive: ZonePath,
    session_id: str | None,
    dangerous: bool = False,
    scope: CommandScope | None = None,
    marks: Mapping[str, Any] | None = None,
    running: RunningCommand | None = None,
) -> None:
    """背景任務：執行長指令、逐步更新 record（不阻塞；硬逾時照紀錄的 ``time_limit``）。

    dangerous：透傳危險旗標至完成卡 ``_wrap_output``——互動 CONFIRM 經統一 broker 預核准
    後的背景執行（ADR-0143 H2 × ADR-0125）須於完成卡保留 ⚠️ [危險] 徽章（觀測面誠實、
    與前景/legacy 路徑一致；審批已於 tool_executor Gate-2 前置取得，不影響執法）。
    """
    record = _ASYNC_RESULTS.get(exec_id)
    if record is None:  # 已被淘汰／重置
        return
    try:
        exit_code, text, duration_ms = await _execute_core(
            command,
            env,
            drive,
            session_id,
            timeout=record.get("time_limit", _BACKGROUND_TIMEOUT),
            record=record,
            scope=scope,
            output=_output_so_far(record),
            marks=marks,
            running=running,
        )
        saved = _kept(_output_so_far(record), text)
        if record.get("status") == "stopped":
            # 已被 stop_command 終止並定案 → 勿覆寫；要存的話照「已停止」存（第 22 項 E2）
            await _save_once(record, output=saved, exit_code=None, stopped=True, attach=True)
            return
        _push_result_safely(exec_id, identity, command, exit_code, text, duration_ms)
        header = f"[EXIT_CODE: {exit_code}]\n"
        record.update(status="done", exit_code=exit_code)
        record["result"] = _wrap_output(
            command,
            header + text,
            exit_code=exit_code,
            duration_ms=duration_ms,
            dangerous=dangerous,
            _approved=True,
        )
        # 結果先定案再存（第 22 項 E2）：存檔途中按停止，跑完的指令不會變成「已停止」
        await _save_once(record, output=saved, exit_code=exit_code, stopped=False, attach=True)
    except asyncio.CancelledError:
        # 被停止：存下已收到的輸出，附到已定案的結果上（第 22 項 E2）
        await _save_once(
            record,
            output=_output_so_far(record),
            exit_code=None,
            stopped=True,
            attach=True,
        )
        raise
    except _NOT_RUN as exc:
        record["status"] = "error"
        record["result"] = _not_run(command, exc)
    except Exception as exc:
        logger.exception("🔥 Background execution failed for %s", exec_id)
        if record.get("status") != "stopped":
            record["status"] = "error"
            record["result"] = tool_errors.from_exception(exc, "background command execution")


def _refused_at_start(
    command: str, ctx: Any, owner: CommandOwner, *, background: bool
) -> str | None:
    """開指令前再確認一次：審查員回覆期間，派它的那一輪可能結束、它屬於的專案可能變了."""
    if subagent_turn_over(ctx):  # ADR-0333
        return _turn_ended(command)
    called_off = running_commands.called_off(owner)
    if called_off is not None:
        return _not_run(command, called_off)
    return _too_many_running(owner) if background else None


async def _policy_refusal(
    command: str, ctx: Any, now: float, strategy: str, *, covered: bool, void: bool
) -> str:
    """政策沒放行、也沒有人或審查員核准時的拒絕.

    已降級的說降級，不說是危險指令（ADR-0366）：層級變 none、YOLO 封頂成 Auto 後要審查員卻沒審過，
    或執行器放行只看不改的指令之後、到這裡之前剛好降級，變回要送審（ADR-0371）。因為降級才拒絕的
    記進「等你回來」清單（ADR-0374）。``void``＝照離開許可審過、那次核准不算數了：再叫一次就會重審，
    到時候才記；錢剛好花完的這一輪接著就停，不會再叫，所以當下就記。``covered``＝許可照舊算數：變成
    只有人能核准（剛好關掉 ADR-0375 的開關）就這樣說、這樣記，不說是因為離開。
    """
    lapsed = strategy != "DENY" and commands_lapsed(ctx, now)
    human_only = covered and strategy == "HUMAN_ONLY"
    if lapsed and void:
        await follow_permit(ctx)  # 審查時可能換了一張：和主迴圈一樣先重查，才知道這一輪停不停
    if lapsed and (not void or turn_spend(ctx).reached()):
        await waiting_list.note(
            ctx,
            tool="execute_command",
            code="human_only" if human_only else PRESENCE_LAPSED,
            args={"command": command},
        )
    if strategy != "DENY" and void:
        return tool_errors.build_tool_error(
            tool_errors.PERMISSION_DENIED,
            "Command was not run: after it was reviewed, the user came back, or the permit to work "
            f"while they are away changed or could not be read, so the review is void: {command}",
            suggestion="Call it again if it is still needed; it will be checked again.",
            reason="review_void",
        )
    if human_only:
        return human_only_unavailable_error(
            "execute_command",
            "A setting changed after the review, and now only a human can approve this command",
            suggestion=blocked_call_suggestion(ctx),
        )
    if lapsed:
        return _lapsed(command, ctx)
    return tool_errors.build_tool_error(
        tool_errors.PERMISSION_DENIED,
        f"Command blocked by security policy (dangerous operation): {command}",
        suggestion="Use the file verbs (read/write/edit) or propose a safer command.",
        reason="policy_block",
    )


async def execute_command(
    command: str,
    identity: AgentIdentity,
    env: str = "powershell",
    background: bool = False,
    save_output: bool = False,
    timeout_seconds: int | None = None,
    **kwargs: Any,
) -> str:
    """終端機指令執行（Identity & Policy Aware、**非同步審批**）.

    安全指令（ALLOW）立即執行並回傳結果；危險指令（CONFIRM）**不阻塞**——立即
    回傳 ``approval_pending``（含 execution_id），審批與執行移入背景任務，之後以
    ``get_command_result`` 取回。DENY（含未知決策）與「無 UI 相容模式」回結構化 permission_denied。

    Args:
        command: 要執行的完整的 Shell 指令.
        identity: 執行者的 Agent 身份物件.
        env: 執行環境類型 ('powershell' 或 'wsl')，只有 Windows 看；非 Windows 一律 bash
            （見 effective_shell）.
        background: True＝長指令背景執行、立即回 running handle 不阻塞（P2b）。
        save_output: True＝把 Touka 收到的完整輸出存進個人空間的 ``outputs/commands/``，結果附
            位置、大小與 sha256（第 22 項 E2）；被停止的存下已收到的部分。要不要核准照舊只看指令。
        timeout_seconds: 跑多久還沒結束就停（``command_limits``，ADR-0363）：前景 1～600、沒給 120；
            背景 60～28,800、沒給 600，子代理與無痕對話的背景最多 600。
        **kwargs (Any): 其他參數，包含 is_toukasoul (核心標記) 與 is_custom.

    Returns:
        str: 執行結果 Markdown、approval_pending JSON 或結構化錯誤.
    """
    since = running_commands.mark()  # 讀專案之前：之後才換資料夾、刪專案的都算數（ADR-0363）
    if destructive_ops.is_held(identity):  # 正在重置或刪除：不開新指令（R11）
        return _not_run(command, AgentBusyError())
    ctx = kwargs.get("_ctx") or {}
    short = is_subagent_run(ctx, identity) or bool(ctx.get("incognito"))
    seconds = time_limit(timeout_seconds, background=background, short=short)
    if isinstance(seconds, str):
        return tool_errors.build_tool_error(
            tool_errors.VALIDATION_ERROR, f"Command was not run: {seconds}",
            suggestion="Call it again with a value in that range, or leave timeout_seconds out.",
        )
    try:
        drive = _command_drive(identity, ctx)
    except (LinkRefusedError, ZoneSegmentError) as exc:
        return _not_run(command, exc)

    # --- 隔離：grant 用 call_id 與正規化 subject 取回；專案根只來自 session（不讀 project_id）---
    session_id = kwargs.get("session_id")
    grant = take_grant(
        identity,
        session_id,
        kwargs.get("_call_id"),
        tool="execute_command",
        args={"command": command, "env": env},
    )
    project_id = await session_project_id(ctx, session_id)
    project_root = await session_project_root(ctx, session_id)
    # 讀完才問：讀到一半才變成別人的專案、才指到電腦上，或剛才那一次讀不到，都不會改在個人空間跑
    # （ADR-0377、0378）
    if refused := await project_error(ctx, session_id, found=(project_id, project_root)):
        return refused
    owner = call_owner(identity, ctx, session_id, project_id, project_root, since)
    # 在場在執行當下重算（ADR-0366）：降級後專用空間的層級變 none，政策當下記下的 grant 也一樣
    # 離開許可（ADR-0374）：只有照「現在這一張」審過、之後主人沒回來過的指令算數
    away = await away_rules(ctx, project_root, get_current_epoch())
    now = get_current_epoch()
    permit_id = kwargs.get("_away_permit_id")
    covered = away is not None and (away.permit_id, away.absence) == permit_id
    void = permit_id is not None and not covered
    attended = covered or commands_attended(ctx, now)
    scope = await command_scope(identity, project_root, grant, attended=attended)

    # --- 🛡️ 統一安全政策核查 (SSOT Permission Gate) ---
    auth_level = kwargs.get("auth_level", "Manual")
    if away:  # 有許可時模式再封頂一次；沒有許可時和以前一樣
        auth_level = effective_auth_level(ctx, now, level=auth_level)
    # 獲取安全決策 (ALLOW, CONFIRM, DENY) — C5: metachar escalation included
    # 放寬只收伺服器當下算的這幾個值（ADR-0371、ADR-0375）；子代理的鍵不傳：窄開關的子代理照舊送審
    strategy = _classify_command_strategy(
        command,
        identity,
        auth_level,
        isolation=scope.grant.policy_level,
        relaxation={
            RELAXABLE_TURN: relaxable_turn(ctx, now, web_turn=on_web_stream(ctx)),
            AWAY_PERMIT_COMMAND: covered,  # 照「現在這一張」審過的才算（ADR-0374）
            READONLY_COMMANDS: autonomy_service.relaxations().readonly_commands,
            SKILL_FOLDERS: open_skill_folders(ctx),  # 讀開著的技能附的檔（ADR-0388）
            DYNAMIC_SHELL_REVIEW: autonomy_service.relaxations().dynamic_shell_review,
            YOLO_CHAINS: autonomy_service.relaxations().yolo_chains,
        },
    )

    # 只有 ALLOW／CONFIRM 可往下走；DENY 與任何未知值一律拒絕（直接呼叫端不經 Gate 2）。
    # HUMAN_ONLY（硬地板，ADR-0246）只認 executor 經人類審批卡核准後設下的可信
    # _hitl_preapproved；審查員核准（U2c-3）不得滿足 HUMAN_ONLY。
    # REVIEW（Auto）：人類卡核准，或 executor 設下的可信 _approved_by（審查員放行）才跑；
    # 這裡只重新分類（地板、黑名單、模式），不再呼叫審查員。
    preapproved = kwargs.get("_hitl_preapproved") is True
    reviewer_approved = (
        strategy == "REVIEW"
        and kwargs.get("_approved_by") == APPROVED_BY_AUTO_REVIEWER
        and not void  # 那一張現在用不到就不算數：換了專案也不改在別處跑
    )
    human_approved = strategy in ("HUMAN_ONLY", "REVIEW") and preapproved
    if strategy not in RUNNABLE_STRATEGIES and not (human_approved or reviewer_approved):
        return await _policy_refusal(command, ctx, now, strategy, covered=covered, void=void)
    dangerous = strategy != "ALLOW"
    waits = dangerous and not (kwargs.get("_hitl_preapproved") or reviewer_approved)
    refused = _refused_at_start(command, ctx, owner, background=background or waits)
    if refused:  # 到登記之前沒有 await：同時開好幾個也數得準
        return refused
    if waits:  # 舊通道的拒絕都在廣播 bash_start 之前：沒跑的指令不出現在畫面上（第二批 A3）
        refused = _legacy_channel_refusal(command, scope, ctx, auth_level)
        if refused:
            return refused

    exec_id = str(uuid.uuid4())[:8]
    save_target = _requested_save_target(save_output, identity, ctx)
    marks = stop_marks(ctx)  # 背景工作帶著走：之後按停止也認得

    # 1. 廣播 bash_start 事件 (UI 同步；事件名沿用、前端零改動)
    try:
        from src.routers.terminal import push_bash_start
        push_bash_start(exec_id, identity, command, dangerous)
    except (ImportError, Exception):
        logger.warning(f"Failed to broadcast bash_start for {exec_id}")

    # 2. 危險指令 → 非同步審核（不阻塞 ReAct 迴圈）
    # H2（hitl-unification）：互動會話的 CONFIRM 已由統一 broker（聊天內審批卡）
    # 在 Gate-2 取得人類核准並帶 _hitl_preapproved=True 進來——跳過本段自帶審批
    # （遺留 ToukaUI 通道），直接依 background/前景正常執行；dangerous 標記保留
    # （bash_start 事件與輸出 meta 的事實）。headless 情境維持遺留通道語意。
    if waits:
        record: dict[str, Any] = {
            "status": "approval_pending",
            **_record_base(identity, ctx, session_id, command),
            "started_at": get_current_epoch(),
            "_save_target": save_target,  # 核准後開始執行時才放 _save
        }
        running = running_commands.add(owner)
        work = _approve_then_execute(
            exec_id, command, env, identity, drive, session_id, scope, marks, seconds, running,
            lambda: turn_lapsed(ctx, get_current_epoch()),
        )
        _in_background(exec_id, record, running, work)
        return _pending_payload(
            exec_id,
            command,
            "Dangerous command is awaiting human approval in ToukaUI; "
            "it has NOT run yet.",
        )

    # 3. 安全指令 + background：背景執行、立即回 running handle（不阻塞長指令）
    if background:
        now = get_current_epoch()
        bg_record: dict[str, Any] = {
            "status": "running",
            **_record_base(identity, ctx, session_id, command),
            "output": CommandOutput(),
            "started_at": now,
            "last_output_at": now,
            "time_limit": seconds,
            "_proc": None,
            **_save_plan(save_target, exec_id, command),
        }
        running = running_commands.add(owner)
        work = _run_background(
            exec_id, command, env, identity, drive, session_id, dangerous, scope, marks, running
        )
        _in_background(exec_id, bg_record, running, work)
        return _running_handle_payload(exec_id, command, seconds)

    # 4. 安全指令（前景）：立即執行（行為與舊 bash 相同）
    holder = _save_plan(save_target, exec_id, command)
    output = CommandOutput()
    running = running_commands.add(owner)
    try:
        exit_code, text, duration_ms = await _execute_core(
            command,
            env,
            drive,
            session_id,
            emit=kwargs.get("_emit_event"),
            call_id=kwargs.get("_call_id"),
            timeout=seconds,
            scope=scope,
            output=output,
            marks=marks,
            running=running,
        )
    except _NOT_RUN as exc:
        return _not_run(command, exc)
    except asyncio.CancelledError:
        # 整輪被停止：結果不會回給模型，已收到的輸出照樣存（第 22 項 E2）
        await _save_once(holder, output=output, exit_code=None, stopped=True)
        raise
    finally:
        running_commands.forget(running)
    _push_result_safely(exec_id, identity, command, exit_code, text, duration_ms)
    result = _foreground_result(command, ctx, exit_code, text, duration_ms, dangerous, owner)
    # 結果先定案再存（第 22 項 E2）；派它的那一輪結束或被叫停而收掉的，照「已停止」存
    stopped = exit_code < 0 and (
        subagent_turn_over(ctx) or running_commands.called_off(owner) is not None
    )
    note = await _save_once(
        holder,
        output=_kept(output, text),
        exit_code=None if stopped else exit_code,
        stopped=stopped,
    )
    return _with_note(result, note)


async def get_command_result(
    execution_id: str,
    wait_seconds: int = 0,
    **kwargs: Any,
) -> str:
    """取回非同步指令的審批／執行結果（依 agent 隔離）.

    Args:
        execution_id: execute_command 回傳的執行識別碼.
        wait_seconds: 最多等待秒數（0=只查詢不等待；上限 600、子代理 60；指令一結束、這一輪被停止或
            有人插話就回）.
        **kwargs (Any): 注入脈絡（identity 用於結果隔離）.

    Returns:
        str: 完成＝執行結果；等待中＝結構化 status JSON；拒絕/未知＝結構化錯誤.
    """
    identity = kwargs.get("identity")
    agent_id = getattr(identity, "agent_id", None)
    record = _ASYNC_RESULTS.get(execution_id)
    if record is None or record.get("agent_id") != agent_id:
        return _no_result(execution_id, identity)

    ctx = kwargs.get("_ctx") or {}
    await _wait_until_settled(record, ctx, identity, wait_seconds)
    status = record["status"]
    if status == "approval_pending":
        return _pending_payload(
            execution_id, record["command"], "Still awaiting human approval in ToukaUI."
        )
    if status == "running":
        return _running_status_payload(execution_id, record)
    await _wait_for_save(record)  # 結果定案了、存檔還在寫：等位置附上（第 22 項 E2）
    if isinstance(identity, AgentIdentity) and (
        notice_key(identity, ctx, kwargs.get("session_id")) == record.get("_notify")
    ):  # 在開它的那段對話自己讀過：不用再通知（別段對話讀的不算，ADR-0365）
        record["_seen"] = True
        command_notices.discard(record.get("_notify"), execution_id)
    return str(record.get("result") or "")


def _no_result(execution_id: str, identity: AgentIdentity | None) -> str:
    """找不到：開它的 agent 查到被淘汰的編號時說被淘汰；其他一律 not found，不說它在不在."""
    asking = getattr(identity, "agent_id", None)
    if asking is not None and _EVICTED.get(execution_id) == asking:
        return tool_errors.build_tool_error(
            tool_errors.RESOURCE_NOT_FOUND,
            f"The result of execution_id '{execution_id}' is no longer kept: newer finished "
            "commands replaced it.",
            suggestion=(
                "Run it again if you still need the output; use save_output=true for output you "
                "must keep."
            ),
            resource_type="command_execution",
            reason="command_result_evicted",
        )
    # 跨身分不洩漏存在性：一律 not found
    return tool_errors.build_tool_error(
        tool_errors.RESOURCE_NOT_FOUND,
        f"No pending or finished command found for execution_id '{execution_id}'.",
        suggestion="Use the execution_id returned by execute_command in this session.",
        resource_type="command_execution",
    )


async def _wait_until_settled(
    record: dict[str, Any], ctx: Mapping[str, Any], identity: object, wait_seconds: int
) -> None:
    """有界等待（最多 ``_MAX_WAIT_SECONDS``，子代理 ``_SUBAGENT_MAX_WAIT_SECONDS``、預設不等）.

    指令結束、這一輪按了停止或串流不在了、派子代理的那一輪結束、這一輪有還沒交給模型的插話就回
    （ADR-0365）。這個工具不隨串流取消，插話也要等工具結果回來才交得出去，所以要自己看。
    """
    cap = _SUBAGENT_MAX_WAIT_SECONDS if is_subagent_run(ctx, identity) else _MAX_WAIT_SECONDS
    remaining = min(max(int(wait_seconds), 0), cap)
    for _ in range(int(remaining / _RESULT_POLL_INTERVAL)):
        if (
            record["status"] not in _UNFINISHED
            or own_turn_over(ctx)
            or subagent_turn_over(ctx)
            or _interjection_waiting(ctx)
        ):
            return
        await asyncio.sleep(_RESULT_POLL_INTERVAL)


def _interjection_waiting(ctx: Mapping[str, Any]) -> bool:
    """這一輪有人插話、還沒交給模型（含 Ctrl+Enter）；沒有串流編號的那一輪沒有插話."""
    session_id, stream_id = ctx.get("session_id"), ctx.get(TURN_STREAM_ID)
    if not session_id or not stream_id:
        return False
    items = interjection_queue.list_items(str(session_id), str(stream_id))
    return any(item.status == "queued" for item in items)


async def stop_command(execution_id: str, **kwargs: Any) -> str:
    """模型面終止一筆執行中／待審批的指令（P2b；掛既有 terminate_process_tree、依 agent 隔離）.

    兩層看門狗的「模型 peek-and-decide」出口：模型看了 get_command_result 的訊號後，
    **自行決定**是否終止（系統絕不自動 kill）。

    Args:
        execution_id: execute_command 回傳的執行識別碼.
        **kwargs (Any): 注入脈絡（identity 用於隔離）.

    Returns:
        str: 結構化成功（已終止／已完成無需終止）或結構化 resource_not_found（未知／跨身分）.
    """
    identity = kwargs.get("identity")
    agent_id = getattr(identity, "agent_id", None)
    record = _ASYNC_RESULTS.get(execution_id)
    if record is None or record.get("agent_id") != agent_id:
        # 跨身分不洩漏存在性：一律 not found
        return tool_errors.build_tool_error(
            tool_errors.RESOURCE_NOT_FOUND,
            f"No running command found for execution_id '{execution_id}'.",
            suggestion="Use the execution_id returned by execute_command in this session.",
            resource_type="command_execution",
        )

    status = record.get("status")
    if status not in ("running", "approval_pending"):
        # 已完成／被拒／已停止：無需終止（結構化成功、附最終狀態）
        return tool_errors.build_tool_success(
            f"Command '{execution_id}' is already '{status}'; nothing to stop.",
            execution_id=execution_id,
            final_status=status,
        )

    await stop_recorded(execution_id, record, "Command stopped by request")
    return record["result"]


async def stop_recorded(execution_id: str, record: dict[str, Any], message: str) -> None:
    """停掉一筆還沒結束的；``message`` 寫進它的結果，靈魂下次查的時候看得到."""
    # 先同步定案為 stopped（附已收集的部分輸出），再硬終止——避免背景任務覆寫。
    record["status"] = "stopped"
    record["result"] = tool_errors.build_tool_success(
        f"{message}: {record.get('command', '')}",
        preview=_output_so_far(record).tail(_PARTIAL_TAIL_CHARS) or None,
        execution_id=execution_id,
    )
    task = record.get("_task")
    if task is not None and not task.done():
        # 待審批：取消審批等待；執行中：收束背景任務。先取消（不讓出事件迴圈），
        # 背景任務就不會在下面等殺行程時把已定案的 stopped 覆寫成 done。
        task.cancel()
    proc = record.get("_proc")
    if proc is not None:
        # 連坐殺行程樹（含孫進程）；移到執行緒，Windows 同步 taskkill 不卡事件迴圈
        await asyncio.to_thread(terminate_process_tree, proc)
    if record.get("_save") is not None:
        # 要存輸出的：等背景工作把已收到的部分存好、把位置附上（第 22 項 E2）
        if task is not None and not task.done():
            await asyncio.wait({task}, timeout=_SAVE_WAIT_SECONDS)
        await _wait_for_save(record)


async def bash(
    command: str,
    identity: AgentIdentity,
    env: str = "powershell",
    **kwargs: Any,
) -> str:
    """舊名 shim（雙軌）：委派 :func:`execute_command`（同享非同步審批語義）。"""
    return await execute_command(command=command, identity=identity, env=env, **kwargs)


def _wrap_output(
    command: str,
    output: str,
    exit_code: int = 0,
    duration_ms: int = 0,
    dangerous: bool = False,
    _approved: bool = True,
) -> str:
    """包裝視覺化的 Markdown 輸出 (支援摺疊細節).

    Args:
        command (str): 原指令.
        output (str): 執行輸出內容.
        exit_code (int): 結束代碼.
        duration_ms (int): 總耗時.
        dangerous (bool): 是否為危險指令.
        _approved (bool): 是否已核准執行.

    Returns:
        str: 格式化後的 Markdown 字串.
    """
    status_icon = "✅" if exit_code == 0 else "❌"
    danger_badge = " ⚠️ [危險]" if dangerous else ""
    summary = f"{status_icon}{danger_badge} bash: `{command}` (exit {exit_code}, {duration_ms}ms)"

    return (
        f"<details>\n"
        f"<summary>🖥️ {summary}</summary>\n\n"
        f"```\n{output.strip()}\n```\n\n"
        f"</details>"
    )


# --- [Schema 定義] ---

_SHELL_NOTE = shell_note(effective_shell())  # 平台在行程內不變：載入時定一次（開發者通道回報 #1）

EXECUTE_COMMAND_SCHEMA = {
    "type": "function",
    "function": {
        "name": "execute_command",
        "description": (
            "指令執行："
            + _SHELL_NOTE
            + "。安全指令立即"
            "執行並回結果；聊天中要人核准的指令會先跳核准卡，核准後才執行。只有舊終端通道會回 "
            "approval_pending（含 execution_id）——不會卡住你，可先做其他事，之後用 "
            "get_command_result 取結果。會等它跑完的指令沒給 timeout_seconds 時最多 120 秒，"
            "測試或建置要久一點就自己給（最多 600）。更久的指令設 background=true 於背景"
            "執行、立即回 running（含 execution_id）不阻塞你（沒給 timeout_seconds 時最多 600 "
            "秒，可以給到 28800），之後用 get_command_result 看進度與部分輸出、必要時 "
            "stop_command 終止；同時最多 4 個。使用者按停止時，這段對話的背景指令也會一起停。"
            "跑測試或"
            "需要留證據時一定要設 save_output=true：Touka 把完整輸出存成檔案並附 sha256，"
            "不要自己用 > 導進檔案或手抄。在執行器裡、有人在場的網頁對話，只看不改的指令在 Auto "
            "直接跑（例如 ls、cat、grep、head、wc、find，不含 -exec、-delete；不含 git，看 git 用 "
            "git 工具；管理員可能關掉，VS Code 與子代理不適用）。Auto 模式下，指令裡有 $（變數、"
            "$(…)）、寫進檔案的 > 或 >>、反引號、eval 時只有人能核准，沒人在場就會被拒；一樣在執行"
            "器裡、有人在場的網頁對話（開著離開許可時，使用者不在也算），"
            "寫到專案裡相對路徑的 >、>>、<<'EOF'、同一條指令設過的變數、"
            "$!、$? 改由審查員看（指令名、> 的檔名不能是變數；> 的檔名不能有空格或括號；"
            "git 那一句不能有變數或寫檔的 >；"
            "bash -c、xargs、env、npx 那一句不能有變數；heredoc 的結尾字要加引號，不能給 bash、sh、"
            "xargs 讀，會刪檔的腳本不能再帶參數、環境變數或接管線（先寫成檔案再跑）；for 的清單與 "
            "cd 的資料夾要寫死；不能有 $(…)、$HOME、X=$Y、source、( )、{ }、[[ ]]、time、set +e、"
            "雙引號裡的 \\$；整條最多 8,000 字，長文字不在 heredoc 裡、內文單引號很多，"
            "或有 $?、$!、值會變的變數時更短；"
            "管理員可能關掉），"
            "紀錄檔與下載檔要寫在專案裡，不要寫 /tmp。寫檔請用 write，長指令請用"
            " background=true（不要用 & 或 $!），停止用 stop_command。何時不要用："
            "單純讀寫檔案請優先用檔案動詞（read／write／edit 等——更安全、可審計、免核准）。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "要執行的完整指令字串"},
                "env": {
                    "type": "string",
                    "enum": ["powershell", "wsl"],
                    "default": "powershell",
                    "description": "執行環境",
                },
                "background": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "長時間指令設 true：背景執行、立即回 running handle 不阻塞；"
                        "用 get_command_result 追蹤、stop_command 終止"
                    ),
                },
                "timeout_seconds": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 28800,
                    "description": (
                        "跑這麼久還沒結束就停掉（秒）。一般 1～600、沒給是 120；background=true 時 "
                        "60～28800、沒給是 600（子代理與無痕對話最多 600）"
                    ),
                },
                "save_output": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "設 true：Touka 把這次收到的完整輸出存進你個人空間的 outputs/commands/"
                        "（位置由 Touka 決定、最多保留最新 50 個），結果最前面附檔案位置、大小與 "
                        "sha256；被停止的也存下已收到的部分。跑測試、需要留證據時一定要設"
                    ),
                },
            },
            "required": ["command"],
        },
    },
}

GET_COMMAND_RESULT_SCHEMA = {
    "type": "function",
    "function": {
        "name": "get_command_result",
        "description": (
            "取回 execute_command 的非同步／背景結果：尚待核准＝approval_pending、執行中"
            "＝running（回 partial_output 部分輸出＋signals 諮詢訊號 stalled/runaway_output"
            "＋elapsed/idle 秒數——據此判斷是否 stop_command，系統不會自動 kill）、完成＝"
            "完整輸出、被拒＝permission_denied。預設立即回覆；wait_seconds 可有界等待"
            "（上限 600，子代理 60），指令一結束、這一輪被停止或有人插話就回。背景指令結束時"
            " Touka 也會在你下一個工具結果後面或下一輪告訴你（無痕、SNS 觸發的不會，要自己查）。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "execution_id": {
                    "type": "string",
                    "description": "execute_command 回傳的執行識別碼",
                },
                "wait_seconds": {
                    "type": "integer",
                    "description": "最多等待秒數（0=只查詢；上限 600、子代理 60，結束就提早回）",
                },
            },
            "required": ["execution_id"],
        },
    },
}

STOP_COMMAND_SCHEMA = {
    "type": "function",
    "function": {
        "name": "stop_command",
        "description": (
            "終止一筆執行中或待審批的指令（用 execute_command 回的 execution_id）。"
            "用於 get_command_result 顯示 stalled（停滯）或 runaway_output（狂噴、疑似"
            "無窮迴圈）時由你決定收手；已完成的指令則回報無需終止。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "execution_id": {
                    "type": "string",
                    "description": "要終止的執行識別碼",
                },
            },
            "required": ["execution_id"],
        },
    },
}

# 舊名 shim 的形狀文件（雙軌：可執行、不再廣告——見 schemas.LEGACY_SHIM_SCHEMAS）。
BASH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "bash",
        "description": "（已由 execute_command 取代）指令執行：" + _SHELL_NOTE + "。",
        "parameters": EXECUTE_COMMAND_SCHEMA["function"]["parameters"],
    },
}
