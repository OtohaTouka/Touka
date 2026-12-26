"""在使用者電腦上跑程式的測試共用（ADR-0353 PR 6a）：配對的人自己從網頁開始的一輪，與假的小幫手.

用真的通道、真的章、真的執行器；小幫手只有假的外殼（收工作、核對章、問 Touka、回報），不啟動任何
程式。配對檔寫在 tmp_path。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import importlib
import inspect
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from src.models.identity import AgentIdentity
from src.models.local_bridge import (
    LocalFolderReport,
    LocalJobResult,
    LocalLeaseReport,
    LocalRunConfirm,
    LocalRunReport,
)
from src.routers import local_bridge as router_module
from src.services import local_bridge as bridge_module
from src.services import local_bridge_pairing as pairing_module
from src.services import local_execution as execution_module
from src.services import local_folder_access as access_module
from src.services import local_folder_recheck as recheck_module
from src.services import local_runs as runs_module
from src.services.local_bridge_pairing import LocalPairingStore
from src.services.local_execution import LocalCommand, begin_local_turn
from src.services.local_folder_access import Basis, FolderPass
from src.services.local_folder_souls import LocalFolderSoulsStore, folder_key
from src.services.running_commands import TURN_MARK_KEY, command_owner, running_commands
from src.services.stream_buffer_service import stream_buffer_service
from src.utils.isolation_policy import LOCAL_TERMINAL_TOOL
from src.utils.local_bridge_gate import LOCAL_TALK_KEY, Asker, LocalTalk, LocalTurn, Whose
from src.utils.presence import TURN_PRESENCE, TURN_STREAM_ID
from touka_local.protocol import Decision
from touka_local.signing import run_signature_ok

from tests.support.hook_wiring import SOUL, executor_with, run_tool
from tests.support.presence import fresh

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest
    from src.models.local_bridge import LocalFolderEntry, LocalJob
    from src.services.local_bridge import LocalBridge

# 每一圈等多久。Windows 的計時約 16 毫秒一格，比它短的等待馬上返回：整個迴圈空轉，讀資料庫的執行緒
# 會等上好幾秒
TICK: Final = 0.02
PERSON: Final = "owner-1"
SESSION: Final = "s-hook"
LEASE: Final = "L" * 22
MARK: Final = "a" * 64
VERSION: Final = "0.18.0"
PLAIN: Final = r".\.venv\Scripts\python.exe -"
UNCLEAR: Final = "md saves && echo done"
FOLDER: Final = "Games"
PLACE: Final = "相片/家 2026/Games"
# 使用者挑了這個靈魂用這個資料夾（ADR-0376）
# 本人在網頁上、自己的對話：聊天端點寫進 ctx 的那一格
OWN_TALK: Final = {LOCAL_TALK_KEY: LocalTalk(SESSION, Whose.OWN, web=True)}
MAY_USE: Final = FolderPass(Asker(PERSON, SOUL.agent_id), (folder_key(PLACE),))


def place_of(name: str) -> str:
    """每個開放名稱一個自己的位置；``FOLDER`` 的是 ``PLACE``."""
    return PLACE.replace(FOLDER, name)


def local_command(**changes: Any) -> LocalCommand:
    """一個看得懂的指令；``decided_by`` 預設是要人按."""
    values: dict[str, Any] = {
        "command": r".\a.exe",
        "given": "",
        "folder": FOLDER,
        "path": PLACE,
        "subfolder": "",
        "may_use": MAY_USE,
        "turn": LocalTurn(PERSON, MARK, LEASE),
        "conversation": "對話",
        "owner": command_owner(
            SOUL, user_id=PERSON, sessions=(SESSION,), project_id=None, folder=None, since=0,
            turn_since=0,
        ),
        "heard": 0,
    }  # fmt: skip
    return LocalCommand(**values | changes)


@dataclass
class Program:
    """假的程式：印出來的東西與現在的樣子."""

    output: bytes = b""
    running: bool = False
    code: int | None = 0
    why: str = "ended"
    cut: bool = False


@dataclass
class FakeHelper:
    """假的小幫手。``on`` 可以換掉某個動作的回法；``confirm`` 為 False 時不問 Touka 就回報."""

    bridge: LocalBridge
    key: bytes
    present: bool = True
    program: Program = field(default_factory=Program)
    decided_by: str | None = None  # 人在小幫手的視窗按的是 ``helper_window``
    on: dict[str, Callable[[LocalJob], Any]] = field(default_factory=dict)
    before_confirm: Callable[[], Any] | None = None
    jobs: list[LocalJob] = field(default_factory=list)
    answers: list[bool] = field(default_factory=list)
    lease: str | None = LEASE
    version: str | None = None  # 不寫就是 ``VERSION``
    gone: bool = False  # 換成真的小幫手時關掉
    _tasks: set[asyncio.Task[None]] = field(default_factory=set)

    def named(self, action: str) -> list[LocalJob]:
        return [job for job in self.jobs if job.action == action]

    async def serve(self) -> None:
        while not self.gone:
            lease = LocalLeaseReport(id=self.lease, remaining_seconds=3600) if self.lease else None
            version = self.version or VERSION
            got = await self.bridge.poll(1, version, hold=TICK, lease=lease)
            if got is not None and got.job is not None:
                self.jobs.append(got.job)
                task = asyncio.create_task(self._do(got.job))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            await asyncio.sleep(0)

    async def _do(self, job: LocalJob) -> None:
        special = self.on.get(job.action)
        answer = special(job) if special is not None else self._usual(job)
        if inspect.isawaitable(answer):
            answer = await answer
        if answer is not None:
            self.bridge.deliver(job.id, 1, answer)

    def _usual(self, job: LocalJob) -> Any:
        if job.action == "run_presence":
            return LocalJobResult(status="ok", data={"away": not self.present})
        if job.action == "run_stop":
            was = self.program.running
            if was:
                self.program.running, self.program.why = False, "withdrawn"
            return LocalJobResult(status="ok", data={"stopped": was, "by_person": False})
        if job.action == "run_output":
            return self.output_of(self.program, job.args["start"])
        return self.run(job)

    @staticmethod
    def output_of(program: Program, start: int) -> LocalJobResult:
        data = program.output[start : start + 384 * 1024]
        return LocalJobResult(
            status="ok",
            data={
                "data": base64.b64encode(data).decode("ascii"),
                "next": start + len(data),
                "running": program.running,
                "code": None if program.running else program.code,
                "why": "" if program.running else program.why,
                "cut": program.cut,
            },
        )

    async def run(self, job: LocalJob) -> LocalJobResult:
        assert job.decision is not None
        decision = Decision(**job.decision.model_dump(), shown="")
        assert run_signature_ok(self.key, job.id, job.args, decision)
        if self.before_confirm is not None:
            done = self.before_confirm()
            if inspect.isawaitable(done):
                await done
        if not await self.ask(job):
            return LocalJobResult(status="refused", code="run_not_confirmed")
        data = {"run": f"run-{len(self.named('run'))}"}
        if job.decision.decided_by == "helper_prompt":
            data["decided_by"] = "helper_window"
        return LocalJobResult(status="ok", data=data)

    async def ask(self, job: LocalJob) -> bool:
        assert job.decision is not None
        asked = LocalRunConfirm(nonce=job.decision.nonce, helper_nonce="h" * 22)
        self.answers.append(await self.bridge.confirm_run(job.id, 1, asked.nonce))
        return self.answers[-1]


@dataclass
class LocalRig:
    """一輪對話與它的小幫手；``mark`` 是帳號現在的標記."""

    helper: FakeHelper
    bridge: LocalBridge
    ctx: dict[str, Any]
    executor: Any
    stream_id: str
    souls: LocalFolderSoulsStore
    wiring: dict[str, Callable[[], Any]]  # 其他模組要換成同一份時用
    mark: str | None = MARK
    streamed: list[str] = field(default_factory=list)

    async def call(self, args: dict[str, Any], *, mode: str = "YOLO") -> str:
        """經真的執行器呼叫一次工具."""
        self.ctx["auth_level"] = mode
        result, events = await run_tool(
            self.executor,
            LOCAL_TERMINAL_TOOL,
            args,
            mode=mode,
            present=bool(self.ctx.get("resumable_stream")),
            extra=self.ctx,
        )
        self.streamed += [e["chunk"] for e in events if e.get("type") == "tool_stream"]
        return result

    async def run(self, command: str = PLAIN, *, mode: str = "YOLO", **args: Any) -> str:
        return await self.call(
            {"action": "run", "folder": FOLDER, "command": command, **args}, mode=mode
        )

    @property
    def sent(self) -> list[tuple[str, str]]:
        """送給小幫手的每一個 ``run``：誰決定的、為什麼要人按."""
        return [
            (job.decision.decided_by, job.args["reasons"])
            for job in self.helper.named("run")
            if job.decision is not None
        ]


def given(monkeypatch: pytest.MonkeyPatch, folders: list[LocalFolderEntry]) -> None:
    """這些資料夾開著，而且名單上都有這個靈魂."""
    keys = frozenset(folder_key(one.path) for one in folders)
    basis = Basis(own=keys, project=(), main=None, unsure=False)
    monkeypatch.setattr(access_module, "basis_of", lambda *_args, **_kw: basis)
    monkeypatch.setattr(access_module, "open_folders", lambda: folders)


def folder_report(*names: str, executable: bool = True, usable: bool = True) -> LocalFolderReport:
    return LocalFolderReport(
        protocol=5, instance="I" * 22, revision=1, exposed=False, omitted=0,
        folders=[
            {"name": name, "path": place_of(name), "writable": True, "usable": usable,
             "executable": executable}
            for name in names
        ],
    )  # fmt: skip


def run_row(job: str = "job-1", run: str = "run-1", **changes: Any) -> dict[str, Any]:
    """小幫手回報裡正在跑的一個；``local_rig`` 自己不送回報."""
    return {
        "job": job, "run": run, "soul": "Soul", "conversation": "對話", "decided_by": "yolo",
        "folder": FOLDER, "subfolder": "", "command": r".\a.exe", "seconds": 5,
        "stopping": False, "starting": False,
    } | changes  # fmt: skip


def ended_row(job: str = "job-0", run: str = "run-0", **changes: Any) -> dict[str, Any]:
    """小幫手回報裡跑完的一個."""
    row = run_row(job, run) | {"code": 0, "why": "ended", "ended_seconds_ago": 60}
    del row["stopping"], row["starting"]
    return row | changes


def lease_seen(state: str = "active", *, seconds: int = 3600, **changes: Any) -> dict[str, Any]:
    """小幫手回報裡的租約；開著（含暫停中）的才有編號."""
    opened = state in ("active", "paused")
    return {
        "state": state, "id": LEASE if opened else None,
        "remaining_seconds": seconds if opened else None,
        "paused": ["locked"] if state == "paused" else [], "last_end": None,
    } | changes  # fmt: skip


def run_report(**changes: Any) -> LocalRunReport:
    """小幫手回報租約與程式（ADR-0353 PR 7a）."""
    values: dict[str, Any] = {
        "protocol": 5, "instance": "I" * 22, "revision": 1, "lease": lease_seen(), "blocked": [],
        "waiting": None, "running": [], "recent": [],
    }  # fmt: skip
    return LocalRunReport.model_validate(values | changes)


def swap_bridge(
    monkeypatch: pytest.MonkeyPatch, *, bridge: LocalBridge | None = None, store: Any = None
) -> None:
    """配對的端點和它問的服務（``local_folder_access.pairing_of``）換成同一組替身."""
    for module in (router_module, access_module):
        if bridge is not None:
            monkeypatch.setattr(module, "get_local_bridge", lambda: bridge)
        if store is not None:
            monkeypatch.setattr(module, "get_local_pairing_store", lambda: store)


@contextlib.asynccontextmanager
async def local_rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **ctx: Any) -> Any:
    """配對、租約、資料夾、挑好的靈魂都好的一輪；小幫手在背景收工作."""
    bridge = bridge_module.LocalBridge(check_interval=TICK)
    store = LocalPairingStore(path=tmp_path / "local_bridge" / "pairing.json")
    await store.create(PERSON)
    souls = LocalFolderSoulsStore(path=tmp_path / "local_bridge" / "folder_souls.json")
    await souls.add(PERSON, folder_key(PLACE), FOLDER, [SOUL.agent_id])
    runs, recheck = runs_module.LocalRuns(lambda: bridge), recheck_module.FolderRecheck()
    wiring: dict[str, Callable[[], Any]] = {
        "get_local_bridge": lambda: bridge,
        "get_local_pairing_store": lambda: store,
        "get_local_runs": lambda: runs,
        "get_local_folder_souls": lambda: souls,
        "get_folder_recheck": lambda: recheck,
    }
    for module in (
        execution_module, runs_module, pairing_module, bridge_module, access_module, recheck_module,
    ):  # fmt: skip
        for name, value in wiring.items():
            if hasattr(module, name):
                monkeypatch.setattr(module, name, value)
    tool_module = importlib.import_module("src.tools.builtin.local_terminal")
    monkeypatch.setattr(tool_module, "get_local_bridge", lambda: bridge)
    monkeypatch.setattr(tool_module, "get_local_pairing_store", lambda: store)
    monkeypatch.setattr(tool_module, "get_local_runs", lambda: runs)
    monkeypatch.setattr(tool_module, "FIRST_WAIT_SECONDS", 0.1)
    monkeypatch.setattr(runs_module, "LOOK_AGAIN_SECONDS", TICK)
    monkeypatch.setattr(runs_module, "STOP_AGAIN_SECONDS", TICK)
    monkeypatch.setattr(execution_module, "has_another_owner", lambda *_who: False)
    # 這段對話沒有放在電腦上的專案；有的在 ``test_project_folders_in_use_security.py``，用真的資料庫
    monkeypatch.setattr(access_module, "conversation_project", lambda _conversation: None)

    key = store.decision_key()
    assert key is not None
    helper = FakeHelper(bridge, key)
    person = AgentIdentity.for_role(agent_id=PERSON, role="Owner", is_human=True)
    entry = await stream_buffer_service.create(SESSION, identity=person)
    rig_ctx: dict[str, Any] = {
        "identity": SOUL, "agent_id": SOUL.agent_id, "is_toukasoul": True,
        "resumable_stream": True, TURN_PRESENCE: fresh(),
        "session_id": SESSION, "human_principal_id": PERSON,
        **OWN_TALK,
        "ui_requester": person, "ui_authorized": True, "source_message_id": "m1",
        TURN_MARK_KEY: running_commands.mark(), TURN_STREAM_ID: entry.stream_id, **ctx,
    }  # fmt: skip
    rig = LocalRig(
        helper, bridge, rig_ctx,
        executor_with(monkeypatch, {LOCAL_TERMINAL_TOOL: tool_module.local_terminal}),
        entry.stream_id, souls, wiring,
    )  # fmt: skip
    monkeypatch.setattr(execution_module, "paired_account_now", lambda _who: rig.mark)
    serving = asyncio.create_task(helper.serve())
    try:
        while bridge.lease_for_run() is None:
            await asyncio.sleep(0.001)
        bridge.accept_report(1, folder_report(FOLDER))
        await begin_local_turn(rig_ctx, person, PERSON)
        yield rig
    finally:
        serving.cancel()
        for task in helper._tasks:
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await serving
        stream_buffer_service._streams.pop(SESSION, None)
        running_commands.reload_all()
