"""核准卡統計的分類碼（ADR-0355）：封閉集合、正規化、與審查員和 completion 的原因對得上."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import get_args

import pytest
from src.services import completion
from src.services.approval_flow import CARD_UNSHOWABLE, STOPPED_RESOLVER
from src.services.approval_service import APPROVAL_VERDICTS
from src.utils import review_codes
from src.utils.command_safety import DynamicShellKind
from src.utils.hard_floor import FloorCategory
from src.utils.review_codes import (
    ASKED_MODEL,
    BLOCK_CODES,
    CARD_OUTCOMES,
    FAILURE_CODES,
    HUMAN_ONLY_DETAILS,
    HUMAN_ONLY_KEY,
    NOT_ASKED,
    REVIEW_CODES,
    asked_model,
    card_outcome,
    card_reason,
    human_only_detail,
    is_stats_tool_name,
    normalize_review_code,
    stats_tool_name,
)

ROOT = Path(__file__).resolve().parents[2]
REVIEWER_FILE = ROOT / "ToukaProxy" / "src" / "services" / "auto_reviewer.py"

# 明列的「原因 → 碼 → 有沒有問」：新增失敗原因時要在這裡決定它屬於哪一桶
EXPECTED_FAILURES = {
    "timeout": ("failed_timeout", True),
    "unparseable": ("failed_unparseable", True),
    "max_tokens": ("failed_other", True),
    "context_too_long": ("failed_other", True),  # 收到回應之後才失敗（ADR-0368）
    "refusal": ("failed_other", True),
    "safety": ("failed_other", True),
    "unknown_stop": ("failed_other", True),
    "upstream": ("failed_other", True),
    "over_budget": ("failed_not_sent", False),
    "model_unavailable": ("failed_not_sent", False),
    "missing_credentials": ("failed_not_sent", False),
    "internal": ("failed_unknown", False),
    "reviewer_error": ("failed_unknown", False),
}
# 審查員自己產生的失敗原因（不是 completion 的）
REVIEWER_OWN_FAILURES = {"timeout", "unparseable", "reviewer_error"}
HELPERS_PASSING_CODE = {"_escalate"}
PREFIXED_HELPERS = {"_failed": "failed:", "_rules_failed": "project_rules_failed:"}


def test_codes_have_no_duplicates_and_asked_split_is_exact() -> None:
    assert len(set(REVIEW_CODES)) == len(REVIEW_CODES)
    assert set(REVIEW_CODES) == ASKED_MODEL | NOT_ASKED
    assert not ASKED_MODEL & NOT_ASKED
    assert "stopped" in NOT_ASKED
    assert "other" in NOT_ASKED


def test_failure_table_is_explicit() -> None:
    assert {k: (FAILURE_CODES[k], asked_model(FAILURE_CODES[k])) for k in FAILURE_CODES} == (
        EXPECTED_FAILURES
    )


def test_every_completion_failure_reason_has_a_bucket() -> None:
    """``_FAILURES`` 的每個鍵（含不是常數的 max_tokens 等）與每個 REASON_* 都要明列."""
    reasons = set(completion._FAILURES)
    reasons |= {
        value
        for name, value in vars(completion).items()
        if name.startswith("REASON_") and isinstance(value, str)
    }
    reasons |= REVIEWER_OWN_FAILURES
    assert reasons == set(FAILURE_CODES)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("model", "model"),
        ("p7_breaker", "p7_breaker"),
        ("failed:timeout", "failed_timeout"),
        ("failed:over_budget", "failed_not_sent"),
        ("failed:internal", "failed_unknown"),
        ("failed:something_new", "failed_unknown"),
        ("project_rules_failed:upstream", "project_rules_failed"),
        ("project_rules_failed:", "project_rules_failed"),
        ("weird:thing", "other"),
        ("never_seen", "other"),
        ("", "other"),
        (None, "other"),
        (7, "other"),
    ],
)
def test_normalize_review_code(raw: object, expected: str) -> None:
    assert normalize_review_code(raw) == expected


def _module_constants(tree: ast.Module) -> dict[str, str]:
    constants: dict[str, str] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            constants[node.targets[0].id] = node.value.value
        if isinstance(node, ast.ImportFrom) and node.module == "src.utils.review_codes":
            for alias in node.names:
                value = getattr(review_codes, alias.name, None)
                if isinstance(value, str):
                    constants[alias.asname or alias.name] = value
    return constants


def _call_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _code_args(call: ast.Call, name: str) -> list[ast.expr]:
    """這個呼叫裡帶碼的參數（沒有就空）."""
    keyword = [kw.value for kw in call.keywords if kw.arg == "code"]
    if name in HELPERS_PASSING_CODE | set(PREFIXED_HELPERS):
        return call.args[:1] or keyword
    if name == "ReviewOutcome":
        return call.args[2:3] or keyword
    if name == "replace":
        return keyword
    return []


def _passthrough_bodies(tree: ast.Module) -> set[int]:
    """輔助函式本體裡的呼叫（參數只是轉手，不算產生碼）."""
    inside: set[int] = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in (
            HELPERS_PASSING_CODE | set(PREFIXED_HELPERS)
        ):
            inside |= {id(child) for child in ast.walk(node)}
    return inside


def _reviewer_codes() -> tuple[set[str], list[str]]:
    tree = ast.parse(REVIEWER_FILE.read_text(encoding="utf-8"))
    constants = _module_constants(tree)
    skip = _passthrough_bodies(tree)
    codes: set[str] = set()
    unresolved: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or id(node) in skip:
            continue
        name = _call_name(node)
        if name is None:
            continue
        for arg in _code_args(node, name):
            prefix = PREFIXED_HELPERS.get(name, "")
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                codes.add(prefix + arg.value)
            elif isinstance(arg, ast.Name) and arg.id in constants:
                codes.add(prefix + constants[arg.id])
            elif name in PREFIXED_HELPERS:
                continue  # 變數參數由 test_every_completion_failure_reason_has_a_bucket 涵蓋
            else:
                unresolved.append(f"{name}:{ast.unparse(arg)} @ line {node.lineno}")
    return codes, unresolved


def test_every_reviewer_code_is_registered() -> None:
    """auto_reviewer 產生的每個碼都正規化成集合內的碼；加碼忘了登記這裡會紅."""
    codes, unresolved = _reviewer_codes()
    assert not unresolved, unresolved
    assert {"model", "p7_breaker", "stopped", "project_rules", "headless_terminal"} <= codes
    leaked = sorted(code for code in codes if normalize_review_code(code) == "other")
    assert not leaked, leaked


def test_every_approval_result_has_an_outcome() -> None:
    results = set(APPROVAL_VERDICTS.values()) | {
        "queue_full",
        CARD_UNSHOWABLE,
        "isolation_unacknowledged",
        "isolation_incomplete",
    }
    for verdict in results:
        outcome = card_outcome(verdict, None, stopped_resolver=STOPPED_RESOLVER)
        assert outcome in CARD_OUTCOMES
        assert outcome != "other", verdict


def test_cancelled_splits_by_resolver() -> None:
    assert card_outcome("cancelled", STOPPED_RESOLVER, stopped_resolver=STOPPED_RESOLVER) == (
        "stopped"
    )
    assert card_outcome("cancelled", "owner-1", stopped_resolver=STOPPED_RESOLVER) == "closed"
    assert card_outcome("cancelled", None, stopped_resolver=STOPPED_RESOLVER) == "closed"


@pytest.mark.parametrize("verdict", ["something_new", None, "", "abandoned", "other"])
def test_unknown_results_become_other(verdict: object) -> None:
    assert card_outcome(verdict, None, stopped_resolver=STOPPED_RESOLVER) == "other"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("execute_command", "execute_command"),
        ("mcp__github__create_issue", "mcp__github__create_issue"),
        ("a" * 64, "a" * 64),
        ("a" * 65, "other"),
        ("=cmd|' /C calc'!A0", "other"),
        ("-flag", "other"),
        ("@x", "other"),
        ("bad name", "other"),
        ("tool\nname", "other"),
        ("", "other"),
        (None, "other"),
    ],
)
def test_stats_tool_name(name: object, expected: str) -> None:
    assert stats_tool_name(name) == expected
    assert is_stats_tool_name(expected)


@pytest.mark.parametrize(
    ("human_only", "hook", "reviewed", "expected"),
    [
        (False, False, False, "policy"),
        (False, False, True, "auto_review"),
        (False, True, False, "hook"),
        (True, False, False, "human_only"),
        # 實際會同時成立的組合：HUMAN_ONLY＋hook、CONFIRM＋hook、REVIEW＋hook（hook 時不送審）
        (True, True, False, "human_only"),
        (False, True, True, "hook"),
        (True, True, True, "human_only"),
    ],
)
def test_card_reason_priority(human_only: bool, hook: bool, reviewed: bool, expected: str) -> None:
    assert card_reason(human_only=human_only, hook=hook, reviewed=reviewed) == expected


# ── 只有人能核准的原因（第二批 A3）───────────────────────────────────────────


def test_human_only_details_cover_floors_isolation_and_dynamic_shell() -> None:
    assert HUMAN_ONLY_DETAILS[:8] == get_args(FloorCategory)
    assert HUMAN_ONLY_DETAILS[8] == "unisolated"
    assert HUMAN_ONLY_DETAILS[9:-1] == get_args(DynamicShellKind)
    assert HUMAN_ONLY_DETAILS[-1] == "other"
    assert len(set(HUMAN_ONLY_DETAILS)) == len(HUMAN_ONLY_DETAILS)


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        ({HUMAN_ONLY_KEY: "F8"}, "F8"),
        ({HUMAN_ONLY_KEY: "unisolated", "hard_floor": "F5"}, "unisolated"),  # 只看這個鍵
        ({HUMAN_ONLY_KEY: "write_redirect"}, "write_redirect"),
        ({HUMAN_ONLY_KEY: "eval"}, "eval"),
        ({"hard_floor": "F1"}, "other"),  # 沒寫原因：不從別的鍵推
        ({HUMAN_ONLY_KEY: "F9"}, "other"),
        ({HUMAN_ONLY_KEY: "other"}, "other"),
        ({HUMAN_ONLY_KEY: ["F1"]}, "other"),
        ({HUMAN_ONLY_KEY: None}, "other"),
        ({}, "other"),
    ],
)
def test_human_only_detail(metadata: dict[str, object], expected: str) -> None:
    assert human_only_detail(metadata) == expected


def test_block_codes() -> None:
    assert BLOCK_CODES == ("yolo_chained", "no_approval_channel", "legacy_unisolated")
    assert "block" in review_codes.STATS_KINDS


def test_auto_allow_codes_and_stats_kinds() -> None:
    """沒問審查員就放行的列（ADR-0371）；統計檔的列種類逐一釘住."""
    assert review_codes.AUTO_ALLOW_CODES == ("readonly_command",)
    assert review_codes.STATS_KINDS == ("review", "card", "grant", "block", "auto_allow")
