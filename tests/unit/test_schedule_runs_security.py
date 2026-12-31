"""排程的哪一次能不能跑、用誰的身分跑（ADR-0400）：真的資料庫與 ``/awaken`` 檢查，模型是假的.

- 同一次送兩遍、同時送好幾個只跑一次；不同時間的各跑各的。
- 不認得的、靈魂／提示／模式／指定的對話在別的地方改過的不跑；只改時間的照跑。叫醒請求自稱的
  「誰排的」「來源」沒有作用，也動不了表裡那一列。
- 查的是排的那個人：登入、停權、還管不管得到、看不看得到專案；更新前就有的照舊查第一位主人。
- 等到輪到它時排程再看一次：停掉、改過、換人、刪掉、對話不在了都不跑。
- 第一次更新抄一次；讀不到 Heartbeat 時更新前就有的照舊跑。存到一半當掉的不跑錯。
- 每一次都留下結果；記下之後的回應都帶標頭，記下之前擋掉的不帶。
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, Mock

import aiosqlite
import httpx
import pytest
import pytest_asyncio
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import BackgroundTasks
from src.core.exceptions import ErrorCode, ToukaException
from src.main import app
from src.models.heartbeat_schedule import HeartbeatSchedule
from src.models.user import User
from src.routers import heartbeat as hb
from src.services import destructive_ops, schedule_book
from src.services.after_turn import after_turn
from src.services.heartbeat_schedule_bridge import HeartbeatScheduleBridge
from src.services.running_commands import RUNS_FOR_KEY, running_commands, soul_scope
from src.services.stream_buffer_service import stream_buffer_service
from src.tools.builtin import memory
from src.utils import async_db, schedules_db
from src.utils.session_scope import channel_session_id
from src.utils.time_utils import get_current_epoch_ms
from starlette.responses import StreamingResponse

from tests.support.session_scope import HUMAN, A, B, raw_row, seed
from tests.support.session_scope import scope_db as scope_db
from tests.unit.test_heartbeat_deferred import Person, nothing_happens, until, wakings
from tests.unit.test_heartbeat_deferred import quiet_run as quiet_run
from tests.unit.test_heartbeat_session_scope_security import heartbeat_gates as heartbeat_gates
from tests.unit.test_heartbeat_session_scope_security import pulse_dependencies, request, text_body
from ToukaHeartbeat import awaken
from ToukaHeartbeat.proxy_client import ProxyClient
from ToukaHeartbeat.storage_service import StorageService
from ToukaHeartbeat.token_provider import StorageTokenProvider

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable
    from pathlib import Path

    from src.models.context import PipelineContext

    from ToukaHeartbeat.schedule_service import ScheduleService

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.usefixtures("scope_db", "heartbeat_gates", "quiet_run", "book"),
]
ME, FRIEND = HUMAN.agent_id, "friend"
DUE = 1_767_139_200_000  # 台北 8 點
SERVICE_KEY = "synthetic-service-token"
HEADER = schedule_book.RUN_HEADER


@pytest_asyncio.fixture
async def book(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """一段對話、抄過了的空表；模型回一句話。結束前等背景記的寫完."""
    async with async_db.get_async_db() as db:
        await schedules_db.create_table(db)
        await db.execute(schedules_db.MARK_COPIED)
        await db.commit()
    await seed()
    pulse_dependencies(monkeypatch, text_body)
    yield
    names = ("schedule_run", "after_turn")
    left = [task for task in asyncio.all_tasks() if task.get_name().startswith(names)]
    await asyncio.gather(*left, return_exceptions=True)


def plan(**changes: Any) -> HeartbeatSchedule:
    return HeartbeatSchedule.model_validate({
        "id": "s1", "agent_id": A.agent_id, "mode": "interval", "interval_minutes": 30,
        "session_mode": "independent", "session_id": "chat", "init_prompt": "wake", **changes,
    })


async def scheduled(one: HeartbeatSchedule | None = None, by: str = ME) -> HeartbeatSchedule:
    """這個人在排程頁存好了一個排程."""
    one = one or plan()
    await schedule_book.begin(one, by, stop=False)
    await schedule_book.settle(str(one.id), active=one.active)
    return one


async def from_before(one: HeartbeatSchedule | None = None) -> HeartbeatSchedule:
    """更新前就有的排程."""
    one = one or plan()
    async with async_db.get_async_db() as db:
        await db.execute("DELETE FROM system_settings WHERE key = 'schedules_copied'")
        await db.commit()
    await schedule_book.copy_once([one])
    return one


def wake_request(one: HeartbeatSchedule, due_at: int = DUE, **claims: Any) -> dict[str, Any]:
    """Heartbeat 到點送的那一份."""
    return {
        "token": SERVICE_KEY, "agent_id": one.agent_id, "pulse_count": 1,
        "init_prompt": one.wake_prompt(), "security_level": one.security_level,
        "session_mode": one.session_mode, "session_id": one.session_id, "trigger": "schedule",
        "schedule_mode": one.mode, "schedule_id": one.id, "due_at": due_at, "when": one.when(),
        **claims,
    }


async def fire(one: HeartbeatSchedule, due_at: int = DUE, **claims: Any) -> SimpleNamespace:
    """到點；接著把背景工作做完。回狀態、標頭、錯誤與背景工作拿到的 ctx."""
    tasks = BackgroundTasks()
    asked = hb.HeartbeatAwakenRequest.model_validate(wake_request(one, due_at, **claims))
    told = SimpleNamespace(status=None, header=None, code=None, ctx=None, session_id=None)
    try:
        answer = await hb.awaken_agent(
            asked, request(), tasks, auth_service=hb.get_auth_service(), _svc_token="unused"
        )
    except ToukaException as exc:
        told.code, told.header = exc.code, (exc.headers or {}).get(HEADER)
        return told
    body = answer if isinstance(answer, dict) else json.loads(answer.body)
    told.status, told.session_id = body["status"], body["session_id"]
    told.header = None if isinstance(answer, dict) else answer.headers.get(HEADER)
    told.ctx = tasks.tasks[0].args[3] if tasks.tasks else None
    await tasks()
    return told


async def rows(sql: str) -> list[dict[str, Any]]:
    async with async_db.get_async_db() as db:
        return [dict(row) for row in await db.execute_fetchall(sql)]


async def runs(schedule_id: str = "s1") -> list[tuple[str, str | None]]:
    """這個排程的每一次走到哪、為什麼（結束是另外記的，等它寫完）."""
    for _ in range(100):
        found = await rows("SELECT * FROM schedule_runs ORDER BY due_at")
        if not any(row["state"] == "running" for row in found):
            break
        await asyncio.sleep(0.01)
    return [(row["state"], row["reason"]) for row in found if row["schedule_id"] == schedule_id]


async def order(schedule_id: str = "s1") -> dict[str, Any] | None:
    found = await rows("SELECT * FROM schedule_orders")
    return next((row for row in found if row["schedule_id"] == schedule_id), None)


def another_owner(scope: SimpleNamespace, **fields: Any) -> User:
    """靈魂的第二位主人；排在第一位後面."""
    friend = User(**{
        "id": FRIEND, "email": "friend@example.com", "hashed_password": "unused",
        "owned_agents": [A.agent_id], "refresh_token_exp": 9999999999, **fields,
    })
    scope.users.append(friend)
    return friend


# ── 同一次只跑一次 ───────────────────────────────────────────────────


async def test_the_same_run_sent_twice_runs_once() -> None:
    one = await scheduled()
    first, again = await fire(one), await fire(one)
    assert (first.status, first.header) == ("accepted", "accepted")
    assert (again.status, again.header, again.session_id) == ("skipped", "skipped", None)
    assert len(await wakings()) == 1 and await runs() == [("done", None)]
    assert (await fire(one, DUE + 1_800_000)).status == "accepted"
    assert len(await wakings()) == 2 and await runs() == [("done", None)] * 2


async def test_many_at_the_same_moment_run_once() -> None:
    one = await scheduled()
    told = await asyncio.gather(*(fire(one) for _ in range(6)))
    assert sorted(each.status for each in told) == ["accepted", *["skipped"] * 5]
    assert len(await wakings()) == 1 and await runs() == [("done", None)]


async def test_a_run_that_was_refused_does_not_come_back(scope_db: SimpleNamespace) -> None:
    """登入過期時沒跑的那一次，重新登入之後再送來也不補跑（補跑是之後的功能，要另外決定）."""
    one = await scheduled()
    scope_db.users[0].refresh_token_exp = 1
    assert (await fire(one)).code is ErrorCode.HEARTBEAT_ORPHAN_AGENT
    scope_db.users[0].refresh_token_exp = 9999999999
    assert (await fire(one)).status == "skipped"
    assert await runs() == [("refused", "owner_login_expired")] and await wakings() == []


async def test_only_one_of_two_gets_to_start() -> None:
    """搶開跑：同一次已經在跑，第二個搶不到，也不改它的紀錄."""
    await scheduled()
    booked = await schedule_book.admit(schedule_book.content_of(plan()), DUE)
    assert booked is not None
    assert await schedule_book.start(booked, "chat") and not await schedule_book.start(booked, "x")
    (row,) = await rows("SELECT * FROM schedule_runs")
    assert (row["state"], row["session_id"]) == ("running", "chat")


async def test_looking_and_writing_are_one_step() -> None:
    """看排程的時候別的連線就寫不進來：看到的和寫下的是同一刻."""
    async with schedule_book._writing(), async_db.get_async_db() as other:
        await other.execute("PRAGMA busy_timeout = 0")
        with pytest.raises(aiosqlite.OperationalError, match="locked"):
            await other.execute("BEGIN IMMEDIATE")


async def test_a_note_that_comes_late_changes_nothing() -> None:
    """「在等」晚到不蓋掉在跑的；結束了的不再改."""
    await scheduled()
    booked = await schedule_book.admit(schedule_book.content_of(plan()), DUE)
    assert booked is not None and await schedule_book.start(booked, "chat")
    await schedule_book.note(booked, "waiting", None, "elsewhere")
    (row,) = await rows("SELECT * FROM schedule_runs")
    assert (row["state"], row["session_id"], row["ended_at"]) == ("running", "chat", None)
    await schedule_book.note(booked, "failed", "quota")
    await schedule_book.note(booked, "done")
    (row,) = await rows("SELECT * FROM schedule_runs")
    assert (row["state"], row["reason"]) == ("failed", "quota")
    assert row["started_at"] and row["ended_at"]


async def test_runs_older_than_thirty_days_go_away(monkeypatch: pytest.MonkeyPatch) -> None:
    one = await scheduled()
    now = get_current_epoch_ms()
    monkeypatch.setattr(schedules_db, "get_current_epoch_ms", lambda: now)
    await fire(one)
    assert len(await runs()) == 1
    monkeypatch.setattr(
        schedules_db, "get_current_epoch_ms", lambda: now + schedules_db.KEEP_RUNS_MS + 1
    )
    await fire(one, DUE + 1)
    assert [row["due_at"] for row in await rows("SELECT * FROM schedule_runs")] == [DUE + 1]


# ── 認得的才跑 ───────────────────────────────────────────────────────


EDITED = {
    "another soul": {"agent_id": B.agent_id},
    "other words": {"init_prompt": "something else"},
    "another mode": {"security_level": "full"},
    "another conversation": {"session_id": "other"},
}


@pytest.mark.parametrize("saved", [scheduled, from_before], ids=["page", "from before"])
@pytest.mark.parametrize("change", EDITED.values(), ids=EDITED)
async def test_what_was_changed_somewhere_else_does_not_run(
    saved: Callable[..., Awaitable[Any]], change: dict[str, Any]
) -> None:
    await saved()
    await seed("other")
    before, line = await order(), await raw_row()
    told = await fire(plan(**change))
    assert (told.status, told.header) == ("skipped", "skipped")
    assert await runs() == [("refused", "changed_outside")]
    assert await order() == before and await raw_row() == line


@pytest.mark.parametrize("saved", [scheduled, from_before], ids=["page", "from before"])
async def test_only_another_time_still_runs(saved: Callable[..., Awaitable[Any]]) -> None:
    await saved()
    assert (await fire(plan(interval_minutes=5))).status == "accepted"
    assert await runs() == [("done", None)]


async def test_an_unknown_one_waits_for_somebody_whatever_it_says() -> None:
    claims = {
        "person_id": ME, "origin": "page", "content_by": ME, "made_by": "you", "commands": 1,
        "needs_confirm": False, "state": "on",
    }
    assert (await fire(plan(), **claims)).status == "skipped"
    assert await runs() == [("refused", "needs_confirm")]
    assert await order() is None and await wakings() == []
    (row,) = await rows("SELECT * FROM schedule_runs")
    assert (row["person_id"], row["origin"]) == (None, None)


async def test_a_wake_cannot_choose_whose_name_it_runs_under(scope_db: SimpleNamespace) -> None:
    another_owner(scope_db)
    await scheduled(by=FRIEND)
    before = await order()
    told = await fire(plan(), person_id=ME, origin="legacy")
    assert told.ctx[RUNS_FOR_KEY] == FRIEND and await order() == before
    (row,) = await rows("SELECT * FROM schedule_runs")
    assert (row["person_id"], row["origin"]) == (FRIEND, "page")


async def test_borrowing_another_schedule_s_number_does_not_work(
    scope_db: SimpleNamespace,
) -> None:
    another_owner(scope_db)
    await scheduled(by=FRIEND)
    before = await order()
    await fire(plan(init_prompt="mine"))
    assert await runs() == [("refused", "changed_outside")]
    assert await order() == before and await wakings() == []


@pytest.mark.parametrize("row", [
    {"origin": "page", "person_id": None}, {"origin": "legacy", "person_id": ME},
    {"origin": "talk", "person_id": ME}, {"origin": "soul", "person_id": ME},
], ids=lambda row: f"{row['origin']}-{row['person_id']}")
async def test_a_row_that_does_not_say_whose_it_is_does_not_run(row: dict[str, Any]) -> None:
    """資料壞掉、之後的版本留下的種類：看不懂就不跑，也不當成更新前就有的."""
    await scheduled()
    async with async_db.get_async_db() as db:
        await db.execute("UPDATE schedule_orders SET origin = :origin, person_id = :person_id", row)
        await db.commit()
    assert (await fire(plan())).status == "skipped"
    assert await runs() == [("refused", "needs_confirm")]


async def test_a_stopped_one_does_not_run() -> None:
    await scheduled()
    await schedule_book.begin(plan(), ME, stop=True)
    assert (await fire(plan())).status == "skipped"
    assert await runs() == [("refused", "stopped")]


async def test_a_deleted_conversation_stops_it_and_is_not_made_again() -> None:
    await scheduled()
    assert await async_db.session_service.delete_session("chat")
    assert (await fire(plan())).status == "skipped"
    assert await runs() == [("refused", "conversation_gone")] and await raw_row() is None
    known = await order()
    assert known and (known["state"], known["stopped_reason"]) == ("off", "conversation_gone")


async def test_one_being_saved_stops_too_and_turning_it_off_clears_the_reason() -> None:
    """存到一半時對話剛好刪掉的也停；之後人自己按停用，就不再說是對話不見了."""
    await schedule_book.begin(plan(), ME, stop=False)
    assert await async_db.session_service.delete_session("chat")
    known = await order()
    assert known and (known["state"], known["stopped_reason"]) == ("off", "conversation_gone")
    await _stop()
    known = await order()
    assert known and (known["state"], known["stopped_reason"]) == ("off", None)


async def test_a_conversation_that_is_gone_for_any_reason_stops_it() -> None:
    """漏了哪一條刪除的路也一樣：到點時自己再看一次."""
    await scheduled()
    async with async_db.get_async_db() as db:
        await db.execute("DELETE FROM user_sessions WHERE id = 'chat'")
        await db.commit()
    assert (await fire(plan())).status == "skipped"
    assert await runs() == [("refused", "conversation_gone")] and await raw_row() is None


async def test_a_conversation_deleted_right_after_it_came_is_not_made_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await scheduled()
    real = schedule_book.admit

    async def admit(*asked: Any) -> Any:
        booked = await real(*asked)
        assert await async_db.session_service.delete_session("chat")
        return booked

    monkeypatch.setattr(schedule_book, "admit", admit)
    told = await fire(plan())
    assert (told.code, told.header) == (ErrorCode.SESSION_NOT_FOUND, "refused")
    assert await runs() == [("refused", "conversation_gone")] and await raw_row() is None


@pytest.mark.parametrize("where", [
    {"session_id": ""}, {"session_id": "pulse_channel_default"},
    {"session_id": channel_session_id("heartbeat", A.agent_id)},
    {"session_mode": "home", "session_id": "long-gone"},
], ids=["empty", "short", "written out", "home"])
async def test_a_place_of_the_soul_s_own_is_still_made(where: dict[str, str]) -> None:
    """在家、在心跳頻道跑的不算指定了哪一段：那一段不在也照跑，會建出來."""
    one = await scheduled(plan(**where))
    told = await fire(one)
    assert told.status == "accepted" and await raw_row(told.session_id)
    assert await runs() == [("done", None)]


async def test_once_and_repeating_are_told_apart() -> None:
    kinds = [schedule_book.content_of(one).kind for one in (
        plan(), plan(mode="daily", daily_times=["08:00"]), plan(mode="once", once_datetime=DUE),
    )]
    assert kinds == ["repeat", "repeat", "once"]


# ── 誰排的查誰 ───────────────────────────────────────────────────────


GONE_WRONG = {
    "signed out": ({"refresh_token_exp": 1}, "owner_login_expired"),
    "disabled": ({"status": "suspended"}, "account_disabled"),
    "not the owner any more": ({"owned_agents": []}, "not_yours"),
}


@pytest.mark.parametrize("wrong", GONE_WRONG.values(), ids=GONE_WRONG)
@pytest.mark.parametrize("second", [False, True], ids=["the first owner", "the second owner"])
async def test_each_schedule_looks_at_the_one_who_made_it(
    scope_db: SimpleNamespace, wrong: tuple[dict[str, Any], str], second: bool
) -> None:
    """一位主人不行了，只有他排的停；另一位排的照跑."""
    change, reason = wrong
    friend = another_owner(scope_db)
    await scheduled(plan(id="mine"))
    await scheduled(plan(id="theirs"), by=FRIEND)
    for name, value in change.items():
        setattr(friend if second else scope_db.users[0], name, value)
    his, other = ("theirs", "mine") if second else ("mine", "theirs")
    told = await fire(plan(id=his))
    assert (told.code, told.header) == (ErrorCode.HEARTBEAT_ORPHAN_AGENT, "refused")
    assert (await fire(plan(id=other))).status == "accepted"
    assert await runs(his) == [("refused", reason)] and await runs(other) == [("done", None)]
    assert len(await wakings()) == 1


async def test_a_person_who_is_gone_is_nobody(scope_db: SimpleNamespace) -> None:
    await scheduled(by="deleted-person")
    assert (await fire(plan())).code is ErrorCode.HEARTBEAT_ORPHAN_AGENT
    assert await runs() == [("refused", "not_yours")]


async def test_what_was_there_before_still_looks_at_the_first_owner(
    scope_db: SimpleNamespace,
) -> None:
    another_owner(scope_db)
    one = await from_before()
    told = await fire(one)
    assert told.status == "accepted" and told.ctx.get(RUNS_FOR_KEY) is None
    scope_db.users[0].refresh_token_exp = 1
    assert (await fire(one, DUE + 1)).code is ErrorCode.HEARTBEAT_ORPHAN_AGENT
    assert await runs() == [("done", None), ("refused", "owner_login_expired")]


async def test_a_soul_without_an_owner_does_not_run_for_an_administrator(
    scope_db: SimpleNamespace,
) -> None:
    """和現在一樣：沒有主人的靈魂不跑，管理員排的也不放寬."""
    scope_db.users[0].owned_agents = [B.agent_id]
    scope_db.users.append(User(
        id="boss", email="boss@example.com", hashed_password="unused", role="admin",
        refresh_token_exp=9999999999,
    ))
    await scheduled(by="boss")
    assert (await fire(plan())).code is ErrorCode.HEARTBEAT_ORPHAN_AGENT
    assert await runs() == [("refused", "not_yours")]
    scope_db.users[0].owned_agents = [A.agent_id]
    told = await fire(plan(), DUE + 1)
    assert told.status == "accepted" and told.ctx[RUNS_FOR_KEY] == "boss"


@pytest.mark.parametrize("by", [ME, FRIEND])
async def test_what_it_notes_while_awake_is_kept_for_the_one_who_scheduled_it(
    scope_db: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    """靈魂有兩位主人，排程在心跳頻道叫醒它：存的筆記記成排的那個人（ADR-0401）."""
    another_owner(scope_db)
    backend = AsyncMock(return_value="Memory successfully saved (ID: fact_new).")
    monkeypatch.setattr(memory, "external_memory_tools", backend)

    async def note_something(**sent: Any) -> StreamingResponse:
        ctx = sent["context"]
        await memory.memory_tools(
            action="save", content="番茄該澆水了", identity=ctx.identity,
            session_id=ctx.session_id, request_id="r", _ctx=ctx,
        )
        return StreamingResponse(text_body(), media_type="text/event-stream")

    monkeypatch.setattr(hb, "dispatch_request", note_something)
    one = await scheduled(plan(session_id="pulse_channel_default"), by=by)

    told = await fire(one)

    assert told.status == "accepted" and told.session_id.startswith("touka.hb.v1.")
    assert await runs() == [("done", None)]
    backend.assert_awaited_once()
    assert backend.await_args.kwargs["teller"].person == by
    assert backend.await_args.kwargs["source_context"].session_id == told.session_id


async def test_the_rest_of_a_run_looks_at_the_same_person(
    scope_db: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """跑到一半讓給別人，剩下的要接著跑時：再查的也是排的那個人，不是第一位主人."""
    friend = another_owner(scope_db)
    await scheduled(by=FRIEND)
    speaking = Person(monkeypatch, 1)
    assert (await fire(plan(), pulse_count=2)).status == "accepted"
    friend.refresh_token_exp = 1
    speaking.leaves()
    assert await runs() == [("stopped", "stopped")] and speaking.pulses == 1
    friend.refresh_token_exp = 9999999999
    speaking.at = {2}
    assert (await fire(plan(), DUE + 1, pulse_count=2)).status == "accepted"
    scope_db.users[0].refresh_token_exp = 1  # 第一位主人過期和這個排程無關
    speaking.leaves()
    assert await runs() == [("stopped", "stopped"), ("done", None)] and speaking.pulses == 3


# ── 等到輪到它時再看一次 ─────────────────────────────────────────────


async def _stop() -> None:
    await schedule_book.begin(plan(), ME, stop=True)


async def _new_words() -> None:
    await scheduled(plan(init_prompt="other words"))


async def _new_mode() -> None:
    await scheduled(plan(security_level="full"))


async def _delete() -> None:
    await schedule_book.begin(plan(), ME, stop=True)
    await schedule_book.put_back("s1", None)


async def _another_person() -> None:
    await scheduled(by=FRIEND)


async def _half_saved() -> None:
    await schedule_book.begin(plan(init_prompt="other words"), ME, stop=False)


WHILE_WAITING = {
    "stopped": (_stop, "stopped"),
    "other words": (_new_words, "changed_outside"),
    "another mode": (_new_mode, "changed_outside"),
    "deleted": (_delete, "needs_confirm"),
    "another person": (_another_person, "changed_outside"),
    "half saved": (_half_saved, "needs_confirm"),
}


@pytest.mark.parametrize("change", WHILE_WAITING.values(), ids=WHILE_WAITING)
async def test_what_changed_while_it_waited_stops_it(
    scope_db: SimpleNamespace, change: tuple[Callable[[], Awaitable[None]], str]
) -> None:
    another_owner(scope_db)
    do, reason = change
    await scheduled()
    before = await raw_row()
    with stream_buffer_service.pending_request("chat", HUMAN):
        told = await fire(plan())
        assert (told.status, told.header) == ("deferred", "deferred")
        await nothing_happens()
        assert await runs() == [("waiting", None)]
        await do()
    await until(lambda: not after_turn.counts())
    assert await runs() == [("stopped", reason)]
    assert await raw_row() == before, "a word was written for a run that did not start"


async def test_a_soul_that_got_another_owner_while_it_waited() -> None:
    """靈魂換了主人：不跑，那一次也有結果，不會一直寫在等."""
    await scheduled()
    with stream_buffer_service.pending_request("chat", HUMAN):
        await fire(plan())
        running_commands.call_off({soul_scope(A)})
    await until(lambda: not after_turn.counts())
    assert await runs() == [("stopped", None)] and await wakings() == []


async def test_only_another_time_while_it_waited_still_runs() -> None:
    await scheduled()
    with stream_buffer_service.pending_request("chat", HUMAN):
        assert (await fire(plan())).status == "deferred"
        await scheduled(plan(interval_minutes=5))
    await until(lambda: not after_turn.counts())
    assert await runs() == [("done", None)] and len(await wakings()) == 1


async def test_two_schedules_with_the_same_words_both_run() -> None:
    first, second = await scheduled(), await scheduled(plan(id="s2"))
    with stream_buffer_service.pending_request("chat", HUMAN):
        assert (await fire(first)).status == (await fire(second)).status == "deferred"
        assert after_turn.counts() == 2
    await until(lambda: not after_turn.counts())
    assert await runs("s1") == await runs("s2") == [("done", None)]
    assert len(await wakings()) == 2


async def test_the_newest_of_one_schedule_is_the_one_that_waits() -> None:
    one = await scheduled()
    with stream_buffer_service.pending_request("chat", HUMAN):
        await fire(one)
        await fire(one, DUE + 1)
        assert after_turn.counts() == 1
    await until(lambda: not after_turn.counts())
    assert await runs() == [("refused", "busy"), ("done", None)]


async def test_a_login_that_ran_out_while_it_waited(scope_db: SimpleNamespace) -> None:
    await scheduled()
    with stream_buffer_service.pending_request("chat", HUMAN):
        await fire(plan())
        scope_db.users[0].refresh_token_exp = 1
    await until(lambda: not after_turn.counts())
    assert await runs() == [("refused", "owner_login_expired")] and await wakings() == []


async def test_pressing_stop_while_it_waits_is_written_down() -> None:
    await scheduled()
    with stream_buffer_service.pending_request("chat", HUMAN):
        await fire(plan())
        after_turn.discard("chat", "stopped")
        await nothing_happens()
    assert await runs() == [("stopped", "stopped")]


async def test_one_that_did_not_start_lets_the_next_one_go() -> None:
    await scheduled()
    second = await scheduled(plan(id="s2"))
    with stream_buffer_service.pending_request("chat", HUMAN):
        await fire(plan())
        await fire(second)
        await _stop()
    await until(lambda: not after_turn.counts())
    assert await runs("s1") == [("stopped", "stopped")] and await runs("s2") == [("done", None)]


# ── 第一次更新、當掉 ─────────────────────────────────────────────────


def _heartbeat_says(monkeypatch: pytest.MonkeyPatch, known: AsyncMock) -> None:
    bridge = SimpleNamespace(known=known)
    monkeypatch.setattr(hb, "HeartbeatScheduleBridge", lambda *_a, **_k: bridge)


async def _not_copied_yet() -> None:
    async with async_db.get_async_db() as db:
        await db.execute("DELETE FROM system_settings WHERE key = 'schedules_copied'")
        await db.commit()


async def test_the_first_wake_after_an_update_copies_what_was_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _not_copied_yet()

    async def read() -> None:
        await schedule_book.copy_once([plan(), plan(id="s2")])

    known = AsyncMock(side_effect=read)
    _heartbeat_says(monkeypatch, known)
    assert (await fire(plan())).status == "accepted"
    assert (await fire(plan(id="s2"))).status == "accepted" and known.await_count == 1
    assert (await fire(plan(id="new"))).status == "skipped"  # 之後才出現的要人確認
    for name in ("s1", "s2"):
        row = await order(name)
        assert row and (row["origin"], row["person_id"], row["state"]) == ("legacy", None, "on")


async def test_an_unreachable_heartbeat_does_not_stop_what_was_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _not_copied_yet()
    down = AsyncMock(side_effect=ToukaException(ErrorCode.HEARTBEAT_UPSTREAM_FAILED))
    _heartbeat_says(monkeypatch, down)
    assert (await fire(plan())).status == "accepted" and (await fire(plan())).status == "skipped"
    assert await runs() == [("done", None)] and not await schedule_book.copied()
    known = await order()
    assert known and (known["origin"], known["person_id"]) == ("legacy", None)
    assert (await fire(plan(init_prompt="changed"), DUE + 1)).status == "skipped"


@pytest.mark.parametrize(("wakes_with", "runs_now"), [
    (plan(init_prompt="new", interval_minutes=5), True),  # Heartbeat 那邊寫好了
    (plan(), False),  # 還是舊的
    (plan(init_prompt="new"), False),  # 提示對、時間不對：不是他存的那一份
], ids=["written", "not written", "half"])
async def test_a_crash_in_the_middle_of_saving(
    wakes_with: HeartbeatSchedule, runs_now: bool
) -> None:
    await scheduled()
    await schedule_book.begin(plan(init_prompt="new", interval_minutes=5), ME, stop=False)
    told = await fire(wakes_with)
    assert told.status == ("accepted" if runs_now else "skipped")
    assert await runs() == [("done", None) if runs_now else ("refused", "needs_confirm")]
    known = await order()
    assert known and known["state"] == ("on" if runs_now else "saving")


async def test_a_shutdown_leaves_the_run_where_it_was(monkeypatch: pytest.MonkeyPatch) -> None:
    """在等、跑到一半時關機：留在那一步，再送來也不重跑（之後的啟動對帳才收）."""
    one = await scheduled()
    monkeypatch.setattr(hb, "_execute_single_pulse", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await fire(one)
    with stream_buffer_service.pending_request("chat", HUMAN):
        await fire(one, DUE + 1)
        await nothing_happens()
        after_turn.reload_all()
    await nothing_happens()
    found = await rows("SELECT state, ended_at FROM schedule_runs ORDER BY due_at")
    assert found == [{"state": "running", "ended_at": None}, {"state": "waiting", "ended_at": None}]
    for due_at in (DUE, DUE + 1):
        assert (await fire(one, due_at)).status == "skipped"


# ── 每一次怎麼結束 ───────────────────────────────────────────────────


@pytest.mark.parametrize(("end", "written"), [
    ("completed", ("done", None)), ("interrupted", ("stopped", "stopped")),
    ("busy", ("refused", "busy")), ("quota", ("failed", "quota")), ("budget", ("failed", "budget")),
    ("model_error", ("failed", "model_error")), ("error", ("failed", "error")),
])
async def test_how_it_ended_is_written_down(end: Any, written: tuple[str, str | None]) -> None:
    await scheduled()
    booked = await schedule_book.admit(schedule_book.content_of(plan()), DUE)
    assert booked is not None and await schedule_book.start(booked, "chat")
    hb._finish_run(A, "chat", hb._Run("k", 1, home=False, t0=0.0, prompt="", booked=booked), 0, end)
    assert await runs() == [written]


async def test_a_soul_reset_between_the_answer_and_the_run_is_written_down() -> None:
    """已經答應、背景工作開跑前靈魂被重置：一個脈衝都不跑，那一次也有結果."""
    one = await scheduled()
    tasks = BackgroundTasks()
    asked = hb.HeartbeatAwakenRequest.model_validate(wake_request(one))
    await hb.awaken_agent(
        asked, request(), tasks, auth_service=hb.get_auth_service(), _svc_token="unused"
    )
    destructive_ops.hold(A)
    try:
        await tasks()
    finally:
        destructive_ops.release(A)
    assert await runs() == [("stopped", "stopped")]


async def test_a_prompt_that_cannot_be_saved_is_written_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await scheduled()
    monkeypatch.setattr(
        hb.session_service, "append_message_to_session", AsyncMock(return_value=False)
    )
    told = await fire(plan())
    assert (told.code, told.header) == (ErrorCode.SESSION_SAVE_FAILED, "refused")
    assert await runs() == [("refused", "error")] and after_turn.counts() == 0


async def test_a_record_that_cannot_be_written_does_not_hide_the_real_error(
    scope_db: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    await scheduled()
    scope_db.users[0].refresh_token_exp = 1
    monkeypatch.setattr(schedules_db, "move", AsyncMock(side_effect=RuntimeError))
    assert (await fire(plan())).code is ErrorCode.HEARTBEAT_ORPHAN_AGENT


# ── 真的從網路進來：標頭、欄位 ───────────────────────────────────────


@pytest.fixture
def post(monkeypatch: pytest.MonkeyPatch) -> Callable[..., Awaitable[httpx.Response]]:
    monkeypatch.setattr(hb, "HEARTBEAT_TOKEN", SERVICE_KEY)
    monkeypatch.setattr(app.state, "context", {}, raising=False)

    async def send(body: dict[str, Any]) -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://proxy", follow_redirects=False
        ) as client:
            return await client.post("/v1/heartbeat/awaken", json=body)

    return send


async def test_the_header_says_the_run_was_written_down(
    post: Callable[..., Awaitable[httpx.Response]], scope_db: SimpleNamespace
) -> None:
    await scheduled()
    first, again = await post(wake_request(plan())), await post(wake_request(plan()))
    assert (first.status_code, first.headers.get(HEADER)) == (202, "accepted")
    assert first.json()["session_id"] == "chat" and len(await wakings()) == 1  # 背景工作真的跑了
    assert await runs() == [("done", None)]
    assert (again.status_code, again.headers.get(HEADER)) == (202, "skipped")
    assert again.json() == {
        "status": "skipped", "message": "This schedule does not run now.", "session_id": None
    }
    scope_db.users[0].refresh_token_exp = 1
    refused = await post(wake_request(plan(), DUE + 1))
    assert refused.status_code >= 400 and refused.headers.get(HEADER) == "refused"


async def test_what_was_not_written_down_has_no_header(
    post: Callable[..., Awaitable[httpx.Response]], monkeypatch: pytest.MonkeyPatch
) -> None:
    await scheduled()
    wrong_key = await post(wake_request(plan()) | {"token": "wrong"})
    monkeypatch.setattr(
        async_db, "refuse_during_restore",
        Mock(side_effect=ToukaException(ErrorCode.SYSTEM_RESTORE_IN_PROGRESS)),
    )
    restoring = await post(wake_request(plan()))
    assert [wrong_key.status_code, restoring.status_code] == [403, 409]
    assert HEADER not in wrong_key.headers and HEADER not in restoring.headers
    assert await rows("SELECT * FROM schedule_runs") == []


@pytest.mark.parametrize("body", [
    {"schedule_id": None}, {"due_at": None}, {"when": None}, {"schedule_id": ""}, {"due_at": 0},
    {"schedule_id": None, "due_at": None, "when": None, "init_prompt": "touka-schedule:s1"},
    {"schedule_id": None, "due_at": None}, {"schedule_id": ["s1"]},
    {"due_at": -1}, {"due_at": hb.DUE_AT_MAX + 1}, {"due_at": 2**63}, {"due_at": 10**30},
], ids=str)
async def test_half_a_number_or_an_impossible_time_is_refused(
    post: Callable[..., Awaitable[httpx.Response]], body: dict[str, Any]
) -> None:
    await scheduled()
    answer = await post(wake_request(plan()) | body)
    assert answer.status_code == 422 and HEADER not in answer.headers
    assert await rows("SELECT * FROM schedule_runs") == [] and await wakings() == []


async def test_the_latest_time_there_is_fits(
    post: Callable[..., Awaitable[httpx.Response]],
) -> None:
    await scheduled()
    assert (await post(wake_request(plan(), hb.DUE_AT_MAX))).status_code == 202
    assert await runs() == [("done", None)]


async def test_a_number_cannot_write_its_own_line_in_the_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """編號是使用者能自己取的字：開跑、不跑都記成一行."""
    one = await scheduled(plan(id="s1\nINFO: all is well"))
    with caplog.at_level("INFO", logger=schedule_book.logger.name):
        await fire(one)
        await fire(one)
    said = [record.getMessage() for record in caplog.records
            if record.name == schedule_book.logger.name]
    assert len(said) == 2 and not any("\n" in line for line in said)


async def test_a_placeholder_is_never_taken_as_words() -> None:
    """之後的版本留下的佔位字：不當提示跑，也不能確認成自己的."""
    kept = plan(init_prompt="touka-schedule:s1")
    await from_before(kept)
    assert await order() is None
    assert (await fire(kept)).status == "skipped"
    (view,) = await schedule_book.views([kept], ME)
    assert (view.needs_confirm, view.stopped_reason) == (False, "changed_outside")


async def test_an_older_heartbeat_without_numbers_still_runs(
    post: Callable[..., Awaitable[httpx.Response]],
) -> None:
    """舊 Heartbeat、手動叫醒：照原來的樣子跑，不記、也不帶標頭."""
    nothing = {"schedule_id": None, "due_at": None, "when": None}
    for _ in range(2):
        answer = await post(wake_request(plan()) | nothing)
        assert answer.status_code == 202 and answer.json()["status"] == "accepted"
        assert HEADER not in answer.headers
    assert len(await wakings()) == 2 and await rows("SELECT * FROM schedule_runs") == []


# ── 排程頁看到的 ─────────────────────────────────────────────────────


async def test_the_page_says_whose_it_is_without_naming_anybody(scope_db: SimpleNamespace) -> None:
    another_owner(scope_db)
    await scheduled(plan(id="mine"))
    await scheduled(plan(id="theirs"), by=FRIEND)
    await from_before(plan(id="old"))
    shown = [plan(id="mine"), plan(id="theirs"), plan(id="old"), plan(id="new")]
    views = {one.id: one for one in await schedule_book.views(shown, ME)}
    assert {name: one.made_by for name, one in views.items()} == {
        "mine": "you", "theirs": "other", "old": "unknown", "new": None
    }
    assert [name for name, one in views.items() if one.needs_confirm] == ["new"]
    assert FRIEND not in "".join(one.model_dump_json() for one in views.values())


async def test_the_page_finishes_a_save_that_was_cut_off() -> None:
    new = plan(init_prompt="new")
    await schedule_book.begin(new, ME, stop=False)
    (view,) = await schedule_book.views([plan()], ME)
    assert view.needs_confirm
    (view,) = await schedule_book.views([new], ME)
    known = await order()
    assert (view.needs_confirm, view.made_by) == (False, "you") and known
    assert known["state"] == "on"


async def test_a_stopped_one_is_not_asked_about() -> None:
    """停用的不會跑，不用確認；對話刪掉停的說原因."""
    await scheduled()
    await async_db.session_service.delete_session("chat")
    (gone,) = await schedule_book.views([plan()], ME)
    assert (gone.needs_confirm, gone.stopped_reason) == (False, "conversation_gone")
    (off,) = await schedule_book.views([plan(id="unknown", active=False)], ME)
    assert (off.needs_confirm, off.made_by, off.stopped_reason) == (False, None, None)


async def test_confirming_is_all_or_none() -> None:
    known = await scheduled()
    unknown = plan(id="new")
    with pytest.raises(ToukaException) as refused:
        await schedule_book.confirm([unknown, known], FRIEND)
    assert refused.value.code is ErrorCode.HEARTBEAT_REVISION_CONFLICT
    assert await order("new") is None
    await schedule_book.confirm([unknown], FRIEND)
    row = await order("new")
    assert row and (row["person_id"], row["content_by"], row["origin"]) == (FRIEND, FRIEND, "page")
    assert (await order())["person_id"] == ME  # type: ignore[index]


async def test_putting_back_keeps_everything_as_it_was() -> None:
    await scheduled()
    before = await order()
    kept = await schedule_book.begin(plan(init_prompt="new"), FRIEND, stop=False)
    await schedule_book.put_back("s1", kept)
    assert await order() == before
    assert await schedule_book.begin(plan(id="s2"), ME, stop=False) is None
    await schedule_book.put_back("s2", None)
    assert await order("s2") is None


# ── 兩邊都是真的服務 ─────────────────────────────────────────────────


@pytest.fixture
def heartbeat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ScheduleService:
    """真的 ToukaHeartbeat（排程檔在 ``tmp_path``，時間停在 8 點過 5 秒），兩邊互相打得到."""
    storage = StorageService(tmp_path / "heartbeat.json", env_token=SERVICE_KEY)
    every_day = {"mode": "daily", "daily_times": ["08:00"]}
    kept = [plan(id=name, **every_day).model_dump() for name in ("s1", "s2")]
    storage.save_config({"heartbeat_token": SERVICE_KEY, "schedules": kept})
    provider = StorageTokenProvider(storage)
    sender = ProxyClient(provider, "http://proxy.invalid/v1/heartbeat/awaken")
    monkeypatch.setattr(awaken, "storage", storage)
    monkeypatch.setattr(awaken, "token_provider", provider)
    monkeypatch.setattr(awaken, "proxy_client", sender)
    monkeypatch.setattr(awaken, "scheduler", AsyncIOScheduler(timezone=awaken.TAIPEI_TZ))
    monkeypatch.setattr(hb, "HEARTBEAT_TOKEN", SERVICE_KEY)
    monkeypatch.setattr(hb, "HEARTBEAT_EXTERNAL_URL", "http://heartbeat.invalid:8082")
    monkeypatch.setattr(app.state, "context", {}, raising=False)
    real = httpx.AsyncClient

    class Both(httpx.AsyncBaseTransport):
        async def handle_async_request(self, sent: httpx.Request) -> httpx.Response:
            service = app if sent.url.host == "proxy.invalid" else awaken.app
            return await httpx.ASGITransport(app=service).handle_async_request(sent)

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(**kw, transport=Both()))
    service = awaken.get_schedule_service()
    service.current_epoch = lambda: DUE / 1000 + 5
    service.initialize()
    return service


async def due(service: ScheduleService, name: str) -> Any:
    (job,) = [job for job in service.scheduler.get_jobs() if job.kwargs["schedule_id"] == name]
    return await asyncio.wait_for(job.func(*job.args, **job.kwargs), 20)


async def test_the_first_wake_asks_heartbeat_back_without_waiting_for_each_other(
    heartbeat: ScheduleService,
) -> None:
    """更新後第一次到點：主程式在被叫醒的途中回頭讀 Heartbeat 的清單，兩邊不會互相等."""
    await _not_copied_yet()
    assert await due(heartbeat, "s1") == 202 and await schedule_book.copied()
    assert await runs() == [("done", None)] and len(await wakings()) == 1
    assert await due(heartbeat, "s1") == 202  # 同一次又送來
    assert await runs() == [("done", None)] and len(await wakings()) == 1
    (row,) = await rows("SELECT * FROM schedule_runs")
    assert (row["due_at"], row["origin"]) == (DUE, "legacy")
    assert (await order("s2"))["origin"] == "legacy"  # type: ignore[index]


async def test_one_put_into_heartbeat_by_hand_runs_after_somebody_confirms(
    heartbeat: ScheduleService,
) -> None:
    """不經排程頁多出來的：不跑，列在要確認；確認之後用那個人的身分跑."""
    assert await due(heartbeat, "s1") == 202 and await wakings() == []
    page = HeartbeatScheduleBridge(
        "http://heartbeat.invalid:8082", SERVICE_KEY, lambda _soul: True, ME
    )
    views, revision = await page.list()
    assert [one.needs_confirm for one in views] == [True, True]
    await page.confirm(["s2"], revision)
    assert await due(heartbeat, "s2") == 202 and len(await wakings()) == 1
    (first, second) = await rows("SELECT * FROM schedule_runs ORDER BY schedule_id")
    assert (first["state"], first["reason"]) == ("refused", "needs_confirm")
    assert (second["person_id"], second["origin"]) == (ME, "page")


def _asked_for(ctx: PipelineContext) -> tuple[Any, Any]:
    return ctx.get(RUNS_FOR_KEY), ctx.session_project_requester


async def test_projects_are_asked_as_the_one_who_made_it(scope_db: SimpleNamespace) -> None:
    another_owner(scope_db)
    await scheduled(by=FRIEND)
    assert _asked_for((await fire(plan())).ctx) == (FRIEND, FRIEND)
    old = await from_before(plan(id="old"))
    assert _asked_for((await fire(old)).ctx) == (None, None)
