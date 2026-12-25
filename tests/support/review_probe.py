"""兩支人工審查員 probe 的離線測試共用：Claude 的送出點換成假的，不外連。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from src.handlers.adapters.base import RoundError
from src.handlers.adapters.claude_adapter import ClaudeAdapter
from src.services import completion

if TYPE_CHECKING:
    import pytest


class FakeClaudeSends:
    """假的送出點：照順序回答、記下每個送出的請求。

    答案：字串＝正常結束的回應文字；(stop, text)＝指定停止原因；RoundError＝廠商錯誤。
    """

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.answers: list[Any] = []

    async def send(self, _adapter: Any, state: Any) -> Any:
        self.sent.append(state.kwargs)
        answer = self.answers.pop(0)
        if isinstance(answer, RoundError):
            yield answer
            return
        stop, text = answer if isinstance(answer, tuple) else ("end_turn", answer)
        yield SimpleNamespace(
            content=[SimpleNamespace(type="text", text=text)], stop_reason=stop,
            usage=SimpleNamespace(model_dump=lambda: {"input_tokens": 900, "output_tokens": 300}))


def fake_claude_sends(monkeypatch: pytest.MonkeyPatch, bounded: Any) -> FakeClaudeSends:
    """``bounded`` 是 ``project_rules_probe``：還原它對產品類別的安裝，原送出點換成假的。"""
    fake = FakeClaudeSends()
    monkeypatch.setattr(ClaudeAdapter, "send_round", ClaudeAdapter.send_round)
    monkeypatch.setattr(ClaudeAdapter, "extract_usage", ClaudeAdapter.extract_usage)
    monkeypatch.setattr(bounded, "_ORIGINAL_SEND_ROUND", fake.send)
    for name, value in (("_BUDGET", None), ("_LEDGER", None), ("_CURRENT", {})):
        monkeypatch.setattr(bounded, name, value)
    monkeypatch.setattr("src.config.ANTHROPIC_API_KEY", "fake-anthropic", raising=False)
    monkeypatch.setattr(completion, "accumulate_token_usage", lambda *a, **k: None)
    monkeypatch.setattr(completion, "log_usage_audit", lambda *a, **k: None)
    return fake
