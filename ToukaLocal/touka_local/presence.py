"""小幫手退到背景：什麼時候顯示、叫出或浮出主視窗（ADR-0312 修訂，2026-11）。

只有判斷，沒有視窗也沒有系統呼叫，CI 的 Linux 也能測。視窗的動作在 ``app.py``，
命名事件在 ``winapi.py``。
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING, Final

from touka_local.service import (
    STATE_EXPOSED,
    STATE_NEEDS_NEW_PAIRING,
    STATE_NOT_TOUKA,
    STATE_PAIRING_CHANGED,
    STATE_TOUKA_OLDER,
    STATE_UNPAIRED,
    STATE_UPGRADE_NEEDED,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

# 只有開機啟動檔帶這個旗標
BACKGROUND_FLAG: Final = "--background"

# 這麼久沒碰滑鼠和鍵盤就算不在（ADR-0353 PR 6b）
AWAY_SECONDS: Final = 600
# Windows 說這次登入連著畫面、沒有鎖（``WTSINFOEX``：第 1 版、``WTSActive``、``UNLOCK``）
_SESSION_IN_USE: Final = (1, 0, 1)

# 同一種狀況消失後又出現，距上次提醒滿這麼久才再提醒（Touka 觸發得到其中幾種）
ATTENTION_COOLDOWN_SECONDS: Final = 600

# 第二個小幫手要怎麼結束
QUIET: Final = "quiet"
SHOWN: Final = "shown"
ALREADY_OPEN: Final = "already_open"

# 每一輪對主視窗做的事
SHOW: Final = "show"
SURFACE: Final = "surface"
NONE: Final = "none"

# 按主視窗的 ×
HIDE: Final = "hide"
MINIMIZE: Final = "minimize"

# 需要人處理的狀況：服務狀態之外的
REASON_OPEN_PAUSED: Final = "open_paused"
REASON_ASKS_PAUSED: Final = "asks_paused"
REASON_RECORDS_UNREADABLE: Final = "records_unreadable"
# Touka 資料夾的權限有問題，而且有可以跑程式的資料夾或租約（ADR-0353 PR 4a）
REASON_TOUKA_FOLDER: Final = "touka_folder"
_ATTENTION_STATES: Final = frozenset(
    {
        STATE_UNPAIRED,
        STATE_NEEDS_NEW_PAIRING,
        STATE_PAIRING_CHANGED,
        STATE_NOT_TOUKA,
        STATE_TOUKA_OLDER,
        STATE_UPGRADE_NEEDED,
        STATE_EXPOSED,
    }
)


def wants_background(argv: Iterable[str]) -> bool:
    """啟動參數裡有沒有開機啟動的旗標；只認完全一樣的寫法。"""
    return BACKGROUND_FLAG in argv


def visible_at_start(*, background: bool, paired: bool, show_ready: bool) -> bool:
    """開機啟動、已經配對、而且之後叫得出來，才不顯示主視窗。"""
    return not (background and paired and show_ready)


def second_instance(*, background: bool, signal: Callable[[], bool]) -> str:
    """已經有一個小幫手在跑時，這一個怎麼結束。

    自己打開的才通知第一個叫出主視窗；開機啟動的連通知都不發，安靜結束。
    """
    if background:
        return QUIET
    return SHOWN if signal() else ALREADY_OPEN


def is_away(
    idle: Callable[[], float | None],
    usual_desk: Callable[[], bool],
    session: Callable[[], tuple[int, int, int] | None],
) -> bool:
    """人不在電腦前：太久沒動，或螢幕鎖著、沒連著；查不到也算。``idle`` 是幾秒沒動。

    兩個都要問：鎖定畫面還沒叫出密碼框時，收鍵盤的可能仍是平常的桌面；問系統管理員密碼時沒有鎖。
    """
    try:
        seconds = idle()
        return (
            seconds is None
            or seconds >= AWAY_SECONDS
            or not usual_desk()
            or session() != _SESSION_IN_USE
        )
    except OSError:
        return True


def attention_reasons(
    *,
    state: str,
    open_paused: bool,
    asks_paused: bool,
    records_readable: bool,
    folder_problem: bool,
) -> frozenset[str]:
    """目前需要人處理的狀況。連不上 Touka 是平常的事，不算。"""
    reasons = {state} & _ATTENTION_STATES
    if open_paused:
        reasons.add(REASON_OPEN_PAUSED)
    if asks_paused:
        reasons.add(REASON_ASKS_PAUSED)
    if not records_readable:
        reasons.add(REASON_RECORDS_UNREADABLE)
    if folder_problem:
        reasons.add(REASON_TOUKA_FOLDER)
    return frozenset(reasons)


class AttentionTracker:
    """狀況剛出現時提醒一次；一直在不再提醒；消失再出現要距上次提醒滿冷卻時間。

    每一輪都要呼叫，主視窗開著時也一樣：開著時出現的狀況算已經提醒過。
    """

    def __init__(
        self, clock: Callable[[], float], cooldown: float = ATTENTION_COOLDOWN_SECONDS
    ) -> None:
        self._clock = clock
        self._cooldown = cooldown
        self._present: frozenset[str] = frozenset()
        self._raised_at: dict[str, float] = {}

    def check(self, reasons: frozenset[str]) -> bool:
        """有沒有該提醒的新狀況。"""
        now = self._clock()
        new = reasons - self._present
        self._present = reasons
        due = [
            reason
            for reason in new
            if reason not in self._raised_at or now - self._raised_at[reason] >= self._cooldown
        ]
        for reason in due:
            self._raised_at[reason] = now
        return bool(due)


def window_action(*, show_requested: bool, attention: bool, withdrawn: bool) -> str:
    """這一輪對主視窗做什麼：有人再開一次就叫出；有新狀況而且收著，就最小化浮出。"""
    if show_requested:
        return SHOW
    if attention and withdrawn:
        return SURFACE
    return NONE


def close_button_action(*, show_ready: bool) -> str:
    """按 ×：叫得出來才收起；叫不出來只最小化，免得小幫手在背景卻再也找不到。"""
    return HIDE if show_ready else MINIMIZE


class NativeDialogs:
    """主視窗的原生對話框開著幾層（ADR-0338）。

    對話框開著時，系統匣的回呼照樣會跑；「結束小幫手」看到有對話框開著，就不再疊一個確認框。
    """

    def __init__(self) -> None:
        self._depth = 0

    @property
    def active(self) -> bool:
        """現在有沒有原生對話框開著。"""
        return self._depth > 0

    @contextmanager
    def showing(self) -> Iterator[None]:
        """包住一個原生對話框；裡面出錯也會清掉，免得「結束小幫手」從此失效。"""
        self._depth += 1
        try:
            yield
        finally:
            self._depth -= 1
