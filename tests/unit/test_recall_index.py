"""自動想起的索引（ADR-0385）：真的 FTS5；讀對話的那三個函式換成假的，看寫了什麼、查得到什麼."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace

import aiosqlite
import pytest
from src.services import destructive_ops, recall_index
from src.services.earlier_messages import Trims
from src.services.recall_index import ANY_TIME, PIECE_CHARS, RecallIndex
from src.services.recall_talks import HIM, PASTED, SOUL, Line, Moved, Talk
from src.utils import recall_select

from tests.support.recall import ALLERGY, DINNER, ME, connection_threads, threads_down_to
from tests.support.session_scope import A

NEVER_CUT = Trims(0, [])


def _line(name, text, *, who=HIM, moved=False, at=1000):
    return Line(name, who, text, at, "ref", moved, recalled=False)


class _Talks(dict):
    """對話編號 → 那段的每一則；例外就是讀不到。像真的一樣，沒變的剪掉部分不再給."""

    async def read(self, _viewer, session_id, *, known=None):
        lines = self.get(session_id)
        if isinstance(lines, Exception):
            raise lines
        if lines is None:
            return None
        gone = {line.node_id: "" for line in lines if line.moved}
        moved = known if known and known.rows == gone else Moved(1, NEVER_CUT, frozenset(), gone)
        shown = [line for line in lines if not line.moved] if moved is known else lines
        return Talk(session_id, "t", tuple(shown), moved)


@pytest.fixture
async def talks(monkeypatch):
    found = _Talks()

    async def sessions(_viewer):
        return [*found]

    async def viewer(_soul, person):
        return person

    monkeypatch.setattr(recall_index, "read_talk", found.read)
    monkeypatch.setattr(recall_index, "recallable_sessions", sessions)
    monkeypatch.setattr(recall_index, "viewer_of", viewer)
    return found


@pytest.fixture
async def built(talks):
    """建好的索引；測試先放對話再呼叫."""
    made = []

    async def build():
        index = RecallIndex(A, ME, 0)
        made.append(index)
        await index.build()
        return index

    yield build
    for index in made:
        await index.close()


async def _found(index, said=DINNER):
    ask = recall_select.plan(said)
    assert ask is not None
    found, _ = await index.look(ask, lambda _text: False)
    return [hit.piece.text for hit in found.hits]


async def _bodies(index):
    rows = await index._db.execute_fetchall("SELECT id, node_id, body FROM piece ORDER BY id")
    return {row[1]: (row[0], row[2]) for row in rows}


async def test_only_what_changed_is_written_again(talks, built):
    talks["s"] = [_line("u1", ALLERGY), _line("a1", "記住了", who=SOUL)]
    index = await built()
    before = await _bodies(index)
    talks["s"] = [_line("u1", ALLERGY), _line("a1", "改過的回答", who=SOUL)]
    await index.refresh("s")
    after = await _bodies(index)
    assert after["u1"] == before["u1"]
    assert after["a1"][0] != before["a1"][0]
    assert await _found(index) == [ALLERGY]


async def test_a_deleted_message_and_a_hidden_conversation_leave_the_index(talks, built):
    talks["s"] = [_line("u1", ALLERGY), _line("u2", "早安")]
    index = await built()
    talks["s"] = [_line("u2", "早安")]
    await index.refresh("s")
    assert await _found(index) == []
    assert [*await _bodies(index)] == ["u2"]
    del talks["s"]
    await index.refresh("s")
    assert await _bodies(index) == {}


async def test_the_moved_part_stays_when_it_did_not_change(talks, built):
    talks["s"] = [_line("u1", ALLERGY, moved=True), _line("u2", "早安")]
    index = await built()
    before = await _bodies(index)
    talks["s"] = [_line("u1", ALLERGY, moved=True), _line("u3", "午安")]
    await index.refresh("s")
    after = await _bodies(index)
    assert after["u1"] == before["u1"]
    assert {*after} == {"u1", "u3"}
    assert index.moved_of("s").rows == {"u1": ""}


async def test_a_sentence_split_between_two_pieces_is_found(talks, built):
    text = "雲" * (PIECE_CHARS - 4) + "，" + ALLERGY + "，" + "雨" * PIECE_CHARS
    talks["s"] = [_line("u1", text)]
    index = await built()
    (piece,) = await _found(index)
    assert ALLERGY in piece


async def test_mentions_are_counted_by_message(talks, built):
    talks["s"] = [_line("u1", "小滿打針，" * PIECE_CHARS), _line("u2", "小滿好了")]
    index = await built()
    ((session_id, times, first, last),) = await index.often("小滿")
    assert (session_id, times, first, last) == ("s", 2, 1000, 1000)


async def test_only_what_was_said_during_that_time(talks, built):
    """限定一段時間：頭尾那一刻都算；時間不明的不在任何一段裡."""
    talks["s"] = [_line(f"u{at}", f"蝦子第{at}盤", at=at) for at in (0, 10, 20, 30)]
    index = await built()
    ask = replace(recall_select.plan(DINNER), asking=True)
    for during, times in ((ANY_TIME, {0, 10, 20, 30}), ((10, 20), {10, 20})):
        found, _ = await index.look(ask, lambda _text: False, during=during)
        assert {hit.piece.order for hit in found.hits} == times
    assert await index.talks_then((1, 25), ()) == [("s", 2, 10, 20)]
    assert await index.talks_then((31, 99), ()) == []


async def test_a_limit_from_any_time_keeps_its_place(talks, built):
    """限定一段時間：那段有對到，才多放別天的那一則限制，占的是最不像的那個位子；那段沒有就什麼都沒有."""
    talks["s"] = [*(_line(f"u{at}", f"蝦子第{at}盤", at=at) for at in range(10, 16)),
                  _line("limit", ALLERGY, at=1), _line("other", "蝦子很好吃", at=2)]
    index = await built()
    ask = replace(recall_select.plan(DINNER), asking=True)
    found, nothing = await index.look(ask, lambda _text: False, during=(10, 20))
    assert [hit.piece.key[1] for hit in found.hits][0] == "limit"
    assert len(found.hits) == recall_select.PASSAGES
    assert "other" not in {hit.piece.key[1] for hit in found.hits}
    assert not nothing
    shown = await index.look(ask, lambda text: text == ALLERGY, during=(10, 20))
    assert "limit" not in {hit.piece.key[1] for hit in shown[0].hits}  # 已經在眼前
    empty, nothing = await index.look(ask, lambda _text: False, during=(20, 30))
    assert (empty.hits, nothing) == ((), True)
    talks["s"][-2:] = [_line("weak", "蝦子放冰箱了，外面在下雨，路上很塞，每次下班都這樣", at=3)]
    await index.refresh("s")
    weak, _ = await index.look(ask, lambda _text: False, during=(10, 20))  # 不像在說限制的不占位子
    assert "weak" not in {hit.piece.key[1] for hit in weak.hits}


PROMISE, QUIT = "我答應小滿週末煮蝦子給牠吃", "義大利麵我戒了，醫生不准吃"
WEAK = "蝦子放冰箱了，外面在下雨，路上很塞，每次下班都這樣"


async def _keys(index, during=(10, 20), said=DINNER, shown=()):
    """問那段時間：依序要放哪幾則."""
    ask = replace(recall_select.plan(said), asking=True)
    found, _ = await index.look(ask, lambda text: text in shown, during=during)
    return [hit.piece.key[1] for hit in found.hits]


@pytest.mark.parametrize(("many", "kept"), [
    (1, ["quit", "day0", "promise", "limit"]), (2, ["quit", "day0", "day1", "promise"]),
    (3, ["quit", "day0", "day1", "day2"]),
    (6, ["promise", "day0", "day1", "day2"]),  # 蝦子聊多了，和蝦子有關的限制就排前面
])
async def test_the_best_limit_goes_first_and_the_others_fill_what_is_left(
    talks, built, many, kept
):
    """別天的限制：最好的一則一定有、在最前面；那天的接著；還有空位才放其他限制；總共最多四則."""
    talks["s"] = [*(_line(f"day{at}", f"蝦子第{at}盤", at=10 + at) for at in range(many)),
                  _line("limit", ALLERGY, at=1), _line("quit", QUIT, at=2),
                  _line("promise", PROMISE, at=3)]
    assert await _keys(await built()) == kept


async def test_a_limit_that_already_has_a_place_does_not_hide_the_next_one(talks, built):
    """那天說的那則就是最像限制的：往下找別天的；一堆只沾到一點邊的也擠不掉它."""
    talks["s"] = [_line("day", PROMISE, at=10), _line("limit", ALLERGY, at=1),
                  *(_line(f"weak{n}", f"{WEAK}{n}", at=2 + n) for n in range(5))]
    index = await built()
    assert await _keys(index) == ["limit", "day"]
    assert await _keys(index, shown=(ALLERGY,)) == ["day"]  # 已經在眼前


async def test_a_limit_from_another_day_does_not_push_out_one_from_that_day(talks, built):
    """那天的已經滿了：讓出位子的是不像限制的那一則，不是那天說的過敏."""
    talks["s"] = [_line("day0", PROMISE, at=10), _line("day1", "蝦子第一盤", at=11),
                  _line("day2", "蝦子第二盤", at=12), _line("day3", ALLERGY, at=13),
                  _line("limit", "我不敢吃蝦子的頭", at=1)]
    assert sorted(await _keys(await built())) == ["day0", "day1", "day3", "limit"]


@pytest.mark.parametrize("at", [0, 9, 21])
async def test_the_place_is_for_another_day_even_when_that_day_is_full_of_limits(
    talks, built, at
):
    """那天自己就有一大堆像限制的：留的位子給別天的，不給那天排不進去的；之前、之後、時間不明都算別天."""
    talks["s"] = [_line("limit", ALLERGY, at=at), *(
        _line(f"day{n}", f"我再也不去第{n}家吃蝦子了", at=10 + n % 11)
        for n in range(recall_select.POOL + 1))]
    assert (await _keys(await built()))[0] == "limit"


async def test_the_same_words_or_the_same_message_are_not_added_twice(talks, built):
    """那天要放的那一句，別天也一字不差地說過；同一則長文的另一塊也有限制：都不多占位子."""
    long = f"{ALLERGY}，" + "雲" * PIECE_CHARS * 2 + f"，{QUIT}"
    talks["s"] = [_line("day", ALLERGY, at=10), _line("before", ALLERGY, at=1)]
    index = await built()
    assert await _keys(index) == ["day"]
    talks["s"] = [_line("long", long, at=10)]
    await index.refresh("s")
    assert await _keys(index) == ["long"]


async def test_his_own_words_come_even_when_that_day_he_pasted_the_same(talks, built):
    """那天貼的信裡剛好是同一句：不是他說的，他自己在別天說的那一則照樣放."""
    talks["s"] = [_line("letter", ALLERGY, who=PASTED, at=10), _line("limit", ALLERGY, at=1)]
    assert await _keys(await built()) == ["limit", "letter"]


async def test_a_few_lines_spread_over_the_time(talks, built):
    """照時間平均取、有那些字的另外取；一則切成好幾塊只取有那個字的那一塊；話少但有那個字的那段在前."""
    said = [_line(f"u{at}", f"第{at}句", at=at) for at in range(1, 41)]
    long = _line("long", "雲" * PIECE_CHARS * 2 + "Cat", at=50)
    talks["a"] = [*said, _line("a1", "回覆", who=SOUL, at=41)]
    talks["b"] = [long]
    index = await built()
    assert [row[0] for row in await index.talks_then(ANY_TIME, ("cat",))] == ["b", "a"]
    some = await index.some_then(ANY_TIME, ("cat",), "u1", ["a", "b"], [HIM], 8)
    plain, marked = ([row for row in some if row[5] == has] for has in (0, 1))
    assert 4 <= len(plain) <= 9
    assert [row[2] for row in plain] == sorted(row[2] for row in plain)
    assert (plain[0][1], plain[-1][2] > 30) == ("u2", True)
    assert [(row[1], row[4][-3:]) for row in marked] == [("long", "Cat")]
    assert {row[3] for row in some} == {HIM}


async def test_his_limit_is_a_candidate_even_when_everything_is_about_shrimp(talks, built):
    """只照分數取一次的話，天天聊的蝦子會把它擠到候選外面."""
    daily = [_line(f"d{i}", f"蝦子{i}蝦子蝦子") for i in range(3 * recall_select.POOL)]
    fact = "去年夏天在海邊的餐廳，醫生說我對蝦子過敏，以後看到菜單上有的都要先問清楚再點"
    talks["s"] = [_line("u1", fact), *daily]
    index = await built()
    assert (await _found(index, "晚餐想煮蝦子"))[0] == fact


async def test_a_turn_where_something_was_recalled_counts_less(talks, built):
    """想起過東西的那一輪，靈魂多半在重講：索引要記得是哪一輪."""
    talks["s"] = [replace(_line("a1", "蝦子要剝殼", who=SOUL), recalled=True), _line("u1", ALLERGY)]
    index = await built()
    ask = recall_select.plan(DINNER)
    seen = []
    real = recall_select.choose

    def choose(asked, weights, pool, shown):
        seen.extend((piece.key[1], piece.recalled) for piece in pool)
        return real(asked, weights, pool, shown)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(recall_select, "choose", choose)
        await index.look(ask, lambda _text: False)
    assert set(seen) == {("a1", True), ("u1", False)}


async def test_nothing_is_written_once_the_soul_was_reset(talks, built):
    talks["s"] = [_line("u1", "早安")]
    index = await built()
    destructive_ops.stop_heartbeats(A)
    talks["s"] = [_line("u1", ALLERGY)]
    await index.refresh("s")
    assert [body for _, body in (await _bodies(index)).values()] == ["早安"]


async def test_closing_waits_for_what_is_being_written(talks, built, monkeypatch):
    talks["s"] = [_line("u1", "早安")]
    index = await built()
    assert not index._db.in_transaction  # 每次寫完就收尾，暫存檔不會一直長大
    real, started, go = recall_index._tokenized, threading.Event(), threading.Event()

    def held(batch):
        started.set()
        go.wait(5)
        return real(batch)

    monkeypatch.setattr(recall_index, "_tokenized", held)
    talks["s"] = [_line("u1", ALLERGY)]
    writing = asyncio.create_task(index.refresh("s"))
    await asyncio.to_thread(started.wait, 5)
    closing = asyncio.create_task(index.close())
    await asyncio.sleep(0.05)
    assert not closing.done()
    go.set()
    await writing
    await closing
    assert index._db is None


async def test_closed_before_it_was_open_leaves_no_connection(talks):
    """剛開始建就被關掉（換靈魂、關機）：晚一步連上的那一條也要關，不然程式結束不了."""
    talks["s"] = [_line("u1", ALLERGY)]
    before = connection_threads()
    index = RecallIndex(A, ME, 0)
    building = asyncio.create_task(index.build())
    await asyncio.sleep(0)
    assert index._db is None  # 還沒連上
    await index.close()
    await building
    try:
        assert index._db is None
        assert not index.ready
        await threads_down_to(before)
    finally:
        if index._db is not None:  # 沒關到：自己關，測試才結束得了
            await index._db.close()


async def test_usable_is_checked_there_and_then(talks, built, monkeypatch, caplog):
    """設定頁問「現在能不能用」：當場真的試一次，不記著上一次；問完不留連線."""
    before, connect = connection_threads(), aiosqlite.connect
    opened: list[aiosqlite.Connection] = []  # 留著參照：沒關的不會被記憶體回收順手關掉

    def watched(path: str) -> aiosqlite.Connection:
        opened.append(connect(path))
        return opened[-1]

    monkeypatch.setattr(aiosqlite, "connect", watched)
    assert await recall_index.usable() is True
    with monkeypatch.context() as patch:
        patch.setattr(recall_index, "_SCHEMA", ("CREATE VIRTUAL TABLE x USING fts99(a)",))
        assert await recall_index.usable() is False
        assert "fts99" in caplog.text  # 原因在紀錄檔
        talks["s"] = [_line("u1", ALLERGY)]
    index = await built()  # 別人那一份建成，和這個答案無關
    assert await recall_index.usable() is True
    await index.close()
    try:
        await threads_down_to(before)
    finally:  # 沒關到：自己關，測試才結束得了
        for one in opened:
            await one.close()


async def test_a_locked_conversation_does_not_mean_it_cannot_be_used(talks, built):
    talks["s"] = aiosqlite.OperationalError("database is locked")
    index = await built()
    assert not index.complete
    assert await recall_index.usable() is True


async def test_closed_means_nothing_is_found(talks, built):
    talks["s"] = [_line("u1", ALLERGY)]
    index = await built()
    await index.close()
    assert await _found(index) == []
    ask = recall_select.plan("之前說的蝦子過敏是怎麼回事？")
    assert (await index.look(ask, lambda _text: False))[1] is False  # 沒得找，不是找過了沒有
    assert await index.often("蝦子") == []
    await index.refresh("s")
    await index.close()


async def test_a_conversation_nobody_can_read_leaves_the_others(talks, built):
    talks["bad"], talks["s"] = ValueError("broken"), [_line("u1", ALLERGY)]
    index = await built()
    assert index.ready
    assert not index.complete
    assert await _found(index) == [ALLERGY]
    talks["bad"] = []
    await index.refresh("bad")
    assert index.complete


async def test_not_complete_before_it_knows_which_conversations_there_are(talks, monkeypatch):
    """剛連上、還在列有哪些對話：索引是空的，不能說「找過了沒有」."""
    talks["s"] = [_line("u1", ALLERGY)]
    ask = recall_select.plan("上次說的蝦子過敏是怎麼回事？")
    real, listing, go = recall_index.recallable_sessions, asyncio.Event(), asyncio.Event()

    async def slow(viewer):
        listing.set()
        await go.wait()
        return await real(viewer)

    monkeypatch.setattr(recall_index, "recallable_sessions", slow)
    index = RecallIndex(A, ME, 0)
    building = asyncio.create_task(index.build())
    await listing.wait()
    told = await index.look(ask, lambda _text: False)
    go.set()
    await building
    found = await _found(index)
    await index.close()
    assert told == (recall_select.Found(), False)
    assert found == [ALLERGY]


async def test_a_change_counts_before_its_turn_comes(talks, built):
    """前面還有別的在讀寫、還沒輪到它：已經知道這一段改過了."""
    talks["s"] = [_line("u1", "早安")]
    index = await built()
    async with index._writing:
        change = asyncio.create_task(index.refresh("s"))
        await asyncio.sleep(0)
        assert not index.complete
    await change
    assert index.complete


async def test_two_changes_in_a_row_are_both_waited_for(talks, built, monkeypatch):
    """同一段連著改兩次：讀完第一次還不算跟上，次數和「找過了沒有」要等第二次."""
    talks["s"] = [_line("u1", "小滿好了")]
    index = await built()
    steps = [asyncio.Event(), asyncio.Event()]
    waiting, real = iter(steps), talks.read

    async def held(*args, **known):
        await next(waiting).wait()
        return await real(*args, **known)

    monkeypatch.setattr(recall_index, "read_talk", held)
    changes = [asyncio.create_task(index.refresh("s")) for _ in steps]
    await asyncio.sleep(0)
    told = []
    for step, change in zip(steps, changes, strict=True):
        told.append((index.complete, await index.often("小滿")))
        step.set()
        await change
    assert told == [(False, []), (False, [])]
    assert index.complete
    assert [row[1] for row in await index.often("小滿")] == [1]


@pytest.mark.parametrize(("already", "queries"), [
    ([_line("u1", "早安")], 2),  # 一個詞都沒有：查兩次就知道
    ([_line(f"u{i}", f"蝦子第{i}包") for i in range(60)], 4),  # 有，可是都太不像
], ids=["no word known", "too weak"])
async def test_read_while_it_was_looking_is_not_reported_as_absent(talks, built, already, queries):
    """他剛在別段說過，找到一半索引才讀到：這一次沒看到，不能說「找過了沒有」."""
    ask = recall_select.plan("上次說的藍色信封裡面的蝦子過敏診斷書是怎麼回事？")
    talks["s"], talks["other"] = already, []
    index = await built()
    assert (await index.look(ask, lambda _text: False))[1] is True
    talks["other"] = [_line("new", ALLERGY)]
    go, real_read, real_rows, asked = asyncio.Event(), talks.read, index._db.execute_fetchall, []

    async def held(*args, **known):
        await go.wait()
        return await real_read(*args, **known)

    async def rows(sql, *values):
        asked.append(sql)
        found = await real_rows(sql, *values)
        if len(asked) == queries:  # 該查的都查過了，才讓它讀完
            go.set()
            await reading
        return found

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(recall_index, "read_talk", held)
        patch.setattr(index._db, "execute_fetchall", rows)
        reading = asyncio.create_task(index.refresh("other"))
        await asyncio.sleep(0)
        found, nothing = await index.look(ask, lambda _text: False)
    assert (found.hits, nothing) == ((), False)
    assert index.complete
    assert ALLERGY in await _found(index)
