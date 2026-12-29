"""子代理的名額：一段對話同時最多 8 個、全系統 16 個，超過的排隊（ADR-0391）.

名額只在這裡拿：``subagent_tools._run_subagent`` 進來先放一張票，輪到才開始，結束（不論怎麼結束）把
票拿掉。所以三條派工路與每一種來源（網頁、心跳、社群、群聊）都算在同一份裡；不能另開不占名額的派工。

一張清單、同步進出：取消落在哪裡，都只有「票在」或「票不在」。空出來的位子在放掉的同一段同步程式裡就
交給下一張（標成在跑，再叫醒它），新來的插不了隊，也不會多跑一個。

只在記憶體，Touka 重開就是空的。
"""

from __future__ import annotations

import asyncio
import contextlib
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from src.utils.time_utils import get_monotonic_ms

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

MAX_SUBAGENTS_PER_CONVERSATION: Final = 8
MAX_SUBAGENTS_IN_SYSTEM: Final = 16
# 沒有人在場的那一輪派的最多排多久（秒）；有人在場的排到輪到為止，隨時可以按停止
UNATTENDED_QUEUE_SECONDS: Final = 600.0
# 多久看一次該不該停（停止只有累計次數、沒有事件；排隊中與執行中用同一個數字，ADR-0318）
STOP_CHECK_SECONDS = 0.5


class StoppedInQueueError(Exception):
    """還沒輪到就被叫停."""


class NotStartedInTimeError(Exception):
    """排到期限還沒輪到；不是 ``TimeoutError``，那是開始之後跑滿時限."""


@dataclass(eq=False)
class _Ticket:
    key: tuple[str, ...]
    running: bool = False
    called: asyncio.Event = field(default_factory=asyncio.Event)


class SubagentSlots:
    """全系統的名額（同一個事件迴圈內使用，不需要鎖）."""

    def __init__(self) -> None:
        self._tickets: dict[_Ticket, None] = {}  # 在跑的與排隊的，照先來後到

    @contextlib.asynccontextmanager
    async def hold(
        self,
        key: tuple[str, ...],
        *,
        stopped: Callable[[], bool],
        wait_at_most: float | None = None,
    ) -> AsyncIterator[None]:
        """占一個名額直到離開；``key`` 是哪一段對話。有空位時進來的過程不讓出事件迴圈.

        沒輪到就被叫停丟 ``StoppedInQueueError``；等超過 ``wait_at_most`` 秒丟
        ``NotStartedInTimeError``。
        """
        ticket = _Ticket(key)
        self._tickets[ticket] = None
        try:
            self._call_next()
            give_up_ms = None if wait_at_most is None else get_monotonic_ms() + wait_at_most * 1000
            while True:
                if stopped():
                    raise StoppedInQueueError
                if ticket.running:
                    break
                if give_up_ms is not None and get_monotonic_ms() >= give_up_ms:
                    raise NotStartedInTimeError
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(ticket.called.wait(), STOP_CHECK_SECONDS)
            yield
        finally:
            del self._tickets[ticket]
            self._call_next()

    def _call_next(self) -> None:
        """有空位就交給排隊的：先給在跑最少的那段對話，一樣多時先來先給."""
        running = Counter(ticket.key for ticket in self._tickets if ticket.running)
        while running.total() < MAX_SUBAGENTS_IN_SYSTEM:
            queue = [
                ticket
                for ticket in self._tickets
                if not ticket.running and running[ticket.key] < MAX_SUBAGENTS_PER_CONVERSATION
            ]
            if not queue:
                return
            chosen = min(queue, key=lambda ticket: running[ticket.key])
            chosen.running = True
            running[chosen.key] += 1
            chosen.called.set()

    def reset_for_test(self) -> None:
        """測試之間清空（conftest 呼叫）."""
        self._tickets.clear()


subagent_slots = SubagentSlots()
