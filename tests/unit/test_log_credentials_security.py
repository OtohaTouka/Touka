"""紀錄裡不留金鑰（第 4 批，禁令 23）：Telegram 的機器人金鑰、網址裡的帳密、安裝技能時填的值.

三處都是別人的程式把金鑰寫進例外文字或網址，再被我們整段記下來。
"""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import httpx2
import pytest
from src.adapters.telegram_bot import TelegramAdapter
from src.models.identity import AgentIdentity
from src.protocols import sns_base
from src.protocols.mcp import http_client as mcp_http
from src.protocols.mcp.http_client import build_mcp_http_client
from src.tools.builtin import system
from telegram.error import InvalidToken, NetworkError
from telegram.ext import ExtBot

from tests.support.soul_owners import admins_own_souls as admins_own_souls

if TYPE_CHECKING:
    from pathlib import Path

TOKEN = "123456:" + "synthetic-telegram-" + "x" * 16
TYPED = "synthetic-value-typed-by-the-user"


@pytest.fixture(autouse=True)
def _all_levels(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)


# ── Telegram ─────────────────────────────────────────────────────────


async def test_a_rejected_telegram_token_is_not_logged(monkeypatch, caplog):
    """套件把整把金鑰寫進例外文字；用真的 ``initialize``，只把連線那一步換掉."""
    ask = AsyncMock(side_effect=InvalidToken())
    monkeypatch.setattr(ExtBot, "get_me", ask)
    await TelegramAdapter(TOKEN, "Alice").start()
    ask.assert_awaited_once()
    assert "Telegram" in caplog.text
    assert "token" in caplog.text
    assert "Alice" in caplog.text  # 設了好幾個機器人時才知道要改哪一個
    assert TOKEN not in caplog.text


async def test_other_telegram_failures_still_say_why(monkeypatch, caplog):
    """連不上會自己再試（第 6 批）：第二次說金鑰錯才結束；原文裡的金鑰照樣不留."""
    monkeypatch.setattr(sns_base, "RETRY_FIRST_SECONDS", 0)
    ask = AsyncMock(side_effect=[NetworkError(f"no route to host {TOKEN}"), InvalidToken()])
    monkeypatch.setattr(ExtBot, "get_me", ask)
    await TelegramAdapter(TOKEN, "Alice").start()
    assert ask.await_count == 2
    assert "no route to host" in caplog.text
    assert TOKEN not in caplog.text


# ── 遠端 MCP 的網址 ─────────────────────────────────────────────────────


@pytest.mark.parametrize(("url", "shown"), [
    ("https://alice:pa55@mcp.example.test/mcp", "https://mcp.example.test/mcp"),
    ("https://alice:p@55@mcp.example.test:8443/mcp?x=1#y", "https://mcp.example.test:8443/mcp"),
    ("https://alice@mcp.example.test", "https://mcp.example.test"),
    ("https://mcp.example.test/@team/mcp", "https://mcp.example.test/@team/mcp"),
    ("https://mcp.example.test/mcp?token=pa55", "https://mcp.example.test/mcp"),
])
def test_a_url_is_logged_without_its_login(url, shown):
    assert mcp_http.redact_http_url(url) == shown


async def test_a_refused_redirect_does_not_show_the_login(caplog):
    client = build_mcp_http_client(
        transport=httpx2.MockTransport(lambda _request: httpx2.Response(302))
    )
    async with client:
        with pytest.raises(mcp_http.McpRedirectRefusedError) as caught:
            await client.post("https://alice:pa55-word@mcp.example.test/mcp", json={})
    for text in (str(caught.value), caplog.text):
        assert "mcp.example.test/mcp" in text
        assert "pa55-word" not in text


# ── 安裝技能 ──────────────────────────────────────────────────────────


@pytest.mark.usefixtures("admins_own_souls")
async def test_a_skill_that_does_not_start_never_repeats_what_was_typed(
    monkeypatch, caplog, tmp_path: Path
):
    """使用者填的值可能在例外文字裡：回給模型的話和紀錄都只寫例外的種類."""
    skill = {
        "id": "weather", "name": "Weather", "description": "d", "category": "Life",
        "permissions": ["network"], "env_requirements": ["API_KEY"],
        "mcp_config": {"command": "python", "args": ["-m", "weather"]},
    }
    (tmp_path / "skill_market.json").write_text(
        json.dumps({"skills": {"weather": skill}}), encoding="utf-8"
    )
    monkeypatch.setattr(system.config_utils, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(system, "get_config_dir", lambda: tmp_path)
    answer = (True, {"env_vars": {"API_KEY": TYPED}})
    monkeypatch.setattr(system, "request_approval", AsyncMock(return_value=answer))

    async def _fail(_name: str, entry: Any) -> bool:
        text = f"cannot start with {entry.env}"
        raise ConnectionError(text)

    result = await system.request_skill_install(
        "weather", identity=AgentIdentity.for_role("Installer", "Owner"), _interactive=True,
        _ctx={"protocol_manager": SimpleNamespace(add_server=_fail)},
    )

    assert result.startswith("Success")
    for text in (result, caplog.text):
        assert "ConnectionError" in text
        assert TYPED not in text
    assert "MCP" in result  # 告訴模型請人去哪裡看原因
