"""「系統當時想起」（ADR-0385）：這一輪的小提示，和下一輪起留在歷史裡的那一行.

那一行由後端組好、和小提示一起存；前後端都只核對樣子、原樣接上。存檔的樹是瀏覽器寫的，所以樣子
要卡死。黃金案例和前端共用 ``toolRecords.golden.json``（``history``、``markers`` 由
``test_tool_records.py`` 跑，這裡跑 ``recalled``）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from src.utils import recall_select
from src.utils.history_manager import sanitize_history
from src.utils.interjection_notes import annotate_node, without_notes
from src.utils.recalled_note import Often, Shown, recall_note, recalled_notice
from src.utils.tool_record_marks import contains_record_marker
from src.utils.tool_records import annotate_history
from src.utils.tool_step_collector import ToolStepCollector
from src.utils.turn_notices import MAX_NOTICE_CHARS, NOTICE_REFUSAL, stored_notice

_GOLDEN = json.loads((
    Path(__file__).resolve().parents[2]
    / "ToukaChat/src/lib/chat/__tests__/toolRecords.golden.json"
).read_text(encoding="utf-8"))
T0, DAY = 1_760_000_000_000, 86_400_000
REF = "3fa9c1d2e4b5a697"
WORD = "supercalifragilistic"  # 最長的一個詞：20 字
SHOWN = [Shown(f"s{i}", "很長的名稱" * 4, T0 + i * DAY, REF, "專案" * 10) for i in range(8)]
MORE = Often(WORD, 9_999_999, T0, T0 + DAY), [T0, T0 + DAY]
FULL = recalled_notice(SHOWN[:4], *MORE, (T0, T0 + 6 * DAY))
NOTE = FULL["params"]["note"]


def _reply(note: Any, text: str = "好啊", **more: Any) -> dict[str, Any]:
    return {"role": "assistant", "content": text,
            "notices": [{"kind": "recalled", "params": {"note": note}}], **more}


@pytest.mark.parametrize(("value", "ours"), _GOLDEN["recalled"], ids=repr)
def test_only_a_line_we_made_is_put_back(value: Any, ours: bool) -> None:
    assert recall_note(_reply(value)) == (value if ours else "")


@pytest.mark.parametrize("notices", [
    None, "x", 3, [1, None], [{"kind": "recalled"}], [{"kind": "recalled", "params": "x"}],
    {"kind": "recalled"}, [{"kind": "refusal", "params": {"note": NOTE}}],
])
def test_broken_notices_are_skipped(notices: Any) -> None:
    assert recall_note({"role": "assistant", "content": "a", "notices": notices}) == ""
    assert annotate_node({"role": "assistant", "content": "a", "notices": notices})[
        "content"] == "a"


def test_what_the_longest_notice_says() -> None:
    kept = stored_notice(FULL)
    assert kept is not None
    params = kept["params"]
    assert (params["count"], params["session_4"], params["at_4"]) == (4, "s3", T0 + 3 * DAY)
    assert (params["title_1"], params["ref_1"]) == ("很長的名稱" * 4, REF)
    assert (params["word"], params["times"]) == (WORD, 9_999_999)
    assert (params["first"], params["last"]) == (T0, T0 + DAY)
    assert (params["project_1"], params["noted"], params["noted_2"]) == ("專案" * 10, 2, T0 + DAY)
    assert (params["day_from"], params["day_to"]) == (T0, T0 + 6 * DAY)
    assert FULL["text"] == "💭 想起了 4 則以前說過的話，翻了 2025/10/09～2025/10/15 的對話"
    assert params["note"] == NOTE == recall_note({"notices": [kept]})
    assert len(NOTE) < MAX_NOTICE_CHARS
    assert "名稱" not in NOTE
    assert "專案" not in NOTE  # 之後每一輪都會送出去：他刪掉那段對話以後，名稱不該還一直送
    assert "2025/10/09 #" in NOTE
    assert f"提過「{WORD}」9999999 次〕" in NOTE


def test_eight_lines_are_never_cut_off() -> None:
    """兩段各四則、兩件自己記下的都在；裝不下「提過」時少寫那一段，不能讓整行截斷、下一輪就不見."""
    full = recalled_notice(SHOWN, *MORE)
    kept = stored_notice(full)
    note = recall_note({"notices": [kept]})
    assert (note.count(f"#{REF}"), note.count("你記下的"), "提過" in note) == (8, 2, False)
    assert len(note) < MAX_NOTICE_CHARS
    params = kept["params"]  # 畫面上的不少
    assert (params["count"], params["ref_8"], params["word"]) == (8, REF, WORD)
    without = recalled_notice(SHOWN, MORE[0])
    assert "提過" in recall_note({"notices": [stored_notice(without)]})  # 裝得下就照寫


def test_only_a_mention_count() -> None:
    often = recalled_notice([], Often("小滿", 47, None, None))
    assert often["text"] == "💭 想起以前常提到「小滿」"
    assert often["params"]["count"] == 0
    assert not {"first", "last"} & often["params"].keys()
    assert recall_note({"notices": [stored_notice(often)]})


def test_only_what_the_soul_noted() -> None:
    noted = recalled_notice([], None, [T0])
    assert noted["text"] == "💭 想起了 1 件自己記下的事"
    assert noted["params"]["note"].endswith("：你記下的 2025/10/09〕")
    assert recall_note({"notices": [stored_notice(noted)]})


def test_only_one_day_he_asked_about() -> None:
    days = recalled_notice([], None, (), (T0, T0 + 1))
    assert days["text"] == "💭 翻了 2025/10/09 的對話"
    assert days["params"]["note"].endswith("：2025/10/09 的對話〕")
    assert recall_note({"notices": [stored_notice(days)]})
    word = recalled_notice([], Often("小滿", 47, None, None), (), (T0, T0 + 1))
    assert word["text"] == "💭 翻了 2025/10/09 的對話"
    assert recall_note({"notices": [stored_notice(word)]})
    noted = recalled_notice([], None, [T0], (T0, T0 + 1))
    assert noted["text"] == "💭 想起了 1 件自己記下的事，翻了 2025/10/09 的對話"
    assert recall_note({"notices": [stored_notice(noted)]})


def test_every_word_the_rules_can_pick_fits_the_line() -> None:
    """樣子只收這幾種詞；哪天切詞的規則多了一種，這裡要紅，不然那一行會不聲不響地不見."""
    said = (
        "蕎麥麵 㐀㐁 鿾鿿 𠮷野家 iPhone15 v2_0 USB-C e-mail café Ⅳ版 ４月 4/9 2026-12-31 "
        "四月九號 十二月三十一日 3 月 台北101 supercalifragilisticexpialidocious İstanbul"
    )
    ask = recall_select.plan(said)
    assert ask is not None
    words = {word for _, word in ask.words}
    assert {"蕎麥", "㐀㐁", "鿾鿿", "iphone", "v2_0", "4月", "4/9", "12/31"} <= words
    for word in words:
        notice = recalled_notice([], Often(word[:20], 8, None, None))
        assert recall_note({"notices": [stored_notice(notice)]}), word


@pytest.mark.parametrize("at", [0, 2**63 - 1, 10**15])
def test_a_day_nobody_can_read_is_unknown(at: int) -> None:
    """存檔裡的怪數字：印不成日期也要說得出來，不能讓整步都沒了."""
    notice = recalled_notice([Shown("s", "", at, REF)], None)
    assert f"：日期不明 #{REF}〕" in notice["params"]["note"]
    assert "word" not in notice["params"]
    assert recall_note({"notices": [stored_notice(notice)]})


def test_it_survives_the_history_cleaning() -> None:
    """``sanitize_history`` 會拿掉模型抄的時間（「2026-09-12…」整行）；這一行要留著."""
    sent = annotate_history([{"role": "user", "content": "嗨"}, _reply(NOTE)])
    sanitize_history(sent)
    assert sent[1]["content"] == f"{NOTE}\n\n好啊"


@pytest.mark.parametrize("more", [
    {}, {"generationStopped": True}, {"generationFailed": True},
    {"deliveryFailed": True, "deliveryPlatform": "discord"},
    {"interjections": [{"id": "i", "status": "delivered", "text": "等我", "step": 1}]},
    {"generationStopped": True, "interjections": [
        {"id": "i", "status": "delivered", "text": "等我", "step": 1}]},
])
@pytest.mark.parametrize("text", ["好啊", "", "第一段\n\n第二段"])
def test_a_home_copy_comes_back_as_it_was(more: dict[str, Any], text: str) -> None:
    """換家存的複本併過這一行（ADR-0307）；往上滑、自動想起讀它時要還原成原本說的字."""
    copy = annotate_node(_reply(NOTE, text, **more))
    assert (NOTE in copy["content"]) is bool(text)
    assert without_notes(copy)["content"] == text


def test_only_the_notice_still_counts_as_having_said_nothing() -> None:
    steps = ToolStepCollector()
    assert not steps.did_something()
    steps.feed(FULL)
    assert steps.node_fields()["notices"]
    assert not steps.did_something()
    refused = ToolStepCollector()
    for event in (FULL, {"type": "turn_notice", "kind": NOTICE_REFUSAL, "params": {}}):
        refused.feed(event)
    assert refused.did_something()
    used = ToolStepCollector()
    for event in (FULL, {"type": "tool_start", "id": "c1", "tool": "read", "args": {}}):
        used.feed(event)
    assert used.did_something()


def test_writing_one_yourself_is_not_a_fake_tool_record() -> None:
    """「抄了工具紀錄」的警告只管工具紀錄的標記."""
    assert not contains_record_marker(NOTE)
