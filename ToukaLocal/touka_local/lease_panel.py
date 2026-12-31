"""主視窗的租約區（ADR-0353 PR 3c-1、3c-2）：租約列、收回，以及開租約的確認框.

- 這裡是系統匣「開始租約」那條路（``ask_to_start``）：跳一個確認框，按確定才開。主視窗不放
  「開始」按鈕；狀態造成的浮出、Touka 的工作與開放請求都叫不到。另一條路是 Touka 送來的
  「開放資料夾」視窗順便問（``lease_offer.py``，ADR-0398）。
- 確認框預設停在「取消」：想按「全部停止」點錯一格的人，按 Enter 不會變成開 7 天。
- 框開著時系統匣的「全部停止並收回租約」照樣能按；按過之後再按確定也不開（``StartTicket``）。

這個檔的 ``start_lease`` 只准在 ``ask_to_start`` 裡呼叫，``ask_to_start`` 只准 ``app.py`` 的系統匣
處理呼叫（``tests/lint`` 釘住）。
"""

from __future__ import annotations

from tkinter import messagebox, ttk
from typing import TYPE_CHECKING, Final

from touka_local.errors import Refused
from touka_local.lease import REASON_STOPPED
from touka_local.view import (
    LEASE_CONFIRM_TITLE,
    lease_confirm_text,
    lease_revoke_pending_text,
    lease_status_text,
    refusal_text,
)

if TYPE_CHECKING:
    import tkinter as tk
    from collections.abc import Callable

    from touka_local.display import DisplayScale
    from touka_local.lease import LeaseBook
    from touka_local.presence import NativeDialogs

_REVOKE_LABEL: Final = "收回租約"
_STARTED: Final = "租約開始了，7 天後自動結束。"
_REVOKED: Final = "租約收回了。"
_NOT_STARTED: Final = "現在不能開租約：{reason}"
_LEASE_NOT_WRITTEN: Final = "租約的結束紀錄存不進去，小幫手會一直重試；也可以手動刪掉 {path}"
_LEASE_UNREADABLE: Final = (
    "租約檔讀不到或刪不掉，暫時不讓 Touka 用。可以按「收回租約」，或手動刪掉 {path}"
)


class LeasePanel:
    """主視窗裡的租約區。全部在 Tk 執行緒上跑。"""

    def __init__(
        self,
        parent: ttk.Frame,
        *,
        root: tk.Misc,
        display: DisplayScale,
        lease: LeaseBook,
        dialogs: NativeDialogs,
        say: Callable[[str], None],
        folders: Callable[[], list[tuple[str, bool, bool]]],
        variables: Callable[[], list[str] | None],
        stop: Callable[[], None],
        programs: Callable[[], str],
        look_now: Callable[[], str | None],
        wrap: int,
    ) -> None:
        self._root = root
        self._lease = lease
        self._dialogs = dialogs
        self._say = say
        self._folders = folders
        self._variables = variables
        self._look_now = look_now
        self._stop = stop
        self._programs = programs
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=(0, 6))
        self._lease_label = ttk.Label(row, text="", wraplength=display.px(wrap - 140))
        self._lease_label.pack(side="left")
        self._revoke = ttk.Button(row, text=_REVOKE_LABEL, command=self._revoke_lease)
        self._revoke.pack(side="right")

    def tick(self) -> None:
        """主視窗每一輪呼叫：更新顯示。"""
        status = self._lease.status()
        problem = self._lease.write_problem()
        text = lease_status_text(status, broken=problem is not None)
        if problem is not None:
            note = _LEASE_UNREADABLE if self._lease.unreadable() else _LEASE_NOT_WRITTEN
            text = f"{text}\n{note.format(path=problem)}"
        self._lease_label.configure(text="\n".join(filter(None, (text, self._programs()))))
        # 讀不到租約檔時也能收回（刪掉正式檔）
        revocable = status is not None or problem is not None
        self._revoke.configure(state="normal" if revocable else "disabled")

    def ask_to_start(self) -> None:
        """系統匣按了「開始租約」：先看開不開得了，再跳確認框，按確定才開。"""
        if self._dialogs.active:
            return
        # Touka 資料夾的權限當場再看一次，不用最多 10 分鐘前的結果（ADR-0353 PR 4a）
        problem = self._look_now()
        try:
            ticket = self._lease.prepare()
        except Refused as exc:
            self._say(_NOT_STARTED.format(reason=refusal_text(exc.code)))
            return
        if problem is not None:
            # 只讀不到一次：開著的租約不暫停，但不能新開
            self._say(_NOT_STARTED.format(reason=refusal_text(problem)))
            return
        text = lease_confirm_text(
            self._folders(), self._variables(), replacing=ticket.lease_id is not None
        )
        with self._dialogs.showing():
            confirmed = messagebox.askokcancel(
                LEASE_CONFIRM_TITLE,
                text,
                parent=self._root,
                default="cancel",
                icon="warning",
            )
        if not confirmed:
            return
        try:
            self._lease.start_lease(ticket)
        except Refused as exc:
            self._say(_NOT_STARTED.format(reason=refusal_text(exc.code)))
            return
        self._say(_STARTED)

    def _revoke_lease(self) -> None:
        """先停程式，再收回。租約檔讀不到時刪掉正式檔；刪不掉就照實說。"""
        self._stop()
        self._lease.end_now(REASON_STOPPED)
        problem = self._lease.write_problem()
        if problem is None:
            self._say(_REVOKED)
        else:
            self._say(lease_revoke_pending_text(problem, unreadable=self._lease.unreadable()))
