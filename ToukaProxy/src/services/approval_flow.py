"""統一人類審批流程（hitl-unification H2 抽出；ADR-0137 2026-10-12 補記）.

登記 → 推審批卡進聊天 SSE → 阻塞等人類決定 → 推解算事件。Gate-2 的工具審批
（``ToolExecutor._await_human_approval``）與互審 ``verification_cmd`` 的逐條審批（B2）
共用這一份；呼叫端只給事件出口 ``emit``，不需要知道佇列或前端事件形狀。

隔離（iso-c2）：政策時在同意帳本記過層級的呼叫，卡上帶 ``isolation``；層級是 none 時核准
請求必須回傳卡片上的降級去處（``payload.isolation_ack``），對得上才記同意，否則不算核准。
去處是未隔離（direct）時，每個參數值完整上卡到 64 KiB；仍有截斷、或要執行的程式不在參數裡，
卡片標 ``complete: false``，伺服器端不算核准、不記同意（C2-3 必做 ③）。

卡上的參數（approval-args，ADR-0345）：照這一輪送給模型的工具定義逐一列宣告的欄位；系統會蓋掉的
鍵、名稱是數字的鍵與沒宣告的鍵收成最後一列「其他欄位」，模型塞不了欄位把要做的事擠出畫面。
卡上的字（ADR-0346）：看不見的字畫成 ``⟨U+XXXX⟩``（``utils.card_text``）；卡片畫不出執行端讀法的
呼叫（各執行端看法不一的換行字、會被執行的欄位裡的假註解與被打斷的續行）不跳卡，
回 ``card_unshowable``。

卡片等到這一輪結束（C4，ADR-0370）：有人在場的網頁那一輪（``card_waits_for_owner``），卡片不設時限，
等到人按、按停止、這一輪結束或降級；核准那一刻重算（``_approved_verdict``），等待期間參數、專案、
授權、政策或隔離變了就作廢（``card_stale``），什麼都不執行。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Any, Final

from src.core.exceptions import ErrorCode
from src.models.safety import TASK_LIST_TOOL
from src.services import tool_errors, waiting_list
from src.services.approval_service import (
    APPROVAL_VERDICTS,
    DEFAULT_TIMEOUT_S,
    approval_service,
)
from src.services.approval_stats import CardStatsTag, approval_stats, skip_for
from src.services.autonomy import autonomy_service
from src.services.hooks.events import neutralize_hook_text
from src.services.hooks.notifications import notify_approval_card
from src.services.hooks.stopping import request_stopped
from src.services.hooks.tool_hooks import PERSON_FIRST_REASON, STOPPED_REASON
from src.services.human_voice import human_refused, remember_spoken
from src.services.isolation.consent import ConsentKey, consent_ledger, consent_subject
from src.services.isolation.policy import (
    policy_level,
    session_project_id_strict,
    usable_project,
)
from src.services.isolation.profiles import authorize_derived_path, current_layout
from src.services.isolation.status import isolation_monitor
from src.services.parent_turn import on_web_stream, own_turn_over
from src.services.permission_service import permission_service
from src.tools.execution_context import EXECUTION_CONTEXT_KWARG_NAMES
from src.utils import card_text
from src.utils.isolation_policy import (
    GIT_WRITE_TOOL,
    ISOLATION_UNWIRED_TOOLS,
    RUNNER_NOT_WIRED,
    VERIFY_ACTION,
)
from src.utils.model_text import single_line
from src.utils.presence import (
    PRESENCE_LAPSED,
    TURN_STREAM_ID,
    attended_turn,
    no_human_followup,
    turn_lapsed,
)
from src.utils.project_rules_db import read_project_generation
from src.utils.review_codes import card_outcome, card_reason, normalize_review_code
from src.utils.time_utils import get_current_epoch
from src.utils.tool_events import (
    ToolCallEvent,
    tool_approval_request_event,
    tool_approval_resolved_event,
    tool_start_event,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from src.models.identity import AgentIdentity
    from src.services.approval_service import ApprovalResolution
    from src.services.isolation.consent import ExecutionGrant, Fallback
    from src.services.isolation.status import IsolationSnapshot, LevelDecision
    from src.services.tool_previews import ToolPreview
    from src.utils.isolation_policy import IsolationLevel

    EventSink = Callable[[dict[str, Any]], Awaitable[None]]

logger = logging.getLogger(__name__)

APPROVAL_PREVIEW_LIMIT = 200  # 一般參數值截斷（大載荷如 write.content 不全量上卡）
APPROVAL_COMMAND_PREVIEW_LIMIT = 8 * 1024  # command 完整上卡（A7），只在超過 8 KB 時截斷
# 未隔離卡的每個值（含 command）完整上卡的上限；仍超過就不能在卡上核准
APPROVAL_UNISOLATED_PREVIEW_LIMIT = 64 * 1024
# 要執行的程式不在參數裡（卡上看不到）：未隔離時一律不能在卡上核准
UNISOLATED_UNSHOWABLE_TOOLS: frozenset[str] = frozenset({"verify_mcp_locally"})
# 和 command 一樣完整上卡、保留多行的內容欄位（git_write 的檔案清單與訊息：人要看到 commit 的全部，
# ADR-0341；演化工具與舊名 write_mcp_implementation 的程式碼，ADR-0345）。內容欄位排在一般欄位之後
APPROVAL_FULL_PREVIEW_ARGS: Final[dict[str, frozenset[str]]] = {
    GIT_WRITE_TOOL: frozenset({"paths", "message"}),
    "evolution_implement_and_verify": frozenset({"code"}),
    "write_mcp_implementation": frozenset({"code"}),
}
# 和內容欄位一樣到 8 KB、換行照轉的長清單（依賴清單截在 200 字就藏得住東西）；排在一般欄位之後、
# 內容欄位之前：長清單擠不掉短欄位，程式碼也擠不掉長清單
APPROVAL_LONG_PREVIEW_ARGS: Final[dict[str, frozenset[str]]] = {
    "evolution_implement_and_verify": frozenset({"dependencies"}),
    "write_mcp_implementation": frozenset({"dependencies"}),
}
# 會被執行的欄位（井號與續行規則只用在這裡，ADR-0346）：任何工具的 command、同一個呼叫有 command 時
# 的 args（create_mcp 與 MCP 常見寫法），以及這裡列的程式碼與依賴清單（requirements.txt）
APPROVAL_EXECUTED_ARGS: Final[dict[str, frozenset[str]]] = {
    "evolution_implement_and_verify": frozenset({"code", "dependencies"}),
    "write_mcp_implementation": frozenset({"code", "dependencies"}),
}
# 依賴清單（寫進 requirements.txt，pip 用 splitlines 讀）：一項裡有換行就不跳卡（ADR-0346 P4）。
# 和上面的長清單分開：長清單只管顯示長度
APPROVAL_DEPENDENCY_ARGS: Final[dict[str, frozenset[str]]] = {
    "evolution_implement_and_verify": frozenset({"dependencies"}),
    "write_mcp_implementation": frozenset({"dependencies"}),
}
# 卡片畫不出執行端讀法：不跳卡、直接拒絕（ADR-0346）
CARD_UNSHOWABLE: Final = "card_unshowable"
# 找拒絕條件時走訪參數的上限（層數、節點數）；超過就當成畫不出來
_PROBLEM_MAX_DEPTH: Final = 64
_PROBLEM_MAX_NODES: Final = 200_000
# 字串合計的上限（字數）：模型一次輸出不到這麼多，超過就當成太大，不逐字檢查
_PROBLEM_MAX_CHARS: Final = 4_000_000
# 收起來的那一列：固定、不是數字的鍵（前端 Object.entries 會把數字鍵排到最前）
CARD_OTHER_FIELDS_KEY: Final = "(other fields)"
# 執行時系統會蓋掉的鍵：內建與記憶工具是注入的中繼參數加 identity，MCP 是補上的 agent_id
NATIVE_CARD_RESERVED: Final = EXECUTION_CONTEXT_KWARG_NAMES | {"identity"}
MCP_CARD_RESERVED: Final = frozenset({"agent_id"})
_DIGIT_KEY: Final = re.compile("[0-9]+", re.ASCII)
# 被收起的系統鍵寫進 log：只記名稱，每個截到這麼長、最多記幾個
_FOLDED_LOG_NAME_CHARS: Final = 40
_FOLDED_LOG_MAX_NAMES: Final = 10
# 畫不出來的原因寫進 log 時，每條截到這麼長
_UNSHOWABLE_LOG_CHARS: Final = 200
ISOLATION_ACK_FIELD = "isolation_ack"
ISOLATION_UNACKNOWLEDGED = "isolation_unacknowledged"
ISOLATION_INCOMPLETE = "isolation_incomplete"


@dataclass(frozen=True)
class CardIsolation:
    """審批卡上的隔離標示：政策時的層級與部署預期；none 時附核准後的降級去處與它的 features.

    卡片文案要的其他事實（沒有值就不送）：``net`` 降級去處那一層的網路設定問題、
    ``block_ports_issue`` 封鎖埠擋不全、``local_issue`` 讓降級只能「未隔離」的本機原因。
    ``complete`` 假＝去處是未隔離、卡上卻沒有完整顯示要執行的內容（只在假的時候送）。
    """

    level: IsolationLevel
    fallback: Fallback | None
    features: frozenset[str]
    reason: str | None
    reason_detail: str | None
    expected: IsolationLevel
    net: str | None = None
    block_ports_issue: str | None = None
    local_issue: str | None = None
    complete: bool = True

    def event_field(self) -> dict[str, Any]:
        """事件的 ``isolation``：features 送名稱清單，fallback 只在層級 none 時送。"""
        field: dict[str, Any] = {"level": self.level, "features": sorted(self.features)}
        if self.fallback is not None:
            field["fallback"] = self.fallback
        facts = {
            "net": self.net,
            "block_ports_issue": self.block_ports_issue,
            "local_issue": self.local_issue,
        }
        return {
            **field,
            "reason": self.reason,
            "reason_detail": self.reason_detail,
            "expected": self.expected,
            **{name: value for name, value in facts.items() if value},
            **({} if self.complete else {"complete": False}),
        }

    def ack_schema(self) -> dict[str, Any] | None:
        """層級 none：核准端點只收 ``isolation_ack`` 等於卡片 fallback 的請求。"""
        if self.fallback is None:
            return None
        ack = {ISOLATION_ACK_FIELD: {"const": self.fallback}}
        return {"type": "object", "required": [ISOLATION_ACK_FIELD], "properties": ack}


async def card_isolation(key: ConsentKey, tool: str) -> CardIsolation | None:
    """政策時記過層級的呼叫才標示；none 時照專案能不能授權算降級去處。

    沒接 runner 的工具不經 runner：一律「未隔離」（帳本沒有可用紀錄時核准記不到同意）。
    """
    record = consent_ledger.pending(key)
    snap = isolation_monitor.snapshot()
    if tool in ISOLATION_UNWIRED_TOOLS:
        reason = record.reason if record else RUNNER_NOT_WIRED
        return CardIsolation("none", "direct", frozenset(), reason, None, snap.expected)
    if record is None:
        return None
    if record.level != "none":
        features = (
            isolation_monitor.local_decision().features if tool == "scaffold_mcp" else snap.features
        )
        return CardIsolation(record.level, None, features, None, None, snap.expected)
    root = record.project_root
    blocked = root is not None and await authorize_derived_path(root, current_layout(), key.owner)
    plan = isolation_monitor.fallback_for(
        profile_complete=not blocked, executor_eligible=record.executor_eligible
    )
    detail = snap.detail if snap.reason == record.reason else None
    direct = plan.kind == "direct"
    return CardIsolation(
        "none",
        plan.kind,
        plan.features,
        record.reason,
        detail,
        snap.expected,
        net=_fallback_net(plan.kind, snap),
        block_ports_issue=None if direct else snap.block_ports_issue,
        local_issue=snap.local_issue if direct else None,
    )


def _fallback_net(kind: str, snap: IsolationSnapshot) -> str | None:
    """降級去處那一層的網路設定問題（卡片的結尾與補救那行用）；未隔離時沒有意義。"""
    if kind == "executor":
        return snap.executor.net if snap.executor else None
    return snap.local.net if kind == "landlock" else None


def _isolation_verdict(
    key: ConsentKey, isolation: CardIsolation, payload: dict[str, Any] | None
) -> str:
    """核准回傳的 ``isolation_ack`` 要等於卡片的 fallback，才在帳本記同意。

    未隔離卡沒有完整顯示要執行的內容時，一律不算核准、不記同意（不看前端有沒有擋）。
    """
    fallback = isolation.fallback
    if fallback is None:
        return "approved"
    if fallback == "direct" and not isolation.complete:
        return ISOLATION_INCOMPLETE
    acked = (payload or {}).get(ISOLATION_ACK_FIELD) == fallback
    if acked and consent_ledger.grant(key, fallback=fallback, features=isolation.features):
        return "approved"
    return ISOLATION_UNACKNOWLEDGED


@dataclass(frozen=True)
class CardArguments:
    """審批卡上的參數：``preview`` 照卡片的順序排；``truncated`` 是有沒有任何一列被截。

    ``folded_reserved`` 是收進「其他欄位」的系統鍵名稱（只給 log 用，不含值）。``unshowable`` 是
    卡片畫不出執行端讀法的地方（「名稱: 原因」，只給 log 與判斷）；有就不跳卡（ADR-0346）。
    """

    preview: dict[str, Any]
    truncated: bool
    folded_reserved: tuple[str, ...] = ()
    unshowable: tuple[str, ...] = ()


def _content_field(key: str, tool: str) -> bool:
    """保留多行、上限 8 KB、排在一般欄位之後的內容欄位：``command`` 與名單列的（唯一定義）。"""
    return key == "command" or key in APPROVAL_FULL_PREVIEW_ARGS.get(tool, ())


def _executed_field(key: object, tool: str, *, has_command: bool) -> bool:
    """會被執行的欄位（唯一定義，ADR-0346）：``command``、有 ``command`` 時的 ``args``、名單裡的."""
    if key == "command" or (key == "args" and has_command):
        return True
    return key in APPROVAL_EXECUTED_ARGS.get(tool, ())


def _long_list(key: str, tool: str) -> bool:
    return key in APPROVAL_LONG_PREVIEW_ARGS.get(tool, ())


def _preview_limit(key: str, *, unisolated: bool, tool: str) -> int:
    if unisolated:
        return APPROVAL_UNISOLATED_PREVIEW_LIMIT
    long_value = _content_field(key, tool) or _long_list(key, tool)
    return APPROVAL_COMMAND_PREVIEW_LIMIT if long_value else APPROVAL_PREVIEW_LIMIT


def _card_rank(key: str, tool: str) -> int:
    """``paths`` 最前，再來一般欄位、長清單、內容欄位，``message`` 最後（長的擠不掉短的）。"""
    if key == "paths":
        return 0
    if key == "message":
        return 4
    if _content_field(key, tool):
        return 3
    return 2 if _long_list(key, tool) else 1


def _folded(key: object, declared: Mapping[str, int] | None, reserved: frozenset[str]) -> bool:
    """收進「其他欄位」：系統會蓋掉的、名稱是數字的、同名的收起列、有清單時沒宣告的。"""
    if not isinstance(key, str) or key == CARD_OTHER_FIELDS_KEY or key in reserved:
        return True
    if _DIGIT_KEY.fullmatch(key):
        return True  # 宣告過也收：前端一定把數字鍵排最前
    return declared is not None and key not in declared


def _folded_item(key: object, value: Any) -> str:
    """收起的一項寫成 ``"鍵": 值`` 的 JSON；寫不成 JSON 的值只寫型別名稱。"""
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError, RecursionError):
        text = json.dumps(f"<{type(value).__name__}>")
    return f"{json.dumps(key if isinstance(key, str) else str(key), ensure_ascii=False)}: {text}"


def _shown(text: str, limit: int, *, multiline: bool, command: bool) -> tuple[str, bool]:
    """畫成卡上的字（``card_text.render``），超過上限就截掉並加記號；回傳（卡上的字、有沒有截）.

    上限照畫好的長度算、不切開記號；記號裡的數字是沒畫出來的原字數。
    """
    drawn = card_text.render(text, multiline=multiline, limit=limit)
    if not drawn.cut:
        return drawn.text, False
    hidden = drawn.hidden
    marker = f"\n…[truncated: {hidden} more chars not shown]" if command else f"…(+{hidden} chars)"
    return drawn.text + marker, True


def _strings_in(value: Any) -> tuple[list[str], bool]:
    """值裡所有的字串（含 dict 的鍵，迭代不遞迴）；第二個值：超過層數、節點或字數的上限。"""
    found: list[str] = []
    stack: list[tuple[Any, int]] = [(value, 0)]
    nodes = chars = 0
    while stack:
        node, depth = stack.pop()
        nodes += 1
        if nodes > _PROBLEM_MAX_NODES or depth > _PROBLEM_MAX_DEPTH:
            return found, True
        if isinstance(node, str):
            chars += len(node)
            if chars > _PROBLEM_MAX_CHARS:
                return found, True
            found.append(node)
        elif isinstance(node, Mapping):
            stack.extend((item, depth + 1) for pair in node.items() for item in pair)
        elif isinstance(node, (list, tuple, set, frozenset)):
            stack.extend((item, depth + 1) for item in node)
    return found, False


def _dependency_line_break(value: Any) -> bool:
    """依賴清單裡任何字串（含 dict 的鍵與巢狀的值）有換行：寫進 requirements.txt 會多出一行.

    pip 用 splitlines 讀；寫成 dict 時演化工具用換行接起來的是它的鍵，所以鍵也要看。
    """
    texts, _ = _strings_in(value)
    return any("\n" in text for text in texts)


def _card_problems(args: Mapping[Any, Any], tool: str) -> tuple[str, ...]:
    """卡片畫不出執行端讀法的地方（整段原始值，含卡上截掉的部分；ADR-0346）."""
    found: list[str] = []
    has_command = "command" in args
    for key, value in args.items():
        name = single_line(str(key))[:_FOLDED_LOG_NAME_CHARS]
        executed = _executed_field(key, tool, has_command=has_command)
        texts, too_big = _strings_in(value)
        reasons = [*card_text.problems(str(key), executed=False)]
        for text in texts:
            reasons += card_text.problems(text, executed=executed)
        if too_big:
            reasons.append("arguments too large or too deeply nested")
        dependencies = key in APPROVAL_DEPENDENCY_ARGS.get(tool, ())
        if dependencies and _dependency_line_break(value):
            reasons.append("line break inside a dependency")
        found += [f"{name}: {reason}" for reason in dict.fromkeys(reasons)]
    return tuple(found)


def card_arguments(
    args: Mapping[Any, Any],
    *,
    tool: str = "",
    fields: tuple[str, ...] | None = None,
    reserved: frozenset[str] = NATIVE_CARD_RESERVED,
    unisolated: bool = False,
) -> CardArguments:
    """審批卡上的參數與有沒有截斷，一次算出（純函式，不改 ``args``）.

    ``fields`` 是這個工具宣告的欄位（照模型看到的那份定義）；拿不到或是空的就走保守規則：
    其他欄位照原本的順序列，只把系統鍵、數字鍵與同名的收起列收起來。``reserved`` 是執行時
    系統會蓋掉的鍵（內建與記憶工具用 ``NATIVE_CARD_RESERVED``，MCP 用 ``MCP_CARD_RESERVED``）。

    值的寫法（``card_text.render``，ADR-0346）：看不見的字畫成 ``⟨U+XXXX⟩``，只有 LF 換行；
    ``command`` 這類內容欄位保留多行、到 8 KB；依賴清單這類長清單也到 8 KB、排在一般欄位之後、
    內容欄位之前；其他欄位的 LF 畫成 ``⏎``、到 200 字；``unisolated``（去處是未隔離）時每個值
    到 64 KiB。參數名稱另外把空白與 tab 也畫成記號。收起的項目各自寫成 JSON、短的在前接成最後
    一列，也照一般欄位截斷；這一列被截也算截斷。``unshowable`` 看整段原始值（``_card_problems``）。
    """
    declared = {name: index for index, name in enumerate(fields)} if fields else None
    position = {key: index for index, key in enumerate(args)}
    fold = {key: _folded(key, declared, reserved) for key in args}
    folded = [key for key, hidden in fold.items() if hidden]
    listed = sorted(
        (key for key, hidden in fold.items() if not hidden),
        key=lambda key: (_card_rank(key, tool), (declared or position)[key]),
    )
    preview: dict[str, Any] = {}
    truncated = False
    for key in listed:
        value = args[key]
        label = card_text.render(key, multiline=False, limit=None, name=True).text
        if value is None or isinstance(value, (bool, int, float)):
            preview[label] = value
            continue
        text = value if isinstance(value, str) else str(value)
        limit = _preview_limit(key, unisolated=unisolated, tool=tool)
        preview[label], cut = _shown(
            text, limit, multiline=_content_field(key, tool), command=key == "command"
        )
        truncated = truncated or cut
    if folded:
        row = ", ".join(sorted((_folded_item(k, args[k]) for k in folded), key=len))
        limit = APPROVAL_UNISOLATED_PREVIEW_LIMIT if unisolated else APPROVAL_PREVIEW_LIMIT
        preview[CARD_OTHER_FIELDS_KEY], cut = _shown(row, limit, multiline=False, command=False)
        truncated = truncated or cut
    system_keys = tuple(key for key in folded if isinstance(key, str) and key in reserved)
    return CardArguments(preview, truncated, system_keys, _card_problems(args, tool))


def approval_card_incomplete(
    args: Mapping[Any, Any],
    *,
    unisolated: bool = False,
    tool: str = "",
    fields: tuple[str, ...] | None = None,
    reserved: frozenset[str] = NATIVE_CARD_RESERVED,
) -> bool:
    """審批卡沒有照實顯示全部：有參數被截斷，或有畫不出執行端讀法的地方（``card_arguments``）。

    ``git_write`` 自己的檢查用（只給驗證過的參數、不帶欄位清單）。執行器不另算：卡片、截斷與
    畫不出來在 ``await_human_approval`` 同一次算出（ADR-0345、ADR-0346）。
    """
    card = card_arguments(args, tool=tool, fields=fields, reserved=reserved, unisolated=unisolated)
    return card.truncated or bool(card.unshowable)


def _log_folded_reserved(tool: str, names: tuple[str, ...]) -> None:
    """有系統鍵被收起時記一筆：只記名稱（模型給的，單行、有上限），不記值。"""
    if not names:
        return
    shown = [single_line(name)[:_FOLDED_LOG_NAME_CHARS] for name in names[:_FOLDED_LOG_MAX_NAMES]]
    logger.warning(
        "🗂️ Approval card folded system keys for %s: %s%s",
        single_line(tool)[:_FOLDED_LOG_NAME_CHARS],
        ", ".join(shown),
        f" (+{len(names) - len(shown)} more)" if len(names) > len(shown) else "",
    )


def _log_unshowable(tool: str, reasons: tuple[str, ...]) -> None:
    """卡片畫不出來、不跳卡時記一筆：名稱與原因（單行、有上限），不記值。"""
    shown = [
        single_line(reason)[:_UNSHOWABLE_LOG_CHARS] for reason in reasons[:_FOLDED_LOG_MAX_NAMES]
    ]
    logger.warning(
        "🙈 Approval card cannot show %s's arguments as executors read them; nobody was asked: "
        "%s%s",
        single_line(tool)[:_FOLDED_LOG_NAME_CHARS],
        "; ".join(shown),
        f" (+{len(reasons) - len(shown)} more)" if len(reasons) > len(shown) else "",
    )


# 經過核准才執行的工具，結果後面附一行說是誰放行的（ADR-0318 決定 10）；給模型看的固定文字
APPROVED_BY_PERSON_NOTE: Final = (
    "[Approval: a person approved this call on the approval card in the chat.]"
)
APPROVED_BY_REVIEWER_NOTE: Final = (
    "[Approval: the Auto reviewer approved this call; no person approved it.]"
)
# 審查員轉人時的理由是模型寫的：單行、中和、有上限才交給主代理。審查員解析時已截過一次
# （``attended_verdict.VERDICT_REASON_MAX_CHARS``），中和會讓字變多，這裡在中和之後再截一次
MAX_REVIEW_REASON_CHARS: Final = 300
# 這一輪被停止時，還在等人的卡多久看一次（ADR-0318 決定 11）
APPROVAL_STOP_CHECK_SECONDS: Final = 0.5
STOPPED_RESOLVER: Final = "touka:turn-stopped"
# 超過 1 小時沒操作而收回的卡（ADR-0366）：不算人說「不」，統計記 lapsed，和停止分開
LAPSED_RESOLVER: Final = "touka:presence-lapsed"
PRESENCE_LAPSED_VERDICT: Final = "lapsed"  # 等於核准卡統計的結局 ``lapsed``
# 等卡期間情況變了（C4）：核准的不再是卡上那條，什麼都不執行；原因碼 ``approval_card_stale``
CARD_STALE: Final = "card_stale"
# 對話的專案讀不到（C4）：和任何專案都不相等，核准時一定作廢
PROJECT_UNREAD: Final = object()


def card_waits_for_owner(ctx: Mapping[str, Any]) -> bool:
    """C4：有人在場的網頁那一輪，卡片等到人按、停止、這一輪結束或降級；其他照舊 180 秒.

    心跳、派工、子代理、沒有回覆串流的請求不算（``attended_turn``）；舊路徑（IDE）沒有入口能重新
    計時，也不算（``on_web_stream``）。開關關掉或讀不到時照舊。
    """
    switch = autonomy_service.relaxations().card_waits_for_owner
    return switch and attended_turn(ctx) and on_web_stream(ctx)


async def card_project(ctx: Mapping[str, Any], session_id: str | None) -> object:
    """這一輪的專案，連世代與資料夾；沒有專案是 None，讀不到回 ``PROJECT_UNREAD``（C4）.

    只比編號不夠：專案可以改指別的資料夾、編號不變，核准的動作會在新的資料夾執行。安全判斷也
    不能用出錯回 None 的查詢：讀不到和「沒有專案」要分開。
    """
    try:
        project_id = await usable_project(ctx, await session_project_id_strict(ctx, session_id))
        return await read_project_generation(project_id) if project_id else None
    except Exception:
        logger.warning("The conversation's project could not be read for an approval card")
        return PROJECT_UNREAD


def escalation_note(reason: str | None) -> str | None:
    """審查員把這個動作轉給人的理由；沒有理由時是 None。"""
    if not reason:
        return None
    text = single_line(neutralize_hook_text(reason))[:MAX_REVIEW_REASON_CHARS]
    return f"[The Auto reviewer asked a person to decide because: {text}]"


def approval_note(*, person: bool, reviewer: bool, review_reason: str | None) -> str:
    """誰放行的；人按的優先，人看過時另附審查員轉人的理由。都沒有時是空字串。"""
    if person:
        escalation = escalation_note(review_reason)
        return APPROVED_BY_PERSON_NOTE + (f"\n{escalation}" if escalation else "")
    return APPROVED_BY_REVIEWER_NOTE if reviewer else ""


def with_approval_note(result_text: str, note: str) -> str:
    """接在工具結果後面；結構化 JSON 結果改加 ``approval`` 鍵（和 hook 輸出同樣做法）。"""
    if not note:
        return result_text
    if tool_errors.is_structured_payload(result_text):
        try:
            data = json.loads(result_text)
        except (ValueError, RecursionError):
            data = None
        if isinstance(data, dict) and "approval" not in data:  # 已經有這個鍵就不覆蓋
            data["approval"] = note
            return json.dumps(data, ensure_ascii=False)
    return f"{result_text}\n\n{note}"


# 卡片畫不出來時給模型的說明（固定文字，不回顯參數；ADR-0346）
_CARD_UNSHOWABLE_DETAIL: Final = (
    "The approval card cannot show these arguments the way a shell or interpreter would read "
    "them, so no person was asked and nothing ran. Causes: a line-break character other than "
    "LF or CRLF (form feed, vertical tab, a lone carriage return, U+2028 and similar); in a "
    "command, its args, code or a dependency list, a '#' right after something other than a "
    "space, a line start or a plainly visible character (an invisible character, an emoji, "
    "full-width punctuation or a right-to-left letter), or a line-end backslash or backtick "
    "followed by anything before the line break; a line break inside a dependency; or "
    "arguments too large or too deeply nested. Rewrite the call without them (for example "
    "printf '\\f', a space before '#', half-width punctuation, no trailing characters after a "
    "line-end backslash). If text to be written to a file must stay exactly as it is, stop "
    "and tell the user instead of changing it."
)


_DENIED_SUGGESTION: Final = (
    "Do not retry the same call; explain the situation to the user or propose a safer alternative."
)
# 依結局另給的建議（C4）：逾時是沒人回答、作廢是情況變了，其他照共用的說法
_DENIED_SUGGESTIONS: Final[dict[str, str]] = {
    "timeout": (
        "Do something else or wrap up the turn; do not rephrase or split the call to get "
        "around the approval."
    ),
    CARD_STALE: (
        "If it is still needed, call it once more so a new card shows the current situation; "
        "do not change the call to get around the approval."
    ),
}


def approval_denied_error(
    name: str, verdict: str, review_reason: str | None = None, *, detail: str | None = None
) -> str:
    """審批未通過的模型面結構化錯誤.

    verdict ∈ rejected/cancelled/timeout/queue_full/isolation_*/card_unshowable/card_stale；
    審查員轉人時附上它的理由（ADR-0318）。``detail`` 換掉預設說明：審批卡以外的核准畫面
    （演化部署、技能安裝）畫不出來時，要改的不是這次呼叫的參數（ADR-0347）。
    """
    detail = detail or {
        "rejected": "The user rejected this tool call.",
        "cancelled": (
            "The approval was cancelled before anyone decided (the card was closed or the turn "
            "was stopped)."
        ),
        "timeout": "The approval request timed out with no human decision: nobody answered.",
        "queue_full": "The approval queue is full; the call was auto-rejected.",
        ISOLATION_UNACKNOWLEDGED: (
            "The approval did not confirm the isolation shown on the card, so it does not "
            "count as consent."
        ),
        ISOLATION_INCOMPLETE: (
            "It would run without isolation, and the card cannot show everything that would "
            "run (an argument over 64 KiB, or code that is not in the arguments), so it cannot "
            "be approved."
        ),
        CARD_UNSHOWABLE: _CARD_UNSHOWABLE_DETAIL,
        CARD_STALE: (
            "While the card was waiting, the conversation's project, the tool's permission or "
            "server, the isolation, or the policy result changed, so this approval no longer "
            "matches what the card showed; nothing ran."
        ),
    }.get(verdict, "Approval was not granted.")
    escalation = escalation_note(review_reason)
    if escalation:
        detail = f"{detail} {escalation}"
    return tool_errors.build_tool_error(
        tool_errors.PERMISSION_DENIED,
        f"Tool '{name}' was not approved: {detail}",
        suggestion=_DENIED_SUGGESTIONS.get(verdict, _DENIED_SUGGESTION),
        denied_tool=name,
        reason=f"approval_{verdict}",
    )


def presence_lapsed_error(name: str, ctx: Mapping[str, Any]) -> str:
    """這一輪降級（你先離開了，或超過 1 小時沒有操作；ADR-0366、C4）：改用沒人在場的規則.

    不是使用者拒絕；使用者下一次操作就恢復。建議照沒人在場的說法（子代理交回派它的主代理）。
    """
    return tool_errors.build_tool_error(
        tool_errors.PERMISSION_DENIED,
        f"Tool '{name}' was not run: the user stepped away, or has not done anything in this "
        "conversation for over an hour, so this turn now follows the rules for when nobody is "
        "present.",
        suggestion=f"Do not retry or work around this call; {no_human_followup(ctx)}.",
        denied_tool=name,
        reason=PRESENCE_LAPSED,
    )


def human_only_unavailable_error(name: str, reason: str | None, *, suggestion: str) -> str:
    """HUMAN_ONLY（硬地板，ADR-0246）無人在場的模型面錯誤：不能靠切模式或審查員放行。

    ``suggestion`` 依情境由執行器給（子代理交回主代理、其他寫進回覆或看板，ADR-0316）。
    """
    return tool_errors.build_tool_error(
        tool_errors.PERMISSION_DENIED,
        f"{reason or 'Hard floor'}. Tool '{name}' cannot run without a human, and no human "
        "is present in this session.",
        suggestion=suggestion,
        denied_tool=name,
        reason="human_only",
    )


# Auto 審查員不准時錯誤 JSON 的 reason（執行器據此送「審查員不准」的小提示，chat-readability A2）
AUTO_REVIEW_DENIED_REASON = "auto_review_denied"


def turn_stopped_error(name: str, *, suggestion: str | None = None) -> str:
    """已按停止或這一輪已結束（ADR-0354、ADR-0318）：不跳卡、不開始下一步；停止不算被拒.

    ``suggestion`` 由執行器依情境給（子代理交回派它的主代理）；沒給用預設說法。
    """
    return tool_errors.build_tool_error(
        tool_errors.PERMISSION_DENIED,
        f"This turn was stopped or has ended; '{name}' was not run, or did not go on to its "
        "next step.",
        suggestion=suggestion or "Do not retry; wait for the user's next message.",
        denied_tool=name,
        reason=STOPPED_REASON,
    )


def person_first_error(name: str) -> str:
    """心跳做到一半有人說了話：還沒開始的這一步不做，之後再跑（ADR-0388）；不算被拒."""
    return tool_errors.build_tool_error(
        tool_errors.PERMISSION_DENIED,
        f"Someone just asked for a reply in this conversation, so '{name}' was not run.",
        suggestion="That reply goes first; this run continues afterwards.",
        denied_tool=name,
        reason=PERSON_FIRST_REASON,
    )


def auto_review_denied_error(name: str, reason: str, *, suggestion: str | None = None) -> str:
    """Auto 審查員判 deny（ADR-0246 U2c-3）：不執行、不跳卡。

    ``suggestion`` 由執行器依情境給（子代理交回派它的主代理，ADR-0333）；沒給用預設說法。
    """
    return tool_errors.build_tool_error(
        tool_errors.PERMISSION_DENIED,
        f"Tool '{name}' was refused by the Auto reviewer: {reason}",
        suggestion=suggestion
        or "Do not retry or work around this call; explain the refusal to the user.",
        denied_tool=name,
        reason=AUTO_REVIEW_DENIED_REASON,
        touka_error_code=ErrorCode.AUTO_REVIEW_DENIED.value,
    )


def auto_review_no_human_error(
    name: str, reason: str, *, headless_terminal: bool, suggestion: str
) -> str:
    """要審的動作沒被審查員放行（轉人），但這次沒有人在場：拒絕（建議由執行器依情境給）。"""
    code = (
        ErrorCode.AUTO_REVIEW_HEADLESS_TERMINAL
        if headless_terminal
        else ErrorCode.AUTO_REVIEW_UNAVAILABLE
    )
    return tool_errors.build_tool_error(
        tool_errors.PERMISSION_DENIED,
        f"{reason} Tool '{name}' needs a human decision, and no human is present in this session.",
        suggestion=suggestion,
        denied_tool=name,
        reason="auto_review_headless_terminal" if headless_terminal else "auto_review_escalated",
        touka_error_code=code.value,
    )


def window_unshowable(
    name: str, reasons: tuple[str, ...], *, detail: str | None = None
) -> str | None:
    """審批卡以外的核准畫面畫不出來：記一筆、回模型面的拒絕；沒有問題回 None（ADR-0347）。"""
    if not reasons:
        return None
    _log_unshowable(name, reasons)
    return approval_denied_error(name, CARD_UNSHOWABLE, detail=detail)


def _refuse_unshowable(name: str, card: CardArguments) -> bool:
    """卡片畫不出執行端讀法：記一筆、不跳卡（ADR-0346）。"""
    if not card.unshowable:
        return False
    _log_unshowable(name, card.unshowable)
    return True


@dataclass
class _CardTrace:
    """一張卡走到哪裡：推出去了沒、誰解算的（統計用，ADR-0355）。"""

    shown: bool = False
    resolver_id: str | None = None


async def await_human_approval(
    *,
    stats: CardStatsTag,
    name: str,
    args: dict[str, Any],
    call_id: str,
    agent_id: str,
    session_id: str | None,
    risk: str,
    emit: EventSink,
    review_reason: str | None = None,
    hook_reason: str | None = None,
    human_only: bool = False,
    on_card_shown: Callable[[], None] | None = None,
    tool_preview: ToolPreview | None = None,
    on_resolved: Callable[[ApprovalResolution], Awaitable[None]] | None = None,
    stopped: Callable[[], bool] | None = None,
    card_fields: tuple[str, ...] | None = None,
    card_reserved: frozenset[str] = NATIVE_CARD_RESERVED,
    on_card_truncated: Callable[[bool], None] | None = None,
    lapsed: Callable[[], bool] | None = None,
    waits_for_owner: bool = False,
    recheck: Callable[[], Awaitable[str | None]] | None = None,
) -> str:
    """回 "approved" 或沒核准的原因（``approval_denied_error`` 的 verdict，或 "lapsed"）。

    卡片畫不出執行端讀法時（``CardArguments.unshowable``，ADR-0346）不登記、不推卡，直接回
    ``card_unshowable``，和佇列滿一樣。
    先登記後推卡（避免極速 approve 撞 404）；解算事件一律回推（含逾時），卡片狀態可收斂。
    卡上帶 Auto 審查員轉人的理由與「只有人能核准」標記（有值才帶，ADR-0246）；hook 要求人核准時
    另帶 hook 的理由（可為空字串，ADR-0292）。有預覽時卡上帶小幫手掃描到的清單，解算結果交給
    ``on_resolved``，由執行器判斷是不是配對的人看過整份清單才按的（ADR-0317）。``stopped``
    說這一輪被停止了時，還在等的卡收成「已取消」（ADR-0318）；一開始就已經停止（例如審查員還在
    想的時候按的）則不登記、不推卡、不通知，也沒有解算可記。

    卡上的參數照 ``card_fields``（這個工具宣告的欄位）與 ``card_reserved`` 排（ADR-0345）；
    預設上限下有沒有截斷交給 ``on_card_truncated``（執行器據此決定 MCP 的 ``human_approved``）。

    每張卡的結局記進核准卡統計（``stats`` 必填：為什麼跳卡、哪一種卡、無痕略過；ADR-0355）。
    推卡之後被取消記 ``abandoned``；推卡之前被取消不記。統計本身從不往外丟。

    ``lapsed`` 說這一輪超過 1 小時沒操作（ADR-0366）：一開始就成立時不登記、不推卡、不記統計，
    回 ``lapsed``；等著的卡在成立那一刻收回（解算者 ``LAPSED_RESOLVER``），也回 ``lapsed``。

    ``waits_for_owner``（``card_waits_for_owner`` 的結果，C4）：同時有 ``stopped`` 與 ``lapsed``
    兩個出口、這段對話長等的卡還沒滿時，卡片不設時限。``recheck`` 在核准那一刻重算（執行器重記帳本、
    重跑政策），回原因代碼就作廢（``card_stale``）。
    """
    if stopped is not None and stopped():
        return "cancelled"
    if lapsed is not None and lapsed():
        return PRESENCE_LAPSED_VERDICT
    trace = _CardTrace()
    try:
        verdict = await _card_round_trip(
            name=name,
            args=args,
            call_id=call_id,
            agent_id=agent_id,
            session_id=session_id,
            risk=risk,
            emit=emit,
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
            review_code=stats.review_code,
            trace=trace,
            lapsed=lapsed,
            waits_for_owner=waits_for_owner,
            recheck=recheck,
        )
    except BaseException as exc:
        if trace.shown:
            ended = "abandoned" if isinstance(exc, asyncio.CancelledError) else "other"
            approval_stats.record_card(stats, name, ended)
        raise
    approval_stats.record_card(
        stats,
        name,
        card_outcome(verdict, trace.resolver_id, stopped_resolver=STOPPED_RESOLVER),
    )
    return verdict


async def _card_round_trip(
    *,
    name: str,
    args: dict[str, Any],
    call_id: str,
    agent_id: str,
    session_id: str | None,
    risk: str,
    emit: EventSink,
    review_reason: str | None,
    hook_reason: str | None,
    human_only: bool,
    on_card_shown: Callable[[], None] | None,
    tool_preview: ToolPreview | None,
    on_resolved: Callable[[ApprovalResolution], Awaitable[None]] | None,
    stopped: Callable[[], bool] | None,
    card_fields: tuple[str, ...] | None,
    card_reserved: frozenset[str],
    on_card_truncated: Callable[[bool], None] | None,
    review_code: str | None,
    trace: _CardTrace,
    lapsed: Callable[[], bool] | None = None,
    waits_for_owner: bool = False,
    recheck: Callable[[], Awaitable[str | None]] | None = None,
) -> str:
    """登記、推卡、等人決定（``await_human_approval`` 的本體）。"""
    default = card_arguments(args, tool=name, fields=card_fields, reserved=card_reserved)
    if _refuse_unshowable(name, default):
        return CARD_UNSHOWABLE
    exec_id = f"appr_{uuid.uuid4().hex[:10]}"
    key = ConsentKey(agent_id, session_id or "", call_id)
    digest = consent_subject(name, args)  # 核准的一定是卡上那條（C4）
    isolation = await card_isolation(key, name)
    unisolated = isolation is not None and isolation.fallback == "direct"
    shown = (
        card_arguments(args, tool=name, fields=card_fields, reserved=card_reserved, unisolated=True)
        if unisolated
        else default
    )
    preview = shown.preview
    if on_card_truncated is not None:
        on_card_truncated(default.truncated)
    _log_folded_reserved(name, default.folded_reserved)
    if isolation is not None and unisolated:
        complete = name not in UNISOLATED_UNSHOWABLE_TOOLS and not shown.truncated
        isolation = replace(isolation, complete=complete)
    registered = await approval_service.register(
        exec_id,
        tool_name=name,
        agent_id=agent_id,
        session_id=session_id,
        arguments_preview=preview,
        interaction_schema=isolation.ack_schema() if isolation else None,
    )
    if not registered:
        return "queue_full"
    # 兩個出口缺一個就不長等，免得卡片永遠等下去（C4）
    exits = stopped is not None and lapsed is not None
    long_wait = waits_for_owner and exits and await approval_service.claim_long_wait(exec_id)

    await emit(
        tool_approval_request_event(
            exec_id=exec_id,
            call_id=call_id,
            tool=name,
            args_preview=preview,
            agent_id=agent_id,
            risk=risk,
            timeout_s=None if long_wait else DEFAULT_TIMEOUT_S,
            review_reason=review_reason,
            hook_reason=hook_reason,
            human_only=human_only,
            isolation=isolation.event_field() if isolation else None,
            preview=tool_preview.card_field() if tool_preview is not None else None,
            review_code=review_code,
            waits_for_owner=long_wait,
        )
    )
    trace.shown = True
    if on_card_shown is not None:
        on_card_shown()
    await emit({"type": "touka_status", "status": f"awaiting_approval: {name}"})

    resolution = await _resolution_unless_stopped(exec_id, stopped, lapsed)
    trace.resolver_id = resolution.resolver_id
    if on_resolved is not None:
        await on_resolved(resolution)
    verdict = APPROVAL_VERDICTS[resolution.decision]
    if resolution.resolver_id == LAPSED_RESOLVER:
        verdict = PRESENCE_LAPSED_VERDICT
    if verdict == "approved":
        verdict = await _approved_verdict(
            key=key,
            name=name,
            args=args,
            digest=digest,
            isolation=isolation,
            payload=resolution.response_payload,
            recheck=recheck,
            lapsed=lapsed,
        )
    await emit(
        tool_approval_resolved_event(exec_id=exec_id, call_id=call_id, tool=name, decision=verdict)
    )
    return verdict


async def _approved_verdict(
    *,
    key: ConsentKey,
    name: str,
    args: dict[str, Any],
    digest: str,
    isolation: CardIsolation | None,
    payload: dict[str, Any] | None,
    recheck: Callable[[], Awaitable[str | None]] | None,
    lapsed: Callable[[], bool] | None,
) -> str:
    """C4：核准那一刻重算；參數、專案、政策、隔離和跳卡時一樣，才照卡上的那樣記同意.

    到點那一刻別人按的核准照降級收回（請求者本人按會先重新計時，不會走到這裡）。``recheck`` 重記過
    帳本，這裡讀到的是新紀錄：執行器掉線、降級去處變了、紀錄過期而沒人重記，都作廢。
    """
    if lapsed is not None and lapsed():
        return PRESENCE_LAPSED_VERDICT
    if consent_subject(name, args) != digest:
        return CARD_STALE
    if recheck is not None and (why := await recheck()) is not None:
        label = single_line(name)[:_FOLDED_LOG_NAME_CHARS]
        logger.warning("Approval card for %s is void: %s changed while it waited", label, why)
        return CARD_STALE
    if isolation is None:
        return "approved"
    now = await card_isolation(key, name)
    if now is None or (now.level, now.fallback) != (isolation.level, isolation.fallback):
        return CARD_STALE
    return _isolation_verdict(key, isolation, payload)


async def note_human_rejection(
    ctx: Mapping[str, Any], session_id: str | None, resolution: ApprovalResolution
) -> None:
    """人按了拒絕或把卡關掉：這一輪算人又說了一次話（ADR-0356）；逾時不算.

    不記的話，代理人被拒後換個寫法再試，審查員看不到剛才那個「不」，會照預設放行。看著卡按停止也是
    「不」：那一輪結束了，不用計數，但之前說的話不能再當長期授權的依據（ADR-0357）。沒按停止、只是
    那一輪結束了（被新的一輪取代、超時）而收掉的卡不算。
    """
    if resolution.decision not in ("declined", "cancelled"):
        return
    if resolution.resolver_id == LAPSED_RESOLVER:  # 超過 1 小時沒操作而收回：沒有人說「不」
        return
    stopped = resolution.resolver_id == STOPPED_RESOLVER
    if stopped and not request_stopped(ctx):
        return
    await (remember_spoken if stopped else human_refused)(session_id, ctx.get(TURN_STREAM_ID))


async def _resolution_unless_stopped(
    exec_id: str,
    stopped: Callable[[], bool] | None,
    lapsed: Callable[[], bool] | None = None,
) -> ApprovalResolution:
    """等人決定；這一輪被停止時把卡收成「已取消」，不再空等到逾時。

    超過 1 小時沒操作（``lapsed``，ADR-0366）也收回，解算者另記 ``LAPSED_RESOLVER``；停止優先。
    """
    if stopped is None and lapsed is None:
        return await approval_service.wait_for_resolution(exec_id)
    waiter = asyncio.create_task(approval_service.wait_for_resolution(exec_id))
    try:
        while not waiter.done():
            await asyncio.wait({waiter}, timeout=APPROVAL_STOP_CHECK_SECONDS)
            if waiter.done():
                break
            if stopped is not None and stopped():
                await approval_service.resolve(
                    exec_id, resolver=STOPPED_RESOLVER, decision="cancelled"
                )
            elif lapsed is not None and lapsed():
                await approval_service.resolve(
                    exec_id, resolver=LAPSED_RESOLVER, decision="cancelled"
                )
        return waiter.result()
    finally:
        if not waiter.done():
            waiter.cancel()


class CommandApprover:
    """互審 ``verification_cmd`` 的逐條人類審批（B2）：每條需要核准的指令各跳一張卡.

    依賴反轉：``evidence.policy_command_gate`` 只看到 ``await approver(cmd) -> 審批結果``。
    每次問人用自己的步驟 id ``<request_review id>:verify:<n>``（n 依問人順序從 1 起），
    前端各自成一步：核准 → ``tool_start``，跑完由 ``finish`` 收尾；拒絕／逾時／佇列滿 →
    該步驟以 permission_denied 結束，指令不執行。
    """

    # 卡片與稽核的工具名：驗證指令與 execute_command 走同一套終端政策（SP1）
    tool_name = "execute_command"

    def __init__(
        self,
        *,
        emit: EventSink,
        parent_call_id: str,
        agent_id: str,
        session_id: str | None,
        identity: AgentIdentity | None = None,
        ctx: Mapping[str, Any] | None = None,
    ) -> None:
        """綁定本次 request_review 的事件出口與步驟 id 前綴；有身分才記隔離層級與同意。"""
        self._emit = emit
        self._parent_call_id = parent_call_id
        self._agent_id = agent_id
        self._session_id = session_id
        self._identity = identity
        self._ctx = ctx or {}
        self._asked = 0
        self._open: list[tuple[str, str]] = []  # 已核准、尚未收尾的（步驟 id, 指令）
        self._consent_keys: dict[str, ConsentKey] = {}  # 指令 → 它最近一張卡的帳本鍵

    def _result(self, call_id: str, cmd: str, error_class: str | None, text: str) -> dict[str, Any]:
        return ToolCallEvent(
            call_id=call_id,
            tool_name=self.tool_name,
            arguments={"command": cmd},
            status="error" if error_class else "ok",
            error_class=error_class,
            result_text=text,
        ).to_result_sse()

    async def __call__(
        self,
        cmd: str,
        *,
        review_reason: str | None = None,
        human_only: bool = False,
        review_code: str | None = None,
    ) -> str:
        """為這一條指令跳卡並等人類決定；回審批結果（"approved"|"rejected"|"timeout"|…）。

        卡上帶 Auto 審查員轉人的理由與底線的「只有人能核准」（和 executor 的終端卡一致）。
        ``review_code`` 是審查員轉人時的原因碼（沒送審是 None）：統計和工具卡用同一套分類
        （ADR-0355）；ctx 缺無痕旗標時不記。
        """
        self._asked += 1
        call_id = f"{self._parent_call_id}:verify:{self._asked}"
        args = {"command": cmd}
        recheck: Callable[[], Awaitable[str | None]] | None = None
        if self._identity is not None:
            # 政策時：記下這條指令的層級與 subject（卡片據此標示隔離，核准時記同意）
            decision = await self._level(self._identity, call_id, args)
            self._consent_keys[cmd] = ConsentKey.of(self._identity, self._session_id, call_id)
            project = await card_project(self._ctx, self._session_id)
            before = (decision.level, decision.refused_reason, project)
            recheck = partial(self._recheck, self._identity, call_id, args, before)
        reviewed = review_code is not None
        verdict = await await_human_approval(
            stats=CardStatsTag(
                reason=card_reason(human_only=human_only, hook=False, reviewed=reviewed),
                surface="verification_cmd",
                skip=skip_for(self._ctx),
                review_code=normalize_review_code(review_code) if reviewed else None,
            ),
            name=self.tool_name,
            args=args,
            call_id=call_id,
            agent_id=self._agent_id,
            session_id=self._session_id,
            risk="dangerous",  # 只有政策判 CONFIRM／REVIEW／HUMAN_ONLY 的指令會問人
            emit=self._emit,
            review_reason=review_reason,
            human_only=human_only,
            on_card_shown=lambda: notify_approval_card(self._ctx, self.tool_name),
            on_resolved=lambda done: note_human_rejection(self._ctx, self._session_id, done),
            stopped=lambda: own_turn_over(self._ctx),
            lapsed=lambda: turn_lapsed(self._ctx, get_current_epoch()),
            waits_for_owner=card_waits_for_owner(self._ctx),
            recheck=recheck,
        )
        if verdict == "approved":
            self._open.append((call_id, cmd))
            await self._emit(tool_start_event(call_id=call_id, tool=self.tool_name, args=args))
            return verdict
        denied = (
            presence_lapsed_error(self.tool_name, self._ctx)
            if verdict == PRESENCE_LAPSED_VERDICT
            else approval_denied_error(self.tool_name, verdict)
        )
        await self._emit(self._result(call_id, cmd, tool_errors.PERMISSION_DENIED, denied))
        if verdict == PRESENCE_LAPSED_VERDICT:
            await waiting_list.note(self._ctx, tool=self.tool_name, code=PRESENCE_LAPSED, args=args)
        return verdict

    async def _level(
        self, identity: AgentIdentity, call_id: str, args: dict[str, Any]
    ) -> LevelDecision:
        return await policy_level(
            identity, self._ctx, self._session_id, call_id, tool=VERIFY_ACTION, args=args
        )

    async def _recheck(
        self, identity: AgentIdentity, call_id: str, args: dict[str, Any], before: tuple[Any, ...]
    ) -> str | None:
        """核准那一刻（C4）：專案沒換、角色還能用互審，重記帳本並重算層級；政策由互審的閘接著重跑."""
        project = await card_project(self._ctx, self._session_id)
        if project is PROJECT_UNREAD or project != before[2]:
            return "project"
        if not permission_service.resolve_grants(identity.agent_role).tools.allows(TASK_LIST_TOOL):
            return "role"
        # 同時重記帳本，take_consent 之後拿得到
        decision = await self._level(identity, call_id, args)
        if (decision.level, decision.refused_reason) != before[:2]:
            return "isolation"
        return None

    def take_consent(self, cmd: str) -> ExecutionGrant | None:
        """執行前取回這條指令的 grant（subject 綁指令本身；只能一次）。"""
        key = self._consent_keys.pop(cmd, None)
        if key is None:
            return None
        return consent_ledger.take(key, subject=consent_subject(VERIFY_ACTION, {"command": cmd}))

    async def finish(self, summary: str | None) -> None:
        """為每個已核准、還沒收尾的步驟推結果；``summary`` 為 None＝審查中途失敗。"""
        failed = tool_errors.build_tool_error(
            tool_errors.INTERNAL_ERROR,
            "The review stopped before this verification step finished.",
            suggestion="Tell the user the review did not complete; re-run request_review.",
        )
        for call_id, cmd in self._open:
            if summary is None:
                await self._emit(self._result(call_id, cmd, tool_errors.INTERNAL_ERROR, failed))
            else:
                await self._emit(self._result(call_id, cmd, None, summary))
        self._open.clear()
