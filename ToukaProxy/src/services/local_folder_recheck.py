"""靈魂能用的電腦資料夾變少之後馬上再看一次（ADR-0378）：收回還沒動手的、停掉沒有依據的程式.

查不到的不動手：資料庫忙一下，不能把使用者跑了三天的程式停掉。由背景再看，直到查得到或程式結束。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from functools import lru_cache
from itertools import chain, repeat
from typing import TYPE_CHECKING, Final

from src.services.local_bridge import get_local_bridge
from src.services.local_bridge_pairing import get_local_pairing_store
from src.services.local_execution import shown_name
from src.services.local_folder_access import Seen, open_folders
from src.services.local_folder_souls import folder_key, get_local_folder_souls
from src.services.local_runs import FolderGone, get_local_runs
from src.utils.task_utils import spawn_logged

if TYPE_CHECKING:
    from collections.abc import Iterable

    from src.models.project_local_folders import ProjectFolders
    from src.services.local_runs import LocalRun

logger = logging.getLogger(__name__)

# 查不到時隔多久再看；用完了照最後一個
LOOK_AGAIN_SECONDS: Final = (*repeat(3.0, 10), 60.0)


@dataclass(frozen=True)
class Taken:
    """剛從 ``person`` 的哪個資料夾拿掉了什麼；``name`` 是記得的開放名稱.

    ``souls`` 是從名單拿掉的靈魂；``None`` 是專案不再用它，名單上還有它的靈魂照樣能用。
    ``key`` 是 ``None``：這些靈魂哪一個資料夾都不能用了。
    """

    person: str
    key: str | None
    name: str
    souls: frozenset[str] | None = None


@dataclass(frozen=True)
class Left:
    """還有幾個程式沒確認停下來；``unseen``：看不到小幫手在跑什麼，可能還有 Touka 不認得的."""

    still_stopping: int = 0
    unseen: bool = False


@dataclass(frozen=True)
class _Look:
    stopping: list[LocalRun]
    unseen: bool = False
    unclear: bool = False


def taken_from_project(before: ProjectFolders | None, after: ProjectFolders | None) -> list[Taken]:
    """專案少了哪幾個電腦上的資料夾；刪掉、改回 Touka 裡的 ``after`` 是 ``None``."""
    if before is None:
        return []
    kept = {one.key for one in after.folders} if after is not None else set()
    return [
        Taken(before.person, one.key, one.name) for one in before.folders if one.key not in kept
    ]


def _gone(one: Taken, names: dict[str, str], keep: frozenset[str]) -> FolderGone:
    """小幫手回報裡的哪些算；開放名稱改過時，回報裡的是現在的名稱，舊的可能已經是別的資料夾."""
    others = {name.casefold() for key, name in names.items() if key != one.key}
    folders = frozenset({one.name.casefold(), names.get(one.key, one.name).casefold()}) - others
    souls = keep if one.souls is None else one.souls
    shown = frozenset(shown_name(soul, "-") for soul in souls)
    return FolderGone(folders if one.key else None, shown, others=one.souls is None)


class FolderRecheck:
    """全行程一份。看、收回、開始停都是同步的，中間沒有別的插進來."""

    def __init__(self) -> None:
        self._later: asyncio.Task[None] | None = None
        self._waiting: frozenset[Taken] = frozenset()  # 名單剛好讀不到，還不知道要停誰的

    def look(self, taken: Iterable[Taken] = ()) -> _Look:
        """現在看一次；查不到的由背景再看。新的一次從頭算，不等背景睡完一分鐘."""
        pairing = get_local_pairing_store().current()
        new = {one for one in taken if pairing is not None and one.person == pairing.human_id}
        self._waiting |= new
        found = self._look()
        if self._later is not None:
            self._later.cancel()
            self._later = None
        if found.unclear:
            self._later = spawn_logged(self._keep_looking(), name="local-folder-recheck")
        return found if new else _Look([])  # 沒拿掉什麼（只是改名、別人的）：還在停的和這次無關

    async def _keep_looking(self) -> None:
        for seconds in chain(LOOK_AGAIN_SECONDS, repeat(LOOK_AGAIN_SECONDS[-1])):
            await asyncio.sleep(seconds)
            if not self._look().unclear:
                return

    def _look(self) -> _Look:
        try:
            return self._look_now()
        except Exception:  # 已經改好、存好了：不能說成沒有改
            logger.exception("Could not look again at the local folders")
            return _Look([], unseen=True, unclear=True)

    def _look_now(self) -> _Look:
        pairing = get_local_pairing_store().current()
        if pairing is None or pairing.human_id is None:
            self._waiting = frozenset()
            return _Look([])
        bridge, seen, person = get_local_bridge(), Seen(), pairing.human_id
        unsure = bridge.withdraw_refused(seen)
        # 等的時候換過配對：不能停到現在這個人的
        taken = {one for one in self._waiting if one.person == person}
        picked = get_local_folder_souls().picked(person)
        # 名單讀不到就不知道誰還能用：現在算會停掉名單上本來就可以的
        waiting = {one for one in taken if one.souls is None and picked is None}
        opened = open_folders() or []
        names = {folder_key(one.path): one.name for one in opened}
        keep = {one.key: frozenset(one.souls) for one in picked or []}
        gone = [_gone(one, names, keep.get(one.key, frozenset())) for one in taken - waiting]
        stopping, unclear = get_local_runs().stop_refused(person, pairing.generation, gone, seen)
        unclear = unclear or unsure or bool(waiting)
        self._waiting = frozenset(waiting)
        only_files = {folder_key(one.path) for one in opened if not one.executable}
        blind = bridge.run_list().running is None and any(
            one.key not in only_files for one in taken
        )
        return _Look(stopping, blind or bool(waiting), unclear)


@lru_cache(maxsize=1)
def get_folder_recheck() -> FolderRecheck:
    """全行程共用的一份."""
    return FolderRecheck()


async def look_again(taken: Iterable[Taken] = ()) -> Left:
    """馬上再看一次，等要停的停下來（有時限）；畫面要說的在回傳裡."""
    found = get_folder_recheck().look(taken)
    return Left(await get_local_runs().still_stopping(found.stopping), found.unseen)


def look_again_soon(taken: Iterable[Taken] = ()) -> None:
    """同上，不等停下來：呼叫的地方沒有畫面可以說."""
    if get_folder_recheck().look(taken).unseen:
        logger.warning("Programs Touka does not know about may still run in a folder taken away")
