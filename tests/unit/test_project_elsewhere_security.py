"""專案的資料夾在使用者電腦上時，Touka 裡什麼都不跑（ADR-0378；禁令 20 對應安全測試）.

- 每個內建工具都分了類：一律拒絕的、會說原因的、照舊的。新工具沒分類就失敗。
- 一律拒絕的：三種模式都是 DENY，不跳卡、不送審；讀不到在哪裡時也拒絕。
- 對話綁的專案、請求帶來的專案（無痕對話只有這個）任一邊在電腦上就算。
- 執行端自己再問一次：政策看過之後才指到電腦上的也擋得到，不會改在個人空間跑。
- 看板互審不跑驗證指令、不送審，等人確認；靈魂自己填的測試紀錄不算證據。
- 子代理只能看，而且知道要請主代理貼內容；寫進個人空間時，結果會說檔案在 Touka 裡。

全部用這個測試自己的資料庫，不碰 ``data/``。
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from src.core.exceptions import ToukaException
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.safety import PolicyContext
from src.routers import proxy as proxy_router
from src.services import away_permits
from src.services.isolation import policy
from src.services.project_place import (
    PLACE_REFUSALS,
    PROJECT_ON_COMPUTER,
    PROJECT_PLACE_UNREAD,
    REQUESTED_PROJECT,
)
from src.services.resource_manager import resource_manager
from src.services.review import review_loop
from src.tools import file_verbs, project_tools, subagent_tools, terminal
from src.tools import mission_tools as mission_tools_module
from src.tools.builtin import git_tool, tool_registry
from src.utils.async_db import PLACEHOLDER_PROJECT_ID
from src.utils.isolation_policy import ISOLATION_REQUIRED_TOOLS, TERMINAL_TOOLS

from tests.support.project_places import (
    BLANK,
    BOTH,
    IN_TOUKA,
    LISTED,
    PERSON,
    SOUL,
    bind_chat,
    break_database,
)
from tests.support.project_places import projects as projects
from tests.unit.test_git_write_security import _policies

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

CHAT, FREE_CHAT = "chat-bound", "chat-free"
ELSEWHERE = (BLANK, LISTED, BOTH)


@pytest.fixture(autouse=True)
def _workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``projects`` 的 Touka 專案在這個測試自己的工作區裡."""
    root = AsyncMock(return_value=(tmp_path / "workspace").resolve())
    monkeypatch.setattr(resource_manager, "_get_workspace_root", root)
    monkeypatch.setattr(resource_manager, "_is_docker", False)


# --- 每個內建工具一類 ----------------------------------------------------------

REFUSED = {
    "bash",
    "create_mcp",
    "evolution_implement_and_verify",
    "execute_command",
    "git_write",
    "scaffold_mcp",
    "verify_mcp_locally",
    "write_mcp_implementation",
}
# 用到專案的那一部分會拒絕或說明，其他照舊
SAYS_SO = {
    "cite_owner_message",  # 不列給模型
    "delete",
    "dispatch_subagent",
    "dispatch_subagent_group",
    "edit",
    "find",
    "git",
    "grep",
    "insert",
    "list",
    "mission_tools",
    "project_tools",
    "read",
    "undo",
    "write",
}
AS_BEFORE = {
    "activate_skill",
    "agent_control",
    "ask_user",
    "connect_mcp_server",
    "create_skill",
    "dev_channel",
    "edit_soul",
    "evolution_define",
    "get_command_result",
    "ide_open_diff",
    "local_files",
    "local_terminal",
    "memory_tools",
    "propose_new_capability",
    "read_subagent_output",
    "request_mcp_creation",
    "request_skill_install",
    "research",
    "search_skill_market",
    "send_message",
    "sns_control",
    "stop_command",
    "update_my_soul",
    "vault_tools",
    "web_fetch",
}


def test_every_tool_is_in_one_class():
    """新增內建工具時，先決定專案在使用者電腦上時它怎麼辦，再加進上面其中一類."""
    classes = (REFUSED, SAYS_SO, AS_BEFORE)
    assert set().union(*classes) == set(tool_registry)
    assert sum(map(len, classes)) == len(tool_registry)
    assert set(tool_registry) & (ISOLATION_REQUIRED_TOOLS | TERMINAL_TOOLS) == REFUSED


# --- 政策：任何模式都拒絕 --------------------------------------------------------


def _ctx(**extra: Any) -> dict[str, Any]:
    return {"identity": SOUL, "human_principal_id": PERSON.agent_id, **extra}


async def _level(tool: str, ctx: Mapping[str, Any], session_id: str | None, **kw: Any):
    return await policy.policy_level(SOUL, ctx, session_id, "call-1", tool=tool, args={}, **kw)


@pytest.mark.parametrize("tool", sorted(REFUSED))
async def test_every_mode_denies_what_would_run_in_touka(projects, tool):
    await bind_chat(CHAT, LISTED)
    level = await _level(tool, _ctx(), CHAT)
    assert (level.level, level.reason, level.refused) == ("none", PROJECT_ON_COMPUTER, True)
    terminal_tool = tool in TERMINAL_TOOLS
    for mode in ("Manual", "Auto", "YOLO"):
        decision = _policies().evaluate(
            PolicyContext(
                actor=SOUL,
                resource="ls" if terminal_tool else tool,
                action="terminal_execute" if terminal_tool else "tool_call",
                environment={
                    "auth_level": mode,
                    "isolation": level.level,
                    "isolation_refused": level.refused_reason,
                },
            )
        )
        assert decision.effect == "DENY", mode
        told = policy.denial_text(tool, SOUL.display_role, decision.reason)
        assert told == PLACE_REFUSALS[PROJECT_ON_COMPUTER], mode


@pytest.mark.parametrize("project_id", ELSEWHERE)
async def test_the_bound_or_the_requested_project_is_enough(projects, project_id):
    await bind_chat(CHAT, project_id)
    await bind_chat(FREE_CHAT, None)
    for ctx, session_id in (
        (_ctx(), CHAT),
        (_ctx(project_id=project_id), None),
        (_ctx(**{REQUESTED_PROJECT: project_id}), None),  # 無痕：資料庫裡沒有這段對話
        (_ctx(**{REQUESTED_PROJECT: project_id}), FREE_CHAT),
        (_ctx(**{REQUESTED_PROJECT: IN_TOUKA}), CHAT),
    ):
        assert await policy.project_refusal(ctx, session_id) == PROJECT_ON_COMPUTER


async def test_a_project_in_touka_or_none_is_not_refused(projects):
    await bind_chat(CHAT, IN_TOUKA)
    await bind_chat(FREE_CHAT, None)
    for ctx, session_id in (
        (_ctx(), CHAT),
        (_ctx(), FREE_CHAT),
        (_ctx(), None),
        (_ctx(), "never-saved"),
        (_ctx(project_id=PLACEHOLDER_PROJECT_ID), None),
        (_ctx(**{REQUESTED_PROJECT: IN_TOUKA}), CHAT),
    ):
        assert await policy.project_refusal(ctx, session_id) is None
        assert await policy.project_error(ctx, session_id) is None
    level = await _level("execute_command", _ctx(), CHAT)
    assert level.refused is False


async def test_not_knowing_where_it_is_refuses_too(projects, monkeypatch):
    await bind_chat(CHAT, IN_TOUKA)
    break_database(monkeypatch)
    level = await _level("execute_command", _ctx(), CHAT)
    assert (level.reason, level.refused) == (PROJECT_PLACE_UNREAD, True)
    error = json.loads(await policy.project_error(_ctx(), CHAT) or "")
    assert error["reason"] == PROJECT_PLACE_UNREAD


async def test_not_knowing_which_project_it_is_refuses_too(projects, monkeypatch):
    """這段對話綁了哪個專案讀不到：不當成沒有專案，改在個人空間跑."""
    monkeypatch.setattr(policy, "read_session_project", AsyncMock(side_effect=OSError))
    assert await policy.project_refusal(_ctx(), CHAT) == PROJECT_PLACE_UNREAD


async def test_an_outside_tool_with_the_same_name_is_left_alone(projects):
    """已經裝好的 MCP 照舊：說明裡寫了它們碰不到那個資料夾."""
    await bind_chat(CHAT, LISTED)
    assert (await _level("execute_command", _ctx(), CHAT, builtin=False)).refused is False


def test_a_sub_agent_is_told_to_hand_back():
    reason = f"project_space_refused:{PROJECT_ON_COMPUTER}"
    message, suggestion = policy.denial_text("execute_command", "Subagent", reason)
    assert message == PLACE_REFUSALS[PROJECT_ON_COMPUTER][0]
    assert "local_files" not in suggestion
    assert "report" in suggestion or "parent" in suggestion


# --- 執行端自己再問一次 -----------------------------------------------------------


def _reason(text: Any) -> str | None:
    return json.loads(text).get("reason")


@pytest.mark.parametrize("project_id", ELSEWHERE)
async def test_the_terminal_does_not_move_to_the_personal_space(projects, monkeypatch, project_id):
    await bind_chat(CHAT, project_id)
    started = AsyncMock(side_effect=AssertionError("must not get this far"))
    monkeypatch.setattr(terminal, "command_scope", started)
    out = await terminal.execute_command(
        "ls", SOUL, session_id=CHAT, _ctx=_ctx(), _call_id="c", auth_level="YOLO"
    )
    assert _reason(out) == PROJECT_ON_COMPUTER
    started.assert_not_awaited()


async def test_the_terminal_still_starts_for_a_project_in_touka(projects, monkeypatch):
    """對照組：同一個寫法，專案在 Touka 裡就會走到下一步."""

    class Reached(Exception):  # noqa: N818
        pass

    await bind_chat(CHAT, IN_TOUKA)
    monkeypatch.setattr(terminal, "command_scope", AsyncMock(side_effect=Reached))
    with pytest.raises(Reached):
        await terminal.execute_command(
            "ls", SOUL, session_id=CHAT, _ctx=_ctx(), _call_id="c", auth_level="YOLO"
        )


async def test_file_tools_and_git_say_why_when_only_the_request_names_it(projects):
    """無痕對話沒有綁專案：不能只說「沒有專案」."""
    ctx = _ctx(**{REQUESTED_PROJECT: LISTED})
    listed = await project_tools.project_tools("list", ".", identity=SOUL, _ctx=ctx)
    seen = await git_tool.git("status", identity=SOUL, _ctx=ctx)
    assert _reason(listed) == _reason(seen) == PROJECT_ON_COMPUTER
    without = await project_tools.project_tools("list", ".", identity=SOUL, _ctx=_ctx())
    assert without == "Error: No project selected."


# --- 聊天端點：哪個專案算請求帶來的 ----------------------------------------------------


@pytest.mark.parametrize(
    ("asked", "access", "kept"),
    [
        (LISTED, AsyncMock(return_value=True), LISTED),
        (LISTED, AsyncMock(side_effect=OSError), LISTED),  # 查不出來：指令照樣要問它在哪裡
        (LISTED, AsyncMock(return_value=False), None),  # 看不到的不透露
        (PLACEHOLDER_PROJECT_ID, AsyncMock(return_value=True), None),
        (None, AsyncMock(return_value=True), None),
    ],
)
async def test_the_chat_endpoint_notes_the_requested_project(monkeypatch, asked, access, kept):
    monkeypatch.setattr(proxy_router, "_can_access_project", access)
    monkeypatch.setattr(
        proxy_router.session_service, "get_project_owner", AsyncMock(return_value=PERSON.agent_id)
    )
    ctx = PipelineContext()
    request: Any = SimpleNamespace(project_id=asked, model=SOUL.agent_id)
    await proxy_router._authorize_request_project(request, ctx, PERSON)
    assert ctx.get(REQUESTED_PROJECT) == kept


# --- 看板的互審 ----------------------------------------------------------------


async def _review(monkeypatch: pytest.MonkeyPatch, runner: AsyncMock) -> str:
    monkeypatch.setattr(review_loop, "run_review_round", runner)
    monkeypatch.setattr(
        mission_tools_module, "_agent_artifact_root", MagicMock(return_value=MagicMock())
    )
    task = SimpleNamespace(id="t1", status="DOING", verification_cmd="pytest")
    mission = SimpleNamespace(tasks=[task], goal="g", mission_id="m")
    manager = MagicMock(get_current_mission=AsyncMock(return_value=mission))
    ctx = _ctx()
    call = SimpleNamespace(
        identity=SOUL, manager=manager, ctx=ctx, target_agent_id=None, conversation="c1"
    )
    kwargs = {"task_id": "t1", "session_id": CHAT, "auth_level": "YOLO"}
    outcome = await mission_tools_module._request_review(call, kwargs)
    return outcome.text


async def test_a_review_there_waits_for_a_person(projects, monkeypatch):
    await bind_chat(CHAT, LISTED)
    gate = review_loop.ReviewOutcome(
        "BLOCKED_FOR_HUMAN", None, "", "not checked", human_gate=PROJECT_ON_COMPUTER
    )
    runner = AsyncMock(return_value=gate)
    told = json.loads(await _review(monkeypatch, runner))
    assert runner.await_args.kwargs["on_computer"] is True
    assert runner.await_args.kwargs["project_root"] is None
    assert told["reason"] == PROJECT_ON_COMPUTER
    assert told["review_locked"] is False
    assert "was not checked" in told["message"]


async def test_a_review_for_a_project_in_touka_is_unchanged(projects, monkeypatch):
    await bind_chat(CHAT, IN_TOUKA)
    runner = AsyncMock(return_value=review_loop.ReviewOutcome("REVISING", None, "d", "note"))
    assert "REVISING" in await _review(monkeypatch, runner)
    assert runner.await_args.kwargs["on_computer"] is False


async def test_a_review_does_not_run_when_the_place_is_unknown(projects, monkeypatch):
    await bind_chat(CHAT, IN_TOUKA)
    break_database(monkeypatch)
    runner = AsyncMock()
    assert _reason(await _review(monkeypatch, runner)) == PROJECT_PLACE_UNREAD
    runner.assert_not_awaited()


async def test_the_round_itself_collects_nothing_and_asks_nobody(monkeypatch):
    collect = AsyncMock(side_effect=AssertionError("nothing to collect"))
    monkeypatch.setattr(review_loop, "collect_evidence", collect)
    fresh = SimpleNamespace(
        id="t1", review_locked=False, evidence_digest=None, test_log="all 40 tests passed"
    )
    board = SimpleNamespace(tasks=[fresh], metadata={})
    manager = MagicMock(
        get_current_mission=AsyncMock(return_value=board), record_review=AsyncMock()
    )
    completer = AsyncMock(side_effect=AssertionError("nobody to ask"))
    outcome = await review_loop.run_review_round(
        task=fresh,
        goal="g",
        producer_claims="done, all tests passed",
        artifact_root=MagicMock(),
        parent_identity=SOUL,
        mission_id="m",
        manager=manager,
        completer=completer,
        critic_model="c",
        producer_model="p",
        still_attended=lambda: True,
        mode=lambda: "YOLO",
        on_computer=True,
    )
    assert (outcome.review_status, outcome.human_gate) == (
        "BLOCKED_FOR_HUMAN",
        PROJECT_ON_COMPUTER,
    )
    recorded = manager.record_review.await_args.kwargs
    assert recorded["review_status"] == "BLOCKED_FOR_HUMAN"
    assert recorded["attempts_increment"] == 0
    assert not recorded["review_locked"]
    collect.assert_not_awaited()
    completer.assert_not_awaited()


# --- 子代理 -------------------------------------------------------------------


SUB = AgentIdentity.for_role("sub_1", "Subagent", is_human=False, capabilities=[])


async def _scope(ctx: dict[str, Any]) -> subagent_tools.SubagentScope:
    return await subagent_tools._subagent_scope(ctx, SUB, False, "stream-1")


@pytest.mark.parametrize("project_id", ELSEWHERE)
async def test_a_sub_agent_only_looks_and_knows_why(projects, project_id):
    await bind_chat(CHAT, project_id)
    scope = await _scope(_ctx(session_id=CHAT))
    assert (scope.read_only, scope.has_project, scope.project_commands) == (True, False, False)
    prompt = subagent_tools._subagent_user_prompt("look at it", scope)
    assert subagent_tools.ON_COMPUTER_NOTE in prompt
    assert subagent_tools.NO_PROJECT_NOTE not in prompt
    assert subagent_tools.PROJECT_NOTE not in prompt


async def test_a_bound_project_does_not_hide_the_requested_one(projects):
    """對話綁的在 Touka 裡、這次請求的在電腦上：子代理也不能去寫 Touka 裡那個."""
    await bind_chat(CHAT, IN_TOUKA)
    assert (await _scope(_ctx(session_id=CHAT))).has_project is True
    asked = _ctx(session_id=CHAT, **{REQUESTED_PROJECT: LISTED})
    scope = await _scope(asked)
    assert (scope.has_project, scope.read_only, scope.on_computer) == (False, True, True)


async def test_a_sub_agent_without_a_project_hears_the_usual_note(projects):
    await bind_chat(CHAT, None)
    prompt = subagent_tools._subagent_user_prompt("x", await _scope(_ctx(session_id=CHAT)))
    assert subagent_tools.NO_PROJECT_NOTE in prompt
    assert subagent_tools.ON_COMPUTER_NOTE not in prompt


# --- 寫進個人空間：說清楚檔案在哪裡 ------------------------------------------------------


async def _write_all(monkeypatch: pytest.MonkeyPatch, result: str) -> list[str]:
    monkeypatch.setattr(file_verbs, "vault_tools", AsyncMock(return_value=result))
    same = {"identity": SOUL, "agent_id": SOUL.agent_id, "session_id": CHAT, "_ctx": _ctx()}
    return [
        await file_verbs.verb_write("personal", "a.md", "x", **same),
        await file_verbs.verb_edit("personal", "a.md", "x", "y", **same),
        await file_verbs.verb_insert("personal", "a.md", 1, "z", **same),
    ]


async def test_a_personal_file_is_said_to_be_in_touka(projects, monkeypatch):
    await bind_chat(CHAT, LISTED)
    written, edited, inserted = await _write_all(monkeypatch, "Success: done")
    assert written == f"Success: done {file_verbs.KEPT_IN_TOUKA}"
    for one in (edited, inserted):
        assert json.loads(one)["ok"] is True
        assert json.loads(one)["note"] == file_verbs.KEPT_IN_TOUKA


async def test_other_results_stay_as_they_were(projects, monkeypatch):
    await bind_chat(CHAT, LISTED)
    assert await _write_all(monkeypatch, "Error: no") == ["Error: no"] * 3
    await bind_chat(CHAT, IN_TOUKA)
    written, edited, inserted = await _write_all(monkeypatch, "Success: done")
    assert written == "Success: done"
    assert "note" not in json.loads(edited) and "note" not in json.loads(inserted)


# --- 離開許可 ------------------------------------------------------------------


async def test_no_away_permit_for_a_folder_on_the_computer(projects, monkeypatch):
    """就算還留著 Touka 裡的位置（兩邊都有值）也不行."""
    monkeypatch.setattr(
        away_permits, "structural_scope", lambda *_a: SimpleNamespace(kind="ok", path="space")
    )
    state: Any = SimpleNamespace(project_id=IN_TOUKA, root_path="x")
    assert await away_permits._space_folder(state) == "space"
    state.project_id = BOTH
    with pytest.raises(ToukaException):
        await away_permits._space_folder(state)
