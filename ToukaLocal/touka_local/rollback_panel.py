"""主視窗的版本列：現在是哪一版，以及「換回上一版」的確認框（ADR-0358）。

確認框預設停在「取消」。``ask_to_switch`` 只接在按鈕上，``switch_to`` 只在它裡面
（``tests/lint`` 釘住）。
"""

from __future__ import annotations

from tkinter import messagebox, ttk
from typing import TYPE_CHECKING

from touka_local import __version__
from touka_local.errors import Refused
from touka_local.rollback import VERSION_CHANGED
from touka_local.versions import switch_problem
from touka_local.view import (
    SWITCH_CONFIRM_TITLE,
    refusal_text,
    switch_button_text,
    switch_confirm_text,
    version_text,
)

if TYPE_CHECKING:
    import tkinter as tk
    from collections.abc import Callable

    from touka_local.display import DisplayScale
    from touka_local.presence import NativeDialogs
    from touka_local.rollback import VersionBook


class RollbackPanel:
    """全部在 Tk 執行緒上跑。"""

    def __init__(
        self,
        parent: ttk.Frame,
        *,
        root: tk.Misc,
        display: DisplayScale,
        book: VersionBook,
        dialogs: NativeDialogs,
        say: Callable[[str], None],
        wrap: int,
    ) -> None:
        self._root = root
        self._book = book
        self._dialogs = dialogs
        self._say = say
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=(0, 6))
        self.label = ttk.Label(row, text="", wraplength=display.px(wrap - 140))
        self.label.pack(side="left")
        self.button = ttk.Button(row, text="", command=self.ask_to_switch)
        self.show()

    def show(self) -> None:
        """重讀一次再顯示；一鍵更新換過版本之後也要叫。"""
        offer = self._book.offer()
        self.label.configure(text=version_text(__version__, offer, self._book))
        if offer is not None:
            self.button.configure(text=switch_button_text(offer))
            self.button.pack(side="right")
        else:
            self.button.configure(state="disabled")

    def ask_to_switch(self) -> None:
        """按了「換回」：先看能不能換，再問，按確定才換。"""
        if self._dialogs.active:
            return
        offer = self._book.offer()
        if offer is None:
            self._say(refusal_text(VERSION_CHANGED))
            self.show()
            return
        problem = switch_problem(offer.mine, offer.other)
        if problem is not None:
            self._say(refusal_text(problem))
            return
        with self._dialogs.showing():
            confirmed = messagebox.askokcancel(
                SWITCH_CONFIRM_TITLE,
                switch_confirm_text(offer),
                parent=self._root,
                default="cancel",
                icon="warning",
            )
        if not confirmed:
            return
        try:
            self._book.switch_to(offer)
        except Refused as exc:
            self._say(refusal_text(exc.code))
            return
        self.show()
