"""本機小幫手的測試視窗：真的開、真的排版，但桌面上看不到，測完一定關掉。

測試不會一直處理視窗訊息：留下來的視窗 5 秒後就變成「沒有回應」，人去關它會把整個 pytest 關掉。
"""

from __future__ import annotations

import sys
from contextlib import contextmanager, suppress
from typing import TYPE_CHECKING, Final

import pytest

if sys.platform == "win32":
    import ctypes
    import tkinter
    from tkinter import commondialog

    # 沒有回應的視窗，Windows 會另外畫一個看得到的蓋上去（原本是透明的也一樣）：整個程序都不要
    ctypes.WinDLL("user32").DisableProcessWindowsGhosting()

if TYPE_CHECKING:
    from collections.abc import Iterator

# 在所有螢幕外面。之後只改大小（geometry("300x200")）不會把它拉回來；
# 最小化時位置由 Windows 決定，那時只靠透明
AWAY: Final = "+10000+10000"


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
    make_root, make_window = tkinter.Tk.__init__, tkinter.Toplevel.__init__

    def root(self: tkinter.Tk, *args: object, **options: object) -> None:
        make_root(self, *args, **options)
        roots.append(self)
        _hide(self)

    def window(self: tkinter.Toplevel, *args: object, **options: object) -> None:
        make_window(self, *args, **options)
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
