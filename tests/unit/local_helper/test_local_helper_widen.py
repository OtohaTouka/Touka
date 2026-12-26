"""人在確認視窗按了同意之後，名單怎麼變寬（ADR-0383，小幫手 0.19.0）。

三種：新開放、開放成可以跑程式、把現有的變寬。都要和視窗畫出來的那一刻一樣；打開上網中途當機
或存不進去，都還是關著的。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from test_local_helper_cage import COMFY, EXEC_ENTRY, World
from touka_local import exec_records as records_module
from touka_local import grants as grants_module
from touka_local.cages import OpenStopped
from touka_local.errors import Refused
from touka_local.exec_records import ExecRecords
from touka_local.grants import Grant, Seen
from touka_local.revoke import CHANGE_NO_NETWORK, CHANGE_READ_ONLY, CHANGE_REMOVE

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

NOTES = "D:\\Notes"


@pytest.fixture
def world(fs, tmp_path, clock) -> World:
    fs.add_file(f"{COMFY}\\main.py", b"print()")
    fs.add_dir(NOTES)
    home = tmp_path / "home"
    home.mkdir()
    return World(fs, home, clock)


def _code(work: Callable[[], object]) -> str:
    with pytest.raises(Refused) as caught:
        work()
    return caught.value.code


def _grant(world: World, path: str = COMFY) -> Grant:
    (grant,) = (one for one in world.book.grants() if one.path == path)
    return grant


def _saved(world: World) -> list[dict[str, Any]]:
    return json.loads(world.list_text())["grants"]


def _marks(world: World) -> list[Path]:
    folder = world.folder / "exec" / records_module.NO_NETWORK_FOLDER
    return sorted(folder.iterdir()) if folder.exists() else []


def _number(world: World) -> int | None:
    return world.running.number(world.book.cage_at(COMFY) or "")


def _closed(world: World) -> Seen:
    """可以跑程式、關掉上網的資料夾，和視窗這時看到的。"""
    world.open()
    world.book.shrink("ComfyUI", COMFY, CHANGE_NO_NETWORK)
    return world.book.seen(COMFY)


def _open_asked(world: World, seen: Seen, *, online: bool = True) -> Grant:
    return world.keeper.open_executable(
        world.scan(),
        online=online,
        asked=seen,
        pathext=(),
        special_acl=lambda _path: False,
        cancelled=lambda: False,
        progress=lambda _seen: None,
    )


# --- 打開上網 ---


def test_turning_the_internet_on_stops_what_runs_and_lasts(world: World) -> None:
    seen = _closed(world)
    number = _number(world)
    assert world.book.widen(seen) == Grant(
        "ComfyUI", COMFY, writable=True, executable=True, network=True
    )
    # 換了號碼：正在跑的、審查過還沒開始的都作廢
    assert _number(world) not in {None, number}
    assert (_grant(world).network, _saved(world)[0]["network"], _marks(world)) == (True, True, [])
    world.restart()
    assert _grant(world).network


def test_a_git_clone_can_have_its_internet_turned_on(world: World) -> None:
    """可以跑程式的資料夾本身可以是 git clone：不能拿一般開放的規則擋它。"""
    world.fs.add_dir(f"{COMFY}\\.git")
    assert world.book.widen(_closed(world)).network


@pytest.mark.parametrize("step", ["list first", "mark", "still there", "list last"])
def test_every_step_that_fails_leaves_it_offline(
    world: World, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    seen = _closed(world)
    save, saves = grants_module.durable_replace_text, []

    def failing(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "disk full")

    def saving(file: Path, text: str) -> None:
        saves.append(text)
        if step == "list first" or len(saves) == 2:
            raise OSError(28, "disk full")
        save(file, text)

    with monkeypatch.context() as patch:
        if step == "mark":
            patch.setattr(ExecRecords, "open_network", failing)
        elif step == "still there":
            patch.setattr(ExecRecords, "open_network", lambda _self, _path: None)
        else:
            # 名單有一次沒存好：要先補存，才能拿掉記號
            world.book._list_unsaved = True
            patch.setattr(grants_module, "durable_replace_text", saving)
        assert _code(lambda: world.book.widen(seen)) == "io_error"
        assert not _grant(world).network
        # 記號馬上補回去：之後名單檔壞了，也還是關著
        assert len(_marks(world)) == 1
        # 就在這裡當機
        world.restart()
        assert not _grant(world).network
    world.settle()
    world.restart()
    assert (_grant(world).network, len(_marks(world))) == (False, 1)


def test_a_change_that_did_not_count_does_not_come_back_from_the_disk(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """換檔換到一半：新的內容留在磁碟上，但人看到的是沒有改。之後要再存一次現在的。"""
    world.fs.add_dir("D:\\Notes")
    world.book.add("D:\\Notes", writable=False)
    save = grants_module.durable_replace_text

    def half(file: Path, text: str) -> None:
        save(file, text)
        raise PermissionError

    with monkeypatch.context() as patch:
        patch.setattr(grants_module, "durable_replace_text", half)
        assert _code(lambda: world.book.widen(world.book.seen("D:\\Notes"))) == "io_error"
    assert world.book.unsaved
    world.settle()
    world.restart()
    assert [grant.writable for grant in world.book.grants()] == [False]


def test_closing_again_does_not_trust_a_list_that_may_have_changed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """寫著可以上網的名單已經在磁碟上才出錯，記號也補不回去：再按關掉，不能說已經關好。"""
    seen = _closed(world)
    save, landed = grants_module.durable_replace_text, []

    def saving(file: Path, text: str) -> None:
        if not landed:
            landed.append(text)
            save(file, text)
        raise PermissionError(5, "denied")

    def fail(*_args: object) -> None:
        raise PermissionError(5, "denied")

    with monkeypatch.context() as patch:
        patch.setattr(grants_module, "durable_replace_text", saving)
        patch.setattr(ExecRecords, "close_network", fail)
        assert _code(lambda: world.book.widen(seen)) == "io_error"
        assert _saved(world)[0]["network"] is True
        close = world.book.shrink
        assert _code(lambda: close("ComfyUI", COMFY, CHANGE_NO_NETWORK)) == "stopped_not_saved"
        world.restart()
        # 磁碟上寫著可以上網：要人重新開放才能再用
        assert not world.book.is_usable(_grant(world))


def test_the_mark_goes_only_after_the_list_says_offline(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """名單檔還寫著可以上網、只靠記號擋著：先存好名單才拿記號，不然拿掉那一刻當機就打開了。"""
    world.open()
    with monkeypatch.context() as patch:

        def fail(*_args: object) -> None:
            raise OSError(28, "disk full")

        patch.setattr(grants_module, "durable_replace_text", fail)
        world.book.shrink("ComfyUI", COMFY, CHANGE_NO_NETWORK)
    assert _saved(world)[0]["network"] is True
    on_disk: list[bool] = []
    take = ExecRecords.open_network

    def taking(self: ExecRecords, path: str) -> None:
        on_disk.append(_saved(world)[0]["network"])
        take(self, path)

    monkeypatch.setattr(ExecRecords, "open_network", taking)
    world.book.widen(world.book.seen(COMFY))
    assert (on_disk, _grant(world).network) == ([False], True)


def test_a_folder_that_was_disabled_is_not_widened(world: World) -> None:
    _closed(world)
    assert world.book.stop_using(world.book.watched()[0])
    seen = world.book.seen(COMFY)
    assert _code(lambda: world.book.widen(seen)) == "list_changed"
    assert not _grant(world).network


# --- 一般的改成可以改 ---


def test_a_folder_becomes_writable(world: World) -> None:
    world.book.add(NOTES, writable=False)
    assert world.book.widen(world.book.seen(NOTES)).writable
    assert (_grant(world, NOTES).writable, _saved(world)[0]["writable"]) == (True, True)


def test_a_place_that_ran_programs_is_looked_through_first(world: World) -> None:
    world.open()
    world.book.remove("ComfyUI")
    world.settle()
    look = {"pathext": (), "special_acl": lambda _path: False}
    world.book.add(COMFY, writable=False, scan=world.book.scan(COMFY, **look))
    # 走訪過、看過的不再記著；裡面又跑過程式的話要再看一次
    world.records.remember(COMFY)
    seen = world.book.seen(COMFY)
    assert _code(lambda: world.book.widen(seen)) == "needs_scan"
    assert world.book.widen(seen, world.book.scan(COMFY, **look)).writable
    assert not world.records.needs_scan(COMFY)


def test_a_folder_that_breaks_the_rules_now_is_not_widened(world: World) -> None:
    world.book.add(NOTES, writable=False)
    seen = world.book.seen(NOTES)
    world.fs.add_dir(f"{NOTES}\\.git")
    assert _code(lambda: world.book.widen(seen)) == "git_project"
    assert not _grant(world, NOTES).writable


@pytest.mark.parametrize("path", [NOTES, COMFY])
def test_a_list_that_cannot_be_saved_widens_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    if path == NOTES:
        world.book.add(NOTES, writable=False)
        seen = world.book.seen(NOTES)
    else:
        seen = _closed(world)

    def fail(*_args: object) -> None:
        raise OSError(28, "disk full")

    before = world.book.grants()
    monkeypatch.setattr(grants_module, "durable_replace_text", fail)
    assert _code(lambda: world.book.widen(seen)) == "io_error"
    assert world.book.grants() == before


# --- 視窗畫出來之後名單變了 ---


def _smaller(world: World, change: str) -> None:
    grant = _grant(world) if change == CHANGE_NO_NETWORK else _grant(world, NOTES)
    world.book.shrink(grant.name, grant.path, change)


@pytest.mark.parametrize("change", [CHANGE_NO_NETWORK, CHANGE_READ_ONLY, CHANGE_REMOVE])
def test_being_asked_for_less_meanwhile_voids_it(world: World, change: str) -> None:
    """本來就關著、本來就只能看：縮小什麼都沒改，但最後的要求是縮小，不能接著變寬。"""
    if change == CHANGE_NO_NETWORK:
        seen = _closed(world)
    else:
        world.book.add(NOTES, writable=False)
        seen = world.book.seen(NOTES)
    before = _number(world)
    _smaller(world, change)
    assert _code(lambda: world.book.widen(seen)) == "list_changed"
    # 不該變寬的也不該停掉正在跑的
    assert _number(world) == before


def test_a_folder_that_came_back_is_not_the_one_in_the_window(world: World) -> None:
    world.book.add(NOTES, writable=False)
    seen = world.book.seen(NOTES)
    world.book.shrink("Notes", NOTES, CHANGE_REMOVE)
    world.book.add(NOTES, writable=False)
    assert _code(lambda: world.book.widen(seen)) == "list_changed"


def test_a_place_opened_meanwhile_is_not_opened_again(world: World) -> None:
    seen = world.book.seen(NOTES)
    assert seen == Seen(None, None, 0)
    world.book.add(NOTES, writable=False)
    world.book.shrink("Notes", NOTES, CHANGE_REMOVE)
    assert _code(lambda: world.book.add(NOTES, writable=True, asked=seen)) == "list_changed"
    again = world.book.seen(NOTES)
    assert world.book.add(NOTES, writable=True, asked=again).writable


def test_nothing_on_the_list_cannot_be_widened(world: World) -> None:
    assert _code(lambda: world.book.widen(world.book.seen(NOTES))) == "list_changed"


# --- 開放成可以跑程式 ---


@pytest.mark.parametrize("online", [True, False])
def test_it_opens_the_way_the_window_said(world: World, online: bool) -> None:
    grant = _open_asked(world, world.book.seen(COMFY), online=online)
    assert (grant.network, _saved(world)) == (online, [{**EXEC_ENTRY, "network": online}])


def test_a_person_can_open_it_again_with_the_internet(world: World) -> None:
    """關掉上網之後被停用：視窗寫了可以上網、人按了同意，就不再被記號壓住。"""
    _closed(world)
    assert world.book.stop_using(world.book.watched()[0])
    world.settle()
    assert _open_asked(world, world.book.seen(COMFY)).network
    assert _marks(world) == []
    world.restart()
    assert _grant(world).network


def _only_the_mark_is_left(world: World, list_now: str) -> None:
    """關掉上網之後名單檔壞了，或換回還不能跑程式的時候：只剩記號說它關著。"""
    _closed(world)
    writable = {key: EXEC_ENTRY[key] for key in ("name", "path", "writable")}
    world.write_list("{" if list_now == "broken" else json.dumps({"grants": [writable]}))
    world.settle()
    assert len(_marks(world)) == 1


def _not_saved_online(patch: pytest.MonkeyPatch) -> None:
    """寫著可以上網的名單存不進去。"""
    save = grants_module.durable_replace_text

    def saving(file: Path, text: str) -> None:
        if '"network": true' in text:
            raise OSError(28, "disk full")
        save(file, text)

    patch.setattr(grants_module, "durable_replace_text", saving)


@pytest.mark.parametrize("list_now", ["broken", "from before it ran programs"])
@pytest.mark.parametrize("mark_fails_too", [False, True])
def test_not_getting_opened_keeps_the_mark(
    world: World, monkeypatch: pytest.MonkeyPatch, list_now: str, mark_fails_too: bool
) -> None:
    """名單上沒有這一筆關著的：沒開放成，記號也要補回去，下次的視窗才說得出以前關過。"""
    _only_the_mark_is_left(world, list_now)
    with monkeypatch.context() as patch:
        _not_saved_online(patch)
        if mark_fails_too:

            def fail(*_args: object) -> None:
                raise PermissionError(5, "denied")

            patch.setattr(ExecRecords, "close_network", fail)
        with pytest.raises(OpenStopped) as caught:
            _open_asked(world, world.book.seen(COMFY))
        assert caught.value.code == "io_error"
        assert (len(_marks(world)), world.book.unsaved) == (int(not mark_fails_too), mark_fails_too)
    world.settle()
    assert (len(_marks(world)), world.book.unsaved) == (1, False)
    assert not world.book.opens_online(COMFY)
    world.restart()
    assert not world.book.opens_online(COMFY)


@pytest.mark.parametrize("list_now", ["broken", "from before it ran programs"])
def test_a_list_that_landed_before_it_failed_is_held_back_by_the_mark(
    world: World, monkeypatch: pytest.MonkeyPatch, list_now: str
) -> None:
    """寫著可以上網的名單已經在磁碟上才出錯，之後也都存不進去，就在這裡當機：重開還是關著。"""
    _only_the_mark_is_left(world, list_now)
    save, landed = grants_module.durable_replace_text, []

    def saving(file: Path, text: str) -> None:
        if landed:
            raise OSError(28, "disk full")
        save(file, text)
        if '"network": true' in text:
            landed.append(text)
            raise PermissionError(5, "denied")

    with monkeypatch.context() as patch:
        patch.setattr(grants_module, "durable_replace_text", saving)
        with pytest.raises(OpenStopped):
            _open_asked(world, world.book.seen(COMFY))
        assert _saved(world)[0]["network"] is True
        world.restart()
        assert not _grant(world).network


def test_not_getting_opened_leaves_no_mark_that_was_not_there(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """從來沒關過上網的：沒開放成也不能冒出記號，下次才不會說以前關過。"""
    with monkeypatch.context() as patch:
        _not_saved_online(patch)
        with pytest.raises(OpenStopped):
            _open_asked(world, world.book.seen(COMFY))
    world.settle()
    assert (_marks(world), world.book.unsaved) == ([], False)
    assert world.book.opens_online(COMFY)


@pytest.mark.parametrize("stuck", ["the mark", "the list"])
def test_a_folder_that_was_taken_out_still_starts_over(
    world: World, monkeypatch: pytest.MonkeyPatch, stuck: str
) -> None:
    """拿掉了、記號還沒刪掉，重新開放又沒成：拿掉是新的一次，記號之後照樣刪掉，不會又補回來。"""
    _closed(world)

    def fail(*_args: object) -> None:
        raise PermissionError(5, "denied")

    with monkeypatch.context() as patch:
        if stuck == "the mark":
            patch.setattr(ExecRecords, "open_network", fail)
            world.book.remove("ComfyUI")
        else:
            patch.setattr(grants_module, "durable_replace_text", fail)
            assert _code(lambda: world.book.remove("ComfyUI")) == "stopped_not_saved"
        world.settle()
    assert (len(_marks(world)), world.book.unsaved) == (1, True)
    with monkeypatch.context() as patch:
        if stuck == "the mark":
            patch.setattr(ExecRecords, "open_network", fail)
        else:
            _not_saved_online(patch)
        with pytest.raises(OpenStopped):
            _open_asked(world, world.book.seen(COMFY))
    for _ in range(2):
        world.settle()
        world.book.add(NOTES, writable=False)
        world.book.remove("Notes")
        assert (_marks(world), world.book.unsaved) == ([], False)
    assert world.book.opens_online(COMFY)


def test_a_mark_still_to_be_put_back_does_not_close_it_later(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """沒開放成、記號也還沒補回去，人又同意了一次：這次開放好了，之後不能又被關掉。"""
    _only_the_mark_is_left(world, "broken")
    with monkeypatch.context() as patch:
        _not_saved_online(patch)

        def fail(*_args: object) -> None:
            raise PermissionError(5, "denied")

        patch.setattr(ExecRecords, "close_network", fail)
        with pytest.raises(OpenStopped):
            _open_asked(world, world.book.seen(COMFY))
    assert _open_asked(world, world.book.seen(COMFY)).network
    world.settle()
    assert (_marks(world), world.book.unsaved) == ([], False)
    # 之後拿掉也是新的一次，不會冒出一個記號
    world.book.shrink("ComfyUI", COMFY, CHANGE_REMOVE)
    world.settle()
    assert (_marks(world), world.book.unsaved) == ([], False)


def test_the_main_window_knows_a_mark_is_still_to_be_put_back(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """記號還補不回去時，主視窗也要說以前關過；從那裡開放還是關著，不能就這樣忘了。"""
    _only_the_mark_is_left(world, "broken")

    def fail(*_args: object) -> None:
        raise PermissionError(5, "denied")

    with monkeypatch.context() as patch:
        patch.setattr(ExecRecords, "close_network", fail)
        with patch.context() as list_too:
            _not_saved_online(list_too)
            with pytest.raises(OpenStopped):
                _open_asked(world, world.book.seen(COMFY))
        assert (_marks(world), world.book.opens_online(COMFY)) == ([], False)
        assert not world.open().network
    world.settle()
    assert (len(_marks(world)), world.book.unsaved) == (1, False)
    world.restart()
    assert not _grant(world).network


@pytest.mark.parametrize("closed_before", [True, False])
def test_not_being_able_to_tell_changes_no_mark(
    world: World, monkeypatch: pytest.MonkeyPatch, closed_before: bool
) -> None:
    """看不出有沒有記號：這次不開放，原本有的不會不見，沒有的也不會多出來。"""
    if closed_before:
        _only_the_mark_is_left(world, "broken")
    with monkeypatch.context() as patch:
        patch.setattr(ExecRecords, "network_closed", lambda _self, _path: None)
        with pytest.raises(OpenStopped) as caught:
            _open_asked(world, world.book.seen(COMFY))
        assert caught.value.code == "io_error"
    world.settle()
    assert (len(_marks(world)), world.book.unsaved) == (int(closed_before), False)
    assert world.book.opens_online(COMFY) is not closed_before


@pytest.mark.parametrize("looks", [1, 2])
def test_losing_sight_of_the_disk_midway_adds_no_mark(
    world: World, monkeypatch: pytest.MonkeyPatch, looks: int
) -> None:
    """看得出沒有記號之後才開始讀不到：沒開放成，也不會多出一個本來沒有的記號。"""
    look, seen = ExecRecords.network_closed, []

    def blinded(records: ExecRecords, path: str) -> bool | None:
        seen.append(path)
        return look(records, path) if len(seen) <= looks else None

    with monkeypatch.context() as patch:
        patch.setattr(ExecRecords, "network_closed", blinded)
        _not_saved_online(patch)
        with pytest.raises(OpenStopped):
            _open_asked(world, world.book.seen(COMFY))
    world.settle()
    assert (_marks(world), world.book.opens_online(COMFY)) == ([], True)


def test_the_main_window_still_keeps_it_closed(world: World) -> None:
    """主視窗不經過這個視窗：照原本的，記號說了算。"""
    _closed(world)
    assert world.book.stop_using(world.book.watched()[0])
    world.settle()
    assert not world.open(online=True).network


@pytest.mark.parametrize("when", ["before", "while making"])
def test_being_asked_for_less_voids_opening_too(
    world: World, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    _closed(world)
    assert world.book.stop_using(world.book.watched()[0])
    world.settle()
    seen = world.book.seen(COMFY)

    def smaller() -> None:
        world.book.shrink("ComfyUI", COMFY, CHANGE_NO_NETWORK)

    if when == "before":
        smaller()
        assert _code(lambda: _open_asked(world, seen)) == "list_changed"
    else:
        save = world.records.save_baseline

        def saving(*args: Any) -> None:
            save(*args)
            smaller()

        monkeypatch.setattr(world.records, "save_baseline", saving)
        with pytest.raises(OpenStopped) as caught:
            _open_asked(world, seen)
        assert caught.value.code == "list_changed"
    assert not _grant(world).network


def test_a_folder_opened_from_the_main_window_meanwhile_is_left_alone(world: World) -> None:
    seen = world.book.seen(COMFY)
    world.open()
    number = _number(world)
    assert _code(lambda: _open_asked(world, seen)) == "already_executable"
    world.book.add(NOTES, writable=False)
    assert _number(world) == number


@pytest.mark.parametrize("name", [".env", "id_rsa"])
def test_a_key_that_appears_after_the_list_was_read_stops_it(world: World, name: str) -> None:
    """人看清單的時候多了像金鑰的檔：清單上沒有它，不能就這樣開放。"""
    scan = world.scan()
    world.fs.add_file(f"{COMFY}\\{name}", b"secret")
    with pytest.raises(OpenStopped) as caught:
        world.open(scan=scan)
    assert caught.value.code == "folder_busy"
