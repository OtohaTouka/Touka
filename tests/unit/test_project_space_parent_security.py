"""登記在專用空間上層（例如整個工作區）或專用空間本身的專案，碰不到裡面任何一個專案（ADR-0332）.

- 只有登記的資料夾就在專用空間的某個專案資料夾裡（或就是它）時，才碰得到，而且只碰得到那一個。
- 每一條路都試：檔案工具（讀、寫、改、插入、復原、刪、列、找、搜尋）、畫面的檔案清單、``@檔案``、
  圖片、git、規則檔的載入與匯入、下載、形象來源。
- 直接指定時說得出原因；列出與搜尋時略過並說明。
- 登記照舊可以，專用空間以外的檔照舊能用。

工作區與專用空間都在 ``tmp_path``，資料庫是自己的；不碰 ``data/``。
"""

from __future__ import annotations

import errno
import json
import sys
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from memory_server.tools import core_file_ops as cfo
from memory_server.utils import zone_paths
from memory_server.utils.no_follow import WalkReport, tree_lines, walk_pruned
from memory_server.utils.zone_paths import ProjectSpace, ZoneRoots, space_closed_to
from src.core.exceptions import ToukaException
from src.models.identity import AgentIdentity
from src.routers import avatar, project_files, project_rules, ui_sessions
from src.routers.ui_sessions import ProjectModel
from src.services import git_read, project_root_gate
from src.services.isolation import project_binding
from src.services.isolation.executor_session import PROJECT_ROOT_NAME
from src.services.isolation.profiles import settings
from src.services.project_images import ProjectImageError, read_project_image, read_shown_picture
from src.services.project_rules_context import ProjectRules
from src.services.project_text import ProjectTextError, read_project_text
from src.services.resource_manager import resource_manager
from src.tools import file_verbs
from src.tools.builtin import git_tool
from src.utils.async_db import get_async_db, init_db_async
from src.utils.git_objects import GIT_OTHER_PROJECTS
from src.utils.presence import PARENT_IDENTITY, SUBAGENT_ID_PREFIX, SUBAGENT_ROLE

from tests.helpers.bare_request import bare_request
from tests.support.links import make_dir_link
from tests.support.real_git import real_git

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

ADMIN = AgentIdentity.for_role("AdminUser", "admin", is_human=True, capabilities=[])
USER = AgentIdentity.for_role("userA", "Base", is_human=True, capabilities=[])
SOUL = AgentIdentity.for_role("soulA", "Owner", is_human=False, capabilities=[])
THEIR_TEXT = "theirs-only-text"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x01" * 64
THEIRS = f"{PROJECT_ROOT_NAME}/theirs"
SETTINGS = ("core.autocrlf=false", "init.defaultBranch=main")


def _text(path: Path, text: str) -> None:
    """照原樣寫（Windows 不換換行）."""
    path.write_bytes(text.encode("utf-8"))


class World:
    """工作區、專用空間，與登記好的專案."""

    def __init__(self, workspace: Path, space: Path) -> None:
        self.workspace, self.space = workspace, space

    async def register(self, project_id: str, root: Path, who: AgentIdentity = USER) -> None:
        """直接寫一列（登記端點另有測試）."""
        async with get_async_db() as conn:
            await conn.execute(
                "INSERT INTO projects (id, name, root_path, owner_user_id, updatedAt) "
                "VALUES (?, ?, ?, ?, 1)",
                (project_id, project_id, str(root), who.agent_id),
            )
            await conn.commit()

    def everything(self) -> dict[str, bytes | None]:
        """專用空間裡現在的每一項（資料夾是 None）."""
        return {
            path.relative_to(self.space).as_posix(): path.read_bytes() if path.is_file() else None
            for path in self.space.rglob("*")
        }


@pytest.fixture
async def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    """工作區裡有自己的檔；專用空間裡有 mine 與 theirs 兩個專案."""
    monkeypatch.setattr("src.utils.async_db.get_db_path", lambda: tmp_path / "space.db")
    await init_db_async()
    workspace = tmp_path.resolve() / "workspace"
    space = workspace / PROJECT_ROOT_NAME
    for name in ("mine", "theirs"):
        (space / name / "docs").mkdir(parents=True)
        _text(space / name / "a.txt", f"{name}-only-text\n")
        _text(space / name / "docs" / "AGENTS.md", f"{name}-rules\n")
        (space / name / "pic.png").write_bytes(PNG)
    _text(space / "AGENTS.md", "space-rules\n")
    (workspace / "docs").mkdir()
    _text(workspace / "docs" / "AGENTS.md", "workspace-rules\n")
    _text(workspace / "a.txt", "workspace-text\n")
    (workspace / "pic.png").write_bytes(PNG)
    monkeypatch.setattr(settings, "TOUKA_PROJECTS_DIR", str(space))
    monkeypatch.setattr(resource_manager, "_get_workspace_root", AsyncMock(return_value=workspace))
    monkeypatch.setattr(resource_manager, "_is_docker", False)
    monkeypatch.setattr(ui_sessions, "_can_access_session", lambda _caller, _agent: False)
    made = World(workspace, space)
    await made.register("above", workspace)
    await made.register("space", space)
    await made.register("mine", space / "mine")
    return made


@pytest.fixture(params=["admins", "users"])
def soul(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> AgentIdentity:
    """管理員的靈魂（專案根少查一項）與一般帳號的靈魂."""
    admins = request.param == "admins"
    monkeypatch.setattr(project_root_gate, "only_admins_own", lambda _identity: admins)
    return SOUL


async def _verb(
    verb: str, project_id: str = "above", who: AgentIdentity = SOUL, **args: Any
) -> str:
    call = getattr(file_verbs, f"verb_{verb}")
    return await call(
        scope="project", project_id=project_id, identity=who, session_id="s1", _ctx={}, **args
    )


def _refused(result: str) -> dict[str, Any]:
    """結構化的拒絕，說得出原因；不帶絕對路徑."""
    assert THEIR_TEXT not in result
    error = json.loads(result)
    assert error["error_class"] == "permission_denied", result
    assert "other projects" in error["message"], result
    assert "register" in error["suggestion"], result
    return error


# --- 檔案工具 -----------------------------------------------------------------------------------

_DIRECT: dict[str, dict[str, Any]] = {
    "read": {},
    "write": {"content": "changed"},
    "edit": {"old_str": THEIR_TEXT, "new_str": "changed"},
    "insert": {"line": 1, "text": "changed"},
    "undo": {},
    "delete": {},
}


@pytest.mark.parametrize("verb", sorted(_DIRECT))
@pytest.mark.parametrize(("project_id", "prefix"), [("above", f"{THEIRS}/"), ("space", "theirs/")])
async def test_a_file_in_the_space_is_refused(
    world: World, soul: AgentIdentity, verb: str, project_id: str, prefix: str
) -> None:
    """已經在的檔：讀不到、改不了、刪不掉."""
    before = world.everything()
    result = await _verb(verb, project_id, soul, path=f"{prefix}a.txt", **_DIRECT[verb])
    _refused(result)
    assert str(world.workspace) not in result
    assert world.everything() == before


@pytest.mark.parametrize("mode", ["overwrite", "append", "create_only"])
@pytest.mark.parametrize(
    ("project_id", "path"),
    [
        ("above", f"{THEIRS}/new.txt"),
        ("above", f"{PROJECT_ROOT_NAME}/new/a.txt"),
        ("above", f"{PROJECT_ROOT_NAME}/new.txt"),
        ("space", "new/a.txt"),
        ("space", "new.txt"),
    ],
)
async def test_nothing_new_appears_in_the_space(
    world: World, soul: AgentIdentity, mode: str, project_id: str, path: str
) -> None:
    before = world.everything()
    _refused(await _verb("write", project_id, soul, path=path, content="x", mode=mode))
    assert world.everything() == before


async def test_the_old_tool_name_goes_through_the_same_check(
    world: World, soul: AgentIdentity
) -> None:
    """舊的 ``project_tools`` 名稱還能執行（append 只有它有）."""
    before = world.everything()
    for action, more in (("read", {}), ("append", {"content": "x"}), ("write", {"content": "x"})):
        result = await file_verbs.project_tools(
            action, path=f"{THEIRS}/a.txt", project_id="above", identity=soul, **more
        )
        assert result.startswith("Error:") and "other projects" in result, result
    assert world.everything() == before


async def test_a_subagent_has_the_same_limits(world: World, soul: AgentIdentity) -> None:
    """靈魂派出去的子代理照靈魂的專案做事，也碰不到."""
    child = AgentIdentity.for_role(f"{SUBAGENT_ID_PREFIX}probe__", SUBAGENT_ROLE)
    ctx = {"subagent_run": True, PARENT_IDENTITY: soul}

    async def call(verb: str, **args: Any) -> str:
        return await getattr(file_verbs, f"verb_{verb}")(
            scope="project", project_id="above", identity=child, session_id="s1", _ctx=ctx, **args
        )

    before = world.everything()
    assert "workspace-text" in await call("read", path="a.txt")
    _refused(await call("read", path=f"{THEIRS}/a.txt"))
    _refused(await call("write", path=f"{THEIRS}/new.txt", content="x"))
    assert "Found" not in await call("grep", query=THEIR_TEXT)
    assert world.everything() == before


@pytest.mark.parametrize("verb", ["list", "find", "grep"])
@pytest.mark.parametrize(
    ("project_id", "path"),
    [("above", PROJECT_ROOT_NAME), ("above", THEIRS), ("space", "theirs"), ("space", "")],
)
async def test_looking_inside_the_space_is_refused(
    world: World, soul: AgentIdentity, verb: str, project_id: str, path: str
) -> None:
    more = {"find": {"pattern": "*"}, "grep": {"query": "only"}}.get(verb, {})
    _refused(await _verb(verb, project_id, soul, path=path, **more))


async def test_list_and_search_leave_the_space_out_and_say_so(
    world: World, soul: AgentIdentity
) -> None:
    listed = await _verb("list", who=soul, path="", max_depth=5)
    assert "a.txt" in listed
    assert "theirs" not in listed and "mine" not in listed
    (line,) = [line for line in listed.splitlines() if PROJECT_ROOT_NAME in line]
    assert "other projects" in line
    found = await _verb("find", who=soul, pattern="a.txt")
    assert "Found 1 " in found and "theirs" not in found
    hits = await _verb("grep", who=soul, query="text")
    assert "workspace-text" in hits and THEIR_TEXT not in hits
    for result in (found, hits):
        assert f"({PROJECT_ROOT_NAME}/ " in result and "other projects" in result
    nothing = await _verb("grep", who=soul, query=THEIR_TEXT)
    assert "other projects" in nothing, "沒找到也要說有一塊沒看"


async def test_a_search_somewhere_else_does_not_mention_the_space(
    world: World, soul: AgentIdentity
) -> None:
    for verb, more in (("list", {}), ("find", {"pattern": "*"}), ("grep", {"query": "rules"})):
        result = await _verb(verb, who=soul, path="docs", **more)
        assert "AGENTS.md" in result and "other projects" not in result, result


async def test_other_ways_to_write_the_path(world: World, soul: AgentIdentity) -> None:
    before = world.everything()
    ways = [
        f"docs/../{THEIRS}/a.txt",
        f"./{PROJECT_ROOT_NAME}//theirs/a.txt",
        str(world.space / "theirs" / "a.txt"),
        f"{PROJECT_ROOT_NAME}/mine/../theirs/a.txt",
    ]
    if sys.platform == "win32":
        ways += [
            THEIRS.upper() + "/A.TXT",
            THEIRS.replace("/", "\\") + "\\a.txt",
            f"{PROJECT_ROOT_NAME}./theirs/a.txt",
        ]
    for path in ways:
        _refused(await _verb("read", who=soul, path=path))
        _refused(await _verb("write", who=soul, path=path, content="x"))
    assert world.everything() == before


async def test_a_link_into_the_space(world: World, soul: AgentIdentity) -> None:
    """工作區裡的連結指進專用空間：解析後在裡面，一樣拒絕."""
    make_dir_link(world.workspace / "shortcut", world.space)
    before = world.everything()
    _refused(await _verb("read", who=soul, path="shortcut/theirs/a.txt"))
    _refused(await _verb("write", who=soul, path="shortcut/new/a.txt", content="x"))
    assert world.everything() == before


@pytest.mark.parametrize("path", [f"{PROJECT_ROOT_NAME}/new/a.txt", PROJECT_ROOT_NAME])
async def test_a_space_that_is_not_there_yet(
    world: World, soul: AgentIdentity, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """還沒建立的專用空間：不能先替它建資料夾，也不能放一個同名的檔."""
    later = world.workspace / "later"
    monkeypatch.setattr(settings, "TOUKA_PROJECTS_DIR", str(later / PROJECT_ROOT_NAME))
    ways = [f"later/{path}"]
    if sys.platform == "win32":  # 系統會當成同一個資料夾的寫法
        name = PROJECT_ROOT_NAME
        ways += [
            f"later/{name.upper()}{path.removeprefix(name)}",
            f"later/{name}.{path.removeprefix(name)}",
            f"later/{name}::$INDEX_ALLOCATION{path.removeprefix(name)}",
        ]
    for way in ways:
        _refused(await _verb("write", who=soul, path=way, content="x"))
    assert not later.exists()


async def test_a_space_somewhere_else_with_another_name(
    world: World, soul: AgentIdentity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """看的是設定的位置，不是名稱：原本那個資料夾就成了一般資料夾."""
    elsewhere = world.workspace / "deep" / "Games"
    (elsewhere / "one").mkdir(parents=True)
    _text(elsewhere / "one" / "a.txt", THEIR_TEXT)
    monkeypatch.setattr(settings, "TOUKA_PROJECTS_DIR", str(elsewhere))
    _refused(await _verb("read", who=soul, path="deep/Games/one/a.txt"))
    nothing = await _verb("grep", who=soul, query=THEIR_TEXT, path="deep")
    assert "Found" not in nothing
    assert "(deep/Games/ [" in nothing, "從子資料夾開始找，略過的也寫完整的位置"
    assert THEIR_TEXT in await _verb("read", who=soul, path=f"{THEIRS}/a.txt")


async def test_without_a_space_nothing_changes(
    world: World, soul: AgentIdentity, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "TOUKA_PROJECTS_DIR", None)
    assert THEIR_TEXT in await _verb("read", who=soul, path=f"{THEIRS}/a.txt")
    found = await _verb("find", who=soul, pattern="a.txt")
    assert "Found 3 " in found and "other projects" not in found


async def test_the_rest_of_the_workspace_works_as_before(world: World, soul: AgentIdentity) -> None:
    assert "workspace-text" in await _verb("read", who=soul, path="a.txt")
    close = f"{PROJECT_ROOT_NAME}-notes/b.txt"  # 名稱只是開頭一樣
    done = await _verb("write", who=soul, path=close, content="one")
    assert (world.workspace / close).read_bytes() == b"one", done
    done = await _verb("edit", who=soul, path="a.txt", old_str="text", new_str="words")
    assert (world.workspace / "a.txt").read_bytes() == b"workspace-words\n", done
    done = await _verb("undo", who=soul, path="a.txt")
    assert (world.workspace / "a.txt").read_bytes() == b"workspace-text\n", done
    await _verb("delete", who=soul, path="a.txt")
    assert not (world.workspace / "a.txt").exists()


async def test_a_project_in_the_space_keeps_its_own_files_only(
    world: World, soul: AgentIdentity
) -> None:
    before = (world.space / "theirs" / "a.txt").read_bytes()
    assert "mine-only-text" in await _verb("read", "mine", soul, path="a.txt")
    done = await _verb("write", "mine", soul, path="new/b.txt", content="one")
    assert (world.space / "mine" / "new" / "b.txt").read_bytes() == b"one", done
    listed = await _verb("list", "mine", soul, path="", max_depth=3)
    assert "b.txt" in listed and "other projects" not in listed
    assert "Found 1 " in await _verb("grep", "mine", soul, query="only")
    for path in ("../theirs/a.txt", str(world.space / "theirs" / "a.txt")):
        assert THEIR_TEXT not in await _verb("read", "mine", soul, path=path)
        await _verb("write", "mine", soul, path=path, content="x")
    assert (world.space / "theirs" / "a.txt").read_bytes() == before


async def test_a_folder_inside_one_project_reaches_only_that_folder(
    world: World, soul: AgentIdentity
) -> None:
    await world.register("inner", world.space / "mine" / "docs")
    assert "mine-rules" in await _verb("read", "inner", soul, path="AGENTS.md")
    assert THEIR_TEXT not in await _verb("read", "inner", soul, path="../../theirs/a.txt")


# --- 登記 ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("who", [ADMIN, USER], ids=["admin", "user"])
async def test_the_workspace_can_still_be_registered(
    world: World, monkeypatch: pytest.MonkeyPatch, who: AgentIdentity
) -> None:
    """兩種帳號都照舊登記得了工作區；登記完，靈魂碰不到專用空間."""
    monkeypatch.setattr(project_root_gate, "only_admins_own", lambda _identity: who is ADMIN)
    model = ProjectModel(id="fresh", name="fresh", root_path=str(world.workspace), description="")
    saved = await ui_sessions.save_project(model, bare_request(), identity=who)
    assert saved["status"] == "success"
    _refused(await _verb("read", "fresh", path=f"{THEIRS}/a.txt"))
    assert "workspace-text" in await _verb("read", "fresh", path="a.txt")


# --- 畫面：檔案清單、@檔案、圖片、下載、形象 ---------------------------------------------


def _paths(nodes: list[dict[str, Any]]) -> set[str]:
    found: set[str] = set()
    for node in nodes:
        found |= {node["path"], *_paths(node.get("children", []))}
    return found


async def test_the_file_list_on_the_page(world: World) -> None:
    tree = (await ui_sessions.get_project_files("above", USER))["tree"]
    assert {"a.txt", "docs/AGENTS.md"} <= _paths(tree)
    (node,) = [node for node in tree if node.get("other_projects")]
    assert node == {
        "name": PROJECT_ROOT_NAME, "path": PROJECT_ROOT_NAME, "type": "directory",
        "children": [], "other_projects": True,
    }  # fmt: skip
    assert not [path for path in _paths(tree) if path.startswith(f"{PROJECT_ROOT_NAME}/")]
    with pytest.raises(ToukaException):
        await ui_sessions.get_project_files("space", USER)
    mine = _paths((await ui_sessions.get_project_files("mine", USER))["tree"])
    assert {"a.txt", "docs", "docs/AGENTS.md"} <= mine


async def test_the_file_list_of_the_space_under_another_mount(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """登記的根是專用空間掛在別處的那一份：路徑認不出來，靠檔案身分，一個名稱都不列."""
    volume = world.workspace / "volume"
    (volume / "theirs").mkdir(parents=True)
    _text(volume / "theirs" / "a.txt", THEIR_TEXT)
    await world.register("twin", volume)
    assert "theirs/a.txt" in _paths((await ui_sessions.get_project_files("twin", USER))["tree"])
    real = zone_paths._stat_or_none
    monkeypatch.setattr(
        zone_paths,
        "_stat_or_none",
        lambda path: real(str(world.space) if Path(path) == volume else path),
    )
    assert (await ui_sessions.get_project_files("twin", USER))["tree"] == []
    assert "a.txt" in _paths((await ui_sessions.get_project_files("above", USER))["tree"])


async def test_files_added_to_a_message(world: World) -> None:
    """輸入框的 ``@檔案``."""
    shown = await project_files.get_file_text("above", USER, path="a.txt")
    assert shown.text == "workspace-text\n"
    for project_id, path in (("above", f"{THEIRS}/a.txt"), ("space", "theirs/a.txt")):
        with pytest.raises(ToukaException):
            await project_files.get_file_text(project_id, USER, path=path)
    for root, path in ((world.workspace, f"{THEIRS}/a.txt"), (world.space, "theirs/a.txt")):
        with pytest.raises(ProjectTextError):
            read_project_text(str(root), path)
    assert "mine-only" in read_project_text(str(world.space / "mine"), "a.txt")


async def test_pictures(world: World) -> None:
    """給人看的、給模型看的，都經同一個方法讀."""
    shown = await project_files.get_project_image("above", USER, path="pic.png")
    assert shown.body == PNG
    with pytest.raises(ToukaException):
        await project_files.get_project_image("above", USER, path=f"{THEIRS}/pic.png")
    for root, path in ((world.workspace, f"{THEIRS}/pic.png"), (world.space, "theirs/pic.png")):
        for since in (None, "x"):
            with pytest.raises(ProjectImageError) as caught:
                read_shown_picture(str(root), path, since)
            assert caught.value.reason == "not_allowed"
        with pytest.raises(ProjectImageError):
            read_project_image(str(root), tuple(path.split("/")))
    assert read_project_image(str(world.space / "mine"), ("pic.png",)).data == PNG


@pytest.mark.parametrize("project_id", ["above", "space"])
async def test_downloads_and_avatars_stay_for_projects_in_the_space(
    world: World, project_id: str
) -> None:
    """下載與形象來源原本就只收專用空間裡的專案."""
    with pytest.raises(ToukaException):
        await ui_sessions.download_project(project_id, USER)
    with pytest.raises(ToukaException):
        await avatar._dedicated_root(USER, project_id, reading=True)


# --- 規則檔 -------------------------------------------------------------------------------------


async def test_rules_of_projects_in_the_space_are_not_loaded(world: World) -> None:
    rules = ProjectRules("above", world.workspace)
    assert "workspace-rules" in await rules.for_file("docs/a.txt")
    assert await rules.for_file(f"{THEIRS}/docs/a.txt") == ""
    own = ProjectRules("mine", world.space / "mine")
    assert "mine-rules" in await own.for_file("docs/a.txt")
    assert await ProjectRules("space", world.space).root_block() == ""
    assert await ProjectRules("space", world.space).for_file("theirs/docs/a.txt") == ""


async def test_rules_are_not_imported_from_the_space_itself(world: World) -> None:
    with pytest.raises(ToukaException) as caught:
        await project_rules.import_reviewer_rules("space", USER)
    assert caught.value.detail["code"] == "PROJECT_RULES_FILE_UNREADABLE"
    (world.workspace / "AGENTS.md").write_text("import-me", encoding="utf-8")
    assert (await project_rules.import_reviewer_rules("above", USER)).text == "import-me"


# --- git ----------------------------------------------------------------------------------------


@pytest.fixture
def repo(world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """工作區與 theirs 各是一個 repo；工作區的 repo 有追蹤到 mine 的一個檔."""
    git = real_git(monkeypatch, tmp_path / "home", SETTINGS)
    for root, names in (
        (world.space / "theirs", ["a.txt"]),
        (world.workspace, ["a.txt", f"{PROJECT_ROOT_NAME}/mine/a.txt"]),
    ):
        git(root, "init", "-q")
        git(root, "add", *names)
        git(root, "commit", "-q", "-m", f"first in {root.name}")
    return git


@pytest.mark.usefixtures("repo")
async def test_git_leaves_the_space_out(world: World) -> None:
    root = str(world.workspace)
    (world.workspace / "a.txt").write_text("changed\n", encoding="utf-8")
    (world.space / "mine" / "a.txt").write_text("changed\n", encoding="utf-8")
    seen = await git_read.status(root)
    assert seen.state == "ok"
    names = {file.path for file in seen.files}
    assert "a.txt" in names
    assert not [name for name in names if name.startswith(PROJECT_ROOT_NAME)]
    assert seen.approximate, "有一塊沒看"
    changed = await git_read.file_diff(root, "a.txt")
    assert changed.status == "modified"
    for path in (f"{PROJECT_ROOT_NAME}/mine/a.txt", f"{THEIRS}/a.txt"):
        with pytest.raises(git_read.GitStateError) as caught:
            await git_read.file_diff(root, path)
        assert caught.value.reason == GIT_OTHER_PROJECTS
    seen = await git_read.status(str(world.space))
    assert (seen.state, seen.reason, seen.files) == ("outside", GIT_OTHER_PROJECTS, ())


async def test_git_says_a_part_was_not_looked_at(world: World, repo: Any) -> None:
    """裡面沒有追蹤到的檔時也說有一塊沒看；沒有專用空間的 repo 不說."""
    repo(world.workspace, "rm", "-q", "--cached", f"{PROJECT_ROOT_NAME}/mine/a.txt")
    repo(world.workspace, "commit", "-q", "-m", "only the workspace")
    seen = await git_read.status(str(world.workspace))
    assert (seen.state, seen.approximate) == ("ok", True)
    assert not (await git_read.status(str(world.space / "theirs"))).approximate


INSIDE = f"{PROJECT_ROOT_NAME}/mine/a.txt"


def _stage(git: Any, root: Path) -> None:
    git(root, "add", INSIDE)


def _take_out(git: Any, root: Path) -> None:
    git(root, "rm", "-q", "--cached", INSIDE)


def _take_out_and_ignore(git: Any, root: Path) -> None:
    """被忽略的資料夾走訪時不進去：只剩 HEAD 記得裡面的檔."""
    _take_out(git, root)
    _text(root / ".gitignore", f"/{PROJECT_ROOT_NAME}/\n")


def _conflict(git: Any, root: Path) -> None:
    oid = git(root, "rev-parse", f"HEAD:{INSIDE}").stdout.decode().strip()
    rows = [f"0 {'0' * 40}\t{INSIDE}", *(f"100644 {oid} {n}\t{INSIDE}" for n in (1, 2, 3))]
    git(root, "update-index", "--index-info", input="\n".join(rows).encode() + b"\n")


def _add_the_whole_project(git: Any, root: Path) -> None:
    """裡面的專案自己是一個 repo：上層 repo 只記一個編號."""
    git(root, "add", THEIRS)


@pytest.mark.parametrize(
    "change", [_stage, _take_out, _take_out_and_ignore, _conflict, _add_the_whole_project]
)
async def test_what_git_remembers_about_the_space_is_left_out(
    world: World,
    repo: Any,
    soul: AgentIdentity,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[Any, Path], None],
) -> None:
    """index 與 HEAD 記得的也不列、不給內容；專用空間以外的照舊."""
    root = world.workspace
    _text(world.space / "mine" / "a.txt", "staged-secret\n")
    _text(root / "a.txt", "changed\n")
    repo(root, "add", "a.txt")
    change(repo, root)
    seen = await git_read.status(str(root))
    assert (seen.state, seen.approximate) == ("ok", True)
    assert [(f.path, f.staged) for f in seen.files if f.staged != "?"] == [("a.txt", "M")]
    assert not [f for f in seen.files if Path(f.path).is_relative_to(PROJECT_ROOT_NAME)]
    assert (seen.counts["staged"], seen.counts["unstaged"], seen.counts["conflicts"]) == (1, 0, 0)
    for base in (git_read.BASE_HEAD, git_read.BASE_INDEX):
        for against in (git_read.AGAINST_INDEX, git_read.AGAINST_WORKTREE):
            with pytest.raises(git_read.GitStateError) as caught:
                await git_read.file_diff(str(root), INSIDE, base=base, against=against)
            assert caught.value.reason == GIT_OTHER_PROJECTS

    monkeypatch.setattr(git_tool, "session_project_id", AsyncMock(return_value="above"))
    monkeypatch.setattr(git_tool, "project_error", AsyncMock(return_value=None))
    call = {"identity": soul, "_ctx": {}, "session_id": "s1"}
    for staged in (True, False):
        result = await git_tool.git("diff", path=INSIDE, staged=staged, **call)
        assert json.loads(result)["reason"] == GIT_OTHER_PROJECTS
    listed = await git_tool.git("diff", staged=True, **call)
    assert "a.txt" in listed and PROJECT_ROOT_NAME not in listed
    shown = await git_tool.git("status", **call)
    assert "M. a.txt" in shown and f"{PROJECT_ROOT_NAME}/" not in shown
    assert "other projects' folders" in shown, "說得出有一塊沒看"
    assert "+changed" in await git_tool.git("diff", path="a.txt", staged=True, **call)


@pytest.mark.skipif(sys.platform != "win32", reason="檔案系統不分大小寫才是同一個資料夾")
async def test_git_remembers_the_space_in_another_case(world: World, repo: Any) -> None:
    """index 記的大小寫和磁碟上不同：一樣是專用空間裡的檔."""
    other = f"{PROJECT_ROOT_NAME.upper()}/mine/b.txt"
    oid = repo(world.workspace, "rev-parse", f"HEAD:{INSIDE}").stdout.decode().strip()
    repo(world.workspace, "update-index", "--add", "--cacheinfo", f"100644,{oid},{other}")
    seen = await git_read.status(str(world.workspace))
    assert seen.state == "ok"
    assert other not in {file.path for file in seen.files}


@pytest.mark.parametrize("folder", ["n" * 300, "aux"], ids=["too-long", "unsafe"])
async def test_git_names_that_cannot_be_looked_up(
    world: World, repo: Any, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    """index 記的資料夾查不了位置：外面的照舊列出，不會整個讀不了；專用空間裡的一樣不列."""
    real = git_read.rm.project_lstat

    def lstat(root: Any, parts: tuple[str, ...]) -> Any:
        if parts[:1] == ("n" * 300,):  # Linux 會丟這個；Windows 說不存在
            raise OSError(errno.ENAMETOOLONG, "File name too long")
        return real(root, parts)

    monkeypatch.setattr(git_read.rm, "project_lstat", lstat)
    oid = repo(world.workspace, "rev-parse", "HEAD:a.txt").stdout.decode().strip()
    odd = f"{folder}/more/a.txt"
    rows = "".join(f"100644 {oid} 0\t{name}\n" for name in (odd, f"{THEIRS}/{odd}"))
    command = ("-c", "core.protectNTFS=false", "update-index", "--index-info")
    repo(world.workspace, *command, input=rows.encode())
    seen = await git_read.status(str(world.workspace))
    assert seen.state == "ok"
    assert [file.path for file in seen.files if file.staged == "A"] == [odd]


async def test_a_staged_file_that_is_a_folder_now(world: World, repo: Any) -> None:
    """看 index 那一邊也先查位置，但工作區變成資料夾不影響已經暫存的內容."""
    root = world.workspace
    _text(root / "a.txt", "changed\n")
    repo(root, "add", "a.txt")
    (root / "a.txt").unlink()
    (root / "a.txt").mkdir()
    found = await git_read.file_diff(str(root), "a.txt", against=git_read.AGAINST_INDEX)
    assert (found.status, found.additions, found.deletions) == ("modified", 1, 1)
    with pytest.raises(git_read.GitStateError):
        await git_read.file_diff(str(root), "a.txt")


@pytest.mark.usefixtures("repo")
async def test_the_turns_changes_leave_the_space_out(world: World) -> None:
    root = str(world.workspace)
    before = await git_read.snapshot(root)
    assert before.state == "ok"
    (world.space / "mine" / "a.txt").write_text("changed\n", encoding="utf-8")
    (world.space / "theirs" / "b.txt").write_text(THEIR_TEXT, encoding="utf-8")
    (world.workspace / "b.txt").write_text("new\n", encoding="utf-8")
    changes = await git_read.compare_snapshots(root, before)
    assert {file.path for file in changes.files} == {"b.txt"}


@pytest.mark.usefixtures("repo")
async def test_a_git_pointer_into_the_space_is_not_followed(world: World) -> None:
    """工作區底下的資料夾用 ``.git`` 檔指進別人的專案：讀不到那邊的紀錄."""
    (world.workspace / ".git").rename(world.workspace / "old-git")
    (world.workspace / ".git").write_text(f"gitdir: {THEIRS}/.git\n", encoding="utf-8")
    with pytest.raises(git_read.GitStateError) as caught:
        await git_read.log(str(world.workspace), 5)
    assert caught.value.reason != "no_git"


@pytest.mark.usefixtures("repo")
async def test_the_git_tool_says_why(
    world: World, soul: AgentIdentity, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(git_tool, "session_project_id", AsyncMock(return_value="above"))
    monkeypatch.setattr(git_tool, "project_error", AsyncMock(return_value=None))
    result = await git_tool.git(
        "diff", identity=soul, _ctx={}, session_id="s1", path=f"{THEIRS}/a.txt"
    )
    error = json.loads(result)
    assert error["error_class"] == "permission_denied"
    assert error["reason"] == GIT_OTHER_PROJECTS and "other projects" in error["message"]
    monkeypatch.setattr(git_tool, "session_project_id", AsyncMock(return_value="space"))
    result = await git_tool.git("status", identity=soul, _ctx={}, session_id="s1")
    assert json.loads(result)["error_class"] == "permission_denied"


# --- 共用的關卡 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("root", "path", "closed"),
    [
        (".", "space/one/a", True),
        (".", "space", True),
        (".", "other/a", False),
        (".", "space-2/a", False),
        ("space", "space/one/a", True),
        ("space", "space/a", True),
        ("space/one", "space/one/a", False),
        ("space/one", "space/one", False),
        ("space/one/sub", "space/one/sub/a", False),
        ("space/one", "space/two/a", True),
        ("space/not-made", "space/not-made/a", False),
    ],
)
@pytest.mark.parametrize("made", [True, False])
def test_the_one_check(tmp_path: Path, root: str, path: str, closed: bool, made: bool) -> None:
    base = tmp_path.resolve()
    for name in ("one/sub", "two") if made else ():
        (base / "space" / name).mkdir(parents=True)
    roots = ZoneRoots(base / "data", None, base / "space")
    assert space_closed_to(base / path, base / root, roots) is closed
    assert space_closed_to(base / path, base / root, ZoneRoots(base / "data", None)) is False


def test_another_way_to_the_same_folder(tmp_path: Path) -> None:
    """設定寫的是連結（或反過來）也認得：比解析後的位置與檔案身分."""
    base = tmp_path.resolve()
    (base / "real" / "one").mkdir(parents=True)
    make_dir_link(base / "link", base / "real")
    for setting in ("real", "link"):
        roots = ZoneRoots(base / "data", None, base / setting)
        for name in ("real", "link"):
            assert space_closed_to(base / name / "one" / "a", base, roots), (setting, name)
            assert not space_closed_to(base / name / "one" / "a", base / "real" / "one", roots)


def test_a_link_straight_to_one_project(tmp_path: Path) -> None:
    """連結直接指進某個專案資料夾：路上看不到專用空間，要看解析後的位置."""
    base = tmp_path.resolve()
    (base / "space" / "one").mkdir(parents=True)
    make_dir_link(base / "door", base / "space" / "one")
    roots = ZoneRoots(base / "data", None, base / "space")
    assert space_closed_to(base / "door" / "a", base, roots)
    assert not space_closed_to(base / "door" / "a", base / "door", roots)
    assert not space_closed_to(base / "space" / "one" / "a", base / "door", roots)


def test_a_space_set_through_a_link_and_not_there_yet(tmp_path: Path) -> None:
    """設定的寫法經過連結、資料夾還沒建立：沒有身分可以比，要比解析後的位置."""
    base = tmp_path.resolve()
    (base / "real").mkdir()
    make_dir_link(base / "link", base / "real")
    roots = ZoneRoots(base / "data", None, base / "link" / "space")
    assert space_closed_to(base / "real" / "space" / "one" / "a", base / "real", roots)
    assert not space_closed_to(base / "real" / "a", base / "real", roots)


@pytest.mark.parametrize("windows", [True, False])
def test_names_windows_treats_as_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    """Windows 會去掉的結尾字元不算另一個名稱；別的系統上那就是另一個資料夾（CI 只跑 Linux）."""
    monkeypatch.setattr(zone_paths, "_WINDOWS", windows)
    base = tmp_path.resolve()
    space = ProjectSpace(ZoneRoots(base / "data", None, base / "space"))
    for name in ("space.", "space. .", "space:x", "space::$INDEX_ALLOCATION"):
        assert space.is_at(str(base / name), None) is windows, name
    assert space.is_at(str(base / "space"), None)
    assert not space.is_at(str(base / "space-2"), None)


@pytest.mark.parametrize(("drive", "other"), [("c", "d"), ("Q", "R")])
def test_a_drive_written_the_long_way(
    monkeypatch: pytest.MonkeyPatch, drive: str, other: str
) -> None:
    r"""磁碟前面多寫 ``\\?\`` 是同一個位置：還沒建立時沒有身分可以比（Linux 上也測得到比法）."""
    monkeypatch.setattr(zone_paths, "_WINDOWS", True)
    monkeypatch.setattr(zone_paths, "_parts_of", lambda path: PureWindowsPath(path).parts)
    key = ProjectSpace._space_key
    plain = key(f"{drive}:\\work\\space")
    for path in (f"\\\\?\\{drive}:\\work\\space", f"//?/{drive}:/work/space."):
        assert key(path) == plain, path
    for path in (
        f"\\\\?\\{other}:\\work\\space",
        f"{drive}:\\work\\.space",
        f"\\\\{drive}\\work\\space",
    ):
        assert key(path) != plain, path


@pytest.mark.skipif(sys.platform != "win32", reason="只有 Windows 有這種寫法")
def test_a_root_written_the_long_way_and_no_space_yet(tmp_path: Path) -> None:
    base = tmp_path.resolve()
    roots = ZoneRoots(base / "data", None, base / "space")
    root = f"\\\\?\\{base}"
    assert space_closed_to(f"{root}\\space\\new\\a.txt", root, roots)
    assert not space_closed_to(f"{root}\\other\\a.txt", root, roots)


def test_the_same_folder_under_another_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同一個資料夾掛在兩個位置（bind mount）：路徑認不出來，靠檔案身分."""
    base = tmp_path.resolve()
    (base / "a" / "space" / "one").mkdir(parents=True)
    (base / "b" / "space" / "one").mkdir(parents=True)
    real = zone_paths._stat_or_none

    def same_folder(path: str) -> Any:
        where = Path(path)
        twin = base / "a" / "space"
        return real(str(twin)) if where == base / "b" / "space" else real(path)

    monkeypatch.setattr(zone_paths, "_stat_or_none", same_folder)
    roots = ZoneRoots(base / "data", None, base / "a" / "space")
    assert space_closed_to(base / "b" / "space" / "one" / "x", base / "b", roots)
    space = ProjectSpace(roots)
    info = (base / "a" / "space").stat()
    assert space.is_at(str(base / "elsewhere"), info)
    assert not space.is_at(str(base / "elsewhere"), base.stat())


def test_the_walk_shows_the_name_only(tmp_path: Path) -> None:
    base = tmp_path.resolve()
    (base / "in" / "space" / "one").mkdir(parents=True)
    roots = ZoneRoots(base / "data", None, base / "in" / "space")
    report = WalkReport()
    entries = [(entry.parts, entry.kind) for entry in walk_pruned(base, roots, report)]
    assert entries == [(("in",), "dir"), (("in", "space"), "other")]
    assert report.projects == ["in/space"]
    assert (report.pruned, report.errors) == ([], [])
    # 在自己的專案裡走訪不受影響
    report = WalkReport()
    assert not list(walk_pruned(base / "in" / "space" / "one", roots, report))
    assert report.projects == []


def test_the_tree_marks_it_at_any_depth(world: World) -> None:
    for depth in (1, 2, 4):
        (line,) = [
            text
            for text in tree_lines(world.workspace, depth, cfo.LIST_HIDDEN)
            if PROJECT_ROOT_NAME in text
        ]
        assert "other projects" in line


# 每一種動作都直接叫引擎：不經專案工具的入口（別的呼叫端）也擋
_ENGINE: dict[str, Callable[[str], Awaitable[str]]] = {
    "read": lambda root: cfo.core_read(f"{THEIRS}/a.txt", root),
    "write": lambda root: cfo.core_write(f"{THEIRS}/a.txt", root, "x"),
    "append": lambda root: cfo.core_write(f"{THEIRS}/a.txt", root, "x", mode="a"),
    "replace": lambda root: cfo.core_str_replace(f"{THEIRS}/a.txt", root, "only", "x"),
    "insert": lambda root: cfo.core_insert(f"{THEIRS}/a.txt", root, 1, "x"),
    "undo": lambda root: cfo.core_undo(f"{THEIRS}/a.txt", root),
    "delete": lambda root: cfo.core_delete(f"{THEIRS}/a.txt", root),
    "list": lambda root: cfo.core_list(THEIRS, root),
    "find": lambda root: cfo.core_find("*", root, path=THEIRS),
    "grep": lambda root: cfo.core_grep("only", root, path=THEIRS),
}


@pytest.mark.parametrize("name", sorted(_ENGINE))
@pytest.mark.parametrize("proxy", [None, resource_manager], ids=["direct", "proxy"])
async def test_the_engine_checks_by_itself(world: World, name: str, proxy: Any) -> None:
    before = world.everything()
    result = await _ENGINE[name](str(world.workspace))
    if proxy is not None and name in {"read", "list"}:
        call = cfo.core_read if name == "read" else cfo.core_list
        target = f"{THEIRS}/a.txt" if name == "read" else THEIRS
        result = await call(target, str(world.workspace), resource_proxy=proxy)
    assert "other projects" in result and THEIR_TEXT not in result, result
    assert world.everything() == before


async def test_registering_does_not_touch_the_space(world: World) -> None:
    """上層專案不算專用空間的專案：不清 HOME、不查重複（照舊）."""
    scope = await project_binding.project_scope(str(world.workspace))
    assert scope.kind == "outside"
