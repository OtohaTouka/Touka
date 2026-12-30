"""離開許可的存放（D4a-2，ADR-0374）：一段對話一列，跟著對話與專案刪、最久 30 天、還原後清空.

全部離線：SQLite 只在測試沙盒。
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from src.core.exceptions import ToukaException
from src.routers import ui_sessions
from src.services.agent_reset.primitives import PROXY_STORES
from src.services.isolation.project_binding import clear_owned_projects
from src.utils import async_db, away_permits_db, sent_messages_db
from src.utils.away_permits_db import PermitRecord

from tests.support.away import (
    CHAT,
    GOAL,
    NOW,
    OTHER_PROJECT,
    OWNER,
    PROJECT,
    add_project,
    execute,
    permit_rows,
)
from tests.support.away import away as away
from tests.support.session_scope import HUMAN, A, B, raw_row, seed
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from src.models.away_permit import EndReason

    from tests.support.away import Away

pytestmark = pytest.mark.asyncio

service = async_db.session_service
_DAY = 24 * 3600.0
PERMIT = PermitRecord(
    session_id=CHAT,
    permit_id="p1",
    agent_id=A.agent_id,
    owner_user_id=OWNER,
    account_mark="m" * 64,
    project_id=PROJECT,
    scope_token="token-game",  # noqa: S106
    folder="/spaces/game",
    goal=GOAL,
    max_total_usd=10.0,
    max_rounds=200,
    opened_at=NOW,
    expires_at=NOW + 12 * 3600,
)


async def put(**changes: object) -> PermitRecord:
    record = replace(PERMIT, **changes)
    async with async_db.guarded_db() as db:
        await away_permits_db.put(db, record)
        await db.commit()
    return record


async def stored(session_id: str = CHAT) -> PermitRecord | None:
    async with async_db.guarded_db() as db:
        state = await away_permits_db.read_state(db, session_id)
    return None if state is None else state.permit


async def end(permit_id: str = "p1", spent: float = 0.0, reason: EndReason = "closed") -> bool:
    async with async_db.guarded_db() as db:
        ended = await away_permits_db.end(db, CHAT, permit_id, spent, reason)
        await db.commit()
        return ended


async def save(permit_id: str, spent: float) -> float | None:
    """寫一次；回資料庫現在的金額."""
    async with async_db.guarded_db() as db:
        await away_permits_db.save_spent(db, CHAT, permit_id, spent)
        await db.commit()
    now = await stored()
    return None if now is None else now.spent_usd


async def test_what_is_stored_comes_back_and_the_columns_are_milliseconds(away: Away) -> None:
    record = await put()
    assert await stored() == record
    (row,) = await permit_rows()
    assert (row["opened_at"], row["expires_at"]) == (NOW * 1000, (NOW + 12 * 3600) * 1000)


async def test_the_read_gives_what_the_conversation_and_project_are_now(away: Away) -> None:
    async with async_db.guarded_db() as db:
        state = await away_permits_db.read_state(db, CHAT)
        assert await away_permits_db.read_state(db, "never-existed") is None
    assert state is not None and state.permit is None  # 沒有許可也讀得到，開啟時用
    assert (state.owner_id, state.agent_id, state.project_id, state.mode) == (
        *(OWNER, A.agent_id, PROJECT, "Auto"),
    )
    root = str(away.spaces / PROJECT)
    assert (state.project_owner_id, state.scope_token, state.root_path, state.scope_root) == (
        *(OWNER, "token-game", root, root),
    )


async def test_opening_again_replaces_the_row(away: Away) -> None:
    await put()
    await put(permit_id="p2", goal="別的目標")
    assert [row["permit_id"] for row in await permit_rows()] == ["p2"]


@pytest.mark.parametrize("wrong", [{"max_total_usd": 0}, {"max_rounds": 0}])
async def test_a_permit_without_a_limit_cannot_be_stored(away: Away, wrong: dict[str, int]) -> None:
    with pytest.raises(async_db.aiosqlite.IntegrityError):
        await put(**wrong)


# --- 花費與結束 -----------------------------------------------------------------------------------


async def test_what_was_spent_never_goes_back(away: Away) -> None:
    await put()
    assert await save("p1", 3.0) == 3.0
    assert await save("p1", 1.0) == 3.0


async def test_the_end_is_written_once_with_the_amount(away: Away) -> None:
    await put()
    assert await end(spent=10.5, reason="spent")
    found = await stored()
    assert (found.spent_usd, found.ended_at, found.ended_reason) == (10.5, NOW, "spent")
    away.now += 60
    assert not await end(reason="closed")  # 已經結束的不改原因、不改時間
    assert await save("p1", 99.0) == 10.5
    assert await stored() == found


async def test_a_late_write_does_not_touch_the_next_permit(away: Away) -> None:
    await put()
    later = await put(permit_id="p2")
    assert not await end("p1")
    assert await save("p1", 5.0) == 0.0
    assert await stored() == later


async def test_a_reason_this_version_does_not_know_still_counts_as_ended(away: Away) -> None:
    await put()
    await execute(
        "UPDATE away_permits SET ended_at = ?, ended_reason = 'from the future'", int(NOW * 1000)
    )
    found = await stored()
    assert (found.ended_at, found.ended_reason) == (NOW, "other")


# --- 什麼時候刪 -----------------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["conditional", "plain", "reset"])
async def test_deleting_the_conversation_deletes_its_permit(away: Away, how: str) -> None:
    await seed("kept", B)
    await put()
    await put(session_id="kept")
    if how == "conditional":
        snapshot = await service.read_persistence_snapshot(CHAT, HUMAN)
        result = await service.conditional_delete_session(CHAT, snapshot.revision, HUMAN)
        assert result.status == "saved"
    elif how == "plain":
        assert await service.delete_session(CHAT)
    else:
        (sessions_step,) = [store for store in PROXY_STORES if store.name == "sessions"]
        assert await sessions_step.purge(A.agent_id, lambda candidate: candidate) == 1
    assert [row["session_id"] for row in await permit_rows()] == ["kept"]


async def test_the_permit_goes_in_the_same_transaction_as_the_conversation(away: Away) -> None:
    await put()
    async with async_db.get_async_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute("DELETE FROM user_sessions WHERE id = 'chat'")
        cursor = await db.execute("SELECT COUNT(*) FROM away_permits")
        assert (await cursor.fetchone())[0] == 0
        await db.execute("ROLLBACK")
    assert await raw_row() is not None
    assert len(await permit_rows()) == 1


async def test_clearing_my_projects_deletes_the_permits_but_keeps_the_conversation(
    away: Away,
) -> None:
    """「清除我的資料」對話會保留，觸發器不會跑：目標的文字要另外刪."""
    await add_project("someone-elses", "/elsewhere", owner="other-human")
    await seed("theirs", A)
    await put()
    await put(session_id="theirs", project_id="someone-elses", owner_user_id="other-human")
    await clear_owned_projects(OWNER)
    assert [row["session_id"] for row in await permit_rows()] == ["theirs"]
    assert await raw_row() is not None


async def test_deleting_a_project_deletes_its_permits_only(away: Away) -> None:
    await seed("second", A)
    await put()
    await put(session_id="second", project_id=OTHER_PROJECT)
    await ui_sessions.delete_project(PROJECT, HUMAN)
    assert [row["session_id"] for row in await permit_rows()] == ["second"]
    assert await raw_row() is not None


@pytest.mark.parametrize("ended", [True, False])
@pytest.mark.parametrize(("offset", "kept"), [(-0.001, True), (0, False), (1, False)])
async def test_a_permit_is_gone_after_exactly_thirty_days(
    away: Away, ended: bool, offset: float, kept: bool
) -> None:
    """結束的從結束算，沒人看過而沒寫結束的從到期算；目標的文字不會永久留著."""
    await put()
    since = PERMIT.expires_at
    if ended:
        away.now = since = NOW + 60
        assert await end()
    away.now = since + 30 * _DAY + offset
    assert (await stored() is not None) == kept
    assert len(await permit_rows()) == 1  # 讀不到，但還沒刪
    async with async_db.guarded_db() as db:
        await away_permits_db.drop_expired(db)
    assert len(await permit_rows()) == int(kept)


async def test_looking_at_permits_does_not_wait_for_a_busy_database(away: Away, caplog) -> None:
    """沒有太舊的就不去搶鎖：別人在存很大的對話時不等，自己也不擋別人."""
    await put()
    async with async_db.get_async_db() as held, async_db.guarded_db() as db:
        await held.execute("BEGIN IMMEDIATE")
        await away_permits_db.drop_expired(db)
    assert "Old away permits" not in caplog.text
    assert len(await permit_rows()) == 1


async def test_old_permits_of_a_busy_database_wait_for_the_next_look(away: Away, caplog) -> None:
    await put()
    away.now = PERMIT.expires_at + 30 * _DAY
    async with async_db.get_async_db() as held, async_db.guarded_db() as db:
        await held.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        await away_permits_db.drop_expired(db)
        assert time.monotonic() - started < 3.5  # SQLite 預設等 5 秒
    (said,) = [one for one in caplog.records if "Old away permits" in one.getMessage()]
    assert "locked" in said.getMessage() and said.exc_info is None
    assert len(await permit_rows()) == 1
    async with async_db.guarded_db() as db:
        await away_permits_db.drop_expired(db)
    assert await permit_rows() == []


@pytest.mark.parametrize("when", ["write", "startup"])
async def test_old_permits_of_any_conversation_are_removed(away: Away, when: str) -> None:
    await seed("second", A)
    await put()
    away.now = PERMIT.expires_at + 30 * _DAY
    if when == "write":
        await put(session_id="second", opened_at=away.now, expires_at=away.now + 60)
    else:
        await async_db.init_db_async()
    left = [row["session_id"] for row in await permit_rows()]
    assert left == (["second"] if when == "write" else [])


# --- 還原與升級 -----------------------------------------------------------------------------------


async def test_a_restore_forgets_every_permit_and_keeps_the_table_working(away: Away) -> None:
    await put()
    service.mark_restore_pending()
    await service.invalidate_restored_sessions()
    assert await permit_rows() == []
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
        triggers = {row[0] for row in await cursor.fetchall()}
    assert triggers == set(sent_messages_db.KNOWN_TRIGGERS)
    assert "away_permits_follow_session" in triggers
    await put()
    assert await service.delete_session(CHAT)
    assert await permit_rows() == []


async def test_forget_all_alone_replaces_a_stale_trigger_of_the_same_name(away: Away) -> None:
    async with async_db.get_async_db() as db:
        await db.execute("DROP TRIGGER away_permits_follow_session")
        await db.execute(
            "CREATE TRIGGER away_permits_follow_session AFTER DELETE ON user_sessions "
            "BEGIN SELECT 1; END"
        )
        await db.execute("BEGIN IMMEDIATE")
        await away_permits_db.forget_all(db)
        await db.commit()
    await put()
    assert await service.delete_session(CHAT)
    assert await permit_rows() == []


async def test_nothing_is_read_or_written_while_a_restore_is_pending(away: Away) -> None:
    await put()
    service.mark_restore_pending()
    for attempt in (stored, end, lambda: put(permit_id="p2"), lambda: save("p1", 1.0)):
        with pytest.raises(ToukaException) as refused:
            await attempt()
        assert refused.value.code.name == "SYSTEM_RESTORE_IN_PROGRESS"
    (row,) = await permit_rows()
    assert (row["permit_id"], row["ended_at"]) == ("p1", None)


@pytest.mark.parametrize("kind", ["view", "table"])
async def test_a_restored_file_with_a_strange_table_does_not_stop_touka(
    away: Away, kind: str
) -> None:
    statements = {
        "view": "CREATE VIEW away_permits AS SELECT 1 AS session_id",
        "table": "CREATE TABLE away_permits (session_id TEXT)",
    }
    await execute("DROP TABLE away_permits")
    await execute(statements[kind])
    await async_db.init_db_async()


async def test_a_database_from_before_permits_gets_the_table_at_startup(away: Away) -> None:
    await execute("DROP TRIGGER away_permits_follow_session")
    await execute("DROP TABLE away_permits")
    await async_db.init_db_async()
    record = await put()
    assert await stored() == record
    assert await service.delete_session(CHAT)
    assert await permit_rows() == []
