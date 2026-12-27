"""自動想起整步（ADR-0383）：找、核對、放；做不到就像沒有這個功能；索引跟得上.

對話庫、舊對話庫、索引都是真的（沙盒）；只有時限與開關換掉。
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiosqlite
import pytest
from src.adapters.content_normalize import request_text
from src.services import (
    destructive_ops,
    recall_index,
    recall_service,
    recall_talks,
    session_split,
)
from src.services.agent_reset import orchestrator
from src.utils import async_db
from src.utils.task_utils import cancel_all_background_tasks
from src.utils.user_intent import said_just_now

from tests.support.conversation_search import conversation_db as conversation_db
from tests.support.recall import (
    ALLERGY,
    DAY,
    DINNER,
    ME,
    T0,
    allergic,
    connection_threads,
    longest_pause,
    node,
    say,
    say_and_see,
    settle,
    the_index,
    threads_down_to,
    tree_of,
)
from tests.support.recall import recall_on as recall_on
from tests.support.session_scope import ADMIN, HUMAN, A, ui_save
from tests.support.session_scope import scope_db as scope_db

pytestmark = pytest.mark.usefixtures("recall_on")

WHALES = "鯨魚標本室先鎖起來，等我下個月回國再清點"


# --- 他這一則 ---


def _user(text, **more):
    return {"role": "user", "content": text, **more}


def test_what_he_just_said():
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    asked = json.dumps([{"type": "text", "text": "這隻貓叫什麼"}, picture])
    assert said_just_now([_user("昨天"), _user(asked)]) == ("這隻貓叫什麼", "昨天")
    assert said_just_now([_user(asked), _user("後來呢")]) == ("後來呢", "這隻貓叫什麼")
    assert said_just_now([_user("長" * 9999), _user("後來呢")]) == ("後來呢", "長" * 2000)
    assert said_just_now([_user("昨天"), _user(json.dumps([picture]))]) is None
    assert said_just_now([_user("昨天"), _user("【系統】繼續")]) is None
    assert said_just_now([_user("昨天"), _user("繼續", name="System")]) is None
    assert said_just_now([_user("昨天"), {"role": "assistant", "content": "好"}]) is None
    assert said_just_now([]) is None


# --- 做不到的時候 ---


async def test_one_locked_read_does_not_turn_it_off(conversation_db, monkeypatch):
    await conversation_db.ui("s", "", messages=allergic())
    real, left = recall_talks.get_async_db, [aiosqlite.OperationalError("database is locked")]

    def once():
        if left:
            raise left.pop()
        return real()

    monkeypatch.setattr(recall_talks, "get_async_db", once)
    recall_service._index_for(A, ME)
    await settle()
    assert not recall_service._indexes
    assert ALLERGY in await say(DINNER)


async def test_a_full_disk_drops_that_index_only(conversation_db, monkeypatch):
    await conversation_db.ui("s", "", messages=allergic())
    assert await say(DINNER)
    index = the_index()
    full = AsyncMock(side_effect=aiosqlite.OperationalError("database or disk is full"))
    monkeypatch.setattr(index, "_add", full)
    recall_service.after_change("s")
    await settle()
    assert not recall_service._indexes
    assert not recall_service._unclosed
    assert index._db is None
    assert ALLERGY in await say(DINNER)


async def test_no_search_support(conversation_db, monkeypatch):
    monkeypatch.setattr(recall_index, "_SCHEMA", ("CREATE VIRTUAL TABLE x USING fts99(a)",))
    assert await say(DINNER) == ""
    assert await say("之前說的蝦子過敏是怎麼回事？") == ""
    await settle()
    assert not recall_service._indexes


async def test_a_locked_database_does_not_hold_up_the_reply(conversation_db, monkeypatch):
    """真的鎖住：取消查到一半的 SQL 要等它跑完，所以時間到了不能等取消."""
    await conversation_db.ui("s", "", messages=allergic())
    assert ALLERGY in await say(DINNER)
    monkeypatch.setattr(recall_service, "RECALL_SECONDS", 0.3)
    async with async_db.get_async_db() as other:
        await other.execute("PRAGMA locking_mode = EXCLUSIVE")
        await other.execute("BEGIN EXCLUSIVE")

        async def unlock():
            await asyncio.sleep(2)
            await other.rollback()

        waiting = asyncio.create_task(unlock())
        began = time.perf_counter()
        assert await say(DINNER, wait=False) == ""
        assert time.perf_counter() - began < 1
        await waiting
    await settle()
    monkeypatch.setattr(recall_service, "RECALL_SECONDS", 5)
    assert ALLERGY in await say(DINNER)


async def test_one_unreadable_conversation_only_loses_itself(conversation_db):
    await conversation_db.ui("bad", "", messages=allergic())
    await conversation_db.ui("good", "", messages=tree_of(
        node("g1", "user", "晚餐常煮義大利麵", T0)))
    block = await say(DINNER)
    assert ALLERGY in block and "常煮義大利麵" in block
    await conversation_db.execute("UPDATE user_sessions SET messages = '{壞' WHERE id = 'bad'")
    for _ in range(2):
        block = await say(DINNER)
        assert ALLERGY not in block
        assert "常煮義大利麵" in block


@pytest.mark.parametrize("slow_step", ["count", "check"])
async def test_a_slow_mention_count_keeps_the_rest(conversation_db, monkeypatch, slow_step):
    rows = [
        node(f"u{i}", "user", f"小滿第{i}次打針，獸醫說胃口變差要換飼料{i}", T0 + i * DAY)
        for i in range(12)
    ]
    await conversation_db.ui("s", "", messages=tree_of(*rows))
    assert "以前提過「打針」12 次" in await say("小滿打針")
    monkeypatch.setattr(recall_service, "RECALL_SECONDS", 0.5)
    owner, name = {
        "count": (recall_index.RecallIndex, "often"),
        "check": (recall_service, "recallable_sessions"),
    }[slow_step]
    real = getattr(owner, name)

    async def stuck(*args):  # 像查到一半的 SQL：取消了，還是要等它跑完
        try:
            await asyncio.sleep(2)
        except asyncio.CancelledError:
            await asyncio.sleep(2)
            raise
        return await real(*args)

    monkeypatch.setattr(owner, name, stuck)
    began = time.perf_counter()
    late = await say("小滿打針", wait=False)
    assert time.perf_counter() - began < 1.5
    assert "獸醫" in late
    assert "以前提過" not in late


async def test_too_slow_or_stopped_leaves_nothing_running(conversation_db, monkeypatch):
    """時間到了、他按了停止：沒做完的都收掉."""
    await conversation_db.ui("s", "", messages=allergic())
    assert await say(DINNER)
    started, dropped = asyncio.Event(), asyncio.Event()

    async def slow(*_, **__):
        started.set()
        try:
            await asyncio.sleep(3)
        finally:
            dropped.set()

    monkeypatch.setattr(recall_service, "read_talk", slow)
    turn = asyncio.create_task(say(DINNER, wait=False))
    await started.wait()
    turn.cancel()
    await asyncio.wait_for(dropped.wait(), 1)
    dropped.clear()
    monkeypatch.setattr(recall_service, "RECALL_SECONDS", 0.05)
    assert await say(DINNER, wait=False) == ""
    await asyncio.wait_for(dropped.wait(), 1)


async def test_a_long_previous_message_does_not_stop_everyone(conversation_db):
    """「後來呢」拿前一則去找；那一則很長、沒有標點時，時間照字數平方長."""
    await conversation_db.ui("s", "", messages=tree_of(
        node("u1", "user", ALLERGY, T0), node("a1", "assistant", "蝦殼先收起來", T0 + 1)))
    recall_service._index_for(A, ME)
    await settle()
    before = SimpleNamespace(role="user", content="幫我看：" + "蝦殼" * 30_000)
    block, pause = await longest_pause(say("後來呢", history=(before,), wait=False))
    assert "蝦殼先收起來" in block
    assert pause < 1
    assert ALLERGY in await say("後來呢", history=(SimpleNamespace(role="user", content=DINNER),))


async def test_found_nothing_is_only_said_when_everything_was_read(conversation_db):
    await conversation_db.ui("s", "", messages=tree_of(node("u1", "user", "早安啊", T0)))
    assert "found nothing" in await say("上次說的鯨魚標本室在哪？")
    await conversation_db.execute("UPDATE user_sessions SET messages = '{壞'")
    recall_service.after_change("s")
    await settle()
    assert await say("上次說的鯨魚標本室在哪？") == ""


@pytest.mark.parametrize(("fact", "asked"), [
    (ALLERGY, "我之前是不是說過我對蝦子過敏？"),
    (ALLERGY, "你還記得我對蝦子過敏嗎？"),
    (ALLERGY, "我對蝦子過敏。這件事我之前說過嗎？"),
    (ALLERGY, "記得我說過我對蝦子過敏是哪一天"),
    ("我不吃香菜", "我上次有跟你說我不吃香菜嗎？"),
    ("小滿的生日是三月九日", "我之前說過小滿的生日是三月九日對吧？"),
])
async def test_asking_whether_he_said_it_brings_it_up_with_its_day(conversation_db, fact, asked):
    """那幾個字就在他這句問話裡，不算「已經在眼前」；真的在前面說過的照舊不重複，也不能說沒有."""
    await conversation_db.ui("s", "", messages=tree_of(
        node("u1", "user", fact, T0), node("a1", "assistant", "好", T0 + 1)))
    block = await say(asked)
    assert f"> {fact}" in block
    assert "[2025-10-09 " in block
    assert "他送的訊息" in block
    in_view = SimpleNamespace(role="user", content=fact)
    assert await say(asked, history=(in_view,)) == ""
    assert "found nothing" in await say("上次說的鯨魚標本室在哪？")


@pytest.mark.parametrize(("fact", "first", "again"), [
    (ALLERGY, "你還記得我對蝦子過敏嗎？", "你還記得我對蝦子過敏嗎？"),
    (ALLERGY, "你還記得我對蝦子過敏嗎？謝謝", "再想想，你真的不記得我對蝦子過敏嗎？"),
    (ALLERGY, "我對蝦子過敏，你還有印象嗎", "你還記得我對蝦子過敏嗎？"),
    ("我不吃香菜", "你知道我不吃香菜嗎？", "你還記得我不吃香菜嗎？"),
])
async def test_an_earlier_question_is_not_the_answer(conversation_db, fact, first, again):
    """第一次沒拿到（索引還沒建好、換個說法問）：前面那句問話裡有那幾個字，不能害他再問也拿不到."""
    await conversation_db.ui("s", "", messages=tree_of(
        node("u1", "user", fact, T0), node("a1", "assistant", "好", T0 + 1)))
    asked = SimpleNamespace(role="user", content=first)
    reply = SimpleNamespace(role="assistant", content="我沒有印象")
    block = await say(again, history=(asked, reply))
    assert f"> {fact}" in block
    assert "[2025-10-09 " in block
    told = SimpleNamespace(role="assistant", content=f"有，你說過「{fact}」。")  # 靈魂引過原話了
    assert await say(again, history=(asked, told)) == ""


@pytest.mark.parametrize("earlier", [
    "我不吃香菜這件事，你知道嗎？",
    "我不吃香菜這件事\n你知道嗎？\n麵店那次也是",
    "我不吃香菜這件事，" + "那天在麵店又說了一次，" * 100 + "你知道嗎？",  # 切成兩塊，前一塊沒問號
], ids=["one line", "several lines", "long"])
async def test_a_question_still_in_view_is_not_repeated(conversation_db, earlier):
    """他前面問的那一則自己還在眼前：不能當成以前的話又放一次."""
    await conversation_db.ui("s", "", messages=tree_of(node("u1", "user", earlier, T0)))
    asked = "上次說的香菜那件事是怎樣？"
    assert "不吃香菜這件事" in await say(asked)
    in_view = SimpleNamespace(role="user", content=earlier)
    assert await say(asked, history=(in_view,)) == ""


@pytest.mark.parametrize("big", ["嗎" * 400_000, "蝦子" * 200_000, "蝦子嗎？" * 100_000],
                         ids=["marks", "no mark", "questions"])
async def test_a_huge_history_does_not_stop_everyone_when_he_asks(conversation_db, big):
    await conversation_db.ui("s", "", messages=allergic())
    asked = "你還記得我對蝦子過敏嗎？"
    assert ALLERGY in await say(asked)
    history = (SimpleNamespace(role="user", content=big),)
    block, pause = await longest_pause(say(asked, history=history, wait=False))
    assert f"> {ALLERGY}" in block
    assert pause < 1


async def test_a_short_question_does_not_erase_the_same_words_elsewhere(conversation_db):
    """拿掉的只有他這一句：前面的對話裡一樣的字還在，照樣算已經在眼前."""
    long = "上次面試的結果呢？他們說下週會打電話來"
    await conversation_db.ui("s", "", messages=tree_of(
        node("u1", "user", "面試那天下大雨，結果他們改約下週", T0),
        node("u2", "user", long, T0 + 1)))
    in_view = SimpleNamespace(role="user", content=long)
    asked = "上次面試的結果呢？"
    assert long in await say(asked)
    assert long not in await say(asked, history=(in_view,))


async def test_what_he_is_told_matches_what_the_soul_got(conversation_db):
    """小提示：幾則、哪段對話、名稱、哪一天、編號；歷史那一行只有日期與編號."""
    await conversation_db.ui("s", "", title="週末「家」", messages=allergic())
    block, notice = await say_and_see(DINNER)
    params = notice["params"]
    assert notice["text"] == "💭 想起了 1 則以前說過的話"
    assert (params["count"], params["session_1"], params["at_1"]) == (1, "s", T0)
    assert params["title_1"] == "週末 家"  # 和靈魂看到的同一個名稱
    assert f"#{params['ref_1']}]" in block
    assert params["note"] == (
        f"〔系統當時想起（系統附加，回覆時不要寫這段）：2025/10/09 #{params['ref_1']}〕")
    assert ALLERGY not in json.dumps(notice, ensure_ascii=False)


async def test_a_mention_count_alone_never_says_zero(conversation_db):
    rows = [node(f"u{i}", "user", f"小滿 {i}", T0 + i * DAY) for i in range(9)]
    await conversation_db.ui("s", "", messages=tree_of(*rows))
    seen = tuple(SimpleNamespace(role="user", content=one["content"]) for one in rows)
    block, notice = await say_and_see("小滿最近不太舒服", history=seen)
    assert "以前提過「小滿」9 次" in block
    assert notice["text"] == "💭 想起以前常提到「小滿」"
    params = notice["params"]
    assert (params["count"], params["word"], params["times"]) == (0, "小滿", 9)
    assert (params["first"], params["last"]) == (T0, T0 + 8 * DAY)


async def test_nothing_is_shown_when_nothing_was_brought_up(conversation_db, monkeypatch):
    """沒找到、只說「找過了沒有」、做不完、接不上：都沒有小提示."""
    await conversation_db.ui("s", "", messages=allergic())
    assert await say_and_see("今天天氣很好") == ("", None)
    block, notice = await say_and_see("上次說的鯨魚標本室在哪？")
    assert "found nothing" in block
    assert notice is None
    with monkeypatch.context() as patch:
        patch.setattr(recall_service, "append_to_last_user", lambda *_: False)
        assert await say_and_see(DINNER) == ("", None)
    assert (await say_and_see(DINNER))[1] is not None
    monkeypatch.setattr(recall_service, "RECALL_SECONDS", 0)
    assert await say_and_see(DINNER) == ("", None)


async def test_a_match_that_is_gone_is_not_reported_as_not_found(conversation_db):
    """對到、但放之前核對時已經改掉了：什麼都不說."""
    await conversation_db.ui("s", "", messages=tree_of(node("u1", "user", WHALES, T0)))
    asked = "上次說的鯨魚標本室在哪？"
    assert WHALES in await say(asked)
    changed = json.dumps(tree_of(node("u1", "user", "這一句改掉了", T0)), ensure_ascii=False)
    await conversation_db.execute("UPDATE user_sessions SET messages = ?", (changed,))
    assert await say(asked, wait=False) == ""


# --- 給靈魂看的 ---


@pytest.mark.parametrize("asked", [DINNER, "之前說的蝦子過敏是怎麼回事？"])
async def test_what_is_already_in_view_is_not_repeated(conversation_db, asked):
    """只看開頭 200 字：前情與摘要裡的常是截短過的."""
    long = ALLERGY + "，上次在海邊的餐廳吃完喉嚨整個腫起來，" + "後來去醫院躺了一晚，" * 25
    await conversation_db.ui("s", "", messages=tree_of(node("u1", "user", long, T0)))
    assert ALLERGY in await say(asked)
    in_view = SimpleNamespace(role="user", content=long[:220])
    assert ALLERGY not in await say(asked, history=(in_view,))


@pytest.mark.parametrize("before", [
    "\n" * 210, " " * 230, "\u3000" * 200, "雲" * recall_index.PIECE_CHARS + "\n" * 210,
], ids=["lines", "spaces", "wide spaces", "in the middle"])
async def test_a_paste_with_a_lot_of_blank_space_is_found(conversation_db, before):
    """開頭 200 字都是空白，不是「已經在這次的內容裡」；一整則的空白開頭也不放."""
    note = "診斷書：對蝦子過敏，避免甲殼類"
    await conversation_db.ui("s", "", messages=tree_of(
        node("u1", "user", "幫我看", T0, attachment={"type": "text", "text": before + note})))
    asked = "之前貼的蝦子過敏診斷書寫什麼？"
    rows = (await say(asked)).splitlines()
    assert f"> {note}" in rows
    if before.isspace():
        assert "他貼的 |" in rows[rows.index(f"> {note}") - 1]


def test_the_system_prompt_counts_as_in_view():
    parts = [{"type": "text", "text": "分段的"}]
    messages = [{"role": "system", "content": "人格"}, SimpleNamespace(role="user", content=parts)]
    text = request_text(SimpleNamespace(system="規則", messages=messages))
    assert text.splitlines() == ["規則", "人格", "分段的"]


async def test_a_long_message_is_cut_around_what_matched(conversation_db):
    """超過一塊的長訊息：摘的是對到的地方，不是那一塊的開頭."""
    rain = "早上下了一點雨，把陽台的衣服收進來，" * 60
    await conversation_db.ui("s", "", messages=tree_of(
        node("u1", "user", f"{rain}醫生說{ALLERGY}，{rain}", T0)))
    (row,) = [one for one in (await say(DINNER)).splitlines() if one.startswith("[2")]
    assert ALLERGY in row


async def test_whole_passages_go_from_old_to_new(conversation_db):
    said = ["蝦子過敏的藥換成另一種了，早晚各一顆", "蝦子過敏，喉嚨腫起來送急診",
            "蝦子過敏的卡片做好了"]
    await conversation_db.ui("s", "", messages=tree_of(*(
        node(f"u{i}", "user", one, T0 + (5 - i) * DAY) for i, one in enumerate(said))))
    heads = [one[1:11] for one in (await say("之前說的蝦子過敏是怎麼回事？")).splitlines()
             if one.startswith("[2")]
    assert len(heads) == 3
    assert heads == sorted(heads)


async def test_a_very_long_word_is_cut_in_the_mention_line(conversation_db):
    word = "supercalifragilisticexpialidocious"
    await conversation_db.ui("s", "", messages=tree_of(*(
        node(f"u{i}", "user", f"{word} {i}", T0 + i * DAY) for i in range(9))))
    assert f"以前提過「{word[:20]}」9 次" in await say(f"{word} 還好嗎")


@pytest.mark.parametrize("said", [DINNER, "之前說的蝦子過敏是怎麼回事？"])
async def test_every_line_has_its_date_and_says_things_may_have_changed(conversation_db, said):
    """他改口過的，新舊兩則都可能放：靈魂要看得出哪一則比較新."""
    await conversation_db.ui("s", "", title="週末", messages=tree_of(
        node("u1", "user", "我對蝦子過敏，吃了喉嚨會腫", T0),
        node("a1", "assistant", "記住了", T0 + 1),
        node("u2", "user", "蝦子可以吃一點了，醫生說的，不用再怕過敏", T0 + 60 * DAY)))
    block = await say(said)
    assert "things may have changed since" in block
    heads = [one for one in block.splitlines() if one.startswith("[")]
    assert [one[:11] for one in sorted(heads)] == ["[2025-10-09", "[2025-12-08"]
    assert all("對話「週末」 | 他送的訊息 | #" in one for one in heads)


# --- 索引跟得上 ---


async def test_deleting_messages_changes_the_count(conversation_db):
    rows = [
        node(f"u{i}", "user", f"小滿第{i}次打針，胃口變差{i}", T0 + i * DAY) for i in range(12)
    ]
    first = node("u", "user", "早安", T0 - 5)
    await conversation_db.ui("s", "", messages=tree_of(first, *rows))
    assert "以前提過「小滿」12 次" in await say("小滿好嗎")
    result = await ui_save("s", messages=tree_of(first))
    assert result.persistence.status == "saved"
    await settle()
    assert await say("小滿好嗎", wait=False) == ""


def _cat(name, start, times=9):
    return tree_of(*(
        node(f"{name}{i}", "user", f"小滿第{i}次打針，胃口變差{i}", start + i * DAY)
        for i in range(times)))


@pytest.fixture
def held(monkeypatch):
    """讀對話卡住（資料庫很忙）；``hold(幾次)``：先讓它讀這麼多段。放開用 ``go``."""
    real, state = recall_index.read_talk, SimpleNamespace(go=asyncio.Event(), left=0)

    async def read(viewer, session_id, **known):
        state.left -= 1
        if state.left < 0:
            await state.go.wait()
        return await real(viewer, session_id, **known)

    def hold(first=0):
        state.left = first
        monkeypatch.setattr(recall_index, "read_talk", read)

    state.hold = hold
    yield state
    state.go.set()


async def test_the_count_waits_until_everything_was_read(conversation_db, held):
    """最近的對話先建：只建好一半就數，「最早」一定太晚，次數也太少."""
    for i in range(3):
        await conversation_db.ui(f"s{i}", "", messages=_cat(f"u{i}-", T0 + i * 100 * DAY))
    held.hold(first=2)
    recall_service._index_for(A, ME)
    while held.left >= 0:
        await asyncio.sleep(0.01)
    block = await say("小滿打針", wait=False)
    assert "胃口變差" in block  # 已經建好的部分照用
    assert "以前提過" not in block
    held.go.set()
    await settle()
    assert "以前提過「打針」27 次，最早 2025-10-09、" in await say("小滿打針", wait=False)


async def test_a_count_from_before_he_deleted_them_is_not_told(conversation_db, held):
    first = node("u", "user", "早安", T0 - 5)
    cats = _cat("u", T0, 12)["messages"].values()
    await conversation_db.ui("s", "", messages=tree_of(first, *cats))
    assert "以前提過「小滿」12 次" in await say("小滿好嗎")
    held.hold()
    result = await ui_save("s", messages=tree_of(first))
    assert result.persistence.status == "saved"
    assert await say("小滿好嗎", wait=False) == ""
    held.go.set()
    await settle()
    assert await say("小滿好嗎", wait=False) == ""


async def test_nothing_is_counted_while_a_conversation_cannot_be_read(conversation_db):
    """改過之後讀不到：不知道還剩幾次；修好了就又說得出來."""
    await conversation_db.ui("s", "", messages=_cat("u", T0, 12))
    assert "以前提過「小滿」12 次" in await say("小滿好嗎")
    kept = json.dumps(_cat("u", T0, 10), ensure_ascii=False)
    for saved, told in (("{壞", False), (kept, True)):
        await conversation_db.execute("UPDATE user_sessions SET messages = ?", (saved,))
        recall_service.after_change("s")
        await settle()
        for _ in range(2):
            assert ("以前提過「小滿」10 次" in await say("小滿好嗎")) is told
            assert "12 次" not in await say("小滿好嗎")


async def test_just_said_somewhere_else_is_not_reported_as_not_found(conversation_db, held):
    """剛在另一段說完就來問：還沒讀到，什麼都不說；讀到了就想得起來."""
    asked = "上次說的鯨魚標本室在哪？"
    await conversation_db.ui("s", "", messages=tree_of(node("u1", "user", "早安啊", T0)))
    assert "found nothing" in await say(asked)
    held.hold()
    result = await ui_save("s", messages=tree_of(
        node("u1", "user", "早安啊", T0), node("u2", "user", WHALES, T0 + 1)))
    assert result.persistence.status == "saved"
    assert await say(asked, wait=False) == ""
    held.go.set()
    await settle()
    assert WHALES in await say(asked, wait=False)


async def test_a_change_during_the_search_is_not_reported_as_not_found(
    conversation_db, monkeypatch
):
    """找到一半那段正在重寫（先拿掉舊的、再放新的）：那一下兩邊都查不到，什麼都不說."""
    await conversation_db.ui("s", "", messages=tree_of(node("u1", "user", "早安啊", T0)))
    asked, look = "上次說的鯨魚標本室在哪？", recall_service.RecallIndex.look
    assert "found nothing" in await say(asked)

    async def changed_meanwhile(index, *args):
        answer = await look(index, *args)
        index._rereading += 1
        return answer

    monkeypatch.setattr(recall_service.RecallIndex, "look", changed_meanwhile)
    assert await say(asked, wait=False) == ""


async def test_a_message_changed_since_is_left_out_and_the_rest_stays(conversation_db):
    def talk(first):
        return tree_of(node("u1", "user", first, T0), node("a1", "assistant", "記住了", T0 + 1),
                       node("u2", "user", "蝦子過敏的藥放在玄關抽屜", T0 + 2))

    await conversation_db.ui("s", "", messages=talk("我對蝦子過敏，喉嚨會腫"))
    asked = "晚餐想煮蝦子義大利麵，我會過敏嗎"
    block = await say(asked)
    assert "喉嚨會腫" in block
    assert "玄關抽屜" in block
    changed = json.dumps(talk("這一句改掉了"), ensure_ascii=False)
    await conversation_db.execute("UPDATE user_sessions SET messages = ?", (changed,))
    block = await say(asked, wait=False)
    assert "喉嚨會腫" not in block
    assert "玄關抽屜" in block


async def test_a_deleted_conversation_leaves_the_index(conversation_db):
    await conversation_db.ui("s", "", messages=allergic())
    assert await say(DINNER)
    await conversation_db.execute("DELETE FROM user_sessions")
    assert await say(DINNER, wait=False) == ""  # 核對擋下
    await settle()
    assert not [*await the_index()._db.execute_fetchall("SELECT * FROM piece")]


async def test_after_a_split_the_moved_part_is_still_remembered(conversation_db, monkeypatch):
    """按「切分」：切走的在舊對話庫的同一個編號底下，索引馬上跟上."""
    monkeypatch.setattr(session_split, "KEEP_ROUNDS", 1)
    legacy = conversation_db.manager.get_legacy_sync_service()
    monkeypatch.setattr(
        "src.services.sliding_window_service.get_manager", lambda: conversation_db.manager
    )
    await conversation_db.ui("s", "", messages=tree_of(
        node("u1", "user", ALLERGY, T0), node("a1", "assistant", "記住了", T0 + 1),
        node("u2", "user", "早安", T0 + 2), node("a2", "assistant", "早", T0 + 3)))
    assert ALLERGY in await say(DINNER)
    said = await session_split.split_session(HUMAN, "s", 0)
    assert said.status == "split"
    assert legacy.get_store(A).last_row("s") == 2
    await settle()
    assert [*the_index().moved_of("s").rows] == ["u1", "a1"]
    assert ALLERGY in await say(DINNER, wait=False)


@pytest.mark.parametrize("why", ["switched off", "reset"])
async def test_no_copy_of_his_words_is_kept_once_it_cannot_be_used(
    conversation_db, monkeypatch, why
):
    """開關關掉、靈魂重置過：下一次有人存對話就關掉，不等他再對這個靈魂說話."""
    await conversation_db.ui("s", "", messages=allergic())
    assert ALLERGY in await say(DINNER)
    index = the_index()
    if why == "reset":
        destructive_ops.stop_heartbeats(A)
    else:
        monkeypatch.setattr(recall_service, "recall_enabled", lambda: False)
    recall_service.after_change("another")
    await settle()
    assert not recall_service._indexes
    assert not recall_service._unclosed
    assert index._db is None


async def test_startup_builds_the_newest_and_the_oldest_leaves_first(conversation_db, monkeypatch):
    async def pairs(most):
        return [(A, f"p{i}") for i in range(most)]

    monkeypatch.setattr(recall_service, "MAX_INDEXES", 3)
    monkeypatch.setattr(recall_service, "recent_pairs", pairs)
    await recall_service.build_at_start()
    recall_service._index_for(A, "new")
    kept = [person for _, person in recall_service._indexes]
    assert kept == ["p1", "p0", "new"]
    await settle()
    assert recall_service._unclosed == {*recall_service._indexes.values()}


async def test_stopping_leaves_no_connection_open(conversation_db, monkeypatch):
    """關機的順序：先停背景工作、再關索引；剛被擠掉、還在建的那幾份也要關."""
    for i in range(20):
        await conversation_db.ui(f"s{i}", "", messages=allergic())
    monkeypatch.setattr(recall_service, "MAX_INDEXES", 2)
    before = connection_threads()
    for i in range(6):
        recall_service._index_for(A, f"{ME}{i}")
        await asyncio.sleep(0.02)
    assert connection_threads() > before
    await cancel_all_background_tasks()
    await recall_service.close_all()
    await threads_down_to(before)


@pytest.mark.parametrize("closing", ["waiting", "not started"])
async def test_the_one_still_waiting_to_be_closed_is_closed_too(
    conversation_db, monkeypatch, closing
):
    """剛被擠掉、等著重讀寫完才關的那一份：關機把那個「關」取消了，它也不在表裡了."""
    await conversation_db.ui("s", "", messages=allergic())
    before, reading = connection_threads(), asyncio.Event()
    assert await say(DINNER)
    index = the_index()

    async def stuck(*_, **__):
        reading.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(recall_index, "read_talk", stuck)
    monkeypatch.setattr(recall_service, "MAX_INDEXES", 1)
    recall_service.after_change("s")
    await reading.wait()
    recall_service._index_for(A, "somebody else")
    assert index not in recall_service._indexes.values()
    if closing == "waiting":
        await asyncio.sleep(0.05)
    await cancel_all_background_tasks()
    await recall_service.close_all()
    try:
        assert index._db is None
        assert not recall_service._unclosed
        await threads_down_to(before)
    finally:
        if index._db is not None:  # 沒關到：自己關，測試才結束得了
            await index._db.close()


async def test_twenty_messages_at_once_build_it_once(conversation_db, monkeypatch):
    await conversation_db.ui("s", "", messages=allergic())
    real, built = recall_index.RecallIndex.build, []

    async def build(index):
        built.append(index)
        await real(index)

    monkeypatch.setattr(recall_index.RecallIndex, "build", build)
    await asyncio.gather(*(say(DINNER, wait=False) for _ in range(20)))
    await settle()
    assert built == [the_index()]
    assert ALLERGY in await say(DINNER, wait=False)


async def test_startup_does_nothing_when_switched_off(conversation_db, monkeypatch):
    monkeypatch.setattr(recall_service, "recall_enabled", lambda: False)
    await conversation_db.ui("s", "", messages=allergic())
    await recall_service.build_at_start()
    assert not recall_service._indexes
    assert await say(DINNER, wait=False) == ""
    assert not recall_service._indexes


# --- 重置與還原 ---


@pytest.fixture
def reset(monkeypatch):
    """真的重置流程，只清對話那一項."""
    stores = tuple(one for one in orchestrator.ALL_STORES if one.name == "sessions")
    monkeypatch.setattr(orchestrator, "ALL_STORES", stores)
    monkeypatch.setattr(orchestrator, "assert_agent_resettable", lambda name, _actor: name)
    return lambda: orchestrator.reset_agent_data(A.agent_id, ADMIN, do_backup=False)


async def test_a_reset_while_it_is_being_built_throws_that_one_away(
    conversation_db, monkeypatch, reset
):
    """讀到一半時重置：手上已經讀到的舊話不能留著，那一份連線也要關."""
    await conversation_db.ui("s", "", messages=allergic())
    real, reading, go = recall_index.read_talk, asyncio.Event(), asyncio.Event()

    async def held(*args, **kwargs):
        talk = await real(*args, **kwargs)
        reading.set()
        await go.wait()
        return talk

    monkeypatch.setattr(recall_index, "read_talk", held)
    recall_service._index_for(A, ME)
    await reading.wait()
    early = the_index()
    assert (await reset()).clean
    go.set()
    await settle()
    assert early.stale
    assert await say(DINNER) == ""
    assert the_index() is not early
    assert early._db is None
    assert recall_service._unclosed == {the_index()}


async def test_nothing_is_built_while_a_reset_is_running(conversation_db):
    await conversation_db.ui("s", "", messages=allergic())
    destructive_ops.hold(A)
    try:
        assert await say(DINNER) == ""
        assert not recall_service._indexes
    finally:
        destructive_ops.release(A)
    assert ALLERGY in await say(DINNER)


async def test_while_a_backup_is_restored_and_after_it_failed(
    conversation_db, monkeypatch, tmp_path
):
    """還原中什麼都不讀；還原失敗後留下的對話不能再當成他的."""
    await conversation_db.ui("s", "", messages=allergic())
    assert ALLERGY in await say(DINNER)
    pending = tmp_path / "restore-pending"
    with monkeypatch.context() as patch:
        patch.setattr(async_db, "get_restore_pending_path", lambda: pending)
        pending.touch()
        assert await say(DINNER, wait=False) == ""
        pending.unlink()
        assert ALLERGY in await say(DINNER, wait=False)
    await conversation_db.execute("UPDATE user_sessions SET session_scope_version = 0")
    assert await say(DINNER, wait=False) == ""
