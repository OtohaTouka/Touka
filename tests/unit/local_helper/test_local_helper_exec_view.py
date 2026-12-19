"""開放成可以跑程式時給你看的文字（ADR-0353 PR 3b）：走訪清單與使用守則。"""

from __future__ import annotations

import pytest
from touka_local.cage_folder import new_cage_name
from touka_local.cages import CLOSING, MAKING, READY, SPENT, WHOLE_FOLDER, Cage
from touka_local.executable_scan import AutoRunItem, ScanResult
from touka_local.view import (
    EXEC_CONFIRM_RULES,
    EXEC_RESTORE_HINT,
    EXEC_SCAN_TITLE,
    EXEC_SCAN_TITLE_PLAIN,
    MAX_SHOWN_PER_KIND,
    cage_left_text,
    cage_state_text,
    exec_progress_text,
    exec_scan_text,
    open_stopped_text,
    opening_text,
    refusal_text,
    scan_refused_text,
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


def _item(rel: str) -> AutoRunItem:
    return AutoRunItem(rel=rel, dir=False, size=1, mtime_ns=1, sha256=None)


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
        assert words in EXEC_CONFIRM_RULES


def test_progress_is_a_plain_count() -> None:
    assert exec_progress_text(1234) == "正在檢查裡面的東西：已看過 1,234 項"


def test_a_refusal_names_the_first_place_it_met() -> None:
    text = scan_refused_text("hard_link", "venv\\Lib\\x\u200b.pyd")
    assert text.startswith("沒有開放：裡面有硬連結")
    assert "venv\\Lib\\x⍰.pyd" in text
    assert scan_refused_text("cancelled", "") == "沒有開放：已取消"


def test_the_rules_cover_anything_that_points_into_the_folder() -> None:
    for words in ("環境變數", "設定", "捷徑"):
        assert words in EXEC_CONFIRM_RULES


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
