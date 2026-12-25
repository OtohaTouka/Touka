"""每個可以跑程式的資料夾能不能上網（ADR-0382，小幫手 0.19.0）：存檔、關掉、重開後還是關著。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from test_local_helper_cage import COMFY, EXEC_ENTRY, World, _inside
from touka_local import exec_records as records_module
from touka_local import grants as grants_module
from touka_local.errors import Refused
from touka_local.exec_records import NETWORK_FOLDER
from touka_local.fsops import previous_path, temporary_path
from touka_local.grants import LIST_BROKEN, Grant
from touka_local.revoke import CHANGE_NO_NETWORK, CHANGE_READ_ONLY, CHANGE_REMOVE

if TYPE_CHECKING:
    from collections.abc import Callable

ONLINE = {**EXEC_ENTRY, "network": True}
OFFLINE = {**EXEC_ENTRY, "network": False}
NOTES = {"name": "Notes", "path": "D:\\Notes", "writable": True}


@pytest.fixture
def world(fs, tmp_path, clock) -> World:
    fs.add_file(f"{COMFY}\\main.py", b"print()")
    home = tmp_path / "home"
    home.mkdir()
    return World(fs, home, clock)


def _saved(world: World) -> dict[str, Any]:
    return json.loads(world.list_text())


def _close(world: World) -> tuple[Grant, int, str]:
    return world.book.shrink("ComfyUI", COMFY, CHANGE_NO_NETWORK)


def _number(world: World) -> int | None:
    return world.running.number(world.book.cage_at(COMFY) or "")


def _online(world: World) -> bool:
    (grant,) = world.book.grants()
    return grant.network


def _refused(work: Callable[[], object]) -> str:
    with pytest.raises(Refused) as caught:
        work()
    return caught.value.code


def _notes(world: World) -> list[Path]:
    return sorted((world.folder / "exec" / NETWORK_FOLDER).iterdir())


def _break(monkeypatch: pytest.MonkeyPatch, *, the_list: bool, the_note: bool) -> None:
    """名單檔、另外記的那一份存不進去（被占住、磁碟滿了）。刪檔還做得到。"""

    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "disk full")

    if the_list:
        monkeypatch.setattr(grants_module, "durable_replace_text", fail)
    if the_note:
        monkeypatch.setattr(records_module, "durable_write_text", fail)


def _raise_full(*_args: object, **_kwargs: object) -> None:
    raise OSError(28, "disk full")


def _keep_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """另外記的那一份也刪不掉。"""
    remove = Path.unlink

    def stuck(path: Path, missing_ok: bool = False) -> None:
        if path.parent.name == NETWORK_FOLDER:
            raise PermissionError(5, "denied")
        remove(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", stuck)


# --- 存檔的格式 ---


def test_a_folder_opened_in_the_main_window_can_go_online(world: World) -> None:
    assert world.open() == Grant("ComfyUI", COMFY, writable=True, executable=True, network=True)
    assert _saved(world)["v"] == 2
    assert _saved(world)["grants"] == [ONLINE]


def test_a_list_from_before_is_read_as_online_and_saved_at_once(world: World) -> None:
    """0.18.0 以前沒有這個設定，那時都能上網。"""
    world.write_list(json.dumps({"grants": [NOTES, EXEC_ENTRY]}))
    assert [grant.network for grant in world.book.grants()] == [False, True]
    assert _saved(world) == {"v": 2, "grants": [NOTES, ONLINE]}
    assert not world.book.unsaved
    world.restart()
    assert [grant.network for grant in world.book.grants()] == [False, True]


def test_a_list_from_before_that_cannot_be_saved_yet_is_saved_later(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_note=False)
        world.write_list(json.dumps({"grants": [EXEC_ENTRY]}))
        assert _online(world)
        assert world.book.unsaved
        assert "v" not in _saved(world)
    world.settle()
    assert _saved(world) == {"v": 2, "grants": [ONLINE]}


def test_a_list_with_nothing_to_change_is_not_written_again(world: World) -> None:
    world.write_list(json.dumps({"v": 2, "grants": [NOTES, OFFLINE]}))
    assert [grant.network for grant in world.book.grants()] == [False, False]
    assert world.book.revision == 0
    # 沒有縮排：還是手寫的那一份
    assert "\n" not in world.list_text()


@pytest.mark.parametrize(
    "payload",
    [
        {"v": 2, "grants": [EXEC_ENTRY]},
        {"v": 2, "grants": [{**EXEC_ENTRY, "network": None}]},
        {"v": 2, "grants": [{**EXEC_ENTRY, "network": 1}]},
        {"v": 2, "grants": [{**EXEC_ENTRY, "network": "yes"}]},
        {"v": 2, "grants": [{**NOTES, "network": True}]},
        {"grants": [ONLINE]},
        {"v": 1, "grants": [EXEC_ENTRY]},
        {"v": 3, "grants": [ONLINE]},
        {"v": "2", "grants": [ONLINE]},
        {"v": 2.0, "grants": [ONLINE]},
        {"v": True, "grants": [ONLINE]},
        {"v": None, "grants": [EXEC_ENTRY]},
    ],
)
def test_a_list_that_does_not_say_clearly_is_not_understood(
    world: World, payload: dict[str, Any]
) -> None:
    world.write_list(json.dumps(payload))
    assert world.book.load_problem == LIST_BROKEN
    assert world.book.grants() == []


# --- 關掉 ---


def test_closing_stops_what_runs_and_lasts(world: World) -> None:
    world.open()
    number = _number(world)
    grant, revision, done = _close(world)
    assert (grant.name, done) == ("ComfyUI", CHANGE_NO_NETWORK)
    assert revision == world.book.revision
    # 換了號碼：正在跑的、在等人按的都作廢；資料夾照樣能用
    assert _number(world) not in {None, number}
    assert world.book.snapshot()[1] == [(world.book.grants()[0], True)]
    assert not _online(world)
    assert _saved(world)["grants"] == [OFFLINE]
    world.restart()
    assert not _online(world)
    assert _number(world) is not None


def test_nothing_starts_until_it_is_written_down(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """停完到存好之間來了新的指令：拿不到號碼。"""
    world.open()
    seen: list[tuple[int | None, bool]] = []
    save, mark = grants_module.durable_replace_text, records_module.durable_write_text

    def saving(file: Path, text: str) -> None:
        seen.append((_number(world), _online(world)))
        save(file, text)

    def marking(file: Path, text: str) -> None:
        seen.append((_number(world), False))
        mark(file, text)

    monkeypatch.setattr(grants_module, "durable_replace_text", saving)
    monkeypatch.setattr(records_module, "durable_write_text", marking)
    _close(world)
    assert seen == [(None, False), (None, False)]


def test_closing_twice_stops_nothing(world: World) -> None:
    world.open()
    _close(world)
    number, revision, text = _number(world), world.book.revision, world.list_text()
    assert _close(world)[1:] == (revision, CHANGE_NO_NETWORK)
    assert (_number(world), world.list_text()) == (number, text)


def test_a_folder_opened_again_at_that_very_moment_is_closed_too(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """等名單的鎖的時候剛好重新開放好：那一瞬間拿到號碼的指令也作廢。"""
    world.open()
    assert world.book.stop_using(world.book.watched()[0])
    world.settle()
    numbers: list[int | None] = []
    lock = world.book._lock

    class Late:
        def __enter__(self) -> None:
            if not numbers:
                numbers.append(None)
                world.open()
                numbers[0] = _number(world)
            lock.acquire()

        def __exit__(self, *_error: object) -> None:
            lock.release()

    withdraw = world.running.withdraw

    def first(cages: Any) -> None:
        withdraw(cages)
        if world.book._lock is lock:
            monkeypatch.setattr(world.book, "_lock", Late())

    monkeypatch.setattr(world.running, "withdraw", first)
    _close(world)
    assert numbers[0] is not None
    assert _number(world) not in {None, numbers[0]}
    assert not _online(world)


def test_taking_one_out_counts_as_one_change(world: World) -> None:
    """Touka 只在差一次時留著別的資料夾能不能上網。"""
    world.open()
    revision = world.book.revision
    assert world.book.shrink("ComfyUI", COMFY, CHANGE_REMOVE)[1] == revision + 1


def test_a_list_that_cannot_be_saved_is_closed_all_the_same(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """名單檔一直寫不進去就重開：檔裡還寫著能上網，照記號算。"""
    world.open()
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_note=False)
        assert _close(world)[2] == CHANGE_NO_NETWORK
        assert (_online(world), world.book.unsaved) == (False, True)
        assert _saved(world)["grants"] == [ONLINE]
        world.restart()
        assert (_online(world), _number(world) is not None) == (False, True)
        assert _saved(world)["grants"] == [ONLINE]
    world.settle()
    assert _saved(world)["grants"] == [OFFLINE]


def test_the_note_also_beats_a_list_from_before(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.open()
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_note=False)
        _close(world)
        old = _saved(world)
        world.write_list(json.dumps({"grants": [EXEC_ENTRY], "cages": old["cages"]}))
        assert not _online(world)
    world.restart()
    assert not _online(world)


def test_a_disk_that_is_full_does_not_undo_it(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """什麼都寫不進去時把記著能上網的那一份刪掉：沒有記的不算能上網，重開後還是關著。"""
    world.open()
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_note=True)
        assert _close(world)[2] == CHANGE_NO_NETWORK
        assert _notes(world) == []
        world.restart()
        assert (_online(world), _number(world) is not None) == (False, True)
    world.settle()
    assert _saved(world)["grants"] == [OFFLINE]
    assert world.book.stop_using(world.book.watched()[0])
    world.settle()
    assert not world.open().network


@pytest.mark.parametrize("left", [temporary_path, previous_path])
def test_a_note_left_half_written_is_not_a_yes(
    world: World, monkeypatch: pytest.MonkeyPatch, left: Callable[[Path], Path]
) -> None:
    """寫到一半斷電：正式檔不在，只剩暫存的或換下來的。拿掉時一起刪掉。"""
    world.open()
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_note=False)
        _close(world)
        (note,) = _notes(world)
        note.rename(left(note))
    world.restart()
    assert not _online(world)
    world.book.remove("ComfyUI")
    world.settle()
    assert _notes(world) == []


@pytest.mark.parametrize(
    "text",
    ["", "{", "[]", '{"v": 1}', '{"v": 1, "network": 1}', '{"v": 2, "network": true}', "\udcff"],
)
def test_a_note_that_does_not_say_yes_is_a_no(world: World, text: str) -> None:
    world.open()
    (note,) = _notes(world)
    note.write_bytes(text.encode("utf-8", "surrogateescape"))
    world.restart()
    assert not _online(world)
    assert _saved(world)["grants"] == [OFFLINE]


def test_when_nothing_works_the_folder_has_to_be_opened_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """寫不進去、也刪不掉那一份：沒有基準就不能跑，不說已經關好。"""
    world.open()
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_note=True)
        _keep_files(patch)
        assert _refused(lambda: _close(world)) == "stopped_not_saved"
        assert not _online(world)
        assert world.book.snapshot()[1][0][1] is False
    world.settle()
    world.restart()
    assert not _online(world)
    assert world.book.snapshot()[1][0][1] is False


def test_a_note_that_cannot_be_read_is_a_no(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.open()
    read = Path.read_text

    def denied(path: Path, *args: Any, **options: Any) -> str:
        if path.parent.name == NETWORK_FOLDER:
            raise PermissionError(5, "denied")
        return read(path, *args, **options)

    monkeypatch.setattr(Path, "read_text", denied)
    world.restart()
    assert not _online(world)


def test_only_a_folder_that_runs_programs_can_be_closed(world: World) -> None:
    world.fs.add_dir("D:\\Notes")
    world.book.add("D:\\Notes", writable=True)
    revision = world.book.revision
    assert _refused(lambda: world.book.shrink("Notes", "D:\\Notes", CHANGE_NO_NETWORK)) == (
        "run_not_executable"
    )
    assert _refused(lambda: world.book.shrink("Gone", "D:\\Notes", CHANGE_NO_NETWORK)) == (
        "not_found"
    )
    assert world.book.revision == revision
    assert world.book.shrink("Notes", "D:\\Notes", CHANGE_READ_ONLY)[2] == CHANGE_READ_ONLY


# --- 重新開放 ---


@pytest.mark.parametrize("how", ["stopped", "permissions"])
@pytest.mark.parametrize("closed", [True, False])
def test_opening_it_again_keeps_the_choice(world: World, how: str, closed: bool) -> None:
    """定期檢查停用、權限被改過：不悄悄變回能上網。"""
    world.open()
    if closed:
        _close(world)
    if how == "stopped":
        assert world.book.stop_using(world.book.watched()[0])
        world.settle()
    else:
        world.api.perms[_inside("")] = world.table().root
    world.restart()
    assert world.open().network is not closed
    world.restart()
    assert _online(world) is not closed


@pytest.mark.parametrize("list_now", ["broken", "from before it ran programs"])
def test_a_list_that_lost_the_folder_does_not_open_it_up(world: World, list_now: str) -> None:
    """名單檔壞掉、換回舊的：照提示重新開放，還是關著。"""
    world.open()
    _close(world)
    writable = {key: EXEC_ENTRY[key] for key in ("name", "path", "writable")}
    world.write_list("{" if list_now == "broken" else json.dumps({"grants": [writable]}))
    assert not world.book.opens_online(COMFY)
    assert not world.open().network
    world.restart()
    assert not _online(world)


def test_after_taking_it_out_it_starts_over(world: World) -> None:
    """拿掉再從主視窗開放是新的一次：確認框寫著能上網。"""
    world.open()
    _close(world)
    assert world.book.shrink("ComfyUI", COMFY, CHANGE_REMOVE)[2] == CHANGE_REMOVE
    world.settle()
    assert _notes(world) == []
    assert world.book.opens_online(COMFY)
    assert world.open().network
    world.restart()
    assert _online(world)


def test_a_folder_turned_into_one_that_runs_programs_starts_online(world: World) -> None:
    world.book.add(COMFY, writable=True)
    assert world.book.opens_online(COMFY)
    assert world.open().network


def test_it_never_opens_wider_than_the_window_said(world: World) -> None:
    """看清單的時候，Touka 那邊把關著的這一筆拿掉了：視窗寫不能上網，開出來就不能。"""
    world.open()
    _close(world)
    assert not world.book.opens_online(COMFY)
    world.book.remove("ComfyUI")
    world.settle()
    assert not world.open(online=False).network
    world.restart()
    assert not _online(world)
    world.write_list("{")
    assert not world.book.opens_online(COMFY)


def test_closing_while_the_window_is_open_still_counts(world: World) -> None:
    """視窗寫可以上網，按確認之前 Touka 那邊關掉了：開出來是關著的。"""
    world.open()
    assert world.book.stop_using(world.book.watched()[0])
    world.settle()
    _close(world)
    assert not world.open(online=True).network
    world.restart()
    assert not _online(world)


def test_when_both_files_are_broken_it_opens_offline(world: World) -> None:
    """不知道以前關過沒有：當成關過。拿掉再開放就是新的一次。"""
    world.open()
    (note,) = _notes(world)
    note.write_text("{", encoding="utf-8")
    world.write_list("{")
    assert not world.book.opens_online(COMFY)
    assert not world.open().network


def test_taking_it_out_without_saving_keeps_it_closed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.open()
    _close(world)
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_note=True)
        assert _refused(lambda: world.book.remove("ComfyUI")) == "stopped_not_saved"
        world.restart()
        assert not _online(world)
    assert world.records.network(COMFY) is False


def test_a_choice_that_cannot_be_written_down_stops_the_opening(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """不然記憶體說能上網、重開之後又變成不能。"""
    monkeypatch.setattr(world.records, "save_network", _raise_full)
    assert _refused(world.open) == "io_error"
    assert world.book.grants() == []
