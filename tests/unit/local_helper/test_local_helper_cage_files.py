"""籠子還在跑的時候看檔案（ADR-0353 PR 4e）：每一項用自己的把手，規則用假的 Windows 測。

真的把手在 test_local_helper_cage_files_windows.py。
"""

from __future__ import annotations

import hashlib

import pytest
from test_local_helper_cage import (
    BEFORE,
    COMFY,
    EVERYONE,
    JUNCTION,
    ME,
    OTHER_TAG,
    FakeApi,
    _inside,
)
from touka_local import cage_files as cage_files_module
from touka_local.cage_files import CageFiles, look_inside
from touka_local.cage_folder import new_cage_name, permission_table
from touka_local.cages import Cage
from touka_local.errors import InUse, Refused

BAT = f"{COMFY}\\git.bat"


class Place:
    def __init__(self, fs) -> None:
        fs.add_file(BAT, b"0123456789")
        fs.add_dir(f"{COMFY}\\sub")
        self.fs = fs
        self.api = FakeApi(fs)
        self.table = permission_table(ME, new_cage_name(), self.api.canonical)
        self.slept: list[float] = []
        self.files = CageFiles(self.api, self.table, sleep=self.slept.append)


@pytest.fixture
def place(fs) -> Place:
    return Place(fs)


def _beat() -> None:
    return None


def test_what_a_handle_says_about_a_file(place) -> None:
    info = place.files.lstat(BAT)
    assert (info.is_dir, info.size, info.is_reparse) == (False, 10, False)
    assert place.files.lstat(f"{COMFY}\\sub").is_dir
    assert place.files.lstat(f"{COMFY}\\gone") is None
    assert place.files.children(COMFY) == ["git.bat", "sub"]


def test_the_way_you_wrote_the_folder_does_not_look_like_a_link(place) -> None:
    """大小寫和磁碟上不同時，每一項真的位置都「不一樣」。"""
    cage = Cage(new_cage_name(), COMFY.upper(), 7, 1)
    for rel in ("", "git.bat", "sub"):
        place.api.perms[_inside(rel)] = place.table.file
    scan = look_inside(place.api, ME, cage, pathext=(".BAT",))
    assert "git.bat" in [item.rel for item in scan.auto_run]


def test_listing_stops_once_it_is_too_many(place, monkeypatch) -> None:
    """幾百萬個名稱全部列出來才說太多的話，記憶體先用完。"""
    monkeypatch.setattr(cage_files_module, "MAX_EXEC_SCAN_ENTRIES", 2)
    for name in "abcde":
        place.fs.add_file(f"{COMFY}\\{name}")
    assert len(place.files.children(COMFY)) == 3
    assert len(place.api.children(COMFY)) == 7


def test_only_a_link_or_another_place_counts_as_a_link(place) -> None:
    """別種標籤不代表別的名稱（例如雲端佔位），和收回時同一個判斷。"""
    key = _inside("git.bat")
    place.api.tags[key] = OTHER_TAG
    assert not place.files.lstat(BAT).is_reparse
    place.api.tags[key] = JUNCTION
    assert place.files.lstat(BAT).is_reparse
    place.api.tags[key] = 0
    place.api.final[key] = BAT + ".moved"
    assert place.files.lstat(BAT).is_reparse


def test_the_content_is_read_from_the_handle(place) -> None:
    beats: list[int] = []
    assert place.files.read(BAT, 4) == b"0123"
    digest = place.files.digest(BAT, 10, lambda: beats.append(1))
    assert digest == hashlib.sha256(b"0123456789").hexdigest()
    assert beats
    # 開始看之後才變長的不讀
    assert place.files.digest(BAT, 3, _beat) == hashlib.sha256(b"012").hexdigest()


def test_a_file_held_for_a_moment_is_tried_again(place) -> None:
    key = _inside("git.bat")
    place.api.locked.add(key)

    def let_go(seconds: float) -> None:
        place.slept.append(seconds)
        if len(place.slept) == 2:
            place.api.locked.clear()

    files = CageFiles(place.api, place.table, sleep=let_go)
    assert files.read(BAT, 10) == b"0123456789"
    assert place.slept == [0.2, 0.2]


def test_waiting_has_a_limit_for_the_whole_look(place) -> None:
    """籠子裡的程式可以占住很多檔，不能讓一次檢查一直等。"""
    place.api.locked.add(_inside("git.bat"))
    for _ in range(40):
        with pytest.raises(InUse):
            place.files.read(BAT, 10)
    assert place.slept[:3] == [0.2, 0.2, 0.2]
    assert sum(place.slept) == pytest.approx(10.0)


def test_being_told_to_stop_is_not_a_held_file(place) -> None:
    def stop() -> None:
        raise Refused("cancelled")

    with pytest.raises(Refused):
        place.files.digest(BAT, 10, stop)
    assert place.slept == []


def test_who_else_it_is_opened_to(place) -> None:
    key = _inside("git.bat")
    place.api.perms[key] = place.table.file
    assert place.files.opened(BAT) == ""
    place.api.perms[key] = place.table.file + EVERYONE
    assert place.files.opened(BAT) == place.table.file + EVERYONE
    # 用 move 搬進來的帶著原本的權限，別的帳號也能改
    place.api.perms[key] = BEFORE
    assert place.files.opened(BAT) == BEFORE
