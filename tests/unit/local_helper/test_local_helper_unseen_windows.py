"""小幫手的測試開的視窗，桌面上看不到，測完也不會留著（``tests/support/unseen_windows.py``）。"""

from __future__ import annotations

import gc
import re
import sys
import weakref

import pytest

from tests.support import unseen_windows as support
from tests.support.unseen_windows import unseen_windows, windows_released

if sys.platform == "win32":
    import ctypes
    import tkinter
    from ctypes import wintypes
    from tkinter import messagebox

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="只測真 Windows")


def _on_a_monitor(window: tkinter.Tk | tkinter.Toplevel) -> bool:
    find = ctypes.WinDLL("user32").MonitorFromWindow
    find.argtypes, find.restype = (wintypes.HWND, wintypes.DWORD), wintypes.HANDLE
    return find(int(window.wm_frame(), 16), 0) is not None


def _open_windows() -> tuple[tkinter.Tk, tkinter.Toplevel]:
    root = tkinter.Tk()
    window = tkinter.Toplevel(root)
    window.geometry("300x200")
    window.attributes("-topmost", True)
    root.update()
    return root, window


def test_windows_are_really_open_but_nobody_sees_them() -> None:
    # 不自己包 unseen_windows：conftest 要替每個測試做好
    opened = _open_windows()
    opened[0].iconify()
    opened[0].update()
    opened[0].deiconify()
    opened[0].update()
    for window in opened:
        assert window.winfo_viewable()
        assert not _on_a_monitor(window)
        assert window.attributes("-alpha") == 0
        assert window.attributes("-toolwindow")
    assert opened[1].winfo_width() == 300


def _fails_first(monkeypatch: pytest.MonkeyPatch, times: int, message: str) -> list[int]:
    """前幾次開不起來，之後照真的開；回傳試過幾次."""
    real, tried = support._make_root, []

    def make(self: tkinter.Tk, *args: object, **options: object) -> None:
        tried.append(len(tried))
        if len(tried) <= times:
            raise tkinter.TclError(message)
        real(self, *args, **options)

    monkeypatch.setattr(support, "_make_root", make)
    return tried


# 都遇過：同一件事，看是哪一個檔案沒讀到
UNREADABLE = (
    'init.tcl: couldn\'t read file "C:/x/init.tcl": no such file or directory',
    'invalid command name "tcl_findLibrary"',
    "Can't find a usable tk.tcl in the following directories",
)


@pytest.mark.parametrize("message", UNREADABLE)
def test_a_window_that_could_not_open_for_a_moment_is_opened_again(
    monkeypatch: pytest.MonkeyPatch, message: str
) -> None:
    tried = _fails_first(monkeypatch, 1, message)
    assert tkinter.Tk().winfo_exists()
    assert len(tried) == 2


def test_a_window_that_really_cannot_open_still_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    tried = _fails_first(monkeypatch, 2, UNREADABLE[0])
    with pytest.raises(tkinter.TclError, match=re.escape(UNREADABLE[0])):
        tkinter.Tk()
    assert len(tried) == 2


class _TestFailed(Exception):
    pass


def _broken() -> None:
    raise tkinter.TclError


def test_windows_are_closed_even_if_the_test_failed_or_replaced_destroy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    roots: list[tkinter.Tk] = []

    def fails() -> None:
        with unseen_windows():
            for replaced, fake in ((0, lambda: None), (1, _broken)):
                opened = _open_windows()
                roots.append(opened[0])
                monkeypatch.setattr(opened[replaced], "destroy", fake)
            raise _TestFailed

    with pytest.raises(_TestFailed):
        fails()
    for root in roots:
        with pytest.raises(tkinter.TclError, match="application has been destroyed"):
            root.winfo_exists()
    # 沒指定視窗的元件會放進新開的，不是關掉的那個
    root = tkinter.Tk()
    assert tkinter.Label().master is root


def test_a_dialog_nobody_replaced_fails_instead_of_waiting() -> None:
    with (
        pytest.raises(AssertionError, match=r"\['tk_messageBox'\]"),
        unseen_windows(),
        pytest.raises(AssertionError, match="tk_messageBox"),
    ):
        messagebox.askokcancel("t", "x", parent=tkinter.Tk())


def test_a_dialog_asked_from_a_callback_fails_the_test_too() -> None:
    # tkinter 會吃掉 callback 裡的錯誤：root.update() 不會丟，結束時才失敗
    with pytest.raises(AssertionError, match=r"\['tk_messageBox'\]"), unseen_windows():
        root = tkinter.Tk()
        root.after_idle(lambda: messagebox.askokcancel("t", "x", parent=root))
        root.update()


def _leaves_a_window() -> weakref.ref[tkinter.Tk]:
    with unseen_windows():
        root, _window = _open_windows()
    root.itself = root  # type: ignore[attr-defined]
    return weakref.ref(root)


def test_closed_windows_are_released_here_and_not_by_a_later_thread() -> None:
    gc.disable()
    try:
        with windows_released():
            left = _leaves_a_window()
            assert left() is not None
        assert left() is None
        assert gc.get_freeze_count() == 0  # 不解凍，之後的垃圾就永遠不收
    finally:
        gc.enable()


def test_a_failed_test_does_not_keep_its_window() -> None:
    # pytest 把失敗的例外放在 sys.last_exc，下一個測試開始才丟
    with windows_released():
        left = _leaves_a_window()
        error = _TestFailed()
        error.window = left()  # type: ignore[attr-defined]
        sys.last_exc = error
        del error
    assert left() is None


def test_every_test_of_this_folder_is_covered() -> None:
    # conftest 的 pytest_runtest_protocol 有包住這個測試
    assert gc.get_freeze_count() > 0
