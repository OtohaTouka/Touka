"""只看不改的指令免審（ADR-0371，C1）與 YOLO 的串接（ADR-0379，C5）：從執行器一路走到終端.

執行器用真的終端，只把開行程（``_execute_core``）換成替身；隔離層級換成假的 executor。審查員是假的
模型，記下呼叫次數；統計換成記錄用的替身。不打任何模型、不讀 data/。
"""

from __future__ import annotations

import asyncio
import functools
import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from src.models.safety import AuthPoliciesConfig
from src.services import dispatcher as dispatcher_mod
from src.services import proxy_service
from src.services import tool_executor as executor_module
from src.services.approval_service import approval_service
from src.services.approval_stats import approval_stats
from src.services.auto_reviewer import BreakerScope
from src.services.autonomy import autonomy_service
from src.services.isolation.status import LevelDecision, isolation_monitor
from src.services.permission_service import permission_service
from src.services.prompt_blocks import YOLO_CHAIN_RULE
from src.services.skill_files import TURN_SKILLS_KEY, TurnSkills
from src.services.stream_buffer_service import stream_buffer_service
from src.tools import terminal
from src.tools.execution_context import APPROVED_BY_AUTO_REVIEWER
from src.utils.presence import (
    PRESENCE_LAPSED,
    TURN_BREAKER_SCOPE,
    TURN_PRESENCE,
    blocked_call_suggestion,
)

from tests.support.hook_wiring import (
    SOUL,
    WAIT_S,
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
from tests.support.web_turn import install_buffer, web_turn
from tests.unit.test_dispatcher_resumable import (
    _ui_body,
    _ui_request,
    _ui_seed,
    ui_router_client,  # noqa: F401 — fixture
)
from tests.unit.test_presence_lapse_permissions_security import project_space  # noqa: F401
from tests.unit.test_project_space_commands_security import space  # noqa: F401 — fixture
from tests.unit.test_skill_folder_floor_security import MOUNTED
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


_LIVE: dict[str, Any] = {}


@pytest.fixture(autouse=True)
async def _live_turn():
    """這一輪的回覆串流真的在跑（不然 ``own_turn_over`` 會當成已經結束）。"""
    entry, _clock, fields = await web_turn(stream_buffer_service, session_id=_SESSION)
    _LIVE.update(entry=entry, fields=fields)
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
    """網頁的那一輪：有人在場、請求者是人類、不是無痕；換了時鐘時串流上掛的也一起換。"""
    if TURN_PRESENCE in extra:
        _LIVE["entry"].presence = extra[TURN_PRESENCE]
    return {
        **_LIVE["fields"],
        "incognito": False,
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


def _relaxations(monkeypatch, **switches: Any) -> None:
    """設定檔裡「少按卡」的開關；沒寫的是預設（開）。"""
    monkeypatch.setitem(autonomy_service.config, "relaxations", switches)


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


@pytest.mark.parametrize(("mode", "command"), [("Auto", "ls"), ("YOLO", "ls"), ("YOLO", "ls; pwd")])
async def test_lapse_between_policy_and_clearance_stops_it_in_the_executor(
    monkeypatch, own_space, stats, mode: str, command: str
):
    """終端自己也會擋、理由也一樣，所以看它有沒有被叫到：要在執行器就收手。"""
    reached: list[str] = []

    @functools.wraps(terminal.execute_command)
    async def _terminal(command: str, *args: Any, **kwargs: Any) -> str:
        reached.append(command)
        return await terminal.execute_command(command, *args, **kwargs)

    executor = executor_with(monkeypatch, {"execute_command": _terminal})
    clock = fresh()
    evaluate = executor_module.permission_service.evaluate_policy

    def _then_lapse(context):
        decision = evaluate(context)
        lapse(clock)  # 政策判完、清關之前剛好滿 1 小時
        return decision

    monkeypatch.setattr(executor_module.permission_service, "evaluate_policy", _then_lapse)
    result, _events = await _run(executor, mode, command, **{TURN_PRESENCE: clock})
    assert _reason(result) == PRESENCE_LAPSED
    assert reached == [] and _ran(own_space) == []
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


async def test_switches_off_send_auto_to_the_reviewer_and_block_yolo_chains(
    monkeypatch, executor, own_space, stats
):
    _relaxations(monkeypatch, readonly_commands=False, yolo_chains=False)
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


# --- YOLO：整條只看不改的、等於一句一句下的串接照跑 ------------------------------------------


async def test_yolo_readonly_chain_in_the_executor_runs_as_one_command(executor, own_space, stats):
    result, _events = await _run(executor, "YOLO", "cd sub && ls && cat a.txt")
    assert _RAN in result
    assert _ran(own_space) == ["cd sub && ls && cat a.txt"]
    assert stats.blocks == [] and stats.auto_allows == []  # YOLO 本來就不送審


@pytest.mark.parametrize("command", ["echo $(id)", "ls `id`"])
async def test_yolo_embedding_is_still_blocked(executor, own_space, stats, command):
    result, _events = await _run(executor, "YOLO", command)
    assert _reason(result) == "ui_unavailable"
    assert _ran(own_space) == []


@pytest.fixture
def outside_the_executor(monkeypatch, own_space):
    async def _landlock(*_args: Any, **_kwargs: Any) -> LevelDecision:
        return LevelDecision("landlock")

    async def _landlock_level(_identity, _root, *, attended: bool = False) -> LevelDecision:
        return LevelDecision("landlock")

    monkeypatch.setattr(executor_module, "policy_level", _landlock)
    monkeypatch.setattr(isolation_monitor, "level_for", _landlock_level)
    return executor_with(monkeypatch, {"execute_command": terminal.execute_command})


@pytest.mark.parametrize("command", ["cd a && ls", "cd a && npm test"])
async def test_yolo_chain_outside_the_executor_is_still_blocked(
    outside_the_executor, own_space, stats, command: str
):
    result, _events = await _run(outside_the_executor, "YOLO", command)
    assert _reason(result) == "ui_unavailable"
    assert _ran(own_space) == []


@pytest.mark.parametrize(
    "command", ["ls | xargs rm", "true; kill -9 123", "G=git; $G push origin main"]
)
async def test_yolo_chain_that_is_not_the_same_one_by_one_is_still_blocked(
    executor, own_space, stats, command: str
):
    result, _events = await _run(executor, "YOLO", command)
    assert _reason(result) == "ui_unavailable"
    assert stats.blocks == [("execute_command", "yolo_chained", False)]
    assert _ran(own_space) == []


@pytest.mark.parametrize("command", ["cd a && ls", "cd a && npm test"])
async def test_a_yolo_chain_that_lapses_before_the_terminal_is_not_run(
    own_space, stats, command: str
):
    """執行器放行之後、終端重判之前剛好降級：串接照舊升級，不會跑。"""
    ctx = {"resumable_stream": True, **_turn(**{TURN_PRESENCE: fresh(idle=3600)})}
    result = await terminal.execute_command(
        command, SOUL, auth_level="YOLO", session_id=None, _call_id="c-yolo", _ctx=ctx
    )
    assert _reason(result) == "ui_unavailable"
    assert _ran(own_space) == []


@pytest.mark.parametrize("command", ["cd a && ls", "cd a && npm test"])
async def test_incognito_yolo_chain_is_not_recorded_and_not_run(
    executor, own_space, stats, command: str
):
    result, _events = await _run(executor, "YOLO", command, incognito=True)
    assert _reason(result) == "ui_unavailable"
    assert stats.blocks == [("execute_command", "yolo_chained", True)]  # 無痕：skip，服務不寫
    assert stats.auto_allows == []


# --- YOLO：等於一句一句下的串接（ADR-0379）------------------------------------------------------

_CHAIN = "cd sub && npm test 2>&1 | tail -20"
_REFUSED = ("execute_command", "yolo_chained", False)


async def test_the_yolo_chain_switch_takes_effect_on_the_next_command(
    monkeypatch, executor, own_space, stats
):
    """同一個執行器依序開、關、開、寫錯：跑、擋、跑、擋；擋的各記一次。"""
    ran = []
    for value in (True, False, True, "true"):
        _relaxations(monkeypatch, yolo_chains=value)
        result, events = await _run(executor, "YOLO", _CHAIN)
        assert cards(events) == []
        ran.append(_RAN in result)
    assert ran == [True, False, True, False]
    assert _ran(own_space) == [_CHAIN, _CHAIN]  # 一整條算一次，沒有拆開跑
    assert stats.blocks == [_REFUSED, _REFUSED] and stats.auto_allows == []


async def test_the_yolo_chain_switch_is_on_when_the_file_does_not_say(
    monkeypatch, executor, own_space, stats
):
    _relaxations(monkeypatch)  # 舊的設定檔沒有這一行
    result, _events = await _run(executor, "YOLO", _CHAIN)
    assert _RAN in result
    assert _ran(own_space) == [_CHAIN]


@pytest.mark.parametrize(
    ("switches", "command", "runs"),
    [
        ({"yolo_chains": False}, "cd sub && npm test", False),
        ({"yolo_chains": False}, "cd sub && ls", True),  # 只看不改的照自己的開關
        ({"readonly_commands": False}, "cd sub && ls", True),
        ({"readonly_commands": False}, "cd sub && npm test", True),
    ],
)
async def test_one_switch_off_leaves_the_other_alone(
    monkeypatch, executor, own_space, stats, switches: dict[str, bool], command: str, runs: bool
):
    _relaxations(monkeypatch, **switches)
    result, _events = await _run(executor, "YOLO", command)
    assert (_RAN in result) is runs
    assert _ran(own_space) == [command] * runs
    assert stats.blocks == [_REFUSED] * (not runs)


async def test_a_yolo_chain_runs_in_the_background_too(own_space, stats):
    result = await terminal.execute_command(
        _CHAIN, SOUL, auth_level="YOLO", background=True, session_id=None, _call_id="c-bg",
        _ctx=_turn(),
    )  # fmt: skip
    assert json.loads(result)["status"] == "running"
    async with asyncio.timeout(WAIT_S):
        while not _ran(own_space):
            await asyncio.sleep(0.005)
    assert _ran(own_space) == [_CHAIN]


async def test_auto_still_sends_the_chain_to_the_reviewer(monkeypatch, executor, own_space, stats):
    completer = use_reviewer(monkeypatch)
    monkeypatch.setattr(executor_module, "session_project_id_strict", AsyncMock(return_value=None))
    await _run(executor, "Auto", _CHAIN)
    assert completer.calls == 1 and stats.auto_allows == []


async def test_manual_still_shows_a_card_for_the_chain(executor, own_space, stats):
    _result, events = await run_tool(
        executor,
        "execute_command",
        {"command": _CHAIN},
        mode="Manual",
        extra=_turn(),
        approve=False,
    )
    assert len(cards(events)) == 1
    assert _ran(own_space) == []


def _advice(result: str) -> str:
    return json.loads(result)["suggestion"]


async def test_a_refused_chain_tells_the_soul_how_to_split_it(executor, own_space, stats):
    """條件都在、只是寫法不收：告訴它怎麼拆，不是叫它去找使用者。"""
    result, _events = await _run(executor, "YOLO", "npm test | jq .")
    assert _advice(result) == YOLO_CHAIN_RULE
    assert stats.blocks == [_REFUSED] and _ran(own_space) == []


@pytest.mark.parametrize("why", ["incognito", "switch-off", "outside", "single"])
async def test_the_advice_is_the_old_one_when_splitting_is_not_the_answer(
    monkeypatch, request, executor, own_space, stats, why: str
):
    """少一個條件（或不是串接）時，被擋的建議一字不變；沒有執行器時怎麼拆由說明講。"""
    command = "npm test | jq ."
    extra = {"incognito": True} if why == "incognito" else {}
    runner = request.getfixturevalue("outside_the_executor") if why == "outside" else executor
    if why == "switch-off":
        _relaxations(monkeypatch, yolo_chains=False)
    if why == "single":
        command = "npm test"
        monkeypatch.setattr(terminal, "_classify_command_strategy", lambda *_a, **_k: "CONFIRM")
    result, _events = await _run(runner, "YOLO", command, **extra)
    assert _advice(result) == blocked_call_suggestion(_turn(resumable_stream=True))
    assert _ran(own_space) == []


async def test_the_old_advice_after_the_hour(own_space, stats):
    ctx = {"resumable_stream": True, **_turn(**{TURN_PRESENCE: fresh(idle=3600)})}
    result = await terminal.execute_command(
        "npm test | jq .", SOUL, auth_level="YOLO", session_id=None, _call_id="c-old", _ctx=ctx
    )
    assert _advice(result) == blocked_call_suggestion(ctx)


# --- 和審批卡長等、「我先離開」一起（ADR-0370，C4）-------------------------------------


@pytest.mark.parametrize(
    ("mode", "command"), [("Auto", "ls"), ("YOLO", "cd a && ls"), ("YOLO", "cd a && npm test")]
)
async def test_leaving_for_now_ends_the_relaxation_at_once(
    monkeypatch, executor, own_space, stats, mode: str, command: str
):
    """按「我先離開」不必等滿 1 小時：放寬立刻停（Auto、YOLO 都是），也不轉去問審查員。"""
    completer = use_reviewer(monkeypatch)
    clock = fresh()
    clock.left = True
    result, events = await _run(executor, mode, command, **{TURN_PRESENCE: clock})
    assert _reason(result) == PRESENCE_LAPSED
    assert _ran(own_space) == [] and completer.calls == 0 and cards(events) == []
    assert stats.auto_allows == []


async def _approve_after(executor: Any, mode: str, command: str, change: Any) -> str:
    """hook 要人確認、跳了卡；等卡期間 ``change()``，人才按核准。"""
    task = asyncio.create_task(_run(executor, mode, command))
    async with asyncio.timeout(WAIT_S):
        while not approval_service._pending:
            assert not task.done(), "應該跳出審批卡"
            await asyncio.sleep(0.005)
    change()
    exec_id = next(iter(approval_service._pending))
    await approval_service.resolve(exec_id, approved=True, resolver="tester")
    return (await asyncio.wait_for(task, WAIT_S))[0]


@pytest.fixture
def hook_asks(monkeypatch, tmp_path) -> None:
    hooks = install_hooks(tmp_path, monkeypatch)
    hooks.http.bodies["PreToolUse"] = json.dumps(
        {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask"}}
    )
    hooks.configure({"PreToolUse": [group()]})


@pytest.mark.usefixtures("hook_asks")
async def test_the_recheck_still_matches_the_blacklist_against_each_statement(
    monkeypatch, executor, own_space
):
    """等卡期間黑名單多了一條，只比得到串接的第二句：核准那一刻重算也要逐句比，卡作廢。"""

    def _reload() -> None:
        rules = {"policies": {"critical_blacklist": ["^cat"]}}
        stricter = AuthPoliciesConfig.model_validate(rules)
        monkeypatch.setattr(permission_service, "evaluate_policy", stricter.evaluate)

    result = await _approve_after(executor, "YOLO", "cd a && cat b.txt", _reload)
    assert _reason(result) == "approval_card_stale"
    assert _ran(own_space) == []


@pytest.mark.usefixtures("hook_asks")
async def test_a_readonly_card_is_void_once_the_executor_is_gone(
    monkeypatch, executor, own_space
):
    """免審靠的是執行器：等卡期間掉線，核准的不再是同一件事。"""

    async def _gone(*_args: Any, **_kwargs: Any) -> LevelDecision:
        return LevelDecision("none", "executor_unreachable")

    result = await _approve_after(
        executor, "Auto", "ls", lambda: monkeypatch.setattr(executor_module, "policy_level", _gone)
    )
    assert _reason(result) == "approval_card_stale"
    assert _ran(own_space) == []


@pytest.mark.usefixtures("hook_asks")
@pytest.mark.parametrize(
    ("mode", "command"), [("Auto", "ls"), ("YOLO", "cd a && ls"), ("YOLO", "cd a && npm test")]
)
async def test_a_human_approval_counts_after_the_switch_is_turned_off(
    monkeypatch, executor, own_space, mode: str, command: str
):
    """等卡期間管理員關掉開關：人按過的那一條照跑（關掉只是回到要人或審查員決定）。"""
    result = await _approve_after(
        executor,
        mode,
        command,
        lambda: _relaxations(monkeypatch, readonly_commands=False, yolo_chains=False),
    )
    assert _RAN in result
    assert _ran(own_space) == [command]


@pytest.mark.parametrize(
    ("command", "asked_by"),
    [
        ("git push origin x", "floor"),
        ('grep -rn "git push" docs', "floor"),  # 長得像只看不改的
        ("ls", "hook"),
    ],
)
async def test_an_approved_card_does_not_depend_on_presence(
    monkeypatch, request, executor, own_space, command: str, asked_by: str
):
    """人按過核准的，就不是靠「有人在場」才免審的：剛好降級也照跑。"""
    if asked_by == "hook":
        request.getfixturevalue("hook_asks")
    decide = executor._clear_for_execution

    async def _then_lapse(call: Any) -> Any:
        clearance = await decide(call)
        monkeypatch.setattr(executor_module, "turn_lapsed", lambda *_args: True)
        return clearance

    monkeypatch.setattr(executor, "_clear_for_execution", _then_lapse)
    result = await _approve_after(executor, "Auto", command, lambda: None)
    assert _RAN in result
    assert _ran(own_space) == [command]


# --- 這段對話開著的技能附的檔（ADR-0394）--------------------------------------------------------

_SKILL = f"{MOUNTED[0]}/drawing"
_READ_SKILL = f"cat {_SKILL}/references/a.md"
_CHAIN_IN_SKILL = f"cd {_SKILL}/references && cat a.md"


def _with_skill(*folders: str) -> dict[str, Any]:
    turn = TurnSkills("executor", ("drawing",))
    turn.folders.update(folders or (_SKILL,))
    return {TURN_SKILLS_KEY: turn}


@pytest.mark.parametrize("command", [_READ_SKILL, _CHAIN_IN_SKILL])
@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
async def test_reading_an_open_skill_runs_without_asking_anyone(
    monkeypatch, executor, own_space, stats, mode: str, command: str
):
    """執行器與終端各判一次，兩次都要看得到開著的技能；YOLO 漏了只有串接看得出來。"""
    _relaxations(monkeypatch, yolo_chains=False)  # 靠的是「只看不改」，不是 YOLO 串接的開關
    completer = use_reviewer(monkeypatch)
    result, events = await _run(executor, mode, command, **_with_skill())
    assert _RAN in result
    assert _ran(own_space) == [command]
    assert completer.calls == 0 and cards(events) == []
    asked_nobody = [("execute_command", "readonly_command", False)] if mode == "Auto" else []
    assert stats.auto_allows == asked_nobody and stats.blocks == []


@pytest.mark.parametrize("why", ["not-open", "another-skill", "switch-off"])
async def test_reading_a_skill_that_is_not_open_is_as_before(
    monkeypatch, executor, own_space, stats, why: str
):
    completer = use_reviewer(monkeypatch)
    monkeypatch.setattr(executor_module, "session_project_id_strict", AsyncMock(return_value=None))
    extra = {} if why == "not-open" else _with_skill()
    if why == "another-skill":
        extra = _with_skill(f"{MOUNTED[0]}/other")
    if why == "switch-off":
        _relaxations(monkeypatch, readonly_commands=False)
    await _run(executor, "Auto", _READ_SKILL, **extra)
    assert completer.calls == 1 and stats.auto_allows == []
    assert _ran(own_space) == [_READ_SKILL]  # 審查員放行才跑
    result, _events = await _run(executor, "YOLO", _CHAIN_IN_SKILL, **extra)
    assert _reason(result) == "ui_unavailable"
    assert _ran(own_space) == [_READ_SKILL]


@pytest.mark.parametrize(
    ("mode", "command"), [("Auto", _READ_SKILL), ("YOLO", _CHAIN_IN_SKILL)]
)
async def test_an_open_skill_is_not_read_after_the_hour(
    monkeypatch, executor, own_space, stats, mode: str, command: str
):
    completer = use_reviewer(monkeypatch)
    extra = {**_with_skill(), TURN_PRESENCE: fresh(idle=3600)}
    result, _events = await _run(executor, mode, command, **extra)
    assert _reason(result) == PRESENCE_LAPSED
    assert _ran(own_space) == [] and completer.calls == 0


async def test_running_a_script_of_an_open_skill_still_needs_a_human(
    monkeypatch, executor, own_space, stats
):
    completer = use_reviewer(monkeypatch)
    for mode in ("Auto", "YOLO"):
        _result, events = await run_tool(
            executor,
            "execute_command",
            {"command": f"python {_SKILL}/scripts/b.py"},
            mode=mode,
            extra=_turn(**_with_skill()),
            approve=False,
        )
        (card,) = cards(events)
        assert card.get("human_only") is True
    assert completer.calls == 0 and _ran(own_space) == []


# --- 只有網頁的那一輪：VS Code 走舊的串流路徑 ------------------------------------------------


def _ide_body(mode: str) -> dict[str, Any]:
    """``ToukaIDE/src/providers/ChatViewProvider.ts`` 送的本文：沒有 ``ui_persistence``。"""
    return {
        "model": "test-model",
        "stream": True,
        "ide_context": {"fileName": "a.py", "line": 3},
        "attachments": [],
        "auth_level": mode,
        "session_id": "ide-turn",
        "messages": [{"role": "user", "content": "看一下資料夾"}],
        "max_tokens": 4096,
    }


async def _web_body(mode: str) -> dict[str, Any]:
    await _ui_seed("ide-turn")
    body = _ui_body(await _ui_request("ide-turn"))
    return {**body, "auth_level": mode, "max_tokens": 4096}


@pytest.fixture
def one_command_turn(monkeypatch, executor, ui_router_client):  # noqa: F811 — fixture
    """真的路由與 dispatcher；模型那一段換成「呼叫一次終端」，收下結果。"""
    install_buffer(monkeypatch)
    results: list[str] = []

    async def _post(protocol: str, body: dict[str, Any], command: str) -> str:
        async def _pipeline(request, ctx):
            ctx["session_id"] = request.session_id
            ctx["identity"] = SOUL
            ctx["auth_level"] = body["auth_level"]

        async def _generator(*args, **_kwargs):
            ctx = args[5]

            async def _stream():
                queue: asyncio.Queue = asyncio.Queue()
                results.append(
                    await executor.execute_to_queue(
                        "execute_command", {"command": command}, "req-ide", ctx, queue
                    )
                )
                yield "data: [DONE]\n\n"

            return _stream()

        monkeypatch.setattr(dispatcher_mod, "get_stream_generator", _generator)
        proxy_service.pipeline.execute.side_effect = _pipeline
        response = await ui_router_client.post(f"/v1/{protocol}", json=body)
        assert response.status_code == 200, response.text
        (result,) = results
        return result

    return _post


@pytest.mark.parametrize("protocol", ["chat/completions", "messages"])
async def test_a_vs_code_turn_keeps_the_reviewer_and_the_chain_rule(
    monkeypatch, one_command_turn, own_space, stats, protocol: str
):
    completer = use_reviewer(monkeypatch)
    result = await one_command_turn(protocol, _ide_body("Auto"), "ls | head")
    assert completer.calls == 1 and stats.auto_allows == []
    assert _RAN in result and _ran(own_space) == ["ls | head"]  # 審查員放行才跑


@pytest.mark.parametrize("command", ["ls | head", "npm test | head"])
@pytest.mark.parametrize("protocol", ["chat/completions", "messages"])
async def test_a_vs_code_yolo_chain_is_still_blocked(
    one_command_turn, own_space, stats, protocol: str, command: str
):
    result = await one_command_turn(protocol, _ide_body("YOLO"), command)
    assert _reason(result) == "ui_unavailable"
    assert _ran(own_space) == []


@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
async def test_the_same_turn_from_the_web_page_is_relaxed(
    monkeypatch, one_command_turn, own_space, stats, mode: str
):
    completer = use_reviewer(monkeypatch)
    result = await one_command_turn("chat/completions", await _web_body(mode), "ls | head")
    assert _RAN in result and _ran(own_space) == ["ls | head"]
    assert completer.calls == 0


@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
async def test_the_terminal_itself_refuses_a_turn_that_is_not_from_the_web_page(
    own_space, mode: str
):
    """終端自己也看一次：時鐘不是網頁串流上掛的那一個，就不算。"""
    ctx = {**_turn(), TURN_PRESENCE: fresh()}
    result = await terminal.execute_command(
        "cd a && ls", SOUL, auth_level=mode, session_id=None, _call_id="c-ide", _ctx=ctx
    )
    assert _RAN not in result and _ran(own_space) == []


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


async def test_a_project_subagent_with_an_open_skill_is_as_before(
    space,  # noqa: F811 — fixture
    stream,  # noqa: F811 — fixture
    monkeypatch,
):
    """子代理組裝時會有自己的名單：終端靠「不是可放寬的一輪」擋住，不是靠名單是空的。"""
    monkeypatch.setattr(terminal, "_is_touka_ui_available", lambda: True)
    stream_id = await stream("s-parent")
    for mode, command in (("Auto", _READ_SKILL), ("YOLO", _CHAIN_IN_SKILL)):
        result = await terminal.execute_command(
            command,
            SUB,
            auth_level=mode,
            session_id=None,
            _call_id=f"c-sub-skill-{mode}",
            _ctx={**_sub_terminal(stream_id, mode), **_with_skill()},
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
