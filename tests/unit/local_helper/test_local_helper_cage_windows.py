"""籠子的資料夾權限（ADR-0353 PR 4b）：真的權限表，只動 tmp_path，**不建身分**。

識別碼從名稱算，權限表不要求身分存在。真的籠子在 Owner 同意的實測裡跑。CI 只有 Linux，
這些在本機跑，結果附在審查資料裡；規則與順序在 test_local_helper_cage.py。
"""

from __future__ import annotations

import ctypes
import os
import re
import struct
import subprocess
import sys
import tempfile
import threading
from typing import TYPE_CHECKING, Any

import pytest
from touka_local import grants as grants_module
from touka_local.cage_folder import (
    CHANGE,
    CHECK,
    HOLD,
    Progress,
    SharedFolder,
    cage_sid,
    item_check,
    lock_folder,
    new_cage_name,
    permission_table,
    place_to_run,
    tidy_folder,
)
from touka_local.cages import WHOLE_FOLDER, CageKeeper, OpenStopped, cage_is_ready
from touka_local.errors import InUse, Refused
from touka_local.exec_records import ExecRecords
from touka_local.fsops import RealFs, temporary_path
from touka_local.grants import Environment, GrantBook
from touka_local.starter_python import PYTHON_FOLDER, Starter
from touka_local.winapi import (
    acl_is_special,
    current_user_sid,
    expand_environment,
    real_location,
)

if sys.platform == "win32":
    import _winapi

    from touka_local.cage_api import WindowsCageApi

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from touka_local.cage_folder import Table

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="只測真 Windows")

_EVERYONE = "(A;ID;FA;;;WD)"


class Place:
    """一個測試用的資料夾，和它的開放版、收回版。"""

    def __init__(self, root: Path) -> None:
        self.api = WindowsCageApi()
        self.root = root
        user = current_user_sid()
        self.opened: Table = permission_table(user, new_cage_name(), self.api.canonical)
        self.closed: Table = permission_table(user, None, self.api.canonical)
        self.user = user
        # 上一層照磁碟第一層的預設：別的帳號也能修改，而且往下傳
        root.parent.mkdir(exist_ok=True)
        wide = self.opened.root.partition("(A;;")[0] + "(A;OICI;0x1301bf;;;AU)"
        self.put(root.parent, wide)
        (root / "sub").mkdir(parents=True)
        (root / "a.txt").write_text("a", encoding="utf-8")
        (root / "sub" / "b.txt").write_text("b", encoding="utf-8")

    def lock(self) -> None:
        lock_folder(self.api, str(self.root), self.opened, Progress(lambda _rel: None))

    def tidy(self) -> tuple[tuple[str, ...], int]:
        return tidy_folder(self.api, str(self.root), self.opened, self.closed)

    def text(self, path: Path) -> str:
        with self.api.open_item(str(path), CHANGE) as item:
            return item.permissions()

    def put(self, path: Path, text: str) -> None:
        with self.api.open_item(str(path), CHANGE) as item:
            item.set_permissions(text)

    def open_to_everyone(self, path: Path) -> None:
        self.put(path, self.opened.file + _EVERYONE)


def _open_to_delete(folder: Path) -> int:
    return _winapi.CreateFile(str(folder), 0x00010000, 7, _winapi.NULL, 3, 0x02000000, _winapi.NULL)


def _set_other_tag(folder: Path) -> None:
    """設一個不是微軟的重新剖析標籤（可以有內容、不代表別的名稱）。"""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(
        kernel32.CreateFileW(str(folder), 0x0100, 7, None, 3, 0x02200000, None)
    )
    data = struct.pack("<IHH16s4s", 0x10000042, 4, 0, b"touka-local-test", b"data")
    done = ctypes.c_ulong()
    ok = kernel32.DeviceIoControl(
        handle, 0x000900A4, data, len(data), None, 0, ctypes.byref(done), None
    )
    error = ctypes.get_last_error()
    kernel32.CloseHandle(handle)
    assert ok, error


@pytest.fixture
def place(tmp_path: Path) -> Iterator[Place]:
    made = Place(tmp_path / "work")
    yield made
    # pytest 之後要刪得掉
    subprocess.run(["icacls", str(made.root), "/reset", "/T", "/C", "/Q"], capture_output=True)


def test_every_item_reads_back_exactly_as_planned(place) -> None:
    outside = place.text(place.root.parent)
    place.lock()
    assert place.text(place.root) == place.opened.root
    assert place.text(place.root / "sub") == place.opened.folder
    assert place.text(place.root / "a.txt") == place.opened.file
    assert place.text(place.root / "sub" / "b.txt") == place.opened.file
    assert place.text(place.root.parent) == outside


def test_what_is_made_afterwards_matches_too(place) -> None:
    place.lock()
    (place.root / "sub" / "new").mkdir()
    (place.root / "sub" / "new" / "n.txt").write_text("n", encoding="utf-8")
    assert place.text(place.root / "sub" / "new") == place.opened.folder
    assert place.text(place.root / "sub" / "new" / "n.txt") == place.opened.file


def test_setting_one_item_does_not_reach_the_ones_below(place) -> None:
    before = place.text(place.root / "a.txt")
    place.put(place.root, place.opened.root)
    assert place.text(place.root / "a.txt") == before


def test_the_folder_cannot_be_swapped_while_it_is_held(place) -> None:
    with place.api.open_item(str(place.root), HOLD):
        for path in (place.root, place.root.parent):
            with pytest.raises(OSError, match=r"WinError (32|5)\b"):
                path.rename(path.with_name("elsewhere"))
        (place.root / "still.txt").write_text("x", encoding="utf-8")


def test_a_hard_link_stops_it_and_the_outside_name_keeps_its_permissions(place) -> None:
    outside = place.root.parent / "outside.txt"
    outside.write_text("o", encoding="utf-8")
    os.link(outside, place.root / "sub" / "link.txt")
    before = place.text(outside)
    with pytest.raises(Refused) as caught:
        place.lock()
    assert (caught.value.code, caught.value.detail) == ("hard_link", "sub\\link.txt")
    assert place.text(outside) == before


def test_a_junction_stops_it_and_is_never_followed(place) -> None:
    outside = place.root.parent / "outside"
    outside.mkdir()
    (outside / "o.txt").write_text("o", encoding="utf-8")
    _winapi.CreateJunction(str(outside), str(place.root / "j"))
    before = place.text(outside), place.text(outside / "o.txt")
    with pytest.raises(Refused) as caught:
        place.lock()
    assert (caught.value.code, caught.value.detail) == ("link", "j")
    # 整理時改的是連結自己，並請人留意
    assert "j" in place.tidy()[0]
    assert place.text(place.root / "j") == place.closed.folder
    assert (place.text(outside), place.text(outside / "o.txt")) == before
    (place.root / "j").rmdir()


def test_a_path_that_leads_elsewhere_is_noticed(place) -> None:
    """列完名稱之後，上一層被換成 junction。"""
    outside = place.root.parent / "outside"
    outside.mkdir()
    (outside / "b.txt").write_text("o", encoding="utf-8")
    before = place.text(outside / "b.txt")

    def swap(rel: str) -> None:
        if rel == "sub\\b.txt":
            (place.root / "sub").rename(place.root.parent / "moved")
            _winapi.CreateJunction(str(outside), str(place.root / "sub"))

    with pytest.raises(Refused) as caught:
        lock_folder(place.api, str(place.root), place.opened, Progress(swap))
    assert caught.value.code == "scan_changed"
    assert place.text(outside / "b.txt") == before
    (place.root / "sub").rmdir()


def test_a_file_someone_opened_for_writing_is_noticed(place) -> None:
    check = item_check(place.api, place.closed.owner)
    target = place.root / "a.txt"
    with target.open("rb"):
        check(str(target), "a.txt")
    with target.open("r+b"), pytest.raises(Refused) as caught:
        check(str(target), "a.txt")
    assert (caught.value.code, caught.value.detail) == ("in_use", "a.txt")


def test_a_private_folder_made_by_python_is_noticed(place) -> None:
    place.lock()
    private = tempfile.mkdtemp(dir=place.root)
    check = item_check(place.api, place.opened.owner, place.opened)
    check(str(place.root / "a.txt"), "a.txt")
    with pytest.raises(Refused) as caught:
        check(private, "private")
    assert caught.value.code == "folder_busy"


def test_tidying_takes_the_cage_out_everywhere(place) -> None:
    place.lock()
    place.open_to_everyone(place.root / "sub" / "b.txt")
    assert place.tidy() == (("sub\\b.txt",), 1)
    assert place.text(place.root) == place.closed.root
    assert place.text(place.root / "sub") == place.closed.folder
    assert place.text(place.root / "sub" / "b.txt") == place.closed.file


def test_a_second_name_inside_does_not_hide_a_file(place) -> None:
    place.lock()
    os.link(place.root / "a.txt", place.root / "sub" / "again.txt")
    place.open_to_everyone(place.root / "a.txt")
    assert place.tidy()[1] == 1
    assert place.text(place.root / "sub" / "again.txt") == place.closed.file


def test_a_name_outside_is_reported_and_left_alone(place) -> None:
    place.lock()
    outside = place.root.parent / "outside.txt"
    os.link(place.root / "a.txt", outside)
    before = place.text(outside)
    assert place.tidy() == (("a.txt",), 1)
    assert place.text(outside) == before
    outside.unlink()


def test_a_folder_dressed_up_as_a_link_is_still_tidied(place) -> None:
    """有內容的資料夾設得了非微軟的重新剖析標籤：看起來是連結，照路徑卻進得去。"""
    place.lock()
    _set_other_tag(place.root / "sub")
    place.open_to_everyone(place.root / "sub" / "b.txt")
    assert place.tidy() == (("sub\\b.txt",), 1)
    assert place.text(place.root / "sub" / "b.txt") == place.closed.file


def test_names_windows_would_rewrite_are_tidied_too(place) -> None:
    place.lock()
    odd = f"\\\\?\\{place.root}\\sub\\ends with a dot."
    os.mkdir(odd)
    with open(f"{odd}\\nul", "w", encoding="utf-8") as file:
        file.write("x")
    assert place.tidy() == ((), 0)
    with place.api.open_item(f"{place.root}\\sub\\ends with a dot.\\nul", CHANGE) as item:
        assert item.permissions() == place.closed.file
    os.unlink(f"{odd}\\nul")
    os.rmdir(odd)


def test_what_cannot_be_changed_is_reported_and_the_rest_is_done(place) -> None:
    place.lock()
    locked = place.root / "a.txt"
    # 擁有者自動有的權利也能被拿掉（OW）：這種連使用者自己都改不了
    place.put(locked, f"O:{place.user}D:PAI(A;;FA;;;SY)(A;;;;;OW)")
    assert place.tidy() == (("a.txt",), 1)
    assert place.text(place.root / "sub" / "b.txt") == place.closed.file
    locked.unlink()


@pytest.mark.parametrize("who", ["AC", "S-1-15-2-9"])
def test_what_leaves_you_out_is_still_tidied(place, who) -> None:
    """籠子建東西時可以不把使用者寫進權限表：擁有者只剩改權限的權利，還是要進得去、改得到。"""
    place.lock()
    inner = place.root / "hide" / "in"
    inner.mkdir(parents=True)
    (inner / "x.txt").write_text("x", encoding="utf-8")
    hidden = (inner / "x.txt", inner, place.root / "hide")
    for path in hidden:
        place.put(path, f"D:(A;;FA;;;{who})")
    with pytest.raises(PermissionError):
        (inner / "x.txt").read_text(encoding="utf-8")
    names, count = place.tidy()
    assert (set(names), count) == ({"hide", "hide\\in", "hide\\in\\x.txt"}, 3)
    for path in reversed(hidden):
        assert place.text(path) == (place.closed.file if path.suffix else place.closed.folder)


def test_permissions_windows_cannot_spell_out_are_still_closed(place) -> None:
    """Windows 收得下、卻轉不成文字的項目：看不懂也要改好、往裡面走，並請人留意。"""
    place.lock()
    everyone = bytes.fromhex("010100000000000100000000")
    entries = b"".join(
        struct.pack("<BBHI", kind, 3, 20, mask) + everyone
        for kind, mask in ((0, 0x1F01FF), (0x20, 1))
    )
    listed = struct.pack("<BBHHH", 2, 0, 8 + len(entries), 2, 0) + entries
    raw = struct.pack("<BBHIIII", 1, 0, 0x8004, 0, 0, 0, 20) + listed
    sub = place.root / "sub"
    with place.api.open_item(str(sub), CHANGE) as item:
        assert place.api.advapi32.SetKernelObjectSecurity(item._handle, 4, raw)
        assert item.permissions() == f"O:{place.user}D:(?)"
    place.open_to_everyone(sub / "b.txt")
    names, count = place.tidy()
    assert (set(names), count) == ({"sub", "sub\\b.txt"}, 2)
    assert place.text(sub) == place.closed.folder
    assert place.text(sub / "b.txt") == place.closed.file


def test_a_very_long_list_of_permissions_is_read_whole(place) -> None:
    """超過 4 KB 的權限表：讀得完，也換得掉。"""
    place.lock()
    many = "".join(f"(A;ID;FR;;;S-1-15-2-{number})" for number in range(11, 311))
    place.put(place.root / "a.txt", place.opened.file + many)
    assert place.text(place.root / "a.txt").count(";S-1-15-2-") == 301
    assert place.tidy() == (("a.txt",), 1)
    assert place.text(place.root / "a.txt") == place.closed.file


def test_a_name_too_long_for_windows_is_an_error_not_another_file(place) -> None:
    """長度欄位只有 16 位元：超過時不能繞一圈變成打開別的東西。"""
    # 繞一圈之後剛好是 a.txt 的長度
    name = str(place.root / "a.txt")
    longer = name + "x" * 32_768
    with pytest.raises(OSError) as caught, place.api.open_item(longer, CHANGE):
        pass
    assert caught.value.errno == 206


def test_a_folder_that_was_opened_up_is_reported(place) -> None:
    """別的帳號可能還拿著能改權限的把手：改好了也要說，因為它改得回去。"""
    place.lock()
    place.put(place.root / "sub", place.opened.folder + "(A;OICIID;FA;;;WD)")
    with place.api.open_item(str(place.root / "sub"), CHANGE) as late:
        assert place.tidy() == (("sub",), 1)
        late.set_permissions(place.opened.folder + "(A;OICIID;FA;;;WD)")
    assert place.text(place.root / "sub") != place.closed.folder


def test_the_integrity_label_is_left_alone(place) -> None:
    """籠子建的 exe 留著低完整性：人不小心執行時，它還是低完整性。"""
    target = place.root / "a.txt"
    subprocess.run(
        ["icacls", str(target), "/setintegritylevel", "L"], capture_output=True, check=True
    )
    place.lock()
    assert place.tidy() == ((), 0)
    shown = subprocess.run(["icacls", str(target)], capture_output=True, check=True).stdout
    assert b"Low" in shown or "低".encode("cp950") in shown


@pytest.mark.parametrize("stage", ["locked", "tidied", "half"])
def test_the_way_back_in_the_readme_works(place, stage) -> None:
    before = place.text(place.root / "sub" / "b.txt")
    assert ";AU)" in before
    if stage == "half":
        place.put(place.root, place.opened.root)
        place.put(place.root / "sub", place.opened.folder)
    else:
        place.lock()
    if stage == "tidied":
        place.tidy()
    done = subprocess.run(["icacls", str(place.root), "/reset"], capture_output=True)
    assert done.returncode == 0
    assert place.text(place.root / "sub" / "b.txt") == before


def test_a_long_path_is_handled(place) -> None:
    deep = f"\\\\?\\{place.root}"
    for _ in range(20):
        deep = f"{deep}\\{'d' * 60}"
        os.mkdir(deep)
    place.lock()
    with place.api.open_item(deep.removeprefix("\\\\?\\"), CHECK) as item:
        assert item.permissions() == place.opened.folder
    subprocess.run(
        ["cmd", "/c", "rmdir", "/s", "/q", f"\\\\?\\{place.root}\\{'d' * 60}"], check=True
    )


def test_the_numbers_are_the_ones_windows_gives_the_file(place) -> None:
    for path in (place.root, place.root / "a.txt"):
        info = path.stat()
        with place.api.open_item(str(path), HOLD) as item:
            assert item.file == info.st_ino
            assert item.volume == info.st_dev & 0xFFFFFFFF


def test_in_use_is_told_apart_from_unreadable(place) -> None:
    target = place.root / "a.txt"
    with target.open("r+b"), pytest.raises(InUse), place.api.open_item(str(target), CHECK):
        pass
    with pytest.raises(OSError) as caught, place.api.open_item(str(place.root / "none"), CHECK):
        pass
    assert not isinstance(caught.value, InUse)


def test_only_the_shared_folder_is_opened_to_the_cages(place) -> None:
    """設錯一層，配對的權杖就開放出去了：上一層與隔壁一個字都不能變。"""
    home = place.root
    secret = home / "pairing.json"
    secret.write_text("secret", encoding="utf-8")
    place.put(home, place.closed.root)
    untouched = [home.parent, home, secret, home / "sub", home / "sub" / "b.txt"]
    before = [place.text(path) for path in untouched]
    folder, file = home / "cage-python", home / "cage-python" / "one.py"
    for _ in range(2):
        shared = SharedFolder(place.api, folder, place.user, {"one.py": b"1"})
        assert shared.ready() == str(folder)
        try:
            assert [path.name for path in folder.iterdir()] == ["one.py"]
            assert [place.text(path) for path in untouched] == before
            for path in (folder, file):
                text = place.text(path)
                # 讀與執行；不能寫、不能刪、不能改權限
                assert text.count("S-1-15-2-2") == 1
                assert re.search(r";(0x1200a9|FRFX);;;S-1-15-2-2\)", text)
                assert text.startswith(f"O:{place.user}")
            # 開著的時候：讀得到，但不能改寫，也不能不分享地占住
            assert file.read_bytes() == b"1"
            with pytest.raises(PermissionError):
                file.open("r+b")
            for path in (folder, file):
                with pytest.raises(OSError, match="WinError 32"):
                    _winapi.CreateFile(str(path), 0x80000000, 0, _winapi.NULL, 3, 0x02000000, 0)
            with pytest.raises(OSError, match=r"WinError (32|5)\b"):
                folder.rename(home / "elsewhere")
        finally:
            shared._held.close()
        # 第二次：有人放了連結與多的檔
        _winapi.CreateJunction(str(home / "sub"), str(folder / "j"))
        (folder / "os.py").write_text("x", encoding="utf-8")
    assert (home / "sub" / "b.txt").read_text(encoding="utf-8") == "b"


def test_the_place_is_spelled_as_it_is_on_the_disk(place) -> None:
    inside = place.root / "sub"
    assert place_to_run(place.api, str(inside).upper()) == str(inside)
    _winapi.CreateJunction(str(inside), str(place.root / "j"))
    (inside / "deep").mkdir()
    # 連結本身、經過連結的、檔案、沒有的
    for wrong in ("j", "j\\deep", "a.txt", "gone"):
        with pytest.raises(Refused) as caught:
            place_to_run(place.api, f"{place.root}\\{wrong}")
        assert caught.value.code == "run_no_subfolder"
    (place.root / "j").rmdir()


# --- 整條走一遍：真的檔案系統與權限，只有建刪身分是假的 ---


class _Flow:
    def __init__(self, tmp_path: Path) -> None:
        self.work = tmp_path / "Comfy"
        (self.work / "custom_nodes").mkdir(parents=True)
        (self.work / "main.py").write_text("print()", encoding="utf-8")
        (self.work / "custom_nodes" / "node.py").write_text("x", encoding="utf-8")
        home = tmp_path / "home"
        home.mkdir()
        self.identities: set[str] = set()
        flow = self

        class Api(WindowsCageApi):
            def create_identity(self, name: str) -> str:
                flow.identities.add(name)
                return cage_sid(name)

            def delete_identity(self, name: str) -> None:
                flow.identities.discard(name)

        self.api, self.user = Api(), current_user_sid()
        names = (
            "profile",
            "windows",
            "programs",
            "program_data",
            "app_data",
            "local_app_data",
            "touka",
        )
        places = {name: str(tmp_path / "elsewhere" / name) for name in names}
        records = ExecRecords(home / "exec")
        self.book = GrantBook(
            home / "grants.json",
            fs=RealFs(),
            env=Environment(
                user_profile=places["profile"],
                windows_dir=places["windows"],
                program_files=(places["programs"],),
                program_data=places["program_data"],
                app_data=places["app_data"],
                local_app_data=places["local_app_data"],
                helper_dir=str(home),
                code_paths=(),
                touka_folder=places["touka"],
            ),
            drive_type=lambda _anchor: "fixed",
            exec_locations=lambda _path, _also=(): None,
            exec_records=records,
            cage_ready=cage_is_ready(self.api, self.user),
        )
        self.book.set_mount_roots([])
        self.now = 0.0
        self.keeper = CageKeeper(
            grants=self.book,
            records=records,
            api=self.api,
            user=self.user,
            clock=lambda: self.now,
            spawn=lambda work: work(),
        )

    def open(self, during: Callable[[int], None] = lambda _seen: None) -> None:
        options = {"pathext": (), "special_acl": acl_is_special, "cancelled": lambda: False}
        scan = self.keeper.scan(str(self.work), progress=lambda _seen: None, **options)
        self.keeper.open_executable(scan, online=True, progress=during, **options)

    def settle(self) -> None:
        for _ in range(3):
            self.keeper.tick()
            self.now += 60

    def text(self, path: Path) -> str:
        with self.api.open_item(str(path), CHANGE) as item:
            return item.permissions()


@pytest.fixture
def flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Flow]:
    # pytest 的暫存資料夾在 AppData 底下；這裡測的不是那條規則
    monkeypatch.setattr(grants_module, "SYSTEM_FOLDER_NAMES", frozenset())
    made = _Flow(tmp_path)
    yield made
    subprocess.run(
        ["icacls", str(made.work), "/reset", "/T", "/C", "/Q"], capture_output=True, check=False
    )


def test_opening_and_taking_back_on_a_real_folder(flow) -> None:
    flow.open()
    (grant,) = flow.book.grants()
    assert flow.book.snapshot()[1] == [(grant, True)]
    (cage,) = flow.book.cages()
    opened = permission_table(flow.user, cage.name, flow.api.canonical)
    assert flow.text(flow.work) == opened.root
    (flow.work / "custom_nodes" / "later.py").write_text("x", encoding="utf-8")
    flow.book.remove(grant.name)
    flow.settle()
    closed = permission_table(flow.user, None, flow.api.canonical)
    assert flow.text(flow.work) == closed.root
    for name in ("node.py", "later.py"):
        assert flow.text(flow.work / "custom_nodes" / name) == closed.file
    assert (flow.book.cages(), flow.identities) == ([], set())


def test_a_link_put_in_meanwhile_stops_a_real_opening(flow, tmp_path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "o.txt").write_text("o", encoding="utf-8")
    before = flow.text(outside), flow.text(outside / "o.txt")

    def slip(seen: int) -> None:
        if seen == 1 and not (flow.work / "j").exists():
            _winapi.CreateJunction(str(outside), str(flow.work / "j"))

    with pytest.raises(OpenStopped) as caught:
        flow.open(slip)
    flow.settle()
    assert caught.value.code == "link"
    assert (flow.text(outside), flow.text(outside / "o.txt")) == before
    assert (flow.book.grants(), flow.book.cages(), flow.identities) == ([], [], set())
    (flow.work / "j").rmdir()


# --- 放進去的那一份 Python（ADR-0353 PR 6b） ---


@pytest.fixture
def starter(flow, tmp_path) -> Starter:
    source = tmp_path / "python-3.14.10"
    (source / "Lib").mkdir(parents=True)
    (source / "python.exe").write_bytes(b"MZ")
    (source / "Lib" / "os.py").write_text("x", encoding="utf-8")
    return Starter(source, flow.keeper.held)


_FREE: dict[str, Any] = {"cancelled": lambda: False, "progress": lambda _seen: None}


def test_only_this_account_gets_in_while_a_python_is_put(flow, starter) -> None:
    """系統、系統管理員、擁有者；上一層給別的帳號的不往下傳，裡面的也一樣。"""
    starter.put(str(flow.work), **_FREE)
    top = flow.work / PYTHON_FOLDER
    inside = flow.text(top / "Lib" / "os.py")
    assert "D:P" in flow.text(top)
    for text in (flow.text(top), inside):
        who = set(re.findall(r"\(A;[^)]*;([^;)]+)\)", text))
        assert who <= {"SY", "BA", "OW", flow.user}


def test_a_folder_opens_with_a_python_in_it(flow, starter) -> None:
    options = {"pathext": (), "special_acl": acl_is_special, **_FREE}
    scan = flow.keeper.scan(str(flow.work), prepare=starter.put, **options)
    flow.keeper.open_executable(scan, online=True, verify=starter.check, **options)
    (cage,) = flow.book.cages()
    opened = permission_table(flow.user, cage.name, flow.api.canonical)
    assert flow.text(flow.work / PYTHON_FOLDER / "python.exe") == opened.file
    assert flow.text(flow.work / PYTHON_FOLDER) == opened.folder


def test_the_copy_and_the_folders_above_cannot_be_swapped_while_it_is_made(
    flow, starter, tmp_path
) -> None:
    """複製到一半想把暫存資料夾或上一層改名：拿著的時候都不行（資安複查）。"""
    staged = temporary_path(flow.work / PYTHON_FOLDER)
    tried: list[str] = []

    def swap(_seen: int) -> None:
        for one in (staged, flow.work):
            try:
                one.rename(tmp_path / "moved")
            except PermissionError:
                tried.append(one.name)

    starter.put(str(flow.work), cancelled=lambda: False, progress=swap)
    assert set(tried) == {staged.name, flow.work.name}
    assert (flow.work / PYTHON_FOLDER / "python.exe").exists()


@pytest.mark.parametrize("rel", ["", "Lib"])
def test_taking_a_python_away_never_follows_a_junction(flow, starter, tmp_path, rel) -> None:
    """整個、或裡面一層被換成 junction，指到的地方有同名的檔：一個都不能少（兩位審查員）。"""
    starter.put(str(flow.work), **_FREE)
    there, outside = flow.work / PYTHON_FOLDER, tmp_path / "outside"
    swapped = there / rel
    swapped.rename(outside)
    before = sorted(str(one) for one in outside.rglob("*"))
    _winapi.CreateJunction(str(outside), str(swapped))
    left = starter.take_away()
    assert sorted(str(one) for one in outside.rglob("*")) == before
    # 裡面那一個連結自己拿掉；整個被換掉的不是自己建的，不動並說出來
    assert left == ("" if rel else str(there))
    if not rel:
        there.rmdir()


def test_a_program_still_writing_stops_a_real_opening(flow) -> None:
    with (flow.work / "main.py").open("r+b"), pytest.raises(Refused) as caught:
        flow.open()
    assert (caught.value.code, caught.value.detail) == ("in_use", "main.py")
    assert flow.book.cages() == []


def test_the_folder_itself_held_by_another_program_is_said(flow) -> None:
    """別的程式拿著刪除根目錄的把手：拿不住它，就不開始。"""
    handle = _open_to_delete(flow.work)
    try:
        with pytest.raises(Refused) as caught:
            flow.open()
    finally:
        _winapi.CloseHandle(handle)
    assert caught.value.code == "in_use"


def test_nothing_above_can_be_swapped_while_it_is_set_or_tidied(flow) -> None:
    """設權限、整理的整段期間都拿著根目錄：它和上一層都改不了名。"""
    opened = flow.api.open_item
    tried: list[Path] = []

    def rename(path: str, how: str) -> Any:
        if how == CHANGE and path.endswith("main.py"):
            for place in (flow.work, flow.work.parent):
                with pytest.raises(OSError, match=r"WinError (32|5)\b"):
                    place.rename(place.with_name("elsewhere"))
                tried.append(place)
        return opened(path, how)

    flow.api.open_item = rename
    flow.open()
    assert len(tried) == 2
    flow.book.remove(flow.book.grants()[0].name)
    flow.settle()
    assert len(tried) == 4
    assert flow.book.cages() == []


def test_the_way_it_was_typed_does_not_matter(flow) -> None:
    """人選的大小寫和磁碟上的不同：照樣開得了、收得回。"""
    flow.work = flow.work.with_name(flow.work.name.swapcase())
    flow.open()
    (grant,) = flow.book.grants()
    assert flow.book.is_usable(grant)
    flow.book.remove(grant.name)
    flow.settle()
    assert (flow.book.cages(), flow.identities) == ([], set())


def test_a_folder_put_in_its_place_before_the_tidying_is_not_touched(tmp_path, monkeypatch) -> None:
    """換掉根目錄之後，別的帳號把上一層改名、放一個 junction 指到使用者別的同名資料夾。"""
    monkeypatch.setattr(grants_module, "SYSTEM_FOLDER_NAMES", frozenset())
    parent = tmp_path / "parent"
    parent.mkdir()
    flow = _Flow(parent)
    flow.open()
    (grant,) = flow.book.grants()
    other = tmp_path / "other"
    (other / "Comfy").mkdir(parents=True)
    (other / "Comfy" / "mine.txt").write_text("x", encoding="utf-8")
    places = (other / "Comfy", other / "Comfy" / "mine.txt")
    before = [flow.text(path) for path in places]
    opened = flow.api.open_item

    def swap(path: str, how: str) -> Any:
        if how == HOLD and not (tmp_path / "moved").exists():
            parent.rename(tmp_path / "moved")
            _winapi.CreateJunction(str(other), str(parent))
        return opened(path, how)

    flow.book.remove(grant.name)
    monkeypatch.setattr(flow.api, "open_item", swap)
    flow.settle()
    parent.rmdir()
    assert [flow.text(path) for path in places] == before
    assert [cage.left_count for cage in flow.book.cages()] == [WHOLE_FOLDER]


# 拿著根目錄不放的另一個程式：要求 Windows 在別人動它之前先問（oplock），然後不回答
_HOLDER = """
import ctypes, struct, sys, time
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateFileW.restype = kernel32.CreateEventW.restype = ctypes.c_void_p
handle = ctypes.c_void_p(
    kernel32.CreateFileW(sys.argv[1], 0x80000000, int(sys.argv[2]), None, 3, 0x42000000, None)
)
event = ctypes.c_void_p(kernel32.CreateEventW(None, 1, 0, None))
waiting = (ctypes.c_void_p * 4)(None, None, None, event.value)
asked = struct.pack("<HHII", 1, 12, 3, 1)
answer = ctypes.create_string_buffer(struct.pack("<HHIIIIHH", 1, 24, 0, 0, 0, 0, 0, 0))
kernel32.DeviceIoControl(
    handle, 0x00090240, asked, len(asked), answer, 24, None, ctypes.byref(waiting)
)
print(ctypes.get_last_error(), flush=True)
time.sleep(60)
"""


@pytest.mark.parametrize("share", [0, 7])
def test_a_program_that_will_not_let_go_stops_neither_the_window_nor_the_identity(
    flow, tmp_path, share
) -> None:
    """主視窗與連 Touka 的執行緒只看一眼，不能停在那裡等；收回卡住時身分照刪，放手之後做完。"""
    flow.open()
    (grant,) = flow.book.grants()
    threads: list[threading.Thread] = []

    def spawn(work: Callable[[], None]) -> None:
        threads.append(threading.Thread(target=work, daemon=True))
        threads[-1].start()

    flow.keeper._spawn = spawn
    script = tmp_path / "holder.py"
    script.write_text(_HOLDER, encoding="utf-8")
    command = [sys.executable, str(script), str(flow.work), str(share)]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as holder:
        try:
            # 997：要到了，等著被問
            assert holder.stdout.readline().strip() == "997"
            looked: list[bool] = []
            look = threading.Thread(
                target=lambda: looked.append(flow.book.is_usable(grant)), daemon=True
            )
            look.start()
            look.join(10)
            assert looked == [True]
            flow.book.remove(grant.name)
            flow.keeper.tick()
            threads[1].join(10)
            assert flow.identities == set()
            assert threads[0].is_alive()
        finally:
            holder.kill()
    threads[0].join(10)
    assert not threads[0].is_alive()
    flow.settle()
    for thread in threads:
        thread.join(10)
    assert flow.book.cages() == []


def test_a_program_holding_the_folder_above_does_not_stop_the_look(tmp_path) -> None:
    """找實際位置也是主視窗會叫的：別的程式拿著上一層不放時，不能停在那裡等。"""
    inner = tmp_path / "above" / "Comfy"
    inner.mkdir(parents=True)
    script = tmp_path / "holder.py"
    script.write_text(_HOLDER, encoding="utf-8")
    command = [sys.executable, str(script), str(inner.parent), "0"]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as holder:
        try:
            assert holder.stdout.readline().strip() == "997"
            found: list[str | None] = []
            look = threading.Thread(
                target=lambda: found.append(real_location(str(inner))), daemon=True
            )
            look.start()
            look.join(10)
            assert found == [str(inner)]
        finally:
            holder.kill()


def test_short_names_are_spelled_out() -> None:
    programs = expand_environment("%ProgramFiles%")
    short = ctypes.create_unicode_buffer(600)
    assert ctypes.WinDLL("kernel32").GetShortPathNameW(programs, short, 600)
    assert real_location(short.value) == programs
