"""派它的那一輪等一個跑很久的子代理（ADR-0386）.

走真的 dispatcher、真的 ReAct 迴圈、執行器與派工工具，只有上游與子代理的模型是假的。時間不真的等：
把這一輪的開始時間與最後一次操作往回撥（``forward``）。守住：等 60 分鐘那一輪還在、結果進得到
下一步、中途插的話看得到；停止、失去存取、滿 12 小時、花費到上限、Touka 重開各自會怎樣；憑證活得
夠久。
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

import pytest
from src.adapters.schemas import OpenAIChatRequest
from src.handlers import react_core
from src.handlers.adapters.openai_adapter import OpenAIAdapter
from src.models.advertised_tools import AdvertisedTools
from src.models.context import PipelineContext
from src.services import dispatch_callback_store as store_module
from src.services import dispatcher as dispatcher_mod
from src.services import interjection_queue as queue_module
from src.services import stream_buffer_service as buffer_mod
from src.services import turn_checkpoints
from src.services.dispatch_callback_store import DispatchCallbackStore, get_callback_store
from src.services.hooks.stopping import stop_baseline
from src.services.interjection_queue import interjection_queue
from src.services.rhythm_service import rhythm_service
from src.services.running_commands import TURN_MARK_KEY, running_commands
from src.services.subagent_registry import subagent_registry
from src.services.subagent_slots import subagent_slots
from src.services.turn_spend import TURN_SPEND, TurnSpend
from src.tools import subagent_tools
from src.tools.contracts import MAX_AWAIT_SECONDS
from src.tools.mission_tools import mission_tools
from src.utils.presence import TURN_PRESENCE, TurnPresence
from src.utils.time_utils import get_current_epoch

from tests.proxy.characterization.harness import make_clock
from tests.support.hook_wiring import SOUL, executor_with
from tests.support.session_db import empty_session_db as empty_session_db
from tests.support.subagents import GUARD_S, Children, slots_taken, until
from tests.unit.test_long_turn_presence import forward
from tests.unit.test_long_turn_presence import live as live
from tests.unit.test_turn_checkpoints import (
    OWNER,
    SID,
    kinds_of,
    request,
    restart,
    rows,
    shut_down,
    terminal_of,
    tree,
)
from tests.unit.test_turn_checkpoints import chat as chat

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

HOUR = 3600


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    store_module._reset_callback_store()
    rhythm_service.clear_session(SID)
    yield
    rhythm_service.clear_session(SID)
    rhythm_service.clear_interrupt(SID)
    interjection_queue.clear(SID)
    store_module._reset_callback_store()


@pytest.fixture
def children(monkeypatch: pytest.MonkeyPatch) -> Children:
    return Children(monkeypatch)


class Parent(OpenAIAdapter):
    """主代理的上游：依序回每一步的工具呼叫，做完就回文字；記下每次收到的內容."""

    def __init__(self, *steps: list[tuple[str, dict[str, Any]]]) -> None:
        super().__init__()
        self.steps, self.sent = list(steps), []

    async def send_round(self, state: Any) -> Any:
        self.sent.append(json.dumps(state.payload["messages"], ensure_ascii=False))
        message: dict[str, Any] = {"role": "assistant", "content": "看過了"}
        if self.steps:
            calls = [
                {"id": f"c{len(self.sent)}-{number}", "type": "function",
                 "function": {"name": name, "arguments": json.dumps(args)}}
                for number, (name, args) in enumerate(self.steps.pop(0))
            ]
            message = {"role": "assistant", "content": None, "tool_calls": calls}
        yield {"choices": [{"message": message}],
               "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


async def over(live: Any) -> None:
    """那一輪結束、也存完了."""
    entry = live._streams[SID]
    await until(lambda: entry.status != "active" and entry.task is not None and entry.task.done())


def dispatches(*goals: str, **task: Any) -> list[tuple[str, dict[str, Any]]]:
    return [("dispatch_subagent", {"goal": goal, "task_id": goal, **task}) for goal in goals]


async def run(
    monkeypatch: pytest.MonkeyPatch, parent: Parent, *, board: bool = False, **extra: Any
) -> PipelineContext:
    """人在網頁開的一輪；沒有 ``mission_tools``（``board``）時派工一律等它做完."""
    registry: dict[str, Any] = {
        "dispatch_subagent": subagent_tools.dispatch_subagent,
        "dispatch_subagent_group": subagent_tools.dispatch_subagent_group,
        **({"mission_tools": mission_tools} if board else {}),
    }
    executor = executor_with(monkeypatch, registry)
    ctx = PipelineContext(
        session_id=SID, identity=SOUL, request_id="long", auth_level="YOLO",
        tool_registry=executor.tool_registry, memory_tool_registry={},
        advertised_tools=AdvertisedTools(native=frozenset(registry)),
    )
    ctx.update({
        "resumable_stream": True, "ui_requester": OWNER, "ui_authorized": True,
        "human_principal_id": OWNER.agent_id,
        TURN_PRESENCE: TurnPresence(last_action_at=float(get_current_epoch())),
        TURN_MARK_KEY: running_commands.mark(), **stop_baseline(SID), **extra,
    })

    async def generator(_model: Any, req: Any, *_args: Any, **_kwargs: Any) -> Any:
        return react_core.run_react_loop(parent, req, ctx)

    monkeypatch.setattr(dispatcher_mod, "get_stream_generator", generator)
    monkeypatch.setattr(react_core, "accumulate_token_usage", lambda *_a, **_k: None)
    monkeypatch.setattr(react_core, "log_usage_audit", lambda *_a, **_k: None)
    await dispatcher_mod.dispatch_request("test-model", await request(), OWNER, "long", 0.0, ctx)
    return ctx


# --- 等 60 分鐘 ---


@pytest.mark.parametrize("tool", ["dispatch_subagent", "dispatch_subagent_group"])
async def test_the_turn_outlives_the_child_and_reads_its_result(
    live: Any, monkeypatch: pytest.MonkeyPatch, children: Children, tool: str
) -> None:
    args = {"goal": "看圖"} if tool == "dispatch_subagent" else {"subtasks": [{"goal": "看圖"}]}
    parent = Parent([(tool, args)])
    await run(monkeypatch, parent)
    await until(lambda: children.started == ["看圖"])
    stream_id, seen = live.get_state(SID)["stream_id"], []

    async def watch() -> None:
        async for chunk in live.subscribe(SID, keepalive_seconds=0.02, stream_id=stream_id):
            seen.append(chunk)

    watcher = asyncio.create_task(watch())
    for _ in range(4):  # 前後兩小時：一批八個、每個都跑滿也撐得住
        forward(live, 30 * 60)
        assert live.get_state(SID)["status"] == "active"  # 每次查都會先清掃
        seen.clear()
        await until(lambda: ": heartbeat\n\n" in seen)  # 網頁那一端不會因為沒動靜斷線
    assert len(parent.sent) == 1
    children.release()
    await over(live)
    await asyncio.wait_for(watcher, GUARD_S)
    assert len(parent.sent) == 2 and "看圖 看了一半，結論：沒問題。" in parent.sent[1]
    node = (await tree())["messages"]["assistant"]
    assert node["content"] == "看過了" and node["steps"][0]["status"] == "success"


async def test_what_you_say_while_it_runs_is_read_right_after(
    live: Any, monkeypatch: pytest.MonkeyPatch, children: Children
) -> None:
    """插話以前排 10 分鐘就不再交給模型；等子代理一小時的話，要到整輪結束靈魂才知道你說過."""
    clock = make_clock()
    monkeypatch.setattr(queue_module, "get_current_epoch", lambda: clock["now"])
    parent = Parent(dispatches("看圖"))
    await run(monkeypatch, parent)
    await until(lambda: children.started == ["看圖"])
    stream_id = live.get_state(SID)["stream_id"]
    interjection_queue.enqueue(SID, stream_id, "先改左手")
    clock["now"] += 2 * HOUR
    children.release()
    await over(live)
    assert len(parent.sent) == 2 and "先改左手" in parent.sent[1]
    assert "interjection_delivered" in kinds_of(live)


def test_what_you_say_lives_as_long_as_the_turn() -> None:
    assert queue_module.INTERJECTION_TTL_SECONDS >= buffer_mod.STREAM_ACTIVE_MAX_SECONDS


async def test_ten_calls_in_one_reply_run_eight_and_queue_two(
    live: Any, monkeypatch: pytest.MonkeyPatch, children: Children
) -> None:
    """真的迴圈同時開十個工具呼叫."""
    parent = Parent(dispatches(*(f"g{number}" for number in range(10))))
    await run(monkeypatch, parent)
    await until(lambda: len(children.started) == 8)
    await asyncio.sleep(0.03)
    assert len(children.started) == 8
    assert [entry.waiting for entry in subagent_registry.running()].count(True) == 2
    children.release()
    await over(live)
    assert len(children.started) == 10
    assert all(f"g{number} 看了一半，結論" in parent.sent[1] for number in range(10))


# --- 那一輪提早結束 ---


async def _sync_background_and_queued(
    live: Any, monkeypatch: pytest.MonkeyPatch, children: Children, **extra: Any
) -> str:
    """先派一個背景的，再派兩個等做完的（全系統只剩兩個名額：第三個在排隊）；回背景那個的憑證."""
    group = [("dispatch_subagent_group", {"subtasks": [{"goal": "同步"}, {"goal": "排隊"}]})]
    parent = Parent(dispatches("背景", read_only=True), group)
    await run(monkeypatch, parent, board=True, **extra)
    await until(lambda: [e.waiting for e in subagent_registry.running()].count(True) == 1)
    await until(lambda: len(children.started) == 2 and "背景" in children.started)
    (token,) = get_callback_store()._pending
    return token


@pytest.mark.parametrize("how", ["stop", "signed_out"])
async def test_a_stop_or_lost_access_takes_every_child_down(
    live: Any, monkeypatch: pytest.MonkeyPatch, children: Children, how: str
) -> None:
    async with slots_taken(14):
        token = await _sync_background_and_queued(live, monkeypatch, children)
        if how == "stop":  # 停止端點做的兩件事
            rhythm_service.interrupt_session(SID)
            await live.cancel(SID)
        else:
            live.end_turns_soon({f"user:{OWNER.agent_id}"})
        await over(live)
        await until(lambda: not subagent_registry.running())
        result = await get_callback_store().wait_for_result(token, timeout=GUARD_S)
        assert result["status"] == "CANCELLED"
        assert len(subagent_slots._tickets) == 14
    assert len(children.started) == 2


async def test_twelve_hours_ends_the_waiting_ones_and_leaves_the_background_one(
    live: Any, monkeypatch: pytest.MonkeyPatch, children: Children
) -> None:
    async with slots_taken(14):
        token = await _sync_background_and_queued(live, monkeypatch, children)
        forward(live, 12 * HOUR + 1)
        live.get_state(SID)
        await over(live)
        await until(lambda: len(subagent_registry.running()) == 1)
        assert len(subagent_slots._tickets) == 15
        assert terminal_of(live)["generation"] == "error"
        children.release()
        result = await get_callback_store().wait_for_result(token, timeout=GUARD_S)
    assert result["status"] == "DONE"


async def test_the_waiting_step_is_kept_when_touka_restarts(
    live: Any, monkeypatch: pytest.MonkeyPatch, children: Children
) -> None:
    await run(monkeypatch, Parent(dispatches("看圖")))
    await until(lambda: children.started == ["看圖"])
    (row,) = await rows()  # 派工那一步在開始時就存了；等的時候沒有新內容，不用再寫
    (step,) = json.loads(row["node_fields"])["steps"]
    assert step["tool"] == "dispatch_subagent" and step["status"] == "running"
    await shut_down()
    assert subagent_slots._tickets == [] and subagent_registry.running() == []
    restart(monkeypatch)
    await turn_checkpoints.merge_interrupted_turns()
    node = (await tree())["messages"]["assistant"]
    assert node["interrupted"] is True and node["steps"][0]["resultUnknown"] is True


# --- 花費 ---


async def test_a_queued_child_of_a_turn_over_its_cap_sends_nothing(
    live: Any, monkeypatch: pytest.MonkeyPatch, children: Children
) -> None:
    """排隊時那一輪花到上限：輪到它時第一步就不送出，交回說明是哪一輪；名額照放."""
    ledger = TurnSpend(5.0)
    upstream = Parent()

    async def real_loop(_m: Any, _req: Any, _who: Any, _rid: Any, _t0: Any, ctx: Any) -> Any:
        assert ctx[TURN_SPEND] is ledger  # 和派它的那一輪同一本帳
        req = OpenAIChatRequest(model="test-model", messages=[{"role": "user", "content": "g"}])
        return react_core.run_react_loop(upstream, req, ctx)

    monkeypatch.setattr(subagent_tools, "get_stream_generator", real_loop)
    parent = Parent(dispatches("看圖"))
    async with slots_taken(16) as others:
        await run(monkeypatch, parent, **{TURN_SPEND: ledger})
        await until(lambda: [e.waiting for e in subagent_registry.running()] == [True])
        ledger.spent_usd = 5.01
        await others.aclose()
        await over(live)
    assert upstream.sent == []
    assert subagent_slots._tickets == []
    stored = (await tree())["messages"]["assistant"]["steps"][0]
    assert "派它的那一輪花費到了上限" in json.dumps(stored, ensure_ascii=False)


# --- 憑證與等結果 ---


@pytest.fixture
def minutes(monkeypatch: pytest.MonkeyPatch) -> Callable[[float], None]:
    """站內憑證看的單調時鐘；往前推幾分鐘."""
    clock = {"ms": 1_000.0}
    monkeypatch.setattr(store_module, "get_monotonic_ms", lambda: clock["ms"])

    def forward_minutes(count: float) -> None:
        clock["ms"] += count * 60_000

    return forward_minutes


async def test_a_token_outlives_a_long_child_and_its_queue(
    minutes: Callable[[float], None],
) -> None:
    store = DispatchCallbackStore()
    store.register("long", in_process=True)
    minutes(11 * 60)  # 排隊加上跑：還沒交回之前跟著那一輪的上限
    assert (await store.wait_for_result("long", timeout=0.001))["status"] == "TIMEOUT"
    store.deliver_result("long", {"status": "DONE"})
    minutes(29)
    assert (await store.wait_for_result("long", timeout=0.001))["status"] == "DONE"


async def test_a_token_is_cleared_half_an_hour_after_the_result(
    minutes: Callable[[float], None],
) -> None:
    store = DispatchCallbackStore()
    for token in ("delivered", "waiting"):
        store.register(token, in_process=True)
    store.register("outside")
    minutes(90)
    store.deliver_result("delivered", {"status": "DONE"})
    minutes(31)
    assert (await store.wait_for_result("delivered", timeout=0.001))["status"] == "UNKNOWN_TOKEN"
    assert store.is_registered("waiting")
    minutes(12 * 60)
    store.register("later", in_process=True)
    assert not store.is_registered("waiting") and store.is_registered("outside")


def test_an_undelivered_token_lives_at_least_as_long_as_a_turn() -> None:
    limit = store_module.IN_PROCESS_TOKEN_LIFETIME_SECONDS
    assert limit >= buffer_mod.STREAM_ACTIVE_MAX_SECONDS


async def _await_result(token: str, ctx: Any, timeout: float = MAX_AWAIT_SECONDS) -> str:  # noqa: ASYNC109
    return await mission_tools(
        action="await_dispatch_result", callback_token=token, identity=SOUL, _ctx=ctx,
        timeout=timeout,
    )


async def test_waiting_for_a_child_comes_back_when_you_say_something(
    live: Any, monkeypatch: pytest.MonkeyPatch, children: Children, caplog: pytest.LogCaptureFixture
) -> None:
    parent = Parent(
        dispatches("看圖", read_only=True),
        [("dispatch_subagent_group", {"subtasks": [{"goal": "別的"}]})],
    )
    ctx = await run(monkeypatch, parent, board=True)
    await until(lambda: "看圖" in children.started)
    (token, *_rest) = get_callback_store()._pending
    wait = asyncio.create_task(_await_result(token, ctx))
    await asyncio.sleep(0.05)
    assert not wait.done()
    stream_id = live.get_state(SID)["stream_id"]
    interjection_queue.enqueue(SID, stream_id, "等一下")
    said = await asyncio.wait_for(wait, GUARD_S)
    assert "插話" in said and "還在跑" in said and "同一個憑證" in said
    assert "看圖" in children.started and subagent_registry.running()
    assert not any(r.levelname == "WARNING" and "timed out" in r.message for r in caplog.records)
    interjection_queue.clear(SID)
    children.release()
    assert "結論：沒問題" in await _await_result(token, ctx)
    await over(live)


async def test_an_outside_token_is_never_waited_for_in_pieces(
    live: Any, monkeypatch: pytest.MonkeyPatch, children: Children
) -> None:
    """外部派工的憑證一逾時就作廢：分段等會在第一段弄丟它，所以插話也不提早回來."""
    ctx = await run(monkeypatch, Parent(dispatches("看圖")))
    await until(lambda: children.started == ["看圖"])
    interjection_queue.enqueue(SID, live.get_state(SID)["stream_id"], "等一下")
    store = get_callback_store()
    store.register("outside")
    waits: list[float] = []
    real = store.wait_for_result

    async def wait_for_result(token: str, timeout: float = 300.0) -> dict[str, Any]:  # noqa: ASYNC109
        waits.append(timeout)
        return await real(token, timeout=timeout)

    monkeypatch.setattr(store, "wait_for_result", wait_for_result)
    task = asyncio.create_task(_await_result("outside", ctx))
    await asyncio.sleep(0.7)
    assert not task.done() and waits == [MAX_AWAIT_SECONDS]
    store.deliver_result("outside", {"status": "DONE", "task_id": "x", "result_summary": "外面的"})
    assert "外面的" in await asyncio.wait_for(task, GUARD_S)
    children.release()
    await over(live)
