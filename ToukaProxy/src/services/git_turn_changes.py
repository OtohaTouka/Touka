"""回合卡片的追蹤器（ADR-0341 PR 3）：回合開始拍快照、結束時比對，組成 ``turn_files`` 事件.

網頁串流泵（``services/dispatcher._pump_ui_stream``）與心跳脈衝（``routers/heartbeat``）各用一個：

- 專案根經共用閘門（``structural=True``，和畫面、``git`` 工具同一道），用的是這一輪做事的身分；
  沒有專案、根被拒絕時什麼都不做。
- 按停止的回合不要呼叫 ``finish``（白白掃一次、佔住快照名額）。
- 快照名額滿了（同時超過兩個回合）不無聲：卡片說忙碌。
- 回合開始和結束時都沒有 git、git 資料在專案外、格式不支援或專案太大（畫面的 git 區已經說明，
  每則回覆都出一張只會吵），或什麼都沒改時不送卡片。只有一頭是這些狀態（回合中刪了 ``.git``、
  寫了不支援的設定，或反過來在回合中修好）照送、說這一回合沒有比對，不能用這招把一整回合藏起來；
  開始時讀不了的回合，結束時要再拍一次快照才知道（會用一個名額）。
- 送出的事件一定過得了 ``stored_turn_files``：太長的路徑不列、數進 ``unlisted``；
  太長的專案編號不帶（卡片不能點開 diff）。整張不見就是無聲藏東西。
- 解析、比對或組事件時的意外錯誤只記 log，這一輪照常。
- ``reason`` 不送：畫面只看 ``state``；隱藏檔的內容編號與大小 ``compare_snapshots`` 已經拿掉。
"""

from __future__ import annotations

import contextlib
import logging
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from src.services import git_read
from src.services.isolation.policy import session_project_id
from src.services.project_root_gate import check_project_root
from src.utils.turn_files import BUSY, MAX_PATH_CHARS, MAX_PROJECT_CHARS, TURN_FILES_EVENT

if TYPE_CHECKING:
    from collections.abc import Mapping

    from src.models.identity import AgentIdentity
    from src.utils.tool_step_collector import ToolStepCollector

logger = logging.getLogger(__name__)

_QUIET_START = frozenset(
    {git_read.NO_GIT, git_read.OUTSIDE, git_read.UNSUPPORTED, git_read.TOO_LARGE}
)


def turn_files_event(project_id: str, changes: git_read.TurnChanges) -> dict[str, Any] | None:
    """組成 ``turn_files`` 事件；什麼都沒改時回 None."""
    moved = changes.files or changes.commits != 0 or changes.base != changes.head
    if changes.state == git_read.OK and not (moved or changes.config_changed):
        return None
    files = [asdict(item) for item in changes.files if len(item.path) <= MAX_PATH_CHARS]
    dropped = len(changes.files) - len(files)
    event = {"type": TURN_FILES_EVENT, **asdict(changes), "files": files}
    del event["reason"]
    event["project"] = project_id if len(project_id) <= MAX_PROJECT_CHARS else None
    event["unlisted"] += dropped
    return event


class TurnFilesTracker:
    """一個回合（網頁一輪、心跳一個脈衝）的檔案改動；沒有 ``root`` 時什麼都不做."""

    def __init__(self, project_id: str | None = None, root: str | None = None) -> None:
        self.project_id, self.root = project_id, root
        self._before: git_read.Snapshot | None = None

    async def start(self) -> None:
        """回合開始拍快照；名額滿了，結束時說忙碌."""
        if self.root is None:
            return
        try:
            self._before = await git_read.snapshot(self.root)
        except git_read.GitBusyError:
            self._before = None
        except Exception:
            logger.exception("The turn's start snapshot failed; no file card for this turn.")
            self.root = None

    async def finish(self) -> dict[str, Any] | None:
        """回合結束時比對，回 ``turn_files`` 事件；不必送時回 None."""
        if self.root is None or self.project_id is None:
            return None
        try:
            return await self._compare(self.root, self.project_id)
        except Exception:
            logger.exception("Comparing the turn's snapshots failed; no file card.")
            return None

    async def finish_into(self, collector: ToolStepCollector, *, stopped: bool) -> None:
        """心跳：沒按停止（這一輪的停止記錄與收集器看到的中斷都算）才比對，卡片交給收集器."""
        if stopped or collector.stopped:
            return
        card = await self.finish()
        if card is not None:
            collector.feed(card)

    async def _compare(self, root: str, project_id: str) -> dict[str, Any] | None:
        before = self._before
        if before is not None and before.state in _QUIET_START:
            return await _recheck(root, project_id, before.state)
        changes = git_read.TurnChanges(BUSY)
        if before is not None:
            with contextlib.suppress(git_read.GitBusyError):
                changes = await git_read.compare_snapshots(root, before)
        return turn_files_event(project_id, changes)


async def _recheck(root: str, project_id: str, started: str) -> dict[str, Any] | None:
    """開始時讀不了的回合，結束時再看一次：也讀不了才不送；讀得到了照開始的狀態說沒有比對."""
    changes = git_read.TurnChanges(BUSY)
    with contextlib.suppress(git_read.GitBusyError):
        if (await git_read.snapshot(root)).state in _QUIET_START:
            return None
        changes = git_read.TurnChanges(started)
    return turn_files_event(project_id, changes)


NO_TURN_FILES = TurnFilesTracker()  # 沒有專案：什麼都不做（不改狀態，可以共用）


async def turn_files_tracker(
    ctx: Mapping[str, Any], session_id: str | None, identity: AgentIdentity | None
) -> TurnFilesTracker:
    """這一輪的追蹤器：專案同檔案工具（ctx 優先，否則對話綁的），根經共用閘門；出錯時沒有卡片."""
    try:
        project_id = await session_project_id(ctx, session_id)
        if not project_id:
            return NO_TURN_FILES
        verdict = await check_project_root(project_id, identity, structural=True)
    except Exception:
        logger.exception("Could not resolve the turn's project; no file card for this turn.")
        return NO_TURN_FILES
    return TurnFilesTracker(project_id, verdict.root if verdict.reason is None else None)
