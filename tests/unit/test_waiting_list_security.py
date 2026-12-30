"""「等你回來」清單（D4a-1、D4b，ADR-0374）：你離開之後被擋下的動作記一列，只有對話主人看得到、清得掉.

清單只記錄，不改任何判斷：每條都同時核對工具沒有跑、模型看到的拒絕和沒有清單時一樣。降級靠把
這一輪時鐘的最後一次操作往回撥。全部沙盒：SQLite 在 tmp_path，審查員模型、隔離層級、MCP 與
小幫手都是假的。
"""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from src.models.advertised_tools import AdvertisedTools
from src.models.identity import AgentIdentity
from src.models.local_bridge import LocalFolderEntry, LocalJobResult
from src.models.policy import PolicyDecision
from src.routers import ui_interjections as interjection_mod
from src.routers import waiting_list as waiting_router
from src.services import approval_flow, waiting_list
from src.services import tool_executor as executor_module
from src.services.approval_service import approval_service
from src.services.auto_reviewer import AutoReviewer, BreakerScope, ReviewOutcome
from src.services.identity_router import get_verified_identity
from src.services.isolation.status import isolation_monitor
from src.services.permission_service import permission_service
from src.services.tool_executor import ToolExecutor
from src.tools import terminal
from src.tools.builtin import local_helper
from src.tools.builtin.evolution import request_mcp_creation
from src.tools.builtin.system import request_skill_install
from src.tools.execution_context import APPROVED_BY_AUTO_REVIEWER
from src.utils import async_db
from src.utils.isolation_policy import LOCAL_TERMINAL_TOOL
from src.utils.mcp_request_identity import GROUP_MEMBER_FLAG
from src.utils.presence import (
    HEADLESS_RUN_FLAGS,
    PARENT_PRESENCE,
    PRESENCE_LAPSED,
    RUN_BREAKER_SCOPE,
    TURN_BREAKER_SCOPE,
    TURN_PRESENCE,
)
from src.utils.review_codes import HUMAN_ONLY_DETAILS, HUMAN_ONLY_KEY, REVIEW_CODES

from tests.support.hook_wiring import (
    REVIEW_DENY,
    SOUL,
    WAIT_S,
    Recorder,
    clean_approval_state,
    executor_with,
    group,
    install_hooks,
    run_tool,
    use_reviewer,
)
from tests.support.local_turn import FOLDER, OWN_TALK, PLAIN, given, local_rig
from tests.support.presence import fresh, lapse, never_lapses
from tests.support.review import REVIEW_ALLOW, CountingCompleter
from tests.support.session_scope import ADMIN, DEBUG, HUMAN, A, seed
from tests.support.session_scope import scope_db as scope_db
from tests.support.soul_owners import admins_own_souls as admins_own_souls
from tests.support.web_turn import install_buffer, web_turn
from tests.unit.test_presence_lapse_permissions_security import (
    _headless_reviewer,
    _own_space,
    _rule_level,
)
from tests.unit.test_presence_lapse_permissions_security import (
    project_space as project_space,
)
from tests.unit.test_project_space_commands_security import space as space

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

_SESSION = "chat"
_ESCALATE = '{"verdict": "escalate", "reason": "a person should look at this"}'
_SECRET = "sk-ant-api03-" + "Zx9" * 20
_STRANGER = AgentIdentity.for_role("other-human", "normal", is_human=True)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    yield from clean_approval_state(monkeypatch)


@pytest.fixture(autouse=True)
async def _chat(scope_db):
    """HUMAN 的一段對話；資料庫在 tmp_path."""
    await seed(_SESSION)


def _away(**extra: Any) -> dict[str, Any]:
    """網頁會存檔的一輪，而且已經 1 小時沒操作。"""
    return {
        "session_id": _SESSION,
        "incognito": False,
        "ui_persistent_turn": True,
        TURN_PRESENCE: fresh(idle=3600),
        **extra,
    }


async def _rows() -> list[dict[str, Any]]:
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT * FROM waiting_items ORDER BY id")
        return [dict(row) for row in await cursor.fetchall()]


async def _noted() -> list[tuple[str, str, str]]:
    return [(row["tool"], row["preview"], row["reason_code"]) for row in await _rows()]


def _reason(result: str) -> str | None:
    try:
        return json.loads(result).get("reason")
    except ValueError:
        return None


# --- 記下什麼 -----------------------------------------------------------------------------------


@pytest.fixture
def own_space(monkeypatch):
    """靈魂自己的空間：層級不看在場，所以會走到審查員與底線。"""
    monkeypatch.setattr(executor_module, "policy_level", _own_space)
    return Recorder("[EXIT_CODE: 0]\nok")


async def _command(monkeypatch, recorder, command="make clean", mode="Auto", **extra) -> str:
    executor = executor_with(monkeypatch, {"execute_command": recorder})
    result, _events = await run_tool(
        executor, "execute_command", {"command": command}, mode=mode, extra=_away(**extra)
    )
    assert recorder.calls == [], result
    return result


async def test_a_command_only_a_person_can_approve(monkeypatch, own_space):
    use_reviewer(monkeypatch)
    await _command(monkeypatch, own_space, "cat .env")  # 底線 F2
    assert await _noted() == [("execute_command", "cat .env", "human_only")]


@pytest.mark.parametrize(
    ("verdict", "code"), [(_ESCALATE, "review_escalated"), (REVIEW_DENY, "review_denied")]
)
async def test_a_command_the_reviewer_did_not_allow(monkeypatch, own_space, verdict, code):
    completer = _headless_reviewer(monkeypatch, verdict)
    await _command(monkeypatch, own_space)
    assert completer.calls == 1
    assert await _noted() == [("execute_command", "make clean", code)]


async def test_a_command_refused_because_the_reviewer_blocked_too_often(monkeypatch, own_space):
    completer = _headless_reviewer(monkeypatch)
    scope = BreakerScope()
    scope.main.consecutive = 3
    await _command(monkeypatch, own_space, **{TURN_BREAKER_SCOPE: scope, RUN_BREAKER_SCOPE: scope})
    assert completer.calls == 0
    assert await _noted() == [("execute_command", "make clean", "breaker")]


async def test_a_command_when_no_reviewer_is_set_up(monkeypatch, own_space):
    config = {"model": "", "headless_terminal": True}
    monkeypatch.setattr(
        executor_module,
        "auto_reviewer",
        AutoReviewer(CountingCompleter(), config_loader=lambda: config),
    )
    await _command(monkeypatch, own_space)
    assert await _noted() == [("execute_command", "make clean", "review_unavailable")]


async def test_a_command_nobody_was_there_to_see(monkeypatch, own_space):
    """預設（``headless_terminal`` 關著）：不送審，直接拒絕。"""
    use_reviewer(monkeypatch)
    assert _reason(await _command(monkeypatch, own_space)) == PRESENCE_LAPSED
    assert await _noted() == [("execute_command", "make clean", "presence_lapsed")]


async def test_a_manual_command_needed_your_approval(monkeypatch, own_space):
    await _command(monkeypatch, own_space, mode="Manual")
    assert await _noted() == [("execute_command", "make clean", "approval_required")]


@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
async def test_ls_in_a_project_space_says_you_were_away_not_only_you_can_approve(
    monkeypatch, project_space, mode
):
    """專用空間降級時政策先改判成 HUMAN_ONLY（沒有隔離）：不能寫成「只有你能核准」。"""
    use_reviewer(monkeypatch)
    recorder = Recorder("[EXIT_CODE: 0]\nok")
    assert _reason(await _command(monkeypatch, recorder, "ls", mode)) == PRESENCE_LAPSED
    assert await _noted() == [("execute_command", "ls", "presence_lapsed")]


async def test_a_command_a_hook_wants_a_person_for(monkeypatch, tmp_path, own_space):
    hooks = install_hooks(tmp_path, monkeypatch)
    hooks.configure({"PreToolUse": [group()]})
    hooks.http.bodies["PreToolUse"] = json.dumps(
        {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask"}}
    )
    await _command(monkeypatch, own_space)
    assert await _noted() == [("execute_command", "make clean", "hook")]


async def test_a_high_risk_tool_shows_where_but_not_what(monkeypatch):
    use_reviewer(monkeypatch)
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"delete": recorder, "write": recorder})
    await run_tool(executor, "delete", {"scope": "personal", "path": "a.md"}, extra=_away())
    secret_text = {"scope": "personal", "path": "b.md", "content": "not for the list"}
    await run_tool(executor, "write", secret_text, mode="Manual", extra=_away())
    odd = {"scope": ["personal"], "path": 3, "content": "still not"}  # 型別不對的欄位不看
    await run_tool(executor, "write", odd, mode="Manual", extra=_away())
    assert recorder.calls == []
    assert await _noted() == [
        ("delete", "personal a.md", "presence_lapsed"),
        ("write", "personal b.md", "approval_required"),
        ("write", "", "approval_required"),
    ]


async def test_a_command_allowed_while_you_were_there_but_not_started_in_time(
    monkeypatch, own_space
):
    clock = fresh()

    class _Lapsing(CountingCompleter):
        async def reply(self, request):
            lapse(clock)  # 審查員想的時候到點
            return await super().reply(request)

    completer = _Lapsing(REVIEW_ALLOW)
    config = {"model": "claude-haiku-5-5", "max_tokens": 300, "timeout_s": 7.0}
    monkeypatch.setattr(
        executor_module, "auto_reviewer", AutoReviewer(completer, config_loader=lambda: config)
    )
    turn = {TURN_PRESENCE: clock, TURN_BREAKER_SCOPE: BreakerScope()}
    assert _reason(await _command(monkeypatch, own_space, **turn)) == PRESENCE_LAPSED
    assert completer.calls == 1
    assert await _noted() == [("execute_command", "make clean", "presence_lapsed")]


async def test_a_command_refused_right_before_it_starts(space, monkeypatch):
    """送審後、執行前才降級：終端自己重算那一關也記。"""
    monkeypatch.setattr(isolation_monitor, "level_for", _rule_level)
    ctx = {"resumable_stream": True, **_away()}
    result = await terminal.execute_command(
        f"deploy {_SECRET}", SOUL, auth_level="Auto", _approved_by=APPROVED_BY_AUTO_REVIEWER,
        session_id=None, _call_id="c-direct", _ctx=ctx,
    )  # fmt: skip
    assert _reason(result) == PRESENCE_LAPSED and space.spawn.calls == []
    ((tool, preview, code),) = await _noted()
    assert (tool, code) == ("execute_command", "presence_lapsed")
    assert preview.startswith("deploy ") and _SECRET not in preview


async def test_a_card_taken_back_by_stepping_away(monkeypatch):
    monkeypatch.setattr(approval_flow, "APPROVAL_STOP_CHECK_SECONDS", 0.01)
    monkeypatch.setattr(approval_flow, "note_human_rejection", AsyncMock())
    buffer = install_buffer(monkeypatch)
    entry, _clock, turn = await web_turn(buffer, session_id=_SESSION, owner=HUMAN, persistent=True)
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"write": recorder})
    args = {"scope": "personal", "path": "a.md", "content": "x"}
    task = asyncio.create_task(run_tool(executor, "write", args, mode="Manual", extra=turn))
    async with asyncio.timeout(WAIT_S):
        while not approval_service._pending:
            await asyncio.sleep(0.005)
    assert await _noted() == []
    async with _client(HUMAN, interjection_mod.router) as client:
        left = await client.post(
            f"/v1/ui/sessions/{_SESSION}/presence/leave", params={"stream_id": entry.stream_id}
        )
    assert left.status_code == 200, left.text
    result, _events = await asyncio.wait_for(task, WAIT_S)
    assert _reason(result) == PRESENCE_LAPSED and recorder.calls == []
    assert await _noted() == [("write", "personal a.md", "presence_lapsed")]


async def test_an_mcp_you_signed_in_to_is_listed_by_name_only(monkeypatch):
    server = SimpleNamespace(auth_mode="oauth_user", vault_jail_arg=None)
    manager = SimpleNamespace(
        registry=SimpleNamespace(get_server=lambda _sid: server),
        resolve_tool=lambda _name: ("private", "lookup"),
    )
    executor = ToolExecutor(manager, {}, {})
    advertised = AdvertisedTools(native=frozenset(), mcp={("private", "lookup")})
    ctx = _away(
        advertised_tools=advertised,
        agent_id=SOUL.agent_id,
        is_toukasoul=True,
        human_principal_id=HUMAN.agent_id,
    )
    args = {"path": "my-private-query"}
    result, _events = await run_tool(executor, "private__lookup", args, extra=ctx)
    assert _reason(result) == "user_scoped_mcp_unavailable"
    assert await _noted() == [("private__lookup", "", "presence_lapsed")]


async def test_a_dangerous_mcp_tool_is_listed_by_name_only(monkeypatch):
    use_reviewer(monkeypatch)
    executor = executor_with(monkeypatch, {})
    executor.protocol_manager = SimpleNamespace(
        registry=SimpleNamespace(get_server=lambda _sid: SimpleNamespace(vault_jail_arg=None)),
        resolve_tool=lambda _name: ("srv", "remote_write"),
    )
    monkeypatch.setattr(permission_service, "is_mcp_tool_allowed", lambda *_a: True)
    result, _events = await run_tool(
        executor, "srv__remote_write", {"path": "my-private-query"}, extra=_away()
    )
    assert _reason(result) == PRESENCE_LAPSED
    assert await _noted() == [("srv__remote_write", "", "presence_lapsed")]


async def test_a_run_on_your_computer_after_you_left(tmp_path, monkeypatch):
    async with local_rig(tmp_path, monkeypatch) as rig:
        await seed("s-hook")  # ``local_rig`` 的對話
        rig.ctx |= {"incognito": False, "ui_persistent_turn": True}
        await rig.run()
        assert await _noted() == []  # 在場時照跑、不記
        lapse(rig.ctx[TURN_PRESENCE])
        assert _reason(await rig.run()) == PRESENCE_LAPSED
        await rig.call({"action": "run", "folder": FOLDER, "command": ["not", "text"]})
    assert await _noted() == [(LOCAL_TERMINAL_TOOL, PLAIN, "presence_lapsed")]


async def test_dynamic_shell_in_a_project_space_also_says_you_were_away(monkeypatch, project_space):
    """降級後專用空間沒有隔離，動態 shell 也先算成沒有隔離（ADR-0374 決定 4）."""
    use_reviewer(monkeypatch)
    recorder = Recorder("[EXIT_CODE: 0]\nok")
    await _command(monkeypatch, recorder, "echo $(date)")
    assert await _noted() == [("execute_command", "echo $(date)", "presence_lapsed")]


@pytest.fixture
def local_files(monkeypatch):
    """配對的人與連著的小幫手；送出的工作只記下來."""
    submit = AsyncMock(return_value=LocalJobResult(status="ok", data={}))
    bridge = SimpleNamespace(online=True, submit=submit)
    paired = SimpleNamespace(current=lambda: SimpleNamespace(human_id=HUMAN.agent_id))
    monkeypatch.setattr(local_helper, "get_local_bridge", lambda: bridge)
    monkeypatch.setattr(local_helper, "get_local_pairing_store", lambda: paired)
    monkeypatch.setattr(local_helper, "has_another_owner", lambda *_who: False)
    games = LocalFolderEntry(name="Games", path="Disk/Games", writable=True, usable=True)
    given(monkeypatch, [games])
    monkeypatch.setattr(executor_module.tool_previews, "tool_preview", AsyncMock(return_value=None))
    return submit


@pytest.mark.parametrize(
    ("args", "shown"),
    [
        ({"action": "read", "path": "Games/a.txt"}, "read Games/a.txt"),
        ({"action": "create_file", "path": "Games/b.txt", "content": "private"},
         "create_file Games/b.txt"),
        ({"action": "list"}, "list"),
    ],
)  # fmt: skip
async def test_files_on_your_computer_after_you_left(monkeypatch, local_files, args, shown):
    """執行器放行（唯讀、新建），工具自己發現你離開了才拒絕."""
    executor = executor_with(monkeypatch, {"local_files": local_helper.local_files})
    clock = fresh()
    ctx = _away(
        **{TURN_PRESENCE: clock},
        agent_id=SOUL.agent_id,
        is_toukasoul=True,
        human_principal_id=HUMAN.agent_id,
        **OWN_TALK,
    )
    await run_tool(executor, "local_files", args, extra=ctx)
    local_files.assert_awaited_once()
    assert await _noted() == []  # 在場時照做、不記
    lapse(clock)
    result, _events = await run_tool(executor, "local_files", args, extra=ctx)
    assert _reason(result) == "local_files_unavailable"
    local_files.assert_awaited_once()
    assert await _noted() == [("local_files", shown, "presence_lapsed")]


async def test_files_on_your_computer_that_are_unavailable_anyway_are_not_listed(
    monkeypatch, local_files
):
    monkeypatch.setattr(
        local_helper, "get_local_pairing_store", lambda: SimpleNamespace(current=lambda: None)
    )
    executor = executor_with(monkeypatch, {"local_files": local_helper.local_files})
    result, _events = await run_tool(
        executor, "local_files", {"action": "list"}, extra=_away(**{TURN_PRESENCE: fresh()})
    )
    assert _reason(result) == "local_files_unavailable"
    assert await _noted() == []


@pytest.mark.usefixtures("admins_own_souls")
@pytest.mark.parametrize("tool", [request_skill_install, request_mcp_creation])
@pytest.mark.parametrize("away", [True, False], ids=["away", "heartbeat"])
async def test_a_tool_with_its_own_card_called_after_you_left(monkeypatch, tool, away):
    """Manual：執行器不替它跳卡，工具自己說需要互動的對話；心跳也是，但不記."""
    name = tool.__name__
    executor = executor_with(monkeypatch, {name: tool})
    result, _events = await run_tool(
        executor,
        name,
        {"skill_id": "some-skill"},
        mode="Manual",
        present=away,
        extra=_away() if away else _away(heartbeat_run=True),
    )
    assert "requires an interactive session" in result
    assert await _noted() == ([(name, "", "approval_required")] if away else [])


@pytest.mark.parametrize("answer", ["asks_touka", "nobody_answered"])
async def test_a_run_on_your_computer_you_left_before_it_started(tmp_path, monkeypatch, answer):
    """已經送給小幫手才降級：Touka 最後不答應，或小幫手的視窗等不到人."""
    async with local_rig(tmp_path, monkeypatch) as rig:
        await seed("s-hook")
        rig.ctx |= {"incognito": False, "ui_persistent_turn": True}

        def leave(_job: Any = None) -> LocalJobResult:
            lapse(rig.ctx[TURN_PRESENCE])
            return LocalJobResult(status="refused", code="run_no_answer")

        if answer == "asks_touka":
            rig.helper.before_confirm = leave
            assert _reason(await rig.run()) == "turn_over"
        else:
            rig.helper.on["run"] = leave
            await rig.run(mode="Manual")
        assert len(rig.sent) == 1
    assert await _noted() == [(LOCAL_TERMINAL_TOOL, PLAIN, "presence_lapsed")]


async def test_a_run_on_your_computer_nobody_answered_while_you_are_here(tmp_path, monkeypatch):
    async with local_rig(tmp_path, monkeypatch) as rig:
        await seed("s-hook")
        rig.ctx |= {"incognito": False, "ui_persistent_turn": True}
        rig.helper.on["run"] = lambda _job: LocalJobResult(status="refused", code="run_no_answer")
        await rig.run(mode="Manual")
    assert await _noted() == []


async def test_a_verification_command_card_taken_back(monkeypatch):
    monkeypatch.setattr(approval_flow, "APPROVAL_STOP_CHECK_SECONDS", 0.01)
    clock, emitted = fresh(), []

    async def emit(event: dict[str, Any]) -> None:
        emitted.append(event)

    approver = approval_flow.CommandApprover(
        emit=emit,
        parent_call_id="rr-1",
        agent_id=SOUL.agent_id,
        session_id=_SESSION,
        ctx={"resumable_stream": True, **_away(**{TURN_PRESENCE: clock})},
    )
    task = asyncio.create_task(approver("pytest -q"))
    async with asyncio.timeout(WAIT_S):
        while not approval_service._pending:
            await asyncio.sleep(0.005)
    lapse(clock)
    assert await asyncio.wait_for(task, WAIT_S) == approval_flow.PRESENCE_LAPSED_VERDICT
    assert await _noted() == [("execute_command", "pytest -q", "presence_lapsed")]


# --- 金鑰 ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("execute_command", {"command": f"curl -H 'x-api-key: {_SECRET}' https://example.com"}),
        ("execute_command", {"command": "psql password=hunter2hunter2"}),
        ("delete", {"scope": "personal", "path": f"notes/{_SECRET}.md"}),
    ],
)
async def test_no_column_ever_holds_a_secret(monkeypatch, own_space, tool, args):
    use_reviewer(monkeypatch)
    executor = executor_with(monkeypatch, {tool: own_space})
    await run_tool(executor, tool, args, extra=_away())
    (row,) = await _rows()
    stored = json.dumps(row, ensure_ascii=False)
    assert _SECRET not in stored and "hunter2" not in stored and _SECRET[:20] not in stored
    assert row["preview"]


async def test_the_tool_name_goes_through_the_same_mask():
    await waiting_list.note(
        {"resumable_stream": True, **_away()}, tool=f"srv__{_SECRET}", code="presence_lapsed"
    )
    (row,) = await _rows()
    assert _SECRET not in row["tool"]


async def test_a_long_command_is_cut_to_two_hundred_characters(monkeypatch, own_space):
    use_reviewer(monkeypatch)
    await _command(monkeypatch, own_space, "echo " + "a b " * 300)
    (row,) = await _rows()
    assert len(row["preview"]) == 200


async def test_text_that_is_not_valid_utf8_is_still_listed():
    """JSON 的落單 surrogate 存不進 SQLite：換掉它，不能讓靈魂靠它躲開清單."""
    ctx = {"resumable_stream": True, **_away()}
    await waiting_list.note(
        ctx, tool="bash\ud800", args={"command": "make \ud800 clean"}, code="human_only"
    )
    assert await _noted() == [("bash?", "", "human_only")]
    await waiting_list.note(
        ctx, tool="bash", args={"command": "make \ud800 clean"}, code="human_only"
    )
    assert (await _noted())[-1] == ("bash", "make ? clean", "human_only")


# --- 不記的 -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("present", "change"),
    [
        (True, {TURN_PRESENCE: never_lapses()}),
        (True, {"incognito": True}),
        (True, {"incognito": None}),
        (True, {"ui_persistent_turn": None}),
        (True, {GROUP_MEMBER_FLAG: True}),
        (True, {"subagent_run": True, PARENT_PRESENCE: fresh(idle=3600)}),
        (True, {"dispatch_run": True}),
        (False, {"heartbeat_run": True}),
        (False, {}),
    ],
    ids=[
        "present",
        "incognito",
        "incognito-unknown",
        "not-persistent",
        "group",
        "subagent",
        "dispatch",
        "heartbeat",
        "no-stream",
    ],
)
async def test_other_turns_are_never_listed(monkeypatch, present, change):
    """同一個被拒的刪檔，只有「你離開後的那一輪」會記；有人在場那種改用審查員不准."""
    use_reviewer(monkeypatch, REVIEW_DENY)
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"delete": recorder})
    args = {"scope": "personal", "path": "a.md"}
    result, _events = await run_tool(
        executor, "delete", args, present=present, extra=_away(**change)
    )
    assert _reason(result) and recorder.calls == []
    assert await _rows() == []


@pytest.mark.parametrize("flag", HEADLESS_RUN_FLAGS)
def test_headless_runs_are_not_listed(flag):
    ctx = {"resumable_stream": True, **_away()}
    now = float(fresh().last_action_at)
    assert waiting_list.lists_refusals(ctx, now + 1)
    assert not waiting_list.lists_refusals({**ctx, flag: True}, now + 1)


async def test_pressing_stop_is_not_listed(monkeypatch, own_space):
    """停止優先於降級：審查員想的時候兩件事都發生，只算停止."""
    clock, stopped = fresh(), {"now": False}

    class _LapsingAndStopping(CountingCompleter):
        async def reply(self, request):
            lapse(clock)
            stopped["now"] = True
            return await super().reply(request)

    config = {"model": "claude-haiku-5-5", "max_tokens": 300, "timeout_s": 7.0}
    monkeypatch.setattr(
        executor_module,
        "auto_reviewer",
        AutoReviewer(_LapsingAndStopping(REVIEW_ALLOW), config_loader=lambda: config),
    )
    monkeypatch.setattr(executor_module, "own_turn_over", lambda _ctx: stopped["now"])
    turn = {TURN_PRESENCE: clock, TURN_BREAKER_SCOPE: BreakerScope()}
    assert _reason(await _command(monkeypatch, own_space, **turn)) == "stopped_by_user"
    assert await _rows() == []


async def test_a_refusal_after_the_turn_was_stopped_is_not_listed(monkeypatch):
    monkeypatch.setattr(waiting_list, "own_turn_over", lambda _ctx: True)
    await waiting_list.note(
        {"resumable_stream": True, **_away()}, tool="delete", code="presence_lapsed"
    )
    assert await _rows() == []


async def test_what_the_policy_always_refuses_is_not_listed(monkeypatch, own_space):
    """黑名單你在場也一樣被拒，不是在等你。"""
    assert "Matched critical blacklist" in await _command(monkeypatch, own_space, "rm -rf /")
    assert await _rows() == []


# --- 記不進去也不影響拒絕 -----------------------------------------------------------------------


async def test_a_failed_write_changes_nothing_the_model_sees(monkeypatch, own_space, caplog):
    use_reviewer(monkeypatch)
    expected = await _command(monkeypatch, own_space)
    broken = AsyncMock(side_effect=RuntimeError("database is locked"))
    monkeypatch.setattr(async_db.SessionService, "note_waiting", broken)
    assert await _command(monkeypatch, own_space) == expected
    broken.assert_awaited_once()
    assert "waiting list" in caplog.text
    assert len(await _rows()) == 1


@asynccontextmanager
async def _database_held() -> AsyncIterator[None]:
    """另一個寫入的人拿著鎖不放."""
    async with async_db.get_async_db() as held:
        await held.execute("BEGIN IMMEDIATE")
        yield


async def test_a_busy_database_does_not_hold_the_refusal_up(monkeypatch, own_space, caplog):
    use_reviewer(monkeypatch)
    expected = await _command(monkeypatch, own_space)
    async with _database_held():
        started = time.monotonic()
        assert await _command(monkeypatch, own_space) == expected
        assert time.monotonic() - started < 3.5  # SQLite 預設等 5 秒
    assert "waiting list" in caplog.text
    assert len(await _rows()) == 1


async def test_the_screen_gets_the_refusal_before_it_is_listed(monkeypatch, own_space):
    use_reviewer(monkeypatch)
    order: list[str] = []
    emit = executor_module._emit_held

    async def seen(*args: Any) -> str:
        text = await emit(*args)
        order.append("shown")
        return text

    async def noted(*_args: Any) -> None:
        order.append("listed")

    monkeypatch.setattr(executor_module, "_emit_held", seen)
    monkeypatch.setattr(async_db.SessionService, "note_waiting", noted)
    await _command(monkeypatch, own_space)
    assert order == ["shown", "listed"]


async def test_a_reason_that_cannot_be_worked_out_changes_nothing(monkeypatch, own_space, caplog):
    use_reviewer(monkeypatch)
    expected = await _command(monkeypatch, own_space)

    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError

    monkeypatch.setattr(waiting_list, "waiting_reason", broken)
    assert await _command(monkeypatch, own_space) == expected
    assert "waiting list" in caplog.text


async def test_the_refusal_is_the_same_with_and_without_the_list(monkeypatch, own_space):
    use_reviewer(monkeypatch)
    listed = await _command(monkeypatch, own_space)
    unlisted = await _command(monkeypatch, own_space, ui_persistent_turn=None)
    assert listed == unlisted
    assert len(await _rows()) == 1


# --- 原因碼對照 ---------------------------------------------------------------------------------

_BY_CODE = {
    "presence_lapsed": {"headless_tool", "headless_terminal"},
    "breaker": {"p7_breaker", "p7_breaker_total"},
    "review_unavailable": {
        "unconfigured", "unwired", "busy", "failed_timeout", "failed_unparseable", "failed_other",
        "failed_not_sent", "failed_unknown", "project_rules_unreadable", "project_rules_failed",
        "p7_no_parent_turn",
    },
    "review_escalated": {
        "model", "project_rules", "action_too_large", "interjected", "scope_changed", "other",
    },
    None: {"stopped"},
}  # fmt: skip
_CASES = [(code, reason) for reason, codes in _BY_CODE.items() for code in sorted(codes)]


def _why(effect: str = "REVIEW", *, hook: bool = False, detail: str | None = None, review=None):
    metadata = {} if detail is None else {HUMAN_ONLY_KEY: detail}
    decision = PolicyDecision(effect=effect, reason="test", metadata=metadata)
    return waiting_list.waiting_reason(decision, hook=hook, review=review)


def test_every_review_code_has_its_own_line_in_the_table():
    assert {code for code, _reason in _CASES} == set(REVIEW_CODES)
    assert set(waiting_list.REVIEW_REASONS) == set(REVIEW_CODES)


@pytest.mark.parametrize(("code", "expected"), _CASES)
def test_review_codes_map_to_fixed_reasons(code, expected):
    assert _why(review=ReviewOutcome("escalate", "words of the model", code)) == expected
    # 判決是「不准」就是不准，不看碼
    denied = ReviewOutcome("deny", "words of the model", code)
    assert _why(review=denied) == "review_denied"


def test_open_review_codes_are_normalised_first():
    for raw, expected in (
        ("failed:timeout", "review_unavailable"),
        ("project_rules_failed:x", "review_unavailable"),
        ("something new", "review_escalated"),
    ):
        assert _why(review=ReviewOutcome("escalate", "r", raw)) == expected


@pytest.mark.parametrize("detail", HUMAN_ONLY_DETAILS)
def test_human_only_details_map_to_fixed_reasons(detail):
    expected = "presence_lapsed" if detail == "unisolated" else "human_only"
    assert _why("HUMAN_ONLY", detail=detail) == expected
    # 底線比 hook 優先（同核准卡的統計）；只是沒有隔離時，真正在等的是 hook 要的人
    assert _why("HUMAN_ONLY", detail=detail, hook=True) == (
        "hook" if detail == "unisolated" else "human_only"
    )


def test_the_rest_is_a_hook_or_a_plain_approval():
    assert _why("CONFIRM") == "approval_required"
    assert _why("CONFIRM", hook=True) == _why("REVIEW", hook=True) == "hook"
    assert _why("HUMAN_ONLY") == "human_only"  # 沒寫細項


# --- 誰看得到 -----------------------------------------------------------------------------------


def _client(identity: AgentIdentity | None, router: Any = None) -> AsyncClient:
    app = FastAPI()
    app.include_router(router or waiting_router.router, prefix="/v1")
    app.dependency_overrides[get_verified_identity] = lambda: identity
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _get(identity: AgentIdentity | None, session_id: str = _SESSION) -> Any:
    async with _client(identity) as client:
        return await client.get(f"/v1/ui/sessions/{session_id}/waiting")


async def _clear(
    identity: AgentIdentity | None, through_id: object, session_id: str = _SESSION, **headers: str
) -> Any:
    params = {} if through_id is None else {"through_id": through_id}
    async with _client(identity) as client:
        url = f"/v1/ui/sessions/{session_id}/waiting"
        return await client.delete(url, params=params, headers=headers)


async def _listed(*commands: str) -> list[int]:
    """照順序各記一筆；回資料庫裡現在的編號，舊的在前."""
    ctx = {"resumable_stream": True, **_away()}
    for command in commands:
        await waiting_list.note(ctx, tool="bash", args={"command": command}, code="human_only")
    return [row["id"] for row in await _rows()]


async def test_the_owner_reads_the_list_newest_first():
    ctx = {"resumable_stream": True, **_away()}
    for command, code in (("first", "presence_lapsed"), ("second", "human_only")):
        await waiting_list.note(ctx, tool="bash", args={"command": command}, code=code)
    response = await _get(HUMAN)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    items = response.json()["items"]
    assert [(i["tool"], i["preview"], i["reason_code"]) for i in items] == [
        ("bash", "second", "human_only"),
        ("bash", "first", "presence_lapsed"),
    ]
    assert set(items[0]) == {"id", "tool", "preview", "reason_code", "created_at"}
    assert items[0]["id"] > items[1]["id"]


async def test_an_empty_list_is_fine():
    response = await _get(HUMAN)
    assert (response.status_code, response.json()) == (200, {"items": []})


_NOT_THE_OWNER = pytest.mark.parametrize(
    "caller",
    [
        ADMIN,
        _STRANGER,
        AgentIdentity(agent_id=A.agent_id, human_role="admin", is_human=False),
        AgentIdentity(agent_id=HUMAN.agent_id, human_role="admin", is_human=False),
        AgentIdentity.for_role(HUMAN.agent_id, "Owner"),
        A,
        DEBUG,
        None,
    ],
    ids=[
        "admin",
        "stranger",
        "admin-as-soul",
        "admin-as-owner-id",
        "soul-with-owner-id",
        "soul-of-this-chat",
        "debugger",
        "nobody",
    ],
)


@_NOT_THE_OWNER
async def test_nobody_else_reads_it(caller):
    ctx = {"resumable_stream": True, **_away()}
    await waiting_list.note(ctx, tool="bash", args={"command": "mine"}, code="human_only")
    response = await _get(caller)
    assert response.status_code == 403
    assert "mine" not in response.text


async def test_the_owner_clears_what_was_seen(caplog):
    """看過的清掉；看完之後才被擋下的留著，再按一次也算成功."""
    seen = (await _listed("first", "second"))[-1]
    await _listed("came in later")
    response = await _clear(HUMAN, seen)
    assert (response.status_code, response.json()) == (200, {"status": "success"})
    assert f"AUDIT: {HUMAN.agent_id} cleared 2 waiting entries of conversation chat" in caplog.text
    left = [item["preview"] for item in (await _get(HUMAN)).json()["items"]]
    assert left == ["came in later"]
    assert (await _clear(HUMAN, seen)).status_code == 200
    assert len(await _rows()) == 1


@_NOT_THE_OWNER
async def test_nobody_else_clears_the_list(caller):
    (only,) = await _listed("mine")
    response = await _clear(caller, only)
    assert response.status_code == 403
    assert len(await _rows()) == 1


async def test_clearing_needs_the_same_site_and_a_real_number():
    (only,) = await _listed("mine")
    assert (await _clear(HUMAN, only, origin="https://evil.example")).status_code == 403
    for through_id in (None, 0, -1, 2**63, "all"):  # 2**63：SQLite 放不下的數
        response = await _clear(HUMAN, through_id)
        assert response.status_code == 422, through_id
        assert "VALIDATION_ERROR" in response.text
    assert len(await _rows()) == 1
    assert (await _clear(HUMAN, 2**63 - 1)).status_code == 200


async def test_clearing_while_the_database_is_busy_has_its_code():
    (only,) = await _listed("mine")
    async with _database_held():
        started = time.monotonic()
        response = await _clear(HUMAN, only)
        assert time.monotonic() - started < 3.5  # SQLite 預設等 5 秒
    assert response.status_code == 500
    assert "SESSION_SAVE_FAILED" in response.text
    assert len(await _rows()) == 1


async def test_a_conversation_without_an_owner_belongs_to_nobody():
    assert await async_db.session_service.upsert_session(
        "ownerless", "t", {"messages": {}}, identity=A
    )
    assert (await _get(HUMAN, "ownerless")).status_code == 403
    assert (await _get(ADMIN, "ownerless")).status_code == 403
    assert (await _clear(HUMAN, 1, "ownerless")).status_code == 403


async def test_a_conversation_that_does_not_exist_is_not_found():
    assert (await _get(HUMAN, "nope")).status_code == 404
    assert (await _clear(HUMAN, 1, "nope")).status_code == 404


async def test_a_busy_database_still_shows_the_list(caplog):
    """讀得到就給；沒有過期的就不去搶鎖，別人在存很大的對話時不必等，也沒有警告."""
    ctx = {"resumable_stream": True, **_away()}
    await waiting_list.note(ctx, tool="bash", args={"command": "mine"}, code="human_only")
    async with _database_held():
        response = await _get(HUMAN)
    assert response.status_code == 200, response.text
    assert [item["preview"] for item in response.json()["items"]] == ["mine"]
    assert "Expired entries" not in caplog.text


async def test_expired_entries_of_a_busy_database_wait_for_the_next_look(caplog):
    """有過期的、拿不到鎖：清單照樣不顯示它，log 只有一行；下一次看的時候刪掉."""
    ctx = {"resumable_stream": True, **_away()}
    for command in ("old", "mine"):
        await waiting_list.note(ctx, tool="bash", args={"command": command}, code="human_only")
    async with async_db.get_async_db() as db:
        await db.execute("UPDATE waiting_items SET created_at = 1 WHERE preview = 'old'")
        await db.commit()
    async with _database_held():
        started = time.monotonic()
        response = await _get(HUMAN)
        assert time.monotonic() - started < 3.5  # SQLite 預設等 5 秒
    assert [item["preview"] for item in response.json()["items"]] == ["mine"]
    (said,) = [one for one in caplog.records if "Expired entries" in one.getMessage()]
    assert "locked" in said.getMessage() and said.exc_info is None
    assert len(await _rows()) == 2
    await _get(HUMAN)
    assert [row["preview"] for row in await _rows()] == ["mine"]


_DROP = {
    "waiting_items": "DROP TABLE waiting_items",
    "user_sessions": "DROP TABLE user_sessions",
}


@pytest.mark.parametrize("table", ["waiting_items", "user_sessions"])
async def test_a_list_that_cannot_be_read_says_so(table):
    async with async_db.get_async_db() as db:
        await db.execute(_DROP[table])
        await db.commit()
    response = await _get(HUMAN)
    assert response.status_code == 500
    assert "SESSION_SAVE_FAILED" in response.text


async def test_the_list_is_refused_while_a_restore_is_pending(tmp_path, monkeypatch):
    marker = tmp_path / "restore-mark"
    marker.touch()
    monkeypatch.setattr(async_db, "get_restore_pending_path", lambda: marker)
    for response in (await _get(HUMAN), await _clear(HUMAN, 1)):
        assert response.status_code == 409
        assert "SYSTEM_RESTORE_IN_PROGRESS" in response.text
