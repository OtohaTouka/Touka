"""對話、靈魂、帳號不在了，還原、匯出、清空時，排程的紀錄怎麼跟著變（ADR-0398）."""

from __future__ import annotations

import ast
import asyncio
import inspect
import logging
from typing import TYPE_CHECKING, Any

import pytest
from src.core.exceptions import ToukaException
from src.models.heartbeat_schedule import HeartbeatSchedule
from src.models.identity import AgentIdentity
from src.services import agent_leftovers, schedule_book
from src.services.heartbeat_schedule_bridge import HeartbeatScheduleBridge
from src.utils import async_db, schedules_db, sent_messages_db
from src.utils.agent_spellings import legacy_spellings
from src.utils.async_db import get_async_db, session_service
from src.utils.time_utils import get_current_epoch_ms

from tests.support.hook_wiring import SOUL
from tests.support.local_turn import PERSON
from tests.support.project_in_use import add_chat, change
from tests.support.schedule_bridge import ORIGIN, SERVICE_SECRET, auth, bridge_app, share
from tests.support.session_db import empty_session_db

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["bridge_app", "empty_session_db"]

HUMAN = AgentIdentity.for_role(agent_id=PERSON, role="Owner", is_human=True)
HOUR_MS = 3600 * 1000


def one(schedule_id: str, *, soul: str = SOUL.agent_id, at: str = "home") -> HeartbeatSchedule:
    mode = "home" if at == "home" else "independent"
    return HeartbeatSchedule(
        id=schedule_id, agent_id=soul, init_prompt="看信", session_mode=mode, session_id=at
    )


async def put(row: HeartbeatSchedule, person: str = PERSON) -> None:
    """他在排程頁存好的."""
    await schedule_book.begin(row, person, stop=False)
    await schedule_book.settle(str(row.id), active=True)


async def came(row: HeartbeatSchedule, due_at: int) -> schedule_book.Booked | None:
    return await schedule_book.admit(schedule_book.content_of(row), due_at)


async def rows(table: str) -> list[dict[str, Any]]:
    async with get_async_db() as db:
        return [dict(row) for row in await db.execute_fetchall(f"SELECT * FROM {table}")]  # noqa: S608


async def orders() -> dict[str, tuple[str, str | None]]:
    found = await rows("schedule_orders")
    return {row["schedule_id"]: (row["state"], row["stopped_reason"]) for row in found}


# ── 刪對話 ─────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.usefixtures("empty_session_db")
@pytest.mark.parametrize("how", ["conditional", "plain", "channel", "reset"])
async def test_deleting_the_conversation_a_schedule_is_set_to_stops_it(how: str) -> None:
    """只停指定那一段的；在家、在心跳頻道跑的、指定別段的照跑。重置也是."""
    gone = "touka.sns.v1.a" if how == "channel" else "gone"
    await add_chat("stays", None)
    await change("UPDATE user_sessions SET agent_id = 'Other'")
    await add_chat(gone, None)
    # 清掉這個靈魂自己的頻道時，它的排程整個不留；看得出「停」的是別的靈魂指到那裡的
    soul = "Other" if how == "channel" else SOUL.agent_id
    named = {"there": gone, "elsewhere": "stays", "home": "home", "pulse": "pulse_channel_default"}
    for schedule_id, at in named.items():
        await put(one(schedule_id, soul=soul, at=at))
    if how == "conditional":
        snapshot = await session_service.read_persistence_snapshot(gone, HUMAN)
        await session_service.conditional_delete_session(gone, snapshot.revision, HUMAN)
    elif how == "plain":
        await session_service.delete_session(gone)
    elif how == "channel":
        await session_service.release_agent_sessions(SOUL)
    else:
        await session_service.purge_agent_sessions(SOUL)
    assert await orders() == {
        "there": ("off", "conversation_gone"),
        "elsewhere": ("on", None),
        "home": ("on", None),
        "pulse": ("on", None),
    }


def _who_calls(*names: str) -> list[str]:
    """``async_db`` 裡哪幾個函式呼叫這幾個，一次算一個."""
    tree = ast.parse(inspect.getsource(async_db))
    return sorted(
        function.name
        for function in ast.walk(tree)
        if isinstance(function, ast.AsyncFunctionDef)
        for call in ast.walk(function)
        if isinstance(call, ast.Call) and ast.unparse(call.func) in names
    )


def test_every_place_that_removes_a_conversation_stops_its_schedules() -> None:
    """之後多一條刪對話的路，漏了這一句就會紅."""
    stops = _who_calls("schedules_db.stop_strays")
    assert stops == _who_calls("environment_changes_db.forget_strays")
    records = ("turn_records_db.forget_session", "turn_records_db.forget_agent")
    assert stops == _who_calls(*records)
    assert len(stops) == 4


# ── 靈魂不在了 ──────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.usefixtures("empty_session_db")
async def test_a_new_soul_of_the_same_name_does_not_take_over_the_schedules() -> None:
    """兩種寫法是同一個靈魂；同一個編號再來，也要重新確認."""
    for number, written in enumerate((*legacy_spellings(SOUL.agent_id), "Other")):
        row = one(f"job-{number}", soul=written)
        await put(row)
        assert await came(row, 5)
    await session_service.release_agent_sessions(SOUL)
    assert set(await orders()) == {"job-2"}
    assert [row["schedule_id"] for row in await rows("schedule_runs")] == ["job-2"]
    async with get_async_db() as db:
        await db.execute(schedules_db.MARK_COPIED)
        await db.commit()
    assert await came(one("job-0"), 6) is None


@pytest.mark.asyncio
@pytest.mark.usefixtures("empty_session_db")
async def test_a_soul_is_released_even_without_these_tables() -> None:
    await add_chat("talk", None)
    await change("DROP TABLE schedule_orders")
    released = await session_service.release_agent_sessions(SOUL)
    assert released.sessions == 1


# ── 還原 ───────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.usefixtures("empty_session_db")
@pytest.mark.parametrize("backup", ["this version", "before the tables", "very old"])
async def test_after_a_restore_every_schedule_waits_for_confirmation(backup: str) -> None:
    """備份帶回來的「誰排的」一律不算，也不再抄一次；很舊的備份連設定的表都沒有."""
    ours, theirs = one("ours"), one("theirs")
    await schedule_book.copy_once([theirs])
    await put(ours)
    assert await came(ours, 5)
    if backup != "this version":
        for table in ("schedule_orders", "schedule_runs", "schedule_people"):
            await change(f"DROP TABLE {table}")
        await change("DELETE FROM system_settings WHERE key = 'schedules_copied'")
    if backup == "very old":
        await change("DROP TABLE system_settings")
    await session_service.invalidate_restored_sessions()
    assert (await rows("schedule_orders"), await rows("schedule_runs")) == ([], [])
    await schedule_book.copy_once([ours, theirs])
    seen = await schedule_book.views([ours, theirs], PERSON)
    assert [(row.id, row.needs_confirm, row.made_by) for row in seen] == [
        ("ours", True, None),
        ("theirs", True, None),
    ]
    for row in (ours, theirs):
        assert await came(row, 6) is None


@pytest.mark.asyncio
@pytest.mark.usefixtures("empty_session_db")
async def test_an_older_version_can_restore_a_backup_with_these_tables() -> None:
    """舊版只放行一般的表和索引；多一個觸發器就整份還原不了."""
    async with get_async_db() as db:
        found = await db.execute_fetchall(
            "SELECT type, name FROM sqlite_master WHERE tbl_name LIKE 'schedule_%' "
            "AND sql IS NOT NULL ORDER BY name"
        )
        assert {row["type"] for row in found} <= {"table", "index"}
        assert {"schedule_orders", "schedule_people", "schedule_runs"} <= {
            row["name"] for row in found
        }
        await sent_messages_db.drop_foreign_schema(db)


# ── 刪帳號 ─────────────────────────────────────────────────────


def _two_owners(storage: Any, users_path: Path) -> None:
    """Alice 和 Bob 都管得到 Shared；一人排一個."""
    share(users_path)
    both = [one(name, soul="Shared") for name in ("of-alice", "of-bob")]
    config = storage.load_config()
    storage.save_config({**config, "schedules": [row.model_dump() for row in both]})
    asyncio.run(put(both[0], "alice"))
    asyncio.run(put(both[1], "bob"))
    asyncio.run(came(both[0], 5))


@pytest.fixture
def leaving(bridge_app, monkeypatch: pytest.MonkeyPatch):
    client, storage, _requests, controls, users_path = bridge_app
    monkeypatch.setattr(agent_leftovers, "HEARTBEAT_EXTERNAL_URL", ORIGIN)
    monkeypatch.setattr(agent_leftovers, "HEARTBEAT_TOKEN", SERVICE_SECRET)
    _two_owners(storage, users_path)
    return client, storage, controls


def _delete_alice(client: Any) -> None:
    response = client.delete("/v1/admin/users/alice", headers=auth("admin"))
    assert response.status_code == 200, response.text


def test_deleting_an_account_deletes_what_it_scheduled_and_nothing_else(leaving) -> None:
    client, storage, _controls = leaving
    asyncio.run(change("INSERT INTO schedule_people (user_id) VALUES ('alice'), ('bob')"))
    _delete_alice(client)
    assert [row["user_id"] for row in asyncio.run(rows("schedule_people"))] == ["bob"]
    assert [row["id"] for row in storage.load_config()["schedules"]] == ["of-bob"]
    assert asyncio.run(orders()) == {"of-bob": ("on", None)}
    assert asyncio.run(rows("schedule_runs")) == []
    assert asyncio.run(came(one("of-bob", soul="Shared"), 6))


@pytest.mark.parametrize("broken", ["heartbeat", "address"])
def test_a_schedule_heartbeat_would_not_delete_does_not_run(
    leaving, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, broken: str
) -> None:
    """帳號照刪；留下的只有編號與靈魂，另一位主人看得到、可以接手."""
    client, storage, controls = leaving
    if broken == "heartbeat":
        controls["timeout"] = True
    else:
        monkeypatch.setattr(agent_leftovers, "HEARTBEAT_EXTERNAL_URL", None)
    with caplog.at_level(logging.WARNING):
        _delete_alice(client)
    controls.clear()
    assert "of-alice" not in caplog.text
    assert len(storage.load_config()["schedules"]) == 2
    (left,) = [
        row for row in asyncio.run(rows("schedule_orders")) if row["schedule_id"] == "of-alice"
    ]
    assert (left["state"], left["agent_id"]) == ("off", "Shared")
    assert not any(left[name] for name in ("person_id", "content_by", "prompt_mark", "session_id"))
    assert asyncio.run(came(one("of-alice", soul="Shared"), 6)) is None
    listed = client.get("/v1/heartbeat/schedules", headers=auth("bob")).json()
    assert {row["id"]: row["needs_confirm"] for row in listed} == {
        "of-alice": True,
        "of-bob": False,
    }


async def _bob_takes_it_over(revision: str) -> HeartbeatSchedule | Exception:
    """Bob 在排程頁把 Alice 排的那個改成自己的."""
    bridge = HeartbeatScheduleBridge(ORIGIN, SERVICE_SECRET, lambda _soul: True, "bob")
    try:
        return await bridge.upsert(one("of-alice", soul="Shared"), revision)
    except ToukaException as exc:
        return exc


async def _the_list() -> str:
    return (await HeartbeatScheduleBridge(ORIGIN, SERVICE_SECRET, lambda _s: True).known())[1]


def test_a_save_that_fails_does_not_bring_a_deleted_person_back(
    leaving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bob 正在改 Alice 排的，這時刪掉 Alice，而 Heartbeat 說沒存：不把她那一列寫回去."""
    _client, storage, controls = leaving
    begin, started = schedule_book.begin, asyncio.Event()

    async def slow_begin(*asked: Any, **how: Any) -> Any:
        before = await begin(*asked, **how)
        started.set()
        await asyncio.sleep(0.3)
        return before

    def refused() -> None:  # 剛好有人在別處改了清單
        controls.clear()
        rows_now = [{**row, "interval_minutes": 7} for row in storage.load_config()["schedules"]]
        storage.save_config({**storage.load_config(), "schedules": rows_now})

    async def both() -> Any:
        saving = asyncio.create_task(_bob_takes_it_over(await _the_list()))
        await started.wait()
        await agent_leftovers.remove_schedules_of_person("alice")
        return await saving

    monkeypatch.setattr(schedule_book, "begin", slow_begin)
    controls["before_mutation"] = refused
    assert isinstance(asyncio.run(both()), ToukaException)
    assert asyncio.run(orders()) == {"of-bob": ("on", None)}
    assert [row["id"] for row in storage.load_config()["schedules"]] == ["of-bob"]


def test_nobody_takes_one_over_while_it_is_being_deleted(
    leaving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """刪到一半時 Bob 來存同一個：他要重來，不會說存好了、東西卻被刪掉."""
    _client, storage, _controls = leaving
    delete, started = HeartbeatScheduleBridge.delete_ids, asyncio.Event()

    async def slow_delete(self: HeartbeatScheduleBridge, identifiers: set[str]) -> int:
        started.set()
        await asyncio.sleep(0.3)
        return await delete(self, identifiers)

    async def both() -> Any:
        revision = await _the_list()
        leaving_now = asyncio.create_task(agent_leftovers.remove_schedules_of_person("alice"))
        await started.wait()
        answer = await _bob_takes_it_over(revision)
        await leaving_now
        return answer

    monkeypatch.setattr(HeartbeatScheduleBridge, "delete_ids", slow_delete)
    assert isinstance(asyncio.run(both()), ToukaException)
    assert asyncio.run(orders()) == {"of-bob": ("on", None)}
    assert [row["id"] for row in storage.load_config()["schedules"]] == ["of-bob"]


# ── 匯出、清空 ─────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.usefixtures("empty_session_db")
async def test_the_export_has_what_he_scheduled_and_when_it_ran() -> None:
    for schedule_id, person in (("mine", PERSON), ("theirs", "somebody else")):
        await put(one(schedule_id), person)
        assert await came(one(schedule_id), 5)
    async with get_async_db() as db:
        found = await schedules_db.of_person(db, PERSON)
    assert {name: [row["schedule_id"] for row in part] for name, part in found.items()} == {
        "orders": ["mine"],
        "runs": ["mine"],
    }
    assert not {"prompt_mark", "scope_token", "person_id", "account_mark"} & set(found["orders"][0])


@pytest.mark.asyncio
@pytest.mark.usefixtures("empty_session_db")
async def test_clearing_my_data_keeps_the_schedules_and_what_just_ran() -> None:
    """一小時內的留著：同一次再送來，還認得出已經跑過."""
    mine = one("mine")
    await put(mine)
    await put(one("theirs"), "somebody else")
    for due_at, row in ((5, mine), (6, mine), (7, one("theirs"))):
        booked = await came(row, due_at)
        assert booked
        await schedule_book.start(booked, "home")
        await schedule_book.note(booked, "done")
    long_ago = get_current_epoch_ms() - HOUR_MS - 1
    await change("UPDATE schedule_runs SET ended_at = ? WHERE due_at IN (5, 7)", long_ago)
    async with get_async_db() as db:
        await schedules_db.clear_runs(db, PERSON)
        await db.commit()
    assert [row["due_at"] for row in await rows("schedule_runs")] == [6, 7]
    assert await came(mine, 6) is None
    assert set(await orders()) == {"mine", "theirs"}
