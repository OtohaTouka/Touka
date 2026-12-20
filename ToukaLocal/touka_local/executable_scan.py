"""可以跑程式的資料夾的唯讀走訪（ADR-0353 PR 3b、4e）：開放之前、設好權限之後、定期檢查都用這一支。

同一支算出來的才比得起來。結果是不可變的物件：人在視窗上看到的清單、算好的雜湊，就是存下來的基準。
開放之前，確認時不重新走訪內容，只重跑位置規則；中間新放進去的檔，設好權限之後那一次會比對出來。

定期檢查時籠子裡的程式還能寫：看到一半不見的略過，量也都有上限，不能讓它把小幫手拖垮。
"""

from __future__ import annotations

import hashlib
import logging
import threading
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Final

from touka_local.cage_folder import walk
from touka_local.errors import Refused
from touka_local.git_files import SETTINGS_FILES, is_git_folder, points_to, unusual_settings
from touka_local.paths import (
    check_segment_syntax,
    is_hidden_character,
    is_misleading_character,
    join,
)
from touka_local.rules import GIT_FOLDER, RANK_REPO, RANK_TOOL, auto_run_rank, is_secret_name

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from touka_local.fsops import EntryInfo, ReadFs

logger = logging.getLogger(__name__)

# 項目上限：要放得進 ComfyUI＋venv＋模型（常有幾萬個檔案）；超過請人新建資料夾。列名稱時就數
MAX_EXEC_SCAN_ENTRIES: Final = 200_000
# 越深越慢（2026-12-20 實測：4 層 39 微秒，1,000 層 979 微秒）；平常的軟體到不了
MAX_DEPTH: Final = 128
# 列出來的東西一共多少字，每一筆另外算這麼多
MAX_LIST_CHARS: Final = 8_000_000
_ITEM_CHARS: Final = 200
# 一次走訪最多算這麼多內容的雜湊、讀這麼多 git 設定；一份設定最多看這麼多、列這麼多行
MAX_HASH_BYTES: Final = 8 * 1024**3
MAX_SETTINGS_BYTES: Final = 16 * 1024**2
MAX_SETTING_BYTES: Final = 1024**2
MAX_SETTING_LINES: Final = 200
MAX_LINE_CHARS: Final = 300
# 視窗上一類最多顯示幾筆、幾行；沒顯示的不算看過
MAX_SHOWN_PER_KIND: Final = 200
_MAX_SHOWN_LINES: Final = 2_000
# 每看過這麼多項回報一次進度
PROGRESS_EVERY: Final = 500
JOB_RUNNING: Final = "running"
JOB_DONE: Final = "done"
JOB_REFUSED: Final = "refused"


@dataclass(frozen=True)
class AutoRunItem:
    """一個會被你的身分自動執行或載入的檔，或開放給別人的一項（``opened``，雜湊是權限的內容）。"""

    rel: str
    dir: bool
    size: int
    mtime_ns: int
    sha256: str
    rank: int = RANK_TOOL
    opened: bool = False
    # git 設定裡不常見的行（內容, 指到看不到的地方），與沒有列出來的行數
    lines: tuple[tuple[str, bool], ...] = ()
    more: int = 0

    @property
    def order(self) -> tuple[int, str]:
        """顯示的順序。"""
        return self.rank, self.rel.casefold()


def shown_items(items: Iterable[AutoRunItem]) -> list[AutoRunItem]:
    """視窗上一類顯示哪幾筆。只有顯示出來的才算人看過，畫面和基準都用這一份。"""
    picked: list[AutoRunItem] = []
    room = _MAX_SHOWN_LINES
    for item in sorted(items, key=lambda one: one.order):
        room -= 1 + len(item.lines)
        if len(picked) == MAX_SHOWN_PER_KIND or room < 0:
            break
        picked.append(item)
    return picked


def accepted(items: Iterable[AutoRunItem]) -> dict[tuple[str, bool], str]:
    """按了確認或「看過了」之後，基準要記的。設定有幾行沒列出來的不記：人沒看過整份。"""
    return {(item.rel, item.opened): item.sha256 for item in items if not item.more}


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


def scan_folder(
    path: str,
    *,
    fs: ReadFs,
    clock: Callable[[], float],
    identity: tuple[int, int] = (0, 0),
    **options: Any,
) -> ScanResult:
    """唯讀走訪 ``path``，不跟隨連結。``options`` 見 ``_Walk``。

    遇到連結、硬連結、讀不到的資料夾就拒絕（``detail`` 是相對路徑）。權限只讀資料夾與自動執行檔
    （不讀每個檔，太慢）；讀不到也列出來。
    """
    root = fs.lstat(path)
    if root is None or not root.is_dir:
        raise Refused("not_found")
    if root.is_reparse:
        raise Refused("link")
    walking = _Walk(path, fs, **options)
    walk(path, walking.visit)
    walking.follow()
    walking.progress(walking.seen)
    return ScanResult(
        path=path,
        finished_at=clock(),
        entries_seen=walking.seen,
        auto_run=tuple(sorted(walking.auto_run.values(), key=lambda item: item.order)),
        secrets=tuple(sorted(walking.secrets, key=str.casefold)),
        special_acl=tuple(sorted(walking.special, key=str.casefold)),
        odd_names=tuple(sorted(walking.odd, key=str.casefold)),
        identity=identity,
    )


@dataclass
class _Walk:
    """走到哪裡、列出來的四類、還有多少額度。"""

    root: str
    fs: ReadFs
    pathext: Sequence[str]
    special_acl: Callable[[str], bool] = lambda _path: False
    cancelled: Callable[[], bool] = lambda: False
    progress: Callable[[int], None] = lambda _seen: None
    # 每一項另外用把手看一次（路徑、相對路徑），不對就由它丟 ``Refused``
    check_each: Callable[[str, str], None] = lambda _path, _rel: None
    # 有給就是定期檢查：回這一項開放給別人的權限，沒有是空的。這時籠子還能寫，看到一半不見的略過；
    # 硬連結與 Windows 會改寫的名稱不擋（籠子裡的硬連結連不到外面，``fs`` 用原樣的名稱開）
    opened: Callable[[str], str] | None = None
    seen: int = 0
    auto_run: dict[tuple[str, bool], AutoRunItem] = field(default_factory=dict)
    secrets: list[str] = field(default_factory=list)
    special: list[str] = field(default_factory=list)
    odd: list[str] = field(default_factory=list)
    names_left: int = field(default_factory=lambda: MAX_EXEC_SCAN_ENTRIES)
    chars_left: int = field(default_factory=lambda: MAX_LIST_CHARS)
    hashing_left: int = field(default_factory=lambda: MAX_HASH_BYTES)
    settings_left: int = field(default_factory=lambda: MAX_SETTINGS_BYTES)
    # 走到的地方在哪幾層「git 會當成倉庫」的資料夾裡（各是第幾層）
    repos: list[int] = field(default_factory=list)
    # 設定指到的：（哪裡, 當成設定再往下看, 那份設定的工作資料夾）；看過的不再看
    leads: list[tuple[tuple[str, ...], bool, tuple[str, ...]]] = field(default_factory=list)
    led: set[tuple[str, bool]] = field(default_factory=set)

    # --- 走訪 ---

    def visit(self, path: str, rel: str) -> list[str]:
        """看一項，回裡面還要看的名稱。"""
        parts = tuple(rel.split("\\")) if rel else ()
        while self.repos and self.repos[-1] >= len(parts):
            self.repos.pop()
        if parts:
            self._beat()
            try:
                info = self._checked(path, parts, rel)
                self.seen += 1
                if self.seen % PROGRESS_EVERY == 0:
                    self.progress(self.seen)
                self.check_each(path, rel)
                self._note(path, parts, rel, info)
            except (FileNotFoundError, NotADirectoryError):
                return self._gone(rel)
            except OSError as exc:
                raise Refused("unreadable", rel) from exc
            if not info.is_dir:
                return []
            if len(parts) >= MAX_DEPTH:
                raise Refused("too_deep", rel)
        try:
            names = self.fs.children(path)
        except (FileNotFoundError, NotADirectoryError):
            return self._gone(rel)
        except OSError as exc:
            raise Refused("unreadable", rel) from exc
        self.names_left -= len(names)
        if self.names_left < 0:
            raise Refused("too_many", rel)
        if is_git_folder(names):
            self.repos.append(len(parts))
        return names[::-1]

    def _beat(self) -> None:
        if self.cancelled():
            raise Refused("cancelled")

    def _gone(self, rel: str) -> list[str]:
        """看到一半不見了：籠子還在跑的時候很平常。"""
        if self.opened is None:
            raise Refused("unreadable", rel)
        return []

    def _checked(self, path: str, parts: tuple[str, ...], rel: str) -> EntryInfo:
        """一個子項的資訊；會被 Windows 改寫的名稱、連結、硬連結都拒絕。"""
        if self.opened is None:
            # 結尾的點或空白、裝置名、短檔名：一般路徑會被 Windows 改寫成別的項目，連結檢查會看錯
            try:
                check_segment_syntax(parts[-1], allow_hidden=True)
            except Refused as exc:
                raise Refused(exc.code, rel) from exc
        info = self.fs.lstat(path)
        if info is None:
            if self.opened is None:
                raise Refused("scan_changed", rel)
            raise FileNotFoundError
        if info.is_reparse:
            raise Refused("link", rel)
        if self.opened is None and not info.is_dir and info.links != 1:
            raise Refused("hard_link", rel)
        return info

    # --- 列出來 ---

    def _note(self, path: str, parts: tuple[str, ...], rel: str, info: EntryInfo) -> None:
        """把一個已經檢查過的子項分到該列的類別。"""
        name = parts[-1]
        rank = None
        if not info.is_dir:
            seen_as = [parts]
            if self.repos:
                # 那個資料夾當成叫 .git：和原本的規則都看，任一套說要列就列
                top = self.repos[0]
                seen_as.append((*parts[:top], GIT_FOLDER, *parts[top:]))
            ranks = [auto_run_rank(one, pathext=self.pathext) for one in seen_as]
            rank = min((one for one in ranks if one is not None), default=None)
            if rank is not None:
                works_in = None
                folded = [part.casefold() for part in seen_as[-1]]
                if rank <= RANK_REPO and folded[-1] in SETTINGS_FILES:
                    works_in = parts[: folded.index(GIT_FOLDER)]
                self._keep(path, parts, info, rank, works_in)
            if is_secret_name(name):
                self._listed(self.secrets, rel)
        if any(is_hidden_character(c) or is_misleading_character(c) for c in name):
            self._listed(self.odd, rel)
        if not info.is_dir and rank is None:
            return
        if self.opened is not None:
            if permissions := self.opened(path):
                digest = hashlib.sha256(permissions.encode()).hexdigest()
                self._spend(len(rel))
                self.auto_run[rel, True] = AutoRunItem(rel, info.is_dir, 0, 0, digest, opened=True)
        elif self._is_special(path):
            self._listed(self.special, rel)

    def _is_special(self, path: str) -> bool:
        try:
            return self.special_acl(path)
        except OSError:
            return True

    def _listed(self, found: list[str], rel: str) -> None:
        self._spend(len(rel))
        found.append(rel)

    def _spend(self, chars: int, rel: str = "") -> None:
        self.chars_left -= chars + _ITEM_CHARS
        if self.chars_left < 0:
            raise Refused("too_much", rel)

    def _keep(
        self,
        path: str,
        parts: tuple[str, ...],
        info: EntryInfo,
        rank: int,
        works_in: tuple[str, ...] | None,
    ) -> None:
        """記下一個自動執行的檔。``works_in`` 有給就是 git 設定，值是它的工作資料夾。"""
        rel = "\\".join(parts)
        before = self.auto_run.get((rel, False))
        if before is not None and works_in is None:
            self.auto_run[rel, False] = replace(before, rank=min(rank, before.rank))
            return
        self._spend(len(rel), rel)
        self.hashing_left -= info.size
        if self.hashing_left < 0:
            raise Refused("too_big", rel)
        lines: tuple[tuple[str, bool], ...] = ()
        more = 0
        if works_in is None:
            digest = self.fs.digest(path, info.size, self._beat)
        else:
            data = self.fs.read(path, MAX_SETTING_BYTES)
            self.settings_left -= len(data)
            if self.settings_left < 0:
                raise Refused("too_big", rel)
            lines, more = self._settings_in(data, parts, works_in)
            digest = hashlib.sha256(data).hexdigest()
            if info.size > len(data):
                digest, more = self.fs.digest(path, info.size, self._beat), more + 1
        self.auto_run[rel, False] = AutoRunItem(
            rel,
            dir=False,
            size=info.size,
            mtime_ns=info.mtime_ns,
            sha256=digest,
            rank=rank,
            lines=lines,
            more=more,
        )

    def _settings_in(
        self, data: bytes, parts: tuple[str, ...], works_in: tuple[str, ...]
    ) -> tuple[tuple[tuple[str, bool], ...], int]:
        """設定裡要給人看的行，與沒列出來的有幾行；指到這個資料夾裡的先記著。"""
        lines: list[tuple[str, bool]] = []
        more = 0
        for key, value in unusual_settings(data.decode("utf-8", "replace")):
            text = f"{key} = {value}"
            if len(lines) == MAX_SETTING_LINES:
                more += 1
                continue
            if len(text) > MAX_LINE_CHARS:
                lines.append((text[:MAX_LINE_CHARS], True))
                more += 1
            else:
                inside, beyond = points_to(value, self.root, (parts[:-1], works_in))
                lines.append((text, beyond))
                self.leads += [(one, key.startswith("include"), works_in) for one in inside]
            self._spend(len(text))
        return tuple(lines), more

    # --- git 設定指到的 ---

    def follow(self) -> None:
        """設定指到的檔與資料夾也要看。走訪時已經確認過這個資料夾裡沒有連結。"""
        while self.leads:
            asked, as_settings, works_in = self.leads.pop()
            parts = self._spelled(asked)
            if parts:
                self._led_to(parts, works_in if as_settings else None)

    def _spelled(self, asked: tuple[str, ...]) -> tuple[str, ...]:
        """磁碟上的寫法；不在就是空的。設定寫錯大小寫、指到不存在的檔都很常見，不算看不完。"""
        parts: tuple[str, ...] = ()
        for wanted in asked:
            self._beat()
            try:
                names = self.fs.children(join(self.root, *parts))
            except OSError:
                return ()
            found = [name for name in names if name.casefold() == wanted.casefold()]
            if not found:
                return ()
            parts = (*parts, found[0])
        return parts

    def _led_to(self, start: tuple[str, ...], works_in: tuple[str, ...] | None) -> None:
        def visit(path: str, rel: str) -> list[str]:
            parts = (*start, *rel.split("\\")) if rel else start
            key = ("\\".join(parts), works_in is not None)
            if key in self.led:
                return []
            self._beat()
            self._spend(len(key[0]))
            self.led.add(key)
            try:
                info = self.fs.lstat(path)
                if info is None or info.is_reparse:
                    return []
                if info.is_dir:
                    return self.fs.children(path)
                self._keep(path, parts, info, RANK_REPO, works_in)
            except (FileNotFoundError, NotADirectoryError):
                pass
            except OSError as exc:
                # 在，但是讀不到：和走訪時一樣算看不完，不然占住它就不會被發現改過
                raise Refused("unreadable", key[0]) from exc
            return []

        walk(join(self.root, *start), visit)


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
