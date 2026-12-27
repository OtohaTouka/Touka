"""完整紀錄（ADR-0382）：截短之前的工具結果、思考與子代理全文，每條路都存、內容一樣.

- 網頁、舊串流、心跳、社群機器人收到同一串事件，存下的完整紀錄相同；節點上的縮短版照舊。
- 無痕、沒有對話、不能寫回的不記；寫不進去時這一輪照常，那則回覆標「可能沒有存齊」。
- 刪一則標成移除、回來就清掉；剪裁不標；刪整段、重置、解除綁定時一起刪。
- 還原：舊備份沒有這張表、同名但形狀不對的表，都不讓還原失敗。

全部離線：SQLite 只在測試沙盒，模型是假的事件。
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import threading
import time
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from src.adapters.schemas import OpenAIChatRequest, OpenAIMessage
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.session_persistence import PersistedStreamAdmission, SavedResult, SessionChanges
from src.models.sns import SNSIncomingEvent
from src.models.souls import SoulConfig
from src.routers import heartbeat
from src.routers import proxy as proxy_router
from src.services import dispatcher as dispatcher_mod
from src.services import sns_gateway as sns_mod
from src.services import turn_records
from src.services.gdpr_export_service import EXPORT_EXCLUDED
from src.services.soul_service import SoulService
from src.services.stream_buffer_service import StreamBufferService
from src.services.subagent_runs import abandon_run, finish_run, open_run
from src.tools import subagent_tools
from src.utils import async_db, turn_records_db
from src.utils.agent_spellings import LEGACY_SOUL_PREFIX
from src.utils.async_db import SessionSnapshot, session_service
from src.utils.history_manager import TreeMessageManager
from src.utils.sse import sse_line
from src.utils.task_utils import cancel_all_background_tasks
from src.utils.time_utils import get_current_epoch_ms
from src.utils.tool_events import (
    tool_error_event,
    tool_start_event,
    tool_stream_event,
)
from src.utils.tool_step_collector import MAX_STORED_RESULT_CHARS, MAX_STORED_STEPS
from src.utils.turn_notices import NOTICE_RECORD_NOT_KEPT
from src.utils.turn_record_body import sent_files

from tests.support.session_db import empty_session_db as empty_session_db

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

OWNER = AgentIdentity.for_role(agent_id="records-owner", role="normal", is_human=True)
SOUL = AgentIdentity.for_role(agent_id="RecordSoul", role="Owner")
SID = "talk"
TREE = {
    "messages": {"user": {"id": "user", "role": "user", "content": "hi", "parentId": None}},
    "currentId": "user",
}
# 一則一則找靠第一個，啟動清除找標成移除的靠第二個
INDEXES = {"idx_turn_records_node", "idx_turn_records_removed"}
LONG = "開頭" + "資料" * MAX_STORED_RESULT_CHARS + "結尾"


def thinking(text: str) -> str:
    return sse_line({"choices": [{"delta": {"reasoning_content": text}}]})


def said(text: str) -> str:
    return sse_line({"choices": [{"delta": {"content": text}}]})


def start(call_id: str, args: dict[str, Any] | None = None) -> str:
    return sse_line(tool_start_event(call_id=call_id, tool="exec", args=args or {"cmd": "ls"}))


def result(call_id: str, text: str) -> str:
    return sse_line({"type": "tool_result", "id": call_id, "status": "success", "result": text})


CHUNKS = (
    thinking("先想"),
    thinking("一下"),
    start("c1", {"cmd": "寫" * 900}),
    result("c1", LONG),
    thinking("再想"),
    said("做完了"),
)
KEPT = [
    ("thinking", None, None, {"text": "先想一下"}),
    ("step", "c1", "exec",
     {"args": {"cmd": "寫" * 900}, "status": "success", "result": LONG}),
    ("thinking", None, None, {"text": "再想"}),
]  # fmt: skip


async def frames(*chunks: str) -> AsyncIterator[str]:
    for chunk in chunks:
        yield chunk


async def rows() -> list[dict[str, Any]]:
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT * FROM turn_records ORDER BY id")
        return [dict(row) for row in await cursor.fetchall()]


def content(row: dict[str, Any]) -> dict[str, Any]:
    raw = zlib.decompress(row["body"])
    assert len(raw) == row["size"]
    return json.loads(raw)


def shown(records: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    return [(row["kind"], row["call_id"], row["name"], content(row)) for row in records]


async def tree(sid: str = SID) -> dict[str, Any]:
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT messages FROM user_sessions WHERE id = ?", (sid,))
        return json.loads((await cursor.fetchone())["messages"])


async def last_reply(sid: str = SID) -> dict[str, Any]:
    stored = await tree(sid)
    node = stored["messages"][stored["currentId"]]
    assert node["role"] == "assistant"
    return node


async def seed(sid: str = SID, *, identity: AgentIdentity | None = None) -> None:
    assert await session_service.upsert_session(
        sid, "T", copy.deepcopy(TREE), identity, owner_user_id=OWNER.agent_id
    )


@pytest.fixture
async def talk(
    empty_session_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> StreamBufferService:
    monkeypatch.setattr(async_db, "get_restore_pending_path", lambda: tmp_path / "restore-mark")
    monkeypatch.setattr(turn_records, "get_db_path", lambda: empty_session_db)
    monkeypatch.setattr(dispatcher_mod, "_maybe_trim_after_chat", AsyncMock())
    monkeypatch.setattr(dispatcher_mod, "record_working_brain", MagicMock())
    buffer = StreamBufferService()
    monkeypatch.setattr(dispatcher_mod, "stream_buffer_service", buffer)
    return buffer


# --- 四條路 ---


async def admission(node: str = "assistant") -> PersistedStreamAdmission:
    snapshot = await session_service.read_persistence_snapshot(SID, OWNER)
    return PersistedStreamAdmission(
        mode="persistent", revision=snapshot.revision, user_parent_id="user",
        assistant_node_id=node,
    )  # fmt: skip


async def web(
    buffer: StreamBufferService, *chunks: str, sent: str = "hi", ctx: Any = None
) -> list[dict[str, Any]]:
    """照網頁那條路：聊天端點核對過、開始記，producer 抽乾串流；回送到畫面的事件."""
    ctx = ctx if ctx is not None else PipelineContext()
    admitted = await admission()
    request = SimpleNamespace(
        ui_persistence=admitted, session_id=SID, model="m",
        messages=[OpenAIMessage(role="user", content=sent)],
    )  # fmt: skip
    await proxy_router._authorize_ui_persistence(request, ctx, OWNER)
    ctx.update({
        "resumable_stream": True, "ui_authorized": True, "ui_requester": OWNER,
        "human_principal_id": OWNER.agent_id, "session_id": SID,
    })  # fmt: skip

    async def generator(*_args: Any, **_kwargs: Any) -> AsyncIterator[str]:
        return frames(*chunks)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(dispatcher_mod, "get_stream_generator", generator)
        chat = OpenAIChatRequest(
            model="m", messages=[{"role": "user", "content": sent}], stream=True,
            session_id=SID, ui_persistence=admitted,
        )  # fmt: skip
        await dispatcher_mod.dispatch_request("m", chat, OWNER, "r", 0.0, ctx)
        entry = buffer._streams[SID]
        assert entry.task is not None
        await asyncio.wait_for(entry.task, timeout=10)
    return [json.loads(chunk[6:]) for chunk in entry.chunks if '"type"' in chunk]


async def by_web(buffer: StreamBufferService, monkeypatch: pytest.MonkeyPatch) -> str:
    await seed()
    await web(buffer, *CHUNKS)
    assert (await last_reply())["id"] == "assistant"
    return SID


async def by_old_stream(buffer: StreamBufferService, monkeypatch: pytest.MonkeyPatch) -> str:
    await seed()
    await buffer.create(SID)
    ctx: dict[str, Any] = {}
    await dispatcher_mod._pump_stream_to_buffer(frames(*CHUNKS), SID, "m", OWNER, context=ctx)
    assert turn_records.records_for_run(ctx, "c1")
    return SID


async def by_heartbeat(buffer: StreamBufferService, monkeypatch: pytest.MonkeyPatch) -> str:
    await seed()

    async def dispatch(*, context: Any, **_kwargs: Any) -> Any:
        assert turn_records.records_for_run(context, "c1")  # 它派的子代理也找得到
        return MagicMock(body_iterator=frames(*CHUNKS))

    async def save(sid: str, _rev: str, changes: Any, _identity: Any) -> SavedResult:
        await session_service.upsert_session(sid, "T", changes.messages)
        return SavedResult(status="saved", representation="full", revision="next")

    session = {"id": SID, "title": "T", "messages": copy.deepcopy(TREE)}
    soul = object.__new__(SoulService)
    soul.get_soul_data = lambda _identity: ("靈魂", SoulConfig().model_dump())
    fake = MagicMock(
        read_execution_snapshot=AsyncMock(return_value=SessionSnapshot(session, "rev")),
        conditional_save_session=save,
    )
    monkeypatch.setattr(heartbeat, "session_service", fake)
    monkeypatch.setattr(heartbeat, "dispatch_request", dispatch)
    monkeypatch.setattr(heartbeat, "autonomy_service", MagicMock())
    monkeypatch.setattr(heartbeat, "rhythm_service", MagicMock())
    monkeypatch.setattr(heartbeat, "soul_service", soul)
    await heartbeat._execute_single_pulse(
        SID, SOUL, "claude-sonnet-4-6", PipelineContext(), 1, 0.0, ""
    )
    return SID


async def answer_on_sns(monkeypatch: pytest.MonkeyPatch, content: str = "嗨") -> list[Any]:
    """一則社群訊息走完；回送模型時，它派的子代理找得到的紀錄."""
    found: list[Any] = []

    async def proxy(_request: Any, ctx: Any, **_kwargs: Any) -> Any:
        found.append(turn_records.records_for_run(ctx, "c1"))
        return MagicMock(body_iterator=frames(*CHUNKS))

    append = async_db.SessionService.append_message_to_session

    async def as_owner(*args: Any, identity: Any = None, **kwargs: Any) -> bool:
        return await append(*args, **kwargs)

    fake = MagicMock(
        open_channel_session=AsyncMock(return_value=SID),
        append_message_to_session=as_owner,
        read_execution_snapshot=AsyncMock(),
    )
    monkeypatch.setattr(sns_mod, "session_service", fake)
    monkeypatch.setattr(sns_mod, "process_proxy_request", proxy)
    monkeypatch.setattr(sns_mod.identity_service, "get_identity", lambda _value: SOUL)
    monkeypatch.setattr(
        sns_mod.agent_service, "identify_agent",
        lambda value: {"agent_id": value, "is_toukasoul": True},
    )  # fmt: skip
    adapter = MagicMock(
        agent_id=SOUL.agent_id, show_typing=AsyncMock(), send_message=AsyncMock(), retired=False
    )
    event = SNSIncomingEvent(platform="telegram", sender_id="u", channel_id="c", content=content)
    await sns_mod.SNSGatewayService().on_event(adapter, event)
    return found


async def by_sns(buffer: StreamBufferService, monkeypatch: pytest.MonkeyPatch) -> str:
    await seed()
    assert all(await answer_on_sns(monkeypatch))
    return SID


@pytest.mark.parametrize("path", [by_web, by_old_stream, by_heartbeat, by_sns])
async def test_every_path_keeps_the_same_full_record(
    talk: StreamBufferService, monkeypatch: pytest.MonkeyPatch, path: Any
) -> None:
    sid = await path(talk, monkeypatch)
    kept = await rows()
    assert shown(kept) == KEPT
    reply = await last_reply(sid)
    assert {(row["session_id"], row["node_id"], row["run_id"]) for row in kept} == {
        (sid, reply["id"], None)
    }
    # 節點上的縮短版照舊、沒有多出提示
    assert reply["content"] == "做完了" and len(reply["steps"][0]["result"]) < len(LONG)
    assert "notices" not in reply


@pytest.mark.parametrize("path", [by_web, by_old_stream, by_heartbeat, by_sns])
async def test_every_path_says_when_the_record_could_not_be_kept(
    talk: StreamBufferService,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    path: Any,
) -> None:
    broken = AsyncMock(side_effect=OSError("SECRET-WORDS"))
    monkeypatch.setattr(turn_records.turn_records_db, "add", broken)
    reply = await last_reply(await path(talk, monkeypatch))
    assert reply["content"] == "做完了" and reply["steps"]
    assert [notice["kind"] for notice in reply["notices"]] == [NOTICE_RECORD_NOT_KEPT]
    assert "A full record may be incomplete (OSError)" in caplog.text
    assert "SECRET-WORDS" not in caplog.text


async def test_steps_the_reply_dropped_are_still_in_the_full_record(
    talk: StreamBufferService,
) -> None:
    await seed()
    many = MAX_STORED_STEPS + 10
    await web(talk, *(c for i in range(many) for c in (start(f"c{i}"), result(f"c{i}", str(i)))))
    assert len((await last_reply())["steps"]) == MAX_STORED_STEPS
    assert [content(row)["result"] for row in await rows()] == [str(i) for i in range(many)]


async def test_errors_unfinished_steps_and_results_without_a_start(
    talk: StreamBufferService,
) -> None:
    await seed()
    before = get_current_epoch_ms()
    await web(
        talk, start("bad"), sse_line(tool_error_event(call_id="bad", message="壞了")),
        thinking("想做"), result("blocked", "不准"),
        start("cut"), sse_line(tool_stream_event(call_id="cut", chunk="印到")),
        sse_line(tool_stream_event(call_id="cut", chunk="一半")),
    )  # fmt: skip
    kept = await rows()
    assert all(before <= row["created_at_ms"] <= get_current_epoch_ms() for row in kept)
    assert [(row["call_id"], content(row)) for row in kept] == [
        ("bad", {"args": {"cmd": "ls"}, "status": "error", "result": "壞了"}),
        (None, {"text": "想做"}),
        ("blocked", {"status": "success", "result": "不准"}),
        ("cut", {"args": {"cmd": "ls"}, "status": "unfinished", "result": "印到一半"}),
    ]


def approval(call_id: str) -> str:
    return sse_line({
        "type": "tool_approval_request", "id": f"card-{call_id}", "call_id": call_id,
        "tool": "exec", "args": {"cmd": "預覽"},
    })  # fmt: skip


async def test_an_approved_step_keeps_its_full_arguments_and_a_refused_one_the_preview(
    talk: StreamBufferService,
) -> None:
    await seed()
    await web(
        talk, approval("yes"), start("yes"), result("yes", "好"),
        approval("no"), result("no", "拒"),
        start("late"), approval("late"), result("late", "好"),
    )  # fmt: skip
    assert [(row["call_id"], row["name"], content(row)["args"]["cmd"]) for row in await rows()] == [
        ("yes", "exec", "ls"), ("no", "exec", "預覽"), ("late", "exec", "ls")
    ]  # fmt: skip


async def test_what_it_thought_is_stored_before_a_long_tool_ends(talk: StreamBufferService) -> None:
    await seed()
    recorder = turn_records.start_records({}, SID, "assistant")
    assert recorder is not None
    recorder.feed({"choices": [{"delta": {"reasoning_content": "先想"}}]})
    recorder.feed(tool_start_event(call_id="c1", tool="exec", args={}))
    await asyncio.sleep(0)
    await cancel_all_background_tasks()  # 工具還在跑，Touka 就停了
    assert [content(row) for row in await rows()] == [{"text": "先想"}]


@pytest.mark.parametrize("broken", [False, True])
async def test_a_failed_turn_keeps_its_record_and_says_when_it_could_not(
    talk: StreamBufferService, monkeypatch: pytest.MonkeyPatch, broken: bool
) -> None:
    await seed()
    if broken:
        monkeypatch.setattr(turn_records.turn_records_db, "add", AsyncMock(side_effect=OSError))

    async def fails() -> AsyncIterator[str]:
        yield start("c1")
        yield result("c1", "做過的")
        raise RuntimeError

    admitted = await admission()
    entry = await talk.create(SID, identity=OWNER, admission=admitted)
    recorder = turn_records.start_records({}, SID, "assistant")
    await dispatcher_mod._pump_ui_stream(
        fails(), SID, entry.stream_id, "m", OWNER, admitted, records=recorder
    )
    reply = await last_reply()
    assert reply["generationFailed"] is True
    assert [row["call_id"] for row in await rows()] == ([] if broken else ["c1"])
    kinds = [notice["kind"] for notice in reply.get("notices", [])]
    assert (NOTICE_RECORD_NOT_KEPT in kinds) is broken


async def test_an_old_stream_that_breaks_hands_over_the_step_it_was_in(
    talk: StreamBufferService,
) -> None:
    await seed()
    await talk.create(SID)

    async def fails() -> AsyncIterator[str]:
        yield start("c1")
        raise RuntimeError

    ctx: dict[str, Any] = {}
    await dispatcher_mod._pump_stream_to_buffer(fails(), SID, "m", OWNER, context=ctx)
    await ctx[turn_records.TURN_RECORDS_KEY]._shelf.settle()
    assert [(row["call_id"], content(row)["status"]) for row in await rows()] == [
        ("c1", "unfinished")
    ]


async def test_a_cancelled_turn_still_hands_over_what_it_did(talk: StreamBufferService) -> None:
    await seed()
    fed, admitted = asyncio.Event(), await admission()

    async def cut_off() -> AsyncIterator[str]:
        yield thinking("想到一半")
        yield start("c1")
        fed.set()
        await asyncio.Event().wait()

    recorder = turn_records.start_records({}, SID, "assistant")
    entry = await talk.create(SID, identity=OWNER, admission=admitted)
    pump = asyncio.create_task(dispatcher_mod._pump_ui_stream(
        cut_off(), SID, entry.stream_id, "m", OWNER, admitted, records=recorder,
    ))  # fmt: skip
    await asyncio.wait_for(fed.wait(), 5)
    pump.cancel()
    await asyncio.wait([pump])
    assert recorder is not None
    await recorder._shelf.settle()  # 只等寫完，不幫它交：要交的，取消時就該交了
    assert [(row["kind"], content(row).get("status")) for row in await rows()] == [
        ("thinking", None), ("step", "unfinished")
    ]  # fmt: skip


async def test_a_background_sub_agent_does_not_hold_up_the_reply(
    talk: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """收尾只等到目前為止的；背景子代理之後做的照樣記."""
    await seed()
    ctx: dict[str, Any] = {}
    parent = turn_records.start_records(ctx, SID, "assistant")
    child = turn_records.records_for_run(ctx, "call-1")
    assert parent is not None and child is not None
    monkeypatch.setattr(turn_records, "SETTLE_SECONDS", 2)
    done = asyncio.Event()

    async def keep_working() -> None:
        while not done.is_set():
            child.feed(json.loads(result("c1", "x")[6:]))
            await asyncio.sleep(0.001)

    work = asyncio.create_task(keep_working())
    await asyncio.sleep(0.02)
    assert await parent.close() is None
    before = len(await rows())
    await asyncio.sleep(0.1)
    done.set()
    await work
    assert await parent.close() is None
    assert len(await rows()) > before > 0


async def test_nothing_is_kept_without_a_conversation_or_in_incognito(
    talk: StreamBufferService,
) -> None:
    await seed()
    for ctx, sid in (({"incognito": True}, SID), ({}, None), ({}, "")):
        assert turn_records.start_records(ctx, sid, "assistant") is None
        assert ctx[turn_records.TURN_RECORDS_KEY] is None  # 前一則的也不留給子代理
    for who, kwargs in ((OWNER, {"incognito": True}), (OWNER, {"persist": False}), (None, {})):
        await talk.create(SID)  # 收尾過的串流不再收事件，每次開新的
        await dispatcher_mod._pump_stream_to_buffer(
            frames(*CHUNKS), SID, "m", who, context={}, **kwargs
        )
    assert await rows() == []


async def test_a_social_group_chat_is_not_kept(
    talk: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed()
    monkeypatch.setattr(sns_mod, "load_whitelist", lambda: {"小安": "OtherSoul"})
    assert await answer_on_sns(monkeypatch, "@小安 你好") == [None]
    assert await rows() == []


# --- 子代理 ---


async def test_a_sub_agent_is_kept_under_the_reply_that_sent_it(talk: StreamBufferService) -> None:
    await seed()
    ctx: dict[str, Any] = {}
    parent = turn_records.start_records(ctx, SID, "assistant")
    assert parent is not None
    kwargs = {"parent_agent_id": "A", "label": "x", "incognito": False, "requester": None}
    done = open_run(SID, "call-1", records=turn_records.records_for_run(ctx, "call-1"), **kwargs)
    cut = open_run(SID, "call-2", records=turn_records.records_for_run(ctx, "call-2"), **kwargs)
    assert done is not None and cut is not None
    for chunk in CHUNKS:
        done.steps.feed_sse(chunk)
    cut.steps.feed_sse(start("c9"))
    await finish_run(done, "done", LONG)
    abandon_run(cut)
    assert await parent.close() is None
    kept = await rows()
    assert {row["node_id"] for row in kept} == {"assistant"}
    assert shown([r for r in kept if r["run_id"] == "call-1"]) == [
        *KEPT, ("report", None, None, {"text": LONG})
    ]  # fmt: skip
    assert shown([r for r in kept if r["run_id"] == "call-2"]) == [
        ("step", "c9", "exec", {"args": {"cmd": "ls"}, "status": "unfinished", "result": None})
    ]
    assert turn_records.records_for_run(ctx, None) is None
    assert turn_records.records_for_run({}, "call-1") is None


async def test_a_sub_agent_replaced_by_a_new_one_still_leaves_its_report(
    talk: StreamBufferService,
) -> None:
    await seed()
    ctx: dict[str, Any] = {}
    parent = turn_records.start_records(ctx, SID, "assistant")
    assert parent is not None
    kwargs = {"parent_agent_id": "A", "label": "x", "incognito": False, "requester": None}
    old, new = (
        open_run(SID, "call-1", records=turn_records.records_for_run(ctx, "call-1"), **kwargs)
        for _ in range(2)
    )
    await finish_run(old, "done", "舊的")
    await finish_run(new, "done", "新的")
    assert await parent.close() is None
    assert [content(row) for row in await rows()] == [{"text": "舊的"}, {"text": "新的"}]


async def test_the_dispatch_tool_hands_its_own_step_number_over(
    talk: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed()
    ctx = PipelineContext(session_id=SID)
    parent = turn_records.start_records(ctx, SID, "assistant")
    assert parent is not None

    async def run(*, steps: Any, **_kwargs: Any) -> str:
        steps.feed_sse(result("inner", "做的事"))
        return "說的話"

    monkeypatch.setattr(subagent_tools, "_run_subagent", run)
    await subagent_tools._dispatch_and_wait(
        goal="g", identity=SOUL, request_id="r", base_ctx=ctx, model=None, task_id="t",
        read_only=False, call_id="call-7",
    )  # fmt: skip
    assert await parent.close() is None
    assert [(row["run_id"], row["kind"]) for row in await rows()] == [
        ("call-7", "step"), ("call-7", "report")
    ]  # fmt: skip


# --- @檔案 ---


FILE = "\n\n[Attached file: docs/a.md]\n第一行\n[End of file: docs/a.md]\n"


def asks(text: str) -> list[OpenAIMessage]:
    """請求裡的訊息：前面的回合，和這一輪他送的."""
    earlier = [("user", "以前" + FILE), ("assistant", "好")]
    return [OpenAIMessage(role=role, content=said) for role, said in [*earlier, ("user", text)]]


async def test_the_mentioned_file_is_kept_once_on_the_message_that_sent_it(
    talk: StreamBufferService,
) -> None:
    await seed()
    await web(talk, said("好"), sent="hi" + FILE)
    kept = await rows()
    assert [(row["node_id"], row["kind"], content(row)) for row in kept] == [
        ("user", "file", {"text": FILE})
    ]
    # 重新產生時，和上一次一樣的檔不再存一份；改回以前的樣子要存，最後一份才是最後一次給的
    for text, count in ((FILE, 1), (FILE + "改過", 2), (FILE, 3), (FILE, 3)):
        recorder = turn_records.start_records({}, SID, "again")
        assert recorder is not None
        recorder.keep_sent_files("user", {"messages": TREE}, asks("hi" + text))
        recorder.feed({"type": "x"})
        assert await recorder.close() is None
        assert len(await rows()) == count


async def test_the_same_file_is_kept_for_every_message_that_sent_it(
    talk: StreamBufferService,
) -> None:
    await seed()
    await seed("other")
    session = {"messages": {"messages": {node: {"role": "user"} for node in ("user", "later")}}}
    sent_in = [(SID, "user"), (SID, "later"), ("other", "user")]
    for sid, node in sent_in:
        recorder = turn_records.start_records({}, sid, "again")
        assert recorder is not None
        recorder.keep_sent_files(node, session, asks(FILE))
        recorder.feed({"type": "x"})
        assert await recorder.close() is None
    assert [(row["session_id"], row["node_id"]) for row in await rows()] == sent_in


async def test_a_file_kept_before_does_not_hide_what_comes_behind_it(
    talk: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """那一批只有一個存過的檔、一筆都沒寫：不可以看成對話不在、把後面的放掉."""
    await seed()
    await web(talk, said("好"), sent="hi" + FILE)
    monkeypatch.setattr(turn_records, "WRITE_EVERY_MS", 0)
    recorder = turn_records.start_records({}, SID, "again")
    assert recorder is not None
    recorder.keep_sent_files("user", {"messages": TREE}, asks("hi" + FILE))
    recorder.feed(json.loads(result("c1", "後面的")[6:]))
    assert await recorder.close() is None
    assert [(row["node_id"], row["kind"]) for row in await rows()] == [
        ("user", "file"), ("again", "step")
    ]  # fmt: skip


async def test_a_file_is_only_kept_once_the_turn_really_starts(talk: StreamBufferService) -> None:
    await seed()
    recorder = turn_records.start_records({}, SID, "assistant")
    assert recorder is not None
    recorder.keep_sent_files("user", {"messages": TREE}, asks("hi" + FILE))
    assert await recorder.close() is None
    assert await rows() == []


@pytest.mark.parametrize("node", [None, {}, {"role": "assistant", "content": "hi"}])
async def test_only_a_message_from_the_person_has_files(
    talk: StreamBufferService, node: dict[str, Any] | None
) -> None:
    await seed()
    recorder = turn_records.start_records({}, SID, "assistant")
    assert recorder is not None
    recorder.keep_sent_files("user", {"messages": {"messages": {"user": node}}}, asks("hi" + FILE))
    recorder.feed({"type": "x"})
    assert await recorder.close() is None
    assert await rows() == []


async def test_a_message_it_cannot_make_sense_of_never_stops_the_turn(
    talk: StreamBufferService,
) -> None:
    odd = copy.deepcopy(TREE)
    odd["messages"]["user"]["attachment"] = "not an attachment"
    assert await session_service.upsert_session(SID, "T", odd, owner_user_id=OWNER.agent_id)
    await web(talk, said("好"), sent="hi" + FILE)
    reply = await last_reply()
    assert reply["content"] == "好"
    assert [notice["kind"] for notice in reply["notices"]] == [NOTICE_RECORD_NOT_KEPT]


async def test_the_file_belongs_to_the_place_in_the_tree_not_to_the_id_written_inside(
    talk: StreamBufferService,
) -> None:
    odd = copy.deepcopy(TREE)
    odd["messages"]["user"]["id"] = "elsewhere"
    assert await session_service.upsert_session(SID, "T", odd, owner_user_id=OWNER.agent_id)
    await web(talk, said("好"), sent="hi" + FILE)
    assert [row["node_id"] for row in await rows()] == ["user"]


UPLOAD = "\n\n[Uploaded file: b.pdf (saved at: x/b.pdf in your own vault).]\n"
NOTE = "\n\n[Attached file: n.txt]\n附件\n[End of file: n.txt]\n"
QUOTING = f"前{FILE}後"  # 上傳的檔，內容裡自己就有標記
NOTE_QUOTING = f"\n\n[Attached file: n.txt]\n{QUOTING}\n[End of file: n.txt]\n"


@pytest.mark.parametrize(
    ("sent", "node", "kept"),
    [
        ("hi", {"content": "hi"}, ""),
        ("hi" + FILE, {"content": "hi"}, FILE),
        ("hi" + FILE + NOTE, {"content": "hi", "attachment": {"text": "附件"}}, FILE),
        ("hi" + NOTE, {"content": "hi", "attachment": {"type": "text", "text": "附件"}}, ""),
        ("hi" + NOTE_QUOTING, {"content": "hi", "attachment": {"text": QUOTING}}, ""),
        ("hi" + FILE + NOTE_QUOTING, {"content": "hi", "attachment": {"text": QUOTING}}, FILE),
        # 送來的和存下的不一樣：找不到上傳的內容時，照最後一個標記分
        ("hi" + FILE + NOTE, {"content": "hi", "attachment": {"text": "改過"}}, FILE),
        # 附了一個空的檔：網頁不接上去，最後一個標記是 @檔案 的
        ("hi" + FILE, {"content": "hi", "attachment": {"type": "text", "text": ""}}, FILE),
        ("hi" + FILE + UPLOAD, {"content": "hi", "attachment": {"relpath": "x/b.pdf"}}, FILE),
        ("hi", {"content": "hi", "attachment": {"relpath": "x/b.pdf"}}, ""),
        ("hi" + FILE, {"content": "hi", "attachment": {"relpath": "x/b.pdf"}}, FILE),
        ("他貼的" + FILE, {"content": "他貼的" + FILE}, ""),  # 標記是他自己打的
        ("他貼的" + FILE + NOTE, {"content": "他貼的" + FILE}, NOTE),
        ("改過 hi" + FILE, {"content": "hi"}, FILE),  # 對不上開頭：從第一個標記算起
        ("hi ", {"content": "hi"}, ""),  # 多出來的不是附上的檔
        (
            json.dumps([{"type": "text", "text": "hi" + FILE},
                        {"type": "image_url", "image_url": {"url": "data:x"}}]),
            {"content": "hi", "attachment": {"type": "image"}},
            FILE,
        ),
        (None, {"content": "hi"}, ""),
    ],
)  # fmt: skip
def test_only_what_the_person_did_not_type_counts_as_a_file(
    sent: Any, node: dict[str, Any], kept: str
) -> None:
    assert sent_files(sent, node) == kept


def test_the_marker_is_the_one_the_page_writes() -> None:
    page = Path(__file__).resolve().parents[2] / "ToukaChat/src/lib/chat/uploadClassify.ts"
    source = page.read_text(encoding="utf-8")
    assert re.search(r"return `\\n\\n\[Attached file: \$\{safe\}\]\\n", source)
    assert re.search(r"\\n\$\{text\}\\n\[End of file: ", source)
    assert re.search(r"`\\n\\n\[Uploaded file: \$\{safe\}", source)


# --- 沒寫成 ---


async def test_a_failed_write_never_stops_the_turn_and_is_said(
    talk: StreamBufferService, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    await seed()
    monkeypatch.setattr(
        turn_records.turn_records_db, "add", AsyncMock(side_effect=RuntimeError("SECRET-WORDS"))
    )
    events = await web(talk, *CHUNKS)
    reply = await last_reply()
    assert reply["content"] == "做完了" and reply["steps"]
    assert [notice["kind"] for notice in reply["notices"]] == [NOTICE_RECORD_NOT_KEPT]
    assert [e["kind"] for e in events if e.get("type") == "turn_notice"] == [NOTICE_RECORD_NOT_KEPT]
    assert "SECRET-WORDS" not in caplog.text


async def test_a_recorder_that_breaks_never_stops_the_turn_or_its_sub_agents(
    talk: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """背景工作開不起來時，收事件與收尾都不往外丟：回覆照存、被取消的子代理照常收尾."""
    await seed()

    def broken(work: Any, _name: str) -> None:
        work.close()
        raise RuntimeError

    monkeypatch.setattr(turn_records, "spawn_logged", broken)
    ctx = PipelineContext()
    await web(talk, *CHUNKS, ctx=ctx)
    reply = await last_reply()
    assert reply["content"] == "做完了"
    assert [notice["kind"] for notice in reply["notices"]] == [NOTICE_RECORD_NOT_KEPT]
    kwargs = {"parent_agent_id": "A", "label": "x", "incognito": False, "requester": None}
    child = open_run(SID, "call-1", records=turn_records.records_for_run(ctx, "call-1"), **kwargs)
    assert child is not None
    child.steps.feed_sse(start("c9"))
    abandon_run(child)
    assert child.record is not None and child.record.outcome == "cancelled"


async def test_one_bad_record_does_not_take_the_others_with_it(
    talk: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed()
    pack = turn_records.pack

    def picky(fields: dict[str, Any]) -> tuple[bytes, int, bool]:
        if fields.get("result") == "bad":
            raise RecursionError
        return pack(fields)

    monkeypatch.setattr(turn_records, "pack", picky)
    recorder = turn_records.start_records({}, SID, "assistant")
    assert recorder is not None
    for call_id, said in (("c1", "good"), ("c2", "bad"), ("c3", "good")):  # 中間不讓出：同一批
        recorder.feed(json.loads(result(call_id, said)[6:]))
    notice = await recorder.close()
    assert [row["call_id"] for row in await rows()] == ["c1", "c3"]
    assert notice is not None and notice["kind"] == NOTICE_RECORD_NOT_KEPT


async def written(count: int) -> list[dict[str, Any]]:
    """等背景寫到這麼多筆（最多 5 秒）."""
    for _ in range(500):
        if len(kept := await rows()) >= count:
            return kept
        await asyncio.sleep(0.01)
    return await rows()


async def test_a_stuck_database_does_not_hold_the_reply_and_nothing_is_dropped(
    talk: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """等太久就先存回覆、標出來；卡住的那批、排隊的、之後才交來的（子代理的報告）都還是寫進去."""
    await seed()
    monkeypatch.setattr(turn_records, "SETTLE_SECONDS", 0.05)
    add, open_again = turn_records_db.add, asyncio.Event()

    async def stuck(*args: Any) -> bool:
        await open_again.wait()
        return await add(*args)

    monkeypatch.setattr(turn_records.turn_records_db, "add", stuck)
    ctx = PipelineContext()
    await web(talk, *CHUNKS, ctx=ctx)
    assert (await last_reply())["notices"][0]["kind"] == NOTICE_RECORD_NOT_KEPT
    assert await rows() == []
    child = turn_records.records_for_run(ctx, "call-1")
    assert child is not None
    child.seal(report="晚交的報告")
    open_again.set()
    assert [row["kind"] for row in await written(4)] == ["thinking", "step", "thinking", "report"]


async def test_a_slow_record_does_not_hold_back_the_ones_before_it(
    talk: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed()
    pack, go_on = turn_records.pack, threading.Event()

    def slow(fields: dict[str, Any]) -> tuple[bytes, int, bool]:
        if fields.get("result") == "slow":
            go_on.wait(5)
        return pack(fields)

    monkeypatch.setattr(turn_records, "pack", slow)
    monkeypatch.setattr(turn_records, "WRITE_EVERY_MS", 0)
    recorder = turn_records.start_records({}, SID, "assistant")
    assert recorder is not None
    for call_id, said in (("c1", "quick"), ("c2", "slow"), ("c3", "quick")):  # 同一批
        recorder.feed(json.loads(result(call_id, said)[6:]))
    before = [row["call_id"] for row in await written(1)]
    go_on.set()
    assert await recorder.close() is None
    assert (before, [row["call_id"] for row in await rows()]) == (["c1"], ["c1", "c2", "c3"])


async def test_many_replies_at_once_only_use_their_own_few_threads(
    talk: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """遮金鑰與壓縮不在事件迴圈上，也不佔用整個 Touka 共用的執行緒."""
    await seed()
    pack, used = turn_records.pack, set()

    def watched(fields: dict[str, Any]) -> tuple[bytes, int, bool]:
        used.add(threading.current_thread().name)
        time.sleep(0.02)
        return pack(fields)

    monkeypatch.setattr(turn_records, "pack", watched)
    recorders = [turn_records.start_records({}, SID, f"reply-{n}") for n in range(12)]
    for recorder in recorders:
        assert recorder is not None
        recorder.feed(json.loads(result("c1", "x")[6:]))
    assert [await recorder.close() for recorder in recorders if recorder] == [None] * 12
    assert len(await rows()) == 12
    assert len(used) <= turn_records.PACK_WORKERS
    assert all(name.startswith("turn-records") for name in used)


async def test_a_big_record_does_not_make_another_reply_wait(
    talk: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed()
    pack, go_on = turn_records.pack, threading.Event()

    def slow(fields: dict[str, Any]) -> tuple[bytes, int, bool]:
        if fields.get("result") == "big":
            go_on.wait(5)
        return pack(fields)

    monkeypatch.setattr(turn_records, "pack", slow)
    big, small = (turn_records.start_records({}, SID, node) for node in ("big", "small"))
    assert big is not None and small is not None
    big.feed(json.loads(result("c1", "big")[6:]))
    await asyncio.sleep(0.05)
    small.feed(json.loads(result("c1", "small")[6:]))
    assert await small.close() is None
    before = [row["node_id"] for row in await rows()]
    go_on.set()
    assert await big.close() is None
    assert (before, [row["node_id"] for row in await rows()]) == (["small"], ["small", "big"])


async def test_shutting_down_finishes_what_was_handed_over(
    talk: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed()
    pack, packing = turn_records.pack, threading.Event()

    def slow(fields: dict[str, Any]) -> tuple[bytes, int, bool]:
        packing.set()
        time.sleep(0.05)
        return pack(fields)

    monkeypatch.setattr(turn_records, "pack", slow)
    recorder = turn_records.start_records({}, SID, "assistant")
    assert recorder is not None
    for call_id in ("c1", "c2", "c3"):
        recorder.feed(json.loads(result(call_id, "x")[6:]))
    await asyncio.to_thread(packing.wait, 5)
    await cancel_all_background_tasks()
    assert [row["call_id"] for row in await rows()] == ["c1", "c2", "c3"]


async def test_shutting_down_does_not_wait_forever_and_says_what_was_lost(
    talk: StreamBufferService,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await seed()
    writing = asyncio.Event()

    async def stuck(*_args: Any) -> None:
        writing.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(turn_records.turn_records_db, "add", stuck)
    recorder = turn_records.start_records({}, SID, "assistant")
    assert recorder is not None
    recorder.feed(json.loads(result("c1", "x")[6:]))
    await asyncio.wait_for(writing.wait(), 5)
    await cancel_all_background_tasks(timeout=0.05)
    assert "may be incomplete (CancelledError)" in caplog.text


@pytest.mark.parametrize(("limit", "value"), [("MAX_REPLY_BYTES", -1), ("MIN_FREE_BYTES", 1 << 62)])
async def test_the_size_and_free_space_limits_stop_the_full_record_only(
    talk: StreamBufferService,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    limit: str,
    value: int,
) -> None:
    await seed()
    monkeypatch.setattr(turn_records, limit, value)
    await web(talk, *CHUNKS)
    assert await rows() == []
    assert set(re.findall(r"may be incomplete \((\w+)\)", caplog.text)) == {"OSError"}
    assert (await last_reply())["notices"][0]["kind"] == NOTICE_RECORD_NOT_KEPT


async def test_long_ids_count_towards_the_limit(
    talk: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed()
    monkeypatch.setattr(turn_records, "MAX_REPLY_BYTES", 5_000)
    recorder = turn_records.start_records({}, SID, "n" * 3_000)
    assert recorder is not None
    for number in range(5):
        recorder.feed(json.loads(result(f"c{number}", "x")[6:]))
    assert await recorder.close() is not None
    assert len(await rows()) == 2


async def test_a_restore_in_progress_keeps_records_out(
    talk: StreamBufferService, tmp_path: Path
) -> None:
    await seed()
    recorder = turn_records.start_records({}, SID, "assistant")
    assert recorder is not None
    (tmp_path / "restore-mark").write_text("pending\n", encoding="utf-8")
    recorder.feed(json.loads(result("c1", "x")[6:]))
    assert (await recorder.close() or {})["kind"] == NOTICE_RECORD_NOT_KEPT


# --- 刪除與還原 ---


async def keep(sid: str, *nodes: str) -> None:
    for node in nodes:
        recorder = turn_records.start_records({}, sid, node)
        assert recorder is not None
        recorder.feed(json.loads(result("c1", node)[6:]))
        assert await recorder.close() is None


async def web_save(messages: dict[str, Any]) -> None:
    snapshot = await session_service.read_persistence_snapshot(SID, OWNER)
    saved = await session_service.save_ui_session(
        SID, snapshot.revision, SessionChanges(messages=messages), OWNER, None
    )
    assert saved.status == "saved"


def with_reply(*nodes: str) -> dict[str, Any]:
    grown = copy.deepcopy(TREE)
    for node in nodes:
        grown = TreeMessageManager.append_node(grown, "assistant", node, parent_id="user",
                                               reply_id=node)
    return grown


async def removed() -> dict[str, bool]:
    """有內容的那幾則 → 有沒有移除標記（標記是另外一列）."""
    kept = await rows()
    marked = {row["node_id"] for row in kept if row["kind"] == "removed"}
    return {row["node_id"]: row["node_id"] in marked for row in kept if row["kind"] != "removed"}


async def test_a_deleted_reply_is_marked_and_comes_back(talk: StreamBufferService) -> None:
    await seed()
    await web_save(with_reply("a", "b"))
    await keep(SID, "a", "b")
    before = await rows()
    await web_save(with_reply("b"))
    assert await removed() == {"a": True, "b": False}
    # 內容那幾列一個字都不動：動了，SQLite 會把整筆內容重寫一次，存檔會佔住資料庫好幾秒
    assert [row for row in await rows() if row["kind"] != "removed"] == before
    await web_save(with_reply())
    assert await removed() == {"a": True, "b": True}
    await web_save(with_reply("a"))
    assert await removed() == {"a": False, "b": True}
    await web_save(with_reply("a", "b"))
    assert await rows() == before


async def test_a_reply_deleted_before_anything_was_kept_is_marked_too(
    talk: StreamBufferService,
) -> None:
    """刪掉之後，背景子代理才交來第一筆."""
    await seed()
    await web_save(with_reply("a", "b"))
    await web_save(with_reply("b"))
    await keep(SID, "a", "b")
    assert await removed() == {"a": True, "b": False}


async def test_a_trim_is_not_a_deletion(talk: StreamBufferService) -> None:
    await seed()
    await web_save(with_reply("a"))
    await keep(SID, "a")
    snapshot = await session_service.read_persistence_snapshot(SID, OWNER)
    trimmed = await session_service.conditional_save_session(
        SID, snapshot.revision, SessionChanges(messages=copy.deepcopy(TREE)), OWNER
    )
    assert trimmed.status == "saved"
    assert await removed() == {"a": False}


async def test_a_broken_mark_never_blocks_the_save(
    talk: StreamBufferService, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    await seed()
    await web_save(with_reply("a", "b"))
    await keep(SID, "a", "b")
    await web_save(with_reply("a"))
    monkeypatch.setattr(turn_records_db, "_MARK", "INSERT INTO missing VALUES (?, ?, ?)")
    await web_save(with_reply("b"))
    assert set((await tree())["messages"]) == {"user", "b"}
    assert await removed() == {"a": False, "b": True}  # 要嘛都跟上，要嘛都照舊
    assert "did not follow the saved conversation" in caplog.text


async def test_a_save_that_was_undone_is_never_called_saved(talk: StreamBufferService) -> None:
    """標記時整個交易被 SQLite 退回（例如硬碟滿了）：對話也沒存成，不可以說存好了."""
    await seed()
    await web_save(with_reply("a"))
    await keep(SID, "a")
    await run_sql(
        "CREATE TRIGGER undo BEFORE INSERT ON turn_records BEGIN SELECT RAISE(ROLLBACK, 'x'); END"
    )
    snapshot = await session_service.read_persistence_snapshot(SID, OWNER)
    answer = await session_service.save_ui_session(
        SID, snapshot.revision, SessionChanges(messages=copy.deepcopy(TREE)), OWNER, None
    )
    assert answer.status == "unknown"
    assert set((await tree())["messages"]) == {"user", "a"}


async def test_deleting_the_conversation_deletes_its_records_only(
    talk: StreamBufferService,
) -> None:
    await seed()
    await seed("other")
    await keep(SID, "a")
    await keep("other", "a")
    snapshot = await session_service.read_persistence_snapshot(SID, OWNER)
    gone = await session_service.conditional_delete_session(SID, snapshot.revision, OWNER)
    assert gone.status == "saved"
    assert [row["session_id"] for row in await rows()] == ["other"]
    await keep(SID, "late")  # 刪掉之後才寫完的不留
    assert [row["session_id"] for row in await rows()] == ["other"]
    assert await session_service.delete_session("other")
    assert await rows() == []


async def test_a_reset_or_a_released_name_takes_its_records(talk: StreamBufferService) -> None:
    await seed("mine", identity=SOUL)
    channel = await session_service.open_channel_session("heartbeat", SOUL, title="T")
    await seed()
    for sid in ("mine", channel, SID):
        await keep(sid, "a")
    await session_service.release_agent_sessions(SOUL)
    assert {row["session_id"] for row in await rows()} == {"mine", SID}
    await seed("mine2", identity=SOUL)
    await keep("mine2", "a")
    assert await session_service.purge_agent_sessions(SOUL) == 1
    assert {row["session_id"] for row in await rows()} == {"mine", SID}


async def test_a_reset_takes_records_under_the_older_spelling_of_the_name(
    talk: StreamBufferService,
) -> None:
    await seed("old", identity=SOUL)
    await keep("old", "a")
    async with async_db.get_async_db() as db:
        old_name = f"{LEGACY_SOUL_PREFIX}{SOUL.agent_id}"
        await db.execute("UPDATE user_sessions SET agent_id = ?", (old_name,))
        await db.commit()
    assert await session_service.purge_agent_sessions(SOUL) == 1
    assert await rows() == []


@pytest.mark.parametrize("deleted", [True, False])
async def test_what_is_handed_over_after_the_conversation_is_gone_is_dropped_without_a_word(
    talk: StreamBufferService,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    deleted: bool,
) -> None:
    """刪掉或重置之後才交來的：沒有地方可以寫，不算沒存齊；排在後面的也不用再處理."""
    await seed(identity=SOUL)
    recorder = turn_records.start_records({}, SID, "assistant")
    assert recorder is not None
    if deleted:
        snapshot = await session_service.read_persistence_snapshot(SID, OWNER)
        gone = await session_service.conditional_delete_session(SID, snapshot.revision, OWNER)
        assert gone.status == "saved"
    else:
        assert await session_service.purge_agent_sessions(SOUL) == 1
    pack = MagicMock(side_effect=turn_records.pack)
    monkeypatch.setattr(turn_records, "pack", pack)
    monkeypatch.setattr(turn_records, "WRITE_EVERY_MS", 0)
    for number in range(3):  # 中間不讓出：同一批
        recorder.feed(json.loads(result(f"c{number}", "晚交的")[6:]))
    assert await recorder.close() is None
    assert await rows() == []
    assert pack.call_count == 1
    assert "may be incomplete" not in caplog.text


@pytest.mark.parametrize("gone", ["purge_agent_sessions", "release_agent_sessions"])
async def test_what_comes_late_never_lands_in_the_new_conversation_with_the_same_number(
    talk: StreamBufferService, gone: str, caplog: pytest.LogCaptureFixture
) -> None:
    """頻道的編號是算出來的：重置後重建的那一段編號一樣，舊的背景子代理還在交."""
    channel = await session_service.open_channel_session("heartbeat", SOUL, title="T")
    ctx: dict[str, Any] = {}
    parent = turn_records.start_records(ctx, channel, "old")
    child = turn_records.records_for_run(ctx, "call-1")
    assert parent is not None and child is not None
    child.feed(json.loads(result("c1", "重置前")[6:]))
    assert await parent.close() is None
    await getattr(session_service, gone)(SOUL)
    assert await session_service.open_channel_session("heartbeat", SOUL, title="T") == channel
    child.feed(json.loads(result("c2", "舊的內容")[6:]))
    child.seal(report="舊的報告")
    assert await parent.close() is not None  # 沒存就說
    assert "may be incomplete" in caplog.text
    await keep(channel, "new")
    assert [row["node_id"] for row in await rows()] == ["new"]


async def test_a_reset_while_waiting_to_write_is_noticed_too(
    talk: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """等寫入鎖的時候對話被重置又重建：拿到鎖之後才比對是不是原來那一段."""
    channel = await session_service.open_channel_session("heartbeat", SOUL, title="T")
    recorder = turn_records.start_records({}, channel, "old")
    assert recorder is not None
    add = turn_records_db.add

    async def reset_first(*args: Any) -> bool:
        await session_service.purge_agent_sessions(SOUL)
        await session_service.open_channel_session("heartbeat", SOUL, title="T")
        return await add(*args)

    monkeypatch.setattr(turn_records.turn_records_db, "add", reset_first)
    recorder.feed(json.loads(result("c1", "舊的內容")[6:]))
    assert await recorder.close() is not None
    assert await rows() == []


# --- 外部程式先給編號、跑到一半才建立那段對話 ---


async def old_stream(
    buffer: StreamBufferService, ctx: PipelineContext, chunks: AsyncIterator[str]
) -> None:
    """照舊串流那條路：分派、開始時查過對話在不在、背景抽乾."""
    ctx.update({"resumable_stream": True, "identity": OWNER, "session_id": SID})

    async def generator(*_args: Any, **_kwargs: Any) -> AsyncIterator[str]:
        return chunks

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(dispatcher_mod, "get_stream_generator", generator)
        chat = OpenAIChatRequest(
            model="m", messages=[{"role": "user", "content": "hi"}], stream=True, session_id=SID
        )
        await dispatcher_mod.dispatch_request("m", chat, OWNER, "r", 0.0, ctx)
        task = buffer._streams[SID].task
        assert task is not None
        await asyncio.wait_for(task, timeout=10)


@pytest.mark.parametrize("early", [False, True])
async def test_a_conversation_created_halfway_keeps_what_comes_after(
    talk: StreamBufferService, caplog: pytest.LogCaptureFixture, early: bool
) -> None:
    """建立之後的都存；之前的沒有地方可以寫，那則回覆照實說。建好之後的保護和平常一樣."""
    ctx = PipelineContext()

    async def chunks() -> AsyncIterator[str]:
        if early:
            yield result("c1", "建立之前")
            await ctx[turn_records.TURN_RECORDS_KEY]._shelf.settle()
        await seed(identity=SOUL)
        yield result("c2", "建立之後")
        yield result("c3", "再一步")
        yield said("好了")

    await old_stream(talk, ctx, chunks())
    reply = await last_reply()
    kept = [(row["node_id"], row["call_id"]) for row in await rows()]
    assert kept == [(reply["id"], "c2"), (reply["id"], "c3")]
    said_so = [notice["kind"] for notice in reply.get("notices", [])]
    assert said_so == ([NOTICE_RECORD_NOT_KEPT] if early else [])
    assert "may be incomplete" not in caplog.text
    child = turn_records.records_for_run(ctx, "call-1")
    assert child is not None
    await session_service.purge_agent_sessions(SOUL)
    await seed(identity=SOUL)
    child.seal(report="舊的報告")
    await child.close()
    assert await rows() == [] and "may be incomplete" in caplog.text


async def test_a_conversation_created_halfway_and_replaced_is_not_the_one_it_waited_for(
    talk: StreamBufferService,
) -> None:
    ctx = PipelineContext()

    async def chunks() -> AsyncIterator[str]:
        await seed(identity=SOUL)
        await session_service.purge_agent_sessions(SOUL)
        await seed(identity=SOUL)
        yield result("c1", "給前一段的")
        yield said("好了")

    await old_stream(talk, ctx, chunks())
    assert await rows() == []
    assert [n["kind"] for n in (await last_reply())["notices"]] == [NOTICE_RECORD_NOT_KEPT]


def test_the_personal_data_export_says_it_leaves_the_records_out() -> None:
    assert any(item.startswith("turn_records ") for item in EXPORT_EXCLUDED)


async def run_sql(*statements: str) -> None:
    async with async_db.get_async_db() as db:
        for statement in statements:
            await db.execute(statement)
        await db.commit()


@pytest.mark.parametrize(
    "again", [session_service.invalidate_restored_sessions, async_db.init_db_async]
)
async def test_restored_records_stay_and_odd_tables_do_not_break_it(
    talk: StreamBufferService, again: Any
) -> None:
    await seed()
    await keep(SID, "a")
    await again()
    assert [row["node_id"] for row in await rows()] == ["a"]  # 是內容不是授權：跟著回來
    await run_sql("ALTER TABLE turn_records ADD COLUMN later TEXT")  # 更新的版本多的欄位
    await again()
    assert [row["node_id"] for row in await rows()] == ["a"]
    for odd in ("DROP TABLE turn_records", "ALTER TABLE turn_records DROP COLUMN body"):
        await run_sql(odd)
        await again()
        assert await rows() == []
        await keep(SID, "b")
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT node_id FROM turn_records_unknown")
        assert [row["node_id"] for row in await cursor.fetchall()] == ["b"]  # 改名留著
        cursor = await db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'turn_records'"
        )
        assert {row["name"] for row in await cursor.fetchall()} == INDEXES
