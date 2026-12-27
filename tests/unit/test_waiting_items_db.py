"""「等你回來」清單的存放（D4a-1，ADR-0374）：跟著對話刪、最多 200 列、最久 30 天、還原後清空.

全部離線：SQLite 只在測試沙盒。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from src.core.exceptions import ToukaException
from src.services.agent_reset.primitives import PROXY_STORES
from src.services.isolation.project_binding import clear_owned_projects
from src.utils import async_db, sent_messages_db, waiting_items_db
from src.utils.time_utils import get_current_epoch_ms

from tests.support.session_scope import HUMAN, A, B, raw_row, seed
from tests.support.session_scope import scope_db as scope_db

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("scope_db", "marker")]

service = async_db.session_service
_DAY_MS = 24 * 3600 * 1000


@pytest.fixture
def marker(tmp_path, monkeypatch):
    path = tmp_path / "restore-mark"
    monkeypatch.setattr(async_db, "get_restore_pending_path", lambda: path)
    return path


async def rows() -> list[dict[str, Any]]:
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT * FROM waiting_items ORDER BY id")
        return [dict(row) for row in await cursor.fetchall()]


async def add(sid: str = "chat", preview: str = "ls") -> None:
    await service.note_waiting(sid, "execute_command", preview, "presence_lapsed")


async def shown(sid: str = "chat", owner: str = HUMAN.agent_id) -> list[str]:
    return [item.preview for item in await service.waiting_items(sid, owner)]


async def test_an_item_is_stored_and_listed_newest_first() -> None:
    await seed()
    before = get_current_epoch_ms()
    await add(preview="first")
    await add(preview="second")
    listed = await service.waiting_items("chat", HUMAN.agent_id)
    assert [item.preview for item in listed] == ["second", "first"]
    (newest, _older) = listed
    assert (newest.tool, newest.reason_code) == ("execute_command", "presence_lapsed")
    assert before <= newest.created_at <= get_current_epoch_ms()  # 毫秒


async def test_the_query_itself_only_gives_the_owner_his_list() -> None:
    await seed()
    await add()
    assert await shown() == ["ls"]
    assert await shown(owner="other-human") == []


async def test_clearing_removes_only_what_was_seen() -> None:
    """編號到看過的那一筆為止；之後才進來的、別段對話更早的都留著."""
    await seed()
    await seed("other")
    await add("other", "not this conversation")
    for preview in ("first", "second", "third"):
        await add(preview=preview)
    seen = (await service.waiting_items("chat", HUMAN.agent_id))[1]
    assert seen.preview == "second"
    assert await service.clear_waiting("chat", HUMAN.agent_id, seen.id) == 2
    assert await shown() == ["third"]
    assert await shown("other") == ["not this conversation"]
    assert await service.clear_waiting("chat", HUMAN.agent_id, seen.id) == 0


async def test_clearing_needs_the_owner_in_the_same_statement() -> None:
    """查完主人到刪之間換了人：前一位也刪不到."""
    await seed()
    await add()
    (row,) = await rows()
    async with async_db.get_async_db() as db:
        assert await waiting_items_db.clear_items(db, "chat", "other-human", row["id"]) == 0
        await db.commit()
    assert await shown() == ["ls"]


@pytest.mark.parametrize("how", ["conditional", "plain"])
async def test_deleting_the_conversation_deletes_its_items(how: str) -> None:
    await seed()
    await seed("kept")
    await add()
    await add("kept")
    if how == "conditional":
        snapshot = await service.read_persistence_snapshot("chat", HUMAN)
        result = await service.conditional_delete_session("chat", snapshot.revision, HUMAN)
        assert result.status == "saved"
    else:
        assert await service.delete_session("chat")
    assert [row["session_id"] for row in await rows()] == ["kept"]
    await add()  # 刪除之後才寫到的不會把列寫回來
    assert [row["session_id"] for row in await rows()] == ["kept"]


async def test_the_items_go_in_the_same_transaction_as_the_conversation() -> None:
    await seed()
    await add()
    async with async_db.get_async_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute("DELETE FROM user_sessions WHERE id = 'chat'")
        cursor = await db.execute("SELECT COUNT(*) FROM waiting_items")
        assert (await cursor.fetchone())[0] == 0
        await db.execute("ROLLBACK")
    assert await raw_row() is not None
    assert await shown() == ["ls"]


async def test_soul_reset_sessions_step_removes_items() -> None:
    await seed("a-chat", A)
    await seed("b-chat", B)
    await add("a-chat")
    await add("b-chat")
    (sessions_step,) = [store for store in PROXY_STORES if store.name == "sessions"]
    assert await sessions_step.purge(A.agent_id, lambda candidate: candidate) == 1
    assert [row["session_id"] for row in await rows()] == ["b-chat"]


async def test_clearing_my_projects_keeps_the_conversation_and_its_items() -> None:
    """「清除我的資料」對話會保留，清單跟著對話，最多 30 天（ADR-0374 已知限制）。"""
    await seed()
    await add()
    await clear_owned_projects(HUMAN.agent_id)
    assert await shown() == ["ls"]


async def test_a_conversation_without_an_owner_or_that_does_not_exist_gets_nothing() -> None:
    assert await service.upsert_session("ownerless", "t", {"messages": {}}, identity=A)
    assert (await raw_row("ownerless"))["owner_user_id"] is None
    await add("ownerless")
    await add("never-existed")
    assert await rows() == []


@pytest.mark.parametrize(("offset", "kept"), [(-1, True), (0, False), (1, False)])
async def test_items_are_gone_after_exactly_thirty_days(monkeypatch, offset, kept) -> None:
    await seed()
    await add()
    (row,) = await rows()
    later = row["created_at"] + 30 * _DAY_MS + offset
    monkeypatch.setattr(waiting_items_db, "get_current_epoch_ms", lambda: later)
    assert await shown() == (["ls"] if kept else [])
    assert len(await rows()) == int(kept)  # 看的時候順手刪掉，不只是不顯示


async def test_the_list_itself_hides_expired_rows_that_are_still_there(monkeypatch) -> None:
    await seed()
    await add()
    (row,) = await rows()
    later = row["created_at"] + 30 * _DAY_MS
    monkeypatch.setattr(waiting_items_db, "get_current_epoch_ms", lambda: later)
    async with async_db.get_async_db() as db:
        assert await waiting_items_db.list_items(db, "chat", HUMAN.agent_id) == []


@pytest.mark.parametrize("when", ["write", "startup"])
async def test_expired_items_of_any_conversation_are_removed(monkeypatch, when) -> None:
    await seed()
    await seed("other")
    await add()
    (row,) = await rows()
    later = row["created_at"] + 30 * _DAY_MS
    monkeypatch.setattr(waiting_items_db, "get_current_epoch_ms", lambda: later)
    if when == "write":
        await add("other")
    else:
        await async_db.init_db_async()
    assert [item["session_id"] for item in await rows()] == (["other"] if when == "write" else [])


async def test_only_the_newest_two_hundred_of_a_conversation_are_kept() -> None:
    assert waiting_items_db.MAX_WAITING_ITEMS == 200
    await seed()
    await seed("other")
    await add("other", "untouched")
    for number in range(202):
        await add(preview=str(number))
    listed = await shown()
    assert listed == [str(number) for number in range(201, 1, -1)]
    assert await shown("other") == ["untouched"]


async def test_restore_invalidation_empties_the_list_and_keeps_it_working() -> None:
    await seed()
    await add()
    service.mark_restore_pending()
    await service.invalidate_restored_sessions()
    assert await rows() == []
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
        triggers = {row[0] for row in await cursor.fetchall()}
    assert triggers == set(sent_messages_db.KNOWN_TRIGGERS)
    assert "waiting_items_follow_session" in triggers
    await add()
    assert len(await rows()) == 1
    assert await service.delete_session("chat")
    assert await rows() == []


async def test_forget_all_alone_replaces_a_stale_trigger_of_the_same_name() -> None:
    await seed()
    async with async_db.get_async_db() as db:
        await db.execute("DROP TRIGGER waiting_items_follow_session")
        await db.execute(
            "CREATE TRIGGER waiting_items_follow_session AFTER DELETE ON user_sessions "
            "BEGIN SELECT 1; END"
        )
        await db.execute("BEGIN IMMEDIATE")
        await waiting_items_db.forget_all(db)
        await db.commit()
    await add()
    assert await service.delete_session("chat")
    assert await rows() == []


async def test_nothing_is_read_or_written_while_a_restore_is_pending(marker) -> None:
    await seed()
    await add()
    service.mark_restore_pending()
    assert marker.exists()
    for attempt in (
        lambda: add(preview="late"), shown, lambda: service.clear_waiting("chat", HUMAN.agent_id, 1)
    ):
        with pytest.raises(ToukaException) as refused:
            await attempt()
        assert refused.value.code.name == "SYSTEM_RESTORE_IN_PROGRESS"
    assert [row["preview"] for row in await rows()] == ["ls"]


async def test_a_reason_this_version_does_not_know_only_hides_its_own_row(caplog) -> None:
    """之後的版本多了原因碼、映像又退回來：其他列照樣看得到."""
    await seed()
    await add(preview="known")
    async with async_db.get_async_db() as db:
        await db.execute(
            "INSERT INTO waiting_items (session_id, tool, preview, reason_code, created_at) "
            "VALUES ('chat', 'bash', 'from the future', 'permit_ended', ?)",
            (get_current_epoch_ms(),),
        )
        await db.commit()
    assert await shown() == ["known"]
    assert "does not know" in caplog.text and "from the future" not in caplog.text
    assert len(await rows()) == 2  # 只是不顯示，換回新版還看得到


@pytest.mark.parametrize("kind", ["view", "table"])
async def test_a_restored_file_with_a_strange_list_does_not_stop_touka(kind, marker) -> None:
    """還原到一半重開：清過期做不到也要開得起來，之後的還原失效才會換成自己的表."""
    await seed()
    statements = {
        "view": "CREATE VIEW waiting_items AS SELECT 1 AS session_id",
        "table": "CREATE TABLE waiting_items (session_id TEXT)",
    }
    async with async_db.get_async_db() as db:
        await db.execute("DROP TABLE waiting_items")
        await db.execute(statements[kind])
        await db.commit()
    await async_db.init_db_async()


async def test_a_database_from_before_the_list_gets_it_at_startup() -> None:
    await seed()
    async with async_db.get_async_db() as db:
        await db.execute("DROP TRIGGER waiting_items_follow_session")
        await db.execute("DROP TABLE waiting_items")
        await db.commit()
    await async_db.init_db_async()
    await add()
    assert await shown() == ["ls"]
    assert await service.delete_session("chat")
    assert await rows() == []


async def test_items_written_at_the_same_time_are_all_kept() -> None:
    await seed()
    await asyncio.gather(*(add(preview=str(number)) for number in range(8)))
    assert sorted(await shown()) == [str(number) for number in range(8)]
