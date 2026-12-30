"""心跳做到一半也留得下來（ADR-0364 修訂）：重開、中途出例外、有人在脈衝跑的時候說了話.

走真的對話存取與心跳迴圈；模型是假的事件，SQLite 只在測試沙盒。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.souls import SoulConfig
from src.routers import heartbeat
from src.services import turn_checkpoints, turn_records
from src.services.soul_service import SoulService
from src.utils import async_db
from src.utils.async_db import session_service
from src.utils.history_manager import TreeMessageManager
from src.utils.interrupted_turn import continuable
from src.utils.sse import sse_line
from src.utils.task_utils import cancel_all_background_tasks
from src.utils.tool_events import tool_start_event

from tests.support.session_db import empty_session_db as empty_session_db

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from pathlib import Path

LATE = 0.4  # 測試裡等畫面自己存的秒數；太短時忙的電腦會搶在測試動手之前
SOUL = AgentIdentity.for_role(agent_id="PulseSoul", role="Owner")


def said(text: str) -> str:
    return sse_line({"choices": [{"delta": {"content": text}}]})


def start(call_id: str) -> str:
    return sse_line(tool_start_event(call_id=call_id, tool="exec", args={"cmd": "ls"}))


def done(call_id: str) -> str:
    return sse_line({"type": "tool_result", "id": call_id, "status": "success", "result": "ok"})


class Model:
    """假的模型：送完 ``frames`` 停住；``then`` 是放行之後要做的事."""

    def __init__(self, *frames: str, then: Callable[[], Any] = lambda: None) -> None:
        self.frames, self.then = frames, then
        self.reached, self.go = asyncio.Event(), asyncio.Event()

    async def _stream(self) -> AsyncIterator[str]:
        for frame in self.frames:
            yield frame
        self.reached.set()
        await self.go.wait()
        self.then()

    async def dispatch(self, **_kwargs: Any) -> Any:
        return SimpleNamespace(body_iterator=self._stream())


@pytest.fixture
async def channel(
    empty_session_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[str]:
    """心跳的獨立頻道，已經寫好這次的提示."""
    monkeypatch.setattr(async_db, "get_restore_pending_path", lambda: tmp_path / "restore-mark")
    monkeypatch.setattr(turn_records, "get_db_path", lambda: empty_session_db)
    monkeypatch.setattr(turn_checkpoints, "_interrupted", {})
    monkeypatch.setattr(turn_checkpoints, "LATE_SAVE_SECONDS", LATE, raising=False)
    soul = object.__new__(SoulService)
    soul.get_soul_data = lambda _identity: ("靈魂", SoulConfig().model_dump())
    monkeypatch.setattr(heartbeat, "soul_service", soul)
    monkeypatch.setattr(heartbeat, "inject_mainline", AsyncMock())
    monkeypatch.setattr(heartbeat, "inject_continuity", AsyncMock())
    monkeypatch.setattr(heartbeat.model_manager, "check_models_health", AsyncMock())
    monkeypatch.setattr(heartbeat.sliding_window_service, "check_and_trim", AsyncMock())
    monkeypatch.setattr(heartbeat, "_autonomy_limit", lambda _identity: None)
    sid = await session_service.open_channel_session("heartbeat", SOUL, title="T")
    await speaks(sid, "整理今天的筆記", name="System")
    yield sid
    await cancel_all_background_tasks(timeout=2)


async def speaks(sid: str, content: str, *, name: str | None = None) -> None:
    assert await session_service.append_message_to_session(
        sid, "user", content, name=name, identity=SOUL
    )


async def beats(sid: str) -> None:
    await heartbeat._process_heartbeat_loop(
        final_session_id=sid, identity=SOUL, model_override="claude-sonnet-4-6",
        ctx=PipelineContext(), pulse_count=1, pulse_slots=1, t0=0.0, init_prompt="",
    )  # fmt: skip


@contextlib.asynccontextmanager
async def beating(
    sid: str, model: Model, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[asyncio.Task[None]]:
    monkeypatch.setattr(heartbeat, "dispatch_request", model.dispatch)
    task = asyncio.create_task(beats(sid))
    await asyncio.wait_for(model.reached.wait(), timeout=5)
    yield task
    model.go.set()
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=5)


async def tree(sid: str) -> dict[str, Any]:
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT messages FROM user_sessions WHERE id = ?", (sid,))
        return json.loads((await cursor.fetchone())["messages"])


async def line(sid: str) -> list[dict[str, Any]]:
    return TreeMessageManager.get_linear_path(await tree(sid))


async def eventually(sid: str, count: int) -> list[dict[str, Any]]:
    for _ in range(200):
        if len(found := await line(sid)) >= count:
            return found
        await asyncio.sleep(0.01)
    return await line(sid)


async def count(table: str) -> int:
    async with async_db.get_async_db() as db:
        cursor = await db.execute(f"SELECT COUNT(*) FROM {table}")  # noqa: S608
        return (await cursor.fetchone())[0]


@pytest.mark.parametrize("killed", [False, True])
async def test_a_pulse_cut_by_a_restart_comes_back_as_interrupted(
    channel: str, monkeypatch: pytest.MonkeyPatch, killed: bool
) -> None:
    if killed:  # 直接砍掉：來不及寫最後一次，只有上一個工具邊界寫的
        monkeypatch.setattr(turn_checkpoints.TurnCheckpoint, "end_abruptly", AsyncMock())
    model = Model(said("先看筆記"), start("c1"), done("c1"), start("c2"), said("，接著"))
    async with beating(channel, model, monkeypatch) as task:
        task.cancel()  # 關機
    assert [node["role"] for node in await line(channel)] == ["user"]
    (turn,) = await turn_checkpoints.merge_interrupted_turns()
    asked, reply = await line(channel)
    assert reply["content"] == "先看筆記" + ("" if killed else "，接著")
    assert reply["name"] == SOUL.agent_id
    assert reply["interrupted"] is True and reply["generationFailed"] is True
    assert [step.get("resultUnknown") for step in reply["steps"]] == [None, True]
    assert (reply["parentId"], turn.assistant_node_id) == (asked["id"], reply["id"])
    assert continuable(await tree(channel), reply["id"])
    # 完整紀錄（ADR-0382）用同一個編號：以前沒有節點可以掛
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT DISTINCT node_id FROM turn_records")
        assert [row[0] for row in await cursor.fetchall()] == [reply["id"]]
    # 不是人送的那一輪：不列在任何人的「上次未完成」（心跳自己的那筆另外有）
    human = AgentIdentity.for_role(agent_id=SOUL.agent_id, role="normal", is_human=True)
    monkeypatch.setattr(turn_checkpoints, "can_access_session", lambda *_args: False)
    assert await turn_checkpoints.interrupted_turns_for(human) == []


async def test_a_pulse_cut_before_it_is_saved_keeps_all_it_wrote(
    channel: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """讀完串流、還沒存進對話時被重開：不到 30 秒、沒用工具的脈衝，寫完的字也還在."""
    closing = asyncio.Event()

    async def close(*_args: Any) -> None:
        closing.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(heartbeat, "close_records", close)
    async with beating(channel, model := Model(said("整理好了")), monkeypatch) as task:
        model.go.set()
        await asyncio.wait_for(closing.wait(), timeout=5)
        task.cancel()
    assert len(await turn_checkpoints.merge_interrupted_turns()) == 1
    _asked, reply = await line(channel)
    assert (reply["content"], reply["interrupted"]) == ("整理好了", True)


async def test_a_pulse_that_breaks_halfway_keeps_what_it_did(
    channel: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def breaks() -> None:
        raise RuntimeError

    model = Model(said("做到一半"), start("c1"), done("c1"), then=breaks)
    async with beating(channel, model, monkeypatch):
        pass
    _asked, reply = await line(channel)
    assert (reply["content"], reply["generationFailed"]) == ("做到一半", True)
    assert [step["id"] for step in reply["steps"]] == ["c1"]
    assert await count("turn_checkpoints") == 0


@pytest.mark.parametrize("finishes", [True, False])
async def test_someone_speaking_during_a_pulse_does_not_lose_it(
    channel: str, monkeypatch: pytest.MonkeyPatch, finishes: bool
) -> None:
    def breaks() -> None:
        if not finishes:
            raise RuntimeError

    model = Model(said("整理好了"), start("c1"), done("c1"), then=breaks)
    async with beating(channel, model, monkeypatch):
        await speaks(channel, "在嗎")
    asked, reply, later = await eventually(channel, 3)
    assert (asked["content"], reply["content"], later["content"]) == (
        "整理今天的筆記", "整理好了", "在嗎",
    )  # fmt: skip
    assert ("generationFailed" in reply) is not finishes and "interrupted" not in reply
    assert "settled" not in reply and [step["id"] for step in reply["steps"]] == ["c1"]
    assert (await tree(channel))["currentId"] == later["id"]
    assert await count("turn_checkpoints") == 0


async def test_a_pulse_finished_while_the_database_is_busy_comes_back_later(
    channel: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, busy = async_db.get_async_db, asyncio.Event()

    def connect() -> Any:
        if busy.is_set():
            raise OSError
        return real()

    monkeypatch.setattr(async_db, "get_async_db", connect)
    async with beating(channel, Model(said("整理好了"), then=busy.set), monkeypatch):
        pass
    busy.clear()
    _asked, reply = await eventually(channel, 2)
    assert reply["content"] == "整理好了" and "interrupted" not in reply
    assert await count("turn_checkpoints") == 0


@pytest.mark.parametrize("frames", [(said("好了"),), ()])
async def test_a_finished_pulse_leaves_no_checkpoint(
    channel: str, monkeypatch: pytest.MonkeyPatch, frames: tuple[str, ...]
) -> None:
    async with beating(channel, Model(*frames), monkeypatch):
        assert await count("turn_checkpoints") == 1
    assert len(await line(channel)) == 1 + len(frames)
    assert await count("turn_checkpoints") == 0


async def test_a_pulse_runs_even_if_its_checkpoint_cannot_be_opened(
    channel: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(async_db, "_open_turn_checkpoint", AsyncMock(side_effect=OSError))
    async with beating(channel, Model(said("好了")), monkeypatch):
        assert await count("turn_checkpoints") == 0
    assert [node["content"] for node in await line(channel)][1:] == ["好了"]


async def test_the_late_save_waits_for_the_heartbeat_to_end(
    channel: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """排不進「一空下來就接」時（在等的太多）由補存接手：還有心跳在跑就再等."""
    monkeypatch.setattr(turn_checkpoints.after_turn, "defer", MagicMock(return_value=False))
    busy = MagicMock(snapshot=MagicMock(return_value={channel: {}}))
    monkeypatch.setattr(turn_checkpoints, "activity_registry", busy)
    async with beating(channel, Model(said("好了")), monkeypatch):
        await speaks(channel, "在嗎")
    await asyncio.sleep(2 * LATE)
    assert [node["content"] for node in await line(channel)] == ["整理今天的筆記", "在嗎"]
    busy.snapshot.return_value = {}
    assert len(await eventually(channel, 3)) == 3
