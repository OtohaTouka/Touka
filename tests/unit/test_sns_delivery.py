"""Long messages (178): in parts, in order, and never reported as sent when they are not."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from src.adapters import telegram_bot
from src.adapters.discord_bot import DiscordAdapter
from src.adapters.telegram_bot import TelegramAdapter
from src.models.sns import SNSOutgoingMessage
from src.utils.text_position import utf16_len
from telegram.error import NetworkError, RetryAfter

SECRET = "7123456789" + ":" + "synthetic" + "Tail"


def telegram(send: Any) -> TelegramAdapter:
    bot = TelegramAdapter(SECRET, "Alice")
    bot.application = SimpleNamespace(bot=SimpleNamespace(send_message=send))
    return bot


@pytest.mark.parametrize(("limit", "length", "count"), [(2000, 2500, 2), (4096, 4097, 2)])
async def test_a_long_reply_arrives_in_parts(limit, length, count):
    got: list[str] = []

    async def send(text: str, **_kw: Any) -> None:
        assert utf16_len(text) <= limit
        got.append(text)

    if limit == 2000:
        bot: Any = DiscordAdapter("synthetic", "Alice")
        bot.client = SimpleNamespace(get_channel=lambda _id: SimpleNamespace(send=send))
    else:
        bot = telegram(send)
    assert await bot.send_message("1", SNSOutgoingMessage(text="a" * length)) is True
    assert len(got) == count and "".join(got) == "a" * length


async def test_a_reply_that_is_only_partly_sent_is_not_a_success():
    got: list[str] = []

    async def send(chat_id: str, text: str) -> None:
        if got:
            raise NetworkError("down " + SECRET)
        got.append(text)

    assert await telegram(send).send_message("1", SNSOutgoingMessage(text="a" * 9000)) is False
    assert len(got) == 1


async def test_a_reply_whose_end_is_left_out_is_not_a_success():
    got: list[str] = []

    async def send(chat_id: str, text: str) -> None:
        got.append(text)

    text = "a" * 50_000
    assert await telegram(send).send_message("1", SNSOutgoingMessage(text=text)) is False
    assert len(got) == 10 and "後面的沒有送出" in got[-1]


async def test_saving_the_settings_does_not_drop_the_reply_being_written():
    """A save marks every bot as retired; new messages are refused, this reply still goes out."""
    got: list[str] = []

    async def send(chat_id: str, text: str) -> None:
        got.append(text)

    bot = telegram(send)
    bot.retired = True
    assert await bot.send_message("1", SNSOutgoingMessage(text="a" * 5000)) is True
    assert len(got) == 2


def test_telegram_may_ask_to_wait_for_half_a_minute():
    """The documents say so; the test below uses a shorter one."""
    assert telegram_bot.FLOOD_WAIT_MAX_SECONDS == 30


@pytest.mark.parametrize(("wait", "tries", "ok"), [(0, 2, True), (1, 1, False)])
async def test_telegram_asks_to_wait(monkeypatch, wait, tries, ok):
    monkeypatch.setattr(telegram_bot, "FLOOD_WAIT_MAX_SECONDS", 0, raising=False)
    calls: list[str] = []

    async def send(chat_id: str, text: str) -> None:
        calls.append(text)
        if len(calls) == 1:
            raise RetryAfter(wait)

    assert await telegram(send).send_message("1", SNSOutgoingMessage(text="hi")) is ok
    assert len(calls) == tries


async def test_two_long_messages_to_one_channel_do_not_mix():
    got: list[str] = []

    async def send(chat_id: str, text: str) -> None:
        await asyncio.sleep(0)
        got.append(f"{chat_id}{text[0]}")

    bot = telegram(send)
    messages = [("1", "a"), ("1", "b"), ("2", "c")]
    await asyncio.gather(*(
        bot.send_message(chat, SNSOutgoingMessage(text=letter * 9000)) for chat, letter in messages
    ))
    assert [x for x in got if x[0] == "1"] == ["1a"] * 3 + ["1b"] * 3
    assert got.index("2c") < got.index("1b")  # another channel does not wait
