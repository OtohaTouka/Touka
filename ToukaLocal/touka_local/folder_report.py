"""開放名單回報給 Touka 的時機（ADR-0330）。

規則只放在這裡，``service.py`` 只負責接線。只在輪詢的執行緒用，不帶鎖。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from touka_local.run_report import NOT_FOUND, OLD_TOUKA_SECONDS, UNPROCESSABLE

if TYPE_CHECKING:
    from collections.abc import Callable

    from touka_local.fsops import Clock

# 暫停中可能因為隨身碟拔掉而變，所以名單沒變也每隔這麼久送一次；送失敗也等這麼久再試
FOLDER_REPORT_SECONDS: Final = 30.0


def tell_network(send: Callable[[dict[str, Any]], int], told: dict[str, Any]) -> int:
    """送「能不能上網」與工作區做到哪，回狀態碼。

    上一版的 Touka 不收租約那一格（ADR-0398）：拿掉它馬上再送，不能連能不能上網都收不到。
    """
    status, workspace = send(told), told["workspace"]
    if status == UNPROCESSABLE and workspace is not None and "lease" in workspace:
        kept = {name: value for name, value in workspace.items() if name != "lease"}
        status = send({**told, "workspace": kept})
    return status


class FolderReporter:
    """名單變了、這次連線還沒送過、或隔了一陣子才送；送不出去時隔一陣子再試，不是每一輪都送。"""

    def __init__(self, *, clock: Clock) -> None:
        self._clock = clock
        # 這次連線最後送成功的（修改次數, 是否被看見, 工作區設定做得怎麼樣）與時間；
        # None 表示這次連線還沒送成功過
        self._sent: tuple[object, ...] | None = None
        self._sent_at = 0.0
        self._failed_at: float | None = None
        # 上一版的 Touka 沒有收「能不能上網」的入口：等到這時候才再問
        self._network_again_at = 0.0

    def network_due(self) -> bool:
        """送名單之前，要不要先送能不能上網（ADR-0383）。"""
        return self._clock() >= self._network_again_at

    def network_answered(self, status: int) -> None:
        """記下 Touka 怎麼回。"""
        if status == NOT_FOUND:
            self._network_again_at = self._clock() + OLD_TOUKA_SECONDS

    def due(self, *now_is: object) -> bool:
        """這一輪要不要送。"""
        now = self._clock()
        if self._failed_at is not None and now - self._failed_at < FOLDER_REPORT_SECONDS:
            return False
        if self._sent != now_is:
            return True
        return now - self._sent_at >= FOLDER_REPORT_SECONDS

    def record(self, *sent: object, ok: bool) -> None:
        """記下這次送的結果；``sent`` 和 ``due`` 給的同一組。"""
        now = self._clock()
        if ok:
            self._sent = sent
            self._sent_at = now
            self._failed_at = None
        else:
            self._failed_at = now

    def connection_lost(self) -> None:
        """連線斷了或換了配對：重新連上時馬上再送。"""
        self._sent = None
        self._failed_at = None
        self._network_again_at = 0.0
