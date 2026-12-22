"""長回合：沒有 1 小時牆，和「在場」降級合在一起（ADR-NNNN、ADR-0366）.

走真的 dispatcher、真的 ReAct 迴圈與執行器，只有上游與工具是假的。時間不 patch，把這一輪的開始時間與
最後一次操作一起往回撥：滿 1 小時沒操作只換規則、這一輪還在；按「我還在」就恢復；滿 12 小時才結束，
做過的事存得下來，前景指令一起收掉。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from src.core.exceptions import ToukaException
from src.handlers import react_core
from src.handlers.adapters import stream_timeout
from src.handlers.adapters.openai_adapter import OpenAIAdapter
from src.models.advertised_tools import AdvertisedTools
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.services import dispatcher as dispatcher_mod
from src.services import stream_buffer_service as buffer_mod
from src.services import turn_checkpoints
from src.services.approval_service import approval_service
from src.services.auth_service import AuthService
from src.services.parent_turn import own_turn_over
from src.services.running_commands import TURN_MARK_KEY, running_commands
from src.services.user_service import UserService
from src.utils.interrupted_turn import (
    CONTINUE_ORIGIN,
    CONTINUE_PROMPT,
    continuable,
    interrupted_node_fields,
    is_continue_prompt,
)
from src.utils.presence import TURN_PRESENCE, TURN_STREAM_ID, TurnPresence
from src.utils.progress_events import SYSTEM_ENDS, TURN_LIMIT_ENDS
from src.utils.time_utils import get_current_epoch
from src.utils.user_intent import SYSTEM_SPEAKER

from tests.support.hook_wiring import SOUL, Recorder, clean_approval_state, executor_with, until
from tests.support.session_db import empty_session_db as empty_session_db
from tests.unit.test_turn_checkpoints import (
    OWNER,
    SID,
    Held,
    dispatch,
    kinds_of,
    request,
    rows,
    settled,
    start,
    terminal_of,
    text,
    tool_start,
    tree,
    use,
)
from tests.unit.test_turn_checkpoints import chat as chat

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

HOUR = 3600
_CHAT = Path(__file__).resolve().parents[2] / "ToukaChat" / "src" / "lib" / "chat"


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    yield from clean_approval_state(monkeypatch)


@pytest.fixture
async def live(chat: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """真的那一份串流緩衝：迴圈、執行器、停止判斷和 dispatcher 看同一份."""
    del chat
    buffer = buffer_mod.stream_buffer_service
    monkeypatch.setattr(dispatcher_mod, "stream_buffer_service", buffer)
    yield buffer
    buffer._streams.pop(SID, None)


class Scripted(OpenAIAdapter):
    """第 n 次送出前做一件事，再回一個工具呼叫；做完就回文字."""

    def __init__(self, before: list[Callable[[], None]], tool: str = "write") -> None:
        super().__init__()
        self.before, self.tool, self.sent = before, tool, 0
        self.seen: list[str] = []

    async def send_round(self, state: Any) -> Any:
        self.sent += 1
        self.seen = [m["content"] for m in state.payload["messages"] if m["role"] == "tool"]
        message: dict[str, Any] = {"role": "assistant", "content": "做完了"}
        if self.sent <= len(self.before):
            self.before[self.sent - 1]()
            args = json.dumps({"scope": "personal", "path": "a.md", "content": "x"})
            call = {"id": f"c{self.sent}", "type": "function",
                    "function": {"name": self.tool, "arguments": args}}
            message = {**message, "content": None, "tool_calls": [call]}
        yield {"choices": [{"message": message}],
               "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


def forward(buffer: Any, seconds: float) -> None:
    """時間往前推：這一輪的開始與最後一次操作一起往回撥."""
    entry = buffer._streams[SID]
    entry.started_at -= seconds
    entry.presence.last_action_at -= seconds


async def run(
    monkeypatch: pytest.MonkeyPatch, adapter: Scripted, registry: dict[str, Any], mode: str
) -> PipelineContext:
    executor = executor_with(monkeypatch, registry)
    ctx = PipelineContext(
        session_id=SID, identity=SOUL, request_id="long", auth_level=mode,
        tool_registry=executor.tool_registry, memory_tool_registry={},
        advertised_tools=AdvertisedTools(native=frozenset(registry)),
    )
    ctx.update({
        "resumable_stream": True, "ui_requester": OWNER, "ui_authorized": True,
        "human_principal_id": OWNER.agent_id,
        TURN_PRESENCE: TurnPresence(last_action_at=float(get_current_epoch())),
    })

    async def generator(_model: Any, req: Any, *_args: Any, **_kwargs: Any) -> Any:
        return react_core.run_react_loop(adapter, req, ctx)

    monkeypatch.setattr(dispatcher_mod, "get_stream_generator", generator)
    monkeypatch.setattr(react_core, "accumulate_token_usage", lambda *_a, **_k: None)
    monkeypatch.setattr(react_core, "log_usage_audit", lambda *_a, **_k: None)
    await dispatcher_mod.dispatch_request("test-model", await request(), OWNER, "long", 0.0, ctx)
    return ctx


async def test_a_long_turn_lapses_comes_back_and_ends_at_twelve_hours(
    live: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    write = Recorder()
    alive: list[bool] = []

    def after_an_hour() -> None:
        forward(live, 61 * 60)
        alive.append(live.get_state(SID)["status"] == "active")

    def still_here() -> None:
        entry = live._streams[SID]
        assert live.note_owner_action(SID, entry.stream_id, OWNER) is not None

    adapter = Scripted([after_an_hour, still_here, lambda: forward(live, 11 * HOUR)])
    await run(monkeypatch, adapter, {"write": write}, "Manual")
    await until(lambda: approval_service._pending)  # 恢復之後：照有人在場的規則跳卡
    assert alive == [True]
    assert json.loads(adapter.seen[0])["reason"] == "presence_lapsed"  # 降級時直接拒絕、沒有卡
    (exec_id,) = approval_service._pending
    await approval_service.resolve(exec_id, approved=True, resolver="tester")
    await settled(live)
    assert len(write.calls) == 1
    events = [json.loads(chunk[6:]) for chunk in live._streams[SID].chunks]
    notices = [event["kind"] for event in events if event.get("type") == "turn_notice"]
    assert "presence_lapsed" in notices and "presence_restored" in notices
    assert terminal_of(live)["persistence"]["status"] == "saved"
    stored = await tree()
    node = stored["messages"]["assistant"]
    assert node["endedBy"] == "turn_time_limit" and continuable(stored, "assistant")
    assert [step["id"] for step in node["steps"]][:2] == ["c1", "c2"]


@pytest.mark.parametrize(("tool", "taken_down"), [("bash", True), ("research", False)])
async def test_a_system_end_takes_the_foreground_command_down(
    live: Any, monkeypatch: pytest.MonkeyPatch, tool: str, taken_down: bool
) -> None:
    """按「繼續」之後模型會再跑一次：舊的那個不能還在改同一個資料夾；其他工具照舊在背景跑完."""
    running, ended = asyncio.Event(), []
    release = asyncio.Event()

    async def execute(*_args: Any, **_kwargs: Any) -> str:
        running.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            ended.append("cancelled")
            raise
        ended.append("finished")
        return "ok"

    ctx = await run(monkeypatch, Scripted([lambda: None], tool), {tool: Recorder()}, "Auto")
    monkeypatch.setattr(react_core.ToolExecutor, "execute_to_queue", AsyncMock(side_effect=execute))
    await asyncio.wait_for(running.wait(), timeout=2)
    assert not own_turn_over(ctx)
    forward(live, 12 * HOUR + 1)
    live.get_state(SID)
    # git 寫入不從中間殺：每一步之前都看這個，下一步就不開始
    assert ctx[TURN_STREAM_ID] and own_turn_over(ctx)
    await settled(live)
    release.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert ended == (["cancelled"] if taken_down else ["finished"])


async def test_a_background_command_keeps_running_after_a_system_end() -> None:
    """背景指令有自己的 task：取消那次呼叫不影響它."""
    background = asyncio.create_task(asyncio.sleep(HOUR))
    call = asyncio.create_task(asyncio.sleep(HOUR))
    entry = buffer_mod.StreamEntry("bg", "stream", 0.0, system_end={"kind": "x"})
    buffer_mod.stream_buffer_service._streams["bg"] = entry
    try:
        react_core._cancel_turn_bound_tools(
            [("c", "bash", call, False)], {"session_id": "bg", TURN_STREAM_ID: "stream"}
        )
        await asyncio.sleep(0)
        assert call.cancelled() and not background.done()
    finally:
        del buffer_mod.stream_buffer_service._streams["bg"]
        background.cancel()


# --- 停用、刪除、登出所有地方：停掉那個人正在跑的輪 ---


@pytest.fixture
def accounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[AuthService, str]:
    """兩個帳號（末位管理員不能停用）；回服務與要停的那個人的編號."""
    auth = AuthService(users_file_path=str(tmp_path / "users.json"))
    auth.create_user("boss@test.io", "Password123!", role="admin")
    auth.create_user("me@test.io", "Password123!")
    monkeypatch.setattr("src.services.user_service.avatar_service.delete_avatar", lambda _u: None)
    return auth, auth.get_user_by_email("me@test.io").id


@pytest.mark.parametrize(
    "how",
    [
        "suspend", "delete", "logout_all", "password", "demote", "soul_moved", "logout_here",
        "rename",
    ],
)
async def test_losing_access_stops_and_saves_that_persons_turn(
    live: Any, monkeypatch: pytest.MonkeyPatch, accounts: tuple[AuthService, str], how: str
) -> None:
    auth, me = accounts
    UserService(auth).admin_update_user(me, {"role": "admin", "owned_agents": ["LongSoul"]})
    tokens = auth.authenticate_user("me@test.io", "Password123!")
    held = Held([text("partial"), tool_start("c1")])
    stream_id = await start(live, monkeypatch, held)
    live._streams[SID].scopes = frozenset({f"user:{me}", "soul:longsoul"})
    someone_else = await live.create(
        "someone-else", scopes=frozenset({"user:another-person", "soul:other"})
    )
    try:
        if how == "suspend":
            UserService(auth).admin_update_user(me, {"status": "suspended"})
        elif how == "delete":
            UserService(auth).delete_user(me)
        elif how in CHANGES:
            UserService(auth).admin_update_user(me, CHANGES[how])
        else:
            auth.logout_with_refresh_token(
                tokens["refresh_token"], everywhere=how == "logout_all"
            )
        await asyncio.sleep(0.05)
        if how in ("logout_here", "rename"):  # 只登出這一處、改個人資料：照舊跑
            assert live.is_stream_active(SID, stream_id)
            held.gate.set()
            await settled(live)
            return
        await settled(live)
        assert kinds_of(live)[-2:] == ["turn_signed_out", "touka_stream_terminal"]
        assert terminal_of(live)["persistence"]["status"] == "saved"
        node = (await tree())["messages"]["assistant"]
        assert node["content"] == "partial" and node["steps"][0]["resultUnknown"] is True
        assert await rows() == []
        assert someone_else.status == "active"
    finally:
        await live.cancel("someone-else")
        live._streams.pop("someone-else", None)


CHANGES: dict[str, dict[str, Any]] = {
    "password": {"password": "Another123!"},
    "demote": {"role": "normal"},
    "soul_moved": {"owned_agents": []},
    "rename": {"display_name": "New"},
}


@pytest.mark.parametrize(
    ("scope", "legacy"),
    [
        (f"user:{OWNER.agent_id}", False), (f"user:{OWNER.agent_id}", True),
        ("user:someone-else", False), ("user:someone-else", True), ("soul:hooksoul", True),
    ],
)
async def test_a_request_that_lost_access_before_streaming_never_starts(
    chat: Any, monkeypatch: pytest.MonkeyPatch, scope: str, legacy: bool
) -> None:
    """驗過登入卡之後、開始串流之前（跑 hook、組上下文、IDE 舊路徑）失去存取：不開始，也不花錢."""
    soul = AgentIdentity.for_role("HookSoul", "Owner")
    use(monkeypatch, Held([]).gen)
    monkeypatch.setattr(dispatcher_mod, "_legacy_write_authorized", AsyncMock(return_value=True))
    ctx = PipelineContext(session_id=SID, identity=OWNER)
    ctx.update({
        "resumable_stream": True, "human_principal_id": OWNER.agent_id,
        "ui_requester": OWNER, "ui_authorized": True, TURN_MARK_KEY: running_commands.mark(),
    })
    if scope.startswith("soul:"):
        ctx.update({"identity": soul, "is_toukasoul": True})
    req = await request()
    if legacy:
        req = req.model_copy(update={"ui_persistence": None})
    running_commands.call_off({scope})

    async def go() -> Any:
        return await dispatcher_mod.dispatch_request("test-model", req, OWNER, "late", 0.0, ctx)

    if scope == "user:someone-else":
        await go()
        assert SID in chat._streams
        await chat.cancel(SID, stream_id=chat._streams[SID].stream_id)
        return
    with pytest.raises(ToukaException) as refused:
        await go()
    assert refused.value.code.name == "AUTH_PERMISSION_DENIED"
    assert SID not in chat._streams
    ctx[TURN_MARK_KEY] = running_commands.mark()  # 重新登入之後的請求照常
    await go()
    await chat.cancel(SID, stream_id=chat._streams[SID].stream_id)


async def test_the_stream_remembers_the_real_person(
    chat: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held([text("a")])
    use(monkeypatch, held.gen)
    await dispatch(await request())
    assert chat._streams[SID].scopes == {f"user:{OWNER.agent_id}"}
    held.gate.set()
    await settled(chat)
    ctx = PipelineContext(session_id=SID, identity=OWNER, human_principal_id="real-person")
    ctx.update({"resumable_stream": True, "is_toukasoul": True})
    plain = (await request()).model_copy(update={"ui_persistence": None})
    monkeypatch.setattr(dispatcher_mod, "_legacy_write_authorized", AsyncMock(return_value=True))
    chat._streams.clear()
    await dispatcher_mod.dispatch_request("test-model", plain, OWNER, "ide", 0.0, ctx)
    assert chat._streams[SID].scopes == {"user:real-person", f"soul:{OWNER.agent_id}"}
    await settled(chat)


async def test_a_soul_talking_to_a_plain_model_still_stops_with_its_owner(
    chat: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """用 X-Agent-ID 換成自己的靈魂、模型卻不是靈魂：做事的還是它，換主人時一樣停（ADR-NNNN）."""
    use(monkeypatch, Held([text("a")]).gen)
    soul = AgentIdentity.for_role("HookSoul", "Owner")
    ctx = PipelineContext(session_id=SID, identity=soul, human_principal_id=OWNER.agent_id)
    ctx.update({"resumable_stream": True, "is_toukasoul": False})
    plain = (await request()).model_copy(update={"ui_persistence": None})
    monkeypatch.setattr(dispatcher_mod, "_legacy_write_authorized", AsyncMock(return_value=True))
    await dispatcher_mod.dispatch_request("test-model", plain, soul, "ide", 0.0, ctx)
    entry = chat._streams[SID]
    assert entry.scopes == {f"user:{OWNER.agent_id}", "soul:hooksoul"}
    chat.end_turns_soon({"soul:hooksoul"})
    await asyncio.sleep(0)
    assert not chat.is_stream_active(SID, entry.stream_id)


@pytest.mark.parametrize("incognito", [True, False])
async def test_an_ide_incognito_stream_is_marked(
    chat: Any, monkeypatch: pytest.MonkeyPatch, incognito: bool
) -> None:
    """舊串流路徑的無痕也不擋心跳（ADR-NNNN）；沒有 ``ui_persistence``，只有請求本文的旗標."""
    use(monkeypatch, Held([text("a")]).gen)
    monkeypatch.setattr(dispatcher_mod, "_legacy_write_authorized", AsyncMock(return_value=True))
    ctx = PipelineContext(session_id=SID, identity=OWNER, incognito=incognito)
    ctx["resumable_stream"] = True
    plain = (await request()).model_copy(update={"ui_persistence": None})
    await dispatcher_mod.dispatch_request("test-model", plain, OWNER, "ide", 0.0, ctx)
    assert chat.is_busy(SID) and chat.is_busy(SID, incognito=False) is not incognito
    await chat.cancel(SID, stream_id=chat._streams[SID].stream_id)


# --- 「繼續」、前後端對照、常數 ---


@pytest.mark.parametrize("ended_by", [None, *sorted(SYSTEM_ENDS)])
def test_every_kind_of_ending_can_be_continued(ended_by: str | None) -> None:
    fields = interrupted_node_fields({"steps": [], **({"endedBy": ended_by} if ended_by else {})})
    stored = {
        "currentId": "a",
        "messages": {
            "u": {"id": "u", "role": "user", "parentId": None, "childrenIds": ["a"]},
            "a": {"id": "a", "role": "assistant", "parentId": "u", "childrenIds": [], **fields},
        },
    }
    assert continuable(stored, "a")
    stored["messages"]["p"] = {
        "id": "p", "role": "user", "name": SYSTEM_SPEAKER, "origin": CONTINUE_ORIGIN,
        "content": CONTINUE_PROMPT, "parentId": "a",
    }
    assert is_continue_prompt(stored, "p")


@pytest.mark.parametrize(
    "case",
    json.loads((_CHAT / "__tests__" / "turnEndedSteps.golden.json").read_text("utf-8"))["cases"],
    ids=lambda case: case["name"],
)
def test_steps_are_marked_like_the_frontend(case: dict[str, Any]) -> None:
    """開著的分頁存富版時會整份蓋掉後端存的那份：兩邊標法要一樣."""
    assert interrupted_node_fields({"steps": [case["step"]]})["steps"] == [case["expected"]]


def test_the_frontend_knows_the_same_reasons() -> None:
    source = (_CHAT / "interruptedTurn.ts").read_text("utf-8")
    limits, every = (
        next(row for row in source.splitlines() if f"{name} = [" in row)
        for name in ("TURN_LIMIT_ENDS", "SYSTEM_ENDS")
    )
    assert {part for part in limits.split("'") if part.startswith("turn_")} == TURN_LIMIT_ENDS
    assert "...TURN_LIMIT_ENDS" in every
    extra = {part for part in every.split("'") if part.startswith("turn_")}
    assert extra == SYSTEM_ENDS - TURN_LIMIT_ENDS
    assert "TURN_SPEND_KIND = 'turn_spend'" in (
        _CHAT.parents[1] / "hooks" / "useProgress.ts"
    ).read_text("utf-8")


def test_one_model_reply_may_take_thirty_minutes() -> None:
    assert stream_timeout.ROUND_TIMEOUT_S == 1800
    assert stream_timeout.FIRST_EVENT_TIMEOUT_S == 120 and stream_timeout.IDLE_TIMEOUT_S == 60


def test_a_save_that_took_too_long_keeps_the_checkpoint() -> None:
    """收尾太久被收掉：列留著，重開時照 A1 合併，內容不會不見."""
    stream = buffer_mod.StreamEntry(SID, "s", 0.0)
    checkpoint = turn_checkpoints.TurnCheckpoint(SID, "assistant", "t", stream)
    for ended, expected in ((None, "running"), ("error", "running"), ("cancelled", "stopped")):
        stream.terminated = ended
        assert checkpoint.ending() == expected
