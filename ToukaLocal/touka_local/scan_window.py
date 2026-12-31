"""開放之前的檢查、確認與套用（ADR-0353 PR 3b）。從 Touka 來的設定也用（ADR-0384）。

視窗關了，背景的工作不一定停了：``on_over`` 在工作真的停下來之後才叫，只叫一次。
"""

from __future__ import annotations

import logging
import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk
from typing import TYPE_CHECKING, Any, Final

from touka_local.approval import APPROVE_DELAY_SECONDS
from touka_local.cages import OpenStopped
from touka_local.errors import Refused
from touka_local.executable_scan import JOB_RUNNING, ScanJob
from touka_local.view import (
    APPROVAL_WINDOW_WIDTH,
    EXEC_CONFIRM_LABEL,
    EXEC_NO_STOP,
    EXEC_SCAN_TITLE,
    EXEC_SCAN_TITLE_PLAIN,
    EXEC_STOPPING,
    exec_confirm_rules,
    exec_progress_text,
    exec_scan_text,
    open_stopped_text,
    opening_text,
    starter_progress_text,
)
from touka_local.widgets import WARNING_COLOR, put_text, scrolled_text

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from touka_local.cages import CageKeeper
    from touka_local.display import DisplayScale
    from touka_local.executable_scan import ScanResult
    from touka_local.grants import Grant, GrantBook, Seen
    from touka_local.starter_python import Starter

logger = logging.getLogger(__name__)

_POLL_MS: Final = 200
_HEIGHT: Final = 520
_WRAP: Final = APPROVAL_WINDOW_WIDTH - 40
_PADDING: Final = 12


@dataclass(frozen=True)
class FolderOpener:
    """檢查、開放一個可以跑程式的資料夾，連同順便放進去的 Python。"""

    cages: CageKeeper
    path: str
    options: Mapping[str, Any]
    starter: Starter | None = None

    def look(self, **progress: Any) -> ScanResult:
        """先放 Python（有的話），再看整個資料夾。"""
        if self.starter is None:
            return self.cages.scan(self.path, **self.options, **progress)
        with self.starter.working:
            return self.cages.scan(self.path, prepare=self.starter.put, **self.options, **progress)

    def make(self, scan: ScanResult, **settings: Any) -> Grant:
        """人按了確認。"""
        if self.starter is None:
            return self.cages.open_executable(scan, **self.options, **settings)
        with self.starter.working:
            grant = self.cages.open_executable(
                scan, verify=self.starter.check, **self.options, **settings
            )
            self.starter.kept = True
            return grant


def add_plain(
    grants: GrantBook,
    path: str,
    scan: ScanResult | None,
    *,
    writable: bool,
    asked: Seen | None = None,
) -> Grant:
    """人按了確認，一般開放。"""
    try:
        return grants.add(path, writable=writable, scan=scan, asked=asked)
    except OSError as exc:
        raise Refused("io_error") from exc


class ExecScanWindow:
    """檢查在背景，這裡每隔一下來看；確認鍵延遲才能按。"""

    def __init__(
        self,
        parent: tk.Tk,
        look: Callable[..., ScanResult] | None,
        *,
        executable: bool,
        online: bool,
        apply: Callable[..., Grant],
        on_opened: Callable[[Grant], None],
        on_over: Callable[[bool], None],
        on_close: Callable[[], None],
        say: Callable[[str], None],
        spawn: Callable[[Callable[[], None]], None],
        where: Callable[[], str],
        copying: Callable[[], bool],
        display: DisplayScale,
    ) -> None:
        """``look`` 是檢查，不用檢查的是 None；``apply`` 是人確認之後做的，拿到檢查的結果。"""
        self._parent = parent
        self._apply = apply
        self._on_opened = on_opened
        self._on_over = on_over
        self._on_close = on_close
        self._say = say
        self._spawn = spawn
        self._where = where
        self._copying = copying
        self._executable = executable
        self._job: ScanJob | None = None
        self._result: ScanResult | None = None
        # 確認之後在設權限（ADR-0353 PR 4b）；按了取消要等它停下來，才說得出改了多少
        self._opening = False
        self._stopping = False
        self._closed = False
        # 背景的工作停了，也不會再有新的
        self.over = False
        self._window = tk.Toplevel(parent)
        self._window.title(EXEC_SCAN_TITLE if executable else EXEC_SCAN_TITLE_PLAIN)
        self._window.geometry(f"{display.px(APPROVAL_WINDOW_WIDTH)}x{display.px(_HEIGHT)}")
        self._window.protocol("WM_DELETE_WINDOW", self.close)
        frame = ttk.Frame(self._window, padding=display.px(_PADDING))
        frame.pack(fill="both", expand=True)
        buttons = ttk.Frame(frame)
        buttons.pack(side="bottom", fill="x")
        wrap = display.px(_WRAP)
        if executable:
            ttk.Label(
                frame,
                text=exec_confirm_rules(online=online),
                foreground=WARNING_COLOR,
                wraplength=wrap,
            ).pack(side="bottom", anchor="w", pady=8)
        self._status = ttk.Label(frame, text=exec_progress_text(0), wraplength=wrap)
        self._status.pack(anchor="w")
        holder = ttk.Frame(frame)
        holder.pack(fill="both", expand=True, pady=(8, 0))
        self._list = scrolled_text(holder)
        self._cancel = ttk.Button(buttons, text="取消", command=self.close)
        self._cancel.pack(side="right")
        label = EXEC_CONFIRM_LABEL if executable else "確認開放"
        self._confirm = ttk.Button(buttons, text=label, command=self._confirmed, state="disabled")
        self._confirm.pack(side="right", padx=(0, 8))
        self._cancel.focus_set()
        if look is None:
            self._confirmed()
        elif self._start(look):
            parent.after(_POLL_MS, self._poll)

    def _start(self, work: Callable[..., Any]) -> bool:
        self._job = ScanJob(work, spawn=self._spawn)
        try:
            self._job.start()
        except RuntimeError:
            logger.exception("could not start looking through or opening a folder")
            self._refused(Refused("open_failed"))
            return False
        return True

    def _poll(self) -> None:
        if self.over or self._job is None:
            return
        state, seen, result, refused = self._job.state()
        if state == JOB_RUNNING:
            self._tell(self._doing(seen))
            # 視窗可能已經關了，從主視窗排
            self._parent.after(_POLL_MS, self._poll)
        elif refused is not None:
            self._refused(refused)
        elif self._opening:
            self._opening = False
            self._opened(result)
        elif self._closed:
            self._finish(opened=False)
        elif self._result is None:
            self._result = result
            self._looked(result)

    def _refused(self, refused: Refused) -> None:
        changed = refused.changed if isinstance(refused, OpenStopped) else 0
        self._failed(self._why(refused.code, refused.detail, changed))

    def _why(self, code: str, detail: str, changed: int) -> str:
        """為什麼沒有開放，已經改了多少。"""
        return open_stopped_text(code, detail, changed)

    def _doing(self, seen: int) -> str:
        if self._stopping:
            # 只有設權限停得下來
            return EXEC_STOPPING if self._executable else EXEC_NO_STOP
        if self._opening:
            return opening_text(seen, self._where()) if self._executable else "正在開放…"
        return starter_progress_text(seen) if self._copying() else exec_progress_text(seen)

    def _tell(self, text: str) -> None:
        if not self._closed:
            self._status.configure(text=text)

    def _looked(self, result: ScanResult) -> None:
        """檢查完了，等人看清單。"""
        self._tell("檢查完了，請看完清單再確認。")
        put_text(self._list, exec_scan_text(result))
        self._window.after(int(APPROVE_DELAY_SECONDS * 1000), self._enable)

    def _opened(self, grant: Grant) -> None:
        self._finish(opened=True)
        self.close()
        self._on_opened(grant)

    def _failed(self, text: str) -> None:
        """沒有開放。視窗留著；已經關掉的話，按過確認的另外說一聲。"""
        if self._closed and self._opening:
            self._say(text)
        self._opening = False
        self._tell(text)
        if not self._closed:
            self._confirm.configure(state="disabled")
        self._finish(opened=False)

    def _finish(self, *, opened: bool) -> None:
        if not self.over:
            self.over = True
            self._on_over(opened)

    def _enable(self) -> None:
        if not self._closed and not self.over:
            self._confirm.configure(state="normal")

    def _confirmed(self) -> None:
        self._confirm.configure(state="disabled")
        self._opening = True
        if self._start(lambda **progress: self._apply(self._result, **progress)):
            self._poll()

    def lift(self) -> None:
        """已經開著時叫到前面。"""
        self._window.deiconify()
        self._window.lift()

    def unsaid(self) -> str:
        """這個視窗還有什麼沒說（剛建的資料夾留在哪裡，ADR-0398）。說一次就清掉。"""
        return ""

    def stop(self) -> None:
        """要檢查或開放停下來，不等它。"""
        if self._job is not None:
            self._job.cancel()

    def wait_stopped(self, seconds: float) -> None:
        """等背景停下來，最多這麼久：結束小幫手之前，要知道開好了沒有。"""
        if self._job is not None and not self.over:
            self._job.wait(seconds)

    def close(self) -> None:
        """取消、關掉視窗。正在設權限時第一下只停下來。"""
        if self._closed:
            return
        self.stop()
        if self._opening and not self._stopping:
            self._stopping = True
            return
        self._closed = True
        self._window.destroy()
        self._on_close()
        if self._result is not None and not self._opening:
            # 人還沒按確認：背景沒有東西在做
            self._finish(opened=False)
