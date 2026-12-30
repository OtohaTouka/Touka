"""iso-c2 C2-2：iso-client（proxy 的形狀）經另一個容器裡真的執行器做端到端檢查.

只能由 ``tests/docker/sandboxed.py`` 先開 smoke 沙盒再執行（沒有沙盒就拒絕）；compose 見
``tests/docker/isolation.compose.yml``。proxy 這邊全部用映像裡的程式：真 monitor（真健康檢查，
READY 要和 proxy 的預期完全相同）、真 ``RunnerBroker``／``ExecutorRunner``／relay；代理人指令在
執行器容器裡以 Landlock 隔離執行。每一項寫一行 JSON（``check``、``ok`` 與細節）到 stdout；
全部通過才 exit 0。

專用空間（ADR-0332）：proxy 與執行器掛同一個 volume，位置照設定（``TOUKA_PROJECTS_DIR``）；
專案指令用專案的 profile（來源標成 dedicated）在執行器裡跑：碰不到旁邊的專案、個人空間，
連結逃不出去，HOME 依專案分開；執行器容器裡沒有 ``.env`` 與工作區的其他內容。
專案頁「建一個新資料夾」（ADR-0397）建的，擁有者與權限和 README 的 ``mkdir`` 建的一樣，
執行器寫得進去。

靈魂的指令能用的程式（ADR-0388）：畫圖、中文字型、拆影片、編譯、3D 程式庫，都在隔離裡真的跑一次；
等上架滿 3 天的三個設定檔也在隔離裡讀。執行器沒有外網，``DRAWING_PROJECTS`` 的 ``.venv`` 由 CI 的
前一步（``Install the drawing projects``）先裝進同一個 volume，本機手動跑時也要先裝。

技能帶的檔（ADR-0389）：告訴靈魂的那個位置，專案與個人空間的指令都看得到、讀得到，而且改不了；教它的
那條複製指令跑得完，腳本從專案裡的那一份跑得起來，最上層點開頭的檔沒有跟過去（ADR-0394）。這裡直接
交給執行器，不經核准，所以不證明「跑腳本不用人按」。

沙盒會封鎖本行程連外網（audit hook），所以 proxy 這邊「連得到 Touka 內部服務」的對照在子行程做。
需要從主機控制 Docker 的項目（執行器重啟後 boot_id 換掉、升級順序、OOM）不在這裡，交 U2j 手動做。
"""

from __future__ import annotations

import argparse
import asyncio
import errno
import json
import os
import shlex
import shutil
import signal
import stat
import struct
import sys
import time
import tomllib
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.sandbox_kernel.framing import SOCKET_NAME, TOKEN_NAME
from src.sandbox_kernel.spec import DEFAULT_BLOCK_PORTS
from src.services import git_write, project_creation
from src.services.execution_broker import spawn_exec
from src.services.git_write import GitStep
from src.services.isolation.consent import ExecutionGrant
from src.services.isolation.executor_client import stop_owner
from src.services.isolation.profiles import (
    build_agent_command_profile,
    build_project_command_profile,
    current_layout,
)
from src.services.isolation.runners import ExecRequest, ProfileSource, RunnerBroker
from src.services.isolation.status import IsolationMonitor
from src.services.skill_files import COPY_ONCE
from src.utils.git_command import GIT_SEARCH_PATH, hardened_git_argv

from tests import network_guard

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from src.services.git_write import GitRunner
    from src.services.isolation.profiles import SandboxLayout, SandboxProfile

OWNER, OTHER = "Alice", "Bob"
OTHER_CONTENT = "only-bob-may-read-this"
AGENT_PATH = "/usr/local/bin:/usr/bin:/bin"
FREE_PORT = 18081  # 不在封鎖埠裡的對照埠（檢查時會再核對一次）
COMMAND_SECONDS = 60.0
DISCONNECT_AFTER_SECONDS = 3.0  # 本機逾時：殺掉 relay，執行器要收掉遠端
STOP_WITHIN_SECONDS = 2.0  # 遠端要在這段時間內停下
MAX_SECONDS = 2  # 執行器端的上限（START 的 max_seconds）
PROJECT, NEIGHBOUR = "alpha", "beta"  # 專用空間裡的兩個專案
GIT_PROJECT, PREFIX_PROJECT = "gamma", "delta"  # git_write 的 repo（ADR-0341）
NEW_PROJECT, BY_HAND = "epsilon", "zeta"  # 按鈕建的、照 README 的 mkdir 建的（ADR-0397）
PROJECT_FOLDER = (1001, 1001, 0o755)  # 擁有者、群組、權限
# 先裝好 cairosvg 的專案 → 另外要載入的套件（SVG 技能一起裝的）；CI 工作流程的測試也讀這一行
DRAWING_PROJECTS = {"drawing": ("PIL", "numpy", "scipy"), "drawing-uv": ()}
TOOLS_PROJECT, DEFAULTS_PROJECT = "tools", "defaults"  # 拆影片與編譯、3 天的預設值
X11_LIBRARIES = (
    "libX11.so.6", "libXrender.so.1", "libXfixes.so.3", "libXi.so.6", "libxkbcommon.so.0",
    "libSM.so.6", "libICE.so.6", "libGL.so.1",
)
# 放進技能資料夾的測試技能：開頭與結束只清這個名字
CHECK_SKILL = "touka-executor-check"
CHECK_SKILL_SETTINGS = ".mcp.json"  # 可能有金鑰：複製進專案時不能帶走
CHECK_SKILL_FILES = {
    "SKILL.md": "how\n", "references/a.md": "a=one\n", "references/b.md": "b=two\n",
    "scripts/run.py": "print('script=ran')\n", CHECK_SKILL_SETTINGS: "{}\n",
}
NEIGHBOUR_CONTENT = "only-beta-may-read-this"
HOME_MARK = "[user]\n\tname = alpha\n"
# 執行器容器裡不該有的東西（金鑰與工作區的其他內容）：相對工作區掛載點（專用空間的上一層）
ABSENT_IN_WORKSPACE = (".env", "ToukaProxy", "data")
ABSENT_BESIDE_WORKSPACE = ("host_root",)

_CONTROL_PROBE = """
import json, socket, sys
token, sock = sys.argv[1], sys.argv[2]
result = {}
try:
    with open(token) as handle:
        handle.read()
    result["token"] = "readable"
except OSError as exc:
    result["token"] = type(exc).__name__
try:
    client = socket.socket(socket.AF_UNIX)
    client.settimeout(3)
    client.connect(sock)
    client.sendall(b"\\0" * 5)
    result["socket"] = "closed" if client.recv(1) == b"" else "answered"
except OSError as exc:
    result["socket"] = type(exc).__name__
print(json.dumps(result))
"""

_REACH_PROBE = """
import json, socket, sys
name, ip, port = sys.argv[1], sys.argv[2], int(sys.argv[3])
result = {}
try:
    socket.getaddrinfo(name, port)
    result["name"] = "resolved"
except OSError as exc:
    result["name"] = type(exc).__name__
try:
    socket.create_connection((ip, port), timeout=3).close()
    result["ip"] = "connected"
except OSError as exc:
    result["ip"] = type(exc).__name__
print(json.dumps(result))
"""

_PORT_PROBE = """
import json, socket, sys
def attempt(action, port):
    sock = socket.socket()
    try:
        if action == "connect":
            sock.settimeout(3)
            sock.connect(("127.0.0.1", port))
        else:
            sock.bind(("0.0.0.0", port))
        return "ok"
    except OSError as exc:
        return exc.errno
    finally:
        sock.close()
ports = [int(p) for p in sys.argv[1:]]
print(json.dumps({f"{a}:{p}": attempt(a, p) for a in ("connect", "bind") for p in ports}))
"""

# proxy 這邊的對照（子行程，不受本行程的外網封鎖）：名稱解析得到、HTTP 連得到
_CLIENT_REACH_PROBE = """
import socket, sys, urllib.request
name, port = sys.argv[1], int(sys.argv[2])
ip = socket.gethostbyname(name)
urllib.request.urlopen(f"http://{name}:{port}/", timeout=5).read(1)
print(ip)
"""

# 每個路徑讀一次（資料夾就列內容），回錯誤碼名稱；``ok`` 表示讀到了
_READ_PROBE = """
import errno, json, os, sys
out = {}
for path in sys.argv[1:]:
    try:
        os.listdir(path) if os.path.isdir(path) else open(path, "rb").read()
        out[path] = "ok"
    except OSError as exc:
        out[path] = errno.errorcode.get(exc.errno, str(exc.errno))
print(json.dumps(out))
"""

_COUNTER = "i=0; while :; do i=$((i+1)); echo $i > {name}; sleep 0.2; done"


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
    session: Session, name: str, argv: tuple[str, ...], *, path: str = AGENT_PATH
) -> Outcome:
    """專用空間的專案指令（ADR-0332）：專案的 profile、來源標成 dedicated（只用執行器）."""

    async def build(location: str, executor_state: str | None) -> SandboxProfile:
        return await build_project_command_profile(
            name, session.project(name), agent_id=OWNER, layout=session.layout,
            location=location, block_ports=session.monitor.block_ports(location),
            executor_state=executor_state,
        )

    return await _run(session, ProfileSource(build, None, dedicated=True), argv, path=path)


async def _run(
    session: Session,
    source: ProfileSource,
    argv: tuple[str, ...],
    *,
    timeout: float = COMMAND_SECONDS,
    max_seconds: int | None = None,
    path: str = AGENT_PATH,
) -> Outcome:
    acquired = await session.broker.acquire(session.grant, source)
    request = ExecRequest(
        argv=argv, env={"PATH": path}, profile=acquired.profile, max_seconds=max_seconds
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


def _python(code: str, *args: str) -> tuple[str, ...]:
    return ("python3", "-I", "-S", "-c", code, *args)


def _last_json(text: str) -> dict:
    lines = [line for line in text.splitlines() if line.startswith("{")]
    return json.loads(lines[-1]) if lines else {}


async def _frozen(path: Path) -> bool:
    """計數檔在 ``STOP_WITHIN_SECONDS`` 之後不再變（遠端那條迴圈已經停了）."""
    await asyncio.sleep(STOP_WITHIN_SECONDS)
    first = path.read_text(encoding="utf-8")
    await asyncio.sleep(1.0)
    return path.read_text(encoding="utf-8") == first


async def check_identity(session: Session) -> bool:
    script = 'id -u; printf "%s\\n" "$HOME"; pwd; echo "exec=${TOUKA_EXEC_ID:+yes}"'
    outcome = await run_agent(session, ("sh", "-c", script))
    home = str(PurePosixPath(session.state_root, "agents", OWNER, "home"))
    expected = ["1001", home, str(session.drive(OWNER)), "exec=yes"]
    lines = outcome.output.split()
    return emit("uid_home_cwd", outcome.code == 0 and lines == expected, lines=lines)


async def check_control_channel(session: Session, ipc: Path) -> bool:
    argv = _python(_CONTROL_PROBE, str(ipc / TOKEN_NAME), str(ipc / SOCKET_NAME))
    result = _last_json((await run_agent(session, argv)).output)
    ok = result.get("token") not in {None, "readable"}
    ok = ok and result.get("socket") not in {None, "answered"}
    return emit("control_channel_hidden", ok, **result)


async def check_other_agent(session: Session) -> bool:
    outcome = await run_agent(session, ("sh", "-c", f"cat ../{OTHER}/secret.txt; echo own > own"))
    own = (session.drive(OWNER) / "own").read_text(encoding="utf-8").strip()
    ok = OTHER_CONTENT not in outcome.output and own == "own"
    return emit("other_agent_hidden", ok, own_file=own)


async def check_internal(session: Session, name: str, port: int) -> bool:
    probe = await spawn_exec(
        sys.executable, "-I", "-c", _CLIENT_REACH_PROBE, name, str(port),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(probe.communicate(), COMMAND_SECONDS)
    ip = out.decode().strip()
    if probe.returncode != 0 or not ip:
        return emit("internal_unreachable", False, control=err.decode()[-300:])
    outcome = await run_agent(session, _python(_REACH_PROBE, name, ip, str(port)))
    result = _last_json(outcome.output)
    ok = result.get("name") not in {None, "resolved"}
    ok = ok and result.get("ip") not in {None, "connected"}
    return emit("internal_unreachable", ok, client_reaches=ip, **result)


async def check_block_ports(session: Session) -> bool:
    blocked = max(DEFAULT_BLOCK_PORTS)
    if FREE_PORT in session.monitor.block_ports("executor"):
        return emit("block_ports", False, error="the control port is blocked")
    argv = _python(_PORT_PROBE, str(blocked), str(FREE_PORT))
    result = _last_json((await run_agent(session, argv)).output)
    expected = {
        f"connect:{blocked}": errno.EACCES, f"bind:{blocked}": errno.EACCES,
        f"connect:{FREE_PORT}": errno.ECONNREFUSED, f"bind:{FREE_PORT}": "ok",
    }
    return emit("block_ports", result == expected, **result)


async def check_docker_socket(session: Session) -> bool:
    script = "test ! -e /var/run/docker.sock && echo absent"
    outcome = await run_agent(session, ("sh", "-c", script))
    return emit("no_docker_socket", outcome.output.strip() == "absent")


async def check_disconnect(session: Session) -> bool:
    beat = session.drive(OWNER) / "beat"
    script = _COUNTER.format(name=beat.name)
    outcome = await run_agent(session, ("sh", "-c", script), timeout=DISCONNECT_AFTER_SECONDS)
    ok = outcome.code is None and beat.exists() and await _frozen(beat)
    return emit("relay_killed_stops_remote", ok, killed=outcome.code is None)


async def check_max_seconds(session: Session) -> bool:
    argv = ("sh", "-c", "sleep 20; echo late")
    outcome = await run_agent(session, argv, max_seconds=MAX_SECONDS)
    ok = outcome.code not in {None, 0} and "late" not in outcome.output and outcome.seconds < 15
    return emit("max_seconds", ok, code=outcome.code, seconds=round(outcome.seconds, 1))


async def check_orphans(session: Session) -> bool:
    orphan = session.drive(OWNER) / "orphan"
    loop = _COUNTER.format(name=orphan.name)
    script = f"setsid sh -c '{loop}' </dev/null >/dev/null 2>&1 & sleep 0.5; echo started"
    outcome = await run_agent(session, ("sh", "-c", script))
    ok = outcome.code == 0 and orphan.exists() and await _frozen(orphan)
    return emit("orphans_reaped", ok, output=outcome.output.strip())


async def check_stop_owner(session: Session, ipc: Path) -> bool:
    """清 HOME 之前請執行器停掉一個 owner（ADR-0363）：回「乾淨」時，逃出群組的行程也不在了."""
    beat = session.drive(OWNER) / "stopped"
    loop = _COUNTER.format(name=beat.name)
    hidden = f"env -i PATH=/usr/bin:/bin setsid sh -c '{loop}'"  # 脫離群組、清空環境
    script = f"{hidden} </dev/null >/dev/null 2>&1 & sleep {int(COMMAND_SECONDS)}"
    running = asyncio.create_task(run_agent(session, ("sh", "-c", script)))
    async with asyncio.timeout(COMMAND_SECONDS / 2):
        while not beat.exists():
            await asyncio.sleep(0.1)
    clean = await stop_owner(ipc, session.monitor.block_ports("executor"), "agents", OWNER)
    frozen = await _frozen(beat)
    outcome = await running
    ok = clean and frozen and outcome.code not in {None, 0}
    return emit("stop_owner", ok, clean=clean, frozen=frozen, code=outcome.code)


async def check_git(session: Session) -> bool:
    script = "git init -q repo && git -C repo status --short --branch && echo git-ok"
    outcome = await run_agent(session, ("sh", "-c", script))
    ok = outcome.code == 0 and "git-ok" in outcome.output and "dubious" not in outcome.output
    return emit("git_without_dubious_ownership", ok, output=outcome.output[-300:])


def _fresh_project(session: Session, name: str) -> Path:
    root = session.project(name)
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir()
    return root


def _git_runner(session: Session, name: str) -> GitRunner:
    """git_write 的執行器那一段：照正式的專案 profile 與固定 PATH 在執行器裡跑（ADR-0341）."""

    async def run(argv: Sequence[str]) -> GitStep:
        outcome = await run_project(session, name, tuple(argv), path=GIT_SEARCH_PATH)
        return GitStep(outcome.code, outcome.output)

    return run


# repo 埋的程式：被執行就在 repo 根留下 ran-marker（clean filter 照樣把內容原樣吐回）
_EVIL_SCRIPT = '#!/bin/sh\necho "$0 $*" >> {marker}\ncat\n'
_PLANTED = """
git init -q -b feature . && git config user.name t && git config user.email t@t
printf 'one\\n' > a.txt && git add a.txt && git commit -q -m first
mkdir -p .git/hooks && printf '%s' "$EVIL" > evil.sh && chmod +x evil.sh
for h in reference-transaction pre-commit post-commit post-index-change; do
  cp evil.sh ".git/hooks/$h"
done
printf '* filter=evil\\n' > .gitattributes
git config filter.evil.clean "$PWD/evil.sh" && git config core.fsmonitor "$PWD/evil.sh"
git config commit.gpgSign true && git config gpg.program "$PWD/evil.sh"
git config core.pager "$PWD/evil.sh" && printf 'two\\n' > a.txt && echo planted
"""


async def check_git_write(session: Session) -> bool:
    """git_write 的 commit 在執行器裡成功.

    repo 埋的 hook、filter、fsmonitor、簽章與 pager 都沒跑。
    """
    root = _fresh_project(session, GIT_PROJECT)
    evil = _EVIL_SCRIPT.format(marker=shlex.quote(str(root / "ran-marker")))
    script = f"EVIL={shlex.quote(evil)}; {_PLANTED}"
    planted = await run_project(session, GIT_PROJECT, ("sh", "-c", f"set -e; {script}"))
    runner = _git_runner(session, GIT_PROJECT)
    try:
        owner = AgentIdentity.for_role(OWNER, "Owner", capabilities=[])
        new = await git_write.commit(
            str(root), runner, owner, branch="feature", message="via git_write", paths=["a.txt"]
        )
    except git_write.GitWriteRefused as exc:
        return emit("git_write_commit", False, planted=planted.output[-300:], error=exc.tool_error)
    after = await run_project(
        session, GIT_PROJECT, ("sh", "-c", "git rev-parse feature; cat ran-marker 2>/dev/null; :")
    )
    ok = planted.code == 0 and after.output.split() == [new]
    return emit("git_write_commit_without_repo_programs", ok, output=after.output[-300:])


_PREFIX_PROBE = """
git init -q -b main . && git config user.name t && git config user.email t@t
printf 'one\\n' > a.txt && git add a.txt && git commit -q -m first
git symbolic-ref refs/heads/alias refs/heads/main
main=$(git rev-parse main); new=$(git commit-tree -m two -p "$main" "$main^{tree}")
$PREFIX update-ref --no-deref refs/heads/alias "$new" "$main" || true
echo "main_kept=$([ "$(git rev-parse main)" = "$main" ] && echo yes || echo no)"
printf 'gone\\n' > x.txt && git add x.txt && oid=$(git rev-parse :x.txt)
rm ".git/objects/$(echo "$oid" | cut -c1-2)/$(echo "$oid" | cut -c3-)"
git config core.repositoryformatversion 1 && git config extensions.partialClone origin
git config remote.origin.promisor true && git config protocol.ext.allow always
git config remote.origin.url "ext::sh -c touch% $PWD/ran-control"
git write-tree >/dev/null 2>&1 || true
echo "control=$([ -e ran-control ] && echo ran || echo quiet)"
git config remote.origin.url "ext::sh -c touch% $PWD/ran-fetch"
$PREFIX write-tree >/dev/null 2>&1 || true
echo "lazy_fetch=$([ -e ran-fetch ] && echo ran || echo quiet)"
git config core.worktree ../../beta
echo "toplevel=$($PREFIX rev-parse --show-toplevel)"
"""


async def check_git_hardened_prefix(session: Session) -> bool:
    """容器的 git 2.47 照前綴走.

    ``--no-deref`` 不改到 main、``--no-lazy-fetch`` 擋住 ``ext::``、``--work-tree=.`` 定住頂層。
    """
    root = _fresh_project(session, PREFIX_PROJECT)
    prefix = " ".join(hardened_git_argv(".git", OWNER))  # 沒有空白與萬用字元：照空白拆就對
    script = f"PREFIX={shlex.quote(prefix)}; {_PREFIX_PROBE}"
    outcome = await run_project(session, PREFIX_PROJECT, ("sh", "-c", f"set -e; {script}"))
    found = dict(line.split("=", 1) for line in outcome.output.splitlines() if "=" in line)
    expected = {"main_kept": "yes", "control": "ran", "lazy_fetch": "quiet", "toplevel": str(root)}
    ok = outcome.code == 0 and all(found.get(key) == value for key, value in expected.items())
    return emit("git_write_hardened_prefix", ok, found=found, output=outcome.output[-300:])


async def check_project_space_ready(session: Session) -> bool:
    """READY 的專案根就是設定的錨點；有人在場是執行器層，沒人在場照今天的規則（不是 refused）."""
    identity = AgentIdentity.for_role(OWNER, "Owner", capabilities=[])
    ready = session.monitor.snapshot().executor
    reported = ready.project_root if ready is not None else None
    project = session.project(PROJECT)
    attended = await session.monitor.level_for(identity, project, attended=True)
    alone = await session.monitor.level_for(identity, project, attended=False)
    ok = reported == str(session.layout.projects_root) and attended.level == "executor"
    ok = ok and not attended.refused and alone.level == "none" and not alone.refused
    return emit(
        "project_space_ready", ok, reported=reported, attended=attended.level,
        alone=alone.reason, refused=attended.refused_reason,
    )


async def check_project_space_owner(session: Session) -> bool:
    """空 volume 第一次掛載時照映像複製擁有者：根是 1001 的（proxy 與執行器都寫得進去）."""
    info = os.stat(session.project(PROJECT).parent)
    return emit("project_space_owner", (info.st_uid, info.st_gid) == (1001, 1001), uid=info.st_uid)


async def check_project_identity(session: Session) -> bool:
    script = 'id -u; printf "%s\\n" "$HOME"; pwd'
    outcome = await run_project(session, PROJECT, ("sh", "-c", script))
    home = str(PurePosixPath(session.state_root, "project", PROJECT, "home"))
    expected = ["1001", home, str(session.project(PROJECT))]
    lines = outcome.output.split()
    return emit("project_uid_home_cwd", outcome.code == 0 and lines == expected, lines=lines)


async def check_project_boundary(session: Session) -> bool:
    """旁邊的專案（直接、經連結）、個人空間、錨點本身都讀不到."""
    paths = (
        f"../{NEIGHBOUR}/secret.txt", "link/secret.txt", str(session.drive(OTHER) / "secret.txt"),
        str(session.drive(OWNER)), str(session.project(PROJECT).parent),
    )
    result = _last_json((await run_project(session, PROJECT, _python(_READ_PROBE, *paths))).output)
    ok = result == dict.fromkeys(paths, "EACCES")
    return emit("project_boundary", ok, **result)


async def check_project_writes_and_home(session: Session) -> bool:
    """專案裡寫得進去；HOME 依專案分開：alpha 寫的 ``~/.gitconfig`` beta 看不到."""
    script = 'echo own > own && printf "%s" "$MARK" > "$HOME/.gitconfig" && echo wrote'
    wrote = await run_project(session, PROJECT, ("sh", "-c", f"MARK='{HOME_MARK}'; {script}"))
    peek = await run_project(session, NEIGHBOUR, ("sh", "-c", 'cat "$HOME/.gitconfig"; echo end'))
    own = session.project(PROJECT) / "own"
    ok = wrote.code == 0 and own.read_text(encoding="utf-8").strip() == "own"
    ok = ok and "alpha" not in peek.output and peek.output.strip().endswith("end")
    return emit("project_writes_and_separate_home", ok, wrote=wrote.output[-200:], peek=peek.output)


async def check_new_project_folder(session: Session) -> bool:
    """按鈕建的和 README 的 mkdir 建的一樣，執行器寫得進去；比寫死的數字：umask 錯了會一起錯."""
    new, by_hand = session.project(NEW_PROJECT), session.project(BY_HAND)
    for path in (new, by_hand):
        shutil.rmtree(path, ignore_errors=True)
    project_creation.make_folder(new)
    made = await spawn_exec("mkdir", str(by_hand), env={"PATH": AGENT_PATH})
    await made.wait()
    kinds = [
        (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))
        for info in map(os.stat, (new, by_hand))
    ]
    script = "mkdir -p src && echo own > src/own && cat src/own"
    wrote = await run_project(session, NEW_PROJECT, ("sh", "-c", script))
    try:
        project_creation.make_folder(new)
        again = "made"
    except ToukaException as exc:
        again = exc.detail["code"]
    kept = (new / "src" / "own").read_text(encoding="utf-8").strip()
    ok = kinds == [PROJECT_FOLDER, PROJECT_FOLDER] and wrote.code == 0
    ok = ok and again == ErrorCode.PROJECT_FOLDER_EXISTS.value and kept == "own"
    return emit("new_project_folder", ok, kinds=kinds, wrote=wrote.output[-200:], again=again)


async def check_no_secrets_in_the_executor(session: Session) -> bool:
    workspace = session.project(PROJECT).parent.parent
    absent = [workspace / name for name in ABSENT_IN_WORKSPACE]
    absent += [workspace.parent / name for name in ABSENT_BESIDE_WORKSPACE]
    script = "; ".join(f'test -e "{p}" && echo "present:{p}"' for p in absent)
    outcome = await run_project(session, PROJECT, ("sh", "-c", f"{script}; echo checked"))
    ok = outcome.output.strip() == "checked"
    return emit("executor_has_no_env_or_workspace", ok, output=outcome.output[-300:])


# ── 靈魂的指令能用的程式與套件的預設值（ADR-0388）──────────────────────────────

# 三張圖：兩個不同的中文字與空白。字型沒有那個字時兩個都是同一個方框，圖會一模一樣
_DRAW_PROBE = """
import importlib, json, struct, sys
for name in sys.argv[1:]:
    importlib.import_module(name)
import cairosvg
SVG = ('<svg xmlns="http://www.w3.org/2000/svg" width="64" height="48">'
       '<text x="8" y="36" font-size="32" font-family="Noto Sans CJK TC">%s</text></svg>')
images = [cairosvg.svg2png(bytestring=(SVG % c).encode()) for c in ("\\u756b", "\\u5716", " ")]
print(json.dumps({
    "png": all(image.startswith(b"\\x89PNG") for image in images),
    "size": struct.unpack(">II", images[0][16:24]), "different": len(set(images)),
}))
"""
# 自己生一段短影片，拆一張圖、再照說明教的拼一張總表（.jpg，每格 640 寬、4x3）
_VIDEO_SCRIPT = """
ffmpeg -v error -y -f lavfi -i testsrc=duration=2:size=320x180:rate=12 -pix_fmt yuv420p clip.mp4
ffmpeg -v error -y -ss 1 -i clip.mp4 -frames:v 1 frame.png
ffmpeg -v error -y -i clip.mp4 -vf fps=6,scale=640:-2,tile=4x3 -frames:v 1 sheet.jpg
size() { echo $(ffprobe -v error -show_entries stream=width,height -of default=nw=1:nk=1 "$1"); }
echo "clip=$(size clip.mp4)"
echo "sheet=$(size sheet.jpg)"
"""
_LIBRARY_PROBE = "import ctypes, sys; [ctypes.CDLL(n) for n in sys.argv[1:]]; print('loaded')"
_SAMPLE = '[project]\nname = "{name}"\nversion = "1"\nrequires-python = ">=3.12"\n'
_UV_SAMPLES = {"plain": "", "own": "false", "same": '"{days} days"', "foreign": ""}
# plain 沒寫、own 自己關掉、same 自己寫同一個數字；foreign 的鎖檔在沒有預設值時產生（別人的 repo）
_UV_PROBE = """
for name in plain own same; do (cd $name && uv lock -q --offline); done
echo "plain=$(grep exclude-newer-span plain/uv.lock | cut -d'"' -f2)"
echo "own=$(grep -c exclude-newer own/uv.lock)"
(cd same && uv lock -q --offline --check && echo same=accepted)
cd foreign && UV_NO_CONFIG=1 uv lock -q --offline && cp uv.lock before
uv sync -q --offline --frozen && uv run -q --offline --frozen python -c pass && echo frozen=ran
cmp -s uv.lock before && echo kept=yes
uv sync -q --offline; cmp -s uv.lock before || echo without_the_flag=rewritten
"""
_NPM_PROBE = """
echo "default=$(npm config get min-release-age)"
echo "moved=$(npm_config_prefix=$PWD/elsewhere npm config get min-release-age)"
printf 'min-release-age=0\\n' > .npmrc
echo "project=$(npm config get min-release-age)"
"""


def _says(text: str, **expected: str) -> bool:
    """輸出裡有這幾行 ``名稱=值``（工具自己多印的不看）."""
    return {f"{name}={value}" for name, value in expected.items()} <= set(text.splitlines())


def _png_size(path: Path) -> tuple[int, int] | None:
    data = path.read_bytes() if path.is_file() else b""
    return struct.unpack(">II", data[16:24]) if data.startswith(b"\x89PNG") else None


async def check_drawing(session: Session, name: str) -> bool:
    """裝好的 cairosvg 在隔離裡載得進來，SVG 畫成 PNG，中文不是方框."""
    code = shlex.quote(_DRAW_PROBE)
    argv = ("sh", "-c", f"exec .venv/bin/python -c {code} {' '.join(DRAWING_PROJECTS[name])}")
    outcome = await run_project(session, name, argv)
    result = _last_json(outcome.output)
    ok = result == {"png": True, "size": [64, 48], "different": 3}
    return emit(f"{name}_svg_to_png", ok, **result, output=outcome.output[-300:])


async def check_chinese_font(session: Session) -> bool:
    """畫圖工具照這句找中文字型（SVG 技能的 ``look.py``）."""
    script = "fc-match 'sans:lang=zh-tw:bold'"
    found = (await run_project(session, TOOLS_PROJECT, ("sh", "-c", script))).output.strip()
    return emit("chinese_font", "Noto" in found and "CJK" in found, found=found[-300:])


async def check_video(session: Session) -> bool:
    root = _fresh_project(session, TOOLS_PROJECT)
    outcome = await run_project(session, root.name, ("sh", "-c", f"set -e; {_VIDEO_SCRIPT}"))
    frame = _png_size(root / "frame.png")
    ok = outcome.code == 0 and frame == (320, 180)
    ok = ok and _says(outcome.output, clip="320 180", sheet=f"{4 * 640} {3 * 360}")
    return emit("video_to_pictures", ok, frame=frame, output=outcome.output[-300:])


async def check_compilers(session: Session) -> bool:
    """make 用內建規則叫 gcc、g++ 各編一個程式，編出來的跑得動."""
    root = _fresh_project(session, TOOLS_PROJECT)
    (root / "one.c").write_text('#include <stdio.h>\nint main(void) { puts("c"); }\n')
    (root / "two.cpp").write_text('#include <iostream>\nint main() { std::cout << "c++\\n"; }\n')
    script = "make -s one two && ./one && ./two"
    outcome = await run_project(session, root.name, ("sh", "-c", script))
    return emit("compilers", outcome.output.split() == ["c", "c++"], output=outcome.output[-300:])


async def check_system_libraries(session: Session) -> bool:
    """3D 要的程式庫載得進來；Ghostscript 沒有被順便帶進來."""
    loaded = await run_project(session, TOOLS_PROJECT, _python(_LIBRARY_PROBE, *X11_LIBRARIES))
    script = "command -v gs || echo absent"
    ghostscript = (await run_project(session, TOOLS_PROJECT, ("sh", "-c", script))).output.strip()
    ok = loaded.output.strip() == "loaded" and ghostscript == "absent"
    return emit("system_libraries", ok, output=loaded.output[-300:], ghostscript=ghostscript)


async def check_package_defaults(session: Session) -> bool:
    """三個工具在隔離裡都讀得到映像的設定檔，專案自己的設定優先.

    天數照 repo 的 ``pyproject.toml``。pip 只證明讀得到：``python -m venv`` 帶的舊版會略過這一行。
    """
    settings = tomllib.loads((Path(__file__).parents[2] / "pyproject.toml").read_text("utf-8"))
    days = settings["tool"]["uv"]["exclude-newer"].removesuffix(" days")
    root = _fresh_project(session, DEFAULTS_PROJECT)
    for name, own in _UV_SAMPLES.items():
        (root / name).mkdir()
        setting = f"[tool.uv]\nexclude-newer = {own.format(days=days)}\n" if own else ""
        (root / name / "pyproject.toml").write_text(_SAMPLE.format(name=name) + setting)
    (root / "package.json").write_text('{"name": "sample", "version": "1.0.0"}')
    outputs = {}
    for tool, script in (
        ("uv", _UV_PROBE), ("npm", _NPM_PROBE), ("pip", "python3 -m pip config list"),
    ):
        outcome = await run_project(session, DEFAULTS_PROJECT, ("sh", "-c", script))
        outputs[tool] = outcome.output
    ok = _says(
        outputs["uv"], plain=f"P{days}D", own="0", same="accepted", frozen="ran", kept="yes",
        without_the_flag="rewritten",
    )
    ok = ok and _says(outputs["npm"], default=days, moved=days, project="0")
    ok = ok and f"install.uploaded-prior-to='P{days}D'" in outputs["pip"].splitlines()
    return emit("package_defaults", ok, **{tool: text[-600:] for tool, text in outputs.items()})


# ── 技能帶的檔（ADR-0389）──────────────────────────────────────────────────────

_SKILL_PROBE = """
cat {at}/references/a.md {at}/references/b.md
python3 {at}/scripts/run.py
echo new > {at}/references/new.md || echo add=refused
echo changed > {at}/references/a.md || echo change=refused
rm -f {at}/references/b.md || echo remove=refused
mv {at}/scripts {at}/moved || echo move=refused
"""


def _files_in(folder: Path) -> dict[str, str]:
    files = (path for path in folder.rglob("*") if path.is_file())
    return {path.relative_to(folder).as_posix(): path.read_text("utf-8") for path in files}


async def check_skill_folder(session: Session) -> bool:
    """告訴靈魂的位置在隔離裡讀得到、跑得起，新增、改寫、刪除、改名都不行；複製進專案之後從那裡跑.

    檔案放在和執行器共用的那個主機資料夾，指令用執行器裡的位置。這個檢查容器在後面那個位置看到的是
    映像自己的技能，所以要從前面那個確認內容沒變。
    """
    folder = session.layout.data_root / "skills" / CHECK_SKILL
    copies = session.project(PROJECT) / "skill-copies"
    for old in (folder, copies):
        shutil.rmtree(old, ignore_errors=True)
    try:
        for name, text in CHECK_SKILL_FILES.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text, encoding="utf-8")
        at = shlex.quote(str(session.layout.config_dir / "skills" / CHECK_SKILL))
        argv = ("sh", "-c", _SKILL_PROBE.format(at=at))
        outputs = {
            "project": (await run_project(session, PROJECT, argv)).output,
            "personal": (await run_agent(session, argv)).output,
        }
        copy = COPY_ONCE.format(sid=CHECK_SKILL, folder=at)
        run_the_copy = f"{copy} && python3 skill-copies/{CHECK_SKILL}/scripts/run.py"
        for when in ("copy", "copy_again"):  # 技能更新之後會再複製一次：同一條指令要能重跑
            outcome = await run_project(session, PROJECT, ("sh", "-c", run_the_copy))
            outputs[when] = outcome.output
        left, copied = _files_in(folder), _files_in(copies / CHECK_SKILL)
    finally:
        for made in (folder, copies):
            shutil.rmtree(made, ignore_errors=True)
    refused = dict.fromkeys(("add", "change", "remove", "move"), "refused")
    ok = all(
        _says(outputs[where], a="one", b="two", script="ran", **refused)
        for where in ("project", "personal")
    )
    ok = ok and left == CHECK_SKILL_FILES
    without_settings = {k: v for k, v in CHECK_SKILL_FILES.items() if k != CHECK_SKILL_SETTINGS}
    ok = ok and copied == without_settings
    ok = ok and all(_says(outputs[when], script="ran") for when in ("copy", "copy_again"))
    detail = {name: text[-600:] for name, text in outputs.items()}
    detail |= {"left": sorted(left), "copied": sorted(copied)}
    return emit("skill_folder_is_readable_and_read_only", ok, **detail)


def _prepare_projects(session: Session) -> None:
    """兩個專案、beta 的祕密、alpha 裡指向 beta 的連結；清掉上一輪留下的檔."""
    for name in (PROJECT, NEIGHBOUR):
        session.project(name).mkdir(exist_ok=True)
    (session.project(NEIGHBOUR) / "secret.txt").write_text(NEIGHBOUR_CONTENT, encoding="utf-8")
    link = session.project(PROJECT) / "link"
    link.unlink(missing_ok=True)
    link.symlink_to(f"../{NEIGHBOUR}")
    (session.project(PROJECT) / "own").unlink(missing_ok=True)


def _prepare(session: Session) -> None:
    """測試資料：兩個代理人的資料夾、B 的祕密；清掉上一輪留下的計數檔與 repo."""
    for owner in (OWNER, OTHER):
        session.drive(owner).mkdir(parents=True, exist_ok=True)
    (session.drive(OTHER) / "secret.txt").write_text(OTHER_CONTENT, encoding="utf-8")
    for name in ("beat", "orphan", "own"):
        (session.drive(OWNER) / name).unlink(missing_ok=True)
    shutil.rmtree(session.drive(OWNER) / "repo", ignore_errors=True)


async def connect(args: argparse.Namespace) -> Session | None:
    """接上執行器：版面指向容器裡的資料、設定、kernel、ipc；monitor 要判執行器層.

    ST 照 RM（只有一個來源，ADR-0293 P7）：iso-client 沒設，本機 ST 照實是 ``unset``，執行器層的
    判定與執行器位置都不看本機 ST。data 根是已知例外：要和執行器共用 ``--data`` 那個資料夾，沙盒卻把
    RM 的 data 根換到自己的資料夾，所以版面另外指定（兩者不同時沒有檢查會擋）。
    """
    base = current_layout()
    # 鏡像根只放工作區掛載點（專用空間的上一層），和正式的 proxy 相同：容器裡 /app 底下的位置
    # 靠它判定能不能授權（沒有時專案一律 protected_location）
    mirrors = (base.projects_root.parent,) if base.projects_root is not None else ()
    layout = replace(
        base, data_root=args.data, config_dir=args.config, kernel_dir=args.kernel,
        executor_dir=args.ipc, mirror_roots=mirrors, in_container=True,
    )
    monitor = IsolationMonitor(layout_provider=lambda: layout, start_background=False)
    snap = await monitor.ensure_ready()
    ready = snap.executor
    ok = snap.level == "executor" and ready is not None and "tcp" in snap.features
    ok = ok and layout.projects_root is not None  # 專用空間照設定（TOUKA_PROJECTS_DIR）
    emit("executor_level", ok, level=snap.level, reason=snap.reason, features=sorted(snap.features))
    if not ok or ready is None:
        return None
    broker = RunnerBroker(monitor=monitor, layout_provider=lambda: layout)
    grant = ExecutionGrant("executor", executor_eligible=True)
    return Session(layout, monitor, broker, grant, ready.state_root)


async def run_checks(args: argparse.Namespace) -> int:
    session = await connect(args)
    if session is None:
        return 1
    _prepare(session)
    checks: list[Callable[[], Awaitable[bool]]] = [
        lambda: check_project_space_owner(session),
        lambda: _prepared_ready(session),
        lambda: check_project_identity(session),
        lambda: check_project_boundary(session),
        lambda: check_project_writes_and_home(session),
        lambda: check_new_project_folder(session),
        lambda: check_no_secrets_in_the_executor(session),
        lambda: check_identity(session),
        lambda: check_control_channel(session, args.ipc),
        lambda: check_other_agent(session),
        lambda: check_internal(session, args.internal, args.port),
        lambda: check_block_ports(session),
        lambda: check_docker_socket(session),
        lambda: check_disconnect(session),
        lambda: check_max_seconds(session),
        lambda: check_orphans(session),
        lambda: check_stop_owner(session, args.ipc),
        lambda: check_git(session),
        lambda: check_git_write(session),
        lambda: check_git_hardened_prefix(session),
        lambda: check_video(session),
        lambda: check_compilers(session),
        lambda: check_chinese_font(session),
        lambda: check_system_libraries(session),
        lambda: check_package_defaults(session),
        lambda: check_skill_folder(session),
        *(partial(check_drawing, session, name) for name in DRAWING_PROJECTS),
    ]
    results = []
    for check in checks:
        try:
            results.append(await check())
        except Exception as exc:  # 一項壞掉不擋後面的；照實記下型別與訊息
            results.append(emit("error", False, error=f"{type(exc).__name__}: {exc}"))
    return 0 if all(results) else 1


async def _prepared_ready(session: Session) -> bool:
    """建好測試專案（要先確認根是 1001 的）再看層級：掃描要看得到專案資料夾."""
    _prepare_projects(session)
    return await check_project_space_ready(session)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("--data", "--ipc", "--kernel", "--config"):
        parser.add_argument(name, type=Path, required=True)
    parser.add_argument("--internal", required=True, help="Touka 內部服務替身的名稱")
    parser.add_argument("--port", type=int, required=True)
    return parser.parse_args(argv)


def main() -> int:
    if not network_guard.is_installed():
        sys.stderr.write("run this through tests/docker/sandboxed.py (smoke sandbox first)\n")
        return 2
    return asyncio.run(run_checks(parse_args(sys.argv[1:])))


if __name__ == "__main__":
    sys.exit(main())
