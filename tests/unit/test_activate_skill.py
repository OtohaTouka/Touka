"""activate_skill 工具測試 (ADR-0066 Phase 3，Pull 模式).

驗證 Agent 呼叫 activate_skill 後，技能寫入 session.active_skills，同一輪就拿到說明、位置與附檔
清單（ADR-0389）；含技能存在性檢查、RBAC、去重。仿 connect_mcp_server 範式。
"""

from __future__ import annotations

import asyncio
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.session_persistence import (
    FailedResult,
    SavedResult,
    SessionChanges,
    UnknownResult,
)
from src.services.resource_manager import resource_manager
from src.services.skill_files import (
    MAX_REPLY_CHARS,
    TURN_SKILLS_KEY,
    TurnSkills,
    forget_given_skills,
    open_skill_folders,
)
from src.services.skill_service import skill_service
from src.tools import subagent_tools
from src.tools.builtin import system
from src.tools.builtin.system import activate_skill
from src.utils import async_db
from src.utils.async_db import SessionSnapshot, session_service
from src.utils.history_manager import TreeMessageManager
from src.utils.tool_result_cap import MAX_TOOL_RESULT_CHARS, cap_tool_result

from tests.support.session_db import empty_session_db as empty_session_db
from tests.unit.test_approval_context import _layer_ctx, _layer_request

_IDENTITY = AgentIdentity.for_role(agent_id="TestAgent", role="Owner")


def _session(active_skills=None):
    # ADR-0245 修補：session 綁定須等於執行中的 agent（executor 注入的 agent_id）。
    return {
        "title": "t",
        "messages": [],
        "active_skills": active_skills or [],
        "agent_id": "TestAgent",
    }


@pytest.mark.asyncio
@patch("src.tools.builtin.system.session_service")
@patch("src.tools.builtin.system.permission_service")
@patch("src.tools.builtin.system.skill_service")
async def test_activate_skill_success(mock_skill, mock_perm, mock_session):
    """合法 skill_id + 有權限 → 寫入 session.active_skills、回 Success。"""
    mock_skill.get_skill.return_value = {"id": "biz", "system_prompt": "x"}
    mock_perm.can_use_skill.return_value = True
    mock_session.read_persistence_snapshot = AsyncMock(
        return_value=SessionSnapshot(_session(), "rev")
    )
    mock_session.conditional_save_session = AsyncMock(
        return_value=SavedResult(status="saved", representation="full", revision="next")
    )

    result = await activate_skill("biz", session_id="s1", identity=_IDENTITY, agent_id="TestAgent")
    assert "Success" in result
    mock_session.conditional_save_session.assert_awaited_once()
    assert mock_session.conditional_save_session.await_args.args[:2] == ("s1", "rev")


@pytest.mark.asyncio
@patch("src.tools.builtin.system.session_service")
@patch("src.tools.builtin.system.permission_service")
@patch("src.tools.builtin.system.skill_service")
async def test_activate_skill_not_found(mock_skill, mock_perm, mock_session):
    """skill 不存在 → Error，不寫 session。"""
    mock_skill.get_skill.return_value = None
    mock_session.conditional_save_session = AsyncMock()

    result = await activate_skill("ghost", session_id="s1", identity=_IDENTITY)
    assert "Error" in result
    mock_session.conditional_save_session.assert_not_awaited()


@pytest.mark.asyncio
@patch("src.tools.builtin.system.session_service")
@patch("src.tools.builtin.system.permission_service")
@patch("src.tools.builtin.system.skill_service")
async def test_activate_skill_rbac_denied(mock_skill, mock_perm, mock_session):
    """RBAC 拒絕（can_use_skill False）→ Error，不寫 session。"""
    mock_skill.get_skill.return_value = {"id": "biz", "system_prompt": "x"}
    mock_perm.can_use_skill.return_value = False
    mock_session.conditional_save_session = AsyncMock()

    result = await activate_skill("biz", session_id="s1", identity=_IDENTITY)
    assert "Error" in result or "not authorized" in result
    mock_session.conditional_save_session.assert_not_awaited()


@pytest.mark.asyncio
@patch("src.tools.builtin.system.session_service")
@patch("src.tools.builtin.system.permission_service")
@patch("src.tools.builtin.system.skill_service")
async def test_activate_skill_already_active(mock_skill, mock_perm, mock_session):
    """已 active → 不重複 append、不再次保存。"""
    mock_skill.get_skill.return_value = {"id": "biz", "system_prompt": "x"}
    mock_perm.can_use_skill.return_value = True
    mock_session.read_persistence_snapshot = AsyncMock(
        return_value=SessionSnapshot(_session(["biz"]), "rev")
    )
    mock_session.conditional_save_session = AsyncMock()

    result = await activate_skill("biz", session_id="s1", identity=_IDENTITY, agent_id="TestAgent")
    assert "already active" in result.lower()
    mock_session.conditional_save_session.assert_not_awaited()


@pytest.mark.asyncio
@patch("src.tools.builtin.system.session_service")
@patch("src.tools.builtin.system.permission_service")
@patch("src.tools.builtin.system.skill_service")
async def test_activate_skill_no_session_id(mock_skill, mock_perm, mock_session):
    """無 session_id → Error。"""
    result = await activate_skill("biz", identity=_IDENTITY)
    assert "Error" in result


@pytest.mark.asyncio
@patch("src.tools.builtin.system.session_service")
@patch("src.tools.builtin.system.permission_service")
@patch("src.tools.builtin.system.skill_service")
async def test_activate_skill_save_contains_skill(mock_skill, mock_perm, mock_session):
    """條件保存的 active_skills 同時包含既有與新啟用的 skill。"""
    mock_skill.get_skill.return_value = {"id": "biz", "system_prompt": "x"}
    mock_perm.can_use_skill.return_value = True
    mock_session.read_persistence_snapshot = AsyncMock(
        return_value=SessionSnapshot(_session(["existing"]), "rev")
    )
    mock_session.conditional_save_session = AsyncMock(
        return_value=SavedResult(status="saved", representation="full", revision="next")
    )

    await activate_skill("biz", session_id="s1", identity=_IDENTITY, agent_id="TestAgent")
    args = mock_session.conditional_save_session.await_args.args
    assert args[:2] == ("s1", "rev")
    assert "biz" in args[2].active_skills
    assert "existing" in args[2].active_skills
    assert args[3] == _IDENTITY


# ── connect_mcp_server：同一套規則 ────────────────────────────────────────────


@pytest.fixture
def chat(monkeypatch):
    """設定裡有一台開、一台關；回 (對話, 存檔的替身)."""
    servers = {"on": {"command": "x"}, "off": {"command": "x", "enabled": False}}
    monkeypatch.setattr(system.config_utils, "config_exists", lambda _name: True)
    monkeypatch.setattr(
        system.config_utils, "read_config_json", lambda _name: {"mcpServers": servers}
    )
    row = {**_session(), "active_mcp_servers": ["first"]}
    save = AsyncMock(
        return_value=SavedResult(status="saved", representation="full", revision="next")
    )
    monkeypatch.setattr(
        system.session_service, "read_persistence_snapshot",
        AsyncMock(return_value=SessionSnapshot(row, "rev")),
    )
    monkeypatch.setattr(system.session_service, "conditional_save_session", save)
    return row, save


async def _connect(server_id: str, **extra) -> str:
    context = {"session_id": "s1", "identity": _IDENTITY, "agent_id": "TestAgent", **extra}
    return await system.connect_mcp_server(server_id, **context)


@pytest.mark.parametrize(
    ("bound", "agent", "may"),
    [("A", "A", True), ("ToukaSoulA", "A", True), ("B", "A", False), (None, "A", False),
     ("A", None, False), (None, None, False)],
)
def test_only_the_soul_the_chat_belongs_to_may_write_it(bound, agent, may):
    """兩邊都不知道是誰時也不行（ADR-0245）."""
    identity = AgentIdentity.for_role(agent, "Owner") if agent else None
    assert system.may_write_session({"agent_id": bound}, identity) is may


async def test_connecting_a_server_adds_it_to_this_chat(chat):
    _row, save = chat
    assert (await _connect("on")).startswith("Success")
    [changes] = [arg for arg in save.await_args.args if isinstance(arg, SessionChanges)]
    assert changes.active_mcp_servers == ["first", "on"]
    assert changes.model_fields_set == {"active_mcp_servers"}


@pytest.mark.parametrize(
    ("server_id", "extra", "said"),
    [
        ("off", {}, "disabled"),
        ("nope", {}, "not found"),
        ("first", {}, "not found"),
        ("on", {"session_id": None}, "No session_id"),
        ("on", {"identity": AgentIdentity.for_role("Someone", "Owner")}, "not bound to you"),
    ],
)
async def test_what_cannot_be_connected_changes_nothing(chat, server_id, extra, said):
    _row, save = chat
    assert said in await _connect(server_id, **extra)
    save.assert_not_awaited()


async def test_connecting_twice_saves_once(chat):
    row, save = chat
    row["active_mcp_servers"].append("on")
    assert "already connected" in await _connect("on")
    save.assert_not_awaited()


async def test_a_connection_that_was_not_saved_is_not_a_success(chat):
    _row, save = chat
    save.side_effect = OSError("db at D drive")
    result = await _connect("on")
    assert "Success" not in result
    assert "drive" not in result


# ── agent_control：換模型 ─────────────────────────────────────────────────────


async def test_switching_the_model_changes_only_my_own(monkeypatch):
    switched = []
    monkeypatch.setattr(system, "get_active_brain", lambda _who: "old-model")
    monkeypatch.setattr(system, "set_active_brain", lambda who, to: switched.append((who, to)))

    result = await system.agent_control("switch_brain", _IDENTITY, target_model="new-model")

    assert "from old-model to new-model" in result
    assert switched == [(_IDENTITY, "new-model")]


@pytest.mark.parametrize(
    ("action", "target"), [("switch_brain", None), ("switch_brain", "ToukaSoul"), ("reboot", "x")]
)
async def test_a_switch_that_makes_no_sense_is_refused(monkeypatch, action, target):
    monkeypatch.setattr(
        system, "set_active_brain", lambda *_args: pytest.fail("不該換模型")
    )
    assert (await system.agent_control(action, _IDENTITY, target_model=target)).startswith("Error")


# ── 開了就能用：同一輪拿到說明、位置與附檔清單（ADR-0389）──────────────────────

BOB = AgentIdentity.for_role("TestAgent", "Owner", is_human=False)
HOW = "Use references/a.md first, then run the script."
ALREADY_TOLD = "already above"


@pytest.fixture
def skills(tmp_path, monkeypatch):
    """真的技能資料夾；``drawing`` 帶附檔，``mcp`` 帶 MCP 伺服器，``sys`` 是系統技能."""
    root = tmp_path / "config" / "skills"

    def write(path, text):
        resource_manager.write_file_text(root / path, text, make_parents=True)

    for sid in ("one", "two", "three", "drawing", "mcp"):
        write(f"{sid}/SKILL.md", f"---\nname: {sid}\ndescription: d\n---\n{sid.upper()} {HOW}")
    write("drawing/references/a.md", "A")
    write("drawing/scripts/b.py", "B")
    write("mcp/.mcp.json", '{"secret-server <b>": {"command": "x"}}')
    write("sys/SKILL.md", "---\nname: sys\nis_system: true\n---\nSYSTEM-BODY")
    skill_service._skills_dir = root
    skill_service.config_path = str(root)
    skill_service.load_config()
    monkeypatch.setattr(system.permission_service, "can_use_skill", lambda *_args: True)
    yield root
    skill_service.reset_for_test()


@pytest.fixture
async def talk(skills, empty_session_db):
    """真的對話資料庫裡、綁在這個靈魂的一段對話."""
    await session_service.upsert_session(
        "s1", "t", TreeMessageManager.create_empty_tree(), identity=BOB
    )
    return "s1"


def _turn(place="executor", in_prompt=(), mcp=()):
    return {TURN_SKILLS_KEY: TurnSkills(place, tuple(in_prompt), frozenset(mcp))}


async def _open(skill_id, ctx=None):
    context = {"session_id": "s1", "identity": BOB, "agent_id": BOB.agent_id, "_ctx": ctx}
    return await activate_skill(skill_id, **context)


async def _open_skills():
    return (await session_service.get_session_by_id("s1"))["active_skills"]


async def test_the_same_turn_gets_the_instructions_the_place_and_the_files(skills, talk):
    result = await _open("drawing", _turn())
    assert result.startswith("Success: Skill 'drawing' activated.")
    at_place = result.index(f"drawing: {skills / 'drawing'}\n- references/a.md\n- scripts/b.py\n")
    assert at_place < result.index(f"DRAWING {HOW}")
    assert "next turn" not in result
    assert await _open_skills() == ["drawing"]


async def test_a_skill_opened_in_this_turn_can_be_read_at_once(skills, talk):
    """告訴靈魂位置的當下就記下來，讀那裡的檔不送審（ADR-0394）；換成摘要之後還算."""
    ctx = _turn(in_prompt=["two"])
    for name in ("one", "two", "sys", "mcp"):  # 沒有附檔的、系統技能（``mcp`` 只有隱藏的設定檔）
        await _open(name, ctx)
    assert open_skill_folders(ctx) == ()
    await _open("drawing", ctx)
    told = ((skills / "drawing").as_posix(),)
    assert open_skill_folders(ctx) == told
    forget_given_skills(ctx)
    assert open_skill_folders(ctx) == told
    await _open("drawing", ctx)
    assert open_skill_folders(ctx) == told


async def test_two_skills_opened_in_a_row_can_both_be_read(skills, talk):
    """後開的不蓋掉先開的（ADR-0394）."""
    resource_manager.write_file_text(skills / "two" / "a.md", "A")
    ctx = _turn()
    for name in ("drawing", "two"):
        await _open(name, ctx)
    told = {(skills / name).as_posix() for name in ("drawing", "two")}
    assert set(open_skill_folders(ctx)) == told


async def test_a_long_skill_opened_later_does_not_replace_the_first(skills, talk):
    """先開有附檔的、再開說明很長的：兩個位置都還記著（ADR-0394）."""
    text = "---\nname: one\ndescription: d\n---\n" + "x" * 60_000
    resource_manager.write_file_text(skills / "one" / "SKILL.md", text)
    ctx = _turn()
    await _open("drawing", ctx)
    assert "Read the rest of SKILL.md in" in await _open("one", ctx)
    told = {(skills / name).as_posix() for name in ("drawing", "one")}
    assert set(open_skill_folders(ctx)) == told


@pytest.mark.parametrize(("place", "recorded"), [("executor", True), ("nowhere", False)])
async def test_a_skill_it_is_sent_back_to_can_be_read_too(skills, talk, place, recorded):
    """說明太長、叫它回去讀 ``SKILL.md`` 時也說了位置：沒有附檔的這時也算（ADR-0394）."""
    text = "---\nname: one\ndescription: d\n---\n" + "x" * 60_000
    resource_manager.write_file_text(skills / "one" / "SKILL.md", text)
    ctx = _turn(place=place)
    folder = skills / "one"
    assert (f"Read the rest of SKILL.md in {folder}." in await _open("one", ctx)) is recorded
    assert open_skill_folders(ctx) == ((folder.as_posix(),) if recorded else ())


async def test_when_it_cannot_open_them_no_folder_is_recorded(talk):
    ctx = _turn(place="nowhere")
    assert "nothing you have this turn can open them" in await _open("drawing", ctx)
    assert open_skill_folders(ctx) == ()


async def test_a_skill_without_files_brings_only_its_instructions(talk):
    result = await _open("one", _turn())
    assert f"ONE {HOW}" in result
    assert "skill_files" not in result


@pytest.mark.parametrize("ctx", [None, {}, {TURN_SKILLS_KEY: None}])
async def test_without_a_record_of_the_turn_no_place_is_given(skills, talk, ctx):
    result = await _open("drawing", ctx)
    assert f"DRAWING {HOW}" in result
    assert "drawing comes with 2 files" in result
    assert str(skills) not in result


async def test_opening_it_again_in_the_turn_does_not_pay_twice(talk):
    ctx = _turn()
    assert HOW in await _open("one", ctx)
    again = await _open("one", ctx)
    assert "already active" in again
    assert ALREADY_TOLD in again
    assert HOW not in again


async def test_a_skill_the_user_ticked_is_only_remembered(talk):
    """輸入列勾的已經在系統提示裡：記進對話，不再給一份."""
    result = await _open("one", _turn(in_prompt=["one"]))
    assert result.startswith("Success")
    assert ALREADY_TOLD in result
    assert HOW not in result
    assert await _open_skills() == ["one"]


async def test_a_skill_opened_elsewhere_still_brings_its_instructions(talk, monkeypatch):
    """別的分頁剛開：對話裡有，這一輪的提示裡沒有。給全文，不重存."""
    await _open("one", _turn())
    save = AsyncMock()
    monkeypatch.setattr(session_service, "conditional_save_session", save)
    result = await _open("one", _turn())
    assert "already active" in result
    assert HOW in result
    save.assert_not_awaited()


async def test_two_calls_at_once_for_one_skill_give_one_copy(talk):
    ctx = _turn()
    results = await asyncio.gather(_open("drawing", ctx), _open("drawing", ctx))
    assert sorted(HOW in result for result in results) == [False, True]
    assert await _open_skills() == ["drawing"]


async def test_three_skills_in_one_reply_are_all_opened(talk):
    """三個工具同時跑，都從同一版讀起：撞到的重讀再存."""
    ctx = _turn()
    names = ["one", "two", "three"]
    results = await asyncio.gather(*(_open(name, ctx) for name in names))
    for name, result in zip(names, results, strict=True):
        assert f"{name.upper()} {HOW}" in result
    assert sorted(await _open_skills()) == sorted(names)


async def test_many_skills_in_one_reply_are_all_opened(talk, skills):
    """比重試的次數多：同一段對話的排隊存，不會自己人撞自己人."""
    names = [f"n{number}" for number in range(8)]
    for name in names:
        text = f"---\nname: {name}\ndescription: d\n---\n{name.upper()} {HOW}"
        resource_manager.write_file_text(skills / name / "SKILL.md", text, make_parents=True)
    skill_service.load_config()
    ctx = _turn()
    results = await asyncio.gather(*(_open(name, ctx) for name in names))
    for name, result in zip(names, results, strict=True):
        assert f"{name.upper()} {HOW}" in result
    assert sorted(await _open_skills()) == names


async def _retitle(title):
    """別人先存了一次：這段對話的版本變了."""
    async with async_db.get_async_db() as db:
        await db.execute("UPDATE user_sessions SET title = ? WHERE id = 's1'", (title,))
        await db.commit()


@pytest.fixture
def moved_after_every_read(monkeypatch):
    """每次讀完就有人先存了；回讀了幾次。``rows`` 是第幾次讀要換掉的欄位."""
    real = session_service.read_persistence_snapshot
    seen = SimpleNamespace(reads=0, rows={})

    async def read(session_id, identity):
        snapshot = await real(session_id, identity)
        seen.reads += 1
        await _retitle(f"t{seen.reads}")
        row = {**snapshot.session, **seen.rows.get(seen.reads, {})}
        return SessionSnapshot(row, snapshot.revision)

    monkeypatch.setattr(session_service, "read_persistence_snapshot", read)
    return seen


async def test_it_gives_up_after_five_tries_and_gives_nothing(talk, moved_after_every_read):
    ctx = _turn()
    result = await _open("one", ctx)
    assert "SESSION_SAVE_FAILED" in result
    assert HOW not in result
    assert moved_after_every_read.reads == 5
    assert ctx[TURN_SKILLS_KEY].first_time("one")  # 沒開成就沒給過


async def test_each_try_checks_again_whose_chat_it_is(talk, moved_after_every_read):
    """第一次讀完之後對話換了靈魂：重試時要再查，不能照第一次的答案寫."""
    moved_after_every_read.rows[2] = {"agent_id": "SomeoneElse"}
    result = await _open("one", _turn())
    assert "not bound to you" in result
    assert HOW not in result
    assert moved_after_every_read.reads == 2


@pytest.mark.parametrize(
    ("kind", "code"),
    [
        (FailedResult, ErrorCode.SESSION_OLD_HOME_READ_ONLY),
        (FailedResult, ErrorCode.AUTH_PERMISSION_DENIED),
        (UnknownResult, ErrorCode.SESSION_SAVE_FAILED),
    ],
    ids=["old-home", "no-permission", "unknown"],
)
async def test_only_a_version_that_moved_is_tried_again(talk, monkeypatch, kind, code):
    status = "failed" if kind is FailedResult else "unknown"
    refused = kind(status=status, error_code=ToukaException(code).error_id)
    save = AsyncMock(return_value=refused)
    monkeypatch.setattr(session_service, "conditional_save_session", save)
    result = await _open("one", _turn())
    assert "SESSION_SAVE_FAILED" in result
    assert HOW not in result
    save.assert_awaited_once()


async def test_a_long_skill_is_cut_from_the_end_and_says_so(skills, talk):
    body = "START " + "x" * 60_000 + " END"
    text = f"---\nname: one\ndescription: d\n---\n{body}"
    resource_manager.write_file_text(skills / "one" / "SKILL.md", text)
    resource_manager.write_file_text(skills / "one" / "a.md", "A")
    result = await _open("one", _turn())
    with_time = f"{result}\n\n[time]"
    assert len(result) <= MAX_REPLY_CHARS < MAX_TOOL_RESULT_CHARS
    assert cap_tool_result(with_time) == with_time  # 不會再被共用的上限砍掉中間
    assert "- a.md\n" in result
    assert "START x" in result
    assert " END" not in result
    said = result[-500:]
    assert f"{len(body):,} characters" in said
    assert result.count("x" * 100) * 100 > 37_000
    assert f"SKILL.md in {skills / 'one'}." in said
    nowhere = await _open("one", _turn("nowhere"))
    assert f"{len(body):,} characters" in nowhere[-500:]
    assert str(skills) not in nowhere


async def test_a_cut_skill_opened_again_is_not_called_complete(skills, talk):
    text = "---\nname: one\ndescription: d\n---\n" + "x" * 60_000
    resource_manager.write_file_text(skills / "one" / "SKILL.md", text)
    ctx = _turn()
    await _open("one", ctx)
    again = await _open("one", ctx)
    assert ALREADY_TOLD in again
    assert "full" not in again


async def test_a_long_skill_whose_files_cannot_be_listed_is_still_cut(skills, talk, monkeypatch):
    def broken(*_args, **_kwargs):
        raise OSError(13, "db at D drive")

    text = "---\nname: one\ndescription: d\n---\nSTART " + "x" * 60_000
    resource_manager.write_file_text(skills / "one" / "SKILL.md", text)
    monkeypatch.setattr(resource_manager, "tree_entries", broken)
    result = await _open("one", _turn())
    assert "START x" in result
    assert len(result) <= MAX_REPLY_CHARS
    assert "could not be listed this time" in result
    assert "All of it is in your system prompt from the next turn" in result[-500:]
    assert str(skills) not in result


async def test_the_cut_says_how_much_was_given(skills, talk):
    body = "".join(chr(0x4E00 + n % 5000) for n in range(50_000))
    text = f"---\nname: one\ndescription: d\n---\n{body}"
    resource_manager.write_file_text(skills / "one" / "SKILL.md", text)
    result = await _open("one", _turn())
    given = int(re.search(r"only the first ([\d,]+)", result)[1].replace(",", ""))
    assert body[:given] in result
    assert body[: given + 1] not in result


MCP_SERVER = "secret-server <b>"


async def test_a_skill_with_mcp_tools_says_when_they_come(talk):
    result = await _open("mcp", _turn(mcp=["another"]))
    assert "MCP tools that are not in your tool list yet" in result
    assert "can only be listed from your next turn. If they are still missing" in result
    assert "secret-server" not in result
    assert "MCP tools" not in await _open("one", _turn())


async def test_mcp_tools_that_are_already_listed_are_not_put_off(talk, monkeypatch):
    """伺服器早就連著（平常就是這樣）：工具這一輪已經在清單裡，說要等下一輪會讓靈魂停下來."""
    schema = {
        "type": "function", "server": MCP_SERVER, "tool": "make",
        "function": {"name": "srv__make", "description": "x", "parameters": {}},
    }
    manager = SimpleNamespace(get_all_tools=AsyncMock(return_value=[schema]), registry=None)
    for tools, put_off in (([schema], False), ([], True)):
        manager.get_all_tools.return_value = tools
        ctx = _layer_ctx(resumable_stream=True, protocol_manager=manager)
        request = await _layer_request(["execute_command"], ctx)
        listed = {tool["function"]["name"] for tool in request.tools}
        assert ("srv__make" in listed) is not put_off
        assert ("next turn" in await _open("mcp", ctx)) is put_off


@pytest.mark.parametrize(("listed", "says"), [(["a"], True), (["a", "b"], False)])
async def test_a_skill_with_two_mcp_servers_waits_for_both(talk, skills, listed, says):
    text = '{"a": {"command": "x"}, "b": {"command": "x"}}'
    resource_manager.write_file_text(skills / "mcp" / ".mcp.json", text)
    skill_service.load_config()
    assert ("next turn" in await _open("mcp", _turn(mcp=listed))) is says


async def test_a_system_skill_keeps_its_old_answer(talk):
    result = await _open("sys", _turn())
    assert result.startswith("Success")
    assert "next turn" in result
    assert "SYSTEM-BODY" not in result
    assert await _open_skills() == ["sys"]


async def test_a_failed_look_at_the_files_keeps_the_instructions(talk, monkeypatch):
    def broken(*_args, **_kwargs):
        raise OSError(13, "db at D drive")

    monkeypatch.setattr(resource_manager, "tree_entries", broken)
    result = await _open("drawing", _turn())
    assert f"DRAWING {HOW}" in result
    assert "could not be listed this time" in result
    assert "drive" not in result


async def test_two_pulses_of_one_heartbeat_each_get_the_instructions(talk):
    """心跳好幾個脈衝共用一份 ``ctx``，每個脈衝只跑 ``ToolLayer``：第二個提示裡沒有說明，要再給."""
    ctx = _layer_ctx(heartbeat_run=True, is_toukasoul=True)
    for _pulse in range(2):
        await _layer_request(["execute_command"], ctx)
        assert HOW in await _open("one", ctx)
        assert HOW not in await _open("one", ctx)
    assert await _open_skills() == ["one"]


@pytest.mark.parametrize("assembled", [False, True], ids=["running", "assembling"])
async def test_a_helper_agent_does_not_touch_its_parents_record(talk, assembled):
    """組裝那份 ``ctx`` 會跑 ``ToolLayer``，真的在跑的那份不會：兩份都從父代理複製."""
    parent = _layer_ctx(resumable_stream=True)
    await _layer_request(["execute_command"], parent)
    await _open("one", parent)
    child = subagent_tools._derive_context(parent)
    subagent_tools._mark_subagent_run(child, parent, "goal", subagent_tools._NO_SCOPE)
    if assembled:
        child["active_skills"] = []
        await _layer_request(["execute_command"], child)
    forget_given_skills(child)  # 子代理自己整理成摘要時做的事
    assert HOW not in await _open("one", parent)


async def test_a_helper_agent_does_not_get_its_parents_folders(talk):
    """派出去的那一份是空的；子代理本來就照舊送審，這裡只是不多帶."""
    parent = _layer_ctx(resumable_stream=True)
    await _layer_request(["execute_command"], parent)
    parent[TURN_SKILLS_KEY].place = "executor"
    await _open("drawing", parent)
    assert open_skill_folders(parent)
    child = subagent_tools._derive_context(parent)
    subagent_tools._mark_subagent_run(child, parent, "goal", subagent_tools._NO_SCOPE)
    assert open_skill_folders(child) == ()


async def test_after_a_summary_it_can_be_read_again(talk):
    ctx = _turn(in_prompt=["two"])
    await _open("one", ctx)
    await _open("two", ctx)
    forget_given_skills(ctx)
    assert HOW in await _open("one", ctx)
    assert HOW not in await _open("two", ctx)  # 系統提示沒有被摘要換掉
    forget_given_skills({})  # 沒有記錄就什麼都不做
