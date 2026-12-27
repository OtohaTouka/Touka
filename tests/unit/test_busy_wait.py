"""廠商忙線時耐心等、等不到就先停下（ADR-0373）.

- 只有真人自己在網頁開的那一輪久等：同一步因忙線最多重試 8 次、單次最多 5 分鐘、同一輪累計最多
  15 分鐘；心跳、子代理、SNS、IDE、直接打 API 照舊最多送 3 次、單次最多 30 秒。
- 「忙線」只指廠商開始做之前就擋下的（429；串流的 503、529）。200 之後才說忙的、非串流的 503、529
  照一般失敗；廠商明說不要重試、額度用完的只送一次。
- 網頁與心跳等不到時收成可以按「繼續」的停下，hook 仍收到原本的錯誤名稱。
- 等待中按停止、Ctrl+Enter、別處花到上限都提早結束，被放棄的那次只記一次帳。

上游一律假傳輸，等待換成假的（不真睡；禁令 61）。
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import httpx2
import openai
import pytest
from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient
from src.adapters.schemas import OpenAIChatRequest, OpenAIMessage
from src.handlers import react_core
from src.handlers.adapters import responses_adapter, retry
from src.handlers.adapters.base import RoundError
from src.handlers.adapters.claude_adapter import ClaudeAdapter
from src.handlers.adapters.gemini_adapter import GeminiAdapter
from src.handlers.adapters.openai_adapter import OpenAIAdapter
from src.handlers.adapters.responses_adapter import ResponsesAdapter
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.session_persistence import UiGenerationStopped
from src.routers import heartbeat as hb
from src.services.interjection_queue import InMemoryInterjectionQueue
from src.services.rhythm_service import rhythm_service
from src.services.tool_images import SentImage, SentImages
from src.services.turn_spend import TURN_SPEND, TurnSpend
from src.utils.interrupted_turn import continuable
from src.utils.progress_events import (
    SYSTEM_ENDS,
    TURN_LIMIT_ENDS,
    TURN_PROVIDER_BUSY,
    TURN_PROVIDER_QUOTA,
    TURN_SPEND_CAP,
)

from tests.helpers.stream_transport import FakeUpstream, Reply, json_reply, sse, stream_reply

if TYPE_CHECKING:
    from collections.abc import Callable

_GUARD_S = 5.0
_SOUL = AgentIdentity.for_role("Sumi", "Owner")
_HUMAN = AgentIdentity(agent_id="otoha", human_role="user", is_human=True)
WEB = {"ui_authorized": True, "ui_requester": _HUMAN}
HEARTBEAT = {"heartbeat_run": True, "enable_autonomy": True}
_LADDER = [2.0, 4.0, 8.0, 16.0, 32.0, 64.0, 128.0, 256.0]
_USAGE = {"prompt_tokens": 30, "completion_tokens": 4}


def _text(text: str = "好") -> dict[str, Any]:
    return {"choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": text}}], "usage": _USAGE}


def _tool() -> dict[str, Any]:
    return {"choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
        "role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "read", "arguments": "{}"}}]}}],
        "usage": _USAGE}


def _busy(status: int = 429, body: Any = None, **headers: str) -> Reply:
    text = json.dumps(body if body is not None else {"error": {"message": "slow down"}})
    named = {key.replace("_", "-"): value for key, value in headers.items()}
    return Reply(status, [text.encode()], {"content-type": "application/json", **named})


def _ok(text: str = "好") -> Reply:
    return stream_reply(_text(text), "one")


class Waits:
    """假的等待：記下每次等幾秒；``on_wait`` 在等的時候做使用者的動作；``hang``＝一直等."""

    def __init__(self) -> None:
        self.seconds: list[float] = []
        self.on_wait: Callable[[], None] | None = None
        self.hang = False
        self.cancelled = 0

    async def sleep(self, seconds: float) -> None:
        self.seconds.append(seconds)
        if self.on_wait is not None:
            self.on_wait()
        if self.hang:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                raise


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> Waits:
    fake = Waits()
    monkeypatch.setattr(react_core, "_retry_sleep", fake.sleep)
    monkeypatch.setattr(react_core, "WAIT_CHECK_S", 0.01)
    return fake


@pytest.fixture
def booked(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    calls: list[dict] = []
    monkeypatch.setattr(react_core, "accumulate_token_usage",
                        lambda _who, _provider, usage, **_kw: calls.append(dict(usage)))
    monkeypatch.setattr(react_core, "log_usage_audit", lambda *_a, **_k: None)
    return calls


@pytest.fixture
def hooks(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    names: list[str] = []
    monkeypatch.setattr(react_core, "notify_stop_failure",
                        lambda _ctx, name, _text: names.append(name))
    return names


@pytest.fixture(autouse=True)
def tools(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    ran: list[str] = []

    async def run(_self: Any, name: str, _args: Any, _rid: Any, _ctx: Any, queue: Any,
                  **_kwargs: Any) -> str:
        ran.append(name)
        await queue.put(None)
        return "ok"

    monkeypatch.setattr(react_core.ToolExecutor, "execute_to_queue", run)
    return ran


class Turn:
    """跑完的一輪：事件、最後怎麼結束."""

    def __init__(self, ctx: dict[str, Any]) -> None:
        self.ctx = ctx
        self.chunks: list[str] = []
        self.stopped: str | None = None

    @property
    def events(self) -> list[dict[str, Any]]:
        return [json.loads(c[6:]) for c in self.chunks if c.startswith("data: {")]

    def progress(self, kind: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e.get("kind") == kind]

    @property
    def statuses(self) -> list[str]:
        return [e["status"] for e in self.events
                if e.get("type") == "touka_status" and "status" in e]

    @property
    def reason(self) -> str | None:
        failures = self.progress("generation_failure")
        return failures[-1]["error_type"] if failures else None


def _ctx(rid: str, **extra: Any) -> dict[str, Any]:
    return {"protocol_manager": MagicMock(get_all_tools=AsyncMock(return_value=[])),
            "tool_registry": {}, "memory_tool_registry": {}, "request_id": rid, "t0": 0.0,
            "agent_id": "Sumi", "identity": _SOUL, "is_toukasoul": True, "session_id": f"s-{rid}",
            "provider": "Grok", "url": "https://api.x.test/v1/chat/completions",
            "api_key": "fake-key", "custom_connection": False, **extra}


async def _run(ctx: dict[str, Any], adapter: Any = None, model: str = "grok-4",
               **loop: Any) -> Turn:
    request = OpenAIChatRequest(model=model, messages=[OpenAIMessage(role="user", content="hi")])
    turn = Turn(ctx)
    async with asyncio.timeout(_GUARD_S):
        try:
            async for chunk in react_core.run_react_loop(
                    adapter or OpenAIAdapter(stream=True), request, ctx, **loop):
                turn.chunks.append(chunk)
        except UiGenerationStopped as stop:
            turn.stopped = stop.generation
    return turn


# --- 哪些算忙線、要不要重試 ---


@pytest.mark.parametrize(("status", "streaming", "busy"), [
    (429, True, True), (429, False, True), (503, True, True), (503, False, False),
    (529, True, True), (529, False, False), (500, True, False), (502, True, False),
    (504, True, False), (408, True, False), (400, True, False),
])
def test_busy_is_only_what_was_refused_before_starting(
    status: int, streaming: bool, busy: bool
) -> None:
    assert retry.on_status(RoundError("x"), status, None, "n", streaming=streaming).busy is busy


@pytest.mark.parametrize("status", [429, 500, 503, 529])
@pytest.mark.parametrize("value", ["false", "true", None])
def test_should_retry_false_is_obeyed(status: int, value: str | None) -> None:
    headers = httpx.Headers({"X-Should-Retry": value} if value else {})
    error = retry.on_status(RoundError("x"), status, headers, "n", streaming=True)
    assert (error.retry_note is None) is (value == "false")
    assert error.busy is (status != 500)


@pytest.mark.parametrize("error", [
    {"code": "insufficient_quota", "type": "insufficient_quota"},
    {"type": "insufficient_quota", "code": None},
    {"code": "credit_balance_exhausted"}, {"code": "organization_spend_limit_exceeded"},
    {"code": "project_spend_limit_exceeded"}, {"code": "api_key_spend_limit_exceeded"},
    {"code": "organization_usage_limit_exceeded"},
    {"type": "rate_limit_error", "details": {"error_code": "enforced_spend_limit_reached"}},
])
def test_an_empty_account_is_not_retried_on_either_path(error: dict[str, Any]) -> None:
    code = retry.error_code({"error": error})
    refused = retry.on_status(RoundError("x"), 429, None, "n", streaming=True, code=code)
    after_200 = retry.on_error_body(RoundError("x"), error, "X")
    for found in (refused, after_200):
        assert (found.error_type, found.retry_note, found.busy) == ("billing_error", None, False)


@pytest.mark.parametrize("body", [
    {"error": {"code": "rate_limit_exceeded", "details": "text"}}, {"error": {"code": ["x"]}},
    {"error": {"code": 429, "details": {"error_code": {}}}}, {"error": "busy"}, [], "x", None,
])
def test_other_codes_are_not_an_empty_account(body: Any) -> None:
    error = retry.on_status(RoundError("x"), 429, None, "n", streaming=True,
                            code=retry.error_code(body))
    assert (error.error_type, error.retry_note, error.busy) == ("rate_limit", "n", True)


@pytest.mark.parametrize(("message", "kind"), [
    ("You have reached your specified API usage limits. You will regain access on x.",
     "billing_error"),
    ("You have reached your specified workspace API usage limits.", "billing_error"),
    ("messages: You have reached your specified API usage limits", "invalid_request"),
    ("image exceeds 5 MB maximum", "invalid_request"),
])
def test_anthropic_spend_limit_is_a_400_with_a_known_opening(message: str, kind: str) -> None:
    error = retry.on_status(RoundError("x", detail=message), 400, None, "n", streaming=True)
    assert (error.error_type, error.retry_note, error.busy) == (kind, None, False)
    # 拿掉圖再送沒有用：額度用完不算圖的問題
    images = SentImages(visible=True)
    images.add([SentImage(10, lambda _note: None)])
    assert images.to_blame(error.error_type) is (kind == "invalid_request")


@pytest.mark.parametrize(("body", "hook"), [
    ({"type": "service_unavailable_error", "code": "server_is_overloaded"}, "overloaded"),
    ({"code": "slow_down"}, "rate_limit"),
    ({"type": "rate_limit_error", "code": "slow_down"}, "rate_limit"),
])
def test_openai_busy_codes_after_200_are_retried_but_not_patient(
    body: dict[str, Any], hook: str
) -> None:
    error = retry.on_error_body(RoundError("x"), body, "X")
    assert (error.error_type, error.busy) == (hook, False)
    assert error.retry_note == f"X busy ({body['code']})"


@pytest.mark.parametrize(("nth", "after", "waited", "seconds"), [
    (1, None, 0, 2.0), (3, None, 0, 8.0), (8, None, 0, 256.0), (9, None, 0, None),
    (2, 0.0, 0, 4.0), (1, 300.0, 0, 300.0), (1, 301.0, 0, None), (1, 3600.0, 0, None),
    (1, 200.0, 700, 200.0), (1, 200.0, 701, None), (8, None, 644, 256.0), (8, None, 645, None),
    (1, None, 900, None),
])
def test_patient_wait(nth: int, after: float | None, waited: float, seconds: float | None) -> None:
    error = RoundError("x", retry_note="n", retry_after=after, busy=True)
    assert retry.patient_wait(error, nth, waited) == seconds
    assert retry.patient_wait(RoundError("x", busy=True), nth, waited) is None


# --- 誰可以久等 ---


@pytest.mark.parametrize(("extra", "patient"), [
    (WEB, True),
    ({**WEB, "incognito": True}, True),
    ({**WEB, "ui_requester": AgentIdentity.for_role("Sumi", "Owner")}, False),  # 靈魂的憑證＋無痕
    ({"ui_authorized": True}, False),
    ({**WEB, "ui_authorized": "yes"}, False),
    (HEARTBEAT, False),
    ({**WEB, "subagent_run": True, "ui_authorized": False}, False),
    ({**WEB, "subagent_run": True}, False),
    ({**HEARTBEAT, "subagent_run": True}, False),
    ({"sns_source": "discord"}, False),
    ({}, False),
], ids=["web", "incognito", "soul-incognito", "no-requester", "odd-flag", "heartbeat", "subagent",
        "subagent-ui", "heartbeat-subagent", "sns", "api"])
async def test_only_a_persons_own_web_turn_waits_patiently(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list, extra: dict, patient: bool
) -> None:
    upstream = FakeUpstream([_busy(retry_after="120")] * 12).install(monkeypatch)
    turn = await _run(_ctx("gate", **extra))
    if patient:
        assert waits.seconds == [*[120.0] * 6, 128.0]  # 第 8 次會超過 15 分鐘
        assert len(turn.progress("provider_wait")) == 14
    else:
        assert waits.seconds == [30.0, 30.0]  # 照舊最多送 3 次、單次最多 30 秒
        assert turn.progress("provider_wait") == []
    assert len(upstream.requests) == len(waits.seconds) + 1


@pytest.mark.parametrize("status", [429, 503, 529])
async def test_eight_busy_retries_then_the_turn_pauses(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list, hooks: list, status: int
) -> None:
    upstream = FakeUpstream([_busy(status)] * 10).install(monkeypatch)
    turn = await _run(_ctx("eight", **WEB))
    assert len(upstream.requests) == 9 and waits.seconds == _LADDER
    assert turn.statuses == [f"Grok busy ({status}), retrying... (attempt {n})"
                             for n in range(1, 9)]
    assert (turn.stopped, turn.reason) == ("error", TURN_PROVIDER_BUSY)
    assert turn.ctx["model_error_type"] == TURN_PROVIDER_BUSY
    # hook 收到的還是 Claude Code 有的名稱
    assert hooks == [{429: "rate_limit", 503: "server_error", 529: "overloaded"}[status]]
    assert booked == []  # 開始之前就被擋：不計費


async def test_the_countdown_says_how_long_and_which_try(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list
) -> None:
    monkeypatch.setattr(react_core, "get_current_epoch", lambda: 1_000.0)
    FakeUpstream([_busy(retry_after="80"), _busy(), _ok()]).install(monkeypatch)
    turn = await _run(_ctx("count", **WEB))
    first = {"type": "touka_progress", "kind": "provider_wait", "state": "waiting",
             "seconds": 80.0, "until_ms": 1_080_000, "attempt": 1, "max": 8}
    done = {"type": "touka_progress", "kind": "provider_wait", "state": "done"}
    assert turn.progress("provider_wait") == [
        first, done, {**first, "seconds": 4.0, "until_ms": 1_004_000, "attempt": 2}, done]
    assert turn.stopped is None


async def test_other_failures_still_get_three_sends(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list
) -> None:
    for failing in ([_busy(500)] * 4, [Reply(error=httpx.ConnectError("down"))] * 4):
        waits.seconds.clear()
        upstream = FakeUpstream(failing).install(monkeypatch)
        turn = await _run(_ctx("plain", **WEB))
        assert len(upstream.requests) == 3 and waits.seconds == [2.0, 4.0]
        assert turn.reason not in SYSTEM_ENDS and turn.progress("provider_wait") == []


async def test_the_two_kinds_are_counted_apart_and_send_at_most_eleven(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list
) -> None:
    replies = [_busy(500), *[_busy()] * 4, _busy(500), *[_busy()] * 4, _busy(), _busy()]
    upstream = FakeUpstream(replies).install(monkeypatch)
    turn = await _run(_ctx("mix", **WEB))
    assert len(upstream.requests) == 11
    assert waits.seconds == [2.0, *_LADDER[:4], 4.0, *_LADDER[4:]]
    assert turn.reason == TURN_PROVIDER_BUSY


@pytest.mark.parametrize(("status", "sends", "reason"), [
    (503, 3, "server_error"), (529, 3, "overloaded"), (429, 9, TURN_PROVIDER_BUSY)])
async def test_a_custom_connection_only_waits_for_429(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list, status: int, sends: int,
    reason: str
) -> None:
    """非串流的 503、529 可能是上游做完、中轉站才回錯：不多送."""
    upstream = FakeUpstream([_busy(status)] * 10).install(monkeypatch)
    turn = await _run(_ctx("custom", **WEB, custom_connection=True))
    assert (len(upstream.requests), turn.reason) == (sends, reason)


@pytest.mark.parametrize("extra", [WEB, HEARTBEAT, {**WEB, "custom_connection": True}, {}],
                         ids=["web", "heartbeat", "custom", "api"])
async def test_a_provider_that_says_do_not_retry_is_sent_once(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list, extra: dict
) -> None:
    upstream = FakeUpstream([_busy(503, x_should_retry="false")] * 2).install(monkeypatch)
    turn = await _run(_ctx("no-retry", **extra))
    assert len(upstream.requests) == 1 and waits.seconds == []
    paused = extra in (WEB, HEARTBEAT)
    assert turn.ctx["model_error_type"] == (TURN_PROVIDER_BUSY if paused else "server_error")


def _sdk_transport(reply: httpx2.Response, seen: list) -> httpx2.MockTransport:
    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(reply.status_code, headers=reply.headers, content=reply.content)

    return httpx2.MockTransport(handle)


async def _run_family(monkeypatch: pytest.MonkeyPatch, family: str, status: int, body: dict,
                      headers: dict[str, str], extra: dict) -> tuple[int, Turn]:
    """四家各用自己的線路收同一個拒絕；回（送了幾次, 那一輪）."""
    if family in ("compat", "gemini"):
        named = {key.replace("-", "_"): value for key, value in headers.items()}
        upstream = FakeUpstream([_busy(status, body, **named)] * 12).install(monkeypatch)
        if family == "compat":
            return len(upstream.requests), await _run(_ctx("fam", **extra))
        turn = await _run(_ctx("fam", gemini_api_key="k", **extra), GeminiAdapter(stream=True),
                          "gemini-2.5-flash")
        return len(upstream.requests), turn
    seen: list = []
    transport = _sdk_transport(httpx2.Response(status, headers=headers, json=body), seen)
    if family == "claude":
        client = AsyncAnthropic(api_key="k", base_url="https://a.test", max_retries=0,
                                http_client=DefaultAsyncHttpxClient(transport=transport))
        try:
            turn = await _run(_ctx("fam", anthropic_client=client, **extra),
                              ClaudeAdapter(stream=True), "claude-opus-5-5")
        finally:
            await client.close()
        return len(seen), turn
    real = openai.DefaultAsyncHttpxClient
    monkeypatch.setattr(responses_adapter, "DefaultAsyncHttpxClient",
                        lambda **kw: real(transport=transport, **kw))
    turn = await _run(_ctx("fam", base_url="https://o.test/v1", **extra),
                      ResponsesAdapter(stream=True), "gpt-6-astra")
    return len(seen), turn


FAMILIES = ["compat", "gemini", "claude", "responses"]


@pytest.mark.parametrize("family", FAMILIES)
async def test_every_provider_line_waits_for_a_503_and_obeys_do_not_retry(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list, family: str
) -> None:
    body = {"type": "error", "error": {"type": "x", "message": "busy"}}
    _count, turn = await _run_family(monkeypatch, family, 503, body, {}, WEB)
    assert waits.seconds == _LADDER and turn.reason == TURN_PROVIDER_BUSY
    waits.seconds.clear()
    _count, turn = await _run_family(monkeypatch, family, 503, body,
                                     {"x-should-retry": "false"}, WEB)
    assert waits.seconds == [] and turn.reason == TURN_PROVIDER_BUSY


@pytest.mark.parametrize(("family", "error"), [
    ("compat", {"code": "insufficient_quota"}), ("compat", {"type": "insufficient_quota"}),
    ("responses", {"code": "insufficient_quota"}),
    ("claude", {"type": "rate_limit_error",
                "details": {"error_code": "enforced_spend_limit_reached"}}),
])
@pytest.mark.parametrize("extra", [WEB, HEARTBEAT, {}], ids=["web", "heartbeat", "api"])
async def test_an_empty_account_is_sent_once_and_pauses(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list, hooks: list, family: str,
    error: dict, extra: dict
) -> None:
    body = {"type": "error", "error": {"message": "no credit", **error}}
    _count, turn = await _run_family(monkeypatch, family, 429, body, {}, extra)
    assert waits.seconds == [] and turn.statuses == [] and hooks == ["billing_error"]
    expected = TURN_PROVIDER_QUOTA if extra else "billing_error"
    assert turn.ctx["model_error_type"] == expected


async def test_quota_after_200_is_sent_once(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list
) -> None:
    body = sse({"error": {"code": "insufficient_quota", "message": "no"}}, done=False)
    upstream = FakeUpstream([Reply(pieces=[body])] * 2).install(monkeypatch)
    turn = await _run(_ctx("quota-200", **WEB))
    assert len(upstream.requests) == 1 and turn.reason == TURN_PROVIDER_QUOTA


async def test_busy_said_after_200_is_a_failure_not_a_pause(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list
) -> None:
    """每次都可能估進整份輸入：送 3 次就停、標失敗."""
    chunk = sse({"error": {"type": "overloaded_error", "message": "x"}}, done=False)
    whole = {"error": {"type": "overloaded_error", "message": "x"}}
    for replies, extra in (([Reply(pieces=[chunk])] * 4, {}),
                           ([json_reply(whole)] * 4, {"custom_connection": True})):
        waits.seconds.clear()
        upstream = FakeUpstream(replies).install(monkeypatch)
        turn = await _run(_ctx("late-busy", **WEB, **extra))
        assert len(upstream.requests) == 3 and turn.reason == "overloaded"
        assert turn.progress("provider_wait") == []


async def test_busy_after_200_with_usage_is_booked_once(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list
) -> None:
    body = {"error": {"type": "overloaded_error", "message": "x"}, "usage": _USAGE}
    upstream = FakeUpstream([json_reply(body)] * 2).install(monkeypatch)
    turn = await _run(_ctx("late-paid", **WEB, custom_connection=True))
    assert len(upstream.requests) == 1 and len(booked) == 1 and turn.reason == "overloaded"


# --- 廠商說要等多久 ---


@pytest.mark.parametrize(("header", "seconds"), [
    ("0", 2.0), ("300", 300.0), ("301", None), ("3600", None),
    ("Wed, 21 Oct 2026 07:29:00 GMT", 72.0),
])
async def test_retry_after_is_taken_at_face_value(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list, header: str, seconds: float | None
) -> None:
    monkeypatch.setattr(retry, "get_current_epoch", lambda: 1792567668.0)
    upstream = FakeUpstream([_busy(retry_after=header), _ok()]).install(monkeypatch)
    turn = await _run(_ctx("after", **WEB))
    if seconds is None:  # 太久：馬上停下，不先白等
        assert waits.seconds == [] and len(upstream.requests) == 1
        assert turn.reason == TURN_PROVIDER_BUSY and turn.progress("provider_wait") == []
    else:
        assert waits.seconds == [seconds] and turn.stopped is None


async def test_gemini_retry_info_is_taken_at_face_value(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list
) -> None:
    body = {"error": {"code": 429, "details": [{"retryDelay": "90s"}]}}
    await _run_family(monkeypatch, "gemini", 429, body, {}, WEB)
    assert waits.seconds[:3] == [90.0, 90.0, 90.0]


async def test_fifteen_minutes_are_shared_by_the_whole_turn(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list
) -> None:
    """工具步驟、群聊成員共用同一份；按「繼續」是新的一輪，重新算."""
    ledger = TurnSpend(None)
    ctx = _ctx("total", **WEB, **{TURN_SPEND: ledger})
    replies = [_busy(retry_after="290"), stream_reply(_tool(), "one"),
               _busy(retry_after="290"), _ok()]
    FakeUpstream(replies).install(monkeypatch)
    assert (await _run(ctx)).stopped is None
    assert 580 <= ledger.waited_s < 585
    FakeUpstream([_busy(retry_after="290"), _busy(retry_after="290")]).install(monkeypatch)
    member = await _run(_ctx("member", **WEB, **{TURN_SPEND: ledger}))  # 下一位成員
    assert waits.seconds == [290.0] * 3 and member.reason == TURN_PROVIDER_BUSY
    FakeUpstream([_busy(retry_after="290"), _ok()]).install(monkeypatch)
    again = await _run(_ctx("again", **WEB))
    assert again.stopped is None and waits.seconds == [290.0] * 4


async def test_the_time_a_refusal_took_counts_too(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list
) -> None:
    """被拒那次送出花的時間也算：慢慢才拒絕的廠商不能把一輪拖過 15 分鐘."""
    clock = {"now": 1_000.0}
    monkeypatch.setattr(react_core, "get_current_epoch", lambda: clock["now"])
    ledger = TurnSpend(None)
    upstream = FakeUpstream(
        [_busy(retry_after="200")] * 9,
        on_request=lambda _n: clock.__setitem__("now", clock["now"] + 100),
    ).install(monkeypatch)
    turn = await _run(_ctx("slow", **WEB, **{TURN_SPEND: ledger}))
    assert waits.seconds == [200.0] * 3 and len(upstream.requests) == 4  # 不算的話是 4 次
    assert turn.reason == TURN_PROVIDER_BUSY


# --- 等的時候 ---


async def test_a_heartbeat_told_to_stop_while_waiting_ends_soon(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list
) -> None:
    ctx = _ctx("hb-stop", **HEARTBEAT)
    waits.hang = True
    waits.on_wait = lambda: rhythm_service.interrupt_session(ctx["session_id"])
    upstream = FakeUpstream([_busy(500)] * 3).install(monkeypatch)
    try:
        turn = await _run(ctx)
    finally:
        rhythm_service.clear_session(ctx["session_id"])
    assert len(upstream.requests) == 1 and waits.cancelled == 1
    assert "⏹️ 已由使用者中斷。" in "".join(turn.chunks)


async def test_cancelling_the_wait_books_nothing_more_and_leaves_no_task(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list
) -> None:
    waits.hang = True
    started = asyncio.Event()
    waits.on_wait = started.set
    half = sse({"choices": [{"index": 0, "delta": {"content": "abcdefg"}}]},
               {"error": {"type": "server_error", "message": "x"}}, done=False)
    upstream = FakeUpstream([Reply(pieces=[half])] * 2).install(monkeypatch)
    before = asyncio.all_tasks()
    task = asyncio.create_task(_run(_ctx("cancel", **WEB)))
    async with asyncio.timeout(_GUARD_S):
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert len(upstream.requests) == 1 and len(booked) == 1 and waits.cancelled == 1
    assert asyncio.all_tasks() == before


async def test_closing_during_the_wait_books_nothing_more(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list
) -> None:
    waits.hang = True
    monkeypatch.setattr(react_core, "_KEEPALIVE_S", 0.01)
    half = sse({"choices": [{"index": 0, "delta": {"content": "abcdefg"}}]},
               {"error": {"type": "server_error", "message": "x"}}, done=False)
    FakeUpstream([Reply(pieces=[half])] * 2).install(monkeypatch)
    loop = react_core.run_react_loop(
        OpenAIAdapter(stream=True),
        OpenAIChatRequest(model="grok-4", messages=[OpenAIMessage(role="user", content="hi")]),
        _ctx("close", **WEB))
    async with asyncio.timeout(_GUARD_S):
        async for chunk in loop:
            if chunk == ": heartbeat\n\n":
                break
        await loop.aclose()
    assert len(booked) == 1 and waits.cancelled == 1


async def test_closing_mid_stream_books_once_and_closes_upstream_first(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list
) -> None:
    order: list[str] = []
    real_close = OpenAIAdapter.close

    async def close(self: Any, state: Any) -> None:
        order.append("closed" if all(r.is_closed for r in upstream.responses) else "still open")
        await real_close(self, state)

    monkeypatch.setattr(OpenAIAdapter, "close", close)
    monkeypatch.setattr(react_core, "_KEEPALIVE_S", 0.01)
    half = sse({"choices": [{"index": 0, "delta": {"content": "abcdefg"}}]}, done=False)
    upstream = FakeUpstream([Reply(pieces=[half, asyncio.Event()])],
                            close_turns=3).install(monkeypatch)
    loop = react_core.run_react_loop(
        OpenAIAdapter(stream=True),
        OpenAIChatRequest(model="grok-4", messages=[OpenAIMessage(role="user", content="hi")]),
        _ctx("mid", **WEB))
    async with asyncio.timeout(_GUARD_S):
        await upstream_item(loop, upstream)
        await loop.aclose()
    assert order == ["closed"] and len(booked) == 1
    upstream.assert_all_closed()


async def upstream_item(loop: Any, upstream: FakeUpstream) -> None:
    """收到停住之後才來的那個心跳：這時半截內容已經讀走."""
    async for _chunk in loop:
        if upstream.waiting.is_set():
            return


async def test_an_error_from_the_wait_itself_is_not_swallowed(
    monkeypatch: pytest.MonkeyPatch, booked: list
) -> None:
    monkeypatch.setattr(react_core, "_retry_sleep", AsyncMock(side_effect=RuntimeError("clock")))
    upstream = FakeUpstream([_busy(), _ok()]).install(monkeypatch)
    with pytest.raises(RuntimeError, match="clock"):
        await _run(_ctx("raise", **WEB))
    assert len(upstream.requests) == 1


async def test_ctrl_enter_during_the_wait_goes_into_the_next_send(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list
) -> None:
    ctx = _ctx("urgent", **WEB)
    queue = InMemoryInterjectionQueue()
    waits.hang = True
    waits.on_wait = lambda: queue.enqueue(ctx["session_id"], "st", "改看 b", urgent=True)
    half = sse({"choices": [{"index": 0, "delta": {"content": "abcdefg"}}]},
               {"error": {"type": "server_error", "message": "x"}}, done=False)
    upstream = FakeUpstream([Reply(pieces=[half]), _ok("改好了")]).install(monkeypatch)
    turn = await _run(ctx, interjections=queue,
                      stream_state=lambda _sid: {"stream_id": "st", "status": "active"})
    assert "改看 b" in upstream.sent[1]["messages"][-1]["content"]
    assert [e for e in turn.events if e.get("type") == "round_interrupted_by_user"] == []
    assert [e["type"] for e in turn.events if e.get("type") == "interjection_delivered"]
    assert len(booked) == 2 and waits.cancelled == 1  # 被放棄的一次＋成功的一次


async def test_a_cap_reached_elsewhere_ends_the_wait_as_the_cap(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list
) -> None:
    ledger = TurnSpend(1.0)
    waits.hang = True
    waits.on_wait = lambda: setattr(ledger, "spent_usd", 2.0)
    upstream = FakeUpstream([_busy(), _ok()]).install(monkeypatch)
    turn = await _run(_ctx("cap", **WEB, **{TURN_SPEND: ledger}))
    assert len(upstream.requests) == 1 and turn.reason == TURN_SPEND_CAP


async def test_a_paid_failure_that_reaches_the_cap_does_not_start_waiting(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list
) -> None:
    waits.hang = True
    ledger = TurnSpend(1.0)
    ledger.spent_usd = 1.0
    ledger.cap_usd = 2.0
    monkeypatch.setattr(OpenAIAdapter, "partial_usage",
                        lambda *_a: setattr(ledger, "spent_usd", 3.0))
    upstream = FakeUpstream([_busy(), _ok()]).install(monkeypatch)
    turn = await _run(_ctx("cap2", **WEB, **{TURN_SPEND: ledger}))
    assert len(upstream.requests) == 1 and turn.reason == TURN_SPEND_CAP


async def test_generation_time_does_not_include_waiting(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list
) -> None:
    clock = {"now": 1_000.0}

    def tick(seconds: float) -> None:
        clock["now"] += seconds

    monkeypatch.setattr(react_core, "get_current_epoch", lambda: clock["now"])
    waits.on_wait = lambda: tick(50)
    FakeUpstream([_busy(), _ok()], on_request=lambda _n: tick(3)).install(monkeypatch)
    turn = await _run(_ctx("gen", **WEB))
    telemetry = next(e["telemetry"] for e in turn.events if e.get("type") == "touka_status"
                     and "telemetry" in e)
    assert telemetry["pure_gen_ms"] == 6_000


# --- 總開關、心跳、「繼續」 ---


@pytest.mark.parametrize("extra", [WEB, HEARTBEAT], ids=["web", "heartbeat"])
async def test_one_send_tools_send_once_and_never_pause(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list, extra: dict
) -> None:
    """四個計量工具把它設成 1：禁令 61 核准的次數不會變多."""
    monkeypatch.setattr(react_core, "MAX_SEND_ATTEMPTS", 1)
    for refusal in (_busy(), _busy(429, {"error": {"code": "insufficient_quota"}})):
        upstream = FakeUpstream([refusal] * 2).install(monkeypatch)
        turn = await _run(_ctx("one", **extra))
        assert len(upstream.requests) == 1 and waits.seconds == []
        assert turn.ctx["model_error_type"] in ("rate_limit", "billing_error")


@pytest.mark.parametrize("reason", [TURN_PROVIDER_BUSY, TURN_PROVIDER_QUOTA])
def test_a_paused_pulse_can_be_continued(reason: str) -> None:
    assert reason in TURN_LIMIT_ENDS and reason in retry.KNOWN_ERROR_TYPES
    ctx = PipelineContext(model_failed=True, model_error_type=reason)
    fields = hb._failed_pulse_fields(ctx, {"steps": []})
    assert fields["endedBy"] == reason
    tree = {"currentId": "a", "messages": {
        "a": {"id": "a", "role": "assistant", "name": "Sumi", "childrenIds": [], **fields}}}
    assert continuable(tree, "a")


async def test_a_heartbeat_pauses_after_three_sends(
    monkeypatch: pytest.MonkeyPatch, waits: Waits, booked: list
) -> None:
    upstream = FakeUpstream([_busy(retry_after="120")] * 4).install(monkeypatch)
    turn = await _run(_ctx("hb", **HEARTBEAT))
    assert len(upstream.requests) == 3 and waits.seconds == [30.0, 30.0]
    ctx = PipelineContext(**{key: turn.ctx[key] for key in ("model_failed", "model_error_type")})
    assert hb._failed_pulse_fields(ctx, {})["endedBy"] == TURN_PROVIDER_BUSY


def test_a_fake_requester_does_not_count_as_a_person() -> None:
    fake = SimpleNamespace(is_human=True)
    assert not react_core._web_turn({"ui_authorized": True, "ui_requester": fake})
