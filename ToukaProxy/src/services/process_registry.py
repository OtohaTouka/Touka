"""執行中子進程登記表 (Process Registry).

以 session_id 追蹤該會話正在執行的 OS 子進程（asyncio subprocess），讓 `/stop`
端點能「真的」終止正在跑的 bash 指令（硬中斷），而非只設軟中斷旗標、等迴圈邊界。

bash 工具於執行期登記、結束時註銷；`/stop` 呼叫 ``terminate_session`` 強殺。
登記時可帶 ``agent_id``（終端與互審驗證指令）：重置、刪除以 ``terminate_agent`` 跨 session
停掉這個代理人的全部子行程（ADR-0293 R11）。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import subprocess
import sys
import threading
import weakref
from typing import TYPE_CHECKING, Any

from src.utils.task_utils import spawn_logged

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from src.models.identity import AgentIdentity

logger = logging.getLogger(__name__)

# 取消清理時等待被殺子程序回收的上限（秒）：逾時就放手，不讓清理無限卡住。
CANCEL_REAP_TIMEOUT_SECONDS = 5.0


def terminate_process_tree(proc: Any) -> None:
    """強制終止 proc 及其整個行程群組／樹（含 bash 衍生的孫進程），避免殘留孤兒 (P5d).

    proc 須以新行程群組啟動（POSIX: start_new_session；Windows: CREATE_NEW_PROCESS_GROUP）。
    POSIX 以 ``os.killpg`` 連坐殺整個群組；Windows best-effort 以 ``taskkill /F /T`` 殺進程樹。
    任一步失敗（或 proc 尚未啟動）則回退至 ``proc.kill()``（至少殺直接子進程）；全程吞例外不外拋。

    Args:
        proc (Any): asyncio subprocess 物件（需具 pid 與 kill()）。
    """
    pid = getattr(proc, "pid", None)
    if pid is None:
        with contextlib.suppress(Exception):
            proc.kill()
        return
    try:
        if sys.platform == "win32":
            completed = subprocess.run(  # noqa: S603
                ["taskkill", "/F", "/T", "/PID", str(pid)],  # noqa: S607
                capture_output=True,
                check=False,
            )
            if getattr(completed, "returncode", 0) != 0:
                proc.kill()
        else:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass  # 已結束或無權限
    except Exception:
        with contextlib.suppress(Exception):
            proc.kill()


async def reap_process_tree(proc: Any, kill: Callable[[Any], None]) -> None:
    """在執行緒裡殺行程樹（不卡事件迴圈），再有界等待 ``proc.wait()`` 回收（逾時分支用）。

    清理包成獨立 task 並以 ``asyncio.shield`` 等待：呼叫端被取消時 ``CancelledError`` 往上拋，
    殺行程與回收照樣做完；被殺的行程一直不結束時，等 ``CANCEL_REAP_TIMEOUT_SECONDS`` 就放手。
    ``kill`` 由呼叫端傳入自己模組 import 的 ``terminate_process_tree``，讓既有測試對各模組
    名稱的 patch 照常生效。

    Args:
        proc (Any): asyncio subprocess 物件（需具 wait()）。
        kill (Callable[[Any], None]): 殺行程樹的同步函式（會在執行緒裡呼叫）。
    """

    async def _kill_and_reap() -> None:
        try:
            await asyncio.to_thread(kill, proc)
        except Exception:  # 殺行程失敗不能蓋掉呼叫端的取消；照樣等待回收
            logger.exception("Failed to kill a process tree")
        with contextlib.suppress(ProcessLookupError, TimeoutError):
            await asyncio.wait_for(proc.wait(), timeout=CANCEL_REAP_TIMEOUT_SECONDS)

    await asyncio.shield(spawn_logged(_kill_and_reap(), name="reap-process-tree"))


async def reap_cancelled_process(proc: Any, kill: Callable[[Any], None]) -> None:
    """取消清理：同 ``reap_process_tree``，但呼叫端再被取消一次只會提早返回（取消已在處理中）。

    Args:
        proc (Any): asyncio subprocess 物件（需具 wait()）。
        kill (Callable[[Any], None]): 殺行程樹的同步函式（會在執行緒裡呼叫）。
    """
    with contextlib.suppress(asyncio.CancelledError):
        await reap_process_tree(proc, kill)


def terminate_processes(procs: Iterable[Any], session_id: str) -> int:
    """強制終止給定的子進程（含行程樹）；可在執行緒裡呼叫（``/stop`` 以 to_thread 呼叫）。

    Args:
        procs (Iterable[Any]): 先前登記、已自登記表取出的子進程。
        session_id (str): 會話識別碼（記錄用）。

    Returns:
        int: 實際送出終止訊號的子進程數量。
    """
    killed = 0
    for proc in procs:
        try:
            if getattr(proc, "returncode", None) is None:
                # P5d：殺整個行程群組／樹（含孫進程），而非只殺直接子進程
                terminate_process_tree(proc)
                killed += 1
        except ProcessLookupError:
            pass  # 已結束
        except Exception:
            logger.warning("Failed to kill a process for session %s", session_id)
    if killed:
        logger.info(
            "🛑 [ProcessRegistry] Terminated %d process(es) for session %s",
            killed,
            session_id,
        )
    return killed


class ProcessRegistry:
    """以會話為單位登記／終止執行中子進程的單例。

    Attributes:
        _session_processes (dict[str, set[Any]]): session_id → 執行中子進程集合。
        _agent_processes (dict[str, set[Any]]): agent_id（casefold）→ 執行中子進程集合。
        _stopped_by_session (weakref.WeakSet[Any]): ``/stop`` 取出時還在跑的子進程（ADR-0365）。
    """

    def __init__(self) -> None:
        """初始化登記表。"""
        self._session_processes: dict[str, set[Any]] = {}
        self._agent_processes: dict[str, set[Any]] = {}
        # terminate_agent 在執行緒裡取出、register 在事件迴圈上加入：不鎖會加進已取出的集合
        self._agent_lock = threading.Lock()
        # 背景指令結束時分得出「真的被整段對話的停止殺掉」與「自己失敗」（行程不在了就自動忘掉）
        self._stopped_by_session: weakref.WeakSet[Any] = weakref.WeakSet()

    def register(self, session_id: str | None, proc: Any, *, agent_id: str | None = None) -> None:
        """登記一個執行中子進程到指定會話與代理人（兩者都為空則略過）。

        Args:
            session_id (str | None): 會話識別碼。
            proc (Any): asyncio subprocess 物件（需具 kill() 與 returncode）。
            agent_id (str | None): 代理人 ID（不分大小寫；重置、刪除時跨 session 停掉）。
        """
        if proc is None:
            return
        if session_id:
            self._session_processes.setdefault(session_id, set()).add(proc)
        if agent_id:
            with self._agent_lock:
                self._agent_processes.setdefault(agent_id.casefold(), set()).add(proc)

    def unregister(self, session_id: str | None, proc: Any, *, agent_id: str | None = None) -> None:
        """子進程結束後從會話與代理人的登記中移除。

        Args:
            session_id (str | None): 會話識別碼。
            proc (Any): 先前登記的子進程物件。
            agent_id (str | None): 登記時帶的代理人 ID。
        """
        if session_id:
            _discard(self._session_processes, session_id, proc)
        if agent_id:
            with self._agent_lock:
                _discard(self._agent_processes, agent_id.casefold(), proc)

    def pop_session(self, session_id: str) -> list[Any]:
        """取出並移除某會話登記中的子進程（在事件迴圈上呼叫；之後才到執行緒裡殺）。

        給 ``/stop`` 與 ``terminate_session`` 用：取出時還在跑的記成「被這段對話的停止
        殺掉」（``stopped_by_session``）；已經自己結束、還沒註銷的不算（ADR-0365）。

        Args:
            session_id (str): 會話識別碼。

        Returns:
            list[Any]: 原本登記的子進程（沒有則為空串列）。
        """
        procs = list(self._session_processes.pop(session_id, None) or ())
        for proc in procs:
            if getattr(proc, "returncode", None) is None:
                self._stopped_by_session.add(proc)
        return procs

    def stopped_by_session(self, proc: Any) -> bool:
        """這個子進程是不是被 ``/stop``（整段對話按停止）取出去殺的；``None`` 一律不是。"""
        return proc is not None and proc in self._stopped_by_session

    def pop_all(self) -> list[Any]:
        """取出並移除全部登記中的子進程（系統還原前；在事件迴圈上呼叫，之後才到執行緒裡殺）。"""
        procs: set[Any] = set().union(*self._session_processes.values())
        self._session_processes.clear()
        with self._agent_lock:
            procs.update(*self._agent_processes.values())
            self._agent_processes.clear()
        return list(procs)

    def terminate_session(self, session_id: str) -> int:
        """強制終止某會話所有登記中的子進程（同步；事件迴圈上請改用 pop_session＋執行緒）。

        Args:
            session_id (str): 會話識別碼。

        Returns:
            int: 實際送出終止訊號的子進程數量。
        """
        return terminate_processes(self.pop_session(session_id), session_id)

    def terminate_agent(self, identity: AgentIdentity) -> int:
        """強制終止某代理人所有登記中的子進程（跨 session；同步，可在執行緒裡呼叫）。

        session 的登記照舊由行程結束時的 ``unregister`` 移除。

        Args:
            identity (AgentIdentity): 要停掉指令的代理人（ID 不分大小寫）。

        Returns:
            int: 實際送出終止訊號的子進程數量。
        """
        with self._agent_lock:
            procs = list(self._agent_processes.pop(identity.agent_id.casefold(), None) or ())
        return terminate_processes(procs, f"agent {identity.agent_id}")

    def count(self, session_id: str) -> int:
        """回傳某會話目前登記中的子進程數量。"""
        return len(self._session_processes.get(session_id, ()))

    def total(self) -> int:
        """全系統登記中的子進程數：對話表與代理人表聯集去重（開發者通道查工作用，ADR-0335）。"""
        with self._agent_lock:
            procs = set().union(*self._agent_processes.values())
        return len(procs.union(*list(self._session_processes.values())))

    def reload_all(self) -> None:
        """清空所有登記（SSOT：供測試環境重置）。"""
        self._session_processes.clear()
        self._agent_processes.clear()
        self._stopped_by_session.clear()


def _discard(table: dict[str, set[Any]], key: str, proc: Any) -> None:
    procs = table.get(key)
    if not procs:
        return
    procs.discard(proc)
    if not procs:
        table.pop(key, None)


# 全系統單例
process_registry = ProcessRegistry()
