"""降級後照沒人在場的規則（ADR-0366）：滿 1 小時沒操作，這一輪的權限點一起改用心跳那一套。

每條都測「1 小時內照舊、降級後不行」，以及不受影響的（心跳、自己清單的記帳、``own_turn_over``）。
全部沙盒：工具是記錄呼叫的假工具，政策用 tracked 的 ``.json.example``，
隔離層級、審查員模型都換成假的。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from src.models.identity import AgentIdentity
from src.services import approval_flow
from src.services import tool_executor as executor_module
from src.services.auto_reviewer import AutoReviewer, BreakerScope, ReviewOutcome
from src.services.isolation import policy as policy_module
from src.services.isolation.status import PROJECT_UNATTENDED, LevelDecision, isolation_monitor
from src.services.permission_service import permission_service
from src.services.review import evidence
from src.services.tool_executor import ToolExecutor
from src.tools import terminal
from src.tools.builtin import git_write_tool, system
from src.tools.execution_context import APPROVED_BY_AUTO_REVIEWER
from src.utils.local_bridge_gate import AVAILABILITY_HIDDEN, local_files_availability
from src.utils.mcp_request_identity import mcp_request_context, user_scoped_mcp_allowed
from src.utils.presence import PRESENCE_LAPSED, TURN_BREAKER_SCOPE, TURN_PRESENCE
from src.utils.time_utils import get_current_epoch
from src.utils.user_intent import chat_intent

from tests.support.hook_wiring import (
    SOUL,
    Recorder,
    cards,
    clean_approval_state,
    executor_with,
    run_tool,
    use_reviewer,
)
from tests.support.presence import fresh, lapse
from tests.support.review import REVIEW_ALLOW, CountingCompleter
from tests.support.soul_owners import admins_own_souls as admins_own_souls
from tests.unit.test_project_space_commands_security import space  # noqa: F401 — fixture
from tests.unit.test_yolo_headless_mcp_security import _ACTOR, _config, _FakeProtocolManager
from tests.unit.test_yolo_headless_mcp_security import _call as _mcp_call

_HOUR_AGO = 3600


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    yield from clean_approval_state(monkeypatch)


def _lapsed() -> dict[str, Any]:
    return {TURN_PRESENCE: fresh(idle=_HOUR_AGO)}


def _reason(result: str) -> str | None:
    try:
        return json.loads(result).get("reason")
    except ValueError:
        return None


async def _rule_level(_identity, _root, *, attended: bool = False) -> LevelDecision:
    """專用空間的專案：有人在場才是 executor.

    和 ``isolation_monitor._dedicated_level`` 同一條。
    """
    return LevelDecision("executor") if attended else LevelDecision("none", PROJECT_UNATTENDED)


@pytest.fixture
def project_space(monkeypatch, tmp_path):
    """這一輪的專案在專用空間：層級照真的規則看在場。"""
    root = tmp_path / "touka-projects" / "repo"

    async def _ready():
        return None

    async def _root(_ctx, _session):
        return root

    monkeypatch.setattr(isolation_monitor, "ensure_ready", _ready)
    monkeypatch.setattr(isolation_monitor, "level_for", _rule_level)
    monkeypatch.setattr(isolation_monitor, "executor_scope_issue", lambda *_: None)
    monkeypatch.setattr(policy_module, "session_project_root", _root)
    return root


async def _own_space(*_args: Any, **_kwargs: Any) -> LevelDecision:
    return LevelDecision("executor")  # 靈魂自己的空間：層級不看在場


# --- 終端 --------------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
async def test_project_commands_run_within_the_hour_and_stop_after_it(
    monkeypatch, project_space, mode
):
    completer = use_reviewer(monkeypatch)
    # 沒綁專案：審查員真的放行（專案規則讀不讀得到不看資料庫的狀態）
    monkeypatch.setattr(executor_module, "session_project_id_strict", AsyncMock(return_value=None))
    recorder = Recorder("[EXIT_CODE: 0]\nok")
    executor = executor_with(monkeypatch, {"execute_command": recorder})
    # 1 小時內：YOLO 直接跑；Auto 送審查員、放行就跑
    await run_tool(executor, "execute_command", {"command": "ls"}, mode=mode)
    assert len(recorder.calls) == 1
    assert completer.calls == (1 if mode == "Auto" else 0)
    result, events = await run_tool(
        executor, "execute_command", {"command": "ls"}, mode=mode, extra=_lapsed()
    )
    assert _reason(result) == PRESENCE_LAPSED
    assert len(recorder.calls) == 1 and cards(events) == []


async def test_a_direct_terminal_call_is_recomputed_when_it_runs(space, monkeypatch):  # noqa: F811
    monkeypatch.setattr(isolation_monitor, "level_for", _rule_level)
    ctx = {"resumable_stream": True, **_lapsed()}
    result = await terminal.execute_command(
        "ls",
        SOUL,
        auth_level="Auto",
        _approved_by=APPROVED_BY_AUTO_REVIEWER,
        session_id=None,
        _call_id="c-direct",
        _ctx=ctx,
    )
    assert "[EXIT_CODE" not in result
    assert _reason(result) == PRESENCE_LAPSED  # 不說是危險指令（policy_block）
    assert space.spawn.calls == []


async def test_in_its_own_space_an_auto_command_is_refused_not_allowed(monkeypatch):
    completer = use_reviewer(monkeypatch)
    recorder = Recorder("[EXIT_CODE: 0]\nok")
    executor = executor_with(monkeypatch, {"execute_command": recorder})
    monkeypatch.setattr(executor_module, "policy_level", _own_space)
    result, _events = await run_tool(
        executor, "execute_command", {"command": "ls"}, mode="Auto", extra=_lapsed()
    )
    assert _reason(result) == PRESENCE_LAPSED
    assert recorder.calls == [] and completer.calls == 0  # 沒人在場的終端不問模型


def _headless_reviewer(monkeypatch, text: str = REVIEW_ALLOW) -> CountingCompleter:
    """管理員打開了 ``headless_terminal``：沒人在場的終端也送審。"""
    completer = CountingCompleter(text)
    config = {"model": "claude-haiku-5-5", "max_tokens": 300, "timeout_s": 7.0}
    config["headless_terminal"] = True
    monkeypatch.setattr(
        executor_module,
        "auto_reviewer",
        AutoReviewer(completer, config_loader=lambda: config),
    )
    return completer


@pytest.mark.parametrize(
    ("present", "extra"),
    [(False, {"heartbeat_run": True}), (True, {TURN_PRESENCE: fresh(idle=_HOUR_AGO)})],
    ids=["heartbeat", "lapsed-turn"],
)
async def test_with_headless_terminal_a_reviewed_command_in_its_own_space_runs(
    monkeypatch, present, extra
):
    """降級後照心跳那一套：心跳在自己空間、審查員放行的指令照跑，降級的這一輪也一樣。"""
    completer = _headless_reviewer(monkeypatch)
    recorder = Recorder("[EXIT_CODE: 0]\nok")
    executor = executor_with(monkeypatch, {"execute_command": recorder})
    monkeypatch.setattr(executor_module, "policy_level", _own_space)
    monkeypatch.setattr(executor_module, "session_project_id_strict", AsyncMock(return_value=None))
    result, events = await run_tool(
        executor, "execute_command", {"command": "ls"}, mode="Auto", present=present, extra=extra
    )
    assert completer.calls == 1
    assert len(recorder.calls) == 1, result
    assert recorder.calls[0]["_approved_by"] == APPROVED_BY_AUTO_REVIEWER
    assert cards(events) == []


async def test_manual_command_does_not_fall_to_the_old_channel(monkeypatch):
    recorder = Recorder("[EXIT_CODE: 0]\nok")
    executor = executor_with(monkeypatch, {"execute_command": recorder})
    monkeypatch.setattr(executor_module, "policy_level", _own_space)
    result, events = await run_tool(
        executor, "execute_command", {"command": "ls"}, mode="Manual", extra=_lapsed()
    )
    assert _reason(result) == PRESENCE_LAPSED
    assert recorder.calls == [] and cards(events) == []  # 舊通道會讓終端自己等管理員核准


async def test_a_command_reviewed_while_present_does_not_run_once_the_hour_passed(
    monkeypatch, project_space
):
    clock = fresh()

    class _Lapsing(CountingCompleter):
        async def reply(self, request):
            lapse(clock)  # 審查員想的時候到了 1 小時
            return await super().reply(request)

    completer = _Lapsing(REVIEW_ALLOW)
    config = {"model": "claude-haiku-5-5", "max_tokens": 300, "timeout_s": 7.0}
    monkeypatch.setattr(
        executor_module,
        "auto_reviewer",
        AutoReviewer(completer, config_loader=lambda: config),
    )
    recorder = Recorder("[EXIT_CODE: 0]\nok")
    executor = executor_with(monkeypatch, {"execute_command": recorder})
    monkeypatch.setattr(executor_module, "policy_level", _own_space)
    # 這一輪有自己的格、使用者說過要跑、沒綁專案：審查員真的放行（不是轉人）
    monkeypatch.setattr(executor_module, "session_project_id_strict", AsyncMock(return_value=None))
    turn = {
        TURN_PRESENCE: clock,
        TURN_BREAKER_SCOPE: BreakerScope(),
        "user_intent": chat_intent([{"role": "user", "content": "幫我跑 ls"}]),
    }
    result, events = await run_tool(
        executor, "execute_command", {"command": "ls"}, mode="Auto", extra=turn
    )
    assert completer.calls == 1
    assert _reason(result) == PRESENCE_LAPSED
    assert recorder.calls == [] and cards(events) == []


async def test_stop_wins_when_the_turn_also_lapsed_while_reviewing(monkeypatch, project_space):
    """審查員想的時候這一輪既到了 1 小時、又被停止：照停止說（和卡片收回同一個順序）."""
    clock = fresh()
    stopped = {"now": False}

    class _LapsingAndStopping(CountingCompleter):
        async def reply(self, request):
            lapse(clock)
            stopped["now"] = True
            return await super().reply(request)

    completer = _LapsingAndStopping(REVIEW_ALLOW)
    config = {"model": "claude-haiku-5-5", "max_tokens": 300, "timeout_s": 7.0}
    monkeypatch.setattr(
        executor_module,
        "auto_reviewer",
        AutoReviewer(completer, config_loader=lambda: config),
    )
    monkeypatch.setattr(executor_module, "own_turn_over", lambda _ctx: stopped["now"])
    recorder = Recorder("[EXIT_CODE: 0]\nok")
    executor = executor_with(monkeypatch, {"execute_command": recorder})
    monkeypatch.setattr(executor_module, "policy_level", _own_space)
    monkeypatch.setattr(executor_module, "session_project_id_strict", AsyncMock(return_value=None))
    turn = {
        TURN_PRESENCE: clock,
        TURN_BREAKER_SCOPE: BreakerScope(),
        "user_intent": chat_intent([{"role": "user", "content": "幫我跑 ls"}]),
    }
    result, _events = await run_tool(
        executor, "execute_command", {"command": "ls"}, mode="Auto", extra=turn
    )
    assert completer.calls == 1
    assert _reason(result) == "stopped_by_user"
    assert recorder.calls == []


# --- 卡、模式封頂 -------------------------------------------------------------------------------


async def test_confirm_and_human_only_do_not_show_a_card(monkeypatch):
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"write": recorder})
    result, events = await run_tool(
        executor, "write", {"path": "a.md", "content": "x"}, mode="Manual", extra=_lapsed()
    )
    assert _reason(result) == PRESENCE_LAPSED
    assert recorder.calls == [] and cards(events) == []


@pytest.mark.parametrize("mode", ["YOLO"])
@pytest.mark.parametrize("tool", ["delete", "dispatch_subagent"])
async def test_yolo_is_capped_to_auto_after_the_hour(monkeypatch, mode, tool):
    use_reviewer(monkeypatch)
    recorder = Recorder()
    executor = executor_with(monkeypatch, {tool: recorder})
    args = {"path": "a.md", "scope": "personal"} if tool == "delete" else {"goal": "x"}
    first, _events = await run_tool(executor, tool, args, mode=mode)
    assert len(recorder.calls) == 1, first  # 1 小時內 YOLO 照舊放行
    result, _events = await run_tool(executor, tool, args, mode=mode, extra=_lapsed())
    assert _reason(result) == PRESENCE_LAPSED
    assert len(recorder.calls) == 1


async def test_a_yolo_heartbeat_is_not_capped(monkeypatch):
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"delete": recorder})
    result, _events = await run_tool(
        executor,
        "delete",
        {"path": "a.md", "scope": "personal"},
        mode="YOLO",
        present=False,
        extra={"heartbeat_run": True},
    )
    assert len(recorder.calls) == 1, result


async def test_the_executor_hands_the_tool_the_capped_mode(monkeypatch):
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"read": recorder})
    result, _events = await run_tool(
        executor, "read", {"path": "a.md", "scope": "personal"}, mode="YOLO", extra=_lapsed()
    )
    assert len(recorder.calls) == 1, result
    (call,) = recorder.calls
    level = call["auth_level"]
    assert level == "Auto"
    assert call["_interactive"] is False


# --- 審查員、MCP、本機、git、自帶審批的工具 ----------------------------------------------------


def _soul_ctx(**extra: Any) -> dict[str, Any]:
    soul = AgentIdentity.for_role(agent_id="Alice", role="Owner", is_human=False)
    return {
        "identity": soul,
        "agent_id": "Alice",
        "is_toukasoul": True,
        "resumable_stream": True,
        "human_principal_id": "owner-1",
        "auth_level": "Auto",
        **extra,
    }


def test_user_scoped_mcp_and_local_files_need_a_fresh_clock():
    present, lapsed = _soul_ctx(**{TURN_PRESENCE: fresh()}), _soul_ctx(**_lapsed())
    now = get_current_epoch()  # 時鐘建好之後才取：早一點點取，正好 1 小時的會差幾微秒、還沒降級
    assert user_scoped_mcp_allowed(present, now=now)
    assert not user_scoped_mcp_allowed(lapsed, now=now)
    pairing = type("P", (), {"human_id": "owner-1"})()
    state = local_files_availability(
        lapsed,
        now=now,
        request_model=None,
        pairing=pairing,
        online=True,
        has_other_owner=lambda *_: False,
        folders=lambda *_: "offered",
    )
    assert state == AVAILABILITY_HIDDEN


def test_the_mcp_request_carries_the_capped_mode_only_when_given():
    ctx = _soul_ctx(auth_level="YOLO")
    assert mcp_request_context(ctx, _ACTOR, request_id="r", installation_id="").auth_level == "YOLO"
    capped = mcp_request_context(ctx, _ACTOR, request_id="r", installation_id="", auth_level="Auto")
    assert capped.auth_level == "Auto"


class _ModesSeen(_FakeProtocolManager):
    """記下每次 MCP 呼叫帶的模式。"""

    def __init__(self) -> None:
        super().__init__()
        self.modes: list[str] = []

    async def call_tool_on_server(self, sid, tool, args, *, request_context):
        self.modes.append(request_context.auth_level)
        return await super().call_tool_on_server(sid, tool, args, request_context=request_context)


async def test_the_executor_sends_the_capped_mode_with_the_mcp_request(monkeypatch):
    """執行器把封頂後的模式放進 MCP 的請求上下文：manager 用它重算政策，不會拿回 YOLO。"""
    monkeypatch.setattr(permission_service, "evaluate_policy", _config().evaluate)
    monkeypatch.setattr(permission_service, "is_mcp_tool_allowed", lambda *_a: True)
    manager = _ModesSeen()
    executor = ToolExecutor(manager, {}, {}, enforce_advertised=False)
    # safe 的 MCP 工具：降級後照跑，看得到執行器送了什麼
    for extra in ({}, _lapsed()):
        result, _events = await run_tool(executor, "safe_remote", {}, mode="YOLO", extra=extra)
        assert _reason(result) is None
    assert manager.calls == ["safe_remote", "safe_remote"]
    assert manager.modes == ["YOLO", "Auto"]


async def test_a_yolo_dangerous_mcp_needs_a_human_after_the_hour(monkeypatch):
    ctx = {"identity": _ACTOR, "auth_level": "YOLO", "session_id": None, "resumable_stream": True}
    result, calls = await _mcp_call(monkeypatch, {**ctx, **_lapsed()}, {"q": 1})
    assert calls == [] and _reason(result) == PRESENCE_LAPSED


async def test_git_write_runs_as_unattended_after_the_hour(monkeypatch, tmp_path):
    seen: list[bool] = []

    async def _scope(_identity, _root, _grant, *, attended):
        seen.append(attended)
        raise git_write_tool.IsolationUnavailableError("stop_here")

    async def _root(_kwargs, _identity):
        return tmp_path

    monkeypatch.setattr(git_write_tool, "command_scope", _scope)
    monkeypatch.setattr(git_write_tool, "_project_root", _root)
    monkeypatch.setattr(git_write_tool, "take_grant", lambda *_a, **_k: None)
    for ctx in (
        {"resumable_stream": True, TURN_PRESENCE: fresh()},
        {"resumable_stream": True, **_lapsed()},
    ):
        with pytest.raises(git_write_tool.IsolationUnavailableError):
            await git_write_tool._runner({"_ctx": ctx}, SOUL, {})
    assert seen == [True, False]


@pytest.mark.usefixtures("admins_own_souls")
async def test_a_skill_install_card_that_outlives_the_hour_does_not_install(monkeypatch):
    clock = fresh()

    async def _approve_late(**kwargs):
        lapse(clock)
        assert kwargs["stopped"]() is True  # 等的時候已經會收回
        return True, {}

    monkeypatch.setattr(system, "request_approval", _approve_late)
    monkeypatch.setattr(system, "_market_skill", lambda _id: ({"mcp_config": {}}, None))
    monkeypatch.setattr(system, "_install_problems", lambda _s: [])
    monkeypatch.setattr(system, "_install_window", lambda _id, _s: {"name": "x"})
    result = await system.request_skill_install(
        "skill-x",
        identity=SOUL,
        _interactive=True,
        _ctx={"resumable_stream": True, TURN_PRESENCE: clock},
    )
    assert _reason(result) == PRESENCE_LAPSED


# --- 互審的驗證指令 -----------------------------------------------------------------------------


async def test_a_verification_command_recomputes_presence_and_mode(monkeypatch):
    seen: list[tuple[bool, str]] = []
    attended = {"now": True}

    async def _decision(_identity, _root, *, attended):
        return LevelDecision("executor" if attended else "none")

    def _classify(_cmd, _identity, level, *, isolation):
        seen.append((isolation, level))
        return "CONFIRM"

    asked: list[str] = []

    async def _approver(cmd, **_kwargs):
        asked.append(cmd)
        return "approved"

    monkeypatch.setattr(evidence, "command_decision", _decision)
    monkeypatch.setattr(evidence.permission_service, "classify_command", _classify)
    gate = evidence.policy_command_gate(
        SOUL,
        auth_level="YOLO",
        approver=_approver,
        still_attended=lambda: attended["now"],
        mode=lambda: "YOLO" if attended["now"] else "Auto",
    )
    assert await gate("pytest -q") is None
    attended["now"] = False  # 互審開始後才降級
    assert await gate("pytest -q") == evidence.AWAITING_HUMAN_APPROVAL
    # 第一次兩筆：跳卡前與人核准之後（C4）；降級後那次不問人，只有一筆
    assert seen == [("executor", "YOLO"), ("executor", "YOLO"), ("none", "Auto")]
    assert asked == ["pytest -q"]


class _AllowingReviewer:
    """互審的審查員：放行；``during`` 在它想的時候執行。"""

    def __init__(self, during: Any = None) -> None:
        self.during = during
        self.calls = 0

    async def __call__(self, _cmd: str) -> ReviewOutcome:
        self.calls += 1
        if self.during is not None:
            self.during()
        return ReviewOutcome("allow", "fine", "model")

    def human_approved(self) -> None:
        return None


def _reviewed_gate(monkeypatch, reviewer: _AllowingReviewer, **kwargs: Any) -> Any:
    async def _decision(_identity, _root, *, attended):
        return LevelDecision("executor")

    asked: list[str] = []

    async def _approver(cmd, **_kwargs):
        asked.append(cmd)
        return "approved"

    monkeypatch.setattr(evidence, "command_decision", _decision)
    monkeypatch.setattr(evidence.permission_service, "classify_command", lambda *_a, **_k: "REVIEW")
    gate = evidence.policy_command_gate(
        SOUL, auth_level="Auto", approver=_approver, reviewer=reviewer, **kwargs
    )
    return gate, asked


async def test_a_verification_command_allowed_after_the_hour_does_not_run(monkeypatch):
    """審查員用在場的標準放行、放行時已降級：照沒人在場收掉（和執行器的終端一樣）。"""
    attended = {"now": True}
    reviewer = _AllowingReviewer(during=lambda: attended.update(now=False))
    gate, asked = _reviewed_gate(monkeypatch, reviewer, still_attended=lambda: attended["now"])
    assert await gate("pytest -q") == evidence.AWAITING_HUMAN_APPROVAL
    assert reviewer.calls == 1 and asked == []


async def test_a_verification_command_allowed_within_the_hour_runs(monkeypatch):
    reviewer = _AllowingReviewer()
    gate, asked = _reviewed_gate(monkeypatch, reviewer, still_attended=lambda: True)
    assert await gate("pytest -q") is None
    assert asked == []


def _confirm(*_args: Any, **_kwargs: Any) -> str:
    return "CONFIRM"


async def test_a_gate_without_presence_given_counts_as_nobody_present(monkeypatch):
    """忘了傳 ``still_attended``：當沒人在場，有 approver 也不問人（讀不到就不放寬）。"""
    gate, asked = _reviewed_gate(monkeypatch, _AllowingReviewer(lambda: None))
    monkeypatch.setattr(evidence.permission_service, "classify_command", _confirm)
    assert await gate("pytest -q") == evidence.AWAITING_HUMAN_APPROVAL
    assert asked == []


# --- 不受影響的 ---------------------------------------------------------------------------------


def test_the_lapsed_error_says_why_and_not_that_the_user_refused():
    text = approval_flow.presence_lapsed_error("execute_command", {"resumable_stream": True})
    body = json.loads(text)
    assert body["reason"] == PRESENCE_LAPSED and body["error_class"] == "permission_denied"
    assert "over an hour" in body["message"] and "rejected" not in body["message"]


async def test_a_waiting_legacy_approval_is_withdrawn_when_the_hour_passes(monkeypatch):
    """YOLO 串接指令走舊通道：等核准時降級，別人按的核准也不算。"""
    clock = fresh()
    seen: dict[str, Any] = {}

    async def _request(exec_id, identity, command, **kwargs):
        lapse(clock)
        seen.update(kwargs)
        return True, {}  # 別的管理員按了核准

    monkeypatch.setattr(terminal, "_is_touka_ui_available", lambda: True)
    monkeypatch.setattr("src.routers.terminal.request_approval", _request)
    monkeypatch.setattr(terminal, "_execute_core", _fail_if_run)
    ctx = {"resumable_stream": True, TURN_PRESENCE: clock, "session_id": "s-y"}
    pending = await terminal.execute_command(
        "ls && whoami",
        SOUL,
        auth_level="YOLO",
        session_id="s-y",
        _call_id="c-y",
        _ctx=ctx,
    )
    exec_id = json.loads(pending)["execution_id"]
    for _ in range(200):
        record = terminal._ASYNC_RESULTS.get(exec_id) or {}
        if record.get("status") not in (None, "approval_pending"):
            break
        await asyncio.sleep(0.01)
    assert _reason(record["result"]) == PRESENCE_LAPSED
    assert seen["session_id"] == "s-y" and seen["stopped"]() is True


async def _fail_if_run(*_args: Any, **_kwargs: Any) -> Any:
    pytest.fail("the command must not run")
