"""本機小幫手的測試視窗：真的開、真的排版，但桌面上看不到，測完一定關掉。

測試不會一直處理視窗訊息：留下來的視窗 5 秒後就變成「沒有回應」，人去關它會把整個 pytest 關掉。
"""

from __future__ import annotations

import gc
import sys
import time
import weakref
from contextlib import contextmanager, suppress
from typing import TYPE_CHECKING, Final

import pytest

if sys.platform == "win32":
    import ctypes
    import tkinter
    from tkinter import commondialog

    # 沒有回應的視窗，Windows 會另外畫一個看得到的蓋上去（原本是透明的也一樣）：整個程序都不要
    ctypes.WinDLL("user32").DisableProcessWindowsGhosting()

    # 沒換過的：一層包一層時，視窗只記在最裡面那一層，外層不會多留著它
    _make_root, _make_window = tkinter.Tk.__init__, tkinter.Toplevel.__init__

if TYPE_CHECKING:
    from collections.abc import Iterator

# 在所有螢幕外面。之後只改大小（geometry("300x200")）不會把它拉回來；
# 最小化時位置由 Windows 決定，那時只靠透明
AWAY: Final = "+10000+10000"

# 電腦忙的時候，Tcl 剛確認過檔案在，去讀又說沒有（2026-12-27，每次整套約一次，每次不同的檔）
UNREADABLE: Final = "couldn't read file"
READ_AGAIN_SECONDS: Final = 0.5

# 開過而且還沒回收的主視窗；關掉之後物件還在，常常和自己的元件互相指著
_kept: weakref.WeakSet[tkinter.Tk] = weakref.WeakSet()


@contextmanager
def windows_released() -> Iterator[None]:
    """包住一個測試的全部；結束時把它開過的視窗物件在這條執行緒收掉。

    Tcl 只能在開它的執行緒收。留給之後的測試在別的執行緒回收，Tcl 會直接中止整個 pytest。
    """
    if sys.platform != "win32":
        yield
        return
    gc.freeze()  # 只掃這個測試新做的物件：整個 pytest 掃一次要半秒以上
    try:
        yield
    finally:
        if _kept:
            # 測試失敗時，pytest 把例外留到下一個測試才丟，例外又拿著視窗
            for name in ("last_type", "last_value", "last_traceback", "last_exc"):
                vars(sys).pop(name, None)
            gc.collect()
            # 還有人拿著的不再試
            _kept.clear()
        gc.unfreeze()


def _hide(window: tkinter.Tk | tkinter.Toplevel) -> None:
    """在第一次畫出來之前設好；winfo_viewable、大小、焦點都還是真的。"""
    window.geometry(AWAY)
    window.attributes("-alpha", 0)
    # 工作列上也沒有按鈕，最小化時也一樣
    window.attributes("-toolwindow", 1)


@contextmanager
def unseen_windows() -> Iterator[None]:
    """這段時間開的 Tk 視窗都看不到，結束時全部關掉，測試失敗或換掉了 ``destroy`` 也一樣。

    叫到沒換掉的真對話框，測試一定失敗。
    """
    if sys.platform != "win32":
        yield
        return
    roots: list[tkinter.Tk] = []
    asked: list[str | None] = []

    def root(self: tkinter.Tk, *args: object, **options: object) -> None:
        try:
            _make_root(self, *args, **options)
        except tkinter.TclError as problem:
            if UNREADABLE not in str(problem):
                raise
            time.sleep(READ_AGAIN_SECONDS)
            _make_root(self, *args, **options)
        roots.append(self)
        _kept.add(self)
        _hide(self)

    def window(self: tkinter.Toplevel, *args: object, **options: object) -> None:
        _make_window(self, *args, **options)
        _hide(self)

    def never(self: commondialog.Dialog, **_options: object) -> None:
        # 真的對話框藏不起來，也沒有人會去按：測試要自己換掉。
        # 從按鈕或 after 叫的，tkinter 會吃掉這個錯誤，所以也記下來，結束時再看一次
        asked.append(self.command)
        raise AssertionError(self.command)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(tkinter.Tk, "__init__", root)
        patch.setattr(tkinter.Toplevel, "__init__", window)
        patch.setattr(commondialog.Dialog, "show", never)
        try:
            yield
            assert not asked, asked
        finally:
            for one in roots:
                # 多半已經關了；不用 one.destroy()：測試可能把它換成假的
                with suppress(tkinter.TclError):
                    tkinter.Tk.destroy(one)
                # 上一行會先收子元件，其中一個出錯就停了，視窗還在
                with suppress(tkinter.TclError):
                    one.tk.call("destroy", ".")
