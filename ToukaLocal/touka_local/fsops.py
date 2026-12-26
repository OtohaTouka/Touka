"""檔案操作的合約與真實作（ADR-0312）。規則都寫在別處，這裡只負責碰磁碟。"""

from __future__ import annotations

import contextlib
import hashlib
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

Clock = Callable[[], float]

TEMPORARY_SUFFIX: Final = ".new"
_PREVIOUS_SUFFIX: Final = ".old"
_INVALID: Final = 22
_READ_BYTES: Final = 1024**2
# 附加的紀錄一行最長多少：指令與輸入內容 16 KiB，跳脫後最多三倍，加上路徑
_LONGEST_LINE: Final = 256 * 1024
# 雲端佔位檔：內容不在這台電腦上，一碰就開始下載
PLACEHOLDER_ATTRIBUTES: Final = stat.FILE_ATTRIBUTE_OFFLINE | 0x40000 | 0x400000


@dataclass(frozen=True)
class EntryInfo:
    """一個檔案或資料夾的狀態，不跟隨連結。"""

    is_dir: bool
    size: int
    mtime_ns: int
    is_reparse: bool
    is_hidden: bool
    # 硬連結數（ADR-0353 PR 3b）：檔案不是 1 就可能是別處檔案的另一個入口；讀不到時 CPython 給 0
    links: int = 1


class LookFs(Protocol):
    """看一個資料夾要用到的。"""

    def lstat(self, path: str) -> EntryInfo | None:
        """目標不存在時回傳 None，不跟隨連結。"""

    def children(self, path: str) -> list[str]:
        """資料夾裡的名稱。"""

    def read(self, path: str, limit: int) -> bytes:
        """讀檔案開頭。"""


class ReadFs(LookFs, Protocol):
    """走訪用的唯讀檔案操作（ADR-0353 PR 4e）。"""

    def digest(self, path: str, size: int, beat: Callable[[], None]) -> str:
        """開頭這麼多的 SHA-256。一段一段讀，每一段之前叫 ``beat``（可以丟例外停下來）。"""


class Fs(ReadFs, Protocol):
    """小幫手會用到的檔案操作。``rename`` 和 ``create_new`` 都不能覆蓋既有的檔案。"""

    def mkdir(self, path: str) -> None:
        """建立資料夾，已存在就丟 FileExistsError。"""

    def create_new(self, path: str, data: bytes) -> None:
        """建立新檔，已存在就丟 FileExistsError。"""

    def rename(self, source: str, destination: str) -> None:
        """改名或搬移，目的地已存在就丟 FileExistsError。"""


class Trash(Protocol):
    """回收桶。回傳 ``ok``、``aborted`` 或 ``failed``。"""

    def send(self, path: str) -> str:
        """丟一項到回收桶。"""


class RealFs:
    """Windows 上的實作。"""

    def lstat(self, path: str) -> EntryInfo | None:
        """目標不存在時回傳 None。"""
        try:
            result = os.lstat(path)
        except (FileNotFoundError, NotADirectoryError):
            return None
        attributes = result.st_file_attributes
        return EntryInfo(
            is_dir=stat.S_ISDIR(result.st_mode),
            size=result.st_size,
            mtime_ns=result.st_mtime_ns,
            is_reparse=bool(
                attributes & (stat.FILE_ATTRIBUTE_REPARSE_POINT | PLACEHOLDER_ATTRIBUTES)
            )
            or stat.S_ISLNK(result.st_mode),
            is_hidden=bool(attributes & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM)),
            links=result.st_nlink,
        )

    def children(self, path: str) -> list[str]:
        """資料夾裡的名稱，排序過。"""
        return sorted(child.name for child in Path(path).iterdir())

    def mkdir(self, path: str) -> None:
        """建立資料夾，已存在就失敗。"""
        Path(path).mkdir()

    def create_new(self, path: str, data: bytes) -> None:
        """建立新檔，已存在就失敗。"""
        with Path(path).open("xb") as handle:
            handle.write(data)

    def read(self, path: str, limit: int) -> bytes:
        """讀檔案開頭。"""
        with Path(path).open("rb") as handle:
            return handle.read(limit)

    def digest(self, path: str, size: int, beat: Callable[[], None]) -> str:
        """開頭這麼多的 SHA-256。"""
        with Path(path).open("rb") as handle:
            return digest_of_parts(handle.read, size, beat)

    def rename(self, source: str, destination: str) -> None:
        """Windows 上目的地已存在時會失敗，不會覆蓋（``Path.replace`` 才會）。"""
        Path(source).rename(destination)


def digest_of_parts(read: Callable[[int], bytes], size: int, beat: Callable[[], None]) -> str:
    """一段一段讀，最多 ``size``：一直變長的檔也讀得完。"""
    digest = hashlib.sha256()
    while size > 0:
        beat()
        data = read(min(size, _READ_BYTES))
        if not data:
            break
        digest.update(data)
        size -= len(data)
    return digest.hexdigest()


def temporary_path(path: Path) -> Path:
    """寫到一半的暫存檔。"""
    return path.with_name(f"{path.name}{TEMPORARY_SUFFIX}")


def previous_path(path: Path) -> Path:
    """換檔時暫時留著的舊內容。"""
    return path.with_name(f"{path.name}{_PREVIOUS_SUFFIX}")


def durable_write_text(path: Path, text: str) -> None:
    """寫自己的設定與紀錄：暫存檔落盤，舊檔改名留著，新檔改名就位，再刪舊檔。

    能覆蓋的改名被能力邊界禁掉了，所以要分這幾步。當機在中間時正式檔不在，
    ``read_durable_text`` 會改讀已經落盤的暫存檔；改名失敗時把舊檔放回去，內容不變。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = temporary_path(path)
    previous = previous_path(path)
    # 上次當機留下的暫存檔是唯一的一份，先收回來才不會被這次截斷
    if temporary.exists() and not path.exists():
        temporary.rename(path)
    with temporary.open("w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    previous.unlink(missing_ok=True)
    had_previous = path.exists()
    if had_previous:
        path.rename(previous)
    try:
        temporary.rename(path)
    except OSError:
        if had_previous:
            previous.rename(path)
        else:
            # 沒有正式檔時暫存檔會被當成已經寫好的內容
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)
        raise
    # 新內容已經就位，舊檔刪不掉只是下次再清
    with contextlib.suppress(OSError):
        previous.unlink(missing_ok=True)


def durable_replace_text(path: Path, text: str) -> None:
    """``durable_write_text``，失敗時正式檔還是舊內容、也不留暫存檔（版本指標，ADR-0358）。

    防毒同時開著兩個檔時，就位與放回去可能都失敗，舊內容只剩改了名的那份：再放一次。還是放不回去，
    暫存檔就是唯一讀得到的一份，不能刪。
    """
    temporary = temporary_path(path)
    if temporary.exists() and not path.exists():
        # 上次當機留下的唯一一份：收不回來就停在這裡，下面才能放心刪暫存檔
        temporary.rename(path)
    try:
        durable_write_text(path, text)
    except OSError:
        previous = previous_path(path)
        if not path.exists() and previous.exists():
            previous.rename(path)
        temporary.unlink(missing_ok=True)
        raise


def read_durable_text(path: Path) -> str:
    """讀 ``durable_write_text`` 寫的檔；正式檔不在就讀暫存檔。"""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return temporary_path(path).read_text(encoding="utf-8")


def append_line(path: Path, line: bytes) -> None:
    """接一行、落盤（跑過什麼的紀錄，ADR-0353 PR 4c-2）。

    上次寫到一半、沒有換行的那一截先切掉：留著的話，這一行會接在它後面，兩行都讀不懂。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab+") as handle:
        size = handle.seek(0, os.SEEK_END)
        start = max(0, size - _LONGEST_LINE)
        handle.seek(start)
        last = handle.read().rfind(b"\n")
        if last < 0 and start:
            raise OSError(_INVALID, "no line end", str(path))
        handle.truncate(start + last + 1)
        handle.write(line + b"\n")
        handle.flush()
        os.fsync(handle.fileno())


def whole_lines(path: Path) -> Iterator[bytes]:
    """一行一行讀，不含換行；結尾寫到一半的不算。沒有這個檔就是沒有。"""
    if not path.exists():
        return
    with path.open("rb") as handle:
        for line in handle:
            if line.endswith(b"\n"):
                yield line[:-1]


def keep_newest(folder: Path, count: int, *, besides: Path) -> None:
    """``besides`` 以外，資料夾裡只留最近改過的幾個檔；刪不掉的下次再刪。"""
    if folder.exists():
        others = [file for file in folder.iterdir() if file != besides]
        others.sort(key=lambda file: file.stat().st_mtime, reverse=True)
        for old in others[count:]:
            with contextlib.suppress(OSError):
                old.unlink()


def set_aside(path: Path) -> None:
    """讀不懂的檔改名留著（``.broken``，只留最近一份），之後存檔才不會蓋掉。"""
    kept = path.with_name(f"{path.name}.broken")
    kept.unlink(missing_ok=True)
    path.rename(kept)


def read_official_text(path: Path) -> str:
    """只讀正式檔，不改讀暫存檔：寫到一半的內容不能當成已經寫好（租約，ADR-0353 PR 3c-1）。"""
    return path.read_text(encoding="utf-8")


def remove_official(path: Path) -> None:
    """刪掉正式檔與殘留：寫不進結束紀錄、或讀不到時人按了收回（租約，ADR-0353 PR 3c-1）。

    正式檔不在就是沒有；殘留的暫存檔一起刪，下一次寫檔才不會把它改名回來。
    """
    path.unlink(missing_ok=True)
    discard_leftovers(path)


def discard_leftovers(path: Path) -> None:
    """刪掉 ``durable_write_text`` 留下的暫存檔與舊檔。

    正式檔不在時一定要先刪：下一次寫檔會先把殘留的暫存檔改名成正式檔。
    """
    for leftover in (temporary_path(path), previous_path(path)):
        leftover.unlink(missing_ok=True)


# --- 版本資料夾與啟動檔：安裝程式和一鍵更新共用（ADR-0358）---


def is_link(path: Path) -> bool:
    """連結或 junction。"""
    return path.is_symlink() or path.is_junction()


def remove_tree(folder: Path) -> None:
    """刪資料夾，不跟著連結走；unlink 只刪連結本身（junction 也是），指向的內容不動。"""
    if is_link(folder):
        folder.unlink()
        return
    for entry in folder.iterdir():
        if not is_link(entry) and entry.is_dir():
            remove_tree(entry)
        else:
            entry.unlink()
    folder.rmdir()


def clear(path: Path) -> None:
    """檔案、資料夾、連結都刪掉；本來就沒有也可以。"""
    if is_link(path) or path.is_dir():
        remove_tree(path)
    elif path.exists():
        path.unlink()


def write_synced(file: Path, data: bytes) -> None:
    """寫完就落盤：斷電後不能是「指標換好了、檔案是空的」。"""
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _present(path: Path) -> bool:
    return is_link(path) or path.exists()


def _put_back(old: Path, folder: Path) -> None:
    if _present(old) and not _present(folder):
        old.rename(folder)


def place_files(folder: Path, files: Mapping[str, bytes]) -> None:
    """寫好整份才換上，舊的先改名留著（叫的人或 ``clean_up`` 刪）；沒換上就中斷時改回來。"""
    staged, old = temporary_path(folder), previous_path(folder)
    # 上次斷在兩次改名之間的話，那是唯一的一份，不能刪
    _put_back(old, folder)
    clear(staged)
    clear(old)
    for name, data in files.items():
        write_synced(staged / name, data)
    try:
        if _present(folder):
            folder.rename(old)
        staged.rename(folder)
    except BaseException:
        _put_back(old, folder)
        raise
