"""聊天側剪裁先等畫面的收尾保存（ADR-0302）。

回覆的文字版存好之後，畫面收到終態還會把富版（工具步驟等）存一次。剪裁如果搶先讀、
先存，畫面那次就因版本舊被擋；畫面先存，剪裁就作罷、摘要的模型呼叫白花。所以剪裁在背景
等畫面存好（保存端點存好時叫醒，不反覆讀檔），有上限；同一段對話只留一個在等，新的取代舊的。

另外等一件事：畫面馬上會送出來的那一則（回覆時排的下一句、剛存好的那句），先讓它走（ADR-0393）。
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from src.services.after_turn import after_turn
from src.utils.task_utils import spawn_logged

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity

# 收尾保存通常在終態後一秒內就到；頁面關掉就等不到，逾時照舊以文字版剪
CLOSING_SAVE_WAIT_SECONDS = 10.0


@dataclass(eq=False)
class ClosingSave:
    """一輪回覆存好後等著的剪裁：文字版的版本、這一輪的助理節點與送出的人。

    版本含讀的人的身分，所以要用送出的人重讀才比得起來。
    """

    session_id: str
    revision: str
    assistant_node_id: str
    requester: AgentIdentity
    saved: asyncio.Event = field(default_factory=asyncio.Event)
    replaced: bool = False


class ClosingSaveWaits:
    """每段對話最多一個等待者；都在事件迴圈裡改，不需要鎖。"""

    def __init__(self) -> None:
        self._waiting: dict[str, ClosingSave] = {}
        self._next: dict[str, asyncio.Event] = {}

    def register(
        self, session_id: str, revision: str, assistant_node_id: str, requester: AgentIdentity
    ) -> ClosingSave:
        """同步登記（呼叫端在送出終態之前，中間不經 await）；舊的被叫醒並放棄。"""
        old = self._waiting.get(session_id)
        if old is not None:
            old.replaced = True
            old.saved.set()
        waiter = ClosingSave(session_id, revision, assistant_node_id, requester)
        self._waiting[session_id] = waiter
        return waiter

    def is_waiting(self, session_id: str) -> bool:
        """這段對話還有收尾保存或排隊的下一句在等（10 秒內）：交接先延後（ADR-0307）。"""
        return session_id in self._waiting or session_id in self._next

    def saved(self, session_id: str) -> None:
        """畫面存好了這段對話：叫醒等著的剪裁。"""
        waiter = self._waiting.get(session_id)
        if waiter is not None:
            waiter.saved.set()

    async def wait(self, waiter: ClosingSave) -> bool:
        """等畫面存好或逾時；被新的一輪取代時回 False。"""
        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(waiter.saved.wait(), CLOSING_SAVE_WAIT_SECONDS)
            return not waiter.replaced
        finally:
            self.discard(waiter)

    def hold_for_screen(self, session_id: str, requester: AgentIdentity) -> None:
        """由畫面自己存的那一輪（失敗、沒有文字、被 hook 擋下）：有心跳在排時才替它等畫面存好.

        沒有剪裁在等它（ADR-0393）；在那一輪算結束之前叫。
        """
        if not after_turn.has_waiting(session_id):
            return
        waiter = self.register(session_id, "", "", requester)

        async def hold() -> None:
            try:
                await self.wait(waiter)
            finally:
                after_turn.turn_ended(session_id)

        spawn_logged(hold(), f"closing_save:{session_id}")

    def expect_next(self, session_id: str) -> None:
        """有一則馬上會送出來：先讓它走，畫面存檔不算來了；在會放行心跳的那一步之前叫."""
        came = self._next[session_id] = asyncio.Event()

        async def hold() -> None:
            try:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(came.wait(), CLOSING_SAVE_WAIT_SECONDS)
            finally:
                if self._next.get(session_id) is came:
                    del self._next[session_id]
                after_turn.turn_ended(session_id)

        spawn_logged(hold(), f"next_message:{session_id}")

    def next_came(self, session_id: str) -> None:
        """這段對話有新的一則送到了：不用再等."""
        if came := self._next.get(session_id):
            came.set()

    def discard(self, waiter: ClosingSave) -> None:
        """不等了（等完、不用剪或出錯）：還是它在等就拿掉，已被取代就不動新的。"""
        if self._waiting.get(waiter.session_id) is waiter:
            del self._waiting[waiter.session_id]


closing_saves = ClosingSaveWaits()
