"""專案的檔案和指令做不到什麼，開頭的專案說明先講（第 371 項第二批，ADR-0332、0393 修訂）.

- 資料夾不能用時不再說「可以讀寫」：說原因、該怎麼辦（和檔案工具拒絕時同一組話）。
- 一般專案（不在 touka-projects）：指令不從這裡開始，有設執行器時每一條都要人按。
全程不連網、不讀真資料。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from src.middleware.layers import context as context_layer
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.services import project_root_gate
from src.services import project_rules_context as rules_module
from src.services.command_place import PROJECT_SPACE, command_rule, every_command_asks
from src.services.isolation.project_space import (
    OUTSIDE,
    PROJECT_NOT_TOP_LEVEL,
    ProjectScope,
)
from src.services.isolation.status import isolation_monitor
from src.services.project_place import PROJECT_ELSEWHERE
from src.services.project_root_gate import ROOT_NOT_FOUND, ProjectRootVerdict
from src.services.prompt_blocks import YOLO_CHAIN_RULE
from src.utils.async_db import session_service
from src.utils.touka_dirs import LINKED_ROOT, PROTECTED_LOCATION, SCAN_LIMIT

from tests.support.isolation import pinned_snapshot
from tests.unit.test_approval_context import _layer_ctx, _layer_system

SOUL = AgentIdentity.for_role("soulA", "Owner", is_human=False, capabilities=[])
USUAL = (
    "\n\n[Project Context: 📁 Game]\nWorking Directory: /ws/game\n"
    "Note: You have CRUD permissions within this directory."
)
DEDICATED = ProjectScope("ok", name="game", path=Path("/ws/touka-projects/game"))


@pytest.fixture
def project(monkeypatch: pytest.MonkeyPatch) -> Any:
    """換掉查專案的三處，回一個照設定組出專案說明的函式."""

    async def told(
        *,
        reason: str | None = None,
        space: ProjectScope = OUTSIDE,
        level: str = "executor",
        broken: bool = False,
        root: str | None = "/ws/game",
        **ctx: Any,
    ) -> str:
        verdict = ProjectRootVerdict(root, agent=True, reason=reason)
        look = AsyncMock(side_effect=RuntimeError) if broken else AsyncMock(return_value=verdict)
        monkeypatch.setattr(rules_module, "check_project_root", look)
        monkeypatch.setattr(context_layer, "get_project_context", AsyncMock(return_value=USUAL))
        monkeypatch.setattr(context_layer, "_project_space", AsyncMock(return_value=space))
        monkeypatch.setattr(isolation_monitor, "snapshot", lambda: pinned_snapshot(level))
        monkeypatch.setattr(isolation_monitor, "dedicated_executor_issue", lambda: None)
        turn = PipelineContext(identity=SOUL)
        for key, value in ctx.items():
            turn[key] = value
        told.looks, told.ctx = look, turn
        return await context_layer.project_block("p1", turn)

    return told


# ── 資料夾不能用（第 33 項） ───────────────────────────────────────────


@pytest.mark.parametrize(
    ("reason", "why"),
    [(LINKED_ROOT, "not its real path"), (PROTECTED_LOCATION, "a location Touka protects")],
)
async def test_a_folder_that_cannot_be_used_says_why(project: Any, reason: str, why: str) -> None:
    text = await project(reason=reason)
    assert "[Project Context: 📁 Game]" in text
    assert "You cannot use this project's folder in this turn: " in text and why in text
    assert "Ask the user to" in text
    assert "The file tools and git will refuse it." in text
    for wrong in ("CRUD permissions", "Working Directory", "/ws/game", "renders/round-3.png"):
        assert wrong not in text, wrong
    assert "Commands do not start here" not in text
    # 指令還是跑得了，只是每一條都要人按
    assert "will refuse it. Every command waits for a person to approve it.\n" in text
    assert "refuse it.\n" in await project(reason=reason, level="landlock")
    # 沒人在場、或專用空間的根自己不能用：指令也跑不了
    for other in ({"heartbeat_run": True}, {"space": DEDICATED}):
        assert "refuse it. Commands are refused too.\n" in await project(reason=reason, **other)
        assert command_rule(project.ctx) == "refused"


@pytest.mark.parametrize("nobody", [False, True])
@pytest.mark.parametrize("space", [OUTSIDE, DEDICATED])
async def test_a_project_outside_the_workspace_leaves_commands_as_they_are(
    monkeypatch: pytest.MonkeyPatch, project: Any, nobody: bool, space: ProjectScope
) -> None:
    """靈魂拿不到根（登記在工作區外、後來改了工作區）：指令在自己的空間照平常的規則跑."""
    path = AsyncMock(return_value="D:/elsewhere")
    monkeypatch.setattr(project_root_gate.async_db, "get_project_root_path", path)
    within = AsyncMock(return_value=False)
    monkeypatch.setattr(project_root_gate.resource_manager, "is_within_workspace", within)
    text = await project(root=None, reason=ROOT_NOT_FOUND, heartbeat_run=nobody, space=space)
    assert "its folder is outside what Touka can reach" in text
    assert "The file tools and git will refuse it.\n" in text
    assert command_rule(project.ctx) == "runs"


async def test_a_folder_nobody_could_find_does_not_break_the_turn(
    monkeypatch: pytest.MonkeyPatch, project: Any
) -> None:
    missing = AsyncMock(return_value=None)
    monkeypatch.setattr(project_root_gate.async_db, "get_project_root_path", missing)
    text = await project(root=None, reason=ROOT_NOT_FOUND, space=DEDICATED)
    assert "CRUD permissions" in text
    assert context_layer.COMMANDS_START_HERE not in text  # 指令在自己的空間跑，不從這裡開始


@pytest.mark.parametrize("case", [{"reason": SCAN_LIMIT}, {"broken": True}, {}])
async def test_a_check_that_did_not_finish_changes_nothing(
    project: Any, case: dict[str, Any]
) -> None:
    """還沒查完、查的時候出錯都不是「不能用」：照原本的說."""
    text = await project(**case)
    assert "CRUD permissions" in text and "renders/round-3.png" in text
    assert "You cannot use" not in text
    assert every_command_asks(project.ctx) is True
    assert context_layer.COMMANDS_START_HERE in await project(**case, space=DEDICATED)
    assert command_rule(project.ctx) == "runs"


async def test_a_wrong_place_in_the_project_space_stops_commands_only(project: Any) -> None:
    text = await project(space=ProjectScope("refused", reason=PROJECT_NOT_TOP_LEVEL))
    assert "CRUD permissions" in text
    assert "Commands and git are refused in this project: " in text
    assert "deeper than the first level" in text and "The file tools still work." in text


async def test_the_folder_is_looked_at_once_a_turn(project: Any) -> None:
    await project(project_rules_allowed=True)
    assert project.looks.await_count == 1


# ── 指令從哪裡開始、要不要人按（第 1、8 項） ───────────────────────────


async def test_an_ordinary_project_says_commands_start_elsewhere(project: Any) -> None:
    text = await project()
    assert 'The file tools reach this folder with scope "project".' in text
    assert "Commands do not start here (they start in your own drive)" in text
    assert "every command waits for a person to approve it, in Auto and YOLO too" in text


@pytest.mark.parametrize("level", ["landlock", "none"])
async def test_without_an_executor_nothing_is_added(project: Any, level: str) -> None:
    assert "Commands do not start here" not in await project(level=level)


async def test_a_heartbeat_hears_that_commands_cannot_run(project: Any) -> None:
    for space in (OUTSIDE, DEDICATED):
        text = await project(space=space, heartbeat_run=True)
        assert context_layer.NOBODY_PRESENT_HERE in text
        assert "waits for a person" not in text


async def test_commands_in_the_project_space_do_not_see_the_drive(project: Any) -> None:
    text = await project(space=DEDICATED)
    assert "cannot see your personal drive: put files they need in this folder." in text
    assert "waits for a person" not in text


async def test_svg_pictures_must_carry_their_own_pictures(project: Any) -> None:
    text = await project()
    assert "An svg cannot load other files: embed the pictures it uses." in text


@pytest.mark.parametrize(
    ("space", "level", "asks"),
    [
        (OUTSIDE, "executor", True),
        (DEDICATED, "executor", False),
        (ProjectScope("refused", reason="x"), "executor", False),
        (OUTSIDE, "landlock", False),
        (None, "executor", False),
    ],
)
def test_when_every_command_needs_a_person(
    monkeypatch: pytest.MonkeyPatch, space: ProjectScope | None, level: str, asks: bool
) -> None:
    monkeypatch.setattr(isolation_monitor, "snapshot", lambda: pinned_snapshot(level))
    assert every_command_asks({PROJECT_SPACE: space}) is asks
    assert every_command_asks({}) is False


@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
async def test_the_approval_block_does_not_say_the_opposite(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """一般專案裡每一條都要人按：同一輪不能又說簡單的指令會直接跑."""
    monkeypatch.setattr(isolation_monitor, "snapshot", lambda: pinned_snapshot("executor"))
    monkeypatch.setattr(isolation_monitor, "dedicated_executor_issue", lambda: None)
    stored = {"agent_id": "DebugAgent", "auth_level": mode, "active_mcp_servers": []}
    monkeypatch.setattr(session_service, "get_session_by_id", AsyncMock(return_value=stored))
    web = {"resumable_stream": True, "session_id": "s-mode", "ui_authorized": True}
    runs = (YOLO_CHAIN_RULE, "simple read-only commands run directly")
    for space, said in ((OUTSIDE, False), (DEDICATED, True)):
        text = await _layer_system(["execute_command"], _layer_ctx(**web, **{PROJECT_SPACE: space}))
        assert any(one in text for one in runs) is said
        # 每一條都要人按時，叫它拆開只會多跳幾張卡
        assert ("put steps that belong together in one command" in text) is not said
        assert "split them" not in text
    # 一定會被拒絕的（位置不對、專案在使用者電腦上）：不說會直接跑，也不教怎麼寫
    wrong = {PROJECT_SPACE: ProjectScope("refused", reason=PROJECT_NOT_TOP_LEVEL)}
    for refused in (wrong, {PROJECT_ELSEWHERE: True}):
        text = await _layer_system(["execute_command"], _layer_ctx(**web, **refused))
        assert not any(one in text for one in (*runs, "split them", "steps that belong together"))
    # 沒列出 execute_command 時不說它的規則（電腦上的程式另外核准）
    ctx = _layer_ctx(**web, **{PROJECT_SPACE: OUTSIDE})
    assert "shows an approval card" not in await _layer_system(["read"], ctx)


async def test_with_nobody_there_no_card_is_promised(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(isolation_monitor, "snapshot", lambda: pinned_snapshot("executor"))
    ctx = _layer_ctx(heartbeat_run=True, auth_level="YOLO", **{PROJECT_SPACE: OUTSIDE})
    assert "shows an approval card" not in await _layer_system(["execute_command"], ctx)
