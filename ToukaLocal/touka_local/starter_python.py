"""開放可以跑程式的資料夾時，順便放一份 Python 進去（ADR-0353 PR 6b）。

籠子裡的程式用不到電腦上裝的 Python，看得懂的指令又只能跑資料夾裡的 ``.exe``：沒有第一份，就連
``venv`` 都建不了。來源只認安裝程式放的那一份。用複製、不用硬連結：靈魂改得到資料夾裡的檔。
"""

from __future__ import annotations

import hashlib
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from touka_local.errors import Refused
from touka_local.fsops import is_link, temporary_path

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from touka_local.cages import CageKeeper
    from touka_local.executable_scan import ScanResult
    from touka_local.grants import Grant

PYTHON_FOLDER: Final = "touka-python"
# 說明文件、測試、裝過的套件、編譯過的：跑程式用不到
_LEFT_OUT: Final = frozenset({"doc", "lib/test", "lib/site-packages"})
_COMPILED: Final = "__pycache__"
# 這個資料夾多半是 git clone：不讓 git 把它算進去
_IGNORED: Final = ".gitignore"


def own_python(helper: Path, running: Path, version: str) -> Path | None:
    """安裝程式放的那一份；小幫手用別的 Python 跑（進階安裝）就沒有。"""
    own = helper / f"python-{version}"
    return own if running.resolve() == own.resolve() and not is_link(own) else None


def _walk(top: Path, *, whole: bool) -> Iterator[tuple[str, Path, bool]]:
    """每一項（相對路徑、位置、是不是資料夾），上層先；有連結就停。"""
    waiting = [top]
    while waiting:
        for entry in sorted(waiting.pop().iterdir()):
            rel = entry.relative_to(top).as_posix()
            if not whole and (rel.casefold() in _LEFT_OUT or entry.name == _COMPILED):
                continue
            if is_link(entry):
                raise OSError(rel)
            is_dir = entry.is_dir()
            if is_dir:
                waiting.append(entry)
            yield rel, entry, is_dir


def _write_new(path: Path, data: bytes) -> None:
    with path.open("xb") as file:
        file.write(data)


class Starter:
    """一次開放放的那一份；代替 ``CageKeeper`` 走訪與開放。背景的工作拿著 ``working``。"""

    def __init__(self, source: Path, cages: CageKeeper) -> None:
        self._source = source
        self._cages = cages
        self._at: Path | None = None
        # 自己放的：資料夾是空字串，檔案是內容的雜湊
        self._made: dict[str, str] = {}
        self.working = threading.Lock()
        # 開成了
        self.kept = False

    def put(
        self, folder: str, *, cancelled: Callable[[], bool], progress: Callable[[int], None]
    ) -> None:
        """複製進去；全部好了才用正式的名稱。做不成就拿掉，什麼都不留。"""
        final = Path(folder, PYTHON_FOLDER)
        staged = temporary_path(final)
        try:
            staged.mkdir()
            self._at = staged
            self._copy(staged, cancelled, progress)
            staged.rename(final)
            self._at = final
        except (OSError, Refused) as exc:
            self._remove()
            raise exc if isinstance(exc, Refused) else Refused("python_copy") from exc

    def _copy(
        self, to: Path, cancelled: Callable[[], bool], progress: Callable[[int], None]
    ) -> None:
        for rel, entry, is_dir in _walk(self._source, whole=False):
            if cancelled():
                raise Refused("cancelled")
            if is_dir:
                (to / rel).mkdir()
                self._made[rel] = ""
            else:
                self._write(to, rel, entry.read_bytes())
            progress(len(self._made))
        self._write(to, _IGNORED, b"*\n")

    def _write(self, to: Path, rel: str, data: bytes) -> None:
        # 先記再寫：寫到一半失敗的也要拿掉
        self._made[rel] = hashlib.sha256(data).hexdigest()
        _write_new(to / rel, data)

    def check(self) -> None:
        """設好權限之後再看一次：一個不多、一個不少、內容都一樣。"""
        try:
            found = {
                rel: "" if is_dir else hashlib.sha256(entry.read_bytes()).hexdigest()
                for rel, entry, is_dir in _walk(self._at or Path(), whole=True)
            }
        except OSError as exc:
            raise Refused("folder_busy") from exc
        if found != self._made:
            raise Refused("folder_busy")

    def scan(self, path: str, **options: Any) -> ScanResult:
        """``CageKeeper.scan``，走訪之前先放。"""
        with self.working:
            return self._cages.scan(path, prepare=self.put, **options)

    def open_executable(self, scan: ScanResult, **options: Any) -> Grant:
        """``CageKeeper.open_executable``，權限設好之後再比一次。"""
        with self.working:
            grant = self._cages.open_executable(scan, verify=self.check, **options)
            self.kept = True
            return grant

    def take_away(self) -> str:
        """沒開成：拿掉自己放的。回還留著的位置，都拿掉了是空字串。"""
        with self.working:
            return "" if self.kept else self._remove()

    def _remove(self) -> str:
        if self._at is None or not self._at.exists():
            return ""
        return "" if self._empty(self._at, "") else str(self._at)

    def _empty(self, folder: Path, above: str) -> bool:
        """只刪自己放的，不跟著連結走；別人放的、換成連結的都留著。"""
        try:
            for entry in folder.iterdir():
                rel = f"{above}{entry.name}"
                if is_link(entry) or rel not in self._made:
                    continue
                if entry.is_dir():
                    self._empty(entry, f"{rel}/")
                else:
                    entry.unlink()
            folder.rmdir()
        except OSError:
            return False
        return True
