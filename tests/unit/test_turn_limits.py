"""這一輪做不到什麼、會停在哪裡，先寫進 ``<approval_context>``（第 371 項第二批，ADR-0316 修訂）.

每一句只在對得上這一輪時出現；名單從真的政策算、數字從真的常數帶，和實際判斷一起變。
全程不連網、不讀真資料。
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from src.models.advertised_tools import AdvertisedTools
from src.models.policy import PolicyContext
from src.models.safety import AuthPoliciesConfig, SafetyRules, ToolRiskConfig, ToolRiskEntry
from src.services import turn_limits
from src.services.auto_reviewer import MAX_CONSECUTIVE_BLOCKS, MAX_TOTAL_BLOCKS
from src.services.autonomy import autonomy_service
from src.services.command_place import PROJECT_SPACE
from src.services.isolation.project_space import OUTSIDE, ProjectScope
from src.services.isolation.status import PROBE_PENDING, isolation_monitor
from src.services.permission_service import permission_service
from src.services.project_place import PROJECT_ELSEWHERE
from src.services.rhythm_service import HEADLESS_FALLBACK_ROUNDS
from src.services.turn_limits import turn_limits as limits_of
from src.utils.async_db import session_service
from src.utils.isolation_policy import LOCAL_TERMINAL_TOOL
from src.utils.presence import PRESENCE_LAPSE_SECONDS, SUBAGENT_PROJECT_COMMANDS
from src.utils.token_estimator import estimate_tokens

from tests.support.isolation import pinned_snapshot
from tests.unit.test_approval_context import _ACTOR, _layer_ctx, _layer_system

_HERE = {"resumable_stream": True}
_PULSE = {"heartbeat_run": True}
_HELPER = {"subagent_run": True, "resumable_stream": True}
_TOOLS = ("read", "write", "delete", "send_message", "memory_tools", "agent_control")


@pytest.fixture(autouse=True)
def _plain_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    """有隔離環境、花費上限 US$5；每個工具照範例設定的分類."""
    policies = AuthPoliciesConfig(
        policies=SafetyRules(),
        tool_risk=ToolRiskConfig(
            default="dangerous",
            tools={
                "read": "read_only",
                "write": "safe",
                "memory_tools": ToolRiskEntry(actions={"query": "read_only", "save": "safe"}),
                "agent_control": ToolRiskEntry(
                    actions={"get_status": "read_only", "switch_brain": "safe"}
                ),
                "dev_channel": ToolRiskEntry(
                    actions={"read_announcements": "read_only", "report": "dangerous"}
                ),
            },
        ),
    )
    monkeypatch.setattr(permission_service, "policies", policies)
    monkeypatch.setattr(isolation_monitor, "snapshot", lambda: pinned_snapshot("executor"))
    monkeypatch.setattr(autonomy_service, "turn_cap_usd", lambda: 5.0)


def _said(
    mode: str,
    ctx: dict[str, Any],
    *tools: str,
    mcp: tuple[tuple[str, str], ...] = (),
) -> str:
    offered = AdvertisedTools(native=frozenset(tools or _TOOLS), mcp=frozenset(mcp))
    return "\n".join(limits_of(_layer_ctx(**ctx), _ACTOR, offered, mode))


# ── 你離開之後（第 3 項） ─────────────────────────────────────────────


@pytest.mark.parametrize("mode", ["Manual", "Auto", "YOLO"])
def test_she_hears_what_changes_when_the_person_leaves(mode: str) -> None:
    text = _said(mode, _HERE)
    assert PRESENCE_LAPSE_SECONDS == 3600 and "nothing here for an hour" in text
    assert f"at most {HEADLESS_FALLBACK_ROUNDS} more tool rounds" in text
    assert "what is already running keeps going" in text
    assert "Do the steps that need them first." in text
    assert ("YOLO becomes Auto" in text) is (mode == "YOLO")
    # 管理員開放了沒人在場的指令時，離開後的新指令照樣送審；Manual 沒有審查員，專案不行的也沒用
    opened = "new commands (unless an administrator allowed them) and tools on their" in text
    assert opened is (mode != "Manual")
    assert "new commands and tools on their" in _said(mode, _HERE | {PROJECT_SPACE: OUTSIDE})
    # 離開許可只開得了專用空間的專案，Manual 開不了（ADR-0374）
    assert "permit" not in text
    in_space = _HERE | {PROJECT_SPACE: ProjectScope("ok", name="game")}
    assert ("A permit they leave can change this." in _said(mode, in_space)) is (mode != "Manual")


@pytest.mark.parametrize("ctx", [_PULSE, _HELPER, {}])
def test_runs_without_a_person_do_not_talk_about_leaving(ctx: dict[str, Any]) -> None:
    assert "for an hour" not in _said("Auto", ctx)


# ── 沒人在場的 Auto：哪些一定做不了（第 2 項） ─────────────────────────


def test_an_unattended_auto_run_lists_what_is_refused() -> None:
    text = _said("Auto", _PULSE, *_TOOLS, "dev_channel", "execute_command")
    listed = next(line for line in text.splitlines() if line.startswith("Refused in this run"))
    assert (
        "agent_control (switch_brain), delete, dev_channel (report), send_message." in listed
    )
    assert "Commands are refused too (unless an administrator allowed them)." in text
    assert "it stays in this conversation" in text


def test_the_list_matches_the_real_decision() -> None:
    """名單上的真的不會跑、沒列的真的會跑：和工具執行時問的是同一份政策."""
    text = _said("Auto", _PULSE)
    for name in ("read", "write", "delete", "send_message"):
        effect = permission_service.policies.evaluate(
            PolicyContext(
                actor=_ACTOR,
                resource=name,
                action="tool_call",
                environment={"auth_level": "Auto", "human_present": False},
            )
        ).effect
        assert (name in text) is (effect != "ALLOW"), name


def test_nothing_refused_means_no_list() -> None:
    assert "Refused in this run" not in _said("Auto", _PULSE, "read", "write")


@pytest.mark.parametrize(("mode", "ctx"), [("Auto", _HERE), ("YOLO", _PULSE), ("Manual", _PULSE)])
def test_other_runs_get_no_list(mode: str, ctx: dict[str, Any]) -> None:
    assert "Refused in this run" not in _said(mode, ctx)


def test_a_helper_hears_the_list_but_not_where_reports_go() -> None:
    """子代理的指令另有規則，報告交給派它的靈魂：那兩句不能說給它聽."""
    text = _said("Auto", _HELPER, "delete", "execute_command")
    assert "Refused in this run, so do not plan on them: delete." in text
    assert "Commands are refused too" not in text
    assert "it stays in this conversation" not in text


@pytest.mark.parametrize(
    ("narrow", "turn_on", "barred"), [(True, True, False), (True, False, True), (False, True, True)]
)
def test_a_helper_that_may_run_commands_may_also_read_their_results(
    monkeypatch: pytest.MonkeyPatch, narrow: bool, turn_on: bool, barred: bool
) -> None:
    """派工說明叫它用這兩個工具；名單說不行的話，它不敢去拿測試結果."""
    monkeypatch.setattr("src.services.parent_turn.turn_active", lambda *_turn: turn_on)
    ctx = _HELPER | {SUBAGENT_PROJECT_COMMANDS: narrow}
    tools = {"get_command_result": "read_only", "stop_command": "safe"}
    permission_service.policies.tool_risk.tools.update(tools)
    text = _said("Auto", ctx, "delete", "execute_command", *tools)
    named = "delete, get_command_result, stop_command." if barred else "delete."
    assert f"do not plan on them: {named}" in text


def test_a_helper_that_only_looks_hears_that_it_cannot_write() -> None:
    assert "do not plan on them: write." not in _said("Auto", _HELPER, "read", "write")
    only_looks = _HELPER | {"subagent_read_only": True}
    assert "do not plan on them: write." in _said("Auto", only_looks, "read", "write")


@pytest.mark.parametrize("tool", ["write_file", "list_events"])
def test_connected_tools_are_refused_even_when_they_only_read(tool: str) -> None:
    """設定檔沒列名的 MCP 工具一律當 dangerous，程式不看它是不是只讀."""
    assert "MCP tools" not in _said("Auto", _PULSE)
    text = _said("Auto", _PULSE, mcp=(("files", tool),))
    assert "MCP tools are refused too, even ones that only read, unless an admin" in text
    effect = permission_service.policies.evaluate(
        PolicyContext(
            actor=_ACTOR,
            resource=f"files__{tool}",
            action="tool_call",
            environment={
                "auth_level": "Auto", "human_present": False, "mcp_server": "files", "tool": tool,
            },
        )
    ).effect
    assert effect != "ALLOW"


@pytest.mark.parametrize(
    ("project", "level", "barred"),
    [
        ({PROJECT_SPACE: ProjectScope("ok", name="game")}, "executor", True),
        ({PROJECT_SPACE: OUTSIDE}, "executor", True),
        ({PROJECT_SPACE: OUTSIDE}, "landlock", False),
        ({PROJECT_SPACE: None}, "executor", False),
        ({PROJECT_ELSEWHERE: True}, "executor", True),
        ({}, "none", True),
    ],
)
def test_no_permission_opens_commands_that_cannot_run_at_night(
    monkeypatch: pytest.MonkeyPatch, project: dict[str, Any], level: str, barred: bool
) -> None:
    monkeypatch.setattr(isolation_monitor, "snapshot", lambda: pinned_snapshot(level))
    text = _said("Auto", _PULSE | project, "execute_command")
    assert ("Commands are refused too.\n" in text + "\n") is barred
    assert ("(unless an administrator allowed them)." in text) is not barred


def test_unreadable_policies_do_not_break_the_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(permission_service, "policies", None)
    assert "Refused in this run" not in _said("Auto", _PULSE)


# ── 指令（第 19、32 項）、電腦上的程式（第 20 項） ─────────────────────


@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
def test_she_hears_which_commands_always_need_a_person(mode: str) -> None:
    text = _said(mode, _HERE, "execute_command")
    assert "In every mode, shell commands that change Touka data" in text
    for word in ("commit", "merge", "push", "clone"):
        assert word in text
    # git_write 只在專用空間、有人在場時能提交：不在每一輪都說它可以
    assert "git_write" not in text
    assert "In every mode" not in _said(mode, _HERE, "read")
    assert "In every mode" not in _said("Manual", _HERE, "execute_command")


@pytest.mark.parametrize(
    ("ctx", "told"),
    [(_HERE, "needs a human to approve it"), (_PULSE, "is refused in this run")],
    ids=["present", "nobody"],
)
def test_she_hears_when_there_is_no_isolated_environment(
    monkeypatch: pytest.MonkeyPatch, ctx: dict[str, Any], told: str
) -> None:
    monkeypatch.setattr(isolation_monitor, "snapshot", lambda: pinned_snapshot("none"))
    text = _said("YOLO", ctx, "execute_command")
    assert "No isolated environment was available for commands when this turn started" in text
    assert f"each execute_command call {told}" in text
    assert "local_terminal" not in text
    assert "No isolated environment" not in _said("Manual", ctx, "execute_command")
    assert "No isolated environment" not in _said("YOLO", ctx, "read")
    # 專案在使用者電腦上：在這邊跑的指令一律拒絕，不跳卡
    away = ctx | {PROJECT_ELSEWHERE: True}
    assert "No isolated environment" not in _said("YOLO", away, "execute_command")


def test_a_check_that_is_not_finished_is_not_a_missing_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pending = pinned_snapshot("none", reason=PROBE_PENDING, expected="executor")
    monkeypatch.setattr(isolation_monitor, "snapshot", lambda: pending)
    assert "No isolated environment" not in _said("Auto", _HERE, "execute_command")


@pytest.mark.parametrize("mode", ["Manual", "Auto", "YOLO"])
def test_programs_on_the_computer_are_approved_over_there(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    text = _said(mode, _HERE, LOCAL_TERMINAL_TOOL)
    assert "approved in the local helper's own window on the user's computer" in text
    assert "local helper" not in _said(mode, _HERE, "read")
    monkeypatch.setattr(isolation_monitor, "snapshot", lambda: pinned_snapshot("none"))
    both = _said("Auto", _HERE, LOCAL_TERMINAL_TOOL, "execute_command")
    assert "local_terminal is not affected." in both


# ── 審查員不再審（第 30 項）、花費上限（第 16 項） ─────────────────────


def test_she_hears_when_the_reviewer_stops_judging() -> None:
    text = _said("Auto", _HERE)
    assert f"does not allow {MAX_CONSECUTIVE_BLOCKS} actions in a row" in text
    assert f"after {MAX_TOTAL_BLOCKS} in one turn" in text
    for mode, ctx in (("YOLO", _HERE), ("Manual", _HERE), ("Auto", _PULSE)):
        assert "in a row" not in _said(mode, ctx)


@pytest.mark.parametrize("ctx", [_HERE, _PULSE, _HELPER])
def test_she_hears_the_spending_cap(monkeypatch: pytest.MonkeyPatch, ctx: dict[str, Any]) -> None:
    # 子代理和派它的那一輪共用同一本帳
    whose = "it and the turn that dispatched you have" if "subagent_run" in ctx else "it has"
    assert f"when {whose} cost about US$5 " in _said("Auto", ctx)
    monkeypatch.setattr(autonomy_service, "turn_cap_usd", lambda: 2.5)
    assert f"when {whose} cost about US$2.5 " in _said("Auto", ctx)
    monkeypatch.setattr(autonomy_service, "turn_cap_usd", lambda: None)
    assert "US$" not in _said("Auto", ctx)


# ── 真的放進請求；不會變、也不太長 ───────────────────────────────────


async def test_the_limits_are_part_of_the_approval_block(monkeypatch: pytest.MonkeyPatch) -> None:
    stored = {"agent_id": "DebugAgent", "auth_level": "Auto", "active_mcp_servers": []}
    monkeypatch.setattr(session_service, "get_session_by_id", AsyncMock(return_value=stored))
    ctx = _layer_ctx(resumable_stream=True, session_id="s-limits", ui_authorized=True)
    text = await _layer_system(["execute_command", "read"], ctx)
    block = text.split("<approval_context>")[1].split("</approval_context>")[0]
    assert "Approval mode for this turn: Auto." in block
    assert "In every mode, shell commands" in block and "about US$5" in block


def test_the_whole_text_stays_short() -> None:
    """每一段對話都帶（有快取）：加字之前先想值不值得."""
    everything = (*_TOOLS, "execute_command", LOCAL_TERMINAL_TOOL)
    for mode, most in (("Manual", 215), ("Auto", 355), ("YOLO", 285)):
        said = _said(mode, _HERE, *everything)
        assert said.isascii()
        assert estimate_tokens(said, "claude-opus-4-8") <= most, mode


def test_the_module_says_who_reads_it() -> None:
    assert "approval_context" in (turn_limits.__doc__ or "")
