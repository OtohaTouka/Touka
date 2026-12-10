"""開放成可以跑程式時給你看的文字（ADR-0353 PR 3b）：走訪清單與使用守則。"""

from __future__ import annotations

from touka_local.executable_scan import AutoRunItem, ScanResult
from touka_local.view import (
    EXEC_CONFIRM_RULES,
    EXEC_SCAN_TITLE,
    EXEC_SCAN_TITLE_PLAIN,
    MAX_SHOWN_PER_KIND,
    exec_progress_text,
    exec_scan_text,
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
    assert scan_refused_text("cancelled", "") == "沒有開放：已取消檢查"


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
