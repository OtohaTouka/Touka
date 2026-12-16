"""系統匣圖示與通知（ADR-0338）。

小幫手能力邊界的唯一窄例外：只有這個檔可以碰 Tcl 直譯器，而且只准 ``tk systray`` 與
``tk sysnotify``，寫法由 ``tests/lint/test_touka_local_boundary.py`` 釘住。給人看的字都在
``view.py``，視窗的動作在 ``app.py``；這裡不匯入 tkinter（CI 的 Linux 上不一定有）。

圖示建不起來（Tcl 出錯、Tk 太舊沒有 ``tk systray``、按鈕的指令名稱不對）時整個系統匣不做事，
其他行為和沒有系統匣時一樣；之後的每個動作都接住 Tcl 錯誤，不會擋到主視窗。
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any, Final, Protocol

from touka_local.view import QUIT_LABEL, TRAY_LEASE_LABEL, TRAY_OPEN_LABEL, TRAY_STOP_ALL_LABEL

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

# tkinter 註冊的指令名稱是「數字＋函式名稱」。systray.tcl 用 uplevel #0 執行按鈕的值，
# 名稱只要不是這個樣子（例如函式名稱被換成含 [ ] 或空白的字），就可能藏著 Tcl 腳本
_OWN_COMMAND: Final = re.compile(r"\d+_(?:left|right)")

ICON_NORMAL: Final = "normal"
ICON_ALERT: Final = "alert"
# 32x32 PNG：藍底白 T、紅底白驚嘆號
ICON_PNG: Final = {
    ICON_NORMAL: (
        "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAAAX0lEQVR42mNgwAJUk1//pwVmIARoZTFRDqGX5VgdQW/LMR"
        "wxoA4YKMvhjhi0DqA2GHXAqAOGngPwYVItoXo5MOqAUQeMOmDUAaMOGHXAsGkZD56OyYB3zQZF53SguucALCqD8w29cxoA"
        "AAAASUVORK5CYII="
    ),
    ICON_ALERT: (
        "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAAAWklEQVR42mNgwALuqKn9pwVmIARoZTFRDqGX5VgdQW/LMR"
        "wxoA4gRyMuQJYjRh0w6oBRB4w6YNQBow4Ykg6gapU8JB0wmgZGHTC8HDDaLxgUXbNB0TkdqO45AEQPERAUPjg9AAAAAElF"
        "TkSuQmCC"
    ),
}

# 選單不核准、不放寬任何事。「結束」先叫出主視窗，確認框和說明才看得到。
# 開租約只叫出主視窗、跳確認框，按確定才開；全部停止只會收回、停下（ADR-0353 PR 3c-2）。
# 沒有名稱的是分隔線：想緊急停止的人不會點錯一格變成開租約
STEP_SHOW: Final = "show"
STEP_LEASE: Final = "lease"
STEP_STOP_ALL: Final = "stop_all"
STEP_QUIT: Final = "quit"
MENU: Final = (
    (TRAY_OPEN_LABEL, (STEP_SHOW,)),
    (TRAY_LEASE_LABEL, (STEP_SHOW, STEP_LEASE)),
    ("", ()),
    (TRAY_STOP_ALL_LABEL, (STEP_STOP_ALL,)),
    ("", ()),
    (QUIT_LABEL, (STEP_SHOW, STEP_QUIT)),
)


class TrayRoot(Protocol):
    """``tk.Tk`` 裡這裡用到的部分；測試用假的。"""

    tk: Any

    def register(self, func: Callable[[], None]) -> str:
        """把 Python 函式註冊成 Tcl 指令，回傳指令名稱。"""
        ...


class TrayView(Protocol):
    """主視窗用到的系統匣；測試注入假的。"""

    def create(self, make_image: Callable[[str], object], tooltip: str) -> bool:
        """建立圖示，建不起來回 False。"""
        ...

    def update(self, tooltip: str, icon: str) -> None:
        """換提示文字與圖示。"""
        ...

    def notify(self, title: str, message: str) -> None:
        """Windows 通知。"""
        ...


class UnsafeCommandError(Exception):
    """按鈕的指令名稱不是小幫手自己的方法。"""


def _checked(name: str) -> str:
    """按鈕的值交給 Tk 之前再核對一次：只放行「數字＋_left／_right」。"""
    if not _OWN_COMMAND.fullmatch(name):
        raise UnsafeCommandError
    return name


def icon_kind(reasons: frozenset[str]) -> str:
    """有需要人處理的狀況就用提醒樣式。"""
    return ICON_ALERT if reasons else ICON_NORMAL


class Tray:
    """右下角的系統匣圖示。"""

    def __init__(
        self,
        root: TrayRoot,
        errors: tuple[type[Exception], ...],
        *,
        on_left: Callable[[], None],
        on_right: Callable[[], None],
    ) -> None:
        self._root = root
        self._errors = errors
        self._on_left = on_left
        self._on_right = on_right
        # Python 回收圖片物件時 Tcl 的圖也會被刪，要一直留著
        self._images: dict[str, object] = {}
        self._shown: tuple[str, str] | None = None
        # 換圖示失敗時每輪都會再試；紀錄只寫第一次
        self._update_failed = False

    def create(self, make_image: Callable[[str], object], tooltip: str) -> bool:
        """建立圖示；建不起來回 False，之後的動作都不做。"""
        try:
            self._images = {kind: make_image(data) for kind, data in ICON_PNG.items()}
            self._root.tk.call(
                "tk",
                "systray",
                "create",
                "-image",
                self._images[ICON_NORMAL],
                "-text",
                tooltip,
                "-button1",
                _checked(self._root.register(self._left)),
                "-button3",
                _checked(self._root.register(self._right)),
            )
        except self._errors:
            logger.warning(
                "the tray icon could not be created; the helper runs without it", exc_info=True
            )
            return False
        except UnsafeCommandError:
            logger.warning("a tray button command name looked unsafe; the tray is off")
            return False
        self._shown = (tooltip, ICON_NORMAL)
        return True

    def update(self, tooltip: str, icon: str) -> None:
        """換提示文字與圖示；都沒變就不呼叫 Tk。"""
        if self._shown is None or self._shown == (tooltip, icon):
            return
        try:
            self._root.tk.call(
                "tk", "systray", "configure", "-image", self._images[icon], "-text", tooltip
            )
        except self._errors:
            if not self._update_failed:
                logger.warning("the tray icon could not be updated", exc_info=True)
            self._update_failed = True
            return
        self._update_failed = False
        self._shown = (tooltip, icon)

    def notify(self, title: str, message: str) -> None:
        """Windows 通知；要先有圖示才發得出去。"""
        if self._shown is None:
            return
        try:
            self._root.tk.call("tk", "sysnotify", title, message)
        except self._errors:
            logger.warning("the tray notification could not be shown", exc_info=True)

    def _left(self) -> None:
        self._on_left()

    def _right(self) -> None:
        self._on_right()
