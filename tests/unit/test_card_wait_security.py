"""卡片等到這一輪結束（C4，ADR-0370）.

有人在場的網頁那一輪，審批卡不再 3 分鐘自動拒絕：等到你按、按停止、這一輪結束或降級（最後一次
操作滿 1 小時，或按了「我先離開」）。模式不設限（Manual、Auto、無痕都一樣）；沒人在場、舊路徑、
沒有回覆串流、開關關掉或讀不到、同一段對話已有 8 張在長等，都照舊 180 秒。

全部沙盒：串流緩衝換新的一份，卡經真的 ``approval_service``，180 秒換成 0.05 秒，不 patch 時間。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from src.services import approval_flow, tool_errors, tool_previews
from src.services import approval_service as approval_service_mod
from src.services.approval_service import approval_service
from src.services.approval_stats import CardStatsTag
from src.services.autonomy import AutonomyConfigHealth, autonomy_service
from src.services.rhythm_service import rhythm_service
from src.services.tool_previews import ToolPreview
from src.utils.presence import PRESENCE_LAPSED, TURN_PRESENCE, TURN_STREAM_ID

from tests.support.hook_wiring import (
    WAIT_S,
    Recorder,
    cards,
    clean_approval_state,
    executor_with,
    run_tool,
    use_reviewer,
)
from tests.support.presence import fresh, lapse
from tests.support.session_db import empty_session_db as empty_session_db
from tests.support.web_turn import install_buffer, web_turn

pytestmark = pytest.mark.usefixtures("empty_session_db")

_WRITE = {"scope": "personal", "path": "notes/a.md", "content": "hello"}
_ESCALATE = '{"verdict": "escalate", "reason": "ask the user"}'
_SHORT = 0.05  # 換掉的 180 秒


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    yield from clean_approval_state(monkeypatch)


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(approval_service_mod, "DEFAULT_TIMEOUT_S", _SHORT)
    monkeypatch.setattr(approval_flow, "APPROVAL_STOP_CHECK_SECONDS", 0.01)


@pytest.fixture
def buffer(monkeypatch):
    return install_buffer(monkeypatch)


@pytest.fixture
def outcomes(monkeypatch) -> list[str]:
    seen: list[str] = []
    monkeypatch.setattr(
        approval_flow.approval_stats, "record_card", lambda _tag, _name, ended: seen.append(ended)
    )
    return seen


async def _until_cards(count: int = 1) -> list[str]:
    async with asyncio.timeout(WAIT_S):
        while len(approval_service._pending) < count:
            await asyncio.sleep(0.005)
    return list(approval_service._pending)


def _resolved(events: list[dict[str, Any]]) -> list[str]:
    return [e["decision"] for e in events if e.get("type") == "tool_approval_resolved"]


def _switches(monkeypatch, section: Any) -> None:
    monkeypatch.setattr(
        autonomy_service, "config", {**autonomy_service.config, "relaxations": section}
    )


_MODES = {
    "manual": ("Manual", "write", _WRITE, {}),
    "auto": ("Auto", "execute_command", {"command": "pytest -q"}, {}),
    "incognito": ("Manual", "write", _WRITE, {"incognito": True}),
}


@pytest.mark.parametrize("case", list(_MODES))
async def test_a_web_turn_card_outlives_the_old_timeout(monkeypatch, buffer, case):
    mode, tool, args, extra = _MODES[case]
    use_reviewer(monkeypatch, _ESCALATE)
    recorder = Recorder()
    executor = executor_with(monkeypatch, {tool: recorder})
    _entry, _clock, turn = await web_turn(buffer)
    task = asyncio.create_task(
        run_tool(executor, tool, dict(args), mode=mode, extra={**turn, **extra})
    )
    (exec_id,) = await _until_cards()
    await asyncio.sleep(0.3)  # 舊的 180 秒（換成 0.05 秒）早就過了
    assert not task.done() and exec_id in approval_service._pending
    await approval_service.resolve(exec_id, approved=True, resolver="tester")
    _result, events = await asyncio.wait_for(task, WAIT_S)
    assert _resolved(events) == ["approved"]
    assert len(recorder.calls) == 1


async def test_the_card_event_says_it_waits_for_you(monkeypatch, buffer):
    executor = executor_with(monkeypatch, {"write": Recorder()})
    _entry, _clock, turn = await web_turn(buffer)
    task = asyncio.create_task(run_tool(executor, "write", dict(_WRITE), mode="Manual", extra=turn))
    (exec_id,) = await _until_cards()
    await approval_service.resolve(exec_id, approved=True, resolver="tester")
    _result, events = await asyncio.wait_for(task, WAIT_S)
    (card,) = cards(events)
    assert card["timeout"] is None and card["waits_for_owner"] is True
    # 180 秒的卡（沒有回覆串流）：數字，沒有這個鍵
    _result, plain = await run_tool(executor, "write", dict(_WRITE), mode="Manual", approve=True)
    (old,) = cards(plain)
    assert isinstance(old["timeout"], float) and "waits_for_owner" not in old


async def test_stop_still_collects_a_long_waiting_card(monkeypatch, buffer, outcomes):
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"write": recorder})
    _entry, _clock, turn = await web_turn(buffer)
    resolvers: list[Any] = []
    real = approval_flow.note_human_rejection

    async def _seen(ctx, session_id, resolution):
        resolvers.append(resolution.resolver_id)
        await real(ctx, session_id, resolution)

    monkeypatch.setattr(approval_flow, "note_human_rejection", _seen)
    task = asyncio.create_task(run_tool(executor, "write", dict(_WRITE), mode="Manual", extra=turn))
    await _until_cards()
    try:
        rhythm_service.interrupt_session("s-hook")
        result, events = await asyncio.wait_for(task, WAIT_S)
    finally:
        rhythm_service.clear_interrupt("s-hook")
    assert _resolved(events) == ["cancelled"]
    assert resolvers == [approval_flow.STOPPED_RESOLVER]
    assert recorder.calls == [] and outcomes == ["stopped"]
    assert json.loads(result)["reason"] == "approval_cancelled"


@pytest.mark.parametrize("ending", ["finish", "replaced"])
async def test_the_turn_ending_collects_it(monkeypatch, buffer, ending):
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"write": recorder})
    entry, _clock, turn = await web_turn(buffer)
    task = asyncio.create_task(run_tool(executor, "write", dict(_WRITE), mode="Manual", extra=turn))
    await _until_cards()
    if ending == "finish":
        await buffer.finish("s-hook", stream_id=entry.stream_id)
    else:
        await web_turn(buffer)  # 同一段對話開了新的一輪
    _result, events = await asyncio.wait_for(task, WAIT_S)
    assert _resolved(events) == ["cancelled"] and recorder.calls == []


async def test_an_hour_after_the_last_action_collects_it(monkeypatch, buffer, outcomes):
    refused: list[Any] = []

    async def _refused(*args):
        refused.append(args)

    monkeypatch.setattr(approval_flow, "human_refused", _refused)
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"write": recorder})
    _entry, clock, turn = await web_turn(buffer)
    task = asyncio.create_task(run_tool(executor, "write", dict(_WRITE), mode="Manual", extra=turn))
    await _until_cards()
    await asyncio.sleep(0.1)
    lapse(clock)
    result, events = await asyncio.wait_for(task, WAIT_S)
    assert json.loads(result)["reason"] == PRESENCE_LAPSED
    assert _resolved(events) == ["lapsed"] and outcomes == ["lapsed"]
    assert recorder.calls == [] and refused == []


async def test_an_approval_by_someone_else_at_the_lapse_is_withdrawn(monkeypatch, buffer):
    """輪詢還沒看到降級之前按下的核准：核准那一刻已降級，照降級收回（fail-closed）。"""
    monkeypatch.setattr(approval_flow, "APPROVAL_STOP_CHECK_SECONDS", 30.0)
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"write": recorder})
    _entry, clock, turn = await web_turn(buffer)
    task = asyncio.create_task(run_tool(executor, "write", dict(_WRITE), mode="Manual", extra=turn))
    (exec_id,) = await _until_cards()
    lapse(clock)
    await approval_service.resolve(exec_id, approved=True, resolver="admin-user")
    result, events = await asyncio.wait_for(task, WAIT_S)
    assert json.loads(result)["reason"] == PRESENCE_LAPSED
    assert _resolved(events) == ["lapsed"] and recorder.calls == []


async def test_a_card_with_a_helper_list_keeps_the_timeout(monkeypatch, buffer):
    """小幫手的清單號碼 9 分鐘就過期：長等之後的核准不算數，所以這種卡不長等。"""

    async def _preview(*_args, **_kwargs):
        return ToolPreview(text="list", nonce="n" * 22, digest="d" * 64, approver_id="web-owner")

    monkeypatch.setattr(tool_previews, "tool_preview", _preview)
    executor = executor_with(monkeypatch, {"write": Recorder()})
    _entry, _clock, turn = await web_turn(buffer)
    assert approval_flow.card_waits_for_owner(turn) is True
    await _times_out(executor, turn)


async def _times_out(executor, extra: dict[str, Any]) -> list[dict[str, Any]]:
    result, events = await asyncio.wait_for(
        run_tool(executor, "write", dict(_WRITE), mode="Manual", extra=extra), WAIT_S
    )
    assert json.loads(result)["reason"] == "approval_timeout"
    (card,) = cards(events)
    assert isinstance(card["timeout"], float) and "waits_for_owner" not in card
    return events


async def test_the_legacy_stream_keeps_the_timeout(monkeypatch, buffer):
    executor = executor_with(monkeypatch, {"write": Recorder()})
    clock = fresh()
    entry = await buffer.create("s-hook", presence=clock)  # 舊路徑：沒有擁有者
    extra = {TURN_PRESENCE: clock, TURN_STREAM_ID: entry.stream_id, "human_principal_id": "x"}
    await _times_out(executor, extra)


async def test_without_a_turn_stream_it_keeps_the_timeout(monkeypatch, buffer):
    executor = executor_with(monkeypatch, {"write": Recorder()})
    await _times_out(executor, {"human_principal_id": "web-owner"})


async def test_a_different_clock_object_keeps_the_timeout(monkeypatch, buffer):
    executor = executor_with(monkeypatch, {"write": Recorder()})
    _entry, _clock, turn = await web_turn(buffer)
    await _times_out(executor, {**turn, TURN_PRESENCE: fresh()})


@pytest.mark.parametrize("flag", ["subagent_run", "dispatch_run", "heartbeat_run"])
async def test_unattended_runs_never_wait_long(buffer, flag):
    _entry, _clock, turn = await web_turn(buffer)
    assert approval_flow.card_waits_for_owner(turn) is True
    assert approval_flow.card_waits_for_owner({**turn, flag: True}) is False


async def test_switch_off_keeps_the_timeout(monkeypatch, buffer):
    _entry, _clock, turn = await web_turn(buffer)
    _switches(monkeypatch, {"card_waits_for_owner": False})
    assert approval_flow.card_waits_for_owner(turn) is False
    executor = executor_with(monkeypatch, {"write": Recorder()})
    await _times_out(executor, turn)


async def test_an_unreadable_config_keeps_the_timeout(monkeypatch, buffer):
    _entry, _clock, turn = await web_turn(buffer)
    _switches(monkeypatch, {"card_waits_for_owner": True})
    assert approval_flow.card_waits_for_owner(turn) is True
    monkeypatch.setattr(
        autonomy_service, "_config_health", AutonomyConfigHealth(degraded=True, reason="x")
    )
    assert approval_flow.card_waits_for_owner(turn) is False


@pytest.mark.parametrize(
    "section",
    [
        "yes",
        None,
        [],
        False,
        {"card_waits_for_owner": "yes"},
        {"card_waits_for_owner": 1},
        {"card_wait_for_owner": False},  # 打錯字：不當成沒寫
    ],
)
async def test_a_broken_switch_section_keeps_the_timeout(monkeypatch, buffer, section):
    _entry, _clock, turn = await web_turn(buffer)
    _switches(monkeypatch, section)
    assert approval_flow.card_waits_for_owner(turn) is False


def _direct(
    events: list[dict[str, Any]], *, session_id: str = "s1", call_id: str = "c1", **kwargs: Any
):
    async def _emit(event: dict[str, Any]) -> None:
        events.append(event)

    return approval_flow.await_human_approval(
        stats=CardStatsTag(reason="policy", surface="tool", skip=False),
        name="write",
        args={"path": call_id},
        call_id=call_id,
        agent_id="Alice",
        session_id=session_id,
        risk="safe",
        emit=_emit,
        **kwargs,
    )


@pytest.mark.parametrize("missing", ["stopped", "lapsed"])
async def test_a_long_wait_needs_both_exits(missing):
    events: list[dict[str, Any]] = []
    exits = {"stopped": lambda: False, "lapsed": lambda: False}
    exits.pop(missing)
    verdict = await asyncio.wait_for(_direct(events, waits_for_owner=True, **exits), WAIT_S)
    assert verdict == "timeout"
    (card,) = [e for e in events if e.get("type") == "tool_approval_request"]
    assert isinstance(card["timeout"], float) and "waits_for_owner" not in card


async def test_a_ninth_card_in_one_conversation_keeps_the_old_timeout(monkeypatch):
    monkeypatch.setattr(approval_service_mod, "DEFAULT_TIMEOUT_S", 0.3)
    events: list[dict[str, Any]] = []
    exits = {"stopped": lambda: False, "lapsed": lambda: False, "waits_for_owner": True}
    tasks = [asyncio.create_task(_direct(events, call_id=f"c{n}", **exits)) for n in range(9)]
    other = asyncio.create_task(_direct(events, session_id="s2", call_id="o1", **exits))
    await _until_cards(10)
    long_waits = [e for e in events if e.get("type") == "tool_approval_request"]
    assert sum(e["timeout"] is None for e in long_waits) == 9  # 8 張＋另一段對話的那張
    assert approval_service_mod.MAX_LONG_WAIT_CARDS_PER_SESSION == 8
    (short,) = [e for e in long_waits if e["timeout"] is not None]
    other_card = next(e for e in long_waits if e["call_id"] == "o1")
    assert other_card["timeout"] is None
    await asyncio.sleep(0.5)
    finished = [t for t in tasks if t.done()]
    assert len(finished) == 1 and finished[0].result() == "timeout"
    for exec_id in list(approval_service._pending):
        await approval_service.resolve(exec_id, approved=True, resolver="tester")
    verdicts = await asyncio.wait_for(asyncio.gather(*tasks, other), WAIT_S)
    assert sorted(verdicts) == ["approved"] * 9 + ["timeout"]
    assert short["call_id"] != "o1"


async def test_many_conversations_cannot_take_every_slot(monkeypatch):
    """全系統最多 25 張在長等：一個人開很多段對話也佔不滿全域的 50 格。"""
    monkeypatch.setattr(approval_service_mod, "DEFAULT_TIMEOUT_S", 0.3)
    events: list[dict[str, Any]] = []
    exits = {"stopped": lambda: False, "lapsed": lambda: False, "waits_for_owner": True}
    tasks = [
        asyncio.create_task(_direct(events, session_id=f"s{n // 8}", call_id=f"c{n}", **exits))
        for n in range(26)
    ]
    await _until_cards(26)
    asked = [e for e in events if e.get("type") == "tool_approval_request"]
    assert sum(e["timeout"] is None for e in asked) == 25
    assert approval_service_mod.MAX_LONG_WAIT_CARDS == 25 < approval_service_mod.MAX_PENDING
    await asyncio.sleep(0.5)
    assert sum(t.done() for t in tasks) == 1
    for exec_id in list(approval_service._pending):
        await approval_service.resolve(exec_id, approved=True, resolver="tester")
    verdicts = await asyncio.wait_for(asyncio.gather(*tasks), WAIT_S)
    assert sorted(verdicts) == ["approved"] * 25 + ["timeout"]


async def test_the_ninth_card_can_still_be_approved_in_time(monkeypatch):
    monkeypatch.setattr(approval_service_mod, "DEFAULT_TIMEOUT_S", 2.0)
    events: list[dict[str, Any]] = []
    exits = {"stopped": lambda: False, "lapsed": lambda: False, "waits_for_owner": True}
    tasks = [asyncio.create_task(_direct(events, call_id=f"c{n}", **exits)) for n in range(9)]
    await _until_cards(9)
    for exec_id in list(approval_service._pending):
        await approval_service.resolve(exec_id, approved=True, resolver="tester")
    assert await asyncio.wait_for(asyncio.gather(*tasks), WAIT_S) == ["approved"] * 9


async def test_a_verification_command_card_waits_too(buffer, outcomes):
    _entry, clock, turn = await web_turn(buffer, session_id="s1")
    emitted: list[dict[str, Any]] = []

    async def _emit(event):
        emitted.append(event)

    approver = approval_flow.CommandApprover(
        emit=_emit, parent_call_id="rr-1", agent_id="Alice", session_id="s1", ctx=turn
    )
    task = asyncio.create_task(approver("pytest -q"))
    await _until_cards()
    await asyncio.sleep(0.3)
    assert not task.done()
    (card,) = [e for e in emitted if e.get("type") == "tool_approval_request"]
    assert card["timeout"] is None and card["waits_for_owner"] is True
    lapse(clock)
    assert await asyncio.wait_for(task, WAIT_S) == approval_flow.PRESENCE_LAPSED_VERDICT
    assert outcomes == ["lapsed"]


def test_the_timeout_wording_says_nobody_answered():
    text = approval_flow.approval_denied_error("write", "timeout")
    message = tool_errors.extract_field(text, "message")
    suggestion = tool_errors.extract_field(text, "suggestion")
    assert "no human decision" in message and "nobody answered" in message
    assert "do not rephrase" in suggestion.lower()
    assert "Do not retry the same call" not in suggestion
    # 其他結局照舊用共用的建議
    rejected = tool_errors.extract_field(
        approval_flow.approval_denied_error("write", "rejected"), "suggestion"
    )
    assert "Do not retry the same call" in rejected
