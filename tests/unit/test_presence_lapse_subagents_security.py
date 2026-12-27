"""子代理跟著派它那一輪的「在場」（ADR-0366）：同一個時鐘，你一操作還在跑的子代理也恢復。

- 降級後才派出的子代理拿不到窄開關；降級前派出的，之後的新指令被拒（``parent_presence_lapsed``），
  取結果、停指令照常。
- 降級前派出的 YOLO 子代理之後封頂成 Auto；心跳派出的（沒有時鐘）不封頂。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from src.models.policy import PolicyContext
from src.services.permission_service import permission_service
from src.utils.presence import (
    PARENT_PRESENCE,
    PARENT_PRESENCE_LAPSED,
    SUBAGENT_PROJECT_COMMANDS,
    TURN_PRESENCE,
    subagent_project_commands,
)
from src.utils.time_utils import get_current_epoch

from tests.support.hook_wiring import (
    WAIT_S,
    Recorder,
    clean_approval_state,
    executor_with,
    use_reviewer,
)
from tests.support.presence import fresh, lapse
from tests.unit.test_subagent_project_commands_security import (
    SUB,
    _flow,
    _policy,
    _run,
    _sub,
    stream,  # noqa: F401 — fixture
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    yield from clean_approval_state(monkeypatch)


def test_a_turn_that_already_lapsed_does_not_open_the_narrow_switch():
    parent = {"resumable_stream": True, "session_id": "s-p", "auth_level": "Auto"}
    lapsed, current = fresh(idle=3600), fresh()
    args = {"dedicated": True, "read_only": False, "stream_id": "st", "now": get_current_epoch()}
    assert subagent_project_commands({**parent, TURN_PRESENCE: current}, **args)
    assert not subagent_project_commands({**parent, TURN_PRESENCE: lapsed}, **args)


async def test_a_running_subagent_stops_getting_new_commands_and_comes_back(
    monkeypatch,
    stream,  # noqa: F811 — fixture
):
    executor, recorder, _completer = _flow(monkeypatch)
    stream_id = await stream("s-parent")
    clock = fresh()
    ctx = _sub(stream_id, **{PARENT_PRESENCE: clock, TURN_PRESENCE: fresh()})
    await _run(executor, ctx)
    assert len(recorder.calls) == 1
    lapse(clock)  # 從父 ctx 複製來的 TURN_PRESENCE 是新鮮的，子代理不看它
    result = await _run(executor, ctx)
    assert PARENT_PRESENCE_LAPSED in result
    assert len(recorder.calls) == 1
    clock.last_action_at = float(get_current_epoch())  # 你在派它的那段對話操作了一次
    await _run(executor, ctx)
    assert len(recorder.calls) == 2


@pytest.mark.parametrize("tool", ["get_command_result", "stop_command"])
def test_reading_and_stopping_a_running_command_still_work(tool):
    decision = _policy().evaluate(
        PolicyContext(
            actor=SUB,
            resource=tool,
            action="tool_call",
            environment={
                "auth_level": "Auto",
                "subagent_run": True,
                "isolation": "executor",
                "subagent_project_commands": True,
                "parent_turn_active": True,
                "parent_present": False,
            },
        )
    )
    assert PARENT_PRESENCE_LAPSED not in (decision.reason or "")


def _subagent(mode: str, parent: Any) -> dict[str, Any]:
    return {
        "identity": SUB,
        "auth_level": mode,
        "subagent_run": True,
        "dispatch_run": True,
        SUBAGENT_PROJECT_COMMANDS: False,
        PARENT_PRESENCE: parent,
        "session_id": None,
    }


async def _delete(executor, ctx) -> str:
    queue: asyncio.Queue = asyncio.Queue()
    async with asyncio.timeout(WAIT_S):
        return await executor.execute_to_queue(
            "delete", {"path": "a.md", "scope": "personal"}, "req-sub", ctx, queue
        )


async def test_a_yolo_subagent_of_a_lapsed_turn_is_capped_to_auto(monkeypatch):
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"delete": recorder})
    modes: list[str] = []
    evaluate = permission_service.evaluate_policy

    def _seen(context):
        modes.append(context.environment["auth_level"])
        return evaluate(context)

    monkeypatch.setattr(permission_service, "evaluate_policy", _seen)
    completer = use_reviewer(monkeypatch)
    clock = fresh()
    await _delete(executor, _subagent("YOLO", clock))
    assert len(recorder.calls) == 1
    lapse(clock)
    result = await _delete(executor, _subagent("YOLO", clock))
    assert modes == ["YOLO", "Auto"]
    assert len(recorder.calls) == 1
    assert json.loads(result)["error_class"] == "permission_denied"
    assert completer.calls == 0  # 沒人在場的審查不問模型


async def test_a_yolo_subagent_from_a_heartbeat_is_not_capped(monkeypatch):
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"delete": recorder})
    await _delete(executor, _subagent("YOLO", None))
    assert len(recorder.calls) == 1
