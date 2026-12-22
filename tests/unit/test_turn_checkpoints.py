"""回合存檔點（A1）：做到一半的一輪留得下來，Touka 重開時合併成標了被打斷的失敗回覆.

- 一輪開始時（``admit_ui_stream`` 的同一個交易）建一列；工具步驟的邊界、至少每 30 秒更新。
- 正常存檔、完成但沒存成、生成失敗、按停止、被取代都刪掉；關機（還在跑時被取消）留著。
- 重開時（新的 epoch、新的緩衝）合併：``generationFailed``＋``interrupted``，跑到一半的步驟標
  ``resultUnknown``；不寫進對話樹之前不算剪裁點，合併也不剪裁、不排交接。

全部離線：SQLite 只在測試沙盒，模型是假的產生器。
"""

from __future__ import annotations

import asyncio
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
from src.models.session_persistence import PersistedStreamAdmission, UiGenerationStopped
from src.services import dispatcher as dispatcher_mod
from src.services import stream_buffer_service as buffer_mod
from src.services import turn_checkpoints
from src.services.interjection_queue import interjection_delivered_event, interjection_queue
from src.services.sliding_window_service import sliding_window_service
from src.services.stream_buffer_service import StreamBufferService
from src.utils import async_db, task_utils, turn_checkpoints_db
from src.utils.history_manager import TreeMessageManager, count_rounds_from_linear
from src.utils.interrupted_turn import interrupted_node_fields, step_counts

from tests.support.session_db import empty_session_db as empty_session_db

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Iterator
    from pathlib import Path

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
    buffer = StreamBufferService()
    monkeypatch.setattr(dispatcher_mod, "stream_buffer_service", buffer)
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
        and task.get_name().startswith(("turn-checkpoint:", "ui-stream-pump:"))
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


@pytest.mark.parametrize("how", ["stop", "replace", "retire"])
async def test_stop_replace_and_retire_delete_the_row(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    stream_id = await start(chat, monkeypatch, Held([text("partial"), tool_start("c1")]))
    assert len(await rows()) == 1
    if how == "stop":
        await chat.cancel(SID, stream_id=stream_id)
    elif how == "replace":
        await chat.create(SID, identity=OWNER, admission=await admission("assistant-2"))
    else:
        assert chat.retire_persistent(SID, stream_id)
    await eventually_no_rows()


async def test_a_stop_while_the_turn_card_is_sent_deletes_the_row(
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


# --- 一輪結束 ---


async def test_completed_save_deletes_the_row_in_the_same_transaction(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(_db: Any) -> None:
        raise OSError

    monkeypatch.setattr(turn_checkpoints_db, "discard_with", lambda *_args: refuse)
    held = Held([text("Hello")])
    await start(chat, monkeypatch, held)
    held.gate.set()
    await settled(chat)
    assert terminal_of(chat)["persistence"]["status"] == "unknown"
    assert "assistant" not in (await tree())["messages"]  # 刪列失敗，樹也沒寫


@pytest.mark.parametrize("outcome", ["no_text", "refused", "unknown"])
async def test_completed_turn_that_was_not_saved_deletes_the_row(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    if outcome == "refused":
        save = AsyncMock(return_value=dispatcher_mod._reject_ui_save())
        monkeypatch.setattr(async_db.session_service, "conditional_save_session", save)
    elif outcome == "unknown":
        save = AsyncMock(return_value=dispatcher_mod._unknown_ui_save())
        monkeypatch.setattr(async_db.session_service, "conditional_save_session", save)
    frames = [] if outcome == "no_text" else [text("Hello")]
    held = Held(frames, after=[])
    await start(chat, monkeypatch, held)
    held.gate.set()
    await settled(chat)
    assert await rows() == []
    restart(monkeypatch)
    assert await turn_checkpoints.merge_interrupted_turns() == []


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
    assert await rows() == []


@pytest.mark.parametrize("how", ["orphan", "too_many_chunks"])
async def test_system_end_saves_the_failed_turn(
    chat: StreamBufferService, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    if how == "too_many_chunks":
        monkeypatch.setattr(buffer_mod, "STREAM_BUFFER_MAX_CHUNKS", 4)
        held = Held([text("a"), text("b"), text("c"), text("d"), text("e")])
        use(monkeypatch, held.gen)
        await dispatch(await request())
    else:
        await start(chat, monkeypatch, Held([text("partial"), tool_start("c1")]))
        chat._streams[SID].started_at -= buffer_mod.STREAM_ACTIVE_MAX_SECONDS + 1
        chat._sweep()
    state = await settled(chat)
    assert state["status"] == "error"
    assert terminal_of(chat)["persistence"]["status"] == "unknown"
    for _ in range(200):
        if "assistant" in (await tree())["messages"]:
            break
        await asyncio.sleep(0.01)
    node = (await tree())["messages"]["assistant"]
    assert node["generationFailed"] is True and "interrupted" not in node
    await eventually_no_rows()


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


async def test_newest_checkpoint_wins_on_a_shared_base(chat: StreamBufferService) -> None:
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
    ] == ["newer"]
    messages = (await tree())["messages"]
    assert "newer" in messages and "older" not in messages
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
