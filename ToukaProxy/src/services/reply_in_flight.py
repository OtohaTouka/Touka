"""不走可恢復串流的回覆（SNS）：正在跑的要等它存好（ADR-0307），同一段對話一次一則（ADR-0276 修訂）.

都在事件迴圈裡改，不需要另外的鎖。
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from contextlib import asynccontextmanager, contextmanager
from typing import TYPE_CHECKING
from weakref import WeakValueDictionary

from src.services.after_turn import after_turn

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

logger = logging.getLogger(__name__)

# 排隊最多等這麼久（``patient`` 的除外）；還輪不到就不等了，照沒有排隊時處理
TURN_WAIT_SECONDS = 300.0

_running: Counter[str] = Counter()
_turns: WeakValueDictionary[tuple[str, ...], asyncio.Semaphore] = WeakValueDictionary()


@contextmanager
def replying(session_id: str | None) -> Iterator[None]:
    """這段期間算這段對話有回覆在跑（沒有對話時什麼都不做）."""
    if session_id is None:
        yield
        return
    _running[session_id] += 1
    try:
        yield
    finally:
        _running[session_id] -= 1
        if _running[session_id] <= 0:
            del _running[session_id]
        after_turn.turn_ended(session_id)


@asynccontextmanager
async def in_turn(*key: str, at_once: int = 1, patient: bool = False) -> AsyncIterator[bool]:
    """同一把鍵一次 ``at_once`` 個，照先來後到；沒有人用、沒有人等時，鎖自己消失.

    等不到給 ``False``；``patient`` 的一直等到輪到為止。
    """
    lock = _turns.get(key)
    if lock is None:
        lock = _turns[key] = asyncio.Semaphore(at_once)
    try:
        await asyncio.wait_for(lock.acquire(), None if patient else TURN_WAIT_SECONDS)
    except TimeoutError:
        logger.warning("An SNS message stopped waiting for its turn")
        lock = None
    try:
        yield lock is not None
    finally:
        if lock is not None:
            lock.release()


def total() -> int:
    """還沒做完的 SNS 訊息：正在回的，加上在排隊或還在準備的，每人算一則（ADR-0335 查工作用）."""
    waiting = sum(lock.locked() for key, lock in _turns.items() if key[0] == "sender")
    return max(sum(_running.values()), waiting)


def is_replying(session_id: str) -> bool:
    """這段對話還有回覆在跑."""
    return session_id in _running
