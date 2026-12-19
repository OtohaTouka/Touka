"""籠子的程式是不是都沒了（ADR-0353 PR 4c-2）。

Job 收得住它開的每一個程式，但請 Windows 的服務代開的不在裡面。所以每次停止、每次跑完都再找一輪：

- 看得到是哪個籠子的，不在還活著的 Job 裡就結束。只查資料，不改任何程序的權限。
- 乾不乾淨看 Windows 替那個籠子留的具名物件資料夾：只要還有一個這個身分的權杖活著就在。程式把自己
  鎖到誰都打不開也藏不掉；反過來，鎖定畫面、UAC 這些本來就打不開的程式不會讓人誤會。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Final, NamedTuple, Protocol

from touka_local.cage_folder import cage_sid

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

logger = logging.getLogger(__name__)

# 畫面上最多列幾個結束不掉的
_MAX_NAMED: Final = 5


class Seen(NamedTuple):
    """一個程序：編號、建立時間（編號會重複用）、名稱。"""

    pid: int
    started: int
    name: str


class SweepApi(Protocol):
    """要用到的系統呼叫。"""

    def processes(self) -> list[Seen]:
        """現在的每一個程序；列不出來丟 ``OSError``。"""

    def container_of(self, seen: Seen) -> str | None:
        """是哪個籠子的；不是籠子是空的，看不到是 None。"""

    def end(self, seen: Seen) -> None:
        """結束這個程序。"""

    def trace(self, container: str) -> bool | None:
        """還有沒有這個籠子的權杖活著；看不出來是 None。"""


class Swept(NamedTuple):
    """找過一輪：還不乾淨的籠子 → 看得到卻還在的程式（名稱與編號，給人看）。"""

    still: dict[str, tuple[str, ...]]


def belongs_to(sid: str, container: str) -> bool:
    """同一個籠子，或它自己再開的子籠子；逐段比，不比字串的開頭。"""
    parts = container.split("-")
    return sid.split("-")[: len(parts)] == parts


def sweep(api: SweepApi, cages: Iterable[str], members: Callable[[], frozenset[int]]) -> Swept:
    """找一輪、結束找到的。``members`` 是還活著的 Job 裡的程序編號。"""
    wanted = {name: cage_sid(name) for name in cages}
    if not wanted:
        return Swept({})
    # 先列程序再問 Job：中間才開的不在清單上
    everyone, busy = api.processes(), members()
    found: dict[str, list[Seen]] = {}
    for seen in everyone:
        if seen.pid in busy:
            continue
        sid = api.container_of(seen) or ""
        cage = next((name for name, mine in wanted.items() if belongs_to(sid, mine)), "")
        if cage:
            found.setdefault(cage, []).append(seen)
            try:
                api.end(seen)
            except OSError:
                logger.warning("a program of a cage could not be ended")
    still = {}
    for name, container in wanted.items():
        # 看不出來的，照還在算。這一輪找到過的也是：結束了沒、列完之後又開了沒，再找一輪才知道
        if name in found or api.trace(container) is not False:
            left = [seen for seen in found.get(name, ()) if api.container_of(seen)]
            still[name] = tuple(f"{seen.name}（{seen.pid}）" for seen in left[:_MAX_NAMED])
    return Swept(still)
