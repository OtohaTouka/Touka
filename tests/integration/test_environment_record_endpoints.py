"""從端點走完整條路（ADR-0397 第 1 步）：在 Touka 按的、小幫手送來的都記得下來；記不下來也不耽誤."""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from src.main import app
from src.models.identity import AgentIdentity
from src.models.local_bridge import PROTOCOL_VERSION, LocalJobResult
from src.models.system_restore import RestoreStatus
from src.routers import admin as admin_module
from src.routers import local_bridge as router_module
from src.routers import system
from src.services import agent_leftovers, local_folder_settings, local_folder_souls
from src.services import environment_record as record_module
from src.services.agent_reset import primitives
from src.services.identity_router import get_verified_identity
from src.services.local_folder_souls import folder_key
from src.utils.async_db import get_async_db

from tests.support.environment import (
    NEW,
    SOUL_NAME,
    about_to_write,
    changes,
    computer,
    ended,
    said,
)
from tests.support.local_turn import (
    LEASE,
    PERSON,
    folder_report,
    lease_seen,
    place_of,
    run_report,
)
from tests.support.project_in_use import add_project, busy_database, change
from tests.support.session_db import empty_session_db
from tests.support.session_scope import ui_save

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from tests.support.environment import Computer

__all__ = ["empty_session_db"]

pytestmark = pytest.mark.usefixtures("real_environment_record", "empty_session_db")

BRIDGE: Final = "/v1/local-bridge"
ORIGIN: Final = {"Origin": "http://localhost:3001"}
GAMES: Final = folder_key(place_of("Games"))
SRC: Final = Path(record_module.__file__).parents[1]


def human(name: str) -> AgentIdentity:
    return AgentIdentity.for_role(name, "admin", is_human=True)


@pytest.fixture
async def pc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, empty_session_db: Path
) -> AsyncIterator[Computer]:
    """看過一次的電腦：可以跑程式、可以上網的「Games」給了一個靈魂，也在一個專案裡."""
    made = await computer(tmp_path, monkeypatch)
    monkeypatch.setattr(router_module, "POLL_HOLD_SECONDS", 0)
    monkeypatch.setattr(router_module, "read_paired_account", lambda _who: "ok")
    settings = local_folder_settings
    monkeypatch.setattr(settings.soul_io, "list_soul_ids", lambda: [SOUL_NAME, "Soul"])
    monkeypatch.setattr(settings.soul_service, "get_soul_config", lambda _soul: {})
    monkeypatch.setattr(settings, "souls_of_others", lambda _who: frozenset(made.owned["other"]))
    app.dependency_overrides[get_verified_identity] = lambda: human(PERSON)
    await add_project("p_one", "Games")
    await made.poll()
    await made.folders("Games", online=("Games",))
    await made.give("Games")
    await change("DELETE FROM environment_changes")
    yield made
    app.dependency_overrides.clear()


async def ask(method: str, url: str, body: Any = None, headers: Any = ORIGIN) -> Any:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, url, json=body, headers=headers)


async def tell(pc: Computer, url: str, body: Any) -> Any:
    """小幫手送來的；記變動的那一份在背景做完才回."""
    record = pc.store.current()
    app.dependency_overrides[router_module._require_local_helper_token] = lambda: record
    answer = await ask("POST", f"{BRIDGE}/{url}", body, {})
    await pc.look()
    return answer


POLL: Final = {"protocol": PROTOCOL_VERSION, "helper_version": NEW, "helper_nonce": "N" * 22}


def _answers(pc: Computer, monkeypatch: pytest.MonkeyPatch, answer: LocalJobResult) -> None:
    monkeypatch.setattr(pc.bridge, "submit", AsyncMock(return_value=answer))


def done(**data: Any) -> LocalJobResult:
    return LocalJobResult(status="ok", data={"instance": "I" * 22, "name": "Games"} | data)


async def revoke(what: str) -> Any:
    body = {"name": "Games", "path": place_of("Games"), "change": what}
    return await ask("POST", f"{BRIDGE}/folders/revoke", body)


# ── 在 Touka 按的 ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("what", "data", "row"),
    [
        ("remove", {"removed": True}, ("folder", "run", "none", "user")),
        ("read_only", {"writable": False}, ("folder", "run", "read", "user")),
        ("no_network", {"network": False}, ("network", "on", "off", "user")),
    ],
)
async def test_making_a_folder_smaller_from_touka(
    pc: Computer, monkeypatch: pytest.MonkeyPatch, what: str, data: dict[str, bool], row: Any
) -> None:
    _answers(pc, monkeypatch, done(revision=pc.revision + 1, **data))
    assert (await revoke(what)).json()["status"] == "done"
    assert await said("folder", "network") == [row]
    (kept,) = await changes("folder", "network")
    assert kept["told"] == {"souls": [SOUL_NAME], "projects": ["p_one"]}
    assert (kept["person"], kept["subject"], kept["after_ms"]) == (PERSON, GAMES, None)


async def test_a_folder_taken_out_right_after_the_helper_restarted(
    pc: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """17 節第 2 點：啟動編號不同，當下比不出來；回報來時名單和專案都已經清掉了."""
    _answers(pc, monkeypatch, done(instance="J" * 22, revision=1, removed=True))
    assert (await revoke("remove")).json()["projects"] == ["Name of p_one"]
    assert await changes("folder") == []
    assert [(row["kind"], row["soul"], row["by"]) for row in await changes()] == [
        ("given", SOUL_NAME, "user")
    ]
    gone = folder_report().model_copy(update={"instance": "J" * 22, "revision": 1})
    await tell(pc, "folder-report", gone.model_dump())
    (row,) = await changes("folder")
    assert (row["value"], row["by"]) == ("none", "user")
    assert row["told"] == {"souls": [SOUL_NAME], "projects": ["p_one"]}


async def test_the_report_that_comes_before_the_answer(
    pc: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def report_first(*_args: Any, **_more: Any) -> LocalJobResult:
        await pc.folders()
        return done(revision=pc.revision, removed=True)

    monkeypatch.setattr(pc.bridge, "submit", report_first)
    await revoke("remove")
    (row,) = await changes("folder")
    assert (row["by"], row["told"]["souls"]) == ("user", [SOUL_NAME])


@pytest.mark.parametrize(
    ("code", "by"),
    [
        ("helper_offline", "unknown"),
        ("not_found", "unknown"),
        ("result_unknown", "user"),
        ("stopped_not_saved", "user"),
        ("io_error", "user"),
        ("something new", "user"),
    ],
)
async def test_a_revoke_that_did_nothing_is_not_remembered(
    pc: Computer, monkeypatch: pytest.MonkeyPatch, code: str, by: str
) -> None:
    """17 節第 6 點：接著看到的縮小，只有不確定做了沒有時才算是他按的."""
    _answers(pc, monkeypatch, LocalJobResult(status="error", code=code))
    assert (await revoke("read_only")).json()["status"] == "error"
    assert await changes() == []
    await pc.folders("Games", may="read")
    assert await said("folder") == [("folder", "run", "read", by)]


async def test_given_and_taken_back_in_the_settings_page(pc: Computer) -> None:
    body = {"id": GAMES, "souls": ["Soul"]}
    for url in ("folders/souls", "folders/souls/remove"):
        answer = await ask("POST", f"{BRIDGE}/{url}", body)
        assert answer.status_code == 200, answer.text
        for _ in range(2):
            pc.clock.go(60)  # 給的那一次登記過了，收回的要自己登記
            await pc.poll()
    assert [(row["soul"], row["value"], row["by"]) for row in await changes()] == [
        ("Soul", "yes", "user"),
        ("Soul", "none", "user"),
    ]


@pytest.mark.parametrize("saved", [True, False])
@pytest.mark.parametrize(
    ("url", "soul"), [("folders/souls", "Soul"), ("folders/souls/remove", SOUL_NAME)]
)
async def test_choosing_souls_says_nothing_about_the_folder_itself(
    pc: Computer, monkeypatch: pytest.MonkeyPatch, url: str, soul: str, *, saved: bool
) -> None:
    """按的是給誰用，不管有沒有存成；接著看到資料夾變窄是別的事，不是他在 Touka 按的."""
    with monkeypatch.context() as disk:
        if not saved:
            broken = Mock(side_effect=OSError)
            disk.setattr(local_folder_souls.resource_manager, "write_json", broken)
        answer = await ask("POST", f"{BRIDGE}/{url}", {"id": GAMES, "souls": [soul]})
    assert answer.status_code == (200 if saved else 503)
    pc.clock.go(30)
    await pc.poll()
    await pc.folders("Games", may="read")
    assert await said("folder") == [("folder", "run", "read", "unknown")]


async def test_a_soul_that_gets_another_owner(
    pc: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    pc.owned["other"] = [SOUL_NAME]
    await local_folder_settings.forget_shared()
    assert [(row["kind"], row["soul"], row["value"], row["by"]) for row in await changes()] == [
        ("given", SOUL_NAME, "none", "touka"),
        ("shared", SOUL_NAME, "yes", "touka"),
    ]


async def test_ending_the_lease_from_touka(pc: Computer) -> None:
    lease = {"id": LEASE, "remaining_seconds": 3600}
    await tell(pc, "poll", POLL | {"lease": lease})
    await change("DELETE FROM environment_changes")
    answer = await ask("POST", f"{BRIDGE}/lease/end", {"lease_id": "M" * 22})
    assert answer.json()["status"] == "changed"
    assert (PERSON, "lease") not in pc.record._marks
    answer = await ask("POST", f"{BRIDGE}/lease/end", {"lease_id": LEASE})
    assert answer.json()["status"] == "ending"
    await tell(pc, "poll", POLL)
    assert await changes() == []  # 小幫手還沒說結束
    report = run_report(lease=lease_seen("none"))  # 沒有寫原因
    await tell(pc, "run-report", report.model_dump())
    assert await said() == [("lease", "on", "none", "user")]


@pytest.mark.parametrize(("who", "by"), [(PERSON, "user"), ("other", "touka")])
async def test_unpairing_and_who_pressed_it(pc: Computer, who: str, by: str) -> None:
    app.dependency_overrides[get_verified_identity] = lambda: human(who)
    assert (await ask("DELETE", f"{BRIDGE}/pairing")).status_code == 200
    (row,) = await changes()
    assert (row["kind"], row["value"], row["by"], row["person"]) == ("pairing", "none", by, PERSON)
    assert row["told"] == {"souls": [SOUL_NAME], "projects": ["p_one"]}


async def test_pairing_with_somebody_else(pc: Computer) -> None:
    app.dependency_overrides[get_verified_identity] = lambda: human("other")
    assert (await ask("POST", f"{BRIDGE}/pairing")).status_code == 200
    assert [(row["person"], row["value"], row["by"]) for row in await changes()] == [
        (PERSON, "none", "touka")
    ]
    assert (await changes())[0]["told"]["projects"] == ["p_one"]


async def test_a_new_pairing_code_for_the_same_person_says_nothing(pc: Computer) -> None:
    """設定是同一台、同一個人的，換配對碼不會洗掉紀錄，也不是解除."""
    assert (await ask("POST", f"{BRIDGE}/pairing")).status_code == 200
    await pc.poll()
    await pc.folders("Games", online=())
    assert await said("pairing", "folder", "given") == []
    assert await said("network") == [("network", "on", "off", "unknown")]


# ── 小幫手送來的 ──────────────────────────────────────────────────


async def test_what_the_helper_sends_is_compared(pc: Computer) -> None:
    before = run_report(revision=0, lease=lease_seen("none"))
    assert (await tell(pc, "run-report", before.model_dump())).status_code == 200
    lease = {"id": LEASE, "remaining_seconds": 3600}
    assert (await tell(pc, "poll", POLL | {"lease": lease})).status_code == 200
    assert (await tell(pc, "poll", POLL | {"helper_version": "0.20.0"})).status_code == 200
    report = run_report(lease=lease_seen("none", **ended("stopped")))
    assert (await tell(pc, "run-report", report.model_dump())).status_code == 200
    pc.revision += 1
    network = {
        "protocol": 5, "instance": "I" * 22, "revision": pc.revision - 1, "workspace": None,
        "folders": [{"path": place_of("Games"), "network": False}],
    }  # fmt: skip
    assert (await tell(pc, "network-report", network)).status_code == 200
    listed = folder_report("Games", executable=False).model_copy(update={"revision": pc.revision})
    assert (await tell(pc, "folder-report", listed.model_dump())).status_code == 200
    assert await said() == [
        ("lease", "none", "on", "helper"),
        ("helper_version", NEW, "0.20.0", "auto"),
        ("lease", "on", "none", "helper"),
        ("network", "on", "off", "unknown"),
        ("folder", "run", "write", "unknown"),
    ]


@pytest.mark.parametrize("url", ["poll", "folder-report", "network-report", "run-report"])
async def test_every_message_from_the_helper_asks_for_a_look(
    pc: Computer, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    """輪詢的要在等工作的那幾秒之前就排好，不然剛連上、剛開始租約要等到下一次."""
    order: list[str] = []
    poll = pc.bridge.poll

    async def noted(*args: Any, **more: Any) -> Any:
        order.append("poll")
        return await poll(*args, **more)

    monkeypatch.setattr(pc.bridge, "poll", noted)
    monkeypatch.setattr(pc.record, "look_soon", lambda: order.append("look"))
    network = {"protocol": 5, "instance": "I" * 22, "revision": 9, "workspace": None, "folders": []}
    bodies = {
        "poll": POLL,
        "folder-report": folder_report("Games").model_dump(),
        "network-report": network,
        "run-report": run_report().model_dump(),
    }
    assert (await tell(pc, url, bodies[url])).status_code == 200
    assert order == (["look", "poll"] if url == "poll" else ["look"])


def test_starting_touka_asks_for_a_look(monkeypatch: pytest.MonkeyPatch) -> None:
    """啟動時就清掉太舊的，不等小幫手來."""
    look = Mock()
    monkeypatch.setattr(record_module.EnvironmentRecord, "look_soon", look)
    with TestClient(app):
        assert look.call_count == 1


async def test_the_helper_never_waits_for_the_record(
    pc: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = asyncio.Event()
    monkeypatch.setattr(pc.record, "_compare_with_now", waiting.wait)
    monkeypatch.setattr(pc, "look", AsyncMock())
    listed = folder_report().model_copy(update={"revision": 99})
    async with asyncio.timeout(5):
        for _ in range(3):
            assert (await tell(pc, "poll", POLL)).status_code == 200
            assert (await tell(pc, "folder-report", listed.model_dump())).status_code == 200
    waiting.set()


# ── 記不下來 ─────────────────────────────────────────────────────


async def _everything(pc: Computer, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """在 Touka 會碰到這份紀錄的每一個動作，和小幫手的回報."""
    _answers(pc, monkeypatch, done(revision=pc.revision + 1, network=False))
    souls = {"id": GAMES, "souls": ["Soul"]}
    listed = folder_report("Games").model_copy(update={"revision": pc.revision + 2})
    answers = [
        await revoke("no_network"),
        await ask("POST", f"{BRIDGE}/folders/souls", souls),
        await ask("POST", f"{BRIDGE}/folders/souls/remove", souls),
        await tell(pc, "poll", POLL),
        await tell(pc, "folder-report", listed.model_dump()),
        await ask("DELETE", f"{BRIDGE}/pairing"),
    ]
    return [one.status_code for one in answers]


async def test_without_the_tables_everything_still_works(
    pc: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """表壞了：改設定、小幫手的回報都成功；存對話也不碰它."""
    await change("DROP TABLE environment_changes")
    await change("DROP TABLE environment_seen")
    pc.record.read_again()
    assert await _everything(pc, monkeypatch) == [200] * 6
    saved = await ui_save("talk", human(PERSON), title="kept")
    assert saved.persistence.status == "saved"


async def test_a_busy_database_costs_a_second_at_most(
    pc: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """別的正在寫：在 Touka 按的最多等設計寫的 1 秒，之後照樣記下."""
    assert record_module.WAIT_SECONDS == 1.0
    monkeypatch.setattr(record_module, "WAIT_SECONDS", 0.05)
    souls = {"id": GAMES, "souls": ["Soul"]}
    async with busy_database():
        began = time.monotonic()
        answer = await ask("POST", f"{BRIDGE}/folders/souls", souls)
        assert time.monotonic() - began < 3
    assert answer.status_code == 200
    await pc.look()
    assert [(row["soul"], row["by"]) for row in await changes()] == [("Soul", "user")]


# ── 什麼時候忘記 ─────────────────────────────────────────────────


async def _kept_for(pc: Computer) -> None:
    await pc.give("Games", soul="Soul")
    pc.clock.go(600)
    await pc.poll()


def _only_the_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    """刪靈魂時其他要清的東西（檔案、心跳、機器人、統計、授權）不在這裡測."""
    monkeypatch.setattr(agent_leftovers, "_clear_old_files", lambda _who: None)
    monkeypatch.setattr(agent_leftovers, "_remove_schedules", AsyncMock(return_value=0))
    monkeypatch.setattr(agent_leftovers, "_remove_stats", lambda _who: True)
    monkeypatch.setattr(agent_leftovers, "bot_service", MagicMock(stop_adapters=AsyncMock()))
    monkeypatch.setattr(agent_leftovers, "permission_service", MagicMock())


@pytest.mark.parametrize("deleted", [False, True])
async def test_a_look_that_is_about_to_write_finishes_first(
    pc: Computer, monkeypatch: pytest.MonkeyPatch, *, deleted: bool
) -> None:
    """不等它的話，刪完之後又多出一筆只說給它聽的."""
    _only_the_sessions(monkeypatch)
    monkeypatch.setattr(local_folder_settings.soul_io, "list_soul_ids", lambda: ["Soul"])
    await pc.souls.forget_soul(AgentIdentity(agent_id=SOUL_NAME))
    async with about_to_write(monkeypatch) as (compared, go_on):
        look = asyncio.create_task(pc.look())
        await compared.wait()
        if deleted:
            leave = agent_leftovers.release_sessions_on_soul_delete(
                AgentIdentity(agent_id=SOUL_NAME)
            )
        else:
            leave = primitives.purge_timeline(SOUL_NAME, guard=lambda _name: SOUL_NAME)
        leaving = asyncio.create_task(leave)
        await asyncio.sleep(0.2)
        go_on.set()
        await asyncio.gather(look, leaving)
    assert await changes() == []


async def test_resetting_a_soul(pc: Computer) -> None:
    """活動時間軸同一步；它還能用那個資料夾，之後不會說成剛給它."""
    await pc.souls.drop(PERSON, GAMES, [SOUL_NAME])
    await pc.look()
    await pc.give("Games")
    await _kept_for(pc)
    assert {row["soul"] for row in await changes()} == {SOUL_NAME, "Soul", ""}
    await primitives.purge_timeline(SOUL_NAME, guard=lambda _name: SOUL_NAME)
    await pc.look()
    rows = await changes()
    assert {row["soul"] for row in rows} == {"Soul", ""}
    assert all(SOUL_NAME not in row["told"]["souls"] for row in rows if row["told"])
    assert any(row["told"] == {"souls": ["Soul"], "projects": ["p_one"]} for row in rows)


@pytest.mark.parametrize(
    "leave", [agent_leftovers.release_sessions_on_soul_delete, agent_leftovers.clear_for_new_soul]
)
async def test_a_soul_that_is_gone_or_made_again(
    pc: Computer, monkeypatch: pytest.MonkeyPatch, leave: Callable[..., Any]
) -> None:
    _only_the_sessions(monkeypatch)
    await _kept_for(pc)
    monkeypatch.setattr(local_folder_settings.soul_io, "list_soul_ids", lambda: ["Soul"])
    tidy = AgentIdentity(agent_id=SOUL_NAME)
    await pc.souls.forget_soul(tidy)
    await leave(tidy)
    await pc.look()
    rows = await changes()
    assert SOUL_NAME not in str(rows)
    assert {row["soul"] for row in rows} == {"Soul", ""}


@pytest.mark.parametrize("broken", [False, True])
async def test_deleting_an_account(
    pc: Computer, monkeypatch: pytest.MonkeyPatch, *, broken: bool
) -> None:
    await _kept_for(pc)
    monkeypatch.setattr(admin_module, "acting_user_id", AsyncMock(return_value="other"))
    monkeypatch.setattr(admin_module, "clear_owned_projects", AsyncMock(return_value=0))
    app.dependency_overrides[admin_module.require_admin] = lambda: human("other")
    app.dependency_overrides[admin_module.get_user_service] = lambda: MagicMock()
    if broken:
        monkeypatch.setattr(pc.record, "forget_person", AsyncMock(side_effect=OSError))
    del pc.owned[PERSON]
    assert (await ask("DELETE", f"/v1/admin/users/{PERSON}")).status_code == 200
    await pc.look()
    if broken:
        return
    assert await changes() == []
    async with get_async_db() as db:
        assert await db.execute_fetchall("SELECT * FROM environment_seen") == []


@pytest.mark.parametrize("worked", [True, False])
async def test_a_restore_is_read_again_whether_it_worked_or_not(
    pc: Computer, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, worked: bool
) -> None:
    """資料庫可能已經換成舊的：用還原回來的樣子比，不用記憶體裡的."""
    ended_process: list[int] = []
    monkeypatch.setattr(system, "_last_restore", RestoreStatus(state="running"))
    monkeypatch.setattr(system, "run_sync", Mock(side_effect=None if worked else OSError))
    monkeypatch.setattr(system.os, "_exit", ended_process.append)
    monkeypatch.setattr(system.time, "sleep", Mock())
    monkeypatch.setattr(system.model_manager, "reload_connections", Mock())
    monkeypatch.setattr(system.system_backup, "script_path_args", list)
    monkeypatch.setattr(system, "child_python_env", dict)
    await change("UPDATE environment_seen SET items = '{}' WHERE kind = 'folder'")
    await asyncio.to_thread(system._execute_restore, tmp_path / "s.py", tmp_path / "b.zip")
    assert ended_process == ([0] if worked else [])
    await pc.look()
    assert await said() == [("folder", "none", "run", "helper")]


# ── 只有記和刪 ───────────────────────────────────────────────────


def test_nothing_that_decides_reads_these_tables() -> None:
    """多一個檔案碰到這兩張表或這個服務，就要重新想它是不是拿來判斷能不能做."""
    tables = re.compile(r"\benvironment_(?:changes|seen|changes_db)\b")
    service = re.compile(r"\benvironment_record\b")
    found: dict[str, set[str]] = {"tables": set(), "service": set()}
    for path in SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        name = path.relative_to(SRC).as_posix()
        for what, pattern in (("tables", tables), ("service", service)):
            if pattern.search(text):
                found[what].add(name)
    assert found["tables"] == {
        "middleware/layers/environment_notice.py",  # 說給靈魂聽，附在訊息尾端
        "services/environment_record.py",
        "services/gdpr_export_service.py",
        "services/prompt_blocks.py",  # 只有標籤的字
        "utils/async_db.py",
        "utils/continuity_events_db.py",
        "utils/environment_changes_db.py",
    }
    assert found["service"] == {
        "main.py",
        "middleware/layers/environment_notice.py",
        "routers/admin.py",
        "routers/auth.py",
        "routers/local_bridge.py",
        "routers/system.py",
        "services/agent_leftovers.py",
        "services/agent_reset/primitives.py",
        "services/local_folder_settings.py",
    }


def test_the_record_gives_nothing_back() -> None:
    """外面叫得到的都不回記下的東西."""
    public = {name for name in vars(record_module.EnvironmentRecord) if not name.startswith("_")}
    assert public == {
        "look", "look_soon", "mark", "mark_folder", "unmark", "read_again", "set_aside",
        "forget_person",
    }  # fmt: skip
