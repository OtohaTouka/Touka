"""工具呼叫出錯時，這一輪不會卡住，也不會誤執行（ADR-0254 2026-12-23 修訂）.

- 每個工具的 task 結束時主迴圈剛好收到一次結束：丟例外、還沒開始就被取消、送完舊的結束記號才
  丟例外都一樣。取消照舊往外傳，其他工具的結果留著。
- 參數讀不懂（清單、數字、多包一層、壞掉的 JSON）：不執行、不跳卡、不找審查員，模型收到
  ``validation_error``；空的當成沒有參數。四家 adapter 同一個規則。
- 終端類的 ``command`` 不是文字：同樣在審查之前擋下。
- 政策、審查員、hook 出錯：工具沒有執行，這一輪繼續；給模型與畫面的文字不含例外原文。

走真的主迴圈與真的執行器；上游、工具、政策的輸入都是假的，不連網路、不讀 ``data/``。
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from src.adapters.schemas import OpenAIChatRequest
from src.handlers import react_core
from src.handlers.adapters.base import ToolCall
from src.handlers.adapters.claude_adapter import ClaudeAdapter
from src.handlers.adapters.gemini_adapter import GeminiAdapter
from src.handlers.adapters.openai_adapter import OpenAIAdapter
from src.handlers.adapters.responses_adapter import ResponsesAdapter
from src.services import approval_flow, dev_channel_failures, tool_errors
from src.services import tool_executor as executor_module
from src.services.approval_service import approval_service
from src.services.permission_service import permission_service
from src.tools.builtin import tool_registry
from src.tools.builtin.schemas import LEGACY_SHIM_SCHEMAS
from src.tools.contracts import PUBLIC_TOOL_CONTRACTS, native_parameters
from src.utils.tool_step_collector import ToolStepCollector
from src.utils.tool_usage import ToolUsage

from tests.helpers.stream_transport import FakeUpstream, stream_reply
from tests.proxy.characterization.harness import make_ctx
from tests.support.hook_wiring import (
    Recorder,
    clean_approval_state,
    executor_with,
    run_tool,
    until,
    use_reviewer,
)
from tests.support.presence import attended

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

GUARD_S = 5.0
SECRET = "sk-leakedkey1234567890"  # noqa: S105
LEAKY = RuntimeError(f"boom at /srv/private/place with {SECRET}")
READ_TOOL = "search_skill_market"  # 唯讀：不用審、不跳卡
DONE = '{"ok": true, "message": "done"}'
UNREADABLE = ["[1]", "3", '"text"', json.dumps(json.dumps({"q": 1})), '{"q": ', "true"]
UNREADABLE_IDS = ["list", "number", "string", "wrapped-twice", "broken", "bool"]


@pytest.fixture(autouse=True)
def quiet(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(react_core, "accumulate_token_usage", lambda *_a, **_k: None)
    monkeypatch.setattr(react_core, "log_usage_audit", lambda *_a, **_k: None)
    yield from clean_approval_state(monkeypatch)


def _calls(*calls: tuple[str, str, Any]) -> dict[str, Any]:
    """相容 Chat 的一輪工具呼叫：（編號, 工具名, 參數原文）."""
    return {"choices": [{"finish_reason": "tool_calls", "message": {"content": None, "tool_calls": [
        {"id": call_id, "type": "function", "function": {"name": name, "arguments": raw}}
        for call_id, name, raw in calls
    ]}}]}  # fmt: skip


def _said(text: str = "好了") -> dict[str, Any]:
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}


class Turn:
    """跑一整輪：第一次回工具呼叫，第二次收尾；看送給模型的歷史與畫面事件."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, executor: Any, first: dict) -> None:
        self.upstream = FakeUpstream([stream_reply(first, "one"), stream_reply(_said(), "one")])
        self.upstream.install(monkeypatch)
        used = self.used = ToolUsage()
        monkeypatch.setattr(react_core, "ToolUsage", lambda: used)
        monkeypatch.setattr(react_core, "ToolExecutor", lambda *_a, **_k: SimpleNamespace(
            enforce_advertised=True, execute_to_queue=executor.execute_to_queue))
        self.ctx = make_ctx("req-fault", "sess-fault", provider="Grok", auth_level="Auto",
                            url="https://api.x.test/v1/chat/completions", custom_connection=False,
                            resumable_stream=True)
        attended(self.ctx)
        self.events: list[dict[str, Any]] = []

    async def run(self) -> Turn:
        request = OpenAIChatRequest(model="grok-4", messages=[{"role": "user", "content": "做"}])
        async for chunk in react_core.run_react_loop(OpenAIAdapter(stream=True), request, self.ctx):
            if chunk.startswith("data: {"):
                self.events.append(json.loads(chunk[6:]))
        return self

    def answer(self, call_id: str) -> str:
        """下一次請求裡，模型看到的這個工具結果."""
        (message,) = [m for m in self.upstream.sent[1]["messages"]
                      if m.get("tool_call_id") == call_id]
        return message["content"]

    def results(self, call_id: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e.get("type") == "tool_result" and e["id"] == call_id]


def _refused(turn: Turn, call_id: str, error_class: str) -> dict[str, Any]:
    """模型與畫面都收到同一筆結構化錯誤；沒有例外原文."""
    body = json.loads(turn.answer(call_id))
    assert body["error_class"] == error_class
    (shown,) = turn.results(call_id)
    assert (shown["status"], shown["error_class"]) == ("error", error_class)
    everything = json.dumps([turn.events, turn.upstream.sent], ensure_ascii=False)
    assert SECRET not in everything and "/srv/private" not in everything
    assert "boom" not in everything
    return body


# --- 參數讀不懂 -------------------------------------------------------------


@pytest.mark.parametrize("raw", UNREADABLE, ids=UNREADABLE_IDS)
async def test_unreadable_arguments_end_as_an_error_the_model_can_fix(monkeypatch, raw) -> None:
    tool, reviewer = Recorder(DONE), use_reviewer(monkeypatch)
    executor = executor_with(monkeypatch, {"execute_command": tool, READ_TOOL: tool})
    calls = _calls(("bad", "execute_command", raw), ("good", READ_TOOL, '{"q": 1}'))
    turn = Turn(monkeypatch, executor, calls)
    async with asyncio.timeout(GUARD_S):
        await turn.run()

    body = _refused(turn, "bad", tool_errors.VALIDATION_ERROR)
    assert body["reason"] == react_core.UNREADABLE_ARGS_REASON
    assert [call["q"] for call in tool.calls] == [1]  # 另一個照跑
    assert turn.answer("good").startswith(DONE)
    assert not approval_service._pending and reviewer.calls == 0
    assert not [e for e in turn.events if e.get("type") == "tool_approval_request"]
    assert "execute_command" in turn.used  # 試過（禁令 59(c)），但沒有執行過
    assert "execute_command" not in turn.used.executed
    sent = turn.upstream.sent[1]["messages"]
    (asked,) = [m["tool_calls"] for m in sent if m.get("tool_calls")]
    assert [c["function"]["arguments"] for c in asked] == ["{}", '{"q": 1}']


@pytest.mark.parametrize("raw", ["", "null", "{}", "  "])
async def test_empty_arguments_mean_no_arguments(monkeypatch, raw) -> None:
    tool = Recorder(DONE)
    executor = executor_with(monkeypatch, {READ_TOOL: tool})
    turn = Turn(monkeypatch, executor, _calls(("c", READ_TOOL, raw)))
    async with asyncio.timeout(GUARD_S):
        await turn.run()
    assert len(tool.calls) == 1
    assert turn.answer("c").startswith(DONE)
    (asked,) = [m["tool_calls"] for m in turn.upstream.sent[1]["messages"] if m.get("tool_calls")]
    assert asked[0]["function"]["arguments"] == "{}"  # 送回去的歷史也是物件


def test_the_shared_reader_accepts_only_objects() -> None:
    def read(raw: Any) -> tuple[dict[str, Any], bool]:
        call = ToolCall(id="c", name="t", args=raw)
        return call.args, call.unreadable

    for raw in ({"a": 1}, '{"a": 1}'):
        assert read(raw) == ({"a": 1}, False)
    for raw in (None, "null", "", " \n", {}, "{}"):
        assert read(raw) == ({}, False)
    for raw in [*UNREADABLE, "[" * 200_000, [1], 3, False, 0, []]:
        assert read(raw) == ({}, True)


class Scripted:
    """把 adapter 的 ``send_round`` 換成預排的回應，記下每次送出的歷史."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, adapter: Any, replies: list[Any],
                 history: Callable[[Any], Any]) -> None:
        self.sent: list[Any] = []

        async def send_round(state: Any) -> Any:
            self.sent.append(copy.deepcopy(history(state)))
            yield replies[len(self.sent) - 1]

        monkeypatch.setattr(adapter, "send_round", send_round)


def _claude(blocks: list[SimpleNamespace], stop: str) -> Any:
    usage = SimpleNamespace(model_dump=lambda: {"input_tokens": 1, "output_tokens": 1})
    return SimpleNamespace(content=blocks, stop_reason=stop, usage=usage, model_dump=lambda: {
        "id": "m", "model": "claude-x", "role": "assistant", "stop_reason": stop, "content": [],
        "usage": usage.model_dump()})  # fmt: skip


def _claude_case(args: Any, name: Any = READ_TOOL) -> tuple[Any, list[Any], Callable[[Any], Any]]:
    block = SimpleNamespace(type="tool_use", id="c", name=name, input=args)
    done = SimpleNamespace(type="text", text="好了")
    return (ClaudeAdapter(stream=True), [_claude([block], "tool_use"), _claude([done], "end_turn")],
            lambda state: state.kwargs["messages"])


def _gemini_case(args: Any, name: Any = READ_TOOL) -> tuple[Any, list[Any], Callable[[Any], Any]]:
    def reply(part: dict[str, Any]) -> dict[str, Any]:
        return {"candidates": [{"content": {"role": "model", "parts": [part]},
                                "finishReason": "STOP"}]}  # fmt: skip

    replies = [reply({"functionCall": {"name": name, "args": args}}), reply({"text": "好了"})]
    return GeminiAdapter(stream=True), replies, lambda state: state.payload["contents"]


def _responses_case(
    args: Any, name: Any = READ_TOOL
) -> tuple[Any, list[Any], Callable[[Any], Any]]:
    raw = args if isinstance(args, str) else json.dumps(args)
    call = {"type": "function_call", "id": "f", "call_id": "c", "name": name,
            "arguments": raw}
    text = {"type": "message", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": "好了"}]}
    replies = [{"status": "completed", "output": [call]}, {"status": "completed", "output": [text]}]
    return ResponsesAdapter(stream=True), replies, lambda state: state.kwargs["input"]


@pytest.mark.parametrize("case", [_claude_case, _gemini_case, _responses_case],
                         ids=["claude", "gemini", "responses"])
@pytest.mark.parametrize(("args", "runs"), [
    ([1], 0), (3, 0), (None, 1), ({}, 1), ("", 1), ('{"q": 1}', 1), ('{"q": ', 0),
], ids=["list", "number", "null", "empty", "blank", "text", "half-text"])
async def test_the_other_providers_follow_the_same_rule(monkeypatch, case, args, runs) -> None:
    tool = Recorder(DONE)
    adapter, replies, history = case(args)
    turn = Turn(monkeypatch, executor_with(monkeypatch, {READ_TOOL: tool}), _said())
    script = Scripted(monkeypatch, adapter, replies, history)
    turn.ctx.update(anthropic_client=SimpleNamespace(), base_url="https://api.openai.test/v1",
                    provider="OpenAI")
    model = "claude-sonnet-5-5" if case is _claude_case else "gpt-6-astra"
    request = OpenAIChatRequest(model=model, messages=[{"role": "user", "content": "做"}])
    async with asyncio.timeout(GUARD_S):
        async for _chunk in react_core.run_react_loop(adapter, request, turn.ctx):
            pass
    assert len(tool.calls) == runs
    answered = repr(script.sent[1])
    assert (react_core.UNREADABLE_ARGS_REASON in answered) is (runs == 0)
    if case is _claude_case:  # 官方只收物件：不是物件的不能原樣放回歷史
        (used,) = [m["content"] for m in script.sent[1] if m["role"] == "assistant"]
        assert used[0].input == ({"q": 1} if args == '{"q": 1}' else {})
    if case is _responses_case:
        (asked,) = [i for i in script.sent[1] if i.get("type") == "function_call"]
        kept = args if args == '{"q": 1}' else "{}"
        assert asked == {**replies[0]["output"][0], "arguments": kept}  # 其他欄位照原樣
    if case is _gemini_case:
        assert f"'args': {({'q': 1} if args == '{"q": 1}' else {})}" in answered


@pytest.mark.parametrize("case", [_claude_case, _gemini_case, _responses_case],
                         ids=["claude", "gemini", "responses"])
@pytest.mark.parametrize("name", [None, 5, ["x"]], ids=["null", "number", "list"])
async def test_a_name_that_is_not_text_is_no_name_for_every_provider(case, name) -> None:
    """四家都在建立 ``ToolCall`` 時換成空字串；相容 Chat 那一家由下一則走完整輪."""
    adapter, replies, _history = case({"q": 1}, name)
    state = SimpleNamespace(call_seq=0, call_tag="t", cumulative_text="")
    (call,) = adapter.parse_round(state, replies[0]).tool_calls
    assert call.name == "" and call.args == {"q": 1}


@pytest.mark.parametrize("name", [None, "", "  ", 5, {"a": 1}, ["x"]],
                         ids=["null", "empty", "blank", "number", "object", "list"])
async def test_a_call_without_a_tool_name_is_explained(monkeypatch, name) -> None:
    """說清楚是少了名稱，不說成 Touka 出錯；同一輪別的失敗照樣記進開發者通道."""
    monkeypatch.setattr(dev_channel_failures, "_recent", type(dev_channel_failures._recent)())
    executor = executor_with(monkeypatch, {"execute_command": Recorder(DONE)})
    calls = _calls(("bad", name, '{"q": 1}'), ("other", "execute_command", "[1]"))
    turn = Turn(monkeypatch, executor, calls)
    async with asyncio.timeout(GUARD_S):
        await turn.run()
    body = _refused(turn, "bad", tool_errors.VALIDATION_ERROR)
    assert body["reason"] == react_core.NO_NAME_REASON and "name" in body["message"]
    assert turn.used == {"execute_command"}
    noted = [note.tool for note in dev_channel_failures.recent_for(turn.ctx)]
    assert len(noted) == 2 and noted[1] == "execute_command"


async def test_a_gemini_call_without_a_name_is_explained(monkeypatch) -> None:
    reply = {"candidates": [{"content": {"role": "model", "parts": [
        {"functionCall": {"args": {"q": 1}}}]}, "finishReason": "STOP"}]}
    turn = GeminiAdapter().parse_round(SimpleNamespace(
        call_tag="t", call_seq=0, cumulative_text=""), reply)
    assert [(call.name, call.args) for call in turn.tool_calls] == [("", {"q": 1})]


async def test_a_command_that_is_not_text_is_refused_before_any_review(monkeypatch) -> None:
    """終端類的 ``command`` 是清單、數字、null：審查、審批卡與工具都沒碰到."""
    for command in (["rm", "-rf", "x"], 7, None):
        tool, reviewer = Recorder(DONE), use_reviewer(monkeypatch)
        executor = executor_with(monkeypatch, {"execute_command": tool})
        result, events = await run_tool(executor, "execute_command", {"command": command})
        body = json.loads(result)
        assert (body["error_class"], body["param"]) == (tool_errors.VALIDATION_ERROR, "command")
        assert not tool.calls and reviewer.calls == 0
        (shown,) = [e for e in events if e.get("type") == "tool_result"]
        assert shown["status"] == "error"


def test_every_tool_with_an_action_has_it_checked() -> None:
    """新工具有 ``action`` 卻沒列進政策檔或 ``ACTION_NOT_IN_POLICY``，執行前就不會看它是不是文字."""
    with_action = {
        name for name in PUBLIC_TOOL_CONTRACTS if "action" in native_parameters(name)["properties"]
    }
    with_action |= {
        shim["function"]["name"] for shim in LEGACY_SHIM_SCHEMAS
        if "action" in shim["function"]["parameters"]["properties"]
    }
    with_action |= {
        name for name, tool in tool_registry.items()
        if "action" in inspect.signature(tool).parameters
    }
    assert {"edit_soul", "sns_control", "memory_tools", "git"} <= with_action
    known = {n for n in with_action if permission_service.get_tool_action_param(n) == "action"}
    assert with_action - known - {"local_terminal"} == executor_module.ACTION_NOT_IN_POLICY


@pytest.mark.parametrize(("name", "args"), [
    ("read", {"scope": "personal", "path": "a.txt"}), ("research", {"query": "cats"}),
], ids=["read", "research"])
async def test_a_tool_without_an_action_is_not_judged_by_one(monkeypatch, name, args) -> None:
    """工具本來就沒有 ``action``：模型多寫一個空的，照樣交給工具，不叫它去改一個不存在的欄位."""
    tool = Recorder(DONE)
    executor = executor_with(monkeypatch, {name: tool})
    result, _ = await run_tool(executor, name, {**args, "action": None}, mode="YOLO")
    assert len(tool.calls) == 1, result


@pytest.mark.parametrize("name", ["agent_control", "project_tools", "vault_tools",
                                  "memory_tools", "mission_tools", "git",
                                  "edit_soul", "update_my_soul", "sns_control"])
@pytest.mark.parametrize("action", [["get_status"], {"a": 1}, 7, None],
                         ids=["list", "object", "number", "null"])
@pytest.mark.parametrize("mode", ["Auto", "Manual"])
async def test_an_action_that_is_not_text_is_refused_before_any_review(
    monkeypatch, name, action, mode
) -> None:
    """``action`` 不是文字是模型寫錯：說是哪個欄位，不說成 Touka 出錯；審查、審批卡都沒碰到."""
    tool, reviewer = Recorder(DONE), use_reviewer(monkeypatch)
    executor = executor_with(monkeypatch, {name: tool})
    async with asyncio.timeout(GUARD_S):
        result, events = await run_tool(executor, name, {"action": action}, mode=mode)
    body = json.loads(result)
    assert (body["error_class"], body["param"]) == (tool_errors.VALIDATION_ERROR, "action")
    assert not tool.calls and reviewer.calls == 0 and not approval_service._pending
    (shown,) = [e for e in events if e.get("type") == "tool_result"]
    assert shown["status"] == "error"


async def test_a_list_command_ends_the_turn(monkeypatch) -> None:
    tool = Recorder(DONE)
    use_reviewer(monkeypatch)
    executor = executor_with(monkeypatch, {"execute_command": tool})
    raw = json.dumps({"command": ["ls", "-la"]})
    turn = Turn(monkeypatch, executor, _calls(("c", "execute_command", raw)))
    async with asyncio.timeout(GUARD_S):
        await turn.run()
    _refused(turn, "c", tool_errors.VALIDATION_ERROR)
    assert not tool.calls


# --- 檢查途中出錯 -----------------------------------------------------------


def _raises(*_args: Any, **_kwargs: Any) -> Any:
    raise LEAKY


async def _raises_later(*_args: Any, **_kwargs: Any) -> Any:
    raise LEAKY


@pytest.mark.parametrize("stage", ["usage", "level", "policy", "hook", "preview", "review"])
async def test_an_error_while_checking_never_runs_the_tool(monkeypatch, stage) -> None:
    tool, other = Recorder(DONE), Recorder(DONE)
    executor = executor_with(monkeypatch, {"execute_command": tool, READ_TOOL: other})
    match stage:
        case "usage":
            monkeypatch.setattr(executor_module, "bind_turn_spend", _raises)
        case "level":
            monkeypatch.setattr(executor_module, "policy_level", _raises_later)
        case "policy":
            monkeypatch.setattr(permission_service, "evaluate_policy", _raises)
        case "hook":
            monkeypatch.setattr(executor_module, "run_pre_tool_hooks", _raises_later)
        case "preview":
            monkeypatch.setattr(executor_module.tool_previews, "tool_preview", _raises_later)
        case "review":
            monkeypatch.setattr(
                executor_module, "auto_reviewer", SimpleNamespace(review=_raises_later))
    turn = Turn(monkeypatch, executor, _calls(("c", "execute_command", '{"command": "make x"}')))
    async with asyncio.timeout(GUARD_S):
        await turn.run()

    body = _refused(turn, "c", tool_errors.INTERNAL_ERROR)
    assert body["reason"] == react_core.CALL_FAILED_REASON
    assert not tool.calls and not other.calls
    assert not approval_service._pending
    assert "execute_command" not in turn.used.executed
    assert len(turn.upstream.sent) == 2  # 模型接著回答


@pytest.mark.parametrize("stage", ["handing-over", "failure-hook"])
async def test_an_error_after_the_tool_ran_does_not_run_it_again(monkeypatch, stage) -> None:
    """工具跑完、收尾才出錯：不重跑；模型收到失敗，並被提醒先看現在的狀態."""
    runs: list[int] = []

    async def tool(**_kwargs: Any) -> str:
        runs.append(1)
        if stage == "failure-hook":
            raise LEAKY
        return DONE

    if stage == "handing-over":
        monkeypatch.setattr(executor_module, "take_and_attach", _raises)
    else:
        monkeypatch.setattr(executor_module, "run_post_tool_failure_hooks", _raises_later)
    executor = executor_with(monkeypatch, {READ_TOOL: tool})
    turn = Turn(monkeypatch, executor, _calls(("c", READ_TOOL, '{"q": 1}')))
    async with asyncio.timeout(GUARD_S):
        await turn.run()
    assert runs == [1]
    body = json.loads(turn.answer("c"))
    assert body["error_class"] == tool_errors.INTERNAL_ERROR
    assert body["reason"] == react_core.CALL_FAILED_REASON
    assert "current state" in body["suggestion"]
    assert SECRET not in json.dumps(turn.upstream.sent)
    assert READ_TOOL in turn.used.executed
    assert len(turn.upstream.sent) == 2  # 這一輪繼續


@pytest.mark.parametrize("call_id", ["", None])
@pytest.mark.parametrize("stage", ["unreadable", "policy", "approved"])
async def test_a_call_without_an_id_is_shown_as_failed(monkeypatch, call_id, stage) -> None:
    """有些伺服器不給編號：畫面用補的編號，每張卡都收得到結果；給模型的照原樣."""
    tool = Recorder(DONE)
    executor = executor_with(monkeypatch, {"execute_command": tool})
    raw = "[1]" if stage == "unreadable" else '{"command": "make x"}'
    turn = Turn(monkeypatch, executor, _calls((call_id, "execute_command", raw)))
    if stage == "policy":
        monkeypatch.setattr(permission_service, "evaluate_policy", _raises)
    if stage == "approved":  # 人按了核准之後才出錯：卡片不能一直等
        turn.ctx["auth_level"] = "Manual"
        monkeypatch.setattr(approval_flow, "_approved_verdict", _raises)
    async with asyncio.timeout(GUARD_S):
        running = asyncio.create_task(turn.run())
        if stage == "approved":
            await until(lambda: approval_service._pending)
            exec_id = next(iter(approval_service._pending))
            await approval_service.resolve(exec_id, approved=True, resolver="tester")
        await running
    collector = ToolStepCollector()
    for event in turn.events:
        collector.feed(event)
    (step,) = collector.steps
    assert step["status"] == "error" and step["id"]
    assert not tool.calls and len(turn.upstream.sent) == 2
    (message,) = [m for m in turn.upstream.sent[1]["messages"] if m.get("role") == "tool"]
    assert not message["tool_call_id"]  # 補的編號不送給廠商


# --- 結束記號 ---------------------------------------------------------------


class Fake:
    """假執行器：每個工具名一個函式，收（佇列, 編號）."""

    def __init__(self, **tools: Callable[[Any, str], Any]) -> None:
        self.tools = tools

    async def execute_to_queue(self, name: str, _args: Any, _rid: Any, _ctx: Any, queue: Any,
                               call_id: str | None = None, **_kw: Any) -> str:
        return await self.tools[name](queue, call_id or "")


async def _fine(queue: Any, call_id: str) -> str:
    await asyncio.sleep(0.02)
    await queue.put({"type": "tool_result", "id": call_id, "tool": "fine", "result": DONE,
                     "status": "success"})
    await queue.put(None)
    return DONE


async def test_one_tool_failing_keeps_the_other_result(monkeypatch) -> None:
    executor = Fake(crash=_raises_later, fine=_fine)
    turn = Turn(monkeypatch, executor, _calls(("a", "crash", "{}"), ("b", "fine", "{}")))
    async with asyncio.timeout(GUARD_S):
        await turn.run()
    _refused(turn, "a", tool_errors.INTERNAL_ERROR)
    assert turn.answer("b") == DONE
    assert len(turn.results("b")) == 1


async def test_a_tool_ends_once_however_often_it_says_so(monkeypatch) -> None:
    """先送舊的結束記號再丟例外：不算兩次，另一個還在跑的工具的事件不會漏掉."""

    async def crash_after_ending(queue: Any, _call_id: str) -> str:
        await queue.put(None)
        await queue.put(None)
        raise LEAKY

    turn = Turn(monkeypatch, Fake(crash=crash_after_ending, fine=_fine),
                _calls(("a", "crash", "{}"), ("b", "fine", "{}")))
    async with asyncio.timeout(GUARD_S):
        await turn.run()
    _refused(turn, "a", tool_errors.INTERNAL_ERROR)
    assert len(turn.results("b")) == 1  # 事件有轉給畫面
    assert turn.answer("b") == DONE


async def test_everything_a_tool_queued_is_shown_before_its_end(monkeypatch) -> None:
    async def noisy(queue: Any, call_id: str) -> str:
        for number in range(50):
            await queue.put({"type": "tool_stream", "id": call_id, "chunk": str(number)})
        return DONE  # 完全沒送結束記號

    turn = Turn(monkeypatch, Fake(noisy=noisy), _calls(("a", "noisy", "{}")))
    async with asyncio.timeout(GUARD_S):
        await turn.run()
    chunks = [e["chunk"] for e in turn.events if e.get("type") == "tool_stream"]
    assert chunks == [str(number) for number in range(50)]


async def test_stopping_still_cancels_the_turn(monkeypatch) -> None:
    started, ended = asyncio.Event(), asyncio.Event()

    async def hang(_queue: Any, _call_id: str) -> str:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            ended.set()
        return DONE

    turn = Turn(monkeypatch, Fake(local_terminal=hang), _calls(("a", "local_terminal", "{}")))
    async with asyncio.timeout(GUARD_S):
        running = asyncio.create_task(turn.run())
        await started.wait()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        await ended.wait()  # 綁在這一輪的工具一起收掉
    assert not turn.results("a") and len(turn.upstream.sent) == 1


async def test_a_cancelled_tool_is_not_turned_into_a_result(monkeypatch) -> None:
    async def cancelled(_queue: Any, _call_id: str) -> str:
        raise asyncio.CancelledError

    turn = Turn(monkeypatch, Fake(gone=cancelled), _calls(("a", "gone", "{}")))
    async with asyncio.timeout(GUARD_S):
        with pytest.raises(asyncio.CancelledError):
            await turn.run()
    assert not turn.results("a") and len(turn.upstream.sent) == 1
