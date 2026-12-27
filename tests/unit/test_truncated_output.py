"""寫到輸出上限被切斷（ADR-0254 2026-12-10 修訂）.

- 主迴圈：一輪停在輸出上限、又有工具呼叫時，最後一個呼叫的參數寫到一半（廠商 SDK 把沒寫完的
  字串整個丟掉），這個呼叫不執行，回結構化錯誤（禁令 59）叫模型拆小重寫；前面完整的呼叫照常
  執行。停止原因是正常收尾（``tool_use``）時一個都不擋。不分廠商（OpenAI 相容的參數會變 ``{}``）。
- 迴圈結束時把最後的停止原因記在 ctx（``final_stop_reason``），子代理據此判斷。
- 子代理：最後一輪停在輸出上限就回 FAILED，寫明原因並附已做到的部分；被切斷之後自己重寫、
  正常收尾的照樣 DONE。結束時記一行紀錄（停止原因與狀態）。

全部在 sandbox：上游是假的（Claude 的假 client、OpenAI 相容的假傳輸層），工具執行器是假的，
不連網路、不讀 data/。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from src.adapters.schemas import AnthropicRequest, OpenAIChatRequest, OpenAIMessage
from src.handlers import react_core
from src.handlers.adapters.claude_adapter import ClaudeAdapter
from src.handlers.adapters.openai_adapter import OpenAIAdapter
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.services import tool_errors
from src.tools import subagent_tools as st
from src.utils.tool_usage import ToolUsage

from tests.helpers.claude_stream import delegate_stream_to_create
from tests.helpers.stream_transport import FakeUpstream, stream_reply
from tests.proxy.characterization.harness import drain, make_ctx

_GUARD_S = 10.0
_SOUL = AgentIdentity.for_role("Sumi", "Owner", capabilities=["*"])
_CLAUDE = "claude-sonnet-5-5"
_FULL_EDIT = {"path": "a.py", "old_string": "x = 1", "new_string": "x = 2"}
_CUT_EDIT = {"path": "b.py", "old_string": "y = 1"}  # new_string 寫到一半被丟掉
_OOPS = "Oops. Proper edits now."


# ── 假的 Claude 回應（同 test_golden_claude 的 _block／_stop_resp） ────────────────


def _block(btype: str, **attrs: Any) -> MagicMock:
    block = MagicMock()
    block.type = btype
    for key, value in attrs.items():
        setattr(block, key, value)
    return block


def _text(text: str) -> tuple[MagicMock, dict]:
    return _block("text", text=text), {"type": "text", "text": text}


def _thinking(text: str = "想了很久……") -> tuple[MagicMock, dict]:
    return _block("thinking", thinking=text), {"type": "thinking", "thinking": text}


def _tool(call_id: str, name: str, args: dict) -> tuple[MagicMock, dict]:
    block = _block("tool_use", id=call_id, name=name, input=args)
    return block, {"type": "tool_use", "id": call_id, "name": name, "input": args}


def _reply(blocks: list[tuple[MagicMock, dict]], stop_reason: str) -> MagicMock:
    raw = MagicMock()
    raw.content = [block for block, _ in blocks]
    raw.stop_reason = stop_reason
    raw.usage = MagicMock()
    raw.usage.model_dump.return_value = {"input_tokens": 10, "output_tokens": 5}
    raw.model_dump.return_value = {
        "id": "msg_cut", "model": _CLAUDE, "role": "assistant", "stop_reason": stop_reason,
        "content": [dumped for _, dumped in blocks],
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }  # fmt: skip
    return raw


def _claude_client(replies: list[MagicMock]) -> MagicMock:
    queue = list(replies)

    async def create(**_kwargs: Any) -> MagicMock:
        return queue.pop(0) if queue else _reply([_text("收尾。")], "end_turn")

    client = MagicMock()
    client.messages.create = AsyncMock(side_effect=create)
    return delegate_stream_to_create(client)


# ── 假的工具執行器：記下執行了哪些呼叫 ─────────────────────────────────────────


@pytest.fixture
def executed(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    async def execute(name: str, _args: Any, _rid: Any, _ctx: Any, queue: Any, **kwargs: Any):
        calls.append((name, kwargs.get("call_id")))
        await queue.put(None)
        return '{"ok": true, "message": "done"}'

    executor = MagicMock()
    executor.return_value.execute_to_queue = AsyncMock(side_effect=execute)
    monkeypatch.setattr(react_core, "ToolExecutor", executor)
    monkeypatch.setattr(react_core, "accumulate_token_usage", lambda *_a, **_k: None)
    monkeypatch.setattr(react_core, "log_usage_audit", lambda *_a, **_k: None)
    return calls


def _events(chunks: list[str]) -> list[dict]:
    events = []
    for chunk in chunks:
        if not chunk.startswith("data: ") or chunk.startswith("data: [DONE]"):
            continue
        try:
            events.append(json.loads(chunk[6:]))
        except ValueError:
            continue
    return events


def _claude_tool_result(client: MagicMock, call_id: str) -> dict:
    """送給模型的 tool_result（最後一次呼叫帶的完整歷史裡找）。"""
    messages = client.messages.create.call_args.kwargs["messages"]
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("tool_use_id") == call_id:
                return json.loads(block["content"][0]["text"])
    pytest.fail(f"no tool_result for {call_id}")


async def _main_loop(replies: list[MagicMock], request_id: str) -> tuple[list[str], dict, Any]:
    client = _claude_client(replies)
    ctx = make_ctx(request_id, f"sess-{request_id}", anthropic_client=client, model=_CLAUDE)
    request = OpenAIChatRequest(model=_CLAUDE, messages=[OpenAIMessage(role="user", content="改")])
    async with asyncio.timeout(_GUARD_S):
        chunks = await drain(react_core.run_react_loop(ClaudeAdapter(stream=True), request, ctx))
    return chunks, ctx, client


# ── 主迴圈 ──────────────────────────────────────────────────────────────────


async def test_the_cut_off_last_call_is_not_run(monkeypatch, executed):
    used = ToolUsage()
    monkeypatch.setattr(react_core, "ToolUsage", lambda: used)
    first = _reply(
        [_text("先改兩處。"), _tool("c1", "edit", _FULL_EDIT), _tool("c2", "edit", _CUT_EDIT)],
        "max_tokens",
    )
    chunks, _ctx, client = await _main_loop([first, _reply([_text("好了")], "end_turn")], "cut-1")

    assert executed == [("edit", "c1")]  # 前面完整的照常執行
    refused = _claude_tool_result(client, "c2")
    assert tool_errors.is_tool_error(json.dumps(refused))
    assert refused["error_class"] == tool_errors.VALIDATION_ERROR
    assert refused["reason"] == react_core.CUT_OFF_REASON
    (event,) = [e for e in _events(chunks) if e.get("type") == "tool_result" and e["id"] == "c2"]
    assert (event["tool"], event["status"]) == ("edit", "error")
    assert event["error_class"] == tool_errors.VALIDATION_ERROR
    assert not used  # 不算試過（這裡的假執行器不記，執行過的那個也不在）


async def test_calls_run_when_the_round_ended_normally(executed):
    first = _reply(
        [_text("先改兩處。"), _tool("c1", "edit", _FULL_EDIT), _tool("c2", "edit", _FULL_EDIT)],
        "tool_use",
    )
    await _main_loop([first, _reply([_text("好了")], "end_turn")], "cut-2")
    assert executed == [("edit", "c1"), ("edit", "c2")]


@pytest.mark.parametrize(
    ("replies", "said"),
    [
        ([_reply([_text("寫到一半")], "max_tokens")], 1),
        ([_reply([_thinking()], "max_tokens")], 1),
        ([_reply([_text("好了")], "end_turn")], 0),
        # 工具呼叫被切斷：模型自己重寫，不提示
        ([_reply([_tool("c1", "edit", _CUT_EDIT)], "max_tokens"),
          _reply([_text("好了")], "end_turn")], 0),
    ],
    ids=["text", "only-thinking", "finished", "tool"],
)
async def test_plain_text_cut_at_the_limit_says_so(executed, replies, said):
    chunks, _ctx, _client = await _main_loop(replies, "cut-text")
    kinds = [e["kind"] for e in _events(chunks) if e.get("type") == "turn_notice"]
    assert kinds.count("output_truncated") == said


@pytest.mark.parametrize(
    ("replies", "stop"),
    [
        ([_reply([_thinking()], "max_tokens")], "max_tokens"),
        ([_reply([_text("好了")], "end_turn")], "end"),
    ],
)
async def test_the_loop_records_the_last_stop_reason(executed, replies, stop):
    _chunks, ctx, _client = await _main_loop(replies, f"stop-{stop}")
    assert ctx["final_stop_reason"] == stop


async def test_openai_compatible_cut_off_call_is_not_run(monkeypatch, executed):
    """OpenAI 相容：finish_reason=length 時最後一個呼叫的參數不完整（會被解析成 {}），不執行。"""
    calls = [
        {"id": "t1", "type": "function",
         "function": {"name": "edit", "arguments": json.dumps(_FULL_EDIT)}},
        {"id": "t2", "type": "function",
         "function": {"name": "edit", "arguments": '{"path": "b.py", "old_str'}},
    ]  # fmt: skip
    first = {"choices": [{"message": {"content": "改", "tool_calls": calls},
                          "finish_reason": "length"}]}  # fmt: skip
    done = {"choices": [{"message": {"content": "好了"}, "finish_reason": "stop"}]}
    upstream = FakeUpstream([stream_reply(first, "one"), stream_reply(done, "one")])
    upstream.install(monkeypatch)
    ctx = make_ctx("cut-oa", "sess-cut-oa", provider="Grok",
                   url="https://api.x.test/v1/chat/completions", custom_connection=False)
    request = OpenAIChatRequest(model="grok-4", messages=[OpenAIMessage(role="user", content="改")])
    async with asyncio.timeout(_GUARD_S):
        await drain(react_core.run_react_loop(OpenAIAdapter(stream=True), request, ctx))

    assert executed == [("edit", "t1")]
    (sent_back,) = [m for m in upstream.sent[1]["messages"] if m.get("tool_call_id") == "t2"]
    assert json.loads(sent_back["content"])["reason"] == react_core.CUT_OFF_REASON


# ── 子代理 ──────────────────────────────────────────────────────────────────


@pytest.fixture
def claude_subagent(monkeypatch, executed):
    """子代理的串流走真的主迴圈與 Claude adapter（上游是假 client）；組裝是假的。"""

    async def _assemble(**_kw: Any) -> AnthropicRequest:
        return AnthropicRequest(model=_CLAUDE, messages=[{"role": "user", "content": "改檔"}])

    async def _factory(_model, request, identity, _request_id, _t0, context, **_kw):
        context["identity"] = identity  # 和 factory 一樣
        return react_core.run_react_loop(ClaudeAdapter(stream=True), request, context)

    monkeypatch.setattr(st, "_assemble_subagent_request", _assemble)
    monkeypatch.setattr(st, "get_stream_generator", _factory)
    return executed


def _parent(replies: list[MagicMock], **extra: Any) -> PipelineContext:
    return PipelineContext(
        anthropic_client=_claude_client(replies),
        protocol_manager=MagicMock(get_all_tools=AsyncMock(return_value=[])),
        tool_registry={}, memory_tool_registry={},
        request_id="r-cut", t0=0.0, agent_id=_SOUL.agent_id, identity=_SOUL, **extra,
    )  # fmt: skip


async def _one_result(base_ctx: Any) -> dict[str, Any]:
    async with asyncio.timeout(_GUARD_S):
        (result,) = await st.run_subagent_group(
            subtasks=[{"goal": "改檔", "task_id": "t1"}],
            parent_identity=_SOUL,
            parent_request_id="req-cut",
            base_ctx=base_ctx,
            model=_CLAUDE,
        )
    return result


async def test_a_subagent_that_only_thought_until_the_limit_failed(claude_subagent):
    """情境①：第 1 輪只有思考、停在上限（彩排第一、二次的樣子）。"""
    result = await _one_result(_parent([_reply([_thinking()], "max_tokens")]))
    assert result["status"] == "FAILED"
    assert result["result_summary"] == st.SUBAGENT_CUT_OFF
    assert st._outcome(result) == "failed"


async def test_a_subagent_cut_off_twice_hands_back_what_it_wrote(claude_subagent):
    """情境②：文字加缺參數的 edit 停在上限，下一輪只有思考又停在上限（彩排第三次）。"""
    replies = [
        _reply([_text(_OOPS), _tool("c1", "edit", _CUT_EDIT)], "max_tokens"),
        _reply([_thinking()], "max_tokens"),
    ]
    result = await _one_result(_parent(replies))
    assert claude_subagent == []  # 被切斷的 edit 沒有執行
    assert result["status"] == "FAILED"
    summary = result["result_summary"]
    assert summary.startswith(st.SUBAGENT_CUT_OFF)
    assert st._PARTIAL_HEADER in summary
    assert summary.endswith(_OOPS)


async def test_a_subagent_that_recovers_after_a_cut_is_done(claude_subagent):
    """被切斷之後自己重寫、正常收尾：照樣 DONE，只執行完整的那一次。"""
    replies = [
        _reply([_text("先改。"), _tool("c1", "edit", _CUT_EDIT)], "max_tokens"),
        _reply([_tool("c2", "edit", _FULL_EDIT)], "tool_use"),
        _reply([_text("完成。")], "end_turn"),
    ]
    result = await _one_result(_parent(replies))
    assert claude_subagent == [("edit", "c2")]
    assert result["status"] == "DONE"
    assert "完成。" in result["result_summary"]


async def test_the_parents_stop_reason_does_not_leak_into_the_subagent(
    monkeypatch, claude_subagent
):
    """子代理的 ctx 從主代理那份複製：停止原因要歸零。

    主迴圈跑完會蓋掉它，但不經主迴圈、不回報停止原因的串流（例如 Human 路由）不會：沒歸零的話
    正常做完也被當成截斷。
    """

    async def _no_stop_reason(*_a: Any, **_kw: Any) -> Any:
        async def _gen() -> Any:
            yield "data: " + json.dumps({"choices": [{"delta": {"content": "完成。"}}]}) + "\n\n"
            yield "data: [DONE]\n\n"

        return _gen()

    monkeypatch.setattr(st, "get_stream_generator", _no_stop_reason)
    result = await _one_result(_parent([], final_stop_reason="max_tokens"))
    assert result["status"] == "DONE"


async def test_the_end_of_a_subagent_is_logged_with_stop_and_status(claude_subagent, caplog):
    with caplog.at_level(logging.INFO, logger=st.__name__):
        await _one_result(_parent([_reply([_thinking()], "max_tokens")]))
    lines = [r.getMessage() for r in caplog.records]
    (line,) = [text for text in lines if "in-process subagent end" in text]
    assert "stop=max_tokens" in line
    assert "status=FAILED" in line


def test_a_cut_off_result_has_the_same_shape_as_other_failures():
    """和逾時、模型錯誤一樣只帶 task_id、status、result_summary（ADR-0318）；回報塊拿掉。"""
    text = f'{_OOPS}\n```json\n{{"status": "done"}}\n```'
    result = st._result_from_error(st.SubagentCutOffError(text), "t1")
    assert result == {
        "task_id": "t1",
        "status": "FAILED",
        "result_summary": f"{st.SUBAGENT_CUT_OFF}\n{st._PARTIAL_HEADER}\n{_OOPS}",
    }
