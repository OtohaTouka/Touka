"""MCP 清單裡一台寫錯：其他台照常載入與存檔，寫錯的那台只有點名才刪（ADR-0361）.

以前的樣子：設定頁把整份回成空的，接著存檔就刪掉全部；有些寫錯的方式還讓載入程式把每一台都停用。
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
import src.main as main_module
from fastapi import FastAPI
from fastapi.testclient import TestClient
from src.models.identity import AgentIdentity
from src.protocols.registry import ProtocolRegistry
from src.routers import mcp
from src.services import settings_snapshot_service as snapshots
from src.services.identity_router import get_verified_identity
from src.services.mcp_hub_service import MCPHubService
from src.services.mcp_isolation_store import McpIsolationStore
from src.services.skill_service import skill_service
from src.utils import config_utils
from src.utils.secrets import MASK

if TYPE_CHECKING:
    from pathlib import Path

ADMIN = AgentIdentity.for_role(agent_id="AdminUser", role="admin", is_human=True)
HIDDEN = "sk-very-secret-key"
GOOD = {"command": "node", "args": ["good.js"], "env": {"TOKEN": HIDDEN}}

PAGE_ONLY: dict[str, tuple[Any, str]] = {
    "extra-key": ({"command": "npx", "args": ["x"], "type": "stdio"}, "type"),
    "semicolon": ({"command": f"npx; {HIDDEN}", "args": []}, "command"),
}
"""設定頁看不懂，但執行時照樣載入（和以前一樣）."""
NOT_LOADED: dict[str, tuple[Any, str]] = {
    "neither": ({"args": [HIDDEN]}, ""),
    "both": ({"command": "npx", "url": "https://example.com/mcp", "args": [HIDDEN]}, ""),
    "args-text": ({"command": "npx", "args": HIDDEN}, "args"),
    "env-number": ({"command": "npx", "args": [HIDDEN], "env": {"PORT": 80}}, "env.PORT"),
    "plain-http": ({"url": f"http://example.com/{HIDDEN}"}, "url"),
    "text": (HIDDEN, ""),
}
WRONG = {**PAGE_ONLY, **NOT_LOADED}


@pytest.fixture
def path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = tmp_path / "server_config.json"
    monkeypatch.setattr(config_utils, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(mcp, "get_mcp_config_path", lambda: config)
    monkeypatch.setattr(mcp, "notify_config_change", lambda *_a: None)
    monkeypatch.setattr(main_module.registry, "load_config", lambda: None)
    monkeypatch.setattr(main_module.protocol_manager, "initialize_all", AsyncMock())
    monkeypatch.setattr(skill_service, "sync_system_dispatcher", lambda: None)
    monkeypatch.setattr(snapshots, "_RELOADERS", {})
    return config


@pytest.fixture
def client(path: Path) -> TestClient:
    del path
    app = FastAPI()
    app.include_router(mcp.router)
    app.dependency_overrides[get_verified_identity] = lambda: ADMIN
    return TestClient(app, raise_server_exceptions=False)


def write(path: Path, **servers: Any) -> None:
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")


def saved(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))["mcpServers"]


# ── 載入 ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("how", WRONG)
def test_the_others_are_loaded(path: Path, how: str, caplog: pytest.LogCaptureFixture) -> None:
    write(path, broken=WRONG[how][0], good=GOOD)
    registry = ProtocolRegistry(str(path))

    with caplog.at_level(logging.INFO):
        registry.load_config()

    assert set(registry.servers) == ({"good", "broken"} if how in PAGE_ONLY else {"good"})
    assert HIDDEN not in caplog.text
    assert ("'broken'" in caplog.text) is (how in NOT_LOADED)


def test_a_broken_source_of_a_delegated_server_still_stops_everything(path: Path) -> None:
    """例外：委派授權的來源看不懂時不能猜，維持全部不載入（ADR-0361 決定 4）."""
    source = {
        "url": "https://mcp.example.test/mcp",
        "auth_mode": "oauth_user",
        "auth_profile_id": "interactive-profile",
    }
    target = {
        **source,
        "auth_mode": "oauth_client_credentials",
        "workload_authority_kind": "owner_delegation",
        "workload_delegation_id": "delegation-1",
        "workload_source_installation_id": "source",
    }
    registry = ProtocolRegistry(str(path))
    write(path, source=source, target=target, good=GOOD)
    registry.load_config()
    assert set(registry.servers) == {"source", "target", "good"}

    write(path, source={**source, "args": "x"}, target=target, good=GOOD)
    registry.load_config()

    assert registry.servers == {}


def test_the_tool_guide_lists_the_others(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(path, broken=HIDDEN, good=GOOD)
    seen: list[str] = []
    monkeypatch.undo()
    monkeypatch.setattr("src.services.skill_service.get_config_dir", lambda: path.parent)
    monkeypatch.setattr(
        "src.services.skill_service._xml_server_entry", lambda name, _cmd: seen.append(name) or name
    )

    skill_service.sync_system_dispatcher()

    assert seen == ["good"]


def test_a_file_that_is_not_json_still_loads_nothing(path: Path) -> None:
    path.write_text("{", encoding="utf-8")
    registry = ProtocolRegistry(str(path))

    registry.load_config()

    assert registry.servers == {}


# ── 設定頁讀取 ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("how", WRONG)
def test_the_page_shows_the_others_and_names_the_broken_one(
    path: Path, client: TestClient, how: str
) -> None:
    entry, where = WRONG[how]
    write(path, broken=entry, good=GOOD)

    reply = client.get("/mcp/ui/config")

    body = reply.json()
    assert list(body["mcpServers"]) == ["good"]
    assert body["mcpServers"]["good"]["env"] == {"TOKEN": MASK}
    (listed,) = body["invalid_servers"]
    assert (listed["name"], listed["where"]) == ("broken", where)
    assert listed["kind"]
    assert HIDDEN not in reply.text


def test_nothing_is_listed_when_every_entry_is_fine(path: Path, client: TestClient) -> None:
    write(path, good=GOOD)

    assert client.get("/mcp/ui/config").json()["invalid_servers"] == []


def test_another_key_next_to_the_list_does_not_empty_the_page(
    path: Path, client: TestClient
) -> None:
    document = {"$schema": "https://example.com/schema.json", "mcpServers": {"good": GOOD}}
    path.write_text(json.dumps(document), encoding="utf-8")

    assert list(client.get("/mcp/ui/config").json()["mcpServers"]) == ["good"]
    client.post("/mcp/ui/config", json={"mcpServers": {"good": {**GOOD, "env": {"TOKEN": MASK}}}})

    assert json.loads(path.read_text(encoding="utf-8")) == document


# ── 存檔 ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("how", WRONG)
def test_saving_keeps_the_broken_one_as_it_is(path: Path, client: TestClient, how: str) -> None:
    """舊分頁的請求沒有 ``remove_invalid``，也一樣保留."""
    write(path, broken=WRONG[how][0], good=GOOD)
    posted = {"good": {**GOOD, "env": {"TOKEN": MASK}}, "new": {"command": "npx", "args": ["n"]}}

    reply = client.post("/mcp/ui/config", json={"mcpServers": posted})

    assert reply.status_code == 200, reply.text
    after = saved(path)
    assert set(after) == {"broken", "good", "new"}
    assert after["broken"] == WRONG[how][0]
    assert after["good"]["env"] == {"TOKEN": HIDDEN}


@pytest.mark.parametrize("how", WRONG)
def test_the_broken_one_goes_only_when_it_is_named(
    path: Path, client: TestClient, how: str
) -> None:
    write(path, broken=WRONG[how][0], good=GOOD)
    body = {"mcpServers": {"good": GOOD}, "remove_invalid": ["broken"]}

    assert client.post("/mcp/ui/config", json=body).status_code == 200

    assert set(saved(path)) == {"good"}


def test_a_working_entry_cannot_be_removed_by_calling_it_broken(
    path: Path, client: TestClient
) -> None:
    """``remove_invalid`` 只認伺服器自己判斷看不懂的；好的那台照一般的存檔規則."""
    write(path, good=GOOD, other=GOOD)
    body = {"mcpServers": {"good": GOOD, "other": GOOD}, "remove_invalid": ["other"]}

    client.post("/mcp/ui/config", json=body)

    assert set(saved(path)) == {"good", "other"}


@pytest.mark.parametrize("how", WRONG)
def test_posting_the_same_name_repairs_it(path: Path, client: TestClient, how: str) -> None:
    write(path, broken=WRONG[how][0], good=GOOD)
    fixed = {"command": "npx", "args": ["fixed"]}

    reply = client.post("/mcp/ui/config", json={"mcpServers": {"good": GOOD, "broken": fixed}})

    assert reply.status_code == 200, reply.text
    assert saved(path)["broken"]["args"] == ["fixed"]
    assert client.get("/mcp/ui/config").json()["invalid_servers"] == []


def test_repairing_keeps_the_tool_limits_that_can_be_read(path: Path, client: TestClient) -> None:
    """修好一台不能順便打開原本關掉的工具."""
    limits = {"enabled_tools": ["read"], "disabled_tools": ["write"]}
    write(path, broken={"command": "npx", "args": [], "type": "stdio", **limits})

    client.post("/mcp/ui/config", json={"mcpServers": {"broken": {"command": "npx", "args": []}}})

    after = saved(path)["broken"]
    assert (after["enabled_tools"], after["disabled_tools"]) == (["read"], ["write"])


@pytest.mark.parametrize(
    "limit",
    [
        {"disabled_tools": "create_refund"},
        {"disabled_tools": ["create_refund", 5]},
        {"enabled_tools": "read"},
        {"enabled_tools": ["read", None]},
        {"vault_jail_arg": 5},
        {"capability_policy": ["sampling"]},
    ],
    ids=lambda limit: f"{next(iter(limit))}-{type(next(iter(limit.values()))).__name__}",
)
def test_a_limit_written_wrong_is_never_dropped(
    path: Path, client: TestClient, limit: dict[str, Any]
) -> None:
    """限制寫錯型別時不能當成沒有限制：那台會開始跑，而且工具全開.

    舊分頁也會走到這裡：頁面先開著、有人手改了檔，接著在頁面切換別台，同名的會一起送來。
    """
    write(path, broken={"command": "npx", "args": [], **limit}, good=GOOD)
    before = path.read_bytes()
    stale = {"command": "npx", "args": [], "enabled_tools": None, "disabled_tools": []}

    reply = client.post("/mcp/ui/config", json={"mcpServers": {"good": GOOD, "broken": stale}})

    detail = reply.json()["detail"]
    assert (reply.status_code, detail["code"]) == (409, "CONFIG_UNREADABLE")
    assert detail["where"].startswith(f"mcpServers.broken.{next(iter(limit))}")
    assert path.read_bytes() == before


def test_one_bad_value_does_not_clear_the_other_keys(path: Path, client: TestClient) -> None:
    write(path, broken={"command": "npx", "args": [], "env": {"TOKEN": HIDDEN, "PORT": 80}})
    stale = {"command": "npx", "args": [], "env": {"TOKEN": MASK, "PORT": MASK}}

    reply = client.post("/mcp/ui/config", json={"mcpServers": {"broken": stale}})

    assert reply.status_code == 200, reply.text
    assert saved(path)["broken"]["env"] == {"TOKEN": HIDDEN, "PORT": "80"}


@pytest.mark.parametrize("sent", ["another", "itself"])
def test_the_isolation_record_stays(path: Path, client: TestClient, sent: str) -> None:
    """紀錄說它是代理人自己建的；弄丟了會被當成第三方，隔離變寬."""
    service = MCPHubService(hub_path=str(path.parent / "hub.json"), config_path=str(path))
    for name in ("broken", "gone"):
        service.register_server(name, "python", ["s.py"])
    store = McpIsolationStore(path.parent)
    before = store.load().records["broken"]
    document = json.loads(path.read_text(encoding="utf-8"))
    document["mcpServers"]["broken"]["type"] = "stdio"
    path.write_text(json.dumps(document), encoding="utf-8")
    body = (
        {"good": GOOD} if sent == "another" else {"broken": {"command": "python", "args": ["s.py"]}}
    )

    assert client.post("/mcp/ui/config", json={"mcpServers": body}).status_code == 200

    after = store.load().records
    assert after["broken"] == before
    assert "gone" not in after


# ── 其他寫入者：一台帶 ``type`` 不能擋住它們 ───────────────────────────────────


def test_creating_and_importing_still_work_next_to_a_broken_one(path: Path) -> None:
    broken = PAGE_ONLY["extra-key"][0]
    write(path, broken=broken, good=GOOD)
    service = MCPHubService(hub_path=str(path.parent / "hub.json"), config_path=str(path))

    service.register_server("made", "python", ["s.py"])
    sections = {"mcp_servers": {"data": {"mcpServers": {"imported": {"command": "npx"}}}}}
    snapshots.apply_snapshot(
        {
            "schema_version": snapshots.SCHEMA_VERSION,
            "export_kind": snapshots.EXPORT_KIND,
            "manifest": {"sha256": snapshots._canonical_sha256(sections)},
            "sections": sections,
        }
    )

    after = saved(path)
    assert set(after) == {"broken", "good", "made", "imported"}
    assert after["broken"] == broken
