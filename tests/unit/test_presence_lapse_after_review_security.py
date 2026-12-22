"""審查員放行、hook 跑完之後才降級（ADR-0366 決定 9）：用在場的標準放行的動作，執行時一律不跑.

兩層各自有測試（改壞其中一層，對應的測試要紅）：

- 執行器：用在場的標準送審、審查員放行、執行前已降級的呼叫回 ``presence_lapsed``，不只終端
  （git 寫入、派子代理也是）。
- 專用空間的層級：政策當下記下的 grant 是 executor，執行時已降級就降成 ``none``
  （``agent_command.command_scope``）。窄開關的子代理、YOLO 在 hook 期間降級、直接呼叫靠這一層。

全部經真的 ``policy_level`` 記下 grant（不 patch ``take_grant``）；審查員是假模型，回覆時把時鐘
往回撥。
全部沙盒：指令的 spawn、git 的 commit 都是假的，不碰 data/。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from src.models.policy import PolicyDecision
from src.services import tool_executor as executor_module
from src.services.auto_reviewer import AutoReviewer, BreakerScope
from src.services.isolation import agent_command
from src.services.isolation import policy as policy_module
from src.services.isolation.consent import ExecutionGrant
from src.services.isolation.executor_session import PROJECT_ROOT_NAME
from src.services.isolation.status import PROJECT_UNATTENDED, LevelDecision, isolation_monitor
from src.services.permission_service import permission_service
from src.tools import terminal
from src.tools.builtin import git_write_tool
from src.tools.execution_context import APPROVED_BY_AUTO_REVIEWER
from src.utils.isolation_policy import GIT_WRITE_TOOL
from src.utils.presence import (
    PARENT_PRESENCE,
    PARENT_PRESENCE_LAPSED,
    PARENT_TURN_ENDED,
    PRESENCE_LAPSED,
    TURN_BREAKER_SCOPE,
    TURN_PRESENCE,
)
from src.utils.user_intent import chat_intent

from tests.support.hook_wiring import (
    SOUL,
    Recorder,
    cards,
    clean_approval_state,
    executor_with,
    group,
    install_hooks,
    run_tool,
)
from tests.support.presence import fresh, lapse
from tests.support.review import REVIEW_ALLOW, CountingCompleter
from tests.unit.test_executor_runner_security import ALICE
from tests.unit.test_project_space_commands_security import space  # noqa: F401 — fixture
from tests.unit.test_subagent_project_commands_security import (  # noqa: F401 — fixture
    _run,
    _sub,
    stream,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from src.utils.presence import TurnPresence

_COMMIT = {"action": "commit", "branch": "feature", "message": "m", "paths": ["a.txt"]}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    yield from clean_approval_state(monkeypatch)


def _reason(result: str) -> str | None:
    try:
        return json.loads(result).get("reason")
    except ValueError:
        return None


class _LapsingReviewer(CountingCompleter):
    """放行；``armed`` 時在回覆的時候把 ``clock`` 往回撥 1 小時（審查員想的時候到點）。"""

    def __init__(self, clock: TurnPresence) -> None:
        super().__init__(REVIEW_ALLOW)
        self.clock = clock
        self.armed = False
        self.meanwhile: Callable[[], Awaitable[Any]] | None = None  # 同一段時間另外發生的事

    async def reply(self, request: dict[str, Any]) -> Any:
        if self.armed:
            lapse(self.clock)
            if self.meanwhile is not None:
                await self.meanwhile()
        return await super().reply(request)


def _use(monkeypatch, clock: TurnPresence) -> _LapsingReviewer:
    completer = _LapsingReviewer(clock)
    config = {"model": "claude-haiku-5-5", "max_tokens": 300, "timeout_s": 7.0}
    monkeypatch.setattr(
        executor_module, "auto_reviewer", AutoReviewer(completer, config_loader=lambda: config)
    )
    # 沒綁專案：審查員真的放行（專案規則與寬鬆標準不讀資料庫）
    monkeypatch.setattr(executor_module, "session_project_id_strict", AsyncMock(return_value=None))
    return completer


def _turn(clock: TurnPresence) -> dict[str, Any]:
    """這一輪有自己的時鐘、自己的擋下計數，使用者說過要做。"""
    return {
        TURN_PRESENCE: clock,
        TURN_BREAKER_SCOPE: BreakerScope(),
        "user_intent": chat_intent([{"role": "user", "content": "幫我 commit、派人去查"}]),
    }


# --- git 寫入 -----------------------------------------------------------------------------------


@dataclass
class _GitSpace:
    root: Path
    attended: list[bool] = field(default_factory=list)  # 層級每次算時的在場
    commits: list[str] = field(default_factory=list)  # 真的走到 commit 的分支


@pytest.fixture
def git_space(monkeypatch, tmp_path) -> _GitSpace:
    """這一輪的專案在專用空間：層級照真的規則看在場；commit 換成記錄呼叫的假的."""
    anchor = (tmp_path / PROJECT_ROOT_NAME).resolve()
    made = _GitSpace(anchor / "repo")
    made.root.mkdir(parents=True)

    async def _ready() -> None:
        return None

    async def _level(_identity, _root, *, attended: bool = False) -> LevelDecision:
        made.attended.append(attended)
        return LevelDecision("executor") if attended else LevelDecision("none", PROJECT_UNATTENDED)

    async def _root(_ctx, _session):
        return made.root

    async def _project(_ctx, _session):
        return "p1"

    async def _gate(_project_id, _identity, *, structural):
        assert structural is True
        return SimpleNamespace(root=str(made.root), reason=None)

    async def _commit(_root, _runner, _identity, **kwargs: Any) -> str:
        made.commits.append(kwargs["branch"])
        return "c0ffee"

    monkeypatch.setattr(isolation_monitor, "ensure_ready", _ready)
    monkeypatch.setattr(isolation_monitor, "level_for", _level)
    monkeypatch.setattr(isolation_monitor, "executor_scope_issue", lambda *_: None)
    monkeypatch.setattr(policy_module, "session_project_root", _root)
    monkeypatch.setattr(policy_module, "configured_projects_root", lambda: anchor)
    monkeypatch.setattr(
        agent_command, "current_layout", lambda: SimpleNamespace(projects_root=anchor)
    )
    monkeypatch.setattr(git_write_tool, "session_project_id", _project)
    monkeypatch.setattr(git_write_tool, "check_project_root", _gate)
    monkeypatch.setattr(git_write_tool, "configured_projects_root", lambda: anchor)
    monkeypatch.setattr(git_write_tool, "ExecutorGit", lambda scope, _root: scope)
    monkeypatch.setattr(git_write_tool, "commit", _commit)
    return made


async def test_an_auto_commit_reviewed_while_present_does_not_commit_after_the_hour(
    monkeypatch, git_space
):
    """執行器那一層：git 寫入不是終端，審查員放行時已降級就不交給工具."""
    handed: list[str] = []  # 執行器真的交給工具的動作

    async def _git_write(**kwargs: Any) -> str:
        handed.append(kwargs["action"])
        return await git_write_tool.git_write(**kwargs)

    clock = fresh()
    completer = _use(monkeypatch, clock)
    executor = executor_with(monkeypatch, {GIT_WRITE_TOOL: _git_write})
    first, _events = await run_tool(
        executor, GIT_WRITE_TOOL, dict(_COMMIT), mode="Auto", extra=_turn(clock)
    )
    assert git_space.commits == ["feature"], first  # 1 小時內：審查員放行就 commit
    completer.armed = True
    result, events = await run_tool(
        executor, GIT_WRITE_TOOL, dict(_COMMIT), mode="Auto", extra=_turn(clock)
    )
    assert completer.calls == 2
    assert _reason(result) == PRESENCE_LAPSED
    assert handed == ["commit"]
    assert git_space.commits == ["feature"] and cards(events) == []
    assert git_space.attended == [True, True]  # 政策當下有人在場（grant 是 executor）


async def _granted_commit(ctx: dict[str, Any], call_id: str) -> str:
    """政策當下記下 grant，之後由審查員放行的那一次呼叫（不經執行器）。"""
    await policy_module.policy_level(
        SOUL, ctx, "s-git", call_id, tool=GIT_WRITE_TOOL, args=dict(_COMMIT)
    )
    if call_id.endswith("late"):
        lapse(ctx[TURN_PRESENCE])  # 審查員想的時候到點
    return await git_write_tool.git_write(
        identity=SOUL,
        _ctx=ctx,
        session_id="s-git",
        _call_id=call_id,
        auth_level="Auto",
        _approved_by=APPROVED_BY_AUTO_REVIEWER,
        **_COMMIT,
    )


async def test_git_write_with_a_grant_from_while_present_does_not_run_after_the_hour(git_space):
    """層級那一層：grant 是政策當下的 executor，執行時已降級就降成 none，不交給執行器."""
    ctx = {"identity": SOUL, "resumable_stream": True, TURN_PRESENCE: fresh()}
    first = await _granted_commit(ctx, "c-in-time")
    assert git_space.commits == ["feature"], first
    result = await _granted_commit(ctx, "c-late")
    assert _reason(result) == PRESENCE_LAPSED  # 不說執行器不可用（isolation_unavailable）
    assert git_space.commits == ["feature"]
    assert git_space.attended == [True, True]  # 兩次都用政策當下的 grant，執行時沒有重算


async def test_a_policy_denial_of_git_write_after_the_hour_does_not_blame_presence(
    monkeypatch, git_space
):
    """政策說 DENY 的，降級與否都一樣拒絕：不說是降級（操作後也不會過；和終端同一個規則）."""
    denied = PolicyDecision(effect="DENY", reason="blacklist")
    monkeypatch.setattr(permission_service, "evaluate_policy", lambda _context: denied)
    ctx = {"identity": SOUL, "resumable_stream": True, TURN_PRESENCE: fresh()}
    result = await _granted_commit(ctx, "c-denied-late")
    assert _reason(result) == "not_approved"
    assert git_space.commits == []


async def test_a_yolo_git_write_that_lapses_during_the_pre_tool_hook_says_why(
    monkeypatch, tmp_path, git_space
):
    """YOLO 放行後 hook 跑的時候到點：模式封頂成 Auto、沒審過，不 commit，說降級不說沒核准."""
    hooks = install_hooks(tmp_path, monkeypatch)
    hooks.configure({"PreToolUse": [group(matcher=GIT_WRITE_TOOL)]})
    clock = fresh()
    executor = executor_with(monkeypatch, {GIT_WRITE_TOOL: git_write_tool.git_write})
    extra = {TURN_PRESENCE: clock}
    first, _events = await run_tool(
        executor, GIT_WRITE_TOOL, dict(_COMMIT), mode="YOLO", extra=extra
    )
    assert git_space.commits == ["feature"], first
    hooks.http.during["PreToolUse"] = lambda: lapse(clock)
    result, events = await run_tool(
        executor, GIT_WRITE_TOOL, dict(_COMMIT), mode="YOLO", extra=extra
    )
    assert len(hooks.http.calls) == 2
    assert _reason(result) == PRESENCE_LAPSED
    assert git_space.commits == ["feature"] and cards(events) == []


@pytest.mark.parametrize(
    ("where", "attended", "level"),
    [
        ("project", True, "executor"),
        ("project", False, "none"),
        ("elsewhere", False, "executor"),  # 一般專案與自己的空間不看在場（心跳、headless_terminal）
        (None, False, "executor"),
    ],
)
async def test_only_a_project_in_the_dedicated_space_loses_its_grant(
    git_space, tmp_path, where, attended, level
):
    root = {"project": git_space.root, "elsewhere": tmp_path / "elsewhere", None: None}[where]
    grant = ExecutionGrant("executor", executor_eligible=True)
    scope = await agent_command.command_scope(SOUL, root, grant, attended=attended)
    assert scope.grant == (grant if level == "executor" else ExecutionGrant("none"))
    assert git_space.attended == []  # 有 grant 就不重算整個層級


async def test_a_caller_that_does_not_say_who_is_present_gets_the_unattended_level(git_space):
    scope = await agent_command.command_scope(SOUL, git_space.root, ExecutionGrant("executor"))
    assert scope.grant.policy_level == "none"


# --- 派子代理 -----------------------------------------------------------------------------------


async def test_dispatch_subagent_reviewed_while_present_is_refused_after_the_hour(monkeypatch):
    clock = fresh()
    completer = _use(monkeypatch, clock)
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"dispatch_subagent": recorder})
    first, _events = await run_tool(
        executor, "dispatch_subagent", {"goal": "查一下"}, mode="Auto", extra=_turn(clock)
    )
    assert len(recorder.calls) == 1, first
    completer.armed = True
    result, events = await run_tool(
        executor, "dispatch_subagent", {"goal": "查一下"}, mode="Auto", extra=_turn(clock)
    )
    assert completer.calls == 2
    assert _reason(result) == PRESENCE_LAPSED
    assert len(recorder.calls) == 1 and cards(events) == []


# --- 終端 ---------------------------------------------------------------------------------------


async def test_a_project_subagent_command_reviewed_before_the_parent_lapsed_does_not_run(
    monkeypatch,
    space,  # noqa: F811 — fixture
    stream,  # noqa: F811 — fixture
):
    """窄開關的子代理：審查員想的時候父一輪到點，放行的指令也不跑（說派它那一輪沒人操作）."""

    async def _root(_ctx, _session):
        return space.repo

    monkeypatch.setattr(policy_module, "session_project_root", _root)
    monkeypatch.setattr(policy_module, "configured_projects_root", lambda: space.anchor)
    executor = executor_with(monkeypatch, {"execute_command": terminal.execute_command})
    parent = fresh()
    completer = _use(monkeypatch, parent)
    ctx = _sub(await stream("s-parent"), **{PARENT_PRESENCE: parent})
    first = await _run(executor, ctx, "ls")
    assert "[EXIT_CODE: 0]" in first and len(space.spawn.calls) == 1
    completer.armed = True
    result = await _run(executor, ctx, "ls")
    assert completer.calls == 2
    assert _reason(result) == PARENT_PRESENCE_LAPSED
    assert len(space.spawn.calls) == 1
    assert space.attended == [True, True]  # 兩次都是政策當下記下的 grant


async def test_a_subagent_whose_parent_turn_ended_and_lapsed_is_told_the_turn_ended(
    monkeypatch,
    space,  # noqa: F811 — fixture
    stream,  # noqa: F811 — fixture
):
    """審查員想的時候，派它的那一輪到點、也結束了：照結束說（和政策的順序一樣），不說降級."""

    async def _root(_ctx, _session):
        return space.repo

    async def _replaced() -> None:
        await stream("s-parent")  # 你送了新訊息，舊的那一輪不會回來

    monkeypatch.setattr(policy_module, "session_project_root", _root)
    monkeypatch.setattr(policy_module, "configured_projects_root", lambda: space.anchor)
    executor = executor_with(monkeypatch, {"execute_command": terminal.execute_command})
    parent = fresh()
    completer = _use(monkeypatch, parent)
    completer.armed, completer.meanwhile = True, _replaced
    ctx = _sub(await stream("s-parent"), **{PARENT_PRESENCE: parent})
    result = await _run(executor, ctx, "ls")
    assert completer.calls == 1
    assert _reason(result) == PARENT_TURN_ENDED
    assert space.spawn.calls == []


async def test_a_direct_command_with_a_grant_from_while_present_does_not_run_after_the_hour(
    monkeypatch,
    space,  # noqa: F811 — fixture
):
    async def _root(_ctx, _session):
        return space.repo

    monkeypatch.setattr(policy_module, "session_project_root", _root)
    ctx = {"identity": ALICE, "resumable_stream": True, TURN_PRESENCE: fresh()}
    args = {"command": "git status", "env": "powershell"}

    async def _command(call_id: str) -> str:
        await policy_module.policy_level(
            ALICE, ctx, "s1", call_id, tool="execute_command", args=args
        )
        if call_id.endswith("late"):
            lapse(ctx[TURN_PRESENCE])
        return await terminal.execute_command(
            "git status",
            ALICE,
            auth_level="Auto",
            _approved_by=APPROVED_BY_AUTO_REVIEWER,
            session_id="s1",
            _call_id=call_id,
            _ctx=ctx,
        )

    first = await _command("c-in-time")
    assert "[EXIT_CODE: 0]" in first and len(space.spawn.calls) == 1
    result = await _command("c-late")
    assert _reason(result) == PRESENCE_LAPSED  # 不說是危險指令（policy_block）
    assert len(space.spawn.calls) == 1
    assert space.attended == [True, True]


@pytest.mark.parametrize("dedicated", [True, False], ids=["project-space", "own-space"])
async def test_a_yolo_turn_that_lapses_during_the_pre_tool_hook_says_why(
    monkeypatch,
    tmp_path,
    space,  # noqa: F811 — fixture
    dedicated,
):
    """YOLO 的政策在 hook 之前放行；hook 跑的時候到點：照封頂後的 Auto 重新分類、不跑，說降級."""
    root = space.repo if dedicated else None

    async def _root(_ctx, _session):
        return root

    monkeypatch.setattr(policy_module, "session_project_root", _root)
    monkeypatch.setattr(terminal, "session_project_root", _root)
    hooks = install_hooks(tmp_path, monkeypatch)
    hooks.configure({"PreToolUse": [group(matcher="execute_command")]})
    clock = fresh()
    hooks.http.during["PreToolUse"] = lambda: lapse(clock)
    executor = executor_with(monkeypatch, {"execute_command": terminal.execute_command})
    result, events = await run_tool(
        executor, "execute_command", {"command": "ls"}, mode="YOLO", extra={TURN_PRESENCE: clock}
    )
    assert len(hooks.http.calls) == 1
    assert _reason(result) == PRESENCE_LAPSED
    assert space.spawn.calls == [] and cards(events) == []
