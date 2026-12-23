"""回覆寫到輸出上限時自動接著寫（ADR-0373）.

- 真人的網頁那一輪和心跳自己的脈衝才接；整次最多 3 次，用過工具也不歸零。
- 不接的：上下文滿、最後不是文字、收尾輪、呼叫端自己給了上限、成本閘、放不下、沒人在場又沒有輪數。
- 接續那次失敗：忙線、額度、花費上限停在可以按「繼續」；其他退回上一段，照正常結束、給截斷提示。
- 四家都先把寫好的那段原樣放回去，再接一則說明；檢查看到的是接起來的全文。

上游用錄製台（只換 ``send_round``）或假傳輸，不連外（禁令 61）。
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from characterization.harness import make_ctx
from src.adapters.schemas import OpenAIChatRequest
from src.handlers import react_core
from src.handlers.adapters.base import CONTINUE_WRITING_NOTE, RoundError
from src.handlers.adapters.claude_adapter import ClaudeAdapter
from src.handlers.adapters.gemini_adapter import GeminiAdapter
from src.handlers.adapters.openai_adapter import OpenAIAdapter
from src.handlers.adapters.responses_adapter import ResponsesAdapter
from src.models.identity import AgentIdentity
from src.models.session_persistence import UiGenerationStopped
from src.services import context_room
from src.services.interjection_queue import InMemoryInterjectionQueue
from src.services.rhythm_service import HEADLESS_FALLBACK_ROUNDS, rhythm_service
from src.services.turn_spend import TURN_SPEND, TurnSpend
from src.utils.presence import TURN_PRESENCE, TurnPresence
from src.utils.progress_events import TURN_PROVIDER_BUSY, TURN_PROVIDER_QUOTA, TURN_SPEND_CAP

from tests.helpers.stream_transport import FakeUpstream, Reply, sse, stream_reply

from .harness import (
    FakeBlock,
    FakeMessage,
    Run,
    drive,
    openai_text,
    openai_tools,
    to_plain,
)

if TYPE_CHECKING:
    from collections.abc import Callable

_HUMAN = AgentIdentity(agent_id="otoha", human_role="user", is_human=True)
WEB = {"ui_authorized": True, "ui_requester": _HUMAN, "resumable_stream": True,
       TURN_PRESENCE: TurnPresence(last_action_at=9e12)}
HEARTBEAT = {"heartbeat_run": True, "enable_autonomy": True}
_CALL = ("vault_tools", {"action": "list"})
_TOOL = {"type": "function", "function": {
    "name": "vault_tools", "description": "檔案",
    "parameters": {"type": "object", "properties": {}}}}


def cut(text: str = "段") -> dict[str, Any]:
    """相容 Chat 的一段，寫到輸出上限被切斷."""
    reply = openai_text(text)
    reply["choices"][0]["finish_reason"] = "length"
    return reply


def _request(model: str = "grok-4", **extra: Any) -> OpenAIChatRequest:
    return OpenAIChatRequest(model=model, tools=[_TOOL],
                             messages=[{"role": "user", "content": "寫長文"}], **extra)


async def _go(monkeypatch: pytest.MonkeyPatch, replies: list, *, ctx: dict | None = None,
              request: Any = None, adapter: Any = None, tag: str = "cont") -> Run:
    return await drive(monkeypatch, adapter or OpenAIAdapter(), request or _request(), replies,
                       tag=tag, ctx_extra=WEB if ctx is None else ctx)


def _events(run: Run) -> list[dict]:
    return [json.loads(chunk[6:]) for chunk in run.chunks if chunk.startswith("data: {")]


def _text(run: Run) -> str:
    return "".join(choice["delta"].get("content") or "" for event in _events(run)
                   for choice in event.get("choices") or [] if "delta" in choice)


def _notices(run: Run, kind: str) -> list[dict]:
    return [event.get("params") for event in _events(run)
            if event.get("type") == "turn_notice" and event.get("kind") == kind]


def _fallback_logged(caplog: pytest.LogCaptureFixture, error_type: str) -> None:
    """退回前一段時記下是哪一種失敗，一行，不含廠商原文."""
    lines = [record.getMessage() for record in caplog.records
             if "Auto-continue failed" in record.getMessage()]
    assert len(lines) == 1 and f"({error_type})" in lines[0]
    assert "vendor words" not in caplog.text


def _ended_truncated(run: Run) -> None:
    """照今天的樣子結束：截斷提示、停在 length."""
    assert len(_notices(run, "output_truncated")) == 1
    final = [event for event in _events(run) if event.get("choices")][-1]
    assert final["choices"][0]["finish_reason"] == "length"
    assert run.chunks[-1] == "data: [DONE]\n\n"


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """等待不真睡；入帳只記下來."""
    booked: list[dict] = []
    monkeypatch.setattr(react_core, "_retry_sleep", AsyncMock())
    monkeypatch.setattr(react_core, "accumulate_token_usage",
                        lambda _who, _provider, usage, **_kw: booked.append(dict(usage)))
    monkeypatch.setattr(react_core, "log_usage_audit", lambda *_a, **_k: None)
    return booked


# --- 接 ---


async def test_a_cut_reply_is_finished_by_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    run = await _go(monkeypatch, [cut("前半，"), openai_text("後半。")])
    assert _text(run) == "前半，後半。"
    assert _notices(run, "auto_continued") == [{"n": 1, "max": 3}]
    assert _notices(run, "output_truncated") == []
    assert run.snapshots[1]["payload"]["messages"][-2:] == [
        {"role": "assistant", "content": "前半，"},
        {"role": "user", "content": CONTINUE_WRITING_NOTE}]
    assert "tool_choice" not in run.snapshots[1]["payload"]


async def test_it_continues_at_most_three_times(monkeypatch: pytest.MonkeyPatch) -> None:
    run = await _go(monkeypatch, [cut(str(n)) for n in range(4)])
    assert _text(run) == "0123" and len(run.snapshots) == 4
    assert [notice["n"] for notice in _notices(run, "auto_continued")] == [1, 2, 3]
    _ended_truncated(run)


async def test_using_a_tool_does_not_start_the_count_again(monkeypatch: pytest.MonkeyPatch) -> None:
    replies = [cut("a"), cut("b"), openai_tools(_CALL), cut("c"), cut("d")]
    run = await _go(monkeypatch, replies)
    assert _text(run) == "abcd" and len(run.snapshots) == 5
    _ended_truncated(run)


async def test_a_heartbeat_continues_too(monkeypatch: pytest.MonkeyPatch) -> None:
    run = await _go(monkeypatch, [cut("前"), openai_text("後")], ctx=HEARTBEAT)
    assert _text(run) == "前後"


# --- 四家寫回去的形狀 ---


def _claude(*blocks: tuple[str, str], stop: str) -> FakeMessage:
    message = FakeMessage([FakeBlock(kind, **{kind: text}) for kind, text in blocks])
    message.stop_reason = stop  # type: ignore[attr-defined]
    return message


def _responses(*types: str, stop: str | None = None) -> dict[str, Any]:
    items = [{"type": "message", "id": "m", "role": "assistant", "status": "incomplete",
              "content": [{"type": "output_text", "text": "前", "annotations": []}]}
             if kind == "message" else {"type": "reasoning", "id": "rs", "summary": [],
                                        "encrypted_content": "E"} for kind in types]
    return {"id": "r", "object": "response", "model": "m", "output": items,
            "status": "incomplete" if stop else "completed",
            "incomplete_details": {"reason": stop} if stop else None,
            "usage": {"input_tokens": 10, "output_tokens": 5}}


def _gemini(text: str, finish: str) -> dict[str, Any]:
    return {"candidates": [{"finishReason": finish, "content": {"role": "model", "parts": [
        {"text": "想", "thought": True}, {"text": text, "thoughtSignature": "S"}]}}],
        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5}}


_GOLDEN: dict[str, tuple] = {
    "claude": (ClaudeAdapter, "claude-opus-4-8", "kwargs", "messages",
               lambda: [_claude(("thinking", "想"), ("text", "前"), stop="max_tokens"),
                        _claude(("text", "後"), stop="end_turn")],
               [{"role": "assistant", "content": [{"type": "thinking", "thinking": "想"},
                                                  {"type": "text", "text": "前"}]},
                {"role": "user", "content": CONTINUE_WRITING_NOTE}]),
    "gemini": (GeminiAdapter, "gemini-2.5-flash", "payload", "contents",
               lambda: [_gemini("前", "MAX_TOKENS"), _gemini("後", "STOP")],
               [{"role": "model", "parts": [{"text": "前", "thoughtSignature": "S"}]},
                {"role": "user", "parts": [{"text": CONTINUE_WRITING_NOTE}]}]),
    "openai": (OpenAIAdapter, "grok-4", "payload", "messages",
               lambda: [cut("前"), openai_text("後")],
               [{"role": "assistant", "content": "前"},
                {"role": "user", "content": CONTINUE_WRITING_NOTE}]),
    "responses": (lambda: ResponsesAdapter(stream=True), "gpt-6-astra", "kwargs", "input",
                  lambda: [_responses("reasoning", "message", stop="max_output_tokens"),
                           _responses("message")],
                  [{"type": "reasoning", "id": "rs", "summary": [], "encrypted_content": "E"},
                   {"type": "message", "id": "m", "role": "assistant", "status": "incomplete",
                    "content": [{"type": "output_text", "text": "前", "annotations": []}]},
                   {"role": "user", "content": CONTINUE_WRITING_NOTE}]),
}


@pytest.mark.parametrize("provider", _GOLDEN)
async def test_what_each_provider_is_sent(monkeypatch: pytest.MonkeyPatch, provider: str) -> None:
    make, model, body, key, replies, added = _GOLDEN[provider]
    run = await _go(monkeypatch, replies(), adapter=make(), request=_request(model),
                    tag=f"shape-{provider}")
    before, after = (snapshot[body][key] for snapshot in run.snapshots)
    assert json.loads(json.dumps(after[len(before):])) == added
    assert len(_notices(run, "auto_continued")) == 1


@pytest.mark.parametrize(("make", "model", "reply"), [
    (ClaudeAdapter, "claude-opus-4-8",
     lambda: _claude(("text", "前"), ("thinking", "想"), stop="max_tokens")),
    (ClaudeAdapter, "claude-opus-4-8", lambda: _claude(("thinking", "想"), stop="max_tokens")),
    (lambda: ResponsesAdapter(stream=True), "gpt-6-astra",
     lambda: _responses("message", "reasoning", stop="max_output_tokens")),
], ids=["claude-thinking-last", "claude-only-thinking", "responses-reasoning-last"])
async def test_a_reply_cut_while_thinking_is_not_continued(
    monkeypatch: pytest.MonkeyPatch, make: Callable, model: str, reply: Callable
) -> None:
    """沒寫完的思考送回去可能被拒."""
    run = await _go(monkeypatch, [reply()], adapter=make(), request=_request(model), tag="think")
    assert len(run.snapshots) == 1 and _notices(run, "auto_continued") == []
    _ended_truncated(run)


# --- 不接 ---


@pytest.mark.parametrize("ctx", [
    {},
    {**WEB, "ui_requester": AgentIdentity.for_role("Sumi", "Owner"), "incognito": True},
    {**WEB, "subagent_run": True, "ui_authorized": False},
    {**HEARTBEAT, "subagent_run": True},
    {"sns_source": "discord"},
], ids=["api", "soul-incognito", "subagent", "heartbeat-subagent", "sns"])
async def test_other_entries_end_as_before(monkeypatch: pytest.MonkeyPatch, ctx: dict) -> None:
    run = await _go(monkeypatch, [cut()], ctx=ctx)
    assert len(run.snapshots) == 1
    _ended_truncated(run)


async def test_a_limit_the_caller_set_is_respected(monkeypatch: pytest.MonkeyPatch) -> None:
    run = await _go(monkeypatch, [cut()], request=_request(max_tokens=100))
    assert len(run.snapshots) == 1
    _ended_truncated(run)
    custom = _request()
    custom.max_tokens = 100  # 自訂模型的上限是這樣寫進去的（custom_model_layer）
    run = await _go(monkeypatch, [cut()], request=custom)
    assert len(run.snapshots) == 1
    run = await _go(monkeypatch, [cut(), openai_text("x")], request=_request(max_tokens=None))
    assert len(run.snapshots) == 2  # 寫了 null 等於沒給


async def test_blank_text_or_no_tools_allowed_is_not_continued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = await _go(monkeypatch, [cut(" \n")])
    assert len(run.snapshots) == 1
    run = await _go(monkeypatch, [cut()], ctx={**WEB, "is_toukasoul": False})
    assert len(run.snapshots) == 1


async def test_the_wrap_up_reply_is_not_continued(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = {**HEARTBEAT, "pulse_rounds": 1}
    run = await _go(monkeypatch, [openai_tools(_CALL), openai_tools(_CALL), cut("總結")], ctx=ctx)
    assert len(run.snapshots) == 3
    _ended_truncated(run)


async def test_one_send_tools_do_not_continue(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(react_core, "MAX_SEND_ATTEMPTS", 1)
    for ctx in (WEB, HEARTBEAT):
        run = await _go(monkeypatch, [cut()], ctx=ctx)
        assert len(run.snapshots) == 1
        _ended_truncated(run)


async def test_the_total_cost_gate_is_checked_before_anything_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成本閘擋下時不清理、不扣輪."""
    touched: list[str] = []
    monkeypatch.setattr(react_core.autonomy_service, "is_over_budget", lambda _who: True)
    monkeypatch.setattr(react_core, "_clear_to_fit", lambda *_a: touched.append("clear"))
    monkeypatch.setattr(rhythm_service, "consume_round",
                        lambda *_a, **_k: touched.append("round") or True)
    run = await _go(monkeypatch, [cut()], ctx=HEARTBEAT)
    assert len(run.snapshots) == 1 and touched == []
    _ended_truncated(run)


async def test_a_full_context_is_not_continued_and_costs_no_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spent: list[int] = []
    monkeypatch.setattr(rhythm_service, "consume_round", lambda *_a, **_k: spent.append(1) or True)
    monkeypatch.setattr(context_room.ContextRoom, "over", lambda _self: True)
    monkeypatch.setattr(context_room.ContextRoom, "needs_compaction", lambda _self: False)
    run = await _go(monkeypatch, [cut()], ctx=HEARTBEAT)
    assert len(run.snapshots) == 1 and spent == []
    _ended_truncated(run)


# --- 沒人在場時扣一輪 ---


async def test_nobody_present_spends_a_round_for_each_continuation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = await _go(monkeypatch, [cut("a"), cut("b"), cut("c")], ctx={**HEARTBEAT,
                                                                     "pulse_rounds": 2})
    assert _text(run) == "abc" and len(run.snapshots) == 3
    _ended_truncated(run)


async def test_a_lapsed_turn_uses_the_lapsed_rounds(monkeypatch: pytest.MonkeyPatch) -> None:
    caps: list[Any] = []

    def consume(_rid: str, *, lapse_cap: int | None = None) -> bool:
        caps.append(lapse_cap)
        return False

    monkeypatch.setattr(rhythm_service, "consume_round", consume)
    left = {**WEB, TURN_PRESENCE: TurnPresence(last_action_at=9e12, left=True)}
    run = await _go(monkeypatch, [cut()], ctx=left)
    assert len(run.snapshots) == 1 and caps == [HEADLESS_FALLBACK_ROUNDS]
    _ended_truncated(run)


async def test_somebody_present_spends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rhythm_service, "consume_round", lambda *_a, **_k: False)
    run = await _go(monkeypatch, [cut("前"), openai_text("後")])
    assert _text(run) == "前後"


# --- 花費與忙線 ---


async def test_the_spending_limit_is_checked_between_continuations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ledger = TurnSpend(1.0)
    monkeypatch.setattr(TurnSpend, "book_usage",
                        lambda self, _usage, *, model: setattr(self, "spent_usd",
                                                               self.spent_usd + 0.6))
    ctx = {**WEB, TURN_SPEND: ledger}
    seen: list[dict] = []
    monkeypatch.setattr(react_core, "generation_failure_event",
                        lambda reason, _detail: seen.append(reason) or {"type": "x"})
    with pytest.raises(UiGenerationStopped):
        await _go(monkeypatch, [cut("a"), cut("b"), cut("c")], ctx=ctx)
    assert seen == [TURN_SPEND_CAP] and ledger.spent_usd == pytest.approx(1.2)


@pytest.mark.parametrize(("error", "reason"), [
    (RoundError("x", busy=True, error_type="rate_limit"), TURN_PROVIDER_BUSY),
    (RoundError("x", error_type="billing_error"), TURN_PROVIDER_QUOTA),
])
async def test_a_busy_or_empty_provider_pauses_the_continuation(
    monkeypatch: pytest.MonkeyPatch, error: RoundError, reason: str
) -> None:
    ctx = dict(HEARTBEAT)
    seen: list[dict] = []
    real = react_core.TURN_PROVIDER_BUSY
    monkeypatch.setattr(react_core, "notify_stop_failure", lambda found, *_a: seen.append(found))
    run = await _go(monkeypatch, [cut("前"), error], ctx=ctx)
    assert real == TURN_PROVIDER_BUSY and seen[0]["model_error_type"] == reason
    assert _notices(run, "output_truncated") == []


@pytest.mark.parametrize("error", [
    RoundError("bad", error_type="invalid_request"),
    RoundError("too long", error_type="context_too_long"),
    RoundError("gone", error_type="server_error"),
], ids=["400", "too-long", "server"])
async def test_a_failed_continuation_keeps_what_was_written(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: RoundError
) -> None:
    with caplog.at_level(logging.WARNING, logger=react_core.__name__):
        run = await _go(monkeypatch, [cut("前"), replace(error, detail="vendor words")])
    assert _text(run) == "前" and len(run.snapshots) == 2  # 不清理、不整理、不再送
    assert _notices(run, "context_trimmed") == []
    _ended_truncated(run)
    _fallback_logged(caplog, error.error_type)


@pytest.mark.parametrize(("gemini", "last"), [
    (False, RoundError("bad", error_type="invalid_request")),
    (False, "empty"),
    (True, RoundError("bad", error_type="invalid_request")),
], ids=["refused", "empty", "gemini"])
async def test_after_falling_back_the_checks_read_each_part_once(
    monkeypatch: pytest.MonkeyPatch, gemini: bool, last: Any
) -> None:
    """接到第二次才失敗：退回的那一段不會在全文裡算兩次."""
    guard: list[str] = []
    stop: list[str] = []
    monkeypatch.setattr(react_core.guard_service, "detect_record_imitation",
                        lambda text: guard.append(text) or False)
    monkeypatch.setattr(react_core, "schedule_stop_hooks",
                        lambda _ctx, final_text: stop.append(final_text()))
    last = _EMPTY if last == "empty" else last
    if gemini:
        replies = [_gemini("前", "MAX_TOKENS"), _gemini("中", "MAX_TOKENS"), last]
        run = await _go(monkeypatch, replies, adapter=GeminiAdapter(),
                        request=_request("gemini-2.5-flash"))
    else:
        run = await _go(monkeypatch, [cut("前"), cut("中"), last])
    assert _text(run) == "前中" and len(run.snapshots) == 3
    assert guard == ["前中"] and stop == ["前中"]


async def test_stuck_after_compaction_keeps_what_was_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[int] = []
    real = context_room.ContextRoom.stuck
    monkeypatch.setattr(context_room.ContextRoom, "stuck",
                        lambda self: (sent.append(1) or len(sent) > 1) and not real(self))
    run = await _go(monkeypatch, [cut("前")])
    assert _text(run) == "前" and len(run.snapshots) == 1
    _ended_truncated(run)


def _stream(reply: dict[str, Any], *, usage: bool = True) -> Reply:
    return stream_reply(reply if usage else {**reply, "usage": None}, "one")


_HALF = Reply(pieces=[sse({"choices": [{"index": 0, "delta": {"content": "半"}}]}, done=False)])
_EMPTY = {"choices": [{"index": 0, "finish_reason": None,
                       "message": {"role": "assistant", "content": ""}}],
          "usage": {"prompt_tokens": 10, "completion_tokens": 0}}


@pytest.mark.parametrize(("second", "books", "kind"), [
    (Reply(400, [b'{"error": {"message": "vendor words"}}'],
           {"content-type": "application/json"}), 1, "invalid_request"),
    (_HALF, 2, "unknown"),
    (_stream(_EMPTY), 2, "unknown"),
    (_stream(_EMPTY, usage=False), 2, "unknown"),
], ids=["refused", "half", "empty", "empty-unreported"])
async def test_the_failed_send_is_booked_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, no_waiting: list[dict],
    second: Reply, books: int, kind: str
) -> None:
    upstream = FakeUpstream([_stream(cut("前")), second]).install(monkeypatch)
    ctx = {**WEB, "protocol_manager": AsyncMock(get_all_tools=AsyncMock(return_value=[])),
           "tool_registry": {}, "memory_tool_registry": {}, "request_id": "book", "t0": 0.0,
           "agent_id": "Sumi", "identity": AgentIdentity.for_role("Sumi", "Owner"),
           "is_toukasoul": True, "session_id": "s-book", "provider": "Grok", "api_key": "k",
           "custom_connection": False,
           "url": "https://api.x.test/v1/chat/completions"}
    with caplog.at_level(logging.WARNING, logger=react_core.__name__):
        chunks = [chunk async for chunk in react_core.run_react_loop(
            OpenAIAdapter(stream=True), _request(), ctx)]
    run = Run([], chunks)
    assert len(upstream.requests) == 2 and len(no_waiting) == books
    _fallback_logged(caplog, kind)
    assert _text(run) == "前"
    _ended_truncated(run)


# --- 檢查看全文 ---


@pytest.mark.parametrize("gemini", [False, True], ids=["compat", "gemini"])
async def test_the_checks_read_the_whole_reply_once(
    monkeypatch: pytest.MonkeyPatch, gemini: bool
) -> None:
    honesty: list[str] = []
    guard: list[str] = []
    stop: list[str] = []
    monkeypatch.setattr(react_core.guard_service, "check_fact_without_tools",
                        lambda text, _used: honesty.append(text) or False)
    monkeypatch.setattr(react_core.guard_service, "detect_record_imitation",
                        lambda text: guard.append(text) or False)
    monkeypatch.setattr(react_core, "schedule_stop_hooks",
                        lambda _ctx, final_text: stop.append(final_text()))
    if gemini:
        await _go(monkeypatch, [_gemini("前", "MAX_TOKENS"), _gemini("後", "STOP")],
                  adapter=GeminiAdapter(), request=_request("gemini-2.5-flash"))
    else:
        await _go(monkeypatch, [cut("前"), openai_text("後")])
    assert honesty == ["前後"] and guard == ["前後"] and stop == ["前後"]


async def test_after_a_tool_only_the_last_part_is_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    guard: list[str] = []
    monkeypatch.setattr(react_core.guard_service, "detect_record_imitation",
                        lambda text: guard.append(text) or False)
    await _go(monkeypatch, [cut("前"), openai_tools(_CALL), openai_text("後")])
    assert guard == ["後"]


async def test_a_failure_after_the_tool_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """接續成功之後就沒有「上一段」可以退."""
    with pytest.raises(UiGenerationStopped):
        await _go(monkeypatch, [cut("前"), openai_tools(_CALL),
                                RoundError("bad", error_type="invalid_request")])


@pytest.mark.parametrize("provider", _GOLDEN)
async def test_compaction_never_swallows_the_part_just_written(
    monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    """接續也算一步：這一輪沒用過工具時，寫好的那段不會跟著歷史一起被換掉."""
    make, model, body, key, replies, added = _GOLDEN[provider]
    states: list[Any] = []
    adapter = make()
    real = adapter.append_continuation

    def spy(state: Any, turn: Any) -> None:
        real(state, turn)
        states.append(state)

    monkeypatch.setattr(adapter, "append_continuation", spy)
    await _go(monkeypatch, replies(), adapter=adapter, request=_request(model), tag=provider)
    messages = getattr(states[0], body)[key]
    found = adapter.replace_history(states[0], 1)
    assert found is not None
    found.replace("摘要")
    assert to_plain(messages[-len(added):]) == added and "摘要" in str(messages[-len(added) - 1])


async def test_a_message_sent_meanwhile_is_not_lost_when_the_continuation_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ctrl+Enter 之後那次失敗：使用者的話還沒回答，照一般失敗，不當成寫完."""
    queue = InMemoryInterjectionQueue()
    sent: list[int] = []

    def replies(_self: Any, _state: Any) -> Any:
        sent.append(1)
        if len(sent) == 2:
            queue.enqueue("sess-up-cont", "st", "先停", urgent=True)
        found = [cut("前"), None, RoundError("bad", error_type="invalid_request")][len(sent) - 1]
        return _reply(found)

    monkeypatch.setattr(OpenAIAdapter, "send_round", replies)
    ctx = make_ctx("cont", "sess-up-cont", **WEB)
    stream = {"stream_id": "st", "status": "active"}
    with pytest.raises(UiGenerationStopped):
        async for _chunk in react_core.run_react_loop(
                OpenAIAdapter(), _request(), ctx, interjections=queue,
                stream_state=lambda _sid: stream):
            pass
    assert len(sent) == 3 and ctx["model_error_type"] == "invalid_request"


async def _reply(found: Any) -> Any:
    if found is None:  # 還沒回：等著被打斷
        await asyncio.Event().wait()
    yield found
