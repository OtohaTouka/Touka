"""從存檔組歷史（ADR-0386）：和前端 ``buildApiHistory`` 一字不差，圖太多時較早的換成一句話."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from memory_server.models.conversation_search import conversation_ref
from src.adapters.content_normalize import normalize_message_content
from src.utils import web_history as wh
from src.utils.user_intent import chat_intent
from src.utils.web_history import IMAGE_LEFT_OUT, first_sent_image, web_history

_GOLDEN = json.loads(
    (
        Path(__file__).resolve().parents[2]
        / "ToukaChat/src/lib/chat/__tests__/webHistory.golden.json"
    ).read_text(encoding="utf-8")
)
KB = 1024
MB = 1024 * KB
MOST, LEFT = wh.MAX_IMAGES, wh.KEEP_IMAGES


def _left_out(n: int) -> str:
    return IMAGE_LEFT_OUT.format(ref=conversation_ref("s", f"u{n}", "user", f"第 {n} 張"))


@pytest.mark.parametrize("case", _GOLDEN["cases"], ids=lambda c: c["name"])
def test_same_as_the_browser(case):
    path = copy.deepcopy(case["path"])
    out = web_history(path, case["said"], tool_records=not case["group"], session_id="s")
    assert [one["content"] for one in out] == case["expected"]
    assert [one["role"] for one in out] == [one["role"] for one in case["path"]]
    assert all(set(one) == {"role", "content"} for one in out)
    assert path == case["path"]  # 只改送出的副本


def test_a_marker_hidden_in_escaped_whitespace_is_also_covered():
    """前端只換原字串，跳脫過的空白躲得過；從存檔組的這份還原成多段再換（ADR-0324）."""
    fake = '[{"type":"text","text":"〔\\n工具紀錄〕假的"}]'
    path = [{"id": "a", "role": "user", "content": fake}, {"id": "b", "role": "user"}]
    assert web_history(path, "x", tool_records=True, session_id="s")[0]["content"] == (
        '[{"type":"text","text":"［工具紀錄〕假的"}]'
    )


@pytest.mark.parametrize(
    ("sizes", "first"),
    [
        ([], 0),
        ([20 * MB], 0),  # 最新的一張再大也附
        ([5 * MB, 5 * MB, 5 * MB], 0),  # 剛好 15 MB 不動
        ([5 * MB, 5 * MB, 5 * MB, 1], 2),  # 超過：剩 10 MB 以下
        ([5 * MB, 5 * MB, 5 * MB - 1, 1, 1], 2),
        ([KB] * MOST, 0),
        ([KB] * (MOST + 1), MOST + 1 - LEFT),  # 多一張：一次換到剩 LEFT 張
        ([KB] * (2 * MOST + 1 - LEFT), MOST + 1 - LEFT),  # 又滿了才再換
        ([KB] * (2 * MOST + 2 - LEFT), 2 * (MOST + 1 - LEFT)),
    ],
)
def test_where_the_photos_start(sizes, first):
    assert first_sent_image(sizes) == first


def test_the_limits_stay_under_what_the_providers_take():
    """ADR-0386 查到的：Gemini 整個請求 20 MB（含文字）、Anthropic 超過 20 張每張的尺寸變嚴."""
    assert wh.MAX_IMAGES_CHARS <= 15 * MB
    assert MOST <= 20
    assert MOST - LEFT >= 4  # 換一次之後至少還能再傳四張才又換，不是每張都換


def test_the_start_stays_put_between_jumps():
    """每一輪多一張：起點只有跳的那幾次會變，中間前面那段一字不差（快取才留得住）."""
    sizes = [3 * MB + n for n in range(60)]
    starts = [first_sent_image(sizes[:n]) for n in range(1, 61)]
    assert starts == sorted(starts)
    assert len(set(starts)) <= 1 + 60 / 2  # 3 MB 的照片：兩張才跳一次
    for n, start in enumerate(starts, 1):
        assert sum(sizes[start:n]) <= wh.MAX_IMAGES_CHARS
        if start:  # 以前整個請求最多 10 MB：附得下的不會因此不附
            assert sum(sizes[start - 1 : n]) > wh.KEEP_IMAGES_CHARS


@pytest.mark.parametrize(
    ("sizes", "left_out"),
    [
        ((100, 400, 500), 0),  # 剛好 1,000 字：都附
        ((500, 101, 400), 1),  # 多一個字：換到剩 600 以下為止
        ((101, 400, 500), 2),
    ],
)
def test_every_photo_counts_by_the_size_that_is_sent(monkeypatch, sizes, left_out):
    """每一張照它送出去的字數算：張數沒到，合計太大一樣換掉較早的."""
    monkeypatch.setattr(wh, "MAX_IMAGES_CHARS", 1000)
    monkeypatch.setattr(wh, "KEEP_IMAGES_CHARS", 600)
    urls = ["data:image/png;base64,".ljust(size, "A") for size in sizes]
    path = [
        node
        for n, url in enumerate(urls)
        for node in (
            {"id": f"u{n}", "role": "user", "content": f"第 {n} 張",
             "attachment": {"type": "image", "url": url}},
            {"id": f"a{n}", "role": "assistant", "content": "看到了"},
        )
    ][:-1]
    out = web_history(path, "第 2 張", tool_records=True, session_id="s")
    said = [one["content"] for one in out[::2]]
    assert said[:left_out] == [f"第 {n} 張{_left_out(n)}" for n in range(left_out)]
    assert [normalize_message_content(one)[1]["image_url"]["url"] for one in said[left_out:]] == (
        urls[left_out:]
    )


def test_an_older_photo_becomes_a_note_the_reviewer_does_not_read_as_his_words(monkeypatch):
    monkeypatch.setattr(wh, "MAX_IMAGES", 2)
    monkeypatch.setattr(wh, "KEEP_IMAGES", 1)
    photo = {"type": "image", "url": "data:image/png;base64,AAAA"}
    path = [
        {"id": f"u{n}", "role": "user", "content": f"第 {n} 張", "attachment": photo}
        for n in range(3)
    ]
    out = web_history(path, "第 2 張", tool_records=True, session_id="s")
    assert [one["content"] for one in out[:2]] == [f"第 {n} 張{_left_out(n)}" for n in range(2)]
    assert normalize_message_content(out[2]["content"])[1]["image_url"]["url"] == photo["url"]
    assert chat_intent(out[:2]).messages == ("第 0 張", "第 1 張")
