"""歷史裡連續兩則回覆，四家都照樣送得出去（ADR-0372）.

網頁的長回合進行中，SNS 在家模式的回覆可能先寫進同一段對話；長回合存檔時插在它前面，主線上就有
連續兩則 assistant。Claude 與 Gemini 轉換時合成一則（角色要輪流）；相容 Chat 與 Responses 照原順序
各送一則。兩則的文字都在、順序不變。
"""

from __future__ import annotations

import json

import pytest
from src.adapters.schemas import OpenAIChatRequest
from src.handlers.adapters.base import RoundError
from src.handlers.adapters.claude_adapter import ClaudeAdapter
from src.handlers.adapters.gemini_adapter import GeminiAdapter
from src.handlers.adapters.openai_adapter import OpenAIAdapter
from src.handlers.adapters.responses_adapter import ResponsesAdapter

from .harness import claude_text, drive, gemini_text, openai_text

_HISTORY = [
    {"role": "user", "content": "做完它"},
    {"role": "assistant", "content": "長回合做完了"},
    {"role": "assistant", "content": "回給外面的人"},
    {"role": "user", "content": "接下來呢"},
]
_GROK = {"provider": "Grok", "url": "http://grok.test/v1"}
_MERGED = ["user", "assistant", "user"]
_APART = ["user", "assistant", "assistant", "user"]
# provider → (adapter, 模型, 快照主體鍵, 歷史鍵, 回應, ctx, 送出去的角色)
_CASES = {
    "claude": (ClaudeAdapter(), "claude-opus-4-8", "kwargs", "messages", claude_text("好"), {},
               _MERGED),
    "gemini": (GeminiAdapter(), "gemini-2.5-flash", "payload", "contents", gemini_text("好"), {},
               _MERGED),
    "openai": (OpenAIAdapter(), "grok-4", "payload", "messages", openai_text("好"), _GROK, _APART),
    "responses": (ResponsesAdapter(stream=True), "gpt-6-astra", "kwargs", "input",
                  RoundError("only the request matters"), {}, _APART),
}


@pytest.mark.parametrize("provider", _CASES)
async def test_both_replies_reach_the_model_in_order(
    monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    adapter, model, body, key, answer, ctx, roles = _CASES[provider]
    request = OpenAIChatRequest(model=model, messages=[dict(message) for message in _HISTORY])
    run = await drive(monkeypatch, adapter, request, [answer], tag=f"two-{provider}",
                      ctx_extra=ctx or None)
    sent = run.snapshots[0][body][key]
    assert [item["role"].replace("model", "assistant") for item in sent] == roles
    text = json.dumps(sent, ensure_ascii=False)
    places = [text.index(message["content"]) for message in _HISTORY]
    assert places == sorted(places)
