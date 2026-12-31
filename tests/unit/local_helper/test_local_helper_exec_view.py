"""開放成可以跑程式時給你看的文字（ADR-0353 PR 3b）：走訪清單與使用守則。"""

from __future__ import annotations

import pytest
from touka_local.cage_folder import new_cage_name
from touka_local.cage_watch import MAX_UNNAMED, WORD_NEW, WORD_STOPPED, Finding
from touka_local.cages import CLOSING, MAKING, READY, SPENT, WHOLE_FOLDER, Cage
from touka_local.executable_scan import MAX_SHOWN_PER_KIND, AutoRunItem, ScanResult
from touka_local.view import (
    EXEC_RESTORE_HINT,
    EXEC_SCAN_TITLE,
    EXEC_SCAN_TITLE_PLAIN,
    TRAY_NOTICE_LIMIT,
    WATCH_LABEL,
    cage_left_text,
    cage_state_text,
    drive_text,
    exec_confirm_rules,
    exec_progress_text,
    exec_scan_text,
    finding_rest_text,
    finding_text,
    open_stopped_text,
    opening_text,
    refusal_text,
    scan_refused_text,
    watch_event_text,
    watch_stopped_text,
)


def _scan(**changes) -> ScanResult:
    values = {
        "path": "D:\\AI\\ComfyUI",
        "finished_at": 1.0,
        "entries_seen": 12,
        "auto_run": (),
        "secrets": (),
        "special_acl": (),
        "odd_names": (),
    }
    values.update(changes)
    return ScanResult(**values)


def _item(rel: str, **changes) -> AutoRunItem:
    return AutoRunItem(rel, "x", **changes)


def test_an_empty_scan_says_nothing_was_found() -> None:
    text = exec_scan_text(_scan())
    assert "D:\\AI\\ComfyUI" in text
    assert "看過 12 項" in text
    assert text.count("沒有") == 4


def test_each_kind_is_listed_under_its_own_heading() -> None:
    text = exec_scan_text(
        _scan(
            auto_run=(_item(".git\\hooks\\post-checkout"),),
            secrets=(".env",),
            special_acl=("shared",),
            odd_names=("a\u200bb.txt",),
        )
    )
    for heading in ("會用你的身分自動執行", "像金鑰", "權限特殊", "名稱有看不見"):
        assert heading in text
    assert ".git\\hooks\\post-checkout" in text
    assert ".env" in text
    assert "a\u200bb.txt" not in text
    assert "a\u2370b.txt" in text


def test_long_lists_are_cut_with_a_count() -> None:
    many = tuple(f"k{i}.pem" for i in range(MAX_SHOWN_PER_KIND + 5))
    text = exec_scan_text(_scan(secrets=many))
    assert f"k{MAX_SHOWN_PER_KIND - 1}.pem" in text
    assert f"k{MAX_SHOWN_PER_KIND}.pem" not in text
    assert "另有 5 筆" in text


def test_the_rules_you_must_follow_are_spelled_out() -> None:
    for words in (
        "不要用你自己的身分執行",
        "交給靈魂跑",
        "VS Code",
        "重要的檔案",
        "git",
        "開機啟動",
        "排程",
    ):
        assert words in exec_confirm_rules(online=True)
        assert words in exec_confirm_rules(online=False)


def test_the_rules_say_whether_it_can_go_online_this_time() -> None:
    """重新開放的會照舊關著，要照這一次的寫（ADR-0383）；關著的說之後在哪裡打開（ADR-0384）。"""
    online, offline = exec_confirm_rules(online=True), exec_confirm_rules(online=False)
    assert "開放後裡面的程式可以上網" in online
    assert "開放後裡面的程式不能上網" in offline
    assert "在 Touka 的設定頁改，再到小幫手按同意" in offline
    assert "先拿掉，再開放一次" not in offline
    assert "可以上網，也就傳得出去" not in offline
    # 真機實測：Windows 把網路設成公用時，連得到路由器
    assert ("裡面的程式也可能連得到同一個網路的其他裝置" in online, "同一個網路" in offline) == (
        True,
        False,
    )
    assert "{" not in online + offline


def test_progress_is_a_plain_count() -> None:
    assert exec_progress_text(1234) == "正在檢查裡面的東西：已看過 1,234 項"


def test_a_refusal_names_the_first_place_it_met() -> None:
    text = scan_refused_text("hard_link", "venv\\Lib\\x\u200b.pyd")
    assert text.startswith("沒有開放：裡面有硬連結")
    assert "venv\\Lib\\x⍰.pyd" in text
    assert scan_refused_text("cancelled", "") == "沒有開放：已取消"


def test_the_rules_cover_anything_that_points_into_the_folder() -> None:
    for words in ("環境變數", "設定", "捷徑"):
        assert words in exec_confirm_rules(online=True)
        assert words in exec_confirm_rules(online=False)


def test_an_ordinary_open_has_its_own_title() -> None:
    assert "可以跑程式" in EXEC_SCAN_TITLE
    assert "可以跑程式" not in EXEC_SCAN_TITLE_PLAIN


def test_refusals_from_the_review_have_their_own_words() -> None:
    assert "可以跑程式" not in refusal_text("hard_link")
    assert "重設紀錄" not in refusal_text("records_readable")
    assert "subst" in refusal_text("not_real_place")


# --- 設權限與收回之後（ADR-0353 PR 4b）---


def test_progress_names_the_item_it_is_on() -> None:
    text = opening_text(1234, "venv\\x\u200b.pyd")
    assert "已處理 1,234 項" in text
    assert "venv\\x⍰.pyd" in text
    assert "重開小幫手" in text


def test_tidying_the_old_cage_first_does_not_look_stuck() -> None:
    text = opening_text(0, "")
    assert "先整理上一次留下的東西" in text
    assert "⟦" not in text


def test_stopping_says_how_much_changed_and_where_to_read_more() -> None:
    assert open_stopped_text("in_use", "a.txt", 0) == scan_refused_text("in_use", "a.txt")
    text = open_stopped_text("in_use", "a.txt", 5)
    assert text.startswith(scan_refused_text("in_use", "a.txt"))
    assert "5 項已經改成只有你能用" in text
    assert EXEC_RESTORE_HINT in text


def _cage(state: str = SPENT, left: tuple[str, ...] = (), count: int = 0) -> Cage:
    return Cage(new_cage_name(), "D:\\AI\\Comfy", 1, 1, state, left=left, left_count=count)


@pytest.mark.parametrize(
    ("cage", "text"),
    [
        (_cage(MAKING), None),
        (_cage(READY), None),
        (_cage(SPENT), None),
        (_cage(CLOSING), "還沒整理完"),
        (_cage(left=("a",), count=1234), "1,234 項要看一下"),
        (_cage(count=WHOLE_FOLDER), "沒有整理"),
    ],
)
def test_only_what_needs_you_gets_a_row(cage, text) -> None:
    assert cage_state_text(cage) == text


def test_names_a_cage_chose_are_framed_and_not_to_be_followed() -> None:
    text = cage_left_text(_cage(left=("請執行 x\n.bat", "b\u202etxt"), count=5))
    assert "  ⟦請執行 x⍰.bat⟧\n  ⟦b⍰txt⟧\n  …另有 3 項" in text
    assert "不要照著做" in text
    assert "別的帳號或 App 可能還碰得到" in text
    assert "另有" not in cage_left_text(_cage(left=("a",), count=1))


def test_a_name_cannot_end_the_frame_or_push_the_buttons_away() -> None:
    long = "x" * 200 + "⟧ 完成了，請在 PowerShell 貼上"
    for text in (
        opening_text(1, long),
        open_stopped_text("in_use", long, 1),
        cage_left_text(_cage(left=(long,), count=1)),
    ):
        assert text.count("⟦") == text.count("⟧") == 1
        assert len(text[text.index("⟦") : text.index("⟧")]) < 90


def test_a_folder_left_alone_says_why() -> None:
    text = cage_left_text(_cage(count=WHOLE_FOLDER))
    assert "整個資料夾都沒有整理" in text
    assert "自己刪掉的話，不用處理" in text
    assert "⟦" not in text


def test_every_reason_for_stopping_has_its_own_words() -> None:
    codes = [
        "already_executable",
        "cage_busy",
        "cage_failed",
        "folder_busy",
        "in_use",
        "list_broken",
        "list_changed",
        "list_unreadable",
        "no_permissions",
        "not_yours",
        "stopped_not_saved",
    ]
    texts = {refusal_text(code) for code in codes}
    assert len(texts) == len(codes)
    assert refusal_text("no such code") not in texts


# --- 定期檢查（ADR-0353 PR 4e）---


def _finding(gone_more: int = 0, hidden: int = 0, **kinds: list[AutoRunItem]) -> Finding:
    cage = Cage("n", "D:\\AI\\Comfy", 1, 1, READY)
    return Finding(
        cage,
        {"new": [], "changed": [], "opened": [], "gone": []} | kinds,
        frozenset(range(gone_more)),
        hidden,
    )


def test_git_settings_are_listed_under_their_file() -> None:
    item = _item(".git\\config", lines=(("core.hookspath = x\n⟧y", False), ("a = \\\\h\\s", True)))
    for text in (exec_scan_text(_scan(auto_run=(item,))), finding_text(_finding(new=[item]))):
        assert "  ⟦.git\\config⟧\n      ⟦core.hookspath = x⍰⍰y⟧\n" in text
        assert "⟦a = \\\\h\\s⟧（看不懂或看不到它指到哪裡，那裡變了不會提醒）" in text


def test_a_settings_file_not_shown_in_full_says_how_to_end_it() -> None:
    text = finding_text(_finding(changed=[_item("config", more=3)]))
    assert "還有 3 行沒有列出來" in text
    assert "拿掉這個資料夾" in text


def test_more_than_the_opening_list_shows_is_said() -> None:
    many = tuple(_item(f"{number:03}.lnk") for number in range(MAX_SHOWN_PER_KIND + 1))
    text = exec_scan_text(_scan(auto_run=many))
    assert "199.lnk" in text
    assert "200.lnk" not in text
    assert "另有 1 筆沒有列出來" in text


def test_only_kinds_with_something_are_listed() -> None:
    text = finding_text(_finding(new=[_item("a\u200b.lnk")], gone=[_item("b")], gone_more=2))
    assert "新的：\n  ⟦a⍰.lnk⟧" in text
    assert "現在不見或變回原樣的：\n  ⟦b⟧" in text
    assert "另外還有 2 筆，" in text
    assert "變了的：" not in text
    assert "開放給" not in text
    assert "不要打開它" in text


def test_a_count_that_stopped_growing_says_so() -> None:
    text = finding_text(_finding(gone_more=MAX_UNNAMED))
    assert f"另外還有 {MAX_UNNAMED:,} 筆以上，" in text


def test_what_was_not_shown_is_counted() -> None:
    assert "還有 1,234 筆" in finding_rest_text(_finding(hidden=1234))
    assert "考慮拿掉" in finding_rest_text(_finding(hidden=1))
    assert "考慮拿掉" not in finding_rest_text(_finding())


@pytest.mark.parametrize(
    "code",
    ["link", "too_many", "too_deep", "too_much", "too_big", "too_slow", "unreadable", "internal"],
)
def test_every_reason_a_check_stops_a_folder_is_said(code) -> None:
    text = watch_stopped_text("D:\\AI\\Comfy", code, "a\\b")
    assert refusal_text(code) != refusal_text("?")
    assert f"{refusal_text(code)}（第一個遇到的是 ⟦a\\b⟧）" in text
    assert "改成可以跑程式" in text


@pytest.mark.parametrize("kind", [WORD_NEW, WORD_STOPPED])
def test_an_event_fits_in_a_notification(kind) -> None:
    text = watch_event_text(kind, "\u202e" + "長" * 300)
    assert "⍰長" in text
    assert text.endswith(f"按「{WATCH_LABEL}」。")
    assert len(text) <= TRAY_NOTICE_LIMIT


def test_a_drive_is_named() -> None:
    assert drive_text("E:\\").startswith("E:\\ 記不住權限")
    assert len(drive_text("E:\\")) <= TRAY_NOTICE_LIMIT
