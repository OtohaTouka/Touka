"""專案頁「建一個新資料夾」（ADR-0395）.

- 只有人類；靈魂寫檔也不會多出專案資料夾。
- 每次當下驗證；名稱、同名、登記、執行器都先看過才驗證，不行就什麼都沒發生。
- 已經有同名的東西（資料夾、檔案、好的或斷掉的連結，只差大小寫也算）一律請人換一個，原本的內容不動。
- 建好之後任何一步失敗就收回空資料夾；裡面有東西、登記裡有它、或連登記都讀不到就留著，不遞迴刪。
- 登記的寫法是工作區根的寫法，建與收回用這個行程裡真正的位置。
- 不能建的原因，專案頁先問到的和按下去得到的是同一個；兩種語言都有話說。
全部在測試沙盒：工作區、專用空間在 tmp_path，執行器與清 HOME 是替身。擁有者與權限由
``tests/docker/executor_check.py`` 在真的映像裡驗。
"""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from src.core.exceptions import ErrorCode, ToukaException
from src.models.autonomy import RelaxationsConfig
from src.models.identity import AgentIdentity
from src.models.projects import NewFolderProject, NotCreated, ProjectModel
from src.routers import project_creation as endpoint
from src.routers import ui_sessions
from src.services import project_creation, project_root_gate, project_workspaces
from src.services import resource_manager as rm_module
from src.services.autonomy import autonomy_service
from src.services.gdpr_export_service import EXPORT_EXCLUDED
from src.services.isolation import profiles, project_binding
from src.services.isolation.executor_session import PROJECT_ROOT_NAME
from src.services.isolation.home_wipe import HomeWipeError
from src.services.isolation.status import EXECUTOR_UNREACHABLE
from src.services.project_root_gate import check_project_root
from src.services.resource_manager import resource_manager
from src.tools import file_verbs
from src.utils import async_db, folder_owners_db
from src.utils.async_db import get_async_db, get_project_root_path, init_db_async
from src.utils.touka_dirs import PROTECTED_LOCATION, SCAN_LIMIT

from tests.helpers.bare_request import bare_request
from tests.support.links import make_dir_link
from tests.support.project_places import point_at_computer
from tests.support.zone_roots import point_zone_roots

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

USER = AgentIdentity.for_role(agent_id="newUser", role="Base", is_human=True, capabilities=[])
OTHER = AgentIdentity.for_role(agent_id="newOther", role="Base", is_human=True, capabilities=[])
ADMIN = AgentIdentity.for_role(agent_id="newAdmin", role="admin", is_human=True, capabilities=[])
SOUL = AgentIdentity.for_role(agent_id="NewSoul", role="Owner", is_human=False, capabilities=[])
AS_SOUL = AgentIdentity.for_role(agent_id="NewSoul", role="admin", is_human=False, capabilities=[])
DEBUGGER = AgentIdentity.for_role(
    agent_id="DebugAgent", role="Debugger", is_human=False, capabilities=[]
)
_LOCALES = Path(__file__).resolve().parents[2] / "ToukaChat" / "src" / "locales"
EXISTS = ErrorCode.PROJECT_FOLDER_EXISTS.value
NOT_CREATED = ErrorCode.PROJECT_FOLDER_NOT_CREATED.value
TAKEN = ErrorCode.PROJECT_FOLDER_TAKEN.value


class _Space:
    """假的執行器：清 HOME 只記下來；``fail`` 是清不掉的原因，``during`` 在清的時候做."""

    def __init__(self, workspace: Path, anchor: Path) -> None:
        self.workspace, self.anchor = workspace, anchor
        self.fresh = AsyncMock()
        self.wiped: list[str] = []
        self.fail: str | None = None
        self.during: Callable[[], Awaitable[None]] | None = None
        self.executor_issue: str | None = None

    async def wipe(self, name: str, project: Path) -> None:
        assert project == self.anchor / name and project.is_dir()  # 先建好才清
        assert project_binding.binding_lock.locked()  # 從建到登記都拿著登記鎖
        self.wiped.append(name)
        await asyncio.sleep(0)
        if self.during:
            await self.during()
        if self.fail:
            raise HomeWipeError(self.fail)

    def left(self) -> list[str]:
        return sorted(one.name for one in self.anchor.iterdir())


@pytest.fixture
async def space(tmp_path, monkeypatch) -> _Space:
    monkeypatch.setattr(async_db, "get_db_path", lambda: tmp_path / "new.db")
    await init_db_async()
    workspace = (tmp_path / "workspace").resolve()
    anchor = workspace / PROJECT_ROOT_NAME
    anchor.mkdir(parents=True)
    rig = _Space(workspace, anchor)

    async def _workspace_root() -> Path:
        return workspace

    monkeypatch.setattr(resource_manager, "_get_workspace_root", _workspace_root)
    monkeypatch.setattr(resource_manager, "_is_docker", False)
    for module in (project_binding, project_creation, profiles):
        monkeypatch.setattr(module, "configured_projects_root", lambda: anchor)
    monkeypatch.setattr(project_binding, "binding_lock", asyncio.Lock())
    monkeypatch.setattr(project_binding, "wipe_project_home", rig.wipe)
    monitor = project_creation.isolation_monitor
    monkeypatch.setattr(monitor, "ensure_ready", AsyncMock())
    monkeypatch.setattr(monitor, "dedicated_executor_issue", lambda: rig.executor_issue)
    monkeypatch.setattr(endpoint, "require_fresh_now", rig.fresh)
    return rig


async def _press(
    folder: str, who: AgentIdentity = USER, name: str = "My game"
) -> tuple[str, str]:
    """按下「儲存」；回（專案編號, 登記的位置）."""
    wanted = NewFolderProject(name=name, folder=folder, description="d")
    made = await endpoint.create_in_new_folder(wanted, bare_request(), who)
    return made.project_id, made.root_path


async def _refused(folder: str, who: AgentIdentity = USER) -> tuple[str, str | None]:
    with pytest.raises(ToukaException) as raised:
        await _press(folder, who)
    return raised.value.detail["code"], raised.value.detail.get("reason")


async def _rows() -> list[dict[str, Any]]:
    async with get_async_db() as db:
        cursor = await db.execute("SELECT * FROM projects ORDER BY id")
        return [dict(row) for row in await cursor.fetchall()]


async def _register(project_id: str, root: str, who: AgentIdentity = OTHER) -> None:
    body = ProjectModel(id=project_id, name=project_id, root_path=root)
    await ui_sessions.save_project(body, bare_request(), who)


def _switches(monkeypatch: pytest.MonkeyPatch, stored: object) -> None:
    monkeypatch.setitem(autonomy_service.config, "relaxations", stored)


# --- 建好 -------------------------------------------------------------------------------


@pytest.mark.parametrize("who", [USER, ADMIN])
async def test_the_folder_is_made_and_registered_to_whoever_pressed(space, caplog, who):
    with caplog.at_level(logging.WARNING):
        project_id, root = await _press("my-game", who)
    assert root == f"{space.workspace.as_posix()}/{PROJECT_ROOT_NAME}/my-game"
    assert space.left() == ["my-game"] and not list((space.anchor / "my-game").iterdir())
    assert space.wiped == ["my-game"]  # 同名的舊專案留下的 HOME 不沿用
    assert space.fresh.await_count == 1
    [row] = await _rows()
    assert (row["id"], row["name"], row["root_path"]) == (project_id, "My game", root)
    assert (row["owner_user_id"], row["description"]) == (who.agent_id, "d")
    said = [record.getMessage() for record in caplog.records if "AUDIT" in record.getMessage()]
    assert len(said) == 1 and all(word in said[0] for word in (who.agent_id, "my-game", project_id))


async def test_the_folder_is_made_where_the_space_really_is(space, monkeypatch, tmp_path):
    """工作區根是主機上的路徑：登記照那個寫法，資料夾建在容器裡掛著的位置."""
    host = tmp_path / "on-the-host"

    async def _host_root() -> Path:
        return host

    monkeypatch.setattr(resource_manager, "_is_docker", True)
    monkeypatch.setattr(resource_manager, "_container_mount", space.workspace)
    monkeypatch.setattr(resource_manager, "_get_workspace_root", _host_root)
    _project_id, root = await _press("my-game")
    view = await ui_sessions.get_workspace_settings(USER)
    assert root == f"{view['project_space']}/my-game" == f"{host.as_posix()}/touka-projects/my-game"
    assert space.left() == ["my-game"] and not host.exists()


async def test_a_plain_user_can_use_what_the_button_made(space):
    """登記時的根目錄檢查這條路沒有做（位置是 Touka 算的）：做出來的要過得了每次使用時的那一道."""
    project_id, root = await _press("my-game")
    verdict = await check_project_root(project_id, USER, structural=True)
    assert verdict.reason is None and Path(str(verdict.root)) == Path(root)


# --- 名稱、同名 ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "folder",
    ["", " ", "我的遊戲", "my game", "a/b", "a\\b", "..", ".", ".git", "-x", "a" * 65, "CON", "nul",
     "a:b", "x\n", "soul", "Personal_Drive", "toukaproxy"],
)  # fmt: skip
async def test_a_name_touka_cannot_use_does_nothing(space, folder):
    assert await _refused(folder) == ("VALIDATION_ERROR", "new_folder_name")
    assert space.left() == [] and await _rows() == []
    assert space.fresh.await_count == 0


def _a_folder(at: Path, _elsewhere: Path) -> None:
    at.mkdir()
    (at / "keep.txt").write_text("mine", encoding="utf-8")


def _a_file(at: Path, _elsewhere: Path) -> None:
    at.write_text("mine", encoding="utf-8")


def _a_link(at: Path, elsewhere: Path) -> None:
    _a_folder(elsewhere, at)
    make_dir_link(at, elsewhere)


def _a_broken_link(at: Path, elsewhere: Path) -> None:
    elsewhere.mkdir()
    make_dir_link(at, elsewhere)
    elsewhere.rmdir()


def _kept_as(at: Path) -> tuple[int, ...]:
    """東西本身有沒有被動過；不比 ``st_atime``：Linux 上光是讀連結就會更新它."""
    info = at.lstat()
    return info.st_mode, info.st_ino, info.st_nlink, info.st_size, info.st_mtime_ns


@pytest.mark.parametrize("asked", ["taken", "TAKEN"])
@pytest.mark.parametrize("put", [_a_folder, _a_file, _a_link, _a_broken_link])
async def test_what_is_already_there_is_never_touched(space, tmp_path, monkeypatch, put, asked):
    there, elsewhere = space.anchor / "Taken", tmp_path / "elsewhere"
    put(there, elsewhere)
    before = _kept_as(there)
    assert await _refused(asked) == (EXISTS, None)
    assert space.fresh.await_count == 0  # 不用先拿手機驗證才知道
    # 檢查完才出現的（別人同時 docker exec mkdir）：建的那一刻也不蓋掉
    monkeypatch.setattr(resource_manager, "list_child_names", lambda *_a, **_k: [])
    assert await _refused("Taken") == (EXISTS, None)
    assert space.left() == ["Taken"] and _kept_as(there) == before
    if put is not _a_broken_link:
        kept = there if there.is_file() else there / "keep.txt"
        assert kept.read_text(encoding="utf-8") == "mine"
    assert elsewhere.exists() == (put is _a_link)
    assert await _rows() == [] and space.wiped == []


@pytest.mark.parametrize("second", [USER, OTHER])
async def test_two_presses_at_once_make_one_project(space, second):
    results = await asyncio.gather(
        _press("my-game"), _press("My-Game", second), return_exceptions=True
    )
    errors = [one for one in results if isinstance(one, ToukaException)]
    assert [one.detail["code"] for one in errors] == [EXISTS]
    assert len(space.left()) == 1 and len(await _rows()) == 1


@pytest.mark.parametrize("old", ["old", ""])
async def test_a_name_still_registered_is_not_given_away(space, monkeypatch, old):
    """資料夾不見了，登記還在；或原本的專案改到電腦上：名稱都還是別人的（編號是空字串的也算）."""
    folder = space.anchor / "gone"
    folder.mkdir()
    await _register(old, str(folder))
    folder.rmdir()
    assert await _refused("Gone") == (TAKEN, None)
    folder.mkdir()
    await point_at_computer(monkeypatch, old, OTHER)
    folder.rmdir()
    assert await _refused("gone") == (TAKEN, "left_for_computer")
    assert space.left() == [] and space.fresh.await_count == 0


# --- 登記不見之後，資料夾還在（ADR-0332 的「上一位主人」） ------------------------------------

WAYS_TO_LEAVE = [
    "deleted", "data cleared", "account deleted", "moved to another folder",
    "on the computer, then deleted",
]  # fmt: skip
SOMEONE = (TAKEN, "left_by_someone_else")


@pytest.fixture
def host(space, monkeypatch, tmp_path) -> Callable[[str], str]:
    """Docker 的寫法：登記的是主機上的路徑，裡面的資料夾不跟著變；叫它就把工作區根換成另一個."""
    now = [tmp_path / "host1"]

    async def _host_root() -> Path:
        return now[0]

    monkeypatch.setattr(resource_manager, "_is_docker", True)
    monkeypatch.setattr(resource_manager, "_container_mount", space.workspace)
    monkeypatch.setattr(resource_manager, "_get_workspace_root", _host_root)

    def _move(name: str) -> str:
        now[0] = tmp_path / name
        return f"{now[0].as_posix()}/{PROJECT_ROOT_NAME}/my-game"

    return _move


async def _sql(statement: str, *values: object) -> list[tuple[Any, ...]]:
    async with get_async_db() as db:
        rows = await (await db.execute(statement, values)).fetchall()
        await db.commit()
    return [tuple(row) for row in rows]


async def _turned_away(project_id: str, root: str, who: AgentIdentity) -> tuple[str, str | None]:
    """登記被拒：什麼都沒寫、沒清，也沒說原本是誰的、專案叫什麼；回（錯誤碼, 原因）."""
    before = await _rows()
    with pytest.raises(ToukaException) as raised:
        await _register(project_id, root, who)
    assert await _rows() == before
    detail = raised.value.detail
    said = json.dumps(detail, ensure_ascii=False)
    assert not any(word in said for word in (USER.agent_id, "My game", PROJECT_ROOT_NAME))
    return detail["code"], detail.get("reason")


async def _leave(space: _Space, monkeypatch: pytest.MonkeyPatch, project_id: str, how: str) -> None:
    if how.startswith("on the computer"):
        await point_at_computer(monkeypatch, project_id, USER)
    if how in {"data cleared", "account deleted"}:
        ended = how == "account deleted"
        assert await project_binding.clear_owned_projects(USER.agent_id, account_gone=ended) == 1
    elif how == "moved to another folder":
        (space.anchor / "second").mkdir()
        await _register(project_id, str(space.anchor / "second"), USER)
    else:
        await ui_sessions.delete_project(project_id, USER)


@pytest.mark.parametrize("registered", ["now", "before the update"])
@pytest.mark.parametrize("how", WAYS_TO_LEAVE)
async def test_the_folder_left_behind_is_not_given_to_somebody_else(
    space, monkeypatch, how, registered
):
    """四個確認、換資料夾的提醒與文件都這樣說：改了這條規則，那幾句話要一起改."""
    project_id, root = await _press("my-game")
    kept = space.anchor / "my-game" / "keep.txt"
    kept.write_text("mine", encoding="utf-8")
    if registered != "now":
        await _sql("DROP TABLE project_folder_owners")
    await _leave(space, monkeypatch, project_id, how)
    space.wiped.clear()
    (space.anchor / "MY-GAME").mkdir(exist_ok=True)  # Linux 上是另一個資料夾，照樣算同一個
    for spelled in (root, f"{root}/", str(space.anchor / "MY-GAME")):
        assert await _turned_away("theirs", spelled, OTHER) == SOMEONE
    same_name = AgentIdentity.for_role(USER.agent_id, "Owner", is_human=False, capabilities=[])
    for not_a_person in (AS_SOUL, same_name):
        assert await _turned_away("theirs", root, not_a_person) == SOMEONE
    assert space.wiped == [] and kept.read_text(encoding="utf-8") == "mine"
    if how == "account deleted":
        assert await _turned_away("back", root, USER) == SOMEONE
        assert USER.agent_id not in str(await _sql("SELECT * FROM project_folder_owners"))
        await _register("back", root, ADMIN)
    else:
        await _register("back", root, USER)
    assert space.wiped == ["my-game"]


def test_the_data_export_says_the_record_is_not_in_it():
    assert any(item.startswith("project_folder_owners ") for item in EXPORT_EXCLUDED)


async def test_an_administrator_can_take_it_and_becomes_the_last_owner(space):
    project_id, root = await _press("my-game")
    await ui_sessions.delete_project(project_id, USER)
    await _register("admins", root, ADMIN)
    await ui_sessions.delete_project("admins", ADMIN)
    for who in (USER, OTHER):
        assert await _turned_away("again", root, who) == SOMEONE
    await _register("admins", root, ADMIN)


async def test_an_administrator_can_hand_it_to_somebody(space, monkeypatch):
    """編輯那個人的專案，把資料夾改成這個：之後他就是上一位主人，改到電腦上再改回來也算他的."""
    project_id, root = await _press("my-game")
    await ui_sessions.delete_project(project_id, USER)
    theirs, _root = await _press("other", OTHER)
    assert await _turned_away(theirs, root, OTHER) == SOMEONE
    await _register(theirs, f"{root}/", ADMIN)  # 寫法不一樣也是同一個：看最後一次
    assert [row["owner_user_id"] for row in await _rows()] == [OTHER.agent_id]
    await _register(theirs, str(space.anchor / "other"), OTHER)
    assert await _turned_away("mine", root, USER) == SOMEONE
    await _register(theirs, root, OTHER)
    await point_at_computer(monkeypatch, theirs, OTHER)
    seen = (await ui_sessions.get_project_place(theirs, OTHER)).seen
    back = ProjectModel(id=theirs, name="t", root_path=root, place={"seen": seen, "to": "touka"})
    await ui_sessions.save_project(back, bare_request(), OTHER)
    await ui_sessions.delete_project(theirs, OTHER)
    assert await _turned_away("mine", root, USER) == SOMEONE
    await _register("again", root, OTHER)


async def test_an_administrator_can_give_it_back(space):
    """給了別人、又還給原本的人，每次寫法都不一樣：看最後一次，不看第一次."""
    project_id, root = await _press("my-game")
    await ui_sessions.delete_project(project_id, USER)
    theirs, _root = await _press("other", OTHER)
    mine, _root = await _press("mine", USER)
    await _register(theirs, f"{root}/", ADMIN)
    await _register(theirs, str(space.anchor / "other"), OTHER)
    await _register(mine, root, ADMIN)
    await ui_sessions.delete_project(mine, USER)
    assert await _turned_away(theirs, root, OTHER) == SOMEONE
    await _register("back", root, USER)


async def test_a_folder_of_another_case_does_not_open_the_first_one(space):
    """Linux 上只差大小寫的是兩個資料夾：管理員把其中一個給了別人，另一個還是原本那個人的."""
    project_id, root = await _press("my-game")
    await ui_sessions.delete_project(project_id, USER)
    theirs, _root = await _press("other", OTHER)
    twin = space.anchor / "MY-GAME"
    twin.mkdir(exist_ok=True)
    await _register(theirs, str(twin), ADMIN)
    await ui_sessions.delete_project(theirs, OTHER)
    assert await _turned_away("mine", root, OTHER) == SOMEONE
    assert await _turned_away("back", str(twin), USER) == SOMEONE
    third = space.anchor / "My-Game"  # 自己沒有記錄，只差大小寫的兩個是不同人的：誰都不給
    third.mkdir(exist_ok=True)
    for who in (USER, OTHER):
        assert await _turned_away("new", str(third), who) == SOMEONE
    await _register("again", str(twin), OTHER)
    await ui_sessions.delete_project("again", OTHER)
    await _register("back", root, USER)


async def test_an_administrator_who_deletes_it_does_not_become_its_owner(space):
    project_id, root = await _press("my-game")
    await ui_sessions.delete_project(project_id, ADMIN)
    assert await _turned_away("theirs", root, OTHER) == SOMEONE
    await _register("back", root, USER)


async def test_a_folder_made_anew_belongs_to_whoever_made_it(space):
    """舊的資料夾已經從磁碟刪掉：裡面沒有東西要保護，同名的可以再建；之後算新的人的."""
    project_id, root = await _press("my-game")
    await ui_sessions.delete_project(project_id, USER)
    (space.anchor / "my-game").rmdir()
    made, _root = await _press("my-game", OTHER)
    await ui_sessions.delete_project(made, OTHER)
    assert await _turned_away("mine", root, USER) == SOMEONE
    await _register("again", root, OTHER)


async def test_a_project_nobody_owned_leaves_its_folder_to_administrators(space):
    project_id, root = await _press("my-game")
    await _sql("UPDATE projects SET owner_user_id = NULL")
    await ui_sessions.delete_project(project_id, ADMIN)
    assert await _turned_away("theirs", root, USER) == SOMEONE
    await _register("admins", root, ADMIN)


async def test_both_places_of_a_project_are_remembered(space, monkeypatch):
    """更新前就改到電腦上、又在舊版填過路徑：兩個位置都還算它的，刪掉後兩個都不給別人."""
    project_id, root = await _press("my-game")
    await point_at_computer(monkeypatch, project_id, USER)
    second = space.anchor / "second"
    second.mkdir()
    await _sql("UPDATE projects SET root_path = ?", str(second))
    await _sql("DROP TABLE project_folder_owners")
    await ui_sessions.delete_project(project_id, USER)
    for left in (root, str(second)):
        assert await _turned_away("theirs", left, OTHER) == SOMEONE


async def test_a_folder_that_only_looks_the_same_does_not_count(space):
    """工作區別處也叫 touka-projects 的：登記過、刪掉，都不會變成專用空間那個資料夾的主人."""
    project_id, root = await _press("my-game")
    await ui_sessions.delete_project(project_id, USER)
    lookalike = space.workspace / "sub" / PROJECT_ROOT_NAME / "my-game"
    lookalike.mkdir(parents=True)
    await _register("fake", str(lookalike), OTHER)
    assert await _turned_away("theirs", root, OTHER) == SOMEONE
    await ui_sessions.delete_project("fake", OTHER)
    assert await _turned_away("theirs", root, OTHER) == SOMEONE


@pytest.mark.parametrize("name", ["plain", f"old-{PROJECT_ROOT_NAME}-backup"])
async def test_folders_elsewhere_stay_as_they_were(space, name):
    """專用空間以外本來就不查重複，兩個人可以同時登記同一個：只擋刪掉之後沒有用，也不記."""
    plain = space.workspace / name
    plain.mkdir()
    await _register("a", str(plain), USER)
    await ui_sessions.delete_project("a", USER)
    await _register("b", str(plain), OTHER)
    assert await _sql("SELECT * FROM project_folder_owners") == []


@pytest.mark.parametrize("registered", ["now", "before the update"])
async def test_a_new_workspace_root_does_not_lose_the_record(space, host, registered):
    """管理員把工作區搬到別的磁碟：登記的寫法變了，資料夾還是同一個."""
    project_id, _root = await _press("my-game")
    if registered != "now":
        await _sql("DROP TABLE project_folder_owners")
        await init_db_async()  # 更新後第一次啟動
    moved = host("host2")
    assert await _turned_away("theirs", moved, OTHER) == SOMEONE  # 舊的登記對不上了，靠記錄擋
    await ui_sessions.delete_project(project_id, USER)
    assert await _turned_away("theirs", moved, OTHER) == SOMEONE
    await _register("back", moved, USER)


async def test_the_same_spelling_somewhere_else_does_not_touch_the_record(space, host):
    """工作區根改到上一層的時候，同樣的寫法指的是別處：登記、刪掉都不動到記錄."""
    project_id, root = await _press("my-game")
    await ui_sessions.delete_project(project_id, USER)
    host("")
    (space.workspace / "host1" / PROJECT_ROOT_NAME / "my-game").mkdir(parents=True)
    await _register("fake", root, OTHER)
    await ui_sessions.delete_project("fake", OTHER)
    host("host1")
    assert await _turned_away("theirs", root, OTHER) == SOMEONE
    await _register("back", root, USER)


async def test_every_start_notes_what_is_registered(space, monkeypatch):
    """更新前登記的、裝回舊版那段時間登記的都算；有一個記不了，其他的照記，也不擋啟動."""
    broken, _root = await _press("broken")
    project_id, root = await _press("my-game")
    await _sql("UPDATE projects SET owner_user_id = ?", OTHER.agent_id)  # 舊版那段時間換了人
    real = folder_owners_db.note

    async def _note(db: Any, one: str) -> None:
        if one == broken:
            raise OSError
        await real(db, one)

    monkeypatch.setattr(folder_owners_db, "note", _note)
    await init_db_async()
    kept = dict(await _sql("SELECT name, owner FROM project_folder_owners"))
    assert kept == {"broken": USER.agent_id, "my-game": OTHER.agent_id}
    await _sql("DELETE FROM projects WHERE id = ?", project_id)
    assert await _turned_away("mine", root, USER) == SOMEONE


async def test_the_account_number_is_gone_even_if_the_clean_up_fails(space, monkeypatch):
    """停指令、清 HOME 可能很久、可能出錯：帳號刪掉時，記錄裡的編號在那之前就清掉."""
    _project_id, root = await _press("my-game")
    with monkeypatch.context() as patch:
        stop = AsyncMock(side_effect=OSError)
        patch.setattr(project_binding.running_commands, "stop", stop)
        with pytest.raises(OSError):
            await project_binding.clear_owned_projects(USER.agent_id, account_gone=True)
    assert await _rows() == []
    assert await _sql("SELECT owner FROM project_folder_owners") == [("",)]
    for who in (USER, OTHER):
        assert await _turned_away("theirs", root, who) == SOMEONE
    await _register("admins", root, ADMIN)


async def test_a_folder_left_before_the_update_is_not_known(space):
    """更新前就刪掉專案的沒有記錄，擋不到；剛還原的舊備份沒有這張表也一樣."""
    project_id, root = await _press("my-game")
    await ui_sessions.delete_project(project_id, USER)
    await _sql("DROP TABLE project_folder_owners")
    await _register("theirs", root, OTHER)
    assert [row["id"] for row in await _rows()] == ["theirs"]


@pytest.mark.parametrize("how", ["deleted", "data cleared", "moved to another folder"])
async def test_a_project_is_not_let_go_without_the_record(space, monkeypatch, how):
    """記不下來就整個不做：不會變成刪掉了、又沒有人知道原本是誰的."""
    project_id, _root = await _press("my-game")
    before = await _rows()
    monkeypatch.setattr(folder_owners_db, "note", AsyncMock(side_effect=OSError))
    with pytest.raises((ToukaException, OSError)):
        await _leave(space, monkeypatch, project_id, how)
    assert await _rows() == before


async def test_a_registration_that_fails_does_not_change_the_last_owner(space, monkeypatch):
    project_id, root = await _press("my-game")
    await ui_sessions.delete_project(project_id, USER)
    with monkeypatch.context() as patch:
        patch.setattr(project_workspaces, "revoke_project", AsyncMock(side_effect=OSError))
        with pytest.raises(ToukaException):
            await _register("admins", root, ADMIN)
    await _register("back", root, USER)


async def test_when_the_last_owner_cannot_be_read_nobody_gets_it(space, monkeypatch):
    project_id, root = await _press("my-game")
    await ui_sessions.delete_project(project_id, USER)
    monkeypatch.setattr(folder_owners_db, "last_owners", AsyncMock(side_effect=OSError))
    with pytest.raises(OSError):
        await _register("theirs", root, OTHER)
    assert await _rows() == []


@pytest.mark.parametrize(
    ("language", "said", "all_of_it"),
    [
        ("zh-TW", ("專用空間", "管理員", "其他使用者"), "全部刪掉"),
        (
            "en",
            ("dedicated project space", "admins", "anyone else who uses this Touka"),
            "delete everything",
        ),
    ],
)
def test_every_confirmation_says_who_can_register_it_later(language, said, all_of_it):
    text = json.loads((_LOCALES / language / "translation.json").read_text(encoding="utf-8"))
    projects, settings = text["projects"], text["settings"]
    for told in (
        projects["projects_view"]["delete_confirm_message"],
        projects["place"]["delete_confirm"],
        projects["place"]["notice"]["moved"],
        settings["general_tab"]["clear_data_confirm_body"],
    ):
        assert all(word in told for word in said)
        assert all_of_it in told and ".git" in told  # 檔案清單不列點開頭的：只刪看得到的不夠
    assert all(word in settings["users_tab"]["delete_confirm_message"] for word in said)


async def test_what_the_file_list_leaves_out_is_still_there(space):
    """看得到的都刪了，清單是空的，以前的版本還在：確認才要點名 ``.git``."""
    project_id, _ = await _press("my-game")
    folder = space.anchor / "my-game"
    (folder / ".git").mkdir()
    (folder / ".git" / "HEAD").write_text("ref: refs/heads/main", encoding="utf-8")
    listed = await ui_sessions.get_project_files(project_id, USER)
    assert listed["tree"] == [] and (folder / ".git" / "HEAD").is_file()


# --- 建到一半失敗 -------------------------------------------------------------------------


@pytest.mark.parametrize("why", ["timeout", PROTECTED_LOCATION, SCAN_LIMIT])
async def test_a_home_that_cannot_be_wiped_leaves_nothing(space, why):
    space.fail = why
    assert await _refused("my-game") == ("PROJECT_HOME_NOT_CLEARED", why)
    assert space.left() == [] and await _rows() == []
    space.fail = None
    await _press("my-game")  # 名稱沒有被占走


async def test_a_write_that_fails_leaves_nothing(space, monkeypatch):
    monkeypatch.setattr(project_workspaces, "revoke_project", AsyncMock(side_effect=OSError))
    assert await _refused("my-game") == ("SYSTEM_ERROR", None)
    assert space.left() == [] and await _rows() == []


async def test_files_put_in_meanwhile_are_kept(space, caplog):
    async def _copied_in() -> None:
        (space.anchor / "my-game" / "keep.txt").write_text("mine", encoding="utf-8")

    space.during, space.fail = _copied_in, "timeout"
    assert await _refused("my-game") == ("PROJECT_HOME_NOT_CLEARED", "timeout")
    assert (space.anchor / "my-game" / "keep.txt").read_text(encoding="utf-8") == "mine"
    assert "left behind" in caplog.text


async def test_a_folder_that_got_registered_is_kept(space, monkeypatch):
    """寫進去了才出錯：以登記為準，不把已經登記的專案的資料夾刪掉."""
    write = project_workspaces.write_project

    async def _then_fails(*args: Any) -> None:
        await write(*args)
        raise ToukaException(ErrorCode.SYSTEM_ERROR)

    monkeypatch.setattr(project_workspaces, "write_project", _then_fails)
    assert (await _refused("my-game"))[0] == "SYSTEM_ERROR"
    assert space.left() == ["my-game"] and len(await _rows()) == 1


async def test_when_the_registrations_cannot_be_read_the_folder_stays(space, monkeypatch, caplog):
    """不知道登記裡有沒有它就不刪；說出去的還是原本的錯誤."""
    async def _database_gone() -> None:
        monkeypatch.setattr(project_binding, "get_async_db", _unreadable)

    def _unreadable() -> Any:
        raise OSError

    space.during, space.fail = _database_gone, "timeout"
    assert await _refused("my-game") == ("PROJECT_HOME_NOT_CLEARED", "timeout")
    assert space.left() == ["my-game"] and "left behind" in caplog.text


# --- 不能建 -------------------------------------------------------------------------------


@pytest.mark.parametrize("who", [SOUL, AS_SOUL, DEBUGGER])
async def test_only_a_person_can_make_one(space, who):
    assert await _refused("my-game", who) == ("AUTH_PERMISSION_DENIED", None)
    wanted = NewFolderProject(name="n", folder="my-game")
    with pytest.raises(ToukaException) as raised:
        await project_creation.create(who, wanted)  # 之後別的入口也用它
    assert raised.value.detail["code"] == "AUTH_PERMISSION_DENIED"
    assert space.left() == [] and space.fresh.await_count == 0


@pytest.mark.parametrize("who", [USER, ADMIN])
async def test_a_soul_does_not_make_one_by_writing_a_file(space, monkeypatch, who):
    """寫檔時缺的資料夾會一起建；專案登記在上層或就在專用空間裡，都不會多出專案資料夾（ADR-0332）."""
    monkeypatch.setattr(profiles.settings, "TOUKA_PROJECTS_DIR", str(space.anchor))
    monkeypatch.setattr(project_root_gate, "only_admins_own", lambda _identity: who is ADMIN)
    await _register("above", str(space.workspace), who)
    inside, _root = await _press("my-game", who)

    async def write(project_id: str, path: str) -> None:
        await file_verbs.verb_write(
            scope="project", project_id=project_id, identity=SOUL, session_id="s1", _ctx={},
            path=path, content="x",
        )  # fmt: skip

    await write("above", f"{PROJECT_ROOT_NAME}/by-soul/a.txt")
    await write(inside, "../by-soul/a.txt")
    await write(inside, str(space.anchor / "by-soul" / "a.txt"))
    assert space.left() == ["my-game"]
    await write("above", "notes/a.txt")
    await write(inside, "notes/a.txt")
    for root in (space.workspace, space.anchor / "my-game"):
        assert (root / "notes" / "a.txt").read_bytes() == b"x"  # 自己的地方照舊會建


async def test_an_executor_that_is_not_ready_is_said_first(space):
    space.executor_issue = EXECUTOR_UNREACHABLE
    assert await _refused("my-game") == ("PROJECT_HOME_NOT_CLEARED", EXECUTOR_UNREACHABLE)
    assert space.left() == [] and space.fresh.await_count == 0


async def test_an_executor_that_is_just_starting_is_waited_for(space, monkeypatch):
    """剛啟動還沒問過執行器：等第一次問完再看，不馬上說不能用."""
    space.executor_issue = EXECUTOR_UNREACHABLE

    async def _asked_once() -> None:
        space.executor_issue = None

    monkeypatch.setattr(project_creation.isolation_monitor, "ensure_ready", _asked_once)
    await _press("my-game")
    assert space.left() == ["my-game"]


@pytest.mark.parametrize("sent", [{"name": ""}, {"root_path": "/etc"}, {"owner_user_id": "x"}])
def test_only_a_name_a_folder_and_a_description_are_taken(sent):
    with pytest.raises(ValidationError):
        NewFolderProject(**{"name": "n", "folder": "my-game"} | sent)


@pytest.mark.parametrize("meanwhile", ["switched off", "registered"])
async def test_it_is_looked_at_again_after_the_verification(space, monkeypatch, meanwhile):
    """拿手機驗證時管理員關掉了開關，或名稱被別人登記走了：照現在的樣子回."""

    async def _changed(_request: object) -> None:
        if meanwhile == "switched off":
            _switches(monkeypatch, {"new_project_folder": False})
            return
        folder = space.anchor / "my-game"
        folder.mkdir()
        await _register("theirs", str(folder))
        folder.rmdir()

    space.fresh.side_effect = _changed
    refused = await _refused("my-game")
    assert refused == {
        "switched off": ("PROJECT_FOLDER_NOT_CREATED", "switched_off"),
        "registered": (TAKEN, None),
    }[meanwhile]
    assert space.left() == [] and space.fresh.await_count == 1


async def test_refusing_to_verify_does_nothing(space):
    space.fresh.side_effect = ToukaException(ErrorCode.AUTH_STEP_UP_REQUIRED)
    assert (await _refused("my-game"))[0] == "AUTH_STEP_UP_REQUIRED"
    assert space.left() == [] and space.wiped == [] and await _rows() == []


def _switched_off(monkeypatch: pytest.MonkeyPatch, _space: _Space) -> None:
    _switches(monkeypatch, {"new_project_folder": False})


def _broken_switches(monkeypatch: pytest.MonkeyPatch, _space: _Space) -> None:
    _switches(monkeypatch, {"new_project_foldr": True})


def _no_space(monkeypatch: pytest.MonkeyPatch, _space: _Space) -> None:
    for module in (project_binding, project_creation):
        monkeypatch.setattr(module, "configured_projects_root", lambda: None)


def _workspace_moved(monkeypatch: pytest.MonkeyPatch, space: _Space) -> None:
    async def _elsewhere() -> Path:
        return space.workspace.parent / "elsewhere"

    monkeypatch.setattr(resource_manager, "_get_workspace_root", _elsewhere)


def _read_only(monkeypatch: pytest.MonkeyPatch, _space: _Space) -> None:
    real = resource_manager.can_write_dir
    monkeypatch.setattr("os.access", lambda *_args: False)
    assert real(_space.anchor) is False


def _missing(_monkeypatch: pytest.MonkeyPatch, space: _Space) -> None:
    space.anchor.rmdir()


def _unreachable(number: int) -> Callable[[pytest.MonkeyPatch, _Space], None]:
    """上一層進不去、磁碟讀不到：連問它是不是資料夾都會丟錯."""

    def _break(monkeypatch: pytest.MonkeyPatch, space: _Space) -> None:
        real = Path.stat

        def _stat(self: Path, **kwargs: Any) -> os.stat_result:
            if self == space.anchor:
                raise OSError(number, "secret detail", str(self))
            return real(self, **kwargs)

        monkeypatch.setattr(Path, "stat", _stat)

    return _break


def _linked_workspace(monkeypatch: pytest.MonkeyPatch, space: _Space) -> None:
    """工作區根是連結：照那個寫法本來就登記不了."""
    link = space.workspace.parent / "link"
    make_dir_link(link, space.workspace)

    async def _through_the_link() -> Path:
        return link

    monkeypatch.setattr(resource_manager, "_get_workspace_root", _through_the_link)


@pytest.mark.parametrize(
    ("broken", "why"),
    [
        (_switched_off, "switched_off"), (_broken_switches, "switched_off"),
        (_no_space, "no_space"), (_workspace_moved, "no_space"),
        (_linked_workspace, "no_space"),
        (_read_only, "space_not_writable"), (_missing, "space_not_writable"),
        (_unreachable(errno.EACCES), "space_not_writable"),
        (_unreachable(errno.EIO), "space_not_writable"),
    ],
)  # fmt: skip
async def test_the_page_knows_beforehand_why_it_cannot(space, monkeypatch, broken, why):
    assert (await ui_sessions.get_workspace_settings(USER))["new_folder"].model_dump() == {
        "available": True, "reason": None,
    }  # fmt: skip
    broken(monkeypatch, space)
    view = await ui_sessions.get_workspace_settings(USER)  # 別的欄照樣讀得到
    assert view["workspace_root"] and view["new_folder"].model_dump() == {
        "available": False, "reason": why,
    }  # fmt: skip
    assert (view["project_space"] is None) == (why == "no_space")
    assert await _refused("my-game") == (NOT_CREATED, why)
    assert space.fresh.await_count == 0 and await _rows() == []


async def test_switched_off_still_registers_an_existing_folder(space, monkeypatch):
    _switched_off(monkeypatch, space)
    (space.anchor / "mine").mkdir()
    await _register("old", str(space.anchor / "mine"))
    assert await get_project_root_path("old") == str(space.anchor / "mine")


def test_the_switch_is_on_by_default():
    assert RelaxationsConfig().new_project_folder is True


async def test_a_listing_that_cannot_be_finished_is_not_an_empty_one(space, monkeypatch):
    walk = rm_module._walk_plain

    def _unfinished(path: Path, report: Any, **options: Any) -> Any:
        yield from walk(path, report, **options)
        report.errors.append(("taken", "PermissionError"))

    monkeypatch.setattr(rm_module, "_walk_plain", _unfinished)
    assert await _refused("my-game") == (NOT_CREATED, "space_not_writable")
    assert space.left() == [] and space.fresh.await_count == 0


@pytest.mark.parametrize("missing", [os.R_OK, os.W_OK, os.X_OK])
def test_a_space_that_cannot_be_read_written_or_entered_is_not_usable(
    tmp_path, monkeypatch, missing
):
    assert resource_manager.can_write_dir(tmp_path) is True
    monkeypatch.setattr("os.access", lambda _path, mode: not mode & missing)
    assert resource_manager.can_write_dir(tmp_path) is False


@pytest.mark.parametrize("place", ["soul", "legacy"])
def test_the_new_delete_refuses_protected_places(tmp_path, monkeypatch, place):
    """``remove_empty_dir`` 之後別的地方也會用：靈魂與舊資料底下的空資料夾也不刪."""
    point_zone_roots(monkeypatch, tmp_path, tmp_path / "zone_state")
    kept = tmp_path / place / "empty"
    kept.mkdir(parents=True)
    with pytest.raises(PermissionError, match="Soul Protection"):
        resource_manager.remove_empty_dir(kept)
    assert kept.is_dir()


@pytest.mark.parametrize(
    ("number", "why"),
    [
        (errno.EROFS, "space_not_writable"), (errno.EACCES, "space_not_writable"),
        (errno.EPERM, "space_not_writable"), (errno.ENOSPC, "space_full"),
        (errno.EDQUOT, "space_full"), (errno.EIO, "make_failed"),
    ],
)  # fmt: skip
async def test_why_the_folder_was_not_made(space, monkeypatch, number, why):
    def _fails(path: Path, **_kwargs: Any) -> None:
        raise OSError(number, "secret detail", str(path))

    monkeypatch.setattr(resource_manager, "make_dir", _fails)
    with pytest.raises(ToukaException) as raised:
        await _press("my-game")
    detail = raised.value.detail
    assert (detail["code"], detail["reason"]) == (NOT_CREATED, why)
    said = json.dumps(detail, ensure_ascii=False)
    assert "secret detail" not in said and PROJECT_ROOT_NAME not in said
    assert space.left() == [] and await _rows() == []


@pytest.mark.parametrize("language", ["zh-TW", "en"])
def test_every_reason_has_words(language):
    text = json.loads((_LOCALES / language / "translation.json").read_text(encoding="utf-8"))
    said = text["projects"]["new_folder"]["reasons"]
    assert set(said) == {why.value for why in NotCreated} and all(said.values())
