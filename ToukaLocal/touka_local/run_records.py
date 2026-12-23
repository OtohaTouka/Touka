"""跑程式之前先寫下來的兩份紀錄（ADR-0353 PR 4c-2）。

- **還沒收乾淨的籠子**（``cage_runs.json``）：跑之前寫，確定一個程式都不剩才拿掉。小幫手當掉再開，
  就知道要去找哪些；還在裡面的籠子不刪身分、位置也不能重新開放。
- **跑過什麼**（``runs`` 資料夾，一個租約一個檔）：一行一筆。寫不進去就不跑；用過的一次性號碼也
  從這裡讀。
"""

from __future__ import annotations

import json
import logging
import threading
from typing import TYPE_CHECKING, Any, Final

from touka_local.cage_folder import is_cage_name
from touka_local.errors import Refused
from touka_local.fsops import (
    append_line,
    durable_write_text,
    keep_newest,
    read_durable_text,
    whole_lines,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from pathlib import Path

logger = logging.getLogger(__name__)

CAGE_RUNS_FILE: Final = "cage_runs.json"
RUNS_FOLDER: Final = "runs"
_FORMAT: Final = 1
# 每小時 120 件、7 天、每件 16 KiB
MAX_LOG_BYTES: Final = 320 * 1024 * 1024
# 這個租約的之外，再留上一個的
_KEPT_LOGS: Final = 1
_START: Final = "start"
_END: Final = "end"
WHY_RESTARTED: Final = "restarted"


class CageRuns:
    """還沒收乾淨的籠子，與 WinSta0 那一條是不是我們加的。讀的不拿鎖。"""

    def __init__(self, file: Path, known: Callable[[], Iterable[str]]) -> None:
        """``known``：名單上全部的籠子；這份讀不懂時，當成每一個都可能還有。"""
        self._file = file
        # 拿著寫檔；讀的是一次換掉的值
        self._lock = threading.Lock()
        self._unsaved = False
        self.station, self.unsettled = self._read(known)

    def _read(self, known: Callable[[], Iterable[str]]) -> tuple[bool, frozenset[str]]:
        try:
            data = json.loads(read_durable_text(self._file))
        except FileNotFoundError:
            return False, frozenset()
        except (OSError, ValueError, RecursionError):
            data = None
        if (
            isinstance(data, dict)
            and set(data) == {"v", "station", "cages"}
            and data["v"] == _FORMAT
            and isinstance(data["station"], bool)
            and isinstance(data["cages"], list)
            and all(is_cage_name(name) for name in data["cages"])
        ):
            return data["station"], frozenset(data["cages"])
        logger.warning("the list of cages to check is unreadable; checking every cage")
        self._unsaved = True
        # 收尾時只拿掉一模一樣的那一條；當成不是的話，會一直留到登出
        return True, frozenset(known())

    def add(self, cage: str) -> None:
        """要在這個籠子裡跑了。寫不進去丟 ``OSError``，就不能跑。"""
        with self._lock:
            self._save(self.station, self.unsettled | {cage})

    def settle(self, cages: Iterable[str]) -> None:
        """這些籠子一個程式都不剩。存不進去也算數，之後再存：重開時只是多找一輪。"""
        with self._lock:
            self._save_anyway(self.station, self.unsettled - frozenset(cages))

    def note_station(self, *, added: bool) -> None:
        """WinSta0 那一條：加之前記、拿掉之後清。加之前寫不進去丟 ``OSError``。"""
        with self._lock:
            if added:
                self._save(added, self.unsettled)
            else:
                self._save_anyway(added, self.unsettled)

    def save_again(self) -> None:
        """上次沒存進去的再存一次。"""
        with self._lock:
            if self._unsaved:
                self._save_anyway(self.station, self.unsettled)

    def _save(self, station: bool, unsettled: frozenset[str]) -> None:  # noqa: FBT001
        data = {"v": _FORMAT, "station": station, "cages": sorted(unsettled)}
        durable_write_text(self._file, json.dumps(data))
        self.station, self.unsettled, self._unsaved = station, unsettled, False

    def _save_anyway(self, station: bool, unsettled: frozenset[str]) -> None:  # noqa: FBT001
        self.station, self.unsettled, self._unsaved = station, unsettled, True
        try:
            self._save(station, unsettled)
        except OSError:
            logger.warning("the list of cages to check could not be saved; trying again later")


class RunLog:
    """這個租約跑過什麼。換了租約就換一份檔。"""

    def __init__(self, folder: Path, *, wall: Callable[[], float]) -> None:
        self._folder = folder
        self._wall = wall
        self._lock = threading.Lock()
        self._lease = ""
        self._numbers: set[str] = set()
        # 還沒寫結束的執行 → 它的租約：換了新租約，舊的還是寫回自己那一份
        self._open: dict[str, str] = {}
        # 還沒寫進去的結束（籠子塞得滿磁碟）：之後再寫，不然重開時會說成「小幫手重開」
        self._late: list[tuple[str, dict[str, Any]]] = []
        self._size = 0
        self._broken = False

    def start(self, lease: str, number: str, run: str, details: Mapping[str, Any]) -> None:
        """要開始跑了：號碼沒用過、寫進去了才回來。寫不進去丟 ``OSError``。"""
        with self._lock:
            if lease != self._lease:
                self._read(lease)
            if self._broken:
                raise Refused("run_log_broken")
            if number in self._numbers:
                raise Refused("run_repeated")
            if self._size >= MAX_LOG_BYTES:
                raise Refused("run_log_full")
            self._numbers.add(number)
            self._write(lease, {"is": _START, "run": run, "number": number, **details})
            self._open[run] = lease

    def end(self, run: str, *, code: int | None, why: str) -> None:
        """跑完了。程式已經停了，所以寫不進去就之後再寫。"""
        with self._lock:
            lease = self._open.pop(run, None)
            if lease is not None:
                self._end(lease, run, code, why)

    def save_again(self) -> None:
        """上次沒寫進去的結束再寫一次。"""
        with self._lock:
            self._write_late()

    def _end(self, lease: str, run: str, code: int | None, why: str) -> None:
        row = {"is": _END, "run": run, "code": code, "why": why, "at": self._wall()}
        self._late.append((lease, row))
        self._write_late()

    def _write_late(self) -> None:
        """每一筆都試：一個租約的檔被占住，不擋別的。"""
        left, self._late = self._late, []
        for lease, row in left:
            try:
                self._write(lease, row)
            except OSError:
                logger.warning("the end of a run could not be written down; trying again later")
                self._late.append((lease, row))

    def _write(self, lease: str, row: dict[str, Any]) -> None:
        line = json.dumps({"at": self._wall(), **row}, ensure_ascii=True).encode("ascii")
        append_line(self._file(lease), line)
        self._size += len(line) + 1

    def _file(self, lease: str) -> Path:
        return self._folder / f"{lease}.jsonl"

    def _read(self, lease: str) -> None:
        """第一次用這個租約：讀用過的號碼，沒有結束的補一筆。讀不懂就不能跑，要重新開租約。"""
        self._lease, self._numbers = lease, set()
        self._size, self._broken = 0, True
        cut_short: set[str] = set()
        try:
            for line in whole_lines(self._file(lease)):
                row = json.loads(line)
                self._size += len(line) + 1
                if row["is"] == _START:
                    self._numbers.add(row["number"])
                    cut_short.add(row["run"])
                else:
                    cut_short.discard(row["run"])
        except OSError:
            # 可能只是別的程式占著一下：這件不跑，下一件再讀
            self._lease = ""
            raise
        except (ValueError, TypeError, KeyError, RecursionError):
            logger.warning("the log of this lease is unreadable; nothing runs until a new lease")
            return
        self._broken = False
        cut_short -= self._open.keys() | {row["run"] for _lease, row in self._late}
        for run in sorted(cut_short):
            self._end(lease, run, None, WHY_RESTARTED)
        keep_newest(self._folder, _KEPT_LOGS, besides=self._file(lease))
