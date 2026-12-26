"""主視窗的「Touka 資料夾權限」那一列（ADR-0353 PR 4a）：說明、複製收緊的指令、重新檢查.

沒問題時整列不見。有可以跑程式的資料夾、或租約開著時才用紅字；其他人只看到一般的字。小幫手不自己
改權限：指令由人複製、貼到自己的 Windows PowerShell。
"""

from __future__ import annotations

from tkinter import ttk
from typing import TYPE_CHECKING, Final

from touka_local.folder_text import folder_text
from touka_local.widgets import WARNING_COLOR

if TYPE_CHECKING:
    import tkinter as tk
    from collections.abc import Callable

    from touka_local.display import DisplayScale
    from touka_local.touka_folder import FolderWatch

COPY_LABEL: Final = "複製指令"
AGAIN_LABEL: Final = "重新檢查"
_WORKING_LABEL: Final = "檢查中……"
_COPIED: Final = (
    "指令複製好了。貼到用系統管理員身分開的 Windows PowerShell，按 Enter，等它跑完再關。"
)


class FolderPanel:
    """全部在 Tk 執行緒上跑。"""

    def __init__(
        self,
        parent: ttk.Frame,
        *,
        root: tk.Misc,
        display: DisplayScale,
        watch: FolderWatch,
        say: Callable[[str], None],
        wrap: int,
    ) -> None:
        self._root = root
        self._watch = watch
        self._say = say
        # 外框一直在同一個位置，裡面的東西有問題時才放
        self._place = ttk.Frame(parent)
        self._place.pack(fill="x")
        self._row = ttk.Frame(self._place)
        self._shown = False
        buttons = ttk.Frame(self._row)
        buttons.pack(side="right", anchor="n")
        self.copy = ttk.Button(buttons, text=COPY_LABEL, command=self._copy)
        self.copy.pack(fill="x")
        self.again = ttk.Button(buttons, text=AGAIN_LABEL, command=watch.look_again)
        self.again.pack(fill="x")
        self.label = ttk.Label(self._row, text="", wraplength=display.px(wrap - 110))
        self.label.pack(side="left")

    def tick(self, *, loud: bool) -> None:
        """主視窗每一輪呼叫：該看就在背景看，再更新這一列。"""
        self._watch.tick()
        verdict = self._watch.verdict
        text = folder_text(verdict, stuck=self._watch.stuck)
        self._show(text is not None)
        if text is None:
            return
        self.label.configure(text=text, foreground=WARNING_COLOR if loud else "")
        self.copy.configure(state="normal" if verdict.command is not None else "disabled")
        working = self._watch.working
        self.again.configure(
            text=_WORKING_LABEL if working else AGAIN_LABEL,
            state="disabled" if working else "normal",
        )

    def _show(self, wanted: bool) -> None:
        if wanted == self._shown:
            return
        self._shown = wanted
        if wanted:
            self._row.pack(fill="x", pady=(0, 6))
        else:
            self._row.pack_forget()
            # 裡面空了，Tk 不會自己縮回去
            self._place.configure(height=1)

    def _copy(self) -> None:
        command = self._watch.verdict.command
        if command is None:
            return
        self._root.clipboard_clear()
        self._root.clipboard_append(command)
        self._say(_COPIED)
