"""小幫手連線的日誌：連上、斷線、換版本、被拒的原因、配對與租約的變化.

只寫日誌，不影響通道。每一行都以 ``Local helper`` 開頭，方便在 Docker 紀錄裡找。不寫權杖、
鑰匙、配對碼、資料夾、工作內容、帳號名稱；租約編號只寫前 6 碼（``%.6s``）。

對方能一直觸發的訊息，每一種在一段時間內只寫幾行，沒寫的次數併進下一行。
狀態沒有鎖：和 ``LocalBridge`` 一樣只能在事件迴圈裡用。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Final

from src.models.local_bridge import PROTOCOL_VERSION

if TYPE_CHECKING:
    from collections.abc import Callable

    from src.models.local_bridge import LocalLeaseReport

logger = logging.getLogger(__name__)

REPEAT_WINDOW_SECONDS: Final = 600.0
# 換版本、租約變化平常很少，超過這個數就是有程式在假造回報；其他有限次的一段時間只寫一行
CHANGE_LINES_PER_WINDOW: Final = 5
_CHANGES: Final = frozenset({"version", "lease", "lease_refused"})
_VERSION: Final = re.compile(r"[0-9A-Za-z.+-]{1,32}")


class Refusal(Enum):
    """沒讓小幫手連上的原因；值就是寫進日誌的文字，不帶對方給的任何內容。"""

    UNAUTHENTICATED = (
        "its token is not valid; it may have been paired earlier, or be another program"
    )
    NOT_PAIRED = "Touka has no pairing; create a pairing code in the settings page"
    OLD_PAIRING = "it still uses an earlier pairing; pair it again with the newest code"
    NO_KEY = "this pairing has no signing key; create a new pairing code"
    TOUKA_OLDER = f"its protocol is newer than Touka's ({PROTOCOL_VERSION}); update Touka"
    PAIRING_CHANGED = "the pairing changed while it was connected"


@dataclass
class _Window:
    since: float
    lines: int = 0
    held: int = 0


def _shown_version(version: str) -> str:
    """版本字串是對方給的：有換行或怪字就不寫出來，才不會假造一行日誌。"""
    return version if _VERSION.fullmatch(version) else "(odd version)"


class HelperConnectionLog:
    """上一次的版本、時間、租約由 ``LocalBridge`` 傳進來，這裡只記哪些已經寫過。"""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self.reset()

    def reset(self) -> None:
        """換配對或解除：從頭記，之後的第一次失敗一定看得到。"""
        self._windows: dict[str, _Window] = {}
        self._offline_noted = False
        self._ending_lease: str | None = None

    def write(
        self, message: str, *args: object, kind: str | None = None, level: int = logging.INFO
    ) -> None:
        """寫一行。對方能一直觸發的要給 ``kind``，而且只能是固定的幾種，不然記憶體會長大。"""
        if kind is not None:
            now = self._clock()
            window = self._windows.get(kind)
            held = 0
            if window is None or now - window.since >= REPEAT_WINDOW_SECONDS:
                held = window.held if window is not None else 0
                window = self._windows[kind] = _Window(since=now)
            if window.lines >= (CHANGE_LINES_PER_WINDOW if kind in _CHANGES else 1):
                window.held += 1
                return
            window.lines += 1
            if held:
                message, args = f"{message} (%d more not logged before this)", (*args, held)
        logger.log(level, f"Local helper {message}", *args)

    def polled(
        self, online: bool, last_poll: float | None, before: str | None, version: str
    ) -> None:
        """有效的 poll；``version`` 以外都是這次 poll 之前的狀態。"""
        old, new = _shown_version(before or ""), _shown_version(version)
        if last_poll is None:
            self.write("connected (version %s)", new)
        elif not online:
            away = self._clock() - last_poll
            self.write("connected again (version %s) after %d s without contact", new, away)
        elif old != new:
            self.write("changed version while connected: %s -> %s", old, new, kind="version")
        self._offline_noted = False

    def offline(self, last_poll: float) -> None:
        """有人看狀態時發現斷線了。Touka 沒有計時器，所以到這時才記，一次斷線只記一行。"""
        if not self._offline_noted:
            self._offline_noted = True
            self.write("disconnected: no contact for %d s", self._clock() - last_poll)

    def mismatch(self, protocol: int) -> None:
        """Poll 的協議版號不符。呼叫端要先限制 ``protocol`` 的範圍。"""
        older = "the helper" if protocol < PROTOCOL_VERSION else "Touka"
        self.write(
            "refused: it uses protocol %d and Touka uses %d, so %s is older",
            *(protocol, PROTOCOL_VERSION, older),
            kind=f"protocol:{protocol}",
            level=logging.WARNING,
        )

    def refused(self, reason: Refusal) -> None:
        """沒讓小幫手連上。換配對時掛著的 poll 本來就會作廢，不算警告。"""
        level = logging.INFO if reason is Refusal.PAIRING_CHANGED else logging.WARNING
        self.write(f"refused: {reason.value}", kind=reason.name, level=level)

    def lease(
        self, before: str | None, now: LocalLeaseReport | None, refused: LocalLeaseReport | None
    ) -> None:
        """Poll 回報的租約；``before`` 是手上的編號，``refused`` 是不算數的。"""
        if refused is not None:
            if refused.id != self._ending_lease:
                self._ending_lease = refused.id
                self.write(
                    "reports lease %.6s, which does not count: the paired account "
                    "cannot be used or read, or the helper is too old to be told about it",
                    refused.id,
                    kind="lease_refused",
                )
        elif now is not None:
            self._ending_lease = None
            if now.id != before:
                left = now.remaining_seconds
                self.write("reports lease %.6s (%d s left)", now.id, left, kind="lease")
        elif before is not None:
            self.write("no longer reports lease %.6s", before, kind="lease")
