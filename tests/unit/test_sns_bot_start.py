"""Starting every bot of the settings file (177, 274, 183) and trying again (182)."""

from __future__ import annotations

import asyncio
import itertools
import json
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import discord
import pytest
from src.adapters import discord_bot
from src.adapters.discord_bot import DiscordAdapter
from src.adapters.telegram_bot import TelegramAdapter
from src.protocols import sns_base
from src.services import bot_service as bot_module
from src.services.bot_service import bot_service
from telegram.error import InvalidToken, NetworkError, RetryAfter

if TYPE_CHECKING:
    from collections.abc import Callable

SECRET = "7123456789" + ":" + "synthetic" + "Tail"


# ── starting ────────────────────────────────────────────────────────────────


class Recorder(sns_base.BaseSNSAdapter):
    made: list[tuple[str, Any]] = []
    platform = ""

    def __init__(self, token: str, agent_id: Any, **kwargs: Any) -> None:
        super().__init__(token, agent_id, **kwargs)
        type(self).made.append((self.platform, agent_id))

    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def show_typing(self, channel_id: str) -> None: ...

    async def send_message(self, channel_id: str, response: Any) -> bool:
        return True


@pytest.fixture
def bots(monkeypatch):
    """bots.json of the sandbox, recorded adapters, the running list put back afterwards."""
    made: list[tuple[str, Any]] = []
    for name in ("DiscordAdapter", "TelegramAdapter"):
        kind = name.removesuffix("Adapter").lower()
        fake = type(name, (Recorder,), {"platform": kind, "made": made})
        monkeypatch.setattr(bot_module, name, fake)
        if hasattr(bot_module, "_ADAPTERS"):
            monkeypatch.setitem(bot_module._ADAPTERS, kind, fake)
    monkeypatch.setattr(bot_service, "_running_bots", {"discord": {}, "telegram": {}})
    monkeypatch.setattr(bot_service, "_tasks", [])
    path = Path(bot_service.config_path)
    before = path.read_bytes() if path.exists() else None

    async def start(config: Any) -> list[tuple[str, Any]]:
        path.write_text(json.dumps(config), encoding="utf-8")
        (result,) = await asyncio.gather(bot_service.start_bots(), return_exceptions=True)
        assert result is None, result  # an exception here and Touka itself does not start
        await asyncio.gather(*bot_service._tasks)
        return made

    yield start
    path.write_bytes(before) if before is not None else path.unlink(missing_ok=True)


def entry(token: str, soul: Any = "Alice", **more: Any) -> dict[str, Any]:
    return {"token": token, "agent_id": soul, "enabled": True, **more}


async def test_tokens_with_the_same_first_five_characters_all_start(bots):
    config = {"discord": [entry("MTIzNA" + "x"), entry("MTIzNB" + "y", "Bob")],
              "telegram": [entry("71234" + "1"), entry("71234" + "2", "Bob")]}
    assert await bots(config) == [("discord", "Alice"), ("discord", "Bob"),
                                  ("telegram", "Alice"), ("telegram", "Bob")]


async def test_the_same_token_twice_starts_once_and_says_so(bots, caplog):
    token = "MTIz" + "NAsame"
    config = {"discord": [entry(token), entry(f" {token} ", "Bob")]}
    assert await bots(config) == [("discord", "Alice")]
    assert "Bob" in caplog.text and token not in caplog.text


async def test_two_saves_at_once_start_the_bot_once_and_do_not_warn(bots, caplog):
    """The save that comes second finds the bot running: it is this very bot, nothing is wrong."""
    await bots({"discord": [entry("a")]})
    await asyncio.gather(bot_service.reload_bots(), bot_service.reload_bots())
    (running,) = bot_service._running_bots["discord"].values()
    assert running.retired is False
    said = [r for r in caplog.records if r.name.endswith("bot_service")]
    assert not [r for r in said if r.levelname == "WARNING"]


async def test_the_old_object_form_of_the_soul(bots):
    soul = {"agent_id": "Alice", "role": "Owner"}
    assert await bots({"telegram": [entry("t" + "1", soul)]}) == [("telegram", "Alice")]


BAD = [
    "text", None, 5, {"enabled": True}, entry(5), entry(None), entry("  "),
    entry("t", None), entry("t", {}),
]


@pytest.mark.parametrize("bad", BAD, ids=repr)
async def test_a_broken_entry_does_not_stop_the_others(bots, bad, caplog):
    config = {"discord": [bad, entry("good")], "telegram": [entry("good")]}
    assert await bots(config) == [("discord", "Alice"), ("telegram", "Alice")]
    assert any(r.levelname == "WARNING" and r.name.endswith("bot_service") for r in caplog.records)


@pytest.mark.parametrize("bad", ["text", None, {"a": 1}, 5], ids=repr)
async def test_a_broken_platform_does_not_stop_the_other(bots, bad):
    assert await bots({"discord": bad, "telegram": [entry("good")]}) == [("telegram", "Alice")]


async def test_a_file_that_is_a_list_starts_nothing(bots):
    assert await bots([entry("good")]) == []


async def test_switched_off_entries_stay_off_without_a_warning(bots, caplog):
    assert await bots({"discord": [entry("a", enabled=False), {"token": "b"}]}) == []
    said = [r for r in caplog.records if r.name.endswith("bot_service")]
    assert not [r for r in said if r.levelname == "WARNING"]


# ── trying again ────────────────────────────────────────────────────────────


@pytest.fixture
def no_wait(monkeypatch):
    monkeypatch.setattr(sns_base, "RETRY_FIRST_SECONDS", 0, raising=False)
    monkeypatch.setattr(sns_base, "RETRY_MAX_SECONDS", 0, raising=False)


async def until(happened: Callable[[], bool]) -> None:
    """Let the other tasks run until it happened; a test must not hang when it never does."""
    for _ in range(200):
        if happened():
            return
        await asyncio.sleep(0)
    assert happened(), "it never happened"


def test_retry_waits_double_up_to_the_limit():
    waits = list(itertools.islice(sns_base.retry_waits(), 9))
    assert waits == [5, 10, 20, 40, 80, 160, 300, 300, 300]
    assert sns_base.RETRY_MAX_SECONDS == 300


def fake_discord(monkeypatch, outcomes: list[Exception | None]) -> list[Any]:
    """Every Client made; ``start`` raises the next outcome, ``None`` = ran and ended normally."""
    made: list[Any] = []

    class Client:
        def __init__(self, **_kw: Any) -> None:
            self.closed = False
            made.append(self)

        def event(self, coro: Any) -> Any:
            return coro

        def is_closed(self) -> bool:
            return self.closed

        async def close(self) -> None:
            self.closed = True

        async def start(self, _token: str) -> None:
            if outcome := outcomes.pop(0):
                raise outcome

    monkeypatch.setattr(discord_bot.discord, "Client", Client)
    return made


async def test_discord_tries_again_with_a_new_client(monkeypatch, no_wait, caplog):
    problems = [OSError("dns"), AttributeError("sequence"), TimeoutError("down " + SECRET), None]
    made = fake_discord(monkeypatch, list(problems))
    bot = DiscordAdapter("synthetic", "Alice")
    await bot.start()
    await bot._task
    assert len(made) == len(problems) and all(client.closed for client in made)
    assert "for Alice is not connected" in caplog.text  # which one, when there are several bots
    assert SECRET not in caplog.text


@pytest.mark.parametrize("problem", [
    discord.LoginFailure("bad token"), discord.PrivilegedIntentsRequired(None),
    discord.ConnectionClosed(SimpleNamespace(close_code=4014), shard_id=None, code=4014),
], ids=lambda p: type(p).__name__)
async def test_discord_settings_errors_are_not_tried_again(monkeypatch, no_wait, problem, caplog):
    made = fake_discord(monkeypatch, [problem, None])
    bot = DiscordAdapter("synthetic", "Alice")
    await bot.start()
    await bot._task
    assert len(made) == 1
    assert f"for Alice ({type(problem).__name__}); check it" in caplog.text


async def test_stop_ends_the_waiting_discord_bot(monkeypatch):
    made = fake_discord(monkeypatch, [OSError("dns")])
    bot = DiscordAdapter("synthetic", "Alice")
    await bot.start()
    await until(lambda: bool(made) and made[0].closed)
    await asyncio.sleep(0)
    assert not bot._task.done()  # waiting five seconds for the next try
    bot.retired = True
    await bot.stop()
    assert bot._task.done() and len(made) == 1


class App:
    """The parts of PTB's Application that start and stop use."""

    def __init__(
        self, outcomes: list[Exception | None], polling: asyncio.Event | None = None
    ) -> None:
        self.outcomes, self.polling = outcomes, polling
        self.calls: list[str] = []
        self.running = False
        self.updater = SimpleNamespace(
            running=False, start_polling=self._poll, stop=self._poll_stop
        )

    async def initialize(self) -> None:
        self.calls.append("initialize")
        if outcome := self.outcomes.pop(0):
            raise outcome

    async def start(self) -> None:
        self.running = True

    async def _poll(self, **_kw: Any) -> None:
        self.calls.append("poll")
        if self.polling:
            self.polling.set()
            await asyncio.Event().wait()  # the network is gone: the library keeps trying
        self.updater.running = True

    async def _poll_stop(self) -> None:
        self.updater.running = False

    async def stop(self) -> None:
        if not self.running:
            raise RuntimeError
        self.running = False

    async def shutdown(self) -> None:
        self.calls.append("shutdown")


async def test_telegram_tries_again(no_wait, caplog):
    bot = TelegramAdapter(SECRET, "Alice")
    app = bot.application = App([NetworkError("down " + SECRET), RetryAfter(0), None])
    await bot.start()
    assert app.calls == ["initialize"] * 3 + ["poll"] and app.running
    assert "for Alice is not connected (down" in caplog.text and SECRET not in caplog.text


async def test_telegram_wrong_token_is_not_tried_again(no_wait):
    bot = TelegramAdapter(SECRET, "Alice")
    app = bot.application = App([InvalidToken("The token was rejected"), None])
    await bot.start()
    assert app.calls == ["initialize"]


async def test_stop_ends_a_telegram_bot_that_waits_to_try_again():
    bot = TelegramAdapter(SECRET, "Alice")
    app = bot.application = App([NetworkError("down"), None])
    task = asyncio.create_task(bot.start())
    await until(lambda: bool(app.calls))
    await asyncio.sleep(0)
    alive = not task.done()
    bot.retired = True
    await bot.stop()
    assert alive and task.done() and app.calls == ["initialize", "shutdown"]


async def test_stop_ends_a_telegram_bot_that_hangs_while_starting():
    polling = asyncio.Event()
    bot = TelegramAdapter(SECRET, "Alice")
    app = bot.application = App([None], polling)
    task = asyncio.create_task(bot.start())
    await until(polling.is_set)
    bot.retired = True
    await bot.stop()
    ended = task.done()
    task.cancel()
    await asyncio.wait({task})
    assert ended and not app.running and app.calls[-1] == "shutdown"
