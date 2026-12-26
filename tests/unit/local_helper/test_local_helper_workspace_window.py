"""工作區設定的兩個視窗（ADR-0383，真 Tk、只在 Windows）：問人，與同意之後檢查、套用。

名單、籠子是真的（磁碟是假的）；寫什麼字在 test_local_helper_workspace_text.py。
"""

from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
from test_local_helper_cage import COMFY, World
from touka_local.approval import PendingApproval
from touka_local.display import DisplayScale
from touka_local.errors import Refused
from touka_local.open_request import STATE_NOT_OPENABLE, STATE_OPENABLE
from touka_local.revoke import CHANGE_NO_NETWORK, CHANGE_REMOVE
from touka_local.view import EXEC_NO_STOP, STARTER_FAILED, refusal_text
from touka_local.workspace import ADD, EXECUTABLE, WIDEN, WorkspaceRequest

if sys.platform == "win32":
    import tkinter

    from touka_local import run_window, scan_window, workspace_window
    from touka_local.app import MainWindow
    from touka_local.scan_window import FolderOpener
    from touka_local.view import LEASE_STOPPED_TEXT, OPENING_STOPPED_TOO
    from touka_local.workspace_text import TOO_LATE
    from touka_local.workspace_window import WorkspaceScanWindow, WorkspaceWindow

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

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

    def _spawn(self, work: Callable[[], None]) -> None:
        if self.no_threads:
            raise RuntimeError
        self.works.append(work)

    def open(
        self, request: WorkspaceRequest, *, note: str = "", starter: Any = None
    ) -> WorkspaceScanWindow:
        options = {"pathext": (), "special_acl": lambda _path: False}
        self.window = WorkspaceScanWindow(
            self.root,
            request=request,
            grants=self.world.book,
            opener=FolderOpener(self.world.keeper, request.folder, options, starter),
            note=note,
            notify=self.noticed.append,
            on_opened=lambda grant: self.opened.append(grant.name),
            on_over=self.over.append,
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
    window = screen.open(_request(screen.world, EXECUTABLE))
    screen.work()
    if how == "late":
        screen.wait(1.4)
        assert (screen.text, screen.can_press) == (TOO_LATE, False)
        assert screen.noticed[-1] == TOO_LATE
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


# --- 問人 ---


class Asking:
    def __init__(self, root: Any, request: WorkspaceRequest) -> None:
        self.pressed: list[str] = []
        self.window = WorkspaceWindow(
            root,
            PendingApproval("w1", request, "owner", 0.0, 300.0),
            lease=None,
            lease_unknown=False,
            following=True,
            on_approve=lambda: self.pressed.append("approve"),
            on_reject=lambda: self.pressed.append("reject"),
            display=DisplayScale(),
        )
        self.window.pointer = lambda: (-1, -1)


def test_it_can_only_be_agreed_to_after_reading_to_the_end(
    screen: Screen, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_window, "APPROVE_DELAY_SECONDS", 0.05)
    asking = Asking(screen.root, _request(screen.world, EXECUTABLE))
    window = asking.window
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
    for box in window.boxes:
        box.text.see("end")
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
