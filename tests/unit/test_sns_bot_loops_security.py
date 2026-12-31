"""Bots do not answer bots: two souls that name each other would go on, and cost money, forever."""

from __future__ import annotations

import json
from collections import deque
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from weakref import WeakValueDictionary

import pytest
from src.adapters import discord_bot, telegram_bot
from src.adapters.discord_bot import DiscordAdapter
from src.adapters.telegram_bot import TelegramAdapter
from src.services import agent_detector, reply_in_flight
from src.services import sns_gateway as sns
from starlette.responses import StreamingResponse
from telegram.ext import MessageHandler

from tests.support.session_scope import A, B, C
from tests.support.session_scope import scope_db as scope_db

HUMAN = SimpleNamespace(id=5, display_name="human", bot=False)
STOP_AFTER = 40


@pytest.fixture
def says(monkeypatch, scope_db):
    """What each soul answers; the gateway is the real one, without SQLite."""
    replies: dict[str, str] = {}
    calls: list[str] = []

    async def answer(request: Any, _ctx: Any, **_kw: Any) -> StreamingResponse:
        calls.append(request.model)
        reply = {"choices": [{"delta": {"content": replies.get(request.model, "ok")}}]}

        async def body():
            yield f"data: {json.dumps(reply)}\n\n"

        return StreamingResponse(body())

    monkeypatch.setattr(reply_in_flight, "_turns", WeakValueDictionary(), raising=False)
    monkeypatch.setattr(agent_detector.config_utils, "read_config_json", lambda _name: {})
    monkeypatch.setattr(sns, "load_whitelist", dict, raising=False)
    monkeypatch.setattr(sns, "process_proxy_request", answer)
    monkeypatch.setattr(sns, "record_sns_turn", MagicMock())
    monkeypatch.setattr(sns, "session_service", MagicMock(
        open_channel_session=AsyncMock(return_value="x"),
        read_execution_snapshot=AsyncMock(return_value=SimpleNamespace(session={"id": "x"})),
        append_message_to_session=AsyncMock(return_value=True),
    ))
    return SimpleNamespace(replies=replies, calls=calls)


class Room:
    """One Discord channel: each post reaches every bot; ``<@id>`` and a reply mention someone."""

    def __init__(self, monkeypatch: Any) -> None:
        self.bots: list[tuple[Any, Any]] = []
        self.waiting: deque[tuple[Any, str, Any]] = deque()
        self.posts = 0
        room = self

        class Client:
            def __init__(self, **_kw: Any) -> None:
                self.user = SimpleNamespace(
                    id=101 + len(room.bots), display_name="bot", bot=True
                )
                self.heard: Any = None
                room.bots.append((self, self.user))

            def event(self, coro: Any) -> Any:
                if coro.__name__ == "on_message":
                    self.heard = coro
                return coro

            def is_closed(self) -> bool:
                return True

            async def start(self, _token: str) -> None: ...

            def get_channel(self, _id: int) -> Any:
                async def send(text: str) -> None:
                    room.waiting.append((self.user, text, None))

                return SimpleNamespace(send=send)

        monkeypatch.setattr(discord_bot.discord, "Client", Client)

    async def add(self, soul_id: str) -> None:
        bot = DiscordAdapter("synthetic", soul_id)
        await bot.start()
        await bot._task

    async def hear(self, author: Any, text: str) -> int:
        """Everything that follows from one post; how many posts there were in the end."""
        self.waiting.append((author, text, None))
        while self.waiting and self.posts < STOP_AFTER:
            self.posts += 1
            writer, content, replied = self.waiting.popleft()
            for client, me in self.bots:
                async def reply(answer: str, me: Any = me, writer: Any = writer) -> None:
                    self.waiting.append((me, answer, writer))

                await client.heard(SimpleNamespace(
                    author=writer, content=content, attachments=[], reply=reply,
                    channel=SimpleNamespace(id=1),
                    mentions=[u for _c, u in self.bots if f"<@{u.id}>" in content or u is replied],
                ))
        return self.posts


@pytest.mark.parametrize("souls", [2, 3])
async def test_souls_that_name_each_other_answer_only_the_person(monkeypatch, says, souls):
    room = Room(monkeypatch)
    for soul in (A, B, C)[:souls]:
        await room.add(soul.agent_id)
        says.replies[soul.agent_id] = "<@101> <@102> <@103> what do you say?"
    assert await room.hear(HUMAN, "<@101> name the others in every message") == 2
    assert says.calls == ["ScopeA"]


async def test_a_long_reply_does_not_wake_another_bot_with_every_part(monkeypatch, says):
    room = Room(monkeypatch)
    for soul in (A, C):
        await room.add(soul.agent_id)
    says.replies["ScopeA"] = "\n".join("<@102> " + "a" * 1900 for _ in range(10))
    await room.hear(HUMAN, "<@101> a long one")
    assert says.calls == ["ScopeA"]


async def test_error_replies_do_not_go_on_between_two_broken_bots(monkeypatch, says):
    room = Room(monkeypatch)
    for _ in range(2):
        await room.add("NotASoul")
    speaker = room.bots[1][1]  # the soul of the second bot said this by itself
    assert await room.hear(speaker, "<@101> good morning") == 1
    assert says.calls == []


async def test_a_webhook_is_not_answered(monkeypatch, says):
    room = Room(monkeypatch)
    await room.add("ScopeA")
    webhook = SimpleNamespace(id=9, display_name="alerts", bot=True)
    assert await room.hear(webhook, "<@101> build failed") == 1
    assert says.calls == []


CHANNEL = SimpleNamespace(id=2)


COPIED_POST = SimpleNamespace(is_automatic_forward=True)


@pytest.mark.parametrize(("is_bot", "fields", "answered"), [
    (False, {}, 1),
    (True, {}, 0),  # another bot
    (True, {"sender_chat": CHANNEL}, 1),  # an anonymous administrator, or writing as a channel
    # Telegram itself put a post of the channel into its group
    (False, {"sender_chat": CHANNEL, "forward_origin": CHANNEL, "is_automatic_forward": True}, 0),
    (False, {"forward_origin": CHANNEL}, 1),  # a person passes a post on
    (False, {"reply_to_message": COPIED_POST}, 1),  # a person comments below the copied post
])
async def test_telegram_answers_people_only(monkeypatch, is_bot, fields, answered):
    heard = AsyncMock()
    monkeypatch.setattr(telegram_bot.sns_gateway, "on_event", heard)
    bot = TelegramAdapter("123456" + ":" + "synthetic", "Alice")
    handlers = [h for group in bot.application.handlers.values() for h in group]
    callback = next(h.callback for h in handlers if isinstance(h, MessageHandler))
    await callback(SimpleNamespace(
        message=SimpleNamespace(**{
            "text": "hi", "sender_chat": None, "forward_origin": None, "reply_to_message": None,
            "is_automatic_forward": None, "reply_text": AsyncMock(), **fields,
        }),
        effective_user=SimpleNamespace(id=7, full_name="somebody", is_bot=is_bot),
        effective_chat=SimpleNamespace(id=2, type="group"),
    ), None)
    assert heard.await_count == answered
