"""系統匣圖示與通知（ADR-0338）。

``tray.py`` 不匯入 tkinter（CI 的 Linux 上不一定有），這裡用假的 root 檢查它送出的 Tcl 指令；
真的圖示在 test_local_helper_real_windows.py。
"""

from __future__ import annotations

import base64
import struct
from itertools import combinations

import pytest
from touka_local import tray, view
from touka_local.presence import REASON_OPEN_PAUSED, REASON_RECORDS_UNREADABLE
from touka_local.service import (
    STATE_EXPOSED,
    STATE_OFFLINE,
    STATE_ONLINE,
    STATE_STARTING,
    STATE_UNPAIRED,
    STATE_UPGRADE_NEEDED,
)
from touka_local.tray import ICON_ALERT, ICON_NORMAL, MENU, STEP_QUIT, STEP_SHOW, Tray, icon_kind
from touka_local.view import (
    QUIT_LABEL,
    TRAY_NOTICE_LIMIT,
    TRAY_OPEN_LABEL,
    TRAY_TITLE,
    TRAY_TITLE_LIMIT,
    TRAY_TOOLTIP_LIMIT,
    close_hint_text,
    connection_text,
    tray_notice,
    tray_tooltip,
)

STATES = (
    STATE_STARTING,
    STATE_ONLINE,
    STATE_OFFLINE,
    STATE_UNPAIRED,
    STATE_UPGRADE_NEEDED,
    STATE_EXPOSED,
)
ATTENTION = (
    STATE_UNPAIRED,
    STATE_UPGRADE_NEEDED,
    STATE_EXPOSED,
    REASON_OPEN_PAUSED,
    REASON_RECORDS_UNREADABLE,
)
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class _TclError(Exception):
    """代替 tkinter.TclError。"""


class _FakeTk:
    def __init__(self, fail: str | None) -> None:
        self.calls: list[tuple[str, ...]] = []
        self._fail = fail

    def call(self, *args: str) -> str:
        self.calls.append(args)
        if self._fail is not None and self._fail in args:
            raise _TclError
        return ""


class _FakeRoot:
    def __init__(self, fail: str | None = None) -> None:
        self.tk = _FakeTk(fail)
        self.registered: list[object] = []

    def register(self, function: object) -> str:
        self.registered.append(function)
        return f"cmd{len(self.registered)}"


def _image(data: str) -> str:
    return f"image-{tray.ICON_PNG[ICON_ALERT] == data}"


NORMAL_IMAGE = "image-False"
ALERT_IMAGE = "image-True"


def _tray(fail: str | None = None) -> tuple[Tray, _FakeRoot, list[str]]:
    root = _FakeRoot(fail)
    clicks: list[str] = []
    made = Tray(
        root,
        (_TclError,),
        on_left=lambda: clicks.append("left"),
        on_right=lambda: clicks.append("right"),
    )
    return made, root, clicks


def test_create_puts_one_icon_with_both_buttons() -> None:
    made, root, clicks = _tray()
    assert made.create(_image, "提示") is True
    assert root.tk.calls == [
        (
            "tk",
            "systray",
            "create",
            "-image",
            NORMAL_IMAGE,
            "-text",
            "提示",
            "-button1",
            "cmd1",
            "-button3",
            "cmd2",
        )
    ]
    left, right = root.registered
    left()
    right()
    assert clicks == ["left", "right"]


def test_the_icons_are_small_pngs() -> None:
    for data in tray.ICON_PNG.values():
        raw = base64.b64decode(data, validate=True)
        assert raw.startswith(PNG_SIGNATURE)
        width, height = struct.unpack(">II", raw[16:24])
        assert (width, height) == (32, 32)
    assert tray.ICON_PNG[ICON_NORMAL] != tray.ICON_PNG[ICON_ALERT]


def test_update_only_talks_to_tk_when_something_changed() -> None:
    made, root, _clicks = _tray()
    made.create(_image, "提示")
    made.update("提示", ICON_NORMAL)
    assert len(root.tk.calls) == 1
    made.update("提示", ICON_ALERT)
    made.update("提示", ICON_ALERT)
    made.update("另一句", ICON_ALERT)
    made.update("另一句", ICON_NORMAL)
    assert root.tk.calls[1:] == [
        ("tk", "systray", "configure", "-image", ALERT_IMAGE, "-text", "提示"),
        ("tk", "systray", "configure", "-image", ALERT_IMAGE, "-text", "另一句"),
        ("tk", "systray", "configure", "-image", NORMAL_IMAGE, "-text", "另一句"),
    ]


def test_notify_sends_the_title_and_message() -> None:
    made, root, _clicks = _tray()
    made.create(_image, "提示")
    made.notify("標題", "內容")
    assert root.tk.calls[-1] == ("tk", "sysnotify", "標題", "內容")


def test_a_failed_create_turns_the_tray_off_quietly() -> None:
    made, root, _clicks = _tray(fail="create")
    assert made.create(_image, "提示") is False
    made.update("另一句", ICON_ALERT)
    made.notify("標題", "內容")
    assert len(root.tk.calls) == 1


def test_a_failed_image_turns_the_tray_off_quietly() -> None:
    made, root, _clicks = _tray()

    def broken(_data: str) -> str:
        raise _TclError

    assert made.create(broken, "提示") is False
    made.update("另一句", ICON_ALERT)
    made.notify("標題", "內容")
    assert root.tk.calls == []


@pytest.mark.parametrize("fail", ["configure", "sysnotify"])
def test_tk_errors_after_create_never_escape(fail: str) -> None:
    made, root, _clicks = _tray(fail=fail)
    assert made.create(_image, "提示") is True
    made.update("另一句", ICON_ALERT)
    made.notify("標題", "內容")
    assert len(root.tk.calls) == 3


def test_a_failed_update_is_tried_again_next_round() -> None:
    made, root, _clicks = _tray(fail="configure")
    made.create(_image, "提示")
    made.update("另一句", ICON_ALERT)
    made.update("另一句", ICON_ALERT)
    assert len(root.tk.calls) == 3


def test_other_errors_are_not_swallowed() -> None:
    # 只接 app.py 給的 Tcl 錯誤；程式寫錯要照樣看得到
    made, _root, _clicks = _tray()

    def broken(_data: str) -> str:
        raise KeyError

    with pytest.raises(KeyError):
        made.create(broken, "提示")


def test_the_icon_turns_to_alert_while_something_needs_a_person() -> None:
    assert icon_kind(frozenset()) == ICON_NORMAL
    for reason in ATTENTION:
        assert icon_kind(frozenset({reason})) == ICON_ALERT


def test_the_menu_only_opens_and_quits() -> None:
    # 選單不放任何核准或放寬的動作；「結束」先叫出主視窗，確認框才看得到
    assert MENU == ((TRAY_OPEN_LABEL, (STEP_SHOW,)), (QUIT_LABEL, (STEP_SHOW, STEP_QUIT)))


@pytest.mark.parametrize("state", STATES)
def test_the_tooltip_names_the_helper_and_its_state(state: str) -> None:
    text = tray_tooltip(state, frozenset())
    assert text.startswith(f"{TRAY_TITLE}：")
    assert "需要你看一下" not in text


@pytest.mark.parametrize("state", [STATE_STARTING, STATE_ONLINE, STATE_OFFLINE, STATE_UNPAIRED])
def test_short_states_reuse_the_main_window_words(state: str) -> None:
    assert tray_tooltip(state, frozenset()) == f"{TRAY_TITLE}：{connection_text(state)}"


@pytest.mark.parametrize(
    ("state", "short"),
    [(STATE_UPGRADE_NEEDED, "版本對不上"), (STATE_EXPOSED, "為了安全已停止服務")],
)
def test_long_states_get_a_short_tooltip(state: str, short: str) -> None:
    assert tray_tooltip(state, frozenset({state})) == f"{TRAY_TITLE}：{short}"


@pytest.mark.parametrize("reason", [REASON_OPEN_PAUSED, REASON_RECORDS_UNREADABLE])
def test_other_conditions_ask_for_a_look(reason: str) -> None:
    text = tray_tooltip(STATE_ONLINE, frozenset({reason}))
    assert text == f"{TRAY_TITLE}：{connection_text(STATE_ONLINE)}，需要你看一下"


def _every_reason_set() -> list[frozenset[str]]:
    return [
        frozenset(group)
        for size in range(len(ATTENTION) + 1)
        for group in combinations(ATTENTION, size)
    ]


def test_every_tooltip_fits_the_windows_limit() -> None:
    # Windows 的提示框最多 127 個字元，多的會被切掉
    assert TRAY_TOOLTIP_LIMIT == 127
    for state in STATES:
        for reasons in _every_reason_set():
            assert len(tray_tooltip(state, reasons)) <= TRAY_TOOLTIP_LIMIT


def test_every_notice_fits_the_windows_limits() -> None:
    assert (TRAY_TITLE_LIMIT, TRAY_NOTICE_LIMIT) == (63, 255)
    assert len(TRAY_TITLE) <= TRAY_TITLE_LIMIT
    for reasons in _every_reason_set()[1:]:
        assert len(tray_notice(reasons)) <= TRAY_NOTICE_LIMIT


def test_the_notice_lists_every_reason_in_a_fixed_order() -> None:
    reasons = frozenset({REASON_RECORDS_UNREADABLE, STATE_UPGRADE_NEEDED})
    assert tray_notice(reasons) == "需要你處理：版本對不上、有紀錄檔讀不懂。打開小幫手看說明。"
    assert tray_notice(frozenset({STATE_UNPAIRED})) == (
        f"需要你處理：{connection_text(STATE_UNPAIRED)}。打開小幫手看說明。"
    )


def test_every_condition_has_short_words() -> None:
    for reason in ATTENTION:
        words = tray_notice(frozenset({reason}))
        assert reason not in words
        assert "{" not in words


def test_the_close_hint_mentions_the_icon_only_when_it_exists() -> None:
    for show_ready in (True, False):
        without = close_hint_text(show_ready=show_ready, tray_ready=False)
        with_icon = close_hint_text(show_ready=show_ready, tray_ready=True)
        assert "右下角" not in without
        assert with_icon.startswith(without)
        assert "右下角的小幫手圖示" in with_icon
    # 圖示建不起來時，和 0.6.0 一字不差
    assert close_hint_text(show_ready=True, tray_ready=False) == view._CLOSE_HINT_HIDE
    assert close_hint_text(show_ready=False, tray_ready=False) == view._CLOSE_HINT_MINIMIZE
