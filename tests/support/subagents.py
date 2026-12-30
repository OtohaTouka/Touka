"""子代理的替身：不組裝、不連模型，停在門前直到放行（幾個測試檔共用）."""

from __future__ import annotations

import asyncio
import contextlib
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

from src.models.identity import AgentIdentity
from src.services.hooks.stopping import stop_baseline
from src.services.rhythm_service import rhythm_service
from src.services.running_commands import TURN_MARK_KEY, running_commands
from src.services.subagent_slots import subagent_slots
from src.tools import subagent_tools
from src.utils.presence import TURN_STREAM_ID

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    import pytest

PERSON = AgentIdentity.for_role("person-1", "normal", is_human=True)
SOUL = AgentIdentity.for_role("Sumi", "Owner", capabilities=["*"])
GUARD_S = 10.0
# Windows 的計時精度約 16 毫秒：睡得比它短等於不睡，事件迴圈空轉，記統計的執行緒會搶不到時間
TICK_S = 0.02


class Children:
    """假的子代理：``started`` 是叫過模型的目標；每個吐一段字後停住，``release`` 之後交回結論."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.started: list[str] = []
        self.assembled: list[dict[str, Any]] = []
        self.contexts: list[Any] = []
        self.stops = 0  # SubagentStop hook 發了幾次
        self._gates: dict[str, asyncio.Event] = {}
        self._everyone = False

        async def assemble(**kwargs: Any) -> Any:
            self.assembled.append(kwargs)
            return SimpleNamespace(
                tools=None, model="grok-4", system="", messages=[], goal=kwargs["goal"]
            )

        async def factory(
            _model: Any, request: Any, _who: Any, _rid: Any, _t0: Any, ctx: Any
        ) -> Any:
            self.contexts.append(ctx)
            return self._stream(request.goal)

        def stopped(*_args: Any) -> None:
            self.stops += 1

        monkeypatch.setattr(subagent_tools, "_assemble_subagent_request", assemble)
        monkeypatch.setattr(subagent_tools, "get_stream_generator", factory)
        monkeypatch.setattr(subagent_tools, "session_project_id", AsyncMock(return_value=None))
        monkeypatch.setattr(subagent_tools, "stop_agent_commands", AsyncMock(return_value=0))
        monkeypatch.setattr(subagent_tools, "notify_subagent_stop", stopped)
        monkeypatch.setattr(subagent_tools, "STOP_CHECK_SECONDS", TICK_S)
        monkeypatch.setattr("src.services.subagent_slots.STOP_CHECK_SECONDS", TICK_S)

    async def _stream(self, goal: str) -> AsyncIterator[str]:
        yield _chunk(f"{goal} 看了一半")
        self.started.append(goal)
        if not self._everyone:
            await self._gates.setdefault(goal, asyncio.Event()).wait()
        yield _chunk("，結論：沒問題。")

    def release(self, goal: str | None = None) -> None:
        """放行一個（沒給就全部，含之後才開始的）."""
        self._everyone = self._everyone or goal is None
        gates = self._gates.values() if goal is None else [
            self._gates.setdefault(goal, asyncio.Event())
        ]  # fmt: skip
        for gate in gates:
            gate.set()


def _chunk(text: str) -> str:
    return "data: " + json.dumps({"choices": [{"delta": {"content": text}}]}) + "\n\n"


def background_ctx(session_id: str | None, **extra: Any) -> dict[str, Any]:
    """沒有人在場的那種 ctx（有對話就記下停止的起點）."""
    marks: dict[str, Any] = {TURN_MARK_KEY: running_commands.mark()}
    if session_id:
        rhythm_service.clear_interrupt(session_id)
        marks |= {"session_id": session_id, **stop_baseline(session_id)}
    return {**marks, **extra}


def chat_ctx(session_id: str, person: AgentIdentity = PERSON, **extra: Any) -> dict[str, Any]:
    """人在網頁開的那一輪."""
    return background_ctx(
        session_id,
        **{
            "resumable_stream": True, TURN_STREAM_ID: f"stream-{session_id}",
            "human_principal_id": person.agent_id, "ui_requester": person,
            "identity": SOUL, "is_toukasoul": True, **extra,
        },
    )


@contextlib.asynccontextmanager
async def slots_taken(count: int) -> AsyncIterator[contextlib.AsyncExitStack]:
    """別的對話先占住 ``count`` 個名額；``pop_all`` 可以提早放掉."""
    async with contextlib.AsyncExitStack() as stack:
        for number in range(count):
            key = ("session", f"someone-{number // 8}")
            await stack.enter_async_context(subagent_slots.hold(key, stopped=lambda: False))
        yield stack


async def until(predicate: Any) -> None:
    async with asyncio.timeout(GUARD_S):
        while not predicate():
            await asyncio.sleep(TICK_S)
