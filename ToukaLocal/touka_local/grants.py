"""開放名單（ADR-0312）：使用者在這台電腦上開放了哪些資料夾，每次使用都重新核對。

ADR-0353 PR 3b 起多一種「可以跑程式」：只能在小幫手的視窗開放（主視窗，或 ADR-0384 的同意視窗），
檔案工具只能看（``find``、``usable`` 要說 ``look`` 才找得到，決定 6 的修訂），Touka 與主視窗收回時
整筆拿掉，並記成曾經可以跑程式。
4b 起每一個配一個籠子，籠子的紀錄和名單在同一個檔、一次寫完；開放與收回的順序在 ``cages.py``。
ADR-0383 起每一個另外記能不能上網；打開只有 ``widen`` 與 ``cages.py`` 的 ``open_executable``。
"""

from __future__ import annotations

import contextlib
import json
import ntpath
import threading
import time
from dataclasses import dataclass, replace
from pathlib import PureWindowsPath
from typing import TYPE_CHECKING, Any, Final

from touka_local.cages import CLOSING, MAKING, READY, SPENT, cage_entry, parse_cage
from touka_local.errors import Refused
from touka_local.exec_records import RecordsUnreadable
from touka_local.executable_scan import scan_folder
from touka_local.fsops import durable_replace_text, read_durable_text, set_aside
from touka_local.paths import (
    anchor_of,
    check_segment_syntax,
    is_plain_absolute,
    is_same_or_inside,
    is_too_long,
    join,
    normalize_folder,
    parts_of,
    related,
    same_path,
)
from touka_local.revoke import CHANGE_NO_NETWORK, CHANGE_REMOVE, REVOKE_CHANGES
from touka_local.rules import GIT_FOLDER, is_auto_run_folder, is_protected_name
from touka_local.run_until import RunCages

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
    from pathlib import Path

    from touka_local.cages import Cage
    from touka_local.exec_records import ExecRecords
    from touka_local.executable_scan import ScanResult
    from touka_local.fsops import Fs

# 系統資料夾的名稱（不分大小寫）；開放請求判斷「已經開放」時也用這一份（ADR-0330 2b）
SYSTEM_FOLDER_NAMES: Final = frozenset({"$recycle.bin", "system volume information", "appdata"})
_ONEDRIVE_PREFIX: Final = "onedrive"
_DRIVE_FIXED: Final = "fixed"
# 走訪完到人按確認，最多隔這麼久；超過就要重走（ADR-0353 PR 3b）
SCAN_VALID_SECONDS: Final = 600.0
# 新建的資料夾，路徑至少留這麼多字給裡面的檔案
ROOM_FOR_FILES: Final = 60
_BASE_FIELDS: Final = frozenset({"name", "path", "writable"})
_OLD_EXEC_FIELDS: Final = frozenset({*_BASE_FIELDS, "executable"})
_EXEC_FIELDS: Final = frozenset({*_OLD_EXEC_FIELDS, "network"})
# 0.18.0 以前沒有版本號
_FORMAT: Final = 2
# 名單檔的問題：讀不懂（當成空的，原檔改名留著），或現在讀不到（這次執行都不准改名單）
LIST_BROKEN: Final = "list_broken"
LIST_UNREADABLE: Final = "list_unreadable"
_READ_TRIES: Final = 3
_RETRY_SECONDS: Final = 0.2


@dataclass(frozen=True)
class Environment:
    """這台電腦上不能開放的位置。"""

    user_profile: str
    windows_dir: str
    program_files: tuple[str, ...]
    program_data: str
    app_data: str
    local_app_data: str
    helper_dir: str
    code_paths: tuple[str, ...]
    touka_folder: str


@dataclass(frozen=True)
class Grant:
    """一個開放的資料夾。代理人只看得到 ``name``。"""

    name: str
    path: str
    writable: bool
    # 可以跑程式（ADR-0353 PR 3b）：一定可以改；只能由人在小幫手的視窗開，收回就整筆拿掉
    executable: bool = False
    # 裡面的程式能不能上網（ADR-0383）：只有可以跑程式的才有意義，別的一律是 False
    network: bool = False


@dataclass(frozen=True)
class Seen:
    """視窗畫出來那一刻，名單上這個位置是什麼樣子（ADR-0384）；套用時要還是一樣。"""

    grant: Grant | None
    # 現在用的籠子
    cage: str | None
    # 被要求縮小過幾次：本來就是那樣、什麼都沒改的也算，之後不能再照視窗變寬
    shrinks: int


@dataclass(frozen=True)
class _List:
    """名單、籠子與改過幾次：一次整個換掉，讀的不拿鎖（別人在存檔時，停止與畫面不能等）。"""

    grants: list[Grant]
    cages: list[Cage]
    # 這次啟動以來改過幾次；回報給 Touka 時用來判斷新舊（ADR-0330）
    revision: int = 0


@dataclass(frozen=True)
class _Mounts:
    """Touka 回報的掛載來源：換成本機路徑的，與給人看的（換不成的照原樣）。"""

    roots: tuple[str, ...]
    places: tuple[str, ...]


def resolve_mount_root(value: str, touka_folder: str, user_profile: str) -> str | None:
    """把 Touka 回報的掛載來源換成主機路徑；相對路徑以 Touka 資料夾為準，``~`` 是使用者資料夾。"""
    text = value.strip()
    if not text:
        return None
    if text == "~" or text.startswith(("~/", "~\\")):
        return ntpath.normpath(ntpath.join(user_profile, text[1:].lstrip("/\\")))
    pure = PureWindowsPath(text)
    if pure.anchor:
        return ntpath.normpath(text) if is_plain_absolute(text) else None
    return ntpath.normpath(ntpath.join(touka_folder, text))


def _read(file: Path) -> tuple[str | None, str | None]:
    """（內容, 問題）；沒有這個檔是 (None, None)。防毒會短暫占住檔案：等一下再試，不拿空的去蓋。"""
    for attempt in range(_READ_TRIES):
        try:
            return read_durable_text(file), None
        except FileNotFoundError:
            return None, None
        except ValueError:
            return None, LIST_BROKEN
        except OSError:
            if attempt + 1 < _READ_TRIES:
                time.sleep(_RETRY_SECONDS)
    return None, LIST_UNREADABLE


def _parse(text: str) -> tuple[list[Grant], list[Cage], bool] | None:
    """名單、籠子的紀錄，與是不是舊格式（沒有版本號，也沒有能不能上網）；任何一筆不對就整份當讀不懂。"""
    try:
        payload = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("grants"), list):
        return None
    kept, version = payload.get("cages", []), payload.get("v")
    old = "v" not in payload
    if not isinstance(kept, list) or not (old or (type(version) is int and version == _FORMAT)):
        return None
    grants = [g for entry in payload["grants"] if (g := _parse_entry(entry, old=old)) is not None]
    cages = [cage for entry in kept if (cage := parse_cage(entry)) is not None]
    complete = (len(grants), len(cages)) == (len(payload["grants"]), len(kept))
    return (grants, cages, old) if complete else None


def _parse_entry(entry: object, *, old: bool) -> Grant | None:
    exec_fields = _OLD_EXEC_FIELDS if old else _EXEC_FIELDS
    if not isinstance(entry, dict) or set(entry) not in (_BASE_FIELDS, exec_fields):
        return None
    name, path, writable = entry["name"], entry["path"], entry["writable"]
    if not (isinstance(name, str) and isinstance(path, str) and isinstance(writable, bool)):
        return None
    # 第四欄只在可以跑程式時才寫，一定是 true，而且一定可以改；其他寫法整份當讀不懂
    executable = "executable" in entry
    if executable and (entry["executable"] is not True or not writable):
        return None
    # 那時的程式都能上網；新的一定要寫清楚
    network = entry.get("network", True) if executable else False
    if not isinstance(network, bool):
        return None
    try:
        check_segment_syntax(name)
    except Refused:
        return None
    return Grant(name=name, path=path, writable=writable, executable=executable, network=network)


def _entry(grant: Grant) -> dict[str, object]:
    """存檔的一筆：不能跑程式的和 3a 以前完全一樣，降回舊版只影響有可以跑程式的名單。"""
    entry: dict[str, object] = {"name": grant.name, "path": grant.path, "writable": grant.writable}
    if grant.executable:
        entry |= {"executable": True, "network": grant.network}
    return entry


def _closed_paths(grants: list[Grant]) -> list[str]:
    """名單上可以跑程式、不能上網的。"""
    return [grant.path for grant in grants if grant.executable and not grant.network]


def _must_be_gone(records: ExecRecords, path: str) -> None:
    """「關掉上網」的記號真的沒有了；看不出來也算還在。"""
    if records.network_closed(path) is not False:
        raise Refused("io_error")


class GrantBook:
    """開放名單。檔案壞掉就當作什麼都沒開放。"""

    def __init__(
        self,
        file: Path,
        *,
        fs: Fs,
        env: Environment,
        drive_type: Callable[[str], str],
        # 走訪結果的時間會存進基準，用真實時間；倒退時結果算過期（往安全的方向）。
        # 小幫手載入不到 time_utils，同 operations.py 的 wall_clock（ADR-0312）
        clock: Callable[[], float] = time.time,  # noqa: TID251
        exec_locations: Callable[[str, Sequence[str]], None] | None = None,
        exec_records: ExecRecords | None = None,
        cage_ready: Callable[[Cage], bool] = lambda _cage: False,
        # 還沒收乾淨的籠子（run_records.CageRuns），與「哪些籠子可以跑」那一格
        unsettled: Callable[[], frozenset[str]] = frozenset,
        running: RunCages | None = None,
    ) -> None:
        self._file = file
        self._fs = fs
        self._env = env
        self._drive_type = drive_type
        self._clock = clock
        # 可以跑程式的位置規則（exec_locations.py）與紀錄；任一個沒有就不能開放成可以跑程式
        self._exec_locations = exec_locations
        self._exec_records = exec_records
        # 改名單的拿著（含存檔）；讀的不拿
        self._lock = threading.RLock()
        # 收到 Touka 回報的掛載位置之前是 None：不知道哪裡會被容器碰到，不能開放成可以跑程式
        self._mounts: _Mounts | None = None
        self._cage_ready = cage_ready
        self._unsettled = unsettled
        self._running = running or RunCages(lambda: None)
        self._list = _List([], [])
        # 名單檔的問題（畫面說一次），與上次開放到一半就結束的資料夾
        self.load_problem: str | None = None
        self.interrupted: tuple[str, ...] = ()
        # 名單有一次沒存進去；「關掉上網」的記號還沒跟上（要補的、要刪的）
        self._list_unsaved = False
        self._marks_behind = False
        self._taken_out: list[str] = []
        # 沒開放成、原本就有記號的：名單上沒有它，記號也要在
        self._put_back: list[str] = []
        # Touka 要求縮小過的位置，每一次一筆
        self._shrunk: list[str] = []
        # 名單檔裡已經寫著不能上網的
        self._closed_on_disk: list[str] = []
        self._load()

    @property
    def unsaved(self) -> bool:
        """有沒存進去的：``CageKeeper.tick`` 會再存。"""
        return self._list_unsaved or self._marks_behind

    @property
    def _grants(self) -> list[Grant]:
        return self._list.grants

    @property
    def _cages(self) -> list[Cage]:
        return self._list.cages

    def _load(self) -> None:
        text, self.load_problem = _read(self._file)
        parsed = None if text is None else _parse(text)
        if text is not None and parsed is None:
            self.load_problem = LIST_BROKEN
        if self.load_problem == LIST_BROKEN:
            with contextlib.suppress(OSError):
                set_aside(self._file)
        if parsed is None:
            return
        saved, cages, old = parsed
        grants = [replace(g, network=g.network and not self._closed(g.path)) for g in saved]
        self.interrupted = tuple(cage.path for cage in cages if cage.state == MAKING)
        listed = [grant.path for grant in grants if grant.executable]
        loaded = []
        for cage in cages:
            state = cage.state
            if state == MAKING:
                state = SPENT
            elif state == READY and not any(same_path(cage.path, path) for path in listed):
                state = CLOSING
            loaded.append(replace(cage, state=state))
        self._list = _List(grants, loaded)
        self._closed_on_disk = _closed_paths(saved)
        self._list_unsaved = old or grants != saved
        self.save_again()

    def _closed(self, path: str) -> bool:
        """有「關掉上網」的記號（ADR-0383）：名單沒存進去、壞掉、換回舊的，都還是關著。

        看不出來、還沒補回去的也算關著。
        """
        if any(same_path(path, waiting) for waiting in self._put_back):
            return True
        records = self._exec_records
        return records is not None and records.network_closed(path) is not False

    def _stays_closed(self, path: str) -> bool:
        """關掉的這一筆，重開後還是關著：名單檔裡寫著，或真的看得到記號（看不出來的不算）。"""
        if any(same_path(closed, path) for closed in self._closed_on_disk):
            return True
        return self._exec_records is not None and self._exec_records.network_closed(path) is True

    def _settle_marks(self) -> None:
        """該關著的都要有記號；拿掉了、名單也存好了的不留記號。做不成的 ``tick`` 再試。"""
        records = self._exec_records
        if records is None:
            return
        programs = [grant for grant in self._grants if grant.executable]
        # 後來開放成了的照名單上的那一筆；拿掉了的是新的一次，記號要刪掉（下面）
        known = [*(grant.path for grant in programs), *self._taken_out]
        self._put_back = [p for p in self._put_back if not any(same_path(p, k) for k in known)]
        behind = False
        for path in [*_closed_paths(programs), *self._put_back]:
            if records.network_closed(path) is not True:
                try:
                    records.close_network(path)
                except OSError:
                    behind = True
        # 又開放了的不管：記號留不留看名單上的那一筆
        gone = [p for p in self._taken_out if not any(same_path(p, g.path) for g in programs)]
        self._taken_out = gone if self._list_unsaved else []
        if not self._list_unsaved:
            for path in gone:
                try:
                    records.open_network(path)
                except OSError:
                    self._taken_out.append(path)
        self._marks_behind = behind or bool(self._taken_out)

    @property
    def revision(self) -> int:
        """名單改過幾次（這次啟動以來）。"""
        return self._list.revision

    def grants(self) -> list[Grant]:
        """名單上的全部，包含暫停的。"""
        return list(self._grants)

    def snapshot(self) -> tuple[int, list[tuple[Grant, bool]]]:
        """修改次數和名單一起取（同一個值），再算每一個現在能不能用（讀磁碟）。"""
        now = self._list
        return now.revision, [(grant, self._is_usable(grant)) for grant in now.grants]

    def usable(self, *, look: bool = False) -> list[Grant]:
        """檔案工具現在可以用的；可以跑程式的資料夾只有在只是看（``look``）的時候才算。"""
        return [g for g in self.grants() if (look or not g.executable) and self._is_usable(g)]

    def paused_names(self) -> list[str]:
        """名單上有、但現在不合規則的。"""
        return [grant.name for grant in self.grants() if not self._is_usable(grant)]

    def find(self, name: str, *, look: bool = False) -> Grant | None:
        """給檔案工具用名稱找開放的資料夾，不分大小寫；不合規則的當作沒有。

        可以跑程式的也當作沒有，除非只是要看（``look``）：會改東西的動作就算忘了檢查，也找不到它。
        """
        key = name.casefold()
        for grant in self.grants():
            if grant.name.casefold() == key:
                usable = (look or not grant.executable) and self._is_usable(grant)
                return grant if usable else None
        return None

    def seen(self, path: str) -> Seen:
        """這個位置現在的樣子。只看記憶體。"""
        # 先數再看名單：中間又縮小的話，套用時就對不上
        shrinks = sum(same_path(path, shrunk) for shrunk in self._shrunk)
        return Seen(self._at(path), self.cage_at(path), shrinks)

    def _check_same(self, asked: Seen | None, path: str) -> None:
        """和確認視窗畫的還一樣；主視窗自己開放的（None）不看。拿著名單的鎖叫。"""
        if asked is not None and self.seen(path) != asked:
            raise Refused("list_changed")

    def check_can_add(self, path: str, *, itself_ok: bool = False) -> str:
        """能不能開放：和 ``add`` 同一套規則，只是不存檔。回傳正規化後的路徑。

        不拿名單的鎖：磁碟慢時輪詢與主視窗不會被卡住，Touka 也就量不到檢查花多久（ADR-0320）。
        ``itself_ok`` 是已經開放的那一筆要就地改，不算重疊。
        """
        normalized = normalize_folder(path)
        self._check_folder(normalized)
        others = [g for g in self._grants if not (itself_ok and same_path(g.path, normalized))]
        self._check_free(normalized, others)
        return normalized

    def check_can_request(self, path: str) -> str:
        """Touka 的開放請求：一般開放的規則，再加上曾經可以跑程式的位置一律不能從這裡開。

        那些位置要在主視窗走訪、看過清單才能開放（ADR-0353 PR 3b）；請求照樣跳視窗，標不能開放。
        """
        normalized = self.check_can_add(path)
        records = self._exec_records
        if records is not None and not records.readable():
            raise Refused("records_unreadable")
        if records is not None and records.needs_scan(normalized):
            raise Refused("once_executable")
        return normalized

    def scan(self, path: str, **options: Any) -> ScanResult:
        """開放前的唯讀走訪；用名單自己的檔案系統與時鐘，確認時才比得出有沒有過期。"""
        return scan_folder(normalize_folder(path), fs=self._fs, clock=self._clock, **options)

    def needs_scan(self, path: str) -> bool:
        """曾經可以跑程式的位置（相同、裡面、上層），或紀錄讀不懂：要先走訪、人看過清單才開放。"""
        return self._exec_records is not None and self._exec_records.needs_scan(path)

    def add(
        self,
        path: str,
        *,
        writable: bool,
        scan: ScanResult | None = None,
        asked: Seen | None = None,
    ) -> Grant:
        """開放一個資料夾（只能看或可以改）。``asked`` 是確認視窗畫的那一刻（ADR-0384）。"""
        with self._lock:
            normalized = self.check_can_add(path)
            self._check_same(asked, normalized)
            grant = Grant(
                name=self._unique_name(PureWindowsPath(normalized).name),
                path=normalized,
                writable=writable,
            )
            self._commit_scanned([*self._grants, grant], normalized, scan)
        return grant

    def _commit_scanned(self, grants: list[Grant], path: str, scan: ScanResult | None) -> None:
        """要走訪的沒有 ``scan`` 就不存；存好之後拿掉走訪範圍蓋得住的紀錄。"""
        scanned = scan is not None and self._scan_matches(scan, path)
        if self.needs_scan(path) and not scanned:
            raise Refused("needs_scan")
        self._commit(grants)
        if self._exec_records is not None and scanned:
            # 拿不掉只是下次再走訪一次，不影響這次開放
            with contextlib.suppress(OSError, RecordsUnreadable):
                self._exec_records.forget_covered(path)

    def widen(self, asked: Seen, scan: ScanResult | None = None) -> Grant:
        """人在確認視窗按了同意：一般的改成可以改，可以跑程式的打開上網（ADR-0384）。

        沒有別的輸入能決定變寬哪一種。名單和視窗畫的不一樣就什麼都不做，也不停程式。
        """
        grant = asked.grant
        # 要讀磁碟的先看，不拿鎖。可以跑程式的不看一般規則：它本身可以是 git clone
        if grant is None or (grant.executable and not self.is_usable(grant)):
            raise Refused("list_changed")
        if not grant.executable:
            self.check_can_add(grant.path, itself_ok=True)

        with self._withdrawing(lambda: [grant] if self.seen(grant.path) == asked else []):
            self._check_same(asked, grant.path)
            wider = replace(grant, writable=True, network=grant.executable)
            grants = [wider if g == grant else g for g in self._grants]
            try:
                if grant.executable:
                    self._commit_online(grant.path, grants, self._cages)
                else:
                    self._commit_scanned(grants, grant.path, scan)
            except OSError as exc:
                raise Refused("io_error") from exc
        return wider

    def _commit_online(self, path: str, grants: list[Grant], cages: list[Cage]) -> None:
        """存一份讓 ``path`` 可以上網的名單。存好之前失敗或當機，重開後都還是關著的。

        「關掉上網」的記號壓過名單檔，所以先拿掉記號才存；拿掉之前，名單檔要已經寫著不能上網，或者
        還沒有這一筆（那時當機，記號會不見，但也沒有開放）。看不出有沒有記號就不動它。名單換到一半、
        記號又補不回去的例外，寫在 ADR-0384 的限制。
        """
        records = self._exec_records
        if self._list_unsaved:
            self._save(self._grants, self._cages)
        # 只看這一次：再看一次剛好讀不到的話，會補上一個本來沒有的記號
        marked = records is not None and records.network_closed(path)
        if marked is None:
            raise Refused("io_error")
        try:
            if records is not None:
                records.open_network(path)
                _must_be_gone(records, path)
            self._commit(grants, cages)
        except (OSError, Refused):
            # 記號補回去；名單檔壞過或換回舊的，名單上不一定有這一筆
            if marked:
                self._put_back.append(path)
            self._settle_marks()
            raise

    def start_reopening(
        self, path: str, asked: Seen | None = None
    ) -> tuple[Grant | None, list[str]]:
        """回傳這個位置原本的那一筆，與要先收回的籠子名稱；本來就能用的不必再開。"""
        if self._caged(path):
            raise Refused("already_executable")
        with self._lock:
            self._check_same(asked, path)
            old = [c.name for c in self._cages if c.state == READY and same_path(c.path, path)]
            if old:
                self._commit_anyway(self._grants, self._closing(path))
            return self._at(path), old

    def begin_executable(self, cage: Cage, scan: ScanResult, before: Grant | None) -> None:
        """記下要建的籠子，佔住這個位置。``scan`` 是人看過的走訪；``before`` 是原本的那一筆。

        呼叫的人剛用 ``check_can_add_executable`` 看過位置規則（要讀磁碟，不拿鎖）。
        """
        if not self._scan_matches(scan, cage.path):
            raise Refused("scan_stale")
        records = self._exec_records
        if records is None:
            raise Refused("exec_unavailable")
        with self._lock:
            # 整理上一個籠子的時候，Touka 那邊可能已經拿掉了
            if self._at(cage.path) != before:
                raise Refused("list_changed")
            self._check_free(cage.path, [g for g in self._grants if g != before])
            try:
                records.remember(cage.path)
                self._commit(self._grants, [*self._cages, cage])
            except RecordsUnreadable as exc:
                raise Refused("records_unreadable") from exc
            except OSError as exc:
                raise Refused("io_error") from exc

    def opens_online(self, path: str) -> bool:
        """現在把這裡開放成可以跑程式，之後能不能上網（ADR-0383）。

        原本就是的照那一筆；第一次的可以，除非還有關掉的記號（名單檔壞掉、換回舊的）。
        """
        before = self._at(path)
        if before is not None and before.executable:
            return before.network
        return not self._closed(path)

    def finish_executable(
        self, name: str, before: Grant | None, *, online: bool, asked: Seen | None = None
    ) -> Grant:
        """籠子與權限都好了：名單和籠子的紀錄一次寫進去。原本那一筆被拿掉或改了就不開放。

        不用再看重疊：``making`` 一直佔著這個位置，別的開放都進不來。``online`` 是確認視窗寫的：
        主視窗開出來的只會一樣或更嚴；從 Touka 來的（``asked``），人按同意的就是它。
        """
        with self._lock:
            cage = next((c for c in self._cages if c.name == name and c.state == MAKING), None)
            if cage is None or self._at(cage.path) != before:
                raise Refused("list_changed")
            if asked is not None and self.seen(cage.path).shrinks != asked.shrinks:
                raise Refused("list_changed")
            kept = before.name if before else self._unique_name(PureWindowsPath(cage.path).name)
            network = online and (asked is not None or self.opens_online(cage.path))
            grant = Grant(kept, cage.path, writable=True, executable=True, network=network)
            grants = [grant if g == before else g for g in self._grants]
            # 上一個籠子沒整理到的，這次都看過、也設好了
            old = [
                replace(c, left=(), left_count=0) if same_path(c.path, cage.path) else c
                for c in self._cages
                if c.name != name
            ]
            cages = [*(c for c in old if not c.finished), replace(cage, state=READY)]
            grants = grants if before else [*grants, grant]
            try:
                if network:
                    self._commit_online(cage.path, grants, cages)
                else:
                    self._commit(grants, cages)
            except OSError as exc:
                raise Refused("io_error") from exc
            return grant

    def give_up(self, name: str) -> None:
        """開放沒有做完：只剩刪身分。已經做完的不動。"""
        with self._lock:
            if any(c.name == name and c.state == MAKING for c in self._cages):
                self.change_cage(name, state=SPENT)

    def _at(self, path: str) -> Grant | None:
        return next((g for g in self._grants if same_path(g.path, path)), None)

    # --- 籠子的紀錄（順序在 cages.py）---

    def cages(self) -> list[Cage]:
        """全部的籠子紀錄。"""
        return list(self._cages)

    def cage(self, name: str) -> Cage | None:
        """用名稱找；不用路徑，同一個位置可能有舊的還沒刪完。"""
        return next((cage for cage in self.cages() if cage.name == name), None)

    def change_cage(self, name: str, **changes: Any) -> None:
        """改一筆紀錄；沒事要做的就拿掉。存不進去也算數，之後再存。"""
        with self._lock:
            cages = [replace(c, **changes) if c.name == name else c for c in self._cages]
            self._commit_anyway(self._grants, [c for c in cages if not c.finished])

    def save_again(self) -> None:
        """上次沒存進去的再存一次；名單存好了的只補記號。"""
        with self._lock:
            if self._list_unsaved:
                with contextlib.suppress(OSError):
                    self._save(self._grants, self._cages)
            self._settle_marks()

    # --- 定期檢查（cage_watch.py，ADR-0353 PR 4e）：認的是籠子，同一個位置可能已經換了一個 ---

    def watched(self) -> list[Cage]:
        """要定期看的：能用的籠子，名單上也有。只看記憶體。"""
        now = self._list
        listed = [grant.path for grant in now.grants if grant.executable]
        return [
            cage
            for cage in now.cages
            if cage.state == READY and any(same_path(cage.path, path) for path in listed)
        ]

    def still_watched(self, cage: Cage) -> bool:
        """還是同一個、還能用。沒有基準就是收回過，名單沒存進去也一樣。"""
        records = self._exec_records
        return cage in self.watched() and records is not None and records.has_baseline(cage.path)

    def accept_baseline(self, cage: Cage, seen: Mapping[tuple[str, bool], str]) -> bool:
        """人按了「看過了」：記下畫面上的那幾筆。已經收回過的不寫，基準不能被寫回來。"""
        with self._lock:
            records = self._exec_records
            if records is None or not self.still_watched(cage):
                return False
            records.save_baseline(cage.path, {**records.load_baseline(cage.path), **seen})
            return True

    def stop_using(self, cage: Cage) -> bool:
        """定期檢查看不完：和拿掉一樣收回這個籠子，名單上那一筆留著，重新開放才能再用。"""
        with self._lock:
            records = self._exec_records
            if records is None or cage not in self.watched():
                return False
            self._put(self._grants, self._closing(cage.path))
            self._commit_anyway(self._grants, self._cages)
            records.drop_baseline(cage.path)
            return True

    def may_close(self, path: str) -> bool:
        """收回時能不能動這個資料夾的權限。不看 Touka 回報的掛載位置：它不能讓收回被跳過。"""
        try:
            self._check_place(normalize_folder(path), mounts=False)
        except Refused:
            return False
        return True

    def needs_reopening(self, grant: Grant) -> bool:
        """只差籠子：沒有籠子（0.11.0 以前開放的），或權限被改過。"""
        return grant.executable and self._rules_ok(grant) and not self._caged(grant.path)

    def _caged(self, path: str) -> bool:
        # 基準刪掉了就是收回過：名單沒存進去、根目錄又一直換不掉時重開，也不會又能用
        if self._exec_records is None or not self._exec_records.has_baseline(path):
            return False
        return any(self._cage_ready(cage) for cage in self._open_at(path))

    def _open_at(self, path: str) -> list[Cage]:
        return [c for c in self._cages if c.state == READY and same_path(c.path, path)]

    def cage_at(self, path: str) -> str | None:
        """這個可以跑程式的資料夾現在用的籠子（名稱）。"""
        cage = self.cage_of(path)
        return None if cage is None else cage.name

    def cage_of(self, path: str) -> Cage | None:
        """這個可以跑程式的資料夾現在用的籠子。"""
        return next(iter(self._open_at(path)), None)

    def _may_run(self) -> list[str]:
        """可以跑的籠子：名單上有、能用，而且不在容器碰得到的地方。只看記憶體。"""
        mounts = self._mounts
        return [
            cage.name
            for cage in self.watched()
            if mounts and not any(related(cage.path, root) for root in mounts.roots)
        ]

    def _closing(self, *paths: str) -> list[Cage]:
        """這些位置能用的籠子改成要收回。"""
        mine = [cage for path in paths for cage in self._open_at(path)]
        return [replace(c, state=CLOSING) if c in mine else c for c in self._cages]

    @contextlib.contextmanager
    def _withdrawing(self, find: Callable[[], Iterable[Grant]]) -> Iterator[None]:
        """收回：先停裡面的程式，才去等名單的鎖。做不成的話照名單重算，還在名單上的又能跑。

        等的時候可能剛好重新開放好，換了籠子：拿到鎖之後再看一次。
        """

        def inside() -> list[str]:
            return [c.name for g in find() if g.executable for c in self._open_at(g.path)]

        cages = inside()
        self._running.withdraw(cages)
        try:
            with self._lock:
                cages += inside()
                self._running.withdraw(cages)
                yield
        finally:
            self._running.refresh(self._may_run, cages)

    def check_can_add_executable(self, path: str) -> str:
        """能不能開放成可以跑程式（主視窗走訪之前先看；確認時再看一次）。回傳正規化後的路徑。

        不拿名單的鎖，和 ``check_can_add`` 一樣。同一個路徑已經是一般開放的不算重疊（就地改）。
        """
        normalized = normalize_folder(path)
        self._check_records(normalized)
        self._check_folder(normalized, git_inside_ok=True)
        self._check_worth_opening(normalized)
        self._check_exec_location(normalized)
        others = [g for g in self._grants if not same_path(g.path, normalized)]
        self._check_free(normalized, others)
        return normalized

    def _check_records(self, path: str) -> None:
        """紀錄讀得懂、記得下這個位置。"""
        records = self._exec_records
        if self._exec_locations is None or records is None:
            raise Refused("exec_unavailable")
        try:
            records.check_room(path)
        except RecordsUnreadable as exc:
            raise Refused("records_unreadable") from exc

    def _scan_matches(self, scan: ScanResult, normalized: str) -> bool:
        """走訪的是同一個資料夾，而且還沒過期。"""
        age = self._clock() - scan.finished_at
        return same_path(scan.path, normalized) and 0 <= age <= SCAN_VALID_SECONDS

    def _take_back(self, grant: Grant) -> None:
        """確定記著這個位置（開放時已經記過，重設後才要補）。補不進去也照樣收回。

        紀錄滿了照樣寫（上限只擋新開放）；讀不懂時本來就每個開放都要走訪。
        """
        records = self._exec_records
        if records is None or records.is_recorded(grant.path):
            return
        with contextlib.suppress(OSError, RecordsUnreadable):
            try:
                records.remember(grant.path)
            except Refused:
                records.reset([*records.paths(), grant.path])

    def _take_out(self, gone: list[Grant]) -> None:
        """拿掉這幾筆。可以跑程式的從這一刻起就不能用，名單存不進去也一樣（之後再存）。"""
        kept = [g for g in self._grants if g not in gone]
        running = [g for g in gone if g.executable]
        if not running:
            self._commit(kept)
            return
        for grant in running:
            self._take_back(grant)
        # 再開放是新的一次：名單存好了就拿掉「關掉上網」的記號
        self._taken_out += [grant.path for grant in running]
        # 名單和籠子一次改：修改次數只加一（Touka 靠它知道中間有沒有別的改動）
        saved = self._commit_anyway(kept, self._closing(*(grant.path for grant in running)))
        for grant in running:
            if self._exec_records is not None:
                self._exec_records.drop_baseline(grant.path)
        if not saved:
            raise Refused("stopped_not_saved")

    def _close_network(self, grant: Grant) -> None:
        """關掉上網。裡面的程式已經停了，現在也開不了新的；呼叫的人放手之後才又能跑。

        從改記憶體起就算關掉。名單和記號有一個存得進去，重開後就還是關著，另一個之後再補；都不行就
        刪基準，要人重新開放才能再用。
        """
        kept = [replace(g, network=False) if g is grant else g for g in self._grants]
        self._commit_anyway(kept, self._cages)
        if not self._stays_closed(grant.path):
            if self._exec_records is not None:
                self._exec_records.drop_baseline(grant.path)
            # 刪基準之前可能已經回報「能用」：修改次數再變一次，下一次輪詢就會補送
            self._put(self._grants, self._cages)
            raise Refused("stopped_not_saved")

    def shrink(self, name: str, path: str, change: str) -> tuple[Grant, int, str]:
        """Touka 設定頁縮小名單（ADR-0330 2b）：名稱（不分大小寫）和路徑都對上同一筆才改。

        只能拿掉、改成只能讀或關掉上網，沒有任何輸入能讓資料夾變成可以改、可以上網或讓名單變多；
        本來就是那樣、也存好了的，不寫檔、也不停程式。可以跑程式的改成只能讀，也是整筆拿掉
        （ADR-0353 PR 3b）。回傳那一筆（改之前的）、改完的修改次數、做了哪一種。
        """
        if change not in REVOKE_CHANGES:
            raise Refused("bad_request")
        key = name.casefold()

        def mine() -> list[Grant]:
            return [g for g in self._grants if g.name.casefold() == key and same_path(g.path, path)]

        closing = change == CHANGE_NO_NETWORK

        stopped: list[Grant] = []

        def stopping() -> list[Grant]:
            """要停的：本來就關著、也存好了的不用；還沒存好的照第一次關掉那樣再做一遍。"""
            stopped[:] = [
                g for g in mine() if not closing or g.network or not self._stays_closed(g.path)
            ]
            return stopped

        with self._withdrawing(stopping):
            found = next(iter(mine()), None)
            if found is None:
                raise Refused("not_found")
            self._shrunk.append(found.path)
            if closing:
                if not found.executable:
                    raise Refused("run_not_executable")
                if found in stopped:
                    self._close_network(found)
                return found, self.revision, change
            if change == CHANGE_REMOVE or found.executable:
                self._take_out([found])
                return found, self.revision, CHANGE_REMOVE
            if found.writable:
                self._commit(
                    [
                        Grant(name=g.name, path=g.path, writable=False) if g is found else g
                        for g in self._grants
                    ]
                )
            return found, self.revision, change

    def is_usable(self, grant: Grant) -> bool:
        """這一筆現在能不能用（讀磁碟：它本身與每一層上層）。"""
        return self._is_usable(grant)

    def has_program(self, grant: Grant, names: Sequence[str]) -> bool:
        """資料夾裡的這個檔真的在：一路都是資料夾、最後是一般檔，沒有一層是連結。"""
        seen = [self._fs.lstat(join(grant.path, *names[:n])) for n in range(len(names) + 1)]
        return all(
            info is not None and not info.is_reparse and info.is_dir == (n < len(names))
            for n, info in enumerate(seen)
        )

    def remove(self, name: str) -> None:
        """從名單拿掉；可以跑程式的先確定記著這個位置、拿掉後刪基準。"""
        key = name.casefold()

        def mine() -> list[Grant]:
            return [g for g in self._grants if g.name.casefold() == key]

        with self._withdrawing(mine):
            self._take_out(mine())

    def set_writable(self, name: str, *, writable: bool) -> None:
        """切換唯讀或可以改。可以跑程式的只能拿掉（收回後不能直接變一般開放）。"""
        key = name.casefold()
        with self._lock:
            if any(g.executable for g in self._grants if g.name.casefold() == key):
                raise Refused("exec_remove_only")
            self._commit(
                [
                    Grant(name=g.name, path=g.path, writable=writable)
                    if g.name.casefold() == key
                    else g
                    for g in self._grants
                ]
            )

    def check_new_exec_folder(self, path: str) -> str:
        """能不能在 ``path`` 建一個空資料夾並開放成可以跑程式。只看不寫，回傳正規化後的路徑。

        照一般開放與可以跑程式的位置規則（上層路徑也不能有連結或 ``.git``）；只建最後一層。
        已經有同名的（檔案、連結都算）說 ``exists``。
        """
        made = normalize_folder(path)
        self._check_records(made)
        # 磁碟根目錄在這裡就擋掉，下一行一定有上一層
        self._check_place(made)
        self._check_worth_opening(made)
        self._check_chain(join(*parts_of(made)[:-1]))
        if self._mounts is None:
            raise Refused("mounts_unknown")
        self._check_free(made, self._grants)
        # 排在位置規則之前：同名的連結要說成已經有了，不是說位置不對
        if self._fs.lstat(made) is not None:
            raise Refused("exists")
        # 真的要新建才多留：已經有的照一般的新增看
        self._check_worth_opening(made, room=ROOM_FOR_FILES)
        self._check_exec_location(made)
        return made

    def create_exec_folder(self, parent: str, name: str) -> str:
        """在 ``parent`` 建空資料夾，回傳路徑。建之前自己再看一次；還沒有開放。"""
        check_segment_syntax(name)
        made = self.check_new_exec_folder(join(normalize_folder(parent), name))
        try:
            self._fs.mkdir(made)
        except FileExistsError as exc:
            raise Refused("exists") from exc
        except OSError as exc:
            raise Refused("mkdir_failed") from exc
        return made

    def exec_record_paths(self) -> tuple[str, ...]:
        """曾經可以跑程式的位置（主視窗顯示用）。讀不懂丟 ``RecordsUnreadable``。"""
        return () if self._exec_records is None else self._exec_records.paths()

    def reset_exec_records(self) -> None:
        """紀錄讀不懂時人按「重設紀錄」：用目前名單上的可以跑程式資料夾重建。讀得懂就不重設。"""
        records = self._exec_records
        if records is None:
            return
        with self._lock:
            if records.readable():
                raise Refused("records_readable")
            records.reset([g.path for g in self._grants if g.executable])

    def forget_exec_record(self, path: str) -> None:
        """人在主視窗按「忘掉這個位置」；目前還是可以跑程式的位置不能忘。"""
        if self._exec_records is None:
            return
        with self._lock:
            if any(g.executable and same_path(g.path, path) for g in self._grants):
                raise Refused("exec_still_open")
            self._exec_records.forget(path)

    def set_mount_roots(self, values: Iterable[str]) -> None:
        """Touka 回報的掛載來源，只用來多擋，不會讓任何資料夾變得能開放。"""
        env = self._env
        named = tuple(value for value in values if value.strip())
        resolved = tuple(resolve_mount_root(v, env.touka_folder, env.user_profile) for v in named)
        self._mounts = _Mounts(
            tuple(r for r in resolved if r is not None),
            tuple(r or v for r, v in zip(resolved, named, strict=True)),
        )
        self._running.refresh(self._may_run)

    def mount_roots(self) -> tuple[str, ...] | None:
        """Touka 回報的掛載來源；還沒收到過是 None。換不成本機路徑的（網路路徑）照原樣留著。"""
        mounts = self._mounts
        return None if mounts is None else mounts.places

    def mounts_known(self) -> bool:
        """收到過 Touka 回報的掛載來源了沒（小幫手一啟動是還沒）。"""
        return self._mounts is not None

    def helper_is_exposed(self) -> bool:
        """小幫手啟動時會載入的東西在容器碰得到的地方：代理人改得到，下次啟動就是在這台電腦上跑它的程式。"""
        env = self._env
        own_code = (env.helper_dir, *env.code_paths)
        # 掛載來源是使用者設的，上下層都算；Touka 資料夾掛進去的只有它自己
        return any(is_same_or_inside(own, env.touka_folder) for own in own_code) or any(
            related(own, mount) for own in own_code for mount in self._mount_roots()
        )

    def _mount_roots(self) -> tuple[str, ...]:
        mounts = self._mounts
        return () if mounts is None else mounts.roots

    def needs_onedrive_hint(self, grant: Grant) -> bool:
        """OneDrive 接管的資料夾，裡面的雲端佔位檔都會被擋。"""
        return any(p.casefold().startswith(_ONEDRIVE_PREFIX) for p in parts_of(grant.path)[1:])

    def _commit(self, grants: list[Grant], cages: list[Cage] | None = None) -> None:
        """先存檔，存成功才算數；視窗上看到的永遠是檔案裡的內容。"""
        cages = self._cages if cages is None else cages
        try:
            self._save(grants, cages)
        except OSError:
            # 換檔換到一半的話，新的內容可能留在磁碟上，重開就變寬了：之後再存一次現在的
            self._list_unsaved = True
            raise
        self._put(grants, cages)
        self._settle_marks()

    def _put(self, grants: list[Grant], cages: list[Cage]) -> None:
        """換掉記憶體裡的那一份，可以跑的籠子跟著重算。"""
        self._list = _List(grants, cages, self._list.revision + 1)
        self._running.refresh(self._may_run)

    def _commit_anyway(self, grants: list[Grant], cages: list[Cage]) -> bool:
        """收回用：存不進去也算數，之後再存。回傳存進去了沒。"""
        self._put(grants, cages)
        try:
            self._save(grants, cages)
        except OSError:
            self._list_unsaved = True
        self._settle_marks()
        return not self._list_unsaved

    def _save(self, grants: list[Grant], cages: list[Cage]) -> None:
        if self.load_problem == LIST_UNREADABLE:
            raise Refused(LIST_UNREADABLE)
        payload: dict[str, object] = {"v": _FORMAT, "grants": [_entry(grant) for grant in grants]}
        if cages:
            payload["cages"] = [cage_entry(cage) for cage in cages]
        closed = _closed_paths(grants)
        # 存到一半失敗時，磁碟上可能是舊的也可能是新的：兩份都寫著關的才算
        self._closed_on_disk = [path for path in self._closed_on_disk if path in closed]
        # ensure_ascii：沒整理到的名稱是籠子取的，可以有寫不成 UTF-8 的字元
        durable_replace_text(self._file, json.dumps(payload, ensure_ascii=True, indent=2))
        self._list_unsaved = False
        self._closed_on_disk = closed

    def _unique_name(self, base: str) -> str:
        taken = {grant.name.casefold() for grant in self._grants}
        if base.casefold() not in taken:
            return base
        number = 2
        while f"{base} {number}".casefold() in taken:
            number += 1
        return f"{base} {number}"

    def _is_usable(self, grant: Grant) -> bool:
        return self._rules_ok(grant) and (not grant.executable or self._caged(grant.path))

    def _rules_ok(self, grant: Grant) -> bool:
        try:
            normalize_folder(grant.path)
            self._check_folder(grant.path, git_inside_ok=grant.executable)
            if grant.executable:
                self._check_exec_location(grant.path)
            self._check_free(grant.path, [g for g in self._grants if g.name != grant.name])
        except (Refused, OSError):
            return False
        return True

    def _blocked_folders(self, *, mounts: bool = True) -> list[str]:
        """這些資料夾本身、裡面和上層都不能開放；使用者資料夾本身是 AppData 的上層。"""
        env = self._env
        return [
            env.windows_dir,
            *env.program_files,
            env.program_data,
            env.app_data,
            env.local_app_data,
            join(env.user_profile, "AppData"),
            join(env.user_profile, ".ssh"),
            join(env.user_profile, ".aws"),
            join(env.user_profile, ".gnupg"),
            env.helper_dir,
            env.touka_folder,
            *(self._mount_roots() if mounts else ()),
        ]

    def _check_exec_location(self, path: str) -> None:
        """可以跑程式的位置規則；每次判斷能不能用都重跑（PATH 之類會變）。"""
        if self._exec_locations is None:
            raise Refused("exec_unavailable")
        if self._mounts is None:
            raise Refused("mounts_unknown")
        self._exec_locations(path, [*self._blocked_folders(), *self._env.code_paths])

    def _check_folder(self, path: str, *, git_inside_ok: bool = False) -> None:
        self._check_place(path)
        self._check_chain(path, git_inside_ok=git_inside_ok)

    def _check_place(self, path: str, *, mounts: bool = True) -> None:
        """只看路徑字串與磁碟種類的規則（不讀這個資料夾本身）。"""
        for part in parts_of(path)[1:]:
            if is_protected_name(part):
                raise Refused("protected")
            if part.casefold() in SYSTEM_FOLDER_NAMES:
                raise Refused("system_folder")
        if same_path(path, anchor_of(path)):
            raise Refused("blocked")
        if any(related(path, blocked) for blocked in self._blocked_folders(mounts=mounts)):
            raise Refused("blocked")
        if self._drive_type(anchor_of(path)) != _DRIVE_FIXED:
            raise Refused("drive_type")

    @staticmethod
    def _check_worth_opening(path: str, *, room: int = 0) -> None:
        """開放成可以跑程式之前才看的：已經開放的不會因為這個突然停用。

        工具會自己讀的資料夾，籠子裡的程式一改，外面的工具就用你的身分照做；太長的開了也沒有用。
        ``room`` 是要留給裡面的檔案幾個字。
        """
        if any(is_auto_run_folder(part) for part in parts_of(path)[1:]):
            raise Refused("tool_folder")
        if is_too_long(path + "x" * room):
            raise Refused("path_long")

    def _check_chain(self, path: str, *, git_inside_ok: bool = False) -> None:
        """每一層都不能是連結；上層有 ``.git`` 就拒絕。可以跑程式的資料夾本身可以是 git clone。"""
        parts = parts_of(path)
        info = None
        for depth in range(1, len(parts) + 1):
            level = join(*parts[:depth])
            info = self._fs.lstat(level)
            if info is None:
                raise Refused("not_found")
            if info.is_reparse:
                raise Refused("link")
            itself = depth == len(parts)
            if self._fs.lstat(join(level, GIT_FOLDER)) is not None and not (
                itself and git_inside_ok
            ):
                raise Refused("git_project")
        if info is None or not info.is_dir:
            raise Refused("not_a_folder")

    def _check_free(self, path: str, others: Iterable[Grant]) -> None:
        """和別的開放資料夾、正在開放或還沒整理完、裡面的程式還沒收乾淨的位置都不能重疊。"""
        if any(related(path, other.path) for other in others):
            raise Refused("overlap")
        # 正在跑的（ready）不算：不然它會把自己擋掉
        unsettled = self._unsettled()
        taken = (c for c in self._cages if c.occupies or (c.state == SPENT and c.name in unsettled))
        if any(related(path, cage.path) for cage in taken):
            raise Refused("cage_busy")
