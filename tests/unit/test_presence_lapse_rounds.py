"""降級後的工具輪（ADR-0366）：從降級那一刻起最多再跑沒人在場的 50 輪；恢復就回到原本的額度。

檢查在不限輪數的判斷之前，不然不限輪數的一輪永遠不停。收尾的說法是降級的那一種，不是「0 輪」。
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from src.handlers import react_core
from src.services.rhythm_service import HEADLESS_FALLBACK_ROUNDS, RhythmService
from src.services.turn_spend import TURN_SPEND, TurnSpend
from src.utils.away_permit import PermitMeter, PermitRules
from src.utils.presence import PARENT_PRESENCE, TURN_PRESENCE
from src.utils.turn_notices import (
    NOTICE_PRESENCE_LAPSED,
    NOTICE_PRESENCE_RESTORED,
    NOTICE_PRESENCE_ROUNDS_EXHAUSTED,
    NOTICE_ROUNDS_EXHAUSTED,
)

from tests.support.presence import fresh, lapse


def _rounds(rhythm: RhythmService, request_id: str, cap: int | None, n: int) -> list[bool]:
    return [rhythm.consume_round(request_id, lapse_cap=cap) for _ in range(n)]


def test_an_unlimited_turn_stops_after_fifty_lapsed_rounds_and_comes_back():
    rhythm = RhythmService()
    rhythm.initialize_session("r1", 0)  # 有人在場：不限
    assert all(_rounds(rhythm, "r1", None, 500))
    assert all(_rounds(rhythm, "r1", HEADLESS_FALLBACK_ROUNDS, 50))
    assert rhythm.consume_round("r1", lapse_cap=HEADLESS_FALLBACK_ROUNDS) is False  # 第 51 輪
    assert rhythm.lapse_used("r1") == 50
    assert rhythm.consume_round("r1") is True  # 你回來了：回到不限
    assert rhythm.lapse_used("r1") == 0
    assert all(_rounds(rhythm, "r1", HEADLESS_FALLBACK_ROUNDS, 50))  # 再降級：重新給 50 輪
    assert rhythm.consume_round("r1", lapse_cap=HEADLESS_FALLBACK_ROUNDS) is False


def test_a_larger_cap_is_honoured():
    rhythm = RhythmService()
    rhythm.initialize_session("r2", 0)
    assert all(_rounds(rhythm, "r2", 200, 200))
    assert rhythm.consume_round("r2", lapse_cap=200) is False


def test_a_configured_budget_still_counts_while_lapsed():
    rhythm = RhythmService()
    rhythm.initialize_session("r3", 30)
    assert all(_rounds(rhythm, "r3", HEADLESS_FALLBACK_ROUNDS, 30))
    assert rhythm.consume_round("r3", lapse_cap=HEADLESS_FALLBACK_ROUNDS) is False
    assert rhythm.lapse_used("r3") == 31  # 原本的額度先用完
    assert rhythm.get_used_rounds("r3") == 30


def test_the_lapse_count_is_forgotten_when_the_turn_ends():
    rhythm = RhythmService()
    rhythm.initialize_session("r4", 0)
    _rounds(rhythm, "r4", 5, 5)
    rhythm.forget_lapse("r4")
    assert rhythm.lapse_used("r4") == 0
    _rounds(rhythm, "r4", 5, 3)
    rhythm.reload_all()
    assert rhythm.lapse_used("r4") == 0


@pytest.fixture
def rhythm(monkeypatch) -> RhythmService:
    svc = RhythmService()
    monkeypatch.setattr(react_core, "rhythm_service", svc)
    monkeypatch.setattr(react_core.autonomy_service, "is_over_budget", lambda _identity: False)
    return svc


def _kinds(lines: list[str]) -> list[tuple[str, Any]]:
    out = []
    for line in lines:
        body = json.loads(line.removeprefix("data: ").strip())
        if body.get("type") == "turn_notice":
            out.append((body["kind"], body["params"].get("rounds")))
    return out


def test_the_loop_says_when_it_lapses_comes_back_and_runs_out(rhythm):
    clock = fresh()
    ctx = {"resumable_stream": True, TURN_PRESENCE: clock}
    rhythm.initialize_session("loop", 0)
    watch = react_core._LapseWatch()
    lines, reason = react_core._round_budget(None, "loop", ctx, watch)
    assert (_kinds(lines), reason) == ([], None)
    lapse(clock)
    lines, reason = react_core._round_budget(None, "loop", ctx, watch)
    assert (_kinds(lines), reason) == ([(NOTICE_PRESENCE_LAPSED, None)], None)
    for _ in range(HEADLESS_FALLBACK_ROUNDS - 1):
        lines, reason = react_core._round_budget(None, "loop", ctx, watch)
        assert (lines, reason) == ([], None)
    lines, reason = react_core._round_budget(None, "loop", ctx, watch)  # 第 51 輪
    assert _kinds(lines) == [(NOTICE_PRESENCE_ROUNDS_EXHAUSTED, 50)]
    assert reason == "改用沒人在場的規則後，沒人在場的 50 輪已用完"
    clock.last_action_at += 3600  # 你又操作了
    lines, reason = react_core._round_budget(None, "loop", ctx, watch)
    assert (_kinds(lines), reason) == ([(NOTICE_PRESENCE_RESTORED, None)], None)


def test_a_finite_budget_keeps_its_own_wording(rhythm):
    ctx = {"resumable_stream": True, TURN_PRESENCE: fresh(idle=3600)}
    rhythm.initialize_session("fin", 1)
    watch = react_core._LapseWatch()
    react_core._round_budget(None, "fin", ctx, watch)
    lines, reason = react_core._round_budget(None, "fin", ctx, watch)
    assert _kinds(lines) == [(NOTICE_ROUNDS_EXHAUSTED, 1)]
    assert reason == "工具輪額度已盡（1 輪）"


def _permit(max_rounds: int) -> PermitRules:
    return PermitRules("p", "做完", "/f", max_rounds, 10.0, 4e9, PermitMeter(0.0))


def test_a_permit_gives_its_own_rounds(rhythm):
    """離開許可（ADR-0374）：許可 200 輪，第 201 輪收尾；中途結束而且已超過 50 輪，下一輪就收尾."""
    clock, watch = fresh(), react_core._LapseWatch()
    clock.left = True
    for ends_at, rounds in ((None, 200), (60, 60)):
        ledger = TurnSpend(None)
        ctx = {"resumable_stream": True, TURN_PRESENCE: clock, TURN_SPEND: ledger}
        ledger.follow(_permit(200), clock)
        rhythm.initialize_session("away", 0)
        for used in range(rounds):
            assert react_core._round_budget(None, "away", ctx, watch)[1] is None, used
        if ends_at is not None:
            ledger.follow(None, clock)
        lines, reason = react_core._round_budget(None, "away", ctx, watch)
        cap = HEADLESS_FALLBACK_ROUNDS if ends_at else 200
        assert _kinds(lines) == [(NOTICE_PRESENCE_ROUNDS_EXHAUSTED, cap)]
        assert reason == f"改用沒人在場的規則後，沒人在場的 {cap} 輪已用完"
        rhythm.forget_lapse("away")


def test_a_permit_does_not_lift_a_configured_budget(rhythm):
    clock, ledger = fresh(), TurnSpend(None)
    clock.left = True
    ledger.follow(_permit(200), clock)
    ctx = {"resumable_stream": True, TURN_PRESENCE: clock, TURN_SPEND: ledger}
    rhythm.initialize_session("limited", 2)
    watch = react_core._LapseWatch()
    reasons = [react_core._round_budget(None, "limited", ctx, watch)[1] for _ in range(3)]
    assert reasons == [None, None, "工具輪額度已盡（2 輪）"]


@pytest.mark.parametrize(
    "ctx",
    [
        {"heartbeat_run": True, "enable_autonomy": True},
        {"resumable_stream": True, "subagent_run": True, PARENT_PRESENCE: fresh(idle=3600)},
    ],
)
def test_heartbeats_and_subagents_never_see_the_lapse(rhythm, ctx):
    rhythm.initialize_session("hb", 0)
    watch = react_core._LapseWatch()
    for _ in range(HEADLESS_FALLBACK_ROUNDS + 5):
        lines, reason = react_core._round_budget(None, "hb", ctx, watch)
        assert (lines, reason) == ([], None)
    assert rhythm.lapse_used("hb") == 0
