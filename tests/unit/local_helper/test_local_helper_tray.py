"""系統匣圖示與通知（ADR-0338）。

``tray.py`` 不匯入 tkinter（CI 的 Linux 上不一定有），這裡用假的 root 檢查它送出的 Tcl 指令；
真的圖示在 test_local_helper_real_windows.py。
"""

from __future__ import annotations

import base64
import logging
import re
import struct
from itertools import combinations

import pytest
from touka_local import tray, view
from touka_local.lease import EVENT_ENDING_SOON, LEASE_NO_CONTACT, LeaseStatus
from touka_local.presence import (
    REASON_ASKS_PAUSED,
    REASON_OPEN_PAUSED,
    REASON_RECORDS_UNREADABLE,
    attention_reasons,
)
from touka_local.service import (
    STATE_EXPOSED,
    STATE_NEEDS_NEW_PAIRING,
    STATE_NOT_TOUKA,
    STATE_OFFLINE,
    STATE_ONLINE,
    STATE_PAIRING_CHANGED,
    STATE_STARTING,
    STATE_TOUKA_OLDER,
    STATE_UNPAIRED,
    STATE_UPGRADE_NEEDED,
)
from touka_local.tray import (
    ICON_ALERT,
    ICON_NORMAL,
    MENU,
    STEP_LEASE,
    STEP_QUIT,
    STEP_SHOW,
    STEP_STOP_ALL,
    Tray,
    icon_kind,
)
from touka_local.view import (
    QUIT_LABEL,
    TRAY_LEASE_LABEL,
    TRAY_NOTICE_LIMIT,
    TRAY_OPEN_LABEL,
    TRAY_STOP_ALL_LABEL,
    TRAY_TITLE,
    TRAY_TITLE_LIMIT,
    TRAY_TOOLTIP_LIMIT,
    close_hint_text,
    connection_text,
    lease_confirm_text,
    lease_event_text,
    tray_notice,
    tray_tooltip,
)

STATES = (
    STATE_STARTING,
    STATE_ONLINE,
    STATE_OFFLINE,
    STATE_UNPAIRED,
    STATE_NEEDS_NEW_PAIRING,
    STATE_PAIRING_CHANGED,
    STATE_NOT_TOUKA,
    STATE_TOUKA_OLDER,
    STATE_UPGRADE_NEEDED,
    STATE_EXPOSED,
)
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _attention() -> tuple[str, ...]:
    """presence 會回報的全部狀況：每個狀態加上兩種狀態以外的狀況。"""
    found: set[str] = set()
    for state in STATES:
        found |= attention_reasons(
            state=state,
            open_paused=True,
            asks_paused=True,
            records_readable=False,
            folder_problem=True,
        )
    return tuple(sorted(found))


ATTENTION = _attention()


class _TclError(Exception):
    """代替 tkinter.TclError。"""


class _FakeTk:
    def __init__(self, fail: str | None, error: type[Exception]) -> None:
        self.calls: list[tuple[str, ...]] = []
        self._fail = fail
        self._error = error

    def call(self, *args: str) -> str:
        self.calls.append(args)
        if self._fail is not None and self._fail in args:
            raise self._error
        return ""


class _FakeRoot:
    """tkinter 的 register 回傳「數字＋函式名稱」；這裡照樣做。"""

    def __init__(
        self, fail: str | None = None, error: type[Exception] = _TclError, names: str = ""
    ) -> None:
        self.tk = _FakeTk(fail, error)
        self.registered: list[object] = []
        self._names = names

    def register(self, function) -> str:
        self.registered.append(function)
        return self._names or f"{len(self.registered)}{function.__name__}"


def _image(data: str) -> str:
    return f"image-{tray.ICON_PNG[ICON_ALERT] == data}"


NORMAL_IMAGE = "image-False"
ALERT_IMAGE = "image-True"


def _tray(root: _FakeRoot | None = None) -> tuple[Tray, _FakeRoot, list[str]]:
    root = root or _FakeRoot()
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
            "1_left",
            "-button3",
            "2_right",
        )
    ]
    left, right = root.registered
    left()
    right()
    assert clicks == ["left", "right"]


@pytest.mark.parametrize(
    "name", ["exec calc", "1[exec calc]_left", "1 _left", "1_left;exec calc", "_left", "1_up"]
)
def test_a_command_name_that_could_hide_a_script_turns_the_tray_off(name: str) -> None:
    # systray.tcl 用 uplevel #0 執行按鈕的值；名字不是「數字＋_left／_right」就不交給 Tk
    made, root, _clicks = _tray(_FakeRoot(names=name))
    assert made.create(_image, "提示") is False
    made.update("另一句", ICON_ALERT)
    made.notify("標題", "內容")
    assert root.tk.calls == []


def test_the_command_name_check_keeps_its_planned_pattern() -> None:
    # 邊界測試只看得到「是 re.compile(字面值)」，樣子本身釘在這裡
    assert tray._OWN_COMMAND.pattern == r"\d+_(?:left|right)"
    assert tray._OWN_COMMAND.flags == re.UNICODE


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
    made, root, _clicks = _tray(_FakeRoot(fail="create"))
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
    made, root, _clicks = _tray(_FakeRoot(fail=fail))
    assert made.create(_image, "提示") is True
    made.update("另一句", ICON_ALERT)
    made.notify("標題", "內容")
    assert len(root.tk.calls) == 3


def test_a_failed_update_is_tried_again_and_logged_once(caplog) -> None:
    made, root, _clicks = _tray(_FakeRoot(fail="configure"))
    made.create(_image, "提示")
    with caplog.at_level(logging.WARNING, logger="touka_local.tray"):
        made.update("另一句", ICON_ALERT)
        made.update("另一句", ICON_ALERT)
    assert len(root.tk.calls) == 3
    # 失效不沉默，但每 300 毫秒一輪，不能洗版
    assert len(caplog.records) == 1


def test_other_errors_are_not_swallowed_by_create() -> None:
    # 只接 app.py 給的 Tcl 錯誤；程式寫錯要照樣看得到
    made, _root, _clicks = _tray()

    def broken(_data: str) -> str:
        raise KeyError

    with pytest.raises(KeyError):
        made.create(broken, "提示")


@pytest.mark.parametrize("fail", ["configure", "sysnotify"])
def test_other_errors_are_not_swallowed_later(fail: str) -> None:
    made, _root, _clicks = _tray(_FakeRoot(fail=fail, error=KeyError))
    made.create(_image, "提示")
    with pytest.raises(KeyError):
        made.update("另一句", ICON_ALERT)
        made.notify("標題", "內容")


def test_the_icon_turns_to_alert_while_something_needs_a_person() -> None:
    assert icon_kind(frozenset()) == ICON_NORMAL
    for reason in ATTENTION:
        assert icon_kind(frozenset({reason})) == ICON_ALERT


def test_the_menu_approves_nothing() -> None:
    # 選單不放任何核准或放寬的動作；「結束」先叫出主視窗，確認框才看得到。
    # 開租約只叫出主視窗、跳確認框，要按確定才開（ADR-0353 PR 3c-2）；全部停止只會收回、停下。
    # 兩個中間隔一條線，想緊急停止的人才不會點錯一格
    assert MENU == (
        (TRAY_OPEN_LABEL, (STEP_SHOW,)),
        (TRAY_LEASE_LABEL, (STEP_SHOW, STEP_LEASE)),
        ("", ()),
        (TRAY_STOP_ALL_LABEL, (STEP_STOP_ALL,)),
        ("", ()),
        (QUIT_LABEL, (STEP_SHOW, STEP_QUIT)),
    )


@pytest.mark.parametrize("state", STATES)
def test_the_tooltip_names_the_helper_and_its_state(state: str) -> None:
    text = tray_tooltip(state, frozenset())
    assert text.startswith(f"{TRAY_TITLE}：")
    assert "需要你看一下" not in text


@pytest.mark.parametrize("state", [STATE_STARTING, STATE_ONLINE, STATE_OFFLINE])
def test_short_states_reuse_the_main_window_words(state: str) -> None:
    assert tray_tooltip(state, frozenset()) == f"{TRAY_TITLE}：{connection_text(state)}"


@pytest.mark.parametrize(
    ("state", "short"),
    [
        (STATE_UPGRADE_NEEDED, "版本對不上"),
        (STATE_EXPOSED, "為了安全已停止服務"),
        # 主視窗那句多了先確認 Touka 在跑的提醒（ADR-0353）
        (STATE_UNPAIRED, "尚未配對"),
        (STATE_TOUKA_OLDER, "對方不認得這一版小幫手"),
    ],
)
def test_long_states_get_a_short_tooltip(state: str, short: str) -> None:
    assert tray_tooltip(state, frozenset({state})) == f"{TRAY_TITLE}：{short}"


@pytest.mark.parametrize(
    "reason", [REASON_OPEN_PAUSED, REASON_RECORDS_UNREADABLE, REASON_ASKS_PAUSED]
)
@pytest.mark.parametrize("state", [STATE_ONLINE, STATE_UPGRADE_NEEDED])
def test_other_conditions_ask_for_a_look(state: str, reason: str) -> None:
    own = frozenset({state}) if state in ATTENTION else frozenset()
    text = tray_tooltip(state, own | {reason})
    assert text == f"{tray_tooltip(state, own)}，需要你看一下"


def test_an_unknown_state_is_not_shown_as_is() -> None:
    # 狀態字串不直接顯示：只顯示表裡寫死的字
    assert "made-up-state" not in tray_tooltip("made-up-state", frozenset())


def _every_reason_set() -> list[frozenset[str]]:
    return [
        frozenset(group)
        for size in range(len(ATTENTION) + 1)
        for group in combinations(ATTENTION, size)
    ]


_OPEN_LEASE = LeaseStatus(end=0, remaining=7 * 24 * 3600, paused=())
_PAUSED_LEASE = LeaseStatus(end=0, remaining=7 * 24 * 3600, paused=(LEASE_NO_CONTACT,))


def test_every_tooltip_fits_the_windows_limit() -> None:
    # Windows 的提示框最多 127 個字元，多的會被切掉
    assert TRAY_TOOLTIP_LIMIT == 127
    for state in STATES:
        for reasons in _every_reason_set():
            for lease in (None, _OPEN_LEASE, _PAUSED_LEASE):
                assert len(tray_tooltip(state, reasons, lease)) <= TRAY_TOOLTIP_LIMIT


def test_the_tooltip_shows_an_open_lease() -> None:
    """主視窗平常收著，7 天裡要看得出租約還開著（對抗式 DEV-A）。"""
    plain = tray_tooltip(STATE_ONLINE, frozenset())
    assert tray_tooltip(STATE_ONLINE, frozenset(), _OPEN_LEASE) == f"{plain}，租約開著"
    assert tray_tooltip(STATE_ONLINE, frozenset(), _PAUSED_LEASE) == f"{plain}，租約暫停中"


def test_the_lease_confirm_names_the_folders() -> None:
    assert "（目前沒有）" in lease_confirm_text([], [], replacing=False)
    text = lease_confirm_text([(f"Work/Run{i}", True, True) for i in range(7)], [], replacing=True)
    assert "・Work/Run4\n・另外還有 2 個\n" in text
    assert "Run5" not in text
    assert "會換成新的，重新算 7 天。靈魂正在跑的程式會全部停掉" in text
    assert "正在跑的程式也會停" in (lease_event_text(EVENT_ENDING_SOON) or "")
    assert "會換成新的" not in lease_confirm_text([], [], replacing=False)
    assert "之後的版本" not in text, "這一版就會跑"


def test_the_lease_confirm_keeps_its_buttons_on_the_screen() -> None:
    """很長的路徑截短、看不見的字元換成記號，確認框才不會把按鈕推出畫面。"""
    long = ("Work/" + "x" * 5000 + "/end\u202e", False, False)
    text = lease_confirm_text([long], [], replacing=False)
    assert max(len(line) for line in text.split("\n")) < 100
    assert "end⍰（不能上網）（現在暫停）" in text


def test_the_lease_confirm_names_paused_folders_too() -> None:
    """暫停的之後會恢復，租約照樣涵蓋它；Touka 回報的掛載位置就能讓它暫停（對抗式 DEV-B）。"""
    folders = [("Work/a", False, True), ("Work/b", True, True), ("Work/c", True, False)]
    text = lease_confirm_text(folders, [], replacing=False)
    assert "・Work/a（現在暫停）\n・Work/b\n・Work/c（不能上網）\n" in text


def test_the_lease_confirm_says_what_is_not_stopped() -> None:
    """隔離環境擋不住的，人按確定之前就要看到（ADR-0353 PR 4c-1）。"""
    text = lease_confirm_text([], [], replacing=False)
    for said in (
        "上網",
        "同一個網路的其他裝置",
        "顯示卡",
        "環境變數",
        "你裝的程式",
        "最近開過的檔案",
        "最多還會跑 10 分鐘",
    ):
        assert said in text
    assert "像金鑰" not in text


@pytest.mark.parametrize(
    "name",
    [
        "AWS_ACCESS_KEY_ID",
        "DATABASE_URL",
        "MONGODB_URI",
        "SENTRY_DSN",
        "AZURE_STORAGE_CONNECTION_STRING",
        "AZURE_STORAGE_SAS",
        "SLACK_WEBHOOK_URL",
        "DB_PASS",
        "PGPASSFILE",
        "GPG_PASSPHRASE",
        "GitHubPat",
        "SESSION_COOKIE",
        "MY_JWT",
        "HTTPS_PROXY",
        "PIP_INDEX_URL",
    ],
)
def test_names_that_usually_hold_a_secret_are_listed(name: str) -> None:
    assert name in lease_confirm_text([], [name], replacing=False)


def test_the_variables_of_windows_itself_are_not_listed() -> None:
    """平常的電腦不該每次都跳一串出來，那樣沒有人會看。"""
    names = ["Path", "PATHEXT", "TEMP", "TMP", "OS", "ComSpec", "windir", "PSModulePath"]
    names += ["DriverData", "USERNAME", "OneDrive", "NUMBER_OF_PROCESSORS"]
    names += ["PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER", "PROCESSOR_LEVEL"]
    assert "像金鑰" not in lease_confirm_text([], names, replacing=False)


def test_the_lease_confirm_names_variables_that_look_like_keys() -> None:
    """籠子裡的程式可能讀得到環境變數：像金鑰的列出名稱，值從頭到尾沒有讀。"""
    names = ["Path", "OPENAI_API_KEY", "TEMP", "GITHUB_PAT", "my_password", "PATHEXT", "Hf_Token"]
    text = lease_confirm_text([], names, replacing=False)
    assert "：\n・OPENAI_API_KEY\n・GITHUB_PAT\n・my_password\n・Hf_Token\n" in text
    assert "Path" not in text and "TEMP" not in text


def test_many_or_odd_variable_names_stay_short() -> None:
    names = [f"KEY_{n}" for n in range(9)]
    text = lease_confirm_text([], names, replacing=False)
    assert "・KEY_4\n・另外還有 4 個\n" in text
    assert "KEY_5" not in text
    text = lease_confirm_text([], ["SECRET_" + "x" * 5000 + "\u202e\n1"], replacing=False)
    assert max(len(line) for line in text.split("\n")) < 100
    assert "\u202e" not in text


def test_names_that_cannot_be_read_are_not_passed_over() -> None:
    assert "讀不到環境變數的名稱" in lease_confirm_text([], None, replacing=False)


def test_the_tray_confirm_reads_word_for_word_as_before() -> None:
    """有一段和「開放資料夾」視窗順便開租約共用（ADR-0398）：抽出去之後，這裡一字不差。"""
    text = lease_confirm_text([("Work/a", True, False)], ["OPENAI_API_KEY"], replacing=True)
    assert text == (
        "要開始 7 天的租約嗎？\n\n"
        "開了之後，靈魂可以透過 Touka，在你開放成「可以跑程式」的資料夾裡跑程式，"
        "這 7 天裡新開放的也算。現在有：\n"
        "・Work/a（不能上網）\n\n"
        "主視窗勾了「照 Touka 的模式核准」時，Touka 放行的指令不會再問你；沒勾就每個都跳視窗。\n\n"
        "那些程式在隔離環境裡跑，改不到你其他的資料夾，但擋不住：\n"
        "・上網，包括把那個資料夾裡的東西傳出去，也可能連得到同一個網路的其他裝置"
        "（標「不能上網」的除外）\n"
        "・佔用處理器、顯示卡和磁碟空間\n"
        "・讀環境變數，以及 Windows 和你裝的程式存在登錄檔裡的設定與使用紀錄"
        "（例如最近開過的檔案、「執行」打過的指令）\n"
        "・解除配對之後，正在跑的最多還會跑 10 分鐘\n\n"
        "環境變數裡，這幾個名稱像金鑰或密碼（只看名稱，沒有讀內容）：\n"
        "・OPENAI_API_KEY\n"
        "是的話，先移到別的地方再開。\n\n"
        "7 天後自動結束，隨時可以從系統匣收回。\n\n"
        "現在開著的租約會換成新的，重新算 7 天。"
        "靈魂正在跑的程式會全部停掉，不會自己接著跑。"
    )


def test_every_notice_fits_the_windows_limits() -> None:
    assert (TRAY_TITLE_LIMIT, TRAY_NOTICE_LIMIT) == (63, 255)
    assert len(TRAY_TITLE) <= TRAY_TITLE_LIMIT
    for reasons in _every_reason_set()[1:]:
        assert len(tray_notice(reasons)) <= TRAY_NOTICE_LIMIT


def test_the_notice_lists_every_reason_in_a_fixed_order() -> None:
    reasons = frozenset({REASON_RECORDS_UNREADABLE, STATE_EXPOSED})
    assert tray_notice(reasons) == (
        "需要你處理：為了安全已停止服務、有紀錄檔讀不懂。打開小幫手看說明。"
    )
    assert tray_notice(frozenset({STATE_UNPAIRED})) == (
        "需要你處理：尚未配對。打開小幫手看說明。"
        "先確認 Touka 真的在跑；配對碼只貼 Touka 設定頁產生的，不要貼聊天裡給的。"
    )


def test_a_version_notice_warns_about_commands_from_chat() -> None:
    # Touka 觸發得到「版本對不上」，也能在聊天裡貼假的安裝指令
    text = tray_notice(frozenset({STATE_UPGRADE_NEEDED}))
    assert text.startswith("需要你處理：版本對不上。")
    assert "GitHub" in text
    assert "聊天" in text


def test_every_condition_has_its_own_words_in_the_notice() -> None:
    # 狀況和順序表要一一對上，少一個就會變成空的通知
    assert set(view._TRAY_ORDER) == set(ATTENTION)
    for reason in ATTENTION:
        words = view._tray_words(reason)
        assert words
        assert words in tray_notice(frozenset({reason}))
        assert reason not in tray_notice(frozenset({reason}))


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


@pytest.mark.parametrize("state", [STATE_NEEDS_NEW_PAIRING, STATE_PAIRING_CHANGED])
def test_asking_for_a_new_pairing_warns_where_codes_come_from(state: str) -> None:
    """冒充 Touka 的程式也能讓小幫手說「要重新配對」：提醒只貼 Touka 設定頁產生的配對碼。"""
    notice = tray_notice(frozenset({state}))
    assert "要重新配對" in notice
    assert "配對碼只貼 Touka 設定頁產生的" in notice
    assert "配對碼只貼" not in tray_notice(frozenset({STATE_NOT_TOUKA}))
    assert "只貼設定頁產生的" in connection_text(state)


@pytest.mark.parametrize("state", [STATE_NEEDS_NEW_PAIRING, STATE_PAIRING_CHANGED, STATE_UNPAIRED])
def test_every_pairing_notice_asks_to_check_touka_first(state: str) -> None:
    """「尚未配對」也是：權杖被拒的回覆沒有章，別的程式說得出來（ADR-0353）。"""
    notice = tray_notice(frozenset({state}))
    assert "先確認 Touka 真的在跑" in notice
    assert notice.index("先確認 Touka 真的在跑") < notice.index("配對碼只貼")
