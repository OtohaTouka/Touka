"""開許可算一次人核准：審查員連續擋下的次數歸零（D4a-2，ADR-0374）；累計不歸零，沒開許可的都不變.

「我先離開」立一個旗標，只有照許可送審（和許可期間的工具輪）會用掉它；你自己回來過就收回。
"""

from __future__ import annotations

import copy
import json
from typing import TYPE_CHECKING, Any

import pytest
from src.handlers import react_core
from src.services.auto_reviewer import (
    CODE_BREAKER,
    CODE_BREAKER_TOTAL,
    MAX_CONSECUTIVE_BLOCKS,
    MAX_TOTAL_BLOCKS,
    AutoReviewer,
    BreakerCell,
)
from src.services.rhythm_service import RhythmService
from src.services.turn_spend import follow_permit
from src.utils.presence import (
    PARENT_PRESENCE,
    TURN_BREAKER_SCOPE,
    TURN_PRESENCE,
    TurnPresence,
    take_breaker_reset,
)
from src.utils.turn_notices import NOTICE_REVIEWER_STOPPED

from tests.helpers.away_turn import rig as rig
from tests.support.away import away as away
from tests.support.hook_wiring import clean_approval_state
from tests.support.presence import lapse
from tests.support.review import CountingCompleter, review_request
from tests.support.session_scope import HUMAN, A
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from tests.helpers.away_turn import AwayTurnRig

_ESCALATE = '{"verdict": "escalate", "reason": "not sure"}'
_CONFIG = {"model": "claude-haiku-5-5", "max_tokens": 300, "timeout_s": 7.0}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    yield from clean_approval_state(monkeypatch)


def _cell(rig: AwayTurnRig) -> BreakerCell:
    return rig.ctx[TURN_BREAKER_SCOPE].main


async def _blocked(rig: AwayTurnRig, times: int) -> None:
    """在場時被審查員擋 ``times`` 次（卡片都按不要）."""
    rig.answer(_ESCALATE)
    for _ in range(times):
        await rig.run(approve=False)


# --- 開許可之後 ---------------------------------------------------------------------------------


async def test_opening_forgets_the_blocks_from_while_you_were_here(rig: AwayTurnRig) -> None:
    await _blocked(rig, 2)
    assert (_cell(rig).consecutive, _cell(rig).total) == (2, 2)
    await rig.leave()
    await rig.run()
    assert (_cell(rig).consecutive, _cell(rig).total) == (1, 3)
    assert _cell(rig).tripped_code() is None


async def test_already_tripped_and_then_opened(rig: AwayTurnRig) -> None:
    await _blocked(rig, 3)
    assert _cell(rig).tripped_code() == CODE_BREAKER
    await rig.leave()
    rig.answer('{"verdict": "allow", "reason": "ok"}')
    asked = rig.reviewer.calls
    assert "[EXIT_CODE: 0]" in await rig.run()
    assert rig.reviewer.calls == asked + 1


async def test_opened_while_the_reviewer_was_thinking(rig: AwayTurnRig) -> None:
    """已經離開（許可甲）又被擋 2 次；第 3 次還在想的時候才開乙：這一次從頭算."""
    await rig.leave()
    rig.answer(_ESCALATE)
    await rig.run()
    await rig.run()
    assert _cell(rig).consecutive == 2

    async def _another() -> None:
        await rig.away.service.end("chat", "closed")
        await rig.leave(goal="改做別的")

    rig.reviewer.meanwhile = _another
    await rig.run()
    assert _cell(rig).consecutive == 1


async def test_it_only_counts_once(rig: AwayTurnRig) -> None:
    await rig.leave()
    rig.answer(_ESCALATE)
    for _ in range(MAX_CONSECUTIVE_BLOCKS):
        await rig.run()
    asked = rig.reviewer.calls
    await rig.run()
    assert _cell(rig).tripped_code() == CODE_BREAKER and rig.reviewer.calls == asked


async def test_the_total_is_never_forgotten(rig: AwayTurnRig) -> None:
    await rig.leave()
    _cell(rig).total = MAX_TOTAL_BLOCKS
    await rig.run()
    assert rig.reviewer.calls == 0 and rig.started == []
    assert _cell(rig).tripped_code() == CODE_BREAKER_TOTAL


async def test_coming_back_takes_it_away(rig: AwayTurnRig) -> None:
    """離開 → 回來 → 放著滿 1 小時：不是你剛開的，不歸零."""
    await rig.leave()
    rig.come_back()
    _cell(rig).consecutive = 2
    lapse(rig.clock)
    rig.answer(_ESCALATE)
    await rig.run()
    assert _cell(rig).consecutive == 3


async def test_opening_when_you_had_already_left(rig: AwayTurnRig) -> None:
    """先按「我先離開」、旗標用掉之後才開許可：再立一次."""
    rig.step_out()
    assert take_breaker_reset(rig.ctx) is True
    _cell(rig).consecutive = 3
    await rig.leave()
    assert "[EXIT_CODE: 0]" in await rig.run()


@pytest.mark.parametrize("permit", [True, False], ids=["permit", "no-permit"])
async def test_the_loop_says_the_reviewer_stopped_it(rig: AwayTurnRig, monkeypatch, permit) -> None:
    """照許可做事時擋下太多次：收尾前說一次原因；沒有許可的不收尾，也不說."""
    rhythm = RhythmService()
    rhythm.initialize_session("away", 0)
    monkeypatch.setattr(react_core, "rhythm_service", rhythm)
    monkeypatch.setattr(react_core.autonomy_service, "is_over_budget", lambda _identity: False)
    if permit:
        await rig.leave()
    else:
        rig.step_out()
    assert take_breaker_reset(rig.ctx) is True  # 離開那一次的歸零已經用掉
    _cell(rig).consecutive = MAX_CONSECUTIVE_BLOCKS
    await follow_permit(rig.ctx)
    lines, reason = react_core._round_budget(A, "away", rig.ctx, react_core._LapseWatch())
    said = [json.loads(line.removeprefix("data: ")) for line in lines]
    texts = [event["text"] for event in said if event.get("kind") == NOTICE_REVIEWER_STOPPED]
    if permit:
        assert texts == ["⚠️ 審查員擋下太多次，進行最後總結。"]
        assert reason == "審查員擋下太多次"
    else:
        assert (texts, reason) == ([], None)


# --- 沒開許可的都不變 ---------------------------------------------------------------------------


async def test_leaving_without_a_permit_changes_no_count(rig: AwayTurnRig) -> None:
    """全域 ``headless_terminal`` 送審的（不在專用空間）：旗標還在，沒有人用掉."""
    rig.step_out()
    cell, completer = BreakerCell(), CountingCompleter(_ESCALATE)
    cell.consecutive = 2
    config = {**_CONFIG, "headless_terminal": True}
    reviewer = AutoReviewer(completer, config_loader=lambda: config)
    await reviewer.review(A, review_request(human_present=False, breaker=cell))
    assert cell.consecutive == 3
    assert take_breaker_reset(rig.ctx) is True


async def test_a_review_while_you_are_here_does_not_use_it(rig: AwayTurnRig) -> None:
    rig.answer(_ESCALATE)
    _cell(rig).consecutive = 2
    rig.clock.reset_breaker = True
    await rig.run(approve=False)
    assert _cell(rig).consecutive == 3 and rig.clock.reset_breaker is True


# --- 旗標 ---------------------------------------------------------------------------------------


def _press(rig: AwayTurnRig, *presses: str) -> bool:
    for press in presses:
        rig.step_out() if press == "leave" else rig.come_back()
    return take_breaker_reset(rig.ctx)


async def test_who_sets_it_and_who_takes_it(rig: AwayTurnRig) -> None:
    assert take_breaker_reset(rig.ctx) is False
    assert _press(rig, "leave") is True
    assert take_breaker_reset(rig.ctx) is False  # 只算一次
    assert _press(rig, "leave") is True  # 已經離開再按一次也立
    assert _press(rig, "leave", "back") is False


@pytest.mark.parametrize("clock", [None, {"reset_breaker": True}, True])
def test_only_a_real_clock_of_this_turn(clock: Any) -> None:
    ctx: dict[str, Any] = {
        TURN_PRESENCE: clock,
        PARENT_PRESENCE: TurnPresence(last_action_at=0, reset_breaker=True),
    }
    assert take_breaker_reset(ctx) is False
    assert ctx[PARENT_PRESENCE].reset_breaker is True  # 子代理不能用掉派它那一輪的


def test_a_copied_context_uses_the_same_one() -> None:
    clock = TurnPresence(last_action_at=0, reset_breaker=True)
    copied = copy.deepcopy({TURN_PRESENCE: clock, "who": HUMAN.agent_id})
    assert take_breaker_reset(copied) is True and clock.reset_breaker is False
