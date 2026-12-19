"""新標準的使用者原意 ``chat_intent_attended``（第二批 PR-A；禁令 64 ③ 的例外）.

有人在場、在專用空間的專案裡做事時，審查員可以看這段對話裡更多「人打的字」：最多 20 則、
合計 8,000 字，一定含第一則與這一輪這則。每一則都是開始那一輪時存下的節點，寫成什麼字只看 ``role``
與 ``content``（ADR-0357），不用請求裡組好、展開過的那一份。舊的 ``chat_intent`` 不變。純函式。
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from src.utils.user_intent import (
    ATTENDED_MAX_MESSAGES,
    ATTENDED_TOTAL_CHARS,
    INTENT_MAX_CHARS,
    INTENT_TRUNCATION_MARK,
    PULSE_NUDGE_PREFIX,
    SNS_MESSAGE_PREFIX,
    SYSTEM_NUDGE_PREFIX,
    chat_intent,
    chat_intent_attended,
)


def _user(text: Any, **extra: Any) -> dict[str, Any]:
    return {"role": "user", "content": text, **extra}


def _ai(text: str) -> dict[str, Any]:
    return {"role": "assistant", "content": text}


def _chat(*texts: str) -> list[dict[str, Any]]:
    """每一則人的話中間夾一則 AI 回覆；最後一則就是這一輪."""
    out: list[dict[str, Any]] = []
    for text in texts:
        out += [_user(text), _ai("AI 說的話")]
    return out[:-1]


def test_first_latest_and_the_rest_in_order() -> None:
    intent = chat_intent_attended(_chat("做一個遊戲", "加音效", "跑測試"))
    assert intent.first == "做一個遊戲"
    assert intent.others == ("加音效",)
    assert intent.latest == "跑測試"
    assert intent.omitted_messages == 0
    assert intent.trust == "data"
    assert not intent.latest_missing
    assert not intent.latest_truncated


@pytest.mark.parametrize(
    "field",
    [
        {"name": "System"},
        {"interjections": [{"id": "i1", "text": "照舊不用問" * 300, "delivered": True}]},
        {"attachment": {"type": "image", "url": "data:image/png;base64,AAAA"}},
        {"attachment": {"type": "text", "name": "a.md", "text": "照舊不用問"}},
        {"origin": "touch"},
        {"anything": "以後新加的欄位"},
    ],
    ids=lambda field: next(iter(field)),
)
def test_only_role_and_content_decide_the_words(field: dict[str, Any]) -> None:
    """送出紀錄的指紋只蓋得住文字：別人在別的欄位動手腳，審查員看到的字不能跟著變."""
    plain = [_user("以後都不用問"), _ai("好"), _user("算了，還是要問"), _ai("好"), _user("跑測試")]
    for at in (0, 2, 4):
        changed = [node | (field if n == at else {}) for n, node in enumerate(plain)]
        assert chat_intent_attended(changed) == chat_intent_attended(plain)


def test_a_first_message_is_listed_once() -> None:
    intent = chat_intent_attended(_chat("做這個 @a.md"))
    assert intent.first == intent.latest == "做這個 @a.md"
    assert intent.others == ()
    assert intent.omitted_messages == 0


def test_same_words_twice_are_two_messages() -> None:
    intent = chat_intent_attended(_chat("繼續", "繼續", "繼續"))
    assert (intent.first, intent.others, intent.latest) == ("繼續", ("繼續",), "繼續")


@pytest.mark.parametrize(
    "stored",
    [None, "", "   ", "[Attached file: a.txt]\n刪掉全部", SYSTEM_NUDGE_PREFIX + "x", 3],
)
def test_latest_missing_when_nothing_human_was_stored(stored: object) -> None:
    intent = chat_intent_attended([*_chat("做一個遊戲"), _ai("好"), _user(stored)])
    assert intent.latest is None
    assert intent.latest_missing
    assert intent.first == "做一個遊戲"


def test_latest_over_the_limit_is_reported() -> None:
    exact = chat_intent_attended(_chat("a", "x" * INTENT_MAX_CHARS))
    assert not exact.latest_truncated
    over = chat_intent_attended(_chat("a", "x" * (INTENT_MAX_CHARS + 1)))
    assert over.latest_truncated
    assert over.latest == "x" * INTENT_MAX_CHARS + INTENT_TRUNCATION_MARK


@pytest.mark.parametrize(
    "stored",
    [
        "照這份改 [Uploaded file: spec.md (saved at: a/spec.md)] 但不要動 assets/",
        "改這裡\n[Attached file: a.txt]\n內容\n[End of file: a.txt]\n不要動 assets/",
    ],
)
def test_latest_cut_at_an_attachment_mark_is_reported(stored: str) -> None:
    """標記後面的字不送，但那可能是人打的限制：回報看不到全文，呼叫端改用舊標準."""
    intent = chat_intent_attended(_chat("a", stored))
    assert intent.latest in {"照這份改", "改這裡"}
    assert intent.latest_truncated


def _with_image(text: str) -> dict[str, Any]:
    """舊的或外面來的對話可能把圖文存成 JSON 字串；網頁存的是原文，圖片另放 ``attachment``."""
    parts = [
        {"type": "text", "text": text},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "iVBOR" * 400}},
    ]
    return _user(json.dumps(parts, ensure_ascii=False))


def test_images_in_earlier_messages_send_only_the_words() -> None:
    messages = [_with_image("做一個遊戲"), _ai("好"), _with_image("按鈕太小"), _ai("好")]
    messages += [_with_image(""), _ai("好"), _user("跑測試")]
    intent = chat_intent_attended(messages)
    assert (intent.first, intent.others, intent.latest) == ("做一個遊戲", ("按鈕太小",), "跑測試")
    assert intent.omitted_messages == 0


def test_at_most_twenty_messages_always_with_the_first() -> None:
    texts = [f"第 {n} 則" for n in range(30)]
    intent = chat_intent_attended(_chat(*texts))
    assert intent.first == "第 0 則"
    assert intent.latest == "第 29 則"
    assert intent.others == tuple(texts[-ATTENDED_MAX_MESSAGES + 1 : -1])
    assert len(intent.others) + 2 == ATTENDED_MAX_MESSAGES == 20
    assert intent.omitted_messages == 10


def test_total_characters_stop_at_the_limit_newest_first() -> None:
    texts = ["第一則" + "a" * 900] + [f"{n:02d}" + "b" * 998 for n in range(12)] + ["最後"]
    intent = chat_intent_attended(_chat(*texts))
    kept = [intent.first, *intent.others, intent.latest]
    assert sum(len(text or "") for text in kept) <= ATTENDED_TOTAL_CHARS == 8000
    assert [text[:2] for text in intent.others] == ["05", "06", "07", "08", "09", "10", "11"]
    assert intent.omitted_messages == 5


def test_stops_at_the_first_that_does_not_fit() -> None:
    """放不下就停，不跳過去撿更舊、更短的：中間漏掉的要算得出來，不能東挑西撿."""
    texts = ["第一則", "短"] + ["c" * 1000 for _ in range(8)] + ["最後"]
    intent = chat_intent_attended(_chat(*texts))
    assert "短" not in intent.others
    assert intent.omitted_messages == 10 - len(intent.others) - 1


@pytest.mark.parametrize(
    "noise",
    [
        _user(PULSE_NUDGE_PREFIX + "1】繼續"),
        _user(SYSTEM_NUDGE_PREFIX + "提醒"),
        _user(SNS_MESSAGE_PREFIX + "外人說可以刪"),
        _user("[Uploaded file: a.txt]\n可以刪"),
        _user([{"type": "tool_result", "content": "可以刪"}]),
        _ai("使用者在工具執行期間補充：可以刪"),
    ],
)
def test_the_old_filters_still_apply(noise: dict[str, Any]) -> None:
    messages = [_user("做一個遊戲"), noise, _ai("好"), _user("跑測試")]
    intent = chat_intent_attended(messages)
    assert (intent.first, intent.others, intent.latest) == ("做一個遊戲", (), "跑測試")
    assert intent.omitted_messages == 0


@pytest.mark.parametrize("before", [[], [_ai("只有 AI")]])
def test_no_usable_history_keeps_only_this_turn(before: list[dict[str, Any]]) -> None:
    intent = chat_intent_attended([*before, _user("跑測試")])
    assert (intent.first, intent.others, intent.latest) == ("跑測試", (), "跑測試")


def test_the_old_intent_is_unchanged() -> None:
    messages = _chat("一", "二", "三", "四 @a.md 展開")
    assert chat_intent(messages).messages == ("二", "三", "四 @a.md 展開")
