"""小幫手的視窗（ADR-0312）。規則都在別的檔案，這裡只負責顯示和收按鍵。"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont
from typing import TYPE_CHECKING, Any, Final

from touka_local import __version__, versions, winapi
from touka_local.approval import APPROVE_DELAY_SECONDS, ApprovalGate
from touka_local.cage_api import WindowsCageApi
from touka_local.cage_boot import PYTHON_PATCH
from touka_local.cage_files import look_at, look_inside
from touka_local.cage_folder import SharedFolder, place_to_run
from touka_local.cage_launch import Desks, Launcher
from touka_local.cage_launch_api import WindowsLaunchApi
from touka_local.cage_sweep import sweep
from touka_local.cage_sweep_api import WindowsSweepApi
from touka_local.cage_watch import AwakeClock, CageWatch, DriveWatch
from touka_local.cages import MAKING, CageKeeper, cage_is_ready
from touka_local.connection import ToukaClient, check_port
from touka_local.display import (
    TREE_ROW_PADDING,
    DisplayScale,
    pick_font_family,
    scale_factor,
)
from touka_local.errors import Refused
from touka_local.exec_locations import ExecLocations, LocationSources
from touka_local.exec_records import ExecRecords, RecordsUnreadable
from touka_local.folder_panel import FolderPanel
from touka_local.fsops import RealFs, is_link
from touka_local.grants import GrantBook
from touka_local.lease import LEASE_FILE, REASON_STOPPED
from touka_local.lease_offer import LeaseOffers
from touka_local.lease_panel import LeasePanel
from touka_local.operations import Operations
from touka_local.paths import is_same_or_inside, join, parts_of, same_path
from touka_local.presence import (
    ALREADY_OPEN,
    HIDE,
    SHOW,
    SURFACE,
    AttentionTracker,
    NativeDialogs,
    attention_reasons,
    close_button_action,
    is_away,
    second_instance,
    visible_at_start,
    wants_background,
    window_action,
)
from touka_local.programs_panel import ProgramsPanel
from touka_local.rollback import VersionBook
from touka_local.rollback_panel import RollbackPanel
from touka_local.run_records import CAGE_RUNS_FILE, RUNS_FOLDER, CageRuns, RunLog
from touka_local.run_request import RUN_ASKING, RUN_STARTED
from touka_local.run_text import run_notice_text
from touka_local.run_until import RunUntil
from touka_local.run_window import RunRequestWindow
from touka_local.runs import Runs, RunTools
from touka_local.scan_window import ExecScanWindow, FolderOpener, add_plain
from touka_local.service import (
    CLOSE_BLOCKED,
    CLOSE_NOW,
    CLOSE_WAIT,
    NOTICE_APPLY_FAILED,
    NOTICE_FINISHED,
    NOTICE_NOT_CONFIRMED,
    NOTICE_NOT_DELIVERED,
    NOTICE_PARTLY_DONE,
    HelperService,
    connect_lease,
)
from touka_local.settings import (
    HELPER_FOLDER_NAME,
    ModeSwitches,
    Settings,
    load_environment,
    load_settings,
    save_settings,
)
from touka_local.signing import split_pairing_code
from touka_local.starter_python import PYTHON_FOLDER, Starter, own_python
from touka_local.touka_folder import FOLDER_UNCHECKED, Access, FolderCheck, FolderWatch
from touka_local.tray import MENU, STEP_LEASE, STEP_QUIT, STEP_SHOW, STEP_STOP_ALL, Tray, icon_kind
from touka_local.update_choices import UpdateChoices
from touka_local.update_desk import UpdateDesk
from touka_local.update_panel import UpdatePanel
from touka_local.view import (
    APPROVAL_COLUMNS,
    APPROVAL_WINDOW_WIDTH,
    EXEC_CLOSE_WARNING,
    EXEC_INTERRUPTED,
    EXEC_LEFT_NOTICE,
    EXEC_LEFT_TITLE,
    EXEC_NAME_LABEL,
    EXEC_NAME_TITLE,
    LEASE_REVOKE_PENDING_NOTICE,
    LEASE_STOPPED_TEXT,
    NEW_FOLDER_WAITS,
    OPEN_ACKNOWLEDGE,
    OPEN_DEFAULT_WRITABLE,
    OPEN_INTRO,
    OPEN_NOT_OPENABLE_TITLE,
    OPEN_PATH_LABEL,
    OPEN_READ_ONLY,
    OPEN_SENT_PATH_LABEL,
    OPEN_TITLE,
    OPEN_WRITABLE,
    OPEN_WRITABLE_WARNING,
    OPENING_BUSY,
    OPENING_STOPPED_TOO,
    PAIRING_REMINDER,
    PICTURES_SEEN,
    QUIT_LABEL,
    STARTER_ASK,
    STARTER_LEAVING,
    STARTER_NONE,
    STARTER_REOPENED,
    STARTER_THERE,
    TRAY_TITLE,
    WATCH_LABEL,
    WATCH_NOTHING,
    WATCH_WORDS,
    WINDOW_OPEN,
    WINDOW_RUN,
    WINDOW_WORKSPACE,
    all_paths_text,
    approval_counts,
    approval_rows,
    approval_title,
    approval_window_kind,
    asks_paused_text,
    cage_left_text,
    cage_state_text,
    clean_reason,
    close_hint_text,
    connection_text,
    display_safe,
    exec_reopen_text,
    lease_close_warning,
    lease_event_text,
    lease_revoke_pending_text,
    mode_status_text,
    open_outcome_text,
    open_paused_text,
    open_reason_text,
    opened_text,
    pairing_saved_text,
    programs_text,
    refusal_text,
    report_text,
    requester_text,
    row_values,
    scan_refused_text,
    starter_left_text,
    tray_notice,
    tray_tooltip,
    undo_result_text,
    unreadable_records_text,
    window_reason_text,
)
from touka_local.watch_panel import WatchPanel
from touka_local.widgets import WARNING_COLOR, scrolled_text
from touka_local.workspace_text import workspace_refused_text
from touka_local.workspace_window import WorkspaceScanWindow, WorkspaceWindow

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from touka_local.approval import PendingApproval
    from touka_local.cage_folder import CageApi
    from touka_local.executable_scan import ScanResult
    from touka_local.grants import Environment, Grant
    from touka_local.lease import LeaseBook
    from touka_local.lease_offer import LeaseOffer
    from touka_local.open_request import OpenRequest
    from touka_local.run_until import RunCell
    from touka_local.run_window import ReadFirstWindow
    from touka_local.touka_folder import Verdict
    from touka_local.tray import TrayView
    from touka_local.view import ApprovalRow

logger = logging.getLogger(__name__)

_REFRESH_MS: Final = 300
_APPROVAL_WRAP: Final = APPROVAL_WINDOW_WIDTH - 40
_APPROVAL_WINDOW_HEIGHT: Final = 520
_MAIN_WINDOW_SIZE: Final = (780, 860)
# 標題列與工作列佔的高度：螢幕放不下時主視窗矮一點
_SCREEN_MARGIN: Final = 90
# 走訪視窗多久來看一次背景走訪（ADR-0353 PR 3b）
# 名單表格裡「曾經可以跑程式」那幾列的 iid 開頭（資料夾名稱不會有這個字元）
_RECORD_ROW: Final = "?"
# 同上：拿掉之後還沒整理完、或有沒整理到的（ADR-0353 PR 4b）
_CAGE_ROW: Final = "*"
# 有檢查結果要看（ADR-0353 PR 4e）
REASON_FINDINGS: Final = "findings"
_MAIN_WRAP: Final = 740
_FRAME_PADDING: Final = 12
_NAMED_FONTS: Final = ("TkDefaultFont", "TkTextFont", "TkHeadingFont", "TkMenuFont")
# 結束小幫手時，最多等背景停下來這麼久
_LEAVE_SECONDS: Final = 10.0
# 上面等過之後，再等已經叫停的開放把最後一步做完：不能說沒有開放，下次卻是開著的
_LAST_STEP_SECONDS: Final = 3.0
_CLOSE_CONFIRM_TITLE: Final = "結束小幫手"
_CLOSE_CONFIRM_TEXT: Final = (
    "結束之後，靈魂就不能用你電腦上的檔案，它正在跑的程式也會全部停掉。確定要結束嗎？"
)
_FILES_IN_USE: Final = (
    "讀不到「{}」，小幫手的設定或配對在裡面。請先關掉這個訊息，再打開一次；一直這樣就重新開機。"
)
_REMOVE_STOPS: Final = "拿掉「{}」的話，靈魂在裡面正在跑的程式會停。{}要拿掉嗎？"
_REMOVE_REOPENS_ONLINE: Final = "它現在不能上網；之後在這裡重新開放，會變回可以上網。"
_CLOSE_CANCELLED: Final = "有視窗在等你決定，小幫手先不關。"
_CLOSE_BLOCKED_TEXT: Final = "有視窗在等你決定，請先核准或拒絕。"
_PATHS_PANEL_LINES: Final = 6
_OPEN_WINDOW_SIZE: Final = (640, 380)
_OPEN_WRAP: Final = 600
_OPEN_PATH_LINES: Final = 3
_RESUME_OPEN: Final = "現在恢復"
_FOLLOWING_LABEL: Final = "照 Touka 的模式核准清單與靈魂的指令（關掉就每一個都在這裡按）"
_RESET_TITLE: Final = "重新計算"
_RESET_TEXT: Final = (
    "最近一小時照 Touka 的模式做掉的清單，之後不再算進上限。"
    "7 天內搬走、刪掉的位置照樣會擋。確定要重新計算嗎？"
)
_KEY_NOT_SAVED: Final = "鑰匙存不進去，這次沒有變更。"
_BATCH_REFRESH_SECONDS: Final = 5.0
# 提示要解析全部紀錄（照模式的批留 30 天），不用像批次表那麼常更新
_MODE_HINT_REFRESH_SECONDS: Final = 30.0
_LOG_BYTES: Final = 256 * 1024
_NOTICE_TEXT: Final = {
    NOTICE_NOT_CONFIRMED: "Touka 那邊已經不等這份清單了，所以什麼都沒有動。",
    NOTICE_NOT_DELIVERED: "結果沒有送回 Touka。請看下面的最近批次，確認哪些已經動了。",
    NOTICE_PARTLY_DONE: "清單只做了一部分，結果在最近批次。",
    NOTICE_FINISHED: "清單做完了，結果在最近批次。",
    NOTICE_APPLY_FAILED: "這份清單沒有做完，細節在紀錄檔。請看下面的最近批次，確認哪些已經動了。",
}


def _spawn(work: Callable[[], None]) -> None:
    threading.Thread(target=work, daemon=True).start()


def _variable_names() -> list[str] | None:
    """環境變數的名稱，給開租約的確認框；讀不到是 None，框裡會說。"""
    try:
        return winapi.environment_names()
    except OSError:
        logger.exception("the names of the environment variables could not be read")
        return None


def _access_text(grant: Grant) -> str:
    if grant.executable:
        return "可以跑程式" if grant.network else "可以跑程式，不能上網"
    return "可以改" if grant.writable else "只能看"


def _setup_display(root: tk.Tk) -> DisplayScale:
    """依螢幕縮放換字型、放大表格列高；設定失敗時用原本的大小，小幫手照常啟動。"""
    try:
        return _apply_display(root)
    except tk.TclError:
        logger.warning("display scaling could not be applied; using the default sizes")
        return DisplayScale()


def _apply_display(root: tk.Tk) -> DisplayScale:
    """Tk 8.6 不會自己放大用像素寫的大小，這裡換字型並放大表格列高。"""
    display = DisplayScale(
        factor=scale_factor(root.winfo_fpixels("1i")),
        family=pick_font_family(tkfont.families(root)),
    )
    if display.family:
        for name in _NAMED_FONTS:
            tkfont.nametofont(name, root=root).configure(family=display.family)
    linespace = tkfont.nametofont("TkDefaultFont", root=root).metrics("linespace")
    ttk.Style(root).configure("Treeview", rowheight=linespace + display.px(TREE_ROW_PADDING))
    return display


class ApprovalWindow:
    """核准視窗：預設焦點在拒絕，核准鍵延遲才能按。"""

    def __init__(
        self,
        parent: tk.Tk,
        pending: PendingApproval,
        *,
        on_approve: Callable[[], None],
        on_reject: Callable[[], None],
        display: DisplayScale,
    ) -> None:
        self._display = display
        self._window = tk.Toplevel(parent)
        self._window.title("Touka 想更動你的檔案")
        self._window.geometry(
            f"{display.px(APPROVAL_WINDOW_WIDTH)}x{display.px(_APPROVAL_WINDOW_HEIGHT)}"
        )
        self._window.protocol("WM_DELETE_WINDOW", on_reject)
        self._window.attributes("-topmost", True)

        counts = approval_counts(pending.plan)
        rows = approval_rows(pending.plan)
        frame = ttk.Frame(self._window, padding=display.px(_FRAME_PADDING))
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=approval_title(counts), font=display.font(12, "bold")).pack(
            anchor="w"
        )
        if pending.requester:
            ttk.Label(frame, text=requester_text(pending.requester)).pack(anchor="w")
        floor = window_reason_text(pending.reason)
        self._floor = (
            ttk.Label(
                frame,
                text=floor,
                foreground=WARNING_COLOR,
                wraplength=display.px(_APPROVAL_WRAP),
            )
            if floor is not None
            else None
        )
        if self._floor is not None:
            self._floor.pack(anchor="w", pady=(4, 0))
        ttk.Label(
            frame,
            text=f"代理人的說明（可能不準）：{clean_reason(pending.plan.reason)}",
            wraplength=display.px(_APPROVAL_WRAP),
        ).pack(anchor="w", pady=(4, 8))
        if counts.unusual:
            ttk.Label(
                frame,
                text=f"有 {counts.unusual} 項不尋常，請特別看「注意」欄。",
                foreground=WARNING_COLOR,
            ).pack(anchor="w", pady=(0, 8))

        # 下面的先排，視窗縮小時按鈕才不會被表格擠掉
        buttons = ttk.Frame(frame)
        buttons.pack(side="bottom", fill="x")
        self._countdown = ttk.Label(frame, text="")
        self._countdown.pack(side="bottom", anchor="w", pady=(8, 4))
        self._add_paths_panel(frame, rows)
        self._add_table(frame, rows)

        reject = ttk.Button(buttons, text="拒絕", command=on_reject)
        reject.pack(side="right")
        self._approve = ttk.Button(buttons, text="核准", command=on_approve, state="disabled")
        self._approve.pack(side="right", padx=(0, 8))
        reject.focus_set()
        self._window.after(int(APPROVE_DELAY_SECONDS * 1000), self._enable_approve)

    def _add_paths_panel(self, frame: ttk.Frame, rows: list[ApprovalRow]) -> None:
        """每一項的完整路徑，可以捲動。文字由程式放進去，人和代理人都改不了。"""
        holder = ttk.Frame(frame)
        holder.pack(side="bottom", fill="x", pady=(8, 0))
        self._paths = scrolled_text(holder, height=_PATHS_PANEL_LINES, text=all_paths_text(rows))

    def _add_table(self, frame: ttk.Frame, rows: list[ApprovalRow]) -> None:
        holder = ttk.Frame(frame)
        holder.pack(side="top", fill="both", expand=True)
        columns = tuple(key for key, _heading, _width in APPROVAL_COLUMNS)
        table = ttk.Treeview(holder, columns=columns, show="headings", height=12, selectmode="none")
        for column, heading, width in APPROVAL_COLUMNS:
            table.heading(column, text=heading)
            # 欄寬固定；格子放不下的路徑，在表格下面看完整的
            width_px = self._display.px(width)
            table.column(column, width=width_px, minwidth=width_px, stretch=False)
        for index, row in enumerate(rows):
            table.insert("", "end", iid=str(index), values=row_values(row))
        vertical = ttk.Scrollbar(holder, orient="vertical", command=table.yview)
        horizontal = ttk.Scrollbar(holder, orient="horizontal", command=table.xview)
        table.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        vertical.pack(side="right", fill="y")
        horizontal.pack(side="bottom", fill="x")
        table.pack(side="left", fill="both", expand=True)

    def _enable_approve(self) -> None:
        self._approve.configure(state="normal")

    def show_countdown(self, remaining: float) -> None:
        """更新剩餘時間。"""
        seconds = max(0, int(remaining))
        self._countdown.configure(text=f"{seconds // 60}:{seconds % 60:02d} 後自動拒絕")

    def close(self) -> None:
        """關掉視窗。"""
        self._window.destroy()


class OpenRequestWindow:
    """開放請求的視窗（ADR-0320）。能開放的讓人選權限、按核准；不能開放的只寫原因和「知道了」。

    兩種都等人按或時間到，Touka 才收得到回報。預設焦點在拒絕（或知道了），核准鍵延遲才能按。
    """

    def __init__(
        self,
        parent: tk.Tk,
        pending: PendingApproval,
        *,
        on_approve: Callable[[], None],
        on_reject: Callable[[], None],
        display: DisplayScale,
    ) -> None:
        request: OpenRequest = pending.plan
        self._writable = tk.BooleanVar(value=OPEN_DEFAULT_WRITABLE)
        self._window = tk.Toplevel(parent)
        title = OPEN_TITLE if request.openable else OPEN_NOT_OPENABLE_TITLE
        self._window.title(title)
        width, height = _OPEN_WINDOW_SIZE
        self._window.geometry(f"{display.px(width)}x{display.px(height)}")
        self._window.protocol("WM_DELETE_WINDOW", on_reject)
        self._window.attributes("-topmost", True)
        wrap = display.px(_OPEN_WRAP)

        frame = ttk.Frame(self._window, padding=display.px(_FRAME_PADDING))
        frame.pack(fill="both", expand=True)
        # 下面的先排，視窗縮小時按鈕才不會被擠掉
        buttons = ttk.Frame(frame)
        buttons.pack(side="bottom", fill="x")
        self._countdown = ttk.Label(frame, text="")
        self._countdown.pack(side="bottom", anchor="w", pady=(8, 4))
        self._approve: ttk.Button | None = None
        if request.openable:
            self._add_permission(frame, wrap)
            reject = ttk.Button(buttons, text="拒絕", command=on_reject)
            reject.pack(side="right")
            self._approve = ttk.Button(buttons, text="核准", command=on_approve, state="disabled")
            self._approve.pack(side="right", padx=(0, 8))
            self.default_button = reject
            self._window.after(int(APPROVE_DELAY_SECONDS * 1000), self._enable_approve)
        else:
            acknowledge = ttk.Button(buttons, text=OPEN_ACKNOWLEDGE, command=on_reject)
            acknowledge.pack(side="right")
            self.default_button = acknowledge

        ttk.Label(frame, text=title, font=display.font(12, "bold")).pack(anchor="w")
        if pending.requester:
            ttk.Label(frame, text=requester_text(pending.requester)).pack(anchor="w")
        if request.openable:
            ttk.Label(frame, text=OPEN_INTRO, wraplength=wrap).pack(anchor="w", pady=(4, 8))
            ttk.Label(frame, text=OPEN_PATH_LABEL).pack(anchor="w")
            shown = request.folder or request.path
        else:
            ttk.Label(
                frame,
                text=open_reason_text(request.reason, request.contains),
                foreground=WARNING_COLOR,
                wraplength=wrap,
            ).pack(anchor="w", pady=(4, 8))
            ttk.Label(frame, text=OPEN_SENT_PATH_LABEL).pack(anchor="w")
            shown = request.path
        self._add_path(frame, display_safe(shown))
        self.default_button.focus_set()

    def _add_path(self, frame: ttk.Frame, text: str) -> None:
        """完整路徑，可以捲動。文字由程式放進去，改不了。"""
        holder = ttk.Frame(frame)
        holder.pack(side="top", fill="x", pady=(4, 0))
        self.path_box = scrolled_text(holder, height=_OPEN_PATH_LINES, text=text)

    def _add_permission(self, frame: ttk.Frame, wrap: int) -> None:
        self._warning = ttk.Label(frame, text="", foreground=WARNING_COLOR, wraplength=wrap)
        self._warning.pack(side="bottom", anchor="w")
        row = ttk.Frame(frame)
        row.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Label(row, text="權限：").pack(side="left")
        for text, value in ((OPEN_READ_ONLY, False), (OPEN_WRITABLE, True)):
            ttk.Radiobutton(
                row, text=text, variable=self._writable, value=value, command=self._show_warning
            ).pack(side="left", padx=(0, 8))

    def _show_warning(self) -> None:
        self._warning.configure(text=OPEN_WRITABLE_WARNING if self.writable else "")

    @property
    def writable(self) -> bool:
        """人選的權限。"""
        return bool(self._writable.get())

    def _enable_approve(self) -> None:
        if self._approve is not None:
            self._approve.configure(state="normal")

    def show_countdown(self, remaining: float) -> None:
        """更新剩餘時間。"""
        seconds = max(0, int(remaining))
        self._countdown.configure(text=f"{seconds // 60}:{seconds % 60:02d} 後自動拒絕")

    def close(self) -> None:
        """關掉視窗。"""
        self._window.destroy()


class NameWindow:
    """新建空資料夾時輸入名稱（ADR-0353 PR 3b）。"""

    def __init__(
        self, parent: tk.Tk, *, on_done: Callable[[str | None], None], display: DisplayScale
    ) -> None:
        self._on_done = on_done
        self._window = tk.Toplevel(parent)
        self._window.title(EXEC_NAME_TITLE)
        self._window.protocol("WM_DELETE_WINDOW", lambda: self._finish(None))
        frame = ttk.Frame(self._window, padding=display.px(_FRAME_PADDING))
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=EXEC_NAME_LABEL).pack(anchor="w")
        self._entered = tk.StringVar()
        entry = ttk.Entry(frame, textvariable=self._entered, width=40)
        entry.pack(fill="x", pady=8)
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="取消", command=lambda: self._finish(None)).pack(side="right")
        ttk.Button(buttons, text="建立", command=lambda: self._finish(self._entered.get())).pack(
            side="right", padx=(0, 8)
        )
        entry.focus_set()

    def _finish(self, name: str | None) -> None:
        self._window.destroy()
        self._on_done(name)


class MainWindow:
    """資料夾名單、狀態、最近批次。"""

    def __init__(
        self,
        root: tk.Tk,
        *,
        service: HelperService,
        gate: ApprovalGate,
        grants: GrantBook,
        cages: CageKeeper,
        operations: Operations,
        settings: Settings,
        settings_file: Path,
        display: DisplayScale,
        switches: ModeSwitches,
        show_requested: Callable[[], bool],
        show_ready: bool,
        tracker: AttentionTracker,
        make_tray: Callable[[tk.Tk, Callable[[], None], Callable[[], None]], TrayView],
        lease: LeaseBook,
        version_book: VersionBook,
        folder_watch: FolderWatch,
        watch: CageWatch,
        drives: DriveWatch,
        updates: UpdateDesk | None = None,
        pathext: tuple[str, ...] = (),
        own_python: Path | None = None,
    ) -> None:
        self._root = root
        self._lease = lease
        self._folder_watch = folder_watch
        self._watch = watch
        self._pathext = pathext
        self._own_python = own_python
        # 最後一次放的；收拾完了 ``over``
        self._starter: Starter | None = None
        self._left_behind: list[str] = []
        self._scan_window: ExecScanWindow | None = None
        # 最後一次開放的視窗：關掉了也留著，問得到它還有什麼沒說（ADR-0398）
        self._last_opening: ExecScanWindow | None = None
        # 曾經可以跑程式的紀錄讀不讀得懂；讀不懂只在變成讀不懂時說一次，不蓋掉別的訊息
        self._exec_records_ok = True
        self._display = display
        self._service = service
        self._gate = gate
        self._grants = grants
        self._cages = cages
        # 要重新開放的、沒整理到的：各說一次
        self._cages_said: set[str] = set()
        self._operations = operations
        self._settings = settings
        self._settings_file = settings_file
        self._switches = switches
        self._show_requested = show_requested
        self._show_ready = show_ready
        self._tracker = tracker
        self._approval: ApprovalWindow | OpenRequestWindow | ReadFirstWindow | None = None
        # 視窗畫的是哪一件。編號相同也可能是另一件：留著舊視窗的話，它已經可以按了
        self._shown: PendingApproval | None = None
        self._pause_shown = False
        self._last_batches = 0.0
        self._last_hint = 0.0
        self._closing = False
        # 按了「結束小幫手」，還在問或正在處理：這時候不開租約（ADR-0398）
        self._quit_box = False
        # 「紀錄讀不懂」要掃全部紀錄，跟著常駐提示一起算，不每一輪算
        self._records_readable = True
        self._attention: frozenset[str] = frozenset()
        self._dialogs = NativeDialogs()
        # Windows 通知的來源顯示的是這個標題；在建立系統匣之前設好
        root.title(TRAY_TITLE)
        # 系統匣（ADR-0338）：建不起來時整個不做事，× 與叫出主視窗的規則照舊只看命名事件
        self._tray = make_tray(root, self._show_window, self._popup_tray_menu)
        self._tray_ready = self._tray.create(
            lambda data: tk.PhotoImage(master=root, data=data),
            tray_tooltip(service.state, frozenset()),
        )
        self._tray_menu = self._build_tray_menu(root)

        root.protocol("WM_DELETE_WINDOW", self._close_button)
        width, height = _MAIN_WINDOW_SIZE
        room = root.winfo_screenheight() - display.px(_SCREEN_MARGIN)
        root.geometry(f"{display.px(width)}x{min(display.px(height), room)}")
        frame = ttk.Frame(root, padding=display.px(_FRAME_PADDING))
        frame.pack(fill="both", expand=True)
        self._build_status(frame)
        self._build_mode(frame)
        # Touka 資料夾開放給別人時才出現（ADR-0353 PR 4a）
        self._folder_panel = FolderPanel(
            frame, root=root, display=display, watch=folder_watch, say=self._say, wrap=_MAIN_WRAP
        )
        # 租約區（ADR-0353 PR 3c-2）：開租約的確認框只有系統匣叫得到
        self._lease_panel = LeasePanel(
            frame,
            root=root,
            display=display,
            lease=lease,
            dialogs=self._dialogs,
            say=self._say,
            folders=self._folders_that_run_programs,
            variables=_variable_names,
            stop=service.stop_programs,
            programs=lambda: programs_text(service.not_stopped()),
            look_now=self._look_before_a_lease,
            wrap=_MAIN_WRAP,
        )
        # Touka 送來的「開放資料夾」視窗順便開的（ADR-0398）
        self._lease_offers = LeaseOffers(
            lease=lease,
            folders=self._folders_that_run_programs,
            variables=_variable_names,
            look_now=self._look_before_a_lease,
            quitting=lambda: self._quit_box or self._closing,
        )
        self._watch_panel = WatchPanel(
            root, watch=watch, drives=drives, display=display, dialogs=self._dialogs
        )
        # 靈魂正在跑的程式，沒有的時候不見（ADR-0353 PR 4d）
        self._programs_panel = ProgramsPanel(
            frame,
            display=display,
            programs=service.running_programs,
            stop=service.stop_program,
            clock=time.monotonic,
            wrap=_MAIN_WRAP,
        )
        # 現在是哪一版、換回上一版、更新（ADR-0358）
        versions_row = RollbackPanel(
            frame,
            root=root,
            display=display,
            book=version_book,
            dialogs=self._dialogs,
            say=self._say,
            wrap=_MAIN_WRAP,
        )
        if updates is not None:
            UpdatePanel(
                frame,
                root=root,
                display=display,
                desk=updates,
                dialogs=self._dialogs,
                say=self._say,
                notify=self._notify,
                show_versions=versions_row.show,
                wrap=_MAIN_WRAP,
            )
        self._build_footer(frame)
        self._build_grants(frame)
        self._build_batches(frame)
        self._refresh_grants()
        self._refresh_batches()
        self._refresh_mode_hint()
        if grants.load_problem is not None:
            self._say(refusal_text(grants.load_problem))
        elif grants.interrupted:
            self._say(EXEC_INTERRUPTED)
        root.after(0, self._tick)

    # --- 版面 ---

    def _build_status(self, frame: ttk.Frame) -> None:
        # 冒充者造成的狀態說明很長，又是唯一的對策（ADR-0353）：要換行，不能被切掉
        self._status = ttk.Label(
            frame,
            text="",
            font=self._display.font(11, "bold"),
            wraplength=self._display.px(_MAIN_WRAP),
        )
        self._status.pack(anchor="w")
        pairing = ttk.Frame(frame)
        pairing.pack(fill="x", pady=(6, 2))
        ttk.Label(pairing, text="配對碼").pack(side="left")
        self._code = tk.StringVar()
        ttk.Entry(pairing, textvariable=self._code, show="•", width=34).pack(side="left", padx=4)
        ttk.Label(pairing, text="連接埠").pack(side="left", padx=(8, 0))
        self._port = tk.StringVar(value=str(self._settings.port))
        ttk.Entry(pairing, textvariable=self._port, width=7).pack(side="left", padx=4)
        ttk.Button(pairing, text="儲存", command=self._save_pairing).pack(side="left")
        self._quit_button = ttk.Button(pairing, text=QUIT_LABEL, command=self._close)
        self._quit_button.pack(side="right")
        self._stop = ttk.Button(
            pairing, text="停止目前這批", command=self._service.stop_running, state="disabled"
        )
        self._stop.pack(side="right", padx=4)
        ttk.Label(frame, text=PAIRING_REMINDER, wraplength=self._display.px(_MAIN_WRAP)).pack(
            anchor="w", pady=(0, 6)
        )
        self._close_hint = ttk.Label(
            frame,
            text=close_hint_text(show_ready=self._show_ready, tray_ready=self._tray_ready),
            wraplength=self._display.px(_MAIN_WRAP),
        )
        self._close_hint.pack(anchor="w", pady=(0, 6))

    def _build_mode(self, frame: ttk.Frame) -> None:
        row = ttk.Frame(frame)
        row.pack(fill="x", pady=(0, 6))
        self._following = tk.BooleanVar(value=self._switches.following())
        ttk.Checkbutton(
            row,
            text=_FOLLOWING_LABEL,
            variable=self._following,
            command=self._toggle_following,
        ).pack(side="left")
        ttk.Button(row, text=_RESET_TITLE, command=self._reset_hourly).pack(side="right")
        self._mode_hint = ttk.Label(
            frame,
            text="",
            foreground=WARNING_COLOR,
            wraplength=self._display.px(_MAIN_WRAP),
        )
        self._mode_hint.pack(anchor="w", pady=(0, 6))
        # 開放請求停收時才出現（ADR-0320）；「現在恢復」只有人在這台電腦上按得到
        self._pause_row = ttk.Frame(frame)
        self._pause_row.pack(fill="x", pady=(0, 6))
        self._pause_label = ttk.Label(
            self._pause_row,
            text="",
            foreground=WARNING_COLOR,
            wraplength=self._display.px(_MAIN_WRAP - 120),
        )
        self._pause_label.pack(side="left")
        self._resume = ttk.Button(self._pause_row, text=_RESUME_OPEN, command=self._resume_open)

    def _build_grants(self, frame: ttk.Frame) -> None:
        ttk.Label(frame, text="開放給 Touka 的資料夾").pack(anchor="w")
        columns = ("name", "path", "access", "state")
        self._grant_table = ttk.Treeview(frame, columns=columns, show="headings", height=2)
        for column, heading, width in zip(
            columns, ("名稱", "位置", "權限", "狀態"), (130, 360, 150, 90), strict=True
        ):
            self._grant_table.heading(column, text=heading)
            self._grant_table.column(
                column, width=self._display.px(width), stretch=column == "path"
            )
        self._grant_table.pack(fill="both", expand=True)
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(4, 10))
        ttk.Button(buttons, text="開放（只能看）", command=lambda: self._add(writable=False)).pack(
            side="left"
        )
        ttk.Button(buttons, text="開放（可以改）", command=lambda: self._add(writable=True)).pack(
            side="left", padx=4
        )
        ttk.Button(buttons, text="切換權限", command=self._toggle).pack(side="left", padx=4)
        ttk.Button(buttons, text="拿掉", command=self._remove).pack(side="left", padx=4)
        # 可以跑程式的資料夾只能在這裡開放（ADR-0353 PR 3b）
        running = ttk.Frame(frame)
        running.pack(fill="x", pady=(0, 10))
        for text, command in (
            ("開放成可以跑程式", self._add_exec),
            ("改成可以跑程式", self._make_exec),
            ("新建空資料夾並開放成可以跑程式", self._new_exec_folder),
            (WATCH_LABEL, self._show_findings),
            ("重設紀錄", self._reset_exec_records),
        ):
            ttk.Button(running, text=text, command=command).pack(side="left", padx=(0, 4))

    def _build_batches(self, frame: ttk.Frame) -> None:
        ttk.Label(frame, text="最近批次").pack(anchor="w")
        columns = ("reason", "done", "undoable")
        self._batch_table = ttk.Treeview(frame, columns=columns, show="headings", height=2)
        for column, heading, width in zip(
            columns, ("說明", "完成", "可復原"), (520, 80, 80), strict=True
        ):
            self._batch_table.heading(column, text=heading)
            self._batch_table.column(
                column, width=self._display.px(width), stretch=column == "reason"
            )
        self._batch_table.pack(fill="both", expand=True)

    def _build_footer(self, frame: ttk.Frame) -> None:
        # 訊息列與按鈕在兩個表格之前從底部放：狀態列變成好幾行、租約區展開時，被擠小的是表格，
        # 不是存配對碼或開租約的結果（pack 空間不夠時先擠最後放的；ADR-0353）
        self._notice = ttk.Label(frame, text="", wraplength=self._display.px(_MAIN_WRAP))
        self._notice.pack(side="bottom", anchor="w")
        buttons = ttk.Frame(frame)
        buttons.pack(side="bottom", fill="x", pady=(4, 4))
        ttk.Button(buttons, text="復原這批的搬移", command=self._undo).pack(side="left")

    # --- 動作 ---

    def _say(self, text: str) -> None:
        self._notice.configure(text=text)

    def _notify(self, text: str) -> None:
        self._tray.notify(TRAY_TITLE, text)

    def _tell_anywhere(self, text: str) -> None:
        """寫在主視窗，也通知：主視窗多半收在系統匣。"""
        self._say(text)
        self._notify(text)

    def _save_pairing(self) -> None:
        code = self._code.get().strip()
        # 配對碼是「權杖.鑰匙」；只改連接埠時權杖和鑰匙都不動
        if code:
            token, key = split_pairing_code(code)
            if key is None:
                # 沒有鑰匙就確認不了對方是不是 Touka（協議第 5 版），不收
                self._say(refusal_text("needs_new_pairing"))
                return
        else:
            token, key = self._settings.token, self._switches.decision_key()
        try:
            port = check_port(int(self._port.get()) if self._port.get().isdecimal() else 0)
            client = _client_for(port, token, key)
        except Refused as exc:
            self._say(refusal_text(exc.code))
            return
        old_key = self._switches.decision_key()
        if code and not self._replace_key(key):
            return
        settings = Settings(port=port, token=token, touka_folder=self._settings.touka_folder)
        try:
            save_settings(self._settings_file, settings)
        except OSError:
            if code:
                self._restore_key(old_key)
            self._say("設定存不進去，這次沒有變更。")
            return
        self._settings = settings
        self._service.replace_client(client, needs_new_pairing=token is not None and key is None)
        self._code.set("")
        self._say(pairing_saved_text(has_key=True) if code else "已儲存。")
        self._refresh_mode_hint()

    def _replace_key(self, key: bytes | None) -> bool:
        """先存鑰匙：存不進去就不換權杖，不會變成新權杖配舊鑰匙。"""
        try:
            self._switches.set_key(key)
        except OSError:
            self._say(_KEY_NOT_SAVED)
            return False
        return True

    def _restore_key(self, key: bytes | None) -> None:
        """權杖存不進去時把鑰匙換回原本的；再失敗就只能等人重新貼配對碼。"""
        try:
            self._switches.set_key(key)
        except OSError:
            logger.warning("restoring the previous pairing key failed")

    def _toggle_following(self) -> None:
        enabled = self._following.get()
        try:
            self._switches.set_following(enabled=enabled)
        except OSError:
            self._following.set(False)
            self._say("開關存不進去，先當作關掉：每份清單和每個指令都在這裡按。")
            return
        self._say(
            "已打開：Touka 核准過、又在底線以內的清單不用再按，靈魂的指令也不用再按。"
            if enabled
            else "已關掉：每份清單、每個指令都在這裡按。"
        )

    def _reset_hourly(self) -> None:
        with self._dialogs.showing():
            if not messagebox.askokcancel(_RESET_TITLE, _RESET_TEXT, parent=self._root):
                return
        try:
            self._switches.reset_now(self._operations.wall_time())
        except OSError:
            self._say("重新計算沒有存進去，總量照舊。")
            return
        self._say("已重新計算，最近一小時的總量從現在算起。")

    def _add(self, *, writable: bool) -> None:
        with self._dialogs.showing():
            chosen = filedialog.askdirectory(title="選要開放的資料夾")
        if not chosen:
            return
        try:
            grant = self._grants.add(chosen, writable=writable)
        except Refused as exc:
            if exc.code == "needs_scan":
                self._scan_then(chosen, executable=False, writable=writable)
            else:
                self._say(refusal_text(exc.code))
            return
        except OSError:
            self._say("這個資料夾讀不到，或名單存不進去，沒有開放。")
            return
        self._refresh_grants()
        if self._grants.needs_onedrive_hint(grant):
            self._say(f"這是 OneDrive 的資料夾，裡面還沒下載的雲端檔案都不能使用。{PICTURES_SEEN}")
        else:
            self._say(opened_text(grant))

    def _selected(self, table: ttk.Treeview) -> str | None:
        selection = table.selection()
        return selection[0] if selection else None

    def _toggle(self) -> None:
        name = self._selected(self._grant_table)
        if name is None:
            return
        grant = next((g for g in self._grants.grants() if g.name == name), None)
        if grant is not None and grant.executable:
            self._ask_to_remove(name, "可以跑程式的資料夾只能拿掉，不能直接改權限。")
        elif grant is not None:
            self._change_grants(
                lambda: self._grants.set_writable(name, writable=not grant.writable)
            )

    def _remove(self) -> None:
        name = self._selected(self._grant_table)
        if name is not None and name.startswith(_RECORD_ROW):
            self._forget_exec_record(name.removeprefix(_RECORD_ROW))
        elif name is not None and name.startswith(_CAGE_ROW):
            self._dismiss_left(name.removeprefix(_CAGE_ROW))
        elif any(grant.name == name and grant.executable for grant in self._grants.grants()):
            self._ask_to_remove(name, "")
        elif name is not None:
            self._change_grants(lambda: self._grants.remove(name))

    def _ask_to_remove(self, name: str, why: str) -> None:
        closed = any(g.name == name and not g.network for g in self._grants.grants())
        with self._dialogs.showing():
            text = why + _REMOVE_STOPS.format(name, _REMOVE_REOPENS_ONLINE if closed else "")
            ok = messagebox.askyesno(TRAY_TITLE, text, default="no")
        if ok:
            self._change_grants(lambda: self._grants.remove(name))

    def _change_grants(self, change: Callable[[], None]) -> None:
        try:
            change()
        except Refused as exc:
            # 停用了但名單存不進去時，畫面上也要馬上不見
            self._say(refusal_text(exc.code))
        except (OSError, RecordsUnreadable):
            self._say("名單存不進去，這次沒有變更。")
            return
        self._refresh_grants()

    # --- 可以跑程式的資料夾（ADR-0353 PR 3b）---

    def _add_exec(self) -> None:
        with self._dialogs.showing():
            chosen = filedialog.askdirectory(title="選要開放成可以跑程式的資料夾")
        if chosen:
            self._check_then_scan(chosen)

    def _make_exec(self) -> None:
        name = self._selected(self._grant_table)
        grant = next((g for g in self._grants.grants() if g.name == name), None)
        if grant is not None and grant.executable and self._grants.is_usable(grant):
            self._say(refusal_text("already_executable"))
        elif grant is not None:
            # 停用了、還在整理、沒連上 Touka……都由開放前的檢查說是為什麼
            self._check_then_scan(grant.path)

    def _show_findings(self) -> None:
        name = self._selected(self._grant_table)
        path = next((grant.path for grant in self._grants.grants() if grant.name == name), "")
        if not self._watch_panel.show(path):
            self._say(WATCH_NOTHING)

    def _check_then_scan(self, path: str) -> None:
        """位置、紀錄、掛載不行的，走訪之前就說，不白等。"""
        if not self._ready_to_open():
            return
        try:
            checked = self._grants.check_can_add_executable(path)
        except Refused as exc:
            self._say(scan_refused_text(exc.code, exc.detail))
            return
        except OSError:
            self._say("這個資料夾讀不到，沒有開放。")
            return
        self._scan_then(checked, executable=True, starter=self._ask_starter(checked))

    def _ask_starter(self, path: str) -> Starter | None:
        """要不要順便放一份 Python。"""
        why = self._why_no_python(path, reopening=self._grants.cage_at(path) is not None)
        if why == STARTER_THERE:
            self._say(why)
        if why or self._own_python is None:
            return None
        with self._dialogs.showing():
            ok = messagebox.askyesno(TRAY_TITLE, STARTER_ASK, parent=self._root)
        return Starter(self._own_python, self._cages.held) if ok else None

    def _why_no_python(self, path: str, *, reopening: bool) -> str:
        """為什麼不放 Python，可以放是空字串。已經有的不動；重新開放的裡面可能還有程式。"""
        there = Path(path, PYTHON_FOLDER)
        if self._own_python is None:
            return STARTER_NONE
        if reopening:
            return STARTER_REOPENED
        return STARTER_THERE if there.exists() or is_link(there) else ""

    def _ready_to_open(self) -> bool:
        """沒有別的資料夾正在檢查、開放或收拾；上一個只剩結果的視窗關掉。"""
        if self._scan_window is not None and self._scan_window.over:
            self._scan_window.close()
        if not self._service.opening_busy:
            return True
        if self._scan_window is not None:
            self._scan_window.lift()
        else:
            self._say(OPENING_BUSY)
        return False

    def _new_exec_folder(self) -> None:
        if not self._ready_to_open():
            return
        with self._dialogs.showing():
            parent = filedialog.askdirectory(title="選新資料夾要建在哪裡")
        if parent:
            NameWindow(
                self._root,
                on_done=lambda name: self._made_exec_folder(parent, name),
                display=self._display,
            )

    def _made_exec_folder(self, parent: str, name: str | None) -> None:
        # 先看位置有沒有空再建：不然留下空資料夾，同一個名稱又建不了
        if not name or not self._ready_to_open():
            return
        try:
            made = self._grants.create_exec_folder(parent, name.strip())
        except Refused as exc:
            self._say(scan_refused_text(exc.code, exc.detail))
            return
        except OSError:
            self._say("這個位置讀不到，沒有建立資料夾。")
            return
        starter = self._ask_starter(made)
        if self._service.opening_busy:
            self._say(NEW_FOLDER_WAITS.format(path=made))
            return
        self._scan_then(made, executable=True, starter=starter)

    def _scan_then(
        self,
        path: str,
        *,
        executable: bool,
        writable: bool = False,
        starter: Starter | None = None,
    ) -> None:
        """先走訪、人看過清單再開放，一次只做一個。``starter`` 在走訪之前放進去。"""
        if not self._ready_to_open():
            return
        if not self._service.claim_opening():
            # 剛好有 Touka 送來的設定排進來
            self._say(OPENING_BUSY)
            return
        opener = FolderOpener(self._cages, path, self._scan_options(), starter)
        # 視窗寫的和開出來的要一樣：之後名單變了，也不會比視窗寫的寬（ADR-0383）
        online = self._grants.opens_online(path)

        def look(**progress: Any) -> ScanResult:
            if executable:
                return opener.look(**progress)
            return self._grants.scan(path, **opener.options, **progress)

        def apply(scan: ScanResult, **progress: Any) -> Grant:
            if executable:
                return opener.make(scan, online=online, **progress)
            return add_plain(self._grants, path, scan, writable=writable)

        self._open_scan_window(
            ExecScanWindow,
            starter,
            lambda _opened: self._service.release_opening(),
            look=look,
            apply=apply,
            executable=executable,
            online=online,
        )

    def _scan_options(self) -> dict[str, Any]:
        return {"pathext": self._pathext, "special_acl": winapi.acl_is_special}

    def _open_scan_window(
        self,
        window: Callable[..., ExecScanWindow],
        starter: Starter | None,
        release: Callable[[bool], None],
        broken: str = "",
        **settings: Any,
    ) -> None:
        """打開檢查視窗。位置已經佔住了：之後不管怎麼結束，都收拾完 Python 才 ``release``。

        ``broken`` 是視窗畫不出來時說什麼。
        """
        self._starter = starter

        def over(opened: bool) -> None:
            self._opening_over(starter, release, opened)

        try:
            self._scan_window = self._last_opening = window(
                self._root,
                on_opened=self._opened,
                on_over=over,
                on_close=self._scan_closed,
                say=self._say,
                spawn=_spawn,
                where=self._cages.working_at,
                copying=lambda: starter is not None and starter.copying,
                display=self._display,
                **settings,
            )
        except Exception:
            logger.exception("could not show the window for opening a folder")
            self._tell_anywhere(broken or scan_refused_text("open_failed", ""))
            over(opened=False)

    def _opened(self, grant: Grant) -> None:
        self._refresh_grants()
        self._say(opened_text(grant))

    def _dismiss_left(self, name: str) -> None:
        """沒整理到的：看過就好，「曾經可以跑程式」的紀錄不動。"""
        cage = self._grants.cage(name)
        if cage is None or not cage.left_count:
            self._say(refusal_text("cage_busy"))
            return
        with self._dialogs.showing():
            ok = messagebox.askokcancel(EXEC_LEFT_TITLE, cage_left_text(cage), parent=self._root)
        if ok:
            self._grants.change_cage(name, left=(), left_count=0)
            self._refresh_grants()

    def _refresh_cages(self) -> None:
        """要收回的開始做、做不成的再試（ADR-0353 PR 4b）；該看的去看；要人知道的各說一次。"""
        self._cages.tick()
        while self._left_behind:
            if place := self._left_behind.pop():
                self._tell_anywhere(self._left_text(place))
        for text in self._watch_panel.tick(leased=self._lease.status() is not None):
            self._tell_anywhere(text)
            self._refresh_grants_status()
        for cage in self._grants.cages():
            if cage.left_count and cage.name not in self._cages_said:
                self._cages_said.add(cage.name)
                self._say(EXEC_LEFT_NOTICE)
        self._tell_left_folder()

    def _tell_left_folder(self) -> None:
        """剛建的資料夾沒開成、視窗又關了：下一輪才說，不會被「全部停止」那句蓋掉（ADR-0398）。"""
        last = self._last_opening
        # 正在結束的留給 _leave：主視窗馬上就不見了
        if last is not None and last.over and not self._closing and (text := last.unsaid()):
            self._tell_anywhere(text)

    def _scan_closed(self) -> None:
        self._scan_window = None

    def _opening_over(
        self, starter: Starter | None, release: Callable[[bool], None], opened: bool
    ) -> None:
        """背景的工作停了：拿掉沒開成的 Python，收完才放掉位置。留下什麼由下一輪說。"""

        def tidy(wait: float = -1) -> None:
            try:
                if starter is not None:
                    self._left_behind.append(starter.take_away(wait))
            finally:
                release(opened)

        if starter is None:
            tidy()
            return
        try:
            _spawn(tidy)
        except RuntimeError:
            tidy(_LEAVE_SECONDS)

    def _left_text(self, place: str) -> str:
        """開成了沒有看名單：視窗可能還沒來看背景的結果。停用的也在名單上，籠子在的才算。"""
        found = next((g for g in self._grants.grants() if is_same_or_inside(place, g.path)), None)
        if found is not None and found.executable and self._grants.cage_at(found.path) is None:
            found = None
        return starter_left_text(place, found)

    def _forget_exec_record(self, path: str) -> None:
        with self._dialogs.showing():
            ok = messagebox.askyesno(
                TRAY_TITLE,
                "要忘掉這個曾經可以跑程式的位置嗎？之後開放那裡不會再先檢查、也不會再提醒你。",
            )
        if ok:
            self._change_grants(lambda: self._grants.forget_exec_record(path))

    def _reset_exec_records(self) -> None:
        try:
            self._grants.exec_record_paths()
        except RecordsUnreadable:
            pass
        else:
            # 讀得懂就不用重設，也不先跳確認框
            self._say(refusal_text("records_readable"))
            return
        with self._dialogs.showing():
            ok = messagebox.askyesno(
                TRAY_TITLE,
                "要重設「曾經可以跑程式的位置」嗎？只會留下現在可以跑程式的資料夾，"
                "其他舊位置要你自己注意。",
            )
        if ok:
            self._change_grants(self._grants.reset_exec_records)

    def _undo(self) -> None:
        batch = self._selected(self._batch_table)
        if batch is None:
            return
        try:
            result = self._service.undo(batch)
        except Refused as exc:
            self._say(refusal_text(exc.code))
            return
        self._say(undo_result_text(result))
        self._refresh_batches()

    # --- 更新畫面 ---

    def _refresh_grants(self) -> None:
        paused = set(self._grants.paused_names())
        table = self._grant_table
        table.delete(*table.get_children())
        for grant in self._grants.grants():
            table.insert(
                "",
                "end",
                iid=grant.name,
                values=(
                    grant.name,
                    grant.path,
                    _access_text(grant),
                    self._grant_state(grant, paused=grant.name in paused),
                ),
            )
        for cage in self._grants.cages():
            state = cage_state_text(cage)
            if state is not None:
                table.insert(
                    "", "end", iid=_CAGE_ROW + cage.name, values=("", cage.path, "", state)
                )
        try:
            records = self._grants.exec_record_paths()
        except RecordsUnreadable:
            if self._exec_records_ok:
                self._say(refusal_text("records_unreadable"))
            self._exec_records_ok = False
            return
        self._exec_records_ok = True
        running = [g.path for g in self._grants.grants() if g.executable]
        for path in records:
            if any(same_path(path, open_path) for open_path in running):
                continue
            table.insert("", "end", iid=_RECORD_ROW + path, values=("", path, "", "曾經可以跑程式"))

    def _grant_state(self, grant: Grant, *, paused: bool) -> str:
        word = self._watch.word(grant.path)
        if word is not None or not paused:
            return WATCH_WORDS.get(word or "", "開放中")
        if not self._grants.needs_reopening(grant):
            return "暫停"
        if grant.path not in self._cages_said:
            self._cages_said.add(grant.path)
            self._say(exec_reopen_text(grant.name))
        return "要重新開放"

    def _refresh_batches(self) -> None:
        table = self._batch_table
        selected = self._selected(table)
        table.delete(*table.get_children())
        for batch in self._operations.recent_batches():
            table.insert(
                "",
                "end",
                iid=batch["batch"],
                values=(
                    clean_reason(str(batch["reason"])),
                    f"{batch['done']}/{batch['total']}",
                    batch["undoable"],
                ),
            )
        if selected is not None and table.exists(selected):
            table.selection_set(selected)

    # --- 系統匣（ADR-0338） ---

    def _build_tray_menu(self, root: tk.Tk) -> tk.Menu:
        menu = tk.Menu(root, tearoff=False)
        for label, steps in MENU:
            if not steps:
                menu.add_separator()
                continue
            # command 只接函式：給字串的話 Tk 會當腳本執行
            menu.add_command(label=label, command=lambda steps=steps: self._run_tray_steps(steps))
        return menu

    def _popup_tray_menu(self) -> None:
        x, y = self._root.winfo_pointerxy()
        try:
            self._tray_menu.tk_popup(x, y)
        finally:
            self._tray_menu.grab_release()

    def _run_tray_steps(self, steps: tuple[str, ...]) -> None:
        for step in steps:
            if step == STEP_SHOW:
                self._show_window()
            elif step == STEP_LEASE:
                # 等著關閉時不問：視窗隨時會收掉
                if not self._closing:
                    self._root.after_idle(self._lease_panel.ask_to_start)
            elif step == STEP_STOP_ALL:
                self._stop_all()
            elif step == STEP_QUIT:
                # 等主視窗先畫出來，確認框才不會藏在收起來的視窗後面
                self._root.after_idle(self._close)

    def _stop_all(self) -> None:
        """系統匣「全部停止並收回租約」：停下靈魂的程式與正在做的這批，收回租約。

        停程式排最前面：收回租約要寫檔，而且可能要等別人放掉名單的鎖。
        """
        self._service.stop_programs()
        self._lease.end_now(REASON_STOPPED)
        self._service.stop_running()
        also = OPENING_STOPPED_TOO if self._stop_opening() else ""
        problem = self._lease.write_problem()
        text = notice = LEASE_STOPPED_TEXT
        if problem is not None:
            text = lease_revoke_pending_text(problem, unreadable=self._lease.unreadable())
            notice = LEASE_REVOKE_PENDING_NOTICE
        self._say(text + also)
        self._notify(notice + also)

    def _stop_opening(self) -> bool:
        """正在開放的資料夾：還在檢查、等人再按的收掉，在設權限的叫它停。回傳有沒有。"""
        window = self._scan_window
        if window is None or window.over:
            return False
        window.close()
        return True

    def _look_before_a_lease(self) -> str | None:
        """開租約之前當場再看一次；有問題回原因。"""
        left = self._service.not_stopped()
        return self._folder_watch.look_now() or ("run_not_stopped" if left else None)

    def _look_with_the_folder(self) -> str | None:
        """資料夾開放好了、租約還沒開：在背景再看一次。出錯也不往外丟，資料夾已經開好了。"""
        try:
            left = self._service.not_stopped()
            return self._folder_watch.look_for_a_job() or ("run_not_stopped" if left else None)
        except Exception:
            logger.exception("could not look at the Touka folder before starting a lease")
            return "internal"

    def _folders_that_run_programs(self) -> list[tuple[str, bool, bool]]:
        """開租約的確認框要列的：每個可以跑程式的資料夾，現在能不能用，能不能上網。

        暫停的也要列：恢復之後租約照樣涵蓋它，而 Touka 回報的掛載位置就能讓它暫停。
        """
        _revision, entries = self._grants.snapshot()
        return [(g.path, usable, g.network) for g, usable in entries if g.executable]

    def _show_window(self) -> None:
        self._root.deiconify()
        self._root.lift()
        self._root.focus_force()

    def _close_button(self) -> None:
        """按 ×：收起來，小幫手繼續服務；叫不出來時只最小化。"""
        if close_button_action(show_ready=self._show_ready) == HIDE:
            self._root.withdraw()
        else:
            self._root.iconify()

    def _close(self) -> None:
        """「結束小幫手」：真的結束。"""
        if self._dialogs.active:
            # 確認框或選資料夾開著時又從系統匣按了「結束」：主視窗已經拉到前面，不再疊一個
            return
        if self._service.close_blocked():
            self._say(_CLOSE_BLOCKED_TEXT)
            return
        # 租約的結束紀錄還沒寫進去時先提醒：這時結束，重開可能讓租約回來
        self._lease.tick()
        problem = self._lease.write_problem()
        text = _CLOSE_CONFIRM_TEXT
        if problem is not None:
            text = f"{text}\n\n{lease_close_warning(problem)}"
        if any(cage.state == MAKING for cage in self._grants.cages()):
            text = f"{text}\n\n{EXEC_CLOSE_WARNING}"
        self._quit_box = True
        try:
            # 先問再 request_close：它會順手停掉執行中的批，按取消就不該停
            with self._dialogs.showing():
                confirmed = messagebox.askokcancel(_CLOSE_CONFIRM_TITLE, text, parent=self._root)
            if not confirmed:
                return
            decision = self._service.request_close()
            if decision == CLOSE_NOW:
                self._leave()
            elif decision == CLOSE_WAIT:
                self._closing = True
                # 確認框說現在結束就不會開放：等的這段時間不能照樣開好。正在設權限的第一下只叫停，
                # 視窗也收掉，留下什麼才會等到 _leave 說（ADR-0398）
                if self._stop_opening() and self._scan_window is not None:
                    self._scan_window.close()
                self._say("正在停下靈魂的程式，做完手上這項就會關閉。")
            else:
                self._say(_CLOSE_BLOCKED_TEXT)
        finally:
            self._quit_box = False

    def _leave(self) -> None:
        """真的結束。沒開成的 Python 先拿掉；背景停不下來的不一直等。"""
        if self._scan_window is not None:
            self._scan_window.stop()
        starter = self._starter
        if starter is not None and not starter.over:
            self._say(STARTER_LEAVING)
            self._root.update_idletasks()
            self._left_behind.append(starter.take_away(_LEAVE_SECONDS))
        # 先拿出來再跳框：框開著的時候主視窗照樣每一輪跑，會先把它說掉
        left, last = "", self._last_opening
        if last is not None:
            last.wait_stopped(_LAST_STEP_SECONDS)
            left = last.unsaid()
        if self._scan_window is not None:
            # 收掉，不蓋住下面的框；正在設權限的第一下只叫停
            self._scan_window.close()
        if self._scan_window is not None:
            self._scan_window.close()
        # 剛收完、還沒輪到說的也在這裡；同一個可能收了兩次
        said: set[str] = set()
        while self._left_behind:
            place = self._left_behind.pop()
            if place and place not in said:
                said.add(place)
                with self._dialogs.showing():
                    messagebox.showwarning(TRAY_TITLE, self._left_text(place), parent=self._root)
        if left:
            with self._dialogs.showing():
                messagebox.showwarning(TRAY_TITLE, left, parent=self._root)
        self._root.destroy()

    def _tick(self) -> None:
        self._service.window_alive()
        try:
            self._refresh()
        finally:
            decision = self._service.request_close() if self._closing else None
            if decision == CLOSE_NOW:
                self._leave()
            else:
                # 等著關閉的時候又來了一份清單：人要先決定，決定完不該自己關掉
                if decision == CLOSE_BLOCKED:
                    self._closing = False
                    self._say(_CLOSE_CANCELLED)
                self._root.after(_REFRESH_MS, self._tick)

    def _refresh(self) -> None:
        self._service.tick()
        # 叫出主視窗排在最前面：這一輪後面哪一段出錯，收著的主視窗也叫得出來
        self._place_window()
        self._status.configure(text=f"Touka：{connection_text(self._service.state)}")
        self._stop.configure(state="normal" if self._service.running else "disabled")
        self._sync_approval()
        self._refresh_runs()
        # 排在後面：只有一格，沒跑的指令另有系統通知，Touka 改了什麼只寫在這裡
        self._refresh_open_requests()
        notice = _NOTICE_TEXT.get(self._service.notice)
        if notice is not None:
            report = self._service.last_report
            self._say(f"{notice}（{report_text(report)}）" if report else notice)
            self._service.notice = ""
            self._refresh_batches()
        now = time.monotonic()
        if now - self._last_batches >= _BATCH_REFRESH_SECONDS:
            self._last_batches = now
            self._refresh_grants_status()
            self._refresh_batches()
        if now - self._last_hint >= _MODE_HINT_REFRESH_SECONDS:
            self._last_hint = now
            self._refresh_mode_hint()
        self._refresh_cages()
        self._folder_panel.tick(loud=self._folder_alert())
        self._refresh_lease()
        # 系統匣排最後：它出了什麼事都擋不到上面的叫出主視窗與核准視窗
        # 有檢查結果要看只讓圖示變樣子：通知另外發過了，也不把收著的主視窗叫出來
        reasons = self._attention | ({REASON_FINDINGS} if self._watch.wants_you() else set())
        self._tray.update(
            tray_tooltip(self._service.state, reasons, self._lease.status()), icon_kind(reasons)
        )

    def _folder_alert(self) -> bool:
        """Touka 資料夾的權限有問題，而且有可以跑程式的資料夾、或租約開著：要人處理。"""
        if self._folder_watch.verdict.code in (None, FOLDER_UNCHECKED):
            return False
        return self._lease.status() is not None or any(
            grant.executable for grant in self._grants.grants()
        )

    def _refresh_lease(self) -> None:
        """租約到期、時鐘、重試寫檔；租約事件各通知一次（ADR-0353 PR 3c-1）。"""
        self._lease.tick()
        for event in self._lease.take_events():
            text = lease_event_text(event.kind)
            if text is not None:
                self._say(text)
                self._notify(text)
        self._lease_panel.tick()
        self._programs_panel.tick()

    def _refresh_mode_hint(self) -> None:
        """配對碼是舊的、或有紀錄檔讀不懂時，常駐在主視窗。"""
        hints = [
            mode_status_text(
                paired=self._settings.token is not None,
                has_key=self._switches.decision_key() is not None,
            )
        ]
        history = self._operations.history(self._operations.wall_time())
        self._records_readable = history.readable
        if not history.readable:
            hints.append(unreadable_records_text(history.unreadable))
        self._mode_hint.configure(text="\n".join(hint for hint in hints if hint))

    def _place_window(self) -> None:
        """有人再開一次小幫手就叫出主視窗；收著時出現新狀況就最小化浮出，不搶焦點。"""
        reasons = attention_reasons(
            state=self._service.state,
            open_paused=self._service.open_paused_until is not None,
            asks_paused=self._service.asks_paused_until is not None,
            records_readable=self._records_readable,
            folder_problem=self._folder_alert(),
        )
        self._attention = reasons
        # 每一輪都要問：主視窗開著時出現的狀況也算提醒過
        attention = self._tracker.check(reasons)
        action = window_action(
            show_requested=self._show_requested(),
            attention=attention,
            withdrawn=self._root.state() == "withdrawn",
        )
        if action == SHOW:
            self._show_window()
        elif action == SURFACE:
            self._root.iconify()
            # 浮出之後才通知：勿擾模式可能把通知藏起來，浮出是保底
            self._tray.notify(TRAY_TITLE, tray_notice(reasons))

    def _refresh_grants_status(self) -> None:
        selected = self._selected(self._grant_table)
        self._refresh_grants()
        if selected is not None and self._grant_table.exists(selected):
            self._grant_table.selection_set(selected)

    def _refresh_open_requests(self) -> None:
        """開放請求核准後的結果與停收提示（ADR-0320）。不顯示 Touka 送來的路徑。"""
        outcome = self._service.open_outcome
        if outcome is not None:
            self._service.open_outcome = None
            # 重畫時可能也有話說（要重新開放）；只有一格，留著的要是剛發生的這一句
            self._refresh_grants_status()
            self._say(open_outcome_text(*outcome))
        waits = (
            (self._service.open_paused_until, open_paused_text),
            (self._service.asks_paused_until, asks_paused_text),
        )
        now = time.monotonic()
        text = "\n".join(words(until - now) for until, words in waits if until is not None)
        paused = bool(text)
        if paused:
            self._pause_label.configure(text=text)
        if paused != self._pause_shown:
            self._pause_shown = paused
            if paused:
                self._resume.pack(side="right")
            else:
                self._pause_label.configure(text="")
                self._resume.pack_forget()

    def _resume_open(self) -> None:
        self._service.resume_requests()
        self._refresh_open_requests()

    def _refresh_runs(self) -> None:
        """要人按的指令後來怎麼了：按下之後開始沒有，或視窗為什麼自己關掉（ADR-0353 PR 4d）。"""
        while self._service.run_notices:
            kind, folder = self._service.run_notices.pop(0)
            text = run_notice_text(kind, folder)
            self._say(text)
            # 沒有跑的另外通知：人按完多半就去看別的了
            if kind not in (RUN_ASKING, RUN_STARTED):
                self._notify(text)

    def _sync_approval(self) -> None:
        pending = self._gate.current
        if self._approval is not None and pending is not self._shown:
            self._approval.close()
            self._approval = None
        if pending is None:
            return
        kind = approval_window_kind(pending.plan)
        if kind is None:
            return
        if self._approval is None:
            self._shown = pending
            if kind == WINDOW_OPEN:
                self._approval = OpenRequestWindow(
                    self._root,
                    pending,
                    on_approve=lambda: self._approve_open(pending),
                    on_reject=lambda: self._service.reject(pending.job_id),
                    display=self._display,
                )
            elif kind == WINDOW_WORKSPACE:
                status, following = self._lease.status(), self._switches.following()
                offer, lease_note = self._lease_offers.offer_with_folder(
                    pending.plan, status, following=following
                )
                self._approval = WorkspaceWindow(
                    self._root,
                    pending,
                    lease=status,
                    lease_unknown=self._lease.unreadable(),
                    following=following,
                    offer=offer,
                    lease_note=lease_note,
                    on_approve=lambda: self._approve_workspace(pending, offer),
                    on_reject=lambda: self._service.reject(pending.job_id),
                    display=self._display,
                )
            elif kind == WINDOW_RUN:
                self._approval = RunRequestWindow(
                    self._root,
                    pending,
                    on_approve=lambda: self._approve_run(pending),
                    on_reject=lambda: self._service.reject(pending.job_id),
                    display=self._display,
                )
            else:
                self._approval = ApprovalWindow(
                    self._root,
                    pending,
                    on_approve=lambda: self._approve(pending),
                    on_reject=lambda: self._service.reject(pending.job_id),
                    display=self._display,
                )
        self._approval.show_countdown(pending.deadline - time.monotonic())

    def _approve(self, pending: PendingApproval) -> None:
        try:
            self._service.approve(pending.job_id, pending.plan.digest)
        except Refused as exc:
            self._say(refusal_text(exc.code))

    def _approve_run(self, pending: PendingApproval) -> None:
        try:
            self._service.approve_run(pending.job_id, pending.plan.digest)
        except Refused as exc:
            text = refusal_text(exc.code)
            self._say(text)
            if isinstance(self._approval, RunRequestWindow):
                self._approval.tell(text)

    def _approve_workspace(self, pending: PendingApproval, offer: LeaseOffer | None) -> None:
        """人按了同意：接著檢查、套用。結果只寫在小幫手這邊（ADR-0384）。

        ``offer`` 是那個視窗上寫著的租約（ADR-0398），資料夾開放好才開始。
        """
        try:
            request = self._service.approve_workspace(pending.job_id, pending.plan.digest)
        except Refused as exc:
            text = refusal_text(exc.code)
            self._say(text)
            if isinstance(self._approval, WorkspaceWindow):
                self._approval.tell(text)
            return
        offer = self._lease_offers.offer_agreed(offer)
        note, starter = "", None
        broken = workspace_refused_text(request, "open_failed")
        try:
            if self._scan_window is not None:
                # 上一個的結果留到這時候才關
                self._scan_window.close()
            if request.python:
                note = self._why_no_python(request.folder, reopening=request.reopens)
                if not note and self._own_python is not None:
                    starter = Starter(self._own_python, self._cages.held)
        except Exception:
            logger.exception("could not get ready to open a folder")
            self._tell_anywhere(broken)
            self._service.opening_over(opened=False)
            return
        self._open_scan_window(
            WorkspaceScanWindow,
            starter,
            lambda opened: self._service.opening_over(opened=opened),
            broken,
            request=request,
            grants=self._grants,
            opener=FolderOpener(self._cages, request.folder, self._scan_options(), starter),
            note=note,
            offer=offer,
            lease_offers=self._lease_offers,
            told_lease=self._service.lease_came_to,
            look_for_lease=self._look_with_the_folder,
            notify=self._notify,
        )

    def _approve_open(self, pending: PendingApproval) -> None:
        window = self._approval
        if not isinstance(window, OpenRequestWindow):
            return
        try:
            self._service.approve_open(
                pending.job_id, pending.plan.digest, writable=window.writable
            )
        except Refused as exc:
            self._say(refusal_text(exc.code))


def _setup_logging(helper_dir: Path) -> None:
    helper_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        helper_dir / "helper.log", maxBytes=_LOG_BYTES, backupCount=1, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logger = logging.getLogger("touka_local")
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)


def _log_window_error(*details: Any) -> None:
    logger.error("a window callback failed", exc_info=details)


def _client_for(port: int, token: str | None, key: bytes | None) -> ToukaClient | None:
    """有權杖也有鑰匙才建立連線；沒有鑰匙確認不了對方是不是 Touka。"""
    if token is None or key is None:
        return None
    return ToukaClient(port=port, token=token, key=key, helper_version=__version__)


def _make_client(settings: Settings, key: bytes | None) -> ToukaClient | None:
    try:
        return _client_for(settings.port, settings.token, key)
    except Refused:
        return None


def _show_requests(show_event: int | None) -> Callable[[], bool]:
    """主視窗每一輪問一次：有沒有人再開了一次小幫手。"""
    return lambda: winapi.consume_show_event(show_event)


def _make_tray(root: tk.Tk, on_left: Callable[[], None], on_right: Callable[[], None]) -> Tray:
    """右下角的系統匣圖示（ADR-0338）；只接 Tcl 錯誤，程式寫錯照樣看得到。"""
    return Tray(root, (tk.TclError,), on_left=on_left, on_right=on_right)


def _prepare_main_window(root: tk.Tk, *, background: bool, paired: bool, show_ready: bool) -> None:
    """主視窗建好就馬上決定要不要收起來，在排版之前，才不會閃一下。"""
    if not show_ready:
        # 失效不沉默：之後才查得到為什麼主視窗一直顯示、× 只縮到工作列
        logger.warning("the show event is unavailable; the main window stays visible")
    if not visible_at_start(background=background, paired=paired, show_ready=show_ready):
        root.withdraw()


def _make_update_desk(helper_dir: Path, book: VersionBook) -> UpdateDesk:
    """一鍵更新（ADR-0358）；不是從版本資料夾跑起來的就不提供。"""
    return UpdateDesk(
        book=book,
        choices=UpdateChoices(helper_dir, time.time),
        helper_dir=helper_dir,
        python_dir=Path(sys.base_prefix),
        spawn=_spawn,
        clock=time.monotonic,
    )


def _make_folder_watch(
    env: Environment, fs: RealFs, grants: GrantBook, until: RunCell
) -> FolderWatch:
    """Touka 資料夾的權限檢查（ADR-0353 PR 4a）。讀不到自己是誰時，那一次算檢查不了。"""

    def look(mounts: tuple[str, ...] | None) -> Verdict:
        return FolderCheck(
            touka_folder=env.touka_folder,
            fs=fs,
            drive_type=winapi.drive_type,
            keeps_permissions=winapi.keeps_permissions,
            access=lambda path: Access(*winapi.file_access(path)),
            user=winapi.current_user_sid(),
            user_profile=env.user_profile,
            system_folders=(
                env.windows_dir,
                *env.program_files,
                env.program_data,
                env.app_data,
                env.local_app_data,
                join(*parts_of(env.user_profile)[:-1], "Public"),
            ),
        ).look(mounts)

    return FolderWatch(
        look=look, mounts=grants.mount_roots, clock=time.monotonic, spawn=_spawn, until=until
    )


# 可以跑程式的資料夾的紀錄與基準（ADR-0353 PR 3b）
EXEC_RECORDS_FOLDER: Final = "exec"


def exec_location_sources(
    env: Environment, fs: RealFs, environ: Mapping[str, str]
) -> LocationSources:
    """可以跑程式的位置規則要讀的東西（真的 Windows）。環境變數只讀、只用來多擋。"""
    profile = env.user_profile

    def is_reparse(path: str) -> bool:
        info = fs.lstat(path)
        return info is not None and info.is_reparse

    return LocationSources(
        user_profile=profile,
        known_folder=winapi.known_folder_path,
        registry_values=winapi.registry_environment,
        environment=lambda: dict(environ),
        expand=winapi.expand_environment,
        resolve=winapi.real_location,
        profile_children=lambda: fs.children(profile),
        is_reparse=is_reparse,
        keeps_permissions=winapi.keeps_permissions,
    )


def _make_runs(
    helper_dir: Path,
    grants: GrantBook,
    records: CageRuns,
    until: RunUntil,
    environ: Mapping[str, str],
    user: str,
    cage_api: CageApi,
) -> Runs:
    """靈魂的程式：開始、停止、收乾淨（ADR-0353 PR 4c-2）。"""
    api, sweeper = WindowsLaunchApi(), WindowsSweepApi()
    desks = Desks(api, records, user)
    patch = SharedFolder(
        cage_api, helper_dir / "cage-python", user, {"sitecustomize.py": PYTHON_PATCH.encode()}
    )
    tools = RunTools(
        api=api,
        launcher=Launcher(
            api,
            desks=desks,
            trace=sweeper.trace,
            environ=environ,
            local_app_data=environ["LOCALAPPDATA"],
            patch=patch.ready,
        ),
        desks=desks,
        sweep=lambda cages, members: sweep(sweeper, cages, members),
        records=records,
        log=RunLog(helper_dir / RUNS_FOLDER, wall=time.time),
        until=until,
        cages=lambda: [cage.name for cage in grants.cages()],
        usable=lambda folder: any(
            grant.path == folder and grants.is_usable(grant) for grant in grants.grants()
        ),
        place=lambda path: place_to_run(cage_api, path),
    )
    return Runs(tools, clock=time.monotonic, spawn=_spawn)


def main() -> int:
    """啟動小幫手。開機啟動檔帶 ``--background``：已經配對時不顯示主視窗。"""
    background = wants_background(sys.argv[1:])
    if not winapi.acquire_single_instance():
        if second_instance(background=background, signal=winapi.signal_show_event) == ALREADY_OPEN:
            messagebox.showinfo(TRAY_TITLE, "小幫手已經開著了。")
            return 1
        return 0
    show_event = winapi.create_show_event()
    environ = os.environ  # noqa: ENV_SSOT_VIOLATION
    settings_file = Path(environ["LOCALAPPDATA"]) / HELPER_FOLDER_NAME / "settings.json"
    try:
        settings = load_settings(settings_file)
        environment = load_environment(environ, settings.touka_folder)
        switches = ModeSwitches(Path(environment.helper_dir))
    except OSError as exc:
        # 照舊開下去的話，租約會以「配對換了」結束
        file = Path(exc.filename or settings_file).name
        messagebox.showerror(TRAY_TITLE, _FILES_IN_USE.format(file))
        return 1
    except Refused:
        messagebox.showerror(TRAY_TITLE, "小幫手的設定不完整，請重新安裝。")
        return 1
    helper_dir = Path(environment.helper_dir)
    _setup_logging(helper_dir)
    fs = RealFs()
    cage_api, user = WindowsCageApi(), winapi.current_user_sid()
    exec_records = ExecRecords(helper_dir / EXEC_RECORDS_FOLDER)
    until = RunUntil(mono=time.monotonic, wall=time.time, awake=winapi.awake_seconds)
    grants = GrantBook(
        helper_dir / "grants.json",
        fs=fs,
        env=environment,
        drive_type=winapi.drive_type,
        exec_locations=ExecLocations(exec_location_sources(environment, fs, environ)),
        exec_records=exec_records,
        cage_ready=cage_is_ready(cage_api, user),
        unsettled=lambda: cage_runs.unsettled,
        running=until.cages,
    )
    cage_runs = CageRuns(
        helper_dir / CAGE_RUNS_FILE, lambda: [cage.name for cage in grants.cages()]
    )
    operations = Operations(
        fs=fs,
        grants=grants,
        trash=winapi.RecycleBin(),
        clock=time.monotonic,
        journal_dir=helper_dir / "journal",
        look=lambda cage, path: look_at(cage_api, cage, path),
    )
    gate = ApprovalGate(clock=time.monotonic)
    client = _make_client(settings, switches.decision_key())
    folder_watch = _make_folder_watch(environment, fs, grants, until.folder)
    runs = _make_runs(helper_dir, grants, cage_runs, until, environ, user, cage_api)
    service = HelperService(
        client=client,
        operations=operations,
        gate=gate,
        grants=grants,
        clock=time.monotonic,
        spawn=_spawn,
        folder_problem=folder_watch.problem,
        folder_now=folder_watch.look_for_a_job,
        away=lambda: is_away(winapi.idle_seconds, winapi.usual_desk_is_open, winapi.session_state),
        decision_key=switches.decision_key,
        following=switches.following,
        mode_reset=switches.reset_at,
        until=until,
        runs=runs,
    )
    lease = connect_lease(service, helper_dir / LEASE_FILE, wall=time.time, mono=time.monotonic)
    if client is None and settings.token is not None:
        service.replace_client(None, needs_new_pairing=True)
    # 要在建立任何視窗之前宣告，否則 Windows 會把整個視窗當圖片放大
    winapi.enable_dpi_awareness()
    root = tk.Tk()
    show_ready = show_event is not None
    _prepare_main_window(
        root, background=background, paired=client is not None, show_ready=show_ready
    )
    root.report_callback_exception = _log_window_error
    running = versions.running_digest(helper_dir, Path(versions.__file__))
    version_book = VersionBook(helper_dir, running)
    pathext = tuple(ext for ext in environ.get("PATHEXT", "").split(";") if ext)
    MainWindow(
        root,
        service=service,
        gate=gate,
        grants=grants,
        cages=CageKeeper(
            grants=grants,
            records=exec_records,
            api=cage_api,
            user=user,
            clock=time.monotonic,
            spawn=_spawn,
            unsettled=lambda: cage_runs.unsettled,
        ),
        operations=operations,
        settings=settings,
        settings_file=settings_file,
        display=_setup_display(root),
        switches=switches,
        show_requested=_show_requests(show_event),
        show_ready=show_ready,
        tracker=AttentionTracker(clock=time.monotonic),
        make_tray=_make_tray,
        lease=lease,
        version_book=version_book,
        folder_watch=folder_watch,
        updates=_make_update_desk(helper_dir, version_book) if running is not None else None,
        watch=CageWatch(
            grants=grants,
            records=exec_records,
            ready=cage_is_ready(cage_api, user),
            look=lambda cage, **more: look_inside(cage_api, user, cage, pathext=pathext, **more),
            used=runs.used,
            clock=AwakeClock(winapi.awake_seconds, time.monotonic),
            spawn=_spawn,
        ),
        drives=DriveWatch(
            look=winapi.drives_without_permissions, clock=time.monotonic, spawn=_spawn
        ),
        pathext=pathext,
        own_python=own_python(helper_dir, Path(sys.base_prefix)),
    )
    # 有視窗能按停止了，才開始對帳與收上次沒收乾淨的
    runs.work()
    # 視窗建好才開始接工作，出錯離開也先停：啟動檔會跳訊息，那段時間沒有視窗能看、能按停止
    stop = threading.Event()
    threading.Thread(target=service.run, args=(stop,), daemon=True).start()
    try:
        root.mainloop()
    finally:
        stop.set()
    return 0
