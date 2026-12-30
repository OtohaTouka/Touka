"""執行器檢查共用的部分：照 proxy 正式的路徑在執行器裡跑一條指令，結果一項寫一行.

``executor_check.py`` 以 ``__main__`` 執行，別的檢查檔不能反過來匯入它，所以共用的放在這裡。只有
``tests/docker/sandboxed.py`` 開好 smoke 沙盒之後才會載入（它匯入專案程式）。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import struct
import sys
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.models.identity import AgentIdentity
from src.services.execution_broker import spawn_exec
from src.services.isolation.profiles import (
    build_agent_command_profile,
    build_project_command_profile,
)
from src.services.isolation.runners import ExecRequest, ProfileSource

if TYPE_CHECKING:
    from pathlib import Path

    from src.services.isolation.consent import ExecutionGrant
    from src.services.isolation.profiles import SandboxLayout, SandboxProfile
    from src.services.isolation.runners import RunnerBroker
    from src.services.isolation.status import IsolationMonitor

OWNER = "Alice"
AGENT_PATH = "/usr/local/bin:/usr/bin:/bin"
COMMAND_SECONDS = 60.0


@dataclass(frozen=True)
class Outcome:
    """一條代理人指令的結果；``code`` 是 None 表示本機逾時、relay 被殺掉。"""

    code: int | None
    output: str
    failure: str | None
    seconds: float


@dataclass(frozen=True)
class Session:
    """proxy 這邊的接線：版面、monitor、broker、grant 與執行器 READY 的 state_root。"""

    layout: SandboxLayout
    monitor: IsolationMonitor
    broker: RunnerBroker
    grant: ExecutionGrant
    state_root: str

    def drive(self, owner: str) -> Path:
        """代理人的資料夾（proxy 與執行器掛的是同一個實體資料夾）。"""
        return self.layout.data_root / "personal_drive" / owner

    def project(self, name: str) -> Path:
        """專用空間裡的專案（同一個 volume、同一個位置；``connect`` 確認過錨點有設）。"""
        anchor = self.layout.projects_root
        assert anchor is not None
        return anchor / name


def emit(check: str, ok: bool, **detail: object) -> bool:
    """寫一行結果；回傳 ``ok``。"""
    sys.stdout.write(json.dumps({"check": check, "ok": ok, **detail}, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return ok


async def run_agent(
    session: Session,
    argv: tuple[str, ...],
    *,
    timeout: float = COMMAND_SECONDS,
    max_seconds: int | None = None,
) -> Outcome:
    """照正式的路徑跑一條代理人指令：acquire → plan → spawn relay → release → 讀狀態."""
    identity = AgentIdentity.for_role(OWNER, "Owner", capabilities=[])

    async def build(location: str, executor_state: str | None) -> SandboxProfile:
        return await build_agent_command_profile(
            identity, session.drive(OWNER), layout=session.layout, location=location,
            block_ports=session.monitor.block_ports(location), executor_state=executor_state,
        )

    source = ProfileSource(build, None)
    return await _run(session, source, argv, timeout=timeout, max_seconds=max_seconds)


async def run_project(
    session: Session,
    name: str,
    argv: tuple[str, ...],
    *,
    timeout: float = COMMAND_SECONDS,
    max_seconds: int | None = None,
    path: str = AGENT_PATH,
    no_network: bool = False,
) -> Outcome:
    """專用空間的專案指令（ADR-0332）：專案的 profile、來源標成 dedicated（只用執行器）."""

    async def build(location: str, executor_state: str | None) -> SandboxProfile:
        return await build_project_command_profile(
            name, session.project(name), agent_id=OWNER, layout=session.layout,
            location=location, block_ports=session.monitor.block_ports(location),
            executor_state=executor_state,
        )

    source = ProfileSource(build, None, dedicated=True)
    return await _run(
        session, source, argv, timeout=timeout, max_seconds=max_seconds, path=path,
        no_network=no_network,
    )


async def _run(
    session: Session,
    source: ProfileSource,
    argv: tuple[str, ...],
    *,
    timeout: float = COMMAND_SECONDS,
    max_seconds: int | None = None,
    path: str = AGENT_PATH,
    no_network: bool = False,
) -> Outcome:
    acquired = await session.broker.acquire(session.grant, source)
    request = ExecRequest(
        argv=argv, env={"PATH": path}, profile=acquired.profile, max_seconds=max_seconds,
        no_network=no_network,
    )
    plan = acquired.runner.plan(request)
    started = time.monotonic()
    try:
        proc = await spawn_exec(
            *plan.argv, cwd=plan.cwd, env=plan.env, pass_fds=plan.pass_fds, close_fds=True,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, new_process_group=True,
        )
    finally:
        plan.release()
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        os.killpg(proc.pid, signal.SIGKILL)  # 同正式的終端：殺掉 relay 的整個群組
        await proc.wait()
        return Outcome(None, "", None, time.monotonic() - started)
    status = plan.status.read() if plan.status is not None else b""
    failure = acquired.runner.failure(status)
    return Outcome(
        proc.returncode, out.decode("utf-8", "replace"), failure.code if failure else None,
        time.monotonic() - started,
    )


def _last_json(text: str) -> dict:
    lines = [line for line in text.splitlines() if line.startswith("{")]
    return json.loads(lines[-1]) if lines else {}


def _fresh_project(session: Session, name: str) -> Path:
    root = session.project(name)
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir()
    return root


def _png_size(path: Path) -> tuple[int, int] | None:
    data = path.read_bytes() if path.is_file() else b""
    return struct.unpack(">II", data[16:24]) if data.startswith(b"\x89PNG") else None
