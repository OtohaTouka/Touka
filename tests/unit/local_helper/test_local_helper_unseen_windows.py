"""小幫手的測試開的視窗，桌面上看不到，測完也不會留著（``tests/support/unseen_windows.py``）。"""

from __future__ import annotations

import gc
import sys
import weakref

import pytest

from tests.support.unseen_windows import release_windows, unseen_windows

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


def test_closed_windows_are_released_here_and_not_by_a_later_thread(
    request: pytest.FixtureRequest,
) -> None:
    gc.disable()
    try:
        with unseen_windows():
            root, _window = _open_windows()
            root.itself = root  # type: ignore[attr-defined]
            left = weakref.ref(root)
            del root, _window
        assert left() is not None
        release_windows()
        assert left() is None
    finally:
        gc.enable()
    # 這個資料夾的每個測試跑完都會叫到
    hooks = request.node.ihook.pytest_runtest_protocol.get_hookimpls()
    assert "release_windows" in {name for hook in hooks for name in hook.function.__code__.co_names}
