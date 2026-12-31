"""籠子的開放與收回（ADR-0353 PR 4b）：規則與順序，用假的系統呼叫，**不建真的身分**。

最重要的幾條在最下面：開放與收回的**每一步之前**都當成當機一次，重開後名單、籠子紀錄、身分
三者要對得上，沒處理到的項目不能被改；每一次寫檔、每一個系統呼叫也都各失敗一次。
真的權限表在 test_local_helper_cage_windows.py。
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import threading
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Any

import pytest
from touka_local import cage_api
from touka_local import cages as cages_module
from touka_local import exec_records as records_module
from touka_local import executable_scan as scan_module
from touka_local import grants as grants_module
from touka_local.cage_folder import (
    CHANGE,
    CHECK,
    HOLD,
    LOOK,
    MAX_LEFT_NAMES,
    PEEK,
    READ,
    Progress,
    SharedFolder,
    cage_sid,
    is_cage_name,
    lock_folder,
    new_cage_name,
    permission_table,
    place_to_run,
    walk,
)
from touka_local.cages import (
    CLOSING,
    MAKING,
    READY,
    RETRY_SECONDS,
    SPENT,
    WHOLE_FOLDER,
    Cage,
    CageKeeper,
    OpenStopped,
    cage_entry,
    cage_is_ready,
    parse_cage,
)
from touka_local.errors import InUse, Linked, Refused
from touka_local.exec_records import ExecRecords
from touka_local.grants import LIST_BROKEN, LIST_UNREADABLE, Environment, Grant, GrantBook
from touka_local.run_until import RunCages

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

ME = "S-1-5-21-1-2-3-1001"
USER = "C:\\Users\\Me"
AI = "D:\\AI"
COMFY = f"{AI}\\ComfyUI"
BEFORE = f"O:{ME}D:AI(A;ID;0x1301bf;;;AU)"
EVERYONE = "(A;ID;FA;;;WD)"
JUNCTION = 0xA0000003
OTHER_TAG = 0x10000042
ITEMS = ("", "custom_nodes", "output", "main.py", "custom_nodes\\node.py")
EXEC_ENTRY = {"name": "ComfyUI", "path": COMFY, "writable": True, "executable": True}


def _key(path: str) -> str:
    return str(PureWindowsPath(path)).casefold()


_ROOTS = {_key(COMFY), _key("D:\\Second")}


def _inside(rel: str) -> str:
    return _key(f"{COMFY}\\{rel}" if rel else COMFY)


class FakeItem:
    """和真的把手一樣，抓住的是那個檔本身：之後名稱換成別的，讀到、列到的還是它。"""

    def __init__(self, api: FakeApi, key: str) -> None:
        self._api = api
        self._key = key
        self._node = api.fs.nodes[key]
        self.final = api.final.get(key, api.fs.names[key])
        self.is_dir = self._node.is_dir
        self.tag = api.tags.get(key, 0)
        self.attributes = api.attributes.get(key, 0)
        self.volume = 7
        self.file = api.ids.setdefault(key, len(api.ids) + 1)
        self.size = len(self._node.data)
        self._at = 0

    def where(self) -> str | None:
        """它現在叫什麼；刪掉了就沒有。"""
        return next((key for key, node in self._api.fs.nodes.items() if node is self._node), None)

    def read(self, count: int) -> bytes:
        start, self._at = self._at, self._at + count
        return self._node.data[start : self._at]

    def names(self, limit: int) -> list[str]:
        now = self.where()
        # 真的 Windows 不保證順序
        return [] if now is None else self._api.fs.children(now)[::-1][:limit]

    def links(self) -> int:
        return 0 if self.where() is None else self._node.links

    def permissions(self) -> str:
        return self._api.perms.get(self._key, BEFORE)

    def set_permissions(self, text: str) -> None:
        # 裡面的東西只能在拿著根目錄時改：不然上一層可以被換掉，改到別的地方
        held = any(self._key.startswith(f"{root}\\") for root in self._api.held)
        assert held or self._key in _ROOTS
        self._api.event("set", self._api.fs.names[self._key])
        # 同一個檔的每個名稱看到的是同一份權限
        for key, number in self._api.ids.items():
            if number == self.file:
                self._api.perms[key] = text


class FakeApi:
    """假的 Windows：身分、每一項的權限、誰占著誰。``before_event`` 在每個會改東西的呼叫之前叫。"""

    def __init__(self, fs: Any) -> None:
        self.fs = fs
        self.identities: set[str] = set()
        self.perms: dict[str, str] = {}
        self.tags: dict[str, int] = {}
        self.ids: dict[str, int] = {}
        self.final: dict[str, str] = {}
        self.attributes: dict[str, int] = {}
        # 連結指到哪裡；用路徑開會真的走過去
        self.leads: dict[str, str] = {}
        self.in_use: set[str] = set()
        # 不准別人讀的
        self.locked: set[str] = set()
        # 打開之後、開始用之前：這時候換掉名稱
        self.after_open: Callable[[str, str], None] = lambda _how, _key: None
        self.held: list[str] = []
        self.denied: set[str] = set()
        self.log: list[tuple[str, str]] = []
        self.before_event: Callable[[str, str], None] = lambda _kind, _what: None

    def event(self, kind: str, what: str) -> None:
        self.before_event(kind, what)
        self.log.append((kind, what))

    def create_identity(self, name: str) -> str:
        self.event("create", name)
        assert name not in self.identities
        self.identities.add(name)
        return cage_sid(name)

    def delete_identity(self, name: str) -> None:
        self.event("delete", name)
        self.identities.discard(name)

    def make_link(self, path: str, target: str) -> None:
        """把這個名稱變成連結；是空資料夾的話，還是同一個資料夾。"""
        if not self.fs.exists(path):
            self.fs.add_dir(path)
        self.tags[_key(path)] = JUNCTION
        self.leads[_key(path)] = _key(target)

    def _resolve(self, key: str, *, stop: bool = False) -> str:
        """經過連結就走到它指的地方；``stop`` 是碰到就停。最後一段是連結的話，就是它自己。"""
        for link, target in self.leads.items():
            if key.startswith(f"{link}\\"):
                if stop:
                    raise Linked(4395, key)
                return self._resolve(target + key[len(link) :])
        return key

    @contextmanager
    def open_item(self, path: str, how: str, inside: FakeItem | None = None) -> Iterator[FakeItem]:
        if inside is None:
            key = self._resolve(_key(path))
        else:
            start = inside.where()
            if start is None:
                raise FileNotFoundError(path)
            key = self._resolve(f"{start}\\{path.casefold()}" if path else start, stop=True)
        if key not in self.fs.nodes:
            raise FileNotFoundError(path)
        if key in self.denied:
            raise PermissionError(path)
        if (how == CHECK and key in self.in_use) or (how == READ and key in self.locked):
            raise InUse(32, path)
        if how != HOLD:
            item = FakeItem(self, key)
            self.after_open(how, key)
            yield item
            return
        self.held.append(key)
        try:
            yield FakeItem(self, key)
        finally:
            self.held.remove(key)

    def children(self, path: str, limit: int | None = None) -> list[str]:
        return self.fs.children(self._resolve(_key(path) + "\\").rstrip("\\"))[:limit]

    def canonical(self, text: str) -> str:
        return text


class World:
    """一台電腦：磁碟、系統、名單與籠子。``restart`` 換一個小幫手，磁碟與系統不變。"""

    def __init__(self, fs: Any, folder: Path, clock: Any) -> None:
        self.fs = fs
        self.folder = folder
        self.clock = clock
        self.api = FakeApi(fs)
        self.waiting: list[Callable[[], None]] = []
        # 裡面的程式還沒收乾淨的籠子
        self.unsettled: set[str] = set()
        self.running = RunCages(lambda: None)
        self.restart()

    def restart(self) -> None:
        env = Environment(
            user_profile=USER,
            windows_dir="C:\\Windows",
            program_files=("C:\\Program Files",),
            program_data="C:\\ProgramData",
            app_data=f"{USER}\\AppData\\Roaming",
            local_app_data=f"{USER}\\AppData\\Local",
            helper_dir=f"{USER}\\AppData\\Local\\ToukaLocal",
            code_paths=("E:\\Python",),
            touka_folder="D:\\Touka",
        )
        self.waiting.clear()
        self.records = ExecRecords(self.folder / "exec")
        self.book = GrantBook(
            self.folder / "grants.json",
            fs=self.fs,
            env=env,
            drive_type=lambda _anchor: "fixed",
            clock=self.clock,
            exec_locations=lambda _path, _also=(): None,
            exec_records=self.records,
            cage_ready=cage_is_ready(self.api, ME),
            unsettled=lambda: frozenset(self.unsettled),
            running=self.running,
        )
        self.book.set_mount_roots([])
        self.keeper = CageKeeper(
            grants=self.book,
            records=self.records,
            api=self.api,
            user=ME,
            clock=self.clock,
            spawn=self.waiting.append,
            unsettled=lambda: frozenset(self.unsettled),
        )

    def settle(self, rounds: int = 4) -> None:
        """讓背景做完：每一輪過 30 秒，失敗的會再試。"""
        for _ in range(rounds):
            self.keeper.tick()
            while self.waiting:
                self.waiting.pop(0)()
            self.clock.now += RETRY_SECONDS + 1

    def scan(self, path: str = COMFY) -> Any:
        return self.keeper.scan(
            path,
            pathext=(),
            special_acl=lambda _path: False,
            cancelled=lambda: False,
            progress=lambda _seen: None,
        )

    def open(
        self,
        path: str = COMFY,
        *,
        scan: Any = None,
        cancel_after: int | None = None,
        online: bool | None = None,
    ) -> Grant:
        asked = iter(range(10_000))
        return self.keeper.open_executable(
            scan or self.scan(path),
            online=self.book.opens_online(path) if online is None else online,
            pathext=(),
            special_acl=lambda _path: False,
            cancelled=lambda: cancel_after is not None and next(asked) >= cancel_after,
            progress=lambda _seen: None,
        )

    def perm(self, rel: str = "") -> str:
        return self.api.perms.get(_inside(rel), BEFORE)

    def table(self, name: str | None = None) -> Any:
        return permission_table(ME, name, self.api.canonical)

    def list_text(self) -> str:
        return (self.folder / "grants.json").read_text(encoding="utf-8")

    def write_list(self, text: str) -> None:
        (self.folder / "grants.json").write_text(text, encoding="utf-8")
        self.restart()

    def states(self) -> list[str]:
        return [cage.state for cage in self.book.cages()]


@pytest.fixture
def world(fs, tmp_path, clock) -> World:
    for folder in ("custom_nodes", "output"):
        fs.add_dir(f"{COMFY}\\{folder}")
    fs.add_file(f"{COMFY}\\main.py", b"print()")
    fs.add_file(f"{COMFY}\\custom_nodes\\node.py", b"x")
    home = tmp_path / "home"
    home.mkdir()
    return World(fs, home, clock)


# --- 要跑的位置、籠子只能讀的資料夾（PR 4c-2）------------------------------


def test_where_it_runs_is_the_way_windows_spells_it(world) -> None:
    api = world.api
    assert place_to_run(api, COMFY.lower()) == COMFY
    for path, wrong in (
        ("nowhere", None),
        ("main.py", None),
        ("output", "tag"),
        ("custom_nodes", "gone"),
    ):
        if wrong == "tag":
            api.tags[_inside(path)] = JUNCTION
        elif wrong:
            api.final[_inside(path)] = "D:\\elsewhere"
        with pytest.raises(Refused) as caught:
            place_to_run(api, f"{COMFY}\\{path}")
        assert caught.value.code == "run_no_subfolder"
    # 真的在，只是太長：Windows 不能在那裡開程式
    deep = COMFY + "\\deeper" * 40
    world.fs.add_dir(deep)
    with pytest.raises(Refused):
        place_to_run(api, deep)


class _DiskItem:
    """磁碟上真的一項；權限記在別的地方。"""

    def __init__(self, api: _DiskApi, path: str) -> None:
        real = Path(path.replace("\\", os.sep))
        info = real.lstat()
        self._api, self._key = api, real
        self.final = path
        self.is_dir = real.is_dir()
        self.tag = JUNCTION if real.is_symlink() else 0
        self.volume, self.file = 7, info.st_ino

    def links(self) -> int:
        return self._api.links.get(self._key.name, 1)

    def permissions(self) -> str:
        return self._api.perms.get(self._key.name, BEFORE)

    def set_permissions(self, text: str) -> None:
        if not self._api.stuck:
            self._api.perms[self._key.name] = text


class _DiskApi:
    def __init__(self) -> None:
        self.perms: dict[str, str] = {}
        self.links: dict[str, int] = {}
        self.stuck = False
        self.held: set[str] = set()
        self.open: list[str] = []

    @contextmanager
    def open_item(self, path: str, how: str) -> Iterator[_DiskItem]:
        item = _DiskItem(self, path)
        if how == CHECK and item._key.name in self.held:
            raise InUse(32, path)
        self.open.append(item._key.name)
        try:
            yield item
        finally:
            self.open.remove(item._key.name)

    def children(self, path: str) -> list[str]:
        return sorted(one.name for one in Path(path.replace("\\", os.sep)).iterdir())

    def canonical(self, text: str) -> str:
        return text


class _Shared:
    def __init__(self, home: Path) -> None:
        self.disk = _DiskApi()
        self.folder = home / "cage-python"
        self.shared = self._another()

    def _another(self) -> SharedFolder:
        api: Any = self.disk
        return SharedFolder(api, self.folder, ME, {"one.py": b"1\n"})

    def restart(self) -> None:
        """小幫手重開：開著的都放掉，重新核對。"""
        self.shared._held.close()
        self.shared = self._another()

    def files(self) -> dict[str, bytes]:
        return {one.name: one.read_bytes() for one in self.folder.iterdir()}


@pytest.fixture
def shared(tmp_path) -> _Shared:
    made = _Shared(tmp_path)
    assert made.shared.ready() == str(made.folder)
    return made


def test_every_cage_may_read_the_shared_folder_and_nothing_more(shared: _Shared) -> None:
    people = f"(A;{{0}};FA;;;{ME})(A;{{0}};FA;;;SY)(A;{{0}};FA;;;BA)(A;{{0}};0x1200a9;;;S-1-15-2-2)"
    assert shared.files() == {"one.py": b"1\n"}
    # 資料夾自己的權限表，不沿用上一層的；只有這兩項，上一層沒有碰
    assert shared.disk.perms == {
        "cage-python": f"O:{ME}D:PAI{people.format('OICI')}",
        "one.py": f"O:{ME}D:AI{people.format('ID')}",
    }


def _spoil_content(shared: _Shared) -> None:
    (shared.folder / "one.py").write_bytes(b"2\n")


def _spoil_extra(shared: _Shared) -> None:
    (shared.folder / "os.py").write_bytes(b"")


def _spoil_missing(shared: _Shared) -> None:
    (shared.folder / "one.py").unlink()


def _spoil_permissions(shared: _Shared) -> None:
    shared.disk.perms["one.py"] += EVERYONE


def _spoil_folder(shared: _Shared) -> None:
    shared.disk.perms["cage-python"] += EVERYONE


_SPOILED = [_spoil_content, _spoil_extra, _spoil_missing, _spoil_permissions, _spoil_folder]


@pytest.mark.parametrize("spoil", _SPOILED)
def test_anything_out_of_place_is_put_back_first(
    shared: _Shared, spoil: Any, caplog: pytest.LogCaptureFixture
) -> None:
    right = dict(shared.disk.perms)
    spoil(shared)
    shared.restart()
    assert shared.shared.ready() == str(shared.folder)
    assert shared.files() == {"one.py": b"1\n"}
    assert shared.disk.perms == right
    # 換下來的籠子還讀得到：不留著；原因寫進紀錄檔，不帶路徑
    assert [one.name for one in shared.folder.parent.iterdir()] == ["cage-python"]
    (said,) = caplog.messages
    assert said.startswith("putting back")
    assert str(shared.folder) not in said


def test_when_it_is_right_nothing_is_written(shared: _Shared) -> None:
    before = (shared.folder / "one.py").stat().st_ino
    shared.disk.stuck = True
    shared.restart()
    shared.shared.ready()
    assert (shared.folder / "one.py").stat().st_ino == before


def test_what_was_checked_stays_open_and_is_not_opened_again(shared: _Shared) -> None:
    """再打開一次的話，籠子裡的程式可以讓它一直等。"""
    assert shared.disk.open == ["cage-python", "one.py"]
    shared.disk.held.add("one.py")
    before = list(shared.disk.open)
    assert shared.shared.ready() == str(shared.folder)
    assert shared.disk.open == before


@pytest.mark.parametrize("why", ["permissions", "held", "hard link", "owner", "cannot be replaced"])
def test_when_it_cannot_be_put_right_nothing_runs(
    shared: _Shared, why: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared.restart()
    if why == "permissions":
        _spoil_permissions(shared)
        shared.disk.stuck = True
    elif why == "held":
        shared.disk.held.add("one.py")
    elif why == "hard link":
        shared.disk.links["one.py"] = 2
    elif why == "cannot be replaced":
        _spoil_content(shared)

        def stuck(*_given: object) -> None:
            raise PermissionError(13, "denied")

        monkeypatch.setattr("touka_local.cage_folder.place_files", stuck)
    else:
        shared.disk.perms["one.py"] = "O:S-1-5-32-544D:PAI"
        shared.disk.stuck = True
    with pytest.raises(Refused) as caught:
        shared.shared.ready()
    assert caught.value.code == "run_patch_folder"
    # 沒有成功的不留著開
    assert shared.disk.open == []


# --- 識別碼、權限表、紀錄 ---------------------------------------------------


def test_the_identifier_is_worked_out_the_way_windows_does() -> None:
    # 微軟公開文件與多份公開資料都有的市集 App 名稱與識別碼
    name = "Microsoft.MicrosoftEdge_8wekyb3d8bbwe"
    known = "S-1-15-2-3624051433-2125758914-1423191267-1740899205-1073925389-3782572162-737981194"
    assert cage_sid(name) == cage_sid(name.upper()) == known


def test_names_are_random_and_recognised() -> None:
    first, second = new_cage_name(), new_cage_name()
    assert first != second
    assert is_cage_name(first)
    for other in ("Touka.Cage.", "Touka.Cage." + "G" * 32, "Microsoft.Edge", first + "x", None):
        assert not is_cage_name(other)


def test_the_cage_can_change_things_inside_but_not_the_folder_itself(world) -> None:
    name = new_cage_name()
    table, closed = world.table(name), world.table()
    sid = cage_sid(name)
    # 0x1301bf 沒有改權限、改擁有者、刪子項；根目錄自己那一條還少了刪除
    assert f"(A;;0x1201bf;;;{sid})(A;OICIIO;0x1301bf;;;{sid})" in table.root
    assert f"(A;OICIID;0x1301bf;;;{sid})" in table.folder
    assert f"(A;ID;0x1301bf;;;{sid})" in table.file
    assert table.root.startswith(f"O:{ME}D:PAI(")
    for text in (closed.root, closed.folder, closed.file):
        assert "S-1-15" not in text
        assert [part.rpartition(";")[2] for part in text.split(")")[:-1]] == [ME, "SY", "BA"]


def test_a_record_survives_the_round_trip() -> None:
    cage = Cage(
        new_cage_name(), COMFY, 7, 9, SPENT, identity=False, left=("a\ud800", "b"), left_count=2
    )
    assert parse_cage(json.loads(json.dumps(cage_entry(cage), ensure_ascii=True))) == cage


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", "Microsoft.Edge"),
        ("path", "ComfyUI"),
        ("path", None),
        ("volume", "7"),
        ("file", True),
        ("state", "open"),
        ("state", []),
        ("state", {}),
        ("identity", 1),
        ("left", "a"),
        ("left", [1]),
        ("left", ["x"] * 21),
        ("extra", 1),
    ],
)
def test_a_record_that_was_tampered_with_is_not_used(field, value) -> None:
    entry = json.loads(json.dumps(cage_entry(Cage(new_cage_name(), COMFY, 7, 9))))
    assert parse_cage(entry) is not None
    assert parse_cage({**entry, field: value}) is None


def test_the_six_ways_to_open_something() -> None:
    """沒有一種能寫內容、刪除或改擁有者；連結打開的是它自己（0x00200000）。"""
    look, change = 0x20000 | 0x80 | 0x1, 0x20000 | 0x40000 | 0x80
    itself, do_not_wait = 0x00200000, 0x100
    assert {
        # 只看狀態：多要任何一個權利（連看權限也是），別人拿著不回應時就會等（2026-12-26 實測）
        PEEK: (0x80, 1 | 2 | 4, itself),
        # 再加權限：不讀內容（1）；別人拿著不回應的話直接說有人占著，不等
        LOOK: (0x20000 | 0x80, 1 | 2 | 4, itself | do_not_wait),
        # 拿著：不准別人刪除或改名（4）
        HOLD: (look, 1 | 2, itself),
        # 核對：不准別人開著寫（2）
        CHECK: (look, 1 | 4, itself),
        CHANGE: (change, 1 | 2 | 4, itself),
        # 讀內容：什麼都准別人做；能一段一段讀的把手要多一個權利與一個選項（實測少了會錯誤 87）
        READ: (0x80 | 0x1 | 0x100000, 1 | 2 | 4, itself | do_not_wait | 0x20),
    } == cage_api.OPEN_MODES
    # 只換權限表（4）：擁有者（1）與完整性標籤（0x10）不動
    assert cage_api.DACL_SECURITY_INFORMATION == 4


# --- 開放 -----------------------------------------------------------------


def test_opening_locks_every_item_and_lists_it_last(world) -> None:
    grant = world.open()
    (cage,) = world.book.cages()
    table = world.table(cage.name)
    assert cage.state == READY
    assert [world.perm(rel) for rel in ITEMS] == [
        table.root,
        table.folder,
        table.folder,
        table.file,
        table.file,
    ]
    assert grant == Grant("ComfyUI", COMFY, writable=True, executable=True, network=True)
    assert world.book.snapshot()[1] == [(grant, True)]
    assert world.api.identities == {cage.name}
    assert world.api.perms.keys() == {_inside(rel) for rel in ITEMS}
    (baseline,) = (world.folder / "exec" / "exec_baseline").iterdir()
    assert json.loads(baseline.read_text(encoding="utf-8"))["acl_applied"] is True


def test_the_record_is_on_disk_before_the_identity_exists(world) -> None:
    seen: list[list[str]] = []

    def look(kind: str, name: str) -> None:
        if kind == "create":
            kept = json.loads(world.list_text())["cages"]
            seen.append([c["state"] for c in kept if c["name"] == name])

    world.api.before_event = look
    world.open()
    assert seen == [[MAKING]]


def test_a_folder_is_set_before_what_is_in_it(world) -> None:
    world.open()
    order = [what for kind, what in world.api.log if kind == "set"]
    assert order.index(COMFY) == 0
    assert order.index(f"{COMFY}\\custom_nodes") < order.index(f"{COMFY}\\custom_nodes\\node.py")


@pytest.mark.parametrize(
    ("spoil", "code"),
    [
        (lambda api, key: api.perms.__setitem__(key, "O:BAD:(A;;FA;;;BA)"), "not_yours"),
        (lambda api, key: api.in_use.add(key), "in_use"),
        (lambda api, key: api.denied.add(key), "unreadable"),
    ],
)
def test_what_is_wrong_is_said_before_anything_changes(world, spoil, code) -> None:
    spoil(world.api, _inside("custom_nodes\\node.py"))
    with pytest.raises(Refused) as caught:
        world.scan()
    assert (caught.value.code, caught.value.detail) == (code, "custom_nodes\\node.py")
    assert world.api.log == []


def test_the_folder_itself_is_looked_at_too(world) -> None:
    world.api.perms[_key(COMFY)] = "O:BAD:(A;;FA;;;BA)"
    with pytest.raises(Refused) as caught:
        world.scan()
    assert (caught.value.code, caught.value.detail) == ("not_yours", "")


def test_another_identifier_than_expected_is_not_used(world, monkeypatch) -> None:
    """識別碼從名稱算；Windows 給的不一樣，權限就會開給別的身分。"""
    make = world.api.create_identity
    monkeypatch.setattr(world.api, "create_identity", lambda name: make(name) + "1")
    with pytest.raises(OpenStopped) as caught:
        world.open()
    world.settle()
    assert caught.value.code == "cage_failed"
    assert world.perm() == BEFORE
    assert world.api.identities == set()


def test_the_list_is_checked_again_when_the_place_is_taken(world) -> None:
    """看過位置規則之後、佔住位置之前，別處開放了上層。"""
    scan = world.scan()
    world.book.add(AI, writable=True)
    with pytest.raises(Refused) as caught:
        world.book.begin_executable(Cage(new_cage_name(), COMFY, 7, 1), scan, None)
    assert caught.value.code == "overlap"
    assert world.book.cages() == []


@pytest.mark.parametrize(
    ("spoil", "code"),
    [
        (lambda api: api.tags.__setitem__(_inside("output"), JUNCTION), "link"),
        (lambda api: setattr(api.fs.nodes[_inside("main.py")], "links", 2), "hard_link"),
        (lambda api: api.final.__setitem__(_inside("output"), "D:\\Other"), "scan_changed"),
        (lambda api: api.perms.__setitem__(_inside("output"), "O:BAD:(A;;FA;;;BA)"), "not_yours"),
        (lambda api: api.denied.add(_inside("output")), "unreadable"),
    ],
)
def test_a_change_while_locking_stops_it(world, spoil, code) -> None:
    scan = world.scan()
    spoil(world.api)
    before = dict(world.api.perms)
    with pytest.raises(OpenStopped) as caught:
        world.open(scan=scan)
    world.settle()
    assert caught.value.code == code
    assert world.book.grants() == []
    assert world.book.cages() == []
    assert world.api.identities == set()
    bad = _inside(caught.value.detail)
    assert world.api.perms.get(bad) == before.get(bad)


def test_what_is_put_in_first_is_on_the_list(world) -> None:
    """放的時候資料夾開著、換不掉；擁有者不對的話什麼都不放（ADR-0353 PR 6b）。"""
    options = {
        "pathext": (),
        "special_acl": lambda _path: False,
        "cancelled": lambda: False,
        "progress": lambda _seen: None,
    }
    calls: list[str] = []

    def put(path: str, *, cancelled, progress) -> None:
        assert [cancelled(), progress(0)] == [False, None]
        assert [_key(path)] == world.api.held
        calls.append(path)
        world.fs.add_file(_inside(".vscode\\tasks.json"), b"{}")

    scan = world.keeper.scan(COMFY, prepare=put, **options)
    assert calls == [COMFY]
    assert any(".vscode" in item.rel for item in scan.auto_run)
    world.api.perms[_inside("")] = "O:BAD:(A;;FA;;;BA)"
    with pytest.raises(Refused, match="not_yours"):
        world.keeper.scan(COMFY, prepare=put, **options)
    assert calls == [COMFY]


def test_what_was_put_in_is_looked_at_after_the_permissions(world) -> None:
    """對不上就不開放，什麼都不留在名單上。"""
    scan = world.scan()
    seen: list[str] = []

    def changed(_cancelled) -> None:
        seen.append(world.perm("main.py"))
        raise Refused("folder_busy")

    with pytest.raises(OpenStopped, match="folder_busy"):
        world.keeper.open_executable(
            scan,
            online=True,
            verify=changed,
            pathext=(),
            special_acl=lambda _path: False,
            cancelled=lambda: False,
            progress=lambda _seen: None,
        )
    assert seen != [BEFORE]
    world.settle()
    assert (world.book.grants(), world.book.cages()) == ([], [])


def test_cancelling_during_that_look_does_not_open_it(world) -> None:
    """看自己放的東西要幾秒：這時按取消，照樣不開放（一般審查）。"""
    scan = world.scan()
    pressed: list[bool] = []
    with pytest.raises(OpenStopped, match="cancelled"):
        world.keeper.open_executable(
            scan,
            online=True,
            verify=lambda cancelled: pressed.append(cancelled()) or pressed.append(True),
            pathext=(),
            special_acl=lambda _path: False,
            cancelled=lambda: len(pressed) > 1,
            progress=lambda _seen: None,
        )
    assert pressed == [False, True]
    world.settle()
    assert world.book.grants() == []


def test_a_link_made_while_setting_is_noticed(world) -> None:
    scan = world.scan()

    def link(kind: str, what: str) -> None:
        if kind == "set" and what.endswith("main.py"):
            world.fs.nodes[_inside("main.py")].links = 2

    world.api.before_event = link
    with pytest.raises(OpenStopped) as caught:
        world.open(scan=scan)
    assert (caught.value.code, caught.value.detail) == ("hard_link", "main.py")


def _lock(world: World) -> Any:
    table = world.table(new_cage_name())
    with world.api.open_item(COMFY, HOLD):
        lock_folder(world.api, COMFY, table, Progress(lambda _rel: None))
    return table


def test_a_link_made_while_setting_stops_right_there(world) -> None:
    """設之前只有一個名稱、設完變兩個：不等第二次走訪，後面的也不再設。"""
    target = f"{COMFY}\\main.py"

    def link(kind: str, what: str) -> None:
        if (kind, what) == ("set", target):
            world.fs.nodes[_key(target)].links = 2

    world.api.before_event = link
    with pytest.raises(Refused) as caught:
        _lock(world)
    assert (caught.value.code, caught.value.detail) == ("hard_link", "main.py")
    assert world.api.log[-1] == ("set", target)


def test_what_arrives_before_a_folder_is_closed_is_set_too(world) -> None:
    """資料夾設好才列裡面的：設之前一刻才放進去的檔也列得到。"""
    late = f"{COMFY}\\output\\late.py"

    def arrive(kind: str, what: str) -> None:
        if (kind, what) == ("set", f"{COMFY}\\output"):
            world.fs.add_file(late, b"x")

    world.api.before_event = arrive
    table = _lock(world)
    assert world.api.perms[_key(late)] == table.file


@pytest.mark.parametrize("name", ["private.py", "desktop.ini"])
def test_the_second_look_catches_what_slipped_in(world, name) -> None:
    """權限對不上的檔；權限對、但會自己執行而人沒看過的檔。"""
    scan = world.scan()
    target = f"{COMFY}\\output\\{name}"

    def slip(kind: str, what: str) -> None:
        if kind == "set" and what.endswith("node.py"):
            world.fs.add_file(target, b"x")
            if name == "desktop.ini":
                (cage,) = world.book.cages()
                world.api.perms[_key(target)] = world.table(cage.name).file

    world.api.before_event = slip
    with pytest.raises(OpenStopped) as caught:
        world.open(scan=scan)
    assert caught.value.code == "folder_busy"
    assert world.book.grants() == []


def test_the_second_look_includes_the_folder_itself(world) -> None:
    scan = world.scan()

    def loosen(kind: str, what: str) -> None:
        if kind == "set" and what.endswith("node.py"):
            world.api.perms[_key(COMFY)] += EVERYONE

    world.api.before_event = loosen
    with pytest.raises(OpenStopped) as caught:
        world.open(scan=scan)
    assert (caught.value.code, caught.value.detail) == ("folder_busy", "")


def test_the_second_look_notices_a_path_that_leads_elsewhere(world) -> None:
    scan = world.scan()

    def lead(kind: str, what: str) -> None:
        if kind == "set" and what.endswith("node.py"):
            world.api.final[_inside("output")] = "D:\\Other"

    world.api.before_event = lead
    with pytest.raises(OpenStopped) as caught:
        world.open(scan=scan)
    assert (caught.value.code, caught.value.detail) in {
        ("folder_busy", "output"),
        ("scan_changed", "output"),
    }
    assert world.book.grants() == []


def test_someone_writing_during_the_second_look_stops_it(world) -> None:
    scan = world.scan()
    world.api.in_use.add(_inside("main.py"))
    with pytest.raises(OpenStopped) as caught:
        world.open(scan=scan)
    assert (caught.value.code, caught.value.detail) == ("in_use", "main.py")


def test_another_folder_at_the_same_place_is_not_the_one_that_was_seen(world) -> None:
    scan = world.scan()
    world.api.ids[_key(COMFY)] = 999
    with pytest.raises(OpenStopped) as caught:
        world.open(scan=scan)
    assert caught.value.code == "scan_changed"
    assert world.perm() == BEFORE


@pytest.mark.parametrize("after", range(7))
def test_cancelling_leaves_the_rest_as_it_was(world, after) -> None:
    with pytest.raises(OpenStopped) as caught:
        world.open(cancel_after=after)
    done = [what for kind, what in world.api.log if kind == "set"]
    world.settle()
    assert caught.value.code == "cancelled"
    assert caught.value.changed == len(done)
    assert [what for kind, what in world.api.log if kind == "set"] == done
    assert world.book.grants() == []
    assert world.api.identities == set()
    # 已經改過權限：之後要開放都得先走訪
    assert world.records.paths() == (COMFY,)


def test_taking_the_old_entry_away_meanwhile_wins(world) -> None:
    world.book.add(COMFY, writable=True)

    def revoke(kind: str, _what: str) -> None:
        if kind == "create":
            world.book.shrink("ComfyUI", COMFY, "remove")

    world.api.before_event = revoke
    with pytest.raises(OpenStopped) as caught:
        world.open()
    world.settle()
    assert caught.value.code == "list_changed"
    assert world.book.grants() == []
    assert world.book.cages() == []
    assert world.api.identities == set()


def test_the_place_is_taken_while_it_is_being_opened(world) -> None:
    world.fs.add_dir("D:\\Notes")
    world.fs.add_dir("D:\\Other")
    notes = world.book.add("D:\\Notes", writable=True)
    codes: list[str] = []
    usable: list[list[Grant]] = []

    def look(kind: str, _what: str) -> None:
        if kind != "create":
            return
        for attempt in (
            lambda: world.book.check_can_add(AI),
            lambda: world.book.check_can_request(f"{COMFY}\\output"),
            lambda: world.book.create_exec_folder(COMFY, "new"),
            lambda: world.book.check_can_add_executable(COMFY),
        ):
            with pytest.raises(Refused) as caught:
                attempt()
            codes.append(caught.value.code)
        usable.append(world.book.usable())

    world.api.before_event = look
    world.open()
    assert codes == ["cage_busy"] * 4
    assert usable == [[notes]]


def test_file_tools_cannot_use_it_from_the_moment_it_is_being_opened(world) -> None:
    grant = world.book.add(COMFY, writable=True)
    assert world.book.find("ComfyUI") == grant
    seen: list[Grant | None] = []
    world.api.before_event = lambda kind, _what: (
        seen.append(world.book.find("ComfyUI")) if kind == "create" else None
    )
    world.open()
    assert seen == [None]


# --- 現在能不能用、重新開放 ---------------------------------------------------


def test_an_older_entry_has_to_be_opened_again(world) -> None:
    world.write_list(json.dumps({"grants": [EXEC_ENTRY]}))
    (grant,) = world.book.grants()
    assert world.book.needs_reopening(grant)
    assert world.book.snapshot()[1] == [(grant, False)]
    assert world.open() == grant
    assert world.book.snapshot()[1] == [(grant, True)]
    assert not world.book.needs_reopening(grant)


def test_one_that_works_is_not_opened_twice(world) -> None:
    world.open()
    with pytest.raises(Refused) as caught:
        world.open()
    assert caught.value.code == "already_executable"
    assert world.states() == [READY]


@pytest.mark.parametrize(
    "spoil",
    [
        lambda api: api.perms.__setitem__(_key(COMFY), api.perms[_key(COMFY)] + EVERYONE),
        lambda api: api.ids.__setitem__(_key(COMFY), 999),
        lambda api: api.tags.__setitem__(_key(COMFY), OTHER_TAG),
        lambda api: api.denied.add(_key(COMFY)),
    ],
)
def test_a_folder_that_is_no_longer_the_same_cannot_be_used(world, spoil) -> None:
    grant = world.open()
    spoil(world.api)
    assert world.book.snapshot()[1] == [(grant, False)]
    assert world.book.needs_reopening(grant)


def test_not_knowing_the_mounts_is_a_pause_not_a_reason_to_reopen(world) -> None:
    grant = world.open()
    world.book._mounts = None
    assert world.book.snapshot()[1] == [(grant, False)]
    assert not world.book.needs_reopening(grant)
    # 同時也少了籠子：還沒連上 Touka 時開放不了，先不叫人去開
    world.api.tags[_key(COMFY)] = OTHER_TAG
    assert not world.book.needs_reopening(grant)
    world.book.set_mount_roots([])
    assert world.book.needs_reopening(grant)


def test_a_failed_reopening_has_already_tidied_what_the_old_cage_left(world) -> None:
    grant = world.open()
    # 上次收回到一半就斷電、名單也沒存進去的樣子：根目錄換掉了，裡面還沒整理
    world.api.perms[_key(COMFY)] = world.table().root
    world.api.perms[_inside("main.py")] = f"O:{ME}D:(A;;FA;;;WD)"
    assert world.book.needs_reopening(grant)
    with pytest.raises(Refused) as caught:
        world.open(cancel_after=0)
    assert caught.value.code == "cancelled"
    # 整理完就停：不再多建一個身分
    assert [kind for kind, _what in world.api.log].count("create") == 1
    world.settle()
    assert world.perm("main.py") == world.table().file
    assert world.book.grants() == [grant]
    assert world.book.needs_reopening(grant)
    assert world.api.identities == set()
    # 曾經開放給所有人的那個檔，請人留意
    assert [cage.left for cage in world.book.cages()] == [("main.py",)]


@pytest.mark.parametrize("how", ["touka", "window"])
def test_taking_it_away_while_the_old_cage_is_tidied_wins(world, how) -> None:
    """重新開放時先整理上一個籠子，可能要幾分鐘；這時拿掉就不能再被加回去。"""
    world.open()
    world.api.perms[_key(COMFY)] = world.table().root
    scan = world.scan()

    def take(kind: str, what: str) -> None:
        if (kind, what) == ("set", f"{COMFY}\\output") and world.book.grants():
            if how == "touka":
                world.book.shrink("ComfyUI", COMFY, "remove")
            else:
                world.book.remove("ComfyUI")

    world.api.before_event = take
    with pytest.raises(Refused) as caught:
        world.open(scan=scan)
    world.settle()
    assert caught.value.code == "list_changed"
    assert world.book.grants() == []
    assert world.book.cages() == []
    assert world.api.identities == set()
    # 只有第一次開放建過身分：這次什麼都還沒動就停了
    assert [kind for kind, _what in world.api.log].count("create") == 1


def test_another_spelling_of_the_same_place_works(world) -> None:
    grant = world.open("D:\\ai\\comfyUI")
    assert world.book.snapshot()[1] == [(grant, True)]
    world.book.remove(grant.name)
    world.settle()
    assert world.perm("main.py") == world.table().file
    assert world.book.cages() == []


def test_a_place_that_really_is_somewhere_else_is_refused(world) -> None:
    """拿著根目錄問到的位置不是人選的那一個：什麼都不設。"""
    scan = world.scan()
    world.api.final[_key(COMFY)] = "D:\\Other"
    with pytest.raises(OpenStopped) as caught:
        world.open(scan=scan)
    assert caught.value.code == "scan_changed"
    assert "set" not in [kind for kind, _what in world.api.log]


def test_reopening_uses_a_new_cage(world) -> None:
    world.open()
    (old,) = world.book.cages()
    world.api.ids[_key(COMFY)] = 999
    world.open()
    world.settle()
    (new,) = world.book.cages()
    assert new.name != old.name
    assert world.api.identities == {new.name}
    assert world.perm("custom_nodes") == world.table(new.name).folder


def _closed_outside(world: World) -> str:
    """開放過，但根目錄被改過、要重新開放；回傳舊籠子的名稱。"""
    world.open()
    world.api.perms[_key(COMFY)] = world.table().root
    (old,) = world.book.cages()
    return old.name


def test_reopening_waits_for_tidying_that_already_started(world, monkeypatch) -> None:
    """背景剛好搶先在整理上一個籠子：等它做完接著開，不會無故說「還沒整理完」。"""
    old = _closed_outside(world)
    scan = world.scan()
    waits: list[float] = []

    def done(seconds: float) -> None:
        waits.append(seconds)
        world.keeper._run("close", old, world.keeper._close)

    monkeypatch.setattr(cages_module.time, "sleep", done)
    assert world.keeper._claim("close", old)
    grant = world.open(scan=scan)
    assert len(waits) == 1
    assert world.book.is_usable(grant)


def test_waiting_for_the_tidying_can_be_cancelled(world, monkeypatch) -> None:
    old = _closed_outside(world)
    scan = world.scan()
    waits: list[float] = []

    def wait(seconds: float) -> None:
        waits.append(seconds)
        # 取消沒有用的話要變紅，不能整個卡住
        assert len(waits) < 10

    monkeypatch.setattr(cages_module.time, "sleep", wait)
    assert world.keeper._claim("close", old)
    with pytest.raises(Refused) as caught:
        world.open(scan=scan, cancel_after=3)
    assert caught.value.code == "cancelled"
    assert len(waits) == 3
    assert world.states() == [CLOSING]


def test_the_folder_taken_right_after_confirming_is_said(world) -> None:
    scan, opened = world.scan(), world.api.open_item

    def taken(path: str, how: str) -> Any:
        if how == HOLD:
            raise InUse(32, path)
        return opened(path, how)

    world.api.open_item = taken
    with pytest.raises(OpenStopped) as caught:
        world.open(scan=scan)
    assert (caught.value.code, caught.value.detail, caught.value.changed) == ("in_use", "", 0)


# --- 收回 -----------------------------------------------------------------


@pytest.mark.parametrize("how", ["window", "remove", "read_only"])
def test_taking_it_back_works_at_once_and_is_tidied_later(world, how) -> None:
    world.open()
    if how == "window":
        world.book.remove("ComfyUI")
    else:
        world.book.shrink("ComfyUI", COMFY, how)
    assert world.book.grants() == []
    assert world.states() == [CLOSING]
    assert [c["state"] for c in json.loads(world.list_text())["cages"]] == [CLOSING]
    with pytest.raises(Refused) as caught:
        world.book.check_can_add(AI)
    assert caught.value.code == "cage_busy"
    world.settle()
    closed = world.table()
    assert [world.perm(rel) for rel in ITEMS] == [
        closed.root,
        closed.folder,
        closed.folder,
        closed.file,
        closed.file,
    ]
    assert world.api.identities == set()
    assert world.book.cages() == []
    assert json.loads(world.list_text()) == {"v": 2, "grants": []}
    assert world.book.check_can_add(AI) == AI


def test_the_folder_itself_comes_first(world) -> None:
    world.open()
    world.api.log.clear()
    world.book.remove("ComfyUI")
    world.keeper.tick()
    world.waiting.pop(0)()
    assert world.api.log[0] == ("set", COMFY)


def test_what_the_cage_opened_to_others_is_closed_again(world) -> None:
    world.open()
    world.api.perms[_inside("custom_nodes\\node.py")] = f"O:{ME}D:(A;;FA;;;WD)(A;;FA;;;AC)"
    # 看起來是連結、其實有內容的資料夾，也要往裡面走
    world.api.tags[_inside("custom_nodes")] = OTHER_TAG
    world.book.remove("ComfyUI")
    world.settle()
    assert world.perm("custom_nodes\\node.py") == world.table().file
    # 權限改好了，但對方可能還開著它：請人留意
    assert [cage.left for cage in world.book.cages()] == [("custom_nodes\\node.py",)]


@pytest.mark.parametrize(
    ("entries", "told"),
    [
        ("(A;;FA;;;{me})(A;;FR;;;SY)", False),
        ("(A;;FA;;;{me})(A;;;;;OW)(D;;DC;;;CO)", False),
        ("(A;;FA;;;{me})(A;;FR;;;BU)", True),
        ("(A;;FA;;;{me})(A;;0x40000;;;S-1-15-2-9)", True),
        ('(A;;FA;;;{me})(XA;;FA;;;{me};(@User.a == "b"))', True),
        ("(A;;FA;;;{me})(OA;;CR;00299570-246d-11d0-a768-00aa006e0529;;{me})", True),
        ("NO_ACCESS_CONTROL", True),
    ],
)
def test_who_it_was_opened_to_decides_whether_you_are_told(world, entries, told) -> None:
    """只有使用者、系統、籠子自己的不用說；別人，或看不懂的寫法就要。"""
    world.open()
    world.api.perms[_inside("output")] = f"O:{ME}D:{entries.format(me=ME)}"
    world.book.remove("ComfyUI")
    world.settle()
    assert [cage.left for cage in world.book.cages()] == ([("output",)] if told else [])
    assert world.perm("output") == world.table().folder


def test_a_real_link_is_changed_itself_and_not_followed(world) -> None:
    world.open()
    world.api.tags[_inside("custom_nodes")] = JUNCTION
    inside = world.perm("custom_nodes\\node.py")
    world.book.remove("ComfyUI")
    world.settle()
    assert world.perm("custom_nodes") == world.table().folder
    assert world.perm("custom_nodes\\node.py") == inside
    # 之後寫進去的會跑到別處，要說
    assert [cage.left for cage in world.book.cages()] == [("custom_nodes",)]


def test_deep_names_do_not_pile_up_in_memory() -> None:
    """籠子能在很深的地方放很多檔：全部的路徑都留著會撐爆記憶體，而且重開又來一次。"""
    levels, files = 100, 5_000
    seen: list[int] = []

    def visit(_path: str, rel: str) -> list[str]:
        depth = rel.count("\\") + 1 if rel else 0
        if depth < levels:
            return ["d" * 250]
        seen.append(depth)
        return [f"{number:05}" for number in range(files)] if len(seen) == 1 else []

    tracemalloc.start()
    try:
        walk("D:\\x", visit)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(seen) == files + 1
    # 每個檔都留著路徑的話要 125 MB
    assert peak < 5_000_000


def test_what_is_left_is_named_and_does_not_block_the_place(world) -> None:
    world.open()
    world.api.denied.add(_inside("custom_nodes"))
    world.api.perms[_inside("main.py")] = f"O:{ME}D:(A;;FA;;;WD)"
    world.api.in_use.add(_inside("main.py"))
    world.book.remove("ComfyUI")
    world.settle()
    (cage,) = world.book.cages()
    assert (cage.state, cage.identity, cage.left_count) == (SPENT, False, 2)
    assert set(cage.left) == {"custom_nodes", "main.py"}
    # 改得到的照樣改好了
    assert world.perm("main.py") == world.table().file
    assert world.perm("output") == world.table().folder
    world.restart()
    world.settle()
    assert world.book.cages() == [cage]
    world.api.denied.clear()
    world.api.in_use.clear()
    world.open()
    assert world.states() == [READY]


@pytest.mark.parametrize(
    "spoil",
    [
        lambda api: api.perms.__setitem__(_inside("custom_nodes"), "O:BAD:(A;;FA;;;WD)"),
        lambda api: api.final.__setitem__(_inside("custom_nodes"), "D:\\Elsewhere"),
    ],
)
def test_tidying_leaves_what_is_not_yours_or_not_there(world, spoil) -> None:
    """擁有者是別人的、路徑帶到別處的：不改、不往裡面走，列出來。"""
    world.open()
    spoil(world.api)
    before = world.perm("custom_nodes"), world.perm("custom_nodes\\node.py")
    world.book.remove("ComfyUI")
    world.settle()
    (cage,) = world.book.cages()
    assert cage.left == ("custom_nodes",)
    assert (world.perm("custom_nodes"), world.perm("custom_nodes\\node.py")) == before
    assert world.perm("main.py") == world.table().file


def test_only_the_first_names_are_kept_but_all_are_counted(world) -> None:
    world.open()
    for number in range(MAX_LEFT_NAMES + 5):
        world.fs.add_file(f"{COMFY}\\output\\{number}.bin")
        world.api.denied.add(_inside(f"output\\{number}.bin"))
    world.book.remove("ComfyUI")
    world.settle()
    (cage,) = world.book.cages()
    assert (len(cage.left), cage.left_count) == (MAX_LEFT_NAMES, MAX_LEFT_NAMES + 5)
    # 讀得回來
    world.restart()
    assert world.book.cages() == [cage]


def test_names_the_cage_chose_never_break_the_list(world) -> None:
    world.open()
    for name in ("bad\ud800name", "x" * 250):
        world.fs.add_file(f"{COMFY}\\output\\{name}")
        world.api.denied.add(_inside(f"output\\{name}"))
    world.book.remove("ComfyUI")
    world.settle()
    (cage,) = world.book.cages()
    assert cage.left_count == 2
    assert max(len(name) for name in cage.left) == 200
    world.restart()
    assert world.book.load_problem is None
    assert world.book.cages() == [cage]


@pytest.mark.parametrize(
    ("links", "left"), [(2, ()), (3, ("custom_nodes\\node.py", "output\\again.py"))]
)
def test_a_file_with_more_names(world, links, left) -> None:
    """全部的名稱都在裡面才改得：少一個就表示外面也有。"""
    world.open()
    world.fs.add_file(f"{COMFY}\\output\\again.py", b"x", links=links)
    world.fs.nodes[_inside("custom_nodes\\node.py")].links = links
    world.api.ids[_inside("output\\again.py")] = world.api.ids[_inside("custom_nodes\\node.py")]
    world.api.perms[_inside("output\\again.py")] = world.perm("custom_nodes\\node.py")
    before = world.perm("custom_nodes\\node.py")
    world.book.remove("ComfyUI")
    world.settle()
    named = tuple(sorted(name for cage in world.book.cages() for name in cage.left))
    assert named == left
    assert (world.perm("custom_nodes\\node.py") == before) == bool(left)


@pytest.mark.parametrize(
    "spoil",
    [
        lambda api: api.tags.__setitem__(_inside("custom_nodes"), JUNCTION),
        lambda api: api.final.__setitem__(_inside("custom_nodes"), "D:\\Elsewhere"),
    ],
)
def test_the_second_pass_does_not_follow_a_link_either(world, spoil) -> None:
    """有硬連結時會再走一次：那一次也不能跟著連結走到別處去改。"""
    world.open()
    for rel in ("main.py", "custom_nodes\\node.py"):
        world.fs.nodes[_inside(rel)].links = 2
    world.api.ids[_inside("custom_nodes\\node.py")] = world.api.ids[_inside("main.py")]
    spoil(world.api)
    world.book.remove("ComfyUI")
    world.settle()
    (cage,) = world.book.cages()
    assert (set(cage.left), cage.left_count) == ({"custom_nodes", "main.py"}, 2)


@pytest.mark.parametrize("what", ["gone", "unreadable"])
def test_a_linked_file_that_is_lost_on_the_second_pass_is_counted(world, what) -> None:
    """有別的名稱的檔第二次才改：那時打不開或找不到，不能當成整理好了。"""
    world.open()
    node, again = _inside("custom_nodes\\node.py"), _inside("output\\again.py")
    world.fs.add_file(f"{COMFY}\\output\\again.py", b"x", links=2)
    world.fs.nodes[node].links = 2
    world.api.ids[again] = world.api.ids[node]
    opened = world.api.open_item
    times: list[str] = []

    def second(path: str, how: str) -> Any:
        if how == CHANGE and _key(path) in {node, again}:
            times.append(path)
            if len(times) > 2 and what == "unreadable":
                raise PermissionError(path)
            if len(times) > 2:
                return opened(f"{COMFY}\\main.py", how)
        return opened(path, how)

    world.api.open_item = second
    world.book.remove("ComfyUI")
    world.settle()
    (cage,) = world.book.cages()
    assert cage.left_count >= 1
    assert world.perm("custom_nodes\\node.py") != world.table().file


def test_a_record_pointing_at_a_protected_place_is_never_followed(world) -> None:
    """就算編號與權限都對得上，位置規則不准的地方也不碰。"""
    world.open()
    world.fs.add_dir(USER)
    world.api.ids[_key(USER)] = world.api.ids[_key(COMFY)]
    world.api.perms[_key(USER)] = world.perm()
    listed = json.loads(world.list_text())
    listed["cages"][0]["path"] = USER
    world.write_list(json.dumps(listed))
    before = world.api.perms[_key(USER)]
    world.settle()
    assert world.api.perms[_key(USER)] == before
    assert [cage.left_count for cage in world.book.cages()] == [WHOLE_FOLDER]


@pytest.mark.parametrize("what", ["replaced", "changed", "record"])
def test_a_folder_that_is_not_the_cages_is_left_alone_and_said(world, what) -> None:
    world.open()
    if what == "replaced":
        world.api.ids[_key(COMFY)] = 999
    elif what == "changed":
        world.api.perms[_key(COMFY)] += EVERYONE
    else:
        # 紀錄被改成使用者資料夾
        world.fs.add_dir(USER)
        listed = json.loads(world.list_text())
        listed["cages"][0]["path"] = USER
        world.write_list(json.dumps(listed))
    before = dict(world.api.perms)
    world.book.remove("ComfyUI")
    world.settle()
    (cage,) = world.book.cages()
    assert (cage.state, cage.identity, cage.left_count) == (SPENT, False, WHOLE_FOLDER)
    assert world.api.perms == before
    assert world.api.identities == set()


def test_a_folder_that_became_a_link_is_not_followed(world) -> None:
    """根目錄自己變成連結：權限改得到它，但裡面是別的地方。"""
    world.open()
    world.api.tags[_key(COMFY)] = JUNCTION
    before = world.perm("main.py")
    world.book.remove("ComfyUI")
    world.settle()
    assert world.perm() == world.table().root
    assert world.perm("main.py") == before
    assert [cage.left_count for cage in world.book.cages()] == [WHOLE_FOLDER]


def test_a_folder_that_is_gone_is_said_and_loses_its_identity(world) -> None:
    """找不到：可能是刪掉了，也可能只是改了名字，裡面都還沒整理。"""
    world.open()
    world.book.remove("ComfyUI")
    world.fs.remove_tree_for_test(COMFY)
    world.settle()
    assert [(c.state, c.identity, c.left_count) for c in world.book.cages()] == [
        (SPENT, False, WHOLE_FOLDER)
    ]
    assert world.api.identities == set()


def test_another_folder_put_there_after_the_root_was_closed_is_not_touched(world) -> None:
    """換掉根目錄之後、整理之前，上一層被換成連結：那裡的同名資料夾不是籠子的。"""
    world.open()
    opened = world.api.open_item

    def swapped(path: str, how: str) -> Any:
        if how == HOLD:
            world.api.ids[_key(COMFY)] = 999
        return opened(path, how)

    world.api.open_item = swapped
    before = world.perm("main.py")
    world.book.remove("ComfyUI")
    world.settle()
    assert world.perm("main.py") == before
    assert [cage.left_count for cage in world.book.cages()] == [WHOLE_FOLDER]


@pytest.mark.parametrize("mount", ["D:\\", COMFY, f"{COMFY}\\output"])
def test_touka_cannot_make_the_tidying_skip_a_folder(world, mount) -> None:
    world.open()
    world.book.set_mount_roots([mount])
    world.book.remove("ComfyUI")
    world.settle()
    assert world.perm() == world.table().root
    assert world.book.cages() == []


def test_one_that_is_stuck_does_not_hold_up_another(world) -> None:
    world.fs.add_dir("D:\\Second")
    world.open()
    world.open("D:\\Second")
    world.book.remove("ComfyUI")
    world.keeper.tick()
    # 第一個卡住了：它的兩個執行緒（換根目錄、刪身分）一直沒有往下走
    assert len(world.waiting) == 2
    world.waiting.clear()
    world.book.remove("Second")
    world.keeper.tick()
    assert len(world.waiting) == 2
    world.waiting.pop(0)()
    assert world.api.perms[_key("D:\\Second")] == world.table().root


def test_a_stuck_folder_does_not_keep_the_identity_alive(world) -> None:
    """換根目錄那一步卡住：身分照刪；第一次刪不掉，半分鐘後再試。"""
    world.open()
    tries: list[str] = []

    def once(kind: str, what: str) -> None:
        if kind == "delete" and not tries:
            tries.append(what)
            raise OSError(5, what)

    world.api.before_event = once
    world.book.remove("ComfyUI")
    for left in (1, 0):
        world.keeper.tick()
        for work in world.waiting[-1:]:
            work()
        world.waiting.clear()
        assert len(world.api.identities) == left
        world.clock.now += RETRY_SECONDS + 1
    assert world.states() == [CLOSING]


def test_the_window_only_names_what_is_being_opened(world) -> None:
    """別的籠子正在整理的檔名是那個籠子取的，不能出現在這一次開放的視窗裡。"""
    world.fs.add_dir("D:\\Second")
    world.open("D:\\Second")
    seen: list[tuple[str, str]] = []
    world.api.before_event = lambda kind, what: (
        seen.append((what, world.keeper.working_at())) if kind == "set" else None
    )
    world.book.remove("Second")
    world.settle()
    assert {where for _what, where in seen} == {""}
    seen.clear()
    scan, opened = world.scan(), world.api.open_item

    def noted(path: str, how: str) -> Any:
        # 設好之後的第二次走訪也要說走到哪：別的程式占著的檔會停在那裡
        if how == CHECK and _key(path) != _key(COMFY):
            seen.append((path, world.keeper.working_at()))
        return opened(path, how)

    world.api.open_item = noted
    world.open(scan=scan)
    assert len(seen) == 2 * len(ITEMS) - 1
    assert [where for _what, where in seen].count("") == 1
    assert all(what.endswith(where) for what, where in seen)
    assert world.keeper.working_at() == ""


def test_a_thread_that_cannot_start_is_tried_again(world) -> None:
    world.open()
    world.book.remove("ComfyUI")

    def full(_work: Callable[[], None]) -> None:
        raise RuntimeError

    world.keeper._spawn = full
    world.keeper.tick()
    world.keeper._spawn = world.waiting.append
    world.clock.now += RETRY_SECONDS + 1
    world.settle()
    assert world.book.cages() == []
    assert world.api.identities == set()


def test_the_identity_is_deleted_apart_from_the_tidying(world) -> None:
    """刪身分也可能卡住：它自己一個執行緒，整理不等它。"""
    world.open()
    world.book.remove("ComfyUI")
    world.keeper.tick()
    world.waiting.pop(0)()
    assert world.perm("main.py") == world.table().file
    assert world.states() == [SPENT]
    assert len(world.api.identities) == 1
    assert len(world.waiting) == 1


def test_the_same_failure_is_logged_once(world, caplog) -> None:
    """籠子能讓身分一直刪不掉：每 30 秒記一次會把別的紀錄洗掉。"""
    world.open()

    def fail(kind: str, what: str) -> None:
        if kind == "delete":
            raise OSError(5, what)

    world.api.before_event = fail
    world.book.remove("ComfyUI")
    world.settle(rounds=5)
    assert [record.message for record in caplog.records].count("cage identity failed") == 1
    assert world.keeper._told
    # 做成了就忘掉：之後再失敗是新的事
    world.api.before_event = lambda _kind, _what: None
    world.settle()
    assert not world.keeper._told


def test_an_identity_that_cannot_be_deleted_blocks_nothing(world) -> None:
    world.open()

    def fail(kind: str, what: str) -> None:
        if kind == "delete":
            raise OSError(5, what)

    world.api.before_event = fail
    world.book.remove("ComfyUI")
    world.settle()
    (cage,) = world.book.cages()
    assert (cage.state, cage.identity) == (SPENT, True)
    assert world.perm("main.py") == world.table().file
    assert world.book.check_can_add(AI) == AI
    world.restart()
    world.api.before_event = lambda _kind, _what: None
    world.settle()
    assert world.book.cages() == []
    assert world.api.identities == set()


def test_a_folder_that_cannot_be_closed_still_loses_its_identity(world) -> None:
    """根目錄一直換不掉：籠子照樣作廢，位置佔住、一直再試，不會說整理好了。"""
    world.open()

    def fail(kind: str, what: str) -> None:
        if (kind, what) == ("set", COMFY):
            raise OSError(5, what)

    world.api.before_event = fail
    world.book.remove("ComfyUI")
    world.settle()
    assert world.api.identities == set()
    assert [(cage.state, cage.identity) for cage in world.book.cages()] == [(CLOSING, False)]
    world.api.before_event = lambda _kind, _what: None
    world.settle()
    assert world.perm() == world.table().root
    assert world.book.cages() == []


def test_only_half_a_minute_later_is_it_tried_again(world) -> None:
    world.open()
    tries: list[str] = []

    def fail(kind: str, what: str) -> None:
        if kind == "delete":
            tries.append(what)
            raise OSError(5, what)

    world.api.before_event = fail
    world.book.remove("ComfyUI")
    for _ in range(5):
        world.keeper.tick()
        while world.waiting:
            world.waiting.pop(0)()
    assert len(tries) == 1
    world.settle(rounds=2)
    assert len(tries) >= 2


def _full(_path: object, _text: str) -> None:
    raise OSError(28, "full")


def test_a_full_disk_does_not_bring_it_back(world, monkeypatch) -> None:
    world.open()
    revision = world.book.revision
    with monkeypatch.context() as patch:
        patch.setattr(grants_module, "durable_replace_text", _full)
        with pytest.raises(Refused) as caught:
            world.book.remove("ComfyUI")
        assert caught.value.code == "stopped_not_saved"
        assert world.book.grants() == []
        assert world.book.revision > revision
        world.settle()
        assert world.perm() == world.table().root
        assert world.api.identities == set()
    # 名單沒存進去就重開：根目錄已經換掉，不會又能用
    world.restart()
    assert [usable for _grant, usable in world.book.snapshot()[1]] == [False]


def test_a_full_disk_and_a_folder_held_by_others_do_not_bring_it_back(world, monkeypatch) -> None:
    """名單存不進去，根目錄也換不掉，這時重開：還是不能用。"""
    grant = world.open()

    def fail(kind: str, what: str) -> None:
        if (kind, what) == ("set", COMFY):
            raise OSError(5, what)

    world.api.before_event = fail
    with monkeypatch.context() as patch:
        patch.setattr(grants_module, "durable_replace_text", _full)
        with pytest.raises(Refused):
            world.book.remove("ComfyUI")
        world.settle()
    world.restart()
    assert world.states() == [READY]
    assert world.book.snapshot()[1] == [(grant, False)]
    assert world.book.needs_reopening(grant)


def test_a_baseline_that_cannot_be_read_counts_as_none(world, monkeypatch) -> None:
    """主視窗與連 Touka 的執行緒都會問：讀不到就是不能用，不能丟錯。"""
    grant = world.open()

    def locked(_path: Path) -> bool:
        raise PermissionError(13, "locked")

    monkeypatch.setattr("pathlib.Path.exists", locked)
    assert not world.book.is_usable(grant)


def test_a_list_that_did_not_fit_is_saved_later(world, monkeypatch) -> None:
    world.open()
    with monkeypatch.context() as patch:
        patch.setattr(grants_module, "durable_replace_text", _full)
        with pytest.raises(Refused):
            world.book.remove("ComfyUI")
        # 全部都做完了，只有名單一直沒存進去
        world.settle()
        assert json.loads(world.list_text())["grants"] != []
    world.settle(rounds=1)
    assert json.loads(world.list_text()) == {"v": 2, "grants": []}


def test_a_full_disk_is_not_tried_on_every_tick(world, monkeypatch) -> None:
    world.open()
    tries: list[int] = []

    def full(_path: object, _text: str) -> None:
        tries.append(1)
        raise OSError(28, "full")

    monkeypatch.setattr(grants_module, "durable_replace_text", full)
    with pytest.raises(Refused):
        world.book.remove("ComfyUI")
    world.settle()
    tries.clear()
    for _ in range(20):
        world.keeper.tick()
        while world.waiting:
            world.waiting.pop(0)()
    assert len(tries) == 1


# --- 名單檔 ---------------------------------------------------------------


@pytest.mark.parametrize("spoil", ["", "{", "[]", '{"grants": [], "cages": 1}', "cage"])
def test_a_broken_list_is_kept_aside_and_nothing_is_cleaned(world, spoil) -> None:
    world.open()
    broken = world.list_text().replace("Touka.Cage.", "Other.App.") if spoil == "cage" else spoil
    before = dict(world.api.perms), set(world.api.identities)
    world.write_list(broken)
    world.settle()
    assert world.book.load_problem == LIST_BROKEN
    assert world.book.grants() == []
    assert (dict(world.api.perms), set(world.api.identities)) == before
    assert (world.folder / "grants.json.broken").read_text(encoding="utf-8") == broken
    # 同一個位置照樣開得回來
    world.open()
    assert world.states() == [READY]


def test_a_list_that_cannot_be_read_now_is_never_overwritten(world, monkeypatch) -> None:
    world.open()
    text = world.list_text()

    def locked(_path: object) -> str:
        raise PermissionError(13, "locked")

    monkeypatch.setattr(grants_module, "read_durable_text", locked)
    monkeypatch.setattr(grants_module.time, "sleep", lambda _seconds: None)
    world.restart()
    assert world.book.load_problem == LIST_UNREADABLE
    world.fs.add_dir("D:\\Notes")
    with pytest.raises(Refused) as caught:
        world.book.add("D:\\Notes", writable=True)
    assert caught.value.code == LIST_UNREADABLE
    world.settle()
    assert world.list_text() == text


def test_a_short_lock_is_waited_out(world, monkeypatch) -> None:
    world.open()
    real, tries = grants_module.read_durable_text, iter([True, True, False])

    def briefly(path: Path) -> str:
        if next(tries):
            raise PermissionError(13, "locked")
        return real(path)

    monkeypatch.setattr(grants_module, "read_durable_text", briefly)
    monkeypatch.setattr(grants_module.time, "sleep", lambda _seconds: None)
    world.restart()
    assert len(world.book.grants()) == 1


def test_an_opening_that_was_cut_short_is_told_once(world) -> None:
    cage = Cage(new_cage_name(), COMFY, 7, 1, MAKING)
    world.write_list(json.dumps({"grants": [], "cages": [cage_entry(cage)]}))
    assert world.book.interrupted == (COMFY,)
    world.settle()
    world.restart()
    assert world.book.interrupted == ()


# --- 每一步都當機一次、每一次寫檔與系統呼叫都失敗一次 --------------------------------

_WRITERS = ((grants_module, "durable_replace_text"), (records_module, "durable_write_text"))


class Snapshots:
    """每個會改東西的動作之前，把磁碟上的紀錄與系統的樣子留一份。"""

    def __init__(self, world: World, monkeypatch: pytest.MonkeyPatch) -> None:
        self.world = world
        self.taken: list[tuple[str, Path, dict[str, Any]]] = []
        world.api.before_event = lambda kind, what: self.take(f"{kind} {what}")
        for module, name in _WRITERS:
            real = getattr(module, name)

            def write(path: Path, text: str, real: Any = real) -> None:
                self.take(f"write {path.name}")
                real(path, text)

            monkeypatch.setattr(module, name, write)

    def take(self, label: str) -> None:
        api = self.world.api
        place = self.world.folder.parent / f"snap-{len(self.taken)}"
        shutil.copytree(self.world.folder, place)
        kept = ("identities", "perms", "tags", "ids")
        state = {key: copy.deepcopy(getattr(api, key)) for key in kept}
        self.taken.append((label, place, state))


def _after_crash(world: World, place: Path, state: dict[str, Any]) -> World:
    again = World(world.fs, place, world.clock)
    for key, value in state.items():
        setattr(again.api, key, copy.deepcopy(value))
    again.settle()
    return again


def _consistent(world: World, label: str) -> None:
    """名單、籠子紀錄、身分對得上，沒有做到一半的。"""
    assert [c.state for c in world.book.cages() if c.state != READY] == [], label
    assert world.api.identities == {c.name for c in world.book.cages()}, label


@pytest.mark.parametrize("kind", ["new", "was_plain", "older"])
def test_a_crash_at_any_step_of_opening(world, monkeypatch, kind) -> None:
    if kind == "was_plain":
        world.book.add(COMFY, writable=True)
    elif kind == "older":
        world.write_list(json.dumps({"grants": [EXEC_ENTRY]}))
    listed = world.book.grants()
    scan = world.scan()
    with monkeypatch.context() as patch:
        snapshots = Snapshots(world, patch)
        world.open(scan=scan)
    assert len(snapshots.taken) == 2 + 1 + len(ITEMS) + 2
    for label, place, state in snapshots.taken:
        again = _after_crash(world, place, state)
        _consistent(again, label)
        # 沒有開成；已經改的留著，沒處理到的不碰，身分不留
        assert again.book.grants() == listed, label
        assert again.api.perms == state["perms"], label
        assert again.api.identities == set(), label


def test_a_crash_at_any_step_of_taking_it_back(world, monkeypatch) -> None:
    grant = world.open()
    with monkeypatch.context() as patch:
        snapshots = Snapshots(world, patch)
        world.book.remove("ComfyUI")
        world.settle()
    assert len(snapshots.taken) >= 3 + len(ITEMS)
    for number, (label, place, state) in enumerate(snapshots.taken):
        again = _after_crash(world, place, state)
        _consistent(again, label)
        if number == 0:
            # 名單還沒存進去就當機：等於還沒拿掉
            assert again.book.grants() == [grant], label
            continue
        assert again.book.grants() == [], label
        assert again.perm() == world.table().root, label
        assert again.perm("custom_nodes\\node.py") == world.table().file, label


def _fail_write(monkeypatch: pytest.MonkeyPatch, number: int) -> list[str]:
    """第 ``number`` 次寫檔失敗；回傳寫過的。"""
    seen: list[str] = []
    for module, name in _WRITERS:
        real = getattr(module, name)

        def write(path: Path, text: str, real: Any = real) -> None:
            seen.append(path.name)
            if len(seen) - 1 == number:
                raise OSError(28, "full")
            real(path, text)

        monkeypatch.setattr(module, name, write)
    return seen


@pytest.mark.parametrize("number", range(4))
def test_any_write_that_fails_while_opening(world, monkeypatch, number) -> None:
    with monkeypatch.context() as patch:
        seen = _fail_write(patch, number)
        with pytest.raises(Refused):
            world.open()
        world.settle()
    assert len(seen) > number
    for _ in range(2):
        world.settle()
        _consistent(world, seen[number])
        assert world.book.grants() == []
        world.restart()


@pytest.mark.parametrize("number", range(4))
def test_any_write_that_fails_while_taking_it_back(world, monkeypatch, number) -> None:
    world.open()
    with monkeypatch.context() as patch:
        _fail_write(patch, number)
        if number == 0:
            with pytest.raises(Refused):
                world.book.remove("ComfyUI")
        else:
            world.book.remove("ComfyUI")
        world.settle()
    for _ in range(2):
        world.settle()
        assert world.book.grants() == []
        assert world.book.cages() == []
        assert world.api.identities == set()
        world.restart()


@pytest.mark.parametrize("number", range(len(ITEMS) + 1))
def test_any_system_call_that_fails_while_opening(world, number) -> None:
    calls = iter(range(10_000))

    def once(_kind: str, what: str) -> None:
        if next(calls) == number:
            raise OSError(5, what)

    world.api.before_event = once
    with pytest.raises(OpenStopped):
        world.open()
    world.settle()
    _consistent(world, str(number))
    assert world.book.grants() == []


@pytest.mark.parametrize("number", range(len(ITEMS) + 2))
def test_any_system_call_that_fails_while_taking_it_back(world, number) -> None:
    """失敗一次：根目錄與身分之後再試，裡面的項目說得出是哪一個。"""
    world.open()
    calls = iter(range(10_000))

    def once(_kind: str, what: str) -> None:
        if next(calls) == number:
            raise OSError(5, what)

    world.api.before_event = once
    world.book.remove("ComfyUI")
    world.settle()
    assert world.perm() == world.table().root
    assert world.api.identities == set()
    left = [name for cage in world.book.cages() for name in cage.left]
    assert [world.perm(name) == world.table().file or "." not in name for name in left] == [
        "." not in name for name in left
    ]
    assert len(left) <= 1


# --- 裡面的程式還沒收乾淨（PR 4c-2）---------------------------------------------


def _running(world: World) -> str:
    """開放好、正在跑的。"""
    world.open()
    (cage,) = world.book.cages()
    world.unsettled.add(cage.name)
    return cage.name


def test_a_running_cage_does_not_lock_itself_out(world) -> None:
    _running(world)
    (grant,) = world.book.grants()
    assert world.book.is_usable(grant)


def test_taking_it_back_tidies_at_once_and_again_when_the_programs_are_gone(world) -> None:
    """等停乾淨才整理的話，停不掉的程式就一直讀寫得到；只整理一遍的話，中間新建的沒人整理。"""
    name = _running(world)
    opened = world.table(name)
    world.api.perms[_inside("output")] = opened.folder + "(A;;FA;;;WD)"
    world.book.remove("ComfyUI")
    world.settle(1)
    assert world.perm("main.py") == world.table().file
    (cage,) = world.book.cages()
    assert (cage.state, cage.identity) == (CLOSING, True)
    assert (cage.left, cage.left_count) == (("output",), 1)
    assert world.api.identities == {name}
    # 還沒收乾淨：不重做，也不刪身分
    changed = len(world.api.log)
    world.settle(3)
    assert len(world.api.log) == changed
    # 第一遍之後才出現的
    world.fs.add_file(f"{COMFY}\\late.txt")
    world.api.perms[_inside("late.txt")] = opened.file + "(A;;FA;;;WD)"
    world.unsettled.clear()
    world.settle(2)
    assert world.perm("late.txt") == world.table().file
    (cage,) = world.book.cages()
    assert (cage.state, cage.identity) == (SPENT, False)
    # 第一遍看到的，第二遍已經看不出來：要合起來
    assert (cage.left, cage.left_count) == (("output", "late.txt"), 2)
    assert world.api.identities == set()


def test_what_both_rounds_see_is_counted_once(world) -> None:
    name = _running(world)
    world.api.denied.add(_inside("main.py"))
    world.book.remove("ComfyUI")
    world.settle(1)
    world.restart()
    world.settle(1)
    world.unsettled.discard(name)
    world.settle(2)
    (cage,) = world.book.cages()
    assert (cage.left, cage.left_count) == (("main.py",), 1)


def test_the_place_stays_taken_until_the_programs_are_gone(world) -> None:
    """整理做不了（資料夾被換過）也一樣：還有程式活著的位置不能開放給別的用途。"""
    _running(world)
    world.api.ids[_key(COMFY)] = 999
    world.book.remove("ComfyUI")
    world.settle(2)
    (cage,) = world.book.cages()
    world.book.change_cage(cage.name, state=SPENT)
    with pytest.raises(Refused, match="cage_busy"):
        world.book.add(COMFY, writable=False, scan=world.scan())
    world.unsettled.clear()
    world.settle(1)
    world.book.add(COMFY, writable=False, scan=world.scan())


def _until_stopped(world: World, monkeypatch, after: float | None) -> None:
    """每等一次就過一秒；``after`` 秒後裡面的程式都沒了。"""
    began = world.clock.now

    def wait(_seconds: float) -> None:
        world.clock.now += 1
        if after is not None and world.clock.now - began >= after:
            world.unsettled.clear()

    monkeypatch.setattr("touka_local.cages.time.sleep", wait)


def test_reopening_waits_until_the_old_programs_are_gone(world, monkeypatch) -> None:
    old = _running(world)
    world.api.perms[_inside("")] = world.table().root
    _until_stopped(world, monkeypatch, 3)
    world.open()
    cages = {cage.name: cage.state for cage in world.book.cages()}
    assert cages.pop(old) == SPENT
    assert list(cages.values()) == [READY]


def test_reopening_says_so_when_they_do_not_go_away(world, monkeypatch) -> None:
    old = _running(world)
    world.api.perms[_inside("")] = world.table().root
    _until_stopped(world, monkeypatch, None)
    with pytest.raises(Refused) as caught:
        world.open()
    assert caught.value.code == "cage_not_stopped"
    assert world.api.identities == {old}


# --- 哪些籠子可以跑（PR 4c-2）------------------------------------------------


def _number(world: World) -> int | None:
    name = world.book.cage_at(COMFY)
    return None if name is None else world.running.number(name)


def test_it_may_run_only_once_it_is_saved(world, monkeypatch) -> None:
    seen = []
    save = world.book._save

    def look(*given: Any) -> None:
        seen.append([world.running.number(cage.name) for cage in given[1]])
        save(*given)

    monkeypatch.setattr(world.book, "_save", look)
    world.open()
    assert seen == [[None], [None]]
    assert _number(world) is not None


@pytest.mark.parametrize("how", ["window", "touka"])
def test_taking_it_back_stops_it_while_someone_else_is_saving(world, how) -> None:
    """別的存檔卡住、拿著名單的鎖：按了收回還是馬上停，畫面與租約要看的也都讀得到。"""
    world.open()
    (cage,) = world.book.cages()
    before = world.running.number(cage.name)
    holding, go_on = threading.Event(), threading.Event()

    def hold() -> None:
        with world.book._lock:
            holding.set()
            assert go_on.wait(20)

    take = (
        (lambda: world.book.remove("ComfyUI"))
        if how == "window"
        else (lambda: world.book.shrink("ComfyUI", COMFY, "remove"))
    )
    threads = [threading.Thread(target=hold, daemon=True), threading.Thread(target=take)]
    threads[0].start()
    assert holding.wait(10)
    threads[1].start()
    try:
        end = time.monotonic() + 10
        while world.running.number(cage.name) is not None and time.monotonic() < end:
            time.sleep(0.005)
        assert world.running.number(cage.name) is None

        def read() -> list[object]:
            book = world.book
            book.set_mount_roots([])
            looks = (book.grants, book.cages, book.snapshot, book.mount_roots, book.mounts_known)
            return [look() for look in (*looks, book.helper_is_exposed, book.paused_names)]

        with ThreadPoolExecutor(1) as pool:
            assert len(pool.submit(read).result(timeout=10)) == 7
        assert world.running.number(cage.name) is None
    finally:
        go_on.set()
        for thread in threads:
            thread.join(10)
    assert world.running.number(cage.name) is None
    assert world.book.grants() == []
    assert before is not None


def test_taking_back_something_else_changes_nothing(world) -> None:
    world.open()
    before = _number(world)
    with pytest.raises(Refused, match="not_found"):
        world.book.shrink("ComfyUI", "D:\\Other", "remove")
    world.book.remove("nothing")
    assert _number(world) == before


def test_a_mount_over_the_folder_stops_it(world) -> None:
    """Touka 回報這個資料夾掛進了容器：停；之後拿掉了，號碼也和以前不同。"""
    world.open()
    first = _number(world)
    world.book.set_mount_roots([])
    assert _number(world) == first
    world.book.set_mount_roots([f"{COMFY}\\output"])
    assert _number(world) is None
    world.book.set_mount_roots([])
    assert _number(world) not in {None, first}


def test_it_waits_for_the_mounts(world) -> None:
    """小幫手剛啟動：還不知道哪裡會被容器碰到。"""
    world.open()
    (cage,) = world.book.cages()
    fresh = RunCages(lambda: None)
    book = GrantBook(
        world.folder / "grants.json",
        fs=world.fs,
        env=world.book._env,
        drive_type=lambda _anchor: "fixed",
        exec_records=world.records,
        running=fresh,
    )
    book.save_again()
    assert fresh.number(cage.name) is None
    book.set_mount_roots([])
    assert fresh.number(cage.name) is not None


def test_reopening_gives_another_cage_another_number(world) -> None:
    world.open()
    first = _number(world)
    world.api.perms[_inside("")] = world.table().root
    world.open()
    assert _number(world) not in {None, first}


# --- 定期檢查要的：看過了、停用（ADR-0353 PR 4e）-----------------------------


def _watched(world: World) -> Cage:
    (cage,) = world.book.watched()
    return cage


def test_only_what_fits_in_the_window_becomes_the_baseline(world, monkeypatch) -> None:
    """按確認只認得清單上顯示的；籠子裡的程式能放很多、再故意讓自己被停用，等人重新開放。"""
    monkeypatch.setattr(scan_module, "MAX_SHOWN_PER_KIND", 2)
    for name in ("a", "b", "c"):
        world.fs.add_file(f"{COMFY}\\{name}.lnk")
    world.open()
    assert set(world.records.load_baseline(COMFY)) == {("a.lnk", False), ("b.lnk", False)}


def test_what_you_have_seen_is_added_to_what_you_saw_before(world) -> None:
    world.fs.add_file(f"{COMFY}\\a.lnk", b"1")
    world.open()
    cage = _watched(world)
    before = world.records.load_baseline(COMFY)
    assert world.book.accept_baseline(cage, {("b.lnk", False): "2"})
    assert world.records.load_baseline(COMFY) == {**before, ("b.lnk", False): "2"}


@pytest.mark.parametrize("how", ["taken out", "opened again", "no baseline"])
def test_a_result_that_came_too_late_changes_nothing(world, how) -> None:
    """檢查或視窗開著的時候，人可能已經拿掉、又在同一個位置重新開放。"""
    world.open()
    old = _watched(world)
    if how == "no baseline":
        world.records.drop_baseline(COMFY)
    else:
        world.book.remove("ComfyUI")
        world.settle()
    if how == "opened again":
        world.open()
        assert _watched(world) != old
    saved = world.records.load_baseline(COMFY) if how == "opened again" else None
    assert not world.book.still_watched(old)
    assert not world.book.accept_baseline(old, {("x", False): "1"})
    if how != "no baseline":
        assert not world.book.stop_using(old)
    if saved is None:
        assert not world.records.has_baseline(COMFY)
    else:
        assert world.records.load_baseline(COMFY) == saved
        assert world.book.usable() == []
        assert world.book.snapshot()[1][0][1]


def test_stopping_takes_the_cage_back_but_keeps_the_folder_on_the_list(world) -> None:
    grant = world.open()
    cage = _watched(world)
    assert world.running.number(cage.name) is not None
    assert world.book.stop_using(cage)
    # 這一刻起就不能跑，裡面的程式也停（號碼不見了）
    assert world.running.number(cage.name) is None
    assert world.book.snapshot()[1] == [(grant, False)]
    assert world.states() == [CLOSING]
    assert not world.records.has_baseline(COMFY)
    world.settle()
    assert world.book.cages() == []
    assert world.perm() == world.table().root
    assert world.api.identities == set()
    assert world.book.needs_reopening(grant)
    assert world.open() == grant


@pytest.mark.parametrize("full", [False, True])
def test_stopping_holds_after_a_restart(world, monkeypatch, full) -> None:
    grant = world.open()
    with monkeypatch.context() as patch:
        if full:
            patch.setattr(grants_module, "durable_replace_text", _full)
        assert world.book.stop_using(_watched(world))
    world.restart()
    assert world.book.snapshot()[1] == [(grant, False)]
    assert world.book.needs_reopening(grant) or world.states() == [CLOSING]


def test_stopping_twice_or_after_taking_out_does_nothing(world) -> None:
    world.open()
    cage = _watched(world)
    assert world.book.stop_using(cage)
    assert not world.book.stop_using(cage)
    assert world.book.watched() == []
