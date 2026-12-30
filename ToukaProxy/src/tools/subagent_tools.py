"""In-process 子代理派發（in-process sub-agent orchestration 提案 Phase 1 MVP）.

``dispatch_subagent``：主 agent 在 ReAct loop 內派「一個」in-process 子代理跑單一
自包含任務——任務不外派給外部 AI，整個在 Touka 內部完成。

設計要點（對應提案 §9 Phase 1 邊界）：
- **非同步 token 形**：立即回結構化成功（含 ``callback_token``），背景 asyncio task
  開子 loop；完成（或失敗）後 ``DispatchCallbackStore.deliver_result`` **in-process
  直呼**（繞過 HTTP 回呼路由），喚醒既有 ``mission_tools(action="await_dispatch_result")``
  ——等待工具零改動重用（ADR-0051 語義不變）。這一輪沒列 ``mission_tools`` 時沒有工具
  能收憑證，改成等子代理做完、直接帶回結果（ADR-0316 PR 2 補記）。只有只能看的子代理走
  這條：綁專案、可寫的一律等它做完，它改的檔才在派它的那一回合（ADR-0341 修訂）。
- **臨時身分不落盤**：``__subagent_{hex}__`` ＋ Subagent 角色（ADR-0245，工具照抄原
  Guest）；全路徑不呼 ``record_working_brain``／soul 寫入（提案 §7.2-3 污染風險）。
  Subagent 權限面天然不含 ``dispatch_subagent``（Gate 1 不廣告＋Gate 2 拒絕）＝遞迴
  根絕的權限閘。
- **組裝走真實 pipeline**（ADR-0133 context-snapshot 模式）：子代理拿到與其身分
  相符的工具面與系統塊；組裝後再剝除 ``dispatch_subagent``（遞迴根絕的能力閘）。
- **衍生 request_id** ``{parent}:sub{n}``：不與父迴圈共用 rhythm/slot 鍵（避免
  interference）；**無 session_id**：不碰 session 狀態與中斷旗標。
- 子 loop ctx 固定 ``is_toukasoul=False``；``enable_autonomy`` **沿父鏈繼承**
  （ADR-0146：heartbeat 派生的子代理同屬無人 run→工具輪有限〔保底 50〕；互動派生
  維持互動語意——不得硬編 False）。子代理不消耗每日自主配額、不觸發續命 nudge；
  工具執行（ReAct-on-tool_use）不受影響。
- 失敗也必 deliver（``FAILED``）：等待者不會空等到 TIMEOUT 才知道出事。
- 三條派工路都經 ``_run_subagent``：先排名額（``subagent_slots``，一段對話 8 個、全系統 16 個），
  輪到才組裝、計時與叫模型；人開的那一輪派的最長 60 分鐘，其他 10 分鐘（ADR-0391）。
- 結果欄只放結尾 ``_RESULT_SUMMARY_MAX`` 字；超過時全文另存，多一欄 ``full_output``，靈魂用
  ``read_subagent_output`` 讀（ADR-0359）。三條派工路都經 ``_settle`` 與 ``_put_away``；步驟與完整
  輸出另外記給畫面看（``subagent_runs``），不進主代理的串流、工具紀錄與前情。
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import itertools
import json
import logging
import uuid
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.adapters.schemas import AnthropicRequest
from src.handlers.adapters.retry import KNOWN_ERROR_TYPES
from src.models.advertised_tools import AdvertisedTools
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.subagent_origin import (
    ORIGIN_FILE,
    ORIGIN_GOAL_CHARS,
    ORIGIN_LABEL_CHARS,
    SubagentOrigin,
)
from src.services import destructive_ops, tool_errors
from src.services.auto_reviewer import (
    NO_REVIEW_USAGE,
    REVIEW_USAGE_CTX,
    breaker_scope_for,
    unattended_breakers,
)
from src.services.dispatch_callback_store import get_callback_store
from src.services.dispatchers.factory import get_stream_generator
from src.services.hooks.lifecycle import notify_subagent_stop, run_subagent_start_hooks
from src.services.hooks.stopping import stopped_since_start
from src.services.isolation.policy import (
    PROJECT_OWNER_UNREAD,
    project_refusal,
    session_project_id,
)
from src.services.isolation.profiles import configured_projects_root
from src.services.isolation.project_space import structural_scope
from src.services.model_manager import model_manager
from src.services.models.model_rules import claude_rules
from src.services.parent_turn import ParentTurnEndedError, current_stream_id, turn_active
from src.services.project_place import (
    PARENT_REFUSAL,
    PROJECT_ON_COMPUTER,
    PROJECT_PLACE_UNREAD,
)
from src.services.project_rules_context import PROJECT_RULES_KEY, ProjectRules
from src.services.prompt_blocks import PROJECT_CONTEXT, wrap_block
from src.services.resource_manager import resource_manager
from src.services.rhythm_service import HEADLESS_FALLBACK_ROUNDS
from src.services.running_commands import TURN_MARK_KEY, running_commands, turn_scopes
from src.services.skill_files import TURN_SKILLS_KEY
from src.services.subagent_outputs import save_output
from src.services.subagent_registry import (
    GOAL_KEEP_CHARS,
    FinishedSubagent,
    RunningSubagent,
    subagent_registry,
)
from src.services.subagent_report import REPORT_INSTRUCTION, parse_subagent_report
from src.services.subagent_runs import abandon_run, finish_run, open_run
from src.services.subagent_slots import (
    MAX_SUBAGENTS_IN_SYSTEM,
    MAX_SUBAGENTS_PER_CONVERSATION,
    STOP_CHECK_SECONDS,
    UNATTENDED_QUEUE_SECONDS,
    NotStartedInTimeError,
    StoppedInQueueError,
    subagent_slots,
)
from src.services.turn_records import records_for_run
from src.services.turn_spend import TURN_SPEND, turn_spend
from src.tools.contracts import (
    MAX_SUBAGENT_GROUP,
    MAX_SUBAGENT_MINUTES,
    SUBAGENT_GROUP_CONCURRENCY,
    SUBAGENT_TIMEOUT_SECONDS,
    UNATTENDED_SUBAGENT_TIMEOUT_SECONDS,
    limit_minutes,
)
from src.tools.terminal import stop_agent_commands
from src.utils.auth_mode import enforce_incognito_manual
from src.utils.away_permit import AWAY_PERMIT
from src.utils.brain_persistence import get_active_brain
from src.utils.local_bridge_gate import LOCAL_TALK_KEY, LOCAL_TURN_KEY
from src.utils.model_text import single_line
from src.utils.owner_message import SENT_STATE_KEY
from src.utils.presence import (
    PARENT_BREAKER_SCOPE,
    PARENT_IDENTITY,
    PARENT_PRESENCE,
    PARENT_SESSION_ID,
    PARENT_STREAM_ID,
    RUN_BREAKER_SCOPE,
    SUBAGENT_ID_PREFIX,
    SUBAGENT_PROJECT_COMMANDS,
    SUBAGENT_ROLE,
    TURN_BREAKER_SCOPE,
    TURN_PRESENCE,
    attended_turn,
    clock_for_subagent,
    is_human_present,
    subagent_project_commands,
    subagent_writes_held,
)
from src.utils.progress_events import TURN_SPEND_CAP
from src.utils.secret_text import sanitize_error_text
from src.utils.task_utils import spawn_logged
from src.utils.time_utils import get_current_epoch, get_current_epoch_ms
from src.utils.turn_notices import (
    NOTICE_REFUSAL,
    NOTICE_SAFETY,
    NOTICE_TOOL_HALLUCINATION,
    TURN_NOTICE_EVENT,
)
from src.utils.user_intent import subagent_intent

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine, Sequence

    from src.models.subagent_run import SubagentOutcome
    from src.services.subagent_runs import SubagentRun
    from src.services.turn_spend import TurnSpend
    from src.utils.tool_step_collector import ToolStepCollector

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# 常數
# --------------------------------------------------------------------------- #

_SUB_PREFIX = SUBAGENT_ID_PREFIX
_SUB_SEQ = itertools.count(1)
_UNNAMED_LABEL = "subagent"  # 沒給 task_id 時的代號（畫面上的卡片也寫這個）
_SUB_TIMEOUT_SECONDS = SUBAGENT_TIMEOUT_SECONDS
_RESULT_SUMMARY_MAX = 4000
# 結果太長時保留結尾（子代理的結論寫在最後），開頭標明省略了（ADR-0318）
OMITTED_HEAD_NOTE = "…（前段過長已省略）\n"
_FULL_OUTPUT_NOTE = "結果只放了結尾；要前面的內容，用 read_subagent_output 帶 output_id 讀"
_PARTIAL_HEADER = "已做到的部分（沒做完，可能不完整）："
# 結果的三種結局：傳輸失敗或自己回報失敗都算失敗；沒附回報與部分完成另計（ADR-0318）
_OUTCOME_WORDS: dict[SubagentOutcome, str] = {
    "done": "完成",
    "partial": "部分完成或未確認",
    "failed": "失敗",
    "cancelled": "已取消",
}
# 背景派工的 task 本身被取消（Touka 停止或重啟）時交回的說法；拿不到已做到的部分
_SHUTDOWN_NOTE = "已取消：Touka 停止或重啟，子代理沒有做完。"
# 子代理這一輪被拒答、被安全過濾擋下、提到沒呼叫的工具：交回的結果寫明（ADR-0323）。
# 沒有文字時當成結果，有文字時另列系統附註；拒答原文沿用小提示的截短，再收成一行
SUBAGENT_REFUSED = "子代理被模型拒答"
SUBAGENT_SAFETY_BLOCKED = "子代理的回覆被廠商的安全過濾擋下"
SUBAGENT_TOOL_HALLUCINATION = "子代理的回覆提到它沒有呼叫的工具（{tools}），那部分不一定真的做過"
_SUBAGENT_NOTICE_KINDS = frozenset({NOTICE_REFUSAL, NOTICE_SAFETY, NOTICE_TOOL_HALLUCINATION})
# 可寫的子代理在 Manual 下寫不了檔（開發者通道回報 #3）：派出時記下，跟著結果的附註交回；只是提醒
NOTICE_MANUAL_WRITES = "subagent_manual_writes"
SUBAGENT_MANUAL_WRITES = (
    "這一輪是 Manual：子代理拿不到核准卡，寫檔和跑指令都會被拒；要子代理寫檔，模式要是 Auto 或 "
    "YOLO（一般對話請使用者切換；刪檔只有 YOLO；跑指令的其他條件見 dispatch_subagent 的說明）"
)
_NO_TEXT = "(子代理無文字產出)"  # 只交回結構化回報、沒有敘述時
# 子代理沒做完的兩種結局（ADR-0254 2026-12-10 修訂）：以前都算 DONE，主代理以為做完了
SUBAGENT_CUT_OFF = "輸出被截斷：子代理最後一次回覆寫到輸出上限被切斷，沒有做完。"
SUBAGENT_NO_TEXT = (
    "子代理沒有寫出任何文字就結束了，沒有結論也沒有回報，不能當成做完；"
    "它可能已經改了部分檔案，請先檢查再決定要不要重派。"
)
# 父請求的目標標頭不屬於子代理：留著會讓 MonitorLayer 把父靈魂或父 session 認成目標
# （ADR-0245 修補）
_PARENT_TARGET_HEADERS = frozenset(
    {"x-touka-soul-id", "x-touka-session-id", "x-toukachat-session-id"}
)
# 子代理不可再派子代理或子代理群組（遞迴根絕的能力閘）：請求與清單一起拿掉
_SUBAGENT_STRIPPED_TOOLS = frozenset({"dispatch_subagent", "dispatch_subagent_group"})

# Phase 4：fan-out 硬界（防弱模型無限展開，提案 §6 邊界 5）。
_MAX_GROUP = MAX_SUBAGENT_GROUP
_DEFAULT_GROUP_CONCURRENCY = SUBAGENT_GROUP_CONCURRENCY

# 給子代理的固定提示（ADR-0309）：不放專案的真實路徑
PROJECT_NOTE = '這個任務可以用對話綁定的專案：檔案工具帶 scope="project"，路徑相對於專案根目錄。'
# 綁了專案、能寫的子代理才放（第 144 項）：只能看的已經有 READ_ONLY_NOTE，不放免得矛盾
PROJECT_WRITE_NOTE = "要交回的檔案寫在專案裡；子代理不能寫個人空間（那裡派你的主代理看不到）。"
READ_ONLY_NOTE = "你只能查看，不能修改任何檔案；發現的問題請寫在回報裡。"
# 對話沒綁專案時（第 144 項甲，ADR-0309 修訂）：取代 READ_ONLY_NOTE，不重複
NO_PROJECT_NOTE = (
    "派你的那段對話這次沒有可以用的專案：你只能查看，不能寫檔或做其他修改（這種情況寫的檔只會留在"
    "你自己的暫存空間，誰都看不到，所以不開放）。要交回的內容請全部寫在回報裡。"
)
# 專案的資料夾在使用者電腦上時（ADR-0378）：一樣取代 READ_ONLY_NOTE
ON_COMPUTER_NOTE = (
    "這段對話的專案在專案主人的電腦上，不在 Touka 裡：你碰不到那個資料夾，也不能寫檔或做其他修改。"
    "任務裡沒有附上需要的檔案內容時，請在回報裡說缺了什麼，由派你的主代理貼給你。"
)
PLACE_UNREAD_NOTE = (
    "現在查不到這段對話的專案：你碰不到它，也不能寫檔或做其他修改。請在回報裡說明，"
    "由派你的主代理過一會兒再試。"
)
_ELSEWHERE_NOTES = {
    PROJECT_ON_COMPUTER: ON_COMPUTER_NOTE,
    PROJECT_PLACE_UNREAD: PLACE_UNREAD_NOTE,
    PROJECT_OWNER_UNREAD: PLACE_UNREAD_NOTE,
}
# 窄開關打開時（ADR-0333）：怎麼在專案裡跑指令、什麼情況會被拒
COMMANDS_NOTE = (
    "這個專案裡可以用 execute_command 跑指令：指令從專案根目錄開始，路徑用相對路徑，子資料夾用"
    "工具自己的參數（例如 pytest web/tests、npm --prefix web test）；指令沒給 timeout_seconds 時"
    "最多 120 秒，跑測試這類久一點的自己給（最多 600），或加 background=true（也最多 600 秒），"
    "再用 get_command_result（可帶 wait_seconds）取結果。"
    "Auto 模式每條指令都先送審查員，被拒絕不要重試，寫進回報交給派你的主代理；"
    "不要用 $(...)、反引號、$變數、> 寫檔，也不要用 ;、|、&& 串接指令。"
    "派你的那一輪結束後就不能再跑指令。"
)
# 同步派工時告訴主代理為什麼等做完才回
_NO_BOARD_WAIT = "因為這一輪沒有任務看板工具（mission_tools），這次等子代理做完才回。"
_COMMANDS_WAIT = "因為這個子代理能在專案裡跑指令（你這一輪結束就會被收掉），這次等它做完才回。"
_PROJECT_WRITE_WAIT = "因為這個子代理能改專案的檔（改的檔要列在這一回合），這次等它做完才回。"
# 背景派出的一律只能看（ADR-0341 修訂）；靈魂沒要只能看時，回覆寫明（禁令 59）
_BACKGROUND_READ_ONLY_NOTE = "這個子代理只能看（對話沒綁專案或專案解析不到），不會改任何檔案。"

# --------------------------------------------------------------------------- #
# 內部：子代理請求組裝與子 loop 執行
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class SubagentScope:
    """這個子代理碰得到什麼：派出時算一次，組裝與執行用同一份（ADR-0309）。

    ``project_commands``：能在專案裡跑指令（ADR-0333 的窄開關）；``parent_stream_id`` 是派它的
    那一輪的串流編號，派工工具一進入就記下。
    """

    project_id: str | None = None
    has_project: bool = False
    read_only: bool = False
    project_commands: bool = False
    parent_stream_id: str | None = None
    rules: ProjectRules | None = None  # 派它那一輪可以帶的專案規則（ADR-0363 PR 4）
    elsewhere: str | None = None  # 專案不能在 Touka 裡用的原因（ADR-0378）
    spend: TurnSpend | None = None  # 派出那一刻的帳：心跳每個脈衝換一本，輪到時可能已經換了


_NO_SCOPE = SubagentScope()


@dataclass(frozen=True)
class _TurnCommands:
    """派它的那一輪結束後要收掉的指令（ADR-0333）：子代理身分與那一輪的對話、串流編號。"""

    identity: AgentIdentity
    session_id: str
    stream_id: str

    def turn_over(self) -> bool:
        return not turn_active(self.session_id, self.stream_id)

    async def collect(self) -> None:
        await stop_agent_commands(self.identity, error=ParentTurnEndedError())


def _is_read_only(value: Any) -> bool:
    """沒給、null 或明確的 false 才算可寫；看不懂的值一律當只能看（往安全的方向錯）。"""
    return value is not None and value is not False


class SubagentCancelledError(Exception):
    """該停下了（原因見 ``_called_off``）；``partial`` 是已經收到的文字（ADR-0318）。"""

    _MESSAGE = "The subagent was stopped because its conversation was stopped."

    def __init__(self, partial: str = "") -> None:
        super().__init__(self._MESSAGE)
        self.partial = partial


class SubagentStoppedError(SubagentCancelledError):
    """等 SubagentStart hook 的期間使用者按了停止：不送模型（禁令 67 ⑦）；結果也是已取消。"""

    _MESSAGE = "The user stopped this run before the subagent started."


class SubagentTimeoutError(TimeoutError):
    """超過時限被中止；``partial`` 是已經收到的文字（ADR-0318），``seconds`` 是這一次的時限。"""

    def __init__(self, partial: str = "", seconds: float | None = None) -> None:
        self.seconds = _SUB_TIMEOUT_SECONDS if seconds is None else seconds
        super().__init__(f"The subagent was stopped after {self.seconds:g} seconds.")
        self.partial = partial


class SubagentCutOffError(Exception):
    """最後一次回覆寫到輸出上限被切斷；``partial`` 是已經收到的文字（ADR-0254 修訂）。"""

    def __init__(self, partial: str = "") -> None:
        super().__init__("The subagent's last reply was cut off at the output token limit.")
        self.partial = partial


class SubagentModelError(Exception):
    """子代理的模型呼叫失敗：只帶固定的種類與失敗前寫下的文字，不帶廠商原文（ADR-0318）。"""

    def __init__(self, error_type: Any, partial: str = "") -> None:
        known = isinstance(error_type, str) and error_type in KNOWN_ERROR_TYPES
        kind = error_type if known else "unknown"
        super().__init__(f"The subagent's model call failed ({kind}).")
        self.error_type = kind
        self.partial = partial


def _time_limit(base_ctx: Any, minutes: int | None = None) -> float:
    """這個子代理最多跑幾秒；``minutes`` 是派它的靈魂要的，只能更短.

    看這一輪是不是人開的，不看人現在還在不在：按了「我先離開」之後派的也一樣，停止鈕照樣管得到。
    """
    limit = _SUB_TIMEOUT_SECONDS
    if not attended_turn(base_ctx):
        limit = min(limit, UNATTENDED_SUBAGENT_TIMEOUT_SECONDS)
    return limit if minutes is None else min(limit, minutes * 60.0)


def _bad_time_limit(minutes: Any) -> str | None:
    """``time_limit_minutes`` 不是 1～60 的整數時回工具錯誤；單一派工沒有公開合約，兩個工具都用。"""
    if minutes is None or (type(minutes) is int and 1 <= minutes <= MAX_SUBAGENT_MINUTES):
        return None
    return tool_errors.build_tool_error(
        tool_errors.VALIDATION_ERROR,
        f"time_limit_minutes must be a whole number from 1 to {MAX_SUBAGENT_MINUTES}.",
        suggestion="給 1 到 60 的整數；不需要更短就不要帶這個參數。",
        param="time_limit_minutes",
    )


def _dispatch_situation(base_ctx: Any, parent_label: str, limit: float | None = None) -> str:
    """派工情境（ADR-0316 PR 2 補記）：誰派的、主代理那邊的情境、時限與工具輪。

    子代理自己一律沒人在場（``_mark_subagent_run``），說法和 ``<approval_context>`` 一致；
    模式由那個區塊說，這裡不重複。只讀父 ctx 的情境標記與常數，不讀設定檔。
    """
    if base_ctx.get("heartbeat_run"):
        parent_side = "主代理是心跳排程叫醒的，沒有人在場"
    elif is_human_present(base_ctx):
        parent_side = "主代理正在和人對話，但那個人看不到你"
    else:
        parent_side = "主代理這一輪沒有人在場"
    if base_ctx.get("enable_autonomy"):  # 心跳派生：工具輪有限（ADR-0146）
        rounds = f"有上限，沒另外設定時最多 {HEADLESS_FALLBACK_ROUNDS} 輪，用完要收尾"
    else:
        rounds = "照系統設定（預設不限）"
    return (
        "【派工情境】\n"
        f"- 派你的是 {single_line(parent_label)}；{parent_side}。\n"
        "- 你這裡沒有人能回答問題或核准；需要核准的動作寫進回報，交給派你的主代理。\n"
        f"- 時限約 {limit_minutes(limit or _time_limit(base_ctx))} 分鐘，超過就中止。"
        f"工具輪：{rounds}。\n"
        "- 只回文字、不再呼叫工具，就算做完。\n"
    )


def _subagent_user_prompt(
    goal: str, scope: SubagentScope = _NO_SCOPE, situation: str = ""
) -> str:
    """子代理的自包含任務指示（子代理看不到主對話上下文）。"""
    # 只能看的子代理只放一句：沒綁專案的寫「沒有專案、交回寫在回報裡」，取代一般那句
    without_project = _ELSEWHERE_NOTES.get(scope.elsewhere or "", NO_PROJECT_NOTE)
    read_only_note = READ_ONLY_NOTE if scope.has_project else without_project
    notes = [
        *([PROJECT_NOTE] if scope.has_project else []),
        *([PROJECT_WRITE_NOTE] if scope.has_project and not scope.read_only else []),
        *([read_only_note] if scope.read_only else []),
        *([COMMANDS_NOTE] if scope.project_commands else []),
    ]
    limits = "".join(f"{note}\n" for note in notes)
    return (
        "你是 Touka 的 in-process 子代理，負責完成以下單一任務。\n"
        "完成後請直接輸出最終結果全文（會原樣回傳給主代理），"
        "不要提問、不要等待後續指示。\n"
        f"{limits}\n"
        f"{situation}"
        f"【任務】\n{goal.strip()}\n\n"
        f"{REPORT_INSTRUCTION}"
    )


def _derive_context(base_ctx: Any) -> PipelineContext:
    """從父 ctx 衍生子 loop ctx（淺複製共享 client 連線，覆寫身分/會話欄位）。"""
    if isinstance(base_ctx, PipelineContext):
        return base_ctx.model_copy()
    return PipelineContext(**dict(base_ctx or {}))


def _mark_subagent_run(
    ctx: PipelineContext, base_ctx: Any, goal: str, scope: SubagentScope
) -> None:
    """子代理一律無人在場（U2c-2）。

    子 loop 只收文字、審批卡送不到人：要人核准的動作立刻拒絕或等人確認，不等 180 秒
    逾時。原意只帶父代理的人類原意；派工目標是代理人轉述，只留在 ctx、不進審查員的輸入
    （R-2c ③ #4）。
    """
    ctx["subagent_run"] = True
    ctx["dispatch_run"] = True
    ctx["subagent_goal"] = goal
    ctx["user_intent"] = subagent_intent(base_ctx.get("user_intent"))
    # 審查員的新標準只給有人在場的那一輪：子代理的 ctx 從父 ctx 複製，這個鍵（含原意）要清掉
    ctx[SENT_STATE_KEY] = None
    # 子代理碰不到使用者的電腦：不能跑程式（ADR-0353），也看不到檔案
    ctx[LOCAL_TURN_KEY] = ctx[LOCAL_TALK_KEY] = None
    # 專案只來自對話的綁定，不收模型填的值；工具清單（組裝）與權限判定（執行）都讀這裡
    ctx["project_id"] = scope.project_id
    # 子代理沒有自己的對話，查不到綁的專案：不寫的話工具會說沒有專案，和提示不一樣（ADR-0378）
    ctx[PARENT_REFUSAL] = scope.elsewhere if scope.elsewhere in _ELSEWHERE_NOTES else None
    ctx["subagent_read_only"] = scope.read_only
    ctx[PROJECT_RULES_KEY] = scope.rules.fresh() if scope.rules else None  # 不和父代理共用
    ctx[TURN_SKILLS_KEY] = None  # 同上：子代理整理時會清掉「給過哪些技能說明」（ADR-0389）
    # 窄開關（ADR-0333）：每次都覆寫，不從父 ctx 繼承；記帳身分只收真的身分物件
    parent_identity = base_ctx.get("identity")
    ctx[SUBAGENT_PROJECT_COMMANDS] = scope.project_commands
    ctx[PARENT_SESSION_ID] = base_ctx.get("session_id")
    ctx[PARENT_STREAM_ID] = scope.parent_stream_id
    ctx[PARENT_IDENTITY] = parent_identity if isinstance(parent_identity, AgentIdentity) else None
    # 「在場」（ADR-0366）：看派它那一輪的同一個時鐘，自己那一格清掉（不從父 ctx 繼承）
    ctx[PARENT_PRESENCE] = clock_for_subagent(base_ctx)
    ctx[TURN_PRESENCE] = None
    ctx[AWAY_PERMIT] = None  # 離開許可只給主對話（ADR-0374）；花費仍記同一本帳（下面的 TURN_SPEND）
    # 審查員擋下次數（ADR-0354）：算在派它那一輪（或那次沒人在場的執行）的子代理那一格，同一輪的
    # 子代理合算；父 ctx 還沒有就先建在父 ctx 上。自己的兩個鍵清掉，不從父 ctx 繼承
    ctx[PARENT_BREAKER_SCOPE] = breaker_scope_for(base_ctx, unattended_breakers)
    ctx[TURN_BREAKER_SCOPE] = None
    ctx[RUN_BREAKER_SCOPE] = None
    # 子代理不是網頁對話，失敗記號也從零開始：三種主代理派的子代理走同一條失敗路徑（ADR-0318）
    ctx["ui_authorized"] = False
    ctx["model_failed"] = False
    ctx["model_error_type"] = None
    ctx["final_stop_reason"] = None  # 主代理那份不帶過來，不然正常做完也像被切斷
    ctx[REVIEW_USAGE_CTX] = NO_REVIEW_USAGE  # 審查員花費從零算，不帶父代理那份（ADR-0342 PR C）
    ctx[TURN_SPEND] = scope.spend or turn_spend(base_ctx)  # 和派它的那一輪同一本帳（ADR-0372）
    # 主代理的看板不給子代理（子代理的任務已寫在派工情境裡；看板只由 ToolLayer 讀自己的身分注入）
    ctx["mission_awareness"] = None


def _subagent_request(model: str, content: str) -> AnthropicRequest:
    """子代理的請求：Claude 用規則表的預設輸出上限，但不算呼叫端明確給的值（ADR-0254 修訂）.

    和主代理沒給上限時一樣（官方的模型上限；認不出的名稱，例如靈魂、臨時身分，是 8,192）。
    ``convert_to_openai`` 只轉送明確給的 max_tokens，所以其他家照舊不帶上限（和評分卡的
    ``_scenario_request`` 同一個道理：值照設，不記進 fields_set）。
    """
    request = AnthropicRequest(model=model, messages=[{"role": "user", "content": content}])
    cap = claude_rules(model).default_max_output
    if cap:
        request.max_tokens = cap
        request.model_fields_set.discard("max_tokens")
    return request


async def _assemble_subagent_request(
    *,
    goal: str,
    sub_identity: AgentIdentity,
    base_ctx: Any,
    model: str | None,
    scope: SubagentScope = _NO_SCOPE,
    parent_label: str = "unknown",
    limit: float | None = None,
) -> AnthropicRequest:
    """跑真實 ProxyPipeline 為子代理組裝請求（ADR-0133 模式），後剝除遞迴能力。

    pipeline 依 ``sub_identity``（Subagent）注入相符的工具面與系統塊；組裝完成後
    （a）若指定 ``model`` 則強制之（不依賴未知臨時身分的 brain 解析），
    （b）剝除 ``_SUBAGENT_STRIPPED_TOOLS``——子代理不可再派子代理或群組（能力閘）。
    """
    from src.services.proxy_service import pipeline  # noqa: LOCAL_IMPORT_BAN

    # hook 的補充說明是資料，只進第一則訊息；審查員只看 user_intent（禁令 64 ③）
    started = await run_subagent_start_hooks(base_ctx, sub_identity)
    if started.stopped:
        raise SubagentStoppedError

    # 輸出上限：Claude 照規則表的預設（和主代理一樣），其他家不帶（見 _subagent_request）
    situation = _dispatch_situation(base_ctx, parent_label, limit)
    prompt = _subagent_user_prompt(goal, scope, situation)
    request = _subagent_request(
        (model or "").strip() or sub_identity.agent_id, prompt + started.text
    )
    # 專案自己的 AGENTS.md 放在系統提示，和主代理一樣（ADR-0363 PR 4）：檔案裡仿不出【任務】
    if scope.rules and (rules := await scope.rules.root_block()):
        request.system = wrap_block(PROJECT_CONTEXT, rules)

    ctx = _derive_context(base_ctx)
    ctx.identity = sub_identity
    ctx.agent_id = sub_identity.agent_id
    ctx.session_id = None
    parent_headers = base_ctx.get("headers") or {}
    ctx["headers"] = {k: v for k, v in parent_headers.items() if k not in _PARENT_TARGET_HEADERS}
    # H1（決策 3）：兩階段一致——組裝（Gate-1 廣告面）與執行（Gate-2）都採父 session
    # 的 auth_level（人類派工當下的 AuthSwitcher 選擇＝事先決定；子代理只繼承、不可
    # 自升）。原本此處硬編 "Manual" 造成廣告面與執行面用不同等級求值。
    ctx.auth_level = base_ctx.get("auth_level") or "Manual"
    ctx.request_id = f"assemble:{sub_identity.agent_id}"
    ctx["is_toukasoul"] = False
    ctx["enable_autonomy"] = False
    _mark_subagent_run(ctx, base_ctx, goal, scope)

    await pipeline.execute(request, ctx)

    if model:
        request.model = model
    request.tools = [
        t
        for t in (request.tools or [])
        if not (
            isinstance(t, dict)
            and (t.get("function", {}) or {}).get("name") in _SUBAGENT_STRIPPED_TOOLS
        )
    ]
    return request


async def _drain_text(
    stream: AsyncGenerator[str],
    parts: list[str] | None = None,
    notices: list[dict[str, Any]] | None = None,
) -> str:
    """抽乾子 loop SSE 串流，累積文字 delta（OpenAI／Anthropic 雙形，仿 group.py）。

    呼叫端傳入 ``parts`` 時，逾時或失敗也拿得到已經收到的片段（ADR-0318）；傳入 ``notices`` 時
    收下拒答、安全過濾、工具幻覺這三種小提示（ADR-0323）。
    """
    parts = [] if parts is None else parts
    async with contextlib.aclosing(stream):
        async for chunk in stream:
            if not isinstance(chunk, str) or not chunk.startswith("data: "):
                continue
            data_str = chunk[6:].strip()
            if not data_str or data_str == "[DONE]":
                continue
            try:
                data = json.loads(data_str)
            except (json.JSONDecodeError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            if data.get("type") == TURN_NOTICE_EVENT:
                if notices is not None and data.get("kind") in _SUBAGENT_NOTICE_KINDS:
                    notices.append(data)
                continue
            text_delta = ""
            choices = data.get("choices")
            if isinstance(choices, list) and choices:
                text_delta = (choices[0].get("delta") or {}).get("content") or ""
            elif data.get("type") == "content_block_delta":
                text_delta = (data.get("delta") or {}).get("text") or ""
            if text_delta:
                parts.append(text_delta)
    return "".join(parts).strip()


def _requester(base_ctx: Any) -> AgentIdentity | None:
    """送出這一輪的身分（無痕的子代理只給他看）；沒有或不是身分物件回 None。"""
    requester = base_ctx.get("ui_requester")
    return requester if isinstance(requester, AgentIdentity) else None


async def _recorded(
    stream: AsyncGenerator[str], steps: ToolStepCollector
) -> AsyncGenerator[str]:
    """子代理的串流原樣往下傳，順手記下工具步驟（只給畫面看，ADR-0359）；記不下來不影響子代理。"""
    async with contextlib.aclosing(stream):
        async for chunk in stream:
            if isinstance(chunk, str):
                try:
                    steps.feed_sse(chunk)
                except Exception:  # 例如參數巢狀太深
                    logger.warning("A sub-agent's step could not be recorded", exc_info=True)
            yield chunk


async def _run_subagent(
    *,
    goal: str,
    parent_identity: AgentIdentity | None,
    parent_request_id: str,
    base_ctx: Any,
    model: str | None,
    read_only: bool = False,
    label: str = _UNNAMED_LABEL,
    notices: list[dict[str, Any]] | None = None,
    parent_stream_id: str | None = None,
    call_id: str | None = None,
    steps: ToolStepCollector | None = None,
    minutes: int | None = None,
    token: str = "",
    called_off: Callable[[], bool] | None = None,
) -> str:
    """排到名額後跑一個子代理，回傳最終文字產出（``notices`` 收拒答等小提示）；三條派工路都經這裡。

    從派出到結束登記在 ``subagent_registry``（排隊中與在跑分得出來）。排隊不算時限；沒輪到就停的不叫
    模型、不發 hook、不記統計：被叫停丟 ``SubagentCancelledError``，沒有人在場的排到期限
    丟 ``NotStartedInTimeError``。跑起來之後的例外見 ``_run_in_slot``。``call_id`` 是派它的那一步的
    工具編號，畫面用它對上那張卡（ADR-0342）；``token`` 是背景派出的讀結果憑證。``called_off`` 是
    派工工具一進入就記下的 ``_stop_check``。
    """
    parent_label = parent_identity.agent_id if parent_identity else "unknown"
    called_off = called_off or _stop_check(base_ctx, parent_identity)
    limit = _time_limit(base_ctx, minutes)
    spend = turn_spend(base_ctx)
    key = subagent_registry.add(
        RunningSubagent(
            label,
            parent_label,
            base_ctx.get("session_id"),
            get_current_epoch(),
            call_id=call_id,
            goal=goal[:GOAL_KEEP_CHARS],
            incognito=bool(base_ctx.get("incognito")),
            requester=_requester(base_ctx),
            waiting=True,
            token=token,
        )
    )
    try:
        async with subagent_slots.hold(
            _slot_key(base_ctx, parent_label),
            stopped=called_off,
            wait_at_most=None if attended_turn(base_ctx) else UNATTENDED_QUEUE_SECONDS,
        ):
            subagent_registry.start(key, get_current_epoch(), limit)
            return await _run_in_slot(
                goal=goal,
                parent_identity=parent_identity,
                parent_request_id=parent_request_id,
                base_ctx=base_ctx,
                model=model,
                read_only=read_only,
                label=label,
                notices=notices,
                parent_stream_id=parent_stream_id,
                steps=steps,
                limit=limit,
                called_off=called_off,
                spend=spend,
            )
    except StoppedInQueueError:
        raise SubagentCancelledError from None
    finally:
        subagent_registry.finish(key)


def _slot_key(base_ctx: Any, parent_label: str) -> tuple[str, ...]:
    """名額算在哪一段對話；沒有對話的算在派它的靈魂.

    無痕的對話編號是請求自己帶的、沒有核對過，所以再加上送出的人：帶別人的編號占不到那段對話的名額。
    """
    session_id = base_ctx.get("session_id")
    if not session_id:
        return ("soul", parent_label.casefold())
    if base_ctx.get("incognito"):
        requester = _requester(base_ctx)
        return ("incognito", str(session_id), requester.agent_id if requester else "")
    return ("session", str(session_id))


def _stop_check(base_ctx: Any, parent: AgentIdentity | None) -> Callable[[], bool]:
    """``_called_off``，代數記在這一刻：派工工具第一個 await 之前就取，一批共用一份.

    輪到才記的話，等的時候重置完了，後面的會當成重置之後才派的，照樣開始。
    """
    since = destructive_ops.generation(parent) if parent else None
    return functools.partial(_called_off, base_ctx, parent, since)


def _called_off(base_ctx: Any, parent: AgentIdentity | None, since: int | None) -> bool:
    """這個子代理該不該停下（排隊中與執行中看同一個）.

    派它的那段對話被按了停止（刪對話也算一次）、開那一輪的人或做事的靈魂失去存取、或派它的靈魂在它
    派出（代數 ``since``，已經在重置時是 None）之後被重置、刪除、清除。
    """
    return (
        stopped_since_start(base_ctx)
        or running_commands.lost_since(turn_scopes(base_ctx), base_ctx.get(TURN_MARK_KEY))
        or (parent is not None and (since is None or destructive_ops.disturbed(parent, since)))
    )


async def _run_in_slot(
    *,
    goal: str,
    parent_identity: AgentIdentity | None,
    parent_request_id: str,
    base_ctx: Any,
    model: str | None,
    read_only: bool,
    label: str,
    notices: list[dict[str, Any]] | None,
    parent_stream_id: str | None,
    steps: ToolStepCollector | None,
    limit: float,
    called_off: Callable[[], bool],
    spend: TurnSpend,
) -> str:
    """輪到之後：開一個 in-process 子 ReAct loop 跑到完成。

    時限 ``limit`` 包住整段（SubagentStart hook、組裝、模型）。超過時丟 ``SubagentTimeoutError``、
    模型失敗丟 ``SubagentModelError``、中途被叫停丟 ``SubagentCancelledError``，都帶著已經收到的
    文字，SubagentStop hook 也拿到它（ADR-0318）。結束時（做完或沒做完）它開的指令行程一起收掉
    （ADR-0333）。``parent_stream_id`` 是派它的那一輪的串流編號（派工工具一進入就記下）；能在專案裡
    跑指令時，那一輪結束後一直收它的指令。``steps`` 收它的工具步驟。
    """
    seq = next(_SUB_SEQ)
    sub_identity = AgentIdentity.for_role(
        agent_id=f"{_SUB_PREFIX}{uuid.uuid4().hex[:8]}__", role=SUBAGENT_ROLE
    )
    sub_request_id = f"{parent_request_id}:sub{seq}"
    parent_label = parent_identity.agent_id if parent_identity else "unknown"
    # 沒指定、執行器也沒注入模型（父這一輪 context 沒有模型）時才用父代理的大腦（ADR-0245 修補；
    # 3b-U4b-2 起各路由都寫 ctx model）；只取模型名，不帶父靈魂的人設與家對話
    if not model and parent_identity is not None:
        brain = get_active_brain(parent_identity)  # 和 SoulLayer 同一個入口（ADR-0250 A5）
        model = model_manager.request_model_name(brain) if brain else None
    logger.info(
        "in-process subagent start: %s (parent=%s, request_id=%s)",
        sub_identity.agent_id,
        parent_label,
        sub_request_id,
    )

    parts: list[str] = []
    reply = ""
    deadline = asyncio.timeout(limit)
    incognito = bool(base_ctx.get("incognito"))
    try:
        await asyncio.to_thread(
            _note_origin, sub_identity, parent_label, label, goal, incognito=incognito
        )
        async with deadline:
            scope = await _subagent_scope(base_ctx, sub_identity, read_only, parent_stream_id)
            scope = replace(scope, spend=spend)
            if notices is not None and subagent_writes_held(base_ctx, read_only=scope.read_only):
                notices.append({"kind": NOTICE_MANUAL_WRITES})
            reply = await _unless_parent_stops(
                _assemble_and_run(
                    goal=goal,
                    sub_identity=sub_identity,
                    sub_request_id=sub_request_id,
                    base_ctx=base_ctx,
                    model=model,
                    scope=scope,
                    parent_label=parent_label,
                    parts=parts,
                    notices=notices,
                    steps=steps,
                    limit=limit,
                ),
                called_off,
                _turn_commands(sub_identity, base_ctx, scope),
            )
    except TimeoutError as exc:
        if not deadline.expired():  # 子代理裡別的逾時照原樣往外
            raise
        reply = "".join(parts).strip()
        raise SubagentTimeoutError(reply, limit) from exc
    except SubagentCancelledError as exc:
        exc.partial = "".join(parts).strip()
        reply = exc.partial
        raise
    except (SubagentModelError, SubagentCutOffError) as exc:
        reply = exc.partial
        raise
    finally:
        # 不論做完沒有，它的指令（含背景、待審）一起收掉：子代理身分之後不再用（ADR-0318、0333）
        spawn_logged(stop_agent_commands(sub_identity), name="subagent-stop-commands")
        notify_subagent_stop(base_ctx, sub_identity, reply)
    return reply


def _note_origin(
    sub_identity: AgentIdentity, parent: str, label: str, goal: str, *, incognito: bool
) -> None:
    """在子代理的統計資料夾記下誰派的、做什麼，給統計頁（ADR-0342）；無痕只記誰派的與時間.

    建不出來或寫不進去都只記一行，子代理照跑。
    """
    try:
        origin = SubagentOrigin(
            parent_agent_id=parent,
            label=None if incognito else label[:ORIGIN_LABEL_CHARS],
            goal=None if incognito else goal[:ORIGIN_GOAL_CHARS],
            started_at=get_current_epoch_ms(),
            incognito=incognito,
        )
        path = Path(resource_manager.get_stats_path(sub_identity)) / ORIGIN_FILE
        resource_manager.write_json(path, origin.model_dump(exclude_defaults=True))
    except Exception:
        logger.warning("Could not record who dispatched %s", sub_identity.agent_id, exc_info=True)


def _label_of(task_id: object, fallback: str = _UNNAMED_LABEL) -> str:
    """子代理的代號一律是文字：模型可能把 task_id 填成數字（工具參數不驗型別）.

    前後空白拿掉，只有空白的當成沒給（畫面上的卡片也這樣寫）。
    """
    return (str(task_id).strip() if task_id else "") or fallback


async def _subagent_scope(
    base_ctx: Any, identity: AgentIdentity | None, read_only: bool, parent_stream_id: str | None
) -> SubagentScope:
    """派出時算一次這個子代理碰得到什麼（ADR-0309、ADR-0333）。"""
    project_id = await session_project_id(base_ctx, base_ctx.get("session_id"))
    # 對話的 project_id 可能只是佔位值（心跳建的家是 "default"）：解析得到路徑才算有專案
    root = await resource_manager.get_project_path(project_id, identity) if project_id else None
    found = (project_id, root)
    elsewhere = await project_refusal(
        base_ctx, base_ctx.get("session_id"), found=found, caller=identity
    )
    usable_id, root = found if elsewhere is None else (None, None)
    # 沒綁專案（路徑解析不到，含佔位值與一時讀不到）一律只能看：寫的檔只會落在子代理自己的
    # 臨時身分，靈魂和使用者都看不到（第 144 項甲，ADR-0309 修訂）；先算好再判斷能不能跑指令
    read_only = read_only or not root
    # 專用空間裡被拒的形狀（路上有連結、第二層以下…）不打開：每條指令都會被拒
    usable = bool(root) and structural_scope(Path(root), configured_projects_root()).kind == "ok"
    commands = subagent_project_commands(
        base_ctx,
        dedicated=usable,
        read_only=read_only,
        stream_id=parent_stream_id,
        now=get_current_epoch(),
    )
    rules = base_ctx.get(PROJECT_RULES_KEY)
    same = bool(root) and isinstance(rules, ProjectRules) and rules.project_id == project_id
    return SubagentScope(
        usable_id,
        bool(root),
        read_only,
        commands,
        parent_stream_id,
        rules if same else None,
        elsewhere=elsewhere,
    )


def _turn_commands(
    sub_identity: AgentIdentity, base_ctx: Any, scope: SubagentScope
) -> _TurnCommands | None:
    """能在專案裡跑指令的子代理才要監看派它的那一輪（ADR-0333）。"""
    session_id = base_ctx.get("session_id")
    if not (scope.project_commands and session_id and scope.parent_stream_id):
        return None
    return _TurnCommands(sub_identity, str(session_id), scope.parent_stream_id)


async def _assemble_and_run(
    *,
    goal: str,
    sub_identity: AgentIdentity,
    sub_request_id: str,
    base_ctx: Any,
    model: str | None,
    scope: SubagentScope,
    parent_label: str,
    parts: list[str],
    notices: list[dict[str, Any]] | None = None,
    steps: ToolStepCollector | None = None,
    limit: float | None = None,
) -> str:
    """組裝（含 SubagentStart hook）、執行；``parts`` 收已經收到的文字。"""
    request = await _assemble_subagent_request(
        goal=goal,
        sub_identity=sub_identity,
        base_ctx=base_ctx,
        model=model,
        scope=scope,
        parent_label=parent_label,
        limit=limit,
    )
    return await _run_assembled(
        request, sub_identity, sub_request_id, base_ctx, goal, scope, parts, notices, steps
    )


async def _unless_parent_stops(
    work: Coroutine[Any, Any, str],
    called_off: Callable[[], bool],
    turn: _TurnCommands | None = None,
) -> str:
    """子代理在自己的 task 裡跑，旁邊有停止監看（ADR-0318）。

    該停下時（``_called_off``）只取消子代理的 task，丟一般例外
    ``SubagentCancelledError``：主代理的工具 task 不被取消，照常收到「已取消」。主代理這一輪自己被
    取消時，取消照樣往外傳（等待中的子代理 task 一起被取消）。``turn`` 不是 None 時，派它的那一輪
    結束後監看一直收它的指令（ADR-0333）。
    """
    task = asyncio.create_task(work)
    stopped = asyncio.Event()
    watch = spawn_logged(
        _cancel_when_parent_stops(called_off, task, stopped, turn), name="subagent-stop-watch"
    )
    try:
        return await task
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if stopped.is_set() and (current is None or current.cancelling() == 0):
            raise SubagentCancelledError from None
        raise
    finally:
        watch.cancel()


async def _cancel_when_parent_stops(
    called_off: Callable[[], bool],
    task: asyncio.Task,
    stopped: asyncio.Event,
    turn: _TurnCommands | None = None,
) -> None:
    """停止只有累計次數、沒有事件，所以每 ``STOP_CHECK_SECONDS`` 看一次。

    ``turn``：派它的那一輪結束後，每次都收一次它的指令（政策檢查之後、等審查員期間才開的也收得到），
    子代理本身不取消，還能把報告寫完（ADR-0333）。
    """
    while not task.done():
        if called_off():
            stopped.set()
            task.cancel()
            return
        if turn is not None and turn.turn_over():
            try:
                await turn.collect()
            except Exception:  # 這次沒收到下次再收；監看不能停（停止鈕也靠它）
                logger.exception("Collecting a sub-agent's commands after its turn failed")
        await asyncio.sleep(STOP_CHECK_SECONDS)


async def _run_assembled(
    request: AnthropicRequest,
    sub_identity: AgentIdentity,
    sub_request_id: str,
    base_ctx: Any,
    goal: str,
    scope: SubagentScope,
    parts: list[str],
    notices: list[dict[str, Any]] | None = None,
    steps: ToolStepCollector | None = None,
) -> str:
    """跑組裝好的子代理請求，回傳最終文字；模型失敗時丟 ``SubagentModelError``。"""
    ctx = _derive_context(base_ctx)
    ctx.session_id = None
    # 執行 ctx 不經 ToolLayer：父代理是無痕就一律 Manual（與組裝一致，ADR-0246）
    ctx.auth_level = enforce_incognito_manual(ctx.auth_level, incognito=ctx.incognito)
    ctx.request_id = sub_request_id
    ctx["is_toukasoul"] = False
    # ADR-0146：headless 標記沿父鏈繼承——heartbeat 派生的子代理同屬無人 run，
    # 工具輪一律有限（保底 50）；互動派生的子代理維持互動語意（預設不限）。
    # 子代理仍不扣每日配額（配額只在 heartbeat pulse 派發時計一次）。
    ctx["enable_autonomy"] = bool(base_ctx.get("enable_autonomy"))
    ctx["pulse_rounds"] = None
    _mark_subagent_run(ctx, base_ctx, goal, scope)
    # 子代理只用自己組裝出的清單（已剝除派工工具），不沿用父代理的
    ctx.advertised_tools = AdvertisedTools.from_schemas(request.tools)

    stream = await get_stream_generator(
        request.model,
        request,
        sub_identity,
        sub_request_id,
        get_current_epoch(),
        ctx,
    )
    text = await _drain_text(_recorded(stream, steps) if steps else stream, parts, notices)
    stop = ctx.get("final_stop_reason")
    failed = bool(ctx.get("model_failed")) or stop == "max_tokens" or not text
    logger.info(
        "in-process subagent end: %s (request_id=%s, stop=%s, status=%s, text_chars=%d)",
        sub_identity.agent_id, sub_request_id, stop, "FAILED" if failed else "DONE", len(text),
    )  # fmt: skip
    if ctx.get("model_failed"):
        raise SubagentModelError(ctx.get("model_error_type"), text)
    if stop == "max_tokens":
        raise SubagentCutOffError(text)
    return text


def _keep_tail(text: str) -> str:
    """太長時保留結尾：子代理的結論寫在最後（ADR-0318）。"""
    if len(text) <= _RESULT_SUMMARY_MAX:
        return text
    return OMITTED_HEAD_NOTE + text[-_RESULT_SUMMARY_MAX:].lstrip()


def _notice_notes(notices: Sequence[dict[str, Any]]) -> list[str]:
    """拒答、安全過濾、工具幻覺小提示與 Manual 寫入提醒換成固定說法；重複的只留一句。"""
    notes: list[str] = []
    for notice in notices:
        kind, params = notice.get("kind"), notice.get("params")
        params = params if isinstance(params, dict) else {}
        if kind == NOTICE_REFUSAL:
            detail = single_line(str(params.get("detail") or "")).strip()
            notes.append(f"{SUBAGENT_REFUSED}：「{detail}」" if detail else SUBAGENT_REFUSED)
        elif kind == NOTICE_SAFETY:
            notes.append(SUBAGENT_SAFETY_BLOCKED)
        elif kind == NOTICE_TOOL_HALLUCINATION:
            tools = single_line(str(params.get("tools") or "?"))
            notes.append(SUBAGENT_TOOL_HALLUCINATION.format(tools=tools))
        elif kind == NOTICE_MANUAL_WRITES:
            notes.append(SUBAGENT_MANUAL_WRITES)
    return list(dict.fromkeys(notes))


def _result_from_text(
    text: str, label: str, notices: Sequence[dict[str, Any]] = ()
) -> dict[str, Any]:
    """把子代理最終文字（含 Phase 2 回報塊）收斂成結構化結果 payload（DONE）。

    傳輸層 status（子 loop 是否跑完）與自我宣稱層 report_status 分開承載。拒答等小提示：沒有文字時
    寫成結果，有文字時放 ``system_notes``（不混進子代理自己的話；ADR-0323）。一個字都沒有時是
    FAILED（ADR-0254 2026-12-10 修訂）。
    """
    report = parse_subagent_report(text)
    summary = _keep_tail(report.summary)
    notes = _notice_notes(notices)
    done = bool(text.strip())
    payload: dict[str, Any] = {
        "task_id": label,
        "status": "DONE" if done else "FAILED",
        "result_summary": summary or "；".join(notes) or (_NO_TEXT if done else SUBAGENT_NO_TEXT),
        "report_status": report.status,
        "claims": report.claims,
        "artifact_refs": report.artifact_refs,
        "confidence": report.confidence,
        "structured": report.structured,
    }
    if summary and notes:
        payload["system_notes"] = notes
    return payload


def _partial_of(exc: BaseException) -> str:
    """沒做完的子代理已經寫下的文字；標準函式庫的例外也有 ``partial``，但那是 bytes，不算。"""
    partial = getattr(exc, "partial", "")
    return partial if isinstance(partial, str) else ""


def _failure_reason(exc: BaseException) -> str:
    """子代理沒做完的原因：逾時與模型錯誤用固定說法，其他例外是遮罩後的例外摘要。"""
    if isinstance(exc, SubagentTimeoutError):
        return f"逾時：超過約 {limit_minutes(exc.seconds)} 分鐘沒做完，已中止。"
    if isinstance(exc, NotStartedInTimeError):
        waited = limit_minutes(UNATTENDED_QUEUE_SECONDS)
        return f"失敗：同時跑的子代理滿了，排了約 {waited} 分鐘還沒輪到，沒有開始。"
    if isinstance(exc, SubagentModelError):
        if exc.error_type == TURN_SPEND_CAP:  # 寫明是哪一輪：不讓模型以為是現在這一輪滿了
            return "派它的那一輪花費到了上限，子代理跟著停下，沒有做完。"
        return f"模型錯誤（{exc.error_type}）：子代理沒有做完。"
    if isinstance(exc, SubagentCutOffError):
        return SUBAGENT_CUT_OFF
    if isinstance(exc, SubagentCancelledError):
        return (
            "已取消：這段對話被按了停止（也可能是對話被刪、靈魂被重置，"
            "或開這一輪的人失去存取），子代理跟著停下。"
        )
    return sanitize_error_text(f"{type(exc).__name__}: {exc}")


def _partial_text(exc: BaseException) -> str:
    """沒做完的子代理已經寫下的文字（不含回報塊）；其他例外沒有。"""
    return parse_subagent_report(_partial_of(exc)).summary


def _reason_and_partial(reason: str, partial: str) -> str:
    return f"{reason}\n{_PARTIAL_HEADER}\n{partial}" if partial else reason


def _result_from_error(exc: BaseException, label: str) -> dict[str, Any]:
    """子代理沒做完的結構化結果（FAILED，被停的是 CANCELLED），附上已做到的部分（ADR-0318）。"""
    return {
        "task_id": label,
        "status": "CANCELLED" if isinstance(exc, SubagentCancelledError) else "FAILED",
        "result_summary": _reason_and_partial(_failure_reason(exc), _keep_tail(_partial_text(exc))),
    }


@dataclass(frozen=True)
class _Settled:
    """跑完的子代理：交回的結果、它寫下的全文（不含回報塊）、畫面看的完整輸出、步驟的紀錄。"""

    payload: dict[str, Any]
    full: str
    shown: str
    run: SubagentRun | None


async def _settle(
    work: Callable[..., Awaitable[str]],
    *,
    label: str,
    parent_identity: AgentIdentity | None,
    base_ctx: Any,
    call_id: str | None,
    log: tuple[str, *tuple[Any, ...]],
) -> _Settled:
    """跑一個子代理到底，收成結構化結果；沒做完也是（``log`` 是失敗時的記錄）。步驟另外記下.

    ``work`` 是填好目標、模型等參數的 ``_run_subagent``；其餘參數這裡和紀錄用同一份。
    """
    notices: list[dict[str, Any]] = []
    run = open_run(
        base_ctx.get("session_id"),
        call_id,
        parent_agent_id=parent_identity.agent_id if parent_identity else "unknown",
        label=label,
        incognito=bool(base_ctx.get("incognito")),
        requester=_requester(base_ctx),
        records=records_for_run(base_ctx, call_id),
    )
    try:
        text = await work(
            label=label,
            parent_identity=parent_identity,
            base_ctx=base_ctx,
            call_id=call_id,
            notices=notices,
            steps=run.steps if run else None,
        )
        payload = _result_from_text(text, label, notices)
        full = parse_subagent_report(text).summary
        return _Settled(payload, full, full or payload["result_summary"], run)
    except asyncio.CancelledError:
        abandon_run(run)
        raise
    except Exception as exc:
        _log_failure(exc, *log)
        partial = _partial_text(exc)
        shown = _reason_and_partial(_failure_reason(exc), partial)
        return _Settled(_result_from_error(exc, label), partial, shown, run)


async def _put_away(
    done: _Settled, parent_identity: AgentIdentity | None, base_ctx: Any
) -> dict[str, Any]:
    """交回之前存好（ADR-0359）：步驟與完整輸出給畫面，結果欄放不下的全文給靈魂；存不了照樣交回。"""
    await finish_run(done.run, _outcome(done.payload), done.shown)
    if parent_identity is None or len(done.full) <= _RESULT_SUMMARY_MAX:
        return done.payload
    try:
        output_id = await save_output(
            parent_identity, done.full, incognito=bool(base_ctx.get("incognito"))
        )
    except Exception:
        logger.warning("A sub-agent's full output could not be saved", exc_info=True)
        return done.payload
    details = {"output_id": output_id, "total_chars": len(done.full), "note": _FULL_OUTPUT_NOTE}
    return {**done.payload, "full_output": details}


def _list_for_next_turn(
    payload: dict[str, Any], parent_identity: AgentIdentity | None, base_ctx: Any, token: str = ""
) -> None:
    """下一輪列在「最近結束」：背景的附讀結果的憑證；其他的只列另存了全文的，附讀取編號.

    沒有對話（IDE）分不出是哪個視窗，同「還在跑」不列；無痕不留痕。
    """
    output_id = (payload.get("full_output") or {}).get("output_id", "")
    session_id = base_ctx.get("session_id")
    if not session_id or base_ctx.get("incognito") or not (token or output_id):
        return
    subagent_registry.record_finished(
        FinishedSubagent(
            label=payload["task_id"],
            parent_agent_id=parent_identity.agent_id if parent_identity else "unknown",
            session_id=session_id,
            finished_at=get_current_epoch(),
            outcome=_outcome(payload),
            token=token,
            output_id=output_id,
        )
    )


def _listed_outputs(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """群組：讀取編號從各個結果搬到最前面的清單；整份太長時系統切掉的是中間，編號不能留在那裡。"""
    return [
        {"result": number, "task_id": result["task_id"], **result.pop("full_output")}
        for number, result in enumerate(results, start=1)
        if "full_output" in result
    ]


def _outcome(payload: dict[str, Any]) -> SubagentOutcome:
    """``_OUTCOME_WORDS`` 的鍵：被停算 cancelled；沒跑完或自評失敗算 failed，回報 done 才 done。"""
    if payload.get("status") == "CANCELLED":
        return "cancelled"
    if payload.get("status") != "DONE" or payload.get("report_status") == "failed":
        return "failed"
    return "done" if payload.get("report_status") == "done" else "partial"


async def _run_and_deliver(
    *,
    token: str,
    goal: str,
    parent_identity: AgentIdentity | None,
    parent_request_id: str,
    base_ctx: Any,
    model: str | None,
    task_id: str | None,
    read_only: bool = False,
    parent_stream_id: str | None = None,
    call_id: str | None = None,
    minutes: int | None = None,
    called_off: Callable[[], bool] | None = None,
) -> None:
    """背景執行子 loop，無論成敗一律 deliver（in-process 直呼，等待者絕不空等）。

    Phase 4（需求 3）：deliver 後**雙寫耐久落盤**（requester vault），使結果跨重啟
    仍可重讀——記憶體 Event 重啟即失、但結果不失（``await_dispatch_result`` 耐久優先）。
    """
    label = _label_of(task_id)
    # 整個背景 task 被取消（例如 Touka 關機）時交回的：還沒做完是「已取消」，做完了就是結果
    payload = {"task_id": label, "status": "CANCELLED", "result_summary": _SHUTDOWN_NOTE}
    try:
        done = await _settle(
            functools.partial(
                _run_subagent,
                goal=goal,
                parent_request_id=parent_request_id,
                model=model,
                read_only=read_only,
                parent_stream_id=parent_stream_id,
                minutes=minutes,
                token=token,
                called_off=called_off,
            ),
            label=label,
            parent_identity=parent_identity,
            base_ctx=base_ctx,
            call_id=call_id,
            log=("in-process subagent (token=%s…)", token[:8]),
        )
        payload = done.payload
        payload = await _put_away(done, parent_identity, base_ctx)
    except asyncio.CancelledError:
        _deliver(token, parent_identity, payload)  # 等的一方不空等（ADR-0318）
        raise
    _list_for_next_turn(payload, parent_identity, base_ctx, token)
    _deliver(token, parent_identity, payload)


def _log_failure(exc: Exception, what: str, *args: Any) -> None:
    """被停是使用者的決定，只記一行；其他失敗留完整追蹤。"""
    if isinstance(exc, SubagentCancelledError):
        logger.info(what + " stopped with its conversation", *args)
    elif isinstance(exc, NotStartedInTimeError):
        logger.info(what + " did not get a free slot in time", *args)
    elif isinstance(exc, SubagentCutOffError):  # 結束紀錄已記下停止原因，不印追蹤
        logger.info(what + " was cut off at the output limit", *args)
    else:
        logger.exception(what + " failed", *args)


def _deliver(token: str, parent_identity: AgentIdentity | None, payload: dict[str, Any]) -> None:
    get_callback_store().deliver_result(token, payload)
    _persist_durable(parent_identity, token, payload)


def _persist_durable(
    parent_identity: AgentIdentity | None, token: str, payload: dict[str, Any]
) -> None:
    """耐久落盤（best-effort）：身分缺失或落盤失敗都不得中斷交付主流程。"""
    if parent_identity is None:
        return
    try:
        from src.services.subagent_results import persist_result  # noqa: LOCAL_IMPORT_BAN

        persist_result(parent_identity, token, payload)
    except Exception:  # noqa: BLE001 — 耐久是韌性加值，失敗不得沉掉已交付的結果
        logger.warning("durable dispatch-result persist failed (token=%s…)", token[:8])


# --------------------------------------------------------------------------- #
# Phase 4：多 subagent 並行 fan-out orchestrator（需求 1 完整）
# --------------------------------------------------------------------------- #


async def run_subagent_group(
    *,
    subtasks: list[dict[str, Any]],
    parent_identity: AgentIdentity | None,
    parent_request_id: str,
    base_ctx: Any,
    model: str | None,
    concurrency: int = _DEFAULT_GROUP_CONCURRENCY,
    parent_stream_id: str | None = None,
    call_id: str | None = None,
) -> list[dict[str, Any]]:
    """同時派多個 in-process 子代理、並發上限內各跑各的、匯總結構化結果.

    並發以 ``asyncio.Semaphore`` 封頂（輪到的再去排全系統的名額）；單一子代理崩潰不沉全組
    （其結果標 FAILED）。重用 Phase 1 ``_run_subagent``＋Phase 2 回報解析。每個子代理的工具編號是
    ``<call_id>#<序號>``（從 1 起），畫面用它對上群組卡裡那一項。
    """
    sem = asyncio.Semaphore(max(1, concurrency))
    called_off = _stop_check(base_ctx, parent_identity)

    async def _one(index: int, spec: dict[str, Any]) -> dict[str, Any]:
        label = _label_of(spec.get("task_id"), f"sub{index + 1}")
        async with sem:
            done = await _settle(  # 一子失敗不沉全組
                functools.partial(
                    _run_subagent,
                    goal=str(spec.get("goal", "")),
                    parent_request_id=f"{parent_request_id}:grp{index + 1}",
                    model=(spec.get("sub_model") or "").strip() or model,
                    read_only=_is_read_only(spec.get("read_only")),
                    parent_stream_id=parent_stream_id,
                    minutes=spec.get("time_limit_minutes"),
                    called_off=called_off,
                ),
                label=label,
                parent_identity=parent_identity,
                base_ctx=base_ctx,
                call_id=f"{call_id}#{index + 1}" if call_id else None,
                log=("group subagent '%s'", label),
            )
        payload = await _put_away(done, parent_identity, base_ctx)
        _list_for_next_turn(payload, parent_identity, base_ctx)
        return payload

    return await asyncio.gather(*(_one(i, spec) for i, spec in enumerate(subtasks)))


def _can_await_later(ctx: Any) -> bool:
    """這一輪列了 mission_tools 才收得到憑證；沒有工具清單（除錯執行器、舊測試）照舊回憑證。"""
    advertised = ctx.get("advertised_tools")
    if not isinstance(advertised, AdvertisedTools):
        return True
    return "mission_tools" in advertised.native


async def _wait_reason(
    ctx: Any, identity: AgentIdentity | None, read_only: bool, stream_id: str | None
) -> str | None:
    """要等子代理做完的原因；只能看的回 None（可以背景跑）。

    能跑指令的：先回憑證的話，那一輪一結束指令就被收掉（ADR-0333）。能改專案的：那一輪結束後才改
    的檔不在任何回合卡片上（ADR-0341 修訂）；Manual 下它的寫入其實會被拒，照樣等，不在派出時猜政策。
    """
    if read_only:
        return None  # 不必查專案
    scope = await _subagent_scope(ctx, identity, read_only, stream_id)
    if scope.project_commands:
        return _COMMANDS_WAIT
    return None if scope.read_only else _PROJECT_WRITE_WAIT


async def _dispatch_and_wait(
    *,
    goal: str,
    identity: AgentIdentity | None,
    request_id: str,
    base_ctx: Any,
    model: str | None,
    task_id: str | None,
    read_only: bool,
    parent_stream_id: str | None = None,
    why: str = _NO_BOARD_WAIT,
    call_id: str | None = None,
    minutes: int | None = None,
    called_off: Callable[[], bool] | None = None,
) -> str:
    """沒有看板工具、或子代理能跑指令、能改專案時：等它做完，直接把結果放進工具回覆（ADR-0316、ADR-0333、ADR-0341）。

    和 ``run_subagent_group`` 同一條路（同一個 ``_run_subagent``）；不產生憑證、不寫耐久結果。
    """
    label = _label_of(task_id)
    # 和非同步分支一樣，失敗也交回結構化結果（FAILED）
    done = await _settle(
        functools.partial(
            _run_subagent,
            goal=goal,
            parent_request_id=str(request_id or "req"),
            model=model,
            read_only=read_only,
            parent_stream_id=parent_stream_id,
            minutes=minutes,
            called_off=called_off,
        ),
        label=label,
        parent_identity=identity,
        base_ctx=base_ctx,
        call_id=call_id,
        log=("in-process subagent (sync dispatch)",),
    )
    payload = await _put_away(done, identity, base_ctx)
    _list_for_next_turn(payload, identity, base_ctx)
    return tool_errors.build_tool_success(
        f"子代理（{label}）已結束：{_OUTCOME_WORDS[_outcome(payload)]}。{why}",
        result=payload,
        dispatch_mode="in-process-sync",
    )


# --------------------------------------------------------------------------- #
# 工具本體
# --------------------------------------------------------------------------- #


async def dispatch_subagent(
    goal: str = "",
    sub_model: str | None = None,
    task_id: str | None = None,
    identity: AgentIdentity | None = None,
    request_id: str = "",
    model: str | None = None,
    _ctx: Any = None,
    read_only: Any = None,
    time_limit_minutes: Any = None,
    **_kwargs: Any,
) -> str:
    """派出一個 in-process 子代理執行單一自包含任務（只能看的非同步，其他等它做完）.

    只能看的子代理立即回傳 ``callback_token``；主 agent 之後以
    ``mission_tools(action="await_dispatch_result", callback_token=...)`` 等待結果。
    這一輪沒列 ``mission_tools``、或子代理能在專案裡跑指令（ADR-0333）、能改專案（綁專案、
    沒指定只能看；ADR-0341 修訂）時，改成等它做完、直接帶回結果（``_dispatch_and_wait``）。

    Args:
        goal: 子任務目標與完整指示（子代理只看得到這段，必須自包含）。
        sub_model: （選）子代理底層模型；預設沿用主 agent 目前的模型。
        task_id: （選）對應 mission board 的 task ID，僅作結果標記。
        identity: 主 agent 身分（executor 注入）。
        request_id: 父請求 ID（executor 注入）；子 loop 用衍生 ``{parent}:sub{n}``。
        model: 主 agent 目前模型（executor 注入）＝ ``sub_model`` 未指定時的預設。
        _ctx: 父 PipelineContext（executor 注入）；缺失即回結構化 internal_error。
        read_only: （選）true＝子代理只能查看，不能修改任何檔案；對話沒綁專案時一律只能查看。
        time_limit_minutes: （選）最多跑幾分鐘，1～60 的整數；只能比預設短。
        **_kwargs: 其餘 executor 注入參數（不使用）。
    """
    if not str(goal or "").strip():
        return tool_errors.build_tool_error(
            tool_errors.VALIDATION_ERROR,
            "dispatch_subagent requires a non-empty 'goal'.",
            suggestion="以自包含的任務指示重呼（子代理看不到你的對話上下文）。",
        )
    if refused := _bad_time_limit(time_limit_minutes):
        return refused
    if _ctx is None:
        return tool_errors.build_tool_error(
            tool_errors.INTERNAL_ERROR,
            "dispatch_subagent did not receive the pipeline context (_ctx).",
            suggestion="回報使用者：tool executor 未注入 _ctx，無法開子代理。",
        )
    # 派它的那一輪、該不該停的起點：在第一個 await 之前記下（ADR-0333、ADR-0391）
    parent_stream_id = current_stream_id(_ctx)
    called_off = _stop_check(_ctx, identity)
    call_id = _kwargs.get("_call_id")

    asked_read_only = _is_read_only(read_only)
    if not _can_await_later(_ctx):
        why: str | None = _NO_BOARD_WAIT
    else:
        why = await _wait_reason(_ctx, identity, asked_read_only, parent_stream_id)
    if why:
        return await _dispatch_and_wait(
            why=why,
            goal=str(goal),
            identity=identity,
            request_id=request_id,
            base_ctx=_ctx,
            model=(sub_model or "").strip() or (model or "").strip() or None,
            task_id=task_id,
            read_only=asked_read_only,
            parent_stream_id=parent_stream_id,
            call_id=call_id,
            minutes=time_limit_minutes,
            called_off=called_off,
        )

    store = get_callback_store()
    token = store.generate_token()
    # 站內憑證：只收 Touka 內部交回的結果，逾時不作廢（ADR-0318）
    store.register(token, in_process=True)

    # 經 spawn_logged：正常關機時 cancel_all_background_tasks 會取消它，交回「已取消」（ADR-0323）
    spawn_logged(
        _run_and_deliver(
            token=token,
            goal=str(goal),
            parent_identity=identity,
            parent_request_id=str(request_id or "req"),
            base_ctx=_ctx,
            model=(sub_model or "").strip() or (model or "").strip() or None,
            task_id=task_id,
            # 只有只能看的走到這裡；開跑時用子代理身分重算，專案可能解析到：強制只能看
            # （ADR-0341 修訂）
            read_only=True,
            parent_stream_id=parent_stream_id,
            call_id=call_id,
            minutes=time_limit_minutes,
            called_off=called_off,
        ),
        name=f"subagent:{token[:8]}",
    )

    label = _label_of(task_id)
    note = "" if asked_read_only else _BACKGROUND_READ_ONLY_NOTE
    minutes = limit_minutes(_time_limit(_ctx, time_limit_minutes))
    if not attended_turn(_ctx):
        longest_wait = limit_minutes(UNATTENDED_QUEUE_SECONDS)
        note = f"最多排 {longest_wait} 分鐘，沒輪到會交回沒有開始。{note}"
    return tool_errors.build_tool_success(
        # 這一刻還不知道有沒有輪到（task 還沒開始跑）：寫一句不論哪種都成立的
        f"已派出子代理（{label}），在背景執行，最長跑 {minutes} 分鐘。"
        f"這段對話同時最多 {MAX_SUBAGENTS_PER_CONVERSATION} 個、"
        f"全系統 {MAX_SUBAGENTS_IN_SYSTEM} 個，滿了會自己排隊、輪到才開始，不用重派。{note}",
        callback_token=token,
        dispatch_mode="in-process",
        next_step=(
            "用 mission_tools(action='await_dispatch_result', "
            "callback_token='<token>') 等待結果；期間可先做其他事。"
        ),
    )


async def dispatch_subagent_group(
    subtasks: list[dict[str, Any]] | None = None,
    identity: AgentIdentity | None = None,
    request_id: str = "",
    model: str | None = None,
    _ctx: Any = None,
    **_kwargs: Any,
) -> str:
    """同時派多個 in-process 子代理各跑各的，**阻塞至全部完成**後匯總回報.

    適合把一個大任務拆成數個彼此獨立的子任務並行完成再收斂。並發有上限、單次
    子任務數有上限（防無限展開）；單一子代理失敗不沉全組。只能看的子代理需要「先派了先做別的」
    的非阻塞語義時，改用 ``dispatch_subagent``（逐一 token；能改專案的那邊也等做完）。

    Args:
        subtasks: 子任務清單，每項
            ``{goal, task_id?, sub_model?, read_only?, time_limit_minutes?}``；goal 必須自包含。
        identity: 主 agent 身分（executor 注入）。
        request_id: 父請求 ID（executor 注入）。
        model: 主 agent 目前模型（executor 注入）＝子任務未指定 sub_model 時的預設。
        _ctx: 父 PipelineContext（executor 注入）；缺失即回結構化 internal_error。
        **_kwargs: 其餘 executor 注入參數（不使用）。
    """
    specs = subtasks or []
    if not specs or not all(str((s or {}).get("goal", "")).strip() for s in specs):
        return tool_errors.build_tool_error(
            tool_errors.VALIDATION_ERROR,
            "dispatch_subagent_group requires a non-empty 'subtasks', each with a 'goal'.",
            suggestion="每個子任務給自包含的 goal（子代理看不到你的對話上下文）。",
        )
    if len(specs) > _MAX_GROUP:
        return tool_errors.build_tool_error(
            tool_errors.VALIDATION_ERROR,
            f"too many subtasks ({len(specs)} > {_MAX_GROUP}); split into smaller groups.",
            suggestion=f"單次最多 {_MAX_GROUP} 個並行子任務；超出請分批。",
        )
    for spec in specs:
        if refused := _bad_time_limit(spec.get("time_limit_minutes")):
            return refused
    if _ctx is None:
        return tool_errors.build_tool_error(
            tool_errors.INTERNAL_ERROR,
            "dispatch_subagent_group did not receive the pipeline context (_ctx).",
            suggestion="回報使用者：tool executor 未注入 _ctx，無法開子代理。",
        )

    results = await run_subagent_group(
        subtasks=specs,
        parent_identity=identity,
        parent_request_id=str(request_id or "req"),
        base_ctx=_ctx,
        model=(model or "").strip() or None,
        concurrency=_DEFAULT_GROUP_CONCURRENCY,
        parent_stream_id=current_stream_id(_ctx),  # 等名額之前就記下派它的那一輪
        call_id=_kwargs.get("_call_id"),
    )
    counts = Counter(_outcome(r) for r in results)
    tally = "／".join(f"{counts[key]} {word}" for key, word in _OUTCOME_WORDS.items())
    return tool_errors.build_tool_success(
        f"並行子代理結束：{tally}（共 {len(results)}）。",
        completed=counts["done"],
        partial=counts["partial"],
        failed=counts["failed"],
        cancelled=counts["cancelled"],
        full_outputs=_listed_outputs(results),
        results=results,
    )
