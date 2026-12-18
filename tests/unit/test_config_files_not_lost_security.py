"""設定檔讀不出來時不寫回：舊的連線金鑰、MCP 與機器人設定不能被蓋掉（ADR-0361）.

每個「讀了會再寫回」的入口都從對外的介面進去，檢查三件事：檔案逐位元不變、回固定的錯誤、
錯誤裡沒有檔案內容。「內容壞了」與「暫時讀不到」是兩種錯誤：前者要人修檔，後者稍後再試。
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.routers import bots, connections, group_settings, mcp
from src.services import settings_snapshot_service as snapshots
from src.services.agent_service import AgentService
from src.services.bot_service import bot_service
from src.services.identity_router import get_verified_identity
from src.services.mcp_hub_service import MCPHubService
from src.services.permission_service import permission_service
from src.tools.builtin import system as system_tools
from src.utils import config_utils

if TYPE_CHECKING:
    from collections.abc import Callable

OWNER = AgentIdentity.for_role(agent_id="OwnerUser", role="Owner", is_human=True)
SOUL = AgentIdentity.for_role(agent_id="Installer", role="Owner", is_human=False)
HIDDEN = "sk-very-secret-key"
"""放進每個壞檔裡的字；任何錯誤訊息都不能出現它。"""

CONNECTION = {"id": "old", "name": "Old", "url": "https://old.example/v1", "apiKey": HIDDEN}
BOT = {"id": "b1", "token": HIDDEN, "agent_id": "Aria", "enabled": True}
SERVER = {"command": "node", "args": ["a.js"], "env": {"TOKEN": HIDDEN}}
GOOD = {
    "connections.json": {"connections": [CONNECTION]},
    "bots.json": {"discord": [BOT], "telegram": []},
    "server_config.json": {"mcpServers": {"old": SERVER}},
    "group_whitelist.json": {"ToukaSoul": {"小愛": "Aria", HIDDEN: "Bea"}},
}
HUB_ENTRY = {
    "id": "curated-demo",
    "name": "Demo",
    "source": "curated",
    "command": "npx",
    "args": ["demo"],
}
MARKET = {
    "skills": {
        "weather": {
            "name": "Weather",
            "description": "d",
            "mcp_config": {"command": "npx", "args": ["w"]},
        }
    }
}
NEW_CONNECTION = {"id": "new", "name": "New", "url": "https://new.example/v1", "apiKey": "sk-new"}
NEW_BOT = {"id": "b2", "token": "t", "agent_id": "Aria", "enabled": False}


def _half(document: dict[str, Any]) -> bytes:
    """寫到一半就停的檔."""
    text = json.dumps(document, ensure_ascii=False)
    return text[: text.index(HIDDEN) + len(HIDDEN)].encode()


BROKEN: dict[str, Callable[[dict[str, Any]], bytes]] = {
    "half": _half,
    "not-utf8": lambda document: b"\xff\xfe" + json.dumps(document).encode("utf-16-le"),
    "a-list": lambda document: json.dumps([document]).encode(),
    "empty-file": lambda _document: b"",
}


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """全部設定檔指到 tmp，裡面都是好的；不碰真的服務."""
    for name, document in GOOD.items():
        (tmp_path / name).write_text(json.dumps(document), encoding="utf-8")
    (tmp_path / "mcp_hub.json").write_text(json.dumps({"hub": [HUB_ENTRY]}), encoding="utf-8")
    (tmp_path / "skill_market.json").write_text(json.dumps(MARKET), encoding="utf-8")
    monkeypatch.setattr(config_utils, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(connections, "CONFIG_PATH", str(tmp_path / "connections.json"))
    monkeypatch.setattr(connections.model_manager, "invalidate_custom_routes", lambda *_a: None)
    monkeypatch.setattr(bot_service, "config_path", tmp_path / "bots.json")
    monkeypatch.setattr(bot_service, "reload_bots", AsyncMock())
    monkeypatch.setattr(
        group_settings, "_get_whitelist_path", lambda: tmp_path / "group_whitelist.json"
    )
    monkeypatch.setattr(mcp, "get_mcp_config_path", lambda: tmp_path / "server_config.json")
    monkeypatch.setattr(mcp, "get_mcp_hub_path", lambda: tmp_path / "mcp_hub.json")
    monkeypatch.setattr(system_tools, "get_config_dir", lambda: tmp_path)
    monkeypatch.setattr(snapshots, "_RELOADERS", {})
    for module in (bots, connections, group_settings, mcp):
        monkeypatch.setattr(module, "notify_config_change", lambda *_a: None)
    return tmp_path


@pytest.fixture
def client(box: Path) -> TestClient:
    """只掛這幾個路由的小程式；``box`` 先把路徑指到 tmp."""
    del box
    app = FastAPI()
    for module in (bots, connections, group_settings, mcp):
        app.include_router(module.router)
    app.dependency_overrides[get_verified_identity] = lambda: OWNER
    return TestClient(app, raise_server_exceptions=False)


def lock(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """這個檔從現在起打不開（權限不對、或被別的程式占著）；存在不存在照樣查得到."""
    real = Path.open

    def _open(self: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if self == path and "r" in mode:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", _open)


PAGES = {
    "connections": ("connections.json", "/ui/connections", [NEW_CONNECTION]),
    "bots": ("bots.json", "/bots", {"discord": [NEW_BOT], "telegram": []}),
    "mcp": ("server_config.json", "/mcp/ui/config", {"mcpServers": {"new": {"command": "npx"}}}),
    "group": ("group_whitelist.json", "/group/whitelist", {"ToukaSoul": {"new": "Aria"}}),
}


@pytest.mark.parametrize("method", ["get", "post"])
@pytest.mark.parametrize("how", BROKEN)
@pytest.mark.parametrize("page", PAGES)
def test_a_settings_page_neither_hides_nor_overwrites_a_broken_file(
    box: Path, client: TestClient, page: str, how: str, method: str
) -> None:
    name, url, body = PAGES[page]
    (box / name).write_bytes(before := BROKEN[how](GOOD[name]))

    reply = client.get(url) if method == "get" else client.post(url, json=body)

    assert (box / name).read_bytes() == before
    detail = reply.json()["detail"]
    assert (reply.status_code, detail["code"]) == (409, "CONFIG_UNREADABLE")
    assert detail["file"] == name
    assert detail["where"]
    assert HIDDEN not in reply.text
    assert str(box) not in reply.text


@pytest.mark.parametrize("method", ["get", "post"])
@pytest.mark.parametrize("page", PAGES)
def test_a_file_that_cannot_be_opened_right_now_is_a_different_error(
    box: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch, page: str, method: str
) -> None:
    name, url, body = PAGES[page]
    before = (box / name).read_bytes()
    lock(monkeypatch, box / name)

    reply = client.get(url) if method == "get" else client.post(url, json=body)

    monkeypatch.undo()
    assert (box / name).read_bytes() == before
    assert reply.json()["detail"]["code"] == "PERSISTENCE_ERROR"


@pytest.mark.parametrize("page", PAGES)
def test_a_page_still_starts_from_nothing_when_there_is_no_file(
    box: Path, client: TestClient, page: str
) -> None:
    name, url, body = PAGES[page]
    (box / name).unlink()

    assert client.get(url).status_code == 200
    if page != "mcp":  # MCP 存檔要重載真的服務，見 test_mcp_broken_entry_security.py
        assert client.post(url, json=body).status_code == 200
        assert "new" in (box / name).read_text(encoding="utf-8") or page == "bots"


# ── 最外層是好的，裡面的形狀不對 ────────────────────────────────────────────────

BAD_INSIDE = {
    "connection-without-url": (
        "connections",
        {"connections": [CONNECTION, {"id": "x", "apiKey": HIDDEN}]},
        "connections[1].url",
    ),
    "connections-null": ("connections", {"connections": None, "note": HIDDEN}, "connections"),
    "connections-of-strings": ("connections", {"connections": [HIDDEN]}, "connections[0]"),
    "connections-misspelt": ("connections", {"connection": [CONNECTION]}, "connections"),
    "discord-text": ("bots", {"discord": HIDDEN, "telegram": []}, "discord"),
    "discord-null": ("bots", {"discord": None, "telegram": [BOT]}, "discord"),
    "telegram-of-strings": ("bots", {"discord": [BOT], "telegram": [HIDDEN]}, "telegram[0]"),
    "bots-misspelt": ("bots", {"discrod": [BOT]}, "discord"),
    "servers-list": ("mcp", {"mcpServers": [SERVER]}, "mcpServers"),
    "servers-misspelt": ("mcp", {"mcpservers": {"old": SERVER}}, "mcpServers"),
    "aliases-misspelt": ("group", {"ToukaSouls": {"小愛": HIDDEN}}, "ToukaSoul"),
    "aliases-text": ("group", {"ToukaSoul": HIDDEN}, "ToukaSoul"),
    "alias-number": ("group", {"ToukaSoul": {"小愛": 5}, "note": HIDDEN}, "ToukaSoul.小愛"),
}


@pytest.mark.parametrize("method", ["get", "post"])
@pytest.mark.parametrize("case", BAD_INSIDE)
def test_a_wrong_shape_inside_is_refused_the_same_way_by_reading_and_saving(
    box: Path, client: TestClient, case: str, method: str
) -> None:
    page, document, where = BAD_INSIDE[case]
    name, url, body = PAGES[page]
    (box / name).write_text(json.dumps(document), encoding="utf-8")
    before = (box / name).read_bytes()

    reply = client.get(url) if method == "get" else client.post(url, json=body)

    assert (box / name).read_bytes() == before
    detail = reply.json()["detail"]
    assert (detail["code"], detail["file"], detail["where"]) == ("CONFIG_UNREADABLE", name, where)
    assert HIDDEN not in reply.text


@pytest.mark.parametrize(
    "document",
    [
        {},
        {"discord": [BOT]},
        {"discord": [{"id": "b1", "token": HIDDEN, "agent_id": "Aria"}], "telegram": []},
        {"discord": [{"id": "b1", "token": HIDDEN, "agent_id": None}], "telegram": []},
    ],
    ids=["nothing", "one-platform", "no-enabled", "no-soul"],
)
def test_bot_settings_readable_today_stay_readable(
    box: Path, client: TestClient, document: dict[str, Any]
) -> None:
    """形狀檢查不能比以前嚴：手改的檔少寫幾個欄位照樣打得開，刪靈魂時也停得掉機器人."""
    (box / "bots.json").write_text(json.dumps(document), encoding="utf-8")

    assert client.get("/bots").status_code == 200
    stopped = bot_service.disable_bots_for(AgentIdentity(agent_id="Aria"))

    assert stopped.config_ok


@pytest.mark.parametrize("method", ["get", "post"])
def test_one_misspelt_platform_keeps_its_bots(box: Path, client: TestClient, method: str) -> None:
    """另一個平台是對的，所以檔案照樣能用；讀取會補 id 寫回，存檔整份寫回，都不能丟掉它."""
    telegram = [{"token": "t", "agent_id": "Aria", "enabled": True}]
    (box / "bots.json").write_text(json.dumps({"discrod": [BOT], "telegram": telegram}), "utf-8")

    reply = client.get("/bots") if method == "get" else client.post("/bots", json=PAGES["bots"][2])

    assert reply.status_code == 200
    assert json.loads((box / "bots.json").read_text(encoding="utf-8"))["discrod"] == [BOT]


# ── 不是設定頁的寫入者 ──────────────────────────────────────────────────────────


def _hub(box: Path) -> MCPHubService:
    return MCPHubService(
        hub_path=str(box / "mcp_hub.json"), config_path=str(box / "server_config.json")
    )


async def _install(box: Path) -> None:
    await _hub(box).install("curated-demo", {})


async def _register(box: Path) -> None:
    _hub(box).register_server("made", "python", ["server.py"])


@pytest.mark.parametrize("write", [_install, _register], ids=["install", "create"])
@pytest.mark.parametrize("how", BROKEN)
async def test_adding_a_server_refuses_a_broken_file(
    box: Path, write: Callable[[Path], Any], how: str
) -> None:
    path = box / "server_config.json"
    path.write_bytes(before := BROKEN[how](GOOD[path.name]))

    with pytest.raises(ToukaException) as raised:
        await write(box)

    assert raised.value.code == ErrorCode.CONFIG_UNREADABLE
    assert path.read_bytes() == before


@pytest.mark.parametrize("how", [*BROKEN, "misspelt"])
async def test_syncing_the_hub_never_drops_the_built_in_entries(
    box: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    path = box / "mcp_hub.json"
    entries = [{**HUB_ENTRY, "note": HIDDEN}]
    misspelt = json.dumps({"hubs": entries}).encode()
    before = misspelt if how == "misspelt" else BROKEN[how]({"hub": entries})
    path.write_bytes(before)
    service = _hub(box)
    monkeypatch.setattr(
        service, "fetch_official_servers", AsyncMock(return_value=[{"id": "o", "name": "Other"}])
    )
    monkeypatch.setattr(service, "fetch_registry_servers", AsyncMock(return_value=[]))

    with pytest.raises(ToukaException) as raised:
        await service.sync()

    assert raised.value.code == ErrorCode.CONFIG_UNREADABLE
    assert path.read_bytes() == before


def test_a_failed_hub_sync_says_which_file(box: Path, client: TestClient) -> None:
    (box / "mcp_hub.json").write_bytes(b"{")
    with pytest.MonkeyPatch.context() as patch:
        for fetch in ("fetch_official_servers", "fetch_registry_servers"):
            patch.setattr(MCPHubService, fetch, AsyncMock(return_value=[{"id": "o", "name": "O"}]))
        reply = client.post("/mcp/hub/sync")

    assert reply.json()["detail"]["code"] == "CONFIG_UNREADABLE"
    assert reply.json()["detail"]["file"] == "mcp_hub.json"


@pytest.mark.parametrize("how", BROKEN)
async def test_a_soul_is_refused_before_the_owner_is_asked(
    box: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """裝技能：設定讀不懂時不必先跳核准視窗，核准了也寫不進去."""
    path = box / "server_config.json"
    path.write_bytes(before := BROKEN[how](GOOD[path.name]))
    asked = AsyncMock(return_value=(True, {}))
    monkeypatch.setattr(system_tools, "request_approval", asked)

    result = await system_tools.request_skill_install(
        "weather", identity=SOUL, _interactive=True, _ctx={}
    )

    asked.assert_not_awaited()
    assert path.read_bytes() == before
    assert "server_config.json" in result
    assert not result.startswith("Success")
    assert HIDDEN not in result


async def test_a_file_broken_while_the_owner_was_deciding_is_still_kept(
    box: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = box / "server_config.json"
    before = _half(GOOD[path.name])

    async def _approve(**_kwargs: Any) -> tuple[bool, dict[str, Any]]:
        path.write_bytes(before)
        return True, {}

    monkeypatch.setattr(system_tools, "request_approval", _approve)

    result = await system_tools.request_skill_install(
        "weather", identity=SOUL, _interactive=True, _ctx={}
    )

    assert path.read_bytes() == before
    assert not result.startswith("Success")


# ── 靈魂別名表 ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("how", ["half", "a-list", "locked"])
def test_alias_sync_leaves_a_table_it_cannot_read(
    box: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    path = box / "agents_registry.json"
    table = {"Aria": ["Aria", HIDDEN]}
    path.write_bytes(json.dumps(table).encode() if how == "locked" else BROKEN[how](table))
    before = path.read_bytes()
    roles = permission_service.roles_config.model_copy(
        update={"agent_mappings": {"Helper": "Base"}}
    )
    monkeypatch.setattr(permission_service, "roles_config", roles)
    if how == "locked":
        lock(monkeypatch, path)

    AgentService().sync_with_permissions()

    monkeypatch.undo()
    assert path.read_bytes() == before


def test_alias_sync_still_adds_what_is_missing(box: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = box / "agents_registry.json"
    path.write_text(json.dumps({"Aria": ["Aria", "小愛"]}), encoding="utf-8")
    roles = permission_service.roles_config.model_copy(
        update={"agent_mappings": {"Helper": "Base"}}
    )
    monkeypatch.setattr(permission_service, "roles_config", roles)

    AgentService().sync_with_permissions()

    assert json.loads(path.read_text(encoding="utf-8")) == {
        "Aria": ["Aria", "小愛"],
        "Helper": ["Helper"],
    }


# ── 匯入設定 ───────────────────────────────────────────────────────────────────


def _snapshot(**sections: dict[str, Any]) -> dict[str, Any]:
    wrapped = {key: {"data": data} for key, data in sections.items()}
    return {
        "schema_version": snapshots.SCHEMA_VERSION,
        "export_kind": snapshots.EXPORT_KIND,
        "manifest": {"sha256": snapshots._canonical_sha256(wrapped)},
        "sections": wrapped,
    }


INCOMING = _snapshot(
    connections={"connections": [{**NEW_CONNECTION, "apiKey": None}]},
    mcp_servers={"mcpServers": {"new": {"command": "npx"}}},
)


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("how", [*BROKEN, "locked"])
def test_merging_skips_only_the_section_it_cannot_read(
    box: Path, monkeypatch: pytest.MonkeyPatch, how: str, dry_run: bool
) -> None:
    path = box / "connections.json"
    if how != "locked":
        path.write_bytes(BROKEN[how](GOOD[path.name]))
    before = path.read_bytes()
    with monkeypatch.context() as patch:
        if how == "locked":
            lock(patch, path)
        result = snapshots.apply_snapshot(INCOMING, mode="merge", dry_run=dry_run)

    assert path.read_bytes() == before
    assert result["applied"] == ["mcp_servers"]
    assert any("connections.json" in warning for warning in result["warnings"])
    assert HIDDEN not in json.dumps(result, ensure_ascii=False)
    servers = json.loads((box / "server_config.json").read_text(encoding="utf-8"))["mcpServers"]
    assert set(servers) == ({"old"} if dry_run else {"old", "new"})


@pytest.mark.parametrize("how", BROKEN)
def test_replacing_is_the_way_back_from_a_broken_file(box: Path, how: str) -> None:
    path = box / "connections.json"
    path.write_bytes(BROKEN[how](GOOD[path.name]))

    result = snapshots.apply_snapshot(INCOMING, mode="replace", sections=["connections"])

    saved = json.loads(path.read_text(encoding="utf-8"))["connections"]
    assert [c["id"] for c in saved] == ["new"]
    assert any("connections.json" in warning for warning in result["warnings"])


def test_replacing_does_not_touch_a_file_it_cannot_open(
    box: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = box / "connections.json"
    before = path.read_bytes()
    lock(monkeypatch, path)

    result = snapshots.apply_snapshot(INCOMING, mode="replace", sections=["connections"])

    monkeypatch.undo()
    assert path.read_bytes() == before
    assert result["applied"] == []


def test_replacing_keeps_the_keys_it_can_still_read(box: Path) -> None:
    """只有一筆看不懂時，其他筆的金鑰照樣補得回來."""
    path = box / "connections.json"
    path.write_text(
        json.dumps({"connections": [CONNECTION, "nonsense", {"id": "no-url"}]}), encoding="utf-8"
    )
    incoming = _snapshot(connections={"connections": [{**CONNECTION, "apiKey": None}]})

    snapshots.apply_snapshot(incoming, mode="replace")

    assert json.loads(path.read_text(encoding="utf-8"))["connections"][0]["apiKey"] == HIDDEN


@pytest.mark.parametrize(
    ("section", "name", "document", "incoming"),
    [
        (
            "connections",
            "connections.json",
            {"connections": None},
            {"connections": [NEW_CONNECTION]},
        ),
        (
            "mcp_servers",
            "server_config.json",
            {"mcpServers": {"same": {"command": "x", "args": 5}}},
            {"mcpServers": {"same": {"command": "npx", "args": ["y"], "env": {"A": "1"}}}},
        ),
        (
            "mcp_servers",
            "server_config.json",
            {"mcpServers": [SERVER]},
            {"mcpServers": {"same": {"command": "npx", "args": ["y"]}}},
        ),
    ],
    ids=["connections-null", "args-number", "servers-list"],
)
def test_replacing_copes_with_every_kind_of_nonsense_inside(
    box: Path, section: str, name: str, document: dict[str, Any], incoming: dict[str, Any]
) -> None:
    (box / name).write_text(json.dumps(document), encoding="utf-8")

    snapshots.apply_snapshot(_snapshot(**{section: incoming}), mode="replace")

    assert json.loads((box / name).read_text(encoding="utf-8")) == incoming


# ── 不再長出新的 ───────────────────────────────────────────────────────────────

LOOSE_READS = {"read_json", "read_config_json"}
WHOLE_WRITES = {"write_json", "save_config_json"}
LOOSE_ON_PURPOSE = {
    "routers/souls.py:_update_agents_registry": "讀不出來就不寫",
    "services/autonomy.py:scan_and_clear_interrupted": "讀不出來就跳過那個代理人",
    "services/mcp_hub_service.py:install": "寬鬆讀的是 Hub 清單，寫的是另一個檔",
    "services/telemetry.py:accumulate_token_usage": "用量統計，不是設定（ADR-0361 已知限制）",
    "utils/skill_mcp_wiring.py:migrate_stale_server_keys": "讀不出來就沒有東西要改名，不寫",
}


def _called(function: ast.AST) -> set[str]:
    calls = [node.func for node in ast.walk(function) if isinstance(node, ast.Call)]
    return {
        call.attr if isinstance(call, ast.Attribute) else getattr(call, "id", "") for call in calls
    }


def test_nothing_new_reads_a_file_loosely_and_writes_it_back() -> None:
    """要改一點再寫回就用 ``config_document.read_for_update``；真的不會蓋掉才加進名單."""
    source = Path(config_utils.__file__).parents[1]
    found = {
        f"{path.relative_to(source).as_posix()}:{node.name}"
        for path in source.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and _called(node) & LOOSE_READS
        and _called(node) & WHOLE_WRITES
    }

    assert found == set(LOOSE_ON_PURPOSE)
