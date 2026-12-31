"""工作區設定的兩個視窗（ADR-0384，真 Tk、只在 Windows）：問人，與同意之後檢查、套用。

名單、籠子是真的（磁碟是假的）；寫什麼字在 test_local_helper_workspace_text.py。
"""

from __future__ import annotations

import sys
import threading
import time
from dataclasses import replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
from test_local_helper_cage import COMFY, World
from test_local_helper_lease_offer import Room
from touka_local.approval import PendingApproval
from touka_local.display import DisplayScale
from touka_local.errors import Refused
from touka_local.lease import LEASE_NO_CONTACT, OFFER_READ_SECONDS, OFFER_WORK_SECONDS
from touka_local.open_request import STATE_NOT_OPENABLE, STATE_OPENABLE
from touka_local.protocol import (
    OFFER_ALREADY,
    OFFER_NOT_STARTED,
    OFFER_PAUSED,
    OFFER_STARTED,
)
from touka_local.revoke import CHANGE_NO_NETWORK, CHANGE_REMOVE
from touka_local.touka_folder import FOLDER_OPEN, FOLDER_UNCHECKED
from touka_local.view import EXEC_NO_STOP, STARTER_FAILED, refusal_text
from touka_local.workspace import ADD, EXECUTABLE, WIDEN, WorkspaceRequest

if sys.platform == "win32":
    import tkinter

    from touka_local import app, run_window, scan_window, workspace_window
    from touka_local.app import MainWindow
    from touka_local.scan_window import FolderOpener
    from touka_local.service import CLOSE_WAIT
    from touka_local.view import LEASE_STOPPED_TEXT, OPENING_STOPPED_TOO
    from touka_local.workspace_text import LEASE_LAPSED, LEASE_UNSURE, too_late_text
    from touka_local.workspace_window import WorkspaceScanWindow, WorkspaceWindow

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from touka_local.lease_offer import LeaseOffer

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="只測真 Windows")

NOTES = "D:\\Notes"


def _request(world: World, kind: str, path: str = COMFY, **changes: Any) -> WorkspaceRequest:
    runs = kind == EXECUTABLE or path == COMFY
    values = {
        "path": path,
        "folder": path,
        "writable": True,
        "executable": runs,
        "network": runs,
        "python": False,
        "souls": ("小明",),
        "digest": "d",
        "kind": kind,
        "seen": world.book.seen(path),
        "state": STATE_OPENABLE,
    }
    return WorkspaceRequest(**{**values, **changes})


class Screen:
    """開著的檢查視窗。背景的工作放在 ``works``，叫了才跑。"""

    def __init__(self, world: World) -> None:
        self.world = world
        self.root = tkinter.Tk()
        self.root.withdraw()
        self.works: list[Callable[[], None]] = []
        self.said: list[str] = []
        self.noticed: list[str] = []
        self.opened: list[str] = []
        self.over: list[bool] = []
        self.closed: list[bool] = []
        self.window: WorkspaceScanWindow | None = None
        self.no_threads = False
        # 背景的工作一交出去就做完
        self.at_once = False
        # 順便開的租約（ADR-0398）：真的租約檔，假的時鐘
        self.room = Room(world.folder)
        self.told_lease: list[str] = []
        self.lease_problem: str | None = None
        self.looked_for_lease = 0
        # 放掉位置的那一刻，租約怎麼樣了
        self.when_over: list[tuple[bool, list[str]]] = []

    def _spawn(self, work: Callable[[], None]) -> None:
        if self.no_threads:
            raise RuntimeError
        if self.at_once:
            work()
        else:
            self.works.append(work)

    def _over(self, opened: bool) -> None:
        self.over.append(opened)
        self.when_over.append((self.room.book.report() is not None, list(self.told_lease)))

    def _look_for_lease(self) -> str | None:
        self.looked_for_lease += 1
        return self.lease_problem

    def open(
        self,
        request: WorkspaceRequest,
        *,
        note: str = "",
        starter: Any = None,
        offer: LeaseOffer | None = None,
    ) -> WorkspaceScanWindow:
        options = {"pathext": (), "special_acl": lambda _path: False}
        self.window = WorkspaceScanWindow(
            self.root,
            request=request,
            grants=self.world.book,
            opener=FolderOpener(self.world.keeper, request.folder, options, starter),
            note=note,
            offer=offer,
            lease_offers=self.room.offers,
            told_lease=self.told_lease.append,
            look_for_lease=self._look_for_lease,
            notify=self.noticed.append,
            on_opened=lambda grant: self.opened.append(grant.name),
            on_over=self._over,
            on_close=lambda: self.closed.append(True),
            say=self.said.append,
            spawn=self._spawn,
            where=self.world.keeper.working_at,
            copying=lambda: False,
            display=DisplayScale(),
        )
        return self.window

    def work(self) -> None:
        """背景做完一件，視窗來看一次。"""
        assert self.window is not None
        self.works.pop(0)()
        self.window._poll()

    @property
    def text(self) -> str:
        assert self.window is not None
        return str(self.window._status["text"])

    @property
    def can_press(self) -> bool:
        assert self.window is not None
        return str(self.window._confirm["state"]) == "normal"

    def wait(self, seconds: float = 0.2) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.root.update()
            time.sleep(0.01)


@pytest.fixture
def world(fs, tmp_path, clock) -> World:
    fs.add_file(f"{COMFY}\\main.py", b"print()")
    fs.add_dir(NOTES)
    home = tmp_path / "home"
    home.mkdir()
    return World(fs, home, clock)


@pytest.fixture
def screen(world: World, monkeypatch: pytest.MonkeyPatch) -> Iterator[Screen]:
    monkeypatch.setattr(scan_window, "APPROVE_DELAY_SECONDS", 0.05)
    made = Screen(world)
    yield made
    made.root.destroy()


# --- 同意之後 ---


def test_a_clean_folder_opens_without_asking_twice(screen: Screen) -> None:
    screen.open(_request(screen.world, EXECUTABLE), note="沒有放 Python。")
    assert "正在檢查" in screen.text
    screen.work()
    assert screen.over == []
    screen.work()
    (grant,) = screen.world.book.grants()
    assert (grant.executable, grant.network) == (True, True)
    assert (screen.opened, screen.over, screen.closed) == (["ComfyUI"], [True], [])
    # 結果留在視窗上，也寫在主視窗
    assert screen.text == "已開放「ComfyUI」：可以改、可以跑程式、可以上網。沒有放 Python。"
    assert screen.said[-1] == screen.text
    assert screen.window is not None
    screen.window.close()
    assert (screen.closed, screen.over) == ([True], [True])


@pytest.mark.parametrize("name", ["run.bat.lnk", ".env"])
def test_something_to_look_at_needs_another_press(screen: Screen, name: str) -> None:
    screen.world.fs.add_file(f"{COMFY}\\{name}", b"x")
    window = screen.open(_request(screen.world, EXECUTABLE))
    screen.work()
    assert name in window._list.get("1.0", "end")
    assert "再按一次才會照做（" in screen.text
    assert len(screen.noticed) == 1
    assert window._window.attributes("-topmost")
    assert (screen.can_press, screen.works, screen.world.book.grants()) == (False, [], [])
    screen.wait()
    assert screen.can_press
    window._confirm.invoke()
    screen.work()
    assert (screen.opened, screen.over) == (["ComfyUI"], [True])


@pytest.mark.parametrize("known", [True, False])
def test_a_place_that_once_ran_programs_is_always_shown(screen: Screen, known: bool) -> None:
    """清單是空的也要人看過。``known`` 是問的時候就知道，不是的話是按過同意之後才記下的。"""
    screen.world.records.remember(COMFY)
    screen.open(_request(screen.world, EXECUTABLE, once=known))
    screen.work()
    assert screen.works == []
    assert "再按一次" in screen.text


@pytest.mark.parametrize("how", ["close", "late"])
def test_not_pressing_again_opens_nothing(
    screen: Screen, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    screen.world.fs.add_file(f"{COMFY}\\.env", b"x")
    if how == "late":
        monkeypatch.setattr(workspace_window, "WORKSPACE_DECISION_SECONDS", 0.6)
    request = _request(screen.world, EXECUTABLE)
    window = screen.open(request)
    screen.work()
    if how == "late":
        screen.wait(1.4)
        assert (screen.text, screen.can_press) == (too_late_text(request), False)
        assert screen.noticed[-1] == screen.text
    else:
        window.close()
    assert (screen.over, screen.world.book.grants(), screen.works) == ([False], [], [])


def test_what_does_not_need_looking_through_is_done_at_once(screen: Screen) -> None:
    screen.open(_request(screen.world, ADD, NOTES, writable=False))
    screen.work()
    assert screen.text == "已開放「Notes」：只能看。"
    screen.open(_request(screen.world, WIDEN, NOTES))
    screen.work()
    assert screen.world.book.grants()[0].writable
    assert screen.over == [True, True]


def test_turning_the_internet_on_from_the_window(screen: Screen) -> None:
    screen.world.open()
    screen.world.book.shrink("ComfyUI", COMFY, CHANGE_NO_NETWORK)
    screen.open(_request(screen.world, WIDEN))
    screen.work()
    assert screen.world.book.grants()[0].network


@pytest.mark.parametrize("kind", [ADD, WIDEN, EXECUTABLE])
def test_a_list_that_changed_meanwhile_is_said(screen: Screen, kind: str) -> None:
    book, path = screen.world.book, COMFY if kind == EXECUTABLE else NOTES
    if kind == WIDEN:
        book.add(path, writable=False)
    request = _request(screen.world, kind, path)
    if kind != WIDEN:
        book.add(path, writable=False)
    book.shrink(path.rpartition("\\")[2], path, CHANGE_REMOVE)
    screen.open(request)
    screen.work()
    while screen.works:
        screen.work()
    assert refusal_text("list_changed") in screen.text
    assert "請從 Touka 重新送" in screen.text
    # 本來就開著的，沒有變寬不是沒有開放
    assert screen.text.startswith("沒有改" if kind == WIDEN else "沒有開放")
    assert (screen.over, book.grants()) == ([False], [])
    assert screen.said[-1] == screen.noticed[-1] == screen.text


# --- 位置只在背景真的停了才放 ---


@pytest.mark.parametrize("when", ["looking", "looked", "asking", "setting"])
def test_stopping_everything_stops_the_opening_too(screen: Screen, when: str) -> None:
    """系統匣的「全部停止」：乾淨的資料夾會自己接著開完，所以哪一步都要停得下來。"""
    if when == "asking":
        screen.world.fs.add_file(f"{COMFY}\\.env", b"x")
    window = screen.open(_request(screen.world, EXECUTABLE))
    if when == "looked":
        # 檢查剛做完，視窗還沒來看結果：這時叫背景停已經太晚
        screen.works.pop(0)()
    elif when != "looking":
        screen.work()
    said: list[str] = []
    lease = MagicMock()
    lease.write_problem.return_value = None
    main = SimpleNamespace(
        _service=MagicMock(), _lease=lease, _scan_window=window, _say=said.append
    )
    main._notify = said.append
    main._stop_opening = lambda: MainWindow._stop_opening(main)
    MainWindow._stop_all(main)
    window._poll()
    while screen.works:
        screen.work()
    assert (screen.over, screen.opened, screen.world.book.grants()) == ([False], [], [])
    assert said == [LEASE_STOPPED_TEXT + OPENING_STOPPED_TOO] * 2
    # 已經結束的不再說，結果也還留著
    said.clear()
    MainWindow._stop_all(main)
    assert said == [LEASE_STOPPED_TEXT] * 2


def test_closing_the_window_does_not_let_go_of_the_place(screen: Screen) -> None:
    window = screen.open(_request(screen.world, EXECUTABLE))
    screen.work()
    window.close()
    assert screen.closed == []
    window.close()
    assert (screen.closed, screen.over) == ([True], [])
    screen.work()
    # 視窗已經關了：結果寫在主視窗
    assert screen.over == [False]
    assert "已取消" in screen.said[-1]


def test_one_that_finished_after_the_window_closed_still_counts(screen: Screen) -> None:
    window = screen.open(_request(screen.world, ADD, NOTES))
    window.close()
    window.close()
    screen.work()
    assert (screen.over, screen.opened) == ([True], ["Notes"])
    assert "已開放「Notes」" in screen.said[-1]


def test_what_cannot_be_stopped_does_not_say_it_stops(screen: Screen) -> None:
    """一般的開放與放寬停不下來：不說「正在停下來」；視窗關了才做好的，另外通知。"""
    window = screen.open(_request(screen.world, ADD, NOTES))
    window.close()
    window._poll()
    assert screen.text == EXEC_NO_STOP
    window.close()
    assert screen.noticed == []
    screen.work()
    assert "已開放「Notes」" in screen.noticed[-1]


def test_closing_while_it_looks_lets_go_when_it_stopped(screen: Screen) -> None:
    window = screen.open(_request(screen.world, EXECUTABLE))
    window.close()
    assert (screen.closed, screen.over) == ([True], [])
    screen.work()
    assert (screen.over, screen.works) == ([False], [])


@pytest.mark.parametrize("kind", [ADD, EXECUTABLE])
def test_no_thread_left_is_said_and_lets_go(screen: Screen, kind: str) -> None:
    screen.no_threads = True
    screen.open(_request(screen.world, kind, COMFY if kind == EXECUTABLE else NOTES))
    assert refusal_text("open_failed") in screen.text
    assert screen.over == [False]


def test_stopping_half_way_says_the_folder_did_not_turn(screen: Screen) -> None:
    """一般開放的改成可以跑程式，做到一半取消：原本的還開著，不能說沒有開放。"""
    book = screen.world.book
    plain = book.add(COMFY, writable=False)
    window = screen.open(_request(screen.world, EXECUTABLE))
    screen.work()
    window.close()
    screen.work()
    assert screen.text.startswith("沒有改成可以跑程式：")
    assert "沒有開放" not in screen.text
    assert book.grants() == [plain]


def test_an_unexpected_error_lets_go_too(screen: Screen, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError

    monkeypatch.setattr(screen.world.book, "add", broken)
    screen.open(_request(screen.world, ADD, NOTES))
    screen.work()
    assert screen.over == [False]
    assert refusal_text("internal") in screen.text


# --- 放進去的 Python ---


class Placed:
    """假的 ``Starter``：放了 touka-python 裡的一個檔。"""

    def __init__(self, refused: str = "") -> None:
        self.working = threading.Lock()
        self.kept = False
        self.checked = 0
        self.refused = refused

    def put(self, _folder: str, **_progress: Any) -> None:
        if self.refused:
            raise Refused(self.refused)

    def placed(self, rel: str, _sha256: str = "") -> bool:
        return rel.startswith("touka-python\\ours")

    def check(self, _cancelled: Callable[[], bool]) -> None:
        self.checked += 1


@pytest.mark.parametrize("others", [False, True])
def test_the_python_just_put_there_is_not_a_question(screen: Screen, others: bool) -> None:
    for name in ("ours.lnk", "theirs.lnk")[: 1 + others]:
        screen.world.fs.add_file(f"{COMFY}\\touka-python\\{name}", b"x")
    starter = Placed()
    window = screen.open(_request(screen.world, EXECUTABLE), starter=starter)
    screen.work()
    if others:
        listed = window._list.get("1.0", "end")
        assert ("theirs.lnk" in listed, "ours.lnk" in listed) == (True, False)
        screen.wait()
        window._confirm.invoke()
    screen.work()
    assert (screen.over, starter.kept, starter.checked) == ([True], True, 1)


def test_a_python_that_does_not_fit_does_not_stop_the_folder(screen: Screen) -> None:
    """視窗說過放不了也照樣開放：放到一半失敗的也是。"""
    starter = Placed("python_copy")
    screen.open(_request(screen.world, EXECUTABLE), starter=starter)
    screen.work()
    screen.work()
    assert (screen.over, screen.opened, starter.kept) == ([True], ["ComfyUI"], False)
    assert screen.text.endswith(STARTER_FAILED)


def test_that_the_python_does_not_fit_is_said_before_the_second_press(screen: Screen) -> None:
    screen.world.fs.add_file(f"{COMFY}\\.env", b"x")
    screen.open(_request(screen.world, EXECUTABLE), starter=Placed("python_copy"))
    screen.work()
    assert (screen.opened, screen.text.startswith(STARTER_FAILED)) == ([], True)


def test_stopping_while_the_python_is_copied_opens_nothing(screen: Screen) -> None:
    screen.open(_request(screen.world, EXECUTABLE), starter=Placed("cancelled"))
    screen.work()
    assert (screen.over, screen.opened, screen.works) == ([False], [], [])


# --- 請小幫手建資料夾（ADR-0398）---


@pytest.fixture
def new(screen: Screen) -> WorkspaceRequest:
    """還沒有的資料夾，上一層在。"""
    screen.world.fs.remove_tree_for_test(COMFY)
    return _request(screen.world, EXECUTABLE, create=True)


class Main:
    """主視窗：和「留在哪裡」有關的幾步是真的程式。說的話和檢查視窗寫在同一份，看得出先後。"""

    def __init__(self, screen: Screen, monkeypatch: pytest.MonkeyPatch) -> None:
        self.boxes: list[str] = []
        lease = MagicMock()
        lease.write_problem.return_value = None
        self.me = SimpleNamespace(
            _service=MagicMock(),
            _lease=lease,
            _grants=screen.world.book,
            _dialogs=MagicMock(active=False),
            _root=MagicMock(),
            _scan_window=screen.window,
            _last_opening=screen.window,
            _starter=None,
            _left_behind=[],
            _closing=False,
            _say=screen.said.append,
            _notify=screen.noticed.append,
        )
        self.me._service.close_blocked.return_value = False
        self.me._service.request_close.return_value = CLOSE_WAIT
        for name in ("_tell_anywhere", "_stop_opening", "_leave"):
            setattr(self.me, name, getattr(MainWindow, name).__get__(self.me))
        box = MagicMock()
        box.askokcancel.return_value = True
        box.showwarning.side_effect = lambda _title, text, **_kwargs: self.boxes.append(text)
        monkeypatch.setattr(app, "messagebox", box)

    def stop_all(self) -> None:
        MainWindow._stop_all(self.me)

    def quit(self) -> None:
        MainWindow._close(self.me)

    def leave(self) -> None:
        MainWindow._leave(self.me)

    def next_round(self) -> None:
        MainWindow._tell_left_folder(self.me)


def _finish_all(screen: Screen) -> None:
    assert screen.window is not None
    while screen.works:
        screen.works.pop(0)()
    screen.window._poll()


def _where_it_is_left(texts: list[str]) -> list[str]:
    return [text for text in texts if f"留在 {COMFY}" in text]


def test_a_new_folder_is_made_after_agreeing_and_opens_with_one_press(
    screen: Screen, new: WorkspaceRequest
) -> None:
    window = screen.open(new)
    assert not screen.world.fs.exists(COMFY)
    screen.work()
    assert screen.world.fs.exists(COMFY)
    assert screen.over == []
    screen.work()
    (grant,) = screen.world.book.grants()
    assert (grant.path, grant.executable, screen.over) == (COMFY, True, [True])
    assert screen.text.startswith("已開放「ComfyUI」")
    assert window.unsaid() == ""


def test_cancelling_first_makes_nothing(screen: Screen, new: WorkspaceRequest) -> None:
    window = screen.open(new)
    window.close()
    screen.work()
    assert not screen.world.fs.exists(COMFY)
    assert (screen.over, window.unsaid()) == ([False], "")
    assert "已取消" in screen.said[-1]


def test_one_that_appeared_meanwhile_is_left_alone(screen: Screen, new: WorkspaceRequest) -> None:
    window = screen.open(new)
    screen.world.fs.add_file(f"{COMFY}\\mine.txt", b"mine")
    screen.work()
    assert refusal_text("exists") in screen.text
    assert (screen.over, screen.world.book.grants()) == ([False], [])
    assert screen.world.fs.data(f"{COMFY}\\mine.txt") == b"mine"
    # 不是小幫手建的，不說「剛建的資料夾留在…」
    assert (_where_it_is_left(screen.said), window.unsaid()) == ([], "")


def test_one_that_was_there_is_not_made(screen: Screen, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(screen.world.book, "create_exec_folder", MagicMock(side_effect=OSError))
    screen.open(_request(screen.world, EXECUTABLE, create=True, there=True))
    screen.work()
    screen.work()
    assert (screen.over, screen.opened) == ([True], ["ComfyUI"])


def test_one_that_was_there_and_went_away_is_not_made(
    screen: Screen, new: WorkspaceRequest
) -> None:
    """視窗說過「不會新建」。"""
    screen.open(replace(new, there=True))
    screen.work()
    assert not screen.world.fs.exists(COMFY)
    assert (screen.over, screen.world.book.grants()) == ([False], [])
    assert "可能剛被刪掉" in screen.text


@pytest.mark.parametrize("how", ["done", "not looked at yet"])
def test_an_opened_one_is_not_called_left(
    screen: Screen, new: WorkspaceRequest, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    window = screen.open(new)
    screen.work()
    if how == "done":
        screen.work()
        window.close()
    else:
        # 背景剛開好，視窗還沒來看結果就要結束
        screen.works.pop(0)()
    main = Main(screen, monkeypatch)
    main.next_round()
    main.leave()
    assert len(screen.world.book.grants()) == 1
    assert (_where_it_is_left(screen.said + screen.noticed), main.boxes) == ([], [])


def test_an_opened_one_that_was_taken_off_the_list_is_not_called_left(
    screen: Screen, new: WorkspaceRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """結果視窗還開著時，人在主視窗拿掉了它：那是開放過的，不是沒開成。"""
    screen.open(new)
    screen.work()
    screen.work()
    screen.world.book.remove("ComfyUI")
    main = Main(screen, monkeypatch)
    main.next_round()
    main.leave()
    assert (_where_it_is_left(screen.said + screen.noticed), main.boxes) == ([], [])


def test_nothing_is_said_while_it_is_still_being_opened(
    screen: Screen, new: WorkspaceRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    screen.open(new)
    screen.work()
    main = Main(screen, monkeypatch)
    main.next_round()
    assert _where_it_is_left(screen.said + screen.noticed) == []
    screen.work()
    assert screen.over == [True]


def test_the_same_name_again_goes_on(screen: Screen, new: WorkspaceRequest) -> None:
    """上次走到開放那一步才取消的：再送是「已經有了」，照舊要多按一次。"""
    window = screen.open(new)
    screen.work()
    window.close()
    screen.work()
    assert COMFY in screen.text
    window.close()
    screen.over.clear()
    window = screen.open(_request(screen.world, EXECUTABLE, create=True, there=True))
    screen.work()
    assert "再按一次" in screen.text
    screen.wait()
    window._confirm.invoke()
    screen.work()
    assert (screen.over, window.unsaid()) == ([True], "")


@pytest.mark.parametrize("how", ["late", "failed", "cancelled"])
def test_what_is_left_is_written_on_the_window(
    screen: Screen, new: WorkspaceRequest, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    if how == "late":
        monkeypatch.setattr(workspace_window, "WORKSPACE_DECISION_SECONDS", 0.6)
    if how == "failed":
        refuse = MagicMock(side_effect=Refused("io_error"))
        monkeypatch.setattr(screen.world.book, "begin_executable", refuse)
    window = screen.open(replace(new, once=how == "late"))
    screen.work()
    if how == "late":
        screen.wait(1.4)
        assert too_late_text(new) in screen.text
    else:
        if how == "cancelled":
            window.close()
        screen.work()
        reason = "已取消" if how == "cancelled" else refusal_text("io_error")
        assert reason in screen.text
    main = Main(screen, monkeypatch)
    main.next_round()
    written = screen.text
    assert f"留在 {COMFY}" in written
    # 視窗上說過了：結束時不再跳框
    main.leave()
    assert (len(_where_it_is_left(screen.noticed)), screen.over) == (1, [False])
    assert screen.said[-1] == written
    assert main.boxes == []


@pytest.mark.parametrize("when", ["just made", "looked", "asking"])
def test_what_is_left_is_said_after_the_window_closed(
    screen: Screen, new: WorkspaceRequest, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    # 剛建好、正在放 Python 時關掉的，停下來的原因知道
    starter = Placed("cancelled") if when == "just made" else None
    window = screen.open(replace(new, once=True), starter=starter)
    make = screen.world.book.create_exec_folder

    def closed_meanwhile(parent: str, name: str) -> str:
        made = make(parent, name)
        window.close()
        return made

    if when == "just made":
        monkeypatch.setattr(screen.world.book, "create_exec_folder", closed_meanwhile)
        screen.work()
    elif when == "looked":
        screen.works.pop(0)()
        window.close()
        window._poll()
    else:
        screen.work()
        window.close()
    assert (screen.over, screen.world.fs.exists(COMFY)) == ([False], True)
    assert _where_it_is_left(screen.said + screen.noticed) == []
    main = Main(screen, monkeypatch)
    main.next_round()
    main.next_round()
    main.leave()
    (said,), (noticed,) = _where_it_is_left(screen.said), _where_it_is_left(screen.noticed)
    assert said == noticed == screen.said[-1]
    # 知道原因的寫在同一則
    assert ("已取消" in said) == (when == "just made")
    assert main.boxes == []


@pytest.mark.parametrize("when", ["looking", "looked", "asking", "setting"])
def test_stopping_everything_still_says_what_is_left(
    screen: Screen, new: WorkspaceRequest, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    window = screen.open(replace(new, once=when == "asking"))
    if when == "looked":
        screen.works.pop(0)()
    elif when != "looking":
        screen.work()
    main = Main(screen, monkeypatch)
    main.stop_all()
    window._poll()
    _finish_all(screen)
    main.next_round()
    main.next_round()
    assert (screen.over, screen.opened, screen.world.book.grants()) == ([False], [], [])
    # 檢查還沒開始就停的，什麼都沒建
    made = when != "looking"
    assert screen.world.fs.exists(COMFY) == made
    assert (f"留在 {COMFY}" in screen.said[-1]) == made
    assert len(_where_it_is_left(screen.noticed)) == made


@pytest.mark.parametrize("when", ["looked", "asking", "closed", "setting"])
def test_quitting_says_what_is_left(
    screen: Screen, new: WorkspaceRequest, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    """「結束小幫手」：主視窗馬上就不見了，寫在警告框，按了才關。"""
    window = screen.open(replace(new, once=when == "asking"))
    if when in ("looked", "closed"):
        screen.works.pop(0)()
    else:
        screen.work()
    if when == "closed":
        window.close()
    main = Main(screen, monkeypatch)
    main.leave()
    assert len(_where_it_is_left(main.boxes)) == len(main.boxes) == 1
    main.me._root.destroy.assert_called_once_with()


def test_quitting_waits_for_the_last_step(
    screen: Screen, new: WorkspaceRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """背景剛過最後一次看取消、正在寫名單：等它寫完再問，不能說沒有開放、下次卻是開著的。"""
    screen.open(new)
    screen.work()
    work = screen.works.pop(0)
    finish = screen.world.book.finish_executable
    going, asked = threading.Event(), threading.Event()

    def slowly(*args: Any, **settings: Any) -> Any:
        going.set()
        asked.wait(1)
        return finish(*args, **settings)

    monkeypatch.setattr(screen.world.book, "finish_executable", slowly)
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    assert going.wait(5)
    main = Main(screen, monkeypatch)
    main.leave()
    thread.join(5)
    assert len(screen.world.book.grants()) == 1
    assert main.boxes == []


def test_the_box_is_not_used_up_or_covered(
    screen: Screen, new: WorkspaceRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Python 也拿不乾淨時先跳它的框；框開著時主視窗照樣每一輪跑，不能先把「留在哪裡」說掉。"""
    window = screen.open(new)
    screen.work()
    main = Main(screen, monkeypatch)
    main.me._left_behind.append(f"{COMFY}\\touka-python")
    main.me._left_behind.append(f"{COMFY}\\touka-python")
    main.me._left_text = lambda place: f"Python 在 {place}"
    show = app.messagebox.showwarning.side_effect

    def while_open(*args: Any, **settings: Any) -> None:
        # 蓋得住框的檢查視窗已經收掉
        assert window._closed
        _finish_all(screen)
        main.next_round()
        show(*args, **settings)

    app.messagebox.showwarning.side_effect = while_open
    main.leave()
    assert main.boxes[0] == f"Python 在 {COMFY}\\touka-python"
    assert len(main.boxes) == 2
    assert f"留在 {COMFY}" in main.boxes[1]


@pytest.mark.parametrize("when", ["asking", "setting"])
@pytest.mark.parametrize("given_up", [False, True])
def test_waiting_to_quit_says_it_only_at_the_end(
    screen: Screen,
    new: WorkspaceRequest,
    monkeypatch: pytest.MonkeyPatch,
    given_up: bool,
    when: str,
) -> None:
    """要等靈魂的程式停：等的時候寫在主視窗會跟著不見，留到最後的警告框；不結束了就照平常說。"""
    screen.open(replace(new, once=when == "asking"))
    screen.work()
    main = Main(screen, monkeypatch)
    main.quit()
    assert main.me._closing
    main.next_round()
    _finish_all(screen)
    main.next_round()
    assert _where_it_is_left(screen.said + screen.noticed) == []
    if given_up:
        main.me._closing = False
        main.next_round()
        assert f"留在 {COMFY}" in screen.said[-1]
    main.leave()
    assert len(main.boxes) == (not given_up)


# --- 順便開始租約（ADR-0398）---


@pytest.fixture
def asked(screen: Screen) -> WorkspaceRequest:
    return _request(screen.world, EXECUTABLE, with_lease=True)


def _title(screen: Screen) -> str:
    assert screen.window is not None
    return str(screen.window._window.title())


def _button(screen: Screen) -> str:
    assert screen.window is not None
    return str(screen.window._confirm["text"])


def _mentions_lease(screen: Screen) -> tuple[bool, bool, bool]:
    """標題、按鈕、說明各有沒有寫會開始租約。"""
    return tuple("開始 7 天" in text for text in (_title(screen), _button(screen), screen.text))


def test_the_lease_starts_before_the_place_is_let_go(
    screen: Screen, asked: WorkspaceRequest
) -> None:
    """放掉位置之後 Touka 就會聽到「做完了」：那時租約要已經有結果。"""
    screen.open(asked, offer=screen.room.agreed())
    screen.work()
    assert (screen.told_lease, screen.looked_for_lease) == ([], 0)
    screen.work()
    assert screen.when_over == [(True, [OFFER_STARTED])]
    assert (screen.opened, screen.over) == (["ComfyUI"], [True])
    assert screen.text.endswith("可以上網。7 天的租約也開始了。")


def test_nobody_asked_for_a_lease_starts_none(screen: Screen) -> None:
    screen.open(_request(screen.world, EXECUTABLE))
    screen.work()
    screen.work()
    assert screen.when_over == [(False, [])]
    assert "租約" not in screen.text


@pytest.mark.parametrize("closed", [False, True])
def test_cancelling_after_the_last_point_opens_no_lease(
    screen: Screen, asked: WorkspaceRequest, closed: bool
) -> None:
    """背景剛好做完、視窗還沒來看結果時按了取消（或整個關掉）：資料夾開了，租約不能開。"""
    window = screen.open(asked, offer=screen.room.agreed())
    screen.work()
    screen.works.pop(0)()
    window.close()
    if closed:
        window.close()
    window._poll()
    assert screen.when_over == [(False, [OFFER_NOT_STARTED])]
    assert screen.opened == ["ComfyUI"]
    assert "因為按了取消、全部停止或結束，租約沒有開始" in screen.said[-1]
    assert screen.noticed == [screen.said[-1]]


def test_quitting_while_the_folder_finishes_opens_no_lease(
    screen: Screen, asked: WorkspaceRequest
) -> None:
    screen.open(asked, offer=screen.room.agreed())
    screen.work()
    screen.room.quitting = True
    screen.work()
    assert screen.when_over == [(False, [OFFER_NOT_STARTED])]
    assert screen.opened == ["ComfyUI"]


@pytest.mark.parametrize("offered", [True, False])
def test_the_second_press_mentions_the_lease_only_with_an_offer(
    screen: Screen, asked: WorkspaceRequest, offered: bool
) -> None:
    screen.world.fs.add_file(f"{COMFY}\\.env", b"x")
    window = screen.open(asked, offer=screen.room.agreed() if offered else None)
    screen.work()
    assert _mentions_lease(screen) == (offered,) * 3
    assert ("開始 7 天" in screen.noticed[-1]) == offered
    screen.wait()
    window._confirm.invoke()
    screen.work()
    assert screen.told_lease == [OFFER_STARTED if offered else OFFER_NOT_STARTED]
    # 有結果了：標題不能還說「並開始」
    assert _mentions_lease(screen)[0] is False


@pytest.mark.parametrize(
    ("before", "after", "kept"),
    [(360, 0, True), (360, OFFER_WORK_SECONDS - 359, False), (660, 0, False), (0, -1, False)],
)
def test_the_second_window_stops_promising_a_lease(
    screen: Screen, asked: WorkspaceRequest, before: float, after: float, kept: bool
) -> None:
    """檢查或等太久，或等的時候從圖示開了一個（``after`` 是 -1）：字馬上改掉，不會再改回來。"""
    screen.world.fs.add_file(f"{COMFY}\\.env", b"x")
    window = screen.open(asked, offer=screen.room.agreed())
    screen.room.clock.tick(before)
    screen.work()
    assert _mentions_lease(screen) == (before < OFFER_WORK_SECONDS,) * 3
    if after < 0:
        screen.room.open_from_tray()
    else:
        screen.room.clock.tick(after)
    window._count_down()
    assert _mentions_lease(screen) == (kept,) * 3
    assert (LEASE_LAPSED in screen.text) != kept
    screen.wait()
    window._confirm.invoke()
    screen.work()
    code = OFFER_STARTED if kept else OFFER_ALREADY if after < 0 else OFFER_NOT_STARTED
    assert screen.told_lease == [code]


def test_pressing_again_does_not_give_more_time(screen: Screen, asked: WorkspaceRequest) -> None:
    """時間從第一次按同意算起。"""
    screen.world.fs.add_file(f"{COMFY}\\.env", b"x")
    window = screen.open(asked, offer=screen.room.agreed())
    screen.work()
    screen.room.clock.tick(OFFER_READ_SECONDS)
    screen.wait()
    window._confirm.invoke()
    screen.room.clock.tick(OFFER_WORK_SECONDS - OFFER_READ_SECONDS + 1)
    screen.work()
    assert screen.told_lease == [OFFER_NOT_STARTED]
    assert "隔太久了" in screen.text


def test_the_look_before_the_lease_is_not_on_the_window(
    screen: Screen, asked: WorkspaceRequest
) -> None:
    """看權限要讀磁碟：在背景看，看到問題就不開。"""
    screen.open(asked, offer=screen.room.agreed())
    screen.work()
    screen.lease_problem = FOLDER_OPEN
    screen.works.pop(0)()
    assert (screen.looked_for_lease, screen.told_lease) == (1, [])
    assert screen.window is not None
    screen.window._poll()
    assert (screen.looked_for_lease, screen.told_lease) == (1, [OFFER_NOT_STARTED])
    assert refusal_text(FOLDER_OPEN) in screen.text


def test_a_folder_taken_off_before_the_lease_opens_no_lease(
    screen: Screen, asked: WorkspaceRequest
) -> None:
    """開放之後、開租約之前從名單拿掉了：人剛收回，不能還多一個 7 天的租約，也不能說已開放。"""
    screen.open(asked, offer=screen.room.agreed())
    screen.work()
    screen.works.pop(0)()
    screen.world.book.remove("ComfyUI")
    assert screen.window is not None
    screen.window._poll()
    assert (screen.told_lease, screen.room.book.report()) == ([OFFER_NOT_STARTED], None)
    assert screen.over == [True]
    assert refusal_text("list_changed") in screen.text
    assert screen.text.startswith("「ComfyUI」又從名單拿掉了，現在不能用。")


def test_internet_turned_off_before_the_lease_is_said_as_it_is_now(
    screen: Screen, asked: WorkspaceRequest
) -> None:
    """人剛從 Touka 關掉上網：租約照開，但不能說成「可以上網」。"""
    screen.open(asked, offer=screen.room.agreed())
    screen.work()
    screen.works.pop(0)()
    screen.world.book.shrink("ComfyUI", COMFY, CHANGE_NO_NETWORK)
    assert screen.window is not None
    screen.window._poll()
    assert screen.told_lease == [OFFER_STARTED]
    assert "不能上網" in screen.text and "可以上網" not in screen.text


def test_a_look_that_never_happened_opens_no_lease(
    screen: Screen, asked: WorkspaceRequest
) -> None:
    window = screen.open(asked, offer=screen.room.agreed())
    window._apply = lambda scan, **progress: window._folder_opener.make(
        scan, online=True, asked=asked.seen, **progress
    )
    screen.work()
    screen.work()
    assert (screen.opened, screen.told_lease) == (["ComfyUI"], [OFFER_NOT_STARTED])
    assert refusal_text(FOLDER_UNCHECKED) in screen.text


def test_trouble_with_the_lease_does_not_undo_the_folder(
    screen: Screen, asked: WorkspaceRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """資料夾已經開好了，不能說成沒有開放；租約不知道就說不知道，也不告訴 Touka。"""
    offer = screen.room.agreed()
    monkeypatch.setattr(screen.room.book, "start_lease", MagicMock(side_effect=OSError))
    screen.open(asked, offer=offer)
    screen.work()
    screen.work()
    assert (screen.opened, screen.over, screen.told_lease) == (["ComfyUI"], [True], [])
    assert screen.text.startswith("已開放「ComfyUI」")
    assert screen.text.endswith(LEASE_UNSURE)


@pytest.mark.parametrize("how", ["started", "no lease", "note", "paused", "not started", "stopped"])
def test_a_result_closes_itself_only_when_everything_went_well(
    screen: Screen, asked: WorkspaceRequest, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """都照同意的做完了：通知一次、視窗自己關。有要人接著做的：留著，叫到前面，一樣通知一次。"""
    request = replace(asked, with_lease=how != "no lease")
    offer = screen.room.agreed() if request.with_lease else None
    if how == "paused":
        real = screen.room.book.start_lease

        def paused_after(ticket: Any) -> None:
            real(ticket)
            screen.room.context.problem = LEASE_NO_CONTACT

        monkeypatch.setattr(screen.room.book, "start_lease", paused_after)
    window = screen.open(request, offer=offer, note="沒有放 Python。" if how == "note" else "")
    screen.work()
    screen.lease_problem = FOLDER_OPEN if how == "not started" else None
    if how == "stopped":
        screen.works.pop(0)()
        window.close()
        window._poll()
    else:
        screen.work()
    well = how in ("started", "no lease")
    screen.wait(0.05)
    assert (screen.closed, window._closed) == ([True] * well, well)
    assert screen.noticed == [screen.said[-1]]
    if not well:
        assert window._window.attributes("-topmost")
    assert screen.over == [True]
    if how == "paused":
        assert screen.told_lease == [OFFER_PAUSED]


def test_one_that_is_done_while_the_window_is_made(screen: Screen) -> None:
    """不用檢查的那兩種，背景可能在視窗還沒畫完時就做好了：不能先把視窗關掉。"""
    screen.at_once = True
    window = screen.open(_request(screen.world, ADD, NOTES, writable=False))
    assert (screen.over, screen.opened, window._closed) == ([True], ["Notes"], False)
    screen.wait(0.05)
    assert (screen.closed, screen.noticed) == ([True], ["已開放「Notes」：只能看。"])


# --- 問人 ---


class Asking:
    def __init__(
        self, root: Any, request: WorkspaceRequest, offer: LeaseOffer | None = None
    ) -> None:
        self.pressed: list[str] = []
        self.window = WorkspaceWindow(
            root,
            PendingApproval("w1", request, "owner", 0.0, 300.0),
            lease=None,
            lease_unknown=False,
            following=True,
            offer=offer,
            lease_note="",
            on_approve=lambda: self.pressed.append("approve"),
            on_reject=lambda: self.pressed.append("reject"),
            display=DisplayScale(),
        )
        self.window.pointer = lambda: (-1, -1)


@pytest.mark.parametrize("offered", [False, True])
def test_it_can_only_be_agreed_to_after_reading_to_the_end(
    screen: Screen, asked: WorkspaceRequest, monkeypatch: pytest.MonkeyPatch, offered: bool
) -> None:
    """順便開租約的多一格，寫的就是那一份，也要看到最後（ADR-0398）。"""
    monkeypatch.setattr(run_window, "APPROVE_DELAY_SECONDS", 0.05)
    offer = screen.room.ask()[0] if offered else None
    asking = Asking(screen.root, asked, offer)
    window = asking.window
    assert len(window.boxes) == 2 + offered
    assert ("7 天租約" in str(window.window.title())) == offered
    if offer is not None:
        shown = window.boxes[-1].text.get("1.0", "end-1c")
        assert shown == "".join(piece.shown for piece in offer.words)
    window.window.geometry("860x420")

    def look(seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            window.show_countdown(299)
            screen.root.update()
            time.sleep(0.02)

    look(0.3)
    assert str(window.approve["text"]) == "同意"
    assert "「同意」" in str(window.hint["text"])
    assert str(window.approve["state"]) == "disabled"
    for box in window.boxes[:-1]:
        box.text.see("end")
    look(0.3)
    assert str(window.approve["state"]) == "disabled"
    window.boxes[-1].text.see("end")
    for _ in range(20):  # 電腦忙的時候畫得慢
        look(0.3)
        if str(window.approve["state"]) == "normal":
            break
    window.approve.invoke()
    window.reject.invoke()
    assert asking.pressed == ["approve", "reject"]
    window.close()


def test_one_that_cannot_be_opened_has_nothing_to_agree_to(screen: Screen) -> None:
    refused = _request(
        screen.world, ADD, NOTES, state=STATE_NOT_OPENABLE, reason="overlap", near=("Photos",)
    )
    window = Asking(screen.root, refused).window
    window.show_countdown(299)
    screen.root.update()
    assert not window.approve.winfo_manager()
    assert str(window.reject["text"]) == "知道了"
    assert "Photos" in window.boxes[0].text.get("1.0", "end")
    window.close()
