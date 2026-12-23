"""一輪的帳與花費上限（ADR-0372）.

- 主代理每一步、子代理、審查員、互審、整理都記進同一本帳，每一筆只記一次；廠商沒回報用量時估一個，
  只記進這本帳（用量檔不多一筆）。
- 花到上限：不再送下一步，已經付錢的那一步工具照跑完；所以每一輪至少前進一步。停下時先送最後的
  金額，再送原因。心跳每個脈衝一本新帳，群聊成員共用一本。

全部離線：上游是預排的回應或假傳輸，用量檔換成記錄器（禁令 61、63）。
"""

from __future__ import annotations

import asyncio
import copy
import json
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from characterization.harness import make_ctx
from src.adapters.schemas import OpenAIChatRequest
from src.handlers import react_core
from src.handlers.adapters import retry
from src.handlers.adapters.base import HistoryCut, HistoryItem, RoundError
from src.handlers.adapters.openai_adapter import OpenAIAdapter
from src.handlers.adapters.usage import PartialUsage, estimate_partial_usage
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.session_persistence import UiGenerationStopped
from src.services import autonomy as autonomy_module
from src.services import compactor, completion, turn_spend
from src.services.autonomy import AutonomyConfigHealth, AutonomyService
from src.services.dispatchers import group
from src.services.models.manager import ModelManager
from src.services.telemetry import usage_cost_usd
from src.services.turn_spend import TURN_SPEND, TurnSpend
from src.tools import subagent_tools
from src.utils.tool_events import ToolCallEvent

from tests.support.hook_wiring import executor_with, run_tool

from .harness import RecordingAdapter, openai_text, openai_tools, reset_rhythm

if TYPE_CHECKING:
    from collections.abc import Callable

MODEL = "spend-model"  # 價目表上沒有：照保守價（US$3／15），是估的
SOUL = AgentIdentity.for_role("SpendSoul", "Owner")
STEP = 100_000  # 每一步的輸入 token：US$0.30
STEP_USD = usage_cost_usd({"prompt_tokens": STEP, "completion_tokens": 5}, model=MODEL)


def with_usage(raw: dict[str, Any], prompt: int = STEP) -> dict[str, Any]:
    return {**raw, "usage": {"prompt_tokens": prompt, "completion_tokens": 5}}


def tools(*names: str, prompt: int = STEP) -> dict[str, Any]:
    return with_usage(openai_tools(*((name, {}) for name in names or ("read",))), prompt)


def reply(text: str = "好了", prompt: int = STEP) -> dict[str, Any]:
    return with_usage(openai_text(text), prompt)


class Upstream(RecordingAdapter):
    """預排回應；``partials``：沒完成的那幾次，依序記多少用量."""

    def __init__(self, responses: list[Any], partials: list[PartialUsage] | None = None) -> None:
        super().__init__(OpenAIAdapter(), responses)
        self.partials = list(partials or [])

    def partial_usage(self, _state: Any) -> PartialUsage | None:
        return self.partials.pop(0) if self.partials else None


class Turn:
    """跑一輪主迴圈；``booked`` 是寫進用量檔的每一筆."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.booked: list[dict[str, int]] = []
        self.ran: list[str] = []
        self.stopped: UiGenerationStopped | None = None
        self.events: list[dict[str, Any]] = []
        self.on_tool: Callable[[str, dict[str, Any]], Any] | None = None

        async def execute(
            name: str, _args: Any, _rid: Any, ctx: dict[str, Any], queue: Any, **kwargs: Any
        ) -> str:
            self.ran.append(name)
            if self.on_tool is not None:
                await self.on_tool(name, ctx)
            await queue.put(ToolCallEvent(
                call_id=kwargs["call_id"], tool_name=name, arguments={}, status="ok",
                result_text="ok",
            ).to_result_sse())
            await queue.put(None)
            return "ok"

        executor = MagicMock()
        executor.return_value.execute_to_queue = AsyncMock(side_effect=execute)
        monkeypatch.setattr(react_core, "ToolExecutor", executor)
        monkeypatch.setattr(
            react_core, "accumulate_token_usage",
            lambda _who, _provider, usage, **_kw: self.booked.append(dict(usage)),
        )
        monkeypatch.setattr(react_core, "log_usage_audit", lambda *_a, **_k: None)

        async def no_wait(_seconds: float) -> None:
            return None

        monkeypatch.setattr(react_core, "_retry_sleep", no_wait)

    async def run(
        self, upstream: Upstream, *, tag: str = "spend", cap: float | None = None, **extra: Any
    ) -> dict[str, Any]:
        ids = (f"req-{tag}", f"sess-{tag}")
        reset_rhythm(*ids)
        ctx = make_ctx(*ids, model=MODEL, **{"ui_authorized": True, **extra})
        ctx.setdefault(TURN_SPEND, TurnSpend(cap))
        request = OpenAIChatRequest(model=MODEL, messages=[{"role": "user", "content": "做事"}])
        try:
            async for chunk in react_core.run_react_loop(upstream, request, ctx):
                if chunk.startswith("data: {"):
                    self.events.append(json.loads(chunk[6:]))
        except UiGenerationStopped as stopped:
            self.stopped = stopped
        finally:
            reset_rhythm(*ids)
        return ctx

    def progress(self, kind: str) -> list[dict[str, Any]]:
        return [event for event in self.events if event.get("kind") == kind]


@pytest.fixture
def turn(monkeypatch: pytest.MonkeyPatch) -> Turn:
    return Turn(monkeypatch)


def total(usages: list[dict[str, int]]) -> float:
    return sum(usage_cost_usd(usage, model=MODEL) for usage in usages)


# --- 記帳 ---


async def test_every_round_is_booked_once(turn: Turn) -> None:
    """完成的、重試放棄的、送出後失敗的都記，而且只記一次."""
    lost = PartialUsage({"prompt_tokens": 7_000, "completion_tokens": 3}, 7_000, True)
    busy = RoundError("busy", retry_note="busy", error_type="overloaded")
    upstream = Upstream(
        [tools(), busy, tools(prompt=300_000), RoundError("down", error_type="server_error")],
        [lost, lost],
    )
    ctx = await turn.run(upstream)
    assert len(turn.booked) == 4
    assert ctx[TURN_SPEND].spent_usd == pytest.approx(total(turn.booked))
    assert turn.stopped is not None
    shown = turn.progress("turn_spend")
    assert shown[-1]["cost"] == pytest.approx(total(turn.booked), abs=1e-6)
    assert shown[-1]["cap"] is None and shown[-1]["estimated"] is True


async def test_long_prompt_steps_use_their_own_price(turn: Turn) -> None:
    model = "claude-haiku-5-5"
    ledger = TurnSpend(None)
    run = react_core._RunUsage(model=model, spend=ledger)
    for prompt in (1_000, 900_000, 2_000):
        run.add({"prompt_tokens": prompt, "completion_tokens": 10}, prompt)
    assert ledger.spent_usd == pytest.approx(run.cost_usd)
    assert ledger.estimated is False


class SideCalls:
    """真的 ``complete_once``，只換掉最外層的傳輸；``answers`` 依序回答，``None``＝一直不回."""

    USAGE = {"prompt_tokens": 40_000, "completion_tokens": 100}

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.booked: list[dict[str, int]] = []
        self.answers: list[dict[str, Any] | None] = []

        async def post(_client: Any, url: str, **_kwargs: Any) -> httpx.Response:
            answer = self.answers.pop(0)
            if answer is None:
                await asyncio.Event().wait()
            return httpx.Response(200, json=answer, request=httpx.Request("POST", url))

        monkeypatch.setattr(httpx.AsyncClient, "post", post)
        monkeypatch.setattr(ModelManager, "get_models", lambda _self: [])
        monkeypatch.setattr("src.config.DEEPSEEK_API_KEY", "fake-deepseek", raising=False)
        monkeypatch.setattr("src.config.DEEPSEEK_BASE_URL", "https://d.test/v1", raising=False)
        monkeypatch.setattr(
            completion, "accumulate_token_usage",
            lambda _who, _purpose, usage, **_kw: self.booked.append(dict(usage)),
        )
        monkeypatch.setattr(completion, "log_usage_audit", lambda *_a, **_k: None)

    @classmethod
    def answer(cls, *, reported: bool = True) -> dict[str, Any]:
        raw = openai_text("看過了")
        return {**raw, "usage": cls.USAGE} if reported else {"choices": raw["choices"]}

    @staticmethod
    async def ask(purpose: str = "auto_reviewer", timeout_s: float = 5.0) -> Any:
        return await completion.complete_once(
            SOUL, purpose, "deepseek-chat", "system " * 50, "user " * 200, 100, timeout_s
        )


@pytest.fixture
def side(monkeypatch: pytest.MonkeyPatch) -> SideCalls:
    return SideCalls(monkeypatch)


async def test_reviewer_critic_and_summary_are_booked_once(
    side: SideCalls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """工具裡叫的（審查員、互審、評分）與整理，經真的執行器與真的 ``complete_once`` 記進這一輪."""

    async def reviewed_tool(**_kwargs: Any) -> str:
        await side.ask("auto_reviewer")
        await side.ask("critic")
        return "ok"

    side.answers = [side.answer() for _ in range(3)]
    ledger = TurnSpend(None)
    executor = executor_with(monkeypatch, {"read": reviewed_tool})
    result, _events = await run_tool(
        executor, "read", {"scope": "personal", "path": "a.md"}, extra={TURN_SPEND: ledger}
    )
    assert "ok" in result and len(side.booked) == 2

    monkeypatch.setattr(compactor, "_completer", [completion.complete_once])
    cut = HistoryCut([HistoryItem(role="user", text="x" * 9000)], 0, 0, lambda _text: None)

    async def summarize() -> None:
        await compactor.compact(
            cut, context={TURN_SPEND: ledger}, identity=SOUL, model="deepseek-chat",
            window=100_000, request=OpenAIChatRequest(model="m", messages=[]),
            memo=compactor.CompactionMemo(), before_replace=lambda: None,
        )

    await asyncio.create_task(summarize())
    assert len(side.booked) == 3
    each = usage_cost_usd(side.booked[0], model="deepseek-chat")
    assert ledger.spent_usd == pytest.approx(3 * each)
    # 都綁在工具與整理自己的 task 裡：這裡（回合結束後的剪裁、換家摘要）沒有綁
    side.answers = [side.answer()]
    await side.ask("summarizer")
    assert len(side.booked) == 4 and ledger.spent_usd == pytest.approx(3 * each)


@pytest.mark.parametrize("kind", ["unreported", "timeout"])
async def test_unreported_side_calls_are_estimated_only_in_the_ledger(
    side: SideCalls, kind: str
) -> None:
    side.answers = [side.answer(reported=False) if kind == "unreported" else None]
    ledger = TurnSpend(None)

    async def call() -> Any:
        turn_spend.bind_turn_spend({TURN_SPEND: ledger})
        return await side.ask(timeout_s=0.05 if kind == "timeout" else 5.0)

    result = await asyncio.create_task(call())
    assert result.ok is (kind == "unreported")
    assert side.booked == [] and result.usage == {}
    assert ledger.spent_usd > 0


async def test_an_unreadable_answer_still_books_the_input(side: SideCalls) -> None:
    """回應讀不懂也已計費：回覆當成沒有字，送出的輸入照估."""
    empty, unreadable = TurnSpend(None), TurnSpend(None)
    side.answers = [{"choices": []}, {"choices": [None]}]

    async def call(ledger: TurnSpend) -> Any:
        turn_spend.bind_turn_spend({TURN_SPEND: ledger})
        return await side.ask()

    await asyncio.create_task(call(empty))
    result = await asyncio.create_task(call(unreadable))
    assert not result.ok and side.booked == []
    assert unreadable.spent_usd == pytest.approx(empty.spent_usd) and empty.spent_usd > 0


async def test_a_call_that_never_left_costs_nothing(
    side: SideCalls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def stuck(*_args: Any) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(OpenAIAdapter, "prepare_request", stuck)
    ledger = TurnSpend(None)

    async def call() -> Any:
        turn_spend.bind_turn_spend({TURN_SPEND: ledger})
        return await side.ask(timeout_s=0.05)

    assert (await asyncio.create_task(call())).error.reason == "timeout"
    assert ledger.spent_usd == 0


@pytest.mark.parametrize("stream", [True, False])
async def test_unreported_usage_is_estimated(turn: Turn, stream: bool) -> None:
    """串流的估計照舊寫進用量檔；自訂連線（非串流）以前恆記 0，現在只記進這一輪的帳."""
    silent = {"choices": openai_text("答案" * 500)["choices"]}
    partial = PartialUsage({"prompt_tokens": 900, "completion_tokens": 1000}, 900, True)
    ctx = await turn.run(Upstream([silent], [partial] if stream else []))
    spent = ctx[TURN_SPEND].spent_usd
    assert spent > usage_cost_usd({"completion_tokens": 900}, model=MODEL)
    assert len(turn.booked) == (1 if stream else 0)
    if stream:
        assert spent == pytest.approx(total(turn.booked))


async def test_a_vendor_that_reports_zeros_is_estimated(turn: Turn, side: SideCalls) -> None:
    """回報全是 0 的自訂連線：照記 0，另外估一個，不然上限永遠不動."""
    zeros = {"prompt_tokens": 0, "completion_tokens": 0}
    ctx = await turn.run(Upstream([{**openai_text("答案" * 500), "usage": zeros}]))
    assert ctx[TURN_SPEND].spent_usd > usage_cost_usd({"completion_tokens": 900}, model=MODEL)
    assert total(turn.booked) == 0
    side.answers = [{**side.answer(), "usage": zeros}]
    ledger = TurnSpend(None)

    async def call() -> Any:
        turn_spend.bind_turn_spend({TURN_SPEND: ledger})
        return await side.ask()

    assert (await asyncio.create_task(call())).ok
    assert ledger.spent_usd > 0


@pytest.mark.parametrize("cached", [0, 600])
async def test_an_input_of_zero_is_not_a_report(
    turn: Turn, side: SideCalls, cached: int
) -> None:
    """只回報輸出的連線：輸入照送出的估，輸出不重複記；輸入全部來自快取的是真的有回報."""
    usage = {"prompt_tokens": cached, "completion_tokens": 5,
             "prompt_tokens_details": {"cached_tokens": cached}}
    ctx = await turn.run(Upstream([{**openai_text("答案" * 500), "usage": usage}]))
    side.answers = [{**side.answer(), "usage": usage}]
    ledger = TurnSpend(None)

    async def call() -> Any:
        turn_spend.bind_turn_spend({TURN_SPEND: ledger})
        return await side.ask()

    assert (await asyncio.create_task(call())).ok
    reported = usage_cost_usd(side.booked[0], model="deepseek-chat")
    main = ctx[TURN_SPEND].spent_usd
    if cached:
        assert main == pytest.approx(total(turn.booked)) and ledger.spent_usd == reported
    else:
        assert ledger.spent_usd > 5 * reported
        assert total(turn.booked) < main
        # 回覆有一千個字，但輸出已經回報 5：不照文字再估一次
        assert main < usage_cost_usd({"completion_tokens": 900}, model=MODEL)


@pytest.mark.parametrize("cached", [0, 900])
def test_a_cut_round_that_reported_no_input_is_estimated_too(cached: int) -> None:
    """被停止、逾時的那一步走另一條路：回報輸入 0 一樣照送出的估；快取也算輸入."""
    cut = estimate_partial_usage(
        request={"messages": "word " * 400}, output_text="", reported_input=(0, cached, 0),
        reported_output=3,
    )
    assert cut.usage["completion_tokens"] == 3
    assert cut.estimated is (cached == 0)
    assert cut.total_input == 900 if cached else cut.total_input > 300


def test_a_cost_that_is_not_a_number_stops_the_turn() -> None:
    """價目表寫了 NaN：算不出來就當成到了，不是永遠不停."""
    ledger = TurnSpend(5.0)
    assert not ledger.reached()
    ledger.spent_usd = float("nan")
    assert ledger.reached()
    ledger.cap_usd = None
    assert not ledger.reached()


def subagent_ctx(parent: dict[str, Any]) -> PipelineContext:
    child = subagent_tools._derive_context(parent)
    subagent_tools._mark_subagent_run(child, parent, "goal", subagent_tools._NO_SCOPE)
    return child


async def test_two_subagents_running_together_share_one_ledger(turn: Turn) -> None:
    parent = make_ctx("req-p", "sess-p", identity=SOUL)
    parent[TURN_SPEND] = TurnSpend(None)
    children = [subagent_ctx(parent) for _ in range(2)]
    assert children[0][TURN_SPEND] is children[1][TURN_SPEND] is parent[TURN_SPEND]
    await asyncio.gather(*(
        turn.run(Upstream([tools(), reply()]), tag=f"sub{i}", ui_authorized=False,
                 subagent_run=True, **{TURN_SPEND: child[TURN_SPEND]})
        for i, child in enumerate(children)
    ))
    assert parent[TURN_SPEND].spent_usd == pytest.approx(4 * STEP_USD)


async def test_a_subagent_of_a_turn_without_a_ledger_opens_the_parents() -> None:
    parent = make_ctx("req-n", "sess-n", identity=SOUL)
    child = subagent_ctx(parent)
    assert parent[TURN_SPEND] is child[TURN_SPEND]


async def test_parallel_subagents_overshoot_by_at_most_one_step_each(turn: Turn) -> None:
    ledger = TurnSpend(STEP_USD * 1.5)
    runs = [Upstream([tools() for _ in range(5)]) for _ in range(3)]
    ctxs = await asyncio.gather(*(
        turn.run(run, tag=f"par{i}", ui_authorized=False, subagent_run=True,
                 **{TURN_SPEND: ledger})
        for i, run in enumerate(runs)
    ))
    assert {ctx["model_error_type"] for ctx in ctxs} == {"turn_spend_cap"}
    assert ledger.spent_usd < ledger.cap_usd + 3 * STEP_USD


def test_the_ledger_is_the_same_object_after_copies() -> None:
    ledger = TurnSpend(5.0)
    ctx = PipelineContext(session_id="s")
    ctx[TURN_SPEND] = ledger
    assert ctx.model_copy()[TURN_SPEND] is ledger
    assert copy.deepcopy({"x": ledger})["x"] is ledger and copy.copy(ledger) is ledger


# --- 停止 ---


async def test_cap_stops_before_the_next_send(turn: Turn) -> None:
    # 沒回報用量的串流在這時還估得出上一步：沒送出的失敗不能再記一次
    again = PartialUsage({"prompt_tokens": STEP, "completion_tokens": 5}, STEP, True)
    upstream = Upstream([tools(), tools(), tools()], [again])
    ctx = await turn.run(upstream, cap=STEP_USD * 1.5)
    assert len(upstream.snapshots) == 2 and len(turn.booked) == 2
    assert ctx[TURN_SPEND].spent_usd == pytest.approx(2 * STEP_USD)  # 停下時不再估一次
    assert turn.stopped is not None and turn.stopped.generation == "error"
    assert ctx["model_error_type"] == "turn_spend_cap"
    # 最後的金額先到，再說原因
    kinds = [event.get("kind") for event in turn.events if event.get("type") == "touka_progress"]
    assert kinds[-2:] == ["turn_spend", "generation_failure"]
    assert turn.progress("turn_spend")[-1] == {
        "type": "touka_progress", "kind": "turn_spend", "cost": pytest.approx(2 * STEP_USD),
        "cap": STEP_USD * 1.5, "estimated": True,
    }
    assert turn.progress("generation_failure")[-1]["error_type"] == "turn_spend_cap"


async def test_a_retry_is_not_sent_after_the_cap(turn: Turn) -> None:
    lost = PartialUsage({"prompt_tokens": STEP, "completion_tokens": 5}, STEP, True)
    busy = RoundError("busy", retry_note="busy", error_type="overloaded")
    upstream = Upstream([busy, reply()], [lost])
    ctx = await turn.run(upstream, cap=STEP_USD / 2)
    assert len(upstream.snapshots) == 1 and ctx["model_error_type"] == "turn_spend_cap"


async def test_tools_of_the_paid_step_still_run(turn: Turn) -> None:
    """第一步就超過上限：付過錢的工具照跑，每一輪至少前進一步."""
    upstream = Upstream([tools("read", "write")])
    await turn.run(upstream, cap=STEP_USD / 100)
    assert turn.ran == ["read", "write"]
    results = [event for event in turn.events if event.get("type") == "tool_result"]
    assert [event["status"] for event in results] == ["success", "success"]
    assert turn.stopped is not None


async def test_the_reviewers_spending_counts_toward_the_cap(turn: Turn) -> None:
    async def reviewed(_name: str, ctx: dict[str, Any]) -> None:
        turn_spend.bind_turn_spend(ctx)
        turn_spend.book_side_call({"prompt_tokens": 10 * STEP}, model=MODEL)

    turn.on_tool = reviewed
    upstream = Upstream([tools(), tools()])
    await turn.run(upstream, cap=STEP_USD * 5)
    assert len(upstream.snapshots) == 1 and turn.stopped is not None


async def test_no_summary_call_after_the_cap(
    turn: Turn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同一個流程：沒上限時會整理；上限剛好在那一步到，就不再花一次摘要的錢."""
    monkeypatch.setattr(react_core, "get_context_window", lambda _model: STEP + 1_000)
    sent_before: list[int] = []
    raw = tools()
    raw["choices"][0]["message"]["content"] = "x" * 60_000

    async def run(cap: float | None) -> Upstream:
        upstream = Upstream([copy.deepcopy(raw) for _ in range(6)] + [reply()])

        async def summarize(*_args: Any, **_kwargs: Any) -> completion.CompletionResult:
            sent_before.append(len(upstream.snapshots))
            return completion.CompletionResult("", {}, 0.0, "error", None)

        monkeypatch.setattr(compactor, "_completer", [summarize])
        await turn.run(upstream, cap=cap)
        return upstream

    await run(None)
    first = sent_before[0]
    sent_before.clear()
    capped = await run(first * STEP_USD - 0.001)
    assert sent_before == [] and len(capped.snapshots) == first


async def test_compaction_is_skipped_when_the_ledger_is_full() -> None:
    space = MagicMock(context={TURN_SPEND: TurnSpend(0.1)})
    space.context[TURN_SPEND].spent_usd = 0.1
    lines = [line async for line in react_core._compact(space, MagicMock(), record_partial=None)]
    assert lines == [] and not space.adapter.replace_history.called


async def test_final_text_over_the_cap_still_completes(turn: Turn) -> None:
    ctx = await turn.run(Upstream([reply("做完了")]), cap=STEP_USD / 100)
    assert turn.stopped is None and not ctx.get("model_failed")
    assert turn.progress("generation_failure") == []
    assert turn.progress("turn_spend")[-1]["cost"] == pytest.approx(STEP_USD)


async def test_other_callers_get_the_sentence_instead_of_events(turn: Turn) -> None:
    ctx = await turn.run(Upstream([tools()]), cap=0.01, ui_authorized=False)
    text = "".join(
        event["choices"][0]["delta"].get("content") or ""
        for event in turn.events if event.get("choices")
    )
    assert "這一輪的花費到了上限" in text and ctx["model_failure_text"] in text
    assert turn.progress("turn_spend") == [] and turn.progress("generation_failure") == []


def test_the_stop_failure_hook_gets_a_name_it_knows() -> None:
    assert retry.stop_failure_type("turn_spend_cap") == "unknown"
    assert "turn_spend_cap" in retry.KNOWN_ERROR_TYPES


# --- 群聊、子代理 ---


def _open_group(monkeypatch: pytest.MonkeyPatch, generator: Any, ctx: PipelineContext) -> Any:
    """三位成員的群聊；``generator`` 決定每位說什麼."""
    roster = [{"name": name, "id": name} for name in ("A", "B", "C")]
    monkeypatch.setattr(group, "parse_group_roster", lambda *_a: roster)
    monkeypatch.setattr(group, "_refusal", lambda *_a: None)
    monkeypatch.setattr(group, "_member_brains", lambda _r: ({"A": "m", "B": "m", "C": "m"}, None))
    monkeypatch.setattr(group, "inject_mainline", AsyncMock())
    monkeypatch.setattr(group.soul_service, "apply_soul_to_request", MagicMock())
    monkeypatch.setattr(group, "record_working_brain", MagicMock())
    monkeypatch.setattr(group, "get_stream_generator", generator)
    request = OpenAIChatRequest(model="ToukaGroup", messages=[{"role": "user", "content": "@A"}])
    return group.dispatch_group_stream(request, "req", 0.0, ctx)


async def _group(
    monkeypatch: pytest.MonkeyPatch, *, sns: bool
) -> tuple[list[Any], list[str], PipelineContext]:
    """第二位花到上限."""
    seen: list[Any] = []

    async def generator(
        _brain: Any, _req: Any, who: Any, _rid: Any, _t0: Any, ctx: Any, **_kw: Any
    ) -> Any:
        seen.append(ctx[TURN_SPEND])

        async def chunks():
            if who.agent_id == "B":
                ctx["model_failed"] = True
                ctx["model_error_type"] = "turn_spend_cap"
                ctx["model_failure_text"] = "FAILED-LINE"
            else:
                yield 'data: {"choices": [{"index": 0, "delta": {"content": "hi"}}]}\n\n'
            yield "data: [DONE]\n\n"

        return chunks()

    ctx = PipelineContext(session_id="g", sns_source=sns)
    out = [chunk async for chunk in _open_group(monkeypatch, generator, ctx)]
    return seen, out, ctx


async def test_group_members_share_one_ledger(monkeypatch: pytest.MonkeyPatch) -> None:
    seen, _out, ctx = await _group(monkeypatch, sns=False)
    assert seen == [ctx[TURN_SPEND]] * 2 and isinstance(seen[0], TurnSpend)


async def test_sns_group_sends_one_failure_line(monkeypatch: pytest.MonkeyPatch) -> None:
    seen, out, _ctx = await _group(monkeypatch, sns=True)
    assert len(seen) == 2  # 第三位不再叫
    assert "".join(out).count("FAILED-LINE") == 1


async def test_closing_the_group_closes_the_speaking_member_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """系統結束這一輪時先關生成才存檔：成員的上游與工具不能等回收才停."""
    closed: list[str] = []

    async def generator(_brain: Any, _req: Any, who: Any, *_args: Any, **_kw: Any) -> Any:
        async def chunks():
            try:
                while True:
                    yield 'data: {"choices": [{"index": 0, "delta": {"content": "hi\\n"}}]}\n\n'
            finally:
                closed.append(who.agent_id)

        return chunks()

    stream = _open_group(monkeypatch, generator, PipelineContext(session_id="g"))
    async for chunk in stream:
        if '"hi' in chunk:
            break
    assert closed == []
    await stream.aclose()
    assert closed == ["A"]


def test_background_subagent_of_an_ended_turn_names_that_turn() -> None:
    reason = subagent_tools._failure_reason(subagent_tools.SubagentModelError("turn_spend_cap"))
    assert "派它的那一輪" in reason and "上限" in reason
    other = subagent_tools._failure_reason(subagent_tools.SubagentModelError("overloaded"))
    assert "overloaded" in other


# --- 設定 ---


def _service(config: dict[str, Any]) -> AutonomyService:
    service = AutonomyService.__new__(AutonomyService)
    service.config = config
    return service


async def test_disabled_cap_never_stops(turn: Turn) -> None:
    cap = _service({"turn_cap": {"enabled": False, "max_cost_usd": 0.01}}).turn_cap_usd()
    assert cap is None
    await turn.run(Upstream([tools(), tools(), reply()]), cap=cap)
    assert turn.stopped is None


@pytest.mark.parametrize(
    "config", [{}, {"turn_cap": None}, {"turn_cap": {"max_cost_usd": 0}}, {"turn_cap": "x"}]
)
def test_missing_section_uses_the_default(config: dict[str, Any]) -> None:
    assert _service(config).turn_cap_usd() == 5.0


def test_unreadable_config_uses_the_default(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(_target: Any) -> None:
        raise OSError

    monkeypatch.setattr(autonomy_module, "_read_config_file", unreadable)
    service = _service({})
    service._load_config(tmp_path / "autonomy.json")
    assert service.config_health == AutonomyConfigHealth(True, "autonomy_config_unreadable")
    assert service.turn_cap_usd() == 5.0


async def test_the_cap_is_read_once_per_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        turn_spend.autonomy_service, "config", {"turn_cap": {"max_cost_usd": 1.0}}
    )
    ctx: dict[str, Any] = {}
    ledger = turn_spend.turn_spend(ctx)
    monkeypatch.setattr(
        turn_spend.autonomy_service, "config", {"turn_cap": {"max_cost_usd": 9.0}}
    )
    assert turn_spend.turn_spend(ctx) is ledger and ledger.cap_usd == 1.0
