"""專案資料夾不能用時，git 工具說真正的原因（遊戲彩排第 10 點）；專用空間的寫法給畫面當範例.

- ``git`` 和檔案工具用同一組說法（``project_root_gate.root_refusal``）：在 Touka 碰得到的範圍外、
  路上有連結、受保護、還沒查完、專用空間裡的位置不對。只改怎麼說，擋不擋照舊看閘門的結果
  （``git_write`` 在政策層就被擋，走不到工具自己的說法，不在這裡）。
- 沒綁專案、登記不在：照舊 ``no_project``。訊息一律不帶路徑。
- ``GET /ui/settings/workspace`` 的 ``project_space``：登記時要寫的寫法；沒有專用空間或工作區設定
  對不上時是 null。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from src.models.identity import AgentIdentity
from src.routers import ui_sessions
from src.services import project_root_gate
from src.services.isolation import project_binding
from src.services.isolation.executor_session import PROJECT_ROOT_NAME
from src.services.isolation.project_space import (
    PROJECT_LINKED,
    PROJECT_NAME_UNSAFE,
    PROJECT_NOT_TOP_LEVEL,
    PROJECT_SPACE_ROOT,
    PROJECT_SPACE_UNAVAILABLE,
)
from src.services.project_root_gate import (
    OUTSIDE_WORKSPACE,
    ROOT_NOT_FOUND,
    ProjectRootVerdict,
    root_refusal,
)
from src.services.resource_manager import resource_manager
from src.tools import project_tools as pt
from src.tools.builtin import git_tool
from src.utils.touka_dirs import LINKED_ROOT, PROTECTED_LOCATION, SCAN_LIMIT

SOUL = AgentIdentity.for_role("soulW", "Owner", is_human=False, capabilities=[])
USER = AgentIdentity.for_role(agent_id="wordUser", role="Base", is_human=True, capabilities=[])
HOST_PATH = "/host/GameDev9"  # 訊息裡不能出現

REASONS = {
    LINKED_ROOT: "not its real path",
    PROTECTED_LOCATION: "a location Touka protects",
    SCAN_LIMIT: "could not finish checking",
    PROJECT_SPACE_ROOT: "itself, not a folder in it",
    PROJECT_NOT_TOP_LEVEL: "deeper than the first level",
    PROJECT_NAME_UNSAFE: "a folder name Touka cannot use",
    PROJECT_LINKED: "a link or '..'",
    PROJECT_SPACE_UNAVAILABLE: "has no dedicated project space",
}


def _gate(monkeypatch: pytest.MonkeyPatch, module: Any, verdict: ProjectRootVerdict) -> None:
    async def project(_ctx: Any, _session: Any) -> str:
        return "p1"

    async def gate(_project: str, _identity: Any, *, structural: bool) -> ProjectRootVerdict:
        assert structural is True
        return verdict

    monkeypatch.setattr(module, "session_project_id", project)
    monkeypatch.setattr(module, "check_project_root", gate)


async def _git(monkeypatch: pytest.MonkeyPatch, verdict: ProjectRootVerdict) -> dict[str, Any]:
    _gate(monkeypatch, git_tool, verdict)
    out = await git_tool.git("status", identity=SOUL, _ctx={}, session_id="s1")
    assert HOST_PATH not in out
    return json.loads(out)


def _registered(monkeypatch: pytest.MonkeyPatch, root: str | None, *, inside: bool) -> None:
    monkeypatch.setattr(
        project_root_gate.async_db, "get_project_root_path", AsyncMock(return_value=root)
    )
    monkeypatch.setattr(resource_manager, "is_within_workspace", AsyncMock(return_value=inside))


@pytest.mark.parametrize(("reason", "phrase"), REASONS.items())
async def test_git_says_why_the_project_folder_cannot_be_used(monkeypatch, reason, phrase):
    error = await _git(monkeypatch, ProjectRootVerdict(HOST_PATH, True, reason))
    assert (error["error_class"], error["reason"]) == ("permission_denied", reason)
    assert phrase in error["message"]
    assert error["suggestion"]


async def test_git_says_the_folder_is_out_of_reach(monkeypatch):
    """彩排實例：專案登記在工作區外，以前說「這段對話沒有可讀 git 的專案」."""
    _registered(monkeypatch, HOST_PATH, inside=False)
    error = await _git(monkeypatch, ProjectRootVerdict(None, True, ROOT_NOT_FOUND))
    assert (error["error_class"], error["reason"]) == ("permission_denied", OUTSIDE_WORKSPACE)
    assert "outside what Touka can reach" in error["message"]
    assert "touka-projects" in error["suggestion"]


@pytest.mark.parametrize("registered", [None, "/ws/p"])
async def test_a_project_that_is_not_there_is_still_no_project(monkeypatch, registered):
    _registered(monkeypatch, registered, inside=True)
    error = await _git(monkeypatch, ProjectRootVerdict(None, True, ROOT_NOT_FOUND))
    assert error["reason"] == "no_project"


@pytest.mark.parametrize(
    "verdict",
    [
        ProjectRootVerdict(HOST_PATH, True, LINKED_ROOT),
        ProjectRootVerdict(None, True, ROOT_NOT_FOUND),
    ],
)
async def test_the_wording_never_decides(monkeypatch, verdict):
    """說法給不出來（None）時仍然拒絕：擋不擋只看閘門（被拒的根可能連到 hook 設定，禁令 66 ③）."""
    monkeypatch.setattr(pt, "root_refusal", AsyncMock(return_value=None))
    monkeypatch.setattr(git_tool, "root_refusal", AsyncMock(return_value=None))
    reached = AsyncMock(side_effect=AssertionError("the refused root was used"))
    monkeypatch.setattr(pt, "core_list", reached)
    monkeypatch.setitem(git_tool._RUN, "status", reached)

    async def gate(_project: str, _identity: Any) -> ProjectRootVerdict:
        return verdict

    monkeypatch.setattr(pt, "check_project_root", gate)
    out = await pt.project_tools("list", project_id="p1", identity=SOUL)
    assert out == "Error: Project root for 'p1' not found."
    assert (await _git(monkeypatch, verdict))["reason"] == "no_project"


async def test_a_space_this_touka_does_not_have_is_not_the_advice(monkeypatch):
    """沒有專用空間時不叫人放進去（永遠做不到）."""
    verdict = ProjectRootVerdict(HOST_PATH, True, PROJECT_SPACE_UNAVAILABLE)
    error = await _git(monkeypatch, verdict)
    assert "does not contain that name" in error["suggestion"]
    assert "directly inside" not in error["suggestion"]


async def test_a_usable_root_has_no_refusal(monkeypatch):
    _registered(monkeypatch, HOST_PATH, inside=False)
    assert await root_refusal("p1", ProjectRootVerdict("/ws/p", True, None)) is None


# 檔案工具原本的說法（搬到閘門之前的原文）：搬家不改字
FILE_TOOL_WORDS = {
    PROTECTED_LOCATION: (
        "Project root for 'p1' is in a location Touka protects.",
        "Ask the user to choose a project folder outside Touka's own folders.",
    ),
    LINKED_ROOT: (
        "Project root for 'p1' is not its real path: it goes through a symbolic link or junction, "
        "or is written another way (for example with '..', a trailing space or dot, or a short "
        "8.3 name). Agents cannot use it because a link can be changed to point elsewhere.",
        "Ask the user to register the folder's full real path, without links.",
    ),
    SCAN_LIMIT: (
        "Touka could not finish checking the project root for 'p1' (too many folders, a folder it "
        "cannot read, or the check is still running).",
        "Try again shortly; if it keeps failing, ask the user for a smaller folder.",
    ),
    OUTSIDE_WORKSPACE: (
        "Project 'p1' is registered, but its folder is outside what Touka can reach.",
        "Do not retry with other paths. Ask the user to move the project into Touka's workspace "
        "(with Docker: the dedicated project space touka-projects, see README_QUICKSTART.md) and "
        "register it again.",
    ),
}


@pytest.mark.parametrize("reason", FILE_TOOL_WORDS)
async def test_file_tools_say_the_same_as_before_and_as_git(monkeypatch, reason):
    """檔案工具的輸出一字不變，``git`` 用同一份說法（SSOT）."""
    _registered(monkeypatch, HOST_PATH, inside=False)
    outside = reason == OUTSIDE_WORKSPACE
    verdict = ProjectRootVerdict(
        None if outside else HOST_PATH, True, ROOT_NOT_FOUND if outside else reason
    )

    async def gate(_project: str, _identity: Any) -> ProjectRootVerdict:
        return verdict

    monkeypatch.setattr(pt, "check_project_root", gate)
    message, suggestion = FILE_TOOL_WORDS[reason]
    file_error = json.loads(await pt.project_tools("list", project_id="p1", identity=SOUL))
    assert (file_error["message"], file_error["suggestion"]) == (message, suggestion)
    assert (file_error["error_class"], file_error["reason"]) == ("permission_denied", reason)
    assert file_error == await _git(monkeypatch, verdict)


# --- 專用空間的寫法 ------------------------------------------------------------------------


@pytest.fixture
def docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Any]:
    """模擬容器：掛載點在 tmp、專用空間在它底下；回（掛載點, 設定工作區根的函式）."""
    mount = (tmp_path / "workspace").resolve()
    anchor = mount / PROJECT_ROOT_NAME
    anchor.mkdir(parents=True)
    monkeypatch.setattr(resource_manager, "_is_docker", True)
    monkeypatch.setattr(resource_manager, "_container_mount", mount)
    monkeypatch.setattr(project_binding, "configured_projects_root", lambda: anchor)

    def workspace_root(root: str) -> None:
        async def _root() -> Path:
            return Path(root)

        monkeypatch.setattr(resource_manager, "_get_workspace_root", _root)

    return mount, workspace_root


async def _space_field() -> Any:
    return (await ui_sessions.get_workspace_settings(USER))["project_space"]


async def test_the_space_is_written_under_the_workspace_root(docker):
    """登記要用工作區根的寫法（README「專用空間」）：有設 WORKSPACE_ROOT 時不是容器裡的路徑."""
    mount, workspace_root = docker
    workspace_root(str(mount))
    assert await _space_field() == f"{mount.as_posix()}/{PROJECT_ROOT_NAME}"
    host = (mount.parent / "host-root").as_posix()  # 主機上的位置，容器裡沒有
    workspace_root(host)
    assert await _space_field() == f"{host}/{PROJECT_ROOT_NAME}"


async def test_no_example_when_this_deployment_has_no_space(docker, monkeypatch):
    mount, workspace_root = docker
    workspace_root(str(mount))
    monkeypatch.setattr(project_binding, "configured_projects_root", lambda: None)
    assert await _space_field() is None


async def test_no_example_when_the_space_is_not_under_the_workspace_root(docker, monkeypatch):
    """寫了也登記不了的範例不給：專用空間不在工作區根底下."""
    mount, workspace_root = docker
    workspace_root(str(mount))
    elsewhere = mount.parent / "elsewhere" / PROJECT_ROOT_NAME
    monkeypatch.setattr(project_binding, "configured_projects_root", lambda: elsewhere)
    assert await _space_field() is None


async def test_a_relative_workspace_root_still_has_an_example(docker, monkeypatch):
    """工作區根寫成相對路徑（``./workspace``）：登記得了，範例照給."""
    mount, workspace_root = docker
    monkeypatch.setattr(resource_manager, "_is_docker", False)
    monkeypatch.chdir(mount.parent)
    workspace_root(mount.name)
    assert await _space_field() == f"{mount.name}/{PROJECT_ROOT_NAME}"
    scope = await project_binding.project_scope(f"{await _space_field()}/MyApp")
    assert (scope.kind, scope.name) == ("ok", "MyApp")


async def test_the_example_can_really_be_registered(docker, monkeypatch):
    """範例接一個資料夾名就是專用空間第一層（和登記同一個判斷）."""
    mount, workspace_root = docker
    host = (mount.parent / "host-root").as_posix()  # 主機上的位置，容器裡沒有
    workspace_root(host)
    scope = await project_binding.project_scope(f"{await _space_field()}/MyApp")
    assert (scope.kind, scope.name) == ("ok", "MyApp")
    assert scope.path == mount / PROJECT_ROOT_NAME / "MyApp"
