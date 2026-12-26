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
from touka_local.exec_records import NO_NETWORK_FOLDER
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


def _marks(world: World) -> list[Path]:
    folder = world.folder / "exec" / NO_NETWORK_FOLDER
    return sorted(folder.iterdir()) if folder.exists() else []


def _usable(world: World) -> bool:
    ((_grant, usable),) = world.book.snapshot()[1]
    return usable


def _stopped(world: World) -> None:
    """定期檢查停用了：還在名單上，要重新開放。"""
    assert world.book.stop_using(world.book.watched()[0])
    world.settle()


def _break(monkeypatch: pytest.MonkeyPatch, *, the_list: bool, the_mark: bool) -> None:
    """名單檔、「已關」的記號存不進去（被占住、磁碟滿了）。刪檔還做得到。"""

    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "disk full")

    if the_list:
        monkeypatch.setattr(grants_module, "durable_replace_text", fail)
    if the_mark:
        monkeypatch.setattr(records_module, "durable_write_text", fail)


def _hide_marks(monkeypatch: pytest.MonkeyPatch, *, times: int = 10**6) -> None:
    """看不出有沒有記號（權限、磁碟讀取錯誤），前 ``times`` 次。"""
    look, left = Path.lstat, [times]

    def denied(path: Path) -> Any:
        if path.parent.name == NO_NETWORK_FOLDER and left[0]:
            left[0] -= 1
            raise PermissionError(5, "denied")
        return look(path)

    monkeypatch.setattr(Path, "lstat", denied)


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
        _break(patch, the_list=True, the_mark=False)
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
        seen.append((_number(world), _online(world)))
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
        _break(patch, the_list=True, the_mark=False)
        assert _close(world)[2] == CHANGE_NO_NETWORK
        assert (_online(world), world.book.unsaved) == (False, True)
        assert _saved(world)["grants"] == [ONLINE]
        world.restart()
        assert (_online(world), _number(world) is not None) == (False, True)
        assert _saved(world)["grants"] == [ONLINE]
    world.settle()
    assert _saved(world)["grants"] == [OFFLINE]


def test_the_mark_also_beats_a_list_from_before(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.open()
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_mark=False)
        _close(world)
        old = _saved(world)
        world.write_list(json.dumps({"grants": [EXEC_ENTRY], "cages": old["cages"]}))
        assert not _online(world)
    world.restart()
    assert not _online(world)


@pytest.mark.parametrize("why", ["could not be written", "crashed in between"])
def test_a_missing_mark_is_made_up_for(
    world: World, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """名單存好了、記號沒有：之後補上，名單壞掉才不會變回能上網。"""
    world.open()
    with monkeypatch.context() as patch:
        _break(patch, the_list=False, the_mark=True)
        assert _close(world)[2] == CHANGE_NO_NETWORK
        assert (_saved(world)["grants"], _marks(world)) == ([OFFLINE], [])
        world.settle()
        assert (world.book.unsaved, _marks(world)) == (True, [])
        if why == "crashed in between":
            world.restart()
            assert (_online(world), world.book.unsaved) == (False, True)
    if why == "crashed in between":
        world.restart()
    else:
        world.settle()
    assert (world.book.unsaved, len(_marks(world))) == (False, 1)
    world.write_list("{")
    assert not world.open().network


@pytest.mark.parametrize("left", [temporary_path, previous_path])
def test_a_mark_left_half_written_counts(
    world: World, monkeypatch: pytest.MonkeyPatch, left: Callable[[Path], Path]
) -> None:
    """寫記號寫到一半斷電：只剩暫存的那一份，也算關著；拿掉時一起刪掉。"""
    world.open()
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_mark=False)
        _close(world)
        (mark,) = _marks(world)
        mark.rename(left(mark))
    world.restart()
    assert not _online(world)
    world.book.remove("ComfyUI")
    world.settle()
    assert _marks(world) == []


@pytest.mark.parametrize("list_now", ["new", "from before"])
def test_when_nothing_can_be_written_a_person_has_to_open_it_again(
    world: World, monkeypatch: pytest.MonkeyPatch, list_now: str
) -> None:
    """名單和記號都寫不進去：刪檔還做得到，沒有基準就不能跑。不說已經關好，再按一次也一樣。"""
    world.open()
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_mark=True)
        if list_now == "from before":
            cages = _saved(world)["cages"]
            world.write_list(json.dumps({"grants": [EXEC_ENTRY], "cages": cages}))
        assert (_online(world), _usable(world)) == (True, True)
        for _press in range(2):
            assert _refused(lambda: _close(world)) == "stopped_not_saved"
            assert (_online(world), _usable(world)) == (False, False)
        world.restart()
        assert not _usable(world)
    world.restart()
    assert not _usable(world)
    # 存好之前就重開：關掉這件事不見了，視窗照實寫可以上網（ADR-0382 的限制）
    assert world.book.opens_online(COMFY)


def test_the_mark_is_made_up_for_even_if_the_list_still_cannot_be_saved(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """兩個都沒存進去，後來只有名單檔還被占住：記號自己補上，重開後才不會變回能上網。"""
    world.open()
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_mark=True)
        assert _refused(lambda: _close(world)) == "stopped_not_saved"
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_mark=False)
        world.settle()
        assert (len(_marks(world)), world.book.unsaved) == (1, True)
        assert _close(world)[2] == CHANGE_NO_NETWORK
        world.restart()
        assert not _online(world)
        assert not world.book.opens_online(COMFY)


def test_a_mark_that_was_only_half_written_is_enough(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """寫到一半失敗會留下暫存檔，重開後就是關著：不用停用資料夾。"""
    world.open()

    def half(file: Path, _text: str) -> None:
        file.parent.mkdir(parents=True, exist_ok=True)
        temporary_path(file).write_text("", encoding="utf-8")
        raise OSError(28, "disk full")

    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_mark=True)
        patch.setattr(records_module, "durable_write_text", half)
        assert _close(world)[2] == CHANGE_NO_NETWORK
        assert _usable(world)
        world.restart()
        assert (_online(world), _usable(world)) == (False, True)


def test_not_knowing_whether_there_is_a_mark_is_not_saved(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """看不出有沒有記號：讀的時候當成關著，但不能當成已經存好了。"""
    world.open()
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_mark=True)
        _hide_marks(patch)
        assert _refused(lambda: _close(world)) == "stopped_not_saved"
        assert not _usable(world)
    world.restart()
    assert not _usable(world)


def test_a_mark_is_written_even_when_nobody_can_tell_whether_it_is_there(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.open()
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_mark=False)
        _hide_marks(patch)
        assert _refused(lambda: _close(world)) == "stopped_not_saved"
    assert len(_marks(world)) == 1
    world.restart()
    assert not _online(world)


def test_only_the_mark_is_missing_so_only_the_mark_is_written_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """名單早就存好了：不重寫名單、修改次數不變，再關一次也不說沒存成。"""
    world.open()
    with monkeypatch.context() as patch:
        _break(patch, the_list=False, the_mark=True)
        _close(world)
        revision = world.book.revision
        _break(patch, the_list=True, the_mark=True)
        world.settle()
        assert (world.book.unsaved, world.book.revision) == (True, revision)
        assert _close(world)[1:] == (revision, CHANGE_NO_NETWORK)
        assert _usable(world)
    world.settle()
    assert (len(_marks(world)), world.book.unsaved) == (1, False)


def test_what_could_not_be_written_is_written_later(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.open()
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_mark=True)
        assert _refused(lambda: _close(world)) == "stopped_not_saved"
    assert _close(world)[2] == CHANGE_NO_NETWORK
    assert (_saved(world)["grants"], len(_marks(world)), world.book.unsaved) == (
        [OFFLINE],
        1,
        False,
    )
    assert not world.open().network


def test_another_unsaved_change_does_not_pause_a_closed_folder(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """記號早就有了：別的東西存不進去時再按一次，不能把好好的資料夾停用。"""
    world.open()
    _close(world)
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_mark=True)
        world.book.change_cage("no such cage")
        assert world.book.unsaved
        assert _close(world)[2] == CHANGE_NO_NETWORK
        assert _usable(world)


def test_a_mark_that_cannot_be_read_counts(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.open()
    _hide_marks(monkeypatch)
    world.restart()
    assert not _online(world)


def test_failing_to_look_for_a_mark_once_does_not_close_it(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """剛好讀錯一次就當成關著的話，會存進名單，之後一直都是關的。"""
    world.open()
    with monkeypatch.context() as patch:
        _hide_marks(patch, times=2)
        world.restart()
        assert _online(world)
    assert _marks(world) == []


def test_pressing_again_on_one_that_is_closed_only_in_memory(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """啟動時看不出有沒有記號，又什麼都存不進去：磁碟上還寫著能上網，要人重新開放。"""
    world.open()
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_mark=True)
        _hide_marks(patch)
        world.restart()
        assert (_online(world), _usable(world)) == (False, True)
        number = _number(world)
        assert _refused(lambda: _close(world)) == "stopped_not_saved"
        # 說了「會停下」：正在跑的真的停
        assert _number(world) != number
    world.restart()
    assert not _usable(world)


def test_the_report_after_it_was_disabled_says_so(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """停用之後修改次數還要再變：停用之前就送出「能用」的，下一次輪詢會補送。"""
    world.open()
    seen: list[int] = []
    drop = world.records.drop_baseline

    def dropping(path: str) -> None:
        seen.append(world.book.revision)
        drop(path)

    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_mark=True)
        patch.setattr(world.records, "drop_baseline", dropping)
        assert _refused(lambda: _close(world)) == "stopped_not_saved"
    assert len(seen) == 1
    assert world.book.revision > seen[0]


def test_whether_to_stop_is_decided_once(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """靠記號算關好的再關一次：決定不停之後，不會又改口說「會停下」、停用資料夾。"""
    world.open()
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_mark=False)
        _close(world)
        number, asked = _number(world), [0]
        looked = type(world.book)._stays_closed

        def flaky(book: Any, path: str) -> bool:
            asked[0] += 1
            return asked[0] <= 2 and looked(book, path)

        patch.setattr(type(world.book), "_stays_closed", flaky)
        assert _close(world)[2] == CHANGE_NO_NETWORK
        assert (_number(world), _usable(world)) == (number, True)


def test_one_that_is_already_saved_does_not_depend_on_the_others(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """這一筆早就存好關著，只差記號；之後別的東西存不進去：再按一次不說沒存成、也不停用。"""
    world.open()
    with monkeypatch.context() as patch:
        _break(patch, the_list=False, the_mark=True)
        _close(world)
        _break(patch, the_list=True, the_mark=True)
        world.book.change_cage("no such cage")
        assert _close(world)[2] == CHANGE_NO_NETWORK
        assert _usable(world)
        # 重開後也知道名單檔裡早就寫著關
        world.restart()
        world.book.change_cage("no such cage")
        assert _close(world)[2] == CHANGE_NO_NETWORK
        assert (_online(world), _usable(world)) == (False, True)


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
        _stopped(world)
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
    assert _marks(world) == []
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
    assert len(_marks(world)) == 1
    world.restart()
    assert not _online(world)
    world.write_list("{")
    assert not world.book.opens_online(COMFY)


def test_closing_while_the_window_is_open_still_counts(world: World) -> None:
    """視窗寫可以上網，按確認之前 Touka 那邊關掉了：開出來是關著的。"""
    world.open()
    _stopped(world)
    _close(world)
    assert not world.open(online=True).network
    world.restart()
    assert not _online(world)


def test_what_the_mark_says_inside_does_not_matter(world: World) -> None:
    """記號在就算關著，內容壞掉也一樣。"""
    world.open()
    _close(world)
    (mark,) = _marks(world)
    mark.write_text("{", encoding="utf-8")
    world.write_list("{")
    assert not world.book.opens_online(COMFY)
    assert not world.open().network


def test_taking_it_out_without_saving_keeps_it_closed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.open()
    _close(world)
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_mark=True)
        assert _refused(lambda: world.book.remove("ComfyUI")) == "stopped_not_saved"
        world.restart()
        assert not _online(world)
    assert world.records.network_closed(COMFY)


def test_a_removal_that_is_saved_later_takes_the_mark_away_too(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """拿掉前說過「重新開放會變回可以上網」：名單晚一點才存好也一樣。"""
    world.open()
    _close(world)
    with monkeypatch.context() as patch:
        _break(patch, the_list=True, the_mark=False)
        assert _refused(lambda: world.book.remove("ComfyUI")) == "stopped_not_saved"
        world.settle()
        assert len(_marks(world)) == 1
    world.settle()
    assert (_marks(world), world.book.unsaved) == ([], False)
    assert world.open().network


@pytest.mark.parametrize("opened_meanwhile", [True, False])
def test_a_mark_that_cannot_be_taken_away_keeps_it_closed(
    world: World, monkeypatch: pytest.MonkeyPatch, opened_meanwhile: bool
) -> None:
    """拿掉時記號刪不掉：再開放還是關著，視窗也這樣寫，不會記憶體說能、重開之後又不能。

    還沒再開放的，之後刪得掉就刪掉。
    """
    world.open()
    _close(world)
    remove = Path.unlink

    def stuck(path: Path, missing_ok: bool = False) -> None:
        if path.parent.name == NO_NETWORK_FOLDER:
            raise PermissionError(5, "denied")
        remove(path, missing_ok=missing_ok)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", stuck)
        world.book.remove("ComfyUI")
        world.settle()
        assert not world.book.opens_online(COMFY)
        if opened_meanwhile:
            assert not world.open(online=True).network
    world.settle()
    assert (len(_marks(world)), world.book.unsaved) == (int(opened_meanwhile), False)


def test_opening_leaves_no_mark_when_it_can_go_online(world: World) -> None:
    """第一次開放到一半斷電，下次的視窗才不會說「之前關掉了」。"""
    assert world.open().network
    assert _marks(world) == []
