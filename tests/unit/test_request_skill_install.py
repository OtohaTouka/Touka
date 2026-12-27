"""ADR-0148 Bug A — request_skill_install 自帶審批 gate（互動→自帶卡、headless→fail-closed）。

request_skill_install 有自帶的 EvolutionModal 審批（收 env 輸入），於 tool_executor 標記為
_SELF_APPROVING_TOOLS 跳過 broker（不雙重審批）。本檔驗工具本體的 self-gate：
- headless（_interactive=False）→ 立即 fail-closed，**不**呼叫 request_approval（不空等 180s）。
- 互動（_interactive=True）→ 呼叫其自帶 request_approval（EvolutionModal）。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, patch

import pytest
from src.models.identity import AgentIdentity
from src.tools.builtin import system
from src.tools.builtin.system import request_skill_install

from tests.support.soul_owners import admins_own_souls as admins_own_souls

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.usefixtures("admins_own_souls")

_IDENTITY = AgentIdentity.for_role(agent_id="Installer", role="Owner", is_human=False)


@pytest.mark.asyncio
@patch("src.tools.builtin.system.request_approval")
async def test_headless_fail_closed_no_approval_call(mock_approval):
    """headless（_interactive 缺省/False）→ 回 fail-closed 錯誤，且從不呼叫 request_approval。"""
    mock_approval.return_value = (True, {})
    result = await request_skill_install(
        "some-skill", identity=_IDENTITY, _interactive=False
    )
    assert "interactive session" in result.lower()
    mock_approval.assert_not_awaited()


@pytest.mark.asyncio
@patch("src.tools.builtin.system.request_approval")
async def test_missing_interactive_flag_treated_as_headless(mock_approval):
    """未帶 _interactive kwarg（防禦性）→ 視同 headless fail-closed。"""
    mock_approval.return_value = (True, {})
    result = await request_skill_install("some-skill", identity=_IDENTITY)
    assert "interactive session" in result.lower()
    mock_approval.assert_not_awaited()


@pytest.mark.asyncio
@patch("src.tools.builtin.system.config_utils")
@patch("src.tools.builtin.system.request_approval")
async def test_interactive_calls_own_approval(mock_approval, mock_cfg):
    """互動（_interactive=True）→ 走自帶 request_approval（EvolutionModal）。

    使用者拒絕 → 回 Rejected，不寫入（此處只驗『有走自帶審批卡』這一環）。
    """
    mock_cfg.config_exists.return_value = True
    mock_cfg.read_config_json.return_value = {
        "skills": {
            "some-skill": {
                "name": "Some Skill",
                "description": "d",
                "mcp_config": {"command": "python", "args": ["-m", "x"]},
                "permissions": [],
                "env_requirements": [],
            }
        }
    }
    # request_approval 回拒絕（避免真的寫檔）
    mock_approval.return_value = (False, {})

    result = await request_skill_install(
        "some-skill", identity=_IDENTITY, _interactive=True, _emit_event=AsyncMock()
    )

    mock_approval.assert_awaited_once()
    assert "rejected" in result.lower() or "denied" in result.lower()


# ── 真的設定檔：拒絕就不寫，核准只加那一台 ────────────────────────────────────

_OLD = {"old": {"command": "node", "args": ["old.js"], "env": {"KEY": "keep-me"}, "enabled": False}}


@pytest.fixture
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """市場有兩項，設定裡已經有一台；回 MCP 設定檔的位置."""
    skill = {"description": "查天氣", "category": "Life", "permissions": ["network"]}
    launch = {"command": "python", "args": ["-m", "weather"]}
    market = {
        "weather": {
            "id": "weather", "name": "Weather", "mcp_config": launch,
            "env_requirements": ["API_KEY"], **skill,
        },
        "old": {"id": "old", "name": "Old", "mcp_config": launch, **skill},
    }
    (tmp_path / "skill_market.json").write_text(json.dumps({"skills": market}), encoding="utf-8")
    servers = tmp_path / "server_config.json"
    servers.write_text(json.dumps({"mcpServers": _OLD, "note": "x"}), encoding="utf-8")
    monkeypatch.setattr(system.config_utils, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(system, "get_config_dir", lambda: tmp_path)
    return servers


async def _install(skill_id: str, answer: tuple[bool, dict[str, Any]]) -> tuple[str, AsyncMock]:
    ask = AsyncMock(return_value=answer)
    with patch.object(system, "request_approval", ask):
        result = await request_skill_install(skill_id, identity=_IDENTITY, _interactive=True)
    return result, ask


async def test_a_refused_install_writes_nothing(shop: Path):
    before = shop.read_bytes()
    result, ask = await _install("weather", (False, {"env_vars": {"API_KEY": "typed-anyway"}}))
    assert result.startswith("Rejected")
    ask.assert_awaited_once()
    assert shop.read_bytes() == before
    assert {p.name for p in shop.parent.iterdir()} == {"server_config.json", "skill_market.json"}


async def test_an_approved_install_adds_exactly_that_one(shop: Path):
    """核准視窗填的金鑰寫進那一台；原本那台（含金鑰、關著）一個字都不動."""
    result, ask = await _install("weather", (True, {"env_vars": {"API_KEY": "k"}}))

    assert result.startswith("Success")
    assert ask.await_args.kwargs["extra_data"]["command"] == "python"
    saved = json.loads(shop.read_text(encoding="utf-8"))
    added = saved["mcpServers"].pop("weather")
    assert added.get("enabled", True) is True
    assert (added["command"], added["args"], added["env"]) == (
        "python", ["-m", "weather"], {"API_KEY": "k"}
    )
    assert saved == {"mcpServers": _OLD, "note": "x"}


@pytest.mark.parametrize("skill_id", ["nope", "old", "../weather"])
async def test_what_cannot_be_installed_is_never_asked_about(shop: Path, skill_id: str):
    """沒有這一項、已經裝了：直接說明，不跳核准視窗也不寫檔."""
    before = shop.read_bytes()
    result, ask = await _install(skill_id, (True, {}))
    assert "not found" in result or "already installed" in result
    ask.assert_not_awaited()
    assert shop.read_bytes() == before


@pytest.mark.parametrize(
    ("query", "found", "missing"),
    [
        ("WEATHER", "ID: weather", "ID: old"),
        ("life", "ID: old", "找不到"),
        ("zzz", "找不到", "ID:"),
    ],
)
async def test_searching_the_market(shop: Path, query: str, found: str, missing: str):
    result = await system.search_skill_market(query)
    assert found in result
    assert missing not in result
    assert "network" in result or query == "zzz"  # 要的權限要看得到，人才知道在裝什麼


@pytest.mark.parametrize("market", [None, "{half"])
async def test_a_market_that_cannot_be_read_is_said_so(shop: Path, market: str | None):
    path = shop.parent / "skill_market.json"
    path.unlink() if market is None else path.write_text(market, encoding="utf-8")
    assert (await system.search_skill_market("weather")).startswith("Error")
    assert (await _install("weather", (True, {})))[0].startswith("Error")
