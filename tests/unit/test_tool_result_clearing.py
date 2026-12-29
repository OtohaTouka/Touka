"""一輪內清掉較早的工具結果、內容太長時自救（ADR-0368）.

- 只改這一輪送出去的那份：存檔（``tool_result`` 事件）、審查員拿到的東西都不變。
- 估計超過 context window 的 75% 就從最舊的開始清，一次清到 50% 以下；最近一步一律留著；
  太短的、``ask_user`` 的回答與 ``activate_skill`` 給的技能說明不清。
- 廠商說太長（``context_too_long``）就把最近一步以外的清掉、圖換掉，只再送一次。

全部 sandbox：廠商一律假傳輸（``FakeUpstream``／``RecordingAdapter``），不連外（禁令 61）。
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, get_args
from unittest.mock import AsyncMock, MagicMock, patch

import anthropic
import httpx
import pytest
from src.handlers import react_core
from src.handlers.adapters import retry
from src.handlers.adapters.base import ResultSlots, RoundError, StopReason, ToolResult
from src.handlers.adapters.claude_adapter import _sdk_error
from src.handlers.adapters.openai_adapter import OpenAIAdapter
from src.handlers.openai_handler import handle_openai_request
from src.models.identity import AgentIdentity
from src.models.policy import PolicyDecision
from src.services import completion, context_room
from src.services.command_notices import (
    CommandNotice,
    attach_notices,
    command_notices,
    key_for,
)
from src.services.context_room import (
    CLEARED_RESULT_NOTE,
    MIN_CLEARED_CHARS,
    ContextRoom,
    result_clearable,
)
from src.services.permission_service import permission_service
from src.services.project_rules_context import PROJECT_RULES_KEY, ProjectRules
from src.services.prompt_blocks import COMMAND_NOTICES, wrap_block
from src.services.rhythm_service import rhythm_service
from src.services.skill_files import TURN_SKILLS_KEY, TurnSkills
from src.services.tool_executor import ToolExecutor
from src.services.tool_images import OLD_IMAGE_NOTE, ToolImage
from src.utils.review_codes import FAILURE_CODES
from src.utils.token_estimator import estimate_tokens
from src.utils.tool_events import ToolCallEvent
from src.utils.turn_notices import (
    NOTICE_CONTEXT_TRIMMED,
    PER_TOOL_NOTICE_KINDS,
    add_notice,
    stored_notice,
    turn_notice_event,
)

from tests.helpers.stream_transport import FakeUpstream, status_reply, stream_reply

SOUL = AgentIdentity.for_role(agent_id="ClearAgent", role="Owner")
PNG = b"\x89PNG\r\n\x1a\n" + b"\0\1\2\3" * 8
BIG = "x" * 4_000  # 約 1,143 token：比 MIN_CLEARED_CHARS 長
_SRC = Path(__file__).resolve().parents[2] / "ToukaProxy" / "src"


def _result(name: str, text: str, images: int = 0) -> ToolResult:
    return ToolResult(f"c-{name}-{len(text)}", name, text,
                      tuple(ToolImage("image/png", "AAAA") for _ in range(images)))


def _big(mark: str, name: str = "read") -> ToolResult:
    return _result(name, f"{mark}\n{BIG}")


# --- ContextRoom ------------------------------------------------------------


def test_below_the_mark_nothing_is_cleared():
    room = ContextRoom(window=100_000)
    room.reported(1_000, 100)
    room.add_step([_big("A")])
    room.add_step([_big("B")])
    assert room.keep_last_to_fit() is None


def test_over_the_mark_clears_down_to_half_at_once():
    room = ContextRoom(window=10_000)
    room.reported(1_000, 0)
    for mark in "ABCDEF":
        room.add_step([_big(mark)])
    assert room.guess > 7_500
    keep_last = room.keep_last_to_fit()
    assert keep_last is not None and keep_last < 5  # 一次清好幾個
    room.cleared(keep_last)
    assert room.guess <= 5_000
    assert room.keep_last_to_fit() is None


def test_the_latest_step_is_always_kept():
    alone = ContextRoom(window=1_000)
    alone.add_step([_big("A"), _big("B")])  # 只有最近一步：多大都不清
    assert alone.keep_last_to_fit() is None
    room = ContextRoom(window=1_000)
    room.add_step([_big("A")])
    room.add_step([_big("B"), _big("C")])  # 最近一步單獨就超過，較早的照樣清
    assert room.keep_last_to_fit() == 2


def test_cleared_results_are_not_counted_again():
    room = ContextRoom(window=3_000)
    room.add_step([_big("A")])
    room.add_step([_big("B")])
    keep_last = room.keep_last_to_fit()
    assert keep_last == 1
    room.cleared(keep_last)
    after = room.guess
    room.cleared(keep_last)  # 同一段再記一次不再扣
    assert room.guess == after
    room.add_step([_big("C")])
    assert room.keep_last_to_fit() == 1  # 只剩 B 可以清
    room.cleared(1)
    assert room.keep_last_to_resend(has_images=False) is None  # 最近一步以外沒有了


def test_keeping_more_than_were_added_changes_nothing():
    """要留的比登記的多：和 ``ResultSlots.clear`` 一樣全部留著，估計與位置都不動."""
    room = ContextRoom(window=3_000)
    room.add_step([_big("A")])
    room.add_step([_big("B")])
    guess = room.guess
    room.cleared(5)
    assert room.guess == guess
    assert room.keep_last_to_fit() == 1  # 之後照常清 A
    room.cleared(1)
    room.cleared(5)  # 清過一部分之後也一樣
    assert room._cleared == 1


def test_a_new_report_resets_the_guess_and_the_resend():
    room = ContextRoom(window=100_000)
    room.add_step([_big("A")])
    guess = room.guess
    room.reported(0, 0)  # 沒回報用量：估計照舊
    assert room.guess == guess
    room.resent = True
    room.reported(500, 20)
    assert (room.guess, room.resent) == (520, False)


def test_resend_only_once_until_a_round_succeeds():
    room = ContextRoom(window=100_000)
    room.add_step([_big("A")])
    room.add_step([_big("B")])
    assert room.keep_last_to_resend(has_images=False) == 1
    room.resent = True
    assert room.keep_last_to_resend(has_images=True) is None
    room.reported(10, 1)
    room.add_step([_big("C")])
    assert room.keep_last_to_resend(has_images=False) == 1


@pytest.mark.parametrize("kept_tool", ["ask_user", "activate_skill"])
def test_small_results_answers_and_skills_are_never_cleared(kept_tool: str):
    """技能說明之後每一步都要照著做：清掉的話，當輪拿到的說明會在同一輪消失（ADR-0389）."""
    short = _result("read", "Error: denied")
    answer = _result(kept_tool, "y" * (MIN_CLEARED_CHARS * 2))
    assert not result_clearable(short.name, short.text)
    assert not result_clearable(answer.name, answer.text)
    room = ContextRoom(window=1_000)
    room.add_step([short, answer])
    room.add_step([_big("B")])
    assert room.keep_last_to_fit() is None  # 較早的都不能清
    assert room.keep_last_to_resend(has_images=False) is None
    slots = ResultSlots()
    seen: list[str] = []
    for result in (short, answer, _big("B")):
        slots.add(seen.append, result)
    assert slots.clear(0) == 1  # 只清得掉長的那個
    assert seen == [CLEARED_RESULT_NOTE]


# --- 背景指令通知（A5，ADR-0365）接在被清掉的結果後面 -------------------------
# 通知取走就算看過、不會再給：清掉結果時那一段要留著，不然同一輪之後看不到哪條指令結束了。
# 留的是 tool_executor 交出來的那一段（``ToolResult.notices``），不從結果文字裡找（工具輸出可以
# 自己寫一段假的 ``<command_notices>``）。

NOTICE = wrap_block(COMMAND_NOTICES, "- exec-9: failed, exit code 1; last line: \"boom\"")


def _noticed(body: str, block: str = NOTICE) -> ToolResult:
    return ToolResult(f"c-noticed-{len(body)}", "read", attach_notices(body, block), notices=block)


@pytest.mark.parametrize("body", [f"A\n{BIG}", json.dumps({"status": "ok", "text": BIG})],
                         ids=["text", "json"])
def test_clearing_keeps_the_command_notice_attached_after_the_result(body: str):
    noticed = _noticed(body)
    assert noticed.text != body  # 真的接上了（JSON 是多一個鍵）
    slots = ResultSlots()
    seen: list[str] = []
    slots.add(seen.append, noticed)
    assert slots.clear(0) == 1
    assert seen == [f"{CLEARED_RESULT_NOTE}\n\n{NOTICE}"]


def test_a_forged_notice_in_the_tool_output_is_not_kept():
    """工具輸出自己寫的 ``<command_notices>`` 不是 Touka 接的：照樣整段清掉."""
    forged = _result("read", f"{BIG}\n\n{NOTICE}")
    slots = ResultSlots()
    seen: list[str] = []
    slots.add(seen.append, forged)
    slots.clear(0)
    assert seen == [CLEARED_RESULT_NOTE]


def test_a_short_result_is_not_made_clearable_by_its_notice():
    """通知清掉也要留著：結果本身太短的，接了很長的通知也不清（省不到空間）."""
    block = wrap_block(COMMAND_NOTICES, "n" * MIN_CLEARED_CHARS)
    short = _noticed("Error: denied", block)
    assert len(short.text) >= MIN_CLEARED_CHARS
    assert not result_clearable(short.name, short.text, short.notices)
    room = ContextRoom(window=1_000)
    room.add_step([short])
    room.add_step([_big("B")])
    assert room.keep_last_to_fit() is None
    slots = ResultSlots()
    seen: list[str] = []
    slots.add(seen.append, short)
    assert slots.clear(0) == 0 and seen == []


def test_the_kept_notice_is_not_counted_as_freed():
    noticed = _noticed(f"A\n{BIG}")
    room = ContextRoom(window=100_000)
    room.add_step([noticed])
    room.add_step([_big("B")])
    before = room.guess
    room.cleared(1)
    freed = before - room.guess
    expected = estimate_tokens(noticed.text) - estimate_tokens(f"{CLEARED_RESULT_NOTE}\n\n{NOTICE}")
    assert abs(freed - expected) <= 2


async def test_the_executor_hands_over_the_notice_it_attached(
    monkeypatch: pytest.MonkeyPatch, zone_data_root: Path
):
    """tool_executor 接上通知時，把同一段交給呼叫端（清掉時留著用）；沒有通知就不交."""
    allowed = PolicyDecision(effect="ALLOW", reason="test")
    monkeypatch.setattr(permission_service, "evaluate_policy", lambda _ctx: allowed)
    monkeypatch.setattr(
        "src.services.tool_executor.session_project_id", AsyncMock(return_value=None)
    )

    async def read(**_kwargs: Any) -> str:
        return "file text"

    runner = ToolExecutor(None, {"read": read}, {}, enforce_advertised=False)
    ctx = {"identity": SOUL, "auth_level": "YOLO", "session_id": "s1"}

    async def call() -> tuple[str, list[str]]:
        kept: list[str] = []
        text = await runner.execute_to_queue(
            "read", {"scope": "project", "path": "a/x.py"}, "r", ctx, asyncio.Queue(),
            for_model=True, notices=kept,
        )
        return text, kept

    text, kept = await call()
    assert kept == [] and "command_notices" not in text
    command_notices.record(key_for(SOUL, "s1"), CommandNotice("exec-7", "failed", 1, "boom", 0.0))
    text, kept = await call()
    (block,) = kept
    assert "exec-7" in block and text.endswith(block)


def test_the_note_does_not_ask_the_model_to_run_the_tool_again():
    """清掉的可能是指令、派工、git 寫入或送訊息：字句只叫模型重讀、重跑唯讀查詢，不叫它重跑."""
    assert CLEARED_RESULT_NOTE == (
        "[An earlier tool result was cleared to make room. The call already ran; do not repeat "
        "actions just to see their output. Re-read files or re-run read-only lookups if you "
        "need them.]"
    )
    assert "call the tool again" not in CLEARED_RESULT_NOTE.lower()


# --- 錯誤分類 ---------------------------------------------------------------


def _anthropic_400(message: str) -> RoundError:
    body = {"type": "error", "error": {"type": "invalid_request_error", "message": message}}
    response = httpx.Response(400, json=body, request=httpx.Request("POST", "https://x.test"))
    return _sdk_error(anthropic.BadRequestError(message, response=response, body=body))


def _openai_status(status: int, body: Any, headers: dict | None = None) -> RoundError:
    state = SimpleNamespace(provider="OpenAI", api_key="k", stream=False)
    response = httpx.Response(status, text=json.dumps(body), headers=headers or {})
    return OpenAIAdapter()._status_error(state, response)


_OPENAI_TOO_LONG = {"error": {
    "message": "This model's maximum context length is 128000 tokens. However, your messages "
               "resulted in 130000 tokens.",
    "type": "invalid_request_error", "code": "context_length_exceeded",
}}
_GEMINI_TOO_LONG = json.dumps({"error": {
    "code": 400, "status": "INVALID_ARGUMENT",
    "message": "The input token count (1200000) exceeds the maximum number of tokens allowed "
               "(1048576).",
}})


@pytest.mark.parametrize("make", [
    lambda: _anthropic_400("prompt is too long: 215000 tokens > 200000 maximum"),
    lambda: _openai_status(400, _OPENAI_TOO_LONG),
    lambda: retry.on_error_body(RoundError("x"), _OPENAI_TOO_LONG["error"], "OpenAI"),
    lambda: retry.on_status(RoundError("x", detail=retry.error_message(_GEMINI_TOO_LONG)), 400,
                            None, "Gemini busy (400)", body=_GEMINI_TOO_LONG,
                            streaming=True),
    lambda: retry.on_error_body(RoundError("x"), {
        "code": "context_length_exceeded",
        "message": "Your input exceeds the context window of this model."}, "OpenAI"),
], ids=["anthropic-400", "openai-400", "openai-after-200", "gemini-400", "responses-failed"])
def test_context_too_long_is_recognised(make: Any):
    error = make()
    assert (error.error_type, error.retry_note) == (retry.CONTEXT_TOO_LONG, None)


def test_image_and_size_refusals_stay_invalid_request():
    assert _anthropic_400("Could not process image").error_type == "invalid_request"
    too_big = retry.on_status(RoundError("x", detail="prompt is too long"), 413, None, "n",
                              streaming=True)
    assert too_big.error_type == "invalid_request"  # 413 照圖片前例
    body = {"type": "request_too_large", "message": "x"}
    assert retry.on_error_body(RoundError("x"), body, "Claude").error_type == "invalid_request"


def test_openai_429_wait_is_unchanged():
    """補傳代碼不改等待：OpenAI 系 429 沒有 retry-after 時不讀 Google 式 RetryInfo."""
    body = {"error": {"code": 429, "message": "slow down",
                      "details": [{"retryDelay": "27s"}]}}
    error = _openai_status(429, body)
    assert error.retry_note is not None and error.retry_after is None
    assert _openai_status(429, body, {"retry-after": "3"}).retry_after == 3.0


def test_context_too_long_is_a_known_error_type():
    assert retry.CONTEXT_TOO_LONG in retry.KNOWN_ERROR_TYPES
    assert retry.stop_failure_type(retry.CONTEXT_TOO_LONG) == "invalid_request"
    assert retry.stop_failure_type("rate_limit") == "rate_limit"
    stops = set(get_args(StopReason)) - {"end", "error"}
    assert stops <= set(completion._FAILURES)  # complete_once 不會 KeyError
    assert set(completion._FAILURES) <= set(FAILURE_CODES)  # 審查統計不會變 failed_unknown


# --- 整輪行為（OpenAI 相容、假上游） -----------------------------------------


def _round(*tools: str, prompt: int = 1) -> dict[str, Any]:
    message: dict[str, Any] = {"content": "好了。"}
    if tools:
        calls = [{"id": f"c{n}", "type": "function", "function": {"name": tool, "arguments": "{}"}}
                 for n, tool in enumerate(tools, 1)]
        message = {"content": None, "tool_calls": calls}
    return {"choices": [{"message": message}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": 1}}


_TOO_LONG = status_reply(400, json.dumps(_OPENAI_TOO_LONG))


class _Run:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.context: dict[str, Any] = {}
        self.text = ""
        self.failures: list[tuple[str, str]] = []


async def _reply(
    monkeypatch: pytest.MonkeyPatch, upstream: FakeUpstream, *, window: int,
    model: str = "gpt-6-luna", images: bool = False, extra: dict | None = None,
    opening: str = "hi", notices: dict[int, str] | None = None,
) -> _Run:
    """跑一則回覆：第 n 個 ``read`` 帶回 ``MARKn``＋一大段文字（``images`` 時另帶一張圖）.

    ``notices``：第 n 個結果接上的背景指令通知；照 tool_executor 只接給模型的那一份、也交一份出來.
    """
    run = _Run()
    run.context = {
        "api_key": "k", "url": "http://fake-api.test", "provider": "OpenAI",
        "custom_connection": False, "tool_registry": {}, "memory_tool_registry": {},
        "protocol_manager": MagicMock(get_all_tools=AsyncMock(return_value=[])),
        "request_id": "req-clear", "t0": 0.0, "agent_id": SOUL.agent_id, "identity": SOUL,
        "is_toukasoul": True, "session_id": "sess-clear", "user_intent": "看檔案",
        **(extra or {}),
    }
    request = MagicMock(model=model, pulse_slots=None)
    request.messages = [SimpleNamespace(role="user", content=opening, tool_calls=None)]
    request.model_dump.return_value = {"model": model,
                                       "messages": [{"role": "user", "content": opening}]}

    async def execute(name: str, args: Any, _rid: Any, ctx: Any, queue: Any, **kwargs: Any) -> str:
        run.calls.append((name, json.dumps(args), ctx.get("user_intent"), ctx.get("session_id")))
        text = f"MARK{len(run.calls)}\n{BIG}"
        if images:
            kwargs["images"].take("shot.png", PNG)
        await queue.put(ToolCallEvent(call_id=kwargs.get("call_id") or "", tool_name=name,
                                      arguments={}, status="ok", result_text=text).to_result_sse())
        await queue.put(None)
        block = (notices or {}).get(len(run.calls), "")
        if block:
            kwargs["notices"].append(block)
        return attach_notices(text, block)

    monkeypatch.setattr(react_core, "get_context_window", lambda _model: window)
    monkeypatch.setattr(react_core, "notify_stop_failure",
                        lambda _ctx, kind, text: run.failures.append((kind, text)))
    upstream.install(monkeypatch)
    with patch("src.handlers.react_core.ToolExecutor") as executor:
        executor.return_value.execute_to_queue = AsyncMock(side_effect=execute)
        try:
            run.text = "".join([chunk async for chunk in
                                handle_openai_request(request, run.context)])
        finally:
            rhythm_service.clear_session("sess-clear")
    return run


def _notices(text: str) -> list[dict[str, Any]]:
    found = []
    for line in text.split("\n"):
        if line.startswith("data: {") and NOTICE_CONTEXT_TRIMMED in line:
            found.append(json.loads(line[len("data: "):]))
    return found


async def test_a_turn_full_of_big_results_clears_and_finishes(monkeypatch: pytest.MonkeyPatch):
    upstream = FakeUpstream([stream_reply(_round("read"), "semantic"),
                             stream_reply(_round("read"), "semantic"),
                             stream_reply(_round(), "semantic")])  # fmt: skip
    run = await _reply(monkeypatch, upstream, window=1_200)
    third = json.dumps(upstream.sent[2], ensure_ascii=False)
    assert CLEARED_RESULT_NOTE in third and "MARK1" not in third and "MARK2" in third
    (notice,) = _notices(run.text)
    assert notice["type"] == "turn_notice" and notice["params"] == {"count": 1}
    assert "好了" in run.text


async def test_a_cleared_result_keeps_its_command_notice(monkeypatch: pytest.MonkeyPatch):
    """A5 的通知接在第一個結果後面、取走就算看過：那個結果被清掉後，下一次送出照樣看得到."""
    upstream = FakeUpstream([stream_reply(_round("read"), "semantic"),
                             stream_reply(_round("read"), "semantic"),
                             stream_reply(_round(), "semantic")])  # fmt: skip
    run = await _reply(monkeypatch, upstream, window=1_200, notices={1: NOTICE})
    second = json.dumps(upstream.sent[1], ensure_ascii=False)
    third = json.dumps(upstream.sent[2], ensure_ascii=False)
    assert "MARK1" in second and "MARK1" not in third  # 真的清掉了
    kept = json.dumps(f"{CLEARED_RESULT_NOTE}\n\n{NOTICE}", ensure_ascii=False)[1:-1]
    assert kept in third and third.count("exec-9") == 1
    (notice,) = _notices(run.text)  # 小提示照樣一輪一則
    assert notice["params"] == {"count": 1}


async def test_clearing_every_step_keeps_one_notice_with_the_total(
    monkeypatch: pytest.MonkeyPatch,
):
    """每一步都清時，小提示帶到目前為止的總數；存起來只有一則（後一則蓋掉前一則）."""
    upstream = FakeUpstream([stream_reply(_round("read"), "semantic"),
                             stream_reply(_round("read"), "semantic"),
                             stream_reply(_round("read"), "semantic"),
                             stream_reply(_round(), "semantic")])  # fmt: skip
    run = await _reply(monkeypatch, upstream, window=1_200)
    events = _notices(run.text)
    assert [event["params"] for event in events] == [{"count": 1}, {"count": 2}]
    stored: list[dict[str, Any]] = []
    for event in events:
        notice = stored_notice(event)
        assert notice is not None
        add_notice(stored, notice)
    assert stored == [{"kind": NOTICE_CONTEXT_TRIMMED, "params": {"count": 2}}]


def _round_without_usage(*tools: str) -> dict[str, Any]:
    reply = _round(*tools)
    del reply["usage"]
    return reply


async def test_without_reported_usage_the_whole_request_is_estimated(
    monkeypatch: pytest.MonkeyPatch,
):
    """廠商沒回報用量：用估計的整份請求（含系統提示與歷史），不只算這一輪接進來的結果."""
    upstream = FakeUpstream([stream_reply(_round_without_usage("read"), "semantic"),
                             stream_reply(_round_without_usage("read"), "semantic"),
                             stream_reply(_round_without_usage(), "semantic")])  # fmt: skip
    run = await _reply(monkeypatch, upstream, window=4_000, opening="y" * 7_000)
    third = json.dumps(upstream.sent[2], ensure_ascii=False)
    assert CLEARED_RESULT_NOTE in third and "MARK1" not in third and "MARK2" in third
    assert [event["params"] for event in _notices(run.text)] == [{"count": 1}]


async def test_without_reported_usage_a_later_resend_is_allowed(
    monkeypatch: pytest.MonkeyPatch,
):
    """再送成功、廠商沒回報用量，也算成功的一輪：之後太長還能再自救一次."""
    upstream = FakeUpstream([stream_reply(_round("read"), "semantic"),
                             stream_reply(_round("read"), "semantic"), _TOO_LONG,
                             stream_reply(_round_without_usage("read"), "semantic"), _TOO_LONG,
                             stream_reply(_round(), "semantic")])  # fmt: skip
    run = await _reply(monkeypatch, upstream, window=10**9)
    assert len(upstream.requests) == 6
    last = json.dumps(upstream.sent[5], ensure_ascii=False)
    assert "MARK2" not in last and "MARK3" in last
    assert "好了" in run.text and not run.context.get("model_failed")


async def test_too_long_clears_and_resends_once(monkeypatch: pytest.MonkeyPatch):
    upstream = FakeUpstream([stream_reply(_round("read"), "semantic"),
                             stream_reply(_round("read"), "semantic"), _TOO_LONG,
                             stream_reply(_round(), "semantic")])  # fmt: skip
    run = await _reply(monkeypatch, upstream, window=10**9)
    assert len(upstream.requests) == 4
    fourth = json.dumps(upstream.sent[3], ensure_ascii=False)
    assert CLEARED_RESULT_NOTE in fourth and "MARK1" not in fourth and "MARK2" in fourth
    assert "Context too long, retrying" in run.text
    assert "好了" in run.text and not run.context.get("model_failed")


async def test_too_long_again_after_clearing_fails(monkeypatch: pytest.MonkeyPatch):
    upstream = FakeUpstream([stream_reply(_round("read"), "semantic"),
                             stream_reply(_round("read"), "semantic"), _TOO_LONG,
                             status_reply(400, json.dumps(_OPENAI_TOO_LONG))])  # fmt: skip
    run = await _reply(monkeypatch, upstream, window=10**9)
    assert len(upstream.requests) == 4  # 只再送 1 次
    assert run.context["model_error_type"] == "context_too_long"
    assert [kind for kind, _text in run.failures] == ["invalid_request"]  # hook 名稱照舊


async def test_too_long_with_nothing_to_clear_fails_as_before(monkeypatch: pytest.MonkeyPatch):
    upstream = FakeUpstream([status_reply(400, json.dumps(_OPENAI_TOO_LONG))])
    run = await _reply(monkeypatch, upstream, window=10**9)
    assert len(upstream.requests) == 1
    assert "OpenAI API Error (400)" in run.text
    assert run.context["model_error_type"] == "context_too_long"


async def test_too_long_with_images_drops_them_once(monkeypatch: pytest.MonkeyPatch):
    upstream = FakeUpstream([stream_reply(_round("read"), "semantic"), _TOO_LONG,
                             stream_reply(_round("read"), "semantic"),
                             stream_reply(_round(), "semantic")])  # fmt: skip
    run = await _reply(monkeypatch, upstream, window=10**9, images=True)
    resent = json.dumps(upstream.sent[2])
    assert "image_url" not in resent and OLD_IMAGE_NOTE in resent
    assert "image_url" in json.dumps(upstream.sent[3])  # 之後的工具照樣收圖
    assert "好了" in run.text


# --- 不變的部分 --------------------------------------------------------------


async def test_clearing_does_not_change_what_the_reviewer_is_given(
    monkeypatch: pytest.MonkeyPatch,
):
    def script() -> FakeUpstream:
        return FakeUpstream([stream_reply(_round("read"), "semantic"),
                             stream_reply(_round("read", "read"), "semantic"),
                             stream_reply(_round("read"), "semantic"),
                             stream_reply(_round(), "semantic")])  # fmt: skip

    small, large = script(), script()
    tight = await _reply(monkeypatch, small, window=1_200)
    roomy = await _reply(monkeypatch, large, window=10**9)
    assert _notices(tight.text) and not _notices(roomy.text)  # 真的有清
    assert tight.calls == roomy.calls  # 工具名、參數、user_intent、對話都一樣
    review_dir = _SRC / "services" / "review"
    reviewer = [_SRC / "services" / "auto_reviewer.py", *review_dir.rglob("*.py")]
    for path in reviewer:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = [node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
        assert not any("handlers.adapters" in name for name in names), path


async def test_clearing_forgets_the_folder_rules_already_shown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """被清掉的結果後面接著子資料夾規則：清理後要能再帶（不漏帶）."""
    rules = ProjectRules("p1", tmp_path)
    rules._seen.add(("a",))
    upstream = FakeUpstream([stream_reply(_round("read"), "semantic"),
                             stream_reply(_round("read"), "semantic"),
                             stream_reply(_round(), "semantic")])  # fmt: skip
    await _reply(monkeypatch, upstream, window=1_200, extra={PROJECT_RULES_KEY: rules})
    assert rules._seen == set()
    kept = ProjectRules("p1", tmp_path)
    kept._seen.add(("a",))
    roomy = FakeUpstream([stream_reply(_round("read"), "semantic"),
                          stream_reply(_round(), "semantic")])  # fmt: skip
    await _reply(monkeypatch, roomy, window=10**9, extra={PROJECT_RULES_KEY: kept})
    assert kept._seen == {("a",)}  # 沒清就不重設


async def test_clearing_does_not_give_an_opened_skill_again(monkeypatch: pytest.MonkeyPatch):
    """技能說明沒有被清掉，記錄就留著：再開一次不付第二份（ADR-0389）."""
    turn = TurnSkills("executor", ())
    assert turn.first_time("drawing")
    upstream = FakeUpstream([stream_reply(_round("read"), "semantic"),
                             stream_reply(_round("read"), "semantic"),
                             stream_reply(_round(), "semantic")])  # fmt: skip
    run = await _reply(monkeypatch, upstream, window=1_200, extra={TURN_SKILLS_KEY: turn})
    assert _notices(run.text)  # 真的有清
    assert not turn.first_time("drawing")


async def test_the_stored_result_is_not_cleared(monkeypatch: pytest.MonkeyPatch):
    upstream = FakeUpstream([stream_reply(_round("read"), "semantic"),
                             stream_reply(_round("read"), "semantic"),
                             stream_reply(_round(), "semantic")])  # fmt: skip
    run = await _reply(monkeypatch, upstream, window=1_200)
    stored = [json.loads(line[len("data: "):]) for line in run.text.split("\n")
              if line.startswith("data: {") and '"tool_result"' in line]
    assert [event["result"].split("\n")[0] for event in stored] == ["MARK1", "MARK2"]
    assert all(BIG in event["result"] for event in stored)


def test_trimmed_notice_is_stored_and_whole_turn():
    event = turn_notice_event(NOTICE_CONTEXT_TRIMMED, "x", count=3)
    assert stored_notice(event) == {"kind": NOTICE_CONTEXT_TRIMMED, "params": {"count": 3}}
    assert NOTICE_CONTEXT_TRIMMED not in PER_TOOL_NOTICE_KINDS


def test_the_threshold_constants_are_named():
    assert 0 < context_room.CLEAR_TO_SHARE < context_room.CLEAR_AT_SHARE < 1
