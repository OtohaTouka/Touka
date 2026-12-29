"""怎麼改專案的資料夾在哪裡（ADR-0378 W1b-2；禁令 20 對應安全測試）.

- 每一種改動要不要當下驗證、換不換專案世代、寫什麼，只有 ``change_of`` 回答；逐格釘住。
- 會多出資料夾的，要是專案主人、配對的人，而且小幫手現在開著它；這一段一律先擋。變窄的、改回
  Touka 裡，只要專案主人，不看配對，也不看他是不是管理員。
- 舊分頁、等驗證時被刪掉或改過的專案，都不會照舊的樣子寫回去；沒有一次讀取失敗會寫成兩邊都有值。
- 路徑的指紋、原本在 Touka 裡的位置，只有專案主人自己拿得到。

全部用這個測試自己的資料庫；端點直接呼叫函式，不碰 ``data/``。
"""

from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.local_bridge import LocalFolderEntry
from src.models.project_local_folders import (
    MAX_PROJECT_FOLDERS,
    ProjectFolder,
    ProjectFolders,
    ProjectPlaceWish,
)
from src.routers import ui_sessions
from src.routers.ui_sessions import ProjectModel
from src.services import local_folder_access, project_workspaces
from src.services.local_folder_souls import folder_key
from src.services.project_place import Place, place_of
from src.services.project_workspaces import Kind, Now, Opened, change_of
from src.services.resource_manager import resource_manager
from src.utils.async_db import PLACEHOLDER_PROJECT_ID, get_async_db, session_service

from tests.support.project_places import (
    BLANK,
    BOTH,
    HOME_BEFORE,
    IN_TOUKA,
    LISTED,
    MAIN,
    MORE,
    PERSON,
    SOUL,
    break_one_read,
    choose_folders,
    folders_json,
)
from tests.support.project_places import projects as projects

if TYPE_CHECKING:
    from collections.abc import Awaitable
    from pathlib import Path

ME = PERSON.agent_id
OWNER = AgentIdentity.for_role(ME, "admin", is_human=True)  # 能配對的只有管理員
ADMIN = AgentIdentity(agent_id="placeAdmin", human_role="admin", is_human=True)
OTHER = AgentIdentity.for_role(agent_id="placeOther", role="Base", is_human=True, capabilities=[])
# 名字剛好和專案主人一樣的：管理員代打的靈魂、普通的靈魂。都不是人類，不算主人
ACTING = AgentIdentity(agent_id=ME, human_role="admin", is_human=False)
SAME_NAME = AgentIdentity.for_role(ME, "Owner", is_human=False, capabilities=[])
NEW = "c" * 64
OPENED = Opened({MAIN: "ComfyUI", MORE: "models", NEW: "New one"})
NOBODY = Opened({}, ToukaException(ErrorCode.LOCAL_HELPER_NOT_PAIRED))
ALWAYS_SECRET = (HOME_BEFORE,)
MINE = [{"key": MAIN, "name": "ComfyUI"}, {"key": MORE, "name": "models"}]


@pytest.fixture(autouse=True)
def _workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = AsyncMock(return_value=(tmp_path / "workspace").resolve())
    monkeypatch.setattr(resource_manager, "_get_workspace_root", root)
    monkeypatch.setattr(resource_manager, "_is_docker", False)


@pytest.fixture
def pointing(monkeypatch: pytest.MonkeyPatch) -> None:
    """配對的人開著三個資料夾."""
    monkeypatch.setattr(project_workspaces, "opened_to", lambda _identity: OPENED)


# --- 每一種改動做什麼 ------------------------------------------------------------


def _listing(*keys: str, main: str | None = None) -> ProjectFolders:
    names = {MAIN: "ComfyUI", MORE: "models", NEW: "New one"}
    folders = [ProjectFolder(key=key, name=names[key]) for key in keys]
    return ProjectFolders(person=ME, folders=folders, main=main)


NOWHERE = Now(owner=ME, root="", touka_root="", listed=False, folders=None, seen="s")
TOUKA = dataclasses.replace(NOWHERE, root="Disk/a")
CHOSEN = dataclasses.replace(
    NOWHERE, listed=True, touka_root=HOME_BEFORE, folders=_listing(MAIN, MORE, main=MAIN)
)
UNREAD = dataclasses.replace(CHOSEN, folders=None)
TWO = dataclasses.replace(UNREAD, root="Disk/a")
EMPTIED = dataclasses.replace(CHOSEN, folders=_listing())


def _computer(*keys: str, main: str | None = None, seen: str | None = "s") -> ProjectPlaceWish:
    return ProjectPlaceWish(seen=seen, to="computer", folders=list(keys), main=main)


def _touka(seen: str | None = "s") -> ProjectPlaceWish:
    return ProjectPlaceWish(seen=seen, to="touka")


# 現在、送來的位置、送來的 place → 哪一種、root_path、清單、原本的位置
CHANGES: dict[str, tuple[Now | None, str, ProjectPlaceWish | None, tuple[Any, ...]]] = {
    "new": (None, "Disk/n", None, (Kind.CREATED, "Disk/n", None, "")),
    "new, asked": (None, "Disk/n", _touka(None), (Kind.CREATED, "Disk/n", None, "")),
    "new on the computer": (
        None, "", _computer(NEW, seen=None), (Kind.CREATED, "", _listing(NEW), "")
    ),
    "renamed": (TOUKA, "Disk/a", None, (Kind.SAME, "Disk/a", None, "")),
    "renamed, asked": (TOUKA, "Disk/a", _touka(), (Kind.SAME, "Disk/a", None, "")),
    "another folder": (TOUKA, "Disk/b", None, (Kind.MOVED, "Disk/b", None, "")),
    "another folder, asked": (TOUKA, "Disk/b", _touka(), (Kind.MOVED, "Disk/b", None, "")),
    "to the computer": (
        TOUKA, "", _computer(MAIN, main=MAIN),
        (Kind.TO_COMPUTER, "", _listing(MAIN, main=MAIN), "Disk/a"),
    ),
    "an old project without a folder": (NOWHERE, "", None, (Kind.SAME, "", None, "")),
    "an old project gets one": (NOWHERE, "Disk/b", None, (Kind.TO_TOUKA, "Disk/b", None, "")),
    "an old project, chosen": (NOWHERE, "", _computer(NEW), (Kind.ADDED, "", _listing(NEW), "")),
    "renamed on the computer": (CHOSEN, "", None, (Kind.SAME, "", None, HOME_BEFORE)),
    "renamed on the computer, asked": (
        CHOSEN, "", _computer(MORE, MAIN, main=MAIN), (Kind.SAME, "", None, HOME_BEFORE)
    ),
    "renamed, two places": (TWO, " ", None, (Kind.SAME, "Disk/a", None, HOME_BEFORE)),
    "renamed, two places, asked": (TWO, "", _computer(), (Kind.SAME, "Disk/a", None, HOME_BEFORE)),
    "one more": (
        CHOSEN, "", _computer(MAIN, MORE, NEW, main=MAIN),
        (Kind.ADDED, "", _listing(MAIN, MORE, NEW, main=MAIN), HOME_BEFORE),
    ),
    "one more and one less": (
        CHOSEN, "", _computer(MAIN, NEW, main=NEW),
        (Kind.ADDED, "", _listing(MAIN, NEW, main=NEW), HOME_BEFORE),
    ),
    "one less": (
        CHOSEN, "", _computer(MAIN, main=MAIN),
        (Kind.NARROWED, "", _listing(MAIN, main=MAIN), HOME_BEFORE),
    ),
    "the main one gone": (
        CHOSEN, "", _computer(MORE), (Kind.NARROWED, "", _listing(MORE), HOME_BEFORE)
    ),
    "none left": (CHOSEN, "", _computer(), (Kind.NARROWED, "", _listing(), HOME_BEFORE)),
    "another main one": (
        CHOSEN, "", _computer(MAIN, MORE, main=MORE),
        (Kind.MAIN_CHANGED, "", _listing(MAIN, MORE, main=MORE), HOME_BEFORE),
    ),
    "chosen again": (
        UNREAD, "", _computer(MAIN), (Kind.ADDED, "", _listing(MAIN), HOME_BEFORE)
    ),
    "chosen again after none": (
        EMPTIED, "", _computer(MAIN), (Kind.ADDED, "", _listing(MAIN), HOME_BEFORE)
    ),
    "chosen again, two places": (
        TWO, "", _computer(MAIN), (Kind.ADDED, "", _listing(MAIN), "Disk/a")
    ),
    "back": (CHOSEN, "Disk/b", _touka(), (Kind.TO_TOUKA, "Disk/b", None, "")),
    "back, two places": (TWO, "Disk/a", _touka(), (Kind.TO_TOUKA, "Disk/a", None, "")),
}  # fmt: skip


@pytest.mark.parametrize("case", CHANGES)
def test_what_each_change_writes(pointing, case):
    now, root, place, (kind, new_root, listing, touka_root) = CHANGES[case]
    change = change_of(now, root, place, person=ME, opened=OPENED)
    got = (change.kind, change.root, change.listing, change.touka_root)
    assert got == (kind, new_root, listing, touka_root)


def test_which_changes_need_a_fresh_check_and_a_new_generation():
    """放寬的、換地方的要當下驗證；清單多了、改回同一個位置時，``root_path`` 看不出來，要強制換."""
    assert {kind for kind in Kind if kind.fresh} == {
        Kind.CREATED, Kind.MOVED, Kind.TO_COMPUTER, Kind.TO_TOUKA, Kind.ADDED
    }  # fmt: skip
    assert {kind for kind in Kind if kind.new_scope} == {
        Kind.TO_COMPUTER, Kind.TO_TOUKA, Kind.ADDED
    }  # fmt: skip


STALE = ErrorCode.PROJECT_PLACE_CHANGED
INVALID = ErrorCode.VALIDATION_ERROR
DENIED = ErrorCode.AUTH_PERMISSION_DENIED
GONE = ErrorCode.LOCAL_HELPER_FOLDER_NOT_LISTED
_REFUSED: dict[str, tuple[Now | None, str, ProjectPlaceWish | None, ErrorCode, str | None]] = {
    "new without a folder": (None, " ", None, INVALID, "folder_required"),
    "emptied": (TOUKA, "", None, INVALID, "folder_required"),
    "an old tab after it moved": (CHOSEN, "Disk/a", None, STALE, None),
    "an old tab, two places": (TWO, "Disk/a", None, STALE, None),
    "changed meanwhile": (CHOSEN, "", _computer(MAIN, seen="old"), STALE, None),
    "changed meanwhile, in Touka": (TOUKA, "Disk/a", _touka("old"), STALE, None),
    "deleted meanwhile": (None, "Disk/a", _touka("old"), STALE, None),
    "exists already": (TOUKA, "Disk/a", _touka(None), STALE, None),
    "none chosen": (TOUKA, "", _computer(), INVALID, "folder_required"),
    "new, none chosen": (None, "", _computer(seen=None), INVALID, "folder_required"),
    "not open": (CHOSEN, "", _computer(MAIN, "d" * 64), GONE, None),
    "someone else's": (
        dataclasses.replace(TOUKA, owner="x"), "Disk/a", _touka(), DENIED, "not_your_project"
    ),
    "nobody's": (
        dataclasses.replace(TOUKA, owner=None), "Disk/a", _touka(), DENIED, "project_has_no_owner"
    ),
}  # fmt: skip


def _refusal(caught: pytest.ExceptionInfo[ToukaException]) -> tuple[str, str | None]:
    return str(caught.value.detail["code"]), caught.value.detail.get("reason")


@pytest.mark.parametrize("case", _REFUSED)
def test_what_is_refused(pointing, case):
    now, root, place, code, reason = _REFUSED[case]
    with pytest.raises(ToukaException) as caught:
        change_of(now, root, place, person=ME, opened=OPENED)
    assert _refusal(caught) == (code.value, reason)


@pytest.mark.parametrize("case", ["new on the computer", "to the computer", "one more"])
def test_a_new_folder_needs_the_paired_person(pointing, case):
    now, root, place, _change = CHANGES[case]
    with pytest.raises(ToukaException) as caught:
        change_of(now, root, place, person=ME, opened=NOBODY)
    assert _refusal(caught)[0] == ErrorCode.LOCAL_HELPER_NOT_PAIRED.value


@pytest.mark.parametrize(
    "case", ["one less", "the main one gone", "none left", "another main one", "back"]
)
def test_taking_back_does_not_need_the_helper(case):
    """沒有配對、小幫手沒開、還沒開放「指到電腦上」：主人照樣收得回來，名稱照舊的."""
    now, root, place, (kind, _root, listing, _before) = CHANGES[case]
    change = change_of(now, root, place, person=ME, opened=NOBODY)
    assert (change.kind, change.listing) == (kind, listing)


def test_a_list_of_another_person_does_not_count(pointing):
    """清單記的配對的人不是專案主人：每一個都要重新開放、重新選."""
    foreign = CHOSEN.folders.model_copy(update={"person": "x"})
    now = dataclasses.replace(CHOSEN, folders=foreign)
    change = change_of(now, "", _computer(MAIN), person=ME, opened=OPENED)
    assert (change.kind, change.listing) == (Kind.ADDED, _listing(MAIN))


def test_names_are_the_ones_shown_now(pointing):
    renamed = Opened({MAIN: "Comfy 2", MORE: "models"})
    change = change_of(CHOSEN, "", _computer(MAIN), person=ME, opened=renamed)
    assert [one.name for one in change.listing.folders] == ["Comfy 2"]


# --- 請求的樣子 ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("root", "place"),
    [
        ("", {"seen": None, "to": "touka"}),
        ("Disk/a", {"seen": None, "to": "computer", "folders": [MAIN]}),
        ("", {"seen": None, "to": "computer", "folders": [MAIN, MAIN]}),
        ("", {"seen": None, "to": "computer", "folders": [MAIN], "main": MORE}),
        ("", {"seen": None, "to": "computer", "folders": ["ComfyUI"]}),
        ("Disk/a", {"seen": None, "to": "touka", "folders": [MAIN]}),
        ("Disk/a", {"to": "touka"}),
        ("Disk/a", {"seen": None, "to": "elsewhere"}),
        (
            "",
            {
                "seen": None,
                "to": "computer",
                "folders": [f"{n:064x}" for n in range(MAX_PROJECT_FOLDERS + 1)],
            },
        ),
    ],
)
def test_a_request_that_says_two_things_is_not_taken(root, place):
    with pytest.raises(ValidationError):
        ProjectModel(id="p", name="p", root_path=root, place=place)


# --- 存專案 ----------------------------------------------------------------------


async def _row(project_id: str) -> dict[str, Any] | None:
    async with get_async_db() as db:
        cursor = await db.execute("SELECT * FROM projects WHERE id = ?", (project_id,))
        row = await cursor.fetchone()
        cursor = await db.execute(
            "SELECT folders, main, touka_root FROM project_local_folders WHERE project_id = ?",
            (project_id,),
        )
        listed = await cursor.fetchone()
    return None if row is None else {**dict(row), "listed": listed and tuple(listed)}


async def _save(
    project_id: str,
    root: str,
    place: ProjectPlaceWish | None = None,
    who: AgentIdentity = OWNER,
    name: str = "New name",
) -> Any:
    body = ProjectModel(id=project_id, name=name, root_path=root, place=place)
    return await ui_sessions.save_project(body, None, who)


async def _refused(call: Awaitable[Any]) -> tuple[str, str | None]:
    with pytest.raises(ToukaException) as caught:
        await call
    return _refusal(caught)


@pytest.fixture
def fresh(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    asked = AsyncMock()
    monkeypatch.setattr(ui_sessions, "require_fresh_now", asked)
    return asked


async def _seen(project_id: str) -> str:
    return (await ui_sessions.get_project_place(project_id, OWNER)).seen


async def _wish(project_id: str, *keys: str, main: str | None = None) -> ProjectPlaceWish:
    return _computer(*keys, main=main, seen=await _seen(project_id))


@pytest.mark.parametrize("project_id", [BLANK, LISTED, BOTH])
@pytest.mark.parametrize("who", [OWNER, PERSON, ADMIN])
async def test_renaming_only_changes_the_name(projects, fresh, project_id, who):
    """在電腦上的專案：主人（含不是管理員的）和別的管理員都能改名，位置和清單一個字都不變."""
    before = await _row(project_id)
    await _save(project_id, "", who=who)
    after = await _row(project_id)
    changed = {key for key in before if before[key] != after[key]} - {"scope_token", "scope_root"}
    assert changed == {"name", "updatedAt", "description"}
    assert not fresh.await_count


async def test_an_old_tab_cannot_put_it_back_into_touka(projects, fresh):
    before = await _row(LISTED)
    root = (await _row(IN_TOUKA))["root_path"]
    assert await _refused(_save(LISTED, root)) == (STALE.value, None)
    assert await _row(LISTED) == before


async def test_two_tabs_the_second_one_is_told(projects, fresh, pointing):
    first, second = await _wish(LISTED, MAIN), await _wish(LISTED, MORE)
    await _save(LISTED, "", first)
    assert await _refused(_save(LISTED, "", second)) == (STALE.value, None)
    assert json.loads((await _row(LISTED))["listed"][0]) == [{"key": MAIN, "name": "ComfyUI"}]


async def test_to_the_computer_and_back(projects, fresh, pointing):
    """整條路：指過去記得原本的位置，兩次都要驗證、都換世代；改回同一個位置也換."""
    first = await _row(IN_TOUKA)
    root = first["root_path"]
    await _save(IN_TOUKA, "", await _wish(IN_TOUKA, MAIN, main=MAIN))
    there = await _row(IN_TOUKA)
    assert there["listed"] == (folders_json((MAIN, "ComfyUI")), MAIN, root)
    assert (there["root_path"], (await place_of(IN_TOUKA)).kind) == ("", Place.ON_COMPUTER)
    view = await ui_sessions.get_project_place(IN_TOUKA, OWNER)
    assert (view.where, view.chosen, view.touka_root) == ("computer", True, root)
    await _save(IN_TOUKA, root, _touka(view.seen))
    back = await _row(IN_TOUKA)
    assert (back["root_path"], back["listed"]) == (root, None)
    assert len({first["scope_token"], there["scope_token"], back["scope_token"]}) == 3
    assert fresh.await_count == 2


async def test_one_more_starts_a_new_generation_and_one_less_does_not(projects, fresh, pointing):
    """審查員用世代決定看得到哪些較早的話：針對 A 說的話不能算成在說後來加的 B."""
    await _save(LISTED, "")  # 先讓世代和位置一致
    tokens = [(await _row(LISTED))["scope_token"]]
    for keys in ((MAIN, MORE, NEW), (MAIN, MORE), (MAIN, MORE)):
        main = MORE if len(tokens) == 3 else MAIN
        await _save(LISTED, "", await _wish(LISTED, *keys, main=main))
        tokens.append((await _row(LISTED))["scope_token"])
    assert tokens[0] != tokens[1]
    assert tokens[1] == tokens[2] == tokens[3]
    assert fresh.await_count == 1


async def test_two_places_back_to_the_same_one_is_a_new_generation(projects, fresh):
    root = (await _row(BOTH))["root_path"]
    async with get_async_db() as db:
        await db.execute("UPDATE projects SET scope_token = 't', scope_root = root_path")
        await db.commit()
    await _save(BOTH, root, _touka(await _seen(BOTH)))
    after = await _row(BOTH)
    assert after["listed"] is None and after["scope_token"] != "t"


async def test_words_from_before_it_had_a_folder_do_not_come_along(projects, fresh, pointing):
    """世代記著「空的」（舊版填資料夾時不換）：指到電腦上又是空的，只比位置會以為沒有變."""
    async with get_async_db() as db:
        await db.execute("UPDATE projects SET scope_token = 't', scope_root = ''")
        await db.commit()
    await _save(IN_TOUKA, "", await _wish(IN_TOUKA, MAIN))
    assert (await _row(IN_TOUKA))["scope_token"] != "t"


async def test_a_new_project_on_the_computer_belongs_to_the_sender(projects, fresh, pointing):
    await _save("p_new", "", _computer(NEW, seen=None))
    row = await _row("p_new")
    assert (row["owner_user_id"], row["root_path"]) == (ME, "")
    assert (await place_of("p_new")).folders == _listing(NEW)


@pytest.mark.parametrize(
    ("who", "reason"),
    [
        # 這兩種平常改得了別人的專案：只有位置不行
        (ADMIN, "not_your_project"),
        (ACTING, "not_your_project"),
        # 這幾種連專案都碰不到，更早就擋了，沒有原因
        (OTHER, None),
        (SOUL, None),
        (SAME_NAME, None),
    ],
)
async def test_only_the_owner_says_where_it_is(projects, fresh, pointing, who, reason):
    root = (await _row(IN_TOUKA))["root_path"]
    for project_id in (IN_TOUKA, BLANK, LISTED, BOTH):
        seen, before = await _seen(project_id), await _row(project_id)
        asks = [
            _save(project_id, "", _computer(NEW, seen=seen), who),
            _save(project_id, "", _computer(MAIN, seen=seen), who),
            _save(project_id, root, _touka(seen), who),
            ui_sessions.get_project_place(project_id, who),
        ]
        for ask in asks:
            assert await _refused(ask) == (DENIED.value, reason)
        assert await _row(project_id) == before
    assert not fresh.await_count


@pytest.fixture
def shares_a_soul(monkeypatch: pytest.MonkeyPatch) -> None:
    """這個人和別人共用一個靈魂，那個靈魂在每個專案裡都有對話."""
    monkeypatch.setattr(ui_sessions, "_can_access_session", lambda _caller, _agent: True)
    monkeypatch.setattr(
        session_service, "get_project_agent_ids", AsyncMock(return_value=[SOUL.agent_id])
    )


async def test_sharing_a_soul_is_not_owning_the_project(
    projects, fresh, pointing, shares_a_soul, monkeypatch
):
    """讀不到主人時會改看靈魂；存和刪的時候讀到真的主人，就不讓他改名、換資料夾、刪掉."""
    monkeypatch.setattr(session_service, "get_project_owner", AsyncMock(return_value=None))
    root = (await _row(IN_TOUKA))["root_path"]
    for project_id, sent in ((IN_TOUKA, root), (LISTED, "")):
        before = await _row(project_id)
        delete = ui_sessions.delete_project(project_id, OTHER)
        for ask in (_save(project_id, sent, who=OTHER), delete):
            assert await _refused(ask) == (DENIED.value, "not_your_project")
            assert await _row(project_id) == before


async def test_sharing_a_soul_does_not_say_where_nobodys_project_is(
    projects, fresh, pointing, shares_a_soul
):
    """沒有主人的舊專案，他改得了名稱，但決定不了放在誰的電腦上."""
    async with get_async_db() as db:
        await db.execute("UPDATE projects SET owner_user_id = NULL")
        await db.commit()
    refused = await _refused(_save(IN_TOUKA, "", _computer(NEW, seen="x"), OTHER))
    assert refused == (DENIED.value, "project_has_no_owner")
    refused = await _refused(ui_sessions.get_project_place(IN_TOUKA, OTHER))
    assert refused == (DENIED.value, "project_has_no_owner")
    await _save(LISTED, "", who=OTHER)
    assert (await _row(LISTED))["name"] == "New name"
    await ui_sessions.delete_project(LISTED, OTHER)  # 刪得掉，和以前一樣
    assert await _row(LISTED) is None


# --- 誰的小幫手、現在開著什麼 ------------------------------------------------------

PLACE = "D" + ":/ComfyUI"


@pytest.fixture
def helper(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """配對的是專案主人，小幫手開著一個資料夾；``opened_to`` 是真的."""
    entry = LocalFolderEntry(name="Comfy", path=PLACE, writable=True, usable=True)
    world = SimpleNamespace(paired=ME, generation=1, folders=[entry])

    def current() -> SimpleNamespace | None:
        return world.paired and SimpleNamespace(human_id=world.paired, generation=1)

    store = SimpleNamespace(current=current)
    monkeypatch.setattr(local_folder_access, "get_local_pairing_store", lambda: store)
    monkeypatch.setattr(
        local_folder_access,
        "get_local_bridge",
        lambda: SimpleNamespace(
            generation=world.generation,
            folder_list=lambda: SimpleNamespace(folders=world.folders),
        ),
    )
    return world


async def test_the_paired_owner_points_at_a_folder_the_helper_has_open(projects, fresh, helper):
    await _save(IN_TOUKA, "", await _wish(IN_TOUKA, folder_key(PLACE)))
    listing = (await place_of(IN_TOUKA)).folders
    assert (listing.person, [(one.key, one.name) for one in listing.folders]) == (
        ME, [(folder_key(PLACE), "Comfy")]
    )  # fmt: skip


@pytest.mark.parametrize(
    ("changed", "who", "code", "reason"),
    [
        ({"paired": None}, OWNER, ErrorCode.LOCAL_HELPER_NOT_PAIRED, None),
        ({"paired": "x"}, OWNER, ErrorCode.LOCAL_HELPER_NOT_PAIRED_HUMAN, None),
        ({"generation": 2}, OWNER, ErrorCode.LOCAL_HELPER_PAIRING_CHANGED, None),
        ({}, PERSON, ErrorCode.AUTH_ADMIN_REQUIRED, None),  # 主人已經不是管理員
        ({"folders": []}, OWNER, GONE, None),
        ({"folders": None}, OWNER, GONE, "folders_unknown"),  # 離線：不能說成沒有開
    ],
)
async def test_a_folder_the_helper_does_not_vouch_for_is_refused(
    projects, fresh, helper, changed, who, code, reason
):
    before = await _row(IN_TOUKA)
    vars(helper).update(changed)
    refused = await _refused(_save(IN_TOUKA, "", await _wish(IN_TOUKA, folder_key(PLACE)), who))
    assert refused == (code.value, reason)
    assert await _row(IN_TOUKA) == before and not fresh.await_count
    await _save(LISTED, "", await _wish(LISTED, MAIN), who)  # 收回來的不看這些


async def test_a_project_without_an_owner_says_so(projects, fresh, pointing):
    async with get_async_db() as db:
        await db.execute("UPDATE projects SET owner_user_id = NULL")
        await db.commit()
    wish = _computer(NEW, seen="x")
    assert await _refused(_save(IN_TOUKA, "", wish)) == (DENIED.value, "project_has_no_owner")
    refused = await _refused(ui_sessions.get_project_place(IN_TOUKA, OWNER))
    assert refused == (DENIED.value, "project_has_no_owner")


async def test_the_placeholder_is_never_a_project(projects, fresh, pointing):
    wish = _computer(NEW, seen=None)
    assert (await _refused(_save(PLACEHOLDER_PROJECT_ID, "", wish)))[0] == DENIED.value


async def test_an_owner_who_is_no_longer_an_admin_can_still_take_it_back(projects, fresh, tmp_path):
    await _save(LISTED, "", await _wish(LISTED, MAIN), who=PERSON)
    assert len((await place_of(LISTED)).folders.folders) == 1
    root = str(tmp_path / "workspace" / "plain")
    await _save(LISTED, root, _touka(await _seen(LISTED)), who=PERSON)
    assert (await place_of(LISTED)).registered == root
    outside = _save(BOTH, str(tmp_path / "outside"), _touka(await _seen(BOTH)), who=PERSON)
    assert await _refused(outside) == (INVALID.value, "outside_workspace")


async def test_without_the_older_table_everything_still_works(projects, fresh, pointing):
    """還原舊備份、還沒重開：改名、填 Touka 的資料夾、刪除、指到電腦上都不失敗."""
    root = (await _row(IN_TOUKA))["root_path"]
    async with get_async_db() as db:
        await db.execute("DROP TABLE project_local_folders")
        await db.commit()
    await _save(BLANK, "")
    await _save(BLANK, root)
    await ui_sessions.delete_project(BLANK, OWNER)
    listed = await ui_sessions.list_projects(OWNER)
    assert {one["id"]: one["on_computer"] for one in listed} == {
        IN_TOUKA: False, LISTED: True, BOTH: False
    }  # fmt: skip
    await _save(IN_TOUKA, "", await _wish(IN_TOUKA, NEW))
    assert (await place_of(IN_TOUKA)).folders == _listing(NEW)


async def test_the_placeholder_project_has_no_place_to_show(projects):
    """心跳的佔位編號不是專案：就算有人搶先建了那一列，也不說它在哪裡."""
    async with get_async_db() as db:
        await db.execute("UPDATE projects SET id = ? WHERE id = ?", (PLACEHOLDER_PROJECT_ID, BLANK))
        await db.commit()
    refused = await _refused(ui_sessions.get_project_place(PLACEHOLDER_PROJECT_ID, OWNER))
    assert refused == (DENIED.value, None)


# --- 等的時候變了、寫到一半失敗 -----------------------------------------------------


async def test_a_project_deleted_while_waiting_is_not_brought_back(projects, fresh, tmp_path):
    async def _deleted(_request: Any) -> None:
        await ui_sessions.delete_project(IN_TOUKA, OWNER)

    fresh.side_effect = _deleted
    other = str(tmp_path / "workspace" / "other")
    assert await _refused(_save(IN_TOUKA, other)) == (STALE.value, None)
    assert await _row(IN_TOUKA) is None


async def test_a_folder_closed_while_waiting_is_not_written(projects, fresh, pointing, monkeypatch):
    """等當下驗證時資料夾關掉、或換人配對：寫入前再看一次."""
    before = await _row(IN_TOUKA)

    async def _unpaired(_request: Any) -> None:
        monkeypatch.setattr(project_workspaces, "opened_to", lambda _identity: NOBODY)

    fresh.side_effect = _unpaired
    refused = await _refused(_save(IN_TOUKA, "", await _wish(IN_TOUKA, NEW)))
    assert refused[0] == ErrorCode.LOCAL_HELPER_NOT_PAIRED.value
    assert await _row(IN_TOUKA) == before


@pytest.mark.parametrize("broken", ["away_permits_db.end_if_moved", "revoke_project"])
async def test_a_write_that_fails_halfway_changes_nothing(
    projects, fresh, pointing, monkeypatch, broken
):
    before = await _row(IN_TOUKA)
    wish = await _wish(IN_TOUKA, MAIN)
    module = "src.services.project_workspaces"
    monkeypatch.setattr(f"{module}.{broken}", AsyncMock(side_effect=OSError))
    assert (await _refused(_save(IN_TOUKA, "", wish)))[0] == ErrorCode.SYSTEM_ERROR.value
    assert await _row(IN_TOUKA) == before


async def _put_back(row: dict[str, Any], who: str) -> None:
    """把一個專案擺回這個樣子（刪掉重寫）."""
    async with get_async_db() as db:
        await db.execute("DELETE FROM projects WHERE id = ?", (row["id"],))
        await db.execute("DELETE FROM project_local_folders WHERE project_id = ?", (row["id"],))
        columns = [key for key in row if key != "listed"]
        await db.execute(
            f"INSERT INTO projects ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",  # noqa: S608
            [row[key] for key in columns],
        )
        if row["listed"]:
            await db.execute(
                "INSERT INTO project_local_folders VALUES (?, ?, ?, ?, ?, 1)",
                (row["id"], who, *row["listed"]),
            )
        await db.commit()


def _place(row: dict[str, Any] | None) -> tuple[Any, Any] | None:
    return row and (row["root_path"], row["listed"])


@pytest.mark.parametrize("who", [OWNER, PERSON])
@pytest.mark.parametrize(
    ("project_id", "keys"),
    [
        (IN_TOUKA, None), (IN_TOUKA, (MAIN,)), (IN_TOUKA, "touka"),
        (LISTED, None), (LISTED, (MAIN, MORE, NEW)), (LISTED, (MAIN,)), (LISTED, "touka"),
        (BOTH, None), (BOTH, (MAIN,)), (BOTH, "touka"), (LISTED, "an old tab"),
    ],
)  # fmt: skip
async def test_no_single_failed_read_leaves_something_else(
    projects, fresh, pointing, monkeypatch, project_id, keys, who
):
    """逐次讓一次讀取失敗：不是整個照做，就是拒絕而且一個字都沒變；不會有第三種樣子."""
    before = await _row(project_id)
    to_touka = keys in ("touka", "an old tab") or (project_id == IN_TOUKA and keys is None)
    root = (await _row(IN_TOUKA))["root_path"] if to_touka else ""
    seen = await _seen(project_id)
    place = _touka(seen) if keys == "touka" else None
    place = _computer(*keys, seen=seen) if isinstance(keys, tuple) else place
    if keys == "an old tab":
        done = _place(before)
    else:
        await _save(project_id, root, place, who)
        done = _place(await _row(project_id))
    refused = 0
    for which in range(1, 40):
        await _put_back(before, ME)
        with monkeypatch.context() as patch:
            opened = break_one_read(patch, which)
            try:
                await _save(project_id, root, place, who)
                assert _place(await _row(project_id)) == done, which
            except ToukaException:
                refused += 1
                assert await _row(project_id) == before, which
        if opened[0] < which:
            break
    assert refused >= 2 and which < 39  # 讀位置那次、寫入那次一定要拒絕


# --- 誰看得到什麼 -----------------------------------------------------------------


async def test_the_owner_sees_enough_to_change_it(projects):
    views = {}
    for project_id in (IN_TOUKA, BLANK, LISTED, BOTH):
        views[project_id] = await ui_sessions.get_project_place(project_id, OWNER)
    assert {one: (view.where, view.chosen, view.main) for one, view in views.items()} == {
        IN_TOUKA: ("touka", False, None),
        BLANK: ("computer", False, None),
        LISTED: ("computer", True, MAIN),
        BOTH: ("computer", False, None),
    }
    assert [one.name for one in views[LISTED].folders] == ["ComfyUI", "models"]
    root = (await _row(IN_TOUKA))["root_path"]
    assert [views[one].touka_root for one in (IN_TOUKA, LISTED, BOTH)] == [root, HOME_BEFORE, root]
    assert len({view.seen for view in views.values()}) == 4
    assert views[LISTED].seen == await _seen(LISTED)


async def test_a_list_someone_else_chose_is_not_shown(projects):
    """清單記的是別人（例如換過配對的人）：主人只知道要重新選，看不到那個人的資料夾."""
    async with get_async_db() as db:
        await db.execute("UPDATE project_local_folders SET person = 'x'")
        await db.commit()
    view = await ui_sessions.get_project_place(LISTED, OWNER)
    assert (view.where, view.chosen, view.folders, view.main) == ("computer", False, [], None)
    for shown in await _shown(LISTED, OWNER):
        assert _said(shown) == (True, "you", [])


async def _change(sql: str) -> str:
    async with get_async_db() as db:
        await db.execute(sql)
        await db.commit()
    return await _seen(LISTED)


async def test_what_counts_as_changed_meanwhile(projects):
    """主要的、哪幾個、世代、位置變了都算；只有名稱變了不算（存的時候會順手更新）."""
    seen = [await _seen(LISTED)]
    renamed = folders_json((MAIN, "Comfy 2"), (MORE, "models"))
    assert await _change(f"UPDATE project_local_folders SET folders = '{renamed}'") == seen[0]
    for sql in (
        f"UPDATE project_local_folders SET main = '{MORE}'",
        "UPDATE project_local_folders SET main = NULL",
        f"UPDATE project_local_folders SET folders = '{folders_json((MAIN, 'a'))}'",
        "UPDATE project_local_folders SET folders = 'unreadable'",
        "UPDATE project_local_folders SET folders = 'unreadable too'",
        "UPDATE projects SET scope_token = 'another'",
        "UPDATE projects SET root_path = 'Disk/x'",
        "DELETE FROM project_local_folders",
    ):
        seen.append(await _change(sql))
    assert len(set(seen)) == len(seen)


async def test_an_unreadable_place_is_not_shown_as_touka(projects, monkeypatch):
    break_one_read(monkeypatch, 1)
    refused = await _refused(ui_sessions.get_project_place(LISTED, OWNER))
    assert refused == (ErrorCode.SYSTEM_ERROR.value, "place_unknown")


@pytest.mark.parametrize("ask", ["see", "rename", "delete"])
async def test_a_failed_read_is_not_called_a_missing_permission(projects, monkeypatch, ask):
    """主人是一般帳號：一次讀不到主人是誰，照做或請他再試，不說成他沒有權限."""
    before, refused = await _row(LISTED), []
    for which in range(1, 40):
        with monkeypatch.context() as patch:
            opened = break_one_read(patch, which)
            asks = {
                "see": lambda: ui_sessions.get_project_place(LISTED, PERSON),
                "rename": lambda: _save(LISTED, "", who=PERSON),
                "delete": lambda: ui_sessions.delete_project(LISTED, PERSON),
            }
            try:
                await asks[ask]()
            except ToukaException as exc:
                refused.append(exc.detail["code"])
        if opened[0] < which:
            break
        if ask == "delete":
            await _put_back(before, ME)
    assert set(refused) == {ErrorCode.SYSTEM_ERROR.value} and which < 39


async def _shown(project_id: str, who: AgentIdentity) -> list[dict[str, Any]]:
    listed = await ui_sessions.list_projects(who)
    overview = await ui_sessions.get_project_overview(project_id, who)
    return [next(one for one in listed if one["id"] == project_id), overview["project"]]


def _said(shown: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(shown.get(one) for one in ("on_computer", "owned_by", "computer_folders"))


@pytest.mark.parametrize("who", [OWNER, ADMIN])
async def test_the_list_says_whose_and_only_the_owner_hears_which(projects, who):
    """在電腦上的才說是誰的；沒選過的是空清單，和「讀不到」分得開."""
    mine = who is OWNER
    whose, none = ("you", []) if mine else ("someone_else", None)
    expected = {
        IN_TOUKA: (False, None, None), BLANK: (True, whose, none), BOTH: (True, whose, none),
        LISTED: (True, whose, MINE if mine else None),
    }  # fmt: skip
    for project_id, said in expected.items():
        for shown in await _shown(project_id, who):
            assert _said(shown) == said
            secrets = ALWAYS_SECRET if mine else (*ALWAYS_SECRET, MAIN, MORE, ME)
            assert not [secret for secret in secrets if secret in json.dumps(shown)]


async def test_the_list_says_when_nobody_owns_it(projects):
    async with get_async_db() as db:
        await db.execute("UPDATE projects SET owner_user_id = NULL")
        await db.commit()
    for shown in await _shown(LISTED, OWNER):
        assert _said(shown) == (True, "nobody", None)


@pytest.mark.parametrize("who", [ACTING, SAME_NAME])
async def test_a_soul_with_the_name_of_the_owner_is_not_the_owner(projects, who):
    said = await project_workspaces.shown_to(who)
    assert said({"id": LISTED, "on_computer": True}, ME) == {"owned_by": "someone_else"}


async def test_the_list_works_without_the_folders(projects, monkeypatch):
    unread = AsyncMock(side_effect=OSError)
    monkeypatch.setattr(project_workspaces, "_chosen_by", unread)
    for shown in await _shown(LISTED, OWNER):
        assert _said(shown) == (True, "you", None)


async def test_the_list_works_when_nobody_knows_which_are_on_a_computer(projects, monkeypatch):
    """專案照列；有資料夾的可能兩邊都有值，說不準就不說."""
    unreadable = AsyncMock(side_effect=OSError)
    monkeypatch.setattr(project_workspaces.project_folders_db, "listed_rows", unreadable)
    shown = {one["id"]: one.get("on_computer") for one in await ui_sessions.list_projects(OWNER)}
    assert {one: shown[one] for one in (IN_TOUKA, BLANK, LISTED, BOTH)} == {
        IN_TOUKA: None, BLANK: True, LISTED: True, BOTH: None
    }  # fmt: skip


# --- 刪掉 ------------------------------------------------------------------------


async def _project_in(session_id: str) -> str | None:
    async with get_async_db() as db:
        ask = "SELECT project_id FROM user_sessions WHERE id = ?"
        cursor = await db.execute(ask, (session_id,))
        return (await cursor.fetchone())["project_id"]


@pytest.mark.parametrize(
    "broken", ["project_workspaces.read_now", "revoke_project", "away_permits_db.forget_project"]
)
async def test_a_delete_that_fails_changes_nothing(projects, monkeypatch, broken):
    """讀不到現在是誰的、寫到一半失敗：拒絕，專案、清單和裡面的對話都還在."""
    await session_service.upsert_session(
        "s1", "t", {"messages": {}, "currentId": None}, identity=SAME_NAME, project_id=LISTED
    )
    before = await _row(LISTED)
    with monkeypatch.context() as patch:
        patch.setattr(f"src.routers.ui_sessions.{broken}", AsyncMock(side_effect=OSError))
        refused = await _refused(ui_sessions.delete_project(LISTED, OWNER))
    assert refused == (ErrorCode.SYSTEM_ERROR.value, None)
    assert await _row(LISTED) == before and await _project_in("s1") == LISTED
    await ui_sessions.delete_project(LISTED, OWNER)
    assert await _row(LISTED) is None and await _project_in("s1") is None


@pytest.mark.parametrize("who", [OTHER, SAME_NAME])
async def test_one_failed_read_does_not_open_a_left_over_project(projects, monkeypatch, who):
    """沒有主人也沒有對話的專案只有管理員能動：讀不到它在不在時，不當成新專案.

    靈魂的「這個人是誰」也是 ``None``：和沒有主人不是同一個人。
    """
    async with get_async_db() as db:
        await db.execute("UPDATE projects SET owner_user_id = NULL")
        await db.commit()
    before = await _row(IN_TOUKA)
    for which in range(1, 10):
        with monkeypatch.context() as patch:
            opened = break_one_read(patch, which)
            refused = await _refused(ui_sessions.delete_project(IN_TOUKA, who))
        assert refused[0] in (DENIED.value, ErrorCode.SYSTEM_ERROR.value), which
        assert await _row(IN_TOUKA) == before, which
        if opened[0] < which:
            break
    assert 3 < which < 9


async def test_a_new_project_is_not_called_a_missing_permission(
    projects, fresh, monkeypatch, tmp_path
):
    """一般帳號新建專案時剛好有一次讀不到：照做或請他再試，不說成沒有權限."""
    refused = []
    for which in range(1, 40):
        with monkeypatch.context() as patch:
            opened = break_one_read(patch, which)
            try:
                await _save(f"new-{which}", str(tmp_path / "workspace" / "other"), who=PERSON)
            except ToukaException as exc:
                refused.append(exc.detail["code"])
        if opened[0] < which:
            break
    assert set(refused) == {ErrorCode.SYSTEM_ERROR.value} and which < 39


async def test_a_project_from_before_generations_can_be_deleted(projects):
    """剛還原 2026-12-15 以前的備份、還沒重開：沒有世代那兩欄也刪得掉."""
    async with get_async_db() as db:
        await db.execute("ALTER TABLE projects DROP COLUMN scope_token")
        await db.execute("ALTER TABLE projects DROP COLUMN scope_root")
        await db.commit()
    await ui_sessions.delete_project(LISTED, OWNER)
    assert await _row(LISTED) is None


async def test_deleting_takes_the_list_with_it(projects):
    await ui_sessions.delete_project(LISTED, OWNER)
    await session_service.clear_projects_owned_by(ME)
    async with get_async_db() as db:
        cursor = await db.execute("SELECT COUNT(*) FROM project_local_folders")
        assert (await cursor.fetchone())[0] == 0


async def test_an_unreadable_list_is_chosen_again_not_guessed(projects, fresh, pointing):
    await choose_folders(LISTED, "{", MAIN)
    view = await ui_sessions.get_project_place(LISTED, OWNER)
    assert (view.chosen, view.folders, view.main) == (False, [], None)
    await _save(LISTED, "", _computer(MORE, seen=view.seen))
    assert (await place_of(LISTED)).folders == _listing(MORE)
