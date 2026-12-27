"""「在場」時鐘的建立與更新（ADR-0366）：誰的哪些操作算數、推給畫面的事件、「我還在」端點。

只有這一輪的請求者本人、在這段對話裡的操作算；管理員代打、別段對話、舊路徑（沒有擁有者）不算。
測試全在沙盒：串流緩衝用新的 ``StreamBufferService``，端點經 HTTP 層、
身分以 dependency override 注入。
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from src.models.identity import AgentIdentity
from src.models.session_persistence import BufferedStreamState, IncognitoStreamAdmission
from src.routers import ask_user as ask_user_mod
from src.routers import terminal as terminal_router
from src.routers import tools_approval as approval_mod
from src.routers import ui_interjections as interjection_mod
from src.routers import ui_sessions as ui_mod
from src.services import stream_buffer_service as buffer_mod
from src.services.approval_service import approval_service
from src.services.ask_user_store import AskUserStore
from src.services.identity_router import get_verified_identity
from src.services.interjection_queue import InMemoryInterjectionQueue
from src.services.stream_buffer_service import (
    PRESENCE_TOUCHED_EVENT,
    STREAM_BUFFER_MAX_CHUNKS,
    StreamBufferService,
)
from src.utils.async_db import session_service
from src.utils.presence import PRESENCE_LAPSE_SECONDS, TURN_PRESENCE, TurnPresence

from tests.support.presence import fresh

if TYPE_CHECKING:
    from collections.abc import Iterable

_OWNER = AgentIdentity.for_role(agent_id="human-owner", role="normal", is_human=True)
_STRANGER = AgentIdentity.for_role(agent_id="stranger", role="normal", is_human=True)
_ADMIN = AgentIdentity.for_role(agent_id="admin-user", role="admin", is_human=True)
_SRC = Path(__file__).resolve().parents[2] / "ToukaProxy" / "src"
_STALE = 1_000.0  # 很久以前：記過一次就會變成現在


@pytest.fixture
def queue(monkeypatch) -> InMemoryInterjectionQueue:
    svc = InMemoryInterjectionQueue()
    monkeypatch.setattr(interjection_mod, "interjection_queue", svc)
    return svc


@pytest.fixture
def buffer(monkeypatch, queue) -> StreamBufferService:
    svc = StreamBufferService(interjections=queue)
    for module in (ui_mod, interjection_mod, ask_user_mod, approval_mod, terminal_router):
        monkeypatch.setattr(module, "stream_buffer_service", svc)
    return svc


@pytest.fixture(autouse=True)
def _not_an_old_home(monkeypatch):
    monkeypatch.setattr(session_service, "is_old_home", AsyncMock(return_value=False))


async def _stream(buffer: StreamBufferService, owner: AgentIdentity, session_id: str = "sess-1"):
    clock = TurnPresence(last_action_at=_STALE)
    admission = IncognitoStreamAdmission(
        mode="incognito", user_parent_id="u", assistant_node_id="a"
    )
    entry = await buffer.create(session_id, identity=owner, admission=admission, presence=clock)
    return entry, clock


def _events(entry) -> list[dict[str, Any]]:
    out = []
    for chunk in entry.chunks:
        if chunk.startswith("data: "):
            body = json.loads(chunk[len("data: ") :])
            if body.get("type") == PRESENCE_TOUCHED_EVENT:
                out.append(body)
    return out


def _client(router, identity: AgentIdentity) -> AsyncClient:
    app = FastAPI()
    app.include_router(router, prefix="/v1")
    app.dependency_overrides[get_verified_identity] = lambda: identity
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# --- 時鐘掛在哪 ---------------------------------------------------------------------------


def _key_name(key: ast.expr | None) -> str | None:
    """欄位名稱：字串照寫的字，常數（``TURN_PRESENCE``）用它的名字。"""
    if isinstance(key, ast.Constant) and isinstance(key.value, str):
        return key.value
    return key.id if isinstance(key, ast.Name) else None


def _target_name(target: ast.expr) -> str | None:
    if isinstance(target, ast.Subscript):
        return _key_name(target.slice)
    return target.attr if isinstance(target, ast.Attribute) else None


def _writes_of(node: ast.AST) -> list[tuple[str | None, ast.expr | None]]:
    """這一個節點寫了哪些欄位：``c["x"] =``、``c.x =``、``f(x=…)``、``{"x": …}``、

    ``c.setdefault("x", …)``、``setattr(c, "x", …)``。
    """
    if isinstance(node, ast.Assign):
        return [(_target_name(target), node.value) for target in node.targets]
    if isinstance(node, ast.AnnAssign):
        return [(_target_name(node.target), node.value)]
    if isinstance(node, ast.Dict):
        return [(_key_name(key), value) for key, value in zip(node.keys, node.values, strict=True)]
    if not isinstance(node, ast.Call):
        return []
    given: list[tuple[str | None, ast.expr | None]] = [(kw.arg, kw.value) for kw in node.keywords]
    called = getattr(node.func, "attr", getattr(node.func, "id", None))
    if called in ("setdefault", "setattr") and len(node.args) >= 2:
        given.append((_key_name(node.args[-2]), node.args[-1]))
    return given


def _written_keys(nodes: Iterable[ast.AST]) -> set[str]:
    """寫進去的欄位；寫 ``False``／``None`` 是關掉，不算。"""
    return {
        name
        for node in nodes
        for name, value in _writes_of(node)
        if name and not (isinstance(value, ast.Constant) and not value.value)
    }


def _attended_turns_opened(tree: ast.AST) -> list[tuple[str, bool]]:
    """設 ``resumable_stream`` 的函式（和函式外面的），以及它有沒有一起放時鐘。"""
    functions = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
    scopes = [(function.name, list(ast.walk(function))) for function in functions]
    inside = {id(node) for _name, nodes in scopes for node in nodes}
    scopes.append(("<module>", [node for node in ast.walk(tree) if id(node) not in inside]))
    written = [(name, _written_keys(nodes)) for name, nodes in scopes]
    clocks = {"TURN_PRESENCE", TURN_PRESENCE}
    return [(name, bool(keys & clocks)) for name, keys in written if "resumable_stream" in keys]


def test_every_function_that_opens_an_attended_turn_also_puts_the_clock():
    """設 ``resumable_stream`` 的地方都要放時鐘.

    沒有時鐘的一輪會被當成已降級；之後新增的入口也一樣。
    """
    found = []
    for path in _SRC.rglob("*.py"):
        for name, clock in _attended_turns_opened(ast.parse(path.read_text(encoding="utf-8"))):
            found.append(path.name)
            assert clock, f"{path.name}:{name} sets no presence clock"
    assert found == ["proxy.py"]


@pytest.mark.parametrize(
    "opens",
    [
        'ctx["resumable_stream"] = True',
        "ctx.resumable_stream = True",
        "ctx: Any = PipelineContext(resumable_stream=True)",
        'ctx = PipelineContext(**{"resumable_stream": True})',
        "ctx.update(resumable_stream=True)",
        'ctx.setdefault("resumable_stream", True)',
        'setattr(ctx, "resumable_stream", True)',
        'ctx["resumable_stream"] = opened',
    ],
)
def test_the_guard_sees_every_way_to_open_an_attended_turn(opens):
    """守衛自己的測試：每種寫法都認得；有放時鐘才算數，放 None 不算。"""

    def opened(*lines: str) -> list[tuple[str, bool]]:
        return _attended_turns_opened(ast.parse("\n    ".join(("def enter(ctx):", *lines))))

    assert opened(opens) == [("enter", False)]
    assert opened(opens, "ctx[TURN_PRESENCE] = None") == [("enter", False)]
    assert opened(opens, "ctx[TURN_PRESENCE] = TurnPresence(0.0)") == [("enter", True)]
    assert opened(opens, "ctx.update(turn_presence=clock)") == [("enter", True)]
    assert _attended_turns_opened(ast.parse(opens)) == [("<module>", False)]


def test_the_guard_ignores_reading_or_turning_it_off():
    for code in ('ctx["resumable_stream"] = False', 'on = ctx.get("resumable_stream")'):
        assert _attended_turns_opened(ast.parse(code)) == []


async def test_the_web_stream_gets_the_same_clock_and_a_first_event(buffer):
    entry, clock = await _stream(buffer, _OWNER)
    assert entry.presence is clock
    assert [e["touch"] for e in _events(entry)] == [0]
    assert entry.chunks[0].startswith("data: ") and "touka_stream_started" in entry.chunks[0]
    assert '"presence_touched"' in entry.chunks[1]


async def test_the_legacy_stream_keeps_the_clock_but_sends_nothing(buffer):
    legacy_clock = fresh()
    entry = await buffer.create("ide-1", presence=legacy_clock)
    assert entry.presence is legacy_clock
    assert entry.chunks == []  # 舊路徑（IDE）不會收到新的事件種類
    assert buffer.note_owner_action("ide-1", entry.stream_id, _OWNER) is None  # 沒有擁有者


async def test_an_old_test_style_stream_without_a_clock_is_unchanged(buffer):
    admission = IncognitoStreamAdmission(
        mode="incognito", user_parent_id="u", assistant_node_id="a"
    )
    entry = await buffer.create("s-plain", identity=_OWNER, admission=admission)
    assert len(entry.chunks) == 1 and entry.presence is None
    assert buffer.note_owner_action("s-plain", entry.stream_id, _OWNER) is None


# --- 誰的操作算數 ---------------------------------------------------------------------------


async def test_only_the_requester_in_this_conversation_resets_the_clock(buffer):
    entry, clock = await _stream(buffer, _OWNER)
    other, other_clock = await _stream(buffer, _OWNER, "sess-2")
    assert buffer.note_owner_action("sess-1", entry.stream_id, _ADMIN) is None
    assert buffer.note_owner_action("sess-1", entry.stream_id, _STRANGER) is None
    assert buffer.note_owner_action("sess-1", "old-stream", _OWNER) is None
    assert clock.last_action_at == _STALE and clock.touches == 0
    # 同一個人只在另一段對話操作：這一輪照樣降級
    assert buffer.note_owner_action("sess-2", other.stream_id, _OWNER) is other_clock
    assert clock.last_action_at == _STALE
    clock.left = True
    assert buffer.note_owner_action("sess-1", entry.stream_id, _OWNER) is clock
    assert clock.last_action_at > _STALE and clock.touches == 1 and clock.left is False
    assert entry.human_inputs == 0  # 和「人又說了話」分開（ADR-0356）
    assert [e["touch"] for e in _events(entry)] == [0, 1]
    assert _events(entry)[-1]["lapse_in_seconds"] == pytest.approx(PRESENCE_LAPSE_SECONDS, abs=5)


async def test_a_full_buffer_keeps_the_stream_and_still_resets_the_clock(buffer):
    entry, clock = await _stream(buffer, _OWNER)
    entry.chunks.extend(["data: {}\n\n"] * (STREAM_BUFFER_MAX_CHUNKS - 1 - len(entry.chunks)))
    before = len(entry.chunks)
    assert buffer.note_owner_action("sess-1", entry.stream_id, _OWNER) is clock
    assert len(entry.chunks) == before and entry.status == "active"
    assert clock.touches == 1


async def test_a_new_message_counts_and_a_legacy_stream_does_not_crash(buffer):
    entry, clock = await _stream(buffer, _OWNER)
    with buffer.pending_request("sess-1", _OWNER):
        pass
    assert clock.touches == 1 and entry.human_inputs == 1
    with buffer.pending_request("sess-1", _STRANGER):
        pass
    assert clock.touches == 1
    legacy = await buffer.create("ide-2", presence=fresh())
    with buffer.pending_request("ide-2", _OWNER):  # 舊路徑沒有擁有者：不丟例外、不計時
        pass
    assert legacy.presence.touches == 0


async def test_the_stream_state_carries_the_countdown(buffer):
    entry, clock = await _stream(buffer, _OWNER)
    buffer.note_owner_action("sess-1", entry.stream_id, _OWNER)
    state = BufferedStreamState.model_validate(buffer.get_state("sess-1"))
    assert state.presence_touch == 1
    assert isinstance(state.lapse_in_seconds, float)
    assert state.lapse_in_seconds == pytest.approx(PRESENCE_LAPSE_SECONDS, abs=5)
    assert buffer.list_active()[0]["presence_touch"] == 1


# --- 各入口 ---------------------------------------------------------------------------------


async def test_an_interjection_by_the_requester_counts(buffer, queue):
    entry, clock = await _stream(buffer, _OWNER)
    async with _client(interjection_mod.router, _OWNER) as client:
        response = await client.post(
            "/v1/ui/sessions/sess-1/interjections",
            params={"stream_id": entry.stream_id},
            json={"text": "補充"},
        )
    assert response.status_code == 201
    assert clock.touches == 1
    async with _client(interjection_mod.router, _ADMIN) as client:
        await client.post(
            "/v1/ui/sessions/sess-1/interjections",
            params={"stream_id": entry.stream_id},
            json={"text": "代打"},
        )
    assert clock.touches == 1


async def test_answering_a_question_counts_even_blank_but_not_for_someone_else(buffer, monkeypatch):
    entry, clock = await _stream(buffer, _OWNER)
    store = AskUserStore()
    monkeypatch.setattr(ask_user_mod, "get_ask_user_store", lambda: store)
    monkeypatch.setattr(ask_user_mod, "human_spoke", AsyncMock())
    store.register("tok-1", ("sess-1", entry.stream_id))
    async with _client(ask_user_mod.router, _STRANGER) as client:
        await client.post("/v1/ask_user/answer/tok-1", json={"answers": [["x"]]})
    assert clock.touches == 0
    store.register("tok-2", ("sess-1", entry.stream_id))
    async with _client(ask_user_mod.router, _OWNER) as client:
        response = await client.post("/v1/ask_user/answer/tok-2", json={"answers": [[""]]})
    assert response.json()["status"] == "delivered"
    assert clock.touches == 1


@pytest.mark.parametrize("action", ["approve", "reject", "cancel"])
async def test_the_requester_pressing_a_card_counts(buffer, monkeypatch, action):
    entry, clock = await _stream(buffer, _OWNER)
    approval_service.reset_for_test()
    await approval_service.register(
        "appr-1", tool_name="write", agent_id="Alice", session_id="sess-1", arguments_preview={}
    )
    monkeypatch.setattr(
        approval_mod.session_service,
        "get_session_by_id",
        AsyncMock(return_value={"owner_user_id": _OWNER.agent_id}),
    )
    async with _client(approval_mod.router, _OWNER) as client:
        response = await client.post(f"/v1/tools/{action}/appr-1")
    assert response.status_code == 200
    assert clock.touches == 1
    approval_service.reset_for_test()


async def test_an_admin_pressing_someone_elses_card_does_not_count(buffer):
    entry, clock = await _stream(buffer, _OWNER)
    approval_service.reset_for_test()
    await approval_service.register(
        "appr-2", tool_name="write", agent_id="Alice", session_id="sess-1", arguments_preview={}
    )
    async with _client(approval_mod.router, _ADMIN) as client:
        response = await client.post("/v1/tools/approve/appr-2")
    assert response.status_code == 200
    assert clock.touches == 0
    approval_service.reset_for_test()


@pytest.mark.parametrize("action", ["approve", "reject"])
async def test_the_legacy_terminal_endpoints_count_and_forget_the_session(
    buffer, monkeypatch, action
):
    owner_admin = AgentIdentity.for_role(agent_id="owner-admin", role="admin", is_human=True)
    entry, clock = await _stream(buffer, owner_admin)
    monkeypatch.setattr(terminal_router, "sse_subscribers", [object()])
    monkeypatch.setattr(terminal_router, "_push_event", lambda _event: None)
    waiting = asyncio.create_task(
        terminal_router.request_approval("cmd-1", owner_admin, "ls", session_id="sess-1")
    )
    while "cmd-1" not in terminal_router.pending_approvals:
        await asyncio.sleep(0.005)
    assert terminal_router.approval_sessions == {"cmd-1": "sess-1"}
    async with _client(terminal_router.router, owner_admin) as client:
        response = await client.post(
            f"/v1/terminal/{action}/cmd-1", headers={"Origin": "http://localhost:3001"}
        )
    assert response.status_code == 200
    await waiting
    assert clock.touches == 1
    assert terminal_router.approval_sessions == {}


# --- 「我還在」 -------------------------------------------------------------------------------


async def _press(identity, stream_id, *, origin: str | None = None):
    headers = {"Origin": origin} if origin else {}
    async with _client(interjection_mod.router, identity) as client:
        return await client.post(
            "/v1/ui/sessions/sess-1/presence", params={"stream_id": stream_id}, headers=headers
        )


async def test_still_here_resets_only_the_clock(buffer, queue, monkeypatch):
    entry, clock = await _stream(buffer, _OWNER)
    spoke = AsyncMock()
    monkeypatch.setattr(interjection_mod, "human_spoke", spoke)
    first = await _press(_OWNER, entry.stream_id)
    second = await _press(_OWNER, entry.stream_id)
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["touch"] == 1 and second.json()["touch"] == 2
    assert second.json()["lapse_in_seconds"] == pytest.approx(PRESENCE_LAPSE_SECONDS, abs=5)
    assert [e["touch"] for e in _events(entry)] == [0, 1, 2]
    spoke.assert_not_called()
    assert entry.human_inputs == 0
    assert queue.list_items("sess-1", entry.stream_id) == []


async def test_still_here_is_only_for_the_requester_of_this_turn(buffer):
    entry, clock = await _stream(buffer, _OWNER)
    assert (await _press(_STRANGER, entry.stream_id)).status_code == 403
    assert (await _press(_OWNER, "not-this-turn")).status_code == 404
    assert (await _press(_OWNER, entry.stream_id, origin="https://evil.example")).status_code == 403
    assert clock.touches == 0
    await buffer.finish("sess-1", stream_id=entry.stream_id)
    assert (await _press(_OWNER, entry.stream_id)).status_code == 404


async def test_still_here_on_a_stream_without_a_clock_is_not_found(buffer):
    admission = IncognitoStreamAdmission(
        mode="incognito", user_parent_id="u", assistant_node_id="a"
    )
    entry = await buffer.create("sess-1", identity=_OWNER, admission=admission)
    assert (await _press(_OWNER, entry.stream_id)).status_code == 404


def _is_turn_presence_read(node: ast.expr) -> bool:
    """``context.get(TURN_PRESENCE)``：ctx 裡這一輪的那一個時鐘。"""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and len(node.args) == 1
        and isinstance(node.args[0], ast.Name)
        and node.args[0].id == "TURN_PRESENCE"
    )


def test_the_dispatcher_hangs_the_turn_clock_on_both_streams():
    """網頁與舊路徑兩條串流都掛 ctx 裡同一個時鐘：漏了就沒有入口更新得到它，1 小時後一定降級。"""
    tree = ast.parse((_SRC / "services" / "dispatcher.py").read_text(encoding="utf-8"))
    creates = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "create"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "stream_buffer_service"
    ]
    assert len(creates) == 2  # 網頁串流、舊路徑串流
    for call in creates:
        given = {kw.arg: kw.value for kw in call.keywords}
        assert "presence" in given, ast.unparse(call)
        assert _is_turn_presence_read(given["presence"]), ast.unparse(call)
    assert TURN_PRESENCE == "turn_presence"
    assert buffer_mod.PRESENCE_TOUCHED_EVENT == "presence_touched"
