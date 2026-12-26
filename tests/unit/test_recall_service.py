"""自動想起整步（ADR-0382）：找、核對、放；做不到就像沒有這個功能；索引跟得上.

對話庫、舊對話庫、索引都是真的（沙盒）；只有時限與開關換掉。
"""

from __future__ import annotations

import asyncio
import json
import time
from unittest.mock import AsyncMock

import aiosqlite
import pytest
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
    node,
    say,
    settle,
    the_index,
    threads_down_to,
    tree_of,
)
from tests.support.recall import recall_on as recall_on
from tests.support.session_scope import ADMIN, HUMAN, A, ui_save
from tests.support.session_scope import scope_db as scope_db

pytestmark = pytest.mark.usefixtures("recall_on")


# --- 他這一則 ---


def _user(text, **more):
    return {"role": "user", "content": text, **more}


def test_what_he_just_said():
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    asked = json.dumps([{"type": "text", "text": "這隻貓叫什麼"}, picture])
    assert said_just_now([_user("昨天"), _user(asked)]) == ("這隻貓叫什麼", "昨天")
    assert said_just_now([_user(asked), _user("後來呢")]) == ("後來呢", "這隻貓叫什麼")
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
    assert recall_service.unavailable()
    assert not recall_service._indexes
    assert ALLERGY in await say(DINNER)
    assert recall_service.unavailable() is False


async def test_a_full_disk_drops_that_index_only(conversation_db, monkeypatch):
    await conversation_db.ui("s", "", messages=allergic())
    assert await say(DINNER)
    index = the_index()
    full = AsyncMock(side_effect=aiosqlite.OperationalError("database or disk is full"))
    monkeypatch.setattr(index, "_add", full)
    recall_service.after_change("s")
    await settle()
    assert not recall_service._indexes
    assert index._db is None
    assert ALLERGY in await say(DINNER)


async def test_no_search_support(conversation_db, monkeypatch):
    monkeypatch.setattr(recall_index, "_SCHEMA", ("CREATE VIRTUAL TABLE x USING fts99(a)",))
    assert await say(DINNER) == ""
    assert recall_service.unavailable() is True


async def test_a_slow_mention_count_keeps_the_rest(conversation_db, monkeypatch):
    rows = [
        node(f"u{i}", "user", f"小滿第{i}次打針，獸醫說胃口變差要換飼料{i}", T0 + i * DAY)
        for i in range(12)
    ]
    await conversation_db.ui("s", "", messages=tree_of(*rows))
    assert "以前提過「打針」12 次" in await say("小滿打針")
    monkeypatch.setattr(recall_service, "RECALL_SECONDS", 0.5)
    real = recall_service.recallable_sessions

    async def slow(*args):
        await asyncio.sleep(2)
        return await real(*args)

    monkeypatch.setattr(recall_service, "recallable_sessions", slow)
    began = time.perf_counter()
    late = await say("小滿打針", wait=False)
    assert time.perf_counter() - began < 1.5
    assert "獸醫" in late
    assert "以前提過" not in late


async def test_too_slow_is_as_if_it_were_not_there(conversation_db, monkeypatch):
    await conversation_db.ui("s", "", messages=allergic())
    assert await say(DINNER)
    monkeypatch.setattr(recall_service, "RECALL_SECONDS", 0.05)

    async def slow(*_, **__):
        await asyncio.sleep(2)

    monkeypatch.setattr(recall_service, "read_talk", slow)
    assert await say(DINNER, wait=False) == ""


async def test_found_nothing_is_only_said_when_everything_was_read(conversation_db):
    await conversation_db.ui("s", "", messages=tree_of(node("u1", "user", "早安啊", T0)))
    assert "found nothing" in await say("上次說的鯨魚標本室在哪？")
    await conversation_db.execute("UPDATE user_sessions SET messages = '{壞'")
    recall_service.after_change("s")
    await settle()
    assert await say("上次說的鯨魚標本室在哪？") == ""


# --- 給靈魂看的 ---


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


async def test_startup_builds_the_newest_and_the_oldest_leaves_first(conversation_db, monkeypatch):
    async def pairs(most):
        return [(A, f"p{i}") for i in range(most)]

    monkeypatch.setattr(recall_service, "MAX_INDEXES", 3)
    monkeypatch.setattr(recall_service, "recent_pairs", pairs)
    await recall_service.build_at_start()
    recall_service._index_for(A, "new")
    kept = [person for _, person in recall_service._indexes]
    assert kept == ["p1", "p0", "new"]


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
