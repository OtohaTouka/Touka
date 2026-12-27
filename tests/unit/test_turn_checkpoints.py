"""回合存檔點（A1）：做到一半的一輪留得下來，Touka 重開時合併成標了被打斷的失敗回覆.

- 一輪開始時（``admit_ui_stream`` 的同一個交易）建一列；工具步驟的邊界、至少每 30 秒更新。
- 那一則存進對話就刪掉，不論誰存的；關機（還在跑時被取消）留著。
- 按停止、被取代、做完或失敗但沒存成：等畫面自己存，它沒存成才由後端補存；存過的不會變成兩則。
- 重開時（新的 epoch、新的緩衝）合併：``generationFailed``＋``interrupted``，跑到一半的步驟標
  ``resultUnknown``；不寫進對話樹之前不算剪裁點，合併也不剪裁、不排交接。

全部離線：SQLite 只在測試沙盒，模型是假的產生器。
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import uuid
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, Mock

import aiosqlite
import pytest
from src.adapters.schemas import OpenAIChatRequest
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.session_persistence import (
    PersistedStreamAdmission,
    SessionChanges,
    UiGenerationStopped,
)
from src.services import dispatcher as dispatcher_mod
from src.services import interjection_queue as queue_mod
from src.services import stream_buffer_service as buffer_mod
from src.services import turn_checkpoints
from src.services.activity_registry import activity_registry
from src.services.interjection_queue import (
    interjection_delivered_event,
    interjection_queue,
    interjection_undelivered_event,
)
from src.services.sliding_window_service import sliding_window_service
from src.services.stream_buffer_service import StreamBufferService
from src.utils import async_db, task_utils, turn_checkpoints_db
from src.utils.history_manager import TreeMessageManager, count_rounds_from_linear
from src.utils.interrupted_turn import continuable, interrupted_node_fields, step_counts
from src.utils.tool_records import annotate_history

from tests.support.session_db import empty_session_db as empty_session_db

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Iterator
    from pathlib import Path

LATE = 0.4  # 測試裡等畫面自己存的秒數；太短時忙的電腦會搶在測試動手之前
OWNER = AgentIdentity.for_role(agent_id="checkpoint-owner", role="normal", is_human=True)
OTHER = AgentIdentity.for_role(agent_id="checkpoint-other", role="normal", is_human=True)
SID = "turn"
TREE = {
    "messages": {"user": {"id": "user", "role": "user", "content": "hi", "parentId": None}},
    "currentId": "user",
}


# --- 共用 ---


@pytest.fixture
async def chat(
    empty_session_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[StreamBufferService]:
    """空白資料庫、全新緩衝、沒有還原標記、剪裁與記大腦都換成假的."""
    monkeypatch.setattr(async_db, "get_restore_pending_path", lambda: tmp_path / "restore-mark")
    monkeypatch.setattr(dispatcher_mod, "record_working_brain", Mock())
    monkeypatch.setattr(dispatcher_mod, "_maybe_trim_after_chat", AsyncMock())
    monkeypatch.setattr(turn_checkpoints, "_interrupted", {})
    monkeypatch.setattr(async_db, "_session_locks", {})
    monkeypatch.setattr(turn_checkpoints, "LATE_SAVE_SECONDS", LATE)
    buffer = StreamBufferService()
    monkeypatch.setattr(dispatcher_mod, "stream_buffer_service", buffer)
    monkeypatch.setattr(turn_checkpoints, "stream_buffer_service", buffer)
    assert await async_db.session_service.upsert_session(
        SID, "Turn", copy.deepcopy(TREE), owner_user_id=OWNER.agent_id
    )
    yield buffer
    # 背景收尾（存失敗那則、刪列）拿著對話鎖時事件迴圈就結束，鎖會一直鎖著
    background = [
        task
        for task in asyncio.all_tasks()
        if task is not asyncio.current_task()
        and not task.done()
        and task.get_name().startswith(("turn-checkpoint:", "ui-stream-pump:", "late-save:"))
    ]
    if background:
        await asyncio.wait(background, timeout=2)


def sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def text(value: str) -> str:
    return sse({"choices": [{"delta": {"content": value}}]})


def tool_start(call_id: str, args: Any = None) -> str:
    return sse({"type": "tool_start", "id": call_id, "tool": "exec", "args": args or {"cmd": "ls"}})


def tool_result(call_id: str) -> str:
    return sse({"type": "tool_result", "id": call_id, "status": "success", "result": "ok"})


def tool_stream(call_id: str) -> str:
    return sse({"type": "tool_stream", "id": call_id, "chunk": "line\n"})


class Held:
    """先送出 ``frames``，再停在 ``gate`` 直到放行（放行後再送 ``after``，或丟 ``fail``）."""

    def __init__(
        self,
        frames: list[str],
        *,
        after: list[str] | None = None,
        fail: BaseException | None = None,
        between: Callable[[int], None] | None = None,
    ) -> None:
        self.frames = frames
        self.after = [text(" done")] if after is None else after
        self.fail = fail
        self.between = between
        self.reached = asyncio.Event()
        self.gate = asyncio.Event()

    async def gen(self) -> AsyncIterator[str]:
        for index, frame in enumerate(self.frames):
            if self.between is not None:
                self.between(index)
            yield frame
        self.reached.set()
        await self.gate.wait()
        for frame in self.after:
            yield frame
        if self.fail is not None:
            raise self.fail


def use(monkeypatch: pytest.MonkeyPatch, gen_factory: Callable[[], AsyncIterator[str]]) -> None:
    async def fake_generator(*_args: Any, **_kwargs: Any) -> AsyncIterator[str]:
        return gen_factory()

    monkeypatch.setattr(dispatcher_mod, "get_stream_generator", fake_generator)


async def request(
    sid: str = SID, *, incognito: bool = False, node: str = "assistant", parent: str = "user"
) -> OpenAIChatRequest:
    admission: dict[str, Any] = {
        "mode": "incognito" if incognito else "persistent",
        "user_parent_id": parent,
        "assistant_node_id": node,
    }
    if not incognito:
        snapshot = await async_db.session_service.read_persistence_snapshot(sid, OWNER)
        admission["revision"] = snapshot.revision
    return OpenAIChatRequest(
        model="test-model",
        messages=[{"role": "user", "content": "hi"}],
        stream=True,
        session_id=sid,
        incognito=incognito,
        ui_persistence=admission,
    )


async def dispatch(req: OpenAIChatRequest) -> Any:
    ctx = PipelineContext(session_id=req.session_id, identity=OWNER, incognito=req.incognito)
    ctx["resumable_stream"] = True
    ctx["ui_requester"] = OWNER
    ctx["human_principal_id"] = OWNER.agent_id
    ctx["ui_authorized"] = True
    return await dispatcher_mod.dispatch_request(
        "test-model", req, OWNER, "checkpoint-request", 0.0, ctx
    )


async def start(
    buffer: StreamBufferService, monkeypatch: pytest.MonkeyPatch, held: Held, **kwargs: Any
) -> str:
    """開始一輪並等它送完 ``frames``；回傳串流編號."""
    use(monkeypatch, held.gen)
    await dispatch(await request(**kwargs))
    await asyncio.wait_for(held.reached.wait(), timeout=2)
    return buffer.get_state(kwargs.get("sid", SID))["stream_id"]


async def settled(buffer: StreamBufferService, sid: str = SID) -> dict[str, Any]:
    for _ in range(200):
        state = buffer.get_state(sid)
        if state and state["status"] != "active" and _task_done(buffer, sid):
            return state
        await asyncio.sleep(0.01)
    pytest.fail(f"the turn never ended: {buffer.get_state(sid)}")


def _task_done(buffer: StreamBufferService, sid: str) -> bool:
    entry = buffer._streams.get(sid)
    return entry is None or entry.task is None or entry.task.done()


async def rows() -> list[dict[str, Any]]:
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT * FROM turn_checkpoints ORDER BY started_at")
        return [dict(row) for row in await cursor.fetchall()]


async def eventually_no_rows() -> None:
    for _ in range(200):
        if not await rows():
            return
        await asyncio.sleep(0.01)
    pytest.fail(f"the checkpoint stayed: {await rows()}")


async def tree(sid: str = SID) -> dict[str, Any]:
    snapshot = await async_db.session_service.read_persistence_snapshot(sid, OWNER)
    return snapshot.session["messages"]


def terminal_of(buffer: StreamBufferService, sid: str = SID) -> dict[str, Any]:
    return buffer.get_state(sid)["terminal"]


def restart(monkeypatch: pytest.MonkeyPatch) -> StreamBufferService:
    """模擬重開：新的 epoch、鎖、最近存檔、緩衝與「上次未完成」都換新的."""
    monkeypatch.setattr(async_db, "_persistence_epoch", uuid.uuid4().hex)
    monkeypatch.setattr(async_db, "_session_locks", {})
    monkeypatch.setattr(async_db, "_fresh_saves", {})
    monkeypatch.setattr(turn_checkpoints, "_interrupted", {})
    buffer = StreamBufferService()
    monkeypatch.setattr(dispatcher_mod, "stream_buffer_service", buffer)
    monkeypatch.setattr(turn_checkpoints, "stream_buffer_service", buffer)
    return buffer


async def admission(node: str = "assistant", parent: str = "user") -> PersistedStreamAdmission:
    snapshot = await async_db.session_service.read_persistence_snapshot(SID, OWNER)
    return PersistedStreamAdmission(
        mode="persistent",
        revision=snapshot.revision,
        user_parent_id=parent,
        assistant_node_id=node,
    )


async def open_row(node: str = "assistant") -> str:
    snapshot = await async_db.session_service.admit_ui_stream(
        SID, await admission(node), OWNER, None, turn_model="test-model"
    )
    assert isinstance(snapshot, async_db.SessionSnapshot) and snapshot.checkpoint
    return snapshot.checkpoint


async def shut_down() -> None:
    await task_utils.cancel_all_background_tasks(timeout=2)


# --- 一輪開始 ---


async def test_admission_opens_a_checkpoint_in_the_same_transaction(
    chat: StreamBufferService,
) -> None:
    token = await open_row()
    (row,) = await rows()
    assert row["token"] == token and len(token) == 32
    assert (row["session_id"], row["assistant_node_id"], row["user_parent_id"]) == (
        SID,
        "assistant",
        "user",
    )
    assert (row["requester_id"], row["owner_user_id"], row["agent_id"]) == (
        OWNER.agent_id,
        OWNER.agent_id,
        None,
    )
    assert (row["scope_version"], row["model_name"], row["began"]) == (1, "test-model", 0)
    assert (row["content"], json.loads(row["node_fields"])) == ("", {})


async def test_a_rejected_or_unmodelled_admission_writes_no_checkpoint(
    chat: StreamBufferService,
) -> None:
    stale = (await admission()).model_copy(update={"revision": "stale"})
    result = await async_db.session_service.admit_ui_stream(
        SID, stale, OWNER, None, turn_model="test-model"
    )
    assert result.status == "failed"
    plain = await async_db.session_service.admit_ui_stream(SID, await admission(), OWNER, None)
    assert isinstance(plain, async_db.SessionSnapshot) and plain.checkpoint is None
    assert await rows() == []


async def test_incognito_turn_never_writes_a_checkpoint(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held([text("secret"), tool_start("c1")])
    use(monkeypatch, held.gen)
    await dispatch(await request(sid="ghost", incognito=True))
    await asyncio.wait_for(held.reached.wait(), timeout=2)
    assert await rows() == []
    held.gate.set()
    await settled(chat, "ghost")
    assert await rows() == []


# --- 一輪進行中 ---


async def test_tool_boundaries_and_thirty_seconds_update_the_checkpoint(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = {"now": 1000.0}
    monkeypatch.setattr(turn_checkpoints, "get_current_epoch", lambda: clock["now"])
    writes = AsyncMock(wraps=async_db.session_service.save_turn_progress)
    monkeypatch.setattr(async_db.session_service, "save_turn_progress", writes)

    def tick(index: int) -> None:
        if index == 4:  # 第 5 段之前過了 31 秒
            clock["now"] += 31

    frames = [text("a"), tool_start("c1"), tool_stream("c1"), text("b"), text("c")]
    await start(chat, monkeypatch, Held(frames, between=tick))
    contents = [call.args[3] for call in writes.await_args_list]
    # 文字不寫、工具開始寫、工具的串流輸出不寫、過了 30 秒再寫一次
    assert contents == ["a", "abc"]
    (row,) = await rows()
    assert row["began"] == 1 and row["content"] == "abc"
    assert json.loads(row["node_fields"])["steps"][0]["status"] == "running"


async def test_checkpoint_fields_equal_the_formal_save(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 整組參數超過上限：改存截斷的字串，秘密鍵先換掉（下一輪的紀錄就不能再照鍵名遮蔽）
    args = {"password": "hunter2", **{f"k{index}": "x" * 600 for index in range(10)}}
    held = Held([text("Hello"), tool_start("c1", args), tool_result("c1")], after=[])
    await start(chat, monkeypatch, held)
    (row,) = await rows()
    stored = json.loads(row["node_fields"])
    assert "hunter2" not in row["node_fields"]
    held.gate.set()
    await settled(chat)
    saved = (await tree())["messages"]["assistant"]
    assert saved["steps"] == stored["steps"]
    assert await rows() == []


async def test_shutdown_keeps_the_row_with_the_latest_content(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    await start(chat, monkeypatch, Held([tool_start("c1"), text("after the tool")]))
    assert (await rows())[0]["content"] == ""  # 文字還沒到寫入的時候
    await shut_down()
    (row,) = await rows()
    assert row["content"] == "after the tool" and row["began"] == 1
    assert terminal_of(chat)["generation"] == "cancelled"


async def stopped(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, *frames: str
) -> str:
    """按了停止，等到存檔點定稿；回傳串流編號."""
    stream_id = await start(chat, monkeypatch, Held([*(frames or (text("partial"),))]))
    await chat.cancel(SID, stream_id=stream_id)
    for _ in range(200):
        if any("settled" in row["node_fields"] for row in await rows()):
            return stream_id
        await asyncio.sleep(0.005)
    pytest.fail(f"the stopped turn was not kept: {await rows()}")


@pytest.mark.parametrize("how", ["stop", "stopped_by_itself", "replace"])
async def test_a_stopped_turn_nobody_saved_is_saved_by_the_backend(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """按了停止就關掉網頁：做到一半的留得下來，標成停止、不是被重開打斷."""
    fail = UiGenerationStopped("cancelled") if how == "stopped_by_itself" else None
    held = Held([text("partial"), tool_start("c1"), awaiting("c2")], after=[], fail=fail)
    stream_id = await start(chat, monkeypatch, held)
    if how == "stop":
        await chat.cancel(SID, stream_id=stream_id)
    elif how == "stopped_by_itself":
        held.gate.set()
    else:
        fresh = await chat.create(SID, identity=OWNER, admission=await admission("assistant-2"))
        await asyncio.sleep(2 * LATE)
        assert "assistant" not in (await tree())["messages"]  # 新的一輪還在跑：不動它的基底
        await chat.finish(SID, "done", stream_id=fresh.stream_id)
    await eventually_no_rows()
    stored = await tree()
    node = stored["messages"]["assistant"]
    assert (node["content"], node["generationStopped"]) == ("partial", True)
    assert node["steps"][0]["resultUnknown"] is True and node["steps"][1]["notRun"] is True
    assert not {"interrupted", "generationFailed", "settled"} & node.keys()
    assert stored["currentId"] == "assistant" and not continuable(stored, "assistant")
    assert turn_checkpoints.interrupted_turn(SID) is None


async def test_a_late_save_shows_in_the_sidebar_and_can_be_recalled(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    activity_registry.reload_all()
    changed = Mock()
    monkeypatch.setattr(turn_checkpoints.recall_service, "after_change", changed)
    await stopped(chat, monkeypatch)
    for _ in range(200):
        if changed.called:  # 補存之後最後做的一件
            break
        await asyncio.sleep(0.01)
    assert [one["session_id"] for one in activity_registry.finished_since(0)] == [SID]
    changed.assert_called_once_with(SID)


async def test_a_row_left_after_the_reply_was_saved_changes_nothing(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """舊版存對話時不會刪列：網頁存過停止那則、列還在就更新重開，不能變成兩則或蓋掉."""
    monkeypatch.setattr(turn_checkpoints, "LATE_SAVE_SECONDS", 60)
    await stopped(chat, monkeypatch)
    mine = TreeMessageManager.append_node(
        await tree(), "assistant", "part", parent_id="user", node_id="assistant"
    )
    with monkeypatch.context() as older:
        older.setattr(turn_checkpoints_db, "follow_save", AsyncMock())
        await edit(messages=mine)
    await shut_down()
    assert len(await rows()) == 1
    restart(monkeypatch)
    assert await turn_checkpoints.merge_interrupted_turns() == []
    assert (await tree(), await rows()) == (mine, [])
    assert "could not be read" not in caplog.text


def late_saves() -> list[asyncio.Task[Any]]:
    return [task for task in asyncio.all_tasks() if task.get_name().startswith("late-save:")]


async def test_the_page_saves_first_and_the_backend_adds_nothing(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    await stopped(chat, monkeypatch)
    mine = TreeMessageManager.append_node(
        await tree(), "assistant", "part", parent_id="user", node_id="assistant"
    )
    await edit(messages=mine)
    assert await rows() == []  # 同一個交易刪掉
    assert (waiting := late_saves())
    await asyncio.wait_for(asyncio.gather(*waiting), 5)  # 有人存過就結束，不會一直醒來讀表
    assert await tree() == mine


async def test_a_stopped_reply_deleted_right_away_does_not_come_back(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    await stopped(chat, monkeypatch)
    before = await tree()
    await edit(messages=TreeMessageManager.append_node(
        copy.deepcopy(before), "assistant", "part", parent_id="user", node_id="assistant"
    ))
    await edit(messages=before)
    await asyncio.sleep(2 * LATE)
    assert await tree() == before


@pytest.mark.parametrize("next_one", ["user", "assistant", "elsewhere", "question_gone"])
async def test_a_late_save_goes_where_the_reply_belongs(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, next_one: str
) -> None:
    """停止之後又說了話就插在中間；重新產生過就當成另一個版本；人看著的位置都不動."""
    await stopped(chat, monkeypatch)
    messages = await tree()
    if next_one == "question_gone":
        messages = {"messages": {"x": {**messages["messages"]["user"], "id": "x"}},
                    "currentId": "x"}
    elif next_one == "elsewhere":
        messages["messages"]["again"] = {"id": "again", "role": "user", "content": "hi again",
                                         "parentId": None}
        messages["currentId"] = "again"
    else:
        messages = TreeMessageManager.append_node(messages, next_one, "later")
    await edit(messages=messages)
    await eventually_no_rows()
    stored = await tree()
    assert stored["currentId"] == messages["currentId"]
    line = [node["content"] for node in TreeMessageManager.get_linear_path(stored)]
    assert line == {
        "user": ["hi", "partial", "later"], "assistant": ["hi", "later"],
        "elsewhere": ["hi again"], "question_gone": ["hi"],
    }[next_one]
    assert ("assistant" in stored["messages"]) is (next_one != "question_gone")
    if next_one == "assistant":
        assert stored["messages"]["assistant"]["parentId"] == "user"


async def test_a_restart_before_the_late_save_still_keeps_the_stopped_turn(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turn_checkpoints, "LATE_SAVE_SECONDS", 60)
    await stopped(chat, monkeypatch)
    await shut_down()
    assert len(await rows()) == 1
    restart(monkeypatch)
    assert await turn_checkpoints.merge_interrupted_turns() == []  # 不是被重開打斷的
    node = (await tree())["messages"]["assistant"]
    assert node["generationStopped"] is True and "interrupted" not in node
    assert turn_checkpoints.interrupted_turn(SID) is None and await rows() == []


@pytest.mark.parametrize("change", ["deleted", "agent_id = 'someone'", "owner_user_id = 'x'"])
async def test_a_late_save_is_dropped_when_the_conversation_moved(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    await stopped(chat, monkeypatch)
    async with async_db.get_async_db() as db:
        await db.execute(
            "DELETE FROM user_sessions" if change == "deleted"
            else f"UPDATE user_sessions SET {change}"  # noqa: S608
        )
        await db.commit()
    await eventually_no_rows()
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT messages FROM user_sessions")
        assert "partial" not in str([row[0] for row in await cursor.fetchall()])


@pytest.mark.parametrize("how", ["stop", "restart", "finished"])
async def test_what_he_said_too_late_stays_with_the_reply(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    held = Held([text("partial")], after=[tool_start("c1")])
    stream_id = await start(chat, monkeypatch, held)
    heard = interjection_queue.enqueue(SID, stream_id, "heard")
    interjection_queue.drain(SID, stream_id, step=1)
    interjection_queue.mark_delivered(SID, stream_id, [heard.id])
    interjection_queue.enqueue(SID, stream_id, "too late")
    taken_back = interjection_queue.enqueue(SID, stream_id, "taken back")
    interjection_queue.retract(SID, stream_id, taken_back.id)
    if how == "stop":
        await chat.cancel(SID, stream_id=stream_id)
        events = [json.loads(chunk[6:]) for chunk in chat._streams[SID].chunks]
        # 重整後重播：照這個事件記回那一則，畫面自己存的那份也有
        (event,) = [e for e in events if e.get("type") == "interjection_undelivered"]
        assert [item["text"] for item in event["interjections"]] == ["too late"]
        assert events[-1]["type"] == "touka_stream_terminal"
    elif how == "restart":
        await shut_down()
        restart(monkeypatch)
        assert len(await turn_checkpoints.merge_interrupted_turns()) == 1
    else:
        held.gate.set()
        await settled(chat)
    await eventually_no_rows()
    stored = await tree()
    node = stored["messages"]["assistant"]
    assert [(said["text"], said["status"]) for said in node["interjections"]] == [
        ("heard", "delivered"), ("too late", "undelivered")
    ]
    sent = annotate_history(TreeMessageManager.get_linear_path(stored))[-1]["content"]
    assert "heard" in sent and "too late" not in sent


async def test_words_that_expired_before_the_stop_are_told_to_the_page_too(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """排太久而過期的，沒有人說過：重整過的分頁不知道就會在存檔時蓋掉."""
    stream_id = await start(chat, monkeypatch, Held([text("partial"), tool_start("c1")]))
    interjection_queue.enqueue(SID, stream_id, "waited too long")
    monkeypatch.setattr(queue_mod, "INTERJECTION_TTL_SECONDS", -1)
    assert [one.status for one in interjection_queue.list_items(SID, stream_id)] == ["undelivered"]
    await chat.cancel(SID, stream_id=stream_id)
    events = [json.loads(chunk[6:]) for chunk in chat._streams[SID].chunks]
    (event,) = [e for e in events if e.get("type") == "interjection_undelivered"]
    assert [item["text"] for item in event["interjections"]] == ["waited too long"]
    await eventually_no_rows()
    node = (await tree())["messages"]["assistant"]
    assert [said["text"] for said in node["interjections"]] == ["waited too long"]


async def test_a_finished_turn_tells_what_came_too_late_once(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """正常結束時主迴圈說過了（``InterjectionRound.finish``），清佇列時不再說一次."""
    held = Held([text("Hello")], after=[])
    stream_id = await start(chat, monkeypatch, held)
    late = interjection_queue.enqueue(SID, stream_id, "too late")
    interjection_queue.mark_undelivered(SID, stream_id, [late.id])
    left = interjection_queue.list_items(SID, stream_id)
    held.after = [sse(interjection_undelivered_event(left))]
    held.gate.set()
    await settled(chat)
    told = [chunk for chunk in chat._streams[SID].chunks if "interjection_undelivered" in chunk]
    assert len(told) == 1


async def test_a_stop_while_the_turn_card_is_sent_keeps_the_reply(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    sending = asyncio.Event()

    class SlowCard:
        async def start(self) -> None:
            return None

        async def finish(self) -> None:
            sending.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(dispatcher_mod, "turn_files_tracker", AsyncMock(return_value=SlowCard()))
    held = Held([text("all done")], after=[])
    stream_id = await start(chat, monkeypatch, held)
    held.gate.set()
    await asyncio.wait_for(sending.wait(), timeout=2)
    await chat.cancel(SID, stream_id=stream_id)
    await eventually_no_rows()
    assert (await tree())["messages"]["assistant"]["generationStopped"] is True


# --- 一輪結束 ---


async def test_completed_save_deletes_the_row_in_the_same_transaction(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turn_checkpoints_db, "follow_save", AsyncMock(side_effect=OSError))
    held = Held([text("Hello")])
    await start(chat, monkeypatch, held)
    held.gate.set()
    await settled(chat)
    assert terminal_of(chat)["persistence"]["status"] == "unknown"
    assert "assistant" not in (await tree())["messages"]  # 刪列失敗，樹也沒寫


async def test_a_turn_with_nothing_to_save_deletes_the_row(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held([], after=[])
    await start(chat, monkeypatch, held)
    held.gate.set()
    await settled(chat)
    assert await rows() == []


@pytest.mark.parametrize("ending", ["completed", "error"])
@pytest.mark.parametrize("outcome", ["refused", "unknown", "raises", "lost_answer"])
async def test_a_finished_turn_that_could_not_be_saved_is_saved_later(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, outcome: str, ending: str
) -> None:
    real = async_db.session_service.conditional_save_session

    async def save(*args: Any, **kwargs: Any) -> Any:
        if outcome == "lost_answer":  # 其實存進去了，只是不知道
            await real(*args, **kwargs)
        if outcome == "raises":
            raise OSError
        if outcome == "refused":
            return dispatcher_mod._reject_ui_save()
        return dispatcher_mod._unknown_ui_save()

    fail = UiGenerationStopped("error") if ending == "error" else None
    held = Held([text("Hello"), tool_start("c1"), tool_result("c1")], after=[], fail=fail)
    stream_id = await start(chat, monkeypatch, held)
    interjection_queue.enqueue(SID, stream_id, "too late")
    monkeypatch.setattr(async_db.session_service, "conditional_save_session", save)
    held.gate.set()
    await settled(chat)
    await eventually_no_rows()
    stored = await tree()
    assert list(stored["messages"]) == ["user", "assistant"]
    node = stored["messages"]["assistant"]
    assert (node["content"], len(node["steps"])) == ("Hello", 1)
    assert [said["text"] for said in node["interjections"]] == ["too late"]
    assert ("generationFailed" in node) is (ending == "error")
    assert not {"interrupted", "settled", "generationStopped"} & node.keys()


@pytest.mark.parametrize("how", ["stop", "finished"])
async def test_the_whole_reply_comes_back_when_its_last_write_failed(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """定稿時資料庫連兩次在忙：不拿寫進度時的半截去接，也不標成被重開打斷."""
    real, busy = turn_checkpoints_db.save_progress, []

    async def write(*args: Any) -> None:
        if "settled" in args[-1] and len(busy) < 2:
            busy.append(args)
            raise OSError
        await real(*args)

    held = Held([text("first"), tool_start("c1"), tool_result("c1"), text(" and last")], after=[])
    stream_id = await start(chat, monkeypatch, held)
    monkeypatch.setattr(turn_checkpoints_db, "save_progress", write)
    if how == "stop":
        await chat.cancel(SID, stream_id=stream_id)
    else:
        unsaved = AsyncMock(return_value=dispatcher_mod._unknown_ui_save())
        monkeypatch.setattr(async_db.session_service, "conditional_save_session", unsaved)
        held.gate.set()
    await eventually_no_rows()
    node = (await tree())["messages"]["assistant"]
    assert (node["content"], len(busy)) == ("first and last", 2)
    assert ("generationStopped" in node) is (how == "stop")
    assert not {"interrupted", "generationFailed", "settled"} & node.keys()


async def test_the_late_save_tries_again_when_the_rows_cannot_be_read(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """資料庫忙，連讀都讀不到：等下一次，不是就此放棄."""
    real, busy = turn_checkpoints_db.all_checkpoints, [OSError()]

    async def read(*args: Any) -> Any:
        if busy:
            raise busy.pop()
        return await real(*args)

    stream_id = await start(chat, monkeypatch, Held([text("partial")]))
    monkeypatch.setattr(turn_checkpoints_db, "all_checkpoints", read)
    await chat.cancel(SID, stream_id=stream_id)
    await eventually_no_rows()
    assert not busy and (await tree())["messages"]["assistant"]["content"] == "partial"


async def test_the_late_save_tries_again_when_the_conversation_cannot_be_written(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, busy = async_db._merged_session, [OSError()]

    async def merged(*args: Any) -> Any:
        if busy:
            raise busy.pop()
        return await real(*args)

    monkeypatch.setattr(async_db, "_merged_session", merged)
    await stopped(chat, monkeypatch)
    await eventually_no_rows()
    assert not busy and (await tree())["messages"]["assistant"]["content"] == "partial"


async def test_a_finished_turn_ends_even_if_its_steps_cannot_be_collected(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """整理步驟時出錯：終態照樣送出，不會一直顯示還在回覆；寫完的字晚點接回."""
    held = Held([text("Hello")], after=[])
    await start(chat, monkeypatch, held)
    monkeypatch.setattr(
        dispatcher_mod.ToolStepCollector, "node_fields", Mock(side_effect=RuntimeError)
    )
    held.gate.set()
    assert (await settled(chat))["terminal"]["persistence"]["status"] == "unknown"
    await eventually_no_rows()
    assert (await tree())["messages"]["assistant"]["content"] == "Hello"


async def test_reused_assistant_id_is_not_touched_by_the_old_producer(
    chat: StreamBufferService,
) -> None:
    old = await open_row()
    new = await open_row()  # 同一個節點再送一次（例如上次 503 後重試）
    assert old != new
    service = async_db.session_service
    await service.mark_turn_began(SID, "assistant", old)
    await service.save_turn_progress(SID, "assistant", old, "stale", {"steps": []})
    await service.discard_turn_checkpoint(SID, "assistant", old)
    (row,) = await rows()
    assert (row["token"], row["began"], row["content"]) == (new, 0, "")


async def test_failed_generation_is_saved_by_the_backend(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    trim = AsyncMock()
    monkeypatch.setattr(dispatcher_mod, "_maybe_trim_after_chat", trim)
    held = Held(
        [text("partial"), tool_start("c1"), tool_result("c1")],
        after=[],
        fail=UiGenerationStopped("error"),
    )
    await start(chat, monkeypatch, held)
    held.gate.set()
    await settled(chat)
    terminal = terminal_of(chat)
    assert terminal["generation"] == "error"
    assert terminal["persistence"]["status"] == "saved"
    assert terminal["persistence"]["representation"] == "text"
    node = (await tree())["messages"]["assistant"]
    assert node["content"] == "partial" and node["generationFailed"] is True
    assert node["steps"][0]["status"] == "success"
    assert "interrupted" not in node
    assert await rows() == []
    trim.assert_not_awaited()


@pytest.mark.parametrize("outcome", ["refused", "unknown"])
async def test_failed_generation_on_a_changed_conversation_falls_back(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    result = (
        dispatcher_mod._reject_ui_save()
        if outcome == "refused"
        else dispatcher_mod._unknown_ui_save()
    )
    monkeypatch.setattr(
        async_db.session_service, "conditional_save_session", AsyncMock(return_value=result)
    )
    held = Held([text("partial")], after=[], fail=OSError("model fell over"))
    await start(chat, monkeypatch, held)
    held.gate.set()
    await settled(chat)
    persistence = terminal_of(chat)["persistence"]
    if outcome == "refused":
        assert persistence == {"status": "skipped", "reason": "generation_failed"}
    else:
        assert persistence["status"] == "unknown"
    await eventually_no_rows()  # 畫面沒有存：晚點由後端接回
    node = (await tree())["messages"]["assistant"]
    assert node["content"] == "partial" and node["generationFailed"] is True


def awaiting(call_id: str) -> str:
    return sse({"type": "tool_approval_request", "call_id": call_id, "tool": "exec", "args": {}})


def out_of_time(buffer: StreamBufferService, sid: str = SID) -> None:
    buffer._streams[sid].started_at -= buffer_mod.STREAM_ACTIVE_MAX_SECONDS + 1


async def ended(buffer: StreamBufferService, sid: str = SID) -> None:
    """等系統結束；不查狀態：查了會先清掃，走到另一條路."""
    for _ in range(200):
        if buffer._streams[sid].system_end is not None:
            return
        await asyncio.sleep(0.01)


def kinds_of(buffer: StreamBufferService, sid: str = SID) -> list[str]:
    events = [json.loads(chunk[6:]) for chunk in buffer._streams[sid].chunks]
    return [event.get("error_type") or event["type"] for event in events if "type" in event]


@pytest.mark.parametrize("how", ["time_limit", "next_frame", "buffer_full", "signed_out"])
async def test_system_end_saves_the_failed_turn(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    trim = AsyncMock()
    monkeypatch.setattr(dispatcher_mod, "_maybe_trim_after_chat", trim)
    frames = [text("partial"), tool_start("c1"), awaiting("c2")]
    held = Held(frames, after=[tool_result("c1"), text("never stored")])
    await start(chat, monkeypatch, held)
    reason = f"turn_{how}"
    if how == "time_limit":
        out_of_time(chat)
        chat._sweep()
    elif how == "signed_out":
        chat.end_turns_soon({f"user:{OWNER.agent_id}"})
    else:
        reason = "turn_time_limit" if how == "next_frame" else "turn_buffer_full"
        if how == "next_frame":
            out_of_time(chat)
        else:
            monkeypatch.setattr(buffer_mod, "STREAM_BUFFER_MAX_BYTES", 1)
        held.gate.set()
        await ended(chat)
    state = await settled(chat)
    assert state["status"] == "error"
    terminal = terminal_of(chat)
    assert (terminal["generation"], terminal["persistence"]["status"]) == ("error", "saved")
    # 存好才送終態，原因在前面
    assert kinds_of(chat)[-2:] == [reason, "touka_stream_terminal"]
    stored = await tree()
    node = stored["messages"]["assistant"]
    assert node["generationFailed"] is True and node["interrupted"] is True
    assert node["endedBy"] == reason and node["content"] == "partial"
    first, second = node["steps"]
    if how in ("next_frame", "buffer_full"):  # 碰到上限的那一格就是它的結果：照收、照存
        assert first["status"] == "success"
    else:
        assert first["resultUnknown"] is True
    assert second["notRun"] is True
    assert continuable(stored, "assistant")
    assert await rows() == []
    trim.assert_not_awaited()


async def test_system_end_after_35_steps_keeps_the_running_one(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = [frame for i in range(35) for frame in (tool_start(f"c{i}"), tool_result(f"c{i}"))]
    await start(chat, monkeypatch, Held([*done, tool_start("last", {"cmd": "sleep"})]))
    out_of_time(chat)
    chat._sweep()
    await settled(chat)
    stored = await tree()
    node = stored["messages"]["assistant"]
    assert len(node["steps"]) == 30 and node["stepsDropped"] == 6
    assert node["steps"][-1]["id"] == "last" and node["steps"][-1]["resultUnknown"] is True
    record = annotate_history(TreeMessageManager.get_linear_path(stored))[-1]["content"]
    assert "sleep" in record and "結果不明" in record and "較早 30 步" in record


async def test_system_end_keeps_delivered_interjections(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    stream_id = await start(chat, monkeypatch, Held([text("partial")]))
    item = interjection_queue.enqueue(SID, stream_id, "also check the logs")
    interjection_queue.drain(SID, stream_id, step=1)
    interjection_queue.mark_delivered(SID, stream_id, [item.id])
    out_of_time(chat)
    chat._sweep()
    await settled(chat)
    node = (await tree())["messages"]["assistant"]
    assert [item["text"] for item in node["interjections"]] == ["also check the logs"]


async def test_system_end_in_incognito_saves_nothing(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    await start(chat, monkeypatch, Held([text("secret")]), sid="ghost", incognito=True)
    out_of_time(chat, "ghost")
    chat._sweep()
    await settled(chat, "ghost")
    assert terminal_of(chat, "ghost")["persistence"] == {
        "status": "skipped", "reason": "incognito"
    }
    assert kinds_of(chat, "ghost")[-2] == "turn_time_limit"
    assert "assistant" not in (await tree())["messages"]


class Card:
    """回合卡片的替身：比對時先跑 ``on_finish``."""

    def __init__(self, on_finish: Callable[[], None] = lambda: None) -> None:
        self.on_finish = on_finish

    async def start(self) -> None:
        return None

    async def finish(self) -> dict[str, Any]:
        self.on_finish()
        await asyncio.sleep(0.01)
        return {
            "type": "turn_files", "project_id": "p", "attributable": True, "total": 1,
            "files": [{"path": "a.py", "status": "modified", "added": 1, "removed": 0}],
        }


async def test_system_end_sends_the_file_card(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dispatcher_mod, "turn_files_tracker", AsyncMock(return_value=Card()))
    await start(chat, monkeypatch, Held([text("partial")]))
    out_of_time(chat)
    chat._sweep()
    await settled(chat)
    assert kinds_of(chat)[-3:] == ["turn_time_limit", "turn_files", "touka_stream_terminal"]


@pytest.mark.parametrize("how", ["swept", "next_frame"])
async def test_generator_is_closed_before_the_save(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    order: list[str] = []
    held = Held([text("partial")])

    async def gen() -> AsyncIterator[str]:
        try:
            async for frame in held.gen():
                yield frame
        finally:
            order.append("closed")

    real = async_db.session_service.conditional_save_session

    async def save(*args: Any, **kwargs: Any) -> Any:
        order.append("saved")
        return await real(*args, **kwargs)

    use(monkeypatch, gen)
    await dispatch(await request())
    await asyncio.wait_for(held.reached.wait(), timeout=2)
    monkeypatch.setattr(async_db.session_service, "conditional_save_session", save)
    out_of_time(chat)
    if how == "swept":
        chat._sweep()
    else:
        held.after = [text("one"), text("two")]
        held.gate.set()
        await ended(chat)
    await settled(chat)
    assert order == ["closed", "saved"]


@pytest.mark.parametrize("cleanup", ["hangs", "raises"])
async def test_a_stopped_turn_ends_even_if_its_generator_does_not_close(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, cleanup: str
) -> None:
    monkeypatch.setattr(dispatcher_mod, "CLOSE_GENERATOR_SECONDS", 0.05)
    closing = asyncio.Event()

    async def gen() -> AsyncIterator[str]:
        try:
            await chat.cancel(SID, stream_id=chat.get_state(SID)["stream_id"])
            yield text("stopped from inside")  # 停止取消不到正在跑的自己：停在這裡等人關
        finally:
            closing.set()
            if cleanup == "raises":
                raise OSError("cleanup")
            await asyncio.Event().wait()

    use(monkeypatch, gen)
    async with asyncio.timeout(3):
        await dispatch(await request())
        producer = chat._streams[SID].task
        await closing.wait()
        await asyncio.wait([producer])
    assert producer.exception() is None
    assert chat.get_state(SID)["status"] == "cancelled"
    await eventually_no_rows()  # 停止的在背景補存


@pytest.mark.parametrize("again", ["new_turn", "shutdown"])
async def test_a_second_cancel_while_the_generator_closes_still_settles_the_turn(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, again: str
) -> None:
    writing, closing = asyncio.Event(), asyncio.Event()

    async def gen() -> AsyncIterator[str]:
        try:
            yield text("partial")
        finally:
            closing.set()
            await asyncio.Event().wait()

    async def progress(*_args: Any) -> None:  # 取消落在寫存檔點時，生成才還開著
        writing.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(turn_checkpoints.TurnCheckpoint, "progress", progress)
    use(monkeypatch, gen)
    async with asyncio.timeout(5):
        await dispatch(await request())
        await writing.wait()
        old = chat._streams[SID]
        out_of_time(chat)
        chat._sweep()
        await closing.wait()
        if again == "new_turn":
            await chat.create(SID, identity=OWNER, admission=await admission("assistant-2"))
        else:
            await shut_down()
        await asyncio.wait([old.task])
        await eventually_no_rows()
    node = (await tree())["messages"]["assistant"]
    assert node["content"] == "partial" and node["endedBy"] == "turn_time_limit"
    assert old.terminal is not None


async def test_settling_always_sends_a_terminal(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        async_db.session_service, "conditional_save_session",
        AsyncMock(return_value=dispatcher_mod._unknown_ui_save()),
    )
    monkeypatch.setattr(
        async_db.session_service, "discard_turn_checkpoint", AsyncMock(side_effect=OSError)
    )
    await start(chat, monkeypatch, Held([text("partial")]))
    out_of_time(chat)
    chat._sweep()
    await settled(chat)
    assert terminal_of(chat)["persistence"]["status"] == "unknown"


@pytest.mark.parametrize("when", ["card", "save"])
async def test_completed_turn_is_never_marked_ended(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    def other_request() -> None:
        out_of_time(chat)
        chat._sweep()

    def expire() -> None:  # 別的請求剛好在這時查狀態：不在 producer 自己的 task 裡
        asyncio.get_running_loop().call_soon(other_request)

    card = Card(expire if when == "card" else lambda: None)
    monkeypatch.setattr(dispatcher_mod, "turn_files_tracker", AsyncMock(return_value=card))
    real = async_db.session_service.conditional_save_session

    async def save(*args: Any, **kwargs: Any) -> Any:
        if when == "save":
            expire()
            await asyncio.sleep(0.01)
        return await real(*args, **kwargs)

    held = Held([text("Hello")])
    await start(chat, monkeypatch, held)
    monkeypatch.setattr(async_db.session_service, "conditional_save_session", save)
    held.gate.set()
    await settled(chat)
    terminal = terminal_of(chat)
    assert (terminal["generation"], terminal["persistence"]["status"]) == ("completed", "saved")
    assert "turn_time_limit" not in kinds_of(chat)
    node = (await tree())["messages"]["assistant"]
    assert node["content"] == "Hello done"
    assert not {"endedBy", "interrupted", "generationFailed"} & node.keys()


# --- 進行中對話在別處被改過（ADR-0372）---


async def edit(**changes: Any) -> None:
    """別處存檔：只改標題、模式這類欄位."""
    snapshot = await async_db.session_service.read_persistence_snapshot(SID, OWNER)
    result = await async_db.session_service.conditional_save_session(
        SID, snapshot.revision, SessionChanges(**changes), OWNER
    )
    assert result.status == "saved"


@pytest.mark.parametrize("ending", ["completed", "model_error", "time_limit"])
async def test_changed_title_or_mode_does_not_lose_the_turn(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    await edit(auth_level="YOLO")
    fail = UiGenerationStopped("error") if ending == "model_error" else None
    held = Held([text("partial"), tool_start("c1"), tool_result("c1")], after=[], fail=fail)
    await start(chat, monkeypatch, held)
    await edit(title="Renamed", auth_level="Manual")
    if ending == "time_limit":
        out_of_time(chat)
        chat._sweep()
    held.gate.set()
    await settled(chat)
    # 開著的分頁拿到 saved 會用整份對話蓋回去（模式又變回 YOLO），所以仍回被拒
    persistence = terminal_of(chat)["persistence"]
    if ending == "completed":
        assert persistence["status"] == "failed"
    else:
        assert persistence == {"status": "skipped", "reason": "generation_failed"}
    session = (await async_db.session_service.read_persistence_snapshot(SID, OWNER)).session
    assert (session["title"], session["auth_level"]) == ("Renamed", "Manual")
    assert session["messages"]["messages"]["assistant"]["content"] == "partial"
    assert await rows() == []


@pytest.mark.parametrize("change", ["scope", "owner", "owner_still_readable", "agent"])
async def test_a_turn_whose_scope_moved_is_not_saved_again(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    held = Held([text("partial")], after=[])
    await start(chat, monkeypatch, held)
    await arrives("user", "from outside")  # 對話也往下走了：不能因此改走插入那一路
    if change == "owner_still_readable":  # 他是那個靈魂的共同主人：還讀得到，也不接著存
        monkeypatch.setattr(async_db, "can_access_session", lambda *_args: True)
    column = {"scope": "session_scope_version = 0", "agent": "agent_id = 'someone'"}.get(
        change, "owner_user_id = 'someone'")
    async with async_db.get_async_db() as db:
        await db.execute(f"UPDATE user_sessions SET {column}")  # noqa: S608
        await db.commit()
    held.gate.set()
    await settled(chat)
    assert terminal_of(chat)["persistence"]["status"] == "failed"
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT messages FROM user_sessions WHERE id = ?", (SID,))
        (messages,) = await cursor.fetchone()
    assert "assistant" not in json.loads(messages)["messages"]


async def test_opening_an_old_talk_for_recall_does_not_lose_the_turn(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def marker(value: int) -> None:
        async with async_db.get_async_db() as db:
            await db.execute("UPDATE user_sessions SET session_scope_version = ?", (value,))
            await db.commit()

    await marker(0)
    held = Held([text("partial")], after=[])
    await start(chat, monkeypatch, held)
    await marker(2)  # 主人在設定頁讓靈魂想得起這段（ADR-0277）
    await edit(title="Renamed")  # 剛好也改了名稱：要重新接一次
    held.gate.set()
    await settled(chat)
    assert (await tree())["messages"]["assistant"]["content"] == "partial"


async def arrives(*messages: str) -> None:
    """SNS 在家模式：和 ``sns_gateway`` 同一個入口，接在當時的目前位置後面；``角色, 內容`` 成對."""
    for role, content in zip(messages[::2], messages[1::2], strict=True):
        assert await async_db.session_service.append_message_to_session(SID, role, content)


async def shape() -> tuple[list[tuple[str, str]], dict[str, list[str]]]:
    """（主線上的角色與內容, 每一則的 childrenIds 換成內容）."""
    stored = await tree()
    nodes = stored["messages"]
    line = [(n["role"], n["content"]) for n in TreeMessageManager.get_linear_path(stored)]
    children = {
        node["content"]: [nodes[child]["content"] for child in node.get("childrenIds", [])]
        for node in nodes.values()
    }
    return line, children


SNS_CASES = {
    # 外人的訊息在這一輪進行中到，回覆也寫完了
    "message": ("user", "from outside", "assistant", "to outside"),
    # 外人的訊息在這一輪之前就到了，回覆在進行中才寫進來
    "late_reply": ("assistant", "to outside"),
    # 同上，別的分頁讀到之後又整份存過一次（切模式）：那則問題的 childrenIds 已經補上它
    "relinked": ("assistant", "to outside"),
}


@pytest.mark.parametrize("ending", ["completed", "model_error", "time_limit"])
@pytest.mark.parametrize("case", SNS_CASES)
async def test_an_sns_message_during_the_turn_does_not_lose_it(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, case: str, ending: str
) -> None:
    """回覆插在那則問題與後來的訊息之間：主線不分岔、目前位置不動，做過的事都在."""
    fail = UiGenerationStopped("error") if ending == "model_error" else None
    held = Held([text("partial"), tool_start("c1"), tool_result("c1")], after=[], fail=fail)
    stream_id = await start(chat, monkeypatch, held)
    item = interjection_queue.enqueue(SID, stream_id, "also check the logs")
    interjection_queue.drain(SID, stream_id, step=1)
    interjection_queue.mark_delivered(SID, stream_id, [item.id])
    await arrives(*SNS_CASES[case])
    before = await tree()
    if case == "relinked":
        before["messages"]["user"]["childrenIds"] = [before["currentId"]]
        await edit(messages=before)
    if ending == "time_limit":
        out_of_time(chat)
        chat._sweep()
    held.gate.set()
    await settled(chat)
    # 開著的分頁照舊看到被拒，自己換上存檔
    persistence = terminal_of(chat)["persistence"]
    assert persistence["status"] == ("failed" if ending == "completed" else "skipped")
    stored = await tree()
    assert stored["currentId"] == before["currentId"]
    line, children = await shape()
    later = list(zip(SNS_CASES[case][::2], SNS_CASES[case][1::2], strict=True))
    assert line == [("user", "hi"), ("assistant", "partial"), *later]
    assert children["hi"] == ["partial"] and children["partial"] == [later[0][1]]
    rounds = 2 if case == "message" else 1  # 多出來的那則回覆不算一輪
    assert count_rounds_from_linear(TreeMessageManager.get_linear_path(stored)) == rounds
    node = stored["messages"]["assistant"]
    assert (node["parentId"], node["name"]) == ("user", "test-model")
    assert [step["id"] for step in node["steps"]] == ["c1"]
    assert [said["text"] for said in node["interjections"]] == ["also check the logs"]
    assert ("generationFailed" in node) is (ending != "completed")
    assert (node.get("endedBy") == "turn_time_limit") is (ending == "time_limit")
    assert not continuable(stored, "assistant")  # 後面已經有訊息：不能再從這裡繼續
    for key, old in before["messages"].items():  # 別的訊息只動了接的位置
        moved = {"parentId", "childrenIds"}
        assert {k: v for k, v in stored["messages"][key].items() if k not in moved} == {
            k: v for k, v in old.items() if k not in moved
        }
    assert await rows() == []


@pytest.mark.parametrize(
    "case", ["other_branch", "old_reply", "stored_already", "waiting", "changed_again"]
)
async def test_a_turn_that_does_not_fit_waits_and_never_moves_the_conversation(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture, case: str,
) -> None:
    """人選了別的分支、切回舊的回覆、這則已經在、已經送出下一則、存之前又被改一次：當下不存.

    過一會兒才接回，人看著的位置不動：問題還在主線上就插在下一則前面，不然是另一個版本。
    """
    if case == "old_reply":  # 重新產生：同一則問題底下原本就有一則回覆
        first = TreeMessageManager.append_node(
            await tree(), "assistant", "old reply", parent_id="user", node_id="old"
        )
        first["currentId"] = "user"
        await edit(messages=first)
    held = Held([text("partial")], after=[])
    await start(chat, monkeypatch, held)
    if case == "other_branch":
        moved = await tree()
        moved["messages"]["edited"] = {
            "id": "edited", "role": "user", "content": "hi again", "parentId": None
        }
        await edit(messages={**moved, "currentId": "edited"})
    elif case == "old_reply":
        await edit(messages={**await tree(), "currentId": "old"})
    elif case == "stored_already":
        await edit(messages=TreeMessageManager.append_node(
            await tree(), "assistant", "already here", parent_id="user", node_id="assistant"
        ))
        await arrives("user", "from outside")
    else:
        await arrives("user", "from outside")
    before = await tree()
    read = async_db.session_service.read_persistence_snapshot

    async def read_then_changed(*args: Any, **kwargs: Any) -> Any:
        found = await read(*args, **kwargs)
        monkeypatch.setattr(async_db.session_service, "read_persistence_snapshot", read)
        await edit(title="Renamed")
        return found

    if case == "changed_again":
        monkeypatch.setattr(
            async_db.session_service, "read_persistence_snapshot", read_then_changed
        )
    waiting = chat.pending_request(SID, OWNER) if case == "waiting" else contextlib.nullcontext()
    with waiting:
        held.gate.set()
        await settled(chat)
        assert await tree() == before
    assert terminal_of(chat)["persistence"]["status"] == "failed"
    await eventually_no_rows()
    stored = await tree()
    assert stored["currentId"] == before["currentId"]
    said = [node["content"] for node in TreeMessageManager.get_linear_path(stored)]
    if case == "stored_already":
        assert stored == before
    else:
        reply = stored["messages"]["assistant"]
        assert (reply["content"], reply["parentId"]) == ("partial", "user")
        assert said == {"other_branch": ["hi again"], "old_reply": ["hi", "old reply"]}.get(
            case, ["hi", "partial", "from outside"]
        )
    assert "could not be saved onto" not in caplog.text


# --- 收尾期間的競態 ---


async def held_save(monkeypatch: pytest.MonkeyPatch) -> tuple[asyncio.Event, asyncio.Event]:
    """存檔停在交易之前：回（到了, 放行）."""
    reached, gate = asyncio.Event(), asyncio.Event()
    real = async_db.session_service.conditional_save_session

    async def save(*args: Any, **kwargs: Any) -> Any:
        reached.set()
        await gate.wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(async_db.session_service, "conditional_save_session", save)
    return reached, gate


@pytest.mark.parametrize("race", ["stop", "delete", "new_turn", "shutdown"])
async def test_races_while_the_ended_turn_is_saved(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, race: str
) -> None:
    stream_id = await start(chat, monkeypatch, Held([text("partial"), tool_start("c1")]))
    reached, gate = await held_save(monkeypatch)
    out_of_time(chat)
    chat._sweep()
    await asyncio.wait_for(reached.wait(), timeout=2)
    if race == "stop":
        assert await chat.cancel(SID, stream_id=stream_id) is False
        gate.set()
        await settled(chat)
        assert (await tree())["messages"]["assistant"]["endedBy"] == "turn_time_limit"
    elif race == "delete":
        assert chat.retire_persistent(SID, stream_id)
        async with async_db.get_async_db() as db:
            await db.execute("DELETE FROM user_sessions WHERE id = ?", (SID,))
            await db.commit()
        gate.set()
        await eventually_no_rows()
        assert await async_db.session_service.get_session_by_id(SID) is None
    elif race == "new_turn":
        fresh = await chat.create(
            SID, identity=OWNER, admission=await admission("assistant-2")
        )
        await edit_directly()
        gate.set()
        await asyncio.sleep(2 * LATE)  # 新的一輪在跑：不碰對話
        assert fresh.status == "active" and len(fresh.chunks) == 1
        assert "assistant" not in (await tree())["messages"]
        await chat.finish(SID, stream_id=fresh.stream_id)
        await eventually_no_rows()
        assert [n["content"] for n in TreeMessageManager.get_linear_path(await tree())] == [
            "hi", "partial", "next"
        ]
    else:
        await shut_down()
        (row,) = await rows()
        assert row["content"] == "partial"
        assert "assistant" not in (await tree())["messages"]
        monkeypatch.undo()


async def edit_directly() -> None:
    """新的一輪的使用者訊息已經存進去（繞過被卡住的存檔入口）."""
    messages = TreeMessageManager.append_node(await tree(), "user", "next")
    await async_db.session_service._save_session(SID, SessionChanges(messages=messages), OWNER)


async def test_legacy_pump_stops_when_the_buffer_refuses(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[int] = []
    closed: list[bool] = []

    async def gen() -> AsyncIterator[str]:
        try:
            for index in range(20):
                sent.append(index)
                yield text("x")
        finally:
            closed.append(True)

    monkeypatch.setattr(buffer_mod, "STREAM_BUFFER_MAX_CHUNKS", 5)
    await chat.create(SID)
    await dispatcher_mod._pump_stream_to_buffer(gen(), SID, "test-model", OWNER)
    assert len(sent) == 3 and closed == [True]
    assert chat.get_state(SID)["status"] == "error"
    assert "assistant" not in str((await tree())["messages"].values())


# --- 重開時合併 ---


async def test_restart_merge_writes_an_interrupted_failed_node(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    def deliver(index: int) -> None:
        if index == 3:
            stream_id = chat.get_state(SID)["stream_id"]
            item = interjection_queue.enqueue(SID, stream_id, "also check the logs")
            interjection_queue.drain(SID, stream_id, step=1)
            interjection_queue.mark_delivered(SID, stream_id, [item.id])

    frames = [
        text("partial"),
        tool_start("done-step"),
        tool_result("done-step"),
        sse(
            interjection_delivered_event(
                interjection_id="x", step=1, urgent=False, text="also check the logs"
            )
        ),
        tool_start("cut-step"),
    ]
    await start(chat, monkeypatch, Held(frames, between=deliver))
    await shut_down()
    restart(monkeypatch)
    merged = await turn_checkpoints.merge_interrupted_turns()
    messages = await tree()
    node = messages["messages"]["assistant"]
    assert messages["currentId"] == "assistant"
    assert node["content"] == "partial" and node["parentId"] == "user"
    assert node["generationFailed"] is True and node["interrupted"] is True
    done, cut = node["steps"]
    assert "resultUnknown" not in done and cut["resultUnknown"] is True
    assert [item["text"] for item in node["interjections"]] == ["also check the logs"]
    (turn,) = merged
    assert (turn.session_id, turn.steps_done, turn.steps_unknown) == (SID, 1, 1)
    assert await rows() == []


async def test_merge_is_idempotent_across_two_starts(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    await start(chat, monkeypatch, Held([text("partial"), tool_start("c1")]))
    await shut_down()
    restart(monkeypatch)
    assert len(await turn_checkpoints.merge_interrupted_turns()) == 1
    once = await tree()
    restart(monkeypatch)
    assert await turn_checkpoints.merge_interrupted_turns() == []
    assert await tree() == once


async def test_newest_checkpoint_is_shown_and_the_older_one_is_another_version(
    chat: StreamBufferService,
) -> None:
    service = async_db.session_service
    for node, started in (("older", 1000), ("newer", 2000)):
        token = await open_row(node)
        await service.mark_turn_began(SID, node, token)
        await service.save_turn_progress(SID, node, token, f"{node} text", {})
        async with async_db.get_async_db() as db:
            await db.execute(
                "UPDATE turn_checkpoints SET started_at = ? WHERE assistant_node_id = ?",
                (started, node),
            )
            await db.commit()
    assert [
        turn.assistant_node_id for turn in await turn_checkpoints.merge_interrupted_turns()
    ] == ["newer", "older"]
    stored = await tree()
    assert stored["currentId"] == "newer"
    assert turn_checkpoints.interrupted_turn(SID).assistant_node_id == "newer"
    assert stored["messages"]["user"]["childrenIds"] == ["newer", "older"]
    assert stored["messages"]["newer"]["timestamp"] == 2000  # 那一輪的時間，不是接回的時間
    assert await rows() == []


async def test_rows_that_never_began_are_dropped(chat: StreamBufferService) -> None:
    await open_row()
    assert await turn_checkpoints.merge_interrupted_turns() == []
    assert "assistant" not in (await tree())["messages"]
    assert await rows() == []


@pytest.mark.parametrize("damage", ["not_json", "bad_node"])
async def test_unreadable_checkpoint_is_dropped_and_the_conversation_stays_readable(
    chat: StreamBufferService, damage: str
) -> None:
    token = await open_row()
    await async_db.session_service.mark_turn_began(SID, "assistant", token)
    stored = "{not json" if damage == "not_json" else json.dumps({"childrenIds": "broken"})
    async with async_db.get_async_db() as db:
        await db.execute("UPDATE turn_checkpoints SET node_fields = ?", (stored,))
        await db.commit()
    assert await turn_checkpoints.merge_interrupted_turns() == []
    assert "assistant" not in (await tree())["messages"]  # strict 讀取照樣讀得到
    assert await rows() == []


_CONTENT_PIECE = "conversation-text-that-must-not-reach-the-log"


@pytest.mark.parametrize(
    ("column", "stored"),
    [
        ("messages", "{not json " + _CONTENT_PIECE),
        ("messages", json.dumps({"messages": {"user": {"role": _CONTENT_PIECE}}})),
        ("messages", json.dumps(["legacy", _CONTENT_PIECE])),
        ("is_home", 7),
    ],
    ids=["not_json", "bad_tree", "legacy_list", "bad_flag"],
)
async def test_an_unreadable_conversation_drops_the_checkpoint_quietly(
    chat: StreamBufferService, caplog: pytest.LogCaptureFixture, column: str, stored: Any
) -> None:
    token = await open_row()
    await async_db.session_service.mark_turn_began(SID, "assistant", token)
    await async_db.session_service.save_turn_progress(SID, "assistant", token, "partial", {})
    async with async_db.get_async_db() as db:
        # 欄位名稱來自上面固定的參數，不是外部輸入
        sql = {
            "messages": "UPDATE user_sessions SET messages = ? WHERE id = ?",
            "is_home": "UPDATE user_sessions SET is_home = ? WHERE id = ?",
        }[column]
        await db.execute(sql, (stored, SID))
        await db.commit()
    caplog.set_level("WARNING", logger=async_db.__name__)
    assert await turn_checkpoints.merge_interrupted_turns() == []
    assert await rows() == []  # 讀不了的對話不再每次啟動重試
    records = [r for r in caplog.records if r.name == async_db.__name__]
    assert [r.getMessage() for r in records] == [
        "A turn checkpoint's conversation could not be read; dropped"
    ]
    assert records[0].exc_info is None
    assert _CONTENT_PIECE not in caplog.text


async def test_a_transient_read_error_keeps_the_checkpoint(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = await open_row()
    await async_db.session_service.mark_turn_began(SID, "assistant", token)
    await async_db.session_service.save_turn_progress(SID, "assistant", token, "partial", {})
    for error in (aiosqlite.OperationalError("database is locked"), OSError("disk")):
        monkeypatch.setattr(async_db, "_strict_session_row", AsyncMock(side_effect=error))
        assert await turn_checkpoints.merge_interrupted_turns() == []
        assert len(await rows()) == 1  # 下次啟動再試


async def test_merged_turn_counts_as_one_round(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    await start(chat, monkeypatch, Held([text("partial")]))
    await shut_down()
    restart(monkeypatch)
    await turn_checkpoints.merge_interrupted_turns()
    assert count_rounds_from_linear(TreeMessageManager.get_linear_path(await tree())) == 1


async def test_merge_never_trims_or_schedules_handover(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    await start(chat, monkeypatch, Held([text("partial")]))
    await shut_down()
    restart(monkeypatch)
    trim = AsyncMock()
    chat_trim = AsyncMock()
    monkeypatch.setattr(sliding_window_service, "check_and_trim", trim)
    monkeypatch.setattr(dispatcher_mod, "_maybe_trim_after_chat", chat_trim)
    assert len(await turn_checkpoints.merge_interrupted_turns()) == 1
    trim.assert_not_awaited()
    chat_trim.assert_not_awaited()


async def test_a_new_turn_clears_the_interrupted_notice(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    await start(chat, monkeypatch, Held([text("partial")]))
    await shut_down()
    buffer = restart(monkeypatch)
    await turn_checkpoints.merge_interrupted_turns()
    runs = await turn_checkpoints.interrupted_turns_for(OWNER)
    assert [run["session_id"] for run in runs] == [SID]
    messages = await tree()
    messages = TreeMessageManager.append_node(messages, "user", "go on", node_id="user-2")
    snapshot = await async_db.session_service.read_persistence_snapshot(SID, OWNER)
    saved = await async_db.session_service.conditional_save_session(
        SID, snapshot.revision, async_db.SessionChanges(messages=messages), OWNER
    )
    assert saved.status == "saved"
    held = Held([text("ok")], after=[])
    await start(buffer, monkeypatch, held, node="assistant-2", parent="user-2")
    assert await turn_checkpoints.interrupted_turns_for(OWNER) == []
    held.gate.set()
    await settled(buffer)


async def test_checkpoint_write_failure_does_not_break_the_turn(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = AsyncMock(side_effect=OSError("disk full"))
    for name in ("mark_began", "save_progress"):
        monkeypatch.setattr(turn_checkpoints_db, name, broken)
    held = Held([text("Hello"), tool_start("c1"), tool_result("c1")])
    await start(chat, monkeypatch, held)
    held.gate.set()
    await settled(chat)
    assert terminal_of(chat)["persistence"]["status"] == "saved"
    assert (await tree())["messages"]["assistant"]["content"] == "Hello done"
    assert broken.await_count >= 2


def _steps(*statuses: str) -> Iterator[dict[str, Any]]:
    for index, status in enumerate(statuses):
        yield {"id": f"c{index}", "tool": "exec", "args": {}, "status": status}


def test_interrupted_fields_mark_only_running_steps() -> None:
    fields = {"steps": list(_steps("success", "running", "error"))}
    marked = interrupted_node_fields(fields)
    assert [step.get("resultUnknown") for step in marked["steps"]] == [None, True, None]
    assert marked["generationFailed"] is True and marked["interrupted"] is True
    assert "resultUnknown" not in fields["steps"][1]  # 原本的不動
    assert step_counts(marked["steps"]) == (2, 1)
    assert step_counts("not a list") == (0, 0)


def test_a_step_still_waiting_for_approval_is_marked_not_run() -> None:
    """核准卡隨重開結束：畫面寫沒有執行（不是一張按不了的核准卡），工具紀錄也這樣寫."""
    pending, rejected, approved = _steps(*["awaiting_approval"] * 3)
    rejected["approval"] = {"decision": "rejected"}
    approved["approval"] = {"decision": "approved"}
    fields = {"steps": [pending, rejected, approved]}
    marked = interrupted_node_fields(fields)["steps"]
    assert [(s["status"], s.get("notRun"), s.get("resultUnknown")) for s in marked] == [
        ("awaiting_approval", True, None),
        ("awaiting_approval", True, None),
        # 已經核准、還沒看到開始：工具可能已經開始跑，和跑到一半的一樣標結果不明
        ("running", None, True),
    ]
    assert "notRun" not in pending and approved["status"] == "awaiting_approval"  # 原本的不動
    assert step_counts(fields["steps"]) == (0, 1)  # 合併前的原始步驟也照這個算
    assert step_counts(marked) == (0, 1)
