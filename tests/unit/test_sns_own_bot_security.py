"""A soul speaks only through its own bot (175), and is told the kind of failure (180)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from src.adapters.discord_bot import DiscordAdapter
from src.adapters.telegram_bot import TelegramAdapter
from src.models.identity import AgentIdentity
from src.services.bot_service import bot_service
from src.tools.builtin.sns import send_message, sns_control

ALICE = AgentIdentity.for_role("Alice", "Owner")
SECRET = "7123456789" + ":" + "synthetic" + "Tail"


class Platform:
    """What the bots of one test really sent; ``refuse``: a bot fails from its n-th message on."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.refuse: dict[str, int] = {}
        self.open = asyncio.Event()  # closed: the platform takes its time
        self.open.set()

    async def deliver(self, bot: str, text: str) -> None:
        await self.open.wait()
        mine = sum(1 for who, _text in self.sent if who == bot)
        if mine >= self.refuse.get(bot, 10_000):
            raise RuntimeError("refused " + SECRET)
        self.sent.append((bot, text))


@pytest.fixture
def world(monkeypatch):
    platform = Platform()
    monkeypatch.setattr(bot_service, "_running_bots", {"discord": {}, "telegram": {}})

    def add(kind: str, soul: Any, label: str) -> Any:
        async def send(text: str) -> None:
            await platform.deliver(label, text)

        async def tg_send(chat_id: str, text: str) -> None:
            _ = chat_id
            await platform.deliver(label, text)

        if kind == "discord":
            bot: Any = DiscordAdapter("synthetic", soul)
            bot.client = SimpleNamespace(get_channel=lambda _id: SimpleNamespace(send=send))
        else:
            bot = TelegramAdapter(SECRET, soul)
            bot.application = SimpleNamespace(bot=SimpleNamespace(send_message=tg_send))
        bot_service._running_bots[kind][label] = bot
        return bot

    platform.add = add
    return platform


def error(result: str) -> dict[str, Any]:
    assert result.startswith("{"), result  # plain text: the tool says it was sent
    return json.loads(result)


BOTH = pytest.mark.parametrize("kind", ["discord", "telegram"])


@BOTH
async def test_another_souls_bot_is_never_used(world, kind):
    world.add(kind, "Bob", "bob")
    result = await send_message(kind, "123", "hi", identity=ALICE)
    assert world.sent == []
    assert error(result)["error_class"] == "resource_not_found"


@BOTH
async def test_the_own_bot_is_used_even_when_listed_last(world, kind):
    world.add(kind, "Bob", "bob")
    world.add(kind, "ToukaSoulAlice", "alice")
    assert "Success" in await send_message(kind, "123", "hi", identity=ALICE)
    assert world.sent == [("alice", "hi")]


@BOTH
async def test_a_refusal_does_not_go_on_with_another_souls_bot(world, kind, caplog):
    world.add(kind, "Alice", "alice")
    world.add(kind, "Bob", "bob")
    world.refuse["alice"] = 0
    result = error(await send_message(kind, "123", "hi", identity=ALICE))
    assert result["error_class"] == "upstream_error"
    assert (result["sent_parts"], result["total_parts"]) == (0, 1)
    assert world.sent == []
    assert SECRET not in caplog.text and SECRET not in json.dumps(result)


async def test_the_identity_may_carry_the_old_prefix(world):
    world.add("discord", "Alice", "alice")
    old = AgentIdentity.for_role("ToukaSoulAlice", "Owner")
    assert "Success" in await send_message("discord", "123", "hi", identity=old)


async def test_the_second_own_bot_helps_only_when_nothing_was_sent(world):
    world.add("discord", "Alice", "one")
    world.add("discord", "Alice", "two")
    world.refuse["one"] = 0
    assert "Success" in await send_message("discord", "123", "hi", identity=ALICE)
    assert world.sent == [("two", "hi")]
    world.sent.clear()
    world.refuse["one"] = 1
    result = error(await send_message("discord", "123", "a" * 2500, identity=ALICE))
    assert result["error_class"] == "upstream_error"
    assert (result["sent_parts"], result["total_parts"]) == (1, 2)
    assert [who for who, _text in world.sent] == ["one"]


@BOTH
async def test_a_bot_that_changed_hands_sends_nothing_more(world, kind):
    """Saving the settings may give the bot to another soul while a message is on its way."""
    old = [world.add(kind, "Alice", label) for label in ("one", "two")]
    world.open.clear()
    text = "a" * old[0].max_chars * 3
    long, queued = (
        asyncio.create_task(send_message(kind, "123", content, identity=ALICE))
        for content in (text, "queued")
    )
    for _ in range(20):
        await asyncio.sleep(0)
    for bot in old:
        bot.retired = True
    world.open.set()
    results = [error(result) for result in await asyncio.gather(long, queued)]
    assert [(who, len(sent)) for who, sent in world.sent] == [("one", old[0].max_chars)]
    assert [(r["sent_parts"], r["total_parts"]) for r in results] == [(1, 3), (0, 1)]


async def test_the_soul_is_told_when_the_end_was_left_out(world):
    world.add("discord", "Alice", "alice")
    result = await send_message("discord", "123", "a" * 25_000, identity=ALICE)
    assert "in 10 part(s)" in result and "the end was left out" in result
    assert "left out" not in await send_message("discord", "123", "hi", identity=ALICE)


async def test_no_identity_sends_nothing(monkeypatch):
    bots = AsyncMock(return_value=None)
    monkeypatch.setattr(bot_service, "send_external_message", bots)
    assert error(await send_message("discord", "123", "hi"))["error_class"] == "permission_denied"
    bots.assert_not_awaited()


@pytest.mark.parametrize("args", [
    ("discord", "123", ""), ("discord", "123", " \n　"), ("discord", "123", None),
    ("line", "123", "hi"), ("", "123", "hi"),
    ("discord", "#general", "hi"), ("telegram", " ", "hi"),
])
async def test_wrong_arguments(world, args):
    world.add("discord", "Alice", "alice")
    world.add("telegram", "Alice", "alice")
    assert error(await send_message(*args, identity=ALICE))["error_class"] == "validation_error"
    assert world.sent == []


async def test_a_telegram_channel_name_is_allowed(world):
    world.add("telegram", "Alice", "alice")
    assert "Success" in await send_message("Telegram", "@channelname", "hi", identity=ALICE)


async def test_the_old_name_has_the_same_limits(world):
    world.add("discord", "Bob", "bob")
    result = await sns_control("send_message", "discord", "123", "hi", identity=ALICE)
    assert error(result)["error_class"] == "resource_not_found"
    result = await sns_control("delete", "discord", "123", "hi", identity=ALICE)
    assert error(result)["error_class"] == "validation_error"
    assert world.sent == []
