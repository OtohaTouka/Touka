"""共用專案根閘門（``services/project_root_gate.py``）.

檔案工具、git 工具、回合追蹤與畫面端點都經這一道：代理人的專案根路上有連結一律拒絕、一般使用者的
靈魂不能用 Touka 保護的地方（``profiles.project_root_reason``）、要求時另外看專用空間的結構層
（``refused`` 拒絕）。檔案工具改呼叫它之後行為不變（``test_project_root_protected_security.py``
照舊釘住），這裡直接釘閘門本身。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from src.models.identity import AgentIdentity
from src.services import project_root_gate
from src.services.isolation import profiles, project_space
from src.services.project_root_gate import ROOT_NOT_FOUND, check_project_root
from src.services.resource_manager import resource_manager
from src.utils.touka_dirs import LINKED_ROOT, PROTECTED_LOCATION

from tests.support.links import make_dir_link

AGENT = AgentIdentity(agent_id="Alice", agent_role="Owner")
HUMAN = AgentIdentity(agent_id="bob", human_role="normal", is_human=True)


@pytest.fixture
def at_root(monkeypatch):
    """讓 ``get_project_path`` 回指定的根；受保護位置的判斷由測試決定."""
    state = {"root": None, "reason": None, "seen": []}

    async def project_path(_project_id, _identity=None):
        return None if state["root"] is None else str(state["root"])

    async def root_reason(path, _layout):
        state["seen"].append(path)
        return state["reason"]

    monkeypatch.setattr(resource_manager, "get_project_path", project_path)
    monkeypatch.setattr(profiles, "project_root_reason", root_reason)
    monkeypatch.setattr(profiles, "current_layout", lambda: None)
    monkeypatch.setattr(project_root_gate, "only_admins_own", lambda _identity: False)
    return state


async def test_a_missing_root_is_not_found(at_root):
    verdict = await check_project_root("p", AGENT)
    assert verdict.root is None and verdict.reason == ROOT_NOT_FOUND


async def test_a_plain_root_passes_and_is_checked_once(at_root, tmp_path):
    at_root["root"] = tmp_path
    verdict = await check_project_root("p", AGENT)
    assert verdict.reason is None and verdict.root == str(tmp_path) and verdict.agent
    assert at_root["seen"] == [tmp_path.resolve()]


async def test_a_root_whose_links_loop_is_refused(at_root, tmp_path, monkeypatch):
    """``resolve()`` 遇到連結迴圈丟 ``RuntimeError``：當成拒絕，不往上漏."""

    def looping(_self, strict=False):
        raise RuntimeError  # Python 3.12 的連結迴圈

    at_root["root"] = tmp_path
    monkeypatch.setattr(Path, "resolve", looping)
    assert (await check_project_root("p", HUMAN)).reason == LINKED_ROOT


async def test_a_linked_root_is_refused_for_agents_only(at_root, tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    make_dir_link(tmp_path / "link", real)
    at_root["root"] = tmp_path / "link"
    assert (await check_project_root("p", AGENT)).reason == LINKED_ROOT
    human = await check_project_root("p", HUMAN)
    assert human.reason is None and not human.agent


async def test_a_protected_root_is_refused_unless_the_soul_is_not_limited(
    at_root, tmp_path, monkeypatch
):
    at_root["root"], at_root["reason"] = tmp_path, PROTECTED_LOCATION
    assert (await check_project_root("p", AGENT)).reason == PROTECTED_LOCATION
    monkeypatch.setattr(project_root_gate, "only_admins_own", lambda _identity: True)
    assert (await check_project_root("p", AGENT)).reason is None


async def test_the_structural_layer_is_checked_when_asked(at_root, tmp_path, monkeypatch):
    space = tmp_path / "touka-projects"
    (space / "a" / "b").mkdir(parents=True)
    monkeypatch.setattr(profiles, "configured_projects_root", lambda: space)
    at_root["root"] = space / "a" / "b"  # 不在頂層
    assert (await check_project_root("p", AGENT)).reason is None  # 檔案工具照舊
    verdict = await check_project_root("p", AGENT, structural=True)
    assert verdict.reason == project_space.PROJECT_NOT_TOP_LEVEL
    at_root["root"] = space / "a"
    assert (await check_project_root("p", AGENT, structural=True)).reason is None
    at_root["root"] = Path(space)
    assert (await check_project_root("p", AGENT, structural=True)).reason == (
        project_space.PROJECT_SPACE_ROOT
    )
