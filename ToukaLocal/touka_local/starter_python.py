"""開放可以跑程式的資料夾時，順便放一份 Python 進去（ADR-0353 PR 6b）。

籠子裡的程式用不到電腦上裝的 Python，看得懂的指令又只能跑資料夾裡的 ``.exe``：沒有第一份，就連
``venv`` 都建不了。來源只認安裝程式放的那一份。用複製、不用硬連結：靈魂改得到資料夾裡的檔。
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Final

from touka_local.errors import Refused
from touka_local.fsops import RealFs, is_link, temporary_path

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from contextlib import AbstractContextManager

    from touka_local.cage_folder import Item

logger = logging.getLogger(__name__)

PYTHON_FOLDER: Final = "touka-python"
# 說明文件、測試、裝過的套件與它們的設定、編譯過的：跑程式用不到
_LEFT_OUT: Final = frozenset({"doc", "lib/test", "lib/site-packages", "scripts", "pip.ini"})
_COMPILED: Final = "__pycache__"
# 這個資料夾多半是 git clone：不讓 git 把它算進去
_IGNORED: Final = ".gitignore"
_RENAME_WAITS: Final = (0.2, 0.5, 1.0, 2.0)


def own_python(helper: Path, running: Path) -> Path | None:
    """安裝程式放的那一份（``python-<版本>``）；小幫手用別的 Python 跑（進階安裝）就沒有。"""
    inside = running.resolve().parent == helper.resolve() and running.name.startswith("python-")
    return running if inside and not is_link(running) else None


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


class Starter:
    """一次開放放的那一份。背景的工作拿著 ``working``。"""

    def __init__(self, source: Path, held: Callable[[str], AbstractContextManager[Item]]) -> None:
        """``held`` 不跟隨連結地打開資料夾，開著的時候換不掉（``CageKeeper.held``）。"""
        self._source = source
        self._held = held
        self._fs = RealFs()
        self._at: Path | None = None
        # 自己建的是哪一個（磁碟、檔案編號）：刪之前要對得上
        self._identity = (0, 0)
        # 自己放的：資料夾是空字串，檔案是內容的雜湊
        self._made: dict[str, str] = {}
        self.working = threading.Lock()
        # 開成了；收尾做完了（或開成了不用收）；正在複製
        self.kept = False
        self.over = False
        # 資料夾開放了（可能沒有放這一份，ADR-0383）
        self.opened = False
        self.copying = False

    def put(
        self, folder: str, *, cancelled: Callable[[], bool], progress: Callable[[int], None]
    ) -> None:
        """複製進去；全部好了才用正式的名稱。做不成就拿掉，什麼都不留。"""
        final = Path(folder, PYTHON_FOLDER)
        staged = temporary_path(final)
        self.copying = True
        try:
            # 只有自己的帳號進得去：不然別人能在中途把裡面換成連結，檔案就寫到別處
            staged.mkdir(mode=0o700)
            self._at = staged
            self._fill(staged, cancelled, progress)
            self._rename(staged, final)
            self._at = final
        except Refused:
            self._remove()
            raise
        except OSError as exc:
            # 路徑裡有使用者名稱，只記種類與代碼
            logger.warning("copying a Python failed: %s %s", type(exc).__name__, exc.errno)
            self._remove()
            raise Refused("python_copy") from exc
        finally:
            self.copying = False

    def _fill(
        self, staged: Path, cancelled: Callable[[], bool], progress: Callable[[int], None]
    ) -> None:
        """複製時一直拿著：它和上層都換不掉。拿著的時候也改不了名，所以放開才改。"""
        with self._held(str(staged)) as item:
            if item.tag or not item.is_dir:
                raise Refused("python_copy")
            self._identity = (item.volume, item.file)
            self._copy(staged, cancelled, progress)

    def _rename(self, staged: Path, final: Path) -> None:
        """剛寫好的檔可能正被防毒開著：改不了就等一下再試。"""
        for wait in _RENAME_WAITS:
            with contextlib.suppress(PermissionError):
                staged.rename(final)
                return
            time.sleep(wait)
        staged.rename(final)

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
        self._fs.create_new(str(to / rel), data)

    def placed(self, rel: str, sha256: str = "") -> bool:
        """檢查結果裡的這一項是不是自己剛放的；``sha256`` 有給就連內容一起比。"""
        top, _, inside = rel.replace("\\", "/").partition("/")
        if top != PYTHON_FOLDER or not self._made:
            return False
        made = self._made.get(inside) if inside else ""
        return made is not None and sha256 in ("", made)

    def check(self, cancelled: Callable[[], bool]) -> None:
        """設好權限之後再看一次：一個不多、一個不少、內容都一樣。"""
        found: dict[str, str] = {}
        try:
            for rel, entry, is_dir in _walk(self._at or Path(), whole=True):
                if cancelled():
                    raise Refused("cancelled")
                found[rel] = "" if is_dir else hashlib.sha256(entry.read_bytes()).hexdigest()
        except OSError as exc:
            raise Refused("folder_busy") from exc
        if found != self._made:
            raise Refused("folder_busy")

    def take_away(self, wait: float = -1) -> str:
        """沒開成：拿掉自己放的。回還留著的位置，都拿掉了是空字串。

        背景的工作還沒停就等它，最多 ``wait`` 秒（-1 是一直等）。
        """
        if not self.working.acquire(timeout=wait):
            return str(self._at or "")
        try:
            return "" if self.kept else self._remove()
        finally:
            self.over = True
            self.working.release()

    def _remove(self) -> str:
        if self._at is None:
            return ""
        try:
            with self._held(str(self._at)) as item:
                # 被換成連結或別的資料夾：不是自己建的，不進去
                if item.tag or (item.volume, item.file) != self._identity:
                    return str(self._at)
                self._empty(self._at, "")
            self._at.rmdir()
        except FileNotFoundError:
            return ""
        except OSError:
            return str(self._at)
        return ""

    def _empty(self, folder: Path, above: str) -> None:
        """只刪自己放的；``folder`` 已經開著、換不掉。不跟著連結走，刪不掉的、別人放的留著。"""
        for entry in list(folder.iterdir()):
            rel = f"{above}{entry.name}"
            if rel not in self._made:
                continue
            with contextlib.suppress(OSError):
                if self._made[rel]:
                    entry.unlink()
                    continue
                with self._held(str(entry)) as item:
                    if item.is_dir and not item.tag:
                        self._empty(entry, f"{rel}/")
                entry.rmdir()
