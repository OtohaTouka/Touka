"""按停止之後，還沒開始的動作不開始（ADR-0318 2026-12-16 修訂）.

以前按停止只殺得到已經登記的行程：剛放行、還在準備啟動的指令，互審的驗證指令，安裝技能與演化的
後續階段，都會在背景跑完。這裡釘住每一個「看停止」的地方：

- 執行器：放行之後（YOLO、審查員、人按核准）按停止就不交給工具；上一輪、別段對話的停止不擋。
- 終端：停在準備隔離、停在啟動途中都收得掉；前景、背景、舊核准通道相同。這一輪正常結束不影響背景
  指令。
- 互審驗證指令：停止端點殺得到、等人的卡會收掉，不送審、不計次數。
- 自帶核准的工具與演化：停止之後才按的核准不算。
- 心跳：旗標被下一則訊息清掉，照樣認得自己被停止過。

全部沙盒；行程只有這支 Python 自己，不打網路、不問真模型。
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from memory_server.models.mission import TaskStatus
from memory_server.services.mission_manager import MissionManager
from src.core.exceptions import ErrorCode, ToukaException
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.safety import AuthPoliciesConfig
from src.routers import terminal as terminal_router
from src.routers import ui_sessions
from src.services import approval_flow, parent_turn
from src.services import auto_reviewer as reviewer_module
from src.services import dispatcher as dispatcher_module
from src.services import tool_executor as executor_module
from src.services.approval_service import approval_service
from src.services.auto_reviewer import AutoReviewer
from src.services.hooks import stopping
from src.services.hooks.stopping import stop_baseline
from src.services.permission_service import permission_service
from src.services.process_registry import process_registry
from src.services.review import evidence, review_loop
from src.services.review.budget import _reset_review_ledger
from src.services.rhythm_service import rhythm_service
from src.services.stream_buffer_service import stream_buffer_service
from src.services.tool_executor import ToolExecutor
from src.tools import mission_tools as mt
from src.tools import terminal
from src.tools.builtin import evolution, system
from src.utils.presence import (
    PARENT_SESSION_ID,
    PARENT_STREAM_ID,
    SUBAGENT_PROJECT_COMMANDS,
    TURN_PRESENCE,
    TURN_STREAM_ID,
)
from src.utils.user_intent import chat_intent

from tests.support.hook_wiring import group, install_hooks
from tests.support.isolation import record_evolution_build
from tests.support.presence import fresh
from tests.support.review import FakeCompleter
from tests.support.session_db import empty_session_db as empty_session_db
from tests.support.soul_owners import admins_own_souls as admins_own_souls

if TYPE_CHECKING:
    from collections.abc import Callable

    from src.services.completion import CompletionResult

pytestmark = pytest.mark.usefixtures("empty_session_db")

_ROOT = Path(__file__).resolve().parents[2]
_POLICY = AuthPoliciesConfig.model_validate(
    json.loads(
        (_ROOT / "ToukaProxy" / "config" / "auth_policies.json.example").read_text(encoding="utf-8")
    )
)
_SOUL = AgentIdentity.for_role(agent_id="StopProbe", role="Owner", is_human=False)
_SESSION = "s-stop-before-start"
_WAIT_S = 10.0
_SLEEP = "import time; time.sleep(30)"


def _press_stop(session_id: str = _SESSION) -> None:
    """停止端點先做的那一步：設旗標、次數加一."""
    rhythm_service.interrupt_session(session_id)


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch):
    approval_service.reset_for_test()
    _reset_review_ledger()
    terminal.reset_async_state_for_test()
    process_registry.reload_all()
    rhythm_service.reload_all()
    monkeypatch.setattr(reviewer_module.audit_service, "log_decision", lambda *_a: None)
    yield
    terminal.reset_async_state_for_test()
    process_registry.reload_all()
    rhythm_service.reload_all()
    stream_buffer_service._streams.pop(_SESSION, None)
    approval_service.reset_for_test()
    _reset_review_ledger()


# ── 執行器：放行之後還沒開始的工具 ──────────────────────────────────────────────


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> str:
        self.calls.append(kwargs)
        return json.dumps({"ok": True})


def _executor(monkeypatch: pytest.MonkeyPatch, handler: Any) -> ToolExecutor:
    bindings = dict(executor_module.BUILTIN_EXECUTION_BINDINGS)
    bindings["execute_command"] = replace(bindings["execute_command"], handler=handler)
    monkeypatch.setattr(executor_module, "BUILTIN_EXECUTION_BINDINGS", bindings)
    monkeypatch.setattr(permission_service, "evaluate_policy", _POLICY.evaluate)
    return ToolExecutor(
        protocol_manager=None, tool_registry={"execute_command": handler},
        memory_tool_registry={}, enforce_advertised=False,
    )  # fmt: skip


async def _turn(mode: str, **extra: Any) -> dict[str, Any]:
    """有人在場的聊天那一輪：真的在跑的回覆串流、這一輪的停止起點."""
    entry = await stream_buffer_service.create(_SESSION)
    rhythm_service.clear_interrupt(_SESSION)
    return {
        "identity": _SOUL,
        "auth_level": mode,
        "session_id": _SESSION,
        "resumable_stream": True,
        TURN_PRESENCE: fresh(),
        "human_principal_id": "owner-1",
        TURN_STREAM_ID: entry.stream_id,
        "user_intent": chat_intent([{"role": "user", "content": "跑一下測試"}]),
        **stop_baseline(_SESSION),
        **extra,
    }


async def _execute(
    executor: ToolExecutor, ctx: dict[str, Any], *, on_card: Callable[[str], Any] | None = None
) -> tuple[str, list[dict[str, Any]]]:
    queue: asyncio.Queue = asyncio.Queue()
    async with asyncio.timeout(_WAIT_S):
        task = asyncio.create_task(
            executor.execute_to_queue(
                "execute_command", {"command": "pytest -q"}, "req-stop", ctx, queue
            )
        )
        if on_card is not None:
            while not approval_service._pending:
                assert not task.done(), "應該跳出審批卡"
                await asyncio.sleep(0.005)
            await on_card(next(iter(approval_service._pending)))
        result = await task
    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    assert events[-1] is None  # 迴圈靠這個結束記號數工具
    return result, [event for event in events if event is not None]


def _assert_not_started(
    result: str, events: list[dict[str, Any]], recorder: _Recorder
) -> None:
    assert recorder.calls == []
    assert json.loads(result)["reason"] == "stopped_by_user"
    kinds = [event.get("type") for event in events]
    assert "tool_start" not in kinds and "turn_notice" not in kinds
    assert [e["status"] for e in events if e.get("type") == "tool_result"] == ["error"]


def _stop_after_clearance(monkeypatch: pytest.MonkeyPatch, press: Callable[[], None]) -> None:
    """核准段剛放行，人就按了停止."""
    real = ToolExecutor._clear_for_execution

    async def cleared(self: ToolExecutor, call: Any) -> Any:
        clearance = await real(self, call)
        assert clearance.blocked is None
        press()
        return clearance

    monkeypatch.setattr(ToolExecutor, "_clear_for_execution", cleared)


async def test_a_yolo_call_does_not_start_after_stop(monkeypatch):
    recorder = _Recorder()
    executor = _executor(monkeypatch, recorder)
    ctx = await _turn("YOLO")
    _stop_after_clearance(monkeypatch, _press_stop)
    denied = MagicMock()
    monkeypatch.setattr(executor_module, "notify_permission_denied", denied)
    result, events = await _execute(executor, ctx)
    _assert_not_started(result, events, recorder)
    # 停止不是被拒：交給 hook 那一層的原因就是「使用者按停止」，那裡會略過
    assert [call.args[2] for call in denied.call_args_list] == ["stopped_by_user"]


def _reviewer(
    monkeypatch: pytest.MonkeyPatch, verdict: str, *,
    thinking: Callable[[], None] | None = None, module: Any = executor_module,
) -> AsyncMock:  # fmt: skip
    """Auto 審查員的假模型；``thinking`` 在它想的時候做一件事（按停止）."""

    model = FakeCompleter(json.dumps({"verdict": verdict, "reason": "because"}))

    async def answer(*args: Any, **kwargs: Any) -> CompletionResult:
        if thinking is not None:
            thinking()
        return await model(*args, **kwargs)

    completer = AsyncMock(side_effect=answer)
    config = {"model": "claude-haiku-5-5", "max_tokens": 300, "timeout_s": 7.0}
    monkeypatch.setattr(
        module, "auto_reviewer", AutoReviewer(completer, config_loader=lambda: config)
    )
    return completer


async def test_a_reviewer_approved_call_does_not_start_after_stop(monkeypatch):
    completer = _reviewer(monkeypatch, "allow")
    recorder = _Recorder()
    executor = _executor(monkeypatch, recorder)
    ctx = await _turn("Auto")
    _stop_after_clearance(monkeypatch, _press_stop)
    result, events = await _execute(executor, ctx)
    assert completer.await_count == 1
    _assert_not_started(result, events, recorder)


@pytest.mark.parametrize("stopped", [True, False])
async def test_no_card_or_hook_when_stop_came_while_the_reviewer_was_thinking(
    monkeypatch, tmp_path, stopped
):
    """審查員還在想時按了停止、結論是轉人：不問 hook、不通知、不跳卡，也不算看著卡按停止."""
    hooks = install_hooks(tmp_path, monkeypatch)
    hooks.configure({"PermissionRequest": [group()], "Notification": [group()]})
    spoken = AsyncMock()
    monkeypatch.setattr(approval_flow, "remember_spoken", spoken)
    completer = _reviewer(monkeypatch, "escalate", thinking=_press_stop if stopped else None)
    recorder = _Recorder()
    executor = _executor(monkeypatch, recorder)
    ctx = await _turn("Auto")
    if not stopped:  # 對照：沒按停止就照常問 hook、跳卡
        await _execute(executor, ctx, on_card=lambda exec_id: approval_service.resolve(
            exec_id, approved=True, resolver="tester"
        ))  # fmt: skip
        assert len(recorder.calls) == 1 and "PermissionRequest" in hooks.http.events()
        return
    result, events = await _execute(executor, ctx)
    assert completer.await_count == 1
    _assert_not_started(result, events, recorder)
    assert "tool_approval_request" not in [event.get("type") for event in events]
    assert hooks.http.events() == []
    spoken.assert_not_awaited()


@pytest.mark.parametrize("stopped", [True, False])
async def test_a_pre_tool_hook_does_not_run_after_stop(monkeypatch, tmp_path, stopped):
    hooks = install_hooks(tmp_path, monkeypatch)
    hooks.configure({"PreToolUse": [group()]})
    recorder = _Recorder()
    executor = _executor(monkeypatch, recorder)
    ctx = await _turn("YOLO")
    if stopped:
        _press_stop()
    result, events = await _execute(executor, ctx)
    assert hooks.http.events() == ([] if stopped else ["PreToolUse"])
    if stopped:
        _assert_not_started(result, events, recorder)


async def test_no_card_when_the_turn_was_replaced_while_the_reviewer_was_thinking(monkeypatch):
    _reviewer(
        monkeypatch, "escalate",
        thinking=lambda: stream_buffer_service._streams.pop(_SESSION, None),
    )  # fmt: skip
    denied = MagicMock()
    monkeypatch.setattr(executor_module, "notify_permission_denied", denied)
    recorder = _Recorder()
    result, events = await _execute(_executor(monkeypatch, recorder), await _turn("Auto"))
    assert recorder.calls == [] and json.loads(result)["reason"] == "approval_cancelled"
    assert "tool_approval_request" not in [event.get("type") for event in events]
    assert [call.args[2] for call in denied.call_args_list] == ["stopped_by_user"]


async def test_a_card_closes_when_its_turn_was_replaced(monkeypatch):
    """沒按停止、這一輪被新的一輪取代：卡收掉，不讓人按了核准以為做了；不算看著卡按停止."""
    monkeypatch.setattr(approval_flow, "APPROVAL_STOP_CHECK_SECONDS", 0.01)
    spoken = AsyncMock()
    monkeypatch.setattr(approval_flow, "remember_spoken", spoken)
    recorder = _Recorder()
    executor = _executor(monkeypatch, recorder)
    ctx = await _turn("Manual")
    result, events = await _execute(
        executor, ctx, on_card=lambda _exec_id: stream_buffer_service.create(_SESSION)
    )
    decisions = [e["decision"] for e in events if e.get("type") == "tool_approval_resolved"]
    assert decisions == ["cancelled"] and approval_service.pending_count() == 0
    assert recorder.calls == [] and json.loads(result)["reason"] == "approval_cancelled"
    spoken.assert_not_awaited()


async def test_a_call_the_person_just_approved_does_not_start_after_stop(monkeypatch):
    recorder = _Recorder()
    executor = _executor(monkeypatch, recorder)
    ctx = await _turn("Manual")

    async def approve_then_stop(exec_id: str) -> None:
        await approval_service.resolve(exec_id, approved=True, resolver="tester")
        _press_stop()

    result, events = await _execute(executor, ctx, on_card=approve_then_stop)
    decisions = [e["decision"] for e in events if e.get("type") == "tool_approval_resolved"]
    assert decisions == ["approved"]
    _assert_not_started(result, events, recorder)


async def test_nothing_starts_once_the_turns_reply_is_gone(monkeypatch):
    """沒按停止，但這一輪已被新的一輪取代或收掉：結果沒有人收，也不開始."""
    recorder = _Recorder()
    executor = _executor(monkeypatch, recorder)
    ctx = await _turn("YOLO")
    _stop_after_clearance(
        monkeypatch, lambda: stream_buffer_service._streams.pop(_SESSION, None)
    )
    result, events = await _execute(executor, ctx)
    _assert_not_started(result, events, recorder)


async def test_an_earlier_stop_or_another_conversations_stop_does_not_block(monkeypatch):
    recorder = _Recorder()
    executor = _executor(monkeypatch, recorder)
    _press_stop()  # 上一輪按的：新的一輪開始時清掉旗標、記下新的起點
    ctx = await _turn("YOLO")
    _press_stop("s-someone-else")
    await _execute(executor, ctx)
    assert len(recorder.calls) == 1


async def test_a_heartbeat_tool_does_not_start_after_stop_even_if_the_flag_was_cleared(monkeypatch):
    recorder = _Recorder()
    executor = _executor(monkeypatch, recorder)
    ctx = {
        "identity": _SOUL, "auth_level": "YOLO", "session_id": _SESSION, "heartbeat_run": True,
        **stop_baseline(_SESSION),
    }  # fmt: skip
    await _execute(executor, ctx)
    assert len(recorder.calls) == 1  # 沒按停止照跑（心跳沒有回覆串流）
    _press_stop()
    rhythm_service.clear_interrupt(_SESSION)  # 下一則訊息開始時清掉旗標
    result, _events = await _execute(executor, ctx)
    assert json.loads(result)["reason"] == "stopped_by_user"
    assert len(recorder.calls) == 1


async def test_a_subagent_may_still_finish_its_report_after_its_turn_ended():
    """ADR-0333：派它的那一輪結束後只收指令，其他工具照常（寫完報告）；審查照舊當停止."""
    sub = {
        "subagent_run": True, SUBAGENT_PROJECT_COMMANDS: True,
        PARENT_SESSION_ID: _SESSION, PARENT_STREAM_ID: "gone",
    }  # fmt: skip
    assert parent_turn.own_turn_over(sub) is False
    assert parent_turn.review_should_stop(sub) is True


async def test_a_real_turn_still_runs_its_tools(monkeypatch):
    """真的走 ``dispatch_request``：它建的串流編號對得上，工具照跑（擋錯會讓整個聊天不能用）."""
    recorder = _Recorder()
    executor = _executor(monkeypatch, recorder)
    results: list[str] = []

    async def generator(_model: Any, _request: Any, _identity: Any, _rid: Any, _t: Any, ctx: Any,
                        **_kw: Any) -> Any:  # fmt: skip
        async def stream() -> Any:
            result, _events = await _execute(executor, ctx)
            results.append(result)
            yield "data: [DONE]\n\n"

        return stream()

    monkeypatch.setattr(dispatcher_module, "get_stream_generator", generator)
    ctx = PipelineContext(session_id=_SESSION, identity=_SOUL)
    ctx.update(
        {"resumable_stream": True, TURN_PRESENCE: fresh(),
         "human_principal_id": "owner-1", "auth_level": "YOLO",
         **stop_baseline(_SESSION)}
    )  # fmt: skip
    request = SimpleNamespace(stream=True, incognito=False, ui_persistence=None)
    response = await dispatcher_module.dispatch_request(
        "test-model", request, _SOUL, "req-real", 0.0, ctx
    )
    async with asyncio.timeout(_WAIT_S):
        _ = [chunk async for chunk in response.body_iterator]
    assert parent_turn.attended_turn(ctx) and ctx[TURN_STREAM_ID]
    assert len(recorder.calls) == 1, results


# ── 終端：準備與啟動途中按停止 ──────────────────────────────────────────────────


class _Plan:
    """執行計畫的替身：照著啟動這支 Python，數釋放的次數."""

    def __init__(self, cwd: Path, code: str) -> None:
        self.argv = (sys.executable, "-c", code)
        self.cwd, self.env, self.pass_fds = cwd, None, ()
        self.released = 0

    def release(self) -> None:
        self.released += 1


class _Prepared:
    def __init__(self, plan: _Plan) -> None:
        self.plan, self.reported = plan, 0

    def report(self) -> None:
        self.reported += 1

    def port_hint(self, _code: int, _text: str) -> None:
        return None


class _Launch:
    """換掉一個模組的準備與啟動：在指定的那一刻按停止，記下啟動了什麼."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, module: Any, tmp_path: Path, *,
        code: str = _SLEEP, stop_in: str = "", press: Callable[[], None] = _press_stop,
    ) -> None:  # fmt: skip
        self.prepared = _Prepared(_Plan(tmp_path, code))
        self.procs: list[Any] = []
        self.started = asyncio.Event()
        real_spawn = module.spawn_exec

        async def prepare(*_args: Any, **_kwargs: Any) -> _Prepared:
            if stop_in == "prepare":
                press()
            return self.prepared

        async def spawn(*argv: Any, **kwargs: Any) -> Any:
            proc = await real_spawn(*argv, **kwargs)
            self.procs.append(proc)
            if stop_in == "spawn":
                press()
            self.started.set()
            return proc

        monkeypatch.setattr(module, "prepare_command", prepare)
        monkeypatch.setattr(module, "spawn_exec", spawn)

    def assert_cleaned(self, *, spawned: bool) -> None:
        assert len(self.procs) == int(spawned)
        assert all(proc.returncode is not None for proc in self.procs)
        assert (self.prepared.plan.released, self.prepared.reported) == (1, 1)
        assert process_registry.total() == 0


def _command_ctx(**extra: Any) -> dict[str, Any]:
    return {
        "identity": _SOUL, "session_id": _SESSION, **stop_baseline(_SESSION),
        "resumable_stream": True, TURN_PRESENCE: fresh(), **extra,
    }  # fmt: skip


async def _command(ctx: dict[str, Any], **kwargs: Any) -> str:
    kwargs = {"auth_level": "Manual", "_hitl_preapproved": True, **kwargs}
    async with asyncio.timeout(_WAIT_S):
        return await terminal.execute_command(
            "sleep 30", _SOUL, session_id=_SESSION, _call_id="c1", _ctx=ctx, **kwargs
        )


async def _settled(handle: str) -> dict[str, Any]:
    record = terminal._ASYNC_RESULTS[json.loads(handle)["execution_id"]]
    async with asyncio.timeout(_WAIT_S):
        await asyncio.gather(record["_task"], return_exceptions=True)
    return record


@pytest.fixture
def drive(zone_data_root: Path) -> Path:
    return zone_data_root


@pytest.mark.parametrize(("moment", "spawned"), [("prepare", False), ("spawn", True)])
async def test_a_foreground_command_is_called_off_while_starting(
    monkeypatch, drive, tmp_path, moment, spawned
):
    launch = _Launch(monkeypatch, terminal, tmp_path, stop_in=moment)
    result = json.loads(await _command(_command_ctx()))
    assert (result["error_class"], result["reason"]) == ("permission_denied", "stopped_by_user")
    launch.assert_cleaned(spawned=spawned)


@pytest.mark.parametrize(("moment", "spawned"), [("prepare", False), ("spawn", True)])
async def test_a_background_command_is_called_off_while_starting(
    monkeypatch, drive, tmp_path, moment, spawned
):
    launch = _Launch(monkeypatch, terminal, tmp_path, stop_in=moment)
    record = await _settled(await _command(_command_ctx(), background=True))
    assert record["status"] == "error"
    assert json.loads(record["result"])["reason"] == "stopped_by_user"
    launch.assert_cleaned(spawned=spawned)


async def _approved_after_stop(*_args: Any, stopped: Callable[[], bool], **_kw: Any) -> Any:
    """停止之後才按的核准；交進來的 ``stopped`` 要認得這次停止，申請才收得掉."""
    assert not stopped()
    _press_stop()
    assert stopped()
    return True, {}


async def _approved(*_args: Any, **_kwargs: Any) -> tuple[bool, dict]:
    return True, {}


async def test_the_older_approval_window_does_not_start_a_command_after_stop(
    monkeypatch, drive, tmp_path
):
    """等核准時按停止：之後才按的核准不算，連準備都沒有."""
    monkeypatch.setattr(terminal, "_is_touka_ui_available", lambda: True)
    monkeypatch.setattr("src.routers.terminal.request_approval", _approved_after_stop)
    launch = _Launch(monkeypatch, terminal, tmp_path)
    record = await _settled(await _command(_command_ctx(), _hitl_preapproved=False))
    assert record["status"] == "error"
    assert json.loads(record["result"])["reason"] == "stopped_by_user"
    assert launch.procs == [] and launch.prepared.plan.released == 0


@pytest.mark.parametrize(("moment", "spawned"), [("prepare", False), ("spawn", True)])
async def test_a_command_approved_in_the_older_window_is_called_off_while_starting(
    monkeypatch, drive, tmp_path, moment, spawned
):
    """核准之後、還在啟動時按停止：和前景、背景一樣收掉."""
    monkeypatch.setattr(terminal, "_is_touka_ui_available", lambda: True)
    monkeypatch.setattr("src.routers.terminal.request_approval", _approved)
    launch = _Launch(monkeypatch, terminal, tmp_path, stop_in=moment)
    record = await _settled(await _command(_command_ctx(), _hitl_preapproved=False))
    assert record["status"] == "error"
    assert json.loads(record["result"])["reason"] == "stopped_by_user"
    launch.assert_cleaned(spawned=spawned)


async def test_stop_still_kills_a_command_that_is_running(monkeypatch, drive, tmp_path):
    """登記之後才按停止：由真的停止端點殺掉（和上面兩條合起來沒有空窗）."""
    monkeypatch.setattr(ui_sessions, "_authorized_stream_state", AsyncMock(return_value=None))
    launch = _Launch(monkeypatch, terminal, tmp_path)
    running = asyncio.create_task(_command(_command_ctx()))
    async with asyncio.timeout(_WAIT_S):
        await launch.started.wait()
        while process_registry.count(_SESSION) == 0:
            await asyncio.sleep(0.005)
        await ui_sessions.stop_session_tasks(_SESSION, None, _SOUL)
        await running
    launch.assert_cleaned(spawned=True)


@pytest.mark.parametrize("background", [False, True])
async def test_a_command_is_not_called_off_by_other_stops_or_a_finished_turn(
    monkeypatch, drive, tmp_path, background
):
    """上一輪、別段對話的停止不算；背景指令在那一輪正常結束（串流不在了）之後照跑."""
    _press_stop()
    rhythm_service.clear_interrupt(_SESSION)
    ctx = _command_ctx(
        **{"resumable_stream": True, "human_principal_id": "owner-1", TURN_STREAM_ID: "finished"}
    )
    launch = _Launch(
        monkeypatch, terminal, tmp_path, code="print('ran')", stop_in="prepare",
        press=lambda: _press_stop("s-someone-else"),
    )  # fmt: skip
    result = await _command(ctx, background=background)
    if background:
        result = (await _settled(result))["result"]
    assert "ran" in result and "EXIT_CODE: 0" in result
    launch.assert_cleaned(spawned=True)


def test_a_background_command_keeps_only_what_the_stop_check_needs():
    ctx = {"session_id": "s", "stop_baseline": 2, "ui_pending": None, "messages": ["很大"]}
    assert stopping.stop_marks(ctx) == {"session_id": "s", "stop_baseline": 2, "ui_pending": None}
    assert stopping.stop_marks({}) == {}


# ── 互審的驗證指令 ──────────────────────────────────────────────────────────────


async def _board(cmd: str = "pytest -q") -> MissionManager:
    manager = MissionManager()
    task = {"id": "t1", "description": "跑驗證", "review_required": True, "verification_cmd": cmd}
    await manager.initialize_mission(identity=_SOUL, goal="停止", initial_tasks=[task])
    await manager.update_task(identity=_SOUL, task_id="t1", status=TaskStatus.DOING)
    return manager


async def _review(ctx: dict[str, Any], **kwargs: Any) -> str:
    kwargs = {"auth_level": "YOLO", **kwargs}
    async with asyncio.timeout(_WAIT_S):
        return str(
            await mt.mission_tools(
                action="request_review", task_id="t1", identity=_SOUL, session_id=_SESSION,
                model="m", critic_model="critic", _ctx=ctx, **kwargs,
            )
        )  # fmt: skip


@pytest.fixture
def critic(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """審查模型的替身：停止之後一次都不該問."""
    completer = AsyncMock(return_value='{"verdict": "REJECT", "reasoning": "r"}')
    monkeypatch.setattr(review_loop, "build_critic_completer", lambda *_a: completer)
    return completer


async def _assert_review_stopped(manager: MissionManager, result: str, critic: AsyncMock) -> None:
    payload = json.loads(result)
    assert (payload["reason"], payload["review_locked"]) == ("stopped_by_user", False)
    assert "stop" in payload["message"] and "was not run" not in payload["message"]
    critic.assert_not_awaited()
    (task,) = (await manager.get_current_mission(_SOUL)).tasks
    assert (task.review_attempts_total, task.review_locked) == (0, False)


@pytest.mark.parametrize(("moment", "spawned"), [("prepare", False), ("spawn", True)])
async def test_a_verification_command_is_called_off_while_starting(
    monkeypatch, drive, tmp_path, critic, moment, spawned
):
    manager = await _board()
    launch = _Launch(monkeypatch, evidence, tmp_path, stop_in=moment)
    result = await _review(_command_ctx())
    await _assert_review_stopped(manager, result, critic)
    launch.assert_cleaned(spawned=spawned)


async def test_stop_kills_a_running_verification_command(monkeypatch, drive, tmp_path, critic):
    monkeypatch.setattr(ui_sessions, "_authorized_stream_state", AsyncMock(return_value=None))
    manager = await _board()
    launch = _Launch(monkeypatch, evidence, tmp_path)
    running = asyncio.create_task(_review(_command_ctx()))
    async with asyncio.timeout(_WAIT_S):
        await launch.started.wait()
        while process_registry.count(_SESSION) == 0:
            await asyncio.sleep(0.005)
        stopped = await ui_sessions.stop_session_tasks(_SESSION, None, _SOUL)
    assert "terminated 1 running" in stopped["message"]
    await _assert_review_stopped(manager, await running, critic)
    launch.assert_cleaned(spawned=True)


async def test_a_verification_command_that_just_finished_is_not_sent_to_the_critic(
    monkeypatch, drive, tmp_path, critic
):
    manager = await _board()
    _Launch(monkeypatch, evidence, tmp_path, code="print('3 passed')")
    real = evidence._run_cmd

    async def run_then_stop(*args: Any, **kwargs: Any) -> Any:
        done = await real(*args, **kwargs)
        assert done.exit_code == 0
        _press_stop()
        return done

    monkeypatch.setattr(evidence, "_run_cmd", run_then_stop)
    await _assert_review_stopped(manager, await _review(_command_ctx()), critic)


async def test_without_a_stop_the_critic_is_asked(monkeypatch, drive, tmp_path, critic):
    await _board()
    _Launch(monkeypatch, evidence, tmp_path, code="print('3 passed')")
    await _review(_command_ctx())
    critic.assert_awaited_once()


async def test_stop_closes_a_verification_card_and_counts_as_speaking(
    monkeypatch, drive, tmp_path, critic
):
    """等人按的驗證卡會收掉（以前空等 180 秒）；看著卡按停止照工具卡記成開口（ADR-0357）."""
    monkeypatch.setattr(approval_flow, "APPROVAL_STOP_CHECK_SECONDS", 0.01)
    spoken = AsyncMock()
    monkeypatch.setattr(approval_flow, "remember_spoken", spoken)
    manager = await _board()
    launch = _Launch(monkeypatch, evidence, tmp_path)
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)
        if event.get("type") == "tool_approval_request":
            _press_stop()

    result = await _review(
        _command_ctx(**{TURN_STREAM_ID: "turn-1"}), auth_level="Manual", _interactive=True,
        _emit_event=emit, _call_id="call-r1",
    )  # fmt: skip
    await _assert_review_stopped(manager, result, critic)
    decisions = [e["decision"] for e in events if e.get("type") == "tool_approval_resolved"]
    assert decisions == ["cancelled"]
    spoken.assert_awaited_once_with(_SESSION, "turn-1")
    assert launch.procs == [] and approval_service.pending_count() == 0


@pytest.mark.parametrize("over", ["stopped", "replaced", ""])
async def test_no_verification_card_when_the_turn_ended_while_the_reviewer_was_thinking(
    monkeypatch, drive, tmp_path, critic, over
):
    """審查員還在想驗證指令時按了停止或這一輪被取代、結論是轉人：不跳卡、不通知、不算開口."""
    hooks = install_hooks(tmp_path, monkeypatch)
    hooks.configure({"Notification": [group()]})
    spoken = AsyncMock()
    monkeypatch.setattr(approval_flow, "remember_spoken", spoken)
    ending = {
        "stopped": _press_stop,
        "replaced": lambda: stream_buffer_service._streams.pop(_SESSION, None),
    }
    _reviewer(monkeypatch, "escalate", thinking=ending.get(over), module=mt)
    manager = await _board()
    launch = _Launch(monkeypatch, evidence, tmp_path, code="print('ok')")
    cards: list[str] = []

    async def emit(event: dict[str, Any]) -> None:
        if event.get("type") == "tool_approval_request":
            cards.append(event["id"])
            await approval_service.resolve(event["id"], approved=True, resolver="tester")

    result = await _review(
        await _turn("Auto"), auth_level="Auto", _interactive=True, _emit_event=emit,
        _call_id="call-r3",
    )  # fmt: skip
    if not over:  # 對照：照常跳卡，核准後跑完送審
        assert len(cards) == len(launch.procs) == 1
        critic.assert_awaited_once()
        return
    await _assert_review_stopped(manager, result, critic)
    assert cards == launch.procs == hooks.http.events() == []
    spoken.assert_not_awaited()


async def test_a_verification_card_closes_when_its_turn_was_replaced(
    monkeypatch, drive, tmp_path, critic
):
    monkeypatch.setattr(approval_flow, "APPROVAL_STOP_CHECK_SECONDS", 0.01)
    spoken = AsyncMock()
    monkeypatch.setattr(approval_flow, "remember_spoken", spoken)
    manager = await _board()
    launch = _Launch(monkeypatch, evidence, tmp_path)

    async def emit(event: dict[str, Any]) -> None:
        if event.get("type") == "tool_approval_request":
            await stream_buffer_service.create(_SESSION)

    result = await _review(
        await _turn("Manual"), auth_level="Manual", _interactive=True, _emit_event=emit,
        _call_id="call-r2",
    )  # fmt: skip
    await _assert_review_stopped(manager, result, critic)
    assert launch.procs == [] and approval_service.pending_count() == 0
    spoken.assert_not_awaited()


# ── 自帶核准的工具與演化 ────────────────────────────────────────────────────────


async def test_a_command_stopped_while_it_waits_takes_its_card_back(monkeypatch):
    """從清單停掉等核准的指令：申請一起收掉，按核准會說過期，也不會佔著名額（ADR-0363 PR 2b）."""
    monkeypatch.setattr(terminal_router, "require_trusted_origin", lambda _request: None)
    shown = asyncio.Event()

    async def emit(_event: dict[str, Any]) -> None:
        shown.set()

    waiting = asyncio.create_task(terminal_router.request_approval("cmd_x", _SOUL, "ls", emit=emit))
    async with asyncio.timeout(_WAIT_S):
        await shown.wait()
        assert "cmd_x" in terminal_router.pending_approvals
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
    assert "cmd_x" not in terminal_router.pending_approvals
    with pytest.raises(ToukaException) as refused:
        await terminal_router.approve_command("cmd_x", MagicMock(), identity=_SOUL)
    assert refused.value.code == ErrorCode.TERMINAL_APPROVAL_NOT_FOUND


async def test_stop_withdraws_an_approval_window(monkeypatch):
    """視窗上的申請收掉：之後按核准拿到「申請已過期」，不會說成功（畫面照這個回應寫）."""
    monkeypatch.setattr(terminal_router, "STOP_CHECK_SECONDS", 0.01)
    monkeypatch.setattr(terminal_router, "require_trusted_origin", lambda _request: None)
    shown: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        shown.append(event)
        _press_stop()

    ctx = _command_ctx()
    async with asyncio.timeout(_WAIT_S):
        answer = await terminal_router.request_approval(
            "install_x", _SOUL, "Install Skill: x", emit=emit,
            stopped=lambda: stopping.request_stopped(ctx),
        )  # fmt: skip
    assert answer == (False, {}) and len(shown) == 1
    assert "install_x" not in terminal_router.pending_approvals
    with pytest.raises(ToukaException) as refused:
        await terminal_router.approve_command("install_x", MagicMock(), identity=_SOUL)
    assert refused.value.code == ErrorCode.TERMINAL_APPROVAL_NOT_FOUND


async def test_an_approval_window_still_waits_for_the_person(monkeypatch):
    monkeypatch.setattr(terminal_router, "STOP_CHECK_SECONDS", 0.01)

    async def emit(_event: dict[str, Any]) -> None:
        async def answer() -> None:
            await asyncio.sleep(0.05)  # 看過幾次停止之後才按
            terminal_router.approval_results["install_y"] = "approved"
            terminal_router.pending_approvals["install_y"].set()

        tasks.append(asyncio.create_task(answer()))

    tasks: list[asyncio.Task] = []
    async with asyncio.timeout(_WAIT_S):
        approved, _payload = await terminal_router.request_approval(
            "install_y", _SOUL, "Install Skill: y", emit=emit, stopped=lambda: False
        )
    assert approved is True


@pytest.mark.usefixtures("admins_own_souls")
@pytest.mark.parametrize("stopped", [True, False])
async def test_a_skill_is_not_installed_after_stop(monkeypatch, stopped):
    skill = {
        "name": "Tool", "description": "d", "mcp_config": {"command": "npx", "args": ["-y", "pkg"]}
    }  # fmt: skip
    monkeypatch.setattr(system, "_market_skill", lambda _id: (skill, None))
    monkeypatch.setattr(
        system, "request_approval", _approved_after_stop if stopped else _approved
    )
    store = MagicMock()
    store.return_value.amutate = AsyncMock()
    monkeypatch.setattr(system, "McpIsolationStore", store)
    save = MagicMock()
    monkeypatch.setattr(system.config_utils, "save_config_json", save)
    manager = MagicMock(add_server=AsyncMock(return_value=True))
    result = await system.request_skill_install(
        "zz-stop-skill", identity=_SOUL, _interactive=True,
        _ctx=_command_ctx(protocol_manager=manager),
    )  # fmt: skip
    assert save.called is manager.add_server.called is (not stopped)
    if stopped:
        assert json.loads(result)["reason"] == "stopped_by_user"


_SKILL = "zz-stop-evolved"


def _seed_skill() -> None:
    guard = evolution.EvolutionPathGuard
    guard.mkdir_tool(_SKILL)
    for name, text in {"server.py": "x = 1\n", "requirements.txt": "", "spec.json": "{}"}.items():
        guard.write_tool_file(_SKILL, name, text)


@pytest.mark.usefixtures("admins_own_souls")
@pytest.mark.parametrize("stopped", [True, False])
async def test_an_evolved_tool_is_not_deployed_after_stop(monkeypatch, drive, stopped):
    _seed_skill()
    monkeypatch.setattr(
        evolution, "request_approval", _approved_after_stop if stopped else _approved
    )
    monkeypatch.setattr(evolution, "McpIsolationStore", MagicMock())
    built = record_evolution_build(monkeypatch)
    save = MagicMock()
    monkeypatch.setattr(evolution.config_utils, "save_config_json", save)
    result = await evolution.request_mcp_creation(
        _SKILL, identity=_SOUL, _interactive=True, _ctx=_command_ctx()
    )
    assert save.called is bool(built) is (not stopped)
    if stopped:
        assert json.loads(result)["reason"] == "stopped_by_user"


@pytest.mark.usefixtures("admins_own_souls")
@pytest.mark.parametrize("stage", ["build", "verify", ""])
async def test_evolution_stops_before_its_next_stage(monkeypatch, drive, stage):
    """寫好環境之後、驗證之後各看一次：停止後不再跑產生的程式、不跳部署卡."""
    _seed_skill()
    ran: list[str] = []

    async def build(**_kwargs: Any) -> str:
        ran.append("build")
        if stage == "build":
            _press_stop()
        return "Development Success"

    async def verify(**_kwargs: Any) -> Any:
        ran.append("verify")
        if stage == "verify":
            _press_stop()
        return evolution.VerifyOutcome(True, "ok")

    async def deploy(**_kwargs: Any) -> str:
        ran.append("deploy")
        return "deployed"

    monkeypatch.setattr(evolution, "write_mcp_implementation", build)
    monkeypatch.setattr(evolution, "_verify_mcp", verify)
    monkeypatch.setattr(evolution, "request_mcp_creation", deploy)
    result = await evolution.evolution_implement_and_verify(
        _SKILL, "pass", "ping", {}, submit_for_deploy=True, identity=_SOUL, _interactive=True,
        _ctx=_command_ctx(),
    )  # fmt: skip
    expected = {"build": ["build"], "verify": ["build", "verify"]}
    assert ran == expected.get(stage, ["build", "verify", "deploy"])
    if stage:
        assert json.loads(result)["reason"] == "stopped_by_user"


@pytest.mark.parametrize(("stopped", "ran"), [(True, ["venv"]), (False, ["venv", "pip"])])
async def test_stop_while_the_environment_is_built_skips_the_download(
    monkeypatch, drive, stopped, ran
):
    """建環境與裝套件是兩個程式：建環境時按了停止就不再下載、安裝."""
    _seed_skill()
    started: list[str] = []

    async def run(_skill_id: str, argv: list[str], **_kwargs: Any) -> None:
        started.append("pip" if "pip" in argv else "venv")
        if stopped:
            _press_stop()

    monkeypatch.setattr(
        evolution, "acquire_evolution_launch", AsyncMock(return_value=SimpleNamespace(run=run))
    )
    result = await evolution.write_mcp_implementation(
        _SKILL, "pass", ["pkg==1"], identity=_SOUL, _ctx=_command_ctx()
    )
    assert started == ran
    if stopped:
        assert json.loads(result)["reason"] == "stopped_by_user"
