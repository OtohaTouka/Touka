"""核准卡統計的記錄點（ADR-0355）：每張卡的結局與分類、每次審查的判決、無痕不記.

全部 sandbox：統計寫入器換成記錄用的假物件，不寫檔；審查員用假的 completer，不連網路。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from src.models.identity import AgentIdentity
from src.services import approval_flow
from src.services import approval_stats as stats_module
from src.services import auto_reviewer as reviewer_module
from src.services import tool_executor as tool_executor_module
from src.services.approval_service import approval_service
from src.services.approval_stats import ApprovalStatsService, CardStatsTag
from src.services.auto_reviewer import ReviewOutcome
from src.services.isolation.status import LevelDecision
from src.services.review.evidence import policy_command_gate
from src.services.tool_executor import _card_stats
from src.utils.auth_mode import enforce_incognito_manual
from src.utils.tool_step_collector import ToolStepCollector

from tests.support.hook_wiring import (
    Recorder,
    cards,
    clean_approval_state,
    executor_with,
    run_tool,
    use_reviewer,
)
from tests.support.review import review_request
from tests.support.session_db import empty_session_db as empty_session_db

# 核准那一刻要讀這一輪的專案（C4，ADR-0370）：沙盒預設的資料庫單獨跑時還沒有表，讀不到會作廢卡片
pytestmark = pytest.mark.usefixtures("empty_session_db")

_WRITE = {"scope": "personal", "path": "a.txt", "content": "x"}
REVIEW_ESCALATE = '{"verdict": "escalate", "reason": "not sure what this is for"}'
TAG = CardStatsTag(reason="policy", surface="tool", skip=False)
ACTOR = AgentIdentity.for_role(agent_id="StatsProbe", role="Owner", is_human=False)


class StatsSpy:
    """記下每一次統計呼叫（不寫檔）。"""

    def __init__(self) -> None:
        self.cards: list[tuple[CardStatsTag, str, str]] = []
        self.reviews: list[tuple[str, str, str]] = []

    def record_card(self, tag: CardStatsTag, tool: str, outcome: str) -> None:
        self.cards.append((tag, tool, outcome))

    def record_review(self, tool: str, code: str, verdict: str) -> None:
        self.reviews.append((tool, code, verdict))


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch):
    yield from clean_approval_state(monkeypatch)


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> StatsSpy:
    recorder = StatsSpy()
    monkeypatch.setattr(approval_flow, "approval_stats", recorder)
    monkeypatch.setattr(reviewer_module, "approval_stats", recorder)
    return recorder


# --- 執行器的工具卡 ---


async def test_manual_card_is_policy_and_records_the_outcome(monkeypatch, spy) -> None:
    executor = executor_with(monkeypatch, {"write": Recorder()})
    await run_tool(
        executor, "write", dict(_WRITE), mode="Manual", approve=False, extra={"incognito": False}
    )
    [(tag, tool, outcome)] = spy.cards
    assert (tag.reason, tag.surface, tag.skip, tag.review_code) == ("policy", "tool", False, None)
    assert (tool, outcome) == ("write", "rejected")


async def test_reviewer_escalation_card_carries_the_code(monkeypatch, spy) -> None:
    use_reviewer(monkeypatch, REVIEW_ESCALATE)
    executor = executor_with(monkeypatch, {"execute_command": Recorder()})
    _, events = await run_tool(
        executor,
        "execute_command",
        {"command": "pytest -q"},
        mode="Auto",
        approve=True,
        extra={"incognito": False},
    )
    [(tag, _tool, outcome)] = spy.cards
    assert (tag.reason, tag.review_code, outcome) == ("auto_review", "model", "approved")
    assert spy.reviews == [("execute_command", "model", "escalate")]
    assert cards(events)[0]["review_code"] == "model"


@pytest.mark.parametrize(
    ("extra", "skip"), [({}, True), ({"incognito": True}, True), ({"incognito": False}, False)]
)
async def test_card_skips_incognito_or_unknown(monkeypatch, spy, extra, skip) -> None:
    executor = executor_with(monkeypatch, {"write": Recorder()})
    await run_tool(executor, "write", dict(_WRITE), mode="Manual", approve=True, extra=extra)
    assert spy.cards[0][0].skip is skip


@pytest.mark.parametrize(
    ("human_only", "ask", "review", "expected"),
    [
        (True, True, None, "human_only"),  # HUMAN_ONLY＋hook
        (False, True, None, "hook"),  # CONFIRM＋hook、REVIEW＋hook（hook 時不送審，沒有碼）
        (False, False, ReviewOutcome("escalate", "r", "p7_breaker"), "auto_review"),
        (False, False, None, "policy"),
    ],
)
def test_executor_card_reason_priority(human_only, ask, review, expected) -> None:
    call = SimpleNamespace(
        pre_hooks=SimpleNamespace(ask=ask),
        ctx={"incognito": False},
        decision=SimpleNamespace(metadata={"human_only": "F8"}),
    )
    tag = _card_stats(call, human_only=human_only, review=review)  # type: ignore[arg-type]
    assert tag.reason == expected
    assert tag.surface == "tool"
    assert tag.review_code == ("p7_breaker" if review is not None else None)
    # 只有人能核准的原因只跟著 human_only 的卡（第二批 A3）
    assert tag.detail == ("F8" if human_only else None)


@pytest.mark.parametrize(
    ("command", "isolation", "expected"),
    [
        ("echo hi > out.txt", "landlock", "write_redirect"),
        ("echo $HOME", "landlock", "variable"),
        ("echo hi > out.txt", "none", "unisolated"),
    ],
)
async def test_human_only_tool_card_carries_the_reason(
    monkeypatch, spy, command, isolation, expected
) -> None:
    """第二批 A3：Auto 下只有人能核准的指令，卡的統計帶上為什麼（實際走一次執行器）."""
    executor = executor_with(monkeypatch, {"execute_command": Recorder()})

    async def level(*_a: object, **_k: object) -> LevelDecision:
        return LevelDecision(isolation)  # type: ignore[arg-type]

    monkeypatch.setattr(tool_executor_module, "policy_level", level)
    await run_tool(
        executor,
        "execute_command",
        {"command": command},
        mode="Auto",
        approve=False,
        extra={"incognito": False},
    )
    [(tag, _tool, outcome)] = spy.cards
    assert (tag.reason, tag.detail, outcome) == ("human_only", expected, "rejected")


# --- await_human_approval 的每種結局 ---


async def _start(**kw: Any) -> tuple[asyncio.Task[str], list[dict[str, Any]]]:
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    task = asyncio.create_task(
        approval_flow.await_human_approval(
            stats=TAG,
            name="execute_command",
            args={"command": "echo ok"},
            call_id="c1",
            agent_id="Alice",
            session_id="s1",
            risk="dangerous",
            emit=emit,
            **kw,
        )
    )
    return task, events


async def _card(events: list[dict[str, Any]]) -> dict[str, Any]:
    async with asyncio.timeout(5):
        while not any(e["type"] == "tool_approval_request" for e in events):
            await asyncio.sleep(0.005)
    return next(e for e in events if e["type"] == "tool_approval_request")


@pytest.mark.parametrize(
    ("kwargs", "outcome"),
    [
        ({"approved": True}, "approved"),
        ({"approved": False}, "rejected"),
        ({"decision": "cancelled"}, "closed"),
    ],
)
async def test_resolved_cards(spy, kwargs, outcome) -> None:
    task, events = await _start()
    card = await _card(events)
    await approval_service.resolve(card["id"], resolver="tester", **kwargs)
    await task
    assert spy.cards == [(TAG, "execute_command", outcome)]


async def test_stopped_card_is_not_closed(spy) -> None:
    stop = asyncio.Event()
    task, events = await _start(stopped=stop.is_set)
    await _card(events)
    stop.set()
    assert await task == "cancelled"
    assert spy.cards[0][2] == "stopped"


async def test_queue_full_is_recorded(monkeypatch, spy) -> None:
    async def full(*_a: object, **_k: object) -> bool:
        return False

    monkeypatch.setattr(approval_flow.approval_service, "register", full)
    task, _ = await _start()
    assert await task == "queue_full"
    assert spy.cards[0][2] == "queue_full"


async def test_unshowable_card_is_recorded(spy) -> None:
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    verdict = await approval_flow.await_human_approval(
        stats=TAG,
        name="execute_command",
        args={"command": "echo ok" + chr(0x0C) + "# note; echo EXECUTED"},
        call_id="c2",
        agent_id="Alice",
        session_id=None,
        risk="dangerous",
        emit=emit,
    )
    assert verdict == "card_unshowable"
    assert spy.cards[0][2] == "card_unshowable"


async def test_cancel_after_the_card_is_shown_is_abandoned(spy) -> None:
    task, events = await _start()
    await _card(events)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert spy.cards[0][2] == "abandoned"


async def test_cancel_before_the_card_is_shown_is_not_recorded(monkeypatch, spy) -> None:
    entered = asyncio.Event()

    async def hang(*_a: object, **_k: object) -> None:
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(approval_flow, "card_isolation", hang)
    task, _ = await _start()
    async with asyncio.timeout(5):
        await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert spy.cards == []


async def test_broken_stats_never_change_the_verdict_or_stop(monkeypatch) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError

    monkeypatch.setattr(ApprovalStatsService._executor, "submit", boom)
    task, events = await _start()
    card = await _card(events)
    await approval_service.resolve(card["id"], resolver="tester", approved=True)
    assert await task == "approved"
    task, events = await _start()
    await _card(events)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# --- 互審的驗證指令卡 ---


async def test_verification_card_uses_the_same_classification(monkeypatch, spy) -> None:
    approver = approval_flow.CommandApprover(
        emit=_ignore,
        parent_call_id="r1",
        agent_id="Alice",
        session_id="s1",
        ctx={"incognito": False},
    )
    task = asyncio.create_task(approver("pytest -q", human_only=True))
    await _wait_pending()
    await _resolve_pending(approved=False)
    await task
    task = asyncio.create_task(approver("pytest -q", review_code="failed:over_budget"))
    await _wait_pending()
    await _resolve_pending(approved=False)
    await task
    [(first, *_), (second, *_)] = spy.cards
    assert (first.reason, first.surface, first.review_code) == (
        "human_only",
        "verification_cmd",
        None,
    )
    assert (second.reason, second.review_code) == ("auto_review", "failed_not_sent")
    # 互審驗證指令卡不分只有人能核准的原因（第二批 A3，ADR-0355 決定 9）
    assert (first.detail, second.detail) == (None, None)


async def test_verification_card_without_ctx_is_skipped(spy) -> None:
    approver = approval_flow.CommandApprover(
        emit=_ignore, parent_call_id="r1", agent_id="Alice", session_id="s1"
    )
    task = asyncio.create_task(approver("pytest -q"))
    await _wait_pending()
    await _resolve_pending(approved=False)
    await task
    assert spy.cards[0][0].skip is True


@pytest.mark.parametrize(
    ("strategy", "outcome", "expected"),
    [
        ("HUMAN_ONLY", None, (True, None)),
        ("REVIEW", ReviewOutcome("escalate", "why", "p7_breaker"), (False, "p7_breaker")),
        ("CONFIRM", None, (False, None)),
    ],
)
async def test_gate_passes_the_review_code(monkeypatch, strategy, outcome, expected) -> None:
    seen: list[tuple[bool, str | None]] = []

    async def approver(_cmd: str, *, review_reason=None, human_only=False, review_code=None):
        seen.append((human_only, review_code))
        return "rejected"

    class Reviewer:
        async def __call__(self, _cmd: str) -> ReviewOutcome:
            assert outcome is not None
            return outcome

        def human_approved(self) -> None:
            return None

    monkeypatch.setattr(
        "src.services.review.evidence.permission_service.classify_command",
        lambda *_a, **_k: strategy,
    )

    async def decision(*_a: object, **_k: object) -> SimpleNamespace:
        return SimpleNamespace(refused=False, level="landlock")

    monkeypatch.setattr("src.services.review.evidence.command_decision", decision)
    gate = policy_command_gate(
        ACTOR,
        auth_level="Auto",
        approver=approver,
        reviewer=Reviewer() if outcome else None,  # type: ignore[arg-type]
        still_attended=lambda: True,
    )
    await gate("pytest -q")
    assert seen == [expected]


# --- 審查員與模型紀錄 ---


async def test_reviewer_records_every_verdict(monkeypatch, spy) -> None:
    reviewer = reviewer_module.AutoReviewer(config_loader=lambda: {})
    outcome = await reviewer.review(
        ACTOR,
        review_request(
            tool_name="write",
            arguments={},
            is_command=False,
            shell_kind=None,
            breaker=None,
            isolation="landlock",
            project_lookup=lambda: None,
        ),
    )
    assert spy.reviews == [("write", outcome.code, outcome.verdict)]


def test_review_code_never_reaches_the_model_visible_record() -> None:
    collector = ToolStepCollector()
    collector.feed({"type": "tool_start", "call_id": "c1", "tool": "write", "args": {}})
    collector.feed(
        {
            "type": "tool_approval_request",
            "id": "e1",
            "call_id": "c1",
            "tool": "write",
            "args": {},
            "review_code": "p7_breaker",
            "review_reason": "x",
        }
    )
    collector.feed({"type": "tool_approval_resolved", "call_id": "c1", "decision": "approved"})
    text = repr(collector.steps)
    assert "review_code" not in text
    assert "p7_breaker" not in text


async def _ignore(_event: dict[str, Any]) -> None:
    return None


async def _wait_pending() -> None:
    async with asyncio.timeout(5):
        while not approval_service._pending:
            await asyncio.sleep(0.005)


async def _resolve_pending(*, approved: bool) -> None:
    exec_id = next(iter(approval_service._pending))
    await approval_service.resolve(exec_id, resolver="tester", approved=approved)


def test_module_singleton_is_used() -> None:
    assert isinstance(stats_module.approval_stats, ApprovalStatsService)


@pytest.mark.parametrize("asked", ["Auto", "YOLO"])
async def test_incognito_turn_never_reaches_the_reviewer_or_the_stats(
    monkeypatch, spy, asked
) -> None:
    """不變式：無痕的權限一律 Manual（ToolLayer 照 enforce_incognito_manual 給，兩個聊天端點都經它，
    見 test_incognito_manual_only_security），所以審查員不會被呼叫；卡照跳但不寫統計."""
    completer = use_reviewer(monkeypatch, REVIEW_ESCALATE)
    executor = executor_with(monkeypatch, {"execute_command": Recorder()})
    mode = enforce_incognito_manual(asked, incognito=True)
    assert mode == "Manual"
    await run_tool(
        executor,
        "execute_command",
        {"command": "pytest -q"},
        mode=mode,
        approve=False,
        extra={"incognito": True},
    )
    assert completer.calls == 0
    assert spy.reviews == []
    assert spy.cards[0][0].skip is True


async def test_stats_tag_is_required() -> None:
    """沒帶統計分類就報錯，不會默默記成 policy（ADR-0355）。"""
    with pytest.raises(TypeError):
        await approval_flow.await_human_approval(  # type: ignore[call-arg]
            name="execute_command",
            args={"command": "echo ok"},
            call_id="c1",
            agent_id="Alice",
            session_id="s1",
            risk="dangerous",
            emit=_ignore,
        )
