"""一輪內清舊工具結果的上游請求契約（ADR-0368）.

- 沒到門檻：每一輪交給傳輸層的請求和不清理時一字不差（golden），也沒有提示句。
  兩邊都是現在的程式（只差 context window），所以這裡只擋得住「沒到門檻就清」；adapter 的請求形狀
  有沒有被改掉，靠 characterization goldens（這個 PR 一行沒改）。
- 超過門檻：四家都只把較早的結果換成一句話，最近一步留著。
- Claude 讀到 context window 上限（``model_context_window_exceeded``）：那一輪不執行、不叫模型
  分段重寫；清掉較早的結果後只再送一次，沒得清就以 ``context_too_long`` 失敗。

錄製台只換 ``send_round``（不 patch httpx、不連外）。
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from characterization.harness import drain, make_ctx
from src.adapters.schemas import OpenAIChatRequest
from src.handlers import react_core
from src.handlers.adapters.claude_adapter import ClaudeAdapter
from src.handlers.adapters.gemini_adapter import GeminiAdapter
from src.handlers.adapters.openai_adapter import OpenAIAdapter
from src.handlers.adapters.responses_adapter import ResponsesAdapter
from src.services import context_room
from src.services.context_room import CLEARED_RESULT_NOTE

from .harness import (
    FakeBlock,
    FakeMessage,
    RecordingAdapter,
    claude_text,
    claude_tools,
    drive,
    gemini_text,
    gemini_tools,
    openai_text,
    openai_tools,
    reset_rhythm,
)

_TOOL = {"type": "function", "function": {
    "name": "vault_tools", "description": "檔案",
    "parameters": {"type": "object", "properties": {"action": {"type": "string"}}},
}}
_OK = "Tool Success"  # characterization 假執行器的固定回傳
_BIG = "x" * 4_000


def _responses_round(n: int | None) -> dict:
    item = ({"type": "function_call", "id": f"fc_{n}", "call_id": f"call_{n}",
             "name": "vault_tools", "arguments": "{}", "status": "completed"} if n else
            {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
             "content": [{"type": "output_text", "text": "好了", "annotations": []}]})
    return {"id": "resp", "object": "response", "status": "completed", "model": "gpt-6-astra",
            "output": [item], "usage": {"input_tokens": 10, "output_tokens": 5}}


def _script(provider: str) -> tuple[Any, str, list]:
    """三個工具輪、一個文字輪."""
    call = ("vault_tools", {"action": "list"})
    if provider == "claude":
        return ClaudeAdapter(), "claude-4-5-sonnet", [*(claude_tools(call) for _ in range(3)),
                                                      claude_text("好了")]
    if provider == "openai":
        return OpenAIAdapter(), "gpt-5", [*(openai_tools(call) for _ in range(3)),
                                          openai_text("好了")]
    if provider == "gemini":
        return GeminiAdapter(), "gemini-2.5-flash", [*(gemini_tools(call) for _ in range(3)),
                                                     gemini_text("好了")]
    return ResponsesAdapter(stream=True), "gpt-6-astra", [
        *(_responses_round(n) for n in (1, 2, 3)), _responses_round(None)]


async def _run(monkeypatch: pytest.MonkeyPatch, provider: str, tag: str) -> list[dict]:
    adapter, model, responses = _script(provider)
    request = OpenAIChatRequest(model=model, tools=[_TOOL],
                                messages=[{"role": "user", "content": "查一下"}])
    extra = {"provider": "OpenAI", "url": "https://api.openai.test/v1/chat/completions"}
    run = await drive(monkeypatch, adapter, request, responses, tag=f"clear-{provider}-{tag}",
                      ctx_extra=extra if provider == "openai" else None)
    return run.snapshots


PROVIDERS = ["claude", "openai", "gemini", "responses"]


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_below_the_mark_every_round_is_sent_word_for_word(monkeypatch, provider):
    monkeypatch.setattr(context_room, "MIN_CLEARED_CHARS", 0)  # 只靠門檻：短結果也算可清
    usual = await _run(monkeypatch, provider, "same")  # 同一個 tag：Responses 的快取鍵看對話
    monkeypatch.setattr(react_core, "get_context_window", lambda _model: 10**9)
    roomy = await _run(monkeypatch, provider, "same")
    assert usual == roomy
    assert CLEARED_RESULT_NOTE not in json.dumps(usual, ensure_ascii=False)


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_over_the_mark_old_results_become_one_note(monkeypatch, provider):
    monkeypatch.setattr(context_room, "MIN_CLEARED_CHARS", 0)  # 假執行器的結果很短
    monkeypatch.setattr(react_core, "get_context_window", lambda _model: 20)
    snapshots = await _run(monkeypatch, provider, "tight")
    counts = [(json.dumps(snap, ensure_ascii=False).count(CLEARED_RESULT_NOTE),
               json.dumps(snap, ensure_ascii=False).count(_OK)) for snap in snapshots]
    # 每一輪：清掉的個數、留著的個數；最近一步一律留著
    assert counts == [(0, 0), (0, 1), (1, 1), (2, 1)]


# --- Claude：讀到上限被切斷 --------------------------------------------------


def _cut(message: FakeMessage) -> FakeMessage:
    message.stop_reason = "model_context_window_exceeded"  # type: ignore[attr-defined]
    return message


async def _claude(monkeypatch: pytest.MonkeyPatch, responses: list, tag: str,
                  extra: dict | None = None) -> tuple[RecordingAdapter, dict, list, list]:
    recorder = RecordingAdapter(ClaudeAdapter(), responses)
    rid, sid = f"req-cut-{tag}", f"sess-cut-{tag}"
    ctx = make_ctx(rid, sid, **(extra or {}))
    calls: list[str] = []
    booked: list[Any] = []

    async def execute(name: str, _args: Any, _rid: Any, _ctx: Any, queue: Any, **_kw: Any) -> str:
        calls.append(name)
        await queue.put(None)
        return f"MARK{len(calls)}\n{_BIG}"

    monkeypatch.setattr(react_core, "get_context_window", lambda _model: 10**9)
    monkeypatch.setattr(react_core, "accumulate_token_usage", lambda *a, **_k: booked.append(a))
    request = OpenAIChatRequest(model="claude-4-5-sonnet", tools=[_TOOL],
                                messages=[{"role": "user", "content": "查一下"}])
    reset_rhythm(rid, sid)
    try:
        with patch("src.handlers.react_core.ToolExecutor") as executor:
            executor.return_value.execute_to_queue = AsyncMock(side_effect=execute)
            await drain(react_core.run_react_loop(recorder, request, ctx))
    finally:
        reset_rhythm(rid, sid)
    return recorder, ctx, calls, booked


async def test_claude_cut_by_the_context_window(monkeypatch):
    call = ("vault_tools", {"action": "list"})
    cut = _cut(FakeMessage([FakeBlock("tool_use", id="toolu_9", name="vault_tools", input={})]))
    recorder, ctx, calls, _booked = await _claude(monkeypatch, [
        claude_tools(call), claude_tools(call), cut, claude_text("好了"),
    ], "clears")
    assert calls == ["vault_tools", "vault_tools"]  # 被切斷那一輪的工具不執行
    resent = json.dumps(recorder.snapshots[3], ensure_ascii=False)
    assert "several parts" not in resent  # 不叫模型分段重寫
    assert CLEARED_RESULT_NOTE in resent and "MARK1" not in resent and "MARK2" in resent
    assert not ctx.get("model_failed")


async def test_claude_cut_with_nothing_to_clear_fails(monkeypatch):
    _recorder, ctx, calls, booked = await _claude(monkeypatch, [_cut(claude_text("半截"))], "fails")
    assert calls == []
    assert ctx["model_error_type"] == "context_too_long"
    assert len(booked) == 1  # 那一輪只記一次


async def test_subagent_cut_by_the_context_window_is_a_model_error(monkeypatch):
    """子代理看 ``model_failed`` 丟 SubagentModelError，不再因 ``max_tokens`` 當成寫到一半."""
    _recorder, ctx, _calls, _booked = await _claude(
        monkeypatch, [_cut(claude_text("半截"))], "sub", {"subagent_run": True})
    assert ctx["model_failed"] and ctx["model_error_type"] == "context_too_long"
    assert ctx.get("final_stop_reason") != "max_tokens"
