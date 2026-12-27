"""自動想起的索引（ADR-0383）：真的 FTS5；讀對話的那三個函式換成假的，看寫了什麼、查得到什麼."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace

import aiosqlite
import pytest
from src.services import destructive_ops, recall_index
from src.services.recall_index import PIECE_CHARS, RecallIndex
from src.services.recall_talks import HIM, SOUL, Line, Moved, Talk
from src.utils import recall_select

from tests.support.recall import ALLERGY, DINNER, ME, connection_threads, threads_down_to
from tests.support.session_scope import A


def _line(name, text, *, who=HIM, moved=False):
    return Line(name, who, text, 1000, "ref", moved, recalled=False)


class _Talks(dict):
    """對話編號 → 那段的每一則；例外就是讀不到。像真的一樣，沒變的剪掉部分不再給."""

    async def read(self, _viewer, session_id, *, known=None):
        lines = self.get(session_id)
        if isinstance(lines, Exception):
            raise lines
        if lines is None:
            return None
        gone = {line.node_id: "" for line in lines if line.moved}
        moved = known if known and known.rows == gone else Moved(1, [], frozenset(), gone)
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
