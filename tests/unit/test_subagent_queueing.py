"""子代理的時限、排隊與提早停下（ADR-0391）.

- 三條派工路（背景、等它做完、一批）和每一種來源（網頁、心跳、社群、群聊成員、沒有對話）占同一份
  名額；排隊不算時限、不叫模型、不發 hook，按停止就取消。
- 有人在場的那一輪派的最長 60 分鐘，其他 10 分鐘；靈魂只能要更短。
- 開那一輪的人失去存取、對話刪了、靈魂被重置：背景與排隊中的也停，別人的不動。

全部離線：模型、組裝與 hook 都是假的（``tests/support/subagents.py``）。
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, Mock

import pytest
from src.core.exceptions import ToukaException
from src.models.advertised_tools import AdvertisedTools
from src.models.identity import AgentIdentity
from src.routers import ui_sessions
from src.services import continuity_service, destructive_ops
from src.services.dispatch_callback_store import _reset_callback_store, get_callback_store
from src.services.rhythm_service import rhythm_service
from src.services.running_commands import running_commands, soul_scope, user_scope
from src.services.subagent_registry import subagent_registry
from src.services.subagent_slots import subagent_slots
from src.services.turn_spend import TURN_SPEND, TurnSpend
from src.tools import subagent_tools as st
from src.tools.builtin.schemas import DISPATCH_SUBAGENT_GROUP_SCHEMA, DISPATCH_SUBAGENT_SCHEMA
from src.tools.contracts import (
    SUBAGENT_TIMEOUT_SECONDS,
    UNATTENDED_SUBAGENT_TIMEOUT_SECONDS,
    validate_native_arguments,
)
from src.tools.mission_tools import mission_tools
from src.utils.away_permit import AWAY_PERMIT
from src.utils.presence import TURN_PRESENCE, TURN_STREAM_ID, TurnPresence
from src.utils.time_utils import get_current_epoch

from tests.support.subagents import (
    GUARD_S,
    PERSON,
    SOUL,
    Children,
    background_ctx,
    chat_ctx,
    slots_taken,
    until,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

SID = "s-queue"
OTHER_SOUL = AgentIdentity.for_role("Nagi", "Owner")

SOURCES: dict[str, Callable[[], dict[str, Any]]] = {
    "chat": lambda: chat_ctx(SID),
    "heartbeat": lambda: background_ctx(SID, heartbeat_run=True, enable_autonomy=True),
    "sns": lambda: background_ctx(SID),
    "group_member": lambda: chat_ctx(SID, identity=OTHER_SOUL, is_toukasoul=False),
    "no_conversation": lambda: background_ctx(None),
}


@pytest.fixture(autouse=True)
def _fresh_tokens() -> Iterator[None]:
    _reset_callback_store()
    yield
    _reset_callback_store()


@pytest.fixture
def children(monkeypatch: pytest.MonkeyPatch) -> Children:
    return Children(monkeypatch)


@pytest.fixture
def clocks(monkeypatch: pytest.MonkeyPatch) -> dict[float | None, asyncio.Timeout]:
    """``asyncio.timeout`` 照真的跑，另外記下開過哪幾個時限（秒數 → 最後一個）."""
    opened: dict[float | None, asyncio.Timeout] = {}
    real = asyncio.timeout

    def timeout(delay: float | None) -> asyncio.Timeout:
        opened[delay] = real(delay)
        return opened[delay]

    monkeypatch.setattr(st.asyncio, "timeout", timeout)
    return opened


def waiting() -> list[bool]:
    """登記表裡每一個子代理是不是在排隊（早派的在前）."""
    return [entry.waiting for entry in subagent_registry.running()]


async def background(ctx: dict[str, Any], goal: str = "g", **kwargs: Any) -> str:
    """背景派一個只能看的；回憑證."""
    reply = json.loads(
        await st.dispatch_subagent(
            goal=goal,
            identity=kwargs.pop("soul", SOUL),
            _ctx=ctx,
            _call_id="step",
            read_only=True,
            **kwargs,
        )
    )
    return reply["callback_token"]


async def result_of(token: str) -> dict[str, Any]:
    return await get_callback_store().wait_for_result(token, timeout=GUARD_S)


def dispatch(route: str, ctx: dict[str, Any], **task: Any) -> asyncio.Task[list[dict[str, Any]]]:
    """照三條路之一派一個，回它（們）交回的結果."""

    async def run() -> list[dict[str, Any]]:
        if route == "background":
            return [await result_of(await background(ctx, **task))]
        if route == "sync":  # 這一輪沒有 mission_tools：等它做完
            ctx["advertised_tools"] = AdvertisedTools(native=frozenset({"dispatch_subagent"}))
            reply = await st.dispatch_subagent(
                goal="g", identity=SOUL, _ctx=ctx, _call_id="step", **task
            )
            return [json.loads(reply)["result"]]
        reply = await st.dispatch_subagent_group(
            subtasks=[{"goal": "g", **task}], identity=SOUL, _ctx=ctx, _call_id="step"
        )
        return json.loads(reply)["results"]

    return asyncio.create_task(run())


ROUTES = ["background", "sync", "group"]


# --- 每一種來源、每一條路都占同一份名額 ---


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("source", SOURCES)
async def test_every_route_and_source_waits_for_a_slot(
    children: Children, monkeypatch: pytest.MonkeyPatch, route: str, source: str
) -> None:
    clock = {"now": 1_000}
    monkeypatch.setattr(st, "get_current_epoch", lambda: clock["now"])
    async with slots_taken(16) as others:
        task = dispatch(route, SOURCES[source]())
        await until(lambda: waiting() == [True])
        await asyncio.sleep(0.03)
        assert (children.started, children.assembled) == ([], [])
        clock["now"] += 40 * 60
        await others.aclose()
        await until(lambda: children.started == ["g"])
        (entry,) = subagent_registry.running()
        # 從輪到那一刻起算：「已經跑了幾分鐘」不含排隊
        assert entry.waiting is False and entry.started_at == clock["now"]
    children.release()
    (result,) = await asyncio.wait_for(task, GUARD_S)
    assert result["status"] == "DONE"
    assert subagent_registry.running() == [] and not subagent_slots._tickets


async def test_ten_dispatched_at_once_run_eight_and_queue_two(children: Children) -> None:
    """同一則回覆的十個工具呼叫各開一個 task、同時搶名額；十個的回覆都一樣，沒有一個寫錯."""
    ctx = chat_ctx(SID)
    calls = [
        asyncio.create_task(
            st.dispatch_subagent(
                goal=f"g{n}", task_id="same", identity=SOUL, _ctx=ctx, read_only=True
            )
        )
        for n in range(10)
    ]
    replies = [json.loads(reply) for reply in await asyncio.gather(*calls)]
    await until(lambda: len(children.started) == 8)
    await asyncio.sleep(0.03)
    assert waiting() == [False] * 8 + [True] * 2 and len(children.started) == 8
    messages = {reply["message"] for reply in replies}
    assert len(messages) == 1
    (message,) = messages
    assert all(word in message for word in ("8", "16", "排隊", "不用重派"))
    assert "執行中" not in message
    children.release(children.started[0])
    await until(lambda: len(children.started) == 9)
    children.release()
    results = [await result_of(reply["callback_token"]) for reply in replies]
    assert [result["status"] for result in results] == ["DONE"] * 10


async def test_three_conversations_share_the_sixteen(children: Children) -> None:
    for name in ("a", "b", "c"):
        ctx = chat_ctx(f"s-{name}")
        for number in range(8):
            await background(ctx, f"{name}{number}")
    await until(lambda: len(children.started) == 16)
    await asyncio.sleep(0.03)
    assert len(children.started) == 16 and waiting().count(True) == 8
    children.release()
    await until(lambda: not subagent_registry.running())
    assert len(children.started) == 24


async def test_it_spends_from_the_pulse_that_sent_it(children: Children) -> None:
    """心跳每個脈衝換一本新的帳：排隊到下一個脈衝才輪到，照樣記在派它的那一本（ADR-0372）."""
    beat = SOURCES["heartbeat"]()
    first = beat[TURN_SPEND] = TurnSpend(1.0)
    async with slots_taken(16) as others:
        token = await background(beat)
        await until(lambda: waiting() == [True])
        beat[TURN_SPEND] = TurnSpend(1.0)  # 下一個脈衝
        await others.aclose()
        await until(lambda: children.contexts)
    assert children.contexts[0][TURN_SPEND] is first
    children.release()
    await result_of(token)


async def test_with_a_free_slot_it_is_never_listed_as_waiting(
    children: Children, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool] = []
    real = st._note_origin

    def note(*args: Any, **kwargs: Any) -> None:
        seen.extend(waiting())
        real(*args, **kwargs)

    monkeypatch.setattr(st, "_note_origin", note)
    children.release()
    task = dispatch("sync", chat_ctx(SID))
    while not task.done():
        await asyncio.sleep(0)
        seen.extend(waiting())
    assert seen and True not in seen


async def test_an_incognito_id_borrowed_from_someone_else_takes_none_of_their_slots(
    children: Children,
) -> None:
    """無痕的對話編號是請求自己帶的：別人帶同一個編號，占不掉你那段對話的 8 個."""
    stranger = AgentIdentity.for_role("person-2", "normal", is_human=True)
    for number in range(8):
        await background(chat_ctx(SID, stranger, incognito=True), f"theirs{number}")
    await until(lambda: len(children.started) == 8)
    await background(chat_ctx(SID, incognito=True), "mine")
    await background(chat_ctx(SID), "saved")
    await until(lambda: {"mine", "saved"} <= set(children.started))
    await background(chat_ctx(SID, stranger, incognito=True), "ninth")
    await asyncio.sleep(0.03)
    assert "ninth" not in children.started
    children.release()
    await until(lambda: not subagent_registry.running())


async def test_without_a_conversation_each_soul_has_its_own_eight(children: Children) -> None:
    for soul in (SOUL, OTHER_SOUL):
        for number in range(9):
            await background(background_ctx(None), f"{soul.agent_id}{number}", soul=soul)
    await until(lambda: len(children.started) == 16)
    await asyncio.sleep(0.03)
    assert sorted(children.started) == sorted(
        f"{soul.agent_id}{number}" for soul in (SOUL, OTHER_SOUL) for number in range(8)
    )
    children.release()
    await until(lambda: not subagent_registry.running())


# --- 排隊的時候 ---


async def test_queueing_does_not_use_up_the_time_limit(
    children: Children, monkeypatch: pytest.MonkeyPatch,
    clocks: dict[float | None, asyncio.Timeout],
) -> None:
    clock = {"now": 1_000}
    monkeypatch.setattr(st, "get_current_epoch", lambda: clock["now"])
    children.release()
    async with slots_taken(16) as others:
        task = dispatch("sync", chat_ctx(SID))
        await until(lambda: waiting() == [True])
        await asyncio.sleep(0.03)
        assert 3600.0 not in clocks  # 排隊時還沒開始計時
        clock["now"] += 40 * 60
        await others.aclose()
    (result,) = await asyncio.wait_for(task, GUARD_S)
    assert result["status"] == "DONE" and 3600.0 in clocks  # 輪到之後照樣是整整 60 分鐘


@pytest.mark.parametrize("route", ROUTES)
async def test_a_stop_while_queueing_cancels_without_starting(
    children: Children, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    origin = Mock()
    monkeypatch.setattr(st, "_note_origin", origin)
    async with slots_taken(16):
        task = dispatch(route, chat_ctx(SID))
        await until(lambda: waiting() == [True])
        rhythm_service.interrupt_session(SID)
        (result,) = await asyncio.wait_for(task, GUARD_S)
        assert len(subagent_slots._tickets) == 16
    assert result["status"] == "CANCELLED"
    assert (children.started, children.assembled, children.stops) == ([], [], 0)
    origin.assert_not_called()


@pytest.mark.parametrize("source", ["heartbeat", "sns", "no_conversation"])
async def test_without_anyone_present_the_queue_has_an_end(
    children: Children, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    source: str,
) -> None:
    monkeypatch.setattr(st, "UNATTENDED_QUEUE_SECONDS", 0.05)
    async with slots_taken(16):
        with caplog.at_level(logging.INFO, logger=st.logger.name):
            (result,) = await asyncio.wait_for(dispatch("sync", SOURCES[source]()), GUARD_S)
    assert result["status"] == "FAILED"
    assert "排" in result["result_summary"] and "沒有開始" in result["result_summary"]
    assert "逾時" not in result["result_summary"]  # 不是跑滿時限
    assert children.stops == 0
    assert not any(record.exc_info for record in caplog.records)


async def test_with_someone_present_the_queue_has_no_end(
    children: Children, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(st, "UNATTENDED_QUEUE_SECONDS", 0.02)
    children.release()
    async with slots_taken(16) as others:
        task = dispatch("sync", chat_ctx(SID))
        await asyncio.sleep(0.1)
        assert not task.done()
        await others.aclose()
    assert (await asyncio.wait_for(task, GUARD_S))[0]["status"] == "DONE"


# --- 每一條結束的路都放名額 ---


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize(
    ("ending", "status"),
    [("done", "DONE"), ("stopped", "CANCELLED"), ("timeout", "FAILED"), ("crash", "FAILED"),
     ("origin", "FAILED")],
)
async def test_every_ending_gives_the_slot_to_the_next(
    children: Children, monkeypatch: pytest.MonkeyPatch, route: str, ending: str, status: str
) -> None:
    if ending == "timeout":
        monkeypatch.setattr(st, "_SUB_TIMEOUT_SECONDS", 0.05)
    elif ending == "crash":
        monkeypatch.setattr(st, "get_stream_generator", AsyncMock(side_effect=OSError))
    elif ending == "origin":  # 名額拿到了、還沒開始計時就出錯
        monkeypatch.setattr(st, "_note_origin", Mock(side_effect=OSError))
    async with slots_taken(15):
        task = dispatch(route, chat_ctx(SID))
        if ending in ("done", "stopped"):
            await until(lambda: children.started == ["g"])
            children.release() if ending == "done" else rhythm_service.interrupt_session(SID)
        (result,) = await asyncio.wait_for(task, GUARD_S)
        assert result["status"] == status
        assert len(subagent_slots._tickets) == 15 and subagent_registry.running() == []


async def test_a_cancelled_background_task_gives_the_slot_back(children: Children) -> None:
    """Touka 正常重開：在跑的與排隊的都交回「已取消」，名額清空."""
    async with slots_taken(15):
        running = await background(chat_ctx(SID), "running")
        queued = await background(chat_ctx(SID), "queued")
        await until(lambda: children.started == ["running"] and waiting() == [False, True])
        for task in asyncio.all_tasks():
            if task.get_name().startswith("subagent:"):
                task.cancel()
        for token in (running, queued):
            result = await result_of(token)
            assert result["status"] == "CANCELLED" and "重啟" in result["result_summary"]
        assert len(subagent_slots._tickets) == 15
    assert children.started == ["running"]


# --- 時限 ---


def test_the_limits_the_owner_approved() -> None:
    assert (SUBAGENT_TIMEOUT_SECONDS, UNATTENDED_SUBAGENT_TIMEOUT_SECONDS) == (3600.0, 600.0)


def _left(**extra: Any) -> dict[str, Any]:
    return chat_ctx(SID, **{TURN_PRESENCE: TurnPresence(last_action_at=0.0, left=True)}, **extra)


@pytest.mark.parametrize(
    ("ctx", "asked", "minutes"),
    [
        (chat_ctx(SID), None, 60),
        (chat_ctx(SID, incognito=True), None, 60),
        (chat_ctx(SID, identity=OTHER_SOUL, is_toukasoul=False), None, 60),
        (_left(), None, 60),  # 按了「我先離開」之後才派的
        (chat_ctx(SID, heartbeat_run=True), None, 10),
        (background_ctx(SID, heartbeat_run=True, enable_autonomy=True), None, 10),
        (background_ctx(SID), None, 10),  # 社群
        ({**chat_ctx(SID), TURN_STREAM_ID: None}, None, 10),  # 沒有串流緩衝的直接呼叫
        ({}, None, 10),
        (chat_ctx(SID), 5, 5),
        (chat_ctx(SID), 60, 60),
        (background_ctx(SID, heartbeat_run=True), 5, 5),
        (background_ctx(SID, heartbeat_run=True), 45, 10),  # 只能更短
    ],
)
def test_how_long_a_subagent_may_run(ctx: dict[str, Any], asked: int | None, minutes: int) -> None:
    assert st._time_limit(ctx, asked) == minutes * 60


async def test_a_child_dispatched_after_leaving_answers_to_the_same_rules(
    children: Children,
) -> None:
    """按了「我先離開」才派的也是 60 分鐘；離開許可照舊不給它，花費同一本帳，停止鈕照樣管得到."""
    ledger = TurnSpend(5.0)
    task = dispatch("sync", {**_left(), TURN_SPEND: ledger, AWAY_PERMIT: object()})
    await until(lambda: children.started == ["g"])
    (child,) = children.contexts
    assert child[AWAY_PERMIT] is None and child["subagent_run"] is True
    assert child[TURN_SPEND] is ledger
    assert children.assembled[0]["limit"] == 3600.0
    rhythm_service.interrupt_session(SID)
    assert (await asyncio.wait_for(task, GUARD_S))[0]["status"] == "CANCELLED"


@pytest.mark.parametrize("route", ROUTES)
async def test_the_asked_limit_reaches_the_clock_and_the_child(
    children: Children, clocks: dict[float | None, asyncio.Timeout], route: str
) -> None:
    children.release()
    await dispatch(route, chat_ctx(SID), time_limit_minutes=7)
    assert 420.0 in clocks and 3600.0 not in clocks
    assert children.assembled[0]["limit"] == 420.0


@pytest.mark.parametrize("asked", [0, -1, 61, True, "5", 5.5])
async def test_a_bad_limit_is_refused_the_same_way_everywhere(
    children: Children, asked: Any
) -> None:
    children.release()  # 誤收的話會馬上做完，下面的斷言才看得到
    single = await st.dispatch_subagent(
        goal="g", identity=SOUL, _ctx=chat_ctx(SID), time_limit_minutes=asked
    )
    subtasks = [{"goal": "fine"}, {"goal": "g", "time_limit_minutes": asked}]
    group = await st.dispatch_subagent_group(subtasks, identity=SOUL, _ctx=chat_ctx(SID))
    _arguments, contract = validate_native_arguments(
        "dispatch_subagent_group", {"subtasks": subtasks}
    )
    for reply in (single, group, contract):
        assert reply is not None and json.loads(reply)["error_class"] == "validation_error"
    assert json.loads(single)["param"] == "time_limit_minutes"
    assert children.started == [] and subagent_registry.running() == []


@pytest.mark.parametrize("asked", [None, 1, 60])
def test_a_good_limit_passes_the_contract(asked: int | None) -> None:
    subtask = {"goal": "g"} if asked is None else {"goal": "g", "time_limit_minutes": asked}
    arguments = {"subtasks": [subtask]}
    _arguments, error = validate_native_arguments("dispatch_subagent_group", arguments)
    assert error is None and st._bad_time_limit(asked) is None


async def test_a_timeout_says_how_long_this_one_had(
    children: Children, clocks: dict[float | None, asyncio.Timeout]
) -> None:
    task = dispatch("sync", chat_ctx(SID), time_limit_minutes=7)
    await until(lambda: children.started == ["g"])
    clocks[420.0].reschedule(0.0)  # 開始之後時限才到
    (result,) = await asyncio.wait_for(task, GUARD_S)
    assert result["status"] == "FAILED"
    assert "逾時" in result["result_summary"] and "7 分鐘" in result["result_summary"]
    assert "看了一半" in result["result_summary"]  # 已做到的部分照樣交回


def test_the_child_is_told_its_own_limit() -> None:
    assert "約 60 分鐘" in st._dispatch_situation(chat_ctx(SID), "P")
    assert "約 10 分鐘" in st._dispatch_situation(background_ctx(SID, heartbeat_run=True), "P")
    assert "約 7 分鐘" in st._dispatch_situation(chat_ctx(SID), "P", 420.0)


def test_the_instructions_say_whose_turns_get_ten_minutes() -> None:
    """看誰開的，不看人還在不在：離開之後派的還是 60 分鐘，不能說成 10."""
    single = DISPATCH_SUBAGENT_SCHEMA["function"]
    text = single["description"]
    assert "最長跑 60 分鐘（心跳、社群平台" in text and "使用者中途離開不影響" in text
    assert "最多排 10 分鐘" in text and "沒有開始" in text
    group = DISPATCH_SUBAGENT_GROUP_SCHEMA["function"]["parameters"]
    for parameters in (single["parameters"], group["properties"]["subtasks"]["items"]):
        asked = parameters["properties"]["time_limit_minutes"]["description"]
        assert "心跳、社群平台" in asked and "給更大也只跑 10 分鐘" in asked


@pytest.mark.parametrize(
    ("source", "asked", "minutes", "queue_ends"),
    [("chat", None, 60, False), ("chat", 7, 7, False), ("heartbeat", 45, 10, True),
     ("sns", None, 10, True)],
)
async def test_the_reply_says_how_long_this_one_really_gets(
    children: Children, source: str, asked: int | None, minutes: int, queue_ends: bool
) -> None:
    children.release()
    reply = json.loads(
        await st.dispatch_subagent(
            goal="g", identity=SOUL, _ctx=SOURCES[source](), read_only=True,
            time_limit_minutes=asked,
        )
    )
    assert f"最長跑 {minutes} 分鐘" in reply["message"]
    assert ("最多排 10 分鐘" in reply["message"]) is queue_ends
    assert (await result_of(reply["callback_token"]))["status"] == "DONE"


async def test_the_child_reads_its_own_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """真的組裝：要 5 分鐘的不能寫成 60，不然來不及收尾."""
    pipeline = SimpleNamespace(execute=AsyncMock())
    monkeypatch.setattr("src.services.proxy_service.pipeline", pipeline)
    request = await st._assemble_subagent_request(
        goal="g", sub_identity=AgentIdentity.for_role("__subagent_x__", "Subagent"),
        base_ctx=chat_ctx(SID), model="fake-brain", limit=300.0,
    )
    prompt = str(request.messages)
    assert "時限約 5 分鐘" in prompt and "60 分鐘" not in prompt


# --- 失去存取、刪對話、重置靈魂 ---


async def _one_running_one_queued(children: Children, ctx: dict[str, Any]) -> tuple[str, str]:
    """第 15 個名額給 ``running``、``queued`` 在後面排（呼叫端先占 15 個）."""
    running = await background(ctx, "running")
    await until(lambda: "running" in children.started)
    queued = await background(ctx, "queued")
    await until(lambda: waiting() == [False, True])
    return running, queued


@pytest.mark.parametrize("session_id", [SID, None])
async def test_losing_access_stops_background_children_after_the_turn_ended(
    children: Children, session_id: str | None
) -> None:
    """那一輪已經結束：沒有人叫停那段對話，只看得到失去存取的紀錄."""
    ctx = chat_ctx(SID)
    if session_id is None:
        ctx.pop("session_id")
    async with slots_taken(14):
        stranger = AgentIdentity.for_role("person-2", "normal", is_human=True)
        theirs = await background(chat_ctx("s-other", stranger, identity=OTHER_SOUL), "theirs")
        await until(lambda: "theirs" in children.started)
        running = await background(ctx, "running")
        queued = await background(ctx, "queued")
        await until(lambda: waiting() == [False, False, True])
        running_commands.call_off({user_scope(PERSON.agent_id)})
        for token in (running, queued):
            assert (await result_of(token))["status"] == "CANCELLED"
        assert waiting() == [False]  # 別人派的照跑
        children.release()
        assert (await result_of(theirs))["status"] == "DONE"
    assert "queued" not in children.started


async def test_a_soul_that_changes_hands_stops_its_children(children: Children) -> None:
    async with slots_taken(15):
        tokens = await _one_running_one_queued(children, chat_ctx(SID))
        running_commands.call_off({soul_scope(SOUL)})
        assert [(await result_of(token))["status"] for token in tokens] == ["CANCELLED"] * 2


async def test_access_lost_before_this_turn_does_not_count(children: Children) -> None:
    running_commands.call_off({user_scope(PERSON.agent_id), soul_scope(SOUL)})
    token = await background(chat_ctx(SID))
    await until(lambda: children.started == ["g"])
    children.release()
    assert (await result_of(token))["status"] == "DONE"


async def test_deleting_the_conversation_stops_its_children(
    children: Children, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = AsyncMock()
    session = {"agent_id": None, "owner_user_id": PERSON.agent_id, "is_home": False}
    service.read_persistence_snapshot.return_value.session = session
    service.old_home_blocks_delete.return_value = False
    monkeypatch.setattr(ui_sessions, "session_service", service)
    monkeypatch.setattr(ui_sessions.mission_boards, "forget_conversation_board", AsyncMock())
    monkeypatch.setattr(ui_sessions.recall_service, "after_change", Mock())
    other = await background(chat_ctx("s-kept"), "kept")
    async with slots_taken(14):
        await until(lambda: children.started == ["kept"])
        tokens = [await background(chat_ctx(SID), goal) for goal in ("running", "queued")]
        await until(lambda: waiting() == [False, False, True])
        service.conditional_delete_session.return_value.status = "failed"
        with pytest.raises(ToukaException):
            await ui_sessions.delete_session(SID, "rev", PERSON)
        await asyncio.sleep(0.05)
        assert waiting() == [False, False, True]  # 沒刪成：照跑
        service.conditional_delete_session.return_value.status = "saved"
        await ui_sessions.delete_session(SID, "rev", PERSON)
        assert [(await result_of(token))["status"] for token in tokens] == ["CANCELLED"] * 2
    children.release()
    assert (await result_of(other))["status"] == "DONE"


@pytest.mark.parametrize("held_first", [True, False])
async def test_resetting_a_soul_stops_its_children_only(
    children: Children, held_first: bool
) -> None:
    async with slots_taken(14):
        other = await background(chat_ctx("s-other"), "other", soul=OTHER_SOUL)
        await until(lambda: children.started == ["other"])
        tokens = [await background(chat_ctx(SID), goal) for goal in ("running", "queued")]
        await until(lambda: waiting() == [False, False, True])
        if held_first:
            destructive_ops.hold(SOUL)
        else:
            destructive_ops.stop_heartbeats(SOUL)
        assert [(await result_of(token))["status"] for token in tokens] == ["CANCELLED"] * 2
        late = await background(chat_ctx(SID), "late")
        if held_first:  # 重置中才派的：不開始
            assert (await result_of(late))["status"] == "CANCELLED"
            assert "late" not in children.started
        else:  # 重置完才派的照常
            await until(lambda: "late" in children.started)
            children.release("late")
            assert (await result_of(late))["status"] == "DONE"
        children.release()
        assert (await result_of(other))["status"] == "DONE"


def _quick_reset(soul: AgentIdentity) -> None:
    """不備份的重置比下一次檢查還快：看到的時候標記已經放掉，只剩代數變了."""
    destructive_ops.hold(soul)
    destructive_ops.stop_heartbeats(soul)
    destructive_ops.release(soul)


async def test_a_batch_does_not_go_on_after_a_quick_reset(children: Children) -> None:
    """一批同時跑 4 個：後 4 個在重置之後才輪到，照樣算重置之前派的，不開始."""
    subtasks = [{"goal": f"g{number}"} for number in range(8)]
    task = asyncio.create_task(
        st.dispatch_subagent_group(subtasks, identity=SOUL, _ctx=chat_ctx(SID))
    )
    await until(lambda: len(children.started) == 4)
    _quick_reset(SOUL)
    results = json.loads(await asyncio.wait_for(task, GUARD_S))["results"]
    assert [result["status"] for result in results] == ["CANCELLED"] * 8
    assert sorted(children.started) == ["g0", "g1", "g2", "g3"]


@pytest.mark.parametrize("route", ["background", "sync"])
async def test_a_reset_before_it_got_going_counts_too(
    children: Children, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    """派工工具一進入就記：背景的 task 還沒跑、或還在查專案的時候重置，也不開始."""
    children.release()  # 誤開始的話會馬上做完，看得到
    if route == "background":
        token = await background(chat_ctx(SID))
        _quick_reset(SOUL)
        result = await result_of(token)
    else:

        async def looked_up(*_args: Any) -> str:
            _quick_reset(SOUL)
            return "等它做完"

        monkeypatch.setattr(st, "_wait_reason", looked_up)
        reply = await st.dispatch_subagent(goal="g", identity=SOUL, _ctx=chat_ctx(SID))
        result = json.loads(reply)["result"]
    assert (result["status"], children.started) == ("CANCELLED", [])


# --- 看得到在排隊 ---


async def test_the_next_turn_is_told_which_ones_are_waiting(children: Children) -> None:
    async with slots_taken(15):
        await _one_running_one_queued(children, chat_ctx(SID))
        line = continuity_service.running_subagents_line(SOUL, SID, float(get_current_epoch()))
    assert line is not None
    first, second = line.split("; ")
    assert "started" in first and "waiting for a free slot" not in first
    assert "waiting for a free slot" in second and "started" not in second
    children.release()
    await until(lambda: not subagent_registry.running())


async def _await_result(token: str, **kwargs: Any) -> str:
    return await mission_tools(
        action="await_dispatch_result", callback_token=token, identity=SOUL, **kwargs
    )


async def test_a_wait_that_runs_out_says_where_the_child_is(children: Children) -> None:
    async with slots_taken(15):
        running, queued = await _one_running_one_queued(children, chat_ctx(SID))
        subagent_registry._running = {
            key: replace(entry, started_at=entry.started_at - 25 * 60)
            for key, entry in subagent_registry._running.items()
        }
        first = await _await_result(running, timeout=0.02)
        second = await _await_result(queued, timeout=0.02)
    assert "25 分鐘" in first and "60 分鐘" in first and "排隊" not in first
    assert "排隊" in second and "25 分鐘" not in second
    for text in (first, second):
        assert "1200" in text and "同一個憑證" in text
    unknown = get_callback_store().generate_token()
    get_callback_store().register(unknown)
    assert "60 分鐘" in await _await_result(unknown, timeout=0.02)
    children.release()
    await until(lambda: not subagent_registry.running())
