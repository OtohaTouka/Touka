"""安全性執行策略與黑白名單規則 (Safety Execution Policies).

定義黑白名單規則 (SafetyRules)、工具風險分類 (ToolRiskConfig) 與核心決策判定邏輯
(AuthPoliciesConfig)。三模式決策表（ADR-0246）：

==============  ===========  ========  ===========  ===========
mode            read_only    safe      dangerous    終端
==============  ===========  ========  ===========  ===========
Manual          ALLOW        CONFIRM¹  CONFIRM      CONFIRM
Auto            ALLOW        ALLOW     REVIEW       REVIEW
YOLO            ALLOW        ALLOW     ALLOW        ALLOW
==============  ===========  ========  ===========  ===========

執行器裡、可放寬的一輪、整條都只看不改的指令：Manual CONFIRM／Auto ALLOW／YOLO ALLOW（ADR-0371，
``_readonly_command``；讀的是專案裡的檔，或這段對話開著的技能附的檔，ADR-0394；開關
``readonly_commands`` 關掉就回到上表）。同樣的條件下，看得懂的動態 shell
在 Auto 是 REVIEW（ADR-0375，``_human_only_shell``；開關 ``dynamic_shell_review``）；照離開許可的
那一條也是（ADR-0374 D4c），只看不改的指令那時仍然 REVIEW。YOLO 的 ALLOW 遇到串接，終端會再升級成
要人按；等於一句一句下的帶著原因 ``yolo_chains`` 就不升級（ADR-0379，開關同名）。

REVIEW＝交給 Auto 審查員（U2c-3，``services/auto_reviewer.py``，由 ToolExecutor 呼叫）。
¹ 例外（ADR-0354）：有人在場的聊天那一輪、改這段對話自己的任務清單的四個記帳動作
（``MANUAL_NO_CARD_ACTIONS``）直接 ALLOW；名單是程式常數，設定檔加不進別的工具。

硬地板（``utils/hard_floor.py`` 程式常數）在最前面判斷，設定檔關不掉：F1–F4、F7、F8（推送與
改 git 紀錄，ADR-0341）三種模式、F5、F6 在 Auto 下都改成 HUMAN_ONLY（只有人能核准），但不把
DENY 放寬。Auto 下含動態 shell 寫法的指令也是 HUMAN_ONLY（例外見上）。黑名單恆 DENY（凌駕一切、
含 YOLO 與 read_only 類）。終端指令（terminal_execute）一律算 dangerous（舊 safe_whitelist
已拿掉）。read_only 類＝三模式 ALLOW 免 HITL（ADR-0089 語意由 tool_risk 承接）。
看不懂的模式值一律 CONFIRM（等同 Manual）。
要隔離的動作（``isolation_policy.requires_isolation``）在 environment 的 ``isolation`` 是 none
（缺鍵、看不懂的值也算）時，Auto 與 YOLO 改成 HUMAN_ONLY（程式常數，設定檔改不鬆）。
YOLO 下 dangerous 的 MCP 工具在 ``human_present`` 不是 True 時也是 HUMAN_ONLY（ADR-0272 決定 4）。
只能看的子代理（environment 的 ``read_only_run``）：不是 read_only 類一律 DENY，
三種模式都一樣（ADR-0309）。
子代理的指令（environment 的 ``subagent_run``）：窄開關沒打開、派它的那一輪已經結束、或這次不在
執行器裡跑，一律 DENY，三種模式都一樣（ADR-0333）；打開時照決策表（Auto 送審、YOLO 放行）。
``SUBAGENT_DENIED_TOOLS``（``git_write``、``cite_owner_message``、``local_terminal``）子代理
一律 DENY（ADR-0341、ADR-0357、ADR-0353）。
在使用者電腦上跑的指令（``local_execute``，ADR-0353）不走上面這些：F1–F8 是照容器寫的，改看
``utils/local_command`` 的允許名單（``_evaluate_local``），同樣在最前面、設定檔關不掉。
"""

import logging
import re
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, Field
from src.utils.auth_mode import AUTO_MODES
from src.utils.command_safety import DynamicShellKind, dynamic_shell_kind
from src.utils.dynamic_shell import DYNAMIC_SHELL_REVIEW, YOLO_CHAINS, chain_forms, plain_forms
from src.utils.hard_floor import (
    AUTO_HUMAN_ONLY_CATEGORIES,
    FLOOR_LABELS,
    HUMAN_ONLY_CATEGORIES,
    classify_hard_floor,
)
from src.utils.isolation_policy import (
    GIT_WRITE_TOOL,
    LOCAL_EXECUTE_ACTION,
    LOCAL_TERMINAL_TOOL,
    TERMINAL_TOOLS,
    normalize_isolation,
    requires_isolation,
)
from src.utils.local_command import read_local_command
from src.utils.presence import (
    AWAY_PERMIT_COMMAND,
    PARENT_PRESENCE_LAPSED,
    PARENT_TURN_ENDED,
    RELAXABLE_TURN,
)
from src.utils.readonly_command import (
    READONLY_COMMAND_REASON,
    READONLY_COMMANDS,
    SKILL_FOLDERS,
    is_readonly_command,
)
from src.utils.review_codes import HUMAN_ONLY_KEY, HUMAN_ONLY_UNISOLATED
from src.utils.shell_parse import shell_statements

from .permissions import BasePolicyModel
from .policy import PolicyContext, PolicyDecision

logger = logging.getLogger(__name__)

RiskClass = Literal["read_only", "safe", "dangerous"]

_RISK_ORDER: tuple[str, ...] = ("read_only", "safe", "dangerous")
# 沒有隔離環境時改成只有人能核准的模式（程式常數，設定檔改不鬆）
_UNISOLATED_HUMAN_ONLY_MODES: frozenset[str] = frozenset({"Auto", "YOLO"})
_FLOOR_CATEGORIES: frozenset[str] = HUMAN_ONLY_CATEGORIES | AUTO_HUMAN_ONLY_CATEGORIES
# 執行時的風險至少是這一級，設定檔寫得再鬆也一樣（ADR-0317）：小幫手照 Touka 的模式核准，
# 清單在 Manual 要跳卡、在 Auto 要給審查員。廣告不套，list、read 照樣看得到
# 開發者通道的回報同理（ADR-0335）：Manual 每則要人按、Auto 交審查員
# git 寫入（ADR-0341）同終端：Manual 跳卡、Auto 送審查員、YOLO 直接跑
MIN_TOOL_RISK: dict[tuple[str, str], RiskClass] = {
    ("local_files", "propose"): "dangerous",
    ("dev_channel", "report"): "dangerous",
    (GIT_WRITE_TOOL, "commit"): "dangerous",
    (GIT_WRITE_TOOL, "new_branch"): "dangerous",
}
# 子代理一律不能用的工具（程式常數，不只靠 permissions.json；ADR-0341）：列出與執行都拒絕
# 請審查員看使用者的話（ADR-0357）也不給：審查子代理的動作時不看它
CITE_TOOL = "cite_owner_message"
SUBAGENT_DENIED_TOOLS: frozenset[str] = frozenset(
    {GIT_WRITE_TOOL, CITE_TOOL, LOCAL_TERMINAL_TOOL}
)
# Manual 下不跳卡的內部記帳（ADR-0354，程式常數）：有人在場、只改這段對話自己的任務清單時
TASK_LIST_TOOL = "mission_tools"
MANUAL_NO_CARD_ACTIONS: frozenset[tuple[str, str]] = frozenset(
    (TASK_LIST_TOOL, action)
    for action in ("update_status", "add_tasks", "edit_task", "remove_task")
)
MANUAL_OWN_TASK_LIST_REASON = "manual_own_task_list"
_raised_once: set[tuple[str, str]] = set()


class SafetyRules(BaseModel):
    """正則表達式基礎的安全規則集（舊檔的 safe_whitelist 鍵讀到會被忽略）"""

    critical_blacklist: list[str] = Field(
        default_factory=list, description="強制攔截的危險指令 Regex 清單"
    )

    def check_match(self, text: str) -> str | None:
        """檢查文字是否命中黑名單，回傳匹配到的第一個 Pattern"""
        if not text:
            return None
        for pattern in self.critical_blacklist:
            try:
                if re.search(pattern, text, re.IGNORECASE):
                    return pattern
            except Exception:
                logger.exception(f"Invalid regex pattern '{pattern}'")
        return None

    def check_statements(self, command: str) -> str | None:
        """免審的串接，每一句（去引號）各比一次（ADR-0371）：``^cat`` 比整串只比得到第一句."""
        statements = map(" ".join, shell_statements(command) or [])
        return next(filter(None, map(self.check_match, statements)), None)


class ToolRiskEntry(BaseModel):
    """聚合多動詞工具的分類條目：動詞參數名＋各動詞的風險類。

    廣告（schema_injection）取最低風險——模型能看到聚合工具、能用其唯讀動詞；
    執行取實際動詞的類；動詞缺失／未知＝dangerous（fail-safe，不信任條目自報）。
    """

    action_param: str = Field("action", description="動詞所在的參數名（如 memory_tools 的 action）")
    actions: dict[str, RiskClass] = Field(default_factory=dict, description="動詞 → 風險類")


class ToolRiskConfig(BaseModel):
    """工具風險分類 SSOT（HITL 決策表的行輸入）。

    未列名工具（MCP／runtime 動態工具）一律回 ``default``（預設 dangerous，fail-safe）。
    """

    default: RiskClass = Field(
        "dangerous", description="未列名工具（MCP/runtime）的 fail-safe 風險類"
    )
    tools: dict[str, RiskClass | ToolRiskEntry] = Field(
        default_factory=dict, description="工具名 → 風險類（或聚合條目）"
    )

    def class_for(
        self,
        tool_name: str,
        action: str | None = None,
        *,
        advertisement: bool = False,
    ) -> RiskClass:
        """求某次調用（或廣告）的風險類；執行時套 ``MIN_TOOL_RISK`` 的下限。"""
        risk = self._listed_class(tool_name, action, advertisement=advertisement)
        return risk if advertisement else _at_least_floor(tool_name, action, risk)

    def _listed_class(
        self, tool_name: str, action: str | None, *, advertisement: bool
    ) -> RiskClass:
        entry = self.tools.get(tool_name)
        if entry is None:
            return self.default
        if isinstance(entry, str):
            return entry
        if advertisement:
            # 廣告取最低風險：含唯讀動詞的聚合工具仍可見、可用其唯讀面。
            if not entry.actions:
                return self.default
            return min(entry.actions.values(), key=_RISK_ORDER.index)
        if action is not None and action in entry.actions:
            return entry.actions[action]
        # 動詞缺失／未知 → 一律 dangerous（fail-safe）。
        return "dangerous"

    def action_param_for(self, tool_name: str) -> str | None:
        """聚合工具的動詞參數名；非聚合／未列名 → None（執行層據此抽動詞進審計）。

        內建分類的工具一律用內建的參數名：設定檔寫成一個字串或換了參數名，下限照樣抽得到動詞。
        """
        builtin = BUILTIN_TOOL_RISK.get(tool_name)
        if builtin is not None:
            return builtin.action_param if isinstance(builtin, ToolRiskEntry) else None
        entry = self.tools.get(tool_name)
        if isinstance(entry, ToolRiskEntry):
            return entry.action_param
        return None


def _at_least_floor(tool_name: str, action: str | None, risk: RiskClass) -> RiskClass:
    """比下限鬆就改成下限；同一個工具與動作只記一次 warning。"""
    floor = MIN_TOOL_RISK.get((tool_name, action)) if action is not None else None
    if floor is None or _RISK_ORDER.index(risk) >= _RISK_ORDER.index(floor):
        return risk
    if (tool_name, action) not in _raised_once:
        _raised_once.add((tool_name, action))
        logger.warning(
            "Risk for %s %s raised from %s to the built-in floor %s",
            tool_name,
            action,
            risk,
            floor,
        )
    return floor


# 專用空間的專案不能跑（ADR-0332）：任何模式都直接拒絕；拒絕訊息由執行端依這個前綴挑
PROJECT_SPACE_DENY_PREFIX = "project_space_refused:"


def _refused_project(context: PolicyContext, decision: PolicyDecision) -> PolicyDecision | None:
    """``isolation_refused`` 有原因、而且是要隔離的動作：DENY（已經是 DENY 的保留原因）."""
    refused = context.environment.get("isolation_refused")
    if not isinstance(refused, str) or not refused or decision.effect == "DENY":
        return None
    if not requires_isolation(context.action, context.resource):
        return None
    return PolicyDecision(
        effect="DENY",
        reason=f"{PROJECT_SPACE_DENY_PREFIX}{refused}",
        metadata={**decision.metadata, "isolation": "none", "isolation_refused": refused},
    )


# 子代理的指令（ADR-0333）：不符合窄開關就直接拒絕，任何模式都一樣；拒絕訊息由執行端依前綴挑
SUBAGENT_DENY_PREFIX = "subagent_commands:"
SUBAGENT_COMMANDS_NOT_ALLOWED = "not_allowed"  # 派出時不符合（心跳、只能看、Manual、別的專案…）
SUBAGENT_COMMANDS_NEED_EXECUTOR = "needs_executor"  # 這次不在執行器裡跑
# 窄開關管的工具：終端，加上取結果、停指令（沒有開關的子代理不列）
SUBAGENT_COMMAND_TOOLS = TERMINAL_TOOLS | frozenset({"get_command_result", "stop_command"})


def _manual_own_task_list(context: PolicyContext, risk: RiskClass) -> bool:
    """Manual 下不跳卡的內部記帳（ADR-0354）：下面全部成立才算.

    原生工具呼叫（不是 MCP）、在名單裡、算出來是 safe（設定檔調成 dangerous 就照設定）、執行器
    算好的「有人在場的聊天那一輪」與「只改這段對話自己的清單」都是 True。黑名單、子代理在這之前
    就擋；底線在 ``evaluate`` 裡之後才套。
    """
    environment = context.environment
    return (
        context.action == "tool_call"
        and not environment.get("mcp_server")
        and (context.resource, environment.get("tool_action")) in MANUAL_NO_CARD_ACTIONS
        and risk == "safe"
        and environment.get("attended_turn") is True
        and environment.get("own_task_list") is True
    )


def _subagent_command_denial(context: PolicyContext, terminal: bool) -> PolicyDecision | None:
    """子代理的指令工具：窄開關、派它的那一輪、執行器三者缺一就 DENY（其他情況回 None）.

    只有終端看執行器（``terminal_execute`` 的 resource 是指令）；工具清單階段與取結果、停指令的
    resource 是工具名。專用空間的專案被拒絕（``isolation_refused``）時
    不在這裡判，交給 ``_require_isolation`` 帶它自己的原因。
    """
    environment = context.environment
    if environment.get("subagent_run") is not True:
        return None
    if not terminal and context.resource in SUBAGENT_DENIED_TOOLS:
        return PolicyDecision(effect="DENY", reason="Sub-agents cannot use this tool (ADR-0341)")
    if not terminal and context.resource not in SUBAGENT_COMMAND_TOOLS:
        return None
    if environment.get("subagent_project_commands") is not True:
        reason = SUBAGENT_COMMANDS_NOT_ALLOWED
    elif environment.get("parent_turn_active") is not True:
        reason = PARENT_TURN_ENDED
    elif terminal and environment.get("parent_present") is not True:
        # 派它的那一輪超過 1 小時沒操作（ADR-0366）：只擋新的指令，取結果、停指令照常
        reason = PARENT_PRESENCE_LAPSED
    elif (
        terminal
        and not environment.get("isolation_refused")
        and normalize_isolation(environment.get("isolation")) != "executor"
    ):
        reason = SUBAGENT_COMMANDS_NEED_EXECUTOR
    else:
        return None
    return PolicyDecision(effect="DENY", reason=f"{SUBAGENT_DENY_PREFIX}{reason}")


def attended_executor_relaxation(
    environment: Mapping[str, Any], *, switch: str, or_permit: bool = False
) -> bool:
    """執行器裡、可放寬的一輪、Auto 或 YOLO、開關開著（ADR-0371、ADR-0375）.

    ``RELAXABLE_TURN`` 與開關都只由伺服器算（``presence.relaxable_turn``、``autonomy_service``）；
    ``or_permit``：這一條照離開許可（``AWAY_PERMIT_COMMAND``，也只由伺服器算）時也算（ADR-0374）。
    子代理在這裡另外擋一次：窄開關打開的子代理照舊送審（ADR-0333）。
    """
    mode = environment.get("auth_level")
    by_permit = or_permit and environment.get(AWAY_PERMIT_COMMAND) is True
    return (
        environment.get(switch) is True
        and (environment.get(RELAXABLE_TURN) is True or by_permit)
        and mode in AUTO_MODES
        and environment.get("subagent_run") is not True
        and not environment.get("read_only_run")
        and not environment.get("isolation_refused")
        and normalize_isolation(environment.get("isolation")) == "executor"
    )


def _blacklisted(pattern: str) -> PolicyDecision:
    return PolicyDecision(effect="DENY", reason=f"Matched critical blacklist pattern: {pattern}")


def _readonly_command(
    context: PolicyContext, terminal: bool, rules: SafetyRules
) -> PolicyDecision | None:
    """整條都只看不改的終端指令，在可以放寬的那一輪直接放行（ADR-0371）；其他回 None.

    只換掉送審：黑名單逐句再比一次；底線之後在 ``evaluate`` 照樣覆蓋（``cat .env`` 仍是 F2），動態
    shell 寫法 ``is_readonly_command`` 一律不算，不會在這裡放行（見 ``_human_only_shell``）。
    """
    if not (
        terminal
        and attended_executor_relaxation(context.environment, switch=READONLY_COMMANDS)
        and is_readonly_command(context.resource, context.environment.get(SKILL_FOLDERS))
    ):
        return None
    if matched := rules.check_statements(context.resource):
        return _blacklisted(matched)
    level = context.environment.get("auth_level")
    return PolicyDecision(
        effect="ALLOW",
        reason=READONLY_COMMAND_REASON,
        metadata={READONLY_COMMAND_REASON: level},
    )


def _human_only_shell(context: PolicyContext, rules: SafetyRules) -> DynamicShellKind | None:
    """Auto 下只有人能核准的動態 shell 種類；沒有，或能改交審查員的回 None（ADR-0375）.

    規則 P：每一種平常寫法今天就交審查員，才交審查員；底線與黑名單直接拿來判，不另外寫一份。
    照離開許可的那一條也一樣（ADR-0374 D4c）；回種類的那些，沒有人在就是拒絕。
    """
    kind = dynamic_shell_kind(context.resource)
    if kind is None or not attended_executor_relaxation(
        context.environment, switch=DYNAMIC_SHELL_REVIEW, or_permit=True
    ):
        return kind
    return None if _clean(plain_forms(context.resource), rules) else kind


def _clean(forms: list[str] | None, rules: SafetyRules) -> bool:
    """看得懂，而且每一種寫法今天都沒碰到底線與黑名單."""
    return forms is not None and not any(
        classify_hard_floor("terminal_execute", form) or rules.check_match(form) for form in forms
    )


def _require_isolation(context: PolicyContext, decision: PolicyDecision) -> PolicyDecision:
    """不放寬：要隔離的動作在層級 none（缺鍵、看不懂的值也算）時，Auto、YOLO 只有人能核准。

    審查員與 YOLO 都不能放行，無人在場拒絕；Manual 與看不懂的模式維持原判；DENY 不放寬；
    底線已經是 HUMAN_ONLY 時保留它的理由，只多標 ``isolation``。專用空間的專案被拒絕時
    （ADR-0332）任何模式都是 DENY（``_refused_project``）。
    """
    refused = _refused_project(context, decision)
    if refused is not None:
        return refused
    environment = context.environment
    mode = environment.get("auth_level", "Manual")
    if (
        mode not in _UNISOLATED_HUMAN_ONLY_MODES
        or decision.effect == "DENY"
        or not requires_isolation(context.action, context.resource)
        or normalize_isolation(environment.get("isolation")) != "none"
    ):
        return decision
    metadata = {**decision.metadata, "isolation": "none"}
    if decision.effect == "HUMAN_ONLY":
        # 底線的原因保留；其他（動態 shell）在有隔離時才會放寬，所以記成沒有隔離
        if decision.metadata.get(HUMAN_ONLY_KEY) not in _FLOOR_CATEGORIES:
            metadata[HUMAN_ONLY_KEY] = HUMAN_ONLY_UNISOLATED
        return decision.model_copy(update={"metadata": metadata})
    return PolicyDecision(
        effect="HUMAN_ONLY",
        reason="No isolated execution environment for this action: only a human can approve",
        metadata={**metadata, HUMAN_ONLY_KEY: HUMAN_ONLY_UNISOLATED},
    )


# 看輸出、停止（ADR-0353 PR 6a）：不會多跑什麼，也只碰得到同一個人、同一段對話開的
LOCAL_FOLLOW_ACTIONS: frozenset[str] = frozenset({"result", "stop"})


def local_level(environment: Mapping[str, Any]) -> str:
    """本機指令實際照哪個模式：YOLO 而不確定人在電腦前時照 Auto（ADR-0353 PR 6a）."""
    level = environment.get("auth_level", "Manual")
    return "Auto" if level == "YOLO" and environment.get("person_present") is not True else level


def _own_local_turn(environment: Mapping[str, Any]) -> bool:
    return (
        environment.get("own_web_turn") is True
        and not environment.get("subagent_run")
        and not environment.get("read_only_run")
    )


def _evaluate_local(context: PolicyContext, rules: SafetyRules) -> PolicyDecision | None:
    """在使用者電腦上跑的指令（ADR-0353；禁令 64 ①）；不是的回 ``None``，照原本的規則。

    少給的值一律往嚴的方向：動作名稱沒換、不確定是不是本人從網頁開始的那一輪就拒絕；沒給輸入內容、
    看不懂的指令、沒有核對過的人話、不確定這一輪有沒有說過「不」，只有人能核准。
    """
    environment = context.environment
    if context.action != LOCAL_EXECUTE_ACTION:
        # 歸成終端時 resource 是指令，所以也看工具名稱；列出工具（schema_injection）不算
        by_name = LOCAL_TERMINAL_TOOL in (context.resource, environment.get("tool"))
        if not by_name or context.action == "schema_injection" or environment.get("mcp_server"):
            return None
        if (
            (context.action, context.resource) == ("tool_call", LOCAL_TERMINAL_TOOL)
            and environment.get("tool_action") in LOCAL_FOLLOW_ACTIONS
            and _own_local_turn(environment)
        ):
            return PolicyDecision(effect="ALLOW", reason="Looks at or ends the human's own run")
        return PolicyDecision(effect="DENY", reason=f"{LOCAL_TERMINAL_TOOL} needs its own action")
    if matched := rules.check_match(context.resource):
        return _blacklisted(matched)
    if not _own_local_turn(environment):
        return PolicyDecision(
            effect="DENY",
            reason="Programs run on the user's computer only in a web turn that user started",
        )
    given = environment.get("given")
    # 黑名單是照 shell 的指令寫的：出現在程式碼裡很常見，所以輸入內容裡有的由人看，不直接拒絕
    if read_local_command(context.resource, given) is None or rules.check_match(str(given)):
        return PolicyDecision(
            effect="HUMAN_ONLY",
            reason="Not a plain local command: only a human can approve",
            metadata={"local_command": "unclear", "why": "unclear"},
        )
    level = local_level(environment)
    effect, reason, why = _PLAIN_LOCAL.get(level, _PLAIN_LOCAL["Manual"])
    if level in AUTO_MODES and environment.get("refused_this_turn") is not False:
        effect, reason = "HUMAN_ONLY", "The human refused something in this turn"
        why = "refused"
    elif level == "Auto" and environment.get("own_words") is not True:
        effect, reason = "HUMAN_ONLY", "No verified words of the human for this local command"
        why = "no_words"
    # ``why``：要人按時在小幫手的視窗說明原因的代碼
    return PolicyDecision(
        effect=effect, reason=reason, metadata={"local_command": "plain", "why": why}
    )


_PLAIN_LOCAL = {
    "Manual": ("CONFIRM", "Local commands need a human in this mode", "manual"),
    "Auto": ("REVIEW", "Plain local command goes to the Auto reviewer", "reviewer"),
    "YOLO": ("ALLOW", "YOLO mode permits plain local commands", "manual"),
}


# 舊的設定檔沒有列到的工具仍是 dangerous（fail-safe）。這個工具自己的核准在使用者電腦上的
# 小幫手視窗（ADR-0312），只有設定檔成功載入、又沒列到它時才併進去；讀不到設定檔不適用。
BUILTIN_TOOL_RISK: dict[str, RiskClass | ToolRiskEntry] = {
    "local_files": ToolRiskEntry(
        action_param="action",
        actions={
            "list": "read_only",
            "read": "read_only",
            "propose": "dangerous",
            "create_folder": "safe",
            "create_file": "safe",
        },
    ),
    # 在使用者電腦上跑程式（ADR-0353）：政策走 ``_evaluate_local``，不看這裡；寫最嚴的
    LOCAL_TERMINAL_TOOL: ToolRiskEntry(
        action_param="action",
        actions={"run": "dangerous", "result": "dangerous", "stop": "dangerous"},
    ),
    # 開發者通道（ADR-0335）：回報 dangerous，Manual 要人按、Auto 交審查員、YOLO 直接送
    "dev_channel": ToolRiskEntry(
        action_param="action",
        actions={
            "report": "dangerous",
            "read_announcements": "read_only",
            "list_announcements": "read_only",
        },
    ),
    GIT_WRITE_TOOL: ToolRiskEntry(
        action_param="action", actions={"commit": "dangerous", "new_branch": "dangerous"}
    ),
    # 看 git（ADR-0341 PR 4b）：只讀、不跑 git，三種模式都直接放行；舊設定檔沒列到時用這裡的
    "git": ToolRiskEntry(
        action_param="action",
        actions={
            "status": "read_only",
            "diff": "read_only",
            "log": "read_only",
            "branches": "read_only",
        },
    ),
    CITE_TOOL: "read_only",  # 只讀自己這段對話、不放行任何事（ADR-0357）：本身不送審
    "web_fetch": "read_only",  # 只讀公開網頁、只抓這段對話出現過的網址（ADR-0363 PR 5）
    "read_subagent_output": "read_only",  # 只讀自己派出的子代理交回的全文（ADR-0359）
}


class AuthPoliciesConfig(BasePolicyModel):
    """全系統安全策略配置 (SSOT)

    對應 auth_policies.json
    """

    policies: SafetyRules = Field(..., description="具體的黑白名單規則")
    tool_risk: ToolRiskConfig = Field(
        default_factory=ToolRiskConfig,
        description="工具風險分類（read_only/safe/dangerous；HITL 決策表輸入）",
    )

    def evaluate(self, context: PolicyContext) -> PolicyDecision:
        """核心決策引擎：硬地板 → 黑名單 → 風險分類 → 四級決策表 → 隔離層級。"""
        local = _evaluate_local(context, self.policies)
        if local is not None:
            return local
        environment = context.environment
        floor = classify_hard_floor(
            context.action,
            context.resource,
            tool_action=environment.get("floor_action") or environment.get("tool_action"),
            is_mcp=bool(environment.get("mcp_server")),
        )
        decision = self._evaluate_rules(context)
        if floor is None:
            return _require_isolation(context, decision)
        metadata = {**decision.metadata, "hard_floor": floor}
        level = environment.get("auth_level", "Manual")
        human_only = floor in HUMAN_ONLY_CATEGORIES or (
            level == "Auto" and floor in AUTO_HUMAN_ONLY_CATEGORIES
        )
        if human_only and decision.effect != "DENY":
            # 只有人能核准；審查員與 YOLO 都不能放行（DENY 不放寬）
            return _require_isolation(
                context,
                PolicyDecision(
                    effect="HUMAN_ONLY",
                    reason=f"Hard floor {floor} ({FLOOR_LABELS[floor]}): only a human can approve",
                    metadata={**metadata, HUMAN_ONLY_KEY: floor},
                ),
            )
        return _require_isolation(context, decision.model_copy(update={"metadata": metadata}))

    def _evaluate_rules(self, context: PolicyContext) -> PolicyDecision:
        """設定檔規則：黑名單先行 → 風險分類 → 三模式決策表。"""
        resource = context.resource
        # 獲取模式 (優先從 Environment 讀取，預設為 Manual)
        level = context.environment.get("auth_level", "Manual")

        # --- 第一防禦線：黑名單攔截 (最高優先級，凌駕 YOLO 與 read_only 類) ---
        if matched := self.policies.check_match(resource):
            return _blacklisted(matched)

        # --- 風險分類（決策表的行）---
        terminal = context.action == "terminal_execute"
        if terminal:
            # 終端：resource 是「指令字串」，一律 dangerous，不吃 read_only 豁免——避免
            # 指令剛好叫 "research" 被誤放行（ADR-0089 回歸鎖）。
            risk: RiskClass = "dangerous"
        else:
            # 工具面：resource 即工具名（tool_call／schema_injection）。聚合工具按
            # environment["tool_action"] 細分；廣告取最低風險；未列名＝default。
            risk = self.tool_risk.class_for(
                resource,
                context.environment.get("tool_action"),
                advertisement=(context.action == "schema_injection"),
            )

        # --- 子代理的指令：窄開關以外一律拒絕，YOLO 也放不寬（ADR-0333）---
        subagent_denial = _subagent_command_denial(context, terminal)
        if subagent_denial is not None:
            return subagent_denial

        # --- 只能看的子代理：排在模式決策表之前，YOLO 也放不寬（ADR-0309）---
        if context.environment.get("read_only_run") and risk != "read_only":
            return PolicyDecision(
                effect="DENY", reason="This sub-agent was dispatched as read-only"
            )

        # --- read_only 類：三模式 ALLOW 免 HITL（ADR-0089 語意承接）---
        if risk == "read_only":
            return PolicyDecision(
                effect="ALLOW",
                reason="Read-only tool auto-allowed at all auth levels (ADR-0089)",
            )

        # --- 第二防禦線：三模式 × {safe, dangerous} 決策表 ---
        if level == "Manual":
            if _manual_own_task_list(context, risk):
                return PolicyDecision(effect="ALLOW", reason=MANUAL_OWN_TASK_LIST_REASON)
            # Manual 模式下，所有 safe/dangerous 動作都需人類確認（read_only 已豁免）
            return PolicyDecision(
                effect="CONFIRM", reason="Manual mode requires HITL for all actions"
            )

        # --- 執行器裡、可以放寬的那一輪：只看不改的指令不送審（ADR-0371，C1）---
        if (readonly := _readonly_command(context, terminal, self.policies)) is not None:
            return readonly

        if level == "Auto":
            if terminal and (shell := _human_only_shell(context, self.policies)) is not None:
                return PolicyDecision(
                    effect="HUMAN_ONLY",
                    reason="Command uses dynamic shell syntax that only a human can approve "
                    "in Auto mode",
                    metadata={HUMAN_ONLY_KEY: shell},
                )
            if risk == "safe":
                return PolicyDecision(
                    effect="ALLOW", reason="Safe-class action auto-allowed in Auto mode"
                )
            # 終端與 dangerous 工具（ADR-0246 決定 3）只回「要審」：審查員是非同步呼叫，
            # 由 ToolExecutor 接手（evaluate 維持純函式）
            return PolicyDecision(
                effect="REVIEW", reason="Dangerous action goes to the Auto reviewer"
            )

        if level == "YOLO":
            env = context.environment
            headless = env.get("human_present") is not True
            if env.get("mcp_server") and risk == "dangerous" and headless:
                # ADR-0272 決定 4：無人在場時 dangerous 的 MCP 工具只有人能核准（＝拒絕）
                return PolicyDecision(
                    effect="HUMAN_ONLY",
                    reason="Dangerous MCP tool in YOLO mode with no human present: only a "
                    "human can approve",
                )
            on = terminal and attended_executor_relaxation(env, switch=YOLO_CHAINS)  # ADR-0379
            if on and _clean(chain_forms(resource), self.policies):
                return PolicyDecision(effect="ALLOW", reason=YOLO_CHAINS, metadata={YOLO_CHAINS: 1})
            return PolicyDecision(effect="ALLOW", reason="YOLO mode permits non-blacklist actions")

        # 預設保險（含已退役的舊名稱）
        return PolicyDecision(
            effect="CONFIRM", reason="Defaulting to confirmation for unknown level"
        )


def with_builtin_tool_risk(config: AuthPoliciesConfig) -> AuthPoliciesConfig:
    """把設定檔沒列到的內建分類補進去；設定檔有列時以設定檔為準。

    改自己的筆記（update，ADR-0401）照 save、manage_dups 較嚴的，最鬆到 safe；沒有 save 的不猜。
    """
    tools = config.tool_risk.tools
    missing = {name: entry for name, entry in BUILTIN_TOOL_RISK.items() if name not in tools}
    memory = tools.get("memory_tools")
    actions = memory.actions if isinstance(memory, ToolRiskEntry) else {}
    if "save" in actions and "update" not in actions:
        like = ("safe", actions["save"], actions.get("manage_dups", "safe"))
        filled = {**actions, "update": max(like, key=_RISK_ORDER.index)}
        missing["memory_tools"] = memory.model_copy(update={"actions": filled})
    if not missing:
        return config
    risk = config.tool_risk.model_copy(update={"tools": {**tools, **missing}})
    return config.model_copy(update={"tool_risk": risk})
