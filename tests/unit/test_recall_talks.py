"""自動想起讀哪些對話、哪幾則、算誰說的（ADR-0382）.

剪裁、換家、切分都跑真的程式，存進 tmp_path 裡真的舊對話庫；對話庫也是沙盒裡真的 SQLite。
"""

from __future__ import annotations

import json

import aiosqlite
import pytest
from memory_server.models.conversation_search import base_message_id
from src.models.identity import AgentIdentity
from src.services import recall_talks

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
    SENT,
    T0,
    allergic,
    node,
    say,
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


def _read(talk, known=None, only=None):
    row = {"id": HOME, "title": "t", "messages": json.dumps(talk.tree)}
    viewer = recall_talks.Viewer(A, ME, shared=False)
    return recall_talks._talk(viewer, row, {}, talk.store, list(talk.cuts), known, only)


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
    talk.ask("u1")
    talk.answer("a1", generationStopped=True, **INTERJECTED)
    talk.say("u2")
    talk.answer("a2", generationStopped=True)
    talk.say("u3", "a3")
    _spread(talk)
    await talk.hand_over()
    assert await talk.trim(keep=1)
    lines = [line for line in _read(talk).lines if line.moved]
    assert not any("〔" in line.text for line in lines)
    assert ("he", "wait for me") in {(line.who, line.text) for line in lines}


async def test_the_moved_part_is_not_read_again_until_it_changes(talk, monkeypatch):
    talk.say("u1", "a1", "u2", "a2", "u3", "a3", "u4", "a4")
    _spread(talk)
    assert await talk.trim(keep=2)
    first = _read(talk)
    with monkeypatch.context() as patch:
        patch.setattr(recall_talks, "trimmed_trunk", lambda *_: pytest.fail("computed twice"))
        again = _read(talk, first.moved)
        assert again.moved is first.moved
        assert not any(line.moved for line in again.lines)
        some = _read(talk, first.moved, only=["a1"])
        assert [line.node_id for line in some.lines if line.moved] == ["a1"]
    assert await talk.trim(keep=1)
    assert len([line for line in _read(talk, first.moved).lines if line.moved]) == 6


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


@pytest.mark.parametrize(("author", "shared", "expected"), [
    (ME, False, ["he", "you", "he"]), (ME, True, ["he", "you", "he"]),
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
        await conversation_db.execute(SENT, ("s", "u1", author, "u1"))
    talk = await recall_talks.read_talk(await recall_talks.viewer_of(A, ME), "s")
    assert talk is not None
    assert [line.who for line in talk.lines] == expected
    assert [line.by_him for line in talk.lines] == [who == "he" for who in expected]


async def test_the_ref_reads_the_same_message(conversation_db):
    await conversation_db.ui("s", "", messages=allergic())
    ref = (await say(DINNER)).split("#")[-1][:16]
    assert ALLERGY in await search(message_ref=ref)


# --- 哪些對話 ---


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
