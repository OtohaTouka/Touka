"""「我先離開」（C4，ADR-0370）：這一輪立刻改用沒人在場的規則，等著的卡收回.

只有這一輪的請求者本人能按；不重新計時、不送給模型、不寫資料庫、不算插話或人又說了話。之後按
「我還在」就恢復。測試經 HTTP 層、身分以 dependency override 注入；串流緩衝換新的一份，全部沙盒。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from src.models.identity import AgentIdentity
from src.models.safety import SUBAGENT_DENY_PREFIX
from src.routers import ui_interjections as interjection_mod
from src.services import approval_flow
from src.services.approval_service import approval_service
from src.services.identity_router import get_verified_identity
from src.services.interjection_queue import InMemoryInterjectionQueue
from src.services.isolation.policy import denial_text
from src.services.local_execution import PRESENCE_LAPSED_RUN
from src.services.stream_buffer_service import PRESENCE_TOUCHED_EVENT
from src.tools import terminal
from src.utils.presence import (
    PARENT_PRESENCE_LAPSED,
    PRESENCE_LAPSE_SECONDS,
    PRESENCE_LAPSED,
    commands_lapsed,
    effective_auth_level,
    turn_lapsed,
)
from src.utils.time_utils import get_current_epoch

from tests.support.hook_wiring import (
    WAIT_S,
    Recorder,
    clean_approval_state,
    executor_with,
    run_tool,
)
from tests.support.presence import fresh
from tests.support.web_turn import OWNER, install_buffer, web_turn

_STRANGER = AgentIdentity.for_role(agent_id="stranger", role="normal", is_human=True)
_ADMIN = AgentIdentity.for_role(agent_id="admin-user", role="admin", is_human=True)
# 不是人類的身分：靈魂 token、和請求者同編號的靈魂、管理員用 X-Agent-ID 代打
_SOUL = AgentIdentity.for_role(agent_id="Alice", role="Owner", is_human=False)
_SOUL_AS_OWNER = AgentIdentity.for_role(agent_id=OWNER.agent_id, role="Owner", is_human=False)
_ADMIN_AS_SOUL = AgentIdentity(agent_id=OWNER.agent_id, human_role="admin", is_human=False)
_SESSION = "sess-1"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    yield from clean_approval_state(monkeypatch)


@pytest.fixture
def queue(monkeypatch) -> InMemoryInterjectionQueue:
    svc = InMemoryInterjectionQueue()
    monkeypatch.setattr(interjection_mod, "interjection_queue", svc)
    return svc


@pytest.fixture
def buffer(monkeypatch, queue):
    return install_buffer(monkeypatch, queue)


@pytest.fixture
def spoke(monkeypatch) -> AsyncMock:
    mock = AsyncMock()
    monkeypatch.setattr(interjection_mod, "human_spoke", mock)
    return mock


def _client(identity: AgentIdentity) -> AsyncClient:
    app = FastAPI()
    app.include_router(interjection_mod.router, prefix="/v1")
    app.dependency_overrides[get_verified_identity] = lambda: identity
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _press(identity, stream_id, *, path: str = "presence/leave", origin: str | None = None):
    headers = {"Origin": origin} if origin else {}
    async with _client(identity) as client:
        return await client.post(
            f"/v1/ui/sessions/{_SESSION}/{path}", params={"stream_id": stream_id}, headers=headers
        )


def _touches(entry) -> list[dict[str, Any]]:
    out = []
    for chunk in entry.chunks:
        if chunk.startswith("data: "):
            body = json.loads(chunk[len("data: ") :])
            if body.get("type") == PRESENCE_TOUCHED_EVENT:
                out.append(body)
    return out


async def test_leave_lapses_now_without_resetting_the_clock(buffer, queue, spoke):
    entry, clock, turn = await web_turn(buffer, session_id=_SESSION)
    before = clock.last_action_at
    response = await _press(OWNER, entry.stream_id)
    assert response.status_code == 200, response.text
    assert response.json() == {"lapse_in_seconds": 0.0, "touch": 1}
    assert clock.left is True and clock.last_action_at == before and clock.touches == 1
    assert turn_lapsed(turn, get_current_epoch())
    assert [(e["touch"], e["lapse_in_seconds"]) for e in _touches(entry)][-1] == (1, 0.0)
    spoke.assert_not_called()
    assert entry.human_inputs == 0
    assert queue.list_items(_SESSION, entry.stream_id) == []
    # 再按一次：不重新計時、不再推事件（連按塞不滿緩衝）
    chunks = len(entry.chunks)
    again = await _press(OWNER, entry.stream_id)
    assert again.status_code == 200 and again.json()["touch"] == 1
    assert len(entry.chunks) == chunks and clock.touches == 1


async def test_leave_is_only_for_the_requester_of_this_turn(buffer):
    entry, clock, _turn = await web_turn(buffer, session_id=_SESSION)
    assert (await _press(_STRANGER, entry.stream_id)).status_code == 403
    assert (await _press(_ADMIN, entry.stream_id)).status_code == 403
    for not_human in (_SOUL, _SOUL_AS_OWNER, _ADMIN_AS_SOUL):
        assert (await _press(not_human, entry.stream_id)).status_code == 403
    assert (await _press(OWNER, "not-this-turn")).status_code == 404
    cross_site = await _press(OWNER, entry.stream_id, origin="https://evil.example")
    assert cross_site.status_code == 403
    assert clock.left is False and clock.touches == 0
    await buffer.finish(_SESSION, stream_id=entry.stream_id)
    assert (await _press(OWNER, entry.stream_id)).status_code == 404
    assert clock.left is False


async def test_a_soul_cannot_leave_even_its_own_stream(buffer):
    """請求者比對擋不到「自己的串流」：這裡只靠端點的人類閘。"""
    entry, clock, _turn = await web_turn(buffer, session_id=_SESSION, owner=_SOUL)
    assert (await _press(_SOUL, entry.stream_id)).status_code == 403
    assert clock.left is False


async def test_leave_on_a_stream_without_a_clock_is_not_found(buffer):
    entry, _clock, _turn = await web_turn(buffer, session_id=_SESSION)
    entry.presence = None
    assert (await _press(OWNER, entry.stream_id)).status_code == 404


async def test_leave_in_an_incognito_turn_works(buffer):
    """網頁串流用的是無痕入場；ctx 標了無痕也一樣能按（不碰資料庫）。"""
    entry, clock, _turn = await web_turn(buffer, session_id=_SESSION)
    assert buffer.persistence_mode(_SESSION, entry.stream_id) == "incognito"
    assert (await _press(OWNER, entry.stream_id)).status_code == 200
    assert clock.left is True


async def test_leave_collects_the_waiting_card(monkeypatch, buffer):
    monkeypatch.setattr(approval_flow, "APPROVAL_STOP_CHECK_SECONDS", 0.01)
    refusals = {"human_refused": AsyncMock(), "remember_spoken": AsyncMock()}
    for name, mock in refusals.items():
        monkeypatch.setattr(approval_flow, name, mock)
    resolvers: list[Any] = []
    real = approval_flow.note_human_rejection

    async def _seen(ctx, session_id, resolution):
        resolvers.append(resolution.resolver_id)
        await real(ctx, session_id, resolution)

    monkeypatch.setattr(approval_flow, "note_human_rejection", _seen)
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"write": recorder})
    entry, _clock, turn = await web_turn(buffer, session_id=_SESSION)
    task = asyncio.create_task(
        run_tool(
            executor,
            "write",
            {"scope": "personal", "path": "a.md", "content": "x"},
            mode="Manual",
            extra=turn,
        )
    )
    async with asyncio.timeout(WAIT_S):
        while not approval_service._pending:
            await asyncio.sleep(0.005)
    assert (await _press(OWNER, entry.stream_id)).status_code == 200
    result, events = await asyncio.wait_for(task, WAIT_S)
    assert json.loads(result)["reason"] == PRESENCE_LAPSED
    assert [e["decision"] for e in events if e.get("type") == "tool_approval_resolved"] == [
        "lapsed"
    ]
    assert resolvers == [approval_flow.LAPSED_RESOLVER] and recorder.calls == []
    refusals["human_refused"].assert_not_called()
    refusals["remember_spoken"].assert_not_called()


async def test_still_here_after_leaving_restores(buffer):
    entry, clock, turn = await web_turn(buffer, session_id=_SESSION)
    assert (await _press(OWNER, entry.stream_id)).status_code == 200
    assert turn_lapsed(turn, get_current_epoch())
    back = await _press(OWNER, entry.stream_id, path="presence")
    assert back.status_code == 200
    assert back.json()["lapse_in_seconds"] == pytest.approx(PRESENCE_LAPSE_SECONDS, abs=5)
    assert clock.left is False and not turn_lapsed(turn, get_current_epoch())


async def test_leaving_caps_yolo_and_stops_commands(buffer):
    entry, _clock, turn = await web_turn(buffer, session_id=_SESSION, clock=fresh())
    ctx = {**turn, "auth_level": "YOLO"}
    now = get_current_epoch()
    assert effective_auth_level(ctx, now) == "YOLO" and not commands_lapsed(ctx, now)
    assert (await _press(OWNER, entry.stream_id)).status_code == 200
    now = get_current_epoch()
    assert effective_auth_level(ctx, now) == "Auto"
    assert commands_lapsed(ctx, now)


@pytest.mark.parametrize(
    "text",
    [
        approval_flow.presence_lapsed_error("write", {}),
        PRESENCE_LAPSED_RUN,
        terminal._lapsed("pytest -q", {"subagent_run": True}),
        denial_text("bash", "Subagent", f"{SUBAGENT_DENY_PREFIX}{PARENT_PRESENCE_LAPSED}")[0],
    ],
    ids=["tool", "local", "subagent-command", "subagent"],
)
def test_the_model_hears_both_reasons(text):
    """按了「我先離開」也是這幾句：不能只說「超過 1 小時沒有操作」。"""
    assert "stepped away" in text and "over an hour" in text
