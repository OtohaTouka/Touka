"""核心檔案操作 (Core File Operations).

本模組提供受沙盒保護的原子檔案操作。
所有操作必須通過 `_enforce_root_bound` 校驗，確保路徑不跳出指定的根目錄邊界 (Root Bound)。
校驗之後的開檔與走訪都不跟隨連結（``utils.no_follow``）：校驗和開檔之間路上某一段被換成連結，
或走訪時遇到代理人自己建的連結，都不會讀寫到根外面（ADR-0292 決定 12）。
個人空間的根是 ``ZonePath``，讀寫刪列找都經 proxy 的區內方法（ADR-0293）。

改檔（ADR-0363）：讀檔、比對、寫檔、記帳都在同一個函式裡做完、中間不 ``await``，同一則回覆裡
同時跑的動作不會互相蓋掉。讀寫都不轉換換行（``file_text``）。讀、列、搜尋在另一個執行緒跑；
同一個檔的讀和改照叫的順序一個一個來（``_queue``）。
"""

from __future__ import annotations

import asyncio
import contextvars
import errno
import functools
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePath, PurePosixPath
from typing import TYPE_CHECKING, Any
from weakref import WeakValueDictionary

from memory_server.tools.file_journal import FileChange, as_journal, digest
from memory_server.tools.file_op_args import (
    NOT_FOUND,
    PERMISSION_DENIED,
    FileOpRefusedError,
    as_flag,
    refuse,
    whole_number,
)
from memory_server.tools.file_search import DEFAULT_LIMIT, Grep, Window, run_find
from memory_server.tools.file_text import (
    BOM,
    FileText,
    is_binary,
    line_window,
    refuse_binary,
)
from memory_server.utils.drive_bound import same_drive
from memory_server.utils.no_follow import (
    LINK_REFUSED_MESSAGE,
    LIST_HIDDEN,
    PROJECTS_CLOSED,
    LinkRefusedError,
    WalkReport,
    ensure_no_links,
    iter_regular_files,
    lstat_no_follow,
    read_bytes_no_follow,
    remove_no_follow,
    tree_lines,
    write_text_no_follow,
)
from memory_server.utils.zone_paths import (
    ZonePath,
    ZoneSegmentError,
    current_roots,
    space_closed_to,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

    from memory_server.protocols import IImageSink
    from memory_server.tools.file_journal import FileJournal

    type _Action = Callable[..., Awaitable[str]]

logger = logging.getLogger(__name__)

# 讀進來處理的檔案最多多大（和 PDF 的上限一樣）；再大就請模型用指令看一部分
MAX_READ_BYTES = 50 * 1024 * 1024
# 同時讀幾個檔；一則回覆可以一次讀很多個，其他的排隊，記憶體才不會疊起來。用自己的執行緒：
# 按停止之後還在讀的也算在內
MAX_PARALLEL_READS = 2
_READERS = ThreadPoolExecutor(max_workers=MAX_PARALLEL_READS, thread_name_prefix="touka-read")
IN_PLACE = object()  # ``core_read`` 的 ``in_place``
_QUEUES: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


class PathGuardError(Exception):
    """路徑安全守衛異常：當嘗試存取沙盒外的路徑時拋出。"""
    pass


def _reason(error: Exception) -> str:
    """給模型看的原因；系統錯誤的全文帶著絕對路徑，只留說明."""
    return error.strerror if isinstance(error, OSError) and error.strerror else str(error)


def _explained(doing: str) -> Callable[[_Action], _Action]:
    """動作丟的例外換成一句錯誤；``doing`` 裡的 ``{}`` 是路徑."""

    def wrap(action: _Action) -> _Action:
        @functools.wraps(action)
        async def run(*args: Any, **kwargs: Any) -> str:
            what = doing.format(args[0] if args else kwargs.get("path"))
            try:
                return await action(*args, **kwargs)
            except FileOpRefusedError as e:
                return e.result
            except LinkRefusedError:
                logger.warning("Refused %s: the path goes through a link", what)
                reason = LINK_REFUSED_MESSAGE
            except (PathGuardError, ZoneSegmentError) as e:
                logger.warning("Refused %s: %s", what, e)
                reason = str(e)
            except Exception as e:
                logger.exception("Error %s", what)
                reason = _reason(e)
            return f"Error: {what}: {reason}"

        return run

    return wrap


def _enforce_root_bound(
    target_path_str: str, root_bound_str: str, root_is_real: bool = False
) -> Path:
    """強制路徑主權邊界校驗 (SSOT 安全機制).

    確保 target_path 絕對不會逃逸出 root_bound 的範圍。

    Args:
        target_path_str (str): 欲存取的目標路徑（相對或絕對）。
        root_bound_str (str): 獲授權的根目錄邊界（絕對路徑）。
        root_is_real (bool): 呼叫端已查過根本身沒有連結、傳的是解析後的真實路徑（代理人的
            專案）；這裡再解析不同，就是查過之後才換成連結。

    Returns:
        Path: 解析後安全且位於邊界內的實體絕對路徑。

    Raises:
        PathGuardError: 當偵測到路徑逃逸或路徑無效時。
        LinkRefusedError: ``root_is_real`` 時根已經變成連結。
    """
    if not root_bound_str:
        msg = "Empty root bound."
        raise PathGuardError(msg)

    root = Path(root_bound_str).resolve()
    # 查過之後根被換成連結時，解析結果是連結另一端：和呼叫端查過的真實路徑比對（ADR-0292 決定 12）
    if root_is_real and root != Path(root_bound_str).absolute():
        raise LinkRefusedError(
            errno.ELOOP, "Root became a symbolic link or junction", root_bound_str
        )

    if not target_path_str or target_path_str.strip() in [".", "/"]:
        return root

    # 解析之前先比對磁碟或分享開頭：Windows 解析 \\主機\分享 時會先連出去（sec-9 PR 1b）。
    # 根是相對路徑、對應的磁碟機或跨磁碟的連結時，字面和解析後的磁碟不同，兩個都算
    if not (same_drive(target_path_str, root_bound_str) or same_drive(target_path_str, str(root))):
        msg = "Cross-drive forbidden."
        raise PathGuardError(msg)

    try:
        target = Path(target_path_str)
        target = (root / target).resolve() if not target.is_absolute() else target.resolve()
    except Exception as e:
        msg = "Invalid path."  # 原因裡有絕對路徑
        raise PathGuardError(msg) from e

    try:
        if not target.is_relative_to(root):
            msg = "Path escape detected."
            raise PathGuardError(msg)
    except ValueError as e:
        msg = "Cross-drive forbidden."
        raise PathGuardError(msg) from e

    return target


def drive_target(path: str, root: ZonePath, resource_proxy: Any) -> ZonePath:
    """個人空間裡的目標（ADR-0293）：相對路徑接在根底下，``..`` 最多回到根.

    絕對路徑照字面在根底下才收（不解析連結）。

    Raises:
        PathGuardError: 越出根（``..`` 或根外面的絕對路徑）。
        ZoneSegmentError: 名稱不能當一段。
    """
    escape = "Path escape detected."
    if not path or path.strip() in {".", "/"}:
        return root
    if PurePath(path).is_absolute() or path.startswith(("/", "\\")):
        target = resource_proxy.zone_rel_from_abs(root, path)
        if target is None:
            raise PathGuardError(escape)
        return target
    try:
        return root.join_rel(path)
    except ZoneSegmentError as e:
        if ".." in re.split(r"[\\/]", path):
            raise PathGuardError(escape) from e
        raise


def _place(
    path: str, root_bound: str | ZonePath, root_is_real: bool, resource_proxy: Any
) -> Path | ZonePath:
    """檔案動詞的目標：個人空間見 ``drive_target``，其他照 ``_enforce_root_bound``.

    根包住專用空間（例如整個工作區）時，裡面別的專案碰不到（ADR-0332）。
    """
    if isinstance(root_bound, ZonePath):
        return drive_target(path, root_bound, resource_proxy)
    target = _enforce_root_bound(path, root_bound, root_is_real)
    if space_closed_to(target, root_bound, current_roots()):
        refuse(
            "That is in the project space, where other projects keep their own folders. "
            "This project cannot read or change anything there.",
            PERMISSION_DENIED,
            "Do not retry with other paths. Ask the user to register that folder as a project "
            "of its own and work on it there.",
        )
    return target


def _queue(target: Path | ZonePath) -> asyncio.Lock:
    """這個檔的隊伍（全部對話共用）：先到先做，沒有人用就自己消失；名稱只差大小寫的排同一隊."""
    name = target.display() if isinstance(target, ZonePath) else str(target)
    return _QUEUES.setdefault(name.casefold(), asyncio.Lock())


async def _place_in_turn(
    path: str, root_bound: str | ZonePath, root_is_real: bool, resource_proxy: Any
) -> Path | ZonePath:
    """要改的檔：前面叫的讀都做完才回來；回來之後不 ``await``，就沒有別的讀或改插進來."""
    target = _place(path, root_bound, root_is_real, resource_proxy)
    async with _queue(target):
        return target


def _check_no_links(path: Path, resource_proxy: Any) -> None:
    """路上不能有連結；經 proxy 時讀不到狀態（EACCES）會先權限自癒再查一次."""
    if resource_proxy:
        resource_proxy.ensure_no_links(str(path))
    else:
        ensure_no_links(path)


def _not_a_file(path: Path | ZonePath, resource_proxy: Any) -> bool:
    """明顯不是一般檔案（不存在或是資料夾）.

    讀不到狀態時回 False，交給之後的開檔報錯（經 proxy 的開檔會權限自癒）。個人空間的最後一段
    是連結時也回 False：讀寫交給區內方法拒絕，刪除只刪連結本身。
    """
    if isinstance(path, ZonePath):
        return resource_proxy.zone_kind(path) in {"missing", "dir", "other"}
    try:
        return not path.is_file()
    except PermissionError:
        return False


def _read_bytes(target: Path | ZonePath, resource_proxy: Any, size: int = -1) -> bytes:
    """讀整個檔（``size`` 給了只讀開頭），不跟隨連結."""
    if isinstance(target, ZonePath):
        return resource_proxy.zone_read_binary(target, size)
    if resource_proxy:
        return resource_proxy.read_file_binary_no_follow(str(target), size)
    return read_bytes_no_follow(target, size)


def _read_whole(path: str, target: Path | ZonePath, resource_proxy: Any) -> bytes:
    """讀整個檔；超過 ``MAX_READ_BYTES`` 就拒絕，而且不會先讀完."""
    raw = _read_bytes(target, resource_proxy, MAX_READ_BYTES + 1)
    if len(raw) > MAX_READ_BYTES:
        refuse(
            f"'{path}' is too large (over {MAX_READ_BYTES // 1024**2} MB), "
            "so it was not read or changed.",
            hint="Use a command to look at or change the part you need.",
        )
    return raw


def _write(
    target: Path | ZonePath, content: str, resource_proxy: Any, *, append: bool = False
) -> None:
    """寫入或追加文字（換行照原文）、不跟隨連結；存不成 UTF-8 的在動到檔案之前就拒絕."""
    try:
        content.encode("utf-8")
    except UnicodeEncodeError:
        refuse("The text has half of a character (a lone surrogate), so it cannot be saved.")
    if isinstance(target, ZonePath):
        if append:
            resource_proxy.zone_append_text(target, content, newline="")
        else:
            resource_proxy.zone_write_text(target, content, newline="")
    elif resource_proxy and append:
        resource_proxy.append_file_text_no_follow(str(target), content, newline="")
    elif resource_proxy:
        resource_proxy.write_file_text_no_follow(str(target), content, newline="")
    else:
        write_text_no_follow(target, content, append=append, newline="")


def _regular_files(
    root: Path | ZonePath, skipped: frozenset[str], resource_proxy: Any, report: WalkReport
) -> Iterator[tuple[str, int]]:
    """``root`` 底下一般檔案的（相對 POSIX 路徑, 位元組數）；直接 I/O 時邊走邊給.

    不進入、不列出連結；路徑任一段在 ``skipped`` 就略過。同層依名稱排序，翻頁才接得上。
    """
    if isinstance(root, ZonePath):
        rows = resource_proxy.zone_stat_files(root, exclude_names=skipped)
        files = ((rel, size) for rel, size, _mtime in rows)
    elif resource_proxy:
        _check_no_links(root, resource_proxy)
        rows = resource_proxy.stat_files(str(root), exclude_names=skipped)
        files = ((rel, size) for rel, size, _mtime in rows)
    else:
        ensure_no_links(root)
        files = iter_regular_files(root, skipped, report)
    for rel, size in files:
        if not skipped.intersection(PurePosixPath(rel).parts):
            yield rel, size


def _missing_file(path: str) -> str:
    return f"Error: File not found or is a directory: {path}"


@_explained("reading file '{}'")
async def core_read(
    path: str, 
    root_bound: str | ZonePath, 
    offset: int = 0, 
    limit: int = -1, 
    resource_proxy: Any = None,
    root_is_real: bool = False,
    journal: Any = None,
    images: IImageSink | None = None,
    in_place: object = None,
    **_kwargs: Any
) -> str:
    """安全讀取檔案內容（換行一律顯示成 LF）.

    Args:
        path (str): 相對路徑。
        root_bound (str): 根目錄邊界。
        offset (int): 起始行數 (0-indexed)。
        limit (int): 讀取行數限制。
        resource_proxy (Any): 注入的 IResourceProxy。
        root_is_real (bool): 見 ``_enforce_root_bound``。
        journal (Any): 系統給的 ``FileJournal``。
        images (IImageSink | None): 系統給的收圖盒；圖片交給它，回它寫的那一行。
        in_place (object): 給 ``IN_PLACE`` 就不換執行緒；改這個檔的不是這個引擎、不會排隊時用
            （靈魂的檔）。模型的參數也會傳到這裡，所以只認這個物件。
        **_kwargs (Any): 其他參數。

    Returns:
        str: 檔案內容或錯誤訊息。
    """
    safe_path = _place(path, root_bound, root_is_real, resource_proxy)
    log = as_journal(journal)
    look = functools.partial(_shown, path, safe_path, offset, limit, resource_proxy, images)
    async with _queue(safe_path):
        if _not_a_file(safe_path, resource_proxy):
            return _missing_file(path)
        if in_place is IN_PLACE:
            shown, version = look()
        else:
            shown, version = await asyncio.get_running_loop().run_in_executor(
                _READERS, contextvars.copy_context().run, look
            )
        if log and version:  # 帳本只在事件迴圈這一邊記
            log.saw(safe_path, version)
    return shown


def _shown(
    path: str, target: Path | ZonePath, offset: int, limit: int, resource_proxy: Any,
    images: IImageSink | None,
) -> tuple[str, bytes | None]:
    """（給模型看的文字, 讀到的版本；沒看成是 None）：大檔要一陣子，在另一個執行緒跑."""
    raw = _read_whole(path, target, resource_proxy)
    taken = images.take(path, raw) if images is not None else None
    if taken is not None:  # notebook 看過也算看過，才能接著覆寫
        return taken, None if taken.startswith("Error") else digest(raw)
    refuse_binary(path, raw)
    text = FileText.decode(raw)
    start = max(0, offset)
    stop = None if limit == -1 else start + max(0, limit)
    content, total_lines = line_window(text.shown, start, stop)
    end = total_lines if stop is None else min(total_lines, stop)
    note = " (not valid UTF-8: unreadable bytes are replaced, editing is refused)"
    header = (
        f"--- Read {path} (Lines {start+1} to {end} of {total_lines}) ---"
        f"{note if text.lossy else ''}\n"
    )
    return header + content, digest(raw)


def _refuse_stale(log: FileJournal | None, target: Path | ZonePath, raw: bytes, path: str) -> None:
    """這段對話看過之後被別人改過的檔案不覆寫."""
    if log and log.changed_elsewhere(target, raw):
        refuse(
            f"'{path}' was changed since you last read it, so it was not overwritten.",
            hint="Read it again, then redo the change.",
        )


def _addition(path: str, before: bytes | None, content: str) -> str:
    """要接在後面的文字：換行照檔案原本的；不是 UTF-8 文字的檔案不接."""
    if before is None:
        return content
    refuse_binary(path, before)
    text = FileText.decode(before)
    text.refuse_lossy(path)
    return text.fit(content)


def _replacement(before: bytes | None, content: str) -> str:
    """覆寫後的整個內容：換行與 BOM 照檔案原本的；原本不是 UTF-8 文字就照給的寫."""
    if before is None or is_binary(before):
        return content
    text = FileText.decode(before)
    if text.lossy:
        return content
    return text.with_body(text.fit(content.removeprefix(BOM) if text.bom else content))


@_explained("writing file '{}'")
async def core_write(
    path: str, 
    root_bound: str | ZonePath, 
    content: str, 
    mode: str = 'w', 
    resource_proxy: Any = None,
    root_is_real: bool = False,
    journal: Any = None,
    create_only: bool = False,
    **_kwargs: Any
) -> str:
    """安全寫入檔案 (支援新建與追加).

    Args:
        path (str): 相對路徑。
        root_bound (str): 根目錄邊界。
        content (str): 內容。
        mode (str): 'w' (複寫) 或 'a' (追加)。
        resource_proxy (Any): 注入的 IResourceProxy。
        root_is_real (bool): 見 ``_enforce_root_bound``。
        journal (Any): 系統給的 ``FileJournal``。
        create_only (bool): 檔案已經存在就拒絕。
        **_kwargs (Any): 其他參數。

    Returns:
        str: 執行結果。
    """
    if not isinstance(content, str):
        refuse("'content' must be text.")
    log = as_journal(journal)
    safe_path = await _place_in_turn(path, root_bound, root_is_real, resource_proxy)
    exists = not _not_a_file(safe_path, resource_proxy)
    if exists and create_only:
        refuse(
            f"'{path}' already exists; create_only refuses to overwrite.",
            hint="Use mode=overwrite to replace it, or edit for in-place changes.",
        )
    before = _read_whole(path, safe_path, resource_proxy) if exists else None
    if mode == 'a':
        written = _addition(path, before, content)
        _write(safe_path, written, resource_proxy, append=True)
        after = (before or b"").decode("utf-8") + written
        action = "Appended to"
    else:
        if before is not None:
            _refuse_stale(log, safe_path, before, path)
        written = after = _replacement(before, content)
        _write(safe_path, written, resource_proxy)
        action = "Wrote to"
    if log:
        log.wrote(safe_path, before, after, whole=mode != 'a')
    kept = "\r\n" in written and "\r\n" not in content
    return f"Success: {action} {path}{' (kept its CRLF line endings)' if kept else ''}"


def _change_file(
    path: str,
    target: Path | ZonePath,
    resource_proxy: Any,
    journal: Any,
    change: Callable[[FileText], tuple[str, int, int]],
) -> FileChange:
    """讀、改、寫、記帳一次做完；``change`` 回（新內容, 改在第幾行, 改了幾處），不改就丟拒絕."""
    raw = _read_whole(path, target, resource_proxy)
    refuse_binary(path, raw)
    text = FileText.decode(raw)
    text.refuse_lossy(path)
    body, line, places = change(text)
    done = FileChange(text.with_body(text.body), text.with_body(body), line, places)
    _write(target, done.after, resource_proxy)
    log = as_journal(journal)
    if log:
        log.changed(target, raw, done)
    return done


def _line_of(text: str, index: int) -> int:
    return len(f"{text[:index]}x".splitlines())


def _match_lines(text: str, old: str) -> tuple[int, list[int]]:
    """（出現幾次, 前十個在第幾行）；重疊的也算，``aaa`` 裡的 ``aa`` 是兩次."""
    starts, index = [], text.find(old)
    while index != -1 and len(starts) < 10:
        starts.append(index)
        index = text.find(old, index + 1)
    count = max(text.count(old), len(starts) + (index != -1))
    return count, [_line_of(text, start) for start in starts]


def _replaced(
    path: str, text: FileText, old_str: str, new_str: str, *, everywhere: bool
) -> tuple[str, int, int]:
    """替換後的內容；不是剛好一個地方時，沒有說要全部替換就拒絕."""
    old, new = text.fit(old_str), text.fit(new_str)
    if old == new:
        refuse(
            f"{path} uses CRLF line endings and edit keeps them, so this would change nothing.",
            hint="Use a command to change the line endings of a file.",
        )
    count, lines = _match_lines(text.body, old)
    if not count:
        missing = f"String '{old_str}' not found in {path}."
        if text.mixed and "\n" in old_str:
            refuse(
                f"{missing} The file mixes line endings (CRLF and LF), "
                "so lines may not join as shown.",
                hint="Edit one line at a time.",
            )
        refuse(missing)
    if count > 1 and not everywhere:
        shown = ", ".join(map(str, lines)) + (", ..." if count > len(lines) else "")
        refuse(
            f"The text to replace appears {count} times in {path} (lines {shown}).",
            hint="Include more of the surrounding text, or set replace_all to change every match.",
        )
    return text.body.replace(old, new), lines[0], text.body.count(old)


@_explained("replacing in '{}'")
async def core_str_replace(
    path: str, 
    root_bound: str | ZonePath, 
    old_str: str, 
    new_str: str, 
    resource_proxy: Any = None,
    root_is_real: bool = False,
    replace_all: Any = False,
    journal: Any = None,
    **_kwargs: Any
) -> str:
    """精確尋找並替換檔案中的字串；出現不只一次時要 ``replace_all`` 才換.

    Args:
        path (str): 檔案路徑。
        root_bound (str): 邊界。
        old_str (str): 舊字串。
        new_str (str): 新字串。
        resource_proxy (Any): 注入的 IResourceProxy。
        root_is_real (bool): 見 ``_enforce_root_bound``。
        replace_all (Any): 每一處都換。
        journal (Any): 系統給的 ``FileJournal``。
        **_kwargs (Any): 其他參數。

    Returns:
        str: 執行結果。
    """
    if not isinstance(old_str, str) or not isinstance(new_str, str):
        refuse("'old_str' and 'new_str' must be text.")
    if not old_str:
        refuse("The text to replace is empty.")
    if old_str == new_str:
        refuse("The new text is the same as the old text, so there is nothing to change.")
    safe_path = await _place_in_turn(path, root_bound, root_is_real, resource_proxy)
    if _not_a_file(safe_path, resource_proxy):
        return f"Error: File not found: {path}"
    everywhere = as_flag(replace_all)
    done = _change_file(
        path, safe_path, resource_proxy, journal,
        lambda text: _replaced(path, text, old_str, new_str, everywhere=everywhere),
    )
    where = f" ({done.places} places)" if done.places > 1 else ""
    return f"Success: Replaced '{old_str}' in {path}{where}"


def _inserted(text: FileText, line: int, addition: str) -> tuple[str, int, int]:
    """把文字插成第 ``line`` 行（超過檔尾就接在最後）；自成一行，不黏到前後."""
    newline = "\r\n" if text.windows else "\n"
    lines = text.body.splitlines(keepends=True)
    index = min(len(lines), line - 1)
    if index == len(lines) and lines and lines[-1].splitlines() == [lines[-1]]:
        lines[-1] += newline  # 最後一行沒有換行
    added = text.fit(addition)
    lines.insert(index, added if added.endswith("\n") else added + newline)
    return "".join(lines), index + 1, 1


@_explained("inserting into '{}'")
async def core_insert(
    path: str,
    root_bound: str | ZonePath,
    line: Any,
    text: str,
    resource_proxy: Any = None,
    root_is_real: bool = False,
    journal: Any = None,
    **_kwargs: Any,
) -> str:
    """在第 ``line`` 行插入文字（參數同 ``core_str_replace``）."""
    if not isinstance(text, str):
        refuse("'text' must be text.")
    number = max(1, whole_number("line", line, 0))
    safe_path = await _place_in_turn(path, root_bound, root_is_real, resource_proxy)
    if _not_a_file(safe_path, resource_proxy):
        refuse(
            f"File not found: {path}",
            NOT_FOUND,
            "Use write with mode=create_only to create it first.",
        )
    done = _change_file(
        path, safe_path, resource_proxy, journal,
        lambda content: _inserted(content, number, text),
    )
    return f"Success: Inserted text at line {done.line} of {path}"


@_explained("undoing in '{}'")
async def core_undo(
    path: str,
    root_bound: str | ZonePath,
    resource_proxy: Any = None,
    root_is_real: bool = False,
    journal: Any = None,
    **_kwargs: Any,
) -> str:
    """復原這段對話對這個檔最近一次的 ``str_replace`` 或 ``insert``."""
    log = as_journal(journal)
    safe_path = await _place_in_turn(path, root_bound, root_is_real, resource_proxy)
    before = log.undoable(safe_path) if log else None
    if log is None or before is None:
        refuse(
            f"There is no edit or insert of '{path}' in this conversation that can be undone.",
            NOT_FOUND,
            "Only the latest one is kept, until Touka restarts, and not if it is too large. "
            "Read the file, then edit it to fix it.",
        )
    missing = _not_a_file(safe_path, resource_proxy)
    now = b"" if missing else _read_whole(path, safe_path, resource_proxy)
    if missing or log.changed_since_edit(safe_path, now):
        refuse(
            f"'{path}' was changed since that edit, so undoing it would lose the change.",
            hint="Read the file, then edit it to fix it.",
        )
    _write(safe_path, before, resource_proxy)
    log.undone(safe_path, now, before)
    return f"Success: Reverted last edit for {path}."


@_explained("deleting file '{}'")
async def core_delete(
    path: str, 
    root_bound: str | ZonePath, 
    resource_proxy: Any = None, 
    root_is_real: bool = False,
    journal: Any = None,
    **_kwargs: Any
) -> str:
    """安全刪除檔案."""
    safe_path = await _place_in_turn(path, root_bound, root_is_real, resource_proxy)
    if _not_a_file(safe_path, resource_proxy):
        return f"Error: File not found: {path}"
    if isinstance(safe_path, ZonePath):
        resource_proxy.zone_remove_file(safe_path, missing_ok=False)
    elif resource_proxy:
        resource_proxy.remove_file_no_follow(str(safe_path))
    else:
        remove_no_follow(safe_path)
    log = as_journal(journal)
    if log:
        log.forget(safe_path)
    return f"Success: Deleted {path}"


@_explained("listing {}")
async def core_list(
    path: str, 
    root_bound: str | ZonePath, 
    max_depth: int = 2, 
    resource_proxy: Any = None, 
    exclude: frozenset[str] = frozenset(),
    root_is_real: bool = False,
    **_kwargs: Any
) -> str:
    """以 Tree 結構列出目錄內容（exclude：額外隱藏的名稱，預設不額外隱藏；連結只列名稱、不進入）."""
    return await asyncio.to_thread(
        _listed, path, root_bound, max_depth, resource_proxy, exclude, root_is_real
    )


def _listed(
    path: str, root_bound: str | ZonePath, max_depth: int, resource_proxy: Any,
    exclude: frozenset[str], root_is_real: bool,
) -> str:
    safe_path = _place(path, root_bound, root_is_real, resource_proxy)
    if isinstance(safe_path, ZonePath):
        return "\n".join(resource_proxy.zone_list(safe_path, max_depth, exclude=exclude))
    _check_no_links(safe_path, resource_proxy)

    if resource_proxy and hasattr(resource_proxy, "list_directory"):
        lines = resource_proxy.list_directory(str(safe_path), max_depth, exclude=exclude)
        return "\n".join(lines)

    # 沒有 proxy（專案工具）：走訪本身不跟隨連結、代理人資料夾剪掉（ADR-0332）
    if not safe_path.is_dir():
        return f"Error: Directory not found: {path}"
    tree = tree_lines(safe_path, max_depth, LIST_HIDDEN | exclude)
    return "\n".join([f"📁 {path or '/'}:", *tree])


_FIND_SKIPPED = frozenset({'.git', 'node_modules', '__pycache__'})
_GREP_SKIPPED = _FIND_SKIPPED | {'.next', 'out', 'dist', 'build'}


class _SearchArea:
    """搜尋的範圍：根，或根底下的一個資料夾或檔案；略過的資料夾不能當起點."""

    def __init__(
        self,
        root_bound: str | ZonePath,
        path: object,
        skipped: frozenset[str],
        resource_proxy: Any,
        root_is_real: bool,
    ) -> None:
        self.root = self.start = _place("", root_bound, root_is_real, resource_proxy)
        self.skipped = skipped
        self.proxy = resource_proxy
        self.report = WalkReport()
        self.prefix: tuple[str, ...] = ()
        start = str(path or "")
        if start:
            self.start = _place(start, root_bound, root_is_real, resource_proxy)
            self.prefix = self._prefix()
        # 走訪比的是名稱、起點自己不會被比到；``.`` 開頭的不分大小寫，另一種寫法也擋
        hidden = {name.casefold() for name in skipped if name.startswith(".")}
        if any(part in skipped or part.casefold() in hidden for part in self.prefix):
            refuse(
                f"'{start}' is in a folder that is not searched.",
                hint="Read a file there directly with read or list.",
            )
        if self.prefix and not isinstance(self.start, ZonePath):
            _check_no_links(self.start, resource_proxy)  # 讀不到狀態的先自癒，才看得出是不是檔案
        # 起點是連結或其他東西時當成資料夾走訪，走訪會拒絕
        self.is_file = bool(self.prefix) and not _not_a_file(self.start, resource_proxy)
        if self.prefix and not self.is_file and self._is_missing():
            refuse(f"'{start}' does not exist.", NOT_FOUND)

    def _prefix(self) -> tuple[str, ...]:
        """起點相對根的段落."""
        if isinstance(self.start, ZonePath):
            return self.start.relative_parts(self.root)
        if not self.start.is_relative_to(self.root):  # 兩次解析之間，根被換成連結
            message = "Root became a symbolic link or junction"
            raise LinkRefusedError(errno.ELOOP, message, str(self.root))
        return self.start.relative_to(self.root).parts

    def _is_missing(self) -> bool:
        if isinstance(self.start, ZonePath):
            return self.proxy.zone_kind(self.start) == "missing"
        return lstat_no_follow(self.start) is None

    def _file_size(self) -> int:
        """起點是一個檔案時的位元組數."""
        if isinstance(self.start, ZonePath):
            handle, info = self.proxy.zone_open_read(self.start)
            handle.close()
        else:
            info = lstat_no_follow(self.start)
        return info.st_size if info else 0

    def files(self) -> Iterator[tuple[str, int]]:
        """（相對根的 POSIX 路徑, 位元組數）."""
        if self.is_file:
            yield "/".join(self.prefix), self._file_size()
            return
        for rel, size in _regular_files(self.start, self.skipped, self.proxy, self.report):
            yield "/".join((*self.prefix, rel)), size

    def noted(self, result: str) -> str:
        """走訪時略過了專用空間就在結果後面說（ADR-0332）."""
        left_out = ["/".join((*self.prefix, rel)) for rel in self.report.projects]
        return "\n".join([result, *(f"({rel}/ [{PROJECTS_CLOSED}])" for rel in left_out)])

    def read(self, rel: str, size: int) -> bytes:
        """讀一個檔的開頭；走訪之後才換成連結的讀不到."""
        parts = rel.split("/")
        zone = isinstance(self.root, ZonePath)
        target = self.root.child(*parts) if zone else self.root.joinpath(*parts)
        return _read_bytes(target, self.proxy, size)


async def _search(work: Callable[[threading.Event], str]) -> str:
    """在另一個執行緒找，不擋住其他請求；沒有人在等了（例如按停止）就叫它停."""
    stop = threading.Event()
    try:
        return await asyncio.to_thread(work, stop)
    finally:
        stop.set()


@_explained("finding files")
async def core_find(
    pattern: str, 
    root_bound: str | ZonePath, 
    resource_proxy: Any = None, 
    exclude: frozenset[str] = frozenset(),
    root_is_real: bool = False,
    path: str = "",
    limit: Any = DEFAULT_LIMIT,
    offset: Any = 0,
    **_kwargs: Any
) -> str:
    """按檔名模式在邊界內搜尋檔案（exclude：額外略過的名稱；path：只找這個資料夾）.

    比對方式同 ``root.rglob(pattern)``；不進入、也不列出連結。
    """
    window = Window.of(limit, offset)
    area = _SearchArea(root_bound, path, _FIND_SKIPPED | exclude, resource_proxy, root_is_real)
    return area.noted(await _search(lambda stop: run_find(pattern, window, area.files(), stop)))


@_explained("executing grep")
async def core_grep(
    query: str, 
    root_bound: str | ZonePath, 
    resource_proxy: Any = None, 
    exclude: frozenset[str] = frozenset(),
    root_is_real: bool = False,
    path: str = "",
    **options: Any
) -> str:
    """在所有文本檔案中搜尋（exclude：額外略過的名稱；不進入、不讀連結）.

    ``path`` 只找這個資料夾或檔案；``options`` 是 ``regex``、``case_sensitive``、``glob``、
    ``context``、``limit``、``offset``（``file_search.Grep``），其他鍵不看。
    """
    area = _SearchArea(root_bound, path, _GREP_SKIPPED | exclude, resource_proxy, root_is_real)
    found = await _search(lambda stop: Grep.of(query, options).run(area.files(), area.read, stop))
    return area.noted(found)
