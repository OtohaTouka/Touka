"""用把手看檔案（ADR-0353 PR 4e）：真的 NTFS，只動 tmp_path，**不建身分、不跑籠子裡的程式**。

CI 只有 Linux，這些在本機跑，結果附在審查資料裡；規則在 test_local_helper_cage_files.py。
後半是靈魂直接看（ADR-0353 決定 6 的修訂）。
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import subprocess
import sys
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from touka_local.cage_files import CageFiles, look_at
from touka_local.cage_folder import CHANGE, LOOK, PEEK, READ, new_cage_name, permission_table
from touka_local.cages import Cage
from touka_local.errors import InUse, Linked, Refused
from touka_local.executable_scan import scan_folder
from touka_local.fsops import RealFs
from touka_local.protocol import MAX_PICTURE_BYTES
from touka_local.winapi import current_user_sid

if TYPE_CHECKING:
    from collections.abc import Iterator

    from touka_local.cage_files import CageView

if sys.platform == "win32":
    import _winapi
    import msvcrt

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


def test_the_folder_above_is_swapped_before_the_content_is_read(place, tmp_path) -> None:
    """核對完、讀之前，上一層換成連結：讀到的是外面的，不能算成裡面的。"""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "git.exe").write_bytes(b"outside")
    place.put("sub/git.exe", b"inside")
    sub = place.root / "sub"
    path = str(sub / "git.exe")
    assert not place.files.lstat(path).is_reparse
    sub.rename(place.root / "moved")
    _winapi.CreateJunction(str(outside), str(sub))
    # 用路徑開的話真的會走到外面
    assert Path(path).read_bytes() == b"outside"
    for look in (
        lambda: place.files.read(path, 100),
        lambda: place.files.digest(path, 7, lambda: None),
        lambda: place.files.opened(path),
    ):
        with pytest.raises(Linked):
            look()
    sub.rmdir()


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


# --- 靈魂直接看（ADR-0353 決定 6 的修訂）------------------------------------


@contextmanager
def _looking(place: Place) -> Iterator[CageView]:
    root = str(place.root)
    with place.api.open_item(root, PEEK) as item:
        cage = Cage(new_cage_name(), root, item.volume, item.file)
    with look_at(place.api, cage, root) as view:
        yield view


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    folder = tmp_path / "outside"
    folder.mkdir()
    (folder / "a.txt").write_bytes(b"outside")
    return folder


def _turn_in_place(folder: Path, target: Path) -> None:
    """空資料夾原地變成 junction：不刪、不改名，拿著它的把手還是有效。"""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(
        kernel32.CreateFileW(str(folder), 0x0100, 7, None, 3, 0x02200000, None)
    )
    real, shown = (f"\\??\\{target}".encode("utf-16-le"), str(target).encode("utf-16-le"))
    names = real + b"\0\0" + shown + b"\0\0"
    sizes = (0, len(real), len(real) + 2, len(shown))
    head = b"".join(size.to_bytes(2, "little") for size in sizes)
    data = (0xA0000003).to_bytes(4, "little") + (len(head) + len(names)).to_bytes(4, "little")
    data += head + names
    done = ctypes.c_ulong()
    ok = kernel32.DeviceIoControl(
        handle, 0x000900A4, data, len(data), None, 0, ctypes.byref(done), None
    )
    error = ctypes.get_last_error()
    kernel32.CloseHandle(handle)
    assert ok, error


def test_a_soul_sees_what_is_there(place) -> None:
    place.put("sub/a.txt", b"inside")
    place.put("b.bin", b"12345")
    root = str(place.root)
    with _looking(place) as view:
        assert view.children(root) == ["b.bin", "sub"]
        assert view.children(f"{root}\\sub") == ["a.txt"]
        assert view.lstat(root).is_dir
        assert view.lstat(f"{root}\\b.bin").size == 5
        # 靈魂寫的大小寫不一定和磁碟上一樣
        assert view.read(f"{root}\\SUB\\A.TXT", 100) == b"inside"
        assert view.lstat(f"{root}\\none") is None
        assert view.lstat(f"{root}\\b.bin\\x") is None


def test_links_on_the_way_and_at_the_end(place, outside) -> None:
    place.put("sub/a.txt", b"inside")
    link = place.root / "link"
    _winapi.CreateJunction(str(outside), str(link))
    with _looking(place) as view:
        for path in (link, link / "a.txt"):
            assert view.lstat(str(path)).is_reparse
        for look in (lambda: view.read(str(link / "a.txt"), 100), lambda: view.children(str(link))):
            with pytest.raises(Linked):
                look()
    link.rmdir()


def test_a_picture_larger_than_the_text_limit_is_read_in_one_go(place, outside) -> None:
    """看圖一次要到 4 MB（ADR-0399），以前最多 512 KB：一字不差，連結照樣不跟。"""
    picture = b"\x89PNG\r\n\x1a\n" + os.urandom(MAX_PICTURE_BYTES - 8)
    place.put("shots/out.png", picture)
    (outside / "out.png").write_bytes(picture)
    link = place.root / "link"
    _winapi.CreateJunction(str(outside), str(link))
    with _looking(place) as view:
        assert view.read(f"{place.root}\\shots\\out.png", MAX_PICTURE_BYTES + 1) == picture
        with pytest.raises(Linked):
            view.read(str(link / "out.png"), MAX_PICTURE_BYTES + 1)
    link.rmdir()


@pytest.mark.parametrize("how", [PEEK, LOOK, READ])
def test_windows_itself_stops_at_a_link_on_the_way(place, outside, how) -> None:
    """不靠打開之後再核對：路上有連結的，Windows 當場就不開。"""
    _winapi.CreateJunction(str(outside), str(place.root / "link"))
    with place.api.open_item(str(place.root), READ) as root:
        with pytest.raises(Linked), place.api.open_item("link\\a.txt", how, root):
            pass
        # 最後一段是連結的話，打開的是連結自己
        with place.api.open_item("link", how, root) as item:
            assert item.tag
    # 用完整路徑開會走過去
    with place.api.open_item(str(place.root / "link" / "a.txt"), how) as item:
        assert item.final == str(outside.resolve() / "a.txt")
    (place.root / "link").rmdir()


def test_the_folder_above_is_swapped_while_we_look(place, outside) -> None:
    place.put("sub/a.txt", b"inside")
    sub = place.root / "sub"
    with _looking(place) as view:
        assert view.read(str(sub / "a.txt"), 100) == b"inside"
        sub.rename(place.root / "moved")
        _winapi.CreateJunction(str(outside), str(sub))
        # 用路徑開的話真的會走到外面
        assert (sub / "a.txt").read_bytes() == b"outside"
        assert view.lstat(str(sub / "a.txt")).is_reparse
        with pytest.raises(Linked):
            view.read(str(sub / "a.txt"), 100)
    sub.rmdir()


def test_the_folder_itself_is_moved_and_another_takes_its_name(tmp_path) -> None:
    """位置一字不差，但不是我們拿著的那一個。"""
    (tmp_path / "work").mkdir()
    place = Place(tmp_path / "work")
    place.put("a.txt", b"inside")
    path = str(place.root / "a.txt")
    with _looking(place) as view:
        place.root.rename(tmp_path / "moved")
        place.put("a.txt", b"another")
        for _ in range(2):
            with pytest.raises(Linked):
                view.read(path, 100)
        assert view.lstat(path).is_reparse
    with _looking(place) as view:
        assert view.read(path, 100) == b"another"


@pytest.mark.parametrize("which", ["empty", ""])
def test_an_empty_folder_turned_into_a_link_in_place(place, outside, which) -> None:
    """包含根目錄自己：裡面的程式清空之後就變得成。"""
    folder = place.root / which
    folder.mkdir(exist_ok=True)
    with _looking(place) as view, place.api.open_item(str(folder), READ) as held:
        _turn_in_place(folder, outside)
        assert os.listdir(folder) == ["a.txt"]
        assert held.names(10) == []
        assert view.lstat(str(folder / "a.txt")).is_reparse
        for look in (
            lambda: view.read(str(folder / "a.txt"), 100),
            lambda: view.children(str(folder)),
        ):
            with pytest.raises(Linked):
                look()
    if not which:
        with pytest.raises(Refused), _looking(place):
            pass
    folder.rmdir()


def test_a_second_name_for_a_file_outside(place, outside) -> None:
    os.link(outside / "a.txt", place.root / "a.txt")
    with _looking(place) as view:
        assert not view.lstat(str(place.root / "a.txt")).is_reparse
        with pytest.raises(Refused) as caught:
            view.read(str(place.root / "a.txt"), 100)
    assert caught.value.code == "hard_link"


def test_deleted_while_open(place) -> None:
    path = place.put("a.txt", b"inside")
    with place.api.open_item(str(place.root / "a.txt"), READ) as item:
        path.unlink()
        assert item.links() == 0
    with _looking(place) as view:
        assert view.lstat(str(place.root / "a.txt")) is None


def test_a_file_that_keeps_growing_is_read_up_to_the_limit(place) -> None:
    path = place.put("log.txt", b"1" * 10)
    with path.open("ab") as writing, _looking(place) as view:
        assert view.lstat(str(place.root / "log.txt")).size == 10
        writing.write(b"2" * 50)
        writing.flush()
        assert len(view.read(str(place.root / "log.txt"), 21)) == 21


def test_many_names_and_long_ones(place) -> None:
    names = [f"{'名' * 200}{number:04}" for number in range(700)] + ["dot."]
    for name in names:
        place.put(f"sub/{name}", b"")
    with _looking(place) as view:
        assert view.children(str(place.root / "sub")) == sorted(names)
    with place.api.open_item(str(place.root / "sub"), READ) as item:
        assert len(item.names(5)) == 5
        # 每次都從頭列，不是接著上一次
        assert len(item.names(1000)) == 701


def test_a_listing_that_fails_is_not_an_empty_list(place) -> None:
    """只有「沒有了」才算列完。"""
    place.put("a.txt")
    with (
        place.api.open_item(str(place.root / "a.txt"), READ) as item,
        pytest.raises(OSError) as caught,
    ):
        item.names(10)
    assert not isinstance(caught.value, FileNotFoundError)


# 拿著不放的另一個程式：要 Windows 在別人動它之前先問（oplock），然後不回答
_HOLDER = """
import ctypes, struct, sys, time
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateFileW.restype = kernel32.CreateEventW.restype = ctypes.c_void_p
handle = ctypes.c_void_p(
    kernel32.CreateFileW(sys.argv[1], 0x80000000, int(sys.argv[3]), None, 3, 0x42000000, None)
)
event = ctypes.c_void_p(kernel32.CreateEventW(None, 1, 0, None))
waiting = (ctypes.c_void_p * 4)(None, None, None, event.value)
kind = sys.argv[2]
asked = struct.pack("<HHII", 1, 12, 7, 1) if kind == "rwh" else b""
answer = ctypes.create_string_buffer(24)
code = {"rwh": 0x00090240, "level1": 0x00090000, "batch": 0x00090008}[kind]
kernel32.DeviceIoControl(
    handle, code, asked, len(asked), answer, 24 * bool(asked), None, ctypes.byref(waiting)
)
print(ctypes.get_last_error(), flush=True)
time.sleep(60)
"""


def _handles() -> int:
    """這支程式現在拿著幾個把手。"""
    count = ctypes.c_ulong()
    kernel32 = ctypes.WinDLL("kernel32")
    assert kernel32.GetProcessHandleCount(ctypes.c_void_p(-1), ctypes.byref(count))
    return count.value


@pytest.mark.parametrize("share", [0, 7])
@pytest.mark.parametrize("kind", ["rwh", "level1", "batch"])
def test_a_program_that_never_answers_does_not_keep_us(place, tmp_path, kind, share) -> None:
    place.put("a.txt", b"inside")
    path = str(place.root / "a.txt")
    script = tmp_path / "holder.py"
    script.write_text(_HOLDER, encoding="utf-8")
    command = [sys.executable, "-I", str(script), path, kind, str(share)]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as holder:
        try:
            # 997：要到了，等著被問
            assert holder.stdout.readline().strip() == "997"
            started = time.monotonic()
            with _looking(place) as view:
                assert view.lstat(path).size == 6
                with pytest.raises(InUse):
                    view.read(path, 100)
                # 已經被問過、還沒回答的時候也一樣
                assert view.lstat(path).size == 6
                assert view.children(str(place.root)) == ["a.txt"]
            # 新式的只管內容，看權限不用等它；舊式的連看權限都要等，所以直接說占著
            with nullcontext() if kind == "rwh" else pytest.raises(InUse):
                place.files.opened(path)
            assert place.files.lstat(path).size == 6
            assert time.monotonic() - started < 5
            # 沒回應的每一次，Windows 還是給了一個把手，也要關掉
            before = _handles()
            for _ in range(50):
                with pytest.raises(InUse), place.api.open_item(path, READ):
                    pass
            assert _handles() - before < 10
            assert holder.poll() is None
        finally:
            holder.kill()


def test_part_of_the_file_is_locked(place) -> None:
    path = place.put("a.txt", b"inside")
    with path.open("r+b") as mine:
        msvcrt.locking(mine.fileno(), msvcrt.LK_NBLCK, 6)
        with _looking(place) as view, pytest.raises(InUse):
            view.read(str(place.root / "a.txt"), 100)
        # 定期檢查算雜湊時：看不完，但不是占著（占著的會從頭再讀）
        with pytest.raises(OSError) as caught:
            place.files.digest(str(place.root / "a.txt"), 6, lambda: None)
        assert not isinstance(caught.value, (InUse, FileNotFoundError))
