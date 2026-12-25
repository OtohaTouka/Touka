"""換設定檔的那一瞬間檔案看成不在：讀的人隔一下再看，不當成沒有這個檔（ADR-0361 決定 19）.

從 Windows 掛進容器的資料夾，別人換檔時約有 1 毫秒看不到檔案。這裡把檔案先搬開，等讀的人停下來再看
時才放回去：只看一次就相信的讀法會拿到預設值，或把整份設定寫成只剩自己那一筆。
"""

from __future__ import annotations

import errno
import importlib.util
import json
import os
import re
import stat
import sys
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from dotenv import dotenv_values
from src import config
from src.core import bootstrap as core_bootstrap
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.protocols.registry import ProtocolRegistry
from src.services import autonomy, embedding_service
from src.services import settings_snapshot_service as snapshots
from src.services.dev_channel_store import DevChannelStore
from src.services.isolation import block_ports
from src.services.mcp_hub_service import MCPHubService
from src.services.permission_service import PermissionService
from src.services.resource_manager import resource_manager
from src.utils import atomic_file, config_document, config_utils, soul_io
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


def test_a_look_that_ended_just_before_the_swap_does_not_stick(
    tmp_path: Path, swap: Swap, monkeypatch: pytest.MonkeyPatch
) -> None:
    """別人剛好在換上去之前看完三次：檔案換好之後，那個「不在」就不算了."""
    path = tmp_path / "a.json"
    real = Path.replace

    def _replace(ready: Path, target: Path) -> Path:
        assert atomic_file.really_missing(path)
        return real(ready, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", _replace)
        resource_manager.write_json(path, {"new": 1})
    swap.hide(path)

    assert not atomic_file.really_missing(path)


@pytest.mark.parametrize(("first", "then"), [(True, False), (False, True)])
def test_a_look_without_the_memory_neither_uses_it_nor_fills_it(
    tmp_path: Path, swap: Swap, first: bool, then: bool
) -> None:
    """別的程式（或 ``set_key``）後來建了檔：不能拿到以前的「不在」."""
    path = tmp_path / ".env"
    assert atomic_file.really_missing(path, remember=first)
    path.write_text("A=1\n", encoding="utf-8")
    swap.hide(path)

    assert not atomic_file.really_missing(path, remember=then)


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


def _hide_after_the_first_look(
    path: Path, swap: Swap, monkeypatch: pytest.MonkeyPatch
) -> list[str]:
    """第一次看到檔案之後，讀之前別人就開始換."""
    hidden: list[str] = []

    def _patch(name: str) -> None:
        real = getattr(Path, name)

        def _look(self: Path, **kwargs: Any) -> bool:
            found = real(self, **kwargs)
            if found and self == path and not hidden:
                hidden.append(name)
                swap.hide(path)
            return found

        monkeypatch.setattr(Path, name, _look)

    _patch("exists")
    _patch("is_file")
    return hidden


@pytest.mark.parametrize("reader", [name for name in READERS if not name.endswith("exists")])
def test_no_reader_gives_up_when_the_file_vanishes_after_the_look(
    folder: Path, swap: Swap, monkeypatch: pytest.MonkeyPatch, reader: str
) -> None:
    """看到了、正要讀的時候才開始換：以前身分對照會退回預設角色，直到檔案再改或重新啟動."""
    document, read, expected = READERS[reader]
    path = _write(folder / "settings.json", document)
    hidden = _hide_after_the_first_look(path, swap, monkeypatch)

    assert read(path) == expected
    assert hidden


@pytest.mark.parametrize("code", [errno.EACCES, errno.EIO])
def test_only_a_file_that_is_gone_is_read_again(swap: Swap, code: int) -> None:
    """沒有權限、磁碟壞了：停一下也不會好，照原樣丟出去."""
    tries: list[Path] = []

    def _read(path: Path) -> str:
        tries.append(path)
        raise OSError(code, "broken")

    with pytest.raises(OSError, match="broken"):
        atomic_file.read_again(_read, Path("a.json"))
    assert len(tries) == 1
    assert swap.pauses == []


@pytest.mark.parametrize("code", [errno.ENOENT, errno.ENODATA], ids=["gone", "no-data"])
def test_both_errors_seen_in_the_container_are_read_again(swap: Swap, code: int) -> None:
    """掛進容器的資料夾，換檔的瞬間讀檔量到的是這兩種錯誤."""
    failures = [OSError(code, "being replaced"), OSError(code, "being replaced")]

    def read(_path: Path) -> str:
        if failures:
            raise failures.pop()
        return "whole"

    assert atomic_file.read_again(read, Path("a.json")) == "whole"
    assert swap.pauses == [0.005, 0.02]


def test_the_dev_channel_stays_open_while_its_file_is_replaced(folder: Path, swap: Swap) -> None:
    state = {"enabled": True, "enabled_by": "owner", "enabled_at": 1}
    swap.hide(_write(folder / "state.json", state))

    assert DevChannelStore(folder).state().enabled


def test_the_dev_channel_stays_open_when_its_file_vanishes_after_the_look(
    folder: Path, swap: Swap, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = {"enabled": True, "enabled_by": "owner", "enabled_at": 1}
    hidden = _hide_after_the_first_look(_write(folder / "state.json", state), swap, monkeypatch)

    assert DevChannelStore(folder).state().enabled
    assert hidden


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


@pytest.fixture
def env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """這個測試自己的 ``.env``（還沒建）；環境變數是複本，寫檔不會改到這個行程."""
    path = tmp_path / ".env"
    monkeypatch.setattr(os, "environ", {**config.get_full_env(), "TOUKA_ENV_FILE": str(path)})
    monkeypatch.setattr(config, "is_bootstrap_enabled", lambda: True)
    monkeypatch.setattr(config, "apply_runtime_env", lambda _updates: None)
    monkeypatch.setattr(embedding_service, "apply_runtime_env", lambda _updates: None)
    monkeypatch.setattr(embedding_service, "_reset_memory_singletons", lambda: None)
    return path


@pytest.mark.parametrize("writer", ENV_WRITERS)
def test_the_keys_already_in_the_env_file_stay(env_file: Path, swap: Swap, writer: str) -> None:
    assert atomic_file.really_missing(env_file)  # 有人記過「不在」也不能照它回答
    env_file.write_text("KEPT=secret\n", encoding="utf-8")
    swap.hide(env_file)

    ENV_WRITERS[writer]()

    saved = dotenv_values(env_file)
    assert saved.pop("KEPT") == "secret"
    assert len(saved) == 1


@pytest.mark.parametrize("writer", ENV_WRITERS)
def test_the_first_key_ever_saved_is_kept_by_the_next_save(
    env_file: Path, swap: Swap, writer: str
) -> None:
    """第一次寫之前確認過「沒有這個檔」；接著馬上又寫，不能照那個記憶從空的開始."""
    ENV_WRITERS[writer]()
    first = dotenv_values(env_file)
    assert len(first) == 1
    swap.hide(env_file)

    assert config.persist_generated_secret("LATER", "w")

    assert dotenv_values(env_file) == {**first, "LATER": "w"}


def test_an_env_path_written_another_way_is_not_remembered_as_missing(
    tmp_path: Path, swap: Swap
) -> None:
    """換檔用的是解析過的路徑，問的人用原本的寫法."""
    (tmp_path / "sub").mkdir()
    path = tmp_path / "sub" / ".." / ".env"
    assert atomic_file.read_env_text(path) == ""
    atomic_file.replace_env_text(path, "A=1\n")
    swap.hide(tmp_path / ".env")

    assert atomic_file.read_env_text(path) == "A=1\n"


STORED = "synthetic-long-enough-value-0001"


def test_the_stored_sign_in_secret_is_found_while_the_env_file_is_replaced(
    env_file: Path, swap: Swap, monkeypatch: pytest.MonkeyPatch
) -> None:
    """看成沒有，就會產生新的蓋掉它：所有人被登出，用它封存的東西也打不開."""
    env_file.write_text(f"TOUKA_AUTH_SECRET={STORED}\n", encoding="utf-8")
    monkeypatch.setattr(config, "STARTUP_ENV_KEYS", frozenset({"TOUKA_AUTH_SECRET"}))
    swap.hide(env_file)

    assert config.usable_secret("TOUKA_AUTH_SECRET", "") == STORED


def test_the_stored_keys_are_read_again_while_the_env_file_is_replaced(
    env_file: Path, swap: Swap
) -> None:
    """MCP 授權的金鑰開機、重讀、換金鑰時都問這裡：剛好在換檔就回空的，會以為還沒有金鑰."""
    env_file.write_text(f"TOUKA_MCP_OAUTH_KEY={STORED}\n", encoding="utf-8")
    swap.hide(env_file)

    found = config.read_persisted_secret_values(("TOUKA_MCP_OAUTH_KEY", "NOT_THERE"))
    assert found == {"TOUKA_MCP_OAUTH_KEY": STORED}


def test_a_secret_that_is_only_a_variable_name_is_not_used_during_a_swap(
    env_file: Path, swap: Swap, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``.env`` 只寫了變數名稱：那幾個字誰都猜得到，剛好在換檔也不能拿來當金鑰."""
    env_file.write_text("TOUKA_AUTH_SECRET=${NOT_GIVEN}\n", encoding="utf-8")
    monkeypatch.setattr(config, "STARTUP_ENV_KEYS", frozenset())
    swap.hide(env_file)

    assert config.usable_secret("TOUKA_AUTH_SECRET", "${NOT_GIVEN}") == ""


def test_a_restart_during_a_swap_still_takes_the_values_from_the_env_file(
    env_file: Path, swap: Swap, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file.write_text(f"TAVILY_API_KEY={STORED}\n", encoding="utf-8")
    monkeypatch.setenv("TAVILY_API_KEY", "old-container-value")
    monkeypatch.setattr(
        config, "STARTUP_ENV_KEYS", frozenset({"TOUKA_ENV_FILE", "TAVILY_API_KEY"})
    )
    swap.hide(env_file)

    config._use_env_file()

    assert config.get_full_env()["TAVILY_API_KEY"] == STORED


def test_start_up_does_not_make_a_second_env_file_during_a_swap(
    env_file: Path, swap: Swap, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """在根目錄多建一份空的 ``.env``，下次啟動會改讀那一份."""
    assert atomic_file.really_missing(env_file)  # 有人記過「不在」也不能照它回答
    env_file.write_text("KEPT=secret\n", encoding="utf-8")
    root = tmp_path / "root"
    root.mkdir()
    (root / ".env.example").write_text("template", encoding="utf-8")
    monkeypatch.setattr(config, "WORKSPACE_ROOT", root)
    swap.hide(env_file)

    config._trigger_bootstrap()

    assert not (root / ".env").exists()


def test_the_first_key_after_a_start_without_an_env_file_is_kept(
    env_file: Path, swap: Swap, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """啟動時確認過沒有 ``.env``，之後才建出來：不能照啟動時的記憶回答."""
    monkeypatch.setattr(config, "WORKSPACE_ROOT", tmp_path / "root")
    config._trigger_bootstrap()
    assert config.persist_generated_secret("FIRST", "1")
    swap.hide(env_file)

    assert config.persist_generated_secret("SECOND", "2")

    assert dotenv_values(env_file) == {"FIRST": "1", "SECOND": "2"}


def test_start_up_does_not_trust_an_old_answer_about_the_env_file(
    tmp_path: Path, swap: Swap
) -> None:
    (tmp_path / ".env.example").write_text("template", encoding="utf-8")
    path = tmp_path / ".env"
    assert atomic_file.really_missing(path)
    path.write_text("mine", encoding="utf-8")
    swap.hide(path)

    core_bootstrap.ensure_system_bootstrap(tmp_path)

    assert path.read_text(encoding="utf-8") == "mine"


def test_a_folder_in_place_of_the_env_file_still_counts_as_no_file(tmp_path: Path) -> None:
    """啟動時讀 ``.env`` 的人以前就這樣看；不能因此開不起來."""
    path = tmp_path / ".env"
    path.mkdir()

    assert atomic_file.read_env_text(path) == ""


# ── 啟動時照範本補檔 ───────────────────────────────────────────────────────────


def _hydrate(folder: Path) -> None:
    core_bootstrap.hydrate_config_examples(folder, folder)


def _start(folder: Path) -> None:
    core_bootstrap.ensure_system_bootstrap(folder)


def _ensure(_folder: Path) -> None:
    config_bootstrap.ensure_configs()


TEMPLATE = '{"from": "template"}'
REPAIRS: dict[str, tuple[str, Callable[[Path], None], str | None]] = {
    "hydrate": ("settings.json", _hydrate, TEMPLATE),
    "env": (".env", _start, TEMPLATE),
    "ensure": ("settings.json", _ensure, TEMPLATE),
    "ensure-without-a-template": ("settings.json", _ensure, None),
}


@pytest.fixture
def repair(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Callable[[], None]]:
    name, run, template = REPAIRS[request.param]
    monkeypatch.setattr(config_bootstrap, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_bootstrap, "ESSENTIAL_CONFIGS", ["settings.json"])
    if template is not None:
        (tmp_path / f"{name}.example").write_text(template, encoding="utf-8")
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
    for module in (core_bootstrap, config_bootstrap):
        monkeypatch.setattr(module, "really_missing", lambda *_args, **_kwargs: True)

    run()

    assert path.read_text(encoding="utf-8") == "mine"


@pytest.mark.parametrize("repair", REPAIRS, indirect=True)
def test_start_up_still_fills_in_what_is_missing(
    repair: tuple[Path, Callable[[], None]], swap: Swap
) -> None:
    """補好之後，先前記的「不在」也要忘記：沒有人看過它，接著又在換."""
    path, run = repair
    example = path.with_name(f"{path.name}.example")
    expected = example.read_text(encoding="utf-8") if example.exists() else "{}"
    assert atomic_file.really_missing(path)

    run()

    assert path.read_text(encoding="utf-8") == expected
    swap.hide(path)
    assert not atomic_file.really_missing(path)


def test_a_new_file_that_could_not_be_written_whole_does_not_stay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """磁碟滿了留下寫到一半的檔，下次啟動會以為設定已經有了，讀的時候才說壞掉."""
    path = tmp_path / "a.json"

    def _full(_handle: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr("os.fsync", _full)
        with pytest.raises(OSError, match="No space"):
            atomic_file.create_only(path, b"{}")
    assert not path.exists()

    assert atomic_file.create_only(path, b"{}")


def test_a_new_file_that_could_not_be_opened_deletes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """打不開時不是自己建的：那裡可能有別人的檔."""
    path = _write(tmp_path / "a.json", {"mine": 1})

    def _refused(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError(errno.EACCES, "Permission denied")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", _refused)
        with pytest.raises(PermissionError):
            atomic_file.create_only(path, b"{}")

    assert json.loads(path.read_text(encoding="utf-8")) == {"mine": 1}


def test_a_file_from_a_template_keeps_the_permission_bits_of_the_template(tmp_path: Path) -> None:
    template, target = tmp_path / "a.json.example", tmp_path / "a.json"
    template.write_text("{}", encoding="utf-8")
    template.chmod(stat.S_IREAD)  # Windows 上只有「唯讀」這一個位元，兩邊都測得到

    assert core_bootstrap.restore_from_template(template, target)

    assert stat.S_IMODE(target.stat().st_mode) == stat.S_IMODE(template.stat().st_mode)
    for path in (template, target):
        path.chmod(stat.S_IREAD | stat.S_IWRITE)  # 讓暫存資料夾清得掉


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

    def _stop(ready: Path | str, _target: Path | str, **_kwargs: Any) -> None:
        made.append(Path(ready).name)
        raise PermissionError(1, "stop here")

    monkeypatch.setattr(resource_manager, "get_vault_path", lambda *_args: str(folder))
    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", _stop)
        patch.setattr(os, "replace", _stop)
        patch.setattr(atomic_file, "RETRY_WHEN_IN_USE", False)
        with pytest.raises(PermissionError):
            resource_manager.write_file_text(folder / "token_usage.json", "{}")
        with pytest.raises(PermissionError):
            atomic_file.replace_env_text(folder / ".env", "A=1\n")
        with pytest.raises(PermissionError):  # 任務看板
            resource_manager.write_file_text_no_follow(folder / "board.json", "{}")
        for name in ("soul.md", "config.json"):
            assert not soul_io.write_soul_file(AgentIdentity(agent_id="Aria"), name, "x")
    assert len(set(made)) == 5
    mine = ["notes.tmp", "notes.md.tmp", ".hidden.tmp", ".0123456789abcdef.tmp"]
    mine.append("a.json.draft001.tmp")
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
