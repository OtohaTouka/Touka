"""設定什麼時候變了（ADR-0397 第 1 步）：什麼算變、誰改的、什麼時候、要告訴誰；不知道的不說."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ConfigDict
from src.models.environment import ChangedBy, ChangeKind
from src.models.identity import AgentIdentity
from src.models.local_bridge import LocalLeaseReport
from src.services import environment_record as record_module
from src.services.local_folder_souls import folder_key
from src.utils import environment_changes_db, project_folders_db
from src.utils.agent_spellings import legacy_spellings
from src.utils.async_db import get_async_db

from tests.support.environment import (
    NEW,
    OLD,
    SOUL_NAME,
    START_MS,
    about_to_write,
    changes,
    computer,
    ended,
    said,
)
from tests.support.local_turn import LEASE, PERSON, place_of
from tests.support.project_in_use import add_project
from tests.support.session_db import empty_session_db

if TYPE_CHECKING:
    from pathlib import Path

    from tests.support.environment import Computer

__all__ = ["empty_session_db"]

pytestmark = pytest.mark.usefixtures("real_environment_record", "empty_session_db")

GAMES, NOTES = folder_key(place_of("Games")), folder_key(place_of("Notes"))
OTHER_LEASE = "M" * 22
RUN, WRITE, READ = "run", "write", "read"


@pytest.fixture
async def pc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, empty_session_db: Path) -> Computer:
    """看過一次的電腦：一個可以跑程式、可以上網的資料夾，已經給了一個靈魂."""
    made = await computer(tmp_path, monkeypatch)
    await made.poll()
    await made.folders("Games", online=("Games",))
    await made.give("Games")
    await _forget_rows()
    return made


async def _forget_rows() -> None:
    async with get_async_db() as db:
        await db.execute("DELETE FROM environment_changes")
        await db.commit()


async def _seen_at(kind: str) -> int:
    async with get_async_db() as db:
        rows = await db.execute_fetchall(
            "SELECT at_ms FROM environment_seen WHERE kind = ? AND scope = ?", (kind, PERSON)
        )
    ((at_ms,),) = rows
    return at_ms


async def _items_of(kind: str) -> dict[str, Any]:
    async with get_async_db() as db:
        rows = await db.execute_fetchall(
            "SELECT items FROM environment_seen WHERE kind = ? AND scope = ?", (kind, PERSON)
        )
    ((items,),) = rows
    return json.loads(items)


async def test_the_first_look_says_nothing_and_a_restart_remembers_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pc = await computer(tmp_path, monkeypatch)
    await pc.souls.add(PERSON, GAMES, "Games", [SOUL_NAME])
    pc.owned["other"] = [SOUL_NAME]
    await pc.poll(lease=LEASE)
    await pc.folders("Games", online=("Games",))
    assert await changes() == []
    pc.restart_touka()
    pc.clock.go(3600)
    await pc.poll(lease=LEASE)
    await pc.folders("Games", online=())
    assert await said() == [("network", "on", "off", "unknown")]
    (row,) = await changes()
    assert (row["after_ms"], row["since_ms"]) == (START_MS, START_MS + 3_600_000)


async def test_a_new_kind_says_nothing_the_first_time(pc: Computer) -> None:
    async with get_async_db() as db:
        await db.execute("DELETE FROM environment_seen WHERE kind IN ('folder', 'given')")
        await db.commit()
    pc.restart_touka()
    await pc.folders("Games", "Notes", online=("Games",))
    await pc.poll()
    assert await changes() == []


async def test_an_unreadable_past_is_not_a_first_look(
    pc: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    pc.restart_touka()
    with monkeypatch.context() as broken:
        broken.setattr(environment_changes_db, "start", AsyncMock(side_effect=OSError))
        await pc.poll()
        await pc.folders("Games", online=())
    assert await changes() == []
    await pc.look()
    assert await said() == [("network", "on", "off", "unknown")]


async def test_a_folder_opened_wider_narrower_and_taken_away(pc: Computer) -> None:
    for names, may in ((("Games", "Notes"), READ), (("Games", "Notes"), WRITE), (("Notes",), RUN)):
        await pc.folders(*names, may=may)
    rows = await changes("folder")
    assert [(row["name"], row["before"], row["value"], row["by"]) for row in rows] == [
        ("Games", "run", "read", "unknown"),
        ("Notes", "none", "read", "helper"),
        ("Games", "read", "write", "helper"),
        ("Notes", "read", "write", "helper"),
        ("Games", "write", "none", "unknown"),
        ("Notes", "write", "run", "helper"),
    ]
    # 完整的指紋（17 節第 1 點）：短的讀寫都不會過
    assert {row["subject"] for row in rows} == {GAMES, NOTES}
    assert rows[0]["told"] == {"souls": [SOUL_NAME], "projects": []}
    assert rows[1]["told"] == {"souls": [], "projects": []}  # 還沒給任何靈魂
    assert all(row["after_ms"] is None for row in rows)
    assert place_of("Games") not in str(rows)


async def test_who_is_told_is_everyone_who_had_it(pc: Computer) -> None:
    """名單先清掉了，上次看到的還在；專案裡的對話也算."""
    await add_project("p_one", "Games")
    await add_project("p_two", "Notes")
    await pc.souls.drop(PERSON, GAMES, None)
    await pc.souls.add(PERSON, GAMES, "Games", ["Soul"])
    await pc.folders()
    (row,) = await changes("folder")
    assert row["told"] == {"souls": ["Soul", SOUL_NAME], "projects": ["p_one"]}


async def test_who_is_told_is_looked_up_once_for_a_whole_look(
    pc: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一次少了很多資料夾時，不能每一筆都查一次：比的時候佔著鎖，重置和刪除在等."""
    await pc.folders("Games", "Notes", "More")
    await pc.give("Notes", soul="Soul")
    await _forget_rows()
    lookups = AsyncMock(side_effect=record_module.projects_using)
    monkeypatch.setattr(record_module, "projects_using", lookups)
    await pc.folders()
    told = {row["name"]: row["told"]["souls"] for row in await changes("folder")}
    assert told == {"Games": [SOUL_NAME], "Notes": ["Soul"], "More": []}
    assert lookups.await_count == 1
    await pc.souls.add(PERSON, NOTES, "Notes", [SOUL_NAME])  # 下一次比要重查
    await pc.folders("Notes")
    assert (await changes("folder"))[-1]["told"]["souls"] == ["Soul", SOUL_NAME]


async def test_nothing_is_recorded_while_the_projects_cannot_be_read(
    pc: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as broken:
        broken.setattr(project_folders_db, "listed_rows", AsyncMock(side_effect=OSError))
        await pc.folders("Games", may=READ)
        assert await changes() == []
    await add_project("p_one", "Games")
    await pc.look()
    assert (await changes("folder"))[0]["told"]["projects"] == ["p_one"]


async def test_a_folder_given_and_taken_back(pc: Computer) -> None:
    await pc.give("Games", soul="Soul")
    await pc.souls.drop(PERSON, GAMES, [SOUL_NAME])
    await pc.look()
    rows = await changes()
    assert [(row["soul"], row["value"], row["subject"], row["told"]) for row in rows] == [
        ("Soul", "yes", GAMES, None),
        (SOUL_NAME, "none", GAMES, None),
    ]
    assert {(row["person"], row["name"], row["kind"]) for row in rows} == {
        (PERSON, "Games", "given")
    }


async def test_a_soul_that_gets_another_owner(pc: Computer) -> None:
    pc.owned["other"] = [SOUL_NAME, "Not mine"]
    await pc.look()
    (row,) = await changes()
    kept = {key: row[key] for key in ("kind", "soul", "before", "value", "by", "subject", "name")}
    assert kept == {
        "kind": "shared", "soul": SOUL_NAME, "before": "none", "value": "yes", "by": "touka",
        "subject": "", "name": "",
    }  # fmt: skip
    pc.owned["other"] = []
    await pc.look()
    assert len(await changes()) == 1  # 又只有一個主人：能不能用看有沒有再給它


# ── 上網 ────────────────────────────────────────────────────────


async def test_the_order_of_that_day(pc: Computer) -> None:
    """新增不能上網的工作區並給靈魂，之後打開上網：不會多一句「上網關掉」."""
    await pc.folders("Games", "Notes", online=("Games",))
    await pc.give("Notes")
    await pc.folders("Games", "Notes", online=("Games", "Notes"))
    assert await said("given", "network") == [
        ("given", "none", "yes", "unknown"),
        ("network", "off", "on", "helper"),
    ]


async def test_a_new_folder_that_may_go_online_was_not_turned_on(pc: Computer) -> None:
    """從小幫手視窗第一次開成可以跑程式的，預設就可以上網（17 節第 7 點）."""
    await pc.folders("Games", "Notes", online=("Games", "Notes"))
    assert await said("network") == []
    await pc.folders("Games", "Notes", online=("Games",))
    assert await said("network") == [("network", "on", "off", "unknown")]


async def test_a_folder_that_no_longer_runs_programs_has_no_network_item(pc: Computer) -> None:
    """改成只能看之後，小幫手不再說它能不能上網：是「沒有這一項」，不是照舊（17 節第 8 點）."""
    await pc.folders("Games", may=READ, online=())
    await pc.folders("Games", online=())
    assert await said("network") == []
    assert [row["value"] for row in await changes("folder")] == ["read", "run"]


async def test_an_uncertain_network_is_left_alone(pc: Computer) -> None:
    pc.restart_touka()
    pc.clock.go(600)
    await pc.poll()
    await pc.folders("Games")  # 開放名單到了，上網的還沒到
    assert await said() == []
    pc.clock.go(30)
    await pc.poll()
    await pc.folders("Games", online=())
    (row,) = await changes()
    assert (row["before"], row["value"], row["after_ms"]) == ("on", "off", START_MS)


async def test_an_updated_helper_does_not_turn_anything_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pc = await computer(tmp_path, monkeypatch)
    await pc.poll(version=OLD)
    await pc.folders("Games")
    pc.clock.go(10)
    await pc.poll(version=NEW)
    await pc.folders("Games", online=("Games",))
    assert await said() == [("helper_version", OLD, NEW, "auto")]


# ── 不知道的不說 ─────────────────────────────────────────────────


async def test_paused_folders_come_back_as_they_were(pc: Computer) -> None:
    await pc.folders("Games", online=("Games",), usable=False)
    await pc.folders("Games", online=("Games",))
    await pc.folders("Games", online=("Games",), exposed=True)  # 小幫手的視窗被看見，全部停用
    assert await said() == [
        ("folder_usable", "yes", "no", "unknown"),
        ("folder_usable", "no", "yes", "unknown"),
        ("folder_usable", "yes", "no", "unknown"),
    ]


async def test_folders_left_out_of_the_list_are_not_gone(pc: Computer) -> None:
    await pc.folders("Games", "Notes", online=("Games",))
    await _forget_rows()
    await pc.folders("Notes", online=(), omitted=1)
    await pc.folders("Notes", "More", online=(), omitted=1)
    assert await changes() == []
    await pc.folders("Notes", "More", "Left out before", online=())
    assert await said() == [("folder", "run", "none", "unknown")]  # 只有整份都在時才知道 Games 沒了


async def test_lists_that_are_never_complete_do_not_grow_for_ever(pc: Computer) -> None:
    """沒列出來的照舊記著，但有上限：每份都換一批名稱時不會愈來愈大，一開始的還記得."""
    for number in range(20):
        names = [f"Folder {number} {one}" for one in range(64)]
        await pc.folders(*names, online=(), omitted=1)
    for kind in ("folder", "folder_usable", "network"):
        items = await _items_of(kind)
        assert 1_000 <= len(items) <= 1_000 + 64
        assert GAMES in items
    assert await changes() == []


async def test_an_incomplete_list_only_concerns_the_folders(pc: Computer) -> None:
    """有資料夾沒列出來時，給了誰、租約、版本照樣記."""
    await pc.poll()
    await pc.lease("none")
    await pc.folders("Notes", online=(), omitted=1)
    await pc.souls.drop(PERSON, GAMES, None)
    await pc.poll(lease=LEASE, version="0.20.0")
    assert await said() == [
        ("given", "yes", "none", "unknown"),
        ("lease", "none", "on", "helper"),
        ("helper_version", NEW, "0.20.0", "auto"),
    ]


async def test_an_empty_list_is_not_said_to_be_the_user(pc: Computer) -> None:
    await pc.folders()
    assert await said() == [("folder", "run", "none", "unknown")]


@pytest.mark.parametrize("quiet", [30, 100])
async def test_a_helper_that_is_away_changes_nothing(pc: Computer, quiet: int) -> None:
    pc.clock.go(quiet)
    await pc.look()
    assert await changes() == []


async def test_a_lost_connection_is_said_with_the_last_time_it_called(pc: Computer) -> None:
    pc.clock.go(121)
    await pc.look()
    await pc.look()
    (row,) = await changes()
    assert (row["kind"], row["before"], row["value"], row["by"]) == ("helper", "on", "off", "auto")
    assert (row["since_ms"], row["after_ms"]) == (START_MS, None)
    assert row["told"] == {"souls": [SOUL_NAME], "projects": []}
    pc.clock.go(60)
    await pc.poll()
    assert [one[1:] for one in await said()] == [("on", "off", "auto"), ("off", "on", "auto")]


async def test_an_outage_nobody_saw_is_written_when_it_calls_again(pc: Computer) -> None:
    pc.clock.go(600)
    await pc.poll()
    rows = await changes()
    assert [(row["value"], row["since_ms"], row["after_ms"]) for row in rows] == [
        ("off", START_MS, None),
        ("on", START_MS + 600_000, None),
    ]
    await pc.poll()
    assert len(await changes()) == 2


async def test_the_numbers_used_to_compare_are_not_kept_as_names(pc: Computer) -> None:
    """租約的編號、連上的時間只拿來比：不進變動，也就不會匯出."""
    await pc.poll()
    await pc.lease("none")
    await pc.poll(lease=LEASE)
    pc.clock.go(600)
    await pc.poll()
    await pc.lease("none")
    rows = await changes()
    assert [row["kind"] for row in rows] == ["lease", "helper", "helper", "lease"]
    assert {(row["subject"], row["name"]) for row in rows} == {("", "")}
    assert LEASE not in str(rows)


async def test_a_restarted_touka_waits_before_it_says_the_helper_is_gone(pc: Computer) -> None:
    pc.restart_touka()
    pc.clock.go(119)
    await pc.look()
    assert await changes() == []
    pc.clock.go(2)
    await pc.look()
    assert await said() == [("helper", "on", "off", "auto")]


# ── 租約 ────────────────────────────────────────────────────────


async def _start_lease(pc: Computer) -> None:
    await pc.poll()
    await pc.lease("none")
    await pc.poll(lease=LEASE)
    assert await said() == [("lease", "none", "on", "helper")]
    await _forget_rows()


@pytest.mark.parametrize(
    ("last_end", "by"),
    [
        (ended("stopped"), "helper"),
        (ended("touka"), "user"),
        (ended("clock"), "auto"),
        ({}, "unknown"),  # 小幫手重開就忘了原因
        (ended("stopped", OTHER_LEASE), "unknown"),  # 那是更早一個租約的原因
    ],
)
async def test_who_ended_the_lease_needs_its_own_reason(
    pc: Computer, last_end: dict[str, Any], by: str
) -> None:
    """17 節第 3 點."""
    await _start_lease(pc)
    await pc.poll()  # 輪詢沒帶租約還不算結束
    assert await said() == []
    await pc.lease("none", **last_end)
    assert await said() == [("lease", "on", "none", by)]
    assert (await changes())[0]["told"] == {"souls": [SOUL_NAME], "projects": []}


@pytest.mark.parametrize("state", ["unreadable", "unsaved"])
async def test_a_lease_the_helper_is_unsure_about_has_not_ended(pc: Computer, state: str) -> None:
    """17 節第 4 點：紀錄讀不到，或結束了還沒寫進檔（重開可能又出現）."""
    await _start_lease(pc)
    await pc.poll()
    await pc.lease(state, **ended("stopped"))
    assert await said() == []
    await pc.poll(lease=LEASE)
    assert await said() == []


async def test_a_lease_goes_on_while_the_account_cannot_be_read(pc: Computer) -> None:
    """17 節第 4 點：Touka 把輪詢帶的租約當成不算，小幫手回報仍然開著."""
    await _start_lease(pc)
    await pc.poll(lease=LEASE, refused=True)
    await pc.lease("active")
    await pc.poll(lease=LEASE, refused=True)
    assert await said() == []


async def test_a_lease_paused_and_running_again(pc: Computer) -> None:
    await _start_lease(pc)
    await pc.poll()
    await pc.lease("paused")
    await pc.poll(lease=LEASE)
    assert await said() == [
        ("lease", "on", "paused", "unknown"),
        ("lease", "paused", "on", "unknown"),
    ]


async def test_a_newer_helper_that_says_more_about_the_lease(pc: Computer) -> None:
    """輪詢帶的租約多了欄位：記在手上的那一份只拿編號與秒數，輪詢照常."""

    class More(LocalLeaseReport):
        model_config = ConfigDict(extra="allow")

    await pc.lease("none")
    told = More(id=LEASE, remaining_seconds=60, started_by="somebody")
    await pc.bridge.poll(pc.store.generation(), NEW, hold=0, lease=told)
    await pc.look()
    assert pc.bridge.lease_for_run() == LEASE
    assert await said() == [("lease", "none", "on", "helper")]


async def test_a_lease_that_ran_out_asleep_has_its_own_time(pc: Computer) -> None:
    await pc.poll()
    await pc.lease("none")
    await pc.poll(lease=LEASE, left=60)
    await _forget_rows()
    pc.clock.go(3600)
    await pc.poll()
    await pc.lease("none", **ended("expired"))
    (row,) = await changes("lease")
    assert (row["by"], row["since_ms"], row["after_ms"]) == ("auto", START_MS + 60_000, None)


async def test_a_helper_too_old_to_say_leaves_the_lease_open(pc: Computer) -> None:
    await pc.poll(version="0.17.0")
    await pc.poll(version="0.17.0", lease=LEASE)
    known = pc.clock.wall
    for _ in range(4):
        pc.clock.go(60)
        await pc.poll(version="0.17.0")
    assert await said("lease") == []
    await pc.poll()  # 更新了，說早就沒有租約：不是剛剛結束的
    await pc.lease("none")
    assert [row["after_ms"] for row in await changes("lease")] == [known]


async def test_a_lease_that_ended_during_an_outage_did_not_end_just_now(pc: Computer) -> None:
    await _start_lease(pc)
    known = pc.clock.wall
    pc.clock.go(600)
    await pc.poll()
    await pc.lease("none")
    assert [row["after_ms"] for row in await changes("lease")] == [known]


async def test_the_lease_only_concerns_folders_that_run_programs(pc: Computer) -> None:
    await pc.folders("Games", "Notes", may=READ)
    await pc.give("Notes", soul="Soul")
    await _forget_rows()
    await _start_lease(pc)
    await pc.poll(lease=LEASE)
    await pc.poll()
    await pc.lease("none")
    assert (await changes("lease"))[0]["told"] == {"souls": [], "projects": []}


# ── 配對與帳號 ───────────────────────────────────────────────────


async def test_unpairing_only_says_that(pc: Computer) -> None:
    pc.record.mark(PERSON, ChangeKind.PAIRING, ChangedBy.TOUKA)
    await pc.store.revoke()
    pc.bridge.invalidate(pc.store.generation())
    await pc.look()
    pc.clock.go(3600)
    await pc.look()
    assert await said() == [("pairing", "on", "none", "touka")]
    (row,) = await changes()
    assert (row["person"], row["told"]) == (PERSON, {"souls": [SOUL_NAME], "projects": []})
    await pc.store.create(PERSON)
    pc.bridge.invalidate(pc.store.generation())
    await pc.look()
    assert await said() == [
        ("pairing", "on", "none", "touka"),
        ("pairing", "none", "on", "unknown"),
    ]


async def test_nothing_is_compared_while_the_pairing_is_being_replaced(pc: Computer) -> None:
    await pc.store.create("other")
    await pc.look()
    assert await changes() == []
    pc.bridge.invalidate(pc.store.generation())
    await pc.look()
    rows = await changes()
    assert [(row["person"], row["kind"], row["value"]) for row in rows] == [
        (PERSON, "pairing", "none")
    ]


async def test_folders_of_the_next_person_are_not_put_on_the_one_before(
    pc: Computer, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """讀完配對檔之後剛好換了人，他的小幫手也回報了：手上那份是上一代的，不能用."""
    read = record_module._from_files(pc.record._seen)
    await pc.store.create("other")
    pc.bridge.invalidate(pc.store.generation())
    with monkeypatch.context() as only_received:
        only_received.setattr(pc, "look", AsyncMock())
        await pc.poll()
        await pc.folders("Secret")
    monkeypatch.setattr(record_module, "_from_files", lambda _seen: read)
    await pc.look()
    assert await changes() == []
    assert "Secret" not in str(await _items_of("folder"))
    assert "not recorded" not in caplog.text


async def test_an_unusable_pairing_file_is_not_an_unpairing(pc: Computer, tmp_path: Path) -> None:
    (tmp_path / "pairing.json").write_text("{", encoding="utf-8")
    await pc.look()
    assert await changes() == []


async def test_a_deleted_account_is_no_longer_followed(
    pc: Computer, caplog: pytest.LogCaptureFixture
) -> None:
    del pc.owned[PERSON]
    await pc.record.forget_person(PERSON)
    await pc.folders("Games", may=READ)
    assert await changes() == []
    assert "not recorded" not in caplog.text


async def test_what_a_deleted_account_left_behind_is_cleared_later(
    pc: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """刪帳號那時資料庫正忙、沒刪成：下次比就刪掉，也不會替他多寫一筆「解除配對」."""
    await pc.folders("Games", may=READ)
    assert await said("folder") == [("folder", "run", "read", "unknown")]
    del pc.owned[PERSON]
    with monkeypatch.context() as busy:
        busy.setattr(environment_changes_db, "forget_person", AsyncMock(side_effect=OSError))
        with pytest.raises(OSError):
            await pc.record.forget_person(PERSON)
    await pc.look()
    assert await changes() == []
    async with get_async_db() as db:
        assert await db.execute_fetchall("SELECT * FROM environment_seen") == []


# ── 誰改的、什麼時候 ──────────────────────────────────────────────


async def test_a_mark_says_who_pressed_and_only_for_a_minute(pc: Computer) -> None:
    pc.record.mark(PERSON, GAMES, ChangedBy.USER)
    await pc.folders("Games", "Notes", online=("Notes",))
    assert await said("network") == [("network", "on", "off", "user")]
    pc.clock.go(61)
    await pc.poll()
    await pc.folders("Games", "Notes", may=READ)
    assert [(row["name"], row["by"]) for row in (await changes("folder"))[1:]] == [
        ("Games", "unknown"),
        ("Notes", "unknown"),
    ]


async def test_what_was_pressed_has_an_exact_time(pc: Computer) -> None:
    """上次比是很久以前，但按的時間知道."""
    pc.clock.go(600)
    pc.record.mark(PERSON, GAMES, ChangedBy.USER)
    await pc.poll()
    await pc.folders("Games", may=READ)
    (row,) = await changes("folder")
    assert (row["by"], row["since_ms"], row["after_ms"]) == ("user", START_MS + 600_000, None)


async def test_a_click_does_not_give_its_time_to_what_somebody_else_did(pc: Computer) -> None:
    """按的是縮小，看到的是放寬：不是那次按的，時間也不能用那次的."""
    await pc.folders("Games", may=READ)
    known = pc.clock.wall
    pc.clock.go(600)
    pc.record.mark(PERSON, GAMES, ChangedBy.USER)
    await pc.poll()
    await pc.folders("Games")
    row = (await changes("folder"))[-1]
    assert (row["value"], row["by"], row["after_ms"]) == ("run", "helper", known)


async def test_a_soul_that_is_gone_is_not_told_because_of_an_earlier_click(pc: Computer) -> None:
    """按了縮小、結果不明，接著刪掉靈魂：登記裡帶著的名單也不能再用."""
    await pc.record.mark_folder(PERSON, GAMES)
    await pc.souls.forget_soul(AgentIdentity(agent_id=SOUL_NAME))
    await _forget(pc, SOUL_NAME, gone=True)
    await pc.folders()
    (row,) = await changes("folder")
    assert row["told"] == {"souls": [], "projects": []}


async def test_only_the_helper_can_open_more(pc: Computer) -> None:
    """Touka 只能縮小：剛在 Touka 按過，接著看到放寬也是小幫手視窗按的；暫停不算誰改的."""
    await pc.folders("Games", may=READ)
    pc.record.mark(PERSON, GAMES, ChangedBy.USER)
    await pc.folders("Games", online=())
    await pc.folders("Games", online=("Games",))
    await pc.folders("Games", online=("Games",), usable=False)
    assert [(kind, by) for kind, _, _, by in (await said())[1:]] == [
        ("folder", "helper"),
        ("network", "helper"),
        ("folder_usable", "unknown"),
    ]


async def test_the_audience_taken_before_goes_with_the_mark(pc: Computer) -> None:
    """17 節第 2 點：清完名單之後回報才到，也知道要告訴誰."""
    await add_project("p_one", "Games")
    await pc.record.mark_folder(PERSON, GAMES)
    await pc.souls.drop(PERSON, GAMES, None)
    await pc.look()  # 這一次比過之後，上次看到的也沒有它了
    async with get_async_db() as db:
        await db.execute("DELETE FROM project_local_folders")
        await db.commit()
    await pc.folders()
    (row,) = await changes("folder")
    assert row["told"] == {"souls": [SOUL_NAME], "projects": ["p_one"]}
    assert row["by"] == "user"


async def test_looking_up_the_audience_never_holds_the_request(
    pc: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(record_module, "WAIT_SECONDS", 0.02)
    stuck = Mock(side_effect=lambda _person: asyncio.sleep(60))
    monkeypatch.setattr(record_module, "projects_using", stuck)
    async with asyncio.timeout(2):
        await pc.record.mark_folder(PERSON, GAMES)
    assert stuck.call_count == 1
    monkeypatch.setattr(record_module, "projects_using", AsyncMock(side_effect=OSError))
    await pc.record.mark_folder(PERSON, GAMES)
    monkeypatch.setattr(record_module, "projects_using", AsyncMock(return_value={}))
    await pc.folders("Games", may=READ)
    assert [row["by"] for row in await changes("folder")] == ["user"]


async def test_the_time_is_exact_only_when_the_last_look_was_recent(pc: Computer) -> None:
    pc.clock.go(90)
    await pc.poll()
    await pc.folders("Games", may=WRITE)
    pc.clock.go(91)
    await pc.poll()
    await pc.folders("Games", may=READ)
    rows = await changes("folder")
    assert [(row["since_ms"], row["after_ms"]) for row in rows] == [
        (START_MS + 90_000, None),
        (START_MS + 181_000, START_MS + 90_000),
    ]


async def test_looks_that_found_nothing_keep_the_time_exact(pc: Computer) -> None:
    """一直有在比、只是沒有變：下一次變動的時間仍然是準的，不是從很久以前算起."""
    for may in [RUN] * 10 + [READ]:
        pc.clock.go(30)
        await pc.poll()
        await pc.folders("Games", may=may)
    [row] = await changes("folder")
    assert (row["value"], row["since_ms"], row["after_ms"]) == ("read", pc.clock.wall, None)


async def test_a_clock_set_back_keeps_the_order(pc: Computer) -> None:
    await pc.folders("Games", may=WRITE)
    pc.clock.wall -= 3_600_000
    await pc.folders("Games", may=READ)
    pc.restart_touka()
    pc.clock.go(100)
    await pc.poll()
    await pc.folders("Games", may=WRITE)
    rows = await changes("folder")
    assert [row["value"] for row in rows] == ["write", "read", "write"]
    assert rows[0]["seq"] < rows[1]["seq"] < rows[2]["seq"]
    assert rows[0]["since_ms"] > rows[1]["since_ms"]
    assert all(row["after_ms"] is None or row["after_ms"] <= row["since_ms"] for row in rows)


async def test_a_clock_set_back_while_touka_was_stopped_leaves_the_time_open(pc: Computer) -> None:
    """停了多久看不出來：不能當成剛剛才變的."""
    pc.restart_touka()
    pc.clock.go(36_000)
    pc.clock.wall -= 39_600_000
    await pc.poll()
    await pc.folders("Games", may=READ)
    (row,) = await changes("folder")
    assert row["after_ms"] == row["since_ms"] == pc.clock.wall


async def test_a_time_that_has_not_come_yet_is_not_written(pc: Computer) -> None:
    """租約自己知道什麼時候到期，但電腦的時鐘後來往回調了."""
    await pc.poll()
    await pc.lease("none")
    await pc.poll(lease=LEASE, left=60)
    pc.clock.go(100)
    pc.clock.wall -= 3_600_000
    await pc.poll()
    await pc.lease("none", **ended("expired"))
    assert (await changes("lease"))[-1]["since_ms"] == pc.clock.wall


async def test_the_last_look_is_saved_every_ten_minutes_not_every_time(pc: Computer) -> None:
    first = await _seen_at("folder")
    pc.clock.go(30)
    await pc.poll()
    await pc.folders("Games", online=("Games",))
    assert await _seen_at("folder") == first
    pc.clock.go(600)
    await pc.poll()
    await pc.folders("Games", online=("Games",))
    assert await _seen_at("folder") == START_MS + 630_000


# ── 同時、忙、失敗 ────────────────────────────────────────────────


@contextlib.asynccontextmanager
async def _writing(monkeypatch: pytest.MonkeyPatch) -> Any:
    """寫到一半停住；交出「開始寫了」和「可以寫完了」."""
    started, go_on, save = asyncio.Event(), asyncio.Event(), environment_changes_db.save

    async def slow(*args: Any) -> None:
        started.set()
        await go_on.wait()
        await save(*args)

    with monkeypatch.context() as slowly:
        slowly.setattr(environment_changes_db, "save", slow)
        async with asyncio.timeout(20):  # 一直沒有要寫的時候要失敗，不要停在那裡
            yield started, go_on


@pytest.mark.parametrize("report_first", [True, False])
async def test_two_looks_at_one_change_write_it_once(
    pc: Computer, monkeypatch: pytest.MonkeyPatch, *, report_first: bool
) -> None:
    """從 Touka 按的那一次和小幫手的回報同時看到同一個變動：一筆，是使用者改的."""
    pc.record.mark(PERSON, GAMES, ChangedBy.USER)
    async with _writing(monkeypatch) as (started, go_on):
        report = pc.folders("Games", may=READ)
        if report_first:
            first = asyncio.create_task(report)
            await started.wait()
            second = asyncio.create_task(pc.look())
        else:
            look = pc.record._look
            monkeypatch.setattr(pc.record, "_look", AsyncMock())
            await report  # 收下了，還沒比
            monkeypatch.setattr(pc.record, "_look", look)
            first = asyncio.create_task(pc.look())
            await started.wait()
            second = asyncio.create_task(pc.look())
        await asyncio.sleep(0)
        go_on.set()
        await asyncio.gather(first, second)
    assert await said() == [("folder", "run", "read", "user")]


async def test_calls_while_one_is_waiting_do_not_pile_up(
    pc: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """17 節第 5 點：資料庫忙的時候，輪詢每 5 秒一次也只排一個；排著的那個看得到最後的樣子."""
    looks = AsyncMock(side_effect=pc.record._compare_with_now)
    monkeypatch.setattr(pc.record, "_compare_with_now", looks)
    with monkeypatch.context() as only_received:
        only_received.setattr(pc, "look", AsyncMock())
        await pc.folders("Games", may=WRITE)
    async with _writing(monkeypatch) as (started, go_on):
        first = pc.record.look_soon()
        await started.wait()
        waiting = {pc.record.look_soon() for _ in range(20)}
        assert len(waiting) == 1
        assert first not in waiting  # 正在寫的那個已經讀過了，看不到接下來變的
        report = pc.bridge._report
        assert report is not None
        read_only = [one.model_copy(update={"writable": False}) for one in report.folders]
        monkeypatch.setattr(pc.bridge, "_report", _with(report, folders=read_only))
        go_on.set()
        await asyncio.gather(first, *waiting)
    assert looks.await_count == 2
    assert [row["value"] for row in await changes("folder")] == ["write", "read"]


def _with(report: Any, **fields: Any) -> Any:
    return type(report)(**(vars(report) | fields))


async def test_a_change_that_could_not_be_written_is_written_later(
    pc: Computer, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with monkeypatch.context() as broken, caplog.at_level(logging.WARNING):
        broken.setattr(environment_changes_db, "save", AsyncMock(side_effect=OSError("Games")))
        await pc.folders("Games", may=READ)
        pc.clock.go(600)
        await pc.poll()
        await pc.folders("Games", may=READ)
    assert await changes() == []
    noted = [one.getMessage() for one in caplog.records if one.name == record_module.__name__]
    assert noted == ["Setting changes are not recorded (OSError)"]  # 一次，沒有名稱
    await pc.look()
    rows = await changes("folder")
    assert [(row["value"], row["after_ms"]) for row in rows] == [("read", START_MS)]


async def test_looking_waits_a_second_at_most_and_finishes_behind(
    pc: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(record_module, "WAIT_SECONDS", 0.02)
    look = pc.record._look
    monkeypatch.setattr(pc.record, "_look", AsyncMock())
    await pc.folders("Games", may=READ)
    monkeypatch.setattr(pc.record, "_look", look)
    async with _writing(monkeypatch) as (started, go_on):
        async with asyncio.timeout(5):
            await pc.record.look()
            await started.wait()
        behind = pc.record._lock
        assert behind.locked()
        go_on.set()
        async with behind:
            pass
    assert await said() == [("folder", "run", "read", "unknown")]


async def test_a_restored_database_is_read_again(pc: Computer) -> None:
    async with get_async_db() as db:
        await db.execute(
            "UPDATE environment_seen SET items = replace(items, '\"run\"', '\"read\"') "
            "WHERE kind = 'folder'"
        )
        await db.commit()
    await pc.look()
    assert await changes() == []
    pc.record.read_again()
    await pc.look()
    assert await said() == [("folder", "read", "run", "helper")]


async def test_a_restore_while_reading_is_read_once_more(
    pc: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """讀到一半資料庫被換掉：這次讀到的可能是舊的，下一次要再讀."""
    start, reads = environment_changes_db.start, list[int]()

    async def replaced_meanwhile(*args: Any) -> Any:
        seen = await start(*args)
        reads.append(1)
        if len(reads) == 1:
            pc.record.read_again()
        return seen

    monkeypatch.setattr(environment_changes_db, "start", replaced_meanwhile)
    pc.record.read_again()
    for _ in range(3):
        await pc.look()
    assert len(reads) == 2


async def test_a_forgotten_soul_is_not_told_it_got_or_lost_anything(pc: Computer) -> None:
    """重置的還能用那些資料夾，不是剛給它；刪掉的不再出現."""
    await pc.give("Games", soul="Soul")
    await _forget(pc, SOUL_NAME, gone=False)
    await pc.souls.forget_soul(AgentIdentity(agent_id="Soul"))
    await _forget(pc, "Soul", gone=True)
    await pc.look()
    assert await changes() == []


async def _forget(pc: Computer, soul: str, *, gone: bool) -> None:
    async with pc.record.set_aside(), get_async_db() as db:
        await environment_changes_db.forget_soul(db, legacy_spellings(soul), gone=gone)
        await db.commit()


async def test_a_look_that_is_writing_finishes_before_a_soul_is_forgotten(
    pc: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """先刪再寫的話，刪掉的靈魂會多一筆，同名的新靈魂聽得到."""
    await pc.souls.forget_soul(AgentIdentity(agent_id=SOUL_NAME))
    async with about_to_write(monkeypatch) as (compared, go_on):
        look = asyncio.create_task(pc.look())
        await compared.wait()
        forget = asyncio.create_task(_forget(pc, SOUL_NAME, gone=True))
        await asyncio.sleep(0.2)
        go_on.set()
        await asyncio.gather(look, forget)
    await pc.look()
    assert await changes() == []
