"""在跑的指令屬於誰，狀態改變時停哪些（ADR-0363 第 2 節）.

指令可以跑 10 分鐘（前景）到 8 小時（背景），不能再靠「反正很快就會逾時」。每條指令記下它的範圍：
開它的人、對話、靈魂、專案與專案資料夾。刪專案、換資料夾、刪對話、停權、登出所有地方、改密碼、靈魂
換主人、系統還原時，**先改好狀態，再**叫停那個範圍：

- 叫停會記下一個遞增的序號。指令開始時也記下當時的序號，之後叫停過自己的範圍就算被叫停。開行程之前
  與登記之後各比對一次（``called_off``），所以叫停那一刻還在準備的指令也跑不起來，不用重讀資料庫。
- 人、對話、靈魂從**這一輪請求**通過登入檢查之前起算：還在做的那一輪之後再開的指令也不能跑（失去存取
  的人自己開的輪、換了主人的靈魂的輪由 ``StreamBufferService.end_turns_soon`` 停下，還沒開始串流的
  請求由 dispatcher 用 ``lost_since`` 擋下，ADR-0372）。
  專案與資料夾從這條指令開始起算：換好資料夾之後，同一輪可以在新的資料夾跑。
- 還原期間（``hold_everything``）什麼都不開。
- 互審的驗證指令與 git 寫入只比對（開之前、登記之後、每一步之間），不在這裡登記：一條最多 60 秒。

只在記憶體：Touka 重開時指令本來就全部結束。重置、刪除靈魂照舊經 ``terminal.stop_agent_commands``。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from src.models.identity import AgentIdentity
from src.services.process_registry import terminate_process_tree
from src.utils.task_utils import spawn_logged

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

logger = logging.getLogger(__name__)

# 這一輪請求的起點：驗登入卡之前記下，聊天端點放進 ctx；子代理與群聊成員複製 ctx 時跟著走
TURN_MARK_KEY: Final = "command_turn_mark"
# 重新觸發心跳的是誰（那一趟沒有人在場，所以不放進 ``human_principal_id``）
RUNS_FOR_KEY: Final = "command_runs_for"
EVERYTHING: Final = "everything"
_PROJECT_GONE: Final = "its project was deleted or now points to another folder"
_WHY: Final = {
    "user": (
        "the person who started it signed out everywhere, changed the password, or lost access"
    ),
    "session": "its conversation was deleted",
    "soul": "this soul got another owner, or its owner was deleted",
    "unattended": "an owner of this soul signed out everywhere or lost access",
    "project": _PROJECT_GONE,
    "folder": _PROJECT_GONE,
    EVERYTHING: "Touka is restoring a backup",
}


def user_scope(user_id: str) -> str:
    """這個人開的指令."""
    return f"user:{user_id}"


def session_scope(session_id: str) -> str:
    """這段對話（含它派的子代理）的指令."""
    return f"session:{session_id}"


def project_scope(project_id: str) -> str:
    """這個專案編號的指令."""
    return f"project:{project_id}"


def folder_scope(name: str) -> str:
    """在專用空間的這個資料夾裡的指令；不分大小寫（偏嚴，同 ``project_binding``）."""
    return f"folder:{name.casefold()}"


def soul_scope(identity: AgentIdentity) -> str:
    """這個靈魂（含它派的子代理）的指令；不分大小寫."""
    return f"soul:{identity.agent_id.casefold()}"


def unattended_scope(identity: AgentIdentity) -> str:
    """這個靈魂在沒有人的時候（心跳、外部平台的訊息）開的指令."""
    return f"unattended:{identity.agent_id.casefold()}"


def turn_scopes(ctx: Any) -> frozenset[str]:
    """這一輪屬於誰：真正開它的人與做事的靈魂（群聊的成員不看）；失去存取時照它停（ADR-0372）.

    子代理照派它的那個 ctx 看，所以群聊成員派的也看成員（ADR-0386）。
    """
    person, soul = ctx.get("human_principal_id"), ctx.get("identity")
    scopes = {user_scope(person)} if person else set()
    if isinstance(soul, AgentIdentity) and (ctx.get("is_toukasoul") or not soul.is_human):
        scopes.add(soul_scope(soul))
    return frozenset(scopes)


class CalledOffError(Exception):
    """指令不能開，或開著的被停掉；``why`` 是給模型看的原因（英文一句）."""

    def __init__(self, scope: str) -> None:
        super().__init__(scope)
        self.why = _WHY[scope.partition(":")[0]]


@dataclass(frozen=True)
class CommandOwner:
    """一條指令屬於誰：``turn`` 的範圍從這一輪起算，``own`` 的從這條指令開始起算."""

    agent: str
    turn: frozenset[str]
    own: frozenset[str]
    turn_since: int
    since: int


def command_owner(
    identity: AgentIdentity,
    *,
    user_id: str | None,
    sessions: Iterable[str | None],
    project_id: str | None,
    folder: str | None,
    since: int,
    turn_since: int | None,
    asked_by: str | None = None,
    dispatcher: AgentIdentity | None = None,
) -> CommandOwner:
    """組出範圍；沒有的就不放（空值不能對上別人的）.

    ``since`` 要在讀專案**之前**取；``turn_since`` 沒有（內部執行）時從這條指令起算。
    """
    souls = [soul for soul in (identity, dispatcher) if soul is not None]
    turn = {soul_scope(soul) for soul in souls}
    turn.update(session_scope(session) for session in sessions if session)
    turn.update(user_scope(person) for person in (user_id, asked_by) if person)
    if not user_id:  # 重新觸發的也算：內容是原本排的人定的
        turn.update(map(unattended_scope, souls))
    own = {EVERYTHING}
    if project_id:
        own.add(project_scope(project_id))
    if folder:
        own.add(folder_scope(folder))
    return CommandOwner(
        agent=identity.agent_id.casefold(),
        turn=frozenset(turn),
        own=frozenset(own),
        turn_since=since if turn_since is None else min(turn_since, since),
        since=since,
    )


@dataclass(eq=False)
class RunningCommand:
    """一條還沒結束的指令：背景與等核准的有 ``task``，行程開了之後有 ``proc``."""

    owner: CommandOwner
    task: asyncio.Task[None] | None = None
    proc: Any = None
    # 停掉時先把結果紀錄改成「已停止」（在取消之前，背景工作才不會蓋掉）
    on_stop: Callable[[Exception], None] = field(default=lambda _reason: None)


class RunningCommands:
    """全部還沒結束的代理人指令與叫停的紀錄（單一行程，ADR-0207）."""

    def __init__(self, kill: Callable[[Any], None] = terminate_process_tree) -> None:
        self._kill = kill
        self._lock = threading.Lock()  # 使用者檔可能在工作執行緒裡改
        self._sequence = 0
        self._called_off: dict[str, int] = {}
        self._held = 0  # 進行中的還原數：兩次還原重疊時，先失敗的不會放開另一個
        self._commands: set[RunningCommand] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    # ── 叫停的紀錄 ─────────────────────────────────────────────────────────────

    def mark(self) -> int:
        """現在的序號：之後叫停的都比它大."""
        with self._lock:
            return self._sequence

    def call_off(self, scopes: Iterable[str]) -> None:
        """記下這些範圍被叫停（只記錄；要停掉在跑的用 ``stop`` 或 ``stop_soon``）."""
        with self._lock:
            self._sequence += 1
            self._called_off.update(dict.fromkeys(scopes, self._sequence))

    def called_off(self, owner: CommandOwner) -> CalledOffError | None:
        """這條指令該不該停；不該回 None."""
        with self._lock:
            if self._held:
                return CalledOffError(EVERYTHING)
            for scopes, since in ((owner.turn, owner.turn_since), (owner.own, owner.since)):
                for scope in scopes:
                    if self._called_off.get(scope, 0) > since:
                        return CalledOffError(scope)
        return None

    def lost_since(self, scopes: Iterable[str], since: int | None) -> bool:
        """這一輪請求開始之後，這些範圍有沒有被叫停過；沒有起點的（內部執行）不算."""
        with self._lock:
            return since is not None and any(self._called_off.get(s, 0) > since for s in scopes)

    def hold_everything(self) -> None:
        """系統還原開始：什麼都不開，直到 ``release_everything`` 或程序重啟."""
        with self._lock:
            self._held += 1

    def release_everything(self) -> None:
        """還原失敗、Touka 沒有重啟：恢復可以開指令."""
        with self._lock:
            self._held = max(0, self._held - 1)

    # ── 在跑的指令 ─────────────────────────────────────────────────────────────

    def add(self, owner: CommandOwner) -> RunningCommand:
        """登記一條指令（在事件迴圈上呼叫）；結束時 ``forget``."""
        self._loop = asyncio.get_running_loop()
        command = RunningCommand(owner)
        self._commands.add(command)
        return command

    def forget(self, command: RunningCommand) -> None:
        """這條指令結束了."""
        self._commands.discard(command)

    async def stop(self, scopes: Iterable[str]) -> int:
        """叫停這些範圍，停掉在跑的並等背景工作收好自己的行程；回傳停了幾條."""
        self.call_off(scopes)
        return await self._stop_called_off()

    def stop_soon(self, scopes: Iterable[str]) -> None:
        """同 ``stop``，但不等（同步程式與工作執行緒用）；沒有事件迴圈時就是沒有在跑的指令."""
        self.call_off(scopes)
        loop = self._loop
        if loop is None:
            return
        with contextlib.suppress(RuntimeError):  # 事件迴圈關了：Touka 正在結束
            loop.call_soon_threadsafe(
                lambda: spawn_logged(self._stop_called_off(), name="stop-called-off-commands")
            )

    async def stop_agent(self, identity: AgentIdentity, reason: Exception) -> int:
        """停掉這個代理人的背景與等核准的工作（重置、刪除、子代理結束）.

        前景的行程由 ``process_registry.terminate_agent`` 殺；之後的新指令由呼叫端的標記擋。
        """
        agent = identity.agent_id.casefold()
        mine = [c for c in self._commands if c.owner.agent == agent]
        # 沒有工作也沒有行程的：在使用者電腦上跑的程式（ADR-0353），由它的 ``on_stop`` 去停
        ours = [c for c in mine if c.task is not None or c.proc is None]
        return await self._stop([(command, reason) for command in ours])

    async def _stop_called_off(self) -> int:
        found = [(command, self.called_off(command.owner)) for command in self._commands]
        return await self._stop([(command, reason) for command, reason in found if reason])

    async def _stop(self, commands: list[tuple[RunningCommand, Exception]]) -> int:
        waiting: list[asyncio.Future[None]] = []
        for command, reason in commands:
            command.on_stop(reason)
            if command.task is not None:  # 背景工作被取消時自己收掉行程、存下已收到的輸出
                command.task.cancel()
                waiting.append(command.task)
            elif command.proc is not None:
                waiting.append(
                    asyncio.ensure_future(asyncio.to_thread(self._kill, command.proc))
                )
        for result in await asyncio.gather(*waiting, return_exceptions=True):
            if isinstance(result, Exception):
                logger.error("Failed to stop a running command", exc_info=result)
        return len(commands)

    def reload_all(self) -> None:
        """清空全部（供測試環境使用）."""
        for command in self._commands:
            if command.task is not None:
                command.task.cancel()
        self._commands.clear()
        with self._lock:
            self._called_off.clear()
            self._sequence = self._held = 0


# 全系統單例
running_commands = RunningCommands()
