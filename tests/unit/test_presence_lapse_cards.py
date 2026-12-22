"""降級那一刻收回等著的卡（ADR-0366）.

不算你說「不」，統計記 lapsed，模型看到「超過 1 小時沒操作」。

一開始就已降級的卡不登記、不推、不記統計。等著的提問（``ask_user``）不收回，回答就恢復。
全部沙盒：卡經真的 ``approval_service``，統計與「人說了不」換成記錄器。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from src.models.identity import AgentIdentity
from src.models.session_persistence import IncognitoStreamAdmission
from src.services import approval_flow
from src.services.approval_service import approval_service
from src.services.approval_stats import CardStatsTag
from src.services.stream_buffer_service import StreamBufferService
from src.utils.presence import PRESENCE_LAPSED, TURN_PRESENCE, turn_lapsed
from src.utils.time_utils import get_current_epoch

from tests.support.hook_wiring import (
    WAIT_S,
    Recorder,
    clean_approval_state,
    executor_with,
    run_tool,
)
from tests.support.presence import fresh, lapse


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    yield from clean_approval_state(monkeypatch)


@pytest.fixture
def outcomes(monkeypatch) -> list[str]:
    seen: list[str] = []
    monkeypatch.setattr(
        approval_flow.approval_stats, "record_card", lambda _tag, _name, ended: seen.append(ended)
    )
    monkeypatch.setattr(approval_flow, "APPROVAL_STOP_CHECK_SECONDS", 0.01)
    return seen


@pytest.fixture
def refusals(monkeypatch) -> dict[str, AsyncMock]:
    mocks = {"human_refused": AsyncMock(), "remember_spoken": AsyncMock()}
    for name, mock in mocks.items():
        monkeypatch.setattr(approval_flow, name, mock)
    return mocks


async def _until_a_card() -> None:
    async with asyncio.timeout(WAIT_S):
        while not approval_service._pending:
            await asyncio.sleep(0.005)


async def test_a_waiting_card_is_withdrawn_when_the_hour_passes(monkeypatch, outcomes, refusals):
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"write": recorder})
    clock = fresh()
    resolutions: list[Any] = []
    real = approval_flow.note_human_rejection

    async def _seen(ctx, session_id, resolution):
        resolutions.append(resolution)
        await real(ctx, session_id, resolution)

    monkeypatch.setattr(approval_flow, "note_human_rejection", _seen)
    task = asyncio.create_task(
        run_tool(
            executor,
            "write",
            {"path": "a.md", "content": "x"},
            mode="Manual",
            extra={TURN_PRESENCE: clock},
        )
    )
    await _until_a_card()
    lapse(clock)
    result, events = await asyncio.wait_for(task, WAIT_S)
    assert json.loads(result)["reason"] == PRESENCE_LAPSED
    assert recorder.calls == []
    resolved = [e for e in events if e.get("type") == "tool_approval_resolved"]
    assert [e["decision"] for e in resolved] == ["lapsed"]
    assert [r.resolver_id for r in resolutions] == [approval_flow.LAPSED_RESOLVER]
    assert outcomes == ["lapsed"]
    refusals["human_refused"].assert_not_called()  # 不算你說「不」
    refusals["remember_spoken"].assert_not_called()


async def test_stop_wins_over_the_lapse(outcomes):
    async def _emit(_event):
        return None

    verdict = await approval_flow.await_human_approval(
        stats=CardStatsTag(reason="policy", surface="tool", skip=False),
        name="write",
        args={"path": "a"},
        call_id="c1",
        agent_id="Alice",
        session_id="s1",
        risk="safe",
        emit=_emit,
        stopped=lambda: True,
        lapsed=lambda: True,
    )
    assert verdict == "cancelled"
    assert approval_service._pending == {} and outcomes == []


async def test_an_already_lapsed_turn_shows_no_card_and_counts_nothing(outcomes):
    emitted: list[dict[str, Any]] = []

    async def _emit(event):
        emitted.append(event)

    verdict = await approval_flow.await_human_approval(
        stats=CardStatsTag(reason="policy", surface="tool", skip=False),
        name="write",
        args={"path": "a"},
        call_id="c1",
        agent_id="Alice",
        session_id="s1",
        risk="safe",
        emit=_emit,
        lapsed=lambda: True,
    )
    assert verdict == approval_flow.PRESENCE_LAPSED_VERDICT
    assert emitted == [] and approval_service._pending == {} and outcomes == []


async def test_a_card_closed_by_a_person_is_still_a_no(refusals):
    ctx = {"resumable_stream": True, TURN_PRESENCE: fresh()}
    closed = type("R", (), {"decision": "cancelled", "resolver_id": "owner-1"})()
    lapsed = type(
        "R", (), {"decision": "cancelled", "resolver_id": approval_flow.LAPSED_RESOLVER}
    )()
    await approval_flow.note_human_rejection(ctx, "s1", lapsed)
    refusals["human_refused"].assert_not_called()
    await approval_flow.note_human_rejection(ctx, "s1", closed)
    refusals["human_refused"].assert_awaited_once()


async def test_a_verification_command_card_is_withdrawn_too(outcomes, refusals):
    clock = fresh()
    emitted: list[dict[str, Any]] = []

    async def _emit(event):
        emitted.append(event)

    approver = approval_flow.CommandApprover(
        emit=_emit,
        parent_call_id="rr-1",
        agent_id="Alice",
        session_id="s1",
        ctx={"resumable_stream": True, TURN_PRESENCE: clock},
    )
    task = asyncio.create_task(approver("pytest -q"))
    await _until_a_card()
    lapse(clock)
    assert await asyncio.wait_for(task, WAIT_S) == approval_flow.PRESENCE_LAPSED_VERDICT
    (result,) = [e for e in emitted if e.get("type") == "tool_result"]
    assert json.loads(result["result"])["reason"] == PRESENCE_LAPSED
    assert outcomes == ["lapsed"]


async def test_an_answer_to_a_waiting_question_brings_the_turn_back():
    """提問不收回；回答（經串流緩衝記一次操作）就恢復有人在場。"""
    owner = AgentIdentity.for_role(agent_id="owner-1", role="normal", is_human=True)
    clock = fresh(idle=3600)
    ctx = {"resumable_stream": True, TURN_PRESENCE: clock}
    assert turn_lapsed(ctx, get_current_epoch())
    buffer = StreamBufferService()
    admission = IncognitoStreamAdmission(
        mode="incognito", user_parent_id="u", assistant_node_id="a"
    )
    entry = await buffer.create("s1", identity=owner, admission=admission, presence=clock)
    buffer.note_owner_action("s1", entry.stream_id, owner)
    assert not turn_lapsed(ctx, get_current_epoch())
