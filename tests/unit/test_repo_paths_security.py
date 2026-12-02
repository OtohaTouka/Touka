"""repo 裡的路徑段（``utils/repo_paths.py``）：畫面、工具、快照與 RM 的 git 方法共用.

名稱來自代理人寫得到的 index、tree 與工作區，Touka 可能跑在 Windows：每一段都要是單一安全段、
Windows 上也是同一個名稱；repo 內的路徑另外任何一段都不能是 ``.git``（含 NTFS 短名稱、結尾點與
空白、macOS 忽略的字元）。下載專案的 ``archive_names`` 用同一套判斷
（``test_project_download_security``）。
"""

from __future__ import annotations

import pytest
from src.utils import repo_paths
from src.utils.isolation_policy import WINDOWS_RESERVED_NAMES, is_skill_segment
from src.utils.repo_paths import MAX_REPO_PATH_BYTES, is_safe_part, split_repo_path


@pytest.mark.parametrize("part", ["a.txt", ".git", ".gitignore", "用戶", "a b", "pack-1.idx"])
def test_safe_parts(part):
    assert is_safe_part(part)


@pytest.mark.parametrize(
    "part",
    [
        "", ".", "..", "a/b", "a\\b", "a\0b", " a", "a ", "a.", "C:", "a:b", "con", "CON.txt",
        "nul", "com1", "lpt9.log", "conin$", "com¹", "a<b", "a|b", "a?b", 'a"b', "a*b", "a\x01b",
        "a\nb",
    ],
)
def test_unsafe_parts(part):
    assert not is_safe_part(part)


def test_one_list_of_windows_reserved_names():
    """保留名稱只有一份（``isolation_policy.WINDOWS_RESERVED_NAMES``）；技能名稱也用同一份."""
    assert {"com0", "lpt0", "conin$", "conout$", "com¹", "lpt³"} <= WINDOWS_RESERVED_NAMES
    assert not hasattr(repo_paths, "_RESERVED_NAMES")
    assert not is_safe_part("COM0.txt") and not is_skill_segment("lpt0")


@pytest.mark.parametrize(
    "path", ["GI7E2A~1/config", "src/PROGRA~1", "docs/abcdef~12.TXT", "ENV~1", "a~3.md"]
)
def test_segments_shaped_like_short_names_are_refused(path):
    """Windows 的 8.3 短名（含雜湊型 ``GIxxxx~1``）可能是 ``.git`` 或 ``.env`` 的別名：長得像就拒絕."""
    assert split_repo_path(path) is None


@pytest.mark.parametrize("path", ["a~b", "notes~", "~1", "x~1.longext", "abcdefg~1"])
def test_ordinary_tildes_are_kept(path):
    assert split_repo_path(path) == (path,)


def test_repo_paths_are_split():
    assert split_repo_path("src/app.py") == ("src", "app.py")
    assert split_repo_path(b"docs/\xe8\xaa\xaa\xe6\x98\x8e.md") == ("docs", "說明.md")


@pytest.mark.parametrize(
    "path",
    [
        "", "/abs", "a//b", "a/", "../x", "a/../b", "./a", "a\\b", "c:x", "a/CON",
        ".git/config", "sub/.git/hooks/x", ".GIT/x", "git~1/config", ".git./x", ".git /x",
        ".g\u200cit/x", b"\xff\xfe", "x" * (MAX_REPO_PATH_BYTES + 1),
        ".g\u0131t/config",  # ı 若被 Windows 當成 I
    ],
)
def test_unsafe_repo_paths_are_refused(path):
    assert split_repo_path(path) is None
