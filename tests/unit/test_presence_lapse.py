"""「在場」看最後一次操作（ADR-0366）：時鐘、降級、模式封頂的純函式。

不碰 singleton、不 patch 時間：每個判斷都直接傳 ``now``。
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from src.models.context import PipelineContext
from src.utils.presence import (
    PARENT_PRESENCE,
    PRESENCE_LAPSE_SECONDS,
    TURN_PRESENCE,
    TurnPresence,
    attended_now,
    clock_for_subagent,
    commands_attended,
    commands_lapsed,
    effective_auth_level,
    is_human_present,
    lapse_in_seconds,
    presence_lapsed,
    subagent_project_commands,
    turn_lapsed,
)

_NOW = 1_800_000_000.0


def _turn(**extra: Any) -> dict[str, Any]:
    """有人在場的聊天那一輪（時鐘剛操作過）。"""
    ctx: dict[str, Any] = {"resumable_stream": True, "session_id": "s-1", "auth_level": "Auto"}
    ctx[TURN_PRESENCE] = TurnPresence(last_action_at=_NOW)
    ctx.update(extra)
    return ctx


def test_lapses_exactly_at_one_hour() -> None:
    ctx = _turn()
    assert PRESENCE_LAPSE_SECONDS == 3600
    assert not presence_lapsed(ctx, _NOW + 3599)
    assert attended_now(ctx, _NOW + 3599)
    assert presence_lapsed(ctx, _NOW + 3600)
    assert turn_lapsed(ctx, _NOW + 3600)
    assert not attended_now(ctx, _NOW + 3600)


def test_left_lapses_at_once() -> None:
    ctx = _turn()
    ctx[TURN_PRESENCE].left = True
    assert presence_lapsed(ctx, _NOW)
    assert lapse_in_seconds(ctx[TURN_PRESENCE], _NOW) == 0.0


@pytest.mark.parametrize("clock", [None, "x", 12.0, {"last_action_at": _NOW}])
def test_missing_or_foreign_clock_counts_as_lapsed(clock: object) -> None:
    ctx = _turn()
    ctx[TURN_PRESENCE] = clock
    assert presence_lapsed(ctx, _NOW)
    assert turn_lapsed(ctx, _NOW)
    assert not attended_now(ctx, _NOW)


def test_no_clock_key_counts_as_lapsed() -> None:
    ctx = _turn()
    del ctx[TURN_PRESENCE]
    assert turn_lapsed(ctx, _NOW)


@pytest.mark.parametrize("flag", ["heartbeat_run", "dispatch_run", "subagent_run"])
def test_unattended_runs_are_never_attended_nor_turn_lapsed(flag: str) -> None:
    ctx = _turn(**{flag: True})
    assert not attended_now(ctx, _NOW)
    assert not turn_lapsed(ctx, _NOW + 10 * PRESENCE_LAPSE_SECONDS)
    plain = {"session_id": "s-1"}  # 沒有 resumable_stream（心跳、叫醒）
    assert not attended_now(plain, _NOW)
    assert not turn_lapsed(plain, _NOW)


def test_subagent_reads_only_the_parent_clock() -> None:
    parent = TurnPresence(last_action_at=_NOW)
    sub = {
        "resumable_stream": True,
        "subagent_run": True,
        # 從父 ctx 複製來的那一格是新鮮的，但子代理不看它
        TURN_PRESENCE: TurnPresence(last_action_at=_NOW + 3 * PRESENCE_LAPSE_SECONDS),
        PARENT_PRESENCE: parent,
    }
    assert not presence_lapsed(sub, _NOW + 10)
    assert presence_lapsed(sub, _NOW + PRESENCE_LAPSE_SECONDS)
    sub[PARENT_PRESENCE] = None
    assert presence_lapsed(sub, _NOW)


def test_copies_share_the_same_clock() -> None:
    clock = TurnPresence(last_action_at=_NOW)
    assert copy.copy(clock) is clock
    assert copy.deepcopy(clock) is clock
    ctx = PipelineContext(**{TURN_PRESENCE: clock})
    assert ctx.model_copy()[TURN_PRESENCE] is clock
    assert ctx.model_copy(deep=True)[TURN_PRESENCE] is clock
    assert copy.deepcopy({"k": clock})["k"] is clock


@pytest.mark.parametrize("mode", ["YOLO", "FullYOLO"])
def test_yolo_is_capped_to_auto_only_while_lapsed(mode: str) -> None:
    ctx = _turn(auth_level=mode)
    assert effective_auth_level(ctx, _NOW) == mode
    assert effective_auth_level(ctx, _NOW + PRESENCE_LAPSE_SECONDS) == "Auto"
    stored = ctx["auth_level"]
    assert stored == mode  # 不寫回 ctx
    ctx[TURN_PRESENCE].last_action_at = _NOW + PRESENCE_LAPSE_SECONDS  # 又操作了一次
    assert effective_auth_level(ctx, _NOW + PRESENCE_LAPSE_SECONDS) == mode


@pytest.mark.parametrize("mode", ["Manual", "Auto", "SafeAuto", None])
def test_other_modes_come_back_unchanged(mode: object) -> None:
    ctx = _turn(auth_level=mode)
    assert effective_auth_level(ctx, _NOW + PRESENCE_LAPSE_SECONDS) == mode


def test_a_mode_given_by_the_tool_is_capped_too() -> None:
    """互審的模式來自工具參數，不在 ctx 裡：一樣封頂、一樣不寫回。"""
    ctx = _turn()
    del ctx["auth_level"]
    assert effective_auth_level(ctx, _NOW, level="YOLO") == "YOLO"
    assert effective_auth_level(ctx, _NOW + PRESENCE_LAPSE_SECONDS, level="YOLO") == "Auto"
    assert effective_auth_level(ctx, _NOW + PRESENCE_LAPSE_SECONDS, level="Auto") == "Auto"
    assert "auth_level" not in ctx


def test_missing_mode_reads_manual() -> None:
    ctx = _turn()
    del ctx["auth_level"]
    assert effective_auth_level(ctx, _NOW + PRESENCE_LAPSE_SECONDS) == "Manual"


def test_heartbeat_and_its_subagents_are_not_capped() -> None:
    heartbeat = {"heartbeat_run": True, "auth_level": "YOLO"}
    assert effective_auth_level(heartbeat, _NOW) == "YOLO"
    sub = {"subagent_run": True, "auth_level": "YOLO", PARENT_PRESENCE: None}
    assert effective_auth_level(sub, _NOW) == "YOLO"


def test_subagent_of_a_lapsed_turn_is_capped() -> None:
    parent = TurnPresence(last_action_at=_NOW)
    sub = {"subagent_run": True, "auth_level": "YOLO", PARENT_PRESENCE: parent}
    assert effective_auth_level(sub, _NOW) == "YOLO"
    assert effective_auth_level(sub, _NOW + PRESENCE_LAPSE_SECONDS) == "Auto"


def test_lapse_in_seconds_is_a_float_never_below_zero() -> None:
    clock = TurnPresence(last_action_at=int(_NOW))  # type: ignore[arg-type]
    value = lapse_in_seconds(clock, _NOW + 10)
    assert isinstance(value, float)
    assert value == PRESENCE_LAPSE_SECONDS - 10
    assert lapse_in_seconds(clock, _NOW + 5 * PRESENCE_LAPSE_SECONDS) == 0.0


def test_commands_attended_needs_a_fresh_clock() -> None:
    ctx = _turn()
    assert commands_attended(ctx, _NOW)
    assert not commands_attended(ctx, _NOW + PRESENCE_LAPSE_SECONDS)
    parent = TurnPresence(last_action_at=_NOW)
    sub = {"subagent_run": True, "subagent_project_commands": True, PARENT_PRESENCE: parent}
    assert commands_attended(sub, _NOW)
    assert not commands_attended(sub, _NOW + PRESENCE_LAPSE_SECONDS)


def test_narrow_switch_is_not_opened_from_a_lapsed_turn() -> None:
    ctx = _turn()
    assert is_human_present(ctx)

    def opened(now: float) -> bool:
        return subagent_project_commands(
            ctx, dedicated=True, read_only=False, stream_id="st-1", now=now
        )

    assert opened(_NOW)
    assert not opened(_NOW + PRESENCE_LAPSE_SECONDS)


def test_a_subagent_gets_the_same_clock_or_a_lapsed_one() -> None:
    """派出時：同一個時鐘；有人在場卻讀不到時鐘的給已降級的（不給 None，否則不封頂）."""
    ctx = _turn()
    assert clock_for_subagent(ctx) is ctx[TURN_PRESENCE]
    broken = {**ctx, TURN_PRESENCE: None}
    given = clock_for_subagent(broken)
    assert isinstance(given, TurnPresence)
    sub = {"subagent_run": True, "auth_level": "YOLO", PARENT_PRESENCE: given}
    assert effective_auth_level(sub, _NOW) == "Auto"
    assert clock_for_subagent({"heartbeat_run": True}) is None


def test_commands_lapsed_only_when_the_lapse_is_the_reason() -> None:
    ctx = _turn()
    assert not commands_lapsed(ctx, _NOW)
    assert commands_lapsed(ctx, _NOW + PRESENCE_LAPSE_SECONDS)
    assert not commands_lapsed({"heartbeat_run": True}, _NOW)  # 心跳本來就沒人在場
    parent = TurnPresence(last_action_at=_NOW)
    sub = {"subagent_run": True, "subagent_project_commands": True, PARENT_PRESENCE: parent}
    assert commands_lapsed(sub, _NOW + PRESENCE_LAPSE_SECONDS)
    assert not commands_lapsed({"subagent_run": True, PARENT_PRESENCE: None}, _NOW)
