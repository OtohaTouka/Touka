"""執行時指定「完全沒有網路」（ADR-0394）：選項怎麼走到啟動器、哪裡一律拒絕.

- spec 的選用鍵 ``no_network``：沒帶就是 ``False``、不出現在 spec 裡；不是布林值的一律拒絕。
- 不認得這個鍵的舊啟動器以 ``spec_invalid`` 拒絕、指令不執行（不會變成有網路地跑）。
- 要求的那一頭也只收布林：``None``、``0`` 不能當成「沒有要求」而有網路地跑。
- ``DirectRunner`` 沒有啟動器，擋不了：人按過「未隔離」也一樣拒絕。
- 只有 Touka 自己的程式能設：產品裡還沒有人用它，工具的參數表也沒有它。

過濾本身與啟動器的試開在 ``test_landlock_kernel_pure.py``；真核心在 ``test_isolation_linux.py``；
真的瀏覽器在 ``tests/docker/no_network_check.py``。
"""

from __future__ import annotations

import ast
import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from src.models.identity import AgentIdentity
from src.sandbox_kernel import launcher
from src.services.isolation import agent_command
from src.services.isolation.agent_command import CommandScope, PreparedCommand
from src.services.isolation.consent import Consent, ExecutionGrant
from src.services.isolation.runners import (
    DirectRunner,
    ExecRequest,
    ExecutorRunner,
    IsolationUnavailableError,
    LandlockRunner,
)

from tests.support.isolation import fake_kernel_layout, install_real_broker, pinned_snapshot
from tests.unit.test_executor_runner_security import (
    BOOT,
    FS_TCP,
    REAL_COMMAND_PROFILE,
    _layout,
    _profile,
)
from tests.unit.test_executor_runner_security import _request as _executor_request
from tests.unit.test_launcher_exec_env_security import (
    PRE_C2_3_TOP_KEYS,
    _check,
    _code,
    _document,
    _parse,
    _start,
)

if TYPE_CHECKING:
    from src.services.isolation.runners import LaunchPlan

sp = launcher.spec
ALICE = AgentIdentity.for_role("Alice", "Owner", capabilities=[])
ROOT = Path(__file__).resolve().parents[2]
SOURCES = ("ToukaProxy/src", "ToukaMemory/src", "ToukaHeartbeat", "ToukaDispatch")
# 這個選項之前的啟動器認得的頂層欄位
OLD_TOP_KEYS = PRE_C2_3_TOP_KEYS | {"exec_env"}


# ── spec 的格式 ─────────────────────────────────────────────────────────────────────


def test_no_network_is_off_unless_the_spec_says_so():
    assert _parse(_document()).no_network is False
    assert _parse(_document(no_network=False)).no_network is False
    assert _parse(_document(no_network=True)).no_network is True


@pytest.mark.parametrize("value", ["yes", "true", 1, 0, None, [True]])
def test_no_network_takes_only_a_plain_yes_or_no(value):
    assert _code(_document(no_network=value)) == "spec_invalid"


def test_a_launcher_that_predates_no_network_runs_nothing(monkeypatch):
    """舊的啟動器看到不認得的鍵就拒絕：版本對不上時不會有網路地跑；沒帶的照收."""
    reached: list[str] = []
    monkeypatch.setattr(sp, "_TOP_KEYS", OLD_TOP_KEYS)
    monkeypatch.setattr(launcher, "_linux_landlock", lambda: reached.append("landlock"))
    monkeypatch.setattr(launcher, "_exec", lambda *_args: reached.append("exec") or 0)
    assert _parse(_document()).no_network is False
    spec_r, spec_w = os.pipe()
    status_r, status_w = os.pipe()
    os.write(spec_w, json.dumps(_document(no_network=True)).encode())
    os.close(spec_w)
    os.set_blocking(status_r, False)
    try:
        argv = ["--spec-fd", str(spec_r), "--status-fd", str(status_w), "--", "true"]
        assert launcher.main(argv) == sp.FAILURE_EXIT
        assert os.read(status_r, 4096) == b"spec_invalid\n"
    finally:
        os.close(status_r)
    assert reached == []


def test_the_executor_hands_no_network_to_its_launcher():
    """伺服器程式不用改：START 的 spec 驗過之後，交給啟動器的那份還帶著它."""
    document = _start({})
    assert "no_network" not in json.loads(_check(document).spec)
    document["spec"]["no_network"] = True
    assert json.loads(_check(document).spec)["no_network"] is True


# ── runner ──────────────────────────────────────────────────────────────────────────


def _landlock_spec(plan: LaunchPlan) -> dict:
    fd = int(plan.argv[plan.argv.index("--spec-fd") + 1])
    chunks = []
    while chunk := os.read(fd, 65536):
        chunks.append(chunk)
    return json.loads(b"".join(chunks))


def _spec_of(tmp_path: Path, kind: str, **option: bool) -> dict:
    """這種 runner 交出去的 spec（同一條指令，只差有沒有帶選項）."""
    kernel = _layout(tmp_path).kernel_dir
    if kind == "landlock":
        runner = LandlockRunner(kernel, FS_TCP, python=sys.executable)
        request = ExecRequest(argv=("true",), env={}, profile=_profile(tmp_path), **option)
        plan = runner.plan(request)
        read = _landlock_spec
    else:
        runner = ExecutorRunner(kernel, tmp_path / "ipc", BOOT, FS_TCP, python=sys.executable)
        request = ExecRequest(
            argv=("true",), env={}, profile=_profile(tmp_path, "executor"), **option
        )
        plan = runner.plan(request)
        read = _executor_start_spec
    try:
        return read(plan)
    finally:
        plan.release()
        plan.read_status()


def _executor_start_spec(plan: LaunchPlan) -> dict:
    return _executor_request(plan)["start"]["spec"]


@pytest.mark.parametrize("kind", ["landlock", "executor"])
def test_both_runners_pass_no_network_on_and_nothing_else_changes(tmp_path, kind):
    plain = _spec_of(tmp_path, kind)
    assert "no_network" not in plain and _spec_of(tmp_path, kind, no_network=False) == plain
    assert _spec_of(tmp_path, kind, no_network=True) == {**plain, "no_network": True}


# 不是是或否的值：看起來像「沒有」的那幾個最要緊，放過去就是有網路地跑、也沒有任何錯誤
NOT_A_CHOICE = [None, 0, "", [], 1, "no", "false", [True]]


@pytest.mark.parametrize("value", NOT_A_CHOICE)
def test_asking_with_anything_but_a_plain_yes_or_no_runs_nothing(tmp_path, value):
    def _asked(option: object) -> ExecRequest:
        return ExecRequest(argv=("true",), env={}, profile=_profile(tmp_path), no_network=option)

    with pytest.raises(IsolationUnavailableError) as raised:
        _asked(value)
    assert raised.value.reason == "isolation_unavailable"
    assert [_asked(option).no_network for option in (True, False)] == [True, False]


def test_running_without_isolation_refuses_no_network(tmp_path):
    request = ExecRequest(argv=("true",), env={}, profile=_profile(tmp_path), no_network=True)
    with pytest.raises(IsolationUnavailableError) as raised:
        DirectRunner().plan(request)
    assert raised.value.reason == "isolation_unavailable"
    plain = ExecRequest(argv=("true",), env={}, profile=_profile(tmp_path))
    assert DirectRunner().plan(plain).argv == ("true",)


# ── prepare_command 與 report ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("state_missing", [False, True], ids=["profile", "unbound"])
async def test_a_person_allowing_unisolated_does_not_allow_no_network(
    monkeypatch, tmp_path, state_missing
):
    """人按過「未隔離」：照舊能直接跑；要沒有網路的就拒絕（組不出 profile 換成空的那份也一樣）."""
    layout = fake_kernel_layout(tmp_path)
    snap = pinned_snapshot("none", local_status="unavailable", abi=0, reason="selftest_failed")
    install_real_broker(monkeypatch, snap, layout)
    if state_missing:
        monkeypatch.setattr(agent_command, "build_command_profile", REAL_COMMAND_PROFILE)

        async def _no_profile(*_args: object, **_kwargs: object) -> None:
            raise OSError

        monkeypatch.setattr(agent_command, "build_agent_command_profile", _no_profile)
    grant = ExecutionGrant("none", Consent(subject="s", fallback="direct"))
    scope = CommandScope(ALICE, grant)
    prepared = await agent_command.prepare_command(scope, ["true"], {}, tmp_path)
    assert isinstance(prepared.runner, DirectRunner) and prepared.plan.argv == ("true",)
    with pytest.raises(IsolationUnavailableError):
        await agent_command.prepare_command(scope, ["true"], {}, tmp_path, no_network=True)


async def test_prepare_command_carries_no_network_to_the_launcher(monkeypatch, tmp_path):
    install_real_broker(monkeypatch, pinned_snapshot("landlock"), fake_kernel_layout(tmp_path))
    scope = CommandScope(ALICE, ExecutionGrant("landlock"))
    seen = {}
    for option in (False, True):
        prepared = await agent_command.prepare_command(
            scope, ["true"], {}, tmp_path, no_network=option
        )
        seen[option] = _landlock_spec(prepared.plan)
        prepared.plan.release()
        assert prepared.report() is None
    assert seen[True] == {**seen[False], "no_network": True}


@pytest.mark.parametrize("value", NOT_A_CHOICE)
async def test_prepare_command_does_not_read_a_wrong_value_as_no(monkeypatch, tmp_path, value):
    install_real_broker(monkeypatch, pinned_snapshot("landlock"), fake_kernel_layout(tmp_path))
    scope = CommandScope(ALICE, ExecutionGrant("landlock"))
    with pytest.raises(IsolationUnavailableError):
        await agent_command.prepare_command(scope, ["true"], {}, tmp_path, no_network=value)


def test_report_says_why_the_command_never_ran(monkeypatch, tmp_path):
    """讀完就丟的話，叫它的程式只知道沒有結果、說不出原因."""
    told: list[str] = []
    monkeypatch.setattr(agent_command.isolation_monitor, "report_failure", told.append)
    profile = _profile(tmp_path)
    runner = LandlockRunner(_layout(tmp_path).kernel_dir, FS_TCP, python=sys.executable)

    def _run(status: bytes) -> str | None:
        plan = runner.plan(ExecRequest(argv=("true",), env={}, profile=profile, no_network=True))
        os.write(plan.pass_fds[1], status)
        plan.release()
        return PreparedCommand(runner, plan, profile).report()

    assert _run(b"process_setup\n") == "process_setup"
    assert _run(b"") is None
    assert told == ["process_setup"]  # 請求重探照舊，只有真的有代碼時


# ── 沒有別的入口 ──────────────────────────────────────────────────────────────────────


def _mentions(tree: ast.AST) -> list[str]:
    """這份程式怎麼用到這個名稱：傳參數、當字典的鍵、函式收它、設定或讀欄位."""
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "no_network":
            found.append(f"no_network={ast.unparse(node.value)}")
        elif isinstance(node, ast.arg) and node.arg == "no_network":
            found.append("parameter")
        elif isinstance(node, ast.Dict):
            found += ["dict key" for key in node.keys if _is_name(key)]
        elif isinstance(node, ast.Subscript) and _is_name(node.slice):
            found.append(f"[{type(node.ctx).__name__}]")
        elif isinstance(node, ast.AnnAssign) and ast.unparse(node.target) == "no_network":
            found.append(f"field = {ast.unparse(node.value) if node.value else ''}")
    return sorted(found)


def _is_name(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and node.value == "no_network"


def test_only_the_isolation_layer_knows_no_network_and_nothing_turns_it_on():
    """全部的用法都列在這裡：多一個入口（工具的參數、傳 True 的程式）就紅，要改的人自己來看一次.

    ``runners`` 與 ``agent_command`` 只轉交；值都不是寫死的。
    """
    found = {}
    for folder in SOURCES:
        for path in sorted((ROOT / folder).rglob("*.py")):
            if ".venv" in path.parts or "node_modules" in path.parts:
                continue
            uses = _mentions(ast.parse(path.read_text(encoding="utf-8")))
            if uses:
                found[path.relative_to(ROOT).as_posix()] = uses
    assert found == {
        "ToukaProxy/src/sandbox_kernel/spec.py": [
            "field = False", "no_network=_flag(document, 'no_network', False)",
        ],
        "ToukaProxy/src/services/isolation/agent_command.py": [
            "no_network=no_network", "parameter",
        ],
        "ToukaProxy/src/services/isolation/runners.py": [
            "[Store]", "field = False", "no_network=no_network", "no_network=request.no_network",
            "no_network=request.no_network", "parameter", "parameter",
        ],
    }


def test_the_scan_sees_every_way_in():
    """對照：上面的掃描認得出每一種寫法."""
    source = """
prepare_command(scope, argv, no_network=True)
schema = {"properties": {"no_network": {"type": "boolean"}}}
def tool(command: str, no_network: bool = False): ...
spec["no_network"] = False
"""
    assert _mentions(ast.parse(source)) == [
        "[Store]", "dict key", "no_network=True", "parameter",
    ]
