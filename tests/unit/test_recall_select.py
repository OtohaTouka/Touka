"""自動想起的挑選規則（ADR-0385）：不碰資料庫，給候選、看挑了哪幾則.

規則本身準不準由考卷決定（``test_recall_on_product.py``）；這裡釘住呼叫端靠它的幾件事。
"""

from __future__ import annotations

import time

from src.utils import recall_select as rule
from src.utils.recall_select import Found, Piece

CHATTER = [
    "今天的雲很好看", "捷運上有人在拉手風琴", "把陽台的花澆了水", "影集看到第三集睡著",
    "新買的檯燈有點太亮", "下午在圖書館整理筆記", "樓下的麵包店換了招牌", "公車等了二十分鐘",
    "洗衣機的聲音怪怪的", "傍晚去河邊散步",
]


def _pieces(*texts, by_him=True, start=0, **more):
    return [
        Piece(("s", f"m{i}"), i, by_him, text, **more) for i, text in enumerate(texts, start)
    ]


def _pick(said, pieces, before="", shown=lambda _text: False):
    """照索引的做法數詞、但把每一塊都當候選."""
    ask = rule.plan(said, before)
    if ask is None:
        return Found()
    kept = [{*rule.tokens(one.text, one.by_him).split()} for one in pieces]
    seen = {word: sum(word in words for words in kept) for _, word in ask.words}
    weights = rule.weigh(ask, seen, len(pieces))
    return rule.choose(ask, weights, pieces, shown) if weights else Found()


def _texts(found):
    return [hit.piece.text for hit in found.hits]


def test_a_limit_he_told_her_comes_back_even_when_there_is_little_else():
    fact = "我對蝦子過敏，上次吃完喉嚨整個腫起來"
    found = _pick("晚餐想煮蝦子義大利麵", _pieces(fact, *CHATTER))
    assert fact in _texts(found)
    assert found.hits[0].at == fact.index("過敏")  # 摘字以限制的說法為中心


def test_asking_about_the_past_gives_whole_passages_and_finds_the_cat():
    fact = "下班在停車場撿到一隻小貓，黑白的，我們用外套把牠包起來帶去看醫生"
    ask = rule.plan("你還記得我們撿到的那隻貓嗎")
    assert ask is not None
    assert ask.asking
    assert fact in _texts(_pick(ask.query, _pieces(fact, *CHATTER)))


def test_asking_about_it_in_the_same_words_finds_what_he_said_not_his_old_question():
    """他就是要找那一則，字一樣才要放；以前也這樣問過的那一句不是答案."""
    fact, asked = "我對蝦子過敏", "你還記得我對蝦子過敏嗎？"
    pieces = _pieces("你還記得我對蝦子過敏嗎", fact, *CHATTER)
    assert _texts(_pick(asked, pieces)) == [fact]


def test_saying_the_same_thing_again_is_not_looking_for_it():
    fact = "我對蝦子過敏，不要買蝦子"
    assert not _pick(fact, _pieces(fact, *CHATTER)).hits
    assert _texts(_pick("晚餐想煮蝦子", _pieces(fact, *CHATTER))) == [fact]


def test_a_name_he_mentions_a_lot_is_counted():
    lines = [f"小滿今天睡在第{i}個箱子上" for i in range(rule.MENTION_COUNT)]
    assert _pick("小滿最近不太舒服", _pieces(*lines)).often == "小滿"
    assert _pick("小滿最近不太舒服", _pieces(*lines[1:])).often is None


def test_nothing_to_look_for():
    assert rule.plan("嗯") is None
    assert rule.plan("") is None


def test_a_follow_up_looks_for_the_message_before_it():
    fact = "陽台的花改成三天澆一次，葉子終於不黃了"
    assert _texts(_pick("後來呢", _pieces(fact, *CHATTER), before="陽台的花快死了"))[0] == fact
    assert not _pick("後來呢", _pieces(fact, *CHATTER)).hits


def test_a_limit_survives_a_topic_he_talks_about_every_day():
    fact = "我對蝦子過敏，吃了會起疹子"
    daily = [f"巷口第{i}攤的蝦子看起來很新鮮，老闆說是早上才到的" for i in range(400)]
    assert _texts(_pick("晚餐想煮蝦子", _pieces(fact, *daily)))[0] == fact


def test_only_his_own_limits_are_marked_in_the_index():
    said = "我對蝦子過敏"
    marked = [word for word in rule.tokens(said, by_him=True).split() if word[0] == rule.MARK]
    assert "/蝦子" in marked
    assert rule.MARK not in rule.tokens(said, by_him=False)
    assert rule.MARK not in rule.tokens("今天的雲很好看", by_him=True)


def test_candidates_come_from_two_searches():
    ask = rule.plan("晚餐想煮蝦子")
    weights = rule.weigh(ask, {"蝦子": 3}, 10)
    assert rule.match_queries(weights) == [('"蝦子"', rule.POOL), ('"/蝦子"', rule.POOL)]


def test_what_she_said_while_remembering_counts_half():
    text = "紫藤花架下面的長椅要重新上漆"
    alone = _pick("紫藤花架的長椅", _pieces(text, *CHATTER, by_him=False)).hits[0].score
    echo = _pick("紫藤花架的長椅", _pieces(text, *CHATTER, by_him=False, recalled=True))
    assert not echo.hits or echo.hits[0].score < alone


def test_what_is_already_in_front_of_her_is_left_out():
    fact = "我對蝦子過敏，上次吃完喉嚨整個腫起來"
    assert not _pick("晚餐想煮蝦子義大利麵", _pieces(fact, *CHATTER), shown=fact.__eq__).hits


def test_the_slowest_pool_stays_fast():
    """最多兩次各 ``POOL`` 塊，每塊 800 字，句句都有限制和今天的詞."""
    line = "我對蝦子過敏所以不敢吃蝦子義大利麵，"
    long = (line * (800 // len(line) + 1))[:790]
    pieces = _pieces(*(f"{long}{i}" for i in range(2 * rule.POOL)))
    began = time.perf_counter()
    _pick("晚餐想煮蝦子義大利麵", pieces)
    assert time.perf_counter() - began < 1
