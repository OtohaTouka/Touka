"""心跳做到一半你說了話：在下一個步驟停下，還沒開始的工具不做（ADR-0388）.

五個停下的地方各一條（送下一步前、跑工具前、忙線等待中與等完、整理摘要），和審查放行之後那一處。
釘住的還有：已經寫完的算做完；停止優先；做到的不標成停止、不碰背景指令；只有心跳寫的那一格才讓人先。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
from src.handlers import react_core
from src.services import parent_turn
from src.services import stream_buffer_service as buffer_module
from src.services import tool_executor as executor_module
from src.services.hooks import tool_hooks
from src.services.parent_turn import (
    CUT_BEFORE,
    CUT_FOR_PERSON,
    YIELDS_TO_PERSON,
    person_waiting,
    should_stop,
)
from src.services.reply_in_flight import replying
from src.services.rhythm_service import rhythm_service
from src.services.stream_buffer_service import stream_buffer_service
from src.utils.time_utils import get_current_epoch
from src.utils.user_intent import chat_intent

from tests.helpers.stream_transport import FakeUpstream, stream_reply
from tests.support.review import RecordingCompleter
from tests.support.session_db import empty_session_db as empty_session_db
from tests.unit.test_busy_wait import _busy, _ctx, _ok, _run, _tool
from tests.unit.test_busy_wait import booked as booked
from tests.unit.test_busy_wait import tools as tools
from tests.unit.test_busy_wait import waits as waits
from tests.unit.test_in_turn_compaction import FULL, _done, _notice_kinds, _reads, _reply
from tests.unit.test_stop_before_start_security import _SOUL as SOUL
from tests.unit.test_stop_before_start_security import _executor, _Recorder, _reviewer

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

pytestmark = pytest.mark.usefixtures("empty_session_db", "booked")

_SESSION = "s-steps"
_COMPACTING = "sess-compact"  # test_in_turn_compaction 用的那一段
_REAL_EXECUTE = executor_module.ToolExecutor.execute_to_queue  # ``tools`` 會把它換成假的


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    yield
    for session_id in (_SESSION, _COMPACTING):
        stream_buffer_service._streams.pop(session_id, None)
        rhythm_service.clear_session(session_id)


def heartbeat(**extra: Any) -> dict[str, Any]:
    """一個脈衝的 ctx：session id 是 ``s-steps``."""
    return _ctx("steps", heartbeat_run=True, enable_autonomy=True,
                **{YIELDS_TO_PERSON: get_current_epoch()}, **extra)  # fmt: skip


async def you_speak(session_id: str = _SESSION, *, incognito: bool = False) -> Any:
    entry = await stream_buffer_service.create(session_id)
    entry.incognito = incognito
    return entry


def speaking() -> None:
    """同步的地方用：下一次讓出時你的那一輪就開始了."""
    stream_buffer_service._streams[_SESSION] = buffer_module.StreamEntry(
        session_id=_SESSION, stream_id="yours", started_at=get_current_epoch()
    )


def kinds(turn: Any) -> list[str]:
    return [e["kind"] for e in turn.events if e.get("type") == "turn_notice"]


# ── 五個停下的地方 ────────────────────────────────────────────────────


async def test_the_next_step_is_not_sent(
    monkeypatch: pytest.MonkeyPatch, tools: list[str]
) -> None:
    """工具跑到一半你說話：那個工具做完，下一步不送；做到的不算被停止."""
    ran = react_core.ToolExecutor.execute_to_queue

    async def speak_meanwhile(*args: Any, **kwargs: Any) -> str:
        speaking()
        return await ran(*args, **kwargs)

    monkeypatch.setattr(react_core.ToolExecutor, "execute_to_queue", speak_meanwhile)
    upstream = FakeUpstream([stream_reply(_tool(), "one"), _ok()]).install(monkeypatch)
    turn = await _run(heartbeat())
    assert tools == ["read"] and len(upstream.requests) == 1
    assert kinds(turn) == ["person_first"] and turn.ctx[CUT_FOR_PERSON] is True
    # 不當成按了停止：背景指令、子代理都靠這兩個收掉
    assert rhythm_service.stop_count(_SESSION) == 0
    assert not rhythm_service.is_interrupted(_SESSION)


@pytest.mark.parametrize("wants_tools", [True, False])
async def test_a_tool_is_not_started_but_a_finished_reply_is_finished(
    monkeypatch: pytest.MonkeyPatch, tools: list[str], wants_tools: bool
) -> None:
    """模型回的時候你說話：還有工具要跑就停；已經寫完的是做完，不重跑一次."""
    real = react_core.pump_send_round

    def speak_meanwhile(*args: Any, **kwargs: Any) -> Any:
        speaking()
        return real(*args, **kwargs)

    monkeypatch.setattr(react_core, "pump_send_round", speak_meanwhile)
    reply = stream_reply(_tool(), "one") if wants_tools else _ok("寫完了")
    upstream = FakeUpstream([reply, _ok()]).install(monkeypatch)
    turn = await _run(heartbeat())
    assert tools == [] and len(upstream.requests) == 1
    assert kinds(turn) == (["person_first"] if wants_tools else [])
    assert (CUT_FOR_PERSON in turn.ctx) is wants_tools


async def test_a_last_reply_that_still_asks_for_tools_is_finished(
    monkeypatch: pytest.MonkeyPatch, tools: list[str]
) -> None:
    """輪數用完的收尾那一輪：模型還是要工具，本來就不會跑，所以算做完."""
    monkeypatch.setattr(react_core, "_round_budget", lambda *_a: ([], "rounds"))
    real = react_core.pump_send_round
    sends: list[int] = []

    def speak_in_the_last_round(*args: Any, **kwargs: Any) -> Any:
        sends.append(1)
        if len(sends) == 2:
            speaking()
        return real(*args, **kwargs)

    monkeypatch.setattr(react_core, "pump_send_round", speak_in_the_last_round)
    FakeUpstream([stream_reply(_tool(), "one"), stream_reply(_tool(), "one")]).install(monkeypatch)
    turn = await _run(heartbeat())
    assert len(sends) == 2 and tools == []
    assert "person_first" not in kinds(turn) and CUT_FOR_PERSON not in turn.ctx


@pytest.mark.parametrize("still_waiting", [True, False])
async def test_a_wait_for_a_busy_provider_ends_at_once(
    monkeypatch: pytest.MonkeyPatch, waits: Any, still_waiting: bool
) -> None:
    """廠商忙線、正在等：你一說話就不等了；剛好等完時也不再送一次."""
    waits.hang, waits.on_wait = still_waiting, speaking
    upstream = FakeUpstream([_busy(500), _ok()]).install(monkeypatch)
    turn = await _run(heartbeat())
    assert len(upstream.requests) == 1 and waits.cancelled == int(still_waiting)
    assert kinds(turn) == ["person_first"]


async def test_a_summary_being_written_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    class Slow(RecordingCompleter):
        cancelled = False

        async def reply(self, request: dict[str, Any]) -> Any:
            await you_speak(_COMPACTING)
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                Slow.cancelled = True
                raise

    monkeypatch.setattr(react_core, "_KEEPALIVE_S", 0.01)
    upstream = FakeUpstream([*_reads(100, 100, 100, 100, FULL), _done()])
    extra = {"heartbeat_run": True, YIELDS_TO_PERSON: get_current_epoch()}
    run = await _reply(monkeypatch, upstream, summarizer=Slow(), extra=extra)
    assert Slow.cancelled and len(upstream.requests) == 5
    assert [k for k in _notice_kinds(run.text) if k == "person_first"] == ["person_first"]


async def test_a_stop_wins_over_what_you_said(monkeypatch: pytest.MonkeyPatch) -> None:
    speaking()
    rhythm_service.interrupt_session(_SESSION)
    FakeUpstream([_ok()]).install(monkeypatch)
    turn = await _run(heartbeat())
    assert kinds(turn) == ["interrupted"] and CUT_FOR_PERSON not in turn.ctx


# ── 誰算說了話、誰讓人先 ────────────────────────────────────────────────


async def test_only_what_a_person_said_after_the_pulse_began_counts() -> None:
    before = await you_speak()
    ctx = {"session_id": _SESSION, YIELDS_TO_PERSON: before.started_at + 1}
    assert person_waiting(ctx)  # 開始之前就在跑的那一輪也算：它還在回
    await stream_buffer_service.finish(_SESSION)
    assert not person_waiting(ctx)
    during = await you_speak()
    ctx[YIELDS_TO_PERSON] = during.started_at
    await stream_buffer_service.finish(_SESSION)
    assert person_waiting(ctx)  # 說完、也回完了：照樣是這個脈衝開始之後的事
    during.incognito = True
    assert not person_waiting(ctx)
    await you_speak(incognito=True)
    assert not person_waiting(ctx)
    with replying(_SESSION):  # 社群的回覆
        assert person_waiting(ctx)
        ctx[CUT_BEFORE] = True  # 被切斷過、重跑的那一次：外人的不再算，網頁的人照算
        assert not person_waiting(ctx)
        await you_speak()
        assert person_waiting(ctx)


async def test_only_a_heartbeats_own_steps_give_way(tools: list[str]) -> None:
    """網頁、社群、派工沒有那一格；子代理做完手上的再交回去."""
    await you_speak()
    mark = {YIELDS_TO_PERSON: 0.0}
    assert should_stop({"session_id": _SESSION, **mark})
    assert not should_stop({"session_id": _SESSION, **mark}, more=False)
    assert not should_stop({"session_id": _SESSION})
    assert not should_stop({"session_id": _SESSION, **mark, "subagent_run": True})
    source = Path(parent_turn.__file__).parents[1]
    code = {path.name: path.read_text(encoding="utf-8") for path in source.rglob("*.py")}
    assert {name for name, text in code.items() if '"yields_to_person"' in text} == {
        "parent_turn.py"
    }
    assert {name for name, text in code.items() if "[YIELDS_TO_PERSON] = " in text} == {
        "heartbeat.py"
    }  # 請求本文帶不進來


# ── 還沒開始的工具 ────────────────────────────────────────────────────


async def _call(executor: Any, name: str, ctx: dict[str, Any]) -> tuple[str, list[Any]]:
    queue: asyncio.Queue = asyncio.Queue()
    args = {"command": "pytest -q"} if name == "execute_command" else {"action": "status"}
    async with asyncio.timeout(10):
        result = await executor.execute_to_queue(name, args, "req-first", ctx, queue)
    events = [queue.get_nowait() for _ in range(queue.qsize())]
    assert events[-1] is None
    return result, events[:-1]


def _speak_after_clearance(monkeypatch: pytest.MonkeyPatch, spoke: Callable[[], None]) -> None:
    real = executor_module.ToolExecutor._clear_for_execution

    async def cleared(self: Any, call: Any) -> Any:
        clearance = await real(self, call)
        assert clearance.blocked is None
        spoke()
        return clearance

    monkeypatch.setattr(executor_module.ToolExecutor, "_clear_for_execution", cleared)


@pytest.mark.parametrize("spoke", [True, False])
@pytest.mark.parametrize(
    ("mode", "name"),
    [("YOLO", "execute_command"), ("Auto", "execute_command"), ("Manual", "git"), ("Auto", "git")],
)
async def test_a_call_that_was_let_through_does_not_start_once_you_spoke(
    monkeypatch: pytest.MonkeyPatch, mode: str, name: str, spoke: bool
) -> None:
    """不管誰放行的（規則、審查員、YOLO、只看不改）；不是被拒，不跳攔截、不發被拒的 hook."""
    monkeypatch.setattr(executor_module.ToolExecutor, "execute_to_queue", _REAL_EXECUTE)
    _reviewer(monkeypatch, "allow")
    config = {"model": "claude-haiku-5-5", "headless_terminal": True}  # 沒人在場的終端也送審
    monkeypatch.setattr(executor_module.auto_reviewer, "_config_loader", lambda: config)
    recorder = _Recorder()
    executor = _executor(monkeypatch, recorder)
    executor.tool_registry[name] = recorder
    denied = MagicMock()
    monkeypatch.setattr(tool_hooks, "schedule_background_hook", denied)
    _speak_after_clearance(monkeypatch, speaking if spoke else lambda: None)
    ctx = {
        "identity": SOUL, "auth_level": mode, "session_id": _SESSION, "heartbeat_run": True,
        YIELDS_TO_PERSON: get_current_epoch(),
        "user_intent": chat_intent([{"role": "user", "content": "跑一下測試"}]),
    }  # fmt: skip
    result, events = await _call(executor, name, ctx)
    assert len(recorder.calls) == (0 if spoke else 1)
    if spoke:
        said = json.loads(result)
        assert said["reason"] == "person_first" and name in said["message"]
        assert [e.get("type") for e in events if e.get("type") != "review_usage"] == ["tool_result"]
        denied.assert_not_called()
