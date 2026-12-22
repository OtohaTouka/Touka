"""只看不改的指令免審、YOLO 串接照跑（ADR-0371，C1、C5）：從執行器一路走到終端.

執行器用真的終端，只把開行程（``_execute_core``）換成替身；隔離層級換成假的 executor。審查員是假的
模型，記下呼叫次數；統計換成記錄用的替身。不打任何模型、不讀 data/。
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from src.services import tool_executor as executor_module
from src.services.approval_stats import approval_stats
from src.services.auto_reviewer import BreakerScope
from src.services.autonomy import autonomy_service
from src.services.isolation.status import LevelDecision, isolation_monitor
from src.services.stream_buffer_service import stream_buffer_service
from src.tools import terminal
from src.tools.execution_context import APPROVED_BY_AUTO_REVIEWER
from src.utils.presence import (
    PRESENCE_LAPSED,
    TURN_BREAKER_SCOPE,
    TURN_PRESENCE,
    TURN_STREAM_ID,
)

from tests.support.hook_wiring import (
    SOUL,
    cards,
    clean_approval_state,
    executor_with,
    group,
    install_hooks,
    run_tool,
    use_reviewer,
)
from tests.support.presence import fresh, lapse
from tests.support.session_db import empty_session_db as empty_session_db
from tests.unit.test_presence_lapse_permissions_security import project_space  # noqa: F401
from tests.unit.test_project_space_commands_security import space  # noqa: F401 — fixture
from tests.unit.test_subagent_project_commands_security import (
    SUB,
    _sub_ctx,
    stream,  # noqa: F401 — fixture
)

pytestmark = pytest.mark.usefixtures("empty_session_db")

_RAN = "[EXIT_CODE: 0]"
_SESSION = "s-hook"  # ``run_tool`` 的 session


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    terminal.reset_async_state_for_test()
    yield from clean_approval_state(monkeypatch)
    terminal.reset_async_state_for_test()


_LIVE: dict[str, str] = {}


@pytest.fixture(autouse=True)
async def _live_turn():
    """這一輪的回覆串流真的在跑（不然 ``own_turn_over`` 會當成已經結束）。"""
    entry = await stream_buffer_service.create(_SESSION)
    _LIVE["stream_id"] = entry.stream_id
    yield
    _LIVE.clear()
    stream_buffer_service._streams.pop(_SESSION, None)


class _Stats:
    def __init__(self) -> None:
        self.auto_allows: list[tuple[str, str, bool]] = []
        self.blocks: list[tuple[str, str, bool]] = []
        self.cards: list[Any] = []

    def record_auto_allow(self, tool: str, code: str, *, skip: bool) -> None:
        self.auto_allows.append((tool, code, skip))

    def record_block(self, tool: str, code: str, *, skip: bool) -> None:
        self.blocks.append((tool, code, skip))

    def record_card(self, tag: Any, tool: Any, outcome: Any) -> None:
        self.cards.append((tag, tool, outcome))


@pytest.fixture
def stats(monkeypatch) -> _Stats:
    spy = _Stats()
    for name in ("record_auto_allow", "record_block", "record_card"):
        monkeypatch.setattr(approval_stats, name, getattr(spy, name))
    return spy


async def _executor_level(*_args: Any, **_kwargs: Any) -> LevelDecision:
    return LevelDecision("executor")


@pytest.fixture
def own_space(monkeypatch) -> AsyncMock:
    """靈魂自己的空間在執行器裡（層級不看在場）；開行程換成替身。"""

    async def _ready() -> None:
        return None

    async def _level(_identity, _root, *, attended: bool = False) -> LevelDecision:
        return LevelDecision("executor")

    monkeypatch.setattr(executor_module, "policy_level", _executor_level)
    monkeypatch.setattr(isolation_monitor, "ensure_ready", _ready)
    monkeypatch.setattr(isolation_monitor, "level_for", _level)
    monkeypatch.setattr(isolation_monitor, "executor_scope_issue", lambda *_a: None)
    core = AsyncMock(return_value=(0, "ran", 1))
    monkeypatch.setattr(terminal, "_execute_core", core)
    return core


def _turn(**extra: Any) -> dict[str, Any]:
    """有人在場、請求者是人類、不是無痕的聊天那一輪。"""
    return {
        "incognito": False,
        TURN_STREAM_ID: _LIVE["stream_id"],
        "human_principal_id": "owner-c1",
        TURN_BREAKER_SCOPE: BreakerScope(),
        **extra,
    }


def _reason(result: str) -> str | None:
    try:
        return json.loads(result).get("reason")
    except ValueError:
        return None


def _ran(core: AsyncMock) -> list[str]:
    return [call.args[0] for call in core.await_args_list]


async def _run(
    executor: Any, mode: str, command: str, **extra: Any
) -> tuple[str, list[dict[str, Any]]]:
    return await run_tool(
        executor, "execute_command", {"command": command}, mode=mode, extra=_turn(**extra)
    )


@pytest.fixture
def executor(monkeypatch, own_space):
    return executor_with(monkeypatch, {"execute_command": terminal.execute_command})


# --- Auto：只看不改的指令不送審 -------------------------------------------------------------------


async def test_auto_readonly_runs_without_the_reviewer(monkeypatch, executor, own_space, stats):
    completer = use_reviewer(monkeypatch)
    result, events = await _run(executor, "Auto", "ls -la")
    assert _RAN in result
    assert _ran(own_space) == ["ls -la"]
    assert completer.calls == 0 and cards(events) == []
    assert stats.auto_allows == [("execute_command", "readonly_command", False)]


async def test_auto_secret_read_still_needs_a_human(monkeypatch, executor, own_space, stats):
    completer = use_reviewer(monkeypatch)
    result, events = await run_tool(
        executor,
        "execute_command",
        {"command": "cat .env"},
        mode="Auto",
        extra=_turn(),
        approve=False,
    )
    (card,) = cards(events)
    assert card.get("human_only") is True
    assert completer.calls == 0 and _ran(own_space) == []
    assert stats.auto_allows == []


async def test_auto_in_its_own_space_after_the_hour_is_refused(
    monkeypatch, executor, own_space, stats
):
    completer = use_reviewer(monkeypatch)
    result, _events = await _run(executor, "Auto", "ls", **{TURN_PRESENCE: fresh(idle=3600)})
    assert _reason(result) == PRESENCE_LAPSED
    assert _ran(own_space) == [] and completer.calls == 0
    assert stats.auto_allows == []


async def test_in_the_project_space_after_the_hour_it_is_presence_lapsed(
    monkeypatch,
    project_space,  # noqa: F811 — fixture
    stats,
):
    core = AsyncMock(return_value=(0, "ran", 1))
    monkeypatch.setattr(terminal, "_execute_core", core)
    executor = executor_with(monkeypatch, {"execute_command": terminal.execute_command})
    result, _events = await run_tool(
        executor,
        "execute_command",
        {"command": "ls"},
        mode="Auto",
        extra=_turn(**{TURN_PRESENCE: fresh(idle=3600)}),
    )
    assert _reason(result) == PRESENCE_LAPSED
    assert _ran(core) == []


async def test_lapse_between_policy_and_clearance_stops_it_in_the_executor(
    monkeypatch, executor, own_space, stats
):
    clock = fresh()
    evaluate = executor_module.permission_service.evaluate_policy

    def _then_lapse(context):
        decision = evaluate(context)
        lapse(clock)  # 政策判完、清關之前剛好滿 1 小時
        return decision

    monkeypatch.setattr(executor_module.permission_service, "evaluate_policy", _then_lapse)
    result, _events = await _run(executor, "Auto", "ls", **{TURN_PRESENCE: clock})
    assert _reason(result) == PRESENCE_LAPSED
    assert _ran(own_space) == []
    assert stats.auto_allows == []


async def test_a_direct_terminal_call_after_the_hour_says_presence_lapsed(own_space):
    ctx = {"resumable_stream": True, **_turn(**{TURN_PRESENCE: fresh(idle=3600)})}
    result = await terminal.execute_command(
        "ls", SOUL, auth_level="Auto", session_id=None, _call_id="c-direct", _ctx=ctx
    )
    assert _reason(result) == PRESENCE_LAPSED  # 不是 policy_block
    assert _ran(own_space) == []


async def test_manual_readonly_still_shows_a_card(monkeypatch, executor, own_space, stats):
    result, events = await run_tool(
        executor,
        "execute_command",
        {"command": "ls"},
        mode="Manual",
        extra=_turn(),
        approve=True,
    )
    assert len(cards(events)) == 1
    assert _ran(own_space) == ["ls"]
    assert stats.auto_allows == []


async def test_incognito_auto_readonly_goes_to_the_reviewer(
    monkeypatch, executor, own_space, stats
):
    completer = use_reviewer(monkeypatch)
    monkeypatch.setattr(executor_module, "session_project_id_strict", AsyncMock(return_value=None))
    result, _events = await _run(executor, "Auto", "ls", incognito=True)
    assert completer.calls == 1
    assert stats.auto_allows == []
    assert _RAN in result


async def test_switch_off_sends_auto_to_the_reviewer_and_blocks_yolo_chains(
    monkeypatch, executor, own_space, stats
):
    monkeypatch.setitem(autonomy_service.config, "relaxations", {"readonly_commands": False})
    completer = use_reviewer(monkeypatch)
    monkeypatch.setattr(executor_module, "session_project_id_strict", AsyncMock(return_value=None))
    await _run(executor, "Auto", "ls")
    assert completer.calls == 1 and stats.auto_allows == []
    result, _events = await _run(executor, "YOLO", "cd sub && ls")
    assert _reason(result) == "ui_unavailable"
    assert ("execute_command", "yolo_chained", False) in stats.blocks
    assert _ran(own_space) == ["ls"]


async def test_a_hook_that_asks_makes_it_a_card_not_an_auto_allow(
    monkeypatch, tmp_path, executor, own_space, stats
):
    hooks = install_hooks(tmp_path, monkeypatch)
    hooks.http.bodies["PreToolUse"] = json.dumps(
        {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask"}}
    )
    hooks.configure({"PreToolUse": [group()]})
    result, events = await run_tool(
        executor, "execute_command", {"command": "ls"}, mode="Auto", extra=_turn(), approve=True
    )
    assert len(cards(events)) == 1
    assert _ran(own_space) == ["ls"]
    assert stats.auto_allows == []
    assert len(stats.cards) == 1


# --- YOLO：執行器裡的串接照跑 ---------------------------------------------------------------------


async def test_yolo_chain_in_the_executor_runs_as_one_command(executor, own_space, stats):
    result, _events = await _run(executor, "YOLO", "cd sub && ls && cat a.txt")
    assert _RAN in result
    assert _ran(own_space) == ["cd sub && ls && cat a.txt"]
    assert stats.blocks == [] and stats.auto_allows == []  # YOLO 本來就不送審


@pytest.mark.parametrize("command", ["echo $(id)", "ls `id`"])
async def test_yolo_embedding_is_still_blocked(executor, own_space, stats, command):
    result, _events = await _run(executor, "YOLO", command)
    assert _reason(result) == "ui_unavailable"
    assert _ran(own_space) == []


async def test_yolo_chain_outside_the_executor_is_still_blocked(monkeypatch, own_space, stats):
    async def _landlock(*_args: Any, **_kwargs: Any) -> LevelDecision:
        return LevelDecision("landlock")

    async def _landlock_level(_identity, _root, *, attended: bool = False) -> LevelDecision:
        return LevelDecision("landlock")

    monkeypatch.setattr(executor_module, "policy_level", _landlock)
    monkeypatch.setattr(isolation_monitor, "level_for", _landlock_level)
    executor = executor_with(monkeypatch, {"execute_command": terminal.execute_command})
    result, _events = await run_tool(
        executor, "execute_command", {"command": "cd a && ls"}, mode="YOLO", extra=_turn()
    )
    assert _reason(result) == "ui_unavailable"
    assert _ran(own_space) == []


async def test_yolo_chain_with_a_hidden_command_word_is_still_blocked(executor, own_space, stats):
    result, _events = await _run(executor, "YOLO", "G=git; $G push origin main")
    assert _reason(result) == "ui_unavailable"
    assert stats.blocks == [("execute_command", "yolo_chained", False)]
    assert _ran(own_space) == []


async def test_yolo_chain_with_a_blacklisted_statement_is_not_run(executor, own_space, stats):
    result, _events = await _run(executor, "YOLO", "true; kill -9 123")
    assert _RAN not in result
    assert _ran(own_space) == []


async def test_a_yolo_chain_that_lapses_before_the_terminal_is_not_run(own_space, stats):
    """執行器放行之後、終端重判之前剛好降級：串接照舊升級，不會跑。"""
    ctx = {"resumable_stream": True, **_turn(**{TURN_PRESENCE: fresh(idle=3600)})}
    result = await terminal.execute_command(
        "cd a && ls", SOUL, auth_level="YOLO", session_id=None, _call_id="c-yolo", _ctx=ctx
    )
    assert _reason(result) == "ui_unavailable"
    assert _ran(own_space) == []


async def test_incognito_yolo_chain_is_not_recorded_and_not_run(executor, own_space, stats):
    result, _events = await _run(executor, "YOLO", "cd a && ls", incognito=True)
    assert _reason(result) == "ui_unavailable"
    assert stats.blocks == [("execute_command", "yolo_chained", True)]  # 無痕：skip，服務不寫
    assert stats.auto_allows == []


# --- 窄開關打開的子代理：照舊送審、照舊擋串接 ---------------------------------------------------


def _sub_terminal(stream_id: str, mode: str) -> dict[str, Any]:
    return {**_sub_ctx(stream_id), "resumable_stream": True, "auth_level": mode}


async def test_a_project_subagent_command_cleared_by_the_reviewer_still_runs(
    space,  # noqa: F811 — fixture
    stream,  # noqa: F811 — fixture
):
    stream_id = await stream("s-parent")
    result = await terminal.execute_command(
        "ls",
        SUB,
        auth_level="Auto",
        _approved_by=APPROVED_BY_AUTO_REVIEWER,
        session_id=None,
        _call_id="c-sub-ls",
        _ctx=_sub_terminal(stream_id, "Auto"),
    )
    assert _RAN in result  # 終端不把它判成 DENY
    assert len(space.spawn.calls) == 1


async def test_a_project_subagent_without_review_is_not_auto_allowed(space, stream):  # noqa: F811
    stream_id = await stream("s-parent")
    result = await terminal.execute_command(
        "ls",
        SUB,
        auth_level="Auto",
        session_id=None,
        _call_id="c-sub-noreview",
        _ctx=_sub_terminal(stream_id, "Auto"),
    )
    assert _RAN not in result
    assert space.spawn.calls == []


async def test_a_yolo_project_subagent_runs_one_command_and_not_a_chain(
    space,  # noqa: F811 — fixture
    stream,  # noqa: F811 — fixture
    monkeypatch,
):
    stream_id = await stream("s-parent")
    result = await terminal.execute_command(
        "ls",
        SUB,
        auth_level="YOLO",
        session_id=None,
        _call_id="c-sub-yolo",
        _ctx=_sub_terminal(stream_id, "YOLO"),
    )
    assert _RAN in result
    monkeypatch.setattr(terminal, "_is_touka_ui_available", lambda: True)
    chained = await terminal.execute_command(
        "cd a && ls",
        SUB,
        auth_level="YOLO",
        session_id=None,
        _call_id="c-sub-chain",
        _ctx=_sub_terminal(stream_id, "YOLO"),
    )
    assert _reason(chained) == "ui_unavailable"
    assert len(space.spawn.calls) == 1
