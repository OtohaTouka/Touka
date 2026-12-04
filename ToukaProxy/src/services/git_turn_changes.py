"""回合卡片的追蹤器（ADR-0341 PR 3）：回合開始拍快照、結束時比對，組成 ``turn_files`` 事件.

網頁串流泵（``services/dispatcher._pump_ui_stream``）與心跳脈衝（``routers/heartbeat``）各用一個：

- 專案根經共用閘門（``structural=True``，和畫面、``git`` 工具同一道），用的是這一輪做事的身分；
  沒有專案、根被拒絕時什麼都不做。
- 按停止的回合不要呼叫 ``finish``（白白掃一次、佔住快照名額）。
- 快照名額滿了（同時超過兩個回合）不無聲：卡片說忙碌。
- 沒有 git、git 資料在專案外（畫面的 git 區已經說明）或什麼都沒改時不送卡片。
- 卡片組不出來（意外的錯誤）只記 log，這一輪照常。
- ``reason`` 不送：畫面只看 ``state``；隱藏檔的內容編號與大小 ``compare_snapshots`` 已經拿掉。
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from src.services import git_read
from src.services.isolation.policy import session_project_id
from src.services.project_root_gate import check_project_root
from src.utils.turn_files import BUSY, TURN_FILES_EVENT

if TYPE_CHECKING:
    from collections.abc import Mapping

    from src.models.identity import AgentIdentity

logger = logging.getLogger(__name__)

_NO_CARD = frozenset({git_read.NO_GIT, git_read.OUTSIDE})


def turn_files_event(project_id: str, changes: git_read.TurnChanges) -> dict[str, Any] | None:
    """組成 ``turn_files`` 事件；不必送卡片時回 None."""
    if changes.state in _NO_CARD:
        return None
    moved = changes.files or changes.commits != 0 or changes.base != changes.head
    if changes.state == git_read.OK and not (moved or changes.config_changed):
        return None
    event = {"type": TURN_FILES_EVENT, "project": project_id, **asdict(changes)}
    del event["reason"]
    event["files"] = [asdict(item) for item in changes.files]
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
        changes = git_read.TurnChanges(BUSY)
        if self._before is not None:
            try:
                changes = await git_read.compare_snapshots(self.root, self._before)
            except git_read.GitBusyError:
                pass
            except Exception:
                logger.exception("Comparing the turn's snapshots failed; no file card.")
                return None
        return turn_files_event(self.project_id, changes)


async def turn_files_tracker(
    ctx: Mapping[str, Any], session_id: str | None, identity: AgentIdentity | None
) -> TurnFilesTracker:
    """這一輪的追蹤器：專案同檔案工具（ctx 優先，否則對話綁的），根經共用閘門."""
    project_id = await session_project_id(ctx, session_id)
    if not project_id:
        return TurnFilesTracker()
    verdict = await check_project_root(project_id, identity, structural=True)
    return TurnFilesTracker(project_id, verdict.root if verdict.reason is None else None)
