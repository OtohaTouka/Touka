"""籠子的資料夾權限（ADR-0353 PR 4b）：真的權限表，只動 tmp_path，**不建身分**。

識別碼從名稱算，權限表不要求身分存在。真的籠子在 Owner 同意的實測裡跑。CI 只有 Linux，
這些在本機跑，結果附在審查資料裡；規則與順序在 test_local_helper_cage.py。
"""

from __future__ import annotations

import ctypes
import os
import struct
import subprocess
import sys
import tempfile
from typing import TYPE_CHECKING

import pytest
from touka_local import grants as grants_module
from touka_local.cage_folder import (
    CHANGE,
    CHECK,
    HOLD,
    cage_sid,
    item_check,
    lock_folder,
    new_cage_name,
    permission_table,
    tidy_folder,
)
from touka_local.cages import CageKeeper, OpenStopped, cage_is_ready
from touka_local.errors import InUse, Refused
from touka_local.exec_records import ExecRecords
from touka_local.fsops import RealFs
from touka_local.grants import Environment, GrantBook
from touka_local.winapi import acl_is_special, current_user_sid

if sys.platform == "win32":
    import _winapi

    from touka_local.cage_api import WindowsCageApi

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from touka_local.cage_folder import Table

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="只測真 Windows")

_EVERYONE = "(A;ID;FA;;;WD)"


def _quiet(_rel: str) -> None:
    return None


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
        lock_folder(self.api, str(self.root), self.opened, _quiet)

    def tidy(self) -> tuple[tuple[str, ...], int]:
        return tidy_folder(self.api, str(self.root), self.opened, self.closed, _quiet)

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
    # 整理時改的是連結自己
    assert place.tidy() == ((), 0)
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
        lock_folder(place.api, str(place.root), place.opened, swap)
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
    assert place.tidy() == ((), 0)
    assert place.text(place.root) == place.closed.root
    assert place.text(place.root / "sub") == place.closed.folder
    assert place.text(place.root / "sub" / "b.txt") == place.closed.file


def test_a_second_name_inside_does_not_hide_a_file(place) -> None:
    place.lock()
    os.link(place.root / "a.txt", place.root / "sub" / "again.txt")
    place.open_to_everyone(place.root / "a.txt")
    assert place.tidy() == ((), 0)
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
    assert place.tidy() == ((), 0)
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


def test_someone_still_holding_an_opened_up_file_is_reported(place) -> None:
    place.lock()
    place.open_to_everyone(place.root / "a.txt")
    with (place.root / "a.txt").open("r+b"):
        assert place.tidy() == (("a.txt",), 1)
    assert place.text(place.root / "a.txt") == place.closed.file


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
        self.keeper.open_executable(scan, progress=during, **options)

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
