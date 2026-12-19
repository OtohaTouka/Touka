"""開放成可以跑程式之前的唯讀走訪（ADR-0353 PR 3b）.

結果是不可變的物件：人在視窗上看到的清單、算好的雜湊，就是存下來的基準。確認時不重新走訪
內容，只重跑位置規則；中間新放進去的檔，PR 4 開放時的再走訪會比對出來。
"""

from __future__ import annotations

import hashlib
import logging
import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from touka_local.errors import Refused
from touka_local.paths import (
    check_segment_syntax,
    is_hidden_character,
    is_misleading_character,
    join,
)
from touka_local.rules import auto_run_sort_key, is_auto_run_entry, is_secret_name

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from touka_local.fsops import EntryInfo, Fs

logger = logging.getLogger(__name__)

# 項目上限：要放得進 ComfyUI＋venv＋模型（常有幾萬個檔案）；超過請人新建資料夾
MAX_EXEC_SCAN_ENTRIES: Final = 200_000
# 自動執行檔超過這個大小就不算雜湊（PR 4 只比大小與修改時間）
MAX_HASH_BYTES: Final = 64 * 1024 * 1024
# 每看過這麼多項回報一次進度
PROGRESS_EVERY: Final = 500
JOB_RUNNING: Final = "running"
JOB_DONE: Final = "done"
JOB_REFUSED: Final = "refused"


@dataclass(frozen=True)
class AutoRunItem:
    """一個會被你的身分自動執行或載入的項目（基準的一列）。"""

    rel: str
    dir: bool
    size: int
    mtime_ns: int
    sha256: str | None


@dataclass(frozen=True)
class ScanResult:
    """一次走訪的結果。``finished_at`` 是小幫手的真實時間。"""

    path: str
    finished_at: float
    entries_seen: int
    auto_run: tuple[AutoRunItem, ...]
    secrets: tuple[str, ...]
    special_acl: tuple[str, ...]
    odd_names: tuple[str, ...]
    # 根目錄的磁碟區序號與檔案編號：確認時還要是同一個資料夾（ADR-0353 PR 4b）
    identity: tuple[int, int] = (0, 0)


def _odd(name: str) -> bool:
    return any(is_hidden_character(c) or is_misleading_character(c) for c in name)


def scan_folder(
    path: str,
    *,
    fs: Fs,
    clock: Callable[[], float],
    pathext: Sequence[str],
    special_acl: Callable[[str], bool],
    cancelled: Callable[[], bool] = lambda: False,
    progress: Callable[[int], None] | None = None,
    inspect: Callable[[str, str], None] | None = None,
    identity: tuple[int, int] = (0, 0),
) -> ScanResult:
    """唯讀走訪 ``path``，不跟隨連結。

    遇到連結、硬連結、讀不到的資料夾就拒絕（``detail`` 是相對路徑）。

    權限只讀資料夾與自動執行檔（不讀每個檔，太慢）；讀不到也列出來。``inspect`` 有給時每一項都
    另外用把手看一次（路徑、相對路徑），不對就由它丟 ``Refused``。
    """
    root = fs.lstat(path)
    if root is None or not root.is_dir:
        raise Refused("not_found")
    if root.is_reparse:
        raise Refused("link")
    found = _Found(fs=fs, pathext=pathext, special_acl=special_acl)
    seen = 0
    stack: list[tuple[str, tuple[str, ...]]] = [(path, ())]
    while stack:
        folder, parts = stack.pop()
        try:
            names = fs.children(folder)
        except OSError as exc:
            raise Refused("unreadable", "\\".join(parts)) from exc
        for name in names:
            if cancelled():
                raise Refused("cancelled")
            full, here, info = _checked_entry(fs, folder, parts, name)
            seen += 1
            if seen > MAX_EXEC_SCAN_ENTRIES:
                raise Refused("too_many")
            if progress is not None and seen % PROGRESS_EVERY == 0:
                progress(seen)
            if inspect is not None:
                inspect(full, "\\".join(here))
            found.note(full, here, info)
            if info.is_dir:
                stack.append((full, here))
    if progress is not None:
        progress(seen)
    return ScanResult(
        path=path,
        finished_at=clock(),
        entries_seen=seen,
        auto_run=tuple(sorted(found.auto_run, key=lambda item: auto_run_sort_key(item.rel))),
        secrets=tuple(sorted(found.secrets, key=str.casefold)),
        special_acl=tuple(sorted(found.special, key=str.casefold)),
        odd_names=tuple(sorted(found.odd, key=str.casefold)),
        identity=identity,
    )


def _checked_entry(
    fs: Fs, folder: str, parts: tuple[str, ...], name: str
) -> tuple[str, tuple[str, ...], EntryInfo]:
    """一個子項的位置與資訊。

    會被 Windows 改寫的名稱、連結、硬連結都拒絕（``detail`` 是相對路徑）。
    """
    full = join(folder, name)
    here = (*parts, name)
    rel = "\\".join(here)
    # 結尾的點或空白、裝置名、短檔名：一般路徑會被 Windows 改寫成別的項目，連結檢查會看錯
    try:
        check_segment_syntax(name, allow_hidden=True)
    except Refused as exc:
        raise Refused(exc.code, rel) from exc
    info = fs.lstat(full)
    if info is None:
        raise Refused("scan_changed", rel)
    if info.is_reparse:
        raise Refused("link", rel)
    if not info.is_dir and info.links != 1:
        raise Refused("hard_link", rel)
    return full, here, info


@dataclass
class _Found:
    """走訪時列出的四類項目。"""

    fs: Fs
    pathext: Sequence[str]
    special_acl: Callable[[str], bool]
    auto_run: list[AutoRunItem] = field(default_factory=list)
    secrets: list[str] = field(default_factory=list)
    special: list[str] = field(default_factory=list)
    odd: list[str] = field(default_factory=list)

    def note(self, full: str, here: tuple[str, ...], info: EntryInfo) -> None:
        """把一個已經檢查過的子項分到該列的類別。"""
        name = here[-1]
        rel = "\\".join(here)
        listed = is_auto_run_entry(here, is_dir=info.is_dir, pathext=self.pathext)
        if listed:
            item = _auto_run_item(self.fs, full, rel, info.is_dir, info.size, info.mtime_ns)
            self.auto_run.append(item)
        if not info.is_dir and is_secret_name(name):
            self.secrets.append(rel)
        if _odd(name):
            self.odd.append(rel)
        if (info.is_dir or listed) and _special(self.special_acl, full):
            self.special.append(rel)


def _special(special_acl: Callable[[str], bool], full: str) -> bool:
    try:
        return special_acl(full)
    except OSError:
        return True


def _auto_run_item(
    fs: Fs, full: str, rel: str, is_dir: bool, size: int, mtime_ns: int
) -> AutoRunItem:
    digest = None
    if not is_dir and size <= MAX_HASH_BYTES:
        try:
            digest = hashlib.sha256(fs.read(full, MAX_HASH_BYTES + 1)).hexdigest()
        except OSError as exc:
            raise Refused("unreadable", rel) from exc
    return AutoRunItem(rel=rel, dir=is_dir, size=size, mtime_ns=mtime_ns, sha256=digest)


class ScanJob:
    """在背景執行緒走訪（或開放）一次；視窗每隔一下來看 ``state()``（Tk 只能在主執行緒碰）。"""

    def __init__(
        self,
        scan: Callable[..., Any],
        *,
        spawn: Callable[[Callable[[], None]], None],
    ) -> None:
        """``scan`` 是綁好資料夾與檔案系統的 ``scan_folder``，只差取消與進度。"""
        self._scan = scan
        self._spawn = spawn
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._seen = 0
        self._result: Any = None
        self._refused: Refused | None = None

    def start(self) -> None:
        """開始走訪。"""
        self._spawn(self._run)

    def cancel(self) -> None:
        """要走訪停下；停下後 ``state()`` 是被拒絕、代碼 ``cancelled``。"""
        self._cancel.set()

    def state(self) -> tuple[str, int, Any, Refused | None]:
        """（狀態、看過幾項、結果、拒絕原因）。"""
        with self._lock:
            if self._result is not None:
                return JOB_DONE, self._seen, self._result, None
            if self._refused is not None:
                return JOB_REFUSED, self._seen, None, self._refused
            return JOB_RUNNING, self._seen, None, None

    def _note(self, seen: int) -> None:
        with self._lock:
            self._seen = seen

    def _run(self) -> None:
        try:
            result = self._scan(cancelled=self._cancel.is_set, progress=self._note)
        except Refused as exc:
            refused = exc
        except OSError:
            refused = Refused("unreadable")
        except Exception:
            logger.exception("scanning a folder failed")
            refused = Refused("internal")
        else:
            with self._lock:
                if isinstance(result, ScanResult):
                    self._seen = result.entries_seen
                self._result = result
            return
        with self._lock:
            self._refused = refused
