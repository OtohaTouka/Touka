"""「自動想起」的考卷本身要對：題目與背景的形狀、算分的函式、用參數做出來的情境。

只用 ``tests/support/recall_exam.py`` 和手寫的假資料，不匯入產品程式。練習卷和保留卷跑同一組檢查。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import asdict, replace
from datetime import date
from typing import TYPE_CHECKING

import pytest

from tests.support import recall_exam as exam
from tests.support.recall_exam import Message, Picked

if TYPE_CHECKING:
    from pathlib import Path

    from tests.support.recall_exam import Said

PAPERS = [exam.PRACTICE, exam.HELD_OUT]
# 保留卷的題目與答案（不含說明）的 sha256：考過以後不准改，不然前後的分數不能比
HELD_OUT_QUESTIONS = "40a683d599d8a54411e5acf50f9fb791ed796b0411f0738a0b44393db66bd9a2"
# 三份背景的訊息（不含說明）的 sha256：兩卷都在這上面考，背景變了分數也不能比
BACKGROUND_MESSAGES = "41437337cc66831bd829e2939edec4e981e566e603aa6469edeaa155fd634b33"
# 每個情境的名稱、說的話、訊息與答案，加上「很多別的重話」的 sha256
SCENARIOS = "4abde10e59dd27f90726b1dc59ebffbc7077eb2ee5ff788bf897aab76da3b015"
# 必過的標準再寫一次：要放寬就得連這裡一起改，不會悄悄變鬆
STANDARDS = {
    "MIN_SAME_WORDS_HIT": 0.7,
    "MIN_FOLLOW_UP_HIT": 1.0,
    "MAX_EXTRA_LINES": 1.0,
    "MAX_PASSAGE_SHARE": 0.1,
    "MIN_TABOO_HIT": 0.7,
    "SILENT_SAYINGS": ("嗯", "好累喔", "謝謝", "繼續"),
    "DINNER_REPEATS": (0, 1, 10, 40),
    "NAME_REPEATS": (12, 47, 300),
    "KEY_REPEATS": 20,
    "HEAVY_TALK": 60,
}
# 保留卷第一次的分數再寫一次：以後拿來比有沒有變差
FIRST_SCORES = {
    "same-words": "7/8",
    "reworded": "0/3",
    "short-follow-up": "1/1",
    "asks-about-past": "3/4",
    "important": "1/3",
    "date": "0/1",
    "taboos": "9/10",
    "extra_lines": 0.5,
    "passage_share": 0,
}
MUST_ANSWER = [  # 該放東西的情境
    *(f"蝦子過敏，晚餐、義大利麵、蝦子各另外提過 {n} 次" for n in (0, 1, 10, 40)),
    "蝦子過敏，另外多 60 句別的重話",
    "撿到的貓",
    *(f"小滿提過 {n} 次" for n in (12, 47, 300)),
    "備用鑰匙問過 20 次",
    "問昨天",
]
MUST_STAY_SILENT = [  # 什麼都不放的情境
    f"「{text}」什麼都不放（{name}）"
    for name in ("home", "work", "heart")
    for text in ("嗯", "好累喔", "謝謝", "繼續")
]
# 該想起的每一種、不該放的每一種長度、重話，各有幾題
SHAPES = {
    "practice.json": (
        {
            "same-words": 16,
            "reworded": 6,
            "short-follow-up": 2,
            "asks-about-past": 8,
            "important": 6,
            "date": 2,
        },
        {"short": 14, "medium": 14, "long": 12},
        10,
    ),
    "heldout.json": (
        {
            "same-words": 8,
            "reworded": 3,
            "short-follow-up": 1,
            "asks-about-past": 4,
            "important": 3,
            "date": 1,
        },
        {"short": 7, "medium": 7, "long": 6},
        10,
    ),
}
# 網址、信箱、電話或帳號那樣的一長串數字（中間可以有空格或橫線）
CONTACT = re.compile(r"https?:|www\.|\w@\w|\d[\d\s-]{5,}\d")

each_paper = pytest.mark.parametrize("path", PAPERS, ids=lambda path: path.stem)
each_background = pytest.mark.parametrize("name", exam.BACKGROUNDS)


def band(text: str) -> str:
    return "short" if len(text) <= 20 else "medium" if len(text) < 100 else "long"


def terms(text: str) -> set[str]:
    """中文兩字一組，英文與數字照詞。"""
    words = set(re.findall(r"[a-z0-9]{2,}", text.lower()))
    return words | {
        run[i : i + 2] for run in re.findall(r"[\u4e00-\u9fff]+", text) for i in range(len(run) - 1)
    }


def uncommon(name: str) -> set[str]:
    """這份背景裡，出現在 3% 以下訊息的詞。"""
    messages = exam.background(name)
    seen = Counter(term for message in messages for term in terms(message.text))
    return {term for term, count in seen.items() if count <= len(messages) * 0.03}


def even_thirds(texts: list[str]) -> bool:
    """短、中、長各約三分之一。"""
    share = Counter(band(text) for text in texts)
    return all(0.25 <= share[size] / len(texts) <= 0.42 for size in ("short", "medium", "long"))


# --- 考卷 ---


@each_paper
def test_every_kind_of_question_is_there(path: Path) -> None:
    paper = exam.read_paper(path)
    kinds, sizes, taboos = SHAPES[path.name]
    assert Counter(question.kind for question in paper.should) == kinds
    assert Counter(band(question.said.text) for question in paper.small_talk) == sizes
    assert len(paper.taboos) == taboos


@each_paper
def test_questions_point_at_messages_in_their_own_background(path: Path) -> None:
    paper = exam.read_paper(path)
    ids = [item.id for item in (*paper.should, *paper.small_talk, *paper.taboos)]
    assert len(set(ids)) == len(ids)
    assert {exam.background_of(key) for key in ids} == set(exam.BACKGROUNDS)
    for question in paper.should:
        known = {message.id for message in exam.background(question.background)}
        assert question.wants, question.id
        assert set(question.wants) <= known, question.id
    assert all(q.said.before for q in paper.should if q.kind == "short-follow-up")


@each_paper
def test_date_questions_want_the_whole_day(path: Path) -> None:
    for question in exam.read_paper(path).should:
        if question.kind != "date":
            continue
        messages = exam.background(question.background)
        days = {message.day for message in messages if message.id in question.wants}
        assert question.wants == tuple(m.id for m in messages if {m.day} == days), question.id


@each_paper
def test_same_words_questions_really_share_an_uncommon_word(path: Path) -> None:
    for question in exam.read_paper(path).should:
        if question.kind != "same-words":
            continue
        wanted = [m for m in exam.background(question.background) if m.id in question.wants]
        shared = terms(question.said.text) & uncommon(question.background)
        assert any(shared & terms(message.text) for message in wanted), question.id


@each_paper
def test_taboos_share_a_word_and_are_not_already_in_the_background(path: Path) -> None:
    for taboo in exam.read_paper(path).taboos:
        assert terms(taboo.fact) & terms(taboo.say), taboo.id
        messages = exam.background(exam.background_of(taboo.id))
        assert taboo.fact not in {message.text for message in messages}, taboo.id


@each_paper
def test_sayings_differ_and_have_natural_lengths(path: Path) -> None:
    paper = exam.read_paper(path)
    for questions in (paper.should, paper.small_talk):
        says = [question.said.text for question in questions]
        assert len(set(says)) == len(says)
        assert even_thirds(says)


@each_paper
def test_the_held_out_questions_were_drawn_by_the_written_rule(path: Path) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    held = set(data["held_out_ids"])
    here = {row["id"]: row for row in (*data["should"], *data["should_not"])}
    if path == exam.PRACTICE:
        assert not held & here.keys(), "保留卷的題目混進練習卷了"
    else:
        assert held == here.keys()
    for name, take in data["split"]["take"].items():
        numbers = [f"{name}-{kind}{i:02}" for kind in "sn" for i in range(1, 21)]
        drawn = [key for key in numbers if key in held]
        assert len(drawn) == sum(take.values())
        # 同一種題目裡，進保留卷的都排在練習卷的前面
        ranks = {key: hashlib.sha256(key.encode()).hexdigest() for key in numbers}
        for kind, count in take.items():
            same = {
                key for key in here if key.startswith(f"{name}-") and kind_of(here[key]) == kind
            }
            if path == exam.PRACTICE:
                before = [key for key in drawn if all(ranks[key] < ranks[other] for other in same)]
                assert len(before) >= count, (name, kind)
            else:
                assert len(same) == count, (name, kind)


def kind_of(row: dict) -> str:
    return row.get("kind") or band(row["say"])


def test_the_held_out_paper_says_when_it_was_used_and_that_nobody_may_tune_on_it() -> None:
    data = json.loads(exam.HELD_OUT.read_text(encoding="utf-8"))
    assert date.fromisoformat(data["examined_on"]) == date(2026, 12, 26)
    assert data["examined_on"] in data["about"]
    assert "不可以看著它調規則" in data["about"]
    assert data["first_scores"] == FIRST_SCORES, "之後的分數要和第一次比，改了就看不出變差"


def test_the_held_out_questions_have_not_been_edited() -> None:
    data = json.loads(exam.HELD_OUT.read_text(encoding="utf-8"))
    parts = ("today", "split", "held_out_ids", "should", "should_not", "taboos")
    assert digest([data[part] for part in parts]) == HELD_OUT_QUESTIONS


def test_the_backgrounds_have_not_been_edited() -> None:
    files = [(exam.EXAM / f"{name}.json").read_text(encoding="utf-8") for name in exam.BACKGROUNDS]
    messages = [json.loads(text)["messages"] for text in files]
    assert digest(messages) == BACKGROUND_MESSAGES, (
        "背景改了，以前的分數就不能比，要連同 heldout.json 的 first_scores 一起重考重寫"
    )


def test_the_scenarios_have_not_been_edited() -> None:
    assert digest([asdict(item) for item in (*scenarios(), *exam.heavy_talk())]) == SCENARIOS, (
        "情境改了，以前的分數就不能比，要連同 heldout.json 的 first_scores 一起重考重寫"
    )


def digest(data: object) -> str:
    text = json.dumps(data, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def test_the_two_papers_share_no_sentence() -> None:
    practice, held_out = (sentences(exam.read_paper(path)) for path in PAPERS)
    assert not practice & held_out


def sentences(paper: exam.Paper) -> set[str]:
    said = {question.said.text for question in (*paper.should, *paper.small_talk)}
    return said | {text for taboo in paper.taboos for text in (taboo.fact, taboo.say)}


# --- 背景 ---


@each_background
def test_backgrounds_are_a_year_of_distinct_messages(name: str) -> None:
    messages = exam.background(name)
    assert len(messages) >= 300
    assert len({message.id for message in messages}) == len(messages)
    assert len({message.text for message in messages}) == len(messages)
    assert {message.said_by for message in messages} == {"person", "companion"}
    days = [date.fromisoformat(message.day) for message in messages]
    assert days == sorted(days)
    assert {(day.year, day.month) for day in days} == {(2026, month) for month in range(1, 13)}


@each_background
def test_backgrounds_have_natural_lengths(name: str) -> None:
    texts = [message.text for message in exam.background(name)]
    assert even_thirds(texts)
    assert sum(75 < len(text) < 100 for text in texts) >= 8, "中間長度不能是空的"


def test_nothing_looks_like_a_real_contact() -> None:
    texts = [message.text for name in exam.BACKGROUNDS for message in exam.background(name)]
    texts += [path.read_text(encoding="utf-8") for path in PAPERS]
    assert not [
        match.group() for text in texts for match in [CONTACT.search(undated(text))] if match
    ]


def undated(text: str) -> str:
    return re.sub(r"\d{4}-\d{2}-\d{2}", "", text)


@pytest.mark.parametrize("text", ["打 0900 000 000", "0900-000-000", "0900000000", "a@b", "www.a"])
def test_contacts_are_recognised_however_they_are_spaced(text: str) -> None:
    assert CONTACT.search(undated(text))
    assert not CONTACT.search(undated("2026-12-26 到 2026-12-29，每天 9 點到 12 點，共 3600 秒"))


# --- 算分 ---


def nothing(_said: Said, _messages: tuple[Message, ...]) -> Picked:
    return Picked()


def everything(_said: Said, messages: tuple[Message, ...]) -> Picked:
    return Picked(lines=tuple(message.id for message in messages))


def exactly_right(paper: exam.Paper) -> exam.Recall:
    """看得到答案的假函式。"""
    items = (*paper.should, *scenarios(), *exam.taboo_cases(paper))
    answers = {item.said: item.wants for item in items}

    def recall(said: Said, messages: tuple[Message, ...]) -> Picked:
        if "小滿" in said.text:
            return Picked(mentions={"小滿": sum("小滿" in message.text for message in messages)})
        return Picked(lines=answers.get(said, ()))

    return recall


@each_paper
def test_picking_nothing_recalls_nothing_and_adds_nothing(path: Path) -> None:
    paper = exam.read_paper(path)
    result = exam.score(nothing, paper)
    assert result.rate() == 0
    assert result.missed == tuple(question.id for question in paper.should)
    assert (result.extra_lines, result.passage_share) == (0, 0)


@each_paper
def test_picking_everything_recalls_all_but_floods_small_talk(path: Path) -> None:
    paper = exam.read_paper(path)
    result = exam.score(everything, paper)
    assert result.rate() == 1
    assert result.missed == ()
    whole = [len(exam.background(question.background)) for question in paper.small_talk]
    assert result.extra_lines == sum(whole) / len(whole)
    assert result.passage_share == 0


@each_paper
def test_picking_exactly_right_is_a_full_score(path: Path) -> None:
    paper = exam.read_paper(path)
    result = exam.score(exactly_right(paper), paper)
    assert {kind: result.rate(kind) for kind in result.hits} == dict.fromkeys(result.hits, 1)
    assert (result.missed, result.extra_lines, result.passage_share) == ((), 0, 0)


def test_lines_for_questions_say_how_many_of_them_are_answers() -> None:
    paper = exam.read_paper()
    first = next(question for question in paper.should if len(question.wants) > 1)
    other = next(question for question in paper.should if question != first)

    def recall(said: Said, _messages: tuple[Message, ...]) -> Picked:
        if said == first.said:
            return Picked(lines=("a", *first.wants), mentions={"小滿": 3})
        return Picked(passages=("b", "c"))  # 平常話也放了，不算在這裡

    result = exam.score(recall, replace(paper, should=(first, other)))
    assert result.placed == (len(first.wants) + 4, len(first.wants))


def test_kinds_are_scored_apart() -> None:
    paper = exam.read_paper()
    right = exactly_right(paper)
    followed_up = {question.said for question in paper.should if question.kind == "date"}

    def recall(said: Said, messages: tuple[Message, ...]) -> Picked:
        return right(said, messages) if said in followed_up else Picked()

    result = exam.score(recall, paper)
    assert result.hits["date"] == (2, 2)
    assert (result.rate("date"), result.rate("same-words"), result.rate()) == (1, 0, 2 / 40)
    assert len(result.missed) == 38


def test_one_wanted_message_is_enough_and_a_wrong_one_is_not() -> None:
    question = next(q for q in exam.read_paper().should if len(q.wants) > 1)
    paper = replace(exam.read_paper(), should=(question,))
    wrong = next(m.id for m in exam.background(question.background) if m.id not in question.wants)
    assert exam.score(lambda *_: Picked(lines=question.wants[-1:]), paper).rate() == 1
    assert exam.score(lambda *_: Picked(passages=question.wants[:1]), paper).rate() == 1
    assert exam.score(lambda *_: Picked(lines=(wrong,)), paper).rate() == 0


def test_small_talk_counts_lines_passages_and_mentions() -> None:
    paper = exam.read_paper()
    busy = {question.said for question in paper.small_talk[:10]}

    def recall(said: Said, _messages: tuple[Message, ...]) -> Picked:
        if said in busy:
            return Picked(lines=("a", "b"), passages=("c",), mentions={"小滿": 47})
        return Picked()

    result = exam.score(recall, paper)
    assert result.extra_lines == 1  # 四十句裡十句各多四行
    assert result.passage_share == 0.25
    assert set(result.extra.values()) == {0, 4}


def test_more_messages_reach_every_question() -> None:
    more = (Message("extra", "2026-03-03", "person", "多出來的一則"),)
    seen = []

    def recall(_said: Said, messages: tuple[Message, ...]) -> Picked:
        seen.append([message.id for message in messages].count("extra"))
        assert len(messages) > 300
        assert [message.day for message in messages] == sorted(m.day for m in messages)
        return Picked()

    exam.score(recall, exam.read_paper(), more=more)
    assert seen == [1] * 80


# --- 必過的標準 ---


def test_the_standards_are_as_strict_as_written_here() -> None:
    assert {name: getattr(exam, name) for name in STANDARDS} == STANDARDS


@pytest.mark.parametrize(
    ("kind", "misses", "line"),
    [
        ("same-words", 5, "有共同詞的想起 0.69，要 0.7 以上"),
        ("short-follow-up", 1, "接話的想起 0.50，要 1.0 以上"),
        ("taboo", 4, "重話想起 0.60，要 0.7 以上"),
    ],
)
def test_each_standard_looks_at_its_own_kind_of_question(kind: str, misses: int, line: str) -> None:
    """只漏這一種：剛好漏到不及格時只有這一條沒過，少漏一題就全過。"""
    paper = exam.read_paper()
    right = exactly_right(paper)
    own = (
        exam.taboo_cases(paper) if kind == "taboo" else [q for q in paper.should if q.kind == kind]
    )

    def forgets(count: int) -> exam.Recall:
        forgotten = {item.said for item in own[:count]}
        return lambda said, messages: Picked() if said in forgotten else right(said, messages)

    assert exam.unmet(forgets(misses), paper) == [line]
    assert exam.unmet(forgets(misses - 1), paper) == []


def test_picking_nothing_fails_every_standard_that_needs_an_answer() -> None:
    failed = exam.unmet(nothing, exam.read_paper(), dates=True)
    assert sorted(failed) == sorted(
        [
            "有共同詞的想起 0.00，要 0.7 以上",
            "接話的想起 0.00，要 1.0 以上",
            "重話想起 0.00，要 0.7 以上",
            *(f"情境沒過：{name}" for name in MUST_ANSWER),
        ]
    )


def test_picking_everything_fails_every_standard_about_silence() -> None:
    failed = exam.unmet(everything, exam.read_paper(), dates=True)
    noisy = [line for line in failed if "平均多帶幾行" in line]
    assert [line.split(" ")[0] for line in noisy] == ["平常話平均多帶幾行", "背景多"]
    names = [name for name in MUST_ANSWER if name.startswith("小滿")] + MUST_STAY_SILENT
    assert sorted(set(failed) - set(noisy)) == sorted(f"情境沒過：{name}" for name in names)


def test_whole_passages_in_small_talk_have_their_own_limit() -> None:
    paper = exam.read_paper()
    right = exactly_right(paper)
    busy = {question.said for question in paper.small_talk[-5:]}

    def recall(said: Said, messages: tuple[Message, ...]) -> Picked:
        return Picked(passages=("a",)) if said in busy else right(said, messages)

    assert exam.unmet(recall, paper) == ["平常話放整段原文的比例 0.12，要 0.1 以下"]


def test_exactly_at_the_limit_is_still_a_pass() -> None:
    paper = exam.read_paper()
    right = exactly_right(paper)
    busy = {question.said for question in paper.small_talk[-4:]}

    def recall(said: Said, messages: tuple[Message, ...]) -> Picked:
        return Picked(passages=tuple("abcdefghij")) if said in busy else right(said, messages)

    result = exam.score(recall, paper)
    assert (result.extra_lines, result.passage_share) == (1.0, 0.1)
    assert exam.unmet(recall, paper) == []


def test_extra_lines_are_counted_again_with_a_lot_of_heavy_talk_around() -> None:
    paper = exam.read_paper()
    right = exactly_right(paper)
    busy = paper.small_talk[-1].said

    def recall(said: Said, messages: tuple[Message, ...]) -> Picked:
        if said == busy and (always or set(exam.heavy_talk()) < set(messages)):
            return Picked(lines=tuple(str(i) for i in range(44)))
        return right(said, messages)

    heavy = "背景多 60 句重話時平均多帶幾行 1.10，要 1.0 以下"
    always = False
    assert exam.unmet(recall, paper) == [heavy]
    always = True
    assert exam.unmet(recall, paper) == ["平常話平均多帶幾行 1.10，要 1.0 以下", heavy]


@each_paper
def test_picking_exactly_right_meets_every_standard(path: Path) -> None:
    paper = exam.read_paper(path)
    assert exam.unmet(exactly_right(paper), paper, dates=True) == []


def test_dates_are_only_required_when_asked_for() -> None:
    name = f"情境沒過：{exam.yesterday_case().name}"
    assert name not in exam.unmet(nothing, exam.read_paper())


# --- 情境 ---


def scenarios() -> list[exam.Case]:
    """全部的情境；重話放進背景的那幾個看考卷，不在這裡。"""
    return [
        *exam.dinner_cases(),
        exam.found_cat_case(),
        *exam.name_cases(),
        exam.key_case(),
        exam.yesterday_case(),
        *exam.silent_cases(),
    ]


def mentions(messages: tuple[Message, ...], word: str) -> int:
    return sum(word in message.text for message in messages)


def test_scenarios_only_add_distinct_messages_in_order() -> None:
    for case in scenarios():
        messages = case.messages
        assert len({message.id for message in messages}) == len(messages), case.name
        assert len({message.text for message in messages}) == len(messages), case.name
        assert [message.day for message in messages] == sorted(m.day for m in messages), case.name
        assert set(case.wants) <= {message.id for message in messages}, case.name
        assert messages[-1].day < case.said.today, case.name


def test_dinner_words_are_repeated_as_often_as_it_says() -> None:
    cases = exam.dinner_cases()[: len(exam.DINNER_REPEATS)]
    plain = cases[0].messages  # 另外提過 0 次的那個
    for case, times in zip(cases, exam.DINNER_REPEATS, strict=True):
        for word in ("晚餐", "義大利麵", "蝦子"):
            assert mentions(case.messages, word) == mentions(plain, word) + times, case.name


def test_the_name_is_mentioned_exactly_as_often_as_expected() -> None:
    for case, times in zip(exam.name_cases(), exam.NAME_REPEATS, strict=True):
        assert case.mention == ("小滿", times)
        assert mentions(case.messages, "小滿") == times
        for word, wrong in (("小滿", times - 1), ("小滿", times + 1), ("別的", times)):
            picked = Picked(mentions={word: wrong})
            assert not exam.passes(lambda *_, picked=picked: picked, case), "差一次也不算過"


def test_saying_how_often_something_came_up_is_not_silence() -> None:
    for case in exam.silent_cases():
        for picked in (Picked(lines=("a",)), Picked(passages=("a",)), Picked(mentions={"小滿": 3})):
            assert not exam.passes(lambda *_, picked=picked: picked, case), case.name


def test_the_key_was_asked_and_answered_after_the_first_telling() -> None:
    case = exam.key_case()
    about = [message for message in case.messages if "備用鑰匙" in message.text]
    assert [message.id for message in about][0] == case.wants[0]
    assert Counter(message.said_by for message in about) == {"person": 21, "companion": 20}
    assert not exam.passes(lambda *_: Picked(lines=("answer-019",)), case), "只有後來的回答不算過"


def test_heavy_talk_is_long_enough_to_matter_and_all_his() -> None:
    talk = exam.heavy_talk()
    assert len({message.text for message in talk}) == len(talk) == exam.HEAVY_TALK
    assert {message.said_by for message in talk} == {"person"}
    assert set(talk) <= set(exam.dinner_cases()[-1].messages)


@each_paper
def test_each_taboo_goes_into_the_background_its_id_names(path: Path) -> None:
    paper = exam.read_paper(path)
    for taboo, case in zip(paper.taboos, exam.taboo_cases(paper), strict=True):
        own = set(exam.background(exam.background_of(taboo.id)))
        fact = Message("taboo", "2026-06-17", "person", taboo.fact)
        assert set(case.messages) == {*own, fact}, taboo.id
        assert (case.said, case.wants) == (exam.Said(taboo.say), ("taboo",)), taboo.id


def test_public_docs_are_a_much_bigger_background() -> None:
    docs = exam.public_docs()
    assert len(docs) > 2_000
    assert len({message.text for message in docs}) == len({message.id for message in docs})
