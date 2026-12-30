"""專案少了電腦資料夾、對話搬走的那一刻（ADR-0378）：馬上收回、停掉；查不到的不停，背景再看.

真的資料庫、名單、通道，假的小幫手。
"""

from __future__ import annotations

import ast
import asyncio
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final
from unittest.mock import AsyncMock, Mock

import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.project_local_folders import ProjectPlaceWish
from src.routers import ui_sessions
from src.services import local_folder_access as access_module
from src.services import local_folder_recheck as recheck_module
from src.services import local_folder_settings, project_workspaces
from src.services.isolation.project_binding import clear_owned_projects
from src.services.local_folder_recheck import Left, Taken, look_again, look_again_soon
from src.services.local_folder_souls import folder_key
from src.utils import async_db
from src.utils.local_bridge_gate import Asker, MayUse

from tests.support.hook_wiring import SOUL
from tests.support.local_turn import (
    FOLDER,
    PERSON,
    PLACE,
    SESSION,
    folder_report,
    place_of,
    run_report,
    run_row,
)
from tests.support.project_in_use import PROJECT, add_chat, add_project, change, project_rig
from tests.support.session_scope import bare_request, ui_save

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from tests.support.local_turn import LocalRig

KEY: Final = folder_key(PLACE)
OWNER: Final = AgentIdentity.for_role(PERSON, "admin", is_human=True, owned_agents=[SOUL.agent_id])
OUT_OF_PROJECT: Final = Taken(PERSON, KEY, FOLDER)


@pytest.fixture
async def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[LocalRig]:
    async with project_rig(tmp_path, monkeypatch) as made:
        monkeypatch.setattr(recheck_module, "LOOK_AGAIN_SECONDS", (0.02,))
        monkeypatch.setattr(local_folder_settings, "get_local_folder_souls", lambda: made.souls)
        pairing = made.wiring["get_local_pairing_store"]
        monkeypatch.setattr(local_folder_settings, "get_local_pairing_store", pairing)
        monkeypatch.setattr(ui_sessions, "require_fresh_now", AsyncMock())
        yield made


async def _running(rig: LocalRig) -> None:
    rig.helper.program.running = True
    assert "still running" in await rig.run()


def _stops(rig: LocalRig) -> list[str]:
    return [job.args["run"] for job in rig.helper.named("run_stop")]


async def _until(done: Any, seconds: float = 3) -> None:
    async with asyncio.timeout(seconds):
        while not done():
            await asyncio.sleep(0.01)


async def _save(*names: str, to: str = "computer", root: str = "") -> dict[str, Any]:
    seen = (await ui_sessions.get_project_place(PROJECT, OWNER)).seen
    keys = [folder_key(place_of(one)) for one in names]
    place = ProjectPlaceWish(seen=seen, to=to, folders=keys)
    body = ui_sessions.ProjectModel(id=PROJECT, name="Games", root_path=root, place=place)
    return await ui_sessions.save_project(body, bare_request(), OWNER)


# --- 每一個會讓它不能用的地方 ---


async def test_one_folder_less_stops_what_runs_there(rig: LocalRig) -> None:
    await add_project(PROJECT, FOLDER, "Other")
    await _running(rig)
    saved = await _save("Other")
    assert (saved["still_stopping"], saved["unseen"]) == (0, True)  # 小幫手還沒回報過在跑什麼
    assert _stops(rig) == ["run-1"]


async def test_a_change_that_takes_nothing_away_stops_nothing(rig: LocalRig) -> None:
    await add_project(PROJECT, FOLDER, "Other")
    await _running(rig)
    saved = await _save(FOLDER)  # 少了另一個，不是在跑的這個
    assert saved["still_stopping"] == 0
    body = ui_sessions.ProjectModel(id=PROJECT, name="New name", root_path="")
    saved = await ui_sessions.save_project(body, bare_request(), OWNER)
    assert (saved["still_stopping"], saved["unseen"]) == (0, False)
    await add_chat("another", None)
    await change("UPDATE user_sessions SET project_id = NULL WHERE id = 'another'")
    look_again_soon()
    assert _stops(rig) == []


async def test_back_into_touka_stops_it(rig: LocalRig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ui_sessions, "_check_project_root", AsyncMock())
    monkeypatch.setattr(ui_sessions.project_binding, "prepare_binding", AsyncMock())
    monkeypatch.setattr(ui_sessions.project_binding, "leave_folder", AsyncMock())
    await _running(rig)
    assert (await _save(to="touka", root="Disk/in-touka"))["still_stopping"] == 0
    assert _stops(rig) == ["run-1"]


async def test_a_deleted_project_stops_it(rig: LocalRig) -> None:
    await _running(rig)
    assert (await ui_sessions.delete_project(PROJECT, OWNER))["still_stopping"] == 0
    assert _stops(rig) == ["run-1"]


async def test_the_page_hears_that_it_has_not_stopped(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("src.services.local_runs.PAGE_STOP_WAIT_SECONDS", 0.05)
    await _running(rig)
    rig.helper.on["run_stop"] = lambda _job: None  # 小幫手沒有回
    assert (await ui_sessions.delete_project(PROJECT, OWNER))["still_stopping"] == 1


async def test_clearing_the_persons_projects_stops_it(rig: LocalRig) -> None:
    await _running(rig)
    assert await clear_owned_projects(PERSON) == 1
    await _until(lambda: _stops(rig) == ["run-1"])


@pytest.mark.parametrize("to", [None, "", "elsewhere"])
async def test_moving_the_conversation_out_stops_it(rig: LocalRig, to: str | None) -> None:
    await add_project("elsewhere", "Other")
    await _running(rig)
    assert (await ui_save(SESSION, OWNER, title="renamed")).persistence.status == "saved"
    assert _stops(rig) == []  # 沒有送專案：沒有搬
    assert (await ui_save(SESSION, OWNER, project_id=to)).persistence.status == "saved"
    await _until(lambda: _stops(rig) == ["run-1"])


async def test_a_save_that_moves_nothing_does_not_look_again(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """每說一句話都會存一次；沒有搬就不用重看所有的程式."""
    looked = Mock()
    monkeypatch.setattr(ui_sessions, "look_again_soon", looked)
    assert (await ui_save(SESSION, OWNER, title="renamed")).persistence.status == "saved"
    assert (await ui_save(SESSION, OWNER, project_id=PROJECT)).persistence.status == "saved"
    looked.assert_not_called()
    assert (await ui_save(SESSION, OWNER, project_id=None)).persistence.status == "saved"
    looked.assert_called_once_with()


async def test_moving_out_with_an_unknown_result_still_looks(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _running(rig)
    unknown = ui_sessions.UnknownResult(status="unknown", error_code=1)

    async def saved_but_nobody_knows(*_args: Any) -> Any:
        await add_chat(SESSION, None)
        return unknown

    monkeypatch.setattr(async_db.session_service, "save_ui_session", saved_but_nobody_knows)
    assert (await ui_save(SESSION, OWNER, project_id=None)).persistence.status == "unknown"
    await _until(lambda: _stops(rig) == ["run-1"])


async def test_a_soul_that_gets_another_owner_is_stopped(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _running(rig)
    others = frozenset({SOUL.agent_id})
    for module in (access_module, local_folder_settings):
        monkeypatch.setattr(module, "souls_of_others", lambda _person: others)
    await local_folder_settings.forget_shared()
    await _until(lambda: _stops(rig) == ["run-1"])


async def _propose(rig: LocalRig) -> asyncio.Task[Any]:
    """一張在等人按的卡，只靠這段對話的專案."""
    guard = access_module.FolderPass(Asker(PERSON, SOUL.agent_id, SESSION), (KEY,))
    waiting = asyncio.create_task(rig.bridge.submit("propose", {}, SOUL.agent_id, guard=guard))
    await _until(lambda: rig.helper.named("propose") != [])
    return waiting


async def test_what_waits_for_a_person_is_called_back(rig: LocalRig) -> None:
    waiting = await _propose(rig)
    await ui_sessions.delete_project(PROJECT, OWNER)
    assert (await asyncio.wait_for(waiting, 1)).code == "folder_taken"


async def test_what_could_not_be_checked_is_called_back_later(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只有等人按的、沒有程式在跑：也要由背景再看，不能留著一張沒有用的卡."""
    waiting = await _propose(rig)
    with monkeypatch.context() as patch:
        patch.setattr(access_module, "conversation_project", _unreadable)
        await ui_sessions.delete_project(PROJECT, OWNER)
        await asyncio.sleep(0.1)
        assert not waiting.done()
    assert (await asyncio.wait_for(waiting, 1)).code == "folder_taken"


async def test_touka_does_not_wait_for_the_computer_to_stop_its_own(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """電腦上的停不下來時，專案在 Touka 裡的指令照樣馬上停."""
    monkeypatch.setattr("src.services.local_runs.PAGE_STOP_WAIT_SECONDS", 5)
    await _running(rig)
    rig.helper.on["run_stop"] = lambda _job: None
    stopped = asyncio.Event()
    deleted = AsyncMock(side_effect=lambda _roots: stopped.set())
    monkeypatch.setattr(ui_sessions.project_binding, "project_deleted", deleted)
    deleting = asyncio.create_task(ui_sessions.delete_project(PROJECT, OWNER))
    await asyncio.wait_for(stopped.wait(), 1)
    assert not deleting.done()
    deleting.cancel()


async def test_an_unrelated_change_says_nothing_about_the_others(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """有一個一直停不下來時，別人改自己專案的名稱不用陪著等，也不會聽到還有幾個."""
    monkeypatch.setattr("src.services.local_runs.PAGE_STOP_WAIT_SECONDS", 5)
    await add_project("other", "Other")
    await _running(rig)
    rig.helper.on["run_stop"] = lambda _job: None
    await change("UPDATE user_sessions SET project_id = NULL")
    look_again_soon()
    await _until(lambda: _stops(rig) == ["run-1"])
    body = ui_sessions.ProjectModel(id="other", name="New name", root_path="")
    async with asyncio.timeout(2):
        saved = await ui_sessions.save_project(body, bare_request(), OWNER)
        theirs = await look_again([Taken("someone", KEY, FOLDER)])
    assert (saved["still_stopping"], saved["unseen"], theirs) == (0, False, Left())


# --- Touka 重開過，只有小幫手的回報認得 ---


async def _forgotten(rig: LocalRig) -> None:
    rows = [
        run_row("j1", "r1", soul="Listed", folder=FOLDER.upper()),
        run_row("j2", "r2", soul="Project only"),
        run_row("j3", "r3", soul="Project only", folder="Elsewhere"),
    ]
    await rig.souls.add(PERSON, KEY, FOLDER, ["Listed"])
    rig.bridge.accept_run_report(1, run_report(running=rows))


async def test_only_those_still_on_the_list_go_on(rig: LocalRig) -> None:
    await _forgotten(rig)
    assert await look_again([OUT_OF_PROJECT]) == Left(0, unseen=False)
    assert _stops(rig) == ["r2"]


async def test_a_folder_the_project_keeps_is_not_taken_away(rig: LocalRig) -> None:
    """兩個拿掉一個：只停那一個裡的，還留著的照樣跑."""
    await add_project(PROJECT, FOLDER, "Elsewhere")
    await _forgotten(rig)
    await _save(FOLDER)
    assert _stops(rig) == ["r3"]


async def test_a_folder_renamed_since_is_found_by_its_name_now(rig: LocalRig) -> None:
    await _forgotten(rig)
    await look_again([Taken(PERSON, KEY, "An older name")])
    assert _stops(rig) == ["r2"]


async def test_its_old_name_may_be_another_folder_now(rig: LocalRig) -> None:
    """名稱已經給了別的資料夾：那裡的程式沒有被拿掉."""
    await _forgotten(rig)
    await look_again([Taken(PERSON, folder_key(place_of("Moved away")), FOLDER)])
    assert _stops(rig) == []


async def test_a_soul_with_another_owner_is_found_without_the_list(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """它只靠專案用過，名單上誰都沒有，在哪個資料夾跑都停；別的靈魂照樣跑."""
    await _forgotten(rig)
    await rig.souls.drop(PERSON, KEY, None)
    others = frozenset({"Project only"})
    monkeypatch.setattr(local_folder_settings, "souls_of_others", lambda _person: others)
    await local_folder_settings.forget_shared()
    await _until(lambda: sorted(_stops(rig)) == ["r2", "r3"])


async def test_what_is_still_unsure_is_not_said_to_somebody_else(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """前一次還沒查清楚時，不相干的改動不說可能還有."""
    await _forgotten(rig)

    def broken(_self: Any) -> Any:
        raise OSError

    monkeypatch.setattr(type(rig.souls), "_load", broken)
    assert (await look_again([OUT_OF_PROJECT])).unseen is True
    assert await look_again() == Left()
    assert await look_again([Taken("someone", KEY, FOLDER)]) == Left()
    monkeypatch.setattr(recheck_module, "open_folders", broken)  # 看的時候出錯也一樣
    assert await look_again() == Left()
    assert (await look_again([OUT_OF_PROJECT])).unseen is True


def _pairing_unreadable_once(monkeypatch: pytest.MonkeyPatch) -> None:
    store = recheck_module.get_local_pairing_store()
    reads = iter([None])  # 第一次讀不到，之後照舊

    class Once:
        def current(self) -> Any:
            return next(reads, store.current())

    monkeypatch.setattr(recheck_module, "get_local_pairing_store", Once)


async def test_someone_elses_folder_stops_nothing_when_the_pairing_was_unreadable(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """那一刻不知道現在是誰配對，先記著；讀得到之後，不能停到現在這個人的."""
    await _forgotten(rig)
    _pairing_unreadable_once(monkeypatch)
    await look_again([Taken("someone", KEY, FOLDER)])
    assert _stops(rig) == []


async def test_a_pairing_that_could_not_be_read_once_is_not_all_stopped(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """配對檔剛好讀不到一次時，不能說成都停了."""
    await _forgotten(rig)
    _pairing_unreadable_once(monkeypatch)

    def broken(_self: Any) -> Any:
        raise OSError

    monkeypatch.setattr(type(rig.souls), "_load", broken)
    assert (await look_again([OUT_OF_PROJECT])).unseen is True


async def test_an_unreadable_list_stops_nobody_until_it_can_be_read(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """現在就停的話，名單上本來就可以的也會被停掉."""
    await _forgotten(rig)
    with monkeypatch.context() as patch:

        def broken(_self: Any) -> Any:
            raise OSError

        patch.setattr(type(rig.souls), "_load", broken)
        assert await look_again([OUT_OF_PROJECT]) == Left(0, unseen=True)
        await asyncio.sleep(0.1)
        assert _stops(rig) == []
    await _until(lambda: _stops(rig) == ["r2"])


async def test_another_persons_projects_stop_nothing_here(rig: LocalRig) -> None:
    """換過配對的人刪自己的專案."""
    await _forgotten(rig)
    assert await look_again([Taken("someone", KEY, FOLDER)]) == Left(0, unseen=False)
    assert _stops(rig) == []


async def test_no_pairing_does_nothing(rig: LocalRig) -> None:
    await _forgotten(rig)
    await rig.wiring["get_local_pairing_store"]().revoke()
    assert await look_again([OUT_OF_PROJECT]) == Left(0, unseen=False)
    assert _stops(rig) == []


@pytest.mark.parametrize(("executable", "unseen"), [(True, True), (False, False)])
async def test_only_a_folder_that_runs_programs_may_still_have_some(
    rig: LocalRig, executable: bool, unseen: bool
) -> None:
    report = folder_report(FOLDER, executable=executable).model_copy(update={"revision": 2})
    rig.bridge.accept_report(1, report)
    assert (await look_again([OUT_OF_PROJECT])).unseen is unseen


# --- 查不到 ---


def _unreadable(_session: str) -> Any:
    raise OSError


async def test_nothing_is_stopped_while_it_cannot_be_checked(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """跑了三天的程式不能因為資料庫忙一下就停；背景一直看，查得到、真的沒有依據了才停."""
    await _running(rig)
    asked: list[str] = []

    def busy(session: str) -> Any:
        asked.append(session)
        raise OSError

    monkeypatch.setattr(access_module, "conversation_project", busy)
    look_again_soon()
    await _until(lambda: len(asked) > 12)
    assert _stops(rig) == []
    await change("DELETE FROM project_local_folders")
    monkeypatch.setattr(access_module, "conversation_project", async_db.conversation_project)
    await _until(lambda: _stops(rig) == ["run-1"])


async def test_the_background_ends_once_it_knows(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _running(rig)
    recheck = recheck_module.get_folder_recheck()
    with monkeypatch.context() as patch:
        patch.setattr(access_module, "conversation_project", _unreadable)
        look_again_soon()
        assert recheck._later is not None
        assert not recheck._later.done()
    await _until(recheck._later.done)
    assert _stops(rig) == []


async def test_a_new_look_does_not_wait_for_the_slow_one(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """背景已經慢到一分鐘看一次時，又有人拿掉了資料夾."""
    monkeypatch.setattr(access_module, "conversation_project", _unreadable)
    monkeypatch.setattr(recheck_module, "LOOK_AGAIN_SECONDS", (60.0,))
    await _running_unchecked(rig)
    look_again_soon()
    slow = recheck_module.get_folder_recheck()._later
    monkeypatch.setattr(recheck_module, "LOOK_AGAIN_SECONDS", (0.02,))
    look_again_soon()
    await change("DELETE FROM project_local_folders")
    monkeypatch.setattr(access_module, "conversation_project", async_db.conversation_project)
    await _until(lambda: _stops(rig) == ["run-1"])
    assert slow is not None
    assert slow.cancelled()


async def _running_unchecked(rig: LocalRig) -> None:
    """先讓它跑起來，再換成讀不到."""
    reading = access_module.conversation_project
    access_module.conversation_project = async_db.conversation_project
    try:
        await _running(rig)
    finally:
        access_module.conversation_project = reading


async def test_a_failing_look_is_not_the_end_of_it(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """已經存好的不能說成沒有存；要停的也不能忘了."""
    await _forgotten(rig)
    with monkeypatch.context() as patch:

        def broken(*_args: Any) -> Any:
            raise RuntimeError

        patch.setattr(recheck_module, "open_folders", broken)
        assert (await ui_sessions.delete_project(PROJECT, OWNER))["unseen"] is True
        await asyncio.sleep(0.1)
    await _until(lambda: _stops(rig) == ["r2"])


async def test_one_look_reads_each_conversation_once(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    for _ in range(3):
        await _running(rig)
    asked: list[str] = []

    def counted(session: str) -> Any:
        asked.append(session)
        return async_db.conversation_project(session)

    monkeypatch.setattr(access_module, "conversation_project", counted)
    look_again_soon()
    assert asked == [SESSION]


# --- 把對話搬進電腦上的專案 ---


ADMIN: Final = AgentIdentity.for_role("an-admin", "admin", is_human=True)


async def _save_in(session: str, who: AgentIdentity) -> str:
    """把對話存進電腦上的專案；回存好了沒有，或為什麼不行."""
    try:
        return (await ui_save(session, who, project_id=PROJECT)).persistence.status
    except ToukaException as exc:
        return exc.detail["reason"]


async def _project_of(session: str) -> str | None:
    async with async_db.get_async_db() as db:
        found = await db.execute("SELECT project_id FROM user_sessions WHERE id = ?", (session,))
        row = await found.fetchone()
    return row["project_id"] if row else None


async def test_only_its_owner_moves_his_own_conversation_in(rig: LocalRig) -> None:
    await add_chat("mine", None)
    # 管理員存得了別人的專案，但不能替專案主人的靈魂多給資料夾
    assert await _save_in("mine", ADMIN) == "not_your_project"
    assert await _save_in("brand new", ADMIN) == "not_your_project"
    assert await _project_of("mine") is None
    assert await _save_in("mine", OWNER) == "saved"
    assert await _project_of("mine") == PROJECT


async def test_a_new_conversation_starts_in_it(rig: LocalRig) -> None:
    assert await _save_in("brand new", OWNER) == "saved"
    assert await _project_of("brand new") == PROJECT


async def test_an_old_conversation_without_an_owner_stays_out(rig: LocalRig) -> None:
    await add_chat("old", None, None)
    assert await _save_in("old", OWNER) == "conversation_has_no_owner"
    assert await _project_of("old") is None


@pytest.mark.parametrize(
    ("who", "conversation", "expected"),
    [
        (OWNER, None, None),
        (OWNER, {"owner_user_id": PERSON}, None),
        (OWNER, {"owner_user_id": None}, "conversation_has_no_owner"),
        (OWNER, {"owner_user_id": "someone"}, "not_your_conversation"),
        (ADMIN, {"owner_user_id": PERSON}, "not_your_project"),
        (ADMIN, None, "not_your_project"),
        (SOUL, None, "not_your_project"),
    ],
)
async def test_why_it_cannot_be_moved_in(
    rig: LocalRig, who: AgentIdentity, conversation: Any, expected: str | None
) -> None:
    async def moved(project: str) -> str | None:
        try:
            await project_workspaces.refuse_moving_in(project, conversation, who)
        except ToukaException as exc:
            assert exc.code == ErrorCode.AUTH_PERMISSION_DENIED
            return exc.detail["reason"]
        return None

    assert await moved(PROJECT) == expected
    assert await moved("no such project") is None
    await change(
        "INSERT INTO projects (id, name, root_path, owner_user_id, updatedAt) "
        "VALUES ('in-touka', 'n', 'Disk/x', 'someone', 1)"
    )
    assert await moved("in-touka") is None  # 照舊


async def test_an_unread_place_is_not_a_yes(rig: LocalRig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(project_workspaces, "read_now", AsyncMock(side_effect=OSError))
    with pytest.raises(ToukaException) as caught:
        await project_workspaces.refuse_moving_in(PROJECT, None, OWNER)
    assert caught.value.code == ErrorCode.SYSTEM_ERROR


# --- 小幫手收回整個資料夾 ---


async def test_a_folder_taken_back_leaves_every_project_of_his(rig: LocalRig) -> None:
    await add_project(PROJECT, FOLDER, "Other", main=FOLDER)
    await add_project("only", FOLDER, main=FOLDER)
    await add_project("without", "Other")
    await add_project("both", FOLDER, "Other", main="Other")
    await add_project("theirs", FOLDER)
    await change("UPDATE project_local_folders SET person = 'someone' WHERE project_id = 'theirs'")
    await change("UPDATE project_local_folders SET touka_root = 'Disk/before'")
    left = await project_workspaces.take_out(PERSON, KEY)
    assert sorted(left or []) == sorted(f"Name of {one}" for one in (PROJECT, "only", "both"))
    assert await project_workspaces.names_of(PERSON) == {
        PROJECT: ["Other"], "only": [], "without": ["Other"], "both": ["Other"],
    }  # fmt: skip
    async with async_db.get_async_db() as db:
        rows = await (await db.execute("SELECT * FROM project_local_folders")).fetchall()
    assert {row["touka_root"] for row in rows} == {"Disk/before"}  # 檔案還在：別人不能登記到那裡
    main = {row["project_id"]: row["main"] for row in rows}
    assert (main["only"], main["both"]) == (None, folder_key(place_of("Other")))  # 沒拿掉的留著


async def test_when_it_cannot_be_written_it_is_said(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """全部一起成功或一起沒有：說沒拿成的時候，不能已經拿掉了一半."""
    await add_project("second", FOLDER)
    before = await project_workspaces.names_of(PERSON)
    write, told = project_workspaces.project_folders_db.write, []

    async def second_time_fails(*args: Any) -> None:
        told.append(args)
        if len(told) == 2:
            raise OSError
        await write(*args)

    monkeypatch.setattr(project_workspaces.project_folders_db, "write", second_time_fails)
    assert await project_workspaces.take_out(PERSON, KEY) is None
    assert len(told) == 2
    assert await project_workspaces.names_of(PERSON) == before == {
        PROJECT: [FOLDER], "second": [FOLDER],
    }  # fmt: skip
    asker = Asker(PERSON, SOUL.agent_id, SESSION)
    assert access_module.FolderPass(asker, (KEY,))() is MayUse.YES


async def test_a_row_that_makes_no_sense_does_not_stop_the_others(rig: LocalRig) -> None:
    await add_project("broken", FOLDER)
    await change("UPDATE project_local_folders SET folders = '{' WHERE project_id = 'broken'")
    assert await project_workspaces.take_out(PERSON, KEY) == [f"Name of {PROJECT}"]


# --- 登記：每一個會改變「誰能用」的寫入，都要說誰會再看一次 ---

SRC: Final = Path(ui_sessions.__file__).resolve().parents[1]
_WRITES: Final = re.compile(
    r"(?:UPDATE|INSERT\s+(?:OR\s+\w+\s+)?INTO|DELETE\s+FROM)\s+"
    r"(?:projects|project_local_folders|user_sessions)\b",
    re.IGNORECASE,
)
_NOT_WHO: Final = "不碰專案是誰的、在哪裡，也不碰對話是誰的、屬於哪個專案"
_RUNS_STOPPED: Final = (
    "這段對話或這個靈魂的程式已經照停止名單停了（ADR-0363），含電腦上的；"
    "Touka 重開過就停不到（限制）"
)
WHO_LOOKS_AGAIN: Final = {
    "routers/ui_sessions.py::delete_project": "自己叫 look_again",
    "services/closed_talks.py::_OPEN": _NOT_WHO,
    "services/project_workspaces.py::write_project": "save_project 寫完叫 look_again",
    "services/user_service.py::UserService.add_owned_agent": "還沒有人用；建立靈魂時的主人",
    "services/user_service.py::UserService.admin_update_user": "端點寫完叫 forget_shared",
    "services/user_service.py::UserService.create_user": "端點不給靈魂；給了要叫 forget_shared",
    "services/user_service.py::UserService.claim_owned_agent": "新的靈魂；刪掉的：" + _RUNS_STOPPED,
    "services/user_service.py::UserService.remove_owned_agent": "少一個擁有者只會變寬",
    "services/user_service.py::UserService.rename_owned_agent": "改名：舊的編號不能再用",
    "utils/async_db.py::_write_session_row": "只有 save_session 改得到專案，它叫 look_again_soon",
    "utils/async_db.py::_DELETE_CHANNEL_SQL": "頻道的對話沒有主人，本來就沒有專案的資料夾",
    "utils/async_db.py::_RELEASE_SESSIONS_SQL": _RUNS_STOPPED,
    "utils/async_db.py::SessionService.clear_projects_owned_by": "clear_owned_projects 叫它",
    "utils/async_db.py::SessionService.conditional_delete_session": _RUNS_STOPPED,
    "utils/async_db.py::SessionService.delete_session": _RUNS_STOPPED,
    "utils/async_db.py::SessionService.invalidate_agent_sessions": _NOT_WHO,
    "utils/async_db.py::SessionService.invalidate_restored_sessions": _NOT_WHO,
    "utils/async_db.py::SessionService.purge_agent_sessions": _RUNS_STOPPED,
    "utils/async_db.py::SessionService.set_home": _NOT_WHO,
    "utils/project_folders_db.py::_FORGET": "save_project、delete_project 叫 look_again",
    "utils/project_folders_db.py::_FORGET_LEFTOVERS": "專案已經不在，本來就不算",
    "utils/project_folders_db.py::_WRITE": "save_project 叫 look_again；take_out 時小幫手自己先停",
    "utils/project_rules_db.py::_WRITE": _NOT_WHO,
    "utils/sent_messages_db.py::_fill_missing_scopes": _NOT_WHO,
    "utils/sent_messages_db.py::_renew_every_scope": _NOT_WHO,
}


def _writers(path: Path) -> set[str]:
    """這個檔裡寫這幾張表（或帳號的 ``owned_agents``）的函式與模組常數."""
    found: set[str] = set()

    def walk(node: ast.AST, where: str) -> None:
        for child in ast.iter_child_nodes(node):
            inside = where
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                if child.name != "_mutate":
                    inside = f"{where}.{child.name}" if where else child.name
            elif isinstance(child, ast.Assign | ast.AnnAssign) and not where:
                target = child.targets[0] if isinstance(child, ast.Assign) else child.target
                inside = target.id if isinstance(target, ast.Name) else where
            sql = isinstance(child, ast.Constant) and isinstance(child.value, str)
            if sql and _WRITES.search(child.value):
                found.add(inside)
            # 用欄位名稱寫的（setattr）、建立時就給的
            named = isinstance(child, ast.Constant) and child.value == "owned_agents"
            given = isinstance(child, ast.keyword) and child.arg == "owned_agents"
            if path.name == "user_service.py" and (named or given):
                found.add(inside)
            owned = isinstance(child, ast.Attribute) and child.attr == "owned_agents"
            if owned and isinstance(child.ctx, ast.Store):
                found.add(inside)
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute):
                of = child.func.value
                if isinstance(of, ast.Attribute) and of.attr == "owned_agents":
                    found.add(inside)
            walk(child, inside)

    walk(ast.parse(path.read_text(encoding="utf-8")), "")
    return found


def test_every_write_that_decides_who_may_use_it_says_who_looks_again() -> None:
    found = {
        f"{path.relative_to(SRC).as_posix()}::{name}"
        for path in SRC.rglob("*.py")
        for name in _writers(path)
    }
    assert found == set(WHO_LOOKS_AGAIN)
