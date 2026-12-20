"""用把手看檔案（ADR-0353 PR 4e）：真的 NTFS，只動 tmp_path，**不建身分、不跑籠子裡的程式**。

CI 只有 Linux，這些在本機跑，結果附在審查資料裡；規則在 test_local_helper_cage_files.py。
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import sys
from pathlib import Path

import pytest
from touka_local.cage_files import CageFiles
from touka_local.cage_folder import CHANGE, LOOK, READ, new_cage_name, permission_table
from touka_local.errors import InUse
from touka_local.executable_scan import scan_folder
from touka_local.fsops import RealFs
from touka_local.winapi import current_user_sid

if sys.platform == "win32":
    import _winapi

    from touka_local.cage_api import WindowsCageApi

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="只測真 Windows")


_HIDDEN = 0x2


def _long(path: Path | str) -> str:
    return "\\\\?\\" + str(path)


class Place:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.api = WindowsCageApi()
        table = permission_table(current_user_sid(), new_cage_name(), self.api.canonical)
        self.files = CageFiles(self.api, table, sleep=lambda _seconds: None)

    def put(self, rel: str, data: bytes = b"x") -> Path:
        path = Path(_long(self.root / rel))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def scan(self, fs, **options):
        return scan_folder(str(self.root), fs=fs, clock=lambda: 0.0, pathext=(".EXE",), **options)


@pytest.fixture
def place(tmp_path: Path) -> Place:
    root = tmp_path / "work"
    root.mkdir()
    return Place(root)


def test_both_ways_of_looking_see_the_same_tree(place) -> None:
    """開放時用路徑看、之後用把手看：不一樣的話，什麼都沒變也會一直提醒。"""
    place.put(".git/config", b"[core]\n\thooksPath = .husky\n")
    place.put(".git/hooks/post-checkout", b"1")
    place.put(".git/HEAD")
    place.put(".husky/pre-commit", os.urandom(3_000_000))
    place.put("store/objects")
    place.put("store/refs")
    place.put("store/config", b"[alias]\nx = !y\n")
    place.put("名稱/捷徑.lnk", b"")
    hidden = place.put(".vscode/tasks.json")
    assert ctypes.windll.kernel32.SetFileAttributesW(str(hidden), _HIDDEN)
    before, now = place.scan(RealFs()), place.scan(place.files, opened=lambda _path: "")
    assert before.auto_run == now.auto_run
    assert len(now.auto_run) == 6
    assert before.entries_seen == now.entries_seen


def test_a_path_longer_than_windows_usually_takes(place) -> None:
    rel = "/".join(["d" * 60] * 6) + "/git.exe"
    data = b"long"
    place.put(rel, data)
    (item,) = place.scan(place.files, opened=lambda _path: "").auto_run
    assert (item.rel, item.sha256) == (rel.replace("/", "\\"), hashlib.sha256(data).hexdigest())


def test_a_junction_is_never_followed(place, tmp_path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "git.exe").write_bytes(b"x")
    _winapi.CreateJunction(str(outside), str(place.root / "link"))
    assert place.files.lstat(str(place.root / "link")).is_reparse
    # 列完名稱才換掉的：從裡面那一項問到的位置就不一樣
    assert place.files.lstat(str(place.root / "link" / "git.exe")).is_reparse


def test_a_program_writing_to_it_does_not_stop_the_look(place) -> None:
    path = place.put("git.exe", b"abc")
    with path.open("r+b") as writing:
        writing.write(b"xyz")
        writing.flush()
        digest = place.files.digest(str(place.root / "git.exe"), 3, lambda: None)
    assert digest == hashlib.sha256(b"xyz").hexdigest()


def test_the_look_does_not_stop_a_program_either(place) -> None:
    path = place.put("git.exe", b"abc")
    with place.api.open_item(str(place.root / "git.exe"), READ) as item:
        with path.open("r+b") as writing:
            writing.write(b"xyz")
        path.rename(path.with_name("moved.exe"))
        assert item.read(10) == b"xyz"
        path.with_name("moved.exe").unlink()
    assert not path.with_name("moved.exe").exists()


def test_a_file_nobody_else_may_read_is_not_mistaken_for_gone(place) -> None:
    path = place.put("git.exe", b"abc")
    handle = _winapi.CreateFile(str(path), 0x80000000, 0, _winapi.NULL, 3, 0, _winapi.NULL)
    try:
        # 看一眼不受影響
        assert place.files.lstat(str(place.root / "git.exe")).size == 3
        with pytest.raises(InUse):
            place.files.read(str(place.root / "git.exe"), 10)
    finally:
        _winapi.CloseHandle(handle)


def test_a_file_being_deleted_counts_as_gone(place) -> None:
    """還有人開著的時候，列得到、打不開；Windows 說的是「拒絕存取」。"""
    path = place.put("git.exe", b"abc")
    # DELETE 權限、關掉就刪（舊的刪法：把手都關了才真的不見）
    flags = 0x04000000
    first = _winapi.CreateFile(str(path), 0x80010000, 7, _winapi.NULL, 3, flags, _winapi.NULL)
    second = _winapi.CreateFile(str(path), 0x80000000, 7, _winapi.NULL, 3, 0, _winapi.NULL)
    try:
        _winapi.CloseHandle(first)
        assert place.files.children(str(place.root)) == ["git.exe"]
        with pytest.raises(FileNotFoundError), place.api.open_item(str(path)[4:], LOOK):
            pass
        assert place.files.lstat(str(path)[4:]) is None
        assert place.scan(place.files, opened=lambda _path: "").auto_run == ()
    finally:
        _winapi.CloseHandle(second)


def test_two_folders_that_look_the_same_are_both_followed(place) -> None:
    other = ".hus\u212ay"
    place.put(".git/config", f"[core]\nhooksPath = {other}\n".encode())
    place.put(".husky/pre-commit", b"1")
    place.put(f"{other}/pre-commit", b"2")
    found = place.scan(place.files, opened=lambda _path: "").auto_run
    assert {item.rel for item in found} == {
        ".git\\config",
        ".husky\\pre-commit",
        f"{other}\\pre-commit",
    }


def test_a_folder_opened_to_everyone_is_noticed(place) -> None:
    place.put("sub/x")
    with place.api.open_item(str(place.root / "sub"), CHANGE) as item:
        item.set_permissions(f"D:P(A;OICI;FA;;;{current_user_sid()})(A;;FR;;;WD)")
    assert "WD" in place.files.opened(str(place.root / "sub"))


def test_listing_a_folder_keeps_only_the_names(place) -> None:
    """名稱再長、結尾是點的也照原樣；路徑本身不留著（每一項都留的話，記憶體會撐爆）。"""
    place.put("sub/dot.")
    place.put("sub/aux")
    assert sorted(place.files.children(str(place.root / "sub"))) == ["aux", "dot."]
    assert len(place.api.children(str(place.root / "sub"), 1)) == 1


def test_a_path_too_long_for_windows_is_not_mistaken_for_gone(place) -> None:
    with pytest.raises(OSError) as caught:
        place.files.lstat(str(place.root) + "\\d" * 20_000)
    assert not isinstance(caught.value, FileNotFoundError)
