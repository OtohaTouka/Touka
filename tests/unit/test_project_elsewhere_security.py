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

import aiosqlite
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
from src.tools.builtin import git_tool, git_write_tool, tool_registry
from src.utils import async_db, project_rules_db
from src.utils.async_db import PLACEHOLDER_PROJECT_ID, read_project_place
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
    break_one_read,
)
from tests.support.project_places import projects as projects
from tests.unit.test_git_write_security import _policies

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

CHAT, FREE_CHAT = "chat-bound", "chat-free"
DEBUGGER = AgentIdentity.for_role("PlaceDebugger", "Debugger", is_human=False, capabilities=[])
STRANGER = AgentIdentity.for_role("placeGuest", "Base", is_human=True, capabilities=[])
UNREAD = {PROJECT_PLACE_UNREAD, policy.PROJECT_OWNER_UNREAD}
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
    for tool in ("execute_command", "create_mcp"):
        level = await _level(tool, _ctx(), CHAT)
        assert (level.reason, level.refused) == (PROJECT_PLACE_UNREAD, True), tool
    error = json.loads(await policy.project_error(_ctx(), CHAT) or "")
    assert error["reason"] == PROJECT_PLACE_UNREAD


async def test_not_knowing_whose_it_is_refuses_too(projects):
    """不在專案裡跑的建立工具也一樣：說不定它在開口的人自己的電腦上."""
    await bind_chat(CHAT, LISTED)
    await _hide_the_owners()
    ctx = _ctx(session_project_requester=PERSON.agent_id)
    for tool in ("execute_command", "create_mcp"):
        level = await _level(tool, ctx, CHAT)
        assert (level.reason, level.refused) == (policy.PROJECT_OWNER_UNREAD, True), tool


async def test_not_knowing_which_project_it_is_refuses_too(projects, monkeypatch):
    """這段對話綁了哪個專案讀不到：不當成沒有專案，改在個人空間跑."""
    monkeypatch.setattr(policy, "read_session_project", AsyncMock(side_effect=OSError))
    assert await policy.project_refusal(_ctx(), CHAT) == PROJECT_PLACE_UNREAD


async def test_a_database_without_its_tables_is_not_no_project(tmp_path, monkeypatch):
    """測試的替身把「沒有表」當成沒有專案；產品自己的讀法是拒絕."""
    monkeypatch.setattr(async_db, "get_db_path", lambda: tmp_path / "empty.db")
    monkeypatch.setattr(policy, "read_session_project", project_rules_db.read_session_project)
    monkeypatch.setattr(async_db, "read_project_place", read_project_place)
    assert await policy.project_refusal(_ctx(), CHAT) == PROJECT_PLACE_UNREAD
    assert await policy.project_refusal(_ctx(project_id=LISTED), None) == PROJECT_PLACE_UNREAD
    with pytest.raises(aiosqlite.OperationalError):
        await policy.session_project_id_strict(_ctx(), CHAT)


async def test_an_outside_tool_with_the_same_name_is_left_alone(projects):
    """已經裝好的 MCP 照舊：說明裡寫了它們碰不到那個資料夾."""
    await bind_chat(CHAT, LISTED)
    assert (await _level("execute_command", _ctx(), CHAT, builtin=False)).refused is False


def test_the_refusals_do_not_say_whose_computer_the_speaker_has():
    """管理員也打得開別人的專案：只說在專案主人的電腦上，不說「使用者的」."""
    said = [
        *PLACE_REFUSALS[PROJECT_ON_COMPUTER],
        mission_tools_module._not_checked_reply("t1", "BLOCKED_FOR_HUMAN"),
        subagent_tools.ON_COMPUTER_NOTE,
    ]
    assert not [text for text in said if "user's computer" in text or "使用者的電腦" in text]
    assert "owner's computer" in said[0]


def test_a_sub_agent_is_told_to_hand_back():
    reason = f"project_space_refused:{PROJECT_ON_COMPUTER}"
    message, suggestion = policy.denial_text("execute_command", "Subagent", reason)
    assert message == PLACE_REFUSALS[PROJECT_ON_COMPUTER][0]
    assert "local_files" not in suggestion
    assert "report" in suggestion or "parent" in suggestion


async def test_a_sub_agent_tool_error_says_the_same(projects):
    ctx = _ctx(subagent_run=True, **{REQUESTED_PROJECT: LISTED})
    error = json.loads(await policy.project_error(ctx, None) or "")
    assert error["reason"] == PROJECT_ON_COMPUTER
    assert "local_files" not in error["suggestion"]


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

    await bind_chat(CHAT, IN_TOUKA)
    monkeypatch.setattr(terminal, "command_scope", AsyncMock(side_effect=InterruptedError))
    with pytest.raises(InterruptedError):
        await terminal.execute_command(
            "ls", SOUL, session_id=CHAT, _ctx=_ctx(), _call_id="c", auth_level="YOLO"
        )


async def _reaches_with(
    monkeypatch: pytest.MonkeyPatch, who: AgentIdentity = SOUL, asker: str | None = None
) -> tuple[Any, list[Any]]:
    """跑一次指令；回（結果, 走到下一步時拿到的（專案編號, 專案根））."""
    used: list[Any] = []

    def owner(_who: Any, _ctx: Any, _session: Any, project_id: Any, root: Any, _at: Any) -> Any:
        used.append((project_id, root))
        raise InterruptedError

    monkeypatch.setattr(terminal, "call_owner", owner)
    ctx = _ctx(identity=who, session_project_requester=asker)
    try:
        out = await terminal.execute_command(
            "ls", who, session_id=CHAT, _ctx=ctx, _call_id="c", auth_level="YOLO"
        )
    except InterruptedError:
        out = None
    return out, used


async def _put_the_project_outside(tmp_path: Path) -> Path:
    outside = (tmp_path / "outside").resolve()
    outside.mkdir()
    async with async_db.get_async_db() as db:
        await db.execute("UPDATE projects SET root_path = ? WHERE id = ?", (str(outside), IN_TOUKA))
        await db.commit()
    return outside


async def _each_failed_read(run: Any) -> list[Any]:
    """第幾次讀取失敗各跑一次 ``run``（第一次先不失敗，數開了幾次）；回每一次的結果."""
    with pytest.MonkeyPatch.context() as patch:
        opened = break_one_read(patch, 0)
        await run(patch)
    results = []
    for which in range(1, opened[0] + 1):
        with pytest.MonkeyPatch.context() as patch:
            break_one_read(patch, which)
            results.append(await run(patch))
    return results


@pytest.mark.parametrize("asker", [None, PERSON.agent_id], ids=["system", "owner"])
@pytest.mark.parametrize("who", [SOUL, DEBUGGER], ids=lambda one: one.agent_id)
async def test_one_failed_read_does_not_move_the_command_to_the_personal_space(
    projects, tmp_path, who, asker
):
    """每次只讓一次讀取失敗：不是照樣在專案裡跑，就是說查不到，不會拿掉專案（或它的編號）去跑.

    Debugger 的專案可以在工作區外：拿不到專案根時也一定是讀取失敗。
    """
    await bind_chat(CHAT, IN_TOUKA)
    if who is DEBUGGER:
        await _put_the_project_outside(tmp_path)
    with pytest.MonkeyPatch.context() as patch:
        _out, used = await _reaches_with(patch, who, asker)
    ((project_id, root),) = used
    assert project_id == IN_TOUKA and root is not None
    results = await _each_failed_read(lambda patch: _reaches_with(patch, who, asker))
    for out, again in results:
        assert again == used or (not again and _reason(out) in UNREAD)
    assert any(not again for _out, again in results)


async def test_a_project_outside_the_workspace_still_uses_the_personal_space(projects, tmp_path):
    """對照組：位置不在工作區裡（以前就拿不到專案根）不是讀取失敗，照舊."""
    await bind_chat(CHAT, IN_TOUKA)
    await _put_the_project_outside(tmp_path)
    with pytest.MonkeyPatch.context() as patch:
        _out, used = await _reaches_with(patch)
    assert used == [(IN_TOUKA, None)]


async def test_one_failed_read_is_not_told_as_no_project(projects):
    """只看的檔案工具和 git 不會寫錯地方，但要說「稍後再試」，不能說沒有專案或找不到."""
    await bind_chat(CHAT, IN_TOUKA)
    same = {"identity": SOUL, "session_id": CHAT, "_ctx": _ctx()}

    async def files(_patch: Any) -> str:
        project_id = await policy.session_project_id(_ctx(), CHAT)  # 工具執行器照這樣填
        return str(await project_tools.project_tools("list", ".", project_id=project_id, **same))

    async def git(_patch: Any) -> str:
        return await git_tool.git("status", **same)

    async def commit(_patch: Any) -> str:
        return await git_write_tool.git_write(
            "new_branch", branch="f", auth_level="YOLO", **same
        )

    usual = {files: "No project selected", git: "no_project", commit: "no_project"}
    for run, no_project in usual.items():
        results = await _each_failed_read(run)
        told = [one for one in results if PROJECT_PLACE_UNREAD in one]
        assert told, run
        for one in set(results) - set(told):
            assert no_project not in one and "not found" not in one, one


@pytest.mark.parametrize(
    ("bound", "asker", "why"),
    [
        (LISTED, PERSON, PROJECT_ON_COMPUTER),
        (LISTED, STRANGER, policy.PROJECT_NOT_YOURS),
        (IN_TOUKA, STRANGER, policy.PROJECT_NOT_YOURS),
        (None, PERSON, "no_project"),
    ],
)
async def test_git_write_says_why_when_it_changed_after_the_approval(projects, bound, asker, why):
    """核准之後才換掉的專案不經過政策那一道：工具自己也要說對原因."""
    if bound:
        await bind_chat(CHAT, bound)
    ctx = _ctx(session_project_requester=asker.agent_id)
    out = await git_write_tool.git_write(
        "new_branch", branch="f", auth_level="YOLO", identity=SOUL, session_id=CHAT, _ctx=ctx
    )
    assert _reason(out) == why
    assert "computer" not in out or why == PROJECT_ON_COMPUTER


@pytest.mark.parametrize("asked", ELSEWHERE)
async def test_files_and_git_do_not_use_the_other_project(projects, asked):
    """對話綁的在 Touka 裡、這次請求的在電腦上：不能寫進 Touka 裡那個."""
    await bind_chat(CHAT, IN_TOUKA)
    same = {"identity": SOUL, "session_id": CHAT}
    made = projects.parent / "workspace" / "plain" / "made.txt"

    async def write(ctx: dict[str, Any]) -> Any:
        return await project_tools.project_tools(
            "write", "made.txt", project_id=IN_TOUKA, content="x", _ctx=ctx, **same
        )

    ctx = _ctx(**{REQUESTED_PROJECT: asked})
    assert _reason(await write(ctx)) == PROJECT_ON_COMPUTER
    assert not made.exists()
    assert _reason(await git_tool.git("status", _ctx=ctx, **same)) == PROJECT_ON_COMPUTER
    assert str(await write(_ctx())).startswith("Success")
    assert made.exists()


async def test_file_tools_do_not_ask_twice_about_the_same_project(projects, monkeypatch):
    """每多一次查詢，同一則回覆裡先讀再刪的順序就更容易顛倒（ADR-0363）."""
    await bind_chat(CHAT, IN_TOUKA)
    monkeypatch.setattr(
        project_tools, "project_error", AsyncMock(side_effect=AssertionError("asked twice"))
    )
    for asked in ({}, {REQUESTED_PROJECT: IN_TOUKA}):
        done = await project_tools.project_tools(
            "write", "a.txt", project_id=IN_TOUKA, content="x",
            identity=SOUL, session_id=CHAT, _ctx=_ctx(**asked),
        )
        assert str(done).startswith("Success")


async def test_file_tools_and_git_say_why_when_only_the_request_names_it(projects):
    """無痕對話沒有綁專案：不能只說「沒有專案」."""
    ctx = _ctx(**{REQUESTED_PROJECT: LISTED})
    listed = await project_tools.project_tools("list", ".", identity=SOUL, _ctx=ctx)
    seen = await git_tool.git("status", identity=SOUL, _ctx=ctx)
    assert _reason(listed) == _reason(seen) == PROJECT_ON_COMPUTER
    without = await project_tools.project_tools("list", ".", identity=SOUL, _ctx=_ctx())
    assert without == "Error: No project selected."


# --- 聊天端點：哪個專案算請求帶來的 ----------------------------------------------------


async def _requested(who: AgentIdentity, asked: str | None) -> str | None:
    ctx = PipelineContext()
    request: Any = SimpleNamespace(project_id=asked, model=SOUL.agent_id)
    await proxy_router._authorize_request_project(request, ctx, who)
    return ctx.get(REQUESTED_PROJECT)


@pytest.mark.parametrize(
    ("who", "asked", "kept"),
    [
        (PERSON, LISTED, LISTED),
        (STRANGER, LISTED, None),  # 看不到的不透露
        (PERSON, "no-such-project", None),
        (PERSON, PLACEHOLDER_PROJECT_ID, None),
        (PERSON, None, None),
    ],
)
async def test_the_chat_endpoint_notes_the_requested_project(projects, who, asked, kept):
    assert await _requested(who, asked) == kept


async def test_the_requested_project_is_not_dropped_when_a_read_fails(projects, monkeypatch):
    """無痕對話只有這一個專案編號：查不出來就丟掉的話，指令會改在個人空間跑."""
    kept = await _each_failed_read(lambda _patch: _requested(PERSON, LISTED))
    assert kept and set(kept) == {LISTED}
    with monkeypatch.context() as patch:
        patch.setattr(proxy_router, "_can_access_project", AsyncMock(side_effect=OSError))
        assert await _requested(PERSON, LISTED) == LISTED
    break_database(monkeypatch)  # 一直讀不到（不只一次）
    monkeypatch.setattr(project_rules_db, "get_async_db", async_db.get_async_db)
    assert await _requested(PERSON, LISTED) == LISTED


# --- 對話可以共用、專案不行（ADR-0377）：先問是誰的，再問在哪裡 -------------------------------


@pytest.mark.parametrize("project_id", [IN_TOUKA, *ELSEWHERE])
async def test_someone_else_only_hears_that_it_is_not_theirs(projects, project_id):
    await bind_chat(CHAT, project_id)
    ctx = _ctx(session_project_requester=STRANGER.agent_id)
    assert await policy.project_refusal(ctx, CHAT) == policy.PROJECT_NOT_YOURS
    assert (await _level("execute_command", ctx, CHAT)).reason == policy.PROJECT_NOT_YOURS
    # 不在專案裡跑的工具：那一輪本來就用不到這個專案，照舊
    assert (await _level("create_mcp", ctx, CHAT)).refused is False


@pytest.mark.parametrize("project_id", ELSEWHERE)
async def test_the_owner_hears_where_it_is(projects, project_id):
    await bind_chat(CHAT, project_id)
    ctx = _ctx(session_project_requester=PERSON.agent_id)
    assert await policy.project_refusal(ctx, CHAT) == PROJECT_ON_COMPUTER
    for tool in ("execute_command", "create_mcp"):
        assert (await _level(tool, ctx, CHAT)).reason == PROJECT_ON_COMPUTER


async def _hide_the_owners() -> None:
    """只有「專案是誰的」讀不到；在哪裡還讀得到."""
    async with async_db.get_async_db() as db:
        await db.execute("ALTER TABLE projects RENAME COLUMN owner_user_id TO owner_gone")
        await db.commit()


@pytest.fixture
async def theirs_bound(projects) -> dict[str, Any]:
    """對話中途被改綁成別人的專案；這一輪請求的是開口的人自己的、在他電腦上的那個."""
    async with async_db.get_async_db() as db:
        await db.execute(
            "INSERT INTO projects (id, name, root_path, owner_user_id, updatedAt) "
            "VALUES ('p_theirs', 'theirs', 'nowhere', ?, 1)",
            (STRANGER.agent_id,),
        )
        await db.commit()
    await bind_chat(CHAT, "p_theirs")
    return _ctx(session_project_requester=PERSON.agent_id, **{REQUESTED_PROJECT: LISTED})


async def test_someone_elses_project_does_not_hide_where_your_own_is(theirs_bound, monkeypatch):
    """不能因為綁的用不到，就當成這一輪和電腦上的專案沒有關係."""
    for tool in ("execute_command", "create_mcp", "scaffold_mcp"):
        level = await _level(tool, theirs_bound, CHAT)
        assert (level.refused, level.reason) == (True, PROJECT_ON_COMPUTER), tool
    kept = await file_verbs._where_kept("personal", {"_ctx": theirs_bound, "session_id": CHAT})
    assert kept == {"note": file_verbs.KEPT_IN_TOUKA}
    runner = AsyncMock(return_value=review_loop.ReviewOutcome("REVISING", None, "d", "note"))
    await _review(monkeypatch, runner, verification_cmd=None, **theirs_bound)
    assert runner.await_args.kwargs["on_computer"] is True


async def test_someone_elses_requested_project_is_never_described(projects):
    """陌生人帶別人的專案編號來：不管哪一次讀不到，都不會說它在誰的電腦上."""

    async def asks(_patch: Any) -> str | None:
        ctx = _ctx(session_project_requester=STRANGER.agent_id)
        ctx[REQUESTED_PROJECT] = await _requested(STRANGER, LISTED)
        return await policy.project_refusal(ctx, None)

    assert await asks(None) is None
    results = await _each_failed_read(asks)
    assert results and set(results) <= {None, policy.PROJECT_OWNER_UNREAD}
    kept = _ctx(session_project_requester=STRANGER.agent_id, **{REQUESTED_PROJECT: LISTED})
    assert await policy.project_refusal(kept, None) is None


async def test_a_project_bound_while_it_is_checked_is_not_described(projects, monkeypatch):
    """讀完綁定才被綁上別人的專案：這一次說沒有，下一次說不是他的，不會說它在哪裡."""
    read, asked = policy.read_session_project, []

    async def then_bound(session_id: str) -> str | None:
        asked.append(await read(session_id))
        await bind_chat(CHAT, LISTED)
        return asked[-1]

    monkeypatch.setattr(policy, "read_session_project", then_bound)
    ctx = _ctx(session_project_requester=STRANGER.agent_id)
    assert await policy.project_refusal(ctx, CHAT) in {None, policy.PROJECT_NOT_YOURS}
    assert await policy.project_refusal(ctx, CHAT) == policy.PROJECT_NOT_YOURS
    assert asked[0] is None


async def test_a_sub_agent_hears_the_right_note_for_each_reason(projects):
    await bind_chat(CHAT, LISTED)
    theirs = await _scope(_ctx(session_id=CHAT, session_project_requester=STRANGER.agent_id))
    prompt = subagent_tools._subagent_user_prompt("x", theirs)
    assert subagent_tools.NO_PROJECT_NOTE in prompt
    assert subagent_tools.ON_COMPUTER_NOTE not in prompt
    await _hide_the_owners()
    unread = await _scope(_ctx(session_id=CHAT, session_project_requester=PERSON.agent_id))
    assert unread.elsewhere == policy.PROJECT_OWNER_UNREAD and unread.read_only
    prompt = subagent_tools._subagent_user_prompt("x", unread)
    assert subagent_tools.PLACE_UNREAD_NOTE in prompt


@pytest.mark.parametrize("reason", sorted({policy.PROJECT_NOT_YOURS, *UNREAD, PROJECT_ON_COMPUTER}))
def test_every_reason_tells_a_sub_agent_to_hand_back(reason):
    _message, suggestion = policy.denial_text(
        "execute_command", "Subagent", f"project_space_refused:{reason}"
    )
    assert "tell the user" not in suggestion.lower()
    assert "approv" not in suggestion.lower()  # 這幾種核准了也沒有用
    assert "report" in suggestion


async def test_a_review_does_not_run_when_the_owner_is_unknown(projects, monkeypatch):
    """沒有驗證指令也一樣：讀不到是誰的，也就不知道成果在不在電腦上."""
    await bind_chat(CHAT, LISTED)
    await _hide_the_owners()
    runner = AsyncMock()
    ctx = {"session_project_requester": PERSON.agent_id}
    out = await _review(monkeypatch, runner, verification_cmd=None, **ctx)
    assert _reason(out) == policy.PROJECT_OWNER_UNREAD
    runner.assert_not_awaited()


# --- 看板的互審 ----------------------------------------------------------------


async def _review(
    monkeypatch: pytest.MonkeyPatch,
    runner: AsyncMock,
    verification_cmd: str | None = "pytest",
    **more: Any,
) -> str:
    monkeypatch.setattr(review_loop, "run_review_round", runner)
    task = SimpleNamespace(id="t1", status="DOING", verification_cmd=verification_cmd)
    mission = SimpleNamespace(tasks=[task], goal="g", mission_id="m")
    manager = MagicMock(get_current_mission=AsyncMock(return_value=mission))
    ctx = _ctx(**more)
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


@pytest.mark.parametrize("command", ["pytest", None])
async def test_a_review_does_not_run_when_the_place_is_unknown(projects, monkeypatch, command):
    await bind_chat(CHAT, IN_TOUKA)
    break_database(monkeypatch)
    runner = AsyncMock()
    out = await _review(monkeypatch, runner, verification_cmd=command)
    assert _reason(out) == PROJECT_PLACE_UNREAD
    runner.assert_not_awaited()


async def test_a_review_with_one_failed_read_does_not_run_elsewhere(projects):
    await bind_chat(CHAT, IN_TOUKA)
    done = review_loop.ReviewOutcome("REVISING", None, "d", "note")
    with pytest.MonkeyPatch.context() as patch:
        opened = break_one_read(patch, 0)
        await _review(patch, AsyncMock(return_value=done))
    for which in range(1, opened[0] + 1):
        runner = AsyncMock(return_value=done)
        with pytest.MonkeyPatch.context() as patch:
            break_one_read(patch, which)
            out = await _review(patch, runner)
        if runner.await_args is None:
            assert _reason(out) == PROJECT_PLACE_UNREAD, which
        else:
            assert runner.await_args.kwargs["project_root"] is not None, which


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


def _sub_ctx(base: dict[str, Any], scope: subagent_tools.SubagentScope) -> PipelineContext:
    ctx = PipelineContext(**base)
    ctx["identity"] = SUB
    ctx["session_id"] = None  # 子代理沒有自己的對話
    subagent_tools._mark_subagent_run(ctx, base, "x", scope)
    return ctx


@pytest.mark.parametrize("asked", [None, LISTED, IN_TOUKA])
async def test_a_sub_agents_tools_say_where_the_project_is(projects, asked):
    """提示說在電腦上，工具卻說沒有專案的話，它會照工具說的回報."""
    await bind_chat(CHAT, LISTED)
    base = _ctx(session_id=CHAT, **{REQUESTED_PROJECT: asked})
    ctx = _sub_ctx(base, await _scope(base))
    assert ctx.get("project_id") is None
    assert await policy.project_refusal(ctx, None) == PROJECT_ON_COMPUTER
    assert base[REQUESTED_PROJECT] == asked  # 主代理那一份不動


@pytest.mark.parametrize("which", ["place", "owner"])
async def test_a_sub_agents_tools_say_it_could_not_be_checked(projects, which):
    """派出那一刻讀不到：之後讀得到了，工具說的也要和提示一樣，不說沒有專案."""
    await bind_chat(CHAT, IN_TOUKA)
    base = _ctx(session_id=CHAT, session_project_requester=PERSON.agent_id)
    if which == "place":
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(policy, "usable_project", AsyncMock(return_value=IN_TOUKA))
            break_database(patch)
            scope = await _scope(base)
    else:
        await _hide_the_owners()
        scope = await _scope(base)
    why = PROJECT_PLACE_UNREAD if which == "place" else policy.PROJECT_OWNER_UNREAD
    assert scope.elsewhere == why
    ctx = _sub_ctx(base, scope)
    same = {"identity": SUB, "session_id": None, "_ctx": ctx}
    assert _reason(await project_tools.project_tools("list", ".", project_id=None, **same)) == why
    assert _reason(await git_tool.git("status", **same)) == why


async def test_a_sub_agent_of_someone_elses_project_has_no_project(projects):
    """別人的專案對子代理就是沒有（ADR-0377）."""
    await bind_chat(CHAT, LISTED)
    base = _ctx(session_id=CHAT, session_project_requester=STRANGER.agent_id)
    ctx = _sub_ctx(base, await _scope(base))
    assert await policy.project_refusal(ctx, None) is None


async def test_a_sub_agent_of_a_usual_project_keeps_it(projects):
    await bind_chat(CHAT, IN_TOUKA)
    base = _ctx(session_id=CHAT)
    ctx = _sub_ctx(base, await _scope(base))
    assert (ctx.get("project_id"), ctx.get(REQUESTED_PROJECT)) == (IN_TOUKA, None)
    assert await policy.project_refusal(ctx, None) is None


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
    assert (scope.has_project, scope.read_only) == (False, True)
    assert (scope.elsewhere, scope.project_id) == (PROJECT_ON_COMPUTER, None)


async def test_a_sub_agent_is_not_told_there_is_no_project_when_it_cannot_be_read(
    projects, monkeypatch
):
    await bind_chat(CHAT, IN_TOUKA)
    break_database(monkeypatch)
    scope = await _scope(_ctx(session_id=CHAT))
    prompt = subagent_tools._subagent_user_prompt("x", scope)
    assert scope.read_only and subagent_tools.PLACE_UNREAD_NOTE in prompt
    assert subagent_tools.NO_PROJECT_NOTE not in prompt


async def test_a_sub_agent_hears_why_when_only_one_read_fails(projects):
    await bind_chat(CHAT, IN_TOUKA)

    async def prompt(_patch: Any) -> tuple[bool, str]:
        scope = await _scope(_ctx(session_id=CHAT))
        return scope.has_project, subagent_tools._subagent_user_prompt("x", scope)

    results = await _each_failed_read(prompt)
    assert not all(has_project for has_project, _text in results)
    for has_project, text in results:
        assert has_project is (subagent_tools.PLACE_UNREAD_NOTE not in text)


async def test_a_debugger_keeps_the_usual_note_for_a_project_outside(projects, tmp_path):
    """派它的是 Debugger 也一樣：子代理自己碰不到工作區外，不是讀取失敗，再試也不會好."""
    await bind_chat(CHAT, IN_TOUKA)
    await _put_the_project_outside(tmp_path)
    scope = await _scope(_ctx(session_id=CHAT, identity=DEBUGGER))
    assert (scope.elsewhere, scope.has_project) == (None, False)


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
