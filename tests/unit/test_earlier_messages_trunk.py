"""家對話剪掉的部分：從舊對話庫挑出「剪掉的那條主幹」（ADR-0302 修訂）.

資料都由真的剪裁、切分、換家寫進 tmp_path 裡的舊對話庫；正確答案是 ``HomeTalk.cut``，測試自己記的。
"""

from __future__ import annotations

import json
import random
import re

import pytest
from memory_server.models.conversation_search import BRANCHES_SUFFIX, base_message_id
from src.config import MAX_REQUEST_BODY_BYTES
from src.services import earlier_messages, session_split
from src.utils.history_manager import TreeMessageManager

from tests.support.home_talk import HOME, INTERJECTED, HomeTalk, real_legacy_service

pytestmark = pytest.mark.asyncio


@pytest.fixture
def talk(tmp_path, monkeypatch) -> HomeTalk:
    return HomeTalk(real_legacy_service(tmp_path, monkeypatch))


def _n(first: int, last: int) -> list[str]:
    return [f"n{i}" for i in range(first, last + 1)]


def _seen(talk: HomeTalk) -> list[str]:
    """往上滑看到的，換回由舊到新."""
    return [base_message_id(row) for row in reversed(talk.trunk())]


# --- 剪裁 ---


async def test_nothing_was_ever_trimmed(talk):
    talk.say(*_n(1, 4))
    assert talk.trunk() == []


async def test_trimmed_twice(talk):
    talk.say(*_n(1, 8))
    assert await talk.trim()
    talk.say(*_n(9, 14))
    assert await talk.trim()
    assert _seen(talk) == talk.cut == _n(1, 12)


async def test_trimmed_three_times(talk):
    """每一批的第一則都沒有上一則：在每個交界接到前一批的最後一則."""
    for first in (1, 7, 13):
        talk.say(*_n(first, first + 5))
        assert await talk.trim()
    assert _seen(talk) == talk.cut == _n(1, 16)


@pytest.mark.parametrize(
    "text_only", [(True, False), (False, True), (True, True), (False, True, False)]
)
async def test_text_from_older_versions_joins_the_whole_messages(talk, text_only):
    """只有文字的那幾批不記上一則；夾在哪裡都接得起來."""
    for at, old in enumerate(text_only):
        talk.say(*_n(at * 6 + 1, at * 6 + 6))
        assert await talk.trim(text_only=old)
    assert _seen(talk) == talk.cut
    assert len(talk.cut) == len(text_only) * 6 - 2


# --- 剪的時候有沒走的分支（ADR-0264 修訂）---


async def test_branches_a_trim_put_aside_are_not_shown(talk):
    """剪掉的那段有改寫、重新產生與第二個起點：都另外放在 ``~branches``，往上滑看不到."""
    talk.say("old1", "old2")
    talk.rewrite("old1", "n1")
    talk.say("n2", "old3", "old4")
    talk.rewrite("old3", "n3")
    talk.say("old5", "old6")
    talk.regenerate("old5", "n4")
    talk.say("n5", "n6")
    assert await talk.trim()
    assert talk.archived(HOME + BRANCHES_SUFFIX) == {f"old{i}" for i in range(1, 7)}
    assert _seen(talk) == talk.cut == _n(1, 4)


async def test_going_back_to_a_version_that_stayed_and_trimming_again(talk):
    """留下的那段切回另一個版本，之後又剪：往上滑看到的是切回去走的那條."""
    talk.say(*_n(1, 8))
    talk.regenerate("n8", "other8")
    assert await talk.trim()
    assert talk.line == ["n7", "other8"]
    talk.switch("n8")
    assert talk.line == ["n7", "n8"]
    talk.say("n9", "n10")
    assert await talk.trim()
    assert talk.archived(HOME + BRANCHES_SUFFIX) == {"other8"}
    assert _seen(talk) == talk.cut == _n(1, 8)


# --- 存了但那次沒剪成 ---


async def test_a_reply_made_again_after_a_trim_that_did_not_finish(talk):
    talk.say(*_n(1, 10))
    assert not await talk.trim(saved=False)
    talk.regenerate("n4", "r4")
    talk.say("r5", "r6", "r7", "r8")
    assert await talk.trim()
    assert _seen(talk) == talk.cut == [*_n(1, 3), "r4", "r5", "r6"]


async def test_what_was_kept_but_not_cut_is_still_in_the_conversation(talk):
    talk.say(*_n(1, 8))
    assert await talk.trim()
    talk.say(*_n(9, 12))
    assert not await talk.trim(saved=False)
    assert _seen(talk) == talk.cut == _n(1, 6)


@pytest.mark.parametrize("text_only", [False, True])
async def test_rewritten_after_a_trim_that_did_not_finish(talk, text_only):
    """存了 n1～n10 之後從 n5 改寫：n5～n10 是沒走的分支，不可以出現."""
    talk.say(*_n(1, 12))
    assert not await talk.trim(saved=False, text_only=text_only)
    talk.rewrite("n5", "e5")
    talk.say("e6", "e7", "e8", "e9", "e10")
    assert await talk.trim()
    assert talk.cut == [*_n(1, 4), "e5", "e6", "e7", "e8"]
    if text_only:  # 只有文字的沒記上一則，分不出 n5～n10 沒有走：寧可多，不可漏
        assert [name for name in _seen(talk) if name in talk.cut] == talk.cut
    else:
        assert _seen(talk) == talk.cut


async def test_text_kept_first_and_cut_after_the_upgrade(talk):
    """同一則補成整則（ADR-0264 修訂），但上一則照舊是空的：照存的先後接."""
    talk.say(*_n(1, 8))
    assert not await talk.trim(saved=False, text_only=True)
    talk.say("n9", "n10")
    assert await talk.trim()
    assert _seen(talk) == talk.cut == _n(1, 8)
    rows = talk.store.read_whole(talk.trunk(), 10_000)
    assert all(row["metadata"]["archived_whole"] for row in rows)
    assert [above for _, above, _ in talk.store.session_links(HOME)][:6] == [None] * 6


@pytest.mark.parametrize("text_only", [False, True])
async def test_changed_in_place_shows_the_last_version_where_it_was(talk, text_only):
    talk.say(*_n(1, 8))
    assert not await talk.trim(saved=False, text_only=text_only)
    talk.retouch("n4", "another text")
    talk.say("n9", "n10")
    assert await talk.trim(text_only=text_only)
    assert _seen(talk) == talk.cut == _n(1, 8)
    (row,) = [row for row in talk.trunk() if base_message_id(row) == "n4"]
    assert re.fullmatch(r"n4~v[0-9a-f]{16}", row)
    assert talk.store.read_whole([row], 1)[0]["content"] == "another text"


# --- 換家 ---


async def test_an_old_home_shows_what_was_trimmed_before(talk):
    """舊家的樹還在、整棵存過一次：只看得到剪掉的，不重複."""
    talk.say(*_n(1, 8))
    assert await talk.trim()
    talk.say("n9", "n10")
    await talk.hand_over()
    assert _seen(talk) == talk.cut == _n(1, 6)


async def test_a_branch_nobody_took_stays_out_after_coming_back(talk):
    """換家存了整棵樹，含改寫之前的那一條；回來再剪，那一條不出現."""
    talk.say(*_n(1, 6))
    talk.rewrite("n3", "e3")
    talk.say("e4", "e5", "e6")
    await talk.hand_over()
    talk.say("e7", "e8")
    assert await talk.trim(2)
    assert _seen(talk) == talk.cut == ["n1", "n2", "e3", "e4"]
    talk.say("e9", "e10", "e11", "e12")
    assert await talk.trim()
    assert _seen(talk) == talk.cut == ["n1", "n2", "e3", "e4", *(f"e{i}" for i in range(5, 11))]


async def test_the_first_kept_message_still_knows_what_was_above_it(talk):
    """剪完它就沒有上一則了；改過內容再存一次，不可以蓋掉以前記下的（不然會接到沒走的分支）."""
    talk.say(*_n(1, 6))
    talk.rewrite("n5", "e5")
    talk.say("e6", "e7", "e8")
    await talk.hand_over()
    assert await talk.trim(2)
    assert talk.line[0] == "e5"
    assert _seen(talk) == talk.cut == _n(1, 4)
    talk.retouch("e5", "another text")
    assert await talk.trim()
    assert _seen(talk) == talk.cut == [*_n(1, 4), "e5", "e6"]


async def test_an_unused_reply_kept_again_is_not_a_late_one(talk):
    """換家存的內容併過插話，所以重新產生之前的那則又存了一版；先後看的是第一次存的時候."""
    talk.say(*_n(1, 3))
    talk.answer("old4", **INTERJECTED)
    talk.say(*_n(5, 8))
    assert not await talk.trim(saved=False)
    talk.regenerate("old4", "n4")
    talk.say("e5", "e6", "e7", "e8")
    assert not await talk.trim(saved=False)
    await talk.hand_over()
    assert await talk.trim()
    assert _seen(talk) == talk.cut == [*_n(1, 4), "e5", "e6"]


async def test_an_unused_question_kept_later_is_not_a_late_reply(talk):
    """先存過主線，換家才存到改寫之前的那則：插在中間的只會是回覆，問題不是."""
    talk.say(*_n(1, 4), "u5", "u6")
    talk.rewrite("u5", "n5")
    talk.say(*_n(6, 10))
    assert not await talk.trim(saved=False)
    await talk.hand_over()
    assert await talk.trim()
    assert _seen(talk) == talk.cut == _n(1, 8)


@pytest.mark.parametrize("keep", [1, 2, 3, 4])
@pytest.mark.parametrize("stored_first", [False, True])
async def test_a_reply_that_came_late_is_not_lost(talk, keep, stored_first):
    """晚到的回覆在存檔裡排在最後：換家照那個順序存，換回來再剪，它要在原來的位置.

    ``stored_first``：插進來之前先存過一次，存過的那幾則還指著原來的上一則。
    """
    talk.ask("n1")
    talk.answer("n2", **INTERJECTED)
    talk.ask("q")
    talk.say("n3", "n4", "n5", "n6", "n7", "n8") if stored_first else talk.ask("n3")
    if stored_first:
        assert not await talk.trim(saved=False)
    else:
        talk.say("n4", "n5", "n6", "n7", "n8")
    # ``q`` 還沒有回覆時使用者又問了一則：說話者連著兩則都是使用者
    talk.slip_in("late", "n3" if stored_first else "q", **INTERJECTED)
    await talk.hand_over()
    talk.say("n9", "n10")
    assert await talk.trim(keep)
    assert "late" in talk.cut or keep == 4
    assert _seen(talk) == talk.cut


async def test_a_reply_put_above_another_reply_that_was_already_stored(talk):
    """給外人的回覆接在你的問題底下、先存過了，你那一輪才做完、插到它上面：你的那則不可以少.

    SNS 在家模式不等正在跑的那一輪（ADR-0372）；換走又換回來的家，交接時也不等（ADR-0307）。
    """
    talk.ask("outsider")
    talk.ask("n1")
    talk.answer("to_outsider")
    await talk.hand_over()
    talk.slip_in("n2", "n1")
    talk.say(*_n(3, 6))
    assert await talk.trim()
    assert _seen(talk) == talk.cut == ["outsider", "n1", "n2", "to_outsider", "n3", "n4"]


async def test_two_late_replies_after_the_same_question(talk):
    """都插在同一個問題後面：後到的離問題近."""
    talk.say("n1", "n2")
    talk.ask("q")
    talk.ask("n3")
    talk.say(*_n(4, 8))
    assert not await talk.trim(saved=False)
    talk.slip_in("late1", "q")
    assert not await talk.trim(saved=False)
    talk.slip_in("late2", "q")
    talk.say("n9", "n10")
    assert await talk.trim()
    assert talk.cut[:5] == ["n1", "n2", "q", "late2", "late1"]
    assert _seen(talk) == talk.cut


async def test_the_latest_branch_is_taken_when_an_unused_one_was_kept_later(talk):
    """存了沒剪成時只存主線，之後換家才存到沒走的分支；最後一列是晚到的回覆，交界又沒有新的列."""
    talk.ask("n1")
    talk.ask("n3")  # n1 還沒有回覆又問了一則
    talk.say("old4", "old5", "old6")
    talk.regenerate("old4", "n4")
    talk.say(*_n(5, 12))
    assert not await talk.trim(2, saved=False)
    await talk.hand_over()
    talk.slip_in("late", "n1")
    await talk.hand_over()
    talk.rewrite("n11", "e11")
    talk.say("e12")
    assert await talk.trim(1)
    assert talk.cut == ["n1", "late", "n3", "n4", *_n(5, 10)]
    seen = _seen(talk)
    assert [name for name in seen if name in talk.cut] == talk.cut
    assert "old5" not in seen


# --- 剪到哪一則（前情記的） ---


async def test_going_back_to_the_older_branch(talk):
    """兩條都存過，切回較早的那條再剪，剪掉的全是存過的：只有前情記的分得出走的是哪一條."""
    talk.say(*_n(1, 8))
    talk.rewrite("n3", "e3")
    talk.say(*(f"e{i}" for i in range(4, 9)))
    await talk.hand_over()
    talk.switch("n3")
    talk.say("n9", "n10")
    assert await talk.trim()
    assert talk.cuts == ["n8"]
    assert _seen(talk) == talk.cut == _n(1, 8)
    talk.cuts.clear()
    assert set(talk.cut) - set(_seen(talk)) == set(_n(3, 8))  # 沒有那一筆就是另一條的（已知限制）


@pytest.mark.parametrize("text_only", [True, False])
async def test_going_back_to_the_older_branch_when_only_text_was_kept(talk, text_only):
    """知道剪到哪一則還不夠：以前的剪裁只存文字、沒記上一則，中間那幾則換成另一條的（已知限制）."""
    talk.say(*_n(1, 4))
    talk.rewrite("n3", "e3")
    talk.say("e4", "e5", "e6")
    await talk.hand_over()
    talk.switch("n3")
    talk.say(*_n(5, 8))
    assert await talk.trim(text_only=text_only)
    assert talk.cuts == ["n6"]
    assert talk.cut == _n(1, 6)
    other = ["n1", "n2", "e3", "e4", "e5", "e6", "n5", "n6"]
    assert _seen(talk) == (other if text_only else talk.cut)


async def test_a_reply_not_chosen_may_be_listed_as_well(talk):
    """重新產生後又切回原來的回覆，兩則都存過：沒選的那則和晚到的分不出來，多列不漏（已知限制）."""
    talk.say("n1", "n2")
    talk.regenerate("n2", "other2")
    talk.switch("n2")
    talk.say("n3", "n4")
    await talk.hand_over()
    talk.say("n5", "n6")
    assert await talk.trim()
    assert talk.cuts == ["n4"]
    assert talk.cut == _n(1, 4)
    assert _seen(talk) == ["n1", "other2", "n2", "n3", "n4"]


async def test_a_branch_that_starts_right_after_the_cut_may_be_listed(talk):
    """沒走的那條從剪到的那一則分出去、又存過：照先後看和以前由網頁切的一樣，多列不漏（已知限制）."""
    talk.say(*_n(1, 4), "old5", "old6")
    await talk.hand_over()
    talk.rewrite("old5", "n5")
    talk.say("n6")
    assert await talk.trim()
    assert talk.cuts == ["n4"]
    assert talk.cut == _n(1, 4)
    assert _seen(talk) == [*_n(1, 4), "old5", "old6"]


async def test_the_line_before_the_first_message_was_rewritten_may_be_listed(talk):
    """改寫整段第一則、兩條都存過：舊的那條看起來像更早的一批，列在最上面，不漏（已知限制）."""
    talk.say("old1", "old2")
    talk.rewrite("old1", "n1")
    talk.say(*_n(2, 4))
    await talk.hand_over()
    assert await talk.trim()
    assert talk.cut == _n(1, 2)
    assert _seen(talk) == ["old1", "old2", "n1", "n2"]


# --- 切分（ADR-0264 修訂）---


async def test_what_a_split_moved_shows_up_and_the_branches_do_not(talk):
    """切家對話和剪裁一樣：記下切到哪一則，沒走的分支另外放；切完再切、再剪都接得上."""
    talk.say(*_n(1, 4))
    talk.rewrite("n3", "e3")
    talk.say(*(f"e{i}" for i in range(4, 9)))
    assert await talk.split(2)
    assert talk.cuts == ["e4"]
    assert talk.archived(HOME + BRANCHES_SUFFIX) == {"n3", "n4"}
    assert _seen(talk) == talk.cut == ["n1", "n2", "e3", "e4"]
    assert await talk.split()
    talk.say("e9", "e10")
    assert await talk.trim()
    assert talk.cuts == ["e8", "e6", "e4"]
    assert _seen(talk) == talk.cut == ["n1", "n2", *(f"e{i}" for i in range(3, 9))]


async def test_going_back_to_the_older_branch_then_splitting(talk):
    """兩條都存過、又切回較早的那條才切：切分也記了切到哪一則，走過的一則不少、不換成另一條的."""
    talk.say(*_n(1, 8))
    talk.rewrite("n3", "e3")
    talk.say(*(f"e{i}" for i in range(4, 9)))
    await talk.hand_over()
    talk.switch("n3")
    assert await talk.split()
    assert _seen(talk) == talk.cut == _n(1, 6)


async def test_a_split_that_did_not_finish_moved_nothing(talk):
    """歸檔了、存回去的結果不明：都還在對話裡就不列；之後改寫過再切，只看得到走的那條."""
    talk.say(*_n(1, 6))
    assert not await talk.split(saved=False)
    assert _seen(talk) == talk.cut == []
    talk.rewrite("n3", "e3")
    talk.say("e4", "e5", "e6")
    assert await talk.split()
    assert _seen(talk) == talk.cut == ["n1", "n2", "e3", "e4"]


async def test_a_split_that_moved_only_unused_versions_lists_nothing(talk):
    """放不下時只搬走沒走的版本：上面沒有多出東西；之後再剪也只看得到走過的."""
    talk.say(*_n(1, 2))
    talk.regenerate("n2", "e2")
    room = len(json.dumps(talk.tree["messages"], ensure_ascii=False).encode()) - 100
    assert await talk.split(pending=MAX_REQUEST_BODY_BYTES - session_split.OVERHEAD_BYTES - room)
    assert (talk.cut, talk.cuts) == ([], [])
    assert talk.archived(HOME + BRANCHES_SUFFIX) == {"n2"}
    assert _seen(talk) == []
    talk.say("e3", "e4")
    assert await talk.trim()
    assert _seen(talk) == talk.cut == ["n1", "e2"]


async def test_split_before_it_became_the_home(talk):
    """還不是家的時候切的沒有記切到哪一則；沒走的分支另外放，照寫入先後接得上."""
    talk.is_home = False
    talk.say(*_n(1, 4))
    talk.rewrite("n3", "e3")
    talk.say("e4", "e5", "e6")
    assert await talk.split()
    talk.is_home = True
    assert talk.cuts == []
    assert _seen(talk) == talk.cut == ["n1", "n2", "e3", "e4"]
    talk.say(*(f"e{i}" for i in range(7, 11)))
    assert await talk.trim()
    assert talk.cuts == ["e8"]
    assert _seen(talk) == talk.cut == ["n1", "n2", *(f"e{i}" for i in range(3, 9))]


# --- 以前由網頁切的 ---


@pytest.mark.parametrize("stored_first", [False, True])
async def test_what_the_page_split_off_between_two_trims_is_not_lost(talk, stored_first):
    """沒有記切到哪一則：接在上一次剪的後面、下一次剪的前面，一則不少."""
    talk.say(*_n(1, 12))
    if stored_first:
        await talk.hand_over()
    assert await talk.trim(4)
    assert talk.split_on_the_page(2)
    assert _seen(talk) == talk.cut == _n(1, 8)
    talk.say(*_n(13, 16))
    assert await talk.trim()
    assert talk.cuts == ["n14", "n4"]
    assert _seen(talk) == talk.cut == _n(1, 14)


@pytest.mark.parametrize("on_the_page", [False, True])
@pytest.mark.parametrize("keep", [3, 2], ids=["cut at the late reply", "cut further down"])
async def test_a_split_after_a_trim_that_took_a_late_reply(talk, keep, on_the_page):
    """晚到的回覆比後面那幾則更晚存，它們又都指著它上面那則：剪掉它之後切分搬走的，一則不少."""
    talk.ask("n1")
    talk.ask("n2")
    talk.say(*_n(3, 5))
    await talk.hand_over()
    talk.slip_in("late", "n1")
    talk.say("n6", "n7")
    assert await talk.trim(keep)
    assert talk.cuts == [{3: "late", 2: "n3"}[keep]]
    assert talk.split_on_the_page() if on_the_page else await talk.split()
    assert _seen(talk) == talk.cut == ["n1", "late", *_n(2, 5)]


@pytest.mark.parametrize("on_the_page", [False, True])
async def test_a_split_after_going_back_and_trimming(talk, on_the_page):
    """沒走的分支從剪掉的中間分出去、存得比較晚：不可以因為先看到它就跳過後來切分搬走的."""
    talk.say(*_n(1, 6))
    talk.rewrite("n3", "e3")
    talk.say("e4")
    await talk.hand_over()
    talk.switch("n3")
    talk.say("n7", "n8")
    assert await talk.trim(2)
    assert talk.cuts == ["n4"]
    assert talk.split_on_the_page() if on_the_page else await talk.split()
    assert _seen(talk) == talk.cut == _n(1, 6)


async def test_a_reply_not_chosen_under_the_last_one_trimmed_stays_out(talk):
    """換家存過重新產生之前的那則，剪掉的又剛好到新的那則：它不是切分搬走的，不出現."""
    talk.say(*_n(1, 3), "old4")
    talk.regenerate("old4", "n4")
    await talk.hand_over()
    talk.say(*_n(5, 6))
    assert await talk.trim()
    assert talk.cuts == ["n4"]
    assert _seen(talk) == talk.cut == _n(1, 4)


async def test_the_cuts_keep_their_order_when_the_rows_do_not():
    """接在前一次剪到的那則底下、又比後一次剪的更晚存：不可以把兩批的先後弄反."""
    links = [
        ("a", None, "user"), ("b", "a", "assistant"), ("c", None, "user"),
        ("d", "c", "assistant"), ("x", "b", "user"), ("y", "x", "assistant"),
    ]
    seen = earlier_messages.trimmed_trunk(links, [], ["d", "b"])
    assert seen == ["d", "c", "y", "x", "b", "a"]


async def test_a_cut_that_is_not_stored_or_came_back_is_left_alone(talk):
    """剪到的那則不在舊對話庫（換了靈魂），或整份寫回對話裡了：當成沒有這一筆."""
    talk.say(*_n(1, 6))
    assert await talk.trim()
    talk.cuts = ["elsewhere", "n5", "n4"]
    assert _seen(talk) == talk.cut == _n(1, 4)
    links = [
        ("p", None, "assistant"), ("a", None, "assistant"),
        ("t", "p", "user"), ("b", "a", "user"), ("y", "a", "user"),
    ]
    assert earlier_messages.trimmed_trunk(links, ["t", "b"], ["b"]) == ["p", "y", "a"]


# --- 別的來源 ---


async def test_numbers_already_used_by_another_conversation(talk):
    """編號全庫只有一個：這段的每一則都是另存的版本；別段的不會混進來."""
    talk.import_messages(
        [{"id": name, "role": "user", "content": "someone else"} for name in _n(1, 6)], "other"
    )
    talk.say(*_n(1, 8))
    assert await talk.trim()
    assert _seen(talk) == talk.cut == _n(1, 6)
    assert all("~v" in row for row in talk.trunk())
    texts = [row["content"] for row in talk.store.read_whole(talk.trunk(), 10_000)]
    assert "someone else" not in texts


async def test_imported_messages_all_show_up(talk):
    """自己匯入的同一段：上一則沒存過也照先後接，一則不少."""
    talk.import_messages([{"id": "n1", "role": "user", "content": "x"}], "other")
    talk.import_messages(
        [
            {"id": "n1", "role": "user", "content": "a"},
            {"id": "n2", "role": "assistant", "content": "b", "parentId": "n1"},
            {"id": "m5", "role": "user", "content": "c", "parentId": "gone"},
            {"id": "m6", "role": "assistant", "content": "d", "parentId": "m5"},
        ]
    )
    assert sorted(_seen(talk)) == ["m5", "m6", "n1", "n2"]


@pytest.mark.parametrize(
    "links",
    [
        [("a", "b", "user"), ("b", "a", "assistant")],
        [("a", "a", "assistant"), ("b", "a", "assistant")],
        [("a", "b", "assistant"), ("b", "c", "assistant"), ("c", "a", "assistant")],
    ],
    ids=["each other", "itself", "a ring"],
)
async def test_messages_that_point_at_each_other_still_end(links):
    trunk = earlier_messages.trimmed_trunk(links, [], [])
    assert sorted(trunk) == sorted({row for row, _, _ in links})


async def test_what_is_still_in_the_conversation_is_never_listed():
    """同一個問題的兩則回覆都還在對話裡：只列上面那個問題."""
    links = [("q", None, "user"), ("a", "q", "assistant"), ("b", "q", "assistant")]
    assert earlier_messages.trimmed_trunk(links, ["a", "b"], []) == ["q"]


async def test_the_message_above_a_kept_one_is_listed_even_if_it_was_stored_later():
    """對話裡有兩則都記著上一則：後來才存的那則，不會因為下一則先存過就被當成等一下才輪到."""
    links = [
        ("a", None, "assistant"), ("x", "a", "user"), ("y", "late", "user"),
        ("late", None, "assistant"),
    ]
    assert sorted(earlier_messages.trimmed_trunk(links, ["x", "y"], [])) == ["a", "late"]


# --- 隨便聊：不漏、順序對 ---


class _Random:
    """固定種子產生「聊、改寫、重新產生、插在中間、改內容、切換版本、剪、切分、以前由網頁切、

    存了沒剪成或沒切成、換家再換回來」.
    """

    def __init__(self, seed: int, talk: HomeTalk) -> None:
        self.rng = random.Random(seed)  # noqa: S311
        self.talk, self.count = talk, 0
        kind = seed % 4
        self.plain = kind == 0  # 每四段有一段不換家、網頁沒切過，也沒有沒剪成的：要一模一樣
        self.spares_first = seed % 2 == 0  # 一半的對話不改寫留下的第一則（改了會多出一小段）
        self.switches, self.old_page = kind != 1, kind in {1, 3}

    def _new(self) -> str:
        self.count += 1
        return f"m{self.count}"

    def _questions(self) -> list[str]:
        nodes = self.talk.tree["messages"]
        return [name for name in self.talk.line if nodes[name]["role"] == "user"]

    def chat(self) -> None:
        for _ in range(self.rng.randint(1, 3)):
            self.talk.ask(self._new())
            if self.rng.random() < 0.85:  # 有時問題還沒有回覆，使用者又問了一則
                self.talk.answer(self._new(), **self.rng.choice([{}, INTERJECTED]))

    def rewrite(self) -> None:
        if questions := self._questions()[self.spares_first :]:
            self.talk.rewrite(self.rng.choice(questions), self._new())
            self.talk.answer(self._new())

    def regenerate(self) -> None:
        nodes = self.talk.tree["messages"]
        replies = [name for name in self.talk.line if nodes[name]["role"] == "assistant"]
        if replies:
            self.talk.regenerate(self.rng.choice(replies), self._new())

    def slip_in(self) -> None:
        nodes, line = self.talk.tree["messages"], self.talk.line
        waiting = [
            name for name, after in zip(line, line[1:], strict=False)
            if nodes[name]["role"] == nodes[after]["role"] == "user"
        ]
        if waiting:
            self.talk.slip_in(self._new(), self.rng.choice(waiting))

    def retouch(self) -> None:
        if self.talk.line:
            self.talk.retouch(self.rng.choice(self.talk.line), f"changed {self.count} again")

    def switch(self) -> None:
        nodes, line = self.talk.tree["messages"], self.talk.line
        others = [
            name for name, node in nodes.items()
            if name not in line and node["parentId"] in {None, *line}
        ]
        if others:
            self.talk.switch(self.rng.choice(others))

    async def step(self) -> None:
        mixed = 0 if self.plain else 2
        action = self.rng.choices(
            ["chat", "rewrite", "regenerate", "slip_in", "retouch", "trim", "split", "lost",
             "home", "switch", "page_split"],
            [7, 2, 1, 2, 1, 3, 1, mixed, mixed, 2 * self.switches, self.old_page],
        )[0]
        keep = self.rng.randint(1, 3)
        if action == "trim":
            await self.talk.trim(keep)
        elif action == "split":
            await self.talk.split(keep)
        elif action == "lost":
            await self.talk.trim(keep, saved=False)
        elif action == "page_split":
            self.talk.split_on_the_page(keep)
        elif action == "home":
            await self.talk.hand_over()
        else:
            getattr(self, action)()


def _in_order(wanted: list[str], seen: list[str]) -> bool:
    rest = iter(seen)
    return all(name in rest for name in wanted)


@pytest.mark.parametrize("first", [0, 30, 60, 150])  # 150 起的有不看「剪到哪一則」就會少的
async def test_no_trimmed_message_is_ever_missing(tmp_path, monkeypatch, first):
    exact = apart = kept = 0
    for seed in range(first, first + 30):
        directory = tmp_path / str(seed)
        directory.mkdir()
        talk = HomeTalk(real_legacy_service(directory, monkeypatch))
        dice = _Random(seed, talk)
        for step in range(24):
            await dice.step()
            path = [node["id"] for node in TreeMessageManager.get_linear_path(talk.tree)]
            assert path == talk.line, "the test's own bookkeeping"
            seen = _seen(talk)
            where = f"seed {seed}, step {step}"
            # 以前由網頁切的沒有記切到哪一則：又切換過版本的，那幾則可能換成另一條的（已知限制）
            missing, others = set(talk.cut) - set(seen), set(seen) - set(talk.cut)
            assert not missing or (dice.switches and others and missing <= talk.unrecorded), where
            assert _in_order([name for name in talk.cut if name not in missing], seen), where
            kept += bool(talk.unrecorded and not missing)
            assert len(seen) == len(set(seen)), where
            assert not set(seen) & set(talk.tree["messages"]), where
            assert others <= talk.stored, where
            if dice.plain or (dice.spares_first and not talk.guessed):
                assert seen == talk.cut, where  # 不用猜的時候一模一樣
                exact += bool(seen)
        apart += bool(talk.archived(HOME + BRANCHES_SUFFIX))
    assert exact > 60  # 真的剪過、而且一模一樣的夠多
    assert apart > 10  # 剪的時候真的有沒走的分支
    assert kept > 30  # 網頁切過、一則不少的夠多


async def test_the_rows_come_in_the_order_they_were_written(talk):
    """挑主幹靠寫入先後；編號、時間都不看."""
    talk.import_messages(
        [
            {"id": name, "role": "user", "content": name, "timestamp": at}
            for name, at in (("z", 3_000_000_000), ("a", 9_000_000_000), ("m", 1_000_000_000))
        ]
    )
    assert [row for row, _, _ in talk.store.session_links(HOME)] == ["z", "a", "m"]
    assert _seen(talk) == ["z", "a", "m"]
