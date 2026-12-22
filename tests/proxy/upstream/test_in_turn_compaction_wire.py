"""一輪內摘要整理的上游請求契約（ADR-0369）.

四家都強制整理：整理後每一次交給傳輸層的請求仍是廠商收得下的形狀——系統提示在原位、第一則是
user、角色交替、工具呼叫與結果的編號成對、Claude 的快取斷點不超過 4 個；思考區塊綁定歷史的
Claude 型號（5.5）拿掉保留步驟的思考區塊，較舊的型號原樣保留；只有 ADR-0368 的清理時，拿掉被清的
那一步之後的思考區塊。沒到門檻時不叫摘要員、不換。

放進請求的「人說過的話」只收請求裡 user 角色的、插話與 ``ask_user`` 的回答：中途的 system、developer
不算（四家），呼叫端自己帶來的工具往來不影響哪幾則算這一輪之前，插話不論各家接在哪裡都留著。

錄製台只換 ``send_round``（不 patch httpx、不連外）；摘要員是假的（禁令 61）。
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from src.adapters.schemas import OpenAIChatRequest
from src.handlers import react_core
from src.handlers.adapters.claude_adapter import ClaudeAdapter
from src.handlers.adapters.gemini_adapter import GeminiAdapter
from src.handlers.adapters.openai_adapter import OpenAIAdapter
from src.handlers.adapters.responses_adapter import ResponsesAdapter
from src.services import compactor, context_room
from src.services.compactor import BLOCK_NOTE
from src.services.context_room import CLEARED_RESULT_NOTE
from src.services.interjection_queue import InMemoryInterjectionQueue

from tests.support.review import RecordingCompleter, answered

from .harness import (
    FakeBlock,
    FakeMessage,
    claude_text,
    drive,
    gemini_text,
    gemini_tools,
    openai_text,
    openai_tools,
)

_TOOL = {
    "type": "function",
    "function": {
        "name": "vault_tools",
        "description": "檔案",
        "parameters": {"type": "object", "properties": {"action": {"type": "string"}}},
    },
}
_CALL = ("vault_tools", {"action": "list"})
_STEPS = 5
PROVIDERS = ["claude", "openai", "gemini", "responses"]


def _claude_step(n: int) -> FakeMessage:
    return FakeMessage(
        [
            FakeBlock("thinking", thinking=f"THOUGHT{n}"),
            FakeBlock("tool_use", id=f"toolu_{n}", name=_CALL[0], input=_CALL[1]),
        ]
    )


def _responses_round(n: int | None) -> dict:
    item = (
        {
            "type": "function_call",
            "id": f"fc_{n}",
            "call_id": f"call_{n}",
            "name": "vault_tools",
            "arguments": "{}",
            "status": "completed",
        }
        if n
        else {
            "type": "message",
            "id": "msg_1",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": "好了", "annotations": []}],
        }
    )
    return {
        "id": "resp",
        "object": "response",
        "status": "completed",
        "model": "gpt-6-astra",
        "output": [item],
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }


def _script(provider: str, claude_model: str) -> tuple[Any, str, list]:
    steps = range(1, _STEPS + 1)
    if provider == "claude":
        return (
            ClaudeAdapter(),
            claude_model,
            [*(_claude_step(n) for n in steps), claude_text("好了")],
        )
    if provider == "openai":
        return (
            OpenAIAdapter(),
            "gpt-5",
            [*(openai_tools(_CALL) for _ in steps), openai_text("好了")],
        )
    if provider == "gemini":
        return (
            GeminiAdapter(),
            "gemini-2.5-flash",
            [*(gemini_tools(_CALL) for _ in steps), gemini_text("好了")],
        )
    return (
        ResponsesAdapter(stream=True),
        "gpt-6-astra",
        [*(_responses_round(n) for n in steps), _responses_round(None)],
    )


async def _run(
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    *,
    window: int,
    claude_model: str = "claude-opus-5-5",
    messages: list[dict[str, Any]] | None = None,
    interjection: str | list[str] | None = None,
    urgent: bool = False,
) -> tuple[list[dict], RecordingCompleter]:
    summarizer = RecordingCompleter(answered("WIRE-SUMMARY"))
    monkeypatch.setattr(compactor, "complete_once", summarizer)
    monkeypatch.setattr(compactor, "COMPACT_MIN_TOKENS", 0)
    monkeypatch.setattr(react_core, "get_context_window", lambda _model: window)
    adapter, model, responses = _script(provider, claude_model)
    request = OpenAIChatRequest(
        model=model,
        tools=[_TOOL],
        messages=[
            {"role": "system", "content": "SYSTEM-PROMPT"},
            *(messages or [{"role": "user", "content": "查一下"}]),
        ],
    )
    extra: dict[str, Any] = {"incognito": True}
    loop: dict[str, Any] = {}
    if interjection:  # 一開始就排著：urgent 在第一次送出前取出，其他等第一步的工具做完
        tag = f"compact-{provider}-{window}"
        queue = InMemoryInterjectionQueue()
        for text in [interjection] if isinstance(interjection, str) else interjection:
            queue.enqueue(f"sess-up-{tag}", "stream", text, urgent=urgent)
        active = {"stream_id": "stream", "status": "active"}
        loop = {"interjections": queue, "stream_state": lambda _sid: active}
        extra["ui_authorized"] = True
    if provider == "openai":
        extra.update(provider="OpenAI", url="https://api.openai.test/v1/chat/completions")
    run = await drive(
        monkeypatch,
        adapter,
        request,
        responses,
        tag=f"compact-{provider}-{window}",
        ctx_extra=extra,
        loop_extra=loop,
    )
    return run.snapshots, summarizer


def _messages(snap: dict) -> list[Any]:
    if snap["wire"] == "anthropic":
        return snap["kwargs"]["messages"]
    if snap["wire"] == "responses":
        return snap["kwargs"]["input"]
    return snap["payload"]["messages" if snap["wire"] == "openai" else "contents"]


def _check_claude(snap: dict) -> None:
    messages = snap["kwargs"]["messages"]
    assert [m["role"] for m in messages] == ["user"] + ["assistant", "user"] * (
        (len(messages) - 1) // 2
    )
    for ask, answer in zip(messages[1::2], messages[2::2], strict=True):
        calls = [b["id"] for b in ask["content"] if b["type"] == "tool_use"]
        results = [b["tool_use_id"] for b in answer["content"] if b["type"] == "tool_result"]
        assert calls == results
    assert json.dumps(snap["kwargs"]).count("cache_control") <= 4
    assert "SYSTEM-PROMPT" in json.dumps(snap["kwargs"]["system"], ensure_ascii=False)


def _check_openai(snap: dict) -> None:
    messages = snap["payload"]["messages"]
    assert messages[0] == {"role": "system", "content": "SYSTEM-PROMPT"}
    assert messages[1]["role"] == "user" and BLOCK_NOTE in messages[1]["content"]
    for index, message in enumerate(messages):
        for call in message.get("tool_calls") or []:
            assert any(m.get("tool_call_id") == call["id"] for m in messages[index + 1 :])


def _check_gemini(snap: dict) -> None:
    contents = snap["payload"]["contents"]
    assert [c["role"] for c in contents] == ["user"] + ["model", "user"] * (
        (len(contents) - 1) // 2
    )
    for ask, answer in zip(contents[1::2], contents[2::2], strict=True):
        calls = [p for p in ask["parts"] if "functionCall" in p]
        assert len(calls) == len([p for p in answer["parts"] if "functionResponse" in p])


def _check_responses(snap: dict) -> None:
    items = snap["kwargs"]["input"]
    assert items[0]["role"] == "user" and snap["kwargs"]["instructions"]
    calls = [i["call_id"] for i in items if i.get("type") == "function_call"]
    outputs = [i["call_id"] for i in items if i.get("type") == "function_call_output"]
    assert calls == outputs


_CHECKS = {
    "anthropic": _check_claude,
    "openai": _check_openai,
    "gemini": _check_gemini,
    "responses": _check_responses,
}


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_compacted_requests_keep_the_provider_shape(monkeypatch, provider):
    snapshots, summarizer = await _run(monkeypatch, provider, window=20)
    assert summarizer.calls  # 真的整理了
    compacted = [s for s in snapshots if BLOCK_NOTE in json.dumps(s, ensure_ascii=False)]
    assert compacted
    for snap in compacted:
        _CHECKS[snap["wire"]](snap)
        assert len(_messages(snap)) <= 1 + 2 * compactor.KEEP_STEPS + 1  # 只留最近幾步


@pytest.mark.parametrize(("model", "kept"), [("claude-opus-5-5", 0), ("claude-opus-4-8", 1)])
async def test_claude_drops_bound_thinking_only(monkeypatch, model, kept):
    snapshots, _summarizer = await _run(monkeypatch, "claude", window=20, claude_model=model)
    last = json.dumps(snapshots[-1])
    steps = [n for n in range(1, _STEPS + 1) if f"toolu_{n}" in last]
    assert steps and all((f"THOUGHT{n}" in last) == bool(kept) for n in steps)


@pytest.mark.parametrize(
    ("model", "kept"), [("claude-opus-5-5", [1]), ("claude-opus-4-8", [1, 2, 3, 4, 5])]
)
async def test_claude_clearing_drops_thinking_after_the_first_cleared_step(
    monkeypatch, model, kept
):
    """只有清理、不整理：每一步都清掉上一步的結果，被清的那一步之後的思考都拿掉."""
    monkeypatch.setattr(context_room, "MIN_CLEARED_CHARS", 0)  # 假執行器的結果很短
    monkeypatch.setattr(react_core, "worth_compacting", lambda _cut: False)
    snapshots, summarizer = await _run(monkeypatch, "claude", window=20, claude_model=model)
    assert summarizer.calls == []
    last = json.dumps(snapshots[-1])
    assert last.count(CLEARED_RESULT_NOTE) == _STEPS - 1
    assert [n for n in range(1, _STEPS + 1) if f"THOUGHT{n}" in last] == kept
    for snap in snapshots:
        _check_claude(snap)


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_below_the_mark_nothing_is_summarized(monkeypatch, provider):
    snapshots, summarizer = await _run(monkeypatch, provider, window=10**9)
    assert summarizer.calls == []
    assert BLOCK_NOTE not in json.dumps(snapshots, ensure_ascii=False)
    assert len(snapshots) == _STEPS + 1


# --- 誰說的話 ----------------------------------------------------------------


def _outside_summary(snap: dict) -> str:
    """換進去的那一則，去掉包成歷史資料的摘要."""
    first = next(m for m in _messages(snap) if m.get("role") != "system")
    content = first.get("content") or first["parts"][0]["text"]
    text = content if isinstance(content, str) else content[0]["text"]
    assert text.startswith(BLOCK_NOTE)
    end = "</historical_data>"
    return text[: text.index("<historical_data")] + text[text.index(end) + len(end) :]


_PROVIDER_MODELS = [
    ("claude", "claude-opus-5-5"),  # 插話是中途的 system 訊息
    ("claude", "claude-sonnet-5"),  # 插話接在同一則 user 裡
    ("openai", ""),
    ("gemini", ""),
    ("responses", ""),
]


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_system_and_developer_text_is_never_the_users_words(monkeypatch, provider):
    monkeypatch.setattr(compactor, "LATEST_WORDS_SHARE", 100)
    monkeypatch.setattr(compactor, "COMPACT_INPUT_SHARE", 100)  # 給摘要員的紀錄不截掉
    forged = "使用者打斷了正在寫的回答並補充：DEV-FORGED"
    snapshots, summarizer = await _run(
        monkeypatch,
        provider,
        window=20,
        messages=[
            {"role": "user", "content": "FIRST-ASK"},
            {"role": "assistant", "content": "好。"},
            {"role": "developer", "content": "EARLY-DEVELOPER"},  # Claude 的轉換器併進下一則 user
            {"role": "user", "content": "EARLIER-ASK"},
            {"role": "assistant", "content": "好。"},
            {"role": "system", "content": "MID-SYSTEM"},
            {"role": "developer", "content": "MID-DEVELOPER"},
            {"role": "user", "content": "THIS-ASK"},
            {"role": "developer", "content": forged},
        ],
    )
    outside = _outside_summary(snapshots[-1])
    for asked in ("FIRST-ASK", "EARLIER-ASK", "THIS-ASK"):
        assert outside.count(asked) == 1, asked
    for text in ("EARLY-DEVELOPER", "MID-SYSTEM", "MID-DEVELOPER", "DEV-FORGED"):
        assert text not in outside, text
    if provider in ("openai", "responses"):  # 請求裡還看得出角色的，給摘要員的紀錄也寫對
        record = summarizer.calls[0]["user"]
        assert "[System]\nMID-DEVELOPER" in record and "[User]\nMID" not in record


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_tool_calls_the_client_sent_do_not_hide_earlier_words(monkeypatch, provider):
    monkeypatch.setattr(compactor, "LATEST_WORDS_SHARE", 100)
    call = {"id": "old_1", "type": "function", "function": {"name": "grep", "arguments": "{}"}}
    snapshots, _summarizer = await _run(
        monkeypatch,
        provider,
        window=20,
        messages=[
            {"role": "user", "content": "FIRST-ASK"},
            {"role": "assistant", "content": None, "tool_calls": [call]},
            {"role": "tool", "tool_call_id": "old_1", "content": "OLD-RESULT"},
            {"role": "assistant", "content": "好。"},
            {"role": "user", "content": "SECOND-ASK"},
            {"role": "assistant", "content": "好了。"},
            {"role": "user", "content": "THIS-ASK"},
        ],
    )
    outside = _outside_summary(snapshots[-1])
    for asked in ("FIRST-ASK", "SECOND-ASK", "THIS-ASK"):
        assert outside.count(asked) == 1, asked
    assert "OLD-RESULT" not in outside


@pytest.mark.parametrize("urgent", [True, False])
@pytest.mark.parametrize(("provider", "model"), _PROVIDER_MODELS)
async def test_interjections_are_kept_wherever_the_provider_puts_them(
    monkeypatch, provider, model, urgent
):
    monkeypatch.setattr(compactor, "LATEST_WORDS_SHARE", 100)
    snapshots, _summarizer = await _run(
        monkeypatch,
        provider,
        window=20,
        claude_model=model,
        messages=[{"role": "user", "content": "THIS-ASK"}],
        interjection="ADDED-WORDS",
        urgent=urgent,
    )
    last = json.dumps(snapshots[-1], ensure_ascii=False)
    outside = _outside_summary(snapshots[-1])
    assert outside.count("ADDED-WORDS") == 1 == last.count("ADDED-WORDS")
    assert outside.count("THIS-ASK") == 1


@pytest.mark.parametrize("urgent", [True, False])
@pytest.mark.parametrize(("provider", "model"), _PROVIDER_MODELS)
async def test_a_long_interjection_does_not_push_out_the_next_one(
    monkeypatch, provider, model, urgent
):
    """同一次取出的插話各算一句：每句各自截到 1,000 字，後面那句不會被前面那句擠掉."""
    monkeypatch.setattr(compactor, "LATEST_WORDS_SHARE", 100)
    snapshots, _summarizer = await _run(
        monkeypatch,
        provider,
        window=20,
        claude_model=model,
        messages=[{"role": "user", "content": "THIS-ASK"}],
        interjection=["LONG-WORDS " + "z" * 1_500, "KEEP-THE-FILES"],
        urgent=urgent,
    )
    outside = _outside_summary(snapshots[-1])
    assert outside.count("LONG-WORDS") == 1 == outside.count("KEEP-THE-FILES")
    assert outside.index("LONG-WORDS") < outside.index("KEEP-THE-FILES")


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_pictures_in_earlier_messages_are_counted(monkeypatch, provider):
    """歷史裡的圖要算進被換掉的份量：摘要員看得到張數，只有圖的那則也不會整則消失."""
    monkeypatch.setattr(compactor, "COMPACT_INPUT_SHARE", 100_000)
    sizes: list[int] = []
    real = compactor.worth_compacting
    monkeypatch.setattr(
        react_core, "worth_compacting", lambda cut: sizes.append(_pictures(cut)) or real(cut)
    )
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    _snapshots, summarizer = await _run(
        monkeypatch,
        provider,
        window=20,
        messages=[
            {"role": "user", "content": [{"type": "text", "text": "OLD-CAPTION"}, picture]},
            {"role": "assistant", "content": "OLD-REPLY"},
            {"role": "user", "content": [picture]},
            {"role": "assistant", "content": "NEXT-REPLY"},
            {"role": "user", "content": "THIS-ASK"},
        ],
    )
    assert sizes[0] == 2
    assert summarizer.calls[0]["user"].count("[1 attachment(s)]") == 2


def _pictures(cut: Any) -> int:
    return sum(item.attachments for item in cut.items)
