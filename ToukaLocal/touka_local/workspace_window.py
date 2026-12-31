"""從 Touka 送來的工作區設定（ADR-0384）：問人的視窗，與同意之後檢查、套用的視窗。

名單只在這裡照設定變寬，而且只從主視窗的「同意」鍵走得到（靜態測試釘住）。
"""

from __future__ import annotations

import logging
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from touka_local.errors import Refused
from touka_local.paths import join, parts_of
from touka_local.protocol import OFFER_STARTED
from touka_local.run_window import ReadFirstWindow
from touka_local.scan_window import ExecScanWindow, add_plain
from touka_local.touka_folder import FOLDER_UNCHECKED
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
    LEASE_LAPSED,
    LEASE_UNSURE,
    LOOK_AGAIN_NOTICE,
    LOOK_AGAIN_NOTICE_WITH_LEASE,
    confirm_label,
    gone_again_text,
    left_folder_text,
    look_again_text,
    scan_title,
    too_late_text,
    workspace_done_text,
    workspace_intro,
    workspace_parts,
    workspace_refused_text,
    workspace_title,
)

if TYPE_CHECKING:
    import tkinter as tk
    from collections.abc import Callable

    from touka_local.approval import PendingApproval
    from touka_local.executable_scan import ScanResult
    from touka_local.grants import Grant, GrantBook
    from touka_local.lease import LeaseStatus
    from touka_local.lease_offer import LeaseOffer, LeaseOffers
    from touka_local.scan_window import FolderOpener
    from touka_local.workspace import WorkspaceRequest


logger = logging.getLogger(__name__)


class WorkspaceWindow(ReadFirstWindow):
    """問人。不能開放的只寫原因和「知道了」。

    ``offer`` 是順便開始的租約（ADR-0398）：畫的就是它那一份字，按同意也是同意它。
    """

    def __init__(
        self,
        parent: tk.Misc,
        pending: PendingApproval,
        *,
        lease: LeaseStatus | None,
        lease_unknown: bool,
        following: bool,
        offer: LeaseOffer | None,
        lease_note: str,
        on_approve: Callable[[], object],
        **settings: Any,
    ) -> None:
        request: WorkspaceRequest = pending.plan
        super().__init__(
            parent,
            title=workspace_title(request, offered=offer is not None),
            intro=workspace_intro(request, pending.requester),
            parts=workspace_parts(
                request,
                lease,
                unknown=lease_unknown,
                following=following,
                offered=None if offer is None else offer.words,
                lease_note=lease_note,
            ),
            labels=(AGREE, "拒絕" if request.openable else OPEN_ACKNOWLEDGE),
            on_approve=on_approve if request.openable else None,
            **settings,
        )


class WorkspaceScanWindow(ExecScanWindow):
    """人同意之後：要建的先建，要檢查的先檢查，有東西要看的再按一次，最後開始租約。

    全部順利就通知一次、自己關掉；有要人知道的，結果留在視窗上。
    """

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
        offer: LeaseOffer | None,
        lease_offers: LeaseOffers,
        told_lease: Callable[[str], None],
        look_for_lease: Callable[[], str | None],
        notify: Callable[[str], None],
        **settings: Any,
    ) -> None:
        """``offer`` 是人同意過的租約；``look_for_lease`` 在背景再看一次能不能開。"""
        self._offer = offer
        self._lease_offers = lease_offers
        self._told_lease = told_lease
        self._look_for_lease = look_for_lease
        # 還沒再看一次之前不能開
        self._lease_problem: str | None = FOLDER_UNCHECKED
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
        self._show_lease_words()

    def _show_lease_words(self) -> bool:
        """標題和按鈕寫不寫租約：還開得成才寫。回傳還開不開得成。"""
        good = not self.over and self._lease_offers.offer_still_good(self._offer)
        if not self._closed:
            self._window.title(scan_title(offered=good))
            if self._request.with_lease:
                self._confirm.configure(text=confirm_label(offered=good))
        return good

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
            grant = self._folder_opener.make(scan, online=request.network, asked=seen, **progress)
            if self._offer is not None:
                self._lease_problem = self._look_for_lease()
            return grant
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
        good = self._show_lease_words()
        self._come_forward(LOOK_AGAIN_NOTICE_WITH_LEASE if good else LOOK_AGAIN_NOTICE)
        self._count_down()

    def _count_down(self) -> None:
        if self._closed or self._opening or self.over:
            return
        left = int(self._until - time.monotonic())
        if left <= 0:
            self._failed(too_late_text(self._request))
            return
        good = self._show_lease_words()
        lapsed = LEASE_LAPSED if self._offer is not None and not good else ""
        text = look_again_text(left, offered=good)
        self._tell("\n".join(filter(None, (self._note, text, lapsed))))
        self._window.after(500, self._count_down)

    def _come_forward(self, notice: str) -> None:
        """人多半已經去看別的了：叫到前面，另外通知一次。"""
        if not self._closed:
            self._window.attributes("-topmost", True)
            self.lift()
        self._notify(notice)

    def _opened(self, grant: Grant) -> None:
        self._made = ""
        code = said = ""
        try:
            if self._request.with_lease:
                gone = self._on_list(grant) is None
                code, said = self._lease_offers.start_offered(
                    self._offer,
                    stopped=self._stopping or self._closed,
                    problem="list_changed" if gone else self._lease_problem,
                )
                self._told_lease(code)
        except Exception:
            # 資料夾已經開好了：不能因為租約出錯就說成沒有開放
            logger.exception("could not start the lease with the folder")
            code, said = "", LEASE_UNSURE
        finally:
            # 租約有結果了才放掉位置：不然 Touka 會先聽到「做完了」
            self._finish(opened=True)
        self._on_opened(grant)
        # 開放之後人可能又改了：照名單上現在的說
        now = self._on_list(grant)
        text = (
            gone_again_text(grant, said)
            if now is None
            else workspace_done_text(now, self._note, said)
        )
        self._result_is(text)
        well = (
            not (self._note or self._stopping or self._closed)
            and self._request.with_lease == (code == OFFER_STARTED)
        )
        if well:
            self._notify(text)
            # 不用檢查的那兩種，可能還在建構子裡：等視窗畫完再關
            self._parent.after_idle(self.close)
        else:
            # 還有事要人接著做。視窗關了的是按過取消、來不及停：人以為沒有開放，只通知
            self._come_forward(text)

    def _on_list(self, grant: Grant) -> Grant | None:
        """剛開放的這一筆現在的樣子；人又拿掉了就是 None，那時不能還多一個租約。只看記憶體。"""
        now = self._grants.seen(grant.path).grant
        return now if now is not None and now.executable == grant.executable else None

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
        self._show_lease_words()
        self._tell(text)
        self._say(text)
        if not self._closed:
            self._cancel.configure(text="關閉")
