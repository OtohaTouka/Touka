"""熔斷的出口與停止在執行器上的接線（ADR-0354，核准卡第一批 PR-1，DEV-B 第 1 輪）。

`test_review_breaker_turns.py` 測格本身；這裡走 ``ToolExecutor.execute_to_queue`` 的真路徑：
有人在場的聊天那一輪（有回覆串流、有人類主體）被審查員連續轉人 3 次後熔斷，人核准一張
審查員造成的卡就解除；被拒、底線（HUMAN_ONLY）的卡不解除；這一輪的串流不在或按了停止時，排到的審查不問模型、不計數；
Manual 下改自己清單的記帳動作在執行器上真的不跳卡。全部用假的 completer，不送任何真請求。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from src.models.identity import AgentIdentity
from src.models.safety import AuthPoliciesConfig
from src.services import auto_reviewer as reviewer_module
from src.services import parent_turn
from src.services import tool_executor as executor_module
from src.services.approval_service import approval_service
from src.services.auto_reviewer import AutoReviewer, BreakerScope
from src.services.permission_service import permission_service
from src.services.stream_buffer_service import stream_buffer_service
from src.services.tool_executor import ToolExecutor
from src.utils.presence import (
    PARENT_SESSION_ID,
    PARENT_STREAM_ID,
    SUBAGENT_PROJECT_COMMANDS,
    TURN_BREAKER_SCOPE,
    TURN_PRESENCE,
    TURN_STREAM_ID,
    BreakerKind,
    breaker_kind,
)
from src.utils.user_intent import chat_intent

from tests.support.presence import fresh, lapse
from tests.support.review import CountingCompleter, make_command_reviewer
from tests.support.session_db import empty_session_db as empty_session_db

pytestmark = pytest.mark.usefixtures("empty_session_db")

_SOUL = AgentIdentity.for_role(agent_id="BreakerExecProbe", role="Owner", is_human=False)
_EXAMPLE = (
    Path(__file__).resolve().parents[2] / "ToukaProxy" / "config" / "auth_policies.json.example"
)
_POLICY = AuthPoliciesConfig.model_validate(json.loads(_EXAMPLE.read_text(encoding="utf-8")))
_CONFIG = {"model": "claude-haiku-5-5", "max_tokens": 300, "timeout_s": 7.0}
_ESCALATE = '{"verdict": "escalate", "reason": "not sure the user wants this"}'
_SESSION = "s-breaker-exec"
_WAIT_S = 5.0


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> str:
        self.calls.append(kwargs)
        return json.dumps({"ok": True})


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch):
    approval_service.reset_for_test()
    monkeypatch.setattr(reviewer_module.audit_service, "log_decision", lambda *_a: None)
    yield
    approval_service.reset_for_test()
    stream_buffer_service._streams.pop(_SESSION, None)


def _reviewer(
    monkeypatch: pytest.MonkeyPatch, text: str = _ESCALATE, config: dict[str, Any] = _CONFIG
) -> CountingCompleter:
    completer = CountingCompleter(text)
    reviewer = AutoReviewer(completer, config_loader=lambda: config)
    monkeypatch.setattr(executor_module, "auto_reviewer", reviewer)
    return completer


def _executor(monkeypatch: pytest.MonkeyPatch, registry: dict[str, Any]) -> ToolExecutor:
    bindings = dict(executor_module.BUILTIN_EXECUTION_BINDINGS)
    for name, handler in registry.items():
        if name in bindings:
            bindings[name] = replace(bindings[name], handler=handler)
    monkeypatch.setattr(executor_module, "BUILTIN_EXECUTION_BINDINGS", bindings)
    monkeypatch.setattr(permission_service, "evaluate_policy", _POLICY.evaluate)
    return ToolExecutor(
        protocol_manager=None, tool_registry=registry, memory_tool_registry={},
        enforce_advertised=False,
    )


async def _turn(mode: str = "Auto") -> dict[str, Any]:
    """有人在場的聊天那一輪：真的在跑的回覆串流、人類主體、這一輪的格。"""
    entry = await stream_buffer_service.create(_SESSION)
    return {
        "identity": _SOUL,
        "auth_level": mode,
        "session_id": _SESSION,
        "resumable_stream": True,
        TURN_PRESENCE: fresh(),  # 剛操作過（ADR-0366）
        "human_principal_id": "owner-1",
        TURN_STREAM_ID: entry.stream_id,
        TURN_BREAKER_SCOPE: BreakerScope(),
        "user_intent": chat_intent([{"role": "user", "content": "跑一下測試"}]),
    }


async def _run(
    executor: ToolExecutor,
    ctx: dict[str, Any],
    name: str = "execute_command",
    args: dict[str, Any] | None = None,
    *,
    approve: bool | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """跑一次；``approve`` 不是 None 時必須跳卡並以該決定解算。"""
    queue: asyncio.Queue = asyncio.Queue()
    async with asyncio.timeout(_WAIT_S):
        task = asyncio.create_task(
            executor.execute_to_queue(
                name, args or {"command": "pytest -q"}, "req-breaker", ctx, queue
            )
        )
        if approve is not None:
            while not approval_service._pending:
                assert not task.done(), "應該跳出審批卡"
                await asyncio.sleep(0.005)
            exec_id = next(iter(approval_service._pending))
            await approval_service.resolve(exec_id, approved=approve, resolver="tester")
        result = await task
    events = []
    while not queue.empty():
        item = queue.get_nowait()
        if item is not None:
            events.append(item)
    return result, events


async def _trip(executor: ToolExecutor, ctx: dict[str, Any]) -> None:
    """連續被轉人 3 次（每張卡都拒絕）。"""
    for _ in range(3):
        await _run(executor, ctx, approve=False)


# ── 人核准就解除（只清連續） ──────────────────────────────────────────────────


async def test_approving_a_breaker_card_lets_the_next_action_reach_the_reviewer(monkeypatch):
    completer = _reviewer(monkeypatch)
    executor = _executor(monkeypatch, {"execute_command": _Recorder()})
    ctx = await _turn()
    await _trip(executor, ctx)
    cell = ctx[TURN_BREAKER_SCOPE].main
    assert (completer.calls, cell.tripped_code()) == (3, "p7_breaker")
    await _run(executor, ctx, approve=True)  # 熔斷造成的卡（不問模型），人核准
    assert completer.calls == 3
    assert (cell.consecutive, cell.total) == (0, 3)
    await _run(executor, ctx, approve=False)  # 下一個動作又會送審查員
    assert completer.calls == 4


async def test_approving_a_reviewer_escalation_clears_only_the_consecutive_count(monkeypatch):
    _reviewer(monkeypatch)
    executor = _executor(monkeypatch, {"execute_command": _Recorder()})
    ctx = await _turn()
    await _run(executor, ctx, approve=False)
    await _run(executor, ctx, approve=True)
    cell = ctx[TURN_BREAKER_SCOPE].main
    assert (cell.consecutive, cell.total) == (0, 2)


async def test_rejecting_the_card_keeps_the_breaker_tripped(monkeypatch):
    completer = _reviewer(monkeypatch)
    executor = _executor(monkeypatch, {"execute_command": _Recorder()})
    ctx = await _turn()
    await _trip(executor, ctx)
    await _run(executor, ctx, approve=False)
    assert ctx[TURN_BREAKER_SCOPE].main.tripped_code() == "p7_breaker"
    await _run(executor, ctx, approve=False)
    assert completer.calls == 3  # 還是熔斷：不問模型


async def test_approving_a_floor_card_does_not_clear_the_count(monkeypatch):
    _reviewer(monkeypatch)
    executor = _executor(monkeypatch, {"execute_command": _Recorder()})
    ctx = await _turn()
    await _trip(executor, ctx)
    await _run(executor, ctx, args={"command": "cat .env"}, approve=True)  # 底線 F2：HUMAN_ONLY
    assert ctx[TURN_BREAKER_SCOPE].main.tripped_code() == "p7_breaker"


def _present_but_not_a_turn() -> dict[str, Any]:
    """有人在場、有人類主體，但不是聊天那一輪（沒有這一輪的串流）：計數走沒人在場那張表."""
    return {
        "identity": _SOUL,
        "auth_level": "Auto",
        "session_id": _SESSION,
        "resumable_stream": True,
        TURN_PRESENCE: fresh(),
        "human_principal_id": "owner-1",
        "user_intent": chat_intent([{"role": "user", "content": "跑一下測試"}]),
    }


async def test_approving_a_card_does_not_clear_the_unattended_table(monkeypatch):
    """人核准只清有人在場那一輪的格；同一段對話在表裡那一項（心跳也用它）不能人工清掉."""
    completer = _reviewer(monkeypatch)
    executor = _executor(monkeypatch, {"execute_command": _Recorder()})
    ctx = _present_but_not_a_turn()
    await _trip(executor, ctx)
    entry = reviewer_module.unattended_breakers.scope(_SESSION).main
    assert (completer.calls, entry.consecutive) == (3, 3)
    await _run(executor, ctx, approve=True)
    assert (entry.consecutive, entry.tripped_code()) == (3, "p7_breaker")
    await _run(executor, ctx, approve=False)
    assert completer.calls == 3  # 還是熔斷：不問模型


# ── 互審驗證指令（_CommandReviewer）和這一輪的工具算同一格 ───────────────────────


def _command_reviewer(monkeypatch: pytest.MonkeyPatch, ctx: dict[str, Any]) -> Any:
    _reviewer(monkeypatch)
    return make_command_reviewer(
        executor_module.auto_reviewer, _SOUL, ctx, session_id=_SESSION
    )


async def test_verification_commands_count_in_the_turn_cell_and_approval_clears_it(monkeypatch):
    ctx = await _turn()
    review = _command_reviewer(monkeypatch, ctx)
    outcome = await review("pytest -q")
    cell = ctx[TURN_BREAKER_SCOPE].main
    assert (outcome.verdict, cell.consecutive) == ("escalate", 1)
    review.human_approved()
    assert (cell.consecutive, cell.total) == (0, 1)


async def test_verification_approval_does_not_clear_the_unattended_table(monkeypatch):
    ctx = _present_but_not_a_turn()
    review = _command_reviewer(monkeypatch, ctx)
    await review("pytest -q")
    entry = reviewer_module.unattended_breakers.scope(_SESSION).main
    review.human_approved()
    assert entry.consecutive == 1


async def test_a_verification_review_after_stop_skips_the_model(monkeypatch):
    ctx = await _turn()
    completer = _reviewer(monkeypatch)
    review = make_command_reviewer(
        executor_module.auto_reviewer, _SOUL, ctx, session_id=_SESSION
    )
    monkeypatch.setattr(parent_turn, "request_stopped", lambda _ctx: True)
    outcome = await review("pytest -q")
    assert (outcome.code, completer.calls, ctx[TURN_BREAKER_SCOPE].main.total) == (
        "stopped", 0, 0
    )


# ── 停止與這一輪結束 ──────────────────────────────────────────────────────────


def _assert_stopped(result: str, events: list[dict[str, Any]], recorder: _Recorder) -> None:
    """停止或這一輪已結束：直接回已停止，不跳卡、不執行、不另外提示攔截."""
    payload = json.loads(result)
    assert payload["reason"] == "stopped_by_user"
    assert recorder.calls == []
    assert [e for e in events if e.get("type") == "tool_approval_request"] == []
    assert [e for e in events if e.get("type") == "turn_notice"] == []


async def test_a_review_after_the_turn_stream_is_gone_skips_the_model(monkeypatch):
    completer = _reviewer(monkeypatch)
    recorder = _Recorder()
    executor = _executor(monkeypatch, {"execute_command": recorder})
    ctx = await _turn()
    stream_buffer_service._streams.pop(_SESSION, None)  # 串流被取代、清掉或超過上限
    result, events = await _run(executor, ctx)
    cell = ctx[TURN_BREAKER_SCOPE].main
    assert (completer.calls, cell.total) == (0, 0)
    _assert_stopped(result, events, recorder)


async def test_a_review_after_stop_skips_the_model(monkeypatch):
    completer = _reviewer(monkeypatch)
    recorder = _Recorder()
    executor = _executor(monkeypatch, {"execute_command": recorder})
    ctx = await _turn()
    monkeypatch.setattr(parent_turn, "request_stopped", lambda _ctx: True)
    result, events = await _run(executor, ctx)
    assert (completer.calls, ctx[TURN_BREAKER_SCOPE].main.total) == (0, 0)
    _assert_stopped(result, events, recorder)


async def test_review_should_stop_cases(monkeypatch):
    ctx = await _turn()
    assert parent_turn.review_should_stop(ctx) is False
    monkeypatch.setattr(parent_turn, "request_stopped", lambda _ctx: True)
    assert parent_turn.review_should_stop(ctx) is True
    monkeypatch.setattr(parent_turn, "request_stopped", lambda _ctx: False)
    stream_buffer_service._streams.pop(_SESSION, None)
    assert parent_turn.review_should_stop(ctx) is True  # 這一輪的串流不在了
    # 沒人在場的執行不看串流；窄開關的子代理看派它的那一輪
    assert parent_turn.review_should_stop({"heartbeat_run": True, "session_id": _SESSION}) is False
    sub = {
        "subagent_run": True,
        SUBAGENT_PROJECT_COMMANDS: True,
        PARENT_SESSION_ID: _SESSION,
        PARENT_STREAM_ID: "gone",
    }
    assert parent_turn.review_should_stop(sub) is True


# ── Manual 記帳在執行器上不跳卡 ───────────────────────────────────────────────


async def _board(_ctx: Any, _owner: Any) -> str:
    return _SESSION


async def test_manual_own_task_list_update_runs_without_a_card(monkeypatch):
    monkeypatch.setattr(executor_module, "board_conversation", _board)
    recorder = _Recorder()
    executor = _executor(monkeypatch, {"mission_tools": recorder})
    ctx = await _turn("Manual")
    args = {"action": "update_status", "task_id": "T1", "status": "DOING"}
    _result, events = await _run(executor, ctx, "mission_tools", args)
    assert len(recorder.calls) == 1
    assert not [e for e in events if e.get("type") == "tool_approval_request"]


async def test_manual_task_list_update_still_asks_without_a_live_turn(monkeypatch):
    monkeypatch.setattr(executor_module, "board_conversation", _board)
    recorder = _Recorder()
    executor = _executor(monkeypatch, {"mission_tools": recorder})
    ctx = await _turn("Manual")
    del ctx[TURN_STREAM_ID]  # 沒有這一輪的回覆串流：不算有人在場的聊天那一輪
    args = {"action": "update_status", "task_id": "T1", "status": "DOING"}
    await _run(executor, ctx, "mission_tools", args, approve=False)
    assert recorder.calls == []


# ── 「在場」降級（ADR-0366）：計數用的格與 Manual 記帳都不變 ──────────────────────


async def test_after_the_hour_with_headless_terminal_the_count_goes_on_in_the_same_cell(
    monkeypatch,
):
    """管理員打開 ``headless_terminal``：降級前擋 2 次、降級後再擋 1 次就熔斷，格還是這一輪的。"""
    completer = _reviewer(monkeypatch, config={**_CONFIG, "headless_terminal": True})
    recorder = _Recorder()
    executor = _executor(monkeypatch, {"execute_command": recorder})
    ctx = await _turn()
    await _run(executor, ctx, approve=False)
    await _run(executor, ctx, approve=False)
    lapse(ctx[TURN_PRESENCE])
    assert breaker_kind(ctx) is BreakerKind.ATTENDED
    result, events = await _run(executor, ctx)  # 沒人在場的標準送審、轉人＝拒絕（不跳卡）
    cell = ctx[TURN_BREAKER_SCOPE].main
    assert (completer.calls, cell.tripped_code()) == (3, "p7_breaker")
    assert json.loads(result)["reason"] == "presence_lapsed"
    assert recorder.calls == []
    assert [e for e in events if e.get("type") == "tool_approval_request"] == []


async def test_after_the_hour_by_default_the_count_does_not_move(monkeypatch):
    """預設設定：降級後沒人在場的終端不送審，計數不變。"""
    completer = _reviewer(monkeypatch)
    executor = _executor(monkeypatch, {"execute_command": _Recorder()})
    ctx = await _turn()
    await _run(executor, ctx, approve=False)
    await _run(executor, ctx, approve=False)
    lapse(ctx[TURN_PRESENCE])
    result, _events = await _run(executor, ctx)
    cell = ctx[TURN_BREAKER_SCOPE].main
    assert (completer.calls, cell.consecutive, cell.total) == (2, 2, 2)
    assert json.loads(result)["reason"] == "presence_lapsed"


async def test_manual_own_task_list_update_still_runs_without_a_card_after_the_hour(monkeypatch):
    monkeypatch.setattr(executor_module, "board_conversation", _board)
    recorder = _Recorder()
    executor = _executor(monkeypatch, {"mission_tools": recorder})
    ctx = await _turn("Manual")
    lapse(ctx[TURN_PRESENCE])
    args = {"action": "update_status", "task_id": "T1", "status": "DOING"}
    _result, events = await _run(executor, ctx, "mission_tools", args)
    assert len(recorder.calls) == 1
    assert not [e for e in events if e.get("type") == "tool_approval_request"]
