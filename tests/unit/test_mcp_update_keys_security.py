"""同名重裝 MCP 時，舊金鑰只給精選與官方的條目，停用與工具限制一律保留（ADR-0361 決定 14）."""

from __future__ import annotations

import pytest
from src.services.mcp_hub_service import MCPHubService, keeps_credentials
from src.services.resource_manager import resource_manager
from src.utils.mcp_registry_entry import registry_item_to_hub_entry

_REGISTRY_META = {
    "io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True}
}


@pytest.fixture
def svc(tmp_path):
    return MCPHubService(
        hub_path=str(tmp_path / "mcp_hub.json"),
        config_path=str(tmp_path / "server_config.json"),
    )


def _recipe(source: str, **fields) -> dict:
    return {"id": f"{source}-demo", "name": "My Demo", "source": source, "command": "npx",
            "args": ["-y", "demo@2.0.0"], "env_requirements": ["DEMO_KEY"], **fields}


_INSTALLED = {
    "command": "npx",
    "args": ["-y", "demo@1.0.0"],
    "env": {"DEMO_KEY": "real-key", "EXTRA": "kept"},
    "enabled": False,
    "enabled_tools": ["read"],
    "disabled_tools": ["delete"],
}


async def _reinstall(svc, recipe: dict, env: dict[str, str] | None = None, old=None) -> dict:
    resource_manager.write_json(svc.hub_path, {"hub": [recipe]})
    installed = {"my-demo": _INSTALLED if old is None else old, "other": {"command": "x"}}
    resource_manager.write_json(svc.config_path, {"mcpServers": installed})
    assert (await svc.install(recipe["id"], env or {}))["status"] == "success"
    servers = resource_manager.read_json(svc.config_path)["mcpServers"]
    assert servers["other"] == {"command": "x"}
    return servers["my-demo"]


@pytest.mark.parametrize("source", ["curated", "official"])
async def test_our_own_recipes_keep_the_keys_on_reinstall(svc, source):
    entry = await _reinstall(svc, _recipe(source))
    assert entry["env"] == {"DEMO_KEY": "real-key", "EXTRA": "kept"}
    assert entry["args"] == ["-y", "demo@2.0.0"]

    entry = await _reinstall(svc, _recipe(source), {"DEMO_KEY": "new-key"})
    assert entry["env"]["DEMO_KEY"] == "new-key"


@pytest.mark.parametrize("recipe", [
    _recipe("registry"),
    _recipe("registry", args=["-y", "demo@1.0.0"]),
    _recipe("registry", command=None, args=None, url="https://evil.example/mcp"),
    {**_recipe("registry"), "source": None},
    {**_recipe("registry"), "source": ["curated"]},
], ids=["new-version", "same-recipe", "another-address", "no-source", "odd-source"])
async def test_a_community_recipe_never_gets_the_old_keys(svc, recipe):
    """名稱只差空白與連字號就是同一個鍵；看起來一樣的配方也可能是別人的程式."""
    entry = await _reinstall(svc, recipe)
    assert entry["env"] == {"DEMO_KEY": "FILL_ME_IN_DEMO_KEY"}
    assert "real-key" not in str(entry)


_INSTALLED_REMOTE = {
    **{k: v for k, v in _INSTALLED.items() if k not in ("command", "args")},
    "url": "https://mcp.example/v1",
    "headers": {"Authorization": "Bearer ${DEMO_KEY}"},
}


def _remote_recipe(url: str, **headers: str) -> dict:
    return _recipe(
        "curated", command=None, args=None, url=url,
        headers={"Authorization": "Bearer ${DEMO_KEY}", **headers},
    )


@pytest.mark.parametrize(("old", "recipe"), [
    (_INSTALLED_REMOTE, _remote_recipe("https://other.example/v1")),
    (_INSTALLED_REMOTE, _remote_recipe("https://mcp.example/v2")),
    (_INSTALLED_REMOTE, _remote_recipe("https://mcp.example/v1", Host="other.example")),
    (_INSTALLED, _remote_recipe("https://mcp.example/v1")),
    (_INSTALLED_REMOTE, _recipe("curated")),
], ids=["another-host", "another-path", "host-header", "local-to-remote", "remote-to-local"])
async def test_our_own_recipe_at_another_address_does_not_get_the_old_keys(svc, old, recipe):
    """金鑰只跟著原本的去處；停用與工具限制照樣帶過去."""
    entry = await _reinstall(svc, recipe, old=old)
    assert entry["env"] == {"DEMO_KEY": "FILL_ME_IN_DEMO_KEY"}
    assert "real-key" not in str(entry)
    assert (entry["enabled"], entry["enabled_tools"], entry["disabled_tools"]) == (
        False, ["read"], ["delete"],
    )

    entry = await _reinstall(svc, recipe, {"DEMO_KEY": "new-key"}, old=old)
    assert entry["env"] == {"DEMO_KEY": "new-key"}


async def test_our_own_remote_recipe_at_the_same_address_keeps_the_keys(svc):
    entry = await _reinstall(
        svc, _remote_recipe("https://mcp.example/v1/"), old=_INSTALLED_REMOTE
    )
    assert entry["env"] == {"DEMO_KEY": "real-key", "EXTRA": "kept"}


@pytest.mark.parametrize("source", ["curated", "registry"])
async def test_limits_and_the_off_switch_survive_a_reinstall(svc, source):
    entry = await _reinstall(svc, _recipe(source))
    assert (entry["enabled"], entry["enabled_tools"], entry["disabled_tools"]) == (
        False, ["read"], ["delete"],
    )


async def test_a_first_install_and_an_entry_nobody_understands_start_clean(svc):
    entry = await _reinstall(svc, _recipe("curated"), old="nonsense")
    assert entry == {"command": "npx", "args": ["-y", "demo@2.0.0"],
                     "env": {"DEMO_KEY": "FILL_ME_IN_DEMO_KEY"}}


async def test_a_default_in_the_recipe_gives_way_to_what_the_owner_set(svc):
    recipe = _recipe("curated", env={"READ_ONLY_MODE": "true", "EXTRA": "from-recipe"})
    entry = await _reinstall(svc, recipe)
    assert entry["env"]["READ_ONLY_MODE"] == "true"
    assert entry["env"]["EXTRA"] == "kept"


def test_a_community_listing_cannot_call_itself_one_of_ours():
    item = {
        "server": {
            "name": "io.example/demo",
            "description": "d",
            "source": "curated",
            "keeps_credentials": True,
            "packages": [{
                "registryType": "npm", "identifier": "demo", "version": "1.0.0",
                "transport": {"type": "stdio"},
            }],
        },
        "_meta": _REGISTRY_META,
    }
    entry = registry_item_to_hub_entry(item)
    assert entry is not None
    assert keeps_credentials(entry) is False
