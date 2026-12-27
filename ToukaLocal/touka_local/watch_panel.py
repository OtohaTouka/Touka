"""定期檢查在主視窗上的樣子（ADR-0353 PR 4e）：說一次的、名單那一列的字，與要人看的視窗。"""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING, Final

from touka_local.approval import APPROVE_DELAY_SECONDS
from touka_local.executable_scan import tried
from touka_local.view import (
    APPROVAL_WINDOW_WIDTH,
    WATCH_NOT_KEPT,
    WATCH_TITLE,
    drive_text,
    finding_rest_text,
    finding_text,
    watch_event_text,
    watch_stopped_text,
)
from touka_local.widgets import put_text, scrolled_text

if TYPE_CHECKING:
    from touka_local.cage_watch import CageWatch, DriveWatch, Finding
    from touka_local.display import DisplayScale
    from touka_local.presence import NativeDialogs

_HEIGHT: Final = 560
_PADDING: Final = 12


class FindingWindow:
    """要人看的清單。「看過了」只算畫面上的這一份，還有沒顯示的就換下一批。"""

    def __init__(
        self, parent: tk.Misc, finding: Finding, *, watch: CageWatch, display: DisplayScale
    ) -> None:
        self._watch = watch
        self.window = tk.Toplevel(parent)
        self.window.title(WATCH_TITLE)
        self.window.geometry(f"{display.px(APPROVAL_WINDOW_WIDTH)}x{display.px(_HEIGHT)}")
        frame = ttk.Frame(self.window, padding=display.px(_PADDING))
        frame.pack(fill="both", expand=True)
        buttons = ttk.Frame(frame)
        buttons.pack(side="bottom", fill="x")
        ttk.Button(buttons, text="先不要", command=self.window.destroy).pack(side="right")
        self.seen = ttk.Button(buttons, text="看過了", command=self._accept)
        self.seen.pack(side="right", padx=(0, 8))
        self.status = ttk.Label(frame, wraplength=display.px(APPROVAL_WINDOW_WIDTH - 40))
        self.status.pack(side="bottom", anchor="w", pady=8)
        self.list = scrolled_text(frame)
        self._show(finding)

    def _show(self, finding: Finding) -> None:
        self._finding = finding
        put_text(self.list, finding_text(finding))
        self.status.configure(text=finding_rest_text(finding))
        # 換下一批時也要等：連點兩下不能把沒看到的算進去
        self.seen.configure(state="disabled")
        delay = int(APPROVE_DELAY_SECONDS * 1000)
        self.window.after(delay, lambda: self.seen.configure(state="normal"))

    def _accept(self) -> None:
        kept, _problem = tried(lambda: self._watch.accept(self._finding))
        following = self._watch.finding(self._finding.cage.path)
        if not kept:
            self.status.configure(text=WATCH_NOT_KEPT)
        elif following is None:
            self.window.destroy()
        else:
            self._show(following)


class WatchPanel:
    """全部在 Tk 執行緒上跑。"""

    def __init__(
        self,
        root: tk.Misc,
        *,
        watch: CageWatch,
        drives: DriveWatch,
        display: DisplayScale,
        dialogs: NativeDialogs,
    ) -> None:
        self._root, self._display, self._dialogs = root, display, dialogs
        self._watch, self._drives = watch, drives
        self.shown: FindingWindow | None = None

    def tick(self, *, leased: bool) -> list[str]:
        """主視窗每一輪叫；回現在要說、要通知的。"""
        said = [watch_event_text(kind, name) for kind, name in self._watch.tick()]
        return said + [drive_text(drive) for drive in self._drives.tick(leased=leased)]

    def show(self, path: str) -> bool:
        """名單上選了一列、按「看檢查結果」；沒有要看的回 False。"""
        stopped, finding = self._watch.why_stopped(path), self._watch.finding(path)
        if stopped is not None:
            with self._dialogs.showing():
                text = watch_stopped_text(path, *stopped)
                messagebox.showinfo(WATCH_TITLE, text, parent=self._root)
        elif finding is not None:
            if self.shown is not None:
                self.shown.window.destroy()
            shown = FindingWindow(self._root, finding, watch=self._watch, display=self._display)
            self.shown = shown
        return stopped is not None or finding is not None
