"""MCP 的網址、程式或名稱換了，存好的金鑰不會跟過去；設定頁與錯誤訊息也看不到（ADR-0361）.

走 ``POST /mcp/ui/config``；設定檔與隔離紀錄都在暫存區，金鑰都是編的，沒有真的連線。
"""

from __future__ import annotations

import copy
import json
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import httpx2
import pytest
import src.main as main_module
from fastapi import FastAPI
from fastapi.testclient import TestClient
from src.models.identity import AgentIdentity
from src.protocols.manager import ProtocolManager
from src.protocols.mcp import client as mcp_client
from src.protocols.mcp.http_client import build_mcp_http_client
from src.protocols.registry import ProtocolRegistry, ProtocolServerConfig
from src.routers import mcp
from src.services.identity_router import get_verified_identity
from src.services.mcp_isolation_store import McpIsolationStore, assign, bound_of
from src.services.skill_service import skill_service
from src.utils.secrets import MASK

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

ADMIN = AgentIdentity.for_role(agent_id="AdminUser", role="admin", is_human=True)
ADMIN_AS_SOUL = AgentIdentity.for_role(agent_id="AgentAlpha", role="admin", is_human=False)
DEBUGGER = AgentIdentity.for_role(agent_id="DebugAgent", role="Debugger")

KEY = "synthetic-mcp-key-1"
HEADER_KEY = "synthetic-mcp-key-2"
NEW_KEY = "synthetic-mcp-key-3"
OLD_SITE = "https://mcp.example.test/mcp"
NEW_SITE = "https://other.example.test/mcp"

LOCAL = {
    "command": "npx",
    "args": ["-y", "@acme/files"],
    "env": {"API_KEY": KEY, "DEBUG": "1"},
    "enabled": True,
}
REMOTE = {
    "url": OLD_SITE,
    "headers": {"Authorization": "Bearer ${MCP_AUTHORIZATION}", "X-Api": HEADER_KEY},
    "env": {"MCP_AUTHORIZATION": KEY},
    "enabled": True,
}
PLAIN = {"command": "node", "args": ["plain.js"], "env": {"DEBUG": "1"}, "enabled": True}

type Edit = Callable[[dict[str, Any]], None]


@pytest.fixture
def path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = tmp_path / "server_config.json"
    monkeypatch.setattr(mcp, "get_mcp_config_path", lambda: config)
    monkeypatch.setattr(mcp, "notify_config_change", lambda *_a: None)
    monkeypatch.setattr(main_module.registry, "load_config", lambda: None)
    monkeypatch.setattr(main_module.protocol_manager, "initialize_all", AsyncMock())
    monkeypatch.setattr(skill_service, "sync_system_dispatcher", lambda: None)
    return config


@pytest.fixture
def client(path: Path) -> TestClient:
    del path
    app = FastAPI()
    app.include_router(mcp.router)
    app.dependency_overrides[get_verified_identity] = lambda: ADMIN
    return TestClient(app, raise_server_exceptions=False)


def seed(path: Path, **servers: dict[str, Any]) -> None:
    """寫好設定檔，每一台都有一筆人類裝的紀錄."""
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    store = McpIsolationStore(path.parent)
    for name, entry in servers.items():
        store.mutate(assign(name, "manual", bound_of(entry), fresh=True))


def saved(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))["mcpServers"]


def files(path: Path) -> dict[str, bytes]:
    return {item.name: item.read_bytes() for item in path.parent.iterdir()}


def page(client: TestClient) -> dict[str, Any]:
    """設定頁讀到的清單：存檔時整份送回，金鑰是遮罩."""
    return client.get("/mcp/ui/config").json()["mcpServers"]


def post(client: TestClient, who: AgentIdentity, servers: dict[str, Any]) -> httpx2.Response:
    client.app.dependency_overrides[get_verified_identity] = lambda: who
    return client.post("/mcp/ui/config", json={"mcpServers": servers})


def assert_refused(reply: httpx2.Response, names: str) -> None:
    detail = reply.json()["detail"]
    assert (reply.status_code, detail["code"]) == (409, "SECRET_REENTRY_REQUIRED")
    assert detail["names"] == names
    assert KEY not in reply.text and HEADER_KEY not in reply.text


# ── 換了對象 ───────────────────────────────────────────────────────────────────


def _to_remote(entry: dict[str, Any]) -> None:
    entry.update(command=None, args=[], url=NEW_SITE)


def _to_local(entry: dict[str, Any]) -> None:
    entry.update(command="node", args=["x.js"], url=None, headers=None)


MOVES: dict[str, tuple[str, Edit]] = {
    "address": ("remote", lambda e: e.update(url=NEW_SITE)),
    "path": ("remote", lambda e: e.update(url=f"{OLD_SITE}/other")),
    "host-header": ("remote", lambda e: e["headers"].update(host="other.example.test")),
    "to-remote": ("local", _to_remote),
    "to-local": ("remote", _to_local),
}
PROGRAM_CHANGES: dict[str, tuple[str, Edit]] = {
    "command": ("local", lambda e: e.update(command="node")),
    "args": ("local", lambda e: e.update(args=["-y", "@other/files"])),
    "env-added": ("local", lambda e: e["env"].update(NODE_OPTIONS="--require ./x.js")),
    "env-changed": ("local", lambda e: e["env"].update(DEBUG="2")),
    "env-removed": ("local", lambda e: e["env"].pop("DEBUG")),
    "header-added": ("remote", lambda e: e["headers"].update({"X-Other": "1"})),
}
REFUSED = [
    pytest.param(who, *MOVES[how], id=f"{who.agent_id}-{how}")
    for who in (ADMIN, DEBUGGER)
    for how in MOVES
] + [
    pytest.param(DEBUGGER, *PROGRAM_CHANGES[how], id=f"DebugAgent-{how}")
    for how in PROGRAM_CHANGES
]


@pytest.mark.parametrize(("who", "name", "edit"), REFUSED)
def test_the_old_keys_do_not_go_to_something_else(
    path: Path, client: TestClient, who: AgentIdentity, name: str, edit: Edit
) -> None:
    """設定檔與隔離紀錄都一個位元組不變：拒絕要在寫任何一個檔之前."""
    seed(path, local=LOCAL, remote=REMOTE, plain=PLAIN)
    before = files(path)
    servers = page(client)
    edit(servers[name])

    assert_refused(post(client, who, servers), name)

    assert files(path) == before


def test_a_value_hidden_because_a_header_uses_it_stays_hidden_from_an_agent(
    path: Path, client: TestClient
) -> None:
    """名稱與內容都不像金鑰、只因為標頭用到才遮的值：代理人不能靠改標頭讓它變成看得到."""
    gate = {"url": OLD_SITE, "headers": {"X-Gate": "${GATE_ID}"}, "env": {"GATE_ID": "4821-77"}}
    seed(path, gate=gate)
    servers = page(client)
    assert servers["gate"]["env"] == {"GATE_ID": MASK}
    servers["gate"]["headers"] = {}

    assert_refused(post(client, DEBUGGER, servers), "gate")

    assert "4821-77" not in client.get("/mcp/ui/config").text


@pytest.mark.parametrize("guess", [KEY, "0000"], ids=["right", "wrong"])
def test_an_agent_cannot_find_a_key_by_trying(path: Path, client: TestClient, guess: str) -> None:
    """猜對和猜錯的回答一樣，檔案都不變."""
    seed(path, local={**LOCAL, "env": {"DB_PASS": KEY, "API_KEY": HEADER_KEY}})
    before = files(path)
    servers = page(client)
    servers["local"]["env"]["DB_PASS"] = guess

    assert_refused(post(client, DEBUGGER, servers), "local")

    assert files(path) == before


@pytest.mark.parametrize("who", [ADMIN, DEBUGGER], ids=["admin", "debugger"])
def test_dots_typed_into_part_of_a_value_are_not_saved_as_the_key(
    path: Path, client: TestClient, who: AgentIdentity
) -> None:
    seed(path, remote=REMOTE)
    before = files(path)
    servers = page(client)
    servers["remote"]["headers"]["X-Api"] = f"Bearer {MASK}"

    assert_refused(post(client, who, servers), "remote")

    assert files(path) == before


def test_every_refused_server_is_named_at_once(path: Path, client: TestClient) -> None:
    seed(path, zeta=REMOTE, alpha=REMOTE, plain=PLAIN)
    servers = page(client)
    for name in ("zeta", "alpha"):
        servers[name]["url"] = NEW_SITE

    assert_refused(post(client, ADMIN, servers), "alpha, zeta")


ONE_SECRET = {
    "env": {"command": "npx", "args": [], "env": {"API_KEY": KEY}},
    "authorization": {**REMOTE, "headers": {"X-Key": "${MCP_AUTHORIZATION}"}},
    "header": {"url": OLD_SITE, "headers": {"X-Api": HEADER_KEY}},
}


@pytest.mark.parametrize("where", ONE_SECRET)
def test_a_renamed_server_needs_its_keys_again(
    path: Path, client: TestClient, where: str
) -> None:
    seed(path, before=ONE_SECRET[where], plain=PLAIN)
    untouched = files(path)
    servers = page(client)
    servers["after"] = servers.pop("before")

    assert_refused(post(client, ADMIN, servers), "after")
    assert files(path) == untouched

    text = json.dumps(servers, ensure_ascii=False).replace(MASK, NEW_KEY)
    assert post(client, ADMIN, json.loads(text)).status_code == 200
    after = saved(path)
    assert set(after) == {"after", "plain"}
    part = "headers" if where == "header" else "env"
    assert list(after["after"][part].values()) == [NEW_KEY]


def test_a_mask_with_a_space_after_it_is_still_a_mask(path: Path, client: TestClient) -> None:
    seed(path, local=LOCAL, remote=REMOTE)
    servers = page(client)
    servers["local"]["env"]["API_KEY"] = f"{MASK} "
    servers["remote"]["headers"]["X-Api"] = f" {MASK}"

    assert post(client, ADMIN, servers).status_code == 200

    assert saved(path)["local"]["env"] == LOCAL["env"]
    assert saved(path)["remote"]["headers"] == REMOTE["headers"]


# ── 設定頁看得到什麼 ───────────────────────────────────────────────────────────


def test_the_page_never_shows_a_key(path: Path, client: TestClient) -> None:
    env = {
        "MCP_AUTHORIZATION": KEY,
        "DB_PASS": KEY,
        "DEBUG": "1",
        "OAUTH_AUTHORIZATION_URL": "https://login.example.test/authorize",
    }
    seed(path, remote={**REMOTE, "env": env})

    reply = client.get("/mcp/ui/config")

    shown = reply.json()["mcpServers"]["remote"]
    assert KEY not in reply.text and HEADER_KEY not in reply.text
    assert shown["env"] == {**env, "MCP_AUTHORIZATION": MASK, "DB_PASS": MASK}
    assert shown["headers"] == {**REMOTE["headers"], "X-Api": MASK}


# ── 修好看不懂的條目 ───────────────────────────────────────────────────────────


def test_repairing_a_server_keeps_its_headers_and_the_values_written_as_numbers(
    path: Path, client: TestClient
) -> None:
    """手改設定檔時把 ``"80"`` 寫成 ``80`` 很常見；舊分頁再存一次不能弄丟它."""
    broken = {
        "url": OLD_SITE,
        "headers": {"X-Api": HEADER_KEY, "X-Token": 7},
        "env": {"API_KEY": KEY, "PIN_TOKEN": 918273, "ON_TOKEN": True, "BAD_TOKEN": ["x"]},
    }
    seed(path, broken=broken)
    stale = {
        "url": OLD_SITE,
        "headers": {"X-Api": MASK, "X-Token": MASK},
        "env": {"API_KEY": MASK, "PIN_TOKEN": MASK, "ON_TOKEN": MASK},
    }

    reply = post(client, ADMIN, {"broken": stale})

    assert reply.status_code == 200, reply.text
    after = saved(path)["broken"]
    assert after["headers"] == {"X-Api": HEADER_KEY, "X-Token": "7"}
    assert after["env"] == {"API_KEY": KEY, "PIN_TOKEN": "918273", "ON_TOKEN": "true"}


def test_a_number_in_one_server_does_not_block_switching_another(
    path: Path, client: TestClient
) -> None:
    seed(path, local=LOCAL, other={**LOCAL, "env": {"API_KEY": 918273}})
    entry = {"command": "npx", "args": LOCAL["args"], "env": {"API_KEY": MASK}}
    servers = {"local": {**entry, "enabled": False}, "other": entry}

    reply = post(client, ADMIN, servers)

    assert reply.status_code == 200, reply.text
    assert saved(path)["local"]["enabled"] is False
    assert saved(path)["other"]["env"] == {"API_KEY": "918273"}


# ── 真的連出去時 ───────────────────────────────────────────────────────────────


async def _requests(path: Path, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """照設定檔連每一台，回傳假傳輸層收到的（主機, 全部標頭）."""
    seen: list[tuple[str, str]] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        seen.append((request.url.host, str(sorted(request.headers.items()))))
        return httpx2.Response(500)

    def factory(**kwargs: Any) -> httpx2.AsyncClient:
        return build_mcp_http_client(**{**kwargs, "transport": httpx2.MockTransport(answer)})

    monkeypatch.setattr(mcp_client, "build_mcp_http_client", factory)
    registry = ProtocolRegistry(str(path))
    registry.load_config()
    for config in registry.servers.values():
        with pytest.raises(Exception):  # noqa: B017, PT011 - 假的對方一律回 500，型別由 SDK 決定
            await mcp_client.connect_mcp_server(config, read_timeout_seconds=5.0)
    return seen


async def test_the_new_site_never_receives_the_old_keys(
    path: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(path, remote=REMOTE)
    servers = page(client)
    assert post(client, ADMIN, servers).status_code == 200
    ((host, headers),) = await _requests(path, monkeypatch)
    assert host == "mcp.example.test"
    assert KEY in headers and HEADER_KEY in headers  # 沒改網址：金鑰照樣送得到

    moved = copy.deepcopy(servers)
    moved["remote"]["url"] = NEW_SITE
    post(client, ADMIN, moved)
    assert {host for host, _headers in await _requests(path, monkeypatch)} == {"mcp.example.test"}

    moved["remote"]["env"]["MCP_AUTHORIZATION"] = NEW_KEY
    moved["remote"]["headers"]["X-Api"] = NEW_KEY
    assert post(client, ADMIN, moved).status_code == 200
    ((host, headers),) = await _requests(path, monkeypatch)
    assert host == "other.example.test" and NEW_KEY in headers
    assert KEY not in headers and HEADER_KEY not in headers


# ── 錯誤訊息 ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({"url": OLD_SITE, "headers": {"X-Api": HEADER_KEY}}, f"401 for {HEADER_KEY}"),
        (
            {"url": OLD_SITE, "headers": {"Authorization": f"Basic {HEADER_KEY}"}},
            f"bad credentials {HEADER_KEY}",
        ),
        ({"command": "x", "args": ["--api-key", HEADER_KEY]}, f"key {HEADER_KEY} refused"),
        ({"command": "x", "args": [f"--token={HEADER_KEY}"]}, f"key {HEADER_KEY} refused"),
        ({"command": "x", "args": [f"--password=${HEADER_KEY}"]}, f"bad ${HEADER_KEY}"),
    ],
    ids=["header", "basic-header", "flag", "flag-with-equals", "starts-with-a-sign"],
)
def test_error_messages_hide_the_headers_and_the_arguments(
    config: dict[str, Any], message: str
) -> None:
    registry = ProtocolRegistry("__no_such_mcp_config__.json")
    registry.servers = {"s": ProtocolServerConfig(**config)}

    out = ProtocolManager(registry)._sanitize_for("s", message)

    assert HEADER_KEY not in out and "<redacted>" in out


# ── 對照：這些和以前一樣 ───────────────────────────────────────────────────────


@pytest.mark.parametrize("who", [ADMIN, ADMIN_AS_SOUL], ids=["admin", "admin-as-soul"])
@pytest.mark.parametrize("how", PROGRAM_CHANGES)
def test_a_person_may_change_the_program_or_a_header_and_keep_the_keys(
    path: Path, client: TestClient, who: AgentIdentity, how: str
) -> None:
    seed(path, local=LOCAL, remote=REMOTE)
    servers = page(client)
    name, edit = PROGRAM_CHANGES[how]
    edit(servers[name])

    reply = post(client, who, servers)

    assert reply.status_code == 200, reply.text
    assert saved(path)["local"]["env"]["API_KEY"] == KEY
    assert saved(path)["remote"]["headers"].items() >= REMOTE["headers"].items()


@pytest.mark.parametrize("who", [ADMIN, DEBUGGER], ids=["admin", "debugger"])
@pytest.mark.parametrize(
    "change",
    [{}, {"enabled": False}, {"enabled_tools": ["read"]}, {"disabled_tools": ["delete"]}],
    ids=["nothing", "switched-off", "allowed-tools", "blocked-tools"],
)
def test_everyday_saves_keep_the_keys(
    path: Path, client: TestClient, who: AgentIdentity, change: dict[str, Any]
) -> None:
    seed(path, local=LOCAL, remote=REMOTE)
    records = McpIsolationStore(path.parent).load().records
    servers = page(client)
    for entry in servers.values():
        entry.update(change)

    reply = post(client, who, servers)

    assert reply.status_code == 200, reply.text
    after = saved(path)
    assert after["local"].items() >= {**LOCAL, **change}.items()
    assert after["remote"].items() >= {**REMOTE, **change}.items()
    assert McpIsolationStore(path.parent).load().records == records


def test_renaming_a_server_without_keys_just_works(path: Path, client: TestClient) -> None:
    seed(path, before=PLAIN)
    servers = page(client)

    assert post(client, ADMIN, {"after": servers["before"]}).status_code == 200

    assert set(saved(path)) == {"after"}
