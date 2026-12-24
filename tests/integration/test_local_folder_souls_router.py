"""設定頁挑哪個資料夾給哪些靈魂用（ADR-0376）：誰能改、看到什麼、拿掉之後停下來的、什麼時候忘記."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from httpx import ASGITransport, AsyncClient
from src.core.exceptions import ErrorCode, ToukaException
from src.main import app
from src.models.identity import AgentIdentity
from src.models.local_folder_souls import FolderSouls, FolderSoulsRecord
from src.routers import admin as admin_module
from src.routers import local_bridge as router_module
from src.services import agent_leftovers, local_folder_recheck, local_folder_settings, local_runs
from src.services.identity_router import get_verified_identity
from src.services.local_folder_access import FolderPass
from src.services.local_folder_souls import folder_key
from src.services.project_workspaces import names_of
from src.services.resource_manager import resource_manager
from src.utils import async_db, project_folders_db
from src.utils.local_bridge_gate import Asker, MayUse

from tests.support.hook_wiring import SOUL
from tests.support.local_turn import (
    FOLDER,
    PERSON,
    PLACE,
    SESSION,
    folder_report,
    local_rig,
    place_of,
    run_report,
    run_row,
)
from tests.support.project_in_use import (
    add_chat,
    add_project,
    cannot_look,
    change,
    look_it_up,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from tests.support.local_turn import LocalRig

URL = "/v1/local-bridge/folders"
ADD, REMOVE = f"{URL}/souls", f"{URL}/souls/remove"
ORIGIN = {"Origin": "http://localhost:3001"}
ME = AgentIdentity.for_role(PERSON, "admin", is_human=True)
GAMES = folder_key(PLACE)
SHARED = "Shared"


@pytest.fixture
async def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[LocalRig]:
    tools: dict[str, Any] = {"Tidy": {"enabled_tools": ["read", "local_files"]}}
    async with local_rig(tmp_path, monkeypatch) as made:
        settings = local_folder_settings
        execution = made.wiring
        for module in (router_module, settings, agent_leftovers):
            for name, value in execution.items():
                if hasattr(module, name):
                    monkeypatch.setattr(module, name, value)
        monkeypatch.setattr(
            settings.soul_io, "list_soul_ids", lambda: [SOUL.agent_id, "Tidy", SHARED]
        )
        monkeypatch.setattr(
            settings.soul_service, "get_soul_config", lambda soul: tools.get(soul, {})
        )
        monkeypatch.setattr(settings, "souls_of_others", lambda _person: frozenset({SHARED}))
        app.dependency_overrides[get_verified_identity] = lambda: ME
        yield made
        app.dependency_overrides.clear()


async def _ask(method: str, url: str, body: Any = None, headers: Any = ORIGIN) -> Any:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, url, json=body, headers=headers)


async def _page() -> dict[str, Any]:
    return (await _ask("GET", URL)).json()


async def _picked(folder: str = GAMES) -> list[str]:
    page = await _page()
    return next(one["souls"] for one in page["folders"] if one["id"] == folder)


async def test_the_page_shows_who_may_use_what_and_who_can_be_picked(rig: LocalRig) -> None:
    rig.bridge.accept_report(1, folder_report(FOLDER, "New").model_copy(update={"revision": 2}))
    await rig.souls.add(PERSON, folder_key("Disk/Gone"), "Gone", ["Tidy"])
    page = await _page()
    shown = [(one["name"], one["path"], one["souls"]) for one in page["folders"]]
    assert shown == [(FOLDER, PLACE, [SOUL.agent_id]), ("New", place_of("New"), [])]
    gone = {"id": folder_key("Disk/Gone"), "name": "Gone", "souls": ["Tidy"], "projects": []}
    assert page["remembered"] == [gone]
    assert page["choices"] == [
        {"id": SOUL.agent_id, "shared": False, "missing_tools": []},
        {"id": SHARED, "shared": True, "missing_tools": []},
        {"id": "Tidy", "shared": False, "missing_tools": ["local_terminal"]},
    ]
    assert page["souls_unreadable"] is False


async def test_the_page_shows_which_projects_use_a_folder(
    rig: LocalRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """在專案的對話裡，沒有挑的靈魂也能用：看得到是哪些專案（ADR-0378）；只有自己的."""
    monkeypatch.setattr(async_db, "get_db_path", lambda: tmp_path / "projects.db")
    await async_db.init_db_async()
    rig.bridge.accept_report(1, folder_report(FOLDER, "New").model_copy(update={"revision": 2}))
    await rig.souls.add(PERSON, folder_key(place_of("Gone")), "Gone", ["Tidy"])
    await add_project("one", FOLDER, "Gone", "Never seen")
    await add_project("two", FOLDER)
    await add_project("theirs", FOLDER)
    await change("UPDATE project_local_folders SET person = 'x' WHERE project_id = 'theirs'")
    page = await _page()
    one, two = ({"id": id_, "name": f"Name of {id_}"} for id_ in ("one", "two"))
    assert [row["projects"] for row in page["folders"]] == [[one, two], []]
    assert [(row["name"], row["projects"]) for row in page["remembered"]] == [("Gone", [one])]
    assert page["projects_unread"] is False
    monkeypatch.setattr(project_folders_db, "listed_rows", AsyncMock(side_effect=OSError))
    page = await _page()
    assert (page["projects_unread"], page["folders"][0]["projects"]) == (True, [])
    assert page["folders"][0]["souls"] == [SOUL.agent_id]  # 其他的照樣看得到


@pytest.mark.parametrize("readable", [True, False])
async def test_a_folder_taken_out_leaves_the_projects_too(
    rig: LocalRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, readable: bool
) -> None:
    monkeypatch.setattr(async_db, "get_db_path", lambda: tmp_path / "projects.db")
    await async_db.init_db_async()
    await add_project("one", FOLDER, "New")
    if not readable:
        monkeypatch.setattr(project_folders_db, "listed_rows", AsyncMock(side_effect=OSError))
    result = router_module.LocalRevokeResult(status="done", name=FOLDER, removed=True)
    monkeypatch.setattr(router_module, "revoke_result_from", lambda _raw: (result, None))
    monkeypatch.setattr(rig.bridge, "submit", AsyncMock())
    body = {"name": FOLDER, "path": PLACE, "change": "remove"}
    answer = (await _ask("POST", f"{URL}/revoke", body)).json()
    said = (["Name of one"], False) if readable else ([], True)
    assert (answer["projects"], answer["projects_kept"]) == said
    assert (answer["removed"], answer["souls_kept"]) == (True, False)
    if readable:
        assert await names_of(PERSON) == {"one": ["New"]}


@pytest.mark.parametrize("busy", [False, True])
async def test_what_waits_there_for_a_project_is_called_back(
    rig: LocalRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, busy: bool
) -> None:
    """專案那一筆要先拿掉再收回：順序反過來，靠專案用的那張卡收不回來；剛好讀不到時背景再看."""
    monkeypatch.setattr(local_folder_recheck, "LOOK_AGAIN_SECONDS", (0.02,))
    monkeypatch.setattr(async_db, "get_db_path", lambda: tmp_path / "projects.db")
    await async_db.init_db_async()
    await add_project("one", FOLDER)
    await add_chat(SESSION, "one")
    look_it_up(monkeypatch)
    await rig.souls.drop(PERSON, GAMES, None)
    waiting = await _waiting_list(rig, SOUL.agent_id, SESSION)
    result = router_module.LocalRevokeResult(status="done", name=FOLDER, removed=True)
    monkeypatch.setattr(router_module, "revoke_result_from", lambda _raw: (result, None))
    monkeypatch.setattr(rig.bridge, "submit", AsyncMock())
    with cannot_look(monkeypatch) if busy else contextlib.nullcontext():
        await _ask("POST", f"{URL}/revoke", {"name": FOLDER, "path": PLACE, "change": "remove"})
        assert waiting.done() is not busy
    assert (await asyncio.wait_for(waiting, 1)).code == "folder_taken"


async def test_who_may_use_an_unlisted_folder_can_always_be_seen(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """小幫手沒列出來、或根本沒連上：也看得到還記得給誰，才拿得掉."""
    kept = [{"id": GAMES, "name": FOLDER, "souls": [SOUL.agent_id], "projects": []}]
    partial = folder_report("New").model_copy(update={"revision": 2, "omitted": 1})
    rig.bridge.accept_report(1, partial)
    assert (await _page())["remembered"] == kept
    monkeypatch.setattr("src.services.local_bridge.FOLDER_REPORT_MAX_AGE_SECONDS", -1.0)
    page = await _page()
    assert (page["folders"], page["remembered"]) == (None, kept)


async def test_a_damaged_list_is_said_and_can_be_started_over(
    rig: LocalRig, tmp_path: Path
) -> None:
    (tmp_path / "local_bridge" / "folder_souls.json").write_text("{", encoding="utf-8")
    page = await _page()
    assert (page["souls_unreadable"], page["folders"][0]["souls"]) == (True, [])
    assert (await _ask("POST", ADD, {"id": GAMES, "souls": ["Tidy"]})).status_code == 200
    page = await _page()
    assert (page["souls_unreadable"], page["folders"][0]["souls"]) == (False, ["Tidy"])


async def test_picking_a_soul_lets_it_in(rig: LocalRig) -> None:
    assert (await _ask("POST", ADD, {"id": GAMES, "souls": ["Tidy"]})).status_code == 200
    assert await _picked() == [SOUL.agent_id, "Tidy"]
    assert GAMES in (rig.souls.folders_of(PERSON, "Tidy") or ())


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"id": GAMES, "souls": ["Tidy", SHARED]}, "LOCAL_HELPER_SOUL_NOT_ALLOWED"),
        ({"id": GAMES, "souls": ["Nobody"]}, "LOCAL_HELPER_SOUL_NOT_ALLOWED"),
        ({"id": folder_key("Disk/Gone"), "souls": ["Tidy"]}, "LOCAL_HELPER_FOLDER_NOT_LISTED"),
    ],
)
async def test_what_cannot_be_picked(rig: LocalRig, body: dict[str, Any], code: str) -> None:
    answer = await _ask("POST", ADD, body)
    assert (answer.status_code, answer.json()["detail"]["code"]) == (409, code)
    assert [entry.souls for entry in rig.souls.entries(PERSON)] == [[SOUL.agent_id]]


@pytest.mark.parametrize(
    ("changed", "code"),
    [
        ("pairing", "LOCAL_HELPER_PAIRING_CHANGED"),
        ("unpaired", "LOCAL_HELPER_PAIRING_CHANGED"),
        ("shared", "LOCAL_HELPER_SOUL_NOT_ALLOWED"),
        ("deleted", "LOCAL_HELPER_SOUL_NOT_ALLOWED"),
        ("closed", "LOCAL_HELPER_FOLDER_NOT_LISTED"),
    ],
)
async def test_what_changed_while_it_waited_to_be_saved_counts(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch, changed: str, code: str
) -> None:
    """按下去的時候可以，輪到它存的時候不行了：不存，也不蓋掉別人剛挑的."""
    pairing, settings = rig.wiring["get_local_pairing_store"](), local_folder_settings
    theirs = FolderSoulsRecord(
        human_id="someone", folders=[FolderSouls(key=GAMES, name=FOLDER, souls=["Yuki"])]
    )
    load = rig.souls._load

    def meanwhile() -> FolderSoulsRecord | None:
        monkeypatch.setattr(rig.souls, "_load", load)
        if changed == "pairing":
            pairing._write(pairing.current().model_copy(update={"human_id": "someone"}))
            resource_manager.write_json(rig.souls._file(), theirs.model_dump())
        elif changed == "unpaired":
            gone = {"token_hash": None, "human_id": None, "decision_key": None}
            pairing._write(pairing.current().model_copy(update=gone))
            rig.bridge.invalidate(pairing.generation())  # 真的解除時名單也沒了
        elif changed == "shared":
            monkeypatch.setattr(settings, "souls_of_others", lambda _who: frozenset({"Tidy"}))
        elif changed == "closed":
            rig.bridge.accept_report(1, folder_report("New").model_copy(update={"revision": 2}))
        else:
            monkeypatch.setattr(settings.soul_io, "list_soul_ids", lambda: [SOUL.agent_id])
        return load()

    monkeypatch.setattr(rig.souls, "_load", meanwhile)
    answer = await _ask("POST", ADD, {"id": GAMES, "souls": ["Tidy"]})
    assert (answer.status_code, answer.json()["detail"]["code"]) == (409, code)
    assert [one.souls for one in rig.souls.entries(PERSON)] == (
        [] if changed == "pairing" else [[SOUL.agent_id]]
    )
    if changed == "pairing":
        assert rig.souls.entries("someone") == theirs.folders


async def test_nothing_is_added_while_the_helper_is_quiet(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("src.services.local_bridge.FOLDER_REPORT_MAX_AGE_SECONDS", -1.0)
    answer = await _ask("POST", ADD, {"id": GAMES, "souls": ["Tidy"]})
    assert answer.json()["detail"]["code"] == "LOCAL_HELPER_FOLDER_NOT_LISTED"
    # 拿掉不必等它：只會變窄
    assert (await _ask("POST", REMOVE, {"id": GAMES, "souls": [SOUL.agent_id]})).status_code == 200
    assert rig.souls.entries(PERSON) == []


@pytest.mark.parametrize("url", [ADD, REMOVE])
async def test_only_the_paired_person_from_a_trusted_page(rig: LocalRig, url: str) -> None:
    body = {"id": GAMES, "souls": [SOUL.agent_id]}
    assert (await _ask("POST", url, body, headers={})).status_code == 403
    evil = {"Origin": "https://evil.example"}
    assert (await _ask("POST", url, body, headers=evil)).status_code == 403
    for someone in (
        AgentIdentity.for_role("Other", "admin", is_human=True),
        AgentIdentity.for_role("User", "normal", is_human=True),
        AgentIdentity.for_role(PERSON, "admin", is_human=False),
        SOUL,
        None,
    ):
        app.dependency_overrides[get_verified_identity] = lambda who=someone: who
        assert (await _ask("POST", url, body)).status_code in (401, 403)
    assert [entry.souls for entry in rig.souls.entries(PERSON)] == [[SOUL.agent_id]]


@pytest.mark.parametrize(
    "body",
    [
        {"id": GAMES, "souls": []},
        {"id": "Games", "souls": ["Tidy"]},
        {"id": GAMES.upper(), "souls": ["Tidy"]},
        {"id": GAMES, "souls": ["Tidy"], "path": PLACE},
        {"souls": ["Tidy"]},
    ],
)
async def test_malformed_requests(rig: LocalRig, body: dict[str, Any]) -> None:
    for url in (ADD, REMOVE):
        assert (await _ask("POST", url, body)).status_code == 422


async def _waiting_list(rig: LocalRig, soul: str, conversation: str = "") -> asyncio.Task[Any]:
    """一張正在等人按的搬移清單，小幫手已經拿走."""
    rig.helper.on["propose"] = lambda _job: None
    guard = FolderPass(Asker(PERSON, soul, conversation), (GAMES,))
    waiting = asyncio.create_task(rig.bridge.submit("propose", {}, soul, guard=guard))
    while not rig.helper.named("propose"):
        await asyncio.sleep(0.01)
    return waiting


async def test_an_approval_waits_while_it_cannot_be_checked(rig: LocalRig) -> None:
    """人剛按的核准，不因為資料庫忙一下就作廢."""
    rig.helper.on["propose"] = lambda _job: None
    busy: list[MayUse] = []
    guard = Mock(side_effect=lambda *_a: busy.pop() if busy else MayUse.YES)
    waiting = asyncio.create_task(rig.bridge.submit("propose", {}, "Mio", guard=guard))
    while not (jobs := rig.helper.named("propose")):
        await asyncio.sleep(0.01)
    busy.extend([MayUse.UNKNOWN] * 2)
    pairing = rig.wiring["get_local_pairing_store"]().current()
    assert pairing is not None
    assert await router_module.confirm_job(jobs[0].id, pairing) == router_module.LocalJobAck()
    assert not busy
    waiting.cancel()


async def test_removing_a_soul_calls_back_what_waits_for_a_person(rig: LocalRig) -> None:
    waiting = await _waiting_list(rig, SOUL.agent_id)
    await _ask("POST", REMOVE, {"id": GAMES, "souls": [SOUL.agent_id]})
    assert (await asyncio.wait_for(waiting, 1)).code == "folder_taken"


@pytest.mark.parametrize("saved", [True, False])
async def test_another_owner_calls_back_what_waits_for_a_person(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch, *, saved: bool
) -> None:
    """查不出來有沒有別的擁有者時也一樣叫回不能用的，而且不讓改帳號的人看到失敗."""
    await rig.souls.add(PERSON, GAMES, FOLDER, [SHARED])
    waiting = await _waiting_list(rig, SHARED)
    if not saved:
        await rig.souls.drop(PERSON, GAMES, [SHARED])
        monkeypatch.setattr(
            local_folder_settings, "souls_of_others", Mock(side_effect=OSError("users"))
        )
    await local_folder_settings.forget_shared()
    assert (await asyncio.wait_for(waiting, 1)).code == "folder_taken"


async def test_removing_a_soul_stops_what_it_runs_there(rig: LocalRig) -> None:
    rig.helper.program.running = True
    rig.bridge.accept_run_report(1, run_report())
    assert "still running" in await rig.run()
    answer = await _ask("POST", REMOVE, {"id": GAMES, "souls": [SOUL.agent_id]})
    assert answer.json() == {"still_stopping": 0, "unseen": False}
    assert not rig.helper.program.running
    assert await _picked() == []


async def test_removing_says_how_many_have_not_stopped(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Touka 重開過；開放名稱改過，回報裡跑著的寫的是現在的名稱."""
    monkeypatch.setattr(local_runs, "PAGE_STOP_WAIT_SECONDS", 0.05)
    renamed = folder_report("Now").model_copy(update={"revision": 2})
    renamed.folders[0].path = PLACE
    rig.bridge.accept_report(1, renamed)
    rig.helper.on["run_stop"] = lambda _job: None
    rows = [run_row("j1", "r1", soul=SOUL.agent_id, folder="Now")]
    rig.bridge.accept_run_report(1, run_report(running=rows))
    answer = await _ask("POST", REMOVE, {"id": GAMES, "souls": [SOUL.agent_id]})
    assert answer.json() == {"still_stopping": 1, "unseen": False}


@pytest.mark.parametrize(
    ("executable", "removed", "unseen"),
    [(True, SOUL.agent_id, True), (False, SOUL.agent_id, False), (True, "Tidy", False)],
)
async def test_removing_says_when_the_programs_cannot_be_seen(
    rig: LocalRig, *, executable: bool, removed: str, unseen: bool
) -> None:
    """小幫手還沒回報在跑什麼：不說成都停了。只能看檔案的資料夾、本來就沒有它的不用說."""
    listed = folder_report(FOLDER, executable=executable).model_copy(update={"revision": 2})
    rig.bridge.accept_report(1, listed)
    answer = await _ask("POST", REMOVE, {"id": GAMES, "souls": [removed]})
    assert answer.json() == {"still_stopping": 0, "unseen": unseen}


async def test_removing_someone_who_was_not_there_changes_nothing(rig: LocalRig) -> None:
    rig.helper.program.running = True
    assert "still running" in await rig.run()
    answer = await _ask("POST", REMOVE, {"id": GAMES, "souls": ["Tidy"]})
    assert answer.json() == {"still_stopping": 0, "unseen": False}
    assert rig.helper.program.running


# --- 什麼時候忘記 ---


async def test_pairing_again_keeps_the_list_only_for_the_same_person(rig: LocalRig) -> None:
    assert (await _ask("POST", "/v1/local-bridge/pairing")).status_code == 200
    assert GAMES in (rig.souls.folders_of(PERSON, SOUL.agent_id) or ())
    other = AgentIdentity.for_role("Other", "admin", is_human=True)
    app.dependency_overrides[get_verified_identity] = lambda: other
    assert (await _ask("POST", "/v1/local-bridge/pairing")).status_code == 200
    assert rig.souls.folders_of(PERSON, SOUL.agent_id) == frozenset()
    assert rig.souls.entries("Other") == []


@pytest.mark.parametrize(("removed", "left"), [(True, 0), (False, 1)])
async def test_taking_the_folder_out_forgets_who_had_it(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch, *, removed: bool, left: int
) -> None:
    result = router_module.LocalRevokeResult(status="done", name=FOLDER, removed=removed)
    monkeypatch.setattr(router_module, "revoke_result_from", lambda _raw: (result, None))
    monkeypatch.setattr(rig.bridge, "submit", AsyncMock())
    withdraw = MagicMock(return_value=False)
    monkeypatch.setattr(rig.bridge, "withdraw_refused", withdraw)
    body = {"name": FOLDER, "path": PLACE, "change": "remove"}
    assert (await _ask("POST", f"{URL}/revoke", body)).json()["removed"] is removed
    assert len(rig.souls.entries(PERSON)) == left
    assert withdraw.called is removed  # 在等人按的清單也收回來


async def test_a_folder_taken_out_whose_souls_could_not_be_forgotten(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """小幫手已經拿掉了：說清楚還記得給誰，不說成沒有改."""
    result = router_module.LocalRevokeResult(status="done", name=FOLDER, removed=True)
    monkeypatch.setattr(router_module, "revoke_result_from", lambda _raw: (result, None))
    monkeypatch.setattr(rig.bridge, "submit", AsyncMock())
    failing = AsyncMock(side_effect=ToukaException(ErrorCode.LOCAL_HELPER_SOULS_NOT_SAVED))
    monkeypatch.setattr(rig.souls, "drop", failing)
    body = {"name": FOLDER, "path": PLACE, "change": "remove"}
    answer = await _ask("POST", f"{URL}/revoke", body)
    assert (answer.status_code, answer.json()["removed"]) == (200, True)
    assert answer.json()["souls_kept"] is True


@pytest.mark.parametrize("had", [(), (SHARED,)])
async def test_a_soul_that_gets_another_owner_is_taken_off(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch, had: tuple[str, ...]
) -> None:
    """只改名稱、擁有的靈魂沒有變多時不查，也不寫警告."""
    await rig.souls.add(PERSON, GAMES, FOLDER, ["Tidy", SHARED])
    monkeypatch.setattr(admin_module.away_permits, "end_not_allowed", AsyncMock())
    before = type("Before", (), {"owned_agents": had})
    answers = {"get_user": lambda *_a: before, "admin_update_user": lambda *_a, **_k: _User()}
    users = type("U", (), answers)()
    app.dependency_overrides[admin_module.require_admin] = lambda: ME
    app.dependency_overrides[admin_module.get_user_service] = lambda: users
    monkeypatch.setattr(admin_module, "acting_user_id", AsyncMock(return_value=PERSON))
    assert (await _ask("PATCH", "/v1/admin/users/u2", {})).status_code == 200
    assert (SHARED in await _picked()) is bool(had)


class _User:
    """``UserOut`` 要的欄位."""

    id, email, role, is_active = "u2", "u2@example.com", "normal", True
    display_name = avatar_url = bio = None
    owned_agents: tuple[str, ...] = (SHARED,)


async def test_a_failed_save_does_not_undo_the_change_of_owner(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await rig.souls.add(PERSON, GAMES, FOLDER, [SHARED])
    failing = AsyncMock(side_effect=ToukaException(ErrorCode.LOCAL_HELPER_SOULS_NOT_SAVED))
    monkeypatch.setattr(rig.souls, "forget_souls", failing)
    await local_folder_settings.forget_shared()
    failing.assert_awaited_once_with({SHARED})


async def test_a_deleted_soul_is_forgotten_and_a_failure_is_reported(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await rig.souls.add(PERSON, GAMES, FOLDER, ["Tidy"])
    assert await agent_leftovers.forget_folders_on_soul_delete(SOUL)
    assert await _picked() == ["Tidy"]
    failing = AsyncMock(side_effect=ToukaException(ErrorCode.LOCAL_HELPER_SOULS_NOT_SAVED))
    monkeypatch.setattr(rig.souls, "forget_soul", failing)
    assert not await agent_leftovers.forget_folders_on_soul_delete(SOUL)


async def test_a_new_soul_with_the_same_name_starts_with_no_folder(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    for step in ("_remove_schedules", "_release_sessions"):
        monkeypatch.setattr(agent_leftovers, step, AsyncMock(return_value=0))
    monkeypatch.setattr(agent_leftovers, "_clear_old_files", lambda _soul: None)
    await agent_leftovers.clear_for_new_soul(SOUL)
    assert rig.souls.entries(PERSON) == []
    failing = AsyncMock(side_effect=ToukaException(ErrorCode.LOCAL_HELPER_SOULS_NOT_SAVED))
    monkeypatch.setattr(rig.souls, "forget_soul", failing)
    with pytest.raises(ToukaException) as refused:  # 清不掉就不建立：不然新的會沿用舊的
        await agent_leftovers.clear_for_new_soul(SOUL)
    assert refused.value.code == ErrorCode.LOCAL_HELPER_SOULS_NOT_SAVED
