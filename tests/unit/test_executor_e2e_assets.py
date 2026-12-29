"""iso-c2 C2-2：執行器端到端資產（tests/docker/isolation.compose.yml 與兩支檢查程式）不會悄悄失效.

- ``iso-exec`` 的設定和正式的 ``touka-executor`` 相同：只有映像、資料來源、volume 與網路名稱、
  ``restart`` 不同（測的才是正式的形狀）；
- 兩個網路都是 internal（不連網），``iso-exec`` 和 Touka 內部服務的替身 ``iso-internal``
  不共用網路；
- ``iso-client`` 是 proxy 的形狀，和執行器共用同一個 ipc volume、同一份資料，以及同一個專用空間
  （ADR-0332：同一個 volume、同一個位置，位置由設定帶入）；
- 映像名稱與資料夾可以從外面給（CI 用 ``ghcr.io/ci/touka-proxy:ci``、
  ``$RUNNER_TEMP/compose/data``）；
- 檢查程式一律經 ``sandboxed.py`` 先開 smoke 沙盒才載入專案程式（ADR-0214、禁令 63）；
- 執行器檢查的每一項都有跑，任何一項沒過整支就失敗（ADR-0388）。
"""

from __future__ import annotations

import ast
import re
import sys
from argparse import Namespace
from pathlib import Path, PurePosixPath

import pytest
import yaml

from tests.docker import executor_check
from tests.unit.test_executor_compose_security import (
    DOCKERFILE,
    EXECUTOR,
    Mount,
    _compose,
    _mounts,
    _proxy_data,
)

ROOT = Path(__file__).resolve().parents[2]
DOCKER = ROOT / "tests" / "docker"
E2E = "tests/docker/isolation.compose.yml"
PRODUCTION = "docker-compose.yml"
EXEC, CLIENT, INTERNAL, LANDLOCK = "iso-exec", "iso-client", "iso-internal", "iso-landlock"
IMAGE = "${TOUKA_ISO_IMAGE:-touka-iso-test-proxy:c2}"
DATA = "${TOUKA_ISO_DATA:?set TOUKA_ISO_DATA to the fake data folder}"
LAUNCHER = "/iso/tests/docker/sandboxed.py"
CHECKS = {CLIENT: "tests.docker.executor_check", LANDLOCK: "tests.docker.landlock_proxy_check"}
# 和正式設定逐鍵相同的部分（安全邊界本身）
MIRRORED = (
    "command", "user", "init", "read_only", "tmpfs", "cap_drop", "security_opt",
    "mem_limit", "pids_limit", "cpus", "environment", "sysctls", "healthcheck", "pull_policy",
)
# 正式設定有、測試設定刻意沒有的鍵：container_name（專案名稱 touka-iso-*）、depends_on（沒有 init）
NOT_MIRRORED = frozenset({"container_name", "depends_on"})


def _e2e() -> dict:
    return _compose(E2E)


def _service(name: str) -> dict:
    return _e2e()["services"][name]


def _production() -> dict:
    return _compose(PRODUCTION)["services"][EXECUTOR]


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = {alias.name for n in ast.walk(tree) if isinstance(n, ast.Import) for alias in n.names}
    names |= {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    return {name.split(".")[0] for name in names}


def test_e2e_has_exactly_the_four_services():
    assert set(_e2e()["services"]) == {EXEC, CLIENT, INTERNAL, LANDLOCK}


def test_iso_exec_mirrors_the_production_executor():
    production, iso = _production(), _service(EXEC)
    assert set(iso) == (set(production) - NOT_MIRRORED)
    assert {key: iso[key] for key in MIRRORED} == {key: production[key] for key in MIRRORED}
    shape = {(m.kind, m.target, m.read_only) for m in _mounts(production)}
    assert {(m.kind, m.target, m.read_only) for m in _mounts(iso)} == shape


def test_iso_exec_data_comes_from_the_fake_data_folder():
    """資料根底下的掛載照相對路徑（``mcp_servers/managed``），其他照最後一段名稱."""
    data = _proxy_data(PRODUCTION)
    for mount in _mounts(_service(EXEC)):
        if mount.kind == "bind":
            target = PurePosixPath(mount.target)
            rel = target.relative_to(data) if target.is_relative_to(data) else target.name
            assert mount.source == f"{DATA}/{rel}"


def test_every_service_uses_the_given_image_and_never_restarts():
    for name, service in _e2e()["services"].items():
        assert service["image"] == IMAGE, name
        assert service["pull_policy"] == "never", name
        assert service["restart"] == "no", name
        assert "container_name" not in service, name


def test_networks_are_internal_and_the_executor_shares_none_with_touka():
    compose = _e2e()
    assert all(net == {"internal": True} for net in compose["networks"].values())
    exec_nets = set(compose["services"][EXEC]["networks"])
    assert exec_nets == {"exec"}
    assert set(compose["services"][INTERNAL]["networks"]) == {"touka"}
    assert set(compose["services"][CLIENT]["networks"]) == {"touka"}
    assert compose["services"][LANDLOCK]["network_mode"] == "none"


def test_client_is_proxy_shaped_and_shares_the_executor_ipc_and_data():
    client, iso = _service(CLIENT), _service(EXEC)
    ipc = iso["command"][iso["command"].index("--ipc-dir") + 1]
    assert client["user"] == "1001:1001"
    assert Mount("volume", "ipc", ipc, False) in _mounts(client)
    assert Mount("bind", DATA, str(_proxy_data(PRODUCTION)), False) in _mounts(client)
    assert client["depends_on"][EXEC] == {"condition": "service_healthy"}
    args = client["command"]
    assert args[args.index("--ipc") + 1] == ipc
    assert "env_file" not in client


def test_client_shares_the_executor_project_space_from_the_settings():
    client, iso = _service(CLIENT), _service(EXEC)
    space = iso["command"][iso["command"].index("--project-root") + 1]
    assert Mount("volume", "projects", space, False) in _mounts(iso)
    assert Mount("volume", "projects", space, False) in _mounts(client)
    assert f"TOUKA_PROJECTS_DIR={space}" in client["environment"]
    overrides = _layout_overrides(DOCKER / "executor_check.py")
    assert "projects_root" not in overrides  # 照設定拿錨點，不自己組


@pytest.mark.parametrize("name", [CLIENT, LANDLOCK])
def test_checks_run_through_the_sandbox_launcher_from_a_read_only_repo(name):
    service = _service(name)
    assert service["command"][:4] == ["python", "-B", LAUNCHER, CHECKS[name]]
    assert Mount("bind", "${TOUKA_ISO_REPO:-../..}", "/iso", True) in _mounts(service)
    image_path = re.search(r"(?m)^ENV PYTHONPATH=(\S+)$", DOCKERFILE)[1]  # 映像的 src，不是 repo 的
    assert f"PYTHONPATH=/iso:{image_path}" in service["environment"]


def test_landlock_check_is_a_profile_with_fast_open_off():
    service = _service(LANDLOCK)
    assert service["profiles"] == ["landlock"]
    assert service["sysctls"] == {"net.ipv4.tcp_fastopen": 0}


def _layout_overrides(path: Path) -> set[str]:
    """檢查程式替換版面的欄位；``**`` 展開記成 ``**``，直接建 ``SandboxLayout`` 記成它的名字."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
        if name == "SandboxLayout":
            found.add(name)
        if name == "replace":
            found |= {keyword.arg or "**" for keyword in node.keywords}
    return found


def test_landlock_check_takes_its_sandbox_state_from_the_settings():
    """ST 只有一個來源（RM，ADR-0293 P7）：檢查程式不自組 ST 與 data 根.

    ST 由 compose 的設定指到這個服務自己的 tmpfs 底下（不是掛載點本身：那裡是 1777、smoke 沙盒
    也在裡面）。
    """
    service = _service(LANDLOCK)
    states = [
        PurePosixPath(entry.split("=", 1)[1])
        for entry in service["environment"]
        if entry.startswith("TOUKA_SANDBOX_STATE_DIR=")
    ]
    assert len(states) == 1
    tmpfs = [PurePosixPath(entry.split(":", 1)[0]) for entry in service["tmpfs"]]
    assert any(states[0] != mount and states[0].is_relative_to(mount) for mount in tmpfs)
    overrides = _layout_overrides(DOCKER / "landlock_proxy_check.py")
    assert overrides
    assert not overrides & {"state_root", "data_root", "**", "SandboxLayout"}


def test_executor_check_takes_its_sandbox_state_from_the_settings():
    """iso-client 也不自組 ST（照 RM，沒設就是 ``unset``）；data 根是已知例外（和執行器共用）."""
    assert not any(
        entry.startswith("TOUKA_SANDBOX_STATE_DIR=") for entry in _service(CLIENT)["environment"]
    )
    overrides = _layout_overrides(DOCKER / "executor_check.py")
    assert "data_root" in overrides
    assert not overrides & {"state_root", "**", "SandboxLayout"}


def test_launcher_loads_no_project_code_before_the_sandbox():
    imports = _imports(DOCKER / "sandboxed.py")
    assert imports <= set(sys.stdlib_module_names) | {"__future__", "tests"}
    text = (DOCKER / "sandboxed.py").read_text(encoding="utf-8")
    assert text.index("enable_smoke_sandbox(") < text.index("runpy.run_module(")


@pytest.mark.parametrize("module", sorted(CHECKS.values()))
def test_check_modules_refuse_to_run_outside_the_sandbox(module):
    text = (ROOT / Path(*module.split("."))).with_suffix(".py").read_text(encoding="utf-8")
    assert "network_guard.is_installed()" in text


EXECUTOR_CHECKS = sorted(name for name in vars(executor_check) if name.startswith("check_"))


async def _exit_code(monkeypatch, broken=None, outcome=False):
    """每一項檢查換成固定的結果（``broken`` 那一項沒過或出錯），真的跑一次 ``run_checks``."""

    def fixed(name):
        async def check(*_args):
            if name == broken and isinstance(outcome, Exception):
                raise outcome
            return outcome if name == broken else True

        return check

    async def connect(_args):
        return object()

    monkeypatch.setattr(executor_check, "connect", connect)
    for name in ("_prepare", "_prepare_projects"):
        monkeypatch.setattr(executor_check, name, lambda _session: None)
    for name in EXECUTOR_CHECKS:
        monkeypatch.setattr(executor_check, name, fixed(name))
    return await executor_check.run_checks(Namespace(ipc=None, internal="", port=0))


async def test_the_executor_checks_pass_when_every_one_does(monkeypatch):
    assert "check_drawing" in EXECUTOR_CHECKS
    assert await _exit_code(monkeypatch) == 0


@pytest.mark.parametrize("broken", EXECUTOR_CHECKS)
async def test_any_failed_executor_check_fails_the_whole_run(monkeypatch, broken):
    """結束碼就是 CI 的結果：少叫一項、或只要一項過就算過，都會讓壞掉的映像照樣綠."""
    assert await _exit_code(monkeypatch, broken) == 1


async def test_a_check_that_blows_up_fails_the_whole_run(monkeypatch):
    assert await _exit_code(monkeypatch, "check_video", RuntimeError("no ffmpeg")) == 1


async def test_nothing_checked_is_not_a_pass(monkeypatch):
    """執行器沒起來時一項都沒檢查，不能算過."""

    async def connect(_args):
        return None

    monkeypatch.setattr(executor_check, "connect", connect)
    assert await executor_check.run_checks(Namespace(ipc=None, internal="", port=0)) == 1


async def test_every_drawing_project_is_checked(monkeypatch):
    """照說明教的 uv 裝的那一份也要畫過：只有它證明有 3 天預設時照樣裝得起來."""
    drawn = []

    async def check(_session, name):
        drawn.append(name)
        return True

    async def fine(*_args):
        return True

    async def connect(_args):
        return object()

    monkeypatch.setattr(executor_check, "connect", connect)
    for name in ("_prepare", "_prepare_projects"):
        monkeypatch.setattr(executor_check, name, lambda _session: None)
    for name in EXECUTOR_CHECKS:
        monkeypatch.setattr(executor_check, name, check if name == "check_drawing" else fine)
    assert await executor_check.run_checks(Namespace(ipc=None, internal="", port=0)) == 0
    assert drawn == list(executor_check.DRAWING_PROJECTS) == ["drawing", "drawing-uv"]


@pytest.mark.parametrize("code", [0, 1])
def test_the_result_becomes_the_exit_code(monkeypatch, code):
    """CI 只看結束碼：檢查的結果要一路傳出去."""

    async def run_checks(_args):
        return code

    monkeypatch.setattr(executor_check.network_guard, "is_installed", lambda: True)
    monkeypatch.setattr(executor_check, "parse_args", lambda _argv: None)
    monkeypatch.setattr(executor_check, "run_checks", run_checks)
    assert executor_check.main() == code
    last = Path(executor_check.__file__).read_text(encoding="utf-8").rstrip().splitlines()[-2:]
    assert last == ['if __name__ == "__main__":', "    sys.exit(main())"]


def test_compose_documents_the_ci_parameters():
    text = (ROOT / E2E).read_text(encoding="utf-8")
    for needle in ("TOUKA_ISO_IMAGE", "ghcr.io/ci/touka-proxy:ci", "TOUKA_ISO_DATA", "touka-iso-"):
        assert needle in text
    assert yaml.safe_load(text)["volumes"] == {"ipc": None, "exec-state": None, "projects": None}
