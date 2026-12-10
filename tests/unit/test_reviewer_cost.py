"""審查員花費（chat-readability A2 PR C，ADR-0342）。

Auto 審查員每次審查都有花費，記在被審靈魂的帳上（``complete_once`` 照舊記帳、稽核照舊）。
這次把每次的用量帶回 ``ReviewOutcome.usage``（含審查失敗、專案規則檢查），工具執行器把
這一回合的加總送 ``touka_progress{kind: "review_usage", total, cost}``（每次送累計值）；
本回合的 ``token_usage`` 不加這份。Claude 原生出口（不送 token_usage）也照樣送這份。

全部 sandbox；審查員一律用假的 Completer，不打 API（禁令 61）。
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import replace
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from src.handlers.claude_handler import handle_claude_request
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.safety import AuthPoliciesConfig
from src.routers import heartbeat as heartbeat_router
from src.services import auto_reviewer as reviewer_module
from src.services import telemetry
from src.services import tool_executor as executor_module
from src.services.activity_registry import activity_registry
from src.services.approval_service import approval_service
from src.services.auto_reviewer import (
    NO_REVIEW_USAGE,
    REVIEW_USAGE_CTX,
    AutoReviewer,
    BreakerCell,
    ReviewRequest,
    ReviewUsage,
)
from src.services.completion import CompletionError, CompletionResult
from src.services.permission_service import permission_service
from src.services.review.budget import _reset_review_ledger
from src.services.rhythm_service import rhythm_service
from src.services.tool_executor import ToolExecutor
from src.tools import subagent_tools
from src.utils.progress_events import review_usage_event
from src.utils.user_intent import chat_intent

from tests.helpers.claude_stream import delegate_stream_to_create
from tests.proxy.characterization.harness import drain, make_ctx, msg
from tests.support.session_db import empty_session_db as empty_session_db

pytestmark = pytest.mark.usefixtures("empty_session_db")

_SOUL = AgentIdentity.for_role(agent_id="ReviewCostProbe", role="Owner", is_human=False)
_EXAMPLE = (
    Path(__file__).resolve().parents[2] / "ToukaProxy" / "config" / "auth_policies.json.example"
)
_POLICY = AuthPoliciesConfig.model_validate(json.loads(_EXAMPLE.read_text(encoding="utf-8")))
_CONFIG = {"model": "claude-haiku-5-5", "max_tokens": 300, "timeout_s": 7.0}
_ALLOW = '{"verdict": "allow", "reason": "the user asked for it"}'
_COMPLIES = '{"verdict": "complies", "reason": "fine"}'
_VIOLATES = '{"verdict": "violates", "reason": "rule 1"}'
# 四欄加起來 10（和本回合 token_usage 的算法一樣：未快取輸入＋快取讀＋快取寫＋輸出）
_USAGE = {
    "prompt_tokens": 4,
    "completion_tokens": 3,
    "cache_read_input_tokens": 2,
    "cache_creation_input_tokens": 1,
}
_COST = 0.0025
_WAIT_S = 5.0


def _ok(text: str = _ALLOW, cost: float = _COST) -> CompletionResult:
    return CompletionResult(text=text, usage=dict(_USAGE), cost_usd=cost, stop_reason="end",
                            error=None)  # fmt: skip


def _billed_failure(reason: str = "max_tokens") -> CompletionResult:
    """送出去、有計費，但沒有可用的回答（例如被截斷）。"""
    return CompletionResult(
        text="", usage=dict(_USAGE), cost_usd=_COST, stop_reason="max_tokens",
        error=CompletionError(error_class="upstream_error", reason=reason, message="x"),
    )  # fmt: skip


class _FakeCompleter:
    def __init__(self, *results: CompletionResult | BaseException) -> None:
        self.results = list(results) or [_ok()]
        self.calls = 0

    async def __call__(self, identity, purpose, model, system, user, max_tokens, timeout_s,
                       response_schema=None) -> CompletionResult:  # fmt: skip
        self.calls += 1
        result = self.results[min(self.calls, len(self.results)) - 1]
        if isinstance(result, BaseException):
            raise result
        return result


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch):
    approval_service.reset_for_test()
    _reset_review_ledger()
    monkeypatch.setattr(reviewer_module.audit_service, "log_decision", lambda *_a: None)
    yield
    approval_service.reset_for_test()
    _reset_review_ledger()


def _reviewer(completer: _FakeCompleter, *, rules: str | None = None,
              rules_error: bool = False) -> AutoReviewer:  # fmt: skip
    async def _rules(_project_id: str) -> str | None:
        if rules_error:
            msg_text = "rules db down"
            raise OSError(msg_text)
        return rules

    return AutoReviewer(completer, config_loader=lambda: _CONFIG, rules_loader=_rules)


def _request(*, present: bool = True, project: bool = False) -> ReviewRequest:
    async def _project() -> str | None:
        return "proj-1"

    return ReviewRequest(
        tool_name="execute_command",
        arguments={"command": "pytest -q"},
        is_command=True,
        shell_kind="bash",
        human_present=present,
        user_intent=chat_intent([{"role": "user", "content": "跑一下測試"}]),
        session_id="s-cost",
        breaker=BreakerCell(),
        project_lookup=_project if project else None,
    )


async def _review(reviewer: AutoReviewer, request: ReviewRequest | None = None):
    async with asyncio.timeout(_WAIT_S):
        return await reviewer.review(_SOUL, request or _request())


# ── 審查員帶回這次的用量 ─────────────────────────────────────────────────────────


async def test_an_answer_brings_back_its_tokens_and_cost():
    outcome = await _review(_reviewer(_FakeCompleter(_ok())))
    assert outcome.verdict == "allow"
    assert (outcome.usage.tokens, outcome.usage.cost_usd) == (10, _COST)


@pytest.mark.parametrize("result", [_billed_failure(), _ok("not json")])
async def test_a_failed_review_still_counts_what_it_cost(result: CompletionResult):
    outcome = await _review(_reviewer(_FakeCompleter(result)))
    assert outcome.verdict == "escalate"
    assert (outcome.usage.tokens, outcome.usage.cost_usd) == (10, _COST)


async def test_a_review_that_never_answered_costs_nothing():
    outcome = await _review(_reviewer(_FakeCompleter(RuntimeError("boom"))))
    assert outcome.verdict == "escalate"
    assert (outcome.usage.tokens, outcome.usage.cost_usd) == (0, 0.0)


async def test_no_model_call_means_no_usage():
    completer = _FakeCompleter()
    outcome = await _review(_reviewer(completer), _request(present=False))  # 無人在場的終端不送審
    assert completer.calls == 0
    assert (outcome.usage.tokens, outcome.usage.cost_usd) == (0, 0.0)


@pytest.mark.parametrize(
    ("second", "verdict"),
    [(_ok(_COMPLIES, 0.001), "allow"), (_ok(_VIOLATES, 0.001), "escalate"),
     (_billed_failure(), "escalate")],
)  # fmt: skip
async def test_the_project_rules_check_adds_its_own_cost(second: CompletionResult, verdict: str):
    reviewer = _reviewer(_FakeCompleter(_ok(), second), rules="不要動 main 分支")
    outcome = await _review(reviewer, _request(project=True))
    assert outcome.verdict == verdict
    assert outcome.usage.tokens == 20
    assert outcome.usage.cost_usd == pytest.approx(_COST + second.cost_usd)


async def test_unreadable_rules_keep_the_first_answers_cost():
    reviewer = _reviewer(_FakeCompleter(_ok()), rules_error=True)
    outcome = await _review(reviewer, _request(project=True))
    assert outcome.verdict == "escalate"
    assert (outcome.usage.tokens, outcome.usage.cost_usd) == (10, _COST)


# ── 工具執行器：這一回合的加總送到畫面 ─────────────────────────────────────────


class _Recorder:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, **_kwargs: Any) -> str:
        self.calls += 1
        return json.dumps({"ok": True})


def _executor(monkeypatch: pytest.MonkeyPatch, completer: _FakeCompleter) -> ToolExecutor:
    reviewer = AutoReviewer(completer, config_loader=lambda: _CONFIG)
    monkeypatch.setattr(executor_module, "auto_reviewer", reviewer)
    recorder = _Recorder()
    bindings = dict(executor_module.BUILTIN_EXECUTION_BINDINGS)
    bindings["execute_command"] = replace(bindings["execute_command"], handler=recorder)
    monkeypatch.setattr(executor_module, "BUILTIN_EXECUTION_BINDINGS", bindings)
    monkeypatch.setattr(permission_service, "evaluate_policy", _POLICY.evaluate)
    return ToolExecutor(
        protocol_manager=None, tool_registry={"execute_command": recorder},
        memory_tool_registry={}, plugin_registry={}, enforce_advertised=False,
    )  # fmt: skip


def _turn_ctx(*, present: bool = True) -> dict[str, Any]:
    ctx: dict[str, Any] = {
        "identity": _SOUL,
        "auth_level": "Auto",
        "session_id": "s-cost-exec",
        "user_intent": chat_intent([{"role": "user", "content": "跑一下測試"}]),
    }
    if present:
        ctx["resumable_stream"] = True
    return ctx


async def _execute(executor: ToolExecutor, ctx: dict[str, Any]) -> list[dict[str, Any]]:
    queue: asyncio.Queue = asyncio.Queue()
    async with asyncio.timeout(_WAIT_S):
        await executor.execute_to_queue(
            "execute_command", {"command": "pytest -q"}, "req-cost", ctx, queue
        )
    events = []
    while not queue.empty():
        item = queue.get_nowait()
        if item is not None:
            events.append(item)
    return events


def _review_usage(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        e for e in events if e.get("type") == "touka_progress" and e.get("kind") == "review_usage"
    ]


async def test_each_review_sends_the_running_total_for_this_turn(monkeypatch):
    executor = _executor(monkeypatch, _FakeCompleter(_ok(), _billed_failure()))
    ctx = _turn_ctx()
    first = _review_usage(await _execute(executor, ctx))
    assert first == [{"type": "touka_progress", "kind": "review_usage", "total": 10, "cost": _COST}]
    # 第二次審查失敗（轉人、跳卡）也算錢；有人在場時卡片要人回，這裡直接拒絕
    task = asyncio.create_task(_execute(executor, ctx))
    async with asyncio.timeout(_WAIT_S):
        while not approval_service._pending:
            assert not task.done(), "審查失敗要跳卡"
            await asyncio.sleep(0.005)
    exec_id = next(iter(approval_service._pending))
    await approval_service.resolve(exec_id, approved=False, resolver="tester")
    second = _review_usage(await task)
    (event,) = second
    assert (event["total"], event["cost"]) == (20, pytest.approx(2 * _COST))


async def test_a_new_turn_starts_from_zero(monkeypatch):
    executor = _executor(monkeypatch, _FakeCompleter(_ok()))
    await _execute(executor, _turn_ctx())
    events = _review_usage(await _execute(executor, _turn_ctx()))
    assert [(e["total"], e["cost"]) for e in events] == [(10, _COST)]


async def test_no_review_call_sends_nothing(monkeypatch):
    executor = _executor(monkeypatch, _FakeCompleter())
    events = await _execute(executor, _turn_ctx(present=False))  # 無人在場的終端不送審
    assert _review_usage(events) == []
    assert not [e for e in events if e.get("kind") == "token_usage"]


async def test_usage_is_added_without_yielding_between_read_and_write():
    """同一個 ctx 同時記兩次：讀、加、存回之間沒有 await，結果是兩次的加總.

    同一格的審查一次一個之後，執行器上很難再撞到；這裡直接對記帳函式釘住這個不變式。
    """
    ctx: dict[str, Any] = {}
    call: Any = SimpleNamespace(ctx=ctx, queue=asyncio.Queue())
    usage = ReviewUsage(10, _COST)
    await asyncio.gather(
        executor_module._report_review_usage(call, usage),
        executor_module._report_review_usage(call, usage),
    )
    assert ctx[REVIEW_USAGE_CTX] == ReviewUsage(20, pytest.approx(2 * _COST))


async def test_two_tools_reviewed_at_once_in_one_round_add_up(monkeypatch):
    """同一輪兩個工具同時送審：共用 ctx 與佇列，累計值一路往上、最後是兩次的加總.

    同一格的審查一次一個（ADR-0354），第二個在第一個放掉鎖之後才問模型，和第一個的累計
    交錯。查專案換成不讀資料庫的版本：拿到審查結果之後一路走到累計，中間不讓出；累計若在
    讀與存回之間讓出（例如多了一個 await），會讀到舊值。
    """

    async def _no_project(_ctx: Any, _session_id: Any) -> None:
        return None

    monkeypatch.setattr(executor_module, "session_project_id_strict", _no_project)
    executor = _executor(monkeypatch, _FakeCompleter(_ok(), _ok()))
    ctx, queue = _turn_ctx(), asyncio.Queue()
    async with asyncio.timeout(_WAIT_S):
        await asyncio.gather(*(
            executor.execute_to_queue("execute_command", {"command": "pytest -q"}, f"req-{n}",
                                      ctx, queue)  # fmt: skip
            for n in range(2)
        ))
    events = []
    while not queue.empty():
        item = queue.get_nowait()
        if item is not None:
            events.append(item)
    assert [e["total"] for e in _review_usage(events)] == [10, 20]
    assert ctx[REVIEW_USAGE_CTX] == ReviewUsage(20, pytest.approx(2 * _COST))


async def test_the_executor_does_not_bill_the_reviewer_again(monkeypatch):
    """審查員那份只由 complete_once 記帳；執行器送畫面時不再加進用量或稽核."""
    names = ("accumulate_token_usage", "log_usage_audit")
    # 先記下原本的函式：telemetry 自己被換掉之後，getattr 拿到的就是間諜了
    originals = {name: getattr(telemetry, name) for name in names}

    def holders() -> list[tuple[ModuleType, str]]:
        return [
            (module, name)
            for module in list(sys.modules.values())
            if isinstance(module, ModuleType)
            for name in names
            if vars(module).get(name) is originals[name]
        ]

    spies = MagicMock()
    found = holders()
    assert (telemetry, "accumulate_token_usage") in found
    for module, name in found:
        monkeypatch.setattr(module, name, getattr(spies, name))
    assert holders() == []  # 每個拿著原本函式的模組（含執行器自己匯入的）都換成了間諜
    executor = _executor(monkeypatch, _FakeCompleter(_ok()))
    assert _review_usage(await _execute(executor, _turn_ctx()))  # 真的送審了
    spies.accumulate_token_usage.assert_not_called()
    spies.log_usage_audit.assert_not_called()


# ── 新的一回合從零開始：子代理、心跳的每個脈衝 ────────────────────────────────


def test_a_subagent_starts_its_own_reviewer_total_from_zero():
    parent = PipelineContext(session_id="s")
    parent[REVIEW_USAGE_CTX] = ReviewUsage(30, 0.0075)
    child = subagent_tools._derive_context(parent)
    subagent_tools._mark_subagent_run(child, parent, "goal", subagent_tools._NO_SCOPE)
    assert child.get(REVIEW_USAGE_CTX) == NO_REVIEW_USAGE
    assert parent[REVIEW_USAGE_CTX] == ReviewUsage(30, 0.0075)  # 父代理那份不動


async def test_each_heartbeat_pulse_starts_from_zero(monkeypatch):
    seen: list[Any] = []

    async def _pulse(_sid, _identity, _model, ctx, *_args, **_kwargs) -> int:
        seen.append(ctx.get(REVIEW_USAGE_CTX))
        ctx[REVIEW_USAGE_CTX] = ReviewUsage(10, _COST)  # 這個脈衝審過一次
        return 1

    activity_registry.reload_all()
    monkeypatch.setattr(heartbeat_router.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(heartbeat_router.model_manager, "check_models_health", AsyncMock())
    monkeypatch.setattr(heartbeat_router, "_execute_single_pulse", _pulse)
    try:
        await heartbeat_router._process_heartbeat_loop(
            final_session_id="hb-review-cost", identity=_SOUL, model_override=None,
            ctx=PipelineContext(), pulse_count=3, pulse_slots=1, t0=0.0, init_prompt="",
            is_home_mode=False,
        )  # fmt: skip
    finally:
        activity_registry.reload_all()
    assert seen == [NO_REVIEW_USAGE] * 3


# ── Claude 原生出口：不送 token_usage，審查員那份照送 ─────────────────────────


class _AnthropicShapedRequest:
    """型別名含 anthropic → claude 的原生出口（不送 token_usage，ADR-0244）。"""

    def __init__(self) -> None:
        self.model = "claude-3-5-sonnet"
        self.pulse_slots = None
        self.messages = [msg("user", "hi")]

    def model_dump(self, **_k: Any) -> dict[str, Any]:
        return {"model": "claude-3-5-sonnet", "max_tokens": 100,
                "messages": [{"role": "user", "content": "hi"}]}  # fmt: skip


def _block(btype: str, **attrs: Any) -> MagicMock:
    block = MagicMock()
    block.type = btype
    for key, value in attrs.items():
        setattr(block, key, value)
    return block


def _response(blocks: list[MagicMock], dump: list[dict[str, Any]]) -> MagicMock:
    """和 claude 的特徵化 golden 同一個假回應形狀."""
    resp = MagicMock()
    resp.content = blocks
    resp.usage = MagicMock()
    resp.usage.model_dump.return_value = {"input_tokens": 10, "output_tokens": 5}
    resp.model_dump.return_value = {
        "id": "msg_review_cost", "model": "claude-3-5-sonnet", "role": "assistant",
        "content": dump, "usage": {"input_tokens": 10, "output_tokens": 5},
    }  # fmt: skip
    return resp


async def test_the_native_anthropic_egress_still_carries_the_reviewer_share():
    sid = "sess-review-cost-native"
    rhythm_service.clear_session(sid)
    rhythm_service.clear_interrupt(sid)
    tool_round = _response(
        [_block("tool_use", id="c1", name="read", input={"path": "a"})],
        [{"type": "tool_use", "id": "c1", "name": "read", "input": {"path": "a"}}],
    )  # fmt: skip
    answer = _response([_block("text", text="好了")], [{"type": "text", "text": "好了"}])
    replies = [tool_round, answer]

    async def _create(**_k: Any) -> MagicMock:
        return replies.pop(0) if replies else answer

    client = MagicMock()
    client.messages.create = AsyncMock(side_effect=_create)
    delegate_stream_to_create(client)
    ctx = make_ctx(
        "req-review-cost-native", sid, anthropic_client=client, model="claude-3-5-sonnet"
    )

    async def _execute_to_queue(name, args, req_id, c, queue, **_kwargs):
        await queue.put(review_usage_event(10, _COST))
        await queue.put(None)
        return "ok"

    try:
        with patch("src.handlers.react_core.ToolExecutor") as executor_cls:
            executor_cls.return_value.execute_to_queue = AsyncMock(side_effect=_execute_to_queue)
            chunks = await drain(handle_claude_request(_AnthropicShapedRequest(), ctx))
    finally:
        rhythm_service.clear_session(sid)
        rhythm_service.clear_interrupt(sid)
    text = "".join(chunks)
    assert '"kind": "review_usage"' in text
    assert '"kind": "token_usage"' not in text
