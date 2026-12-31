"""籠子還在跑的時候看檔案（ADR-0353 PR 4e）：每一項用自己的把手，規則用假的 Windows 測。

後半是靈魂直接看（ADR-0353 決定 6 的修訂）：裡面的程式同時在換東西，交出去的也只能是這個資料夾裡的。

真的把手在 test_local_helper_cage_files_windows.py。
"""

from __future__ import annotations

import ast
import base64
import hashlib
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from test_local_helper_cage import (
    AI,
    BEFORE,
    COMFY,
    EVERYONE,
    JUNCTION,
    ME,
    OTHER_TAG,
    FakeApi,
    FakeItem,
    World,
    _inside,
)
from test_local_helper_network import _break
from touka_local import cage_files as cage_files_module
from touka_local import service as service_module
from touka_local.cage_files import MAX_VIEW_NAMES, CageFiles, look_at, look_inside
from touka_local.cage_folder import LOOK, PEEK, READ, new_cage_name, permission_table
from touka_local.cages import Cage
from touka_local.errors import InUse, Linked, Refused
from touka_local.operations import Operations
from touka_local.protocol import PICTURE_FIELD, PICTURES_FIELD

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from touka_local.cage_files import CageView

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


@pytest.mark.parametrize("what", ["read", "digest", "opened"])
@pytest.mark.parametrize("last", [True, False])
def test_swapped_between_checking_and_reading_is_not_read(place, what: str, last: bool) -> None:
    """核對過之後、讀之前被換成連結（自己，或上一層）：不能把別處的內容當成這個檔的。"""
    elsewhere = f"{COMFY}-elsewhere"
    place.fs.add_file(f"{elsewhere}\\git.bat", b"outside")
    path = f"{COMFY}\\sub\\git.bat"
    place.fs.add_file(path, b"inside")
    assert not place.files.lstat(path).is_reparse
    if last:
        place.api.tags[_inside("sub\\git.bat")] = JUNCTION
    else:
        place.api.make_link(f"{COMFY}\\sub", elsewhere)
    ways = {
        "read": lambda: place.files.read(path, 10),
        "digest": lambda: place.files.digest(path, 7, _beat),
        "opened": lambda: place.files.opened(path),
    }
    with pytest.raises(Linked):
        ways[what]()


def test_a_look_that_meets_a_swap_says_it_was_a_link(place) -> None:
    """算這一次沒看完，照「有連結」說是哪一個。"""
    cage = Cage(new_cage_name(), COMFY, 7, 1)
    really = place.api.open_item

    def swapped(path: str, how: str, inside: object = None):
        if how == READ and path == BAT:
            place.api.tags[_inside("git.bat")] = JUNCTION
        return really(path, how, inside)

    place.api.open_item = swapped
    with pytest.raises(Refused) as refused:
        look_inside(place.api, ME, cage, pathext=(".BAT",))
    assert (refused.value.code, refused.value.detail) == ("link", "git.bat")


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


def test_a_part_that_is_locked_does_not_start_the_whole_file_again(place, monkeypatch) -> None:
    """雜湊算到一半被鎖住：再從頭算的話，一個 8 GB 的檔會讀好幾遍。"""
    read: list[int] = []

    def stuck(_item: object, count: int) -> bytes:
        read.append(count)
        raise InUse(33, "read")

    monkeypatch.setattr(FakeItem, "read", stuck)
    with pytest.raises(OSError) as caught:
        place.files.digest(BAT, 10, _beat)
    assert not isinstance(caught.value, FileNotFoundError)
    assert (len(read), place.slept) == (1, [])
    # 只讀開頭的照樣再試
    with pytest.raises(InUse):
        place.files.read(BAT, 10)
    assert len(read) == 5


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


def test_the_look_never_asks_for_more_than_the_state(place) -> None:
    """多要任何一個權利，別的程式拿著不回應時就會停在那裡等。"""
    asked: list[str] = []
    place.api.after_open = lambda how, _key: asked.append(how)
    place.files.lstat(BAT)
    assert asked == [PEEK]


def test_reading_who_may_use_it_waits_for_a_program_too(place) -> None:
    key, opened = _inside("git.bat"), place.api.open_item
    place.api.perms[key] = place.table.file
    refused = [True, True]

    def busy(path: str, how: str):
        if how == LOOK and refused:
            refused.pop()
            raise InUse(32, path)
        return opened(path, how)

    place.api.open_item = busy
    assert place.files.opened(BAT) == ""
    assert place.slept == [0.2, 0.2]


# --- 靈魂直接看（ADR-0353 決定 6 的修訂）------------------------------------

OUTSIDE = f"{AI}\\Outside"
SUB, NOTE = f"{COMFY}\\sub", f"{COMFY}\\sub\\note.txt"


class Seen:
    """資料夾裡有 sub\\note.txt；外面有同樣名稱、別的內容。"""

    def __init__(self, fs) -> None:
        fs.add_file(NOTE, b"inside")
        fs.add_dir(f"{COMFY}\\empty")
        fs.add_file(f"{OUTSIDE}\\note.txt", b"outside")
        fs.add_file(f"{OUTSIDE}\\secret.txt", b"outside")
        self.fs = fs
        self.api = FakeApi(fs)
        self.slept: list[float] = []
        with self.api.open_item(COMFY, PEEK) as root:
            self.cage = Cage(new_cage_name(), COMFY, root.volume, root.file)

    def look(self):
        return look_at(self.api, self.cage, COMFY, sleep=self.slept.append)

    def replace(self, path: str) -> None:
        """名稱換成指到外面的連結；原本的那個搬走。"""
        self.fs.rename(path, f"{path}-moved")
        self.api.make_link(path, OUTSIDE)

    def at(self, when: str, change: Callable[[], None], key: str | None = None) -> None:
        """第一次用 ``when`` 這種方式打開（``key`` 這一項）之後，馬上做這件事。"""

        def once(how: str, opened: str) -> None:
            if how == when and key in {None, opened}:
                self.api.after_open = lambda _how, _key: None
                change()

        self.api.after_open = once


@pytest.fixture
def seen(fs) -> Seen:
    return Seen(fs)


@pytest.fixture
def view(seen: Seen) -> Iterator[CageView]:
    with seen.look() as files:
        yield files


def test_what_a_soul_sees_inside(view) -> None:
    assert view.children(COMFY) == ["empty", "sub"]
    assert view.lstat(COMFY).is_dir
    assert view.lstat(SUB).is_dir
    info = view.lstat(NOTE)
    assert (info.is_dir, info.size, info.is_reparse) == (False, 6, False)
    assert view.read(NOTE, 100) == b"inside"
    assert view.read(NOTE, 3) == b"ins"
    assert view.lstat(f"{COMFY}\\gone") is None


def test_upper_and_lower_case_do_not_make_it_a_link(view) -> None:
    assert not view.lstat(f"{COMFY}\\SUB\\Note.TXT").is_reparse
    assert view.read(f"{COMFY}\\SUB\\Note.TXT", 100) == b"inside"


def test_checking_a_path_and_opening_it_again_reads_the_outside(seen) -> None:
    """釘住這個假的 Windows：先看再用路徑開的寫法，在這裡真的會讀到外面，下面的測試才算數。"""
    with seen.api.open_item(NOTE, PEEK) as item:
        assert item.final == NOTE
    seen.replace(SUB)
    with seen.api.open_item(NOTE, READ) as item:
        assert item.read(100) == b"outside"
    assert seen.api.children(SUB) == ["note.txt", "secret.txt"]


def test_everything_is_opened_from_the_folder_we_hold(seen, monkeypatch) -> None:
    """打開之後再核對是第二道；第一道是根本不用完整路徑找。"""
    real, asked = seen.api.open_item, []

    def noted(path: str, how: str, inside: object = None):
        asked.append((path, inside is not None))
        return real(path, how, inside)

    monkeypatch.setattr(seen.api, "open_item", noted)
    with seen.look() as view:
        view.lstat(COMFY)
        view.lstat(NOTE)
        view.children(SUB)
        view.read(NOTE, 100)
    note = "sub\\note.txt"
    assert asked == [(COMFY, False), ("", True), (note, True), ("sub", True), (note, True)]


def test_a_folder_on_the_way_turned_into_a_link(seen, view) -> None:
    assert view.lstat(NOTE) is not None
    seen.replace(SUB)
    assert view.lstat(NOTE).is_reparse
    assert view.lstat(SUB).is_reparse
    for look in (lambda: view.read(NOTE, 100), lambda: view.children(SUB)):
        with pytest.raises(Linked):
            look()


def test_swapped_after_it_was_opened(seen, view) -> None:
    """打開的那個還是原本的：讀到、列到的都是裡面的。"""
    seen.at(READ, lambda: seen.replace(SUB))
    assert view.read(NOTE, 100) == b"inside"
    with pytest.raises(Linked):
        view.read(NOTE, 100)


def test_an_empty_folder_turned_into_a_link_while_it_is_open(seen, view) -> None:
    """空資料夾可以原地變成連結，拿著它也擋不住；從把手列的仍是原本的。"""
    empty = f"{COMFY}\\empty"
    seen.at(READ, lambda: seen.api.make_link(empty, OUTSIDE))
    assert view.children(empty) == []
    assert seen.api.children(empty) == ["note.txt", "secret.txt"]
    assert view.lstat(f"{empty}\\secret.txt").is_reparse
    with pytest.raises(Linked):
        view.children(empty)


def test_the_folder_itself_turned_into_a_link(seen) -> None:
    with seen.look() as view:
        seen.fs.remove_tree_for_test(SUB)
        seen.fs.remove_tree_for_test(f"{COMFY}\\empty")
        seen.api.make_link(COMFY, OUTSIDE)
        assert view.lstat(f"{COMFY}\\secret.txt").is_reparse
        with pytest.raises(Linked):
            view.read(f"{COMFY}\\secret.txt", 100)
        with pytest.raises(Linked):
            view.children(COMFY)
    with pytest.raises(Refused) as caught, seen.look():
        pass
    assert caught.value.code == "not_open"


@pytest.mark.parametrize("change", ["another", "file"])
def test_another_folder_with_the_same_name_is_not_looked_at(seen, change) -> None:
    if change == "another":
        seen.api.ids[_inside("")] = 99
    else:
        seen.fs.nodes[_inside("")].is_dir = False
    with pytest.raises(Refused) as caught, seen.look():
        pass
    assert caught.value.code == "not_open"


@pytest.mark.parametrize("final", [NOTE.replace("sub", "other"), f"{OUTSIDE}\\note.txt", COMFY])
def test_a_handle_that_says_it_is_elsewhere(seen, view, final) -> None:
    seen.api.final[_inside("sub\\note.txt")] = final
    assert view.lstat(NOTE).is_reparse
    with pytest.raises(Linked):
        view.read(NOTE, 100)


def test_the_folder_name_is_compared_letter_by_letter(fs) -> None:
    """``ß`` 和 ``ss`` 不分大小寫比會一樣，在磁碟上是兩個資料夾。"""
    fs.add_file(f"{AI}\\stra\u00dfe\\note.txt", b"inside")
    api = FakeApi(fs)
    with api.open_item(f"{AI}\\stra\u00dfe", PEEK) as root:
        cage = Cage(new_cage_name(), f"{AI}\\stra\u00dfe", root.volume, root.file)
    with look_at(api, cage, cage.path) as view:
        key = f"{AI}\\strasse\\note.txt".casefold()
        assert not view.lstat(f"{AI}\\stra\u00dfe\\note.txt").is_reparse
        api.final[key] = f"{AI}\\strasse\\note.txt"
        assert view.lstat(f"{AI}\\stra\u00dfe\\note.txt").is_reparse


@pytest.mark.parametrize("what", ["junction", "other tag", "offline", "recall"])
def test_links_of_every_kind_and_cloud_placeholders(seen, view, what) -> None:
    """定期檢查只管代表別的名稱的；給靈魂看的和一般資料夾一樣，有標籤、有佔位的都不碰。"""
    key = _inside("sub\\note.txt")
    if what in {"offline", "recall"}:
        seen.api.attributes[key] = {"offline": 0x1000, "recall": 0x400000}[what]
    else:
        seen.api.tags[key] = JUNCTION if what == "junction" else OTHER_TAG
    assert view.lstat(NOTE).is_reparse
    with pytest.raises(Linked):
        view.read(NOTE, 100)


def test_a_file_with_another_name_is_not_read(seen, view) -> None:
    seen.fs.nodes[_inside("sub\\note.txt")].links = 2
    assert not view.lstat(NOTE).is_reparse
    with pytest.raises(Refused) as caught:
        view.read(NOTE, 100)
    assert caught.value.code == "hard_link"


def test_a_second_name_made_right_after_opening(seen, view) -> None:
    node = seen.fs.nodes[_inside("sub\\note.txt")]
    seen.at(READ, lambda: setattr(node, "links", 2))
    with pytest.raises(Refused):
        view.read(NOTE, 100)


def test_deleted_right_after_opening_is_gone_not_a_link(seen, view) -> None:
    for how, look in ((PEEK, view.lstat), (READ, view.children)):
        path = SUB if how == READ else NOTE
        seen.at(how, lambda path=path: seen.fs.remove_tree_for_test(path))
        if how == PEEK:
            assert look(path) is None
            seen.fs.add_file(NOTE, b"inside")
        else:
            with pytest.raises(FileNotFoundError):
                look(path)


def test_a_file_that_became_a_folder_is_not_read(seen, view) -> None:
    with pytest.raises(Refused) as caught:
        view.read(SUB, 100)
    assert caught.value.code == "not_a_file"


def test_a_program_that_will_not_let_go(seen, view) -> None:
    """一件工作裡全部加起來最多等 2 秒，不是每一項各等一次。"""
    seen.api.locked |= {_inside("sub\\note.txt"), _inside("sub")}
    assert view.lstat(NOTE).size == 6
    for _ in range(6):
        for look in (lambda: view.read(NOTE, 100), lambda: view.children(SUB)):
            with pytest.raises(InUse):
                look()
    assert sum(seen.slept) == pytest.approx(2.0)


@pytest.mark.parametrize("what", ["read", "children"])
def test_let_go_a_moment_later(seen, what) -> None:
    key = _inside("sub\\note.txt" if what == "read" else "sub")
    seen.api.locked.add(key)
    seen.slept = _Release(seen.api, key)
    with seen.look() as files:
        if what == "read":
            assert files.read(NOTE, 100) == b"inside"
        else:
            assert files.children(SUB) == ["note.txt"]
    assert seen.slept == [0.2]


def test_one_file_is_not_waited_for_all_the_time(seen, view) -> None:
    """只有一個占著的，也不把整件工作的時間都用在它身上。"""
    seen.api.locked.add(_inside("sub\\note.txt"))
    with pytest.raises(InUse):
        view.read(NOTE, 100)
    assert seen.slept == [0.2, 0.2, 0.2]


class _Release(list):
    """等的那一下，占著的程式放手。"""

    def __init__(self, api: FakeApi, key: str) -> None:
        super().__init__()
        self._api, self._locked = api, key

    def append(self, seconds: float) -> None:
        super().append(seconds)
        self._api.locked.discard(self._locked)


def test_only_so_many_names_are_taken_at_once(seen, view, monkeypatch) -> None:
    assert MAX_VIEW_NAMES > 20_000
    monkeypatch.setattr(cage_files_module, "MAX_VIEW_NAMES", 3)
    for name in "cabde":
        seen.fs.add_file(f"{SUB}\\{name}")
    assert len(view.children(SUB)) == 3


# --- list、read 用在可以跑程式的資料夾 ----------------------------------------


class Desk:
    """小幫手的一套：名單、籠子，加上檔案工具。"""

    def __init__(self, fs, tmp_path, clock, trash) -> None:
        for path in (
            "main.py",
            "sub\\note.txt",
            ".git\\config",
            "nodes\\.git\\HEAD",
            "nodes\\n.py",
        ):
            fs.add_file(f"{COMFY}\\{path}", b"inside")
        fs.add_file(f"{COMFY}\\.env")
        fs.add_file(f"{OUTSIDE}\\note.txt", b"outside")
        self.fs = fs
        home = tmp_path / "home"
        home.mkdir()
        self.world = World(fs, home, clock)
        self.world.open()
        self.api = self.world.api
        self.ops = Operations(
            fs=fs,
            grants=self.world.book,
            trash=trash,
            clock=clock,
            journal_dir=tmp_path / "journal",
            look=partial(look_at, self.api, sleep=lambda _seconds: None),
        )

    def code(self, action: str, **args: object) -> str:
        with pytest.raises(Refused) as caught:
            getattr(self.ops, action)(args)
        return caught.value.code


@pytest.fixture
def desk(fs, tmp_path, clock, trash) -> Desk:
    return Desk(fs, tmp_path, clock, trash)


def test_a_soul_can_look_into_a_program_folder(desk) -> None:
    assert desk.ops.list({}) == {"roots": [{"name": "ComfyUI", "access": "read"}]}
    assert desk.ops.list({"path": "ComfyUI", "depth": 2})["entries"] == [
        {"path": "ComfyUI/.env", "type": "file", "size": 1},
        {"path": "ComfyUI/main.py", "type": "file", "size": 6},
        {"path": "ComfyUI/nodes", "type": "folder"},
        {"path": "ComfyUI/nodes/n.py", "type": "file", "size": 6},
        {"path": "ComfyUI/sub", "type": "folder"},
        {"path": "ComfyUI/sub/note.txt", "type": "file", "size": 6},
    ]
    assert desk.ops.read({"path": "ComfyUI/sub/note.txt"}) == {"text": "inside", "size": 6}
    # 下載來的專案裡有 .git，照樣看得到它的檔；.git 自己不行
    assert desk.ops.read({"path": "ComfyUI/nodes/n.py"})["text"] == "inside"
    assert desk.code("read", path="ComfyUI/.git/config") == "protected"
    assert desk.code("list", path="ComfyUI/nodes/.git") == "protected"
    assert desk.code("read", path="ComfyUI/.env") == "secret_name"


def test_looking_is_all_it_may_do(desk) -> None:
    before = dict(desk.fs.names)
    assert desk.code("create_folder", path="ComfyUI/new") == "not_open"
    assert desk.code("create_file", path="ComfyUI/new.txt", content="x") == "not_open"
    for item in (
        {"op": "delete", "path": "ComfyUI/main.py"},
        {"op": "move", "path": "ComfyUI/main.py", "to": "ComfyUI/other.py"},
    ):
        assert desk.code("plan", items=[item], reason="x") == "not_open"
    assert desk.fs.names == before


def test_without_a_way_to_look_it_stays_unseen(desk) -> None:
    desk.ops._look = None
    assert desk.ops.list({}) == {"roots": []}
    assert desk.code("list", path="ComfyUI") == "not_open"
    assert desk.code("read", path="ComfyUI/main.py") == "not_open"


@pytest.mark.parametrize("action", ["list", "read"])
def test_a_folder_that_cannot_be_used_now_is_not_looked_at(desk, action) -> None:
    path = "ComfyUI" if action == "list" else "ComfyUI/main.py"
    # 權限被別的程式改過
    root = _inside("")
    mine = desk.api.perms[root]
    desk.api.perms[root] = mine + EVERYONE
    assert desk.code(action, path=path) == "not_open"
    desk.api.perms[root] = mine
    getattr(desk.ops, action)({"path": path})
    desk.world.book.remove("ComfyUI")
    assert desk.code(action, path=path) == "not_open"


@pytest.mark.parametrize("action", ["list", "read"])
@pytest.mark.parametrize("what", ["removed", "stopped", "not saved", "offline"])
def test_taken_away_while_we_look(desk, monkeypatch, action, what) -> None:
    """看到一半被拿掉、停用：看到的不交出去。只是關掉上網的照給。"""
    path, key = ("ComfyUI", "") if action == "list" else ("ComfyUI/main.py", "main.py")
    book, done = desk.world.book, []

    def change(how: str, opened: str) -> None:
        if how != READ or opened != _inside(key) or done:
            return
        done.append(opened)
        if what == "removed":
            book.remove("ComfyUI")
        elif what == "stopped":
            assert book.stop_using(book.cage_of(COMFY))
        elif what == "offline":
            book.shrink("ComfyUI", COMFY, "no_network")
        else:
            # 關不掉上網（什麼都存不進去）的，改成停用
            with monkeypatch.context() as patch:
                _break(patch, the_list=True, the_mark=True)
                with pytest.raises(Refused):
                    book.shrink("ComfyUI", COMFY, "no_network")

    desk.api.after_open = change
    if what == "offline":
        assert getattr(desk.ops, action)({"path": path})
    else:
        assert desk.code(action, path=path) == "not_open"
    assert done


def _swapping_cages(desk):
    """看的時候拿掉，又重新開放：同一個資料夾，另一個籠子。"""

    @contextmanager
    def look(cage: Cage, path: str) -> Iterator[CageView]:
        with look_at(desk.api, cage, path) as view:
            yield view
        if desk.world.book.cage_of(path) == cage:
            desk.world.book.remove("ComfyUI")
            desk.world.settle()
            desk.world.open()

    return look


@pytest.mark.parametrize("cage", [None, "another"])
def test_another_cage_by_the_time_we_look(desk, monkeypatch, cage) -> None:
    """拿掉又重新開放：是新的籠子，這一次看到的不算；一開始就找不到籠子的不看。"""
    book = desk.world.book
    if cage is None:
        monkeypatch.setattr(book, "cage_of", lambda _path: None)
    else:
        monkeypatch.setattr(desk.ops, "_look", _swapping_cages(desk))
    assert desk.code("read", path="ComfyUI/main.py") == "not_open"
    assert desk.code("list", path="ComfyUI") == "not_open"


def test_every_refusal_has_words_for_the_soul() -> None:
    """看與改會回的每一個原因都說得出來，不只是「小幫手拒絕了」。"""
    codes = set()
    for module in ("operations.py", "cage_files.py"):
        source = Path(cage_files_module.__file__).with_name(module).read_text(encoding="utf-8")
        codes |= {
            node.args[0].value
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call)
            and ast.unparse(node.func) == "Refused"
            and isinstance(node.args[0], ast.Constant)
        }
    assert {"hard_link", "in_use", "link", "not_open"} <= codes
    assert codes <= set(service_module._MODEL_MESSAGES)


def test_swapped_links_never_lead_outside(desk) -> None:
    """列到一半、讀到一半換成連結：說是連結，不會列到、讀到外面。"""
    sub = f"{COMFY}\\sub"

    def swap(how: str, opened: str) -> None:
        if how == PEEK and opened == _inside("sub"):
            desk.api.after_open = lambda _how, _key: None
            desk.fs.rename(sub, f"{COMFY}\\moved")
            desk.api.make_link(sub, OUTSIDE)

    desk.api.after_open = swap
    entries = desk.ops.list({"path": "ComfyUI", "depth": 2})["entries"]
    assert {"path": "ComfyUI/sub", "type": "folder", "unlisted": True} in entries
    assert not [one for one in entries if one["path"].startswith("ComfyUI/sub/")]
    assert {"path": "ComfyUI/sub", "type": "link"} in desk.ops.list({"path": "ComfyUI"})["entries"]
    assert desk.code("read", path="ComfyUI/sub/note.txt") == "link"
    assert desk.code("list", path="ComfyUI/sub") == "link"


@pytest.mark.parametrize(
    ("kind", "code"),
    [("link", "link"), ("gone", "not_found"), ("locked", "in_use"), ("links", "hard_link")],
)
def test_why_a_file_could_not_be_read(desk, kind, code) -> None:
    """每一段都看過之後，要讀的那一刻才變的。"""
    key, note = _inside("main.py"), f"{COMFY}\\main.py"
    changes = {
        "link": lambda: desk.api.tags.update({key: JUNCTION}),
        "gone": lambda: desk.fs.remove_tree_for_test(note),
        "locked": lambda: desk.api.locked.add(key),
        "links": lambda: setattr(desk.fs.nodes[key], "links", 2),
    }

    def change(how: str, opened: str) -> None:
        if how == PEEK and opened == key:
            desk.api.after_open = lambda _how, _key: None
            changes[kind]()

    desk.api.after_open = change
    with pytest.raises(Refused) as caught:
        desk.ops.read({"path": "ComfyUI/main.py"})
    if kind == "gone":
        assert caught.value.code in {"not_found", "not_a_file"}
    else:
        assert (caught.value.code, caught.value.detail) == (code, "ComfyUI/main.py")


# --- 看圖（ADR-0399）：和讀文字走同一條路 ---

PNG = b"\x89PNG\r\n\x1a\n" + bytes(64)


def _see(desk) -> dict:
    return desk.ops.read({"path": "ComfyUI/out.png", PICTURES_FIELD: True})


def test_a_picture_in_a_program_folder_is_read_from_the_handle(desk, monkeypatch) -> None:
    desk.fs.add_file(f"{COMFY}\\out.png", PNG)
    # 用路徑去讀的話，讀到的可能是剛換上去的連結
    monkeypatch.setattr(desk.fs, "read", lambda *_args: pytest.fail("read by path"))
    assert base64.b64decode(_see(desk)[PICTURE_FIELD]) == PNG


def test_a_picture_with_another_name_is_not_read(desk) -> None:
    desk.fs.add_file(f"{COMFY}\\out.png", PNG, links=2)
    with pytest.raises(Refused) as caught:
        _see(desk)
    assert caught.value.code == "hard_link"


def test_a_picture_is_dropped_when_the_folder_is_taken_away(desk) -> None:
    desk.fs.add_file(f"{COMFY}\\out.png", PNG)

    def change(how: str, opened: str) -> None:
        if how == READ and opened == _inside("out.png"):
            desk.api.after_open = lambda _how, _key: None
            desk.world.book.remove("ComfyUI")

    desk.api.after_open = change
    with pytest.raises(Refused) as caught:
        _see(desk)
    assert caught.value.code == "not_open"


def test_the_folder_taken_by_another_program(desk) -> None:
    desk.api.locked.add(_inside(""))
    assert desk.code("list", path="ComfyUI") == "in_use"


def test_the_folder_itself_is_tried_again_too(seen) -> None:
    """和裡面的東西共用同一份 2 秒。"""
    root = _inside("")
    seen.api.locked.add(root)
    seen.slept = _Release(seen.api, root)
    with seen.look() as view:
        assert view.read(NOTE, 100) == b"inside"
        seen.api.locked.add(_inside("sub\\note.txt"))
        for _ in range(6):
            with pytest.raises(InUse):
                view.read(NOTE, 100)
    assert sum(seen.slept) == pytest.approx(2.0)


def test_the_helper_is_put_together_so_that_souls_can_look() -> None:
    """``app.py`` 只有 Windows 上載入得了：忘了接的話，名單上就看不到這種資料夾。"""
    source = Path(cage_files_module.__file__).with_name("app.py").read_text(encoding="utf-8")
    made = [
        {word.arg: ast.unparse(word.value) for word in node.keywords}
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "Operations"
    ]
    assert [words["look"] for words in made] == ["lambda cage, path: look_at(cage_api, cage, path)"]
    assert "from touka_local.cage_files import look_at, look_inside\n" in source
