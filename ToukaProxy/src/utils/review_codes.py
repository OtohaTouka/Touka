"""核准卡統計的固定分類碼（單一來源，純函式；ADR-0355）.

審查員的原因碼（``auto_reviewer.ReviewOutcome.code``）有兩種是開放字串（``failed:{x}``、
``project_rules_failed:{x}``），這裡把它們正規化成封閉的集合，統計檔、端點回應與卡片事件都只用
這裡的碼。卡的分類拆成兩欄：為什麼跳卡（``CardReason``）與哪一種卡（``CardSurface``）。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final, Literal, get_args

from src.utils.command_safety import DynamicShellKind

if TYPE_CHECKING:
    from collections.abc import Mapping

ReviewCode = Literal[
    "model",
    "project_rules",
    "project_rules_unreadable",
    "project_rules_failed",
    "headless_terminal",
    "headless_tool",
    "unconfigured",
    "unwired",
    "busy",
    "stopped",
    "action_too_large",
    "p7_breaker",
    "p7_breaker_total",
    "p7_no_parent_turn",
    "interjected",
    "scope_changed",
    "failed_timeout",
    "failed_unparseable",
    "failed_other",
    "failed_not_sent",
    "failed_unknown",
    "other",
]
REVIEW_CODES: Final[tuple[str, ...]] = get_args(ReviewCode)

# 真的問了模型的碼；其餘都是沒問（有沒有問看碼，不看花費：逾時時花費也是 0）
ASKED_MODEL: Final = frozenset(
    {
        "model",
        "project_rules",
        "project_rules_unreadable",
        "project_rules_failed",
        "interjected",
        "scope_changed",
        "failed_timeout",
        "failed_unparseable",
        "failed_other",
    }
)
NOT_ASKED: Final = frozenset(
    {
        "headless_terminal",
        "headless_tool",
        "unconfigured",
        "unwired",
        "busy",
        "stopped",
        "action_too_large",
        "p7_breaker",
        "p7_breaker_total",
        "p7_no_parent_turn",
        "failed_not_sent",
        "failed_unknown",
        "other",
    }
)

# ``failed:{x}`` 的 x → 碼。x 來自 ``completion`` 的失敗原因與審查員自己的三個字。
# 收到回應之後才失敗的算問了；送出前就失敗的算沒問；分不出來的保守算沒問。
FAILURE_CODES: Final[dict[str, ReviewCode]] = {
    "timeout": "failed_timeout",
    "unparseable": "failed_unparseable",
    "max_tokens": "failed_other",
    "context_too_long": "failed_other",
    "refusal": "failed_other",
    "safety": "failed_other",
    "unknown_stop": "failed_other",
    "upstream": "failed_other",
    "over_budget": "failed_not_sent",
    "model_unavailable": "failed_not_sent",
    "missing_credentials": "failed_not_sent",
    "internal": "failed_unknown",
    "reviewer_error": "failed_unknown",
}
_FAILED_PREFIX: Final = "failed"
_RULES_FAILED_PREFIX: Final = "project_rules_failed"

CardReason = Literal["auto_review", "policy", "human_only", "hook"]
CardSurface = Literal["tool", "verification_cmd"]
CardOutcome = Literal[
    "approved",
    "rejected",
    "stopped",
    "closed",
    "timeout",
    "queue_full",
    "card_unshowable",
    "isolation_unacknowledged",
    "isolation_incomplete",
    "lapsed",  # 改用沒人在場的規則而收回：先離開或超過 1 小時沒操作（ADR-0366、C4）
    "card_stale",  # 等卡期間情況變了，核准時作廢（C4，ADR-0370）
    "abandoned",
    "other",
]
CARD_REASONS: Final[tuple[str, ...]] = get_args(CardReason)
CARD_SURFACES: Final[tuple[str, ...]] = get_args(CardSurface)
CARD_OUTCOMES: Final[tuple[str, ...]] = get_args(CardOutcome)
# 授權清單的變動（ADR-0357）：記下、撤銷、來源已經在清單裡、條件不符沒記下
GrantCode = Literal["grant_created", "grant_revoked", "grant_exists", "grant_rejected"]
GRANT_CODES: Final[tuple[str, ...]] = get_args(GrantCode)
GRANT_CREATED: Final = "grant_created"
GRANT_REVOKED: Final = "grant_revoked"
GRANT_EXISTS: Final = "grant_exists"
GRANT_REJECTED: Final = "grant_rejected"
# 沒有跳卡就被擋的一次（舊終端通道，ADR-0355 第二批 A3）：碼放在結局那一欄
BlockCode = Literal["yolo_chained", "no_approval_channel", "legacy_unisolated"]
BLOCK_CODES: Final[tuple[str, ...]] = get_args(BlockCode)
# 沒問審查員就放行的一次（ADR-0371）：Auto 下只看不改的終端指令；碼放在結局那一欄
AutoAllowCode = Literal["readonly_command"]
AUTO_ALLOW_CODES: Final[tuple[str, ...]] = get_args(AutoAllowCode)
StatsKind = Literal["review", "card", "grant", "block", "auto_allow"]
STATS_KINDS: Final[tuple[str, ...]] = get_args(StatsKind)
StatsVerdict = Literal["allow", "escalate", "deny", ""]
STATS_VERDICTS: Final[tuple[str, ...]] = get_args(StatsVerdict)

# 卡片解算的結果（``await_human_approval`` 的回傳值）→ 結局；cancelled 另看解算者
_DIRECT_OUTCOMES: Final = frozenset(CARD_OUTCOMES) - {"stopped", "closed", "abandoned", "other"}

OTHER_TOOL: Final = "other"
# 英數開頭，所以不會有試算表公式開頭（= + - @）；MCP 工具名來自外部伺服器
_TOOL_NAME: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")


def normalize_review_code(code: object) -> ReviewCode:
    """審查員的原因碼 → 封閉的分類碼；不認得的一律 ``other``."""
    if not isinstance(code, str):
        return "other"
    head, sep, tail = code.partition(":")
    if sep:
        if head == _FAILED_PREFIX:
            return FAILURE_CODES.get(tail, "failed_unknown")
        if head == _RULES_FAILED_PREFIX:
            return "project_rules_failed"
        return "other"
    return _as_review_code(code)


def _as_review_code(code: str) -> ReviewCode:
    for known in REVIEW_CODES:
        if known == code:
            return known  # type: ignore[return-value]
    return "other"


def asked_model(code: ReviewCode) -> bool:
    """這個碼是不是真的問了模型."""
    return code in ASKED_MODEL


def card_reason(*, human_only: bool, hook: bool, reviewed: bool) -> CardReason:
    """為什麼跳卡：幾個條件同時成立時照固定順序，底線 ＞ hook ＞ 審查員轉人 ＞ 其他."""
    if human_only:
        return "human_only"
    if hook:
        return "hook"
    if reviewed:
        return "auto_review"
    return "policy"


def card_outcome(verdict: object, resolver_id: object, *, stopped_resolver: str) -> CardOutcome:
    """``await_human_approval`` 的回傳值 → 卡的結局；被停止收掉的取消另記 ``stopped``."""
    if verdict == "cancelled":
        return "stopped" if resolver_id == stopped_resolver else "closed"
    if isinstance(verdict, str) and verdict in _DIRECT_OUTCOMES:
        for known in CARD_OUTCOMES:
            if known == verdict:
                return known  # type: ignore[return-value]
    return "other"


def stats_tool_name(name: object) -> str:
    """工具名合乎固定樣式才照寫，否則 ``other``（統計不收自由文字）."""
    if isinstance(name, str) and _TOOL_NAME.fullmatch(name):
        return name
    return OTHER_TOOL


def is_stats_tool_name(name: str) -> bool:
    """讀回統計檔時再驗一次工具名."""
    return name == OTHER_TOOL or _TOOL_NAME.fullmatch(name) is not None


# 只有人能核准的原因（ADR-0355 第二批 A3）：``models/safety.py`` 產生 HUMAN_ONLY 的地方各自寫進
# ``PolicyDecision.metadata[HUMAN_ONLY_KEY]``，統計只讀這個鍵。底線碼寫成字面值（測試核對它和
# ``hard_floor.FloorCategory`` 一致），動態 shell 的幾類來自 ``command_safety``。
HUMAN_ONLY_KEY: Final = "human_only"
HUMAN_ONLY_UNISOLATED: Final = "unisolated"
HumanOnlyDetail = Literal[
    "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "unisolated", DynamicShellKind, "other"
]
HUMAN_ONLY_DETAILS: Final[tuple[str, ...]] = get_args(HumanOnlyDetail)


def human_only_detail(metadata: Mapping[str, object]) -> HumanOnlyDetail:
    """決策寫下的原因 → 封閉的碼；沒寫或不認得的一律 ``other``."""
    value = metadata.get(HUMAN_ONLY_KEY)
    for known in HUMAN_ONLY_DETAILS:
        if known == value:
            return known  # type: ignore[return-value]
    return "other"
