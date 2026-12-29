"""自動想起讀哪些對話、哪幾則、算誰說的（ADR-0385）.

剪裁、換家、切分都跑真的程式，存進 tmp_path 裡真的舊對話庫；對話庫也是沙盒裡真的 SQLite。
"""

from __future__ import annotations

import copy
import json

import aiosqlite
import pytest
from memory_server.models.conversation_search import base_message_id
from src.core.exceptions import ToukaException
from src.models.identity import AgentIdentity
from src.services import recall_talks
from src.services.earlier_messages import Trims
from src.utils import async_db
from src.utils.owner_message import content_fingerprint
from src.utils.recalled_note import Shown, recalled_notice

from tests.support.conversation_search import conversation_db as conversation_db
from tests.support.conversation_search import search
from tests.support.home_talk import HOME, INTERJECTED, HomeTalk, real_legacy_service
from tests.support.recall import (
    ALLERGY,
    DAY,
    DINNER,
    ME,
    MIN,
    OTHER,
    T0,
    allergic,
    node,
    say,
    sent,
    the_index,
    tree_of,
)
from tests.support.recall import recall_on as recall_on
from tests.support.session_scope import A
from tests.support.session_scope import scope_db as scope_db

pytestmark = pytest.mark.usefixtures("recall_on")


@pytest.fixture
def talk(tmp_path, monkeypatch):
    return HomeTalk(real_legacy_service(tmp_path, monkeypatch))


def _spread(talk):
    for i, one in enumerate(talk.tree["messages"].values()):
        one["timestamp"] = DAY + i * MIN


def _read(talk, known=None, only=None, authors=None, *, shared=False, mark=1):
    tree = json.dumps(talk.tree)
    row = {"id": HOME, "title": "t", "messages": tree, "session_scope_version": mark}
    viewer = recall_talks.Viewer(A, ME, shared=shared)
    return recall_talks._talk(
        viewer, row, authors or {}, talk.store, Trims(0, list(talk.cuts)), known, only)


def _names(talk):
    return [base_message_id(line.node_id) for line in _read(talk).lines]


# --- 剪掉的主幹 ---


async def test_only_the_trunk_after_rewrites_a_new_home_and_a_trim(talk):
    talk.say("u1", "a1", "u2", "a2")
    talk.regenerate("a2", "a2b")
    talk.rewrite("u2", "u2b")
    talk.say("a2c", "u3", "a3", "u4", "a4")
    _spread(talk)
    await talk.hand_over()
    assert await talk.trim(keep=1)
    assert _names(talk) == [*talk.cut, *talk.line]


async def test_the_branch_he_went_back_to_is_the_one_that_was_trimmed(talk):
    """兩條都存過、切回較早的那條再剪：只有「剪到哪一則」分得出走的是哪一條."""
    talk.say("u1", "a1", "u2", "a2", "u3", "a3")
    talk.rewrite("u2", "other-u2")
    talk.say("other-a2", "other-u3", "other-a3")
    _spread(talk)
    await talk.hand_over()
    talk.switch("u2")
    talk.say("u4", "a4")
    assert await talk.trim(keep=1)
    assert talk.cut
    assert _names(talk) == [*talk.cut, *talk.line]


async def test_what_a_split_moved_stays_and_the_versions_not_taken_do_not(talk):
    talk.say("u1", "a1")
    talk.regenerate("a1", "a1b")
    talk.say("u2", "a2", "u3", "a3")
    _spread(talk)
    assert await talk.split(keep=1)
    assert _names(talk) == [*talk.cut, *talk.line]


async def test_deleted_after_a_new_home_stays_out(talk):
    talk.say("u1", "a1", "u2", "a2", "u3", "a3")
    _spread(talk)
    await talk.hand_over()
    for gone in ("u2", "a2", "u3", "a3"):  # 刪這一則和之後的
        del talk.tree["messages"][gone]
    talk.tree["messages"]["a1"]["childrenIds"] = []
    talk.tree["currentId"], talk.line = "a1", ["u1", "a1"]
    talk.say("u9", "a9")
    assert set(_names(talk)) == {"u1", "a1", "u9", "a9"}


async def test_notes_merged_by_a_new_home_are_not_her_words(talk):
    """整則先存過（那次沒剪成），換家再存一份併過記號的：最後一版是併過的那份."""
    talk.ask("u1")
    talk.answer("a1", generationStopped=True, **INTERJECTED)
    talk.say("u2")
    talk.answer("a2", generationStopped=True)
    talk.say("u3", "a3")
    _spread(talk)
    assert not await talk.trim(keep=1, saved=False)
    await talk.hand_over()
    assert await talk.trim(keep=1)
    found = _read(talk)
    assert any("〔" in one["content"] for one in talk.store.read_texts(found.moved.rows))
    lines = [line for line in found.lines if line.moved]
    assert not any("〔" in line.text for line in lines)
    assert ("he", "wait for me") in {(line.who, line.text) for line in lines}


async def test_the_recalled_line_a_new_home_merged_is_not_her_words(talk):
    """換家的複本把「系統當時想起」那一行併進文字：讀回來要拿掉，也還認得那一輪想起過東西."""
    notice = recalled_notice([Shown("old", "週末", T0, "3fa9c1d2e4b5a697")], None)
    talk.ask("u1")
    talk.answer("a1", notices=[{"kind": "recalled", "params": notice["params"]}])
    plain = talk.tree["messages"]["a1"]["content"]
    talk.say("u2", "a2")
    talk.say("u3", "a3")
    _spread(talk)
    assert not await talk.trim(keep=1, saved=False)
    await talk.hand_over()
    assert await talk.trim(keep=1)
    found = _read(talk)
    kept = [one["content"] for one in talk.store.read_texts(found.moved.rows)]
    assert f"{notice['params']['note']}\n\n{plain}" in kept
    (line,) = [one for one in found.lines if base_message_id(one.node_id) == "a1"]
    assert (line.text, line.recalled) == (plain, True)


async def test_the_moved_part_is_not_read_again_until_it_changes(talk, monkeypatch):
    talk.say("u1", "a1", "u2", "a2", "u3", "a3", "u4", "a4")
    _spread(talk)
    assert await talk.trim(keep=2)
    first = _read(talk)
    with monkeypatch.context() as patch:
        patch.setattr(recall_talks, "read_trunk", lambda *_: pytest.fail("computed twice"))
        again = _read(talk, first.moved)
        assert again.moved is first.moved
        assert not any(line.moved for line in again.lines)
        some = _read(talk, first.moved, only=["a1"])
        assert [line.node_id for line in some.lines if line.moved] == ["a1"]
    assert await talk.trim(keep=1)
    assert len([line for line in _read(talk, first.moved).lines if line.moved]) == 6


async def test_a_trim_that_was_only_half_done_when_read_is_read_again(talk):
    """剪裁先存進舊對話庫、再把對話存短；中間剛好讀過一次，存短以後要重算."""
    talk.say("u1", "a1", "u2", "a2", "u3", "a3")
    _spread(talk)
    whole = copy.deepcopy(talk.tree)
    assert await talk.trim(keep=1)
    short, talk.tree = talk.tree, whole
    between = _read(talk)
    assert not between.moved.rows
    talk.tree = short
    after = _read(talk, between.moved)
    assert [line.node_id for line in after.lines] == [*talk.cut, *talk.line]


async def test_a_new_cut_is_noticed_even_if_nothing_else_changed(talk):
    talk.say("u1", "a1", "u2", "a2")
    _spread(talk)
    assert await talk.trim(keep=1)
    first = _read(talk)
    talk.cuts.insert(0, "u1")
    assert _read(talk, first.moved).moved is not first.moved


# --- 壞掉的資料只壞自己 ---


@pytest.mark.parametrize("bad", ["壞掉的字串", 7, {"a": 1}, [1, "x"], None])
def test_broken_metadata_only_loses_itself(talk, bad):
    talk.say("u1", "a1")
    talk.import_messages([
        {"id": "old-u", "role": "user", "content": "以前說的", "timestamp": 1_700_000_000},
        {"id": "old-a", "role": "assistant", "content": "回答", "timestamp": 1_700_000_001,
         "parentId": "old-u", "interjections": bad, "notices": bad},
    ])
    got = [line for line in _read(talk).lines if line.moved]
    assert [(line.who, line.text) for line in got] == [("he", "以前說的"), ("you", "回答")]
    assert got[0].at == 1_700_000_000_000


@pytest.mark.parametrize("bad", ["壞掉的字串", 7, {"a": 1}, [1, "x", {}], None])
def test_broken_metadata_still_in_the_conversation_only_loses_itself(talk, bad):
    """還沒剪掉的整棵是瀏覽器寫的：每一欄都可能不是該有的樣子."""
    talk.say("u1", "a1", "u2", "a2")
    messages = talk.tree["messages"]
    messages["u1"] |= {"content": "以前說的", "attachment": bad}
    messages["a1"] |= {"content": "回答", "interjections": bad, "notices": bad}
    messages["u2"] |= {"content": bad, "attachment": {"text": bad}}
    messages["a2"] |= {"content": "後來的回答", "notices": [{"kind": bad}]}
    got = [(line.who, line.text) for line in _read(talk).lines]
    typed = [("he", bad), ("pasted", bad)] if isinstance(bad, str) else []
    assert got == [("he", "以前說的"), ("you", "回答"), *typed, ("you", "後來的回答")]


async def test_a_stored_row_that_is_not_utf8_only_loses_those_letters(talk):
    talk.say("u1", "a1")
    talk.import_messages([{"id": f"old-{i}", "role": "user", "content": f"以前說的{i}",
                           "timestamp": 1_700_000_000 + i} for i in range(2)])
    async with aiosqlite.connect(talk.store.db_path) as db:
        await db.execute(
            "UPDATE messages SET content = CAST(X'E8A9B1FF' AS TEXT) WHERE id = 'old-0'"
        )
        await db.execute(
            "UPDATE messages SET metadata = CAST(X'7B2261223A2022FF227D' AS TEXT) "
            "WHERE id = 'old-1'"
        )
        await db.commit()
    got = [line.text for line in _read(talk).lines if line.moved]
    assert got == ["話\ufffd", "以前說的1"]


def test_nothing_was_ever_stored(talk):
    assert talk.store.last_row(HOME) == 0
    talk.import_messages([{"id": "x", "role": "user", "content": "x"}], "other")
    assert talk.store.last_row(HOME) == 0
    assert talk.store.read_texts([]) == []


@pytest.mark.parametrize("at", [2**63 + 5, 1e300, 2**63 - 1, 10**15, -5, "明天", None])
async def test_a_time_nobody_can_read_is_unknown(conversation_db, at):
    """太大的存不進 SQLite、也印不成日期：不處理的話，整份索引會一直重建."""
    await conversation_db.ui("s", "", messages=allergic(at))
    block = await say(DINNER)
    assert "[unknown time | 對話「" in block
    assert ALLERGY in block
    assert the_index().complete


# --- 誰說的 ---


async def test_a_long_paste_is_marked_as_pasted_here_and_after_a_trim(talk):
    talk.say("u1", "a1", "u2", "a2")
    nodes = talk.tree["messages"]
    nodes["u1"]["attachment"] = {"type": "text", "name": "x.txt", "text": "貼上的長文"}
    nodes["u2"]["attachment"] = {"type": "image", "url": "data:image/png;base64,AAAA"}
    _spread(talk)
    before = [(line.who, line.text) for line in _read(talk).lines]
    assert ("pasted", "貼上的長文") in before
    assert not any("base64" in text for _, text in before)
    assert await talk.trim(keep=1)
    assert [(line.who, line.text) for line in _read(talk).lines] == before


@pytest.mark.parametrize("shared", [False, True])
async def test_somebody_elses_turn_stays_out_after_a_trim_whatever_its_row_is_called(talk, shared):
    """同一則存過兩個版本時，列編號多一段尾碼；要去掉才查得到是誰送的."""
    talk.say("u1", "a1", "u2", "a2")
    talk.import_messages([{"id": "u1", "role": "user", "content": "別人早一點的版本",
                           "timestamp": 1_700_000_000}])
    _spread(talk)
    assert await talk.trim(keep=1)
    theirs = {"u1": (OTHER, None)}
    rows = {line.node_id for line in _read(talk, shared=shared).lines if line.moved}
    assert any(row.startswith("u1~") for row in rows)
    assert not [line for line in _read(talk, authors=theirs, shared=shared).lines if line.moved]


async def test_a_reply_whose_question_was_trimmed_belongs_to_whoever_asked(talk):
    talk.say("u1", "a1", "u2", "a2")
    _spread(talk)
    assert await talk.trim(keep=1)
    del talk.tree["messages"]["u2"]  # 問的那則不在了：前面最近的一則在剪掉的那邊
    talk.tree["messages"]["a2"]["parentId"] = None
    assert [line.node_id for line in _read(talk).lines] == ["u1", "a1", "a2"]
    assert _read(talk, authors={"u1": (OTHER, None)}).lines == ()


async def test_his_own_words_are_still_his_after_a_trim(talk):
    """共同擁有的靈魂：剪掉以後，字和送出時一樣，照樣認得出是他送的."""
    talk.say("u1", "a1", "u2", "a2")
    _spread(talk)
    said = {key: (ME, content_fingerprint(talk.tree["messages"][key]["content"]))
            for key in ("u1", "u2")}
    assert await talk.trim(keep=1)
    lines = _read(talk, authors=said, shared=True).lines
    assert [(line.node_id, line.who) for line in lines] == [
        ("u1", "he"), ("a1", "you"), ("u2", "he"), ("a2", "you")]


async def test_a_changed_reply_only_says_what_it_says_now(talk):
    """改過的回覆只收現在的字；原本寫的那份剪掉之後還在，往上滑看得到（ADR-0357 修訂）."""
    talk.say("u1")
    talk.answer("a1", content="綠色的", replacedContent="藍色的")
    talk.say("u2", "a2", "u3", "a3")
    _spread(talk)
    here = [line.text for line in _read(talk).lines]
    assert await talk.trim(keep=1)
    assert "a1" in talk.cut
    after = [line.text for line in _read(talk).lines]
    for texts in (here, after):
        assert "綠色的" in texts
        assert not any("藍色的" in text for text in texts)
    kept = {row["id"]: row for row in talk.store.read_whole(talk.trunk(), 1_000_000)}
    assert kept["a1"]["metadata"]["replacedContent"] == "藍色的"


@pytest.mark.parametrize(("mark", "who"), [(1, "you"), (2, "reply")])
async def test_an_opened_talk_never_says_which_soul_replied(talk, mark, who):
    """主人打開的舊對話（ADR-0277）：剪掉的回覆也標「那時的回覆」，不是「你說的」."""
    talk.say("u1", "a1", "u2", "a2")
    _spread(talk)
    assert await talk.trim(keep=1)
    replies = [line for line in _read(talk, mark=mark).lines if line.text.startswith("answer")]
    assert [(line.moved, line.who) for line in replies] == [(True, who), (False, who)]


@pytest.mark.parametrize("prompt", [
    "【目前系統時間：2026-12-27 07:00】\n該醒來了", "【脈衝能量補給：07:05】第 2 次\n\n請繼續"])
@pytest.mark.parametrize(("mark", "who"), [(1, "woke"), (2, "reply")])
async def test_what_the_soul_said_when_nobody_spoke(talk, mark, who, prompt):
    """心跳叫醒的那一輪：標「自己醒來時說的」，剪掉以後、只讀那一則來核對時也是；打開的舊對話不算."""
    talk.say("u1", "a1", "u2", "a2")
    talk.tree["messages"]["u1"]["content"] = prompt
    _spread(talk)

    def replies(**more):
        return [(line.node_id, line.who) for line in _read(talk, mark=mark, **more).lines
                if line.text.startswith("answer")]

    spoken = "you" if mark == 1 else "reply"
    assert replies() == [("a1", who), ("a2", spoken)]
    assert await talk.trim(keep=1)
    assert replies() == [("a1", who), ("a2", spoken)]
    assert _read(talk, only=["a1"], mark=mark).lines[0].node_id == "a1"  # 提示只拿來看，不放進來
    assert replies(only=["a1"])[0] == ("a1", who)


async def test_a_turn_where_something_was_recalled_is_marked(conversation_db):
    reply = node("a1", "assistant", "好", T0 + 1, notices=[{"kind": "recalled"}])
    await conversation_db.ui("s", "", messages=tree_of(node("u1", "user", "開始吧", T0), reply))
    talk = await recall_talks.read_talk(await recall_talks.viewer_of(A, ME), "s")
    assert [line.recalled for line in talk.lines] == [False, True]


@pytest.mark.parametrize(("author", "shared", "expected"), [
    (ME, False, ["he", "you", "he"]), (ME, True, ["he", "you", "unsure"]),
    (OTHER, False, []), (OTHER, True, []),
    (None, False, ["he", "you", "he"]), (None, True, ["unsure", "you", "unsure"]),
])
async def test_who_said_it(conversation_db, scope_db, author, shared, expected):
    """誰說的那張表：那一輪是誰送的 × 靈魂還有沒有別的擁有者；插話跟著那一輪."""
    if shared:
        scope_db.users[1].owned_agents = [A.agent_id]
    reply = node("a1", "assistant", "好", T0 + 1, interjections=[
        {"id": "i", "status": "delivered", "text": "等一下"},
        {"id": "j", "status": "pending", "text": "還沒送到"}])
    await conversation_db.ui("s", "", messages=tree_of(node("u1", "user", "開始吧", T0), reply))
    if author:
        await conversation_db.execute(*sent("s", "u1", author, "開始吧"))
    talk = await recall_talks.read_talk(await recall_talks.viewer_of(A, ME), "s")
    assert talk is not None
    assert [line.who for line in talk.lines] == expected
    assert [line.by_him for line in talk.lines] == [who == "he" for who in expected]


async def test_the_ref_reads_the_same_message(conversation_db):
    await conversation_db.ui("s", "", messages=allergic())
    ref = (await say(DINNER)).split("#")[-1][:16]
    assert ALLERGY in await search(message_ref=ref)


# --- 哪些對話 ---


async def test_the_newest_come_first_and_a_restore_stops_it(
    conversation_db, monkeypatch, tmp_path
):
    for i, owner in enumerate((ME, OTHER, None)):
        await conversation_db.ui(f"s{i}", "嗨", owner=owner or ME)
        await conversation_db.execute(
            "UPDATE user_sessions SET last_activity_at = ? WHERE id = ?", (T0 + i, f"s{i}"))
    viewer = await recall_talks.viewer_of(A, ME)
    assert await recall_talks.recallable_sessions(viewer) == ["s2", "s0"]
    assert [who for _, who in await recall_talks.recent_pairs(8)] == [ME, OTHER]
    assert [who for _, who in await recall_talks.recent_pairs(1)] == [ME]
    pending = tmp_path / "restore-pending"
    pending.touch()
    monkeypatch.setattr(async_db, "get_restore_pending_path", lambda: pending)
    with pytest.raises(ToukaException):
        await recall_talks.recallable_sessions(viewer)


async def test_accounts_are_read_once_for_all_conversations(conversation_db, monkeypatch):
    for i in range(300):
        await conversation_db.ui(f"s{i}", f"第{i}段", owner=None)
    real, calls = recall_talks.has_another_owner, []
    monkeypatch.setattr(
        recall_talks, "has_another_owner", lambda *args: calls.append(1) or real(*args)
    )
    viewer = await recall_talks.viewer_of(A, ME)
    assert len(await recall_talks.recallable_sessions(viewer)) == 300
    assert len(calls) == 1


async def test_a_conversation_moved_to_another_soul_cannot_be_read(conversation_db):
    viewer = await recall_talks.viewer_of(A, ME)
    await conversation_db.ui("s", "", messages=allergic())
    assert await recall_talks.read_talk(viewer, "s") is not None
    await conversation_db.execute("UPDATE user_sessions SET agent_id = 'ScopeB'")
    assert await recall_talks.read_talk(viewer, "s") is None


async def test_plain_models_are_not_souls_and_two_spellings_are_one(conversation_db):
    for i in range(9):
        await conversation_db.ui(
            f"m{i}", "嗨", identity=AgentIdentity(agent_id=f"ollama/llama{i}:8b")
        )
    await conversation_db.ui("s", "嗨")
    await conversation_db.ui("old", "嗨", identity=AgentIdentity(agent_id="ToukaSoulScopeA"))
    pairs = await recall_talks.recent_pairs(8)
    assert [(one.agent_id, who) for one, who in pairs] == [("ScopeA", ME)]
