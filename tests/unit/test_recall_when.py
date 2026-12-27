"""他問的是哪一段時間（ADR-0385）：認得的說法、不該觸發的、換日的邊界；一律台北時間."""

from __future__ import annotations

import time

import pytest
from memory_server.utils.legacy_time import format_taipei, taipei_day_start
from src.utils.recall_when import asked_about

HOUR = 3_600_000
SUNDAY = taipei_day_start("2026-12-27") * 1000 + 10 * HOUR  # 2026-12-27 星期日 10:00


def _span(said: str, now: int = SUNDAY) -> str | None:
    when = asked_about(said, now)
    if when is None:
        return None
    first, last = (format_taipei(one)[:16] for one in (when.start, when.end))
    return f"{first}~{last}"


def _days(first: str, last: str) -> str:
    """整天：從 00:00 到最後一天的隔天 04:59."""
    after = format_taipei(taipei_day_start(last) * 1000 + 24 * HOUR)[:10]
    return f"{first} 00:00~{after} 04:59"


@pytest.mark.parametrize(("said", "first", "last"), [
    ("昨天我們聊了什麼", "2026-12-26", "2026-12-26"),
    ("前天發生什麼事", "2026-12-25", "2026-12-25"),
    ("大前天聊了啥", "2026-12-24", "2026-12-24"),
    ("還記得上週三嗎", "2026-12-16", "2026-12-16"),
    ("上週末我們做了什麼", "2026-12-19", "2026-12-20"),
    ("上禮拜你教我的那個指令", "2026-12-14", "2026-12-20"),
    ("上個月說的那隻貓", "2026-11-01", "2026-11-30"),
    ("上個月底我們談的合約", "2026-11-21", "2026-11-30"),
    ("上個月 3 號你答應我什麼", "2026-11-03", "2026-11-03"),
    ("12 月 3 日我們聊了什麼？", "2026-12-03", "2026-12-03"),
    ("12/3 說的那個", "2026-12-03", "2026-12-03"),
    ("2025-12-03 我們聊了什麼", "2025-12-03", "2025-12-03"),
    ("十月初我們在聊什麼", "2026-10-01", "2026-10-10"),
    ("去年十月我跟你說過什麼", "2025-10-01", "2025-10-31"),
    ("去年我們聊過什麼", "2025-01-01", "2025-12-31"),
    ("2024 年我們聊過什麼", "2024-01-01", "2024-12-31"),
    ("2025 年 3 月我們聊過什麼", "2025-03-01", "2025-03-31"),
    ("12/30 說的那件事", "2025-12-30", "2025-12-30"),  # 還沒到的：去年那一天
    ("三天前我們說了什麼", "2026-12-23", "2026-12-25"),  # 大概：前後各一天
    ("兩個禮拜前聊的那本書", "2026-12-10", "2026-12-16"),
    ("幫我整理一下昨天我們聊了什麼", "2026-12-26", "2026-12-26"),
    ("燈香 我想知道昨天你說的那家店", "2026-12-26", "2026-12-26"),  # 空白當成斷句
    ("昨天老闆很兇。昨天我們聊了什麼", "2026-12-26", "2026-12-26"),
    ("十二月十九號那天，我們聊了些什麼？", "2026-12-19", "2026-12-19"),
])
def test_days_he_may_ask_about(said, first, last):
    assert _span(said) == _days(first, last)


@pytest.mark.parametrize(("said", "span"), [
    ("你早上做了什麼", "2026-12-27 05:00~2026-12-27 10:00"),  # 到現在為止
    ("昨天下午你幫我做了什麼", "2026-12-26 12:00~2026-12-26 17:59"),
    ("昨晚聊到哪了", "2026-12-26 18:00~2026-12-27 04:59"),
    ("晚上我們聊了什麼", "2026-12-26 18:00~2026-12-27 04:59"),  # 今天晚上還沒到：昨晚
    ("前幾天你說的那家店叫什麼", "2026-12-20 00:00~2026-12-27 10:00"),
    ("幾天前聊的那本書", "2026-12-20 00:00~2026-12-27 10:00"),
    ("今年我們聊過什麼", "2026-01-01 00:00~2026-12-27 10:00"),
    ("前陣子聊的蕎麥麵店在哪", "2026-11-27 00:00~2026-12-27 10:00"),
])
def test_parts_of_a_day_and_the_last_few_days(said, span):
    assert _span(said) == span


@pytest.mark.parametrize("said", [
    "昨天好累", "明天要去看醫生", "昨天老闆說我可以請假", "昨天我跟老闆說了什麼你知道嗎",
    "昨天買的牛奶過期了", "上週三要交的報告", "昨天我說什麼他都不聽", "昨天聊得好開心",
    "昨天的會議紀錄幫我整理", "昨天同事問我什麼時候結婚", "昨天我媽說的那個偏方",
    "今天吃什麼", "今天要做什麼", "最近忙什麼", "晚上看什麼", "12/30 我們去哪",
    "這週五我們去吃什麼",
    "昨天做了一個夢", "昨天夢到你", "三個月前搬家的", "上個月的帳單要繳", "昨天睡得好嗎",
    "2 月 30 日我們聊了什麼", "一百天前我們聊了什麼", "十幾天前聊的那本書",
    "三四天前我們聊了什麼", "99天前我們聊了什麼",
    "你有幾個月沒說這件事了", "小滿最近不太舒服",
    # 別人說的、別人做的；訴苦與敘述
    "老闆昨天說的那個案子我不想接", "他昨天說的話讓我好難過", "同事昨天做的事讓我好氣",
    "我媽昨天說了什麼你猜得到嗎", "醫生上週說的那個藥我吃完了", "主管今天說的那些話讓我很生氣",
    "老闆問昨天我們做了什麼", "昨天說的話讓我好難過", "今天做的事好多好累", "最近發生的事讓我很煩",
    "昨天發生的事我不想講", "昨天說好的要早睡，結果又熬夜", "昨天買了幾本書，好開心",
    "昨天聊了幾句", "昨天吃了什麼都忘了", "昨天我說什麼他都不聽", "昨天，老闆說了什麼你猜",
    # 日子前面還有別的日子：認錯比認不得糟
    "去年的今天我們聊了什麼", "一年前的今天我們聊了什麼", "上個月的今天我們聊了什麼",
    "還記得去年的今天我們聊了什麼嗎", "禮拜三晚上我們聊了什麼", "那天晚上我們聊了什麼",
    "從上週三到昨天我們聊了什麼", "昨天和前天我們聊了什麼", "上上上週我們聊了什麼",
    "面試前幾天你說的那句話", "結婚前三天我們聊了什麼", "星期三我們聊了什麼",
    "昨天下午三點我們聊了什麼", "記得去年的今天嗎",
    "昨天我們聊了什麼" + "，後來我又去了一趟市場" * 10,  # 很長的一段經過
])
def test_not_a_question_about_a_day(said):
    assert asked_about(said, SUNDAY) is None


@pytest.mark.parametrize(("hour", "first", "last"), [
    (0, "2026-12-25", "00:00"), (4, "2026-12-25", "04:00"),
    (5, "2026-12-26", "04:59"), (23, "2026-12-26", "04:59"),
])
def test_yesterday_around_midnight(hour, first, last):
    """凌晨五點前說的「昨天」可能是睡前那天：往前多看一天；五點以後就是曆法上的昨天."""
    now = taipei_day_start("2026-12-27") * 1000 + hour * HOUR
    assert _span("昨天我們聊了什麼", now) == f"{first} 00:00~2026-12-27 {last}"


def test_the_last_words_before_bed_belong_to_that_day():
    """12 月 27 日 01:30 說的話，問「昨天」（26 日）時在裡面，問「今天」時也在."""
    late = taipei_day_start("2026-12-27") * 1000 + 90 * 60_000
    for said in ("昨天我們聊了什麼", "今天說過的那件事"):
        when = asked_about(said, SUNDAY)
        assert when.start <= late <= when.end


@pytest.mark.parametrize("said", [
    "昨天" * 50, "昨天" + "有沒有" * 32, "昨天" + "我們，" * 32, "昨天聊" + "天" * 97, "記得" * 50,
    "昨天" + "說的" * 49, "記得昨天" * 25, "昨天聊什麼" * 20, "看看說說" * 24 + "昨天",
    "3" * 100, "3/3" * 33, "昨天我們說" * 20,
])
def test_a_strange_line_does_not_take_long(said):
    began = time.perf_counter()
    asked_about(said, SUNDAY)
    assert time.perf_counter() - began < 0.05


@pytest.mark.parametrize(("said", "whole", "words", "talk", "yours"), [
    ("昨天我們聊了什麼，幫我整理一下重點", True, (), True, False),
    ("昨天聊了什麼電影", True, ("電影",), True, False),
    ("你昨天說了什麼", True, (), True, True),
    ("昨天我跟你說了什麼", True, (), True, False),
    ("你昨天跟我說了什麼", True, (), True, True),
    ("昨天你跟我說了什麼", True, (), True, True),
    ("昨天跟你說的那家店", False, ("店",), False, False),
    ("你記得昨天我說了什麼嗎", True, (), True, False),
    ("你早上做了什麼", True, (), False, False),
    ("昨天發生的事你還記得嗎", True, (), False, False),
    ("上個月說的那隻貓", False, ("貓",), False, False),
    ("幫我整理上個月說的那隻貓", False, ("貓",), False, False),
    ("上個月說的蕎麥麵店在哪", False, ("蕎麥", "麥麵", "麵店"), True, False),
    ("上禮拜你教我的那個指令", False, ("指令",), False, True),
    ("還記得上個月我們去的那家店嗎", False, ("店",), True, False),
])
def test_how_he_asks(said, whole, words, talk, yours):
    """整段時間還是某件事、先抽哪些字、在不在問兩個人講過什麼、問的是不是靈魂說過的."""
    when = asked_about(said, SUNDAY)
    assert (not when.rest, when.words, when.talk, when.yours) == (whole, words, talk, yours)


def test_what_is_left_to_look_for():
    assert asked_about("上個月說的那隻貓", SUNDAY).rest == "那隻貓"
    assert "蕎麥麵店" in asked_about("前陣子聊的蕎麥麵店在哪", SUNDAY).rest
    assert "過敏藥" in asked_about("昨天我們說過敏藥叫什麼", SUNDAY).rest


def test_the_days_he_is_shown_end_on_the_day_he_meant():
    when = asked_about("昨天我們聊了什麼", SUNDAY)
    assert [format_taipei(one)[:10] for one in when.days] == ["2026-12-26"] * 2
    three = taipei_day_start("2026-12-27") * 1000 + 3 * HOUR
    when = asked_about("12 月 27 日我們聊了什麼", three)  # 凌晨三點問今天的日期：不會倒過來
    assert [format_taipei(one)[:10] for one in when.days] == ["2026-12-27"] * 2
