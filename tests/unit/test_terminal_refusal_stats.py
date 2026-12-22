"""舊終端通道的拒絕（ADR-0355 第二批 A3）：記進核准卡統計、說法不再提 ToukaUI、拒絕前不廣播.

全部 sandbox：統計換成記錄用的假物件、bash_start 的廣播換成記錄；被拒的指令都沒有執行。
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from src.models.identity import AgentIdentity
from src.routers import terminal as terminal_router
from src.services import tool_errors
from src.tools import terminal as terminal_tool
from src.utils.presence import blocked_call_suggestion

_ACTOR = AgentIdentity.for_role(agent_id="DebugAgent", role="Owner")
_PRESENT = {"resumable_stream": True, "incognito": False}
_SUBAGENT = {"subagent_run": True, "incognito": False}
_HEADLESS = {"incognito": False}
_CHAINED = "mkdir chain-a && mkdir chain-b"


class _StatsSpy:
    def __init__(self) -> None:
        self.blocks: list[tuple[str, str, bool]] = []

    def record_block(self, tool: str, code: str, *, skip: bool) -> None:
        self.blocks.append((tool, code, skip))


@pytest.fixture(autouse=True)
def _clean_async_state():
    terminal_tool.reset_async_state_for_test()
    yield
    terminal_tool.reset_async_state_for_test()


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> _StatsSpy:
    recorder = _StatsSpy()
    monkeypatch.setattr(terminal_tool, "approval_stats", recorder)
    return recorder


@pytest.fixture
def broadcasts(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    seen: list[tuple[Any, ...]] = []
    monkeypatch.setattr(terminal_router, "push_bash_start", lambda *a, **_k: seen.append(a))
    return seen


async def _run(command: str, mode: str, ctx: dict[str, Any]) -> dict[str, Any]:
    result = await terminal_tool.execute_command(
        command=command, identity=_ACTOR, auth_level=mode, _ctx=ctx
    )
    assert tool_errors.is_tool_error(result)
    return json.loads(result)


@pytest.mark.parametrize(
    ("command", "mode", "ctx", "code"),
    [
        (_CHAINED, "YOLO", _PRESENT, "yolo_chained"),
        ("mkdir chain-a; mkdir chain-b", "YOLO", _SUBAGENT, "yolo_chained"),
        ("mkdir thing", "Manual", _HEADLESS, "no_approval_channel"),
        ("mkdir thing", "Manual", _PRESENT, "no_approval_channel"),
        ("mkdir thing", "Manual", _SUBAGENT, "no_approval_channel"),
        # 串接字元只在 YOLO 下算串接升級：Manual 沒人在場的串接指令仍是沒有人能核准
        (_CHAINED, "Manual", _HEADLESS, "no_approval_channel"),
    ],
)
async def test_refusals_are_counted_and_not_broadcast(
    spy: _StatsSpy,
    broadcasts: list[tuple[Any, ...]],
    command: str,
    mode: str,
    ctx: dict[str, Any],
    code: str,
) -> None:
    payload = await _run(command, mode, ctx)
    assert payload["error_class"] == tool_errors.PERMISSION_DENIED
    assert payload["reason"] == "ui_unavailable"  # 原因碼照舊：只改說法
    assert payload["suggestion"] == blocked_call_suggestion(ctx)
    assert "ToukaUI" not in payload["message"]
    assert "no approval card" in payload["message"]
    assert spy.blocks == [("execute_command", code, False)]
    assert broadcasts == []  # 沒跑的指令不出現在畫面上


async def test_yolo_chained_refusal_says_why(spy: _StatsSpy) -> None:
    payload = await _run(_CHAINED, "YOLO", _PRESENT)
    assert "in YOLO mode a command that chains or substitutes commands" in payload["message"]


async def test_yolo_confirm_without_chaining_is_not_called_chained(
    monkeypatch: pytest.MonkeyPatch, spy: _StatsSpy
) -> None:
    """YOLO 的 CONFIRM 只會來自串接升級；萬一不是，記成沒有人能核准，不硬算串接."""
    monkeypatch.setattr(terminal_tool, "_classify_command_strategy", lambda *_a, **_k: "CONFIRM")
    await _run("mkdir thing", "YOLO", _PRESENT)
    assert spy.blocks == [("execute_command", "no_approval_channel", False)]


async def test_unisolated_legacy_refusal_is_counted(
    monkeypatch: pytest.MonkeyPatch, spy: _StatsSpy, broadcasts: list[tuple[Any, ...]]
) -> None:
    async def unisolated(*_a: object, **_k: object) -> SimpleNamespace:
        return SimpleNamespace(grant=SimpleNamespace(policy_level="none"))

    monkeypatch.setattr(terminal_tool, "command_scope", unisolated)
    monkeypatch.setattr(terminal_tool, "_classify_command_strategy", lambda *_a, **_k: "CONFIRM")
    payload = await _run("mkdir thing", "Manual", _PRESENT)
    assert payload["reason"] == "isolation_unavailable"
    assert payload["isolation_reason"] == "legacy_approval_channel"
    assert spy.blocks == [("execute_command", "legacy_unisolated", False)]
    assert broadcasts == []


@pytest.mark.parametrize(("ctx", "skip"), [({"incognito": True}, True), ({}, True)])
async def test_incognito_or_unknown_turns_are_not_counted(
    spy: _StatsSpy, ctx: dict[str, Any], skip: bool
) -> None:
    await _run("mkdir thing", "Manual", ctx)
    assert spy.blocks == [("execute_command", "no_approval_channel", skip)]


async def test_unshowable_command_is_refused_before_the_broadcast_and_not_counted(
    monkeypatch: pytest.MonkeyPatch, spy: _StatsSpy, broadcasts: list[tuple[Any, ...]]
) -> None:
    monkeypatch.setattr(terminal_tool, "_is_touka_ui_available", lambda: True)
    await _run("mkdir a\u2028b", "Manual", _PRESENT)
    assert spy.blocks == []
    assert broadcasts == []


async def test_with_a_legacy_subscriber_the_command_waits_and_is_not_counted(
    monkeypatch: pytest.MonkeyPatch, spy: _StatsSpy, broadcasts: list[tuple[Any, ...]]
) -> None:
    monkeypatch.setattr(terminal_tool, "_is_touka_ui_available", lambda: True)
    result = await terminal_tool.execute_command(
        command=_CHAINED, identity=_ACTOR, auth_level="YOLO", _ctx=_PRESENT
    )
    assert json.loads(result)["status"] == "approval_pending"
    assert spy.blocks == []
    assert len(broadcasts) == 1
