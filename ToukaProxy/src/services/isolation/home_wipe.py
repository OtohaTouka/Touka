"""清掉隔離暫存區的 HOME／TMP：同 ID 的新靈魂、新登記的專案不沿用舊檔案（ADR-0272、ADR-0332）.

- proxy 那一層（``ST/proxy/agents/<id>``，proxy 自己的 volume）：proxy 直接整個刪掉；路徑上有連結就
  拒絕，不跟過去。
- 執行器那一層（``<state_root>/agents/<id>/{home,tmp}``，只掛在執行器）：proxy 碰不到，走既有的
  START（kind agents、owner 是這個 ID、cwd 是它的 personal_drive）跑固定的清除指令；Landlock 只給它
  自己的 home、tmp 與 personal_drive。不是代理人的程式，所以不需要同意；只用執行器、不降級。
- 執行器那一層清之前，先請執行器停掉這個 owner 還在跑的全部行程並等回收（``_stop_running``，
  ADR-0363）：指令可以跑 8 小時，proxy 等到的又只是 relay 結束，不先停會一邊清一邊又被寫回來。
- 部署預期是執行器時，執行器不能用、停不掉、清不乾淨或逾時都拋 ``HomeWipeError``，呼叫端擋下刪除。
- 專用空間的專案（``wipe_project_home``）：只有執行器那一層（``<state_root>/project/<資料夾名>``），
  START 是 kind project（cwd 是專案根）；READY 的專案根不對或掃描不過都拒絕。登記前呼叫（清不掉
  就不登記）。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from memory_server.utils.no_follow import ZoneLinkRefusedError
from memory_server.utils.zone_paths import HandoffKind, is_zone_segment

from src.services.execution_broker import spawn_exec
from src.services.isolation.executor_client import stop_owner
from src.services.isolation.profiles import (
    EXECUTOR_KINDS,
    ProfileError,
    build_agent_command_profile,
    build_project_command_profile,
    current_layout,
    proxy_state_owner,
)
from src.services.isolation.runners import (
    ExecRequest,
    IsolationUnavailableError,
    ProfileSource,
    executor_max_seconds,
    runner_broker,
)
from src.services.isolation.status import isolation_monitor
from src.services.process_registry import (
    reap_cancelled_process,
    reap_process_tree,
    terminate_process_tree,
)
from src.services.resource_manager import resource_manager
from src.utils.isolation_policy import is_safe_segment

if TYPE_CHECKING:
    from collections.abc import Callable

    from src.models.identity import AgentIdentity
    from src.services.isolation.profiles import Location, SandboxProfile
    from src.services.isolation.runners import Acquired, LaunchPlan

logger = logging.getLogger(__name__)

WIPE_SECONDS = 60
# 只清內容（home／tmp 本身由執行器每次 START 前建）：先補回擁有者權限再刪，最後確認是空的
WIPE_SCRIPT = (
    'for d in "$@"; do [ -d "$d" ] || continue; '
    '/bin/chmod -R u+rwx -- "$d" 2>/dev/null; '
    '/usr/bin/find "$d" -mindepth 1 -delete 2>/dev/null; '
    'left=$(/usr/bin/find "$d" -mindepth 1 -print -quit) || exit 3; [ -z "$left" ] || exit 3; done'
)


class HomeWipeError(Exception):
    """清不掉；``reason`` 只是代碼，不帶路徑."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


async def wipe_agent_homes(identity: AgentIdentity) -> None:
    """先清執行器那一層（可能拒絕），再清 proxy 那一層；任何一處清不掉就拋 ``HomeWipeError``."""
    if not (is_safe_segment(identity.agent_id) and is_zone_segment(identity.agent_id)):
        return  # profile 一律拒絕這種名稱（含這個系統不能當資料夾的），不會有家目錄
    snapshot = await isolation_monitor.ensure_ready()
    if snapshot.expected == "executor":
        await _wipe_in_executor(identity)
    _remove_proxy_state(identity)


async def _profile(
    identity: AgentIdentity, drive: Path, location: Location, executor_state: str | None
) -> SandboxProfile:
    return await build_agent_command_profile(
        identity,
        drive,
        layout=current_layout(),
        location=location,
        block_ports=isolation_monitor.block_ports(location),
        executor_state=executor_state,
    )


async def wipe_project_home(name: str, project: Path) -> None:
    """專用空間的資料夾被綁定前清掉它在執行器裡的 HOME／TMP；清不掉拋 ``HomeWipeError``.

    READY 的專案根不對（舊執行器、沒給 ``--project-root``）時不送 START：送了會被執行器拒絕，
    relay 回報的拒絕會讓整台執行器暫時被判 none，任何能存專案的人都能反覆觸發。
    """
    await isolation_monitor.ensure_ready()
    issue = isolation_monitor.dedicated_executor_issue()
    source = ProfileSource(partial(_project_profile, name, project), issue, dedicated=True)
    try:
        acquired, plan = await _plan_wipe(source)
    except OSError as exc:
        raise HomeWipeError("project_unavailable") from exc
    await _run_wipe(acquired, plan, await _spawn_wipe(acquired, plan))


async def _project_profile(
    name: str, project: Path, location: Location, executor_state: str | None
) -> SandboxProfile:
    return await build_project_command_profile(
        name,
        project,
        agent_id=None,
        layout=current_layout(),
        location=location,
        block_ports=isolation_monitor.block_ports(location),
        executor_state=executor_state,
    )


async def _plan_wipe(
    source: ProfileSource, before_plan: Callable[[], object] | None = None
) -> tuple[Acquired, LaunchPlan]:
    """取得執行器、組清除指令；組不出來拋 ``HomeWipeError``（``OSError`` 留給呼叫端分類）."""
    try:
        acquired = await runner_broker.acquire_maintenance(source)
        await _stop_running(acquired.profile)
        if before_plan is not None:
            before_plan()
        env = acquired.profile.env_set
        argv = ("/bin/sh", "-c", WIPE_SCRIPT, "touka-home-wipe", env["HOME"], env["TMPDIR"])
        request = ExecRequest(
            argv=argv, env={}, profile=acquired.profile,
            max_seconds=executor_max_seconds(WIPE_SECONDS),
        )
        return acquired, acquired.runner.plan(request)
    except (IsolationUnavailableError, ProfileError) as exc:
        raise HomeWipeError(getattr(exc, "reason", None) or "isolation_unavailable") from exc


async def _stop_running(profile: SandboxProfile) -> None:
    """還在用這個 HOME 的行程全部停掉、等執行器回收；確定沒了才往下清."""
    directory, kind = current_layout().executor_dir, EXECUTOR_KINDS.get(profile.name)
    if directory is None or kind is None or profile.owner is None:
        raise HomeWipeError("isolation_unavailable")
    ports = isolation_monitor.block_ports("executor")
    if not await stop_owner(directory, ports, kind, profile.owner):
        raise HomeWipeError("commands_still_running")


async def _spawn_wipe(acquired: Acquired, plan: LaunchPlan) -> asyncio.subprocess.Process:
    try:
        return await spawn_exec(
            *plan.argv, new_process_group=True, cwd=str(plan.cwd), env=plan.env,
            pass_fds=plan.pass_fds, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError as exc:
        acquired.runner.failure(plan.read_status())  # 沒啟動：狀態 fd 的讀端照樣關掉
        raise HomeWipeError("spawn_failed") from exc
    finally:
        plan.release()


async def _wipe_in_executor(identity: AgentIdentity) -> None:
    drive = resource_manager.soul_drive(identity)  # 個人空間（ADR-0293）
    if drive is None:
        raise HomeWipeError("unsafe_owner")
    issue = isolation_monitor.executor_scope_issue(identity, None)
    # START 與 relay 的 cwd 交給接收端（G1）；路上有連結就拒絕，spawn 之後就收回
    with contextlib.ExitStack() as handoff:
        try:
            cwd = handoff.enter_context(
                resource_manager.zone_handoff(drive, HandoffKind.SUBPROCESS_CWD)
            )
            source = ProfileSource(partial(_profile, identity, Path(cwd)), issue)
            make_drive = partial(resource_manager.zone_make_dir, drive)  # 刪除靈魂接著會整個刪掉
            acquired, plan = await _plan_wipe(source, make_drive)
        except OSError as exc:  # 含個人空間路上有連結
            raise HomeWipeError("drive_unavailable") from exc
        proc = await _spawn_wipe(acquired, plan)
    await _run_wipe(acquired, plan, proc)


async def _run_wipe(acquired: Acquired, plan: LaunchPlan, proc: asyncio.subprocess.Process) -> None:
    """等清除跑完；逾時、失敗代碼或結束碼不是 0 都拋 ``HomeWipeError``."""
    try:
        code = await asyncio.wait_for(proc.wait(), WIPE_SECONDS)
    except TimeoutError as exc:
        await reap_process_tree(proc, terminate_process_tree)
        raise HomeWipeError("timeout") from exc
    except asyncio.CancelledError:  # 請求被取消（關機等）也收掉 relay，執行器跟著收遠端
        await reap_cancelled_process(proc, terminate_process_tree)
        raise
    finally:
        failure = acquired.runner.failure(plan.read_status())
    if failure is not None:
        isolation_monitor.report_failure(failure.code)
        raise HomeWipeError(failure.code)
    if code != 0:
        raise HomeWipeError(f"exit_{code}")


def _remove_proxy_state(identity: AgentIdentity) -> None:
    """``ST/proxy/agents/<id>`` 整個刪掉（區內方法，不跟隨連結）；ST 沒設定就沒有東西可清.

    ``<id>`` 本身是連結時只刪連結；上層是連結時拒絕（``proxy_state_link``）。唯讀、被拿掉
    權限的也刪（不跟隨地補擁有者權限）。
    """
    try:
        owner = proxy_state_owner(current_layout(), "agents", identity.agent_id)
    except ProfileError as exc:  # 名稱不安全沒有原因；版面與 RM 的 ST 不同帶原因
        reason = "unsafe_owner" if exc.reason is None else "proxy_state_unconfigured"
        raise HomeWipeError(reason) from exc
    if owner is None:
        return
    try:
        if resource_manager.zone_kind(owner) != "missing":
            resource_manager.zone_remove_dir(owner)
    except ZoneLinkRefusedError as exc:
        logger.warning("Sandbox state of %s is under a link; not following it", identity.agent_id)
        raise HomeWipeError("proxy_state_link") from exc
    except OSError as exc:
        raise HomeWipeError("proxy_state_remove_failed") from exc
