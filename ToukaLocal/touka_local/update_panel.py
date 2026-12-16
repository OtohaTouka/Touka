"""主視窗的更新列（ADR-0358 B）：顯示查到什麼、「更新到 X」、跟哪個分支、自動檢查。

人在這裡按「更新到 X」就是同意；更新後換不回來的才再問一次。``agree`` 只准這裡的按鈕叫
（``tests/lint`` 釘住）。自己排下一輪，不接在主視窗的後面：那邊處理 Touka 的資料出錯時，更新照常。
"""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING, Final

from touka_local.update_text import (
    AUTO_LABEL,
    BRANCH_LABEL,
    CHECK_LABEL,
    CHOICES_NOT_SAVED,
    UPDATE_CONFIRM_TITLE,
    UPDATE_LABEL,
    update_button_text,
    update_confirm_text,
    update_notice_text,
    update_text,
)
from touka_local.updater import BRANCHES

if TYPE_CHECKING:
    from collections.abc import Callable

    from touka_local.display import DisplayScale
    from touka_local.presence import NativeDialogs
    from touka_local.update_desk import Plan, UpdateDesk

_POLL_MS: Final = 300


class UpdatePanel:
    """全部在 Tk 執行緒上跑。"""

    def __init__(
        self,
        parent: ttk.Frame,
        *,
        root: tk.Misc,
        display: DisplayScale,
        desk: UpdateDesk,
        dialogs: NativeDialogs,
        say: Callable[[str], None],
        notify: Callable[[str], None],
        show_versions: Callable[[], None],
        wrap: int,
    ) -> None:
        self._root = root
        self._desk = desk
        self._dialogs = dialogs
        self._say = say
        self._notify = notify
        self._show_versions = show_versions
        self._settled = False
        row = ttk.Frame(parent)
        row.pack(fill="x")
        # 一直在同一個位置，沒有新版時按不了
        self.button = ttk.Button(
            row, text=UPDATE_LABEL, command=self.ask_to_update, state="disabled"
        )
        self.button.pack(side="right", anchor="n")
        self.label = ttk.Label(row, text="", wraplength=display.px(wrap - 140))
        self.label.pack(side="left")
        controls = ttk.Frame(parent)
        controls.pack(fill="x", pady=(2, 6))
        self.branch = tk.StringVar(value=desk.choices.branch)
        self.auto = tk.BooleanVar(value=desk.choices.auto)
        self.check = ttk.Button(controls, text=CHECK_LABEL, command=desk.check)
        self.check.pack(side="left")
        ttk.Label(controls, text=BRANCH_LABEL).pack(side="left", padx=(12, 0))
        for name in BRANCHES:
            ttk.Radiobutton(
                controls, text=name, variable=self.branch, value=name, command=self._choose
            ).pack(side="left", padx=4)
        ttk.Checkbutton(controls, text=AUTO_LABEL, variable=self.auto, command=self._choose).pack(
            side="left", padx=(8, 0)
        )
        # 視窗開始跑才查：主視窗還沒建好時不能有背景工作
        root.after(0, self._poll)

    def _poll(self) -> None:
        try:
            self.refresh()
        finally:
            self._root.after(_POLL_MS, self._poll)

    def refresh(self) -> None:
        """收背景工作的結果、該查就查，再更新畫面。"""
        desk = self._desk
        desk.tick(busy=self._dialogs.active)
        if desk.settled and not self._settled:
            self._settled = True
            self._show_versions()
        while desk.notices:
            self._notify(update_notice_text(desk.notices.pop(0)))
        self.label.configure(text=update_text(desk))
        self.button.configure(
            text=update_button_text(desk.outcome),
            state="normal" if desk.pressable() is not None else "disabled",
        )
        self.check.configure(state="disabled" if desk.working or desk.settled else "normal")

    def _choose(self) -> None:
        """下載到一半不能改；存不進去也照舊：畫面跟著實際的設定走。"""
        try:
            self._desk.choose(branch=self.branch.get(), auto=self.auto.get())
        except OSError:
            self._say(CHOICES_NOT_SAVED)
        self.branch.set(self._desk.choices.branch)
        self.auto.set(self._desk.choices.auto)

    def ask_to_update(self) -> None:
        """按了「更新到 X」。"""
        plan = self._desk.pressable()
        if plan is None or self._dialogs.active:
            return
        if plan.one_way:
            self._ask_one_way(plan)
        else:
            self._desk.agree(plan)

    def _ask_one_way(self, plan: Plan) -> None:
        with self._dialogs.showing():
            confirmed = messagebox.askokcancel(
                UPDATE_CONFIRM_TITLE,
                update_confirm_text(plan),
                parent=self._root,
                default="cancel",
                icon="warning",
            )
        if not confirmed:
            return
        self._desk.agree(plan)
