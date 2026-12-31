"""Who answers a message from outside (75, 78, 176), and one at a time per conversation (181)."""

from __future__ import annotations

import asyncio
import gc
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from weakref import WeakValueDictionary

import pytest
from src.adapters import telegram_bot
from src.adapters.telegram_bot import TelegramAdapter
from src.core.exceptions import ErrorCode, ToukaException
from src.models.sns import SNSIncomingEvent
from src.services import agent_detector, bot_service, group_router, reply_in_flight
from src.services import sns_gateway as sns
from src.services.auth_service import AuthService
from src.services.running_commands import TURN_MARK_KEY, running_commands
from src.utils import async_db
from starlette.responses import StreamingResponse
from telegram.ext import ApplicationBuilder
from telegram.request import BaseRequest

from tests.support.session_scope import A, B, passport, raw_row
from tests.support.session_scope import scope_db as scope_db

pytestmark = pytest.mark.usefixtures("scope_db")
REGISTRY = {"ScopeA": [], "ScopeB": ["Ann", "小安"], "ScopeC": ["Carol"], "Tester": ["測試員"]}
WHITELIST = {"ScopeA": "ScopeA", "小安": "ScopeB"}


@pytest.fixture(autouse=True)
def turns(monkeypatch):
    """Every test has its own event loop: a lock an old traceback still holds must not come back."""
    fresh: Any = WeakValueDictionary()
    monkeypatch.setattr(reply_in_flight, "_turns", fresh, raising=False)
    return fresh


def bot(soul=A) -> Any:
    return SimpleNamespace(
        agent_id=soul.agent_id, show_typing=AsyncMock(), send_message=AsyncMock(), retired=False
    )


def message(text="hi", platform="discord", channel="1", sender="u") -> SNSIncomingEvent:
    return SNSIncomingEvent(
        platform=platform, sender_id=sender, channel_id=channel, content=text, is_verified=True
    )


@pytest.fixture
def model(monkeypatch):
    """Remembers each request; ``hold`` keeps back the answers whose text contains the key."""
    state = SimpleNamespace(requests=[], contexts=[], hold={})

    async def answer(request: Any, ctx: Any, **_kw: Any) -> StreamingResponse:
        text = request.messages[0].content
        state.requests.append(request)
        state.contexts.append(ctx)
        for key, gate in state.hold.items():
            if key in text:
                await gate.wait()

        async def body():
            reply = {"choices": [{"delta": {"content": "answer to " + text[-1]}}]}
            yield f"data: {json.dumps(reply)}\n\n"

        return StreamingResponse(body())

    monkeypatch.setattr(agent_detector.config_utils, "read_config_json", lambda _name: REGISTRY)
    monkeypatch.setattr(sns, "load_whitelist", lambda: WHITELIST, raising=False)
    monkeypatch.setattr(sns, "process_proxy_request", answer)
    return state


# ── who answers ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("text", "who"), [
    ("read the announcement", A), ("I cannot", A), ("請測試員看一下", A), ("protester", A),
    ("please use ScopeC", A), ("Carol, are you there", A),
    ("write to ann@example.com", A), ("<@987654321> hi", A), ("@everyone hi", A), ("@小明 hi", A),
    ("Ann, hi", B), ("小安在嗎", B), ("ScopeB please", B),
])
async def test_who_answers_and_where_it_is_stored(model, text, who):
    gateway = sns.SNSGatewayService()
    await gateway.on_event(bot(), message(text))
    assert [r.model for r in model.requests] == [who.agent_id]
    assert text in model.requests[0].messages[0].content.replace("＠", "@")
    row = await raw_row(gateway.last_session_id)
    assert row["agent_id"] == who.agent_id and "answer to" in row["messages"]
    assert len(await async_db.session_service.get_all_sessions()) == 1


@pytest.mark.parametrize("broken", ["users", "directory", "detector"])
async def test_when_it_is_unclear_the_own_soul_answers(model, monkeypatch, broken):
    def fail(*_args: Any) -> None:
        raise OSError("unreadable")

    if broken == "users":
        monkeypatch.setattr(AuthService, "get_all_users", fail)
    elif broken == "detector":
        monkeypatch.setattr(sns, "detect_target_agent", fail)
    else:
        monkeypatch.setattr(
            sns.agent_service, "identify_agent",
            lambda value: passport(value) if value == A.agent_id else fail(),
        )
    event = sns.SNSGatewayService().on_event(bot(), message("Ann, hi"))
    (result,) = await asyncio.gather(event, return_exceptions=True)
    assert not isinstance(result, Exception), result
    assert [r.model for r in model.requests] == [A.agent_id]


async def test_a_model_of_the_same_owner_is_still_no_soul(model, monkeypatch, scope_db):
    owner = scope_db.users[0].model_copy(update={"owned_agents": ["ScopeA", "Tester"]})
    monkeypatch.setattr(AuthService, "get_all_users", lambda _: [owner])
    await sns.SNSGatewayService().on_event(bot(), message("請測試員看一下"))
    assert [r.model for r in model.requests] == [A.agent_id]


async def test_a_group_mention_next_to_an_address(model, monkeypatch):
    await sns.SNSGatewayService().on_event(bot(), message("@小安 mail me@example.com <@99>"))
    request = model.requests[0]
    assert request.model == "ToukaGroup"
    text = request.messages[0].content
    assert "@小安 mail me＠example.com" in text
    monkeypatch.setattr(group_router, "load_whitelist", lambda: WHITELIST)
    monkeypatch.setattr(group_router.soul_service, "is_toukasoul", lambda _soul: True)
    roster = group_router.parse_group_roster([{"role": "user", "content": text}], REGISTRY)
    assert roster == [{"name": "小安", "id": "ScopeB"}]


@pytest.mark.parametrize("refused", ["retired", "no soul"])
async def test_still_refused_before_anything_is_read(model, refused):
    outgoing = bot()
    if refused == "retired":
        outgoing.retired = True
    else:
        outgoing.agent_id = "Tester"
    with pytest.raises(ToukaException) as caught:
        await sns.SNSGatewayService().on_event(outgoing, message())
    assert caught.value.code is ErrorCode.SESSION_SCOPE_MISMATCH
    assert model.requests == [] and await async_db.session_service.get_all_sessions() == []


# ── one at a time ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("people", [1, 5])
async def test_five_messages_at_once_in_a_new_channel(model, people):
    gateway, outgoing = sns.SNSGatewayService(), bot()
    await asyncio.wait_for(asyncio.gather(*(
        gateway.on_event(
            outgoing, message(f"question {n}", channel="five", sender=f"u{n % people}")
        )
        for n in range(1, 6)
    )), 60)
    row = await raw_row(gateway.last_session_id)
    nodes = sorted(json.loads(row["messages"])["messages"].values(), key=lambda n: n["timestamp"])
    chain, by_parent = [], {n.get("parentId"): n for n in nodes}
    node = by_parent.get(None)
    while node:
        chain.append((node["role"], node["content"][-1]))
        node = by_parent.get(node["id"])
    assert chain == [(role, str(n)) for n in range(1, 6) for role in ("user", "assistant")]


@pytest.fixture
def memory(monkeypatch):
    """No SQLite threads: what does not wait for a turn or a gate ends within a few loops."""
    home = SimpleNamespace(session={"id": "home"})
    snapshot = SimpleNamespace(session={"id": "x"})
    monkeypatch.setattr(sns, "session_service", MagicMock(
        read_home_snapshot=AsyncMock(return_value=home),
        open_channel_session=AsyncMock(return_value="x"),
        read_execution_snapshot=AsyncMock(return_value=snapshot),
        append_message_to_session=AsyncMock(return_value=True),
    ))
    monkeypatch.setattr(sns, "record_sns_turn", MagicMock())


async def settle() -> None:
    for _ in range(200):
        await asyncio.sleep(0)


async def two(model, first, second, mode="independent", sender=None):
    """The first is held at the model: does the second (from someone else, if no sender) wait?"""
    gateway, gate = sns.SNSGatewayService(), asyncio.Event()
    model.hold["first"] = gate
    tasks = []
    for text, (outgoing, *more) in (("first", first), ("second", second)):
        sent = message("@ScopeA " * ("group" in more) + text, *more[-2:], sender=sender or text)
        tasks.append(asyncio.create_task(gateway.on_event(outgoing, sent, mode)))
        await settle()
    started = len(model.requests)
    gate.set()
    await asyncio.gather(*tasks)
    assert len(model.requests) == 2
    return started == 1


D1, D2, T1 = ("discord", "1"), ("discord", "2"), ("telegram", "1")


@pytest.mark.parametrize(("mode", "first", "second", "waits"), [
    ("independent", (A, *D1), (A, *D1), True),
    ("independent", (A, *D1), (A, *D2), False),
    ("independent", (A, *D1), (A, *T1), False),
    ("independent", (A, *D1), (B, *D1), False),
    ("independent", (A, "group", *D1), (A, "group", *D1), True),
    ("independent", (A, "group", *D1), (B, "group", *D1), False),
    ("independent", (A, "group", *D1), (A, *D1), False),
    ("home", (A, *D1), (A, *D2), True),
    ("home", (A, *D1), (A, *T1), True),
    ("home", (A, *D1), (B, *D1), False),
    ("home", (A, "group", *D1), (A, *D1), False),
])
async def test_what_waits_for_what(model, memory, mode, first, second, waits):
    """Two different bots each time: the queue belongs to the conversation, not to the bot."""
    pair = [(bot(soul), *where) for soul, *where in (first, second)]
    assert await two(model, *pair, mode) is waits


async def test_one_person_in_two_channels_does_not_wait(model, memory):
    assert await two(model, (bot(), *D1), (bot(), *D2), sender="u") is False


async def waiting_pair(model):
    gateway, gate, outgoing = sns.SNSGatewayService(), asyncio.Event(), bot()
    model.hold["first"] = gate
    first = asyncio.create_task(gateway.on_event(outgoing, message("Ann first"), "home"))
    await settle()
    after = message("Ann second", sender="v")
    second = asyncio.create_task(gateway.on_event(outgoing, after, "home"))
    await settle()
    return gateway, outgoing, gate, first, second


@pytest.mark.parametrize("change", ["retired", "owner", "bot soul"])
async def test_a_waiting_message_is_checked_again(model, memory, monkeypatch, change):
    _gateway, outgoing, gate, first, second = await waiting_pair(model)
    if change == "retired":
        outgoing.retired = True
    elif change == "owner":
        monkeypatch.setattr(AuthService, "get_all_users", lambda _: [])
    else:
        monkeypatch.setattr(sns.agent_service, "identify_agent", lambda _value: None)
    gate.set()
    await first
    with pytest.raises(ToukaException) as caught:
        await second
    assert caught.value.code is ErrorCode.SESSION_SCOPE_MISMATCH and len(model.requests) == 1


async def test_a_cancelled_waiting_message_lets_the_next_one_in(model, memory):
    gateway, outgoing, gate, first, second = await waiting_pair(model)
    after = message("Ann third", sender="w")
    third = asyncio.create_task(gateway.on_event(outgoing, after, "home"))
    await settle()
    second.cancel()
    gate.set()
    await asyncio.gather(first, third)
    assert second.cancelled() and len(model.requests) == 2


async def test_a_failed_turn_lets_the_next_one_in(model, memory):
    _gateway, outgoing, gate, first, second = await waiting_pair(model)
    first.cancel()
    await second
    assert first.cancelled() and len(model.requests) == 2


def test_the_longest_wait_is_five_minutes():
    """The documents say so; the tests below use a shorter one."""
    assert reply_in_flight.TURN_WAIT_SECONDS == 300


async def test_after_the_longest_wait_it_goes_on_without_a_turn(model, memory, monkeypatch, caplog):
    gateway, gate, outgoing = sns.SNSGatewayService(), asyncio.Event(), bot()
    model.hold["first"] = gate
    first = asyncio.create_task(gateway.on_event(outgoing, message("first")))
    await settle()
    monkeypatch.setattr(reply_in_flight, "TURN_WAIT_SECONDS", 0.05)
    second = asyncio.create_task(gateway.on_event(outgoing, message("second", sender="v")))
    await asyncio.sleep(0.2)
    await settle()
    assert second.done() and not first.done() and "stopped waiting" in caplog.text
    gate.set()
    await asyncio.gather(first, second)


@pytest.mark.parametrize("where", [("telegram", "9"), ("discord", "1")], ids=lambda w: w[0])
async def test_a_flood_from_one_person_keeps_others_waiting_for_one_message_only(
    model, memory, where
):
    """Home mode, another platform or the same: who comes after the flood is next, not the last."""
    gateway, gate, outgoing = sns.SNSGatewayService(), asyncio.Event(), bot()
    model.hold["flood 1"] = gate
    flood = [message(f"flood {n}") for n in range(1, 5)]
    tasks = [
        asyncio.create_task(gateway.on_event(outgoing, event, "home"))
        for event in [*flood, message("honest", *where, sender="v")]
    ]
    await settle()
    gate.set()
    await asyncio.wait_for(asyncio.gather(*tasks), 20)
    order = [request.messages[0].content.splitlines()[-1] for request in model.requests]
    assert order == ["flood 1", "honest", "flood 2", "flood 3", "flood 4"]


async def test_too_long_behind_ones_own_messages_is_refused(model, memory, monkeypatch):
    """Otherwise a flood would start all at once when the longest wait is over."""
    gateway, gate, outgoing = sns.SNSGatewayService(), asyncio.Event(), bot()
    model.hold["first"] = gate
    first = asyncio.create_task(gateway.on_event(outgoing, message("first")))
    await settle()
    monkeypatch.setattr(reply_in_flight, "TURN_WAIT_SECONDS", 0.05)
    with pytest.raises(ToukaException) as caught:
        await asyncio.wait_for(gateway.on_event(outgoing, message("second")), 10)
    assert caught.value.code is ErrorCode.SESSION_TURN_RUNNING and len(model.requests) == 1
    gate.set()
    await first


@pytest.mark.parametrize("text", ["first", "@ScopeA first"])
async def test_a_message_that_is_still_prepared_counts_as_work(model, memory, text):
    """Before the model answers, and in a group chat, an update of Docker would lose it too."""
    gate = asyncio.Event()
    model.hold["first"] = gate
    task = asyncio.create_task(sns.SNSGatewayService().on_event(bot(), message(text)))
    await settle()
    assert reply_in_flight.total() == 1
    gate.set()
    await task
    assert reply_in_flight.total() == 0


async def test_a_reply_that_is_being_sent_counts_once(model, memory):
    outgoing, gate = bot(), asyncio.Event()

    async def send(*_args: Any) -> bool:
        return await gate.wait()

    outgoing.send_message = send
    task = asyncio.create_task(sns.SNSGatewayService().on_event(outgoing, message()))
    await settle()
    assert len(model.requests) == 1 and reply_in_flight.total() == 1
    gate.set()
    await task


async def test_a_queue_nobody_uses_disappears(turns):
    async def one() -> None:
        async with reply_in_flight.in_turn("home", "x"):
            await asyncio.sleep(0)

    await asyncio.gather(one(), one(), one())
    gc.collect()
    assert len(turns) == 0


async def test_a_waiting_message_counts_from_its_arrival(model, memory):
    """ADR-0363, 17: who loses access while the message waits, loses it for this message too."""
    _gateway, _outgoing, gate, first, second = await waiting_pair(model)
    running_commands.call_off(["user:somebody"])
    gate.set()
    await asyncio.gather(first, second)
    assert model.contexts[1][TURN_MARK_KEY] < running_commands.mark()


# ── a bot answers at most four people at once ───────────────────────────────


def asked(model) -> list[str]:
    return [request.messages[0].content.splitlines()[-1] for request in model.requests]


@pytest.fixture
async def crowd(model, memory):
    """Hands messages over in this order; the model keeps back each one until its gate opens."""
    tasks: list[asyncio.Task[str]] = []

    async def hand_over(outgoing, *sent, mode="independent"):
        for event in sent:
            model.hold[f"\n{event.content}"] = asyncio.Event()
            on_event = sns.SNSGatewayService().on_event(outgoing, event, mode)
            tasks.append(asyncio.create_task(on_event))
        await settle()
        return tasks[-len(sent):]

    yield hand_over
    for gate in model.hold.values():
        gate.set()
    await settle()
    for task in tasks:  # whoever is stuck for good fails the test instead of keeping it running
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def let_go(model, *names) -> None:
    for name in names:
        model.hold[f"\n{name}"].set()
        await settle()


def one_each(names, platform="discord"):
    """Everybody writes in a room of their own, so that nobody waits for a turn."""
    return [message(name, platform, f"room of {name}", f"u {name}") for name in names]


def test_a_bot_answers_at_most_four_at_once():
    """The documents say so."""
    assert sns.MAX_REPLIES_AT_ONCE == 4


@pytest.mark.parametrize("platform", ["discord", "telegram"])
@pytest.mark.parametrize("group", ["", "@ScopeA "])
async def test_the_others_wait_and_are_answered_in_order(
    model, crowd, monkeypatch, platform, group
):
    """Nobody is dropped and nobody goes first, however long it takes."""
    monkeypatch.setattr(reply_in_flight, "TURN_WAIT_SECONDS", 0.02)
    outgoing = bot()
    names = [f"{group}{letter}" for letter in "abcdefg"]
    tasks = await crowd(outgoing, *one_each(names, platform))
    await asyncio.sleep(0.1)
    await settle()
    assert asked(model) == names[:4]
    assert reply_in_flight.total() == 7  # what an update of Docker would lose
    for done, letter in enumerate("cabdefg", 1):
        await let_go(model, f"{group}{letter}")
        assert asked(model) == names[:4 + done]
    await asyncio.gather(*tasks)
    assert outgoing.send_message.await_count == 7


@pytest.mark.parametrize(("platform", "soul", "shared"), [
    ("discord", A, True),  # the settings were saved: the old bot still answers, the new one waits
    ("discord", B, False),
    ("telegram", A, False),
])
async def test_which_bots_share_the_four(model, crowd, platform, soul, shared):
    old = bot()
    await crowd(old, *one_each("abcd"))
    old.retired = True
    await crowd(bot(soul), *one_each("e", platform))
    assert (len(model.requests) == 4) is shared
    await let_go(model, "a")
    assert len(model.requests) == 5


@pytest.mark.parametrize("platform", ["discord", "telegram"])
async def test_another_name_in_the_text_gives_no_more_places(model, crowd, platform):
    """The four belong to the bot that was written to, not to the soul that answers."""
    names = [*"abcd", "Ann e", "Ann f", "@小安 g", "@小安 h"]
    await crowd(bot(), *one_each(names, platform))
    assert asked(model) == names[:4]
    await let_go(model, *"abcd")
    who = [request.model for request in model.requests[4:]]
    assert who == [B.agent_id, B.agent_id, "ToukaGroup", "ToukaGroup"]


async def test_who_waits_for_a_turn_takes_none_of_the_four(model, crowd):
    """A busy room counts once; otherwise its queue would keep all the other rooms waiting."""
    busy = [message(name, channel="busy", sender=f"u {name}") for name in "abcde"]
    await crowd(bot(), *busy, *one_each("fgh"))
    assert asked(model) == ["a", "f", "g", "h"]
    await let_go(model, *"abcde")
    assert asked(model) == ["a", "f", "g", "h", "b", "c", "d", "e"]


@pytest.mark.parametrize("ending", ["cancelled", "failed", "not delivered"])
async def test_a_reply_that_ends_badly_makes_room(model, crowd, ending):
    """One of the four goes on all the time, so what is not given back would be missed."""
    outgoing, storage = bot(), sns.session_service.append_message_to_session
    if ending == "not delivered":
        outgoing.send_message.side_effect = OSError("offline")
    storage.return_value = ending != "failed"
    tasks = await crowd(outgoing, *one_each("abcd"))
    for name, task in zip("bcd", tasks[1:], strict=True):
        if ending == "cancelled":
            task.cancel()
        await let_go(model, name)
        assert task.cancelled() if ending == "cancelled" else task.done()
        assert ending != "failed" or isinstance(task.exception(), ToukaException)
    storage.return_value = True
    await crowd(outgoing, *one_each("efgh"))
    assert not tasks[0].done() and asked(model) == list("abcdefg")


async def test_who_stops_waiting_for_the_four_takes_nothing_along(model, crowd):
    await crowd(bot(), *one_each("abcd"))
    waiting = await crowd(bot(), *one_each("efg"))
    waiting[0].cancel()
    await let_go(model, "a")
    assert waiting[0].cancelled() and asked(model) == list("abcdf")
    await let_go(model, "b")
    assert asked(model) == list("abcdfg")


async def test_who_waits_for_the_four_is_checked_again(model, crowd):
    outgoing = bot()
    tasks = await crowd(outgoing, *one_each("abcde"))
    outgoing.retired = True
    await let_go(model, "a")
    assert len(model.requests) == 4 and tasks[4].done()
    error = tasks[4].exception()
    assert isinstance(error, ToukaException) and error.code is ErrorCode.SESSION_SCOPE_MISMATCH


@pytest.mark.parametrize("mode", ["independent", "home"])
async def test_on_telegram_one_conversation_keeps_its_order(model, crowd, monkeypatch, mode):
    """However long the queue: before, the library handed out one message at a time."""
    monkeypatch.setattr(reply_in_flight, "TURN_WAIT_SECONDS", 0.02)
    outgoing, sent = bot(), []
    outgoing.send_message.side_effect = lambda _channel, reply: sent.append(reply.text)
    await crowd(outgoing, *(message(name, "telegram", "1", f"u {name}") for name in "abcd"),
                mode=mode)
    await asyncio.sleep(0.1)
    for done, name in enumerate("abcd", 1):
        assert asked(model) == list("abcd")[:done]
        await let_go(model, name)
    assert sent == [f"answer to {name}" for name in "abcd"]


# ── the same through the real Telegram library ──────────────────────────────


class Telegram(BaseRequest):
    """The Bot API without a network: hands out the messages once, remembers what the bot sends."""

    read_timeout = None

    def __init__(self, *texts: tuple[int, str]) -> None:
        self.sent: list[str] = []
        self.closed = False
        self.updates = [
            {"update_id": n, "message": {
                "message_id": n, "date": 1, "text": text,
                "chat": {"id": who, "type": "private", "first_name": "x"},
                "from": {"id": who, "is_bot": False, "first_name": "x"},
            }} for n, (who, text) in enumerate(texts, 1)
        ]

    async def initialize(self) -> None: ...

    async def shutdown(self) -> None:
        self.closed = True

    async def do_request(
        self, url: str, method: str, request_data: Any = None, **_timeouts: Any
    ) -> tuple[int, bytes]:
        result: Any = True
        if url.endswith("/getMe"):
            result = {"id": 1, "is_bot": True, "first_name": "bot", "username": "a_bot"}
        elif url.endswith("/getUpdates"):
            result, self.updates = self.updates, []
            await asyncio.sleep(0 if result else 0.01)
        elif url.endswith("/sendMessage"):
            assert not self.closed, "the connection is gone"
            self.sent.append(request_data.parameters["text"])
            chat = {"id": 1, "type": "private"}
            result = {"message_id": 1, "date": 1, "chat": chat}
        return 200, json.dumps({"ok": True, "result": result}).encode()


@pytest.fixture
async def telegram(model, memory, turns, monkeypatch):
    """Starts the real adapter; its library must be stopped, or the event loop never ends."""
    made: list[TelegramAdapter] = []

    async def start(api: Telegram, mode: str) -> TelegramAdapter:
        monkeypatch.setattr(
            telegram_bot, "ApplicationBuilder",
            lambda: ApplicationBuilder().request(api).get_updates_request(api),
        )
        made.append(TelegramAdapter("123456" + ":" + "synthetic", A.agent_id, session_mode=mode))
        await made[-1].start()
        await settle()
        return made[-1]

    yield start
    for gate in model.hold.values():
        gate.set()
    for lock in list(turns.values()) * 20:  # stopping waits for every message, also a stuck one
        lock.release()
    for adapter in made:
        await adapter.stop()


async def answered(api: Telegram, count: int) -> None:
    for _ in range(5_000):
        if len(api.sent) >= count:
            return
        await asyncio.sleep(0)


@pytest.mark.parametrize(("mode", "people_waiting"), [("independent", 1), ("home", 2)])
async def test_a_flood_on_telegram_keeps_others_waiting_for_one_message_only(
    model, telegram, mode, people_waiting
):
    """By itself the library hands out the next message only when the last one is answered."""
    gate = model.hold["flood 1"] = asyncio.Event()
    api = Telegram(*((7, f"flood {n}") for n in range(1, 5)), (8, "honest"))
    await telegram(api, mode)
    assert reply_in_flight.total() == people_waiting  # what an update of Docker would lose
    gate.set()
    await answered(api, 5)
    order = [request.messages[0].content.splitlines()[-1] for request in model.requests]
    assert order == ["flood 1", "honest", "flood 2", "flood 3", "flood 4"]
    assert len(api.sent) == 5


async def test_telegram_answers_four_chats_at_once(model, telegram):
    """The library itself would hand out 256."""
    gate = model.hold["hi"] = asyncio.Event()
    api = Telegram(*((who, f"hi {who}") for who in range(1, 11)))
    await telegram(api, "independent")
    assert len(model.requests) == 4 and api.sent == []
    gate.set()
    await answered(api, 10)
    assert asked(model) == [f"hi {who}" for who in range(1, 11)] and len(api.sent) == 10


@pytest.mark.parametrize("in_time", [True, False])
async def test_saving_the_settings_on_telegram(model, telegram, monkeypatch, in_time):
    """The reply being written arrives, whoever waits is told; also when the stop gives up."""
    gate = model.hold["first"] = asyncio.Event()
    api = Telegram((7, "first"), (7, "second"), (8, "third"))
    outgoing = await telegram(api, "home")
    monkeypatch.setattr(bot_service, "BOT_STOP_SECONDS", 60 if in_time else 0.05)
    outgoing.retired = True
    stopping = asyncio.create_task(bot_service.bot_service.stop_adapters([outgoing]))
    if in_time:
        await settle()
        assert not stopping.done()
    else:
        await stopping
    assert api.sent == []
    gate.set()
    await answered(api, 3)
    await stopping
    assert api.sent[0] == "answer to t" and len(model.requests) == 1
    assert len(api.sent) == 3 and all("內部錯誤" in text for text in api.sent[1:])
    assert api.closed is in_time
