"""審查員的擋下次數跟著「這一輪」走（ADR-0354，核准卡第一批 PR-1）。

熔斷有出口：人核准審查員造成的卡就把連續次數歸零（累計不歸零）；每一輪各算各的；同一輪派的
子代理合算另一格、不拖累主對話；沒人在場的執行照舊以對話為鍵、重開才歸零。同一格一次只問一個，
排隊不會跳假的熔斷卡。全部用假的 completer，不送任何真請求。
"""

from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace
from typing import Any

import pytest
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.routers import proxy as proxy_router
from src.services import auto_reviewer as reviewer_module
from src.services import tool_executor as executor_module
from src.services.auto_reviewer import (
    AutoReviewer,
    BreakerCell,
    BreakerScope,
    ReviewBreaker,
    ReviewOutcome,
    ReviewRequest,
    attended_cell,
    breaker_cell_for,
    breaker_scope_for,
)
from src.services.completion import CompletionResult
from src.tools import subagent_tools
from src.utils.presence import (
    PARENT_BREAKER_SCOPE,
    RUN_BREAKER_SCOPE,
    TURN_BREAKER_SCOPE,
    TURN_STREAM_ID,
    BreakerKind,
    breaker_kind,
)
from src.utils.user_intent import chat_intent

_SOUL = AgentIdentity.for_role(agent_id="BreakerProbe", role="Owner", is_human=False)
_HUMAN = AgentIdentity.for_role(agent_id="owner-1", role="admin", is_human=True)
_CONFIG = {"model": "claude-haiku-5-5", "max_tokens": 300, "timeout_s": 7.0}
_ALLOW = '{"verdict": "allow", "reason": "ok"}'
_ESCALATE = '{"verdict": "escalate", "reason": "not sure"}'
_DENY = '{"verdict": "deny", "reason": "no"}'


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reviewer_module.audit_service, "log_decision", lambda *_a, **_k: None)


def _result(text: str) -> CompletionResult:
    return CompletionResult(text=text, usage={}, cost_usd=0.0, stop_reason="end", error=None)


class _Completer:
    """回固定答案；可選擇卡在一個事件上，並記下同時在問的最多幾個。"""

    def __init__(self, text: str = _ALLOW, *, gate: asyncio.Event | None = None) -> None:
        self.text = text
        self.gate = gate
        self.calls = 0
        self.active = 0
        self.max_active = 0

    async def __call__(self, *_args: Any, **_kwargs: Any) -> CompletionResult:
        self.calls += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(0.01)
            if self.gate is not None:
                await self.gate.wait()
            return _result(self.text)
        finally:
            self.active -= 1


def _reviewer(completer: Any) -> AutoReviewer:
    return AutoReviewer(completer, config_loader=lambda: _CONFIG)


def _request(cell: BreakerCell | None, *, stopped: Any = None) -> ReviewRequest:
    return ReviewRequest(
        tool_name="execute_command",
        arguments={"command": "pytest -q"},
        is_command=True,
        shell_kind="bash",
        human_present=True,
        user_intent=chat_intent([{"role": "user", "content": "跑測試"}]),
        session_id="s-1",
        breaker=cell,
        stopped=stopped or (lambda: False),
    )


def _attended(**extra: Any) -> dict[str, Any]:
    """有人在場的聊天那一輪（聊天端點的請求 ctx 長這樣）。"""
    return {
        "resumable_stream": True,
        TURN_STREAM_ID: "stream-1",
        "human_principal_id": "owner-1",
        "session_id": "s-chat",
        TURN_BREAKER_SCOPE: BreakerScope(),
        **extra,
    }


# ── 哪一格 ────────────────────────────────────────────────────────────────────


def test_each_request_has_its_own_turn_and_calls_in_it_share_one_cell():
    table = ReviewBreaker()
    first, second = _attended(), _attended()
    assert breaker_cell_for(first, table) is breaker_cell_for(first, table)
    assert breaker_cell_for(first, table) is not breaker_cell_for(second, table)
    assert breaker_cell_for(first, table) is first[TURN_BREAKER_SCOPE].main


def _chat_request_ctx() -> PipelineContext:
    ctx = PipelineContext()
    request = SimpleNamespace(incognito=False, deep_research=False, mcp_dispatcher=False)
    fast_request = SimpleNamespace(state=SimpleNamespace(human_principal_id="owner-1"), headers={})
    proxy_router._apply_chat_request_context(ctx, request, fast_request, _HUMAN)
    return ctx


def test_the_chat_endpoint_puts_a_fresh_scope_on_every_request():
    first, second = _chat_request_ctx(), _chat_request_ctx()
    assert isinstance(first[TURN_BREAKER_SCOPE], BreakerScope)
    assert first[TURN_BREAKER_SCOPE] is not second[TURN_BREAKER_SCOPE]
    # 群聊成員從同一個請求 ctx 淺複製：兩位是同一格
    member_a, member_b = first.model_copy(), first.model_copy()
    member_a[TURN_STREAM_ID] = member_b[TURN_STREAM_ID] = "stream-1"
    table = ReviewBreaker()
    assert breaker_cell_for(member_a, table) is breaker_cell_for(member_b, table)


def test_copies_of_the_request_context_share_the_same_scope():
    ctx = PipelineContext(**_attended())
    scope = ctx[TURN_BREAKER_SCOPE]
    assert copy.copy(scope) is scope
    assert copy.deepcopy(scope) is scope
    assert ctx.model_copy()[TURN_BREAKER_SCOPE] is scope  # 群聊成員、子代理的淺複製
    assert copy.deepcopy(ctx)[TURN_BREAKER_SCOPE] is scope


def test_a_missing_turn_scope_is_made_once_on_the_spot():
    ctx = _attended()
    del ctx[TURN_BREAKER_SCOPE]
    cell = breaker_cell_for(ctx, ReviewBreaker())
    assert isinstance(ctx[TURN_BREAKER_SCOPE], BreakerScope)
    assert cell is ctx[TURN_BREAKER_SCOPE].main


@pytest.mark.parametrize(
    "missing", ["resumable_stream", TURN_STREAM_ID, "human_principal_id"]
)
def test_chat_without_a_stream_or_a_human_uses_the_unattended_table(missing):
    table = ReviewBreaker()
    ctx = _attended()
    del ctx[missing]
    assert breaker_kind(ctx) is BreakerKind.UNATTENDED
    assert breaker_cell_for(ctx, table) is table.scope("s-chat").main


def test_a_human_requester_counts_as_the_human_principal():
    ctx = _attended(ui_requester=_HUMAN)
    del ctx["human_principal_id"]
    assert breaker_kind(ctx) is BreakerKind.ATTENDED
    ctx["ui_requester"] = _SOUL  # 靈魂 token 的請求
    assert breaker_kind(ctx) is BreakerKind.UNATTENDED


def test_a_subagent_with_copied_parent_fields_is_still_a_subagent():
    scope = BreakerScope()
    sub = {**_attended(), "subagent_run": True, "dispatch_run": True, PARENT_BREAKER_SCOPE: scope}
    assert breaker_kind(sub) is BreakerKind.SUBAGENT
    assert breaker_cell_for(sub, ReviewBreaker()) is scope.subagents


def test_a_subagent_without_its_dispatching_turn_has_no_cell():
    sub = {"subagent_run": True, TURN_BREAKER_SCOPE: BreakerScope()}  # 父的那份不算
    assert breaker_cell_for(sub, ReviewBreaker()) is None


async def test_a_subagent_without_its_dispatching_turn_is_escalated_without_asking():
    completer = _Completer()
    outcome = await _reviewer(completer).review(_SOUL, _request(None))
    assert (outcome.verdict, outcome.code, completer.calls) == ("escalate", "p7_no_parent_turn", 0)


def test_unattended_runs_of_one_conversation_share_the_table_entry():
    table = ReviewBreaker()
    beat_one = {"heartbeat_run": True, "session_id": "s-home"}
    beat_two = {"heartbeat_run": True, "session_id": "s-home"}
    assert breaker_cell_for(beat_one, table) is breaker_cell_for(beat_two, table)
    assert beat_one[RUN_BREAKER_SCOPE] is table.scope("s-home")


def test_unattended_runs_without_a_conversation_each_get_a_new_scope():
    table = ReviewBreaker()
    first, second = {"dispatch_run": True}, {"dispatch_run": True}
    assert breaker_cell_for(first, table) is breaker_cell_for(first, table)
    assert breaker_cell_for(first, table) is not breaker_cell_for(second, table)
    assert vars(table)["_scopes"] == {}


def test_a_subagent_session_id_never_enters_the_table():
    table = ReviewBreaker()
    breaker_cell_for({"dispatch_run": True, "session_id": "__subagent_ab12cd34__"}, table)
    assert vars(table)["_scopes"] == {}


def test_the_scope_is_stored_only_in_the_context_it_is_given():
    """只寫進傳進來的那一份 ctx；聊天端點不寫共用 ctx 另見 test_thinking_purpose_header_security."""
    run: dict[str, Any] = {"heartbeat_run": True, "session_id": "s-home"}
    breaker_cell_for(run, ReviewBreaker())
    assert set(run) == {"heartbeat_run", "session_id", RUN_BREAKER_SCOPE}


def test_dispatching_a_subagent_writes_the_turn_scope_into_its_context():
    parent = PipelineContext(**_attended(), identity=_SOUL)
    child = PipelineContext(**dict(parent))
    subagent_tools._mark_subagent_run(child, parent, "goal", subagent_tools._NO_SCOPE)
    assert child[PARENT_BREAKER_SCOPE] is parent[TURN_BREAKER_SCOPE]
    assert child[TURN_BREAKER_SCOPE] is None and child[RUN_BREAKER_SCOPE] is None
    assert breaker_cell_for(child, ReviewBreaker()) is parent[TURN_BREAKER_SCOPE].subagents


def test_dispatching_from_an_unattended_run_uses_that_run_scope(monkeypatch):
    table = ReviewBreaker()
    monkeypatch.setattr(subagent_tools, "unattended_breakers", table)
    parent = PipelineContext(heartbeat_run=True, session_id="s-home", identity=_SOUL)
    child = PipelineContext(**dict(parent))
    subagent_tools._mark_subagent_run(child, parent, "goal", subagent_tools._NO_SCOPE)
    assert child[PARENT_BREAKER_SCOPE] is table.scope("s-home")
    assert parent[RUN_BREAKER_SCOPE] is table.scope("s-home")


# ── 熔斷與出口 ────────────────────────────────────────────────────────────────


async def _block(reviewer: AutoReviewer, cell: BreakerCell, times: int) -> list[ReviewOutcome]:
    return [await reviewer.review(_SOUL, _request(cell)) for _ in range(times)]


async def test_three_in_a_row_trip_and_a_human_approval_reopens():
    completer = _Completer(_ESCALATE)
    reviewer, cell = _reviewer(completer), BreakerCell()
    outcomes = await _block(reviewer, cell, 4)
    assert [o.code for o in outcomes][-1] == "p7_breaker"
    assert completer.calls == 3
    cell.human_approved()
    assert (cell.consecutive, cell.total) == (0, 3)
    await reviewer.review(_SOUL, _request(cell))
    assert completer.calls == 4


async def test_twenty_in_one_turn_trip_and_approval_does_not_reopen():
    pattern = iter([_ESCALATE, _ESCALATE, _ALLOW] * 10)
    completer = _Completer()

    async def _next(*args: Any, **kwargs: Any) -> CompletionResult:
        completer.text = next(pattern)
        return await _Completer.__call__(completer, *args, **kwargs)

    reviewer, cell = _reviewer(_next), BreakerCell()
    outcomes = [await reviewer.review(_SOUL, _request(cell)) for _ in range(30)]
    assert outcomes[29].code == "p7_breaker_total"
    cell.human_approved()
    again = await reviewer.review(_SOUL, _request(cell))
    assert again.code == "p7_breaker_total"


def test_when_both_limits_are_hit_the_card_says_total():
    """累計和連續同時到門檻時回累計：累計按核准不會解除，卡上不能寫成「核准就恢復」."""
    cell = BreakerCell()
    for blocked in [True, True, False] * 6 + [True]:  # 累計 13、連續 1
        cell.record(blocked=blocked)
    cell.total = 19
    cell.record(blocked=True)
    cell.record(blocked=True)  # 累計 21、連續 3
    assert (cell.total >= 20, cell.consecutive) == (True, 3)
    assert cell.tripped_code() == "p7_breaker_total"


async def test_a_new_turn_counts_from_zero():
    reviewer = _reviewer(_Completer(_DENY))
    old = BreakerCell()
    await _block(reviewer, old, 3)
    assert old.tripped_code() == "p7_breaker"
    fresh = breaker_cell_for(_attended(), ReviewBreaker())
    assert fresh is not None and fresh.tripped_code() is None


async def test_subagents_of_one_turn_share_their_cell_and_spare_the_main_one():
    scope = BreakerScope()
    reviewer = _reviewer(_Completer(_DENY))
    for _ in range(3):  # 三個不同的子代理，各被擋一次
        sub = {"subagent_run": True, PARENT_BREAKER_SCOPE: scope}
        await reviewer.review(_SOUL, _request(breaker_cell_for(sub, ReviewBreaker())))
    assert scope.subagents.tripped_code() == "p7_breaker"
    assert scope.main.tripped_code() is None


def _escalated() -> ReviewOutcome:
    return ReviewOutcome("escalate", "not sure", "model")


def test_approving_a_reviewer_card_clears_only_the_attended_main_cell():
    ctx = _attended()
    cell = ctx[TURN_BREAKER_SCOPE].main
    for _ in range(3):
        cell.record(blocked=True)
    executor_module._clear_consecutive_blocks(ctx, _escalated(), human_only=False)
    assert (cell.consecutive, cell.total) == (0, 3)


@pytest.mark.parametrize(
    ("review", "human_only"),
    [(None, False), (_escalated(), True)],  # Manual／hook 的卡沒有審查結果；底線的卡
)
def test_other_cards_do_not_clear_the_count(review, human_only):
    ctx = _attended()
    cell = ctx[TURN_BREAKER_SCOPE].main
    for _ in range(3):
        cell.record(blocked=True)
    executor_module._clear_consecutive_blocks(ctx, review, human_only=human_only)
    assert cell.consecutive == 3


def test_approval_cannot_clear_an_unattended_or_subagent_count():
    table = ReviewBreaker()
    beat = {"heartbeat_run": True, "session_id": "s-home"}
    sub = {"subagent_run": True, PARENT_BREAKER_SCOPE: BreakerScope()}
    assert attended_cell(beat, table) is None
    assert attended_cell(sub, table) is None


# ── 一次一個 ──────────────────────────────────────────────────────────────────


async def test_parallel_reviews_of_one_cell_are_asked_one_at_a_time():
    completer = _Completer(_ALLOW)
    reviewer, cell = _reviewer(completer), BreakerCell()
    outcomes = await asyncio.gather(*(reviewer.review(_SOUL, _request(cell)) for _ in range(5)))
    assert [o.verdict for o in outcomes] == ["allow"] * 5
    assert (completer.calls, completer.max_active) == (5, 1)


async def test_parallel_actions_cannot_slip_past_the_threshold_together():
    completer = _Completer(_DENY)
    reviewer, cell = _reviewer(completer), BreakerCell()
    cell.record(blocked=True)
    cell.record(blocked=True)
    outcomes = await asyncio.gather(*(reviewer.review(_SOUL, _request(cell)) for _ in range(3)))
    assert completer.calls == 1
    assert sorted(o.code for o in outcomes) == ["model", "p7_breaker", "p7_breaker"]


async def test_cancelling_the_review_in_progress_records_nothing_and_lets_the_next_go():
    gate = asyncio.Event()
    completer = _Completer(_DENY, gate=gate)
    reviewer, cell = _reviewer(completer), BreakerCell()
    first = asyncio.create_task(reviewer.review(_SOUL, _request(cell)))
    await asyncio.sleep(0.05)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert (cell.consecutive, cell.total) == (0, 0)
    gate.set()
    outcome = await reviewer.review(_SOUL, _request(cell))
    assert outcome.verdict == "deny" and cell.consecutive == 1


async def test_a_cancelled_waiter_does_not_hold_up_the_others():
    gate = asyncio.Event()
    completer = _Completer(_ALLOW, gate=gate)
    reviewer, cell = _reviewer(completer), BreakerCell()
    running = asyncio.create_task(reviewer.review(_SOUL, _request(cell)))
    await asyncio.sleep(0.05)
    waiting = asyncio.create_task(reviewer.review(_SOUL, _request(cell)))
    third = asyncio.create_task(reviewer.review(_SOUL, _request(cell)))
    await asyncio.sleep(0.05)
    waiting.cancel()
    gate.set()
    assert (await running).verdict == "allow"
    assert (await third).verdict == "allow"
    assert completer.calls == 2


async def test_a_stop_pressed_while_queued_skips_the_model_and_the_count():
    gate = asyncio.Event()
    completer = _Completer(_DENY, gate=gate)
    reviewer, cell = _reviewer(completer), BreakerCell()
    stopped = {"now": False}
    running = asyncio.create_task(reviewer.review(_SOUL, _request(cell)))
    await asyncio.sleep(0.05)
    queued = asyncio.create_task(
        reviewer.review(_SOUL, _request(cell, stopped=lambda: stopped["now"]))
    )
    await asyncio.sleep(0.05)
    stopped["now"] = True  # 先進隊伍、之後才按停止
    gate.set()
    await running
    outcome = await queued
    assert (outcome.code, completer.calls, cell.total) == ("stopped", 1, 1)


async def test_the_total_time_limit_inside_the_lock_counts_as_blocked(monkeypatch):
    monkeypatch.setattr(reviewer_module, "TIMEOUT_GRACE_S", 0.0)

    async def _hang() -> str | None:
        await asyncio.sleep(30)
        return None

    config = {**_CONFIG, "timeout_s": 0.05}
    reviewer = AutoReviewer(_Completer(_ALLOW), config_loader=lambda: config)
    cell = BreakerCell()
    request = ReviewRequest(**{**vars(_request(cell)), "project_lookup": _hang})
    outcome = await reviewer.review(_SOUL, request)
    assert (outcome.code, cell.consecutive) == ("failed:timeout", 1)


async def test_an_unexpected_error_after_the_model_counts_as_blocked(monkeypatch):
    async def _boom(*_args: Any, **_kwargs: Any) -> ReviewOutcome:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(reviewer_module, "_ask", _boom)
    cell = BreakerCell()
    outcome = await _reviewer(_Completer()).review(_SOUL, _request(cell))
    assert (outcome.code, cell.consecutive) == ("failed:reviewer_error", 1)


async def test_waiting_too_long_for_the_cell_escalates_without_counting(monkeypatch):
    monkeypatch.setattr(reviewer_module, "MAX_BREAKER_WAIT_SECONDS", 0.1)
    gate = asyncio.Event()
    completer = _Completer(_ALLOW, gate=gate)
    reviewer, cell = _reviewer(completer), BreakerCell()
    stuck = asyncio.create_task(reviewer.review(_SOUL, _request(cell)))
    await asyncio.sleep(0.05)
    outcome = await reviewer.review(_SOUL, _request(cell))
    assert (outcome.code, cell.total) == ("busy", 0)
    gate.set()
    await stuck


async def test_eight_subagents_with_three_commands_each_finish_in_time():
    completer = _Completer(_ALLOW)
    reviewer, scope = _reviewer(completer), BreakerScope()

    async def _subagent() -> list[ReviewOutcome]:
        sub = {"subagent_run": True, PARENT_BREAKER_SCOPE: scope}
        cell = breaker_cell_for(sub, ReviewBreaker())
        return [await reviewer.review(_SOUL, _request(cell)) for _ in range(3)]

    async with asyncio.timeout(5):
        results = await asyncio.gather(*(_subagent() for _ in range(8)))
    assert all(o.verdict == "allow" for batch in results for o in batch)
    assert (completer.calls, completer.max_active) == (24, 1)


# ── 壽命 ──────────────────────────────────────────────────────────────────────


def test_a_turn_cell_stays_with_the_turn_after_its_stream_is_replaced():
    ctx = _attended()
    cell = breaker_cell_for(ctx, ReviewBreaker())
    assert cell is not None
    cell.record(blocked=True)
    ctx[TURN_STREAM_ID] = "stream-2"  # 串流被取代：背景工具仍算在原本那一格
    assert breaker_cell_for(ctx, ReviewBreaker()) is cell


def test_scope_for_the_same_context_is_stable():
    ctx = _attended()
    assert breaker_scope_for(ctx, ReviewBreaker()) is breaker_scope_for(ctx, ReviewBreaker())
