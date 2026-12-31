"""在「開放資料夾」視窗順便開始租約（ADR-0398）：什麼時候問、記同意的時間、開始、怎麼說。

- 人看到的字和 ``StartTicket`` 是同一份 ``LeaseOffer``：一起做、一起傳，視窗畫的就是要開的那一個。
- 只在主視窗的執行緒叫。這裡不碰 Tk，規則在哪個系統都測得到。
- 誰叫得到哪一個、順序對不對，``tests/lint`` 有名單釘住；系統匣那條路在 ``lease_panel.py``。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from touka_local.errors import Refused
from touka_local.protocol import OFFER_ALREADY, OFFER_NOT_STARTED, OFFER_PAUSED, OFFER_STARTED
from touka_local.view import LEASE_HOW, refusal_text
from touka_local.workspace_text import lease_offer_pieces

if TYPE_CHECKING:
    from collections.abc import Callable

    from touka_local.lease import LeaseBook, LeaseStatus, StartTicket
    from touka_local.run_text import Piece
    from touka_local.workspace import WorkspaceRequest

logger = logging.getLogger(__name__)

_KEPT: Final = "已經有租約，這次不會另外開，也不會動到它。"
_NOT_NOW: Final = "這次不能一起開租約：{reason}。按同意只會開放資料夾。"
_BROKEN: Final = "小幫手出了問題，細節在紀錄檔"
_DID_START: Final = "7 天的租約也開始了。"
_DID_PAUSE: Final = "7 天的租約開始了，但現在暫停中：{reason}。"
_ENDED_AGAIN: Final = "7 天的租約開始了，但馬上又結束了，原因看主視窗。"
_HAD_ONE: Final = "已經有租約，沒有另外開，也沒有動到它。"
_NOT_OFFERED: Final = (
    f"這次沒有一起開租約：問你的時候開不了，或那時已經有了。{LEASE_HOW}"
)
_PRESSED_STOP: Final = f"因為按了取消、全部停止或結束，租約沒有開始。{LEASE_HOW}"
_DID_NOT: Final = "租約沒有開始：{reason}。{how}"
# 系統匣的確認框也用這兩個代碼，那邊的字說的是「確認框」
_REASONS: Final = {
    "lease_changed": "等的時候情況變了（例如按過停止、收回過租約，或配對、帳號變了）",
    "lease_late": "隔太久了，這次不算",
    # 一般的字是「檢查這個位置時」，會被看成剛開好的那個資料夾
    "internal": _BROKEN,
}


@dataclass(frozen=True)
class LeaseOffer:
    """視窗上寫著的那一個租約：票，與人看到的字。"""

    ticket: StartTicket
    words: tuple[Piece, ...]


@dataclass(frozen=True)
class LeaseOffers:
    """順便開的租約。``look_now`` 是當場看 Touka 資料夾的權限，``quitting`` 是正在結束小幫手。"""

    lease: LeaseBook
    folders: Callable[[], list[tuple[str, bool, bool]]]
    variables: Callable[[], list[str] | None]
    look_now: Callable[[], str | None]
    quitting: Callable[[], bool]

    def offer_with_folder(
        self, request: WorkspaceRequest, status: LeaseStatus | None, *, following: bool
    ) -> tuple[LeaseOffer | None, str]:
        """視窗要不要畫租約那一格；第二個值是要求了卻不能一起開的說明。

        只有這裡做 ``LeaseOffer``。已經有租約的（暫停的也算）不用看磁碟。
        """
        if not (request.openable and request.with_lease):
            return None, ""
        if status is not None:
            return None, _KEPT
        try:
            problem = self.look_now()
            ticket = self.lease.prepare()
            words = lease_offer_pieces(
                request, self.folders(), self.variables(), following=following
            )
        except Refused as exc:
            return None, _NOT_NOW.format(reason=refusal_text(exc.code))
        except Exception:
            # 租約的事不能讓整個請求畫不出來
            logger.exception("could not offer a lease with the folder")
            return None, _NOT_NOW.format(reason=_BROKEN)
        if problem is not None:
            return None, _NOT_NOW.format(reason=refusal_text(problem))
        return LeaseOffer(ticket, tuple(words)), ""

    def offer_agreed(self, offer: LeaseOffer | None) -> LeaseOffer | None:
        """人按了同意、小幫手收下了：記下時間。"""
        if offer is None:
            return None
        return replace(offer, ticket=self.lease.mark_agreed(offer.ticket))

    def offer_still_good(self, offer: LeaseOffer | None) -> bool:
        """還開得成嗎；說過不行就一直不行，可以寫在視窗上。"""
        return offer is not None and self.lease.still_good(offer.ticket)

    def start_offered(
        self, offer: LeaseOffer | None, *, stopped: bool, problem: str | None
    ) -> tuple[str, str]:
        """資料夾開放好了：照人同意過的開始租約。回傳（告訴 Touka 的代碼、寫給人看的一句）。

        ``stopped`` 是同意之後按過取消或關掉視窗；``problem`` 是剛才再看一次權限看到的問題。
        """
        if self.lease.status() is not None:
            return OFFER_ALREADY, _HAD_ONE
        if offer is None:
            return OFFER_NOT_STARTED, _NOT_OFFERED
        if stopped or self.quitting():
            return OFFER_NOT_STARTED, _PRESSED_STOP
        if problem is not None:
            return OFFER_NOT_STARTED, _did_not(problem)
        try:
            self.lease.start_lease(offer.ticket)
        except Refused as exc:
            return OFFER_NOT_STARTED, _did_not(exc.code)
        status = self.lease.status()
        if status is None:
            return OFFER_NOT_STARTED, _ENDED_AGAIN
        if status.paused:
            reason = "；".join(refusal_text(code) for code in status.paused)
            return OFFER_PAUSED, _DID_PAUSE.format(reason=reason)
        return OFFER_STARTED, _DID_START


def _did_not(code: str) -> str:
    return _DID_NOT.format(reason=_REASONS.get(code) or refusal_text(code), how=LEASE_HOW)
