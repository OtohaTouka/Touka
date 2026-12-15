"""主視窗的租約區（ADR-0353 PR 3c-1）：租約列、開租約的驗證欄位、登記與重設驗證碼 App.

- 開租約的驗證欄位平常收起來，只有系統匣的「開始今天的租約」會展開（``expand_for_lease``）；
  狀態造成的浮出不會展開。2 分鐘沒動作（登記時 10 分鐘，要在手機輸入金鑰）、或主視窗收起或
  最小化，就收起並清空輸入。
- 開租約、登記、移除都要在這裡輸入驗證碼；「收回租約」不用驗證。原生確認框開著時主視窗按不到，
  系統匣的「全部停止並收回租約」照樣能按。
- 「重設小幫手的驗證」不用驗證（手機掉了的出口），會跳確認框、留下時間、發通知。

開租約、登記、移除與重設只准在這個檔呼叫，``expand_for_lease`` 只准 ``app.py`` 的系統匣處理呼叫
（``tests/lint`` 釘住）。
"""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING, Final

from touka_local.errors import Refused
from touka_local.helper_stepup import STEP_UP_NEWER, STEP_UP_OK
from touka_local.lease import REASON_STOPPED
from touka_local.view import (
    LEASE_VERIFY_INTRO,
    STEP_UP_ACCOUNT_NAME,
    STEP_UP_RESET_TEXT,
    lease_revoke_pending_text,
    lease_status_text,
    refusal_text,
    step_up_status_text,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from touka_local.display import DisplayScale
    from touka_local.helper_stepup import HelperStepUp, PendingTotp
    from touka_local.lease import LeaseBook
    from touka_local.presence import NativeDialogs

# 驗證欄位展開後多久沒動作就收起來
IDLE_COLLAPSE_SECONDS: Final = 120.0
# 登記時要在手機手動輸入 32 字的金鑰，閒置上限放寬
REGISTER_IDLE_SECONDS: Final = 600.0
MODE_LEASE: Final = "lease"
MODE_REGISTER: Final = "register"
MODE_REMOVE: Final = "remove"
_WARNING_COLOR: Final = "#b45309"
_REVOKE_LABEL: Final = "收回租約"
_REGISTER_LABEL: Final = "登記驗證碼 App"
_REMOVE_LABEL: Final = "移除驗證碼 App"
_RESET_LABEL: Final = "重設小幫手的驗證"
_RESET_TITLE: Final = "重設小幫手的驗證"
_RESET_TEXT: Final = (
    "會清掉小幫手登記的所有驗證方式，租約也會結束，之後要重新登記驗證碼 App。"
    "手機掉了或換手機時用。確定要重設嗎？"
)
_REGISTER_INTRO: Final = (
    "在手機的驗證碼 App 新增帳號：名稱填「{name}」，金鑰手動輸入下面這串（空格可以不打）。"
    "這串只顯示這一次。輸入 App 顯示的 6 位數，按確定。"
)
_REMOVE_INTRO: Final = "移除前先確認是你：輸入驗證碼 App 上「{name}」的 6 位數，按確定。"
_LEASE_STARTED: Final = "租約開始了，24 小時後自動結束。"
_REGISTERED: Final = "已登記驗證碼 App。"
_REMOVED: Final = "已移除驗證碼 App；租約也結束了。"
_REVOKED: Final = "租約收回了。"
_LEASE_NOT_WRITTEN: Final = "租約的結束紀錄存不進去，小幫手會一直重試；也可以手動刪掉 {path}"
_LEASE_UNREADABLE: Final = "讀不到租約檔，暫時不讓 Touka 用。可以按「收回租約」，或手動刪掉 {path}"


class LeasePanel:
    """主視窗裡的租約區。全部在 Tk 執行緒上跑。"""

    def __init__(
        self,
        parent: ttk.Frame,
        *,
        root: tk.Misc,
        display: DisplayScale,
        lease: LeaseBook,
        stepup: HelperStepUp,
        dialogs: NativeDialogs,
        say: Callable[[str], None],
        notify: Callable[[str], None],
        wall: Callable[[], float],
        mono: Callable[[], float],
        wrap: int,
    ) -> None:
        self._root = root
        self._lease = lease
        self._stepup = stepup
        self._dialogs = dialogs
        self._say = say
        self._notify = notify
        self._wall = wall
        self._mono = mono
        self._mode: str | None = None
        self._opened_at = 0.0
        self._pending: PendingTotp | None = None
        wrap = display.px(wrap)
        frame = ttk.Frame(parent)
        frame.pack(fill="x", pady=(0, 6))
        row = ttk.Frame(frame)
        row.pack(fill="x")
        self._lease_label = ttk.Label(row, text="", wraplength=wrap - display.px(140))
        self._lease_label.pack(side="left")
        self._revoke = ttk.Button(row, text=_REVOKE_LABEL, command=self._revoke_lease)
        self._revoke.pack(side="right")
        self._step_label = ttk.Label(frame, text="", wraplength=wrap)
        self._step_label.pack(anchor="w")
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(2, 0))
        self._register_button = ttk.Button(
            buttons, text=_REGISTER_LABEL, command=self._begin_register
        )
        self._register_button.pack(side="left")
        self._remove_button = ttk.Button(buttons, text=_REMOVE_LABEL, command=self._begin_remove)
        self._remove_button.pack(side="left", padx=4)
        self._reset_button = ttk.Button(buttons, text=_RESET_LABEL, command=self._reset)
        self._reset_button.pack(side="left", padx=4)
        # 驗證欄位：平常不放進版面
        self._code_area = ttk.Frame(frame)
        self._intro = ttk.Label(
            self._code_area, text="", wraplength=wrap, foreground=_WARNING_COLOR
        )
        self._intro.pack(anchor="w")
        self._secret_text = tk.StringVar()
        self._secret = ttk.Entry(
            self._code_area, textvariable=self._secret_text, state="readonly", width=48
        )
        entry_row = ttk.Frame(self._code_area)
        entry_row.pack(anchor="w", pady=(2, 0))
        self._code = tk.StringVar()
        self._entry = ttk.Entry(entry_row, textvariable=self._code, width=10)
        self._entry.pack(side="left")
        self._entry.bind("<Return>", lambda _event: self._confirm())
        self._entry.bind("<Key>", lambda _event: self._touch(), add="+")
        ttk.Button(entry_row, text="確定", command=self._confirm).pack(side="left", padx=4)
        ttk.Button(entry_row, text="取消", command=self.collapse).pack(side="left")

    # --- 給主視窗 ---

    @property
    def mode(self) -> str | None:
        """驗證欄位現在做什麼；收起來是 None。"""
        return self._mode

    def expand_for_lease(self) -> None:
        """系統匣按了「開始今天的租約」：展開驗證欄位。只有這裡會展開。"""
        self._open(MODE_LEASE, LEASE_VERIFY_INTRO)

    def collapse(self) -> None:
        """收起驗證欄位、清空輸入；登記到一半的秘密也忘掉。"""
        if self._mode == MODE_REGISTER:
            self._stepup.cancel_totp()
        self._mode = None
        self._pending = None
        self._code.set("")
        self._secret_text.set("")
        self._secret.pack_forget()
        self._code_area.pack_forget()

    def tick(self, *, hidden: bool) -> None:
        """主視窗每一輪呼叫：更新顯示；收起來或閒置太久就收起驗證欄位。"""
        idle = REGISTER_IDLE_SECONDS if self._mode == MODE_REGISTER else IDLE_COLLAPSE_SECONDS
        if self._mode is not None and (hidden or self._mono() - self._opened_at >= idle):
            self.collapse()
        status = self._lease.status()
        text = lease_status_text(status)
        problem = self._lease.write_problem()
        if problem is not None:
            note = _LEASE_UNREADABLE if self._lease.unreadable() else _LEASE_NOT_WRITTEN
            text = f"{text}\n{note.format(path=problem)}"
        self._lease_label.configure(text=text)
        # 讀不到租約檔時也能收回（刪掉正式檔）
        revocable = status is not None or problem is not None
        self._revoke.configure(state="normal" if revocable else "disabled")
        step = self._stepup.status()
        ago = None if step.reset_at is None else max(0, int(self._wall()) - step.reset_at)
        self._step_label.configure(text=step_up_status_text(step, ago))
        usable = step.state == STEP_UP_OK
        self._register_button.configure(
            state="normal" if usable and not step.registered else "disabled"
        )
        self._remove_button.configure(state="normal" if step.registered else "disabled")
        # 新版小幫手寫的驗證檔不碰：請人更新，不能在這裡重設掉
        self._reset_button.configure(state="disabled" if step.state == STEP_UP_NEWER else "normal")

    # --- 動作 ---

    def _open(self, mode: str, intro: str) -> None:
        self.collapse()
        self._mode = mode
        self._opened_at = self._mono()
        self._intro.configure(text=intro)
        self._code_area.pack(fill="x", pady=(4, 0))
        self._entry.focus_set()

    def _touch(self) -> None:
        self._opened_at = self._mono()

    def _begin_register(self) -> None:
        # 先收起上一次（會忘掉上一份秘密），再產生這次的：反過來會把新的也忘掉
        self._open(MODE_REGISTER, _REGISTER_INTRO.format(name=STEP_UP_ACCOUNT_NAME))
        try:
            pending = self._stepup.begin_totp()
        except Refused as exc:
            self.collapse()
            self._say(refusal_text(exc.code))
            return
        self._pending = pending
        self._secret_text.set(pending.shown)
        self._secret.pack(anchor="w", pady=(2, 0), before=self._entry.master)

    def _begin_remove(self) -> None:
        self._open(MODE_REMOVE, _REMOVE_INTRO.format(name=STEP_UP_ACCOUNT_NAME))

    def _confirm(self) -> None:
        if self._mode is None:
            return
        self._opened_at = self._mono()
        code = self._code.get().strip()
        self._code.set("")
        try:
            done = self._apply(code)
        except Refused as exc:
            self._say(refusal_text(exc.code))
            return
        self._say(done)
        self.collapse()
        self._lease.tick()

    def _apply(self, code: str) -> str:
        if self._mode == MODE_LEASE:
            # 先問開不開得了：核對驗證碼會用掉這一組碼
            if not self._lease.can_start():
                raise Refused("lease_unavailable")
            proof = self._stepup.verify_for_lease(code)
            self._lease.start_lease(proof)
            return _LEASE_STARTED
        if self._mode == MODE_REGISTER:
            if self._pending is None:
                raise Refused("stepup_pending")
            self._stepup.register_totp(self._pending, code)
            return _REGISTERED
        self._stepup.remove_totp(code)
        return _REMOVED

    def _revoke_lease(self) -> None:
        """不用驗證。租約檔讀不到時刪掉正式檔；刪不掉就照實說。"""
        self._lease.end_now(REASON_STOPPED)
        problem = self._lease.write_problem()
        if problem is None:
            self._say(_REVOKED)
        else:
            self._say(lease_revoke_pending_text(problem, unreadable=self._lease.unreadable()))

    def _reset(self) -> None:
        with self._dialogs.showing():
            confirmed = messagebox.askokcancel(_RESET_TITLE, _RESET_TEXT, parent=self._root)
        if not confirmed:
            return
        self.collapse()
        try:
            self._stepup.reset_helper_stepup()
        except Refused as exc:
            self._say(refusal_text(exc.code))
            return
        self._lease.tick()
        self._say(STEP_UP_RESET_TEXT)
        self._notify(STEP_UP_RESET_TEXT)
