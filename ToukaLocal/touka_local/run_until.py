"""「可以跑到什麼時候」（ADR-0353 PR 4c-1）。

靈魂的程式要租約開著、Touka 的消息夠新、Touka 資料夾的權限沒問題，三樣都好才能跑。三邊各寫自己
的一格；要用的人只讀這裡，不去問它們（會拿它們的鎖）。哪一邊卡住了，時間到照樣算不能跑。

- 每個來源一格：共用一個值的話，後寫的會蓋掉別人的暫停。讀的時候三格都要還沒到。
- 一格是一次整個換掉的值，讀的不用鎖。兩種時鐘都要還沒到：電腦睡著的時間算進去，往回調牆上
  時鐘也不會變長。
- 停過幾次：很短的暫停，每秒看一次的人會錯過，看次數就知道。過期之後才續上的也算停過。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable


@dataclass(frozen=True)
class RunWindow:
    """某一刻看到的：能不能跑、停過幾次。前後兩次不一樣，中間就停過。"""

    allowed: bool
    stops: int


@dataclass(frozen=True)
class _Value:
    # （單調時鐘、牆上時鐘）的截止時間；停著是 None
    ends: tuple[float, float] | None = None
    stops: int = 0


class RunCell:
    """一個來源的那一格；一開始是停著的。只有那個來源自己寫。"""

    def __init__(self, mono: Callable[[], float], wall: Callable[[], float]) -> None:
        self._mono = mono
        self._wall = wall
        # 同一個來源可能有兩個執行緒在寫；讀的不拿
        self._lock = threading.Lock()
        self._value = _Value()

    def allow_for(self, seconds: float) -> None:
        """從現在起還可以這麼久。"""
        with self._lock:
            old = self._value
            lapsed = old.ends is not None and not self._holds(old)
            ends = (self._mono() + seconds, self._wall() + seconds)
            self._value = _Value(ends, old.stops + lapsed)

    def stop(self) -> None:
        """現在起不行，直到下一次 ``allow_for``。"""
        with self._lock:
            old = self._value
            if old.ends is not None:
                self._value = _Value(None, old.stops + 1)

    def look(self) -> RunWindow:
        """現在這一格的樣子。"""
        value = self._value
        return RunWindow(self._holds(value), value.stops)

    def _holds(self, value: _Value) -> bool:
        return (
            value.ends is not None and self._mono() < value.ends[0] and self._wall() < value.ends[1]
        )


class RunUntil:
    """三格合起來。"""

    def __init__(self, *, mono: Callable[[], float], wall: Callable[[], float]) -> None:
        # 租約（LeaseBook）、Touka 的消息（HelperService）、Touka 資料夾的權限（FolderWatch）
        self.lease = RunCell(mono, wall)
        self.contact = RunCell(mono, wall)
        self.folder = RunCell(mono, wall)

    def look(self) -> RunWindow:
        """三格都還沒到才能跑；次數加起來。"""
        seen = [cell.look() for cell in (self.lease, self.contact, self.folder)]
        return RunWindow(all(one.allowed for one in seen), sum(one.stops for one in seen))
