"""repo 裡的路徑段：哪些名稱可以拿來讀、顯示或交給 git（畫面、工具、快照與 RM 的 git 方法共用）.

名稱來自代理人寫得到的 index、tree 與工作區，Touka 可能跑在 Windows：

- ``is_safe_part``：單一安全段（``is_safe_segment``），而且 Windows 也是同一個名稱（不是保留名稱、
  沒有 ``:`` 等字元、結尾不是點或空白、沒有控制字元）。RM 的 git 方法每一段都要過這個（``.git``
  本身可以）。下載專案的 ``archive_names`` 也用這裡的判斷。
- ``split_repo_path``：repo 內的相對路徑，另外任何一段都不能是 ``.git``（含 NTFS 短名稱與
  macOS 忽略的字元）。
"""

from __future__ import annotations

import re
import unicodedata

from src.utils.isolation_policy import WINDOWS_RESERVED_NAMES, is_safe_segment

MAX_REPO_PATH_BYTES = 4096

_GIT_NAME = re.compile(r"\.git|git~\d+")
# HFS+ 比對名稱時忽略的字元（和 git 的 is_hfs_dotgit 同一份）
_HFS_IGNORED = frozenset("‌‍‎‏‪‫‬‭‮⁪⁫⁬⁭⁮⁯﻿")
_WINDOWS_BAD_CHARS = frozenset('<>:"|?*\\')
_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"{port}{n}" for port in ("COM", "LPT") for n in "0123456789¹²³"}
)


def folded_name(part: str) -> str:
    """Windows、macOS 當成同一個的寫法：NFC、去掉 HFS+ 忽略的字元、不分大小寫、去掉結尾點與空白."""
    text = "".join(ch for ch in unicodedata.normalize("NFC", part) if ch not in _HFS_IGNORED)
    return text.casefold().rstrip(" .")


def is_bad_part(part: str) -> bool:
    """Windows 不能用或會變成別的名稱的一段（保留名稱、``:`` 等字元、結尾點與空白、控制字元）."""
    if part in {"", ".", ".."} or part[-1] in " .":
        return True
    if any(ch in _WINDOWS_BAD_CHARS or unicodedata.category(ch) == "Cc" for ch in part):
        return True
    return part.split(".", 1)[0].rstrip(" ").upper() in _RESERVED_NAMES


def is_git_name(part: str) -> bool:
    """``.git`` 與 Windows、macOS 當成同一個的寫法（含 NTFS 短名稱 ``git~1``）."""
    return _GIT_NAME.fullmatch(folded_name(part)) is not None


def is_safe_part(part: str) -> bool:
    """一段名稱可以安全地接在路徑後面（Windows 上也不會變成別的東西）."""
    return (
        isinstance(part, str)
        and is_safe_segment(part)
        and not is_bad_part(part)
        and part.split(".", 1)[0].casefold() not in WINDOWS_RESERVED_NAMES
    )


def split_repo_path(path: str | bytes) -> tuple[str, ...] | None:
    """``/`` 分隔的 repo 內相對路徑拆成段落；不是 UTF-8、太長、有一段不安全或是 ``.git`` 回 None."""
    if isinstance(path, bytes):
        try:
            path = path.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not path or len(path.encode("utf-8", "surrogatepass")) > MAX_REPO_PATH_BYTES:
        return None
    parts = tuple(path.split("/"))
    if all(is_safe_part(part) and not is_git_name(part) for part in parts):
        return parts
    return None
