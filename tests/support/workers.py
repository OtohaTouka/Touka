"""測試自己開的子程式：不管過不過都收掉，否則 pytest 印完結果也不會結束."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

WAIT_SECONDS = 90.0  # 子程式要先載入整個後端，電腦忙的時候 15 秒不夠


@contextmanager
def running(workers: Sequence[Any], release: Any) -> Iterator[None]:
    """開始跑這幾個；離開時放行還在等的，再不結束就停掉."""
    try:
        for worker in workers:
            worker.start()
        yield
    finally:
        release.set()
        for worker in workers:
            if worker.is_alive():
                worker.join(5)
            if worker.is_alive():
                worker.kill()
                worker.join()


async def take(queue: Any) -> Any:
    """拿子程式放進來的下一個."""
    return await asyncio.to_thread(queue.get, True, WAIT_SECONDS)


async def ended(worker: Any) -> None:
    """等它自己好好結束."""
    await asyncio.to_thread(worker.join, WAIT_SECONDS)
    assert not worker.is_alive()
    assert worker.exitcode == 0
