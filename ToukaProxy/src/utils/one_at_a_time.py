"""每個鍵同時只跑一個工作（禁令 18：可獨立測試的純邏輯）.

給畫面讀 git 用（ADR-0341 PR 2）：讀 git 的名額全系統只有幾個，同一個人同時只能佔一個。
工作被 shield：請求斷線時工作照跑，跑完才放掉這個鍵（不然斷線重送就能一直佔著名額）。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Awaitable


class KeyBusyError(Exception):
    """這個鍵已經有工作在跑."""


class OneAtATime:
    """同一個事件迴圈裡用；不跨執行緒."""

    def __init__(self) -> None:
        """一開始沒有鍵在跑."""
        self._running: set[str] = set()

    async def run[T](self, key: str, work: Awaitable[T]) -> T:
        """跑 ``work``；這個鍵已經有工作在跑時丟 ``KeyBusyError``（``work`` 不會開始）."""
        if key in self._running:
            if asyncio.iscoroutine(work):
                work.close()
            raise KeyBusyError(key)
        self._running.add(key)
        task = asyncio.ensure_future(work)

        def release(done: asyncio.Future[T]) -> None:
            self._running.discard(key)
            if not done.cancelled():
                done.exception()  # 沒人等的結果也取走，不留警告

        task.add_done_callback(release)
        return await asyncio.shield(task)
