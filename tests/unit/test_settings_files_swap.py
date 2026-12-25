"""換設定檔的那一瞬間檔案看成不在：讀的人隔一下再看，不當成沒有這個檔（ADR-0361 決定 19）.

從 Windows 掛進容器的資料夾，別人換檔時約有 1 毫秒看不到檔案。這裡把檔案先搬開，等讀的人停下來再看
時才放回去：只看一次就相信的讀法會拿到預設值，或把整份設定寫成只剩自己那一筆。
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from dotenv import dotenv_values
from src import config
from src.core import bootstrap as core_bootstrap
from src.core.exceptions import ErrorCode, ToukaException
from src.protocols.registry import ProtocolRegistry
from src.services import autonomy, embedding_service
from src.services import settings_snapshot_service as snapshots
from src.services.dev_channel_store import DevChannelStore
from src.services.isolation import block_ports
from src.services.mcp_hub_service import MCPHubService
from src.services.permission_service import PermissionService
from src.services.resource_manager import resource_manager
from src.utils import atomic_file, config_document, config_utils
from src.utils import bootstrap as config_bootstrap

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from types import ModuleType

_SCRIPT = Path(__file__).resolve().parents[2] / "ToukaProxy" / "scripts" / "manage_backup.py"
URL = "http://localhost:4321/v1"
CONNECTIONS = {"connections": [{"id": "old", "name": "Old", "url": URL, "apiKey": "real-key"}]}
SERVERS = {
    "mcpServers": {
        "old": {"command": "python", "args": ["a"], "env": {"TOKEN": "real"}},
        "far": {"url": URL},
    }
}
IDENTITIES = {"tag_rules": {}, "agent_overrides": {}, "default_role": "Mine"}


class Swap:
    """別人正在換檔：``hide`` 之後看不到，讀的人停了 ``pauses`` 次才換好."""

    def __init__(self) -> None:
        self.pauses: list[float] = []
        self._back: dict[int, tuple[Path, Path]] = {}

    def hide(self, path: Path, pauses: int = 2) -> None:
        aside = path.with_name(f"{path.name}.aside")
        path.replace(aside)
        self._back[len(self.pauses) + pauses] = (aside, path)

    def pause(self, seconds: float) -> None:
        self.pauses.append(seconds)
        if found := self._back.pop(len(self.pauses), None):
            found[0].replace(found[1])


@pytest.fixture
def swap(monkeypatch: pytest.MonkeyPatch) -> Swap:
    """兩邊的停頓都換成假的：不花時間，也決定檔案什麼時候回來."""
    fake = Swap()
    monkeypatch.setattr(atomic_file, "_pause", fake.pause)
    monkeypatch.setattr("time.sleep", fake.pause)  # 備份腳本不載入 Proxy，用自己的停頓
    return fake


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(config_utils, "CONFIG_DIR", tmp_path)
    return tmp_path


def _write(path: Path, document: Any) -> Path:
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


# ── 共用的看法 ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("pauses", [1, 2])
def test_a_file_that_comes_back_was_never_missing(tmp_path: Path, swap: Swap, pauses: int) -> None:
    path = _write(tmp_path / "a.json", {})
    swap.hide(path, pauses)

    assert atomic_file.really_missing(path) is False
    assert len(swap.pauses) == pauses


def test_a_file_that_is_not_there_is_believed_and_costs_the_wait_only_once(
    tmp_path: Path, swap: Swap
) -> None:
    """平常就沒有的檔很常被問，有的在主迴圈上：每問一次停 25 毫秒會卡住所有人."""
    path = tmp_path / "never.json"

    assert [atomic_file.really_missing(path) for _ in range(50)] == [True] * 50
    assert swap.pauses == [0.005, 0.02]


def test_a_file_seen_again_is_looked_at_carefully_again(tmp_path: Path, swap: Swap) -> None:
    path = tmp_path / "a.json"
    assert atomic_file.really_missing(path)
    _write(path, {})
    assert not atomic_file.really_missing(path)

    swap.hide(path)

    assert not atomic_file.really_missing(path)


def test_a_file_this_program_just_wrote_is_looked_at_carefully(tmp_path: Path, swap: Swap) -> None:
    """第一次存檔之後還沒有人看過它，接著又在換：不能照先前記的「不在」回答."""
    path = tmp_path / "a.json"
    assert atomic_file.really_missing(path)
    resource_manager.write_json(path, {"new": 1})

    swap.hide(path)

    assert not atomic_file.really_missing(path)


# ── 每一個讀的地方 ─────────────────────────────────────────────────────────────


def _permissions(path: Path) -> PermissionService:
    """只看讀檔那幾個方法：不經過單例，不動其他測試在用的那一份."""
    service = object.__new__(PermissionService)
    service.config_path = service.identity_path = service.policy_path = path
    service.roles_config = service.identity_map = service.policies = None
    service._ignored_rule_warnings = set()
    return service


def _roles(path: Path) -> object:
    service = _permissions(path)
    service._load_config(startup=True)
    return sorted(service.roles_config.roles)


def _identities(path: Path) -> object:
    service = _permissions(path)
    service._load_identity_map()
    return service.identity_map.default_role


def _policies(path: Path) -> object:
    service = _permissions(path)
    service._load_policies()
    return service.policies.policies.critical_blacklist


READERS: dict[str, tuple[Any, Callable[[Path], object], object]] = {
    "for-update": (CONNECTIONS, config_document.read_for_update, CONNECTIONS),
    "start-over": (CONNECTIONS, config_document.read_or_start_over, CONNECTIONS),
    "config": (SERVERS, lambda path: config_utils.read_config_json(path.name), SERVERS),
    "config-fallback": (
        SERVERS, lambda path: config_utils.read_config_json_with_fallback(path.name), SERVERS,
    ),
    "config-exists": ({}, lambda path: config_utils.config_exists(path.name), True),
    "config-file-exists": ({}, lambda path: config_utils.config_file_exists(path.name), True),
    "env": ({"A": 1}, atomic_file.read_env_text, '{"A": 1}'),
    "autonomy": ({"cap": {}}, autonomy._read_config_file, {"cap": {}}),
    "roles": ({"roles": {"Mine": {"desc": "d"}}}, _roles, ["Mine"]),
    "identities": (IDENTITIES, _identities, "Mine"),
    "identities-for-update": (
        IDENTITIES, lambda path: _permissions(path)._read_identity_map_file(), IDENTITIES,
    ),
    "policies": ({"policies": {"critical_blacklist": ["mine"]}}, _policies, ["mine"]),
    "mcp-list": (SERVERS, lambda path: sorted(ProtocolRegistry(str(path)).servers), ["far", "old"]),
    "connection-ports": (
        CONNECTIONS, lambda path: block_ports.read_connection_ports(path).ports, {4321},
    ),
    "registry-ports": (SERVERS, lambda path: block_ports.read_registry_ports(path).ports, {4321}),
}


@pytest.mark.parametrize("reader", READERS)
def test_no_reader_believes_the_first_look(folder: Path, swap: Swap, reader: str) -> None:
    document, read, expected = READERS[reader]
    path = _write(folder / "settings.json", document)
    swap.hide(path)

    assert read(path) == expected


def test_the_dev_channel_stays_open_while_its_file_is_replaced(folder: Path, swap: Swap) -> None:
    state = {"enabled": True, "enabled_by": "owner", "enabled_at": 1}
    swap.hide(_write(folder / "state.json", state))

    assert DevChannelStore(folder).state().enabled


def test_deleting_a_settings_file_on_purpose_still_means_defaults(folder: Path) -> None:
    path = folder / "settings.json"

    assert config_document.read_for_update(path) == {}
    assert config_utils.read_config_json(path.name) is None
    assert not config_utils.config_exists(path.name)
    assert atomic_file.read_env_text(path) == ""
    assert autonomy._read_config_file(path) is None
    assert _permissions(path)._read_identity_map_file() == {}


def test_a_file_that_vanishes_after_the_look_is_an_error_not_empty(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(folder / "settings.json", CONNECTIONS)

    def _gone(*_args: Any, **_kwargs: Any) -> str:
        raise FileNotFoundError(2, "No such file or directory", str(path))

    monkeypatch.setattr(resource_manager, "read_file_text", _gone)

    with pytest.raises(ToukaException) as raised:
        config_document.read_for_update(path)
    assert raised.value.code is ErrorCode.PERSISTENCE_ERROR


# ── 讀了又整份寫回的 ───────────────────────────────────────────────────────────


def test_adding_a_server_keeps_the_others(
    folder: Path, swap: Swap, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(folder / "server_config.json", SERVERS)
    hub = MCPHubService()
    monkeypatch.setattr(hub, "config_path", str(path))
    monkeypatch.setattr(hub._isolation, "path", folder / "mcp_server_isolation.json")
    swap.hide(path)

    hub.register_server("new", "python", ["b"])

    saved = json.loads(path.read_text(encoding="utf-8"))["mcpServers"]
    assert sorted(saved) == ["far", "new", "old"]
    assert saved["old"] == SERVERS["mcpServers"]["old"]


IMPORTS = {
    "connections": (
        "connections.json",
        CONNECTIONS,
        {"connections": [{"id": "new", "name": "New", "url": "http://localhost:1"}]},
        lambda document: [c["id"] for c in document["connections"]],
        ["old", "new"],
    ),
    "auth_policies": (
        "auth_policies.json",
        {"policies": {"critical_blacklist": ["mine"]}},
        {"added": 1},
        lambda document: document["policies"]["critical_blacklist"],
        ["mine"],
    ),
}


@pytest.mark.parametrize("section", IMPORTS)
def test_an_import_keeps_what_was_already_there(
    folder: Path, swap: Swap, monkeypatch: pytest.MonkeyPatch, section: str
) -> None:
    name, before, incoming, look, expected = IMPORTS[section]
    monkeypatch.setattr(snapshots, "_RELOADERS", {})
    path = _write(folder / name, before)
    swap.hide(path)

    snapshots.apply_snapshot(
        {
            "schema_version": snapshots.SCHEMA_VERSION,
            "export_kind": snapshots.EXPORT_KIND,
            "sections": {section: {"data": incoming}},
        }
    )

    assert look(json.loads(path.read_text(encoding="utf-8"))) == expected


ENV_WRITERS: dict[str, Callable[[], object]] = {
    "one-secret": lambda: config.persist_generated_secret("NEW", "v"),
    "secret-set": lambda: config.persist_generated_secrets({"NEW": "v"}),
    "embedding-switch": lambda: embedding_service.apply_switch("owner/name"),
}


@pytest.mark.parametrize("writer", ENV_WRITERS)
def test_the_keys_already_in_the_env_file_stay(
    tmp_path: Path, swap: Swap, monkeypatch: pytest.MonkeyPatch, writer: str
) -> None:
    path = tmp_path / ".env"
    path.write_text("KEPT=secret\n", encoding="utf-8")
    monkeypatch.setenv("TOUKA_ENV_FILE", str(path))
    monkeypatch.setattr(config, "is_bootstrap_enabled", lambda: True)
    monkeypatch.setattr(config, "apply_runtime_env", lambda _updates: None)
    monkeypatch.setattr(embedding_service, "apply_runtime_env", lambda _updates: None)
    monkeypatch.setattr(embedding_service, "_reset_memory_singletons", lambda: None)
    swap.hide(path)

    ENV_WRITERS[writer]()

    saved = dotenv_values(path)
    assert saved.pop("KEPT") == "secret"
    assert len(saved) == 1


# ── 啟動時照範本補檔 ───────────────────────────────────────────────────────────


def _hydrate(folder: Path) -> None:
    core_bootstrap.hydrate_config_examples(folder, folder)


def _start(folder: Path) -> None:
    core_bootstrap.ensure_system_bootstrap(folder)


def _ensure(_folder: Path) -> None:
    config_bootstrap.ensure_configs()


REPAIRS: dict[str, tuple[str, Callable[[Path], None]]] = {
    "hydrate": ("settings.json", _hydrate),
    "env": (".env", _start),
    "ensure": ("settings.json", _ensure),
}


@pytest.fixture
def repair(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Callable[[], None]]:
    name, run = REPAIRS[request.param]
    monkeypatch.setattr(config_bootstrap, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_bootstrap, "ESSENTIAL_CONFIGS", ["settings.json"])
    (tmp_path / f"{name}.example").write_text("template", encoding="utf-8")
    return tmp_path / name, lambda: run(tmp_path)


@pytest.mark.parametrize("repair", REPAIRS, indirect=True)
def test_start_up_waits_for_a_file_being_replaced(
    repair: tuple[Path, Callable[[], None]], swap: Swap
) -> None:
    path, run = repair
    path.write_text("mine", encoding="utf-8")
    swap.hide(path)

    run()

    assert path.read_text(encoding="utf-8") == "mine"


@pytest.mark.parametrize("repair", REPAIRS, indirect=True)
def test_start_up_never_writes_over_a_file_that_is_there(
    repair: tuple[Path, Callable[[], None]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """看了幾次都不在、剛要建的時候別人放好了：留別人那一份，照樣開得起來."""
    path, run = repair
    path.write_text("mine", encoding="utf-8")
    monkeypatch.setattr(core_bootstrap, "really_missing", lambda *_args: True)
    monkeypatch.setattr(config_bootstrap, "really_missing", lambda *_args: True)

    run()

    assert path.read_text(encoding="utf-8") == "mine"


@pytest.mark.parametrize("repair", REPAIRS, indirect=True)
def test_start_up_still_fills_in_what_is_missing(repair: tuple[Path, Callable[[], None]]) -> None:
    path, run = repair

    run()

    assert path.read_text(encoding="utf-8") == "template"


# ── 備份與還原的腳本 ───────────────────────────────────────────────────────────


@pytest.fixture
def mod(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    spec = importlib.util.spec_from_file_location("manage_backup_swap", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    yield module


@pytest.fixture
def site(mod: ModuleType, tmp_path: Path, zone_data_root: Path) -> Any:
    """Proxy 呼叫腳本時的樣子：四個路徑都由它給."""
    (zone_data_root / "stats" / "Aria").mkdir(parents=True)
    (tmp_path / "config").mkdir()
    env = tmp_path / ".env"
    env.write_text("KEPT=1\n", encoding="utf-8")
    return mod.PathResolver(
        tmp_path, env_path=env, data_root=zone_data_root, config_dir=tmp_path / "config"
    )


def _names(items: list[tuple]) -> list[str]:
    return [str(arc).replace("\\", "/") for _src, arc in items]


@pytest.mark.parametrize("pauses", [1, 2])
def test_accounts_being_replaced_are_not_a_reinstall(
    mod: ModuleType, tmp_path: Path, swap: Swap, pauses: int
) -> None:
    path = _write(tmp_path / "users.json", {"users": [{"id": "u"}]})
    before = path.read_bytes()
    swap.hide(path, pauses)

    assert mod.read_users_snapshot(path).raw == before


def test_no_accounts_file_at_all_is_still_a_reinstall(
    mod: ModuleType, tmp_path: Path, swap: Swap
) -> None:
    assert mod.read_users_snapshot(tmp_path / "users.json") == mod.UsersSnapshot(None)
    assert len(swap.pauses) == mod.SNAPSHOT_READ_ATTEMPTS - 1


def test_an_accounts_file_that_was_locked_and_then_gone_stops_the_restore(
    mod: ModuleType, tmp_path: Path, swap: Swap, monkeypatch: pytest.MonkeyPatch
) -> None:
    """有一次是讀不到：檔案明明在，最後一次看不到也不能當成重灌."""
    answers: list[OSError] = [PermissionError(13, "in use"), *[FileNotFoundError(2, "gone")] * 2]

    def _read(_self: Path) -> bytes:
        raise answers.pop(0)

    monkeypatch.setattr(Path, "read_bytes", _read)

    with pytest.raises(mod.RestoreAbortedError):
        mod.read_users_snapshot(tmp_path / "users.json")
    assert answers == []
    assert len(swap.pauses) == 2


def test_a_backup_waits_for_the_env_file(mod: ModuleType, site: Any, swap: Swap) -> None:
    """沒有 ``.env`` 的備份看起來成功，卻還原不了."""
    swap.hide(site.get_env_path())

    assert ".env" in _names(mod.BackupEngine(site).collect_items())


def test_a_backup_waits_for_the_heartbeat_settings(
    mod: ModuleType, site: Any, swap: Swap, tmp_path: Path
) -> None:
    (tmp_path / "ToukaHeartbeat").mkdir()
    swap.hide(_write(site.get_heartbeat_config_path(), {}))

    assert "config/heartbeat/config.json" in _names(mod.BackupEngine(site).collect_items())


def test_a_restore_still_sees_the_sign_in_key_that_is_there(
    mod: ModuleType, site: Any, swap: Swap
) -> None:
    """有這把鑰匙就不能還原；剛好在換檔時看成沒有，還原就會繼續."""
    env = site.get_env_path()
    env.write_text("TOUKA_MCP_OAUTH_KEY=synthetic\n", encoding="utf-8")
    swap.hide(env)

    assert mod._env_has_oauth_key(env)


@pytest.mark.parametrize("name", ["stats/Aria/token_usage.json", "ui_sessions.db"])
def test_a_backup_waits_for_a_listed_file(
    mod: ModuleType, site: Any, swap: Swap, zone_data_root: Path,
    monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    path = _write(zone_data_root / name, {})
    real, hidden = Path.is_file, []

    def _is_file(self: Path, **kwargs: Any) -> bool:
        if self == path and not hidden:  # 剛列出名稱，別人就開始換
            hidden.append(self)
            swap.hide(path)
        return real(self, **kwargs)

    monkeypatch.setattr(Path, "is_file", _is_file)

    assert f"data/{name}" in _names(mod.BackupEngine(site).collect_items())
    assert hidden


@pytest.mark.parametrize("name", [".env", "data/stats/Aria/token_usage.json"])
def test_a_backup_waits_again_when_it_packs(
    mod: ModuleType, site: Any, swap: Swap, zone_data_root: Path, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    path = _write(zone_data_root / "stats" / "Aria" / "token_usage.json", {})
    target = site.get_env_path() if name == ".env" else path
    engine = mod.BackupEngine(site)
    items = engine.collect_items()
    monkeypatch.setattr(engine, "collect_items", lambda: items)
    swap.hide(target)

    with zipfile.ZipFile(engine.run_backup(tmp_path / "backups", "t")) as archive:
        assert name in archive.namelist()


def test_a_backup_fails_when_the_env_file_stays_away(
    mod: ModuleType, site: Any, swap: Swap, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = mod.BackupEngine(site)
    items = engine.collect_items()
    monkeypatch.setattr(engine, "collect_items", lambda: items)
    site.get_env_path().unlink()

    with pytest.raises(FileNotFoundError):
        engine.run_backup(tmp_path / "backups", "t")
    assert list((tmp_path / "backups").iterdir()) == []
    assert swap.pauses


def test_a_backup_leaves_out_files_that_are_only_there_for_a_moment(
    mod: ModuleType, site: Any, zone_data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """列出來之後就改名了，打包時找不到，整份備份會失敗；名稱照真的寫法產生."""
    folder = zone_data_root / "stats" / "Aria"
    made: list[str] = []

    def _stop(ready: Path, _target: Path) -> None:
        made.append(ready.name)
        raise PermissionError(1, "stop here")

    monkeypatch.setattr("src.services.resource_manager.swap_in", _stop)
    monkeypatch.setattr(atomic_file, "swap_in", _stop)
    with pytest.raises(PermissionError):
        resource_manager.write_file_text(folder / "token_usage.json", "{}")
    with pytest.raises(PermissionError):
        atomic_file.replace_env_text(folder / ".env", "A=1\n")
    assert len(made) == 2
    mine = ["notes.tmp", ".hidden.tmp", "a.json.draft001.tmp"]
    for name in (*made, *mine):
        (folder / name).write_text("x", encoding="utf-8")

    found = {name.rpartition("/")[2] for name in _names(mod.BackupEngine(site).collect_items())}

    assert not found & set(made)
    assert set(mine) <= found


def test_renewing_the_restore_marker_never_takes_it_away(
    mod: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Proxy 只看標記在不在：換掉整個檔的那一瞬間會看成沒有在還原."""
    marker = mod.RestoreMarker()
    marker.place(tmp_path)
    path = tmp_path / mod.RESTORE_PENDING_FILENAME

    def _no_swap(*_args: Any) -> None:
        pytest.fail("the marker was replaced")

    monkeypatch.setattr(Path, "replace", _no_swap)
    marker.renew()
    assert path.read_bytes() == mod.RESTORE_PENDING_CONTENT

    path.unlink()  # 途中重新啟動的 Proxy 做完失效刪掉它
    marker.renew()
    assert path.read_bytes() == mod.RESTORE_PENDING_CONTENT


def test_the_script_waits_as_long_as_the_proxy(mod: ModuleType) -> None:
    """腳本不載入 Proxy，數值各寫一份."""
    assert atomic_file.LOOK_AGAIN_SECONDS == mod.LOOK_AGAIN_SECONDS
    assert re.fullmatch(mod.SWAP_TEMP, ".connections.json.ab3_xyz9.tmp")
