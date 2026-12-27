"""「可以跑到什麼時候」與「哪些籠子可以跑」（ADR-0353 PR 4c-1、4c-2、4d）。

靈魂的程式要租約開著、Touka 的消息夠新、Touka 資料夾的權限沒問題，全部都好才能跑。每一邊各寫自己的
一格；要用的人只讀這裡，不去問它們（會拿它們的鎖）。哪一邊卡住了，時間到照樣算不能跑。任何一格停下來
都敲 ``changed``，停止的那條執行緒馬上醒。

- 每個來源一格：共用一個值的話，後寫的會蓋掉別人的暫停。讀的時候每一格都要還沒到。
- 一格是一次整個換掉的值，讀的不用鎖。兩種時鐘都要還沒到：電腦睡著的時間算進去，往回調牆上
  時鐘也不會變長。
- 籠子那一格是「可以跑的籠子 → 號碼」：收回過、又好了的會換一個號碼。
- 停過幾次：很短的暫停，每秒看一次的人會錯過，看次數就知道。過期之後才續上的也算停過。
- 正在跑的另有自己的期限與次數：Touka 說讀不到一下、電腦睡著，新的不收，正在跑的先不停。睡著時程式
  也停著沒有在跑，所以「沒有消息時最多跑多久」只算醒著的時間。租約不這樣：到期就是到期。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

# 讀不到一下的時候，正在跑的最多再這麼久（醒著的時間）
HOLD_SECONDS: Final = 120.0


@dataclass(frozen=True)
class RunWindow:
    """某一刻看到的。前後兩次的次數不一樣，中間就停過。

    ``allowed``、``stops`` 給還沒開始的，很短的暫停也算；``going``、``cuts`` 給正在跑的。
    """

    allowed: bool
    stops: int
    going: bool
    cuts: int


@dataclass(frozen=True)
class _Value:
    # 新的：（單調時鐘、牆上時鐘）的截止時間；停著是 None
    ends: tuple[float, float] | None = None
    # 正在跑的：醒著的時鐘的截止時間；停著是 None
    last: float | None = None
    stops: int = 0
    cuts: int = 0


class RunCell:
    """一個來源的那一格；一開始是停著的。只有那個來源自己寫。"""

    def __init__(
        self,
        mono: Callable[[], float],
        wall: Callable[[], float],
        wake: Callable[[], None] = lambda: None,
        awake: Callable[[], float | None] | None = None,
    ) -> None:
        """``awake`` 是醒著的時鐘，讀不到回 None；沒有給的話，正在跑的和新的看同一個期限。"""
        self._mono = mono
        self._wall = wall
        self._wake = wake
        self._awake = awake
        # 同一個來源可能有兩個執行緒在寫；讀的不拿
        self._lock = threading.Lock()
        self._value = _Value()

    def allow_for(self, seconds: float) -> None:
        """從現在起還可以這麼久。"""
        with self._lock:
            old, now = self._value, self._time_awake()
            if now is None:
                self._stop()
                return
            # 兩個期限各自看過了沒
            stops = old.stops + (old.ends is not None and not self._holds(old))
            cuts = old.cuts + (old.last is not None and not self._goes(old))
            ends = (self._mono() + seconds, self._wall() + seconds)
            self._value = _Value(ends, now + seconds, stops, cuts)

    def hold(self) -> None:
        """讀不到一下：新的現在起不收，正在跑的最多再兩分鐘。一直叫不會變長，停著的照樣停著。"""
        with self._lock:
            old, now = self._value, self._time_awake()
            if old.last is None:
                return
            if now is None:
                self._stop()
                return
            stops = old.stops + (old.ends is not None)
            self._value = _Value(None, min(old.last, now + HOLD_SECONDS), stops, old.cuts)

    def stop(self) -> None:
        """現在起不行，正在跑的也是，直到下一次 ``allow_for``。"""
        with self._lock:
            self._stop()

    def _stop(self) -> None:
        """拿著鎖呼叫。``hold`` 之後新的早就不收了，正在跑的還開著：一樣要停。"""
        old = self._value
        if old.last is not None:
            self._value = _Value(None, None, old.stops + 1, old.cuts + 1)
            self._wake()

    def look(self) -> RunWindow:
        """現在這一格的樣子。"""
        value = self._value
        return RunWindow(self._holds(value), value.stops, self._goes(value), value.cuts)

    def _time_awake(self) -> float | None:
        return self._mono() if self._awake is None else self._awake()

    def _goes(self, value: _Value) -> bool:
        if self._awake is None:
            return self._holds(value)
        now = self._awake()
        return value.last is not None and now is not None and now < value.last

    def _holds(self, value: _Value) -> bool:
        return (
            value.ends is not None and self._mono() < value.ends[0] and self._wall() < value.ends[1]
        )


class RunCages:
    """開放名單那一格：現在可以跑的籠子。讀的不拿鎖。"""

    def __init__(self, wake: Callable[[], None]) -> None:
        self._wake = wake
        self._lock = threading.Lock()
        self._numbers: Mapping[str, int] = {}
        # 正在收回的：名單還沒改好之前，別人重算也不會又拿到號碼
        self._leaving: frozenset[str] = frozenset()
        self._last = 0

    def number(self, cage: str) -> int | None:
        """這個籠子現在的號碼；不能跑是 None。前後兩次不同，中間就停過。"""
        return self._numbers.get(cage)

    def withdraw(self, cages: Iterable[str]) -> None:
        """要收回了：等名單的鎖之前就叫，別人正在存檔也馬上停。做完（或做不成）再 ``refresh``。"""
        with self._lock:
            self._leaving |= frozenset(cages)
            self._put({n: v for n, v in self._numbers.items() if n not in self._leaving})

    def refresh(self, ready: Callable[[], Iterable[str]], done: Iterable[str] = ()) -> None:
        """照名單重算。``ready`` 在這裡的鎖裡才讀名單：先讀好的話，蓋得掉中間的收回。"""
        with self._lock:
            self._leaving -= frozenset(done)
            numbers = {}
            for cage in ready():
                if cage not in self._leaving:
                    self._last += 1
                    numbers[cage] = self._numbers.get(cage, self._last)
            self._put(numbers)

    def _put(self, numbers: Mapping[str, int]) -> None:
        gone = self._numbers.keys() - numbers.keys()
        self._numbers = numbers
        if gone:
            self._wake()


class RunUntil:
    """每一格合起來。"""

    def __init__(
        self,
        *,
        mono: Callable[[], float],
        wall: Callable[[], float],
        awake: Callable[[], float | None] | None = None,
    ) -> None:
        # 有一格停下來了；只有停止的那條執行緒會清掉它
        self.changed = threading.Event()
        # 租約（LeaseBook）、Touka 的消息（HelperService）、Touka 資料夾的權限（FolderWatch）
        self.lease = RunCell(mono, wall, self.changed.set)
        self.contact = RunCell(mono, wall, self.changed.set, awake or mono)
        self.folder = RunCell(mono, wall, self.changed.set, awake or mono)
        self.cages = RunCages(self.changed.set)

    def look(self) -> RunWindow:
        """每一格都還沒到才能跑；次數加起來。"""
        seen = [cell.look() for cell in (self.lease, self.contact, self.folder)]
        return RunWindow(
            all(one.allowed for one in seen),
            sum(one.stops for one in seen),
            all(one.going for one in seen),
            sum(one.cuts for one in seen),
        )
