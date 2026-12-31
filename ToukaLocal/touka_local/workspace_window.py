"""從 Touka 送來的工作區設定（ADR-0384）：問人的視窗，與同意之後檢查、套用的視窗。

名單只在這裡照設定變寬，而且只從主視窗的「同意」鍵走得到（靜態測試釘住）。
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from touka_local.errors import Refused
from touka_local.paths import join, parts_of
from touka_local.run_window import ReadFirstWindow
from touka_local.scan_window import ExecScanWindow, add_plain
from touka_local.view import OPEN_ACKNOWLEDGE, STARTER_FAILED
from touka_local.workspace import (
    ADD,
    EXECUTABLE,
    WORKSPACE_DECISION_SECONDS,
    has_something,
    without_ours,
)
from touka_local.workspace_text import (
    AGREE,
    LOOK_AGAIN,
    LOOK_AGAIN_NOTICE,
    RESULT_TITLE,
    TOO_LATE,
    about_workspace,
    left_folder_text,
    workspace_done_text,
    workspace_intro,
    workspace_reason,
    workspace_refused_text,
    workspace_rules,
    workspace_title,
)

if TYPE_CHECKING:
    import tkinter as tk
    from collections.abc import Callable

    from touka_local.approval import PendingApproval
    from touka_local.executable_scan import ScanResult
    from touka_local.grants import Grant, GrantBook
    from touka_local.lease import LeaseStatus
    from touka_local.scan_window import FolderOpener
    from touka_local.workspace import WorkspaceRequest


class WorkspaceWindow(ReadFirstWindow):
    """問人。不能開放的只寫原因和「知道了」。"""

    def __init__(
        self,
        parent: tk.Misc,
        pending: PendingApproval,
        *,
        lease: LeaseStatus | None,
        lease_unknown: bool,
        following: bool,
        on_approve: Callable[[], object],
        **settings: Any,
    ) -> None:
        request: WorkspaceRequest = pending.plan
        if request.openable:
            about = about_workspace(request, lease, unknown=lease_unknown, following=following)
            parts = [("", about, 14), ("開放之前要知道的事：", workspace_rules(request), 10)]
        else:
            parts = [("", workspace_reason(request), 8)]
        super().__init__(
            parent,
            title=workspace_title(request),
            intro=workspace_intro(request, pending.requester),
            parts=parts,
            labels=(AGREE, "拒絕" if request.openable else OPEN_ACKNOWLEDGE),
            on_approve=on_approve if request.openable else None,
            **settings,
        )


class WorkspaceScanWindow(ExecScanWindow):
    """人同意之後：要建的先建，要檢查的先檢查，有東西要看的再按一次，結果留在視窗上。"""

    # 剛建、還沒開放的資料夾，與視窗關掉之後才知道的原因（ADR-0398）。
    # 放在類別上：開不了執行緒的時候，父類別的建構子裡就會走到 _failed
    _made = ""
    _cause = ""

    def __init__(
        self,
        parent: tk.Tk,
        *,
        request: WorkspaceRequest,
        grants: GrantBook,
        opener: FolderOpener,
        note: str,
        notify: Callable[[str], None],
        **settings: Any,
    ) -> None:
        self._request = request
        self._grants = grants
        self._folder_opener = opener
        self._note = note
        self._notify = notify
        # 曾經可以跑程式的位置：清單是空的也要人看過
        self._once = request.once
        self._until = 0.0
        super().__init__(
            parent,
            self._look if request.walks else None,
            executable=request.kind == EXECUTABLE,
            online=request.network,
            apply=self._apply_now,
            **settings,
        )
        self._window.title(RESULT_TITLE)

    def _look(self, **progress: Any) -> ScanResult:
        if self._request.builds:
            if progress["cancelled"]():
                raise Refused("cancelled")
            *above, name = parts_of(self._request.folder)
            self._made = self._grants.create_exec_folder(join(*above), name)
        # 開放的過程會先記下這個位置：在那之前看，按過同意之後才記下的也算
        self._once |= self._grants.needs_scan(self._request.folder)
        if self._request.kind == EXECUTABLE:
            try:
                return self._folder_opener.look(**progress)
            except Refused as exc:
                if exc.code != "python_copy":
                    raise
            # 視窗說過 Python 放不了也照樣開放；放到一半的已經拿掉了，收尾時還會再看一次
            self._note = STARTER_FAILED
            self._folder_opener = replace(self._folder_opener, starter=None)
            return self._folder_opener.look(**progress)
        return self._grants.scan(self._request.folder, **self._folder_opener.options, **progress)

    def _apply_now(self, scan: ScanResult | None, **progress: Any) -> Grant:
        """在背景套用；名單和視窗畫的不一樣了就不做。"""
        request, seen = self._request, self._request.seen
        if request.kind == EXECUTABLE:
            assert scan is not None  # 一定先檢查過
            return self._folder_opener.make(scan, online=request.network, asked=seen, **progress)
        if request.kind == ADD:
            return add_plain(
                self._grants, request.folder, scan, writable=request.writable, asked=seen
            )
        return self._grants.widen(seen, scan)

    def _looked(self, result: ScanResult) -> None:
        starter = self._folder_opener.starter
        shown = result if starter is None else without_ours(result, starter.placed)
        if not self._once and not has_something(shown):
            self._confirmed()
            return
        super()._looked(shown)
        self._until = time.monotonic() + WORKSPACE_DECISION_SECONDS
        self._come_forward(LOOK_AGAIN_NOTICE)
        self._count_down()

    def _count_down(self) -> None:
        if self._closed or self._opening or self.over:
            return
        left = int(self._until - time.monotonic())
        if left <= 0:
            self._failed(TOO_LATE)
            return
        text = LOOK_AGAIN.format(left=f"{left // 60}:{left % 60:02d}")
        self._tell(f"{self._note}\n{text}" if self._note else text)
        self._window.after(500, self._count_down)

    def _come_forward(self, notice: str) -> None:
        """人多半已經去看別的了：叫到前面，另外通知一次。"""
        if not self._closed:
            self._window.attributes("-topmost", True)
            self.lift()
        self._notify(notice)

    def _opened(self, grant: Grant) -> None:
        self._made = ""
        self._finish(opened=True)
        self._on_opened(grant)
        text = workspace_done_text(grant, self._note)
        self._result_is(text)
        if self._closed:
            # 按過取消、來不及停的：人以為沒有開放
            self._notify(text)

    def _why(self, code: str, detail: str, changed: int) -> str:
        return workspace_refused_text(self._request, code, detail, changed)

    def unsaid(self) -> str:
        """剛建好、沒有開成的資料夾留在哪裡（ADR-0398）。說一次就清掉。"""
        left, self._made = self._made, ""
        # 已經在名單上：開好了，只是視窗還沒來看結果
        if not left or self._grants.seen(left).grant is not None:
            return ""
        return f"{self._cause}{left_folder_text(left)}"

    def _failed(self, text: str) -> None:
        if self._made and self._closed:
            # 和留在哪裡一起，由主視窗下一輪說：現在寫的會被「全部停止」那句蓋掉
            self._cause = f"{text}\n"
            super()._failed(text)
            return
        text = "\n".join(filter(None, (text, self.unsaid())))
        super()._failed(text)
        self._result_is(text)
        self._come_forward(text)

    def _result_is(self, text: str) -> None:
        self._tell(text)
        self._say(text)
        if not self._closed:
            self._cancel.configure(text="關閉")
