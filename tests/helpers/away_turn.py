"""主人離開後、照許可跑指令的那一輪（ADR-0374）：真的執行器、政策、審查員、終端，指令只到 spawn.

對話、專案、許可在 tmp_path 的 SQLite；審查員的模型、隔離層級的健康檢查與 spawn 是假的。
``gap`` 在執行器算好參數之後、終端查專案的 await 裡做一件事；``reviewer.meanwhile`` 在審查員想的
時候做。
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest_asyncio
from src.sandbox_kernel.spec import kernel_digest
from src.services import tool_executor as executor_module
from src.services.auto_reviewer import AutoReviewer, BreakerScope
from src.services.evolution_security import EvolutionPathGuard
from src.services.isolation import agent_command, profiles
from src.services.isolation.status import (
    EXECUTOR_UNREACHABLE,
    PROJECT_UNATTENDED,
    LevelDecision,
    isolation_monitor,
)
from src.services.resource_manager import resource_manager
from src.services.review import evidence
from src.tools import terminal
from src.utils import async_db
from src.utils.away_permit import AWAY_PERMIT
from src.utils.presence import TURN_BREAKER_SCOPE
from src.utils.user_intent import chat_intent

from tests.support.away import CHAT, PROJECT, install_service
from tests.support.hook_wiring import executor_with, run_tool
from tests.support.isolation import install_real_broker, pinned_snapshot
from tests.support.review import CountingCompleter
from tests.support.session_scope import HUMAN, A
from tests.support.web_turn import install_buffer, web_turn
from tests.support.zone_roots import point_zone_roots
from tests.unit.test_executor_runner_security import (
    ALL,
    REAL_COMMAND_PROFILE,
    _DoneProc,
    _layout,
    _ready,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    import pytest
    from src.services.stream_buffer_service import StreamBufferService, StreamEntry
    from src.utils.presence import TurnPresence

    from tests.support.away import Away

    type Act = Callable[[], Awaitable[object]]

SAID = ("先做第一關", "再做第二關", "第三關也做", "跑測試")
REVIEWER: dict[str, Any] = {"model": "claude-haiku-5-5", "max_tokens": 300, "timeout_s": 7.0}


class _Reviewer(CountingCompleter):
    """回固定答案；想的時候先做 ``meanwhile``（一次）."""

    meanwhile: Act | None = None

    async def reply(self, request: dict[str, Any]) -> Any:
        act, self.meanwhile = self.meanwhile, None
        if act is not None:
            await act()
        return await super().reply(request)


def reason(result: str) -> str | None:
    try:
        return json.loads(result).get("reason")
    except ValueError:
        return None


class AwayTurnRig:
    """一輪正在回覆的網頁對話；``run`` 跑一個工具，``started`` 是真的交給執行器的指令."""

    def __init__(self, away: Away, buffer: StreamBufferService, patch: pytest.MonkeyPatch) -> None:
        self.away, self.buffer, self.patch = away, buffer, patch
        self.started: list[dict[str, Any]] = []
        self.levels: list[bool] = []  # 層級每次算時的「有人在場」
        self.gap: Act | None = None
        self.executor_up = True
        self.config = dict(REVIEWER)
        self.reviewer = _Reviewer()
        self.entry: StreamEntry
        self.clock: TurnPresence
        self.ctx: dict[str, Any] = {}

    async def begin(self) -> None:
        self.entry, self.clock, fields = await web_turn(
            self.buffer, session_id=CHAT, owner=HUMAN, persistent=True
        )
        said = [{"role": "user", "content": text} for text in SAID]
        self.ctx = fields | {
            "identity": A,
            "ui_requester": HUMAN,
            "session_project_requester": HUMAN.agent_id,  # 聊天入口對一般使用者一定會寫（ADR-0377）
            "auth_level": "Auto",
            "user_intent": chat_intent(said),
            TURN_BREAKER_SCOPE: BreakerScope(),
            AWAY_PERMIT: self.away.service.handle(CHAT, HUMAN.agent_id),
        }

    def step_out(self) -> None:
        """只按「我先離開」，沒開許可."""
        assert self.buffer.note_owner_left(CHAT, self.entry.stream_id, HUMAN) is self.clock

    def come_back(self) -> None:
        assert self.buffer.note_owner_action(CHAT, self.entry.stream_id, HUMAN) is self.clock

    async def leave(self, **permit: Any) -> str:
        """開一張許可並離開（和端點同一個順序）；回許可編號."""
        opened = await self.away.open(**permit)
        self.step_out()
        return opened.permit_id

    def answer(self, *texts: str) -> None:
        self.reviewer.answers = texts

    async def run(
        self, command: str = "make clean", *, tool: str = "execute_command",
        args: dict[str, Any] | None = None, mode: str = "Auto", handler: Any = None,
        approve: bool | None = None, **extra: Any,
    ) -> str:
        """這一輪呼叫一次工具；終端走真的 ``execute_command``."""
        executor = executor_with(self.patch, {tool: handler or terminal.execute_command})
        ctx = self.ctx | {"auth_level": mode} | extra
        result, self.events = await run_tool(
            executor, tool, args or {"command": command}, mode=mode, approve=approve, extra=ctx
        )
        return result


def _fake_executor(rig: AwayTurnRig, patch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """專用空間的執行器：層級照真的規則看在場，指令只記下 START."""
    layout = replace(
        _layout(tmp_path), in_container=False, projects_root=rig.away.spaces.resolve()
    )
    point_zone_roots(patch, layout.data_root, layout.state_root)
    (layout.data_root / "personal_drive" / A.agent_id).mkdir(parents=True)
    ready = _ready(project_root=str(layout.projects_root))
    snap = replace(pinned_snapshot("executor"), executor=ready, features=ALL)
    monitor = install_real_broker(patch, snap, layout)
    monitor.checked_kernel_digest = kernel_digest(layout.kernel_dir)

    async def _level(_identity: Any, _root: Any, *, attended: bool = False) -> LevelDecision:
        rig.levels.append(attended)
        if not rig.executor_up:
            return LevelDecision("none", EXECUTOR_UNREACHABLE, refused=True)
        return LevelDecision("executor") if attended else LevelDecision("none", PROJECT_UNATTENDED)

    async def _spawn(*argv: Any, **_kwargs: Any) -> Any:
        fd = int(argv[argv.index("--request-fd") + 1])
        rig.started.append(json.loads(os.read(fd, 1 << 20))["start"])
        return _DoneProc(b"ok\n", 0)

    async def _scan_ok(*_args: Any) -> None:
        return None

    async def _inside(_path: Any) -> bool:
        return True

    real_project_id = terminal.session_project_id

    async def _project_id(ctx: Any, session_id: str | None) -> str | None:
        act, rig.gap = rig.gap, None
        if act is not None:
            await act()
        return await real_project_id(ctx, session_id)

    patch.setattr(isolation_monitor, "level_for", _level)
    patch.setattr(isolation_monitor, "executor_scope_issue", lambda *_: None)
    patch.setattr(agent_command, "build_command_profile", REAL_COMMAND_PROFILE)
    patch.setattr(agent_command, "current_layout", lambda: layout)
    patch.setattr(profiles, "authorize_derived_path", _scan_ok)
    patch.setattr(EvolutionPathGuard, "get_clean_env", lambda: {"PATH": "/usr/bin"})
    patch.setattr(resource_manager, "is_within_workspace", _inside)
    patch.setattr(terminal, "session_project_id", _project_id)
    patch.setattr(terminal, "spawn_exec", _spawn)
    patch.setattr(evidence, "spawn_exec", _spawn)


@pytest_asyncio.fixture
async def rig(away: Away, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AwayTurnRig:
    """主人的一輪正在跑、還在場；專案 ``PROJECT`` 在專用空間，模式 Auto."""
    install_service(monkeypatch, away.service)
    made = AwayTurnRig(away, install_buffer(monkeypatch), monkeypatch)
    _fake_executor(made, monkeypatch, tmp_path)
    monkeypatch.setattr(
        executor_module,
        "auto_reviewer",
        AutoReviewer(made.reviewer, config_loader=lambda: made.config),
    )
    await made.begin()
    return made


async def waiting() -> list[tuple[str, str]]:
    """「等你回來」清單記了什麼（工具、原因）."""
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT tool, reason_code FROM waiting_items ORDER BY id")
        return [(row["tool"], row["reason_code"]) for row in await cursor.fetchall()]


def folder(rig: AwayTurnRig, name: str = PROJECT) -> Path:
    return rig.away.spaces.resolve() / name
