"""離開許可期間的花費與工具輪（D4a-2，ADR-0374）：指令、花費、工具輪用同一個答案.

- 在場花的算在這一輪的上限，離開後照許可花的算在許可的總額，兩段不混。
- 許可用不到（以 Manual 開始、帳號或專案變了、讀不到、到期、結束）就回到這一輪原本的上限與 50 輪。
- 花完、算不出來都停在送出下一步之前。

跑真的主迴圈，上游是預排的回應；許可服務、SQLite（tmp_path）是真的，使用者清單是假人。全部離線。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import aiosqlite
import pytest
from characterization.harness import make_ctx
from src.adapters.schemas import OpenAIChatRequest
from src.handlers import react_core
from src.handlers.adapters.base import RoundError
from src.models.session_persistence import UiGenerationStopped
from src.services import away_permits as service_module
from src.services import turn_spend
from src.services.auto_reviewer import BreakerScope
from src.services.context_room import ContextRoom
from src.services.live_account import AccountUnknownError
from src.services.rhythm_service import HEADLESS_FALLBACK_ROUNDS
from src.services.turn_spend import TURN_SPEND, TurnSpend, follow_permit, rounds_while_away
from src.utils import away_permits_db
from src.utils.away_permit import AWAY_PERMIT, PermitMeter, PermitRules
from src.utils.presence import (
    PARENT_BREAKER_SCOPE,
    PARENT_PRESENCE,
    TURN_BREAKER_SCOPE,
    TURN_PRESENCE,
)
from src.utils.turn_notices import NOTICE_REVIEWER_STOPPED

from tests.support.away import (
    CHAT,
    GOAL,
    OTHER_PROJECT,
    OWNER,
    execute,
    install_service,
    permit_rows,
)
from tests.support.away import away as away
from tests.support.presence import fresh
from tests.support.session_scope import HUMAN
from tests.support.session_scope import scope_db as scope_db
from tests.support.web_turn import install_buffer, web_turn

from .harness import reset_rhythm
from .test_turn_spend import MODEL, STEP_USD, Turn, Upstream, reply, tools

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from tests.support.away import Away

    type Act = Callable[["AwayRun"], Awaitable[object]]

REQUEST = "req-away"


class AwayRun(Turn):
    """主人的網頁那一輪；``at`` 是第幾個工具跑的時候做什麼."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, away: Away) -> None:
        super().__init__(monkeypatch)
        self.away, self.monkeypatch = away, monkeypatch
        self.at: dict[int, Act] = {}
        self.busy_at: int | None = None  # 第幾次送出廠商忙線
        self.cut_at: int | None = None  # 第幾次送出寫到輸出上限被切斷
        self.ctx: dict[str, Any] = {}
        self.on_tool = self._act
        # 每一步的用量大到會想整理，而整理自己也會重查：關掉，才測得到送出前的那一次
        monkeypatch.setattr(ContextRoom, "needs_compaction", lambda _self: False)

    async def _act(self, _name: str, _ctx: dict[str, Any]) -> None:
        act = self.at.get(len(self.ran))
        if act is not None:
            await act(self)

    async def leave(self, **permit: Any) -> None:
        """開一張許可並離開."""
        await self.away.open(**permit)
        self.ctx[TURN_PRESENCE].left = self.ctx[TURN_PRESENCE].reset_breaker = True

    def back(self) -> None:
        self.ctx[TURN_PRESENCE].left = False

    async def visit(self) -> None:
        """回來一下又離開（和端點同一個入口），中間沒有跑到工具輪的預算閘."""
        assert self.buffer.note_owner_action(CHAT, self.entry.stream_id, HUMAN)
        assert self.buffer.note_owner_left(CHAT, self.entry.stream_id, HUMAN)

    async def go(self, steps: int, *, cap: float | None = None, **extra: Any) -> TurnSpend:
        """``steps`` 個工具輪之後回覆；停在哪裡看 ``sent``."""
        answers: list[Any] = [*(tools() for _ in range(steps)), reply()]
        if self.busy_at is not None:
            busy = RoundError("busy", retry_note="busy", error_type="overloaded")
            answers.insert(self.busy_at - 1, busy)
        if self.cut_at is not None:  # 用量也大到像放不下了：不擋，才輪得到輪數
            self.monkeypatch.setattr(ContextRoom, "over", lambda _self: False)
            half = reply("前半")
            half["choices"][0]["finish_reason"] = "length"
            answers.insert(self.cut_at - 1, half)
        self.upstream = Upstream(answers)
        self.buffer = install_buffer(self.monkeypatch)
        self.entry, _clock, fields = await web_turn(
            self.buffer, session_id=CHAT, owner=HUMAN, persistent=True
        )
        self.ctx = make_ctx(REQUEST, CHAT, model=MODEL) | fields | {
            "ui_authorized": True, "ui_requester": HUMAN, "auth_level": "Auto",
            AWAY_PERMIT: self.away.service.handle(CHAT, HUMAN.agent_id),
            TURN_SPEND: TurnSpend(cap), **extra,
        }  # fmt: skip
        reset_rhythm(REQUEST, CHAT)
        request = OpenAIChatRequest(model=MODEL, messages=[{"role": "user", "content": "做事"}])
        try:
            async for chunk in react_core.run_react_loop(self.upstream, request, self.ctx):
                if chunk.startswith("data: {"):
                    self.events.append(json.loads(chunk[6:]))
        except UiGenerationStopped as stopped:
            self.stopped = stopped
        finally:
            reset_rhythm(REQUEST, CHAT)
        return self.ctx[TURN_SPEND]

    @property
    def sent(self) -> int:
        return len(self.upstream.snapshots)

    def capped(self) -> bool:
        return self.ctx.get("model_error_type") == "turn_spend_cap"


@pytest.fixture
def run(away: Away, monkeypatch: pytest.MonkeyPatch) -> AwayRun:
    install_service(monkeypatch, away.service)
    return AwayRun(monkeypatch, away)


async def on_permit() -> float:
    (row,) = await permit_rows()
    return row["spent_usd"]


def steps(count: float) -> Any:
    return pytest.approx(count * STEP_USD, abs=1e-4)


# --- 兩段分開算 -----------------------------------------------------------------------------------


async def test_what_was_spent_before_leaving_is_not_on_the_permit(run: AwayRun) -> None:
    run.at[2] = AwayRun.leave
    ledger = await run.go(5, cap=STEP_USD * 2.5)
    assert run.sent == 6 and not run.capped()  # 離開後超過這一輪的上限也繼續
    assert ledger.spent_usd == steps(6)
    assert await on_permit() == steps(4)  # 最後那一步是這一輪結束時補寫的


async def test_a_permit_opened_during_the_tools_counts_before_the_next_send(run: AwayRun) -> None:
    """在場那一段已經到上限：工具跑的時候才開的，下一步送出前就算數."""
    run.at[1] = AwayRun.leave
    await run.go(3, cap=STEP_USD / 2)
    assert run.sent == 4 and not run.capped()
    assert await on_permit() == steps(3)


async def test_a_permit_opened_while_the_vendor_is_busy_counts_for_the_next_try(
    run: AwayRun,
) -> None:
    """等廠商可能很久：等的時候開的，重送那一次就照許可."""

    async def left(turn: AwayRun) -> None:
        turn.ctx[TURN_PRESENCE].left = True

    async def opens(_seconds: float) -> None:
        if not await permit_rows():
            await run.away.open()

    run.at[1], run.busy_at = left, 2
    run.monkeypatch.setattr(react_core, "_retry_sleep", opens)
    await run.go(2)
    assert run.sent == 4 and await on_permit() == steps(2)


async def test_leaving_without_a_permit_keeps_the_cap(run: AwayRun) -> None:
    async def only_leave(turn: AwayRun) -> None:
        turn.ctx[TURN_PRESENCE].left = True

    run.at[1] = only_leave
    await run.go(5, cap=STEP_USD * 1.5)
    assert run.sent == 2 and run.capped()


async def test_a_permit_opened_but_still_here_changes_nothing(run: AwayRun) -> None:
    run.at[1] = lambda turn: turn.away.open()
    await run.go(5, cap=STEP_USD * 1.5)
    assert run.sent == 2 and run.capped() and await on_permit() == 0


@pytest.mark.parametrize("cap", [None, STEP_USD * 1.5])
async def test_it_stops_when_the_permit_is_spent(run: AwayRun, cap: float | None) -> None:
    """沒開每輪上限時也停；在場那一段還有剩也不能接著花."""
    run.at[1] = lambda turn: turn.leave(max_total_usd=STEP_USD * 2.5)
    ledger = await run.go(9, cap=cap)
    assert run.sent == 4 and run.capped()
    assert ledger.spent_usd == steps(4)
    assert await run.away.ended() == (True, "spent") and await on_permit() == steps(3)


async def test_a_maximum_lowered_below_what_was_spent_also_stops(run: AwayRun) -> None:
    """管理員把這個帳號的上限調到比已花少：和花完一樣，不接著花在場那一段（沒開每輪上限也停）."""

    async def lower(turn: AwayRun) -> None:
        listed = {OWNER: {"max_total_usd": 1}}
        turn.away.configure({"enabled": True, "accounts": listed})

    run.at = {1: lambda turn: turn.leave(max_total_usd=20), 5: lower}
    await run.go(9)
    assert run.sent == 5 and run.capped()
    assert await run.away.ended() == (True, "spent") and await on_permit() == steps(4)


async def test_coming_back_goes_on_with_the_turns_own_cap(run: AwayRun) -> None:
    async def back(turn: AwayRun) -> None:
        turn.back()

    run.at = {1: AwayRun.leave, 3: back}
    await run.go(9, cap=STEP_USD * 2.5)
    # 第 1 步在場、第 2～3 步照許可、第 4～5 步在場：3 步超過 2.5
    assert run.sent == 5 and run.capped() and await on_permit() == steps(2)


@pytest.mark.parametrize("how", ["expired", "closed", "switched_off"])
async def test_after_it_ends_the_turns_own_cap_is_back(run: AwayRun, how: str) -> None:
    async def finish(turn: AwayRun) -> None:
        if how == "expired":
            turn.away.now += 3600
        elif how == "closed":
            await turn.away.service.end(CHAT, "closed")
        else:
            turn.away.configure({"enabled": False, "accounts": {}})

    run.at = {1: lambda turn: turn.leave(hours=1), 4: finish}
    await run.go(9, cap=STEP_USD * 1.5)
    assert run.sent == 5 and run.capped()  # 第 5 步算在場：2 步超過 1.5
    assert await on_permit() == steps(3)


@pytest.mark.parametrize("why", ["manual", "unknown_account", "project", "other_turn"])
async def test_when_commands_cannot_use_it_neither_can_the_money(run: AwayRun, why: str) -> None:
    async def leave_then_change(turn: AwayRun) -> None:
        await turn.leave()
        if why == "unknown_account":
            turn.away.users.clear()
        elif why == "project":
            await execute("UPDATE user_sessions SET project_id = ?", OTHER_PROJECT)
        elif why == "other_turn":
            turn.ctx["turn_stream_id"] = "replaced"

    run.at[1] = leave_then_change
    await run.go(9, cap=STEP_USD * 1.5, **({"auth_level": "Manual"} if why == "manual" else {}))
    assert run.sent == 2 and run.capped() and await on_permit() == 0


async def test_a_cost_that_is_not_a_number_ends_it_for_good(
    run: AwayRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def leave_then_break(turn: AwayRun) -> None:
        await turn.leave()
        monkeypatch.setattr(turn_spend, "usage_cost_usd", lambda *_a, **_k: float("nan"))

    run.at[1] = leave_then_break
    await run.go(9)
    assert run.sent == 2 and run.capped()
    assert await run.away.ended() == (True, "spent")
    run.away.restart()
    assert await run.away.valid() is None


async def test_an_amount_that_could_not_be_saved_is_kept(
    run: AwayRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_a: object) -> bool:
        raise aiosqlite.OperationalError

    with monkeypatch.context() as patched:
        patched.setattr(away_permits_db, "save_spent", broken)
        run.at[1] = AwayRun.leave
        await run.go(3)
    assert run.sent == 4 and run.stopped is None and await on_permit() == 0
    assert (await run.away.valid()).meter.spent_usd == steps(3)
    assert await on_permit() == steps(3)


def _users_unreadable(run: AwayRun, times: int) -> Act:
    """接下來 ``times`` 次讀不到使用者檔."""
    real, left = service_module.live_person, [times]

    def person(*args: Any) -> Any:
        if left[0] > 0:
            left[0] -= 1
            raise AccountUnknownError
        return real(*args)

    async def act(_run: AwayRun) -> None:
        run.monkeypatch.setattr(service_module, "live_person", person)

    return act


async def test_what_is_spent_while_unsure_still_goes_on_the_permit(run: AwayRun) -> None:
    """查不到只是這一次不能跑指令：錢照樣記在許可，總額也照樣擋（沒開每輪上限）."""
    run.at = {1: lambda turn: turn.leave(max_total_usd=STEP_USD * 3.5),
              2: _users_unreadable(run, 99)}  # fmt: skip
    await run.go(9)
    assert run.sent == 5 and run.capped()  # 在場 1 步＋許可 4 步
    assert await on_permit() == steps(4)


async def test_not_knowing_once_does_not_wrap_the_turn_up(run: AwayRun) -> None:
    run.monkeypatch.setattr(react_core, "HEADLESS_FALLBACK_ROUNDS", 1)
    run.at = {1: lambda turn: turn.leave(max_rounds=100), 3: _users_unreadable(run, 2)}
    await run.go(6)
    assert len(run.ran) == 6


async def test_the_cap_on_the_screen_is_never_below_what_was_spent(run: AwayRun) -> None:
    run.at[2] = lambda turn: turn.leave(max_total_usd=STEP_USD * 10)
    await run.go(5, cap=STEP_USD * 2.5)
    shown = [(event["cost"], event["cap"]) for event in run.progress("turn_spend")]
    assert all(cost <= cap for cost, cap in shown)
    assert shown[0][1] == steps(2.5)
    assert shown[-1] == (steps(6), steps(12))  # 在場 2 步＋許可的 10 步


# --- 工具輪 ---------------------------------------------------------------------------------------


async def test_the_rounds_are_the_permits(run: AwayRun) -> None:
    run.at[1] = lambda turn: turn.leave(max_rounds=3)
    run.monkeypatch.setattr(react_core, "HEADLESS_FALLBACK_ROUNDS", 1)
    await run.go(9)
    assert len(run.ran) == 4 and run.stopped is None  # 第 5 個工具輪改成無工具的收尾
    kinds = [event.get("kind") for event in run.events if event.get("type") == "turn_notice"]
    assert "presence_rounds_exhausted" in kinds


async def _step_out(run: AwayRun) -> None:
    """只按「我先離開」，沒開許可."""
    assert run.buffer.note_owner_left(CHAT, run.entry.stream_id, HUMAN)


async def _another_permit(run: AwayRun) -> None:
    await run.away.service.end(CHAT, "closed")
    await run.away.open(max_rounds=3)


@pytest.mark.parametrize(
    "again", [lambda run: run.away.open(max_rounds=3), AwayRun.visit, _another_permit]
)
async def test_every_departure_and_every_permit_starts_the_rounds_again(
    run: AwayRun, again: Act
) -> None:
    """離開之後才從手機開、回來一下又離開、換一張：都是完整的 3 輪，不接著上次用掉的."""
    opened_later = again not in (AwayRun.visit, _another_permit)
    first: Act = _step_out if opened_later else (lambda run: run.leave(max_rounds=3))
    run.at = {1: first, 3: again}
    await run.go(12)
    assert len(run.ran) == 6 and run.stopped is None  # 在場 1 輪、離開後 2 輪、重新算的 3 輪


async def test_the_rounds_do_not_start_again_by_themselves(run: AwayRun) -> None:
    """同一張、同一次離開：查不到一次、許可結束，都接著算."""
    run.at = {1: lambda run: run.leave(max_rounds=4), 3: _users_unreadable(run, 2)}
    await run.go(12)
    assert len(run.ran) == 5


async def test_without_a_permit_a_visit_keeps_counting(run: AwayRun) -> None:
    """沒開許可的人和以前一樣：50 輪接著算."""
    run.monkeypatch.setattr(react_core, "HEADLESS_FALLBACK_ROUNDS", 3)
    run.at = {1: _step_out, 3: AwayRun.visit}
    await run.go(12)
    assert len(run.ran) == 4


async def test_a_reply_cut_off_after_a_visit_is_continued(run: AwayRun) -> None:
    """自動接著寫也扣一輪：模型還在寫的時候回來過又離開，要不要接照新的那一次離開算."""
    run.at[1], run.cut_at = (lambda turn: turn.leave(max_rounds=1)), 3
    real = Upstream.send_round

    async def send_round(upstream: Upstream, state: Any) -> Any:
        async for item in real(upstream, state):
            if run.sent == 3:
                await run.visit()
            yield item

    run.monkeypatch.setattr(Upstream, "send_round", send_round)
    await run.go(2)
    assert len(run.ran) == 2 and run.sent == 4  # 許可的那一輪用掉了，第 4 次是接著寫


@pytest.mark.parametrize(("rounds", "sent"), [(1, 3), (2, 4)])
async def test_a_cut_reply_is_continued_only_while_rounds_are_left(
    run: AwayRun, rounds: int, sent: int
) -> None:
    run.at[1], run.cut_at = (lambda turn: turn.leave(max_rounds=rounds)), 3
    await run.go(2)
    assert len(run.ran) == 2 and run.sent == sent


async def test_a_permit_that_ends_during_the_model_call_gives_no_more_rounds(run: AwayRun) -> None:
    """一次模型呼叫可能很久：工具輪的上限照這時候的許可，不照送出前的."""
    run.monkeypatch.setattr(react_core, "HEADLESS_FALLBACK_ROUNDS", 1)
    run.at[1] = lambda turn: turn.leave(max_rounds=100)
    real = Upstream.send_round

    async def send_round(upstream: Upstream, state: Any) -> Any:
        async for item in real(upstream, state):
            if run.sent == 4:
                await run.away.service.end(CHAT, "closed")
            yield item

    run.monkeypatch.setattr(Upstream, "send_round", send_round)
    await run.go(9)
    assert len(run.ran) == 3


async def test_a_long_reply_is_continued_under_the_permits_rounds(run: AwayRun) -> None:
    ctx = {"resumable_stream": True, TURN_PRESENCE: fresh(idle=3600)}
    assert rounds_while_away(ctx) == HEADLESS_FALLBACK_ROUNDS
    ledger = ctx[TURN_SPEND]
    ledger.follow(rules(max_rounds=7), ctx[TURN_PRESENCE])
    assert rounds_while_away(ctx) == 7


# --- 這本帳自己 -----------------------------------------------------------------------------------


def rules(**changes: Any) -> PermitRules:
    values = {"permit_id": "p", "goal": GOAL, "folder": "/f", "max_rounds": 200, "max_usd": 10.0,
              "expires_at": 4e9, "meter": PermitMeter(0.0), **changes}
    return PermitRules(**values)


def spend(ledger: TurnSpend, usd: float, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(turn_spend, "usage_cost_usd", lambda *_a, **_k: usd)
    ledger.book_usage({}, model=MODEL)


def test_expiry_and_coming_back_count_without_asking_again(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, ledger, permit = fresh(), TurnSpend(5.0), rules()
    clock.left = True
    spend(ledger, 4.0, monkeypatch)
    ledger.follow(permit, clock)
    spend(ledger, 8.0, monkeypatch)
    assert (permit.meter.spent_usd, ledger.away_usd, ledger.reached()) == (8.0, 8.0, False)
    clock.left = False  # 你回來了，還沒重查
    spend(ledger, 0.5, monkeypatch)
    assert permit.meter.spent_usd == 8.0 and not ledger.reached()
    assert ledger.shown_cap_usd() == 13.0
    clock.left = True
    monkeypatch.setattr(turn_spend, "get_current_epoch", lambda: 4e9)  # 剛好到期
    spend(ledger, 0.5, monkeypatch)
    assert permit.meter.spent_usd == 8.0 and ledger.reached()


def test_a_spent_permit_stays_spent_until_you_are_back(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, ledger = fresh(), TurnSpend(5.0)
    clock.left = True
    ledger.follow(rules(), clock)
    spend(ledger, 10.0, monkeypatch)
    ledger.follow(None, clock)  # 花完的許可查不到了
    assert ledger.reached()
    monkeypatch.setattr(turn_spend, "get_current_epoch", lambda: 4e9)
    assert ledger.reached()  # 過了期限也不能接著花在場那一段
    monkeypatch.undo()
    ledger.follow(rules(), clock)  # 你又開了一張
    assert not ledger.reached()
    spend(ledger, 10.0, monkeypatch)
    ledger.follow(None, clock)
    clock.left = False
    ledger.follow(None, clock)
    assert not ledger.reached()  # 回來：在場那一段還沒花
    clock.left = True
    assert not ledger.reached()  # 再離開也不會記得上一張


def test_no_cap_and_no_permit_shows_no_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, ledger = fresh(), TurnSpend(None)
    clock.left = True
    assert ledger.shown_cap_usd() is None
    ledger.follow(rules(), clock)
    spend(ledger, 4.0, monkeypatch)
    assert ledger.shown_cap_usd() == 10.0
    ledger.follow(None, clock)
    assert ledger.shown_cap_usd() is None and not ledger.reached()


async def test_a_subagent_spends_the_same_permit_but_cannot_change_the_rules(
    away: Away, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, ledger, permit = fresh(), TurnSpend(5.0), rules()
    clock.left = True
    ledger.follow(permit, clock)
    child = {"subagent_run": True, PARENT_PRESENCE: clock, TURN_SPEND: ledger}
    assert await follow_permit(child) is None
    spend(ledger, 7.0, monkeypatch)
    turn_spend.bind_turn_spend(child)
    turn_spend.book_side_call({}, model=MODEL)  # 審查員、互審也記在同一張
    assert permit.meter.spent_usd == 14.0 and ledger.reached()


@pytest.mark.parametrize("why", ["closed", "not_allowed"])
async def test_a_subagent_stops_using_a_permit_that_was_ended(
    away: Away, monkeypatch: pytest.MonkeyPatch, why: Any
) -> None:
    """主對話那一輪已經做完，沒有人會再查：許可結束，背景的子代理就回到這一輪的上限."""
    monkeypatch.setattr(turn_spend, "get_current_epoch", away.clock)
    await away.open()
    clock, ledger = fresh(), TurnSpend(5.0)
    clock.left = True
    ledger.follow(await away.valid(), clock)
    spend(ledger, 6.0, monkeypatch)
    assert not ledger.reached()
    await away.service.end(CHAT, why)
    spend(ledger, 4.0, monkeypatch)
    assert not ledger.reached() and ledger.shown_cap_usd() == 11.0
    spend(ledger, 1.0, monkeypatch)
    assert ledger.reached()


async def test_compaction_asks_before_it_decides_not_to_pay(
    away: Away, monkeypatch: pytest.MonkeyPatch
) -> None:
    """工具跑的時候才開許可：整理也要看新的許可，不能照舊的上限跳過."""
    clock, ledger = fresh(), TurnSpend(0.1)
    clock.left, ledger.spent_usd = True, 1.0

    async def found(_ctx: Any, _now: float) -> PermitRules:
        return rules()

    monkeypatch.setattr(turn_spend, "permit_rules", found)
    space = MagicMock(context={TURN_SPEND: ledger, TURN_PRESENCE: clock})
    space.adapter.replace_history.return_value = None
    _ = [line async for line in react_core._compact(space, MagicMock(), record_partial=None)]
    assert space.adapter.replace_history.called


# --- 審查員擋下太多次 -----------------------------------------------------------------------------


def _blocked(count: int, *, total: int = 0) -> BreakerScope:
    scope = BreakerScope()
    scope.main.consecutive, scope.main.total = count, max(count, total)
    return scope


async def test_a_tripped_reviewer_ends_the_turn_under_a_permit(run: AwayRun) -> None:
    """許可期間熔斷：下一輪的工具不跑，直接收尾."""
    scope = _blocked(0)

    async def _trips(_run: AwayRun) -> None:
        scope.main.consecutive = 3

    run.at = {1: AwayRun.leave, 3: _trips}
    await run.go(6, **{TURN_BREAKER_SCOPE: scope})
    assert len(run.ran) == 3 and run.sent == 5
    assert run.stopped is None and not run.capped()
    assert len(run.progress(NOTICE_REVIEWER_STOPPED)) == 1


async def test_opening_after_it_tripped_goes_on(run: AwayRun) -> None:
    """在場已經連續擋 3 次才開許可：下一輪照跑，不是整輪結束."""
    scope = _blocked(3)
    run.at[1] = AwayRun.leave
    await run.go(4, **{TURN_BREAKER_SCOPE: scope})
    assert len(run.ran) == 4 and scope.main.consecutive == 0


async def test_the_total_ends_it_even_right_after_opening(run: AwayRun) -> None:
    run.at[1] = AwayRun.leave
    await run.go(4, **{TURN_BREAKER_SCOPE: _blocked(0, total=20)})
    assert len(run.ran) == 1


@pytest.mark.parametrize("leaves", [False, True])
async def test_without_a_permit_a_tripped_reviewer_does_not_end_the_turn(
    run: AwayRun, leaves: bool
) -> None:
    """在場時跳卡給你按；離開沒開許可照舊拒絕到輪數用完，都不提早結束，次數也不歸零."""
    scope = _blocked(3)

    async def _out(run: AwayRun) -> None:
        run.ctx[TURN_PRESENCE].left = run.ctx[TURN_PRESENCE].reset_breaker = True

    if leaves:
        run.at[1] = _out
    await run.go(4, **{TURN_BREAKER_SCOPE: scope})
    assert len(run.ran) == 4 and scope.main.consecutive == 3
    assert run.progress(NOTICE_REVIEWER_STOPPED) == []


async def test_a_subagent_is_not_ended_by_blocked_commands(run: AwayRun) -> None:
    """子代理共用同一本帳（照許可花），但不看主對話那一格，自己那一格滿了也和以前一樣繼續."""
    ledger = TurnSpend(None)
    clock = fresh()
    clock.left = True
    rules = PermitRules("p", GOAL, "/f", 200, 10.0, 1e12, PermitMeter(0.0))
    ledger.follow(rules, clock)
    parent = _blocked(3)
    parent.subagents.consecutive = 3
    await run.go(
        2, subagent_run=True, **{
            TURN_SPEND: ledger, TURN_BREAKER_SCOPE: None, PARENT_BREAKER_SCOPE: parent,
            TURN_PRESENCE: None, PARENT_PRESENCE: clock,
        },
    )  # fmt: skip
    assert ledger.permit() is rules and len(run.ran) == 2
