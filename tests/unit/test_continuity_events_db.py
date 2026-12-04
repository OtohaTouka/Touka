"""可信活動事件表（``ui_sessions.db`` 的 ``continuity_events``）的建表與讀寫。

- 建表與索引在 ``init_db_async``；全域「可信紀錄起點」第一次寫入後不再改。
- 同一個 event_id 只留一筆；任務狀態同一任務最新一筆已經是同一個狀態就不記，
  會重複發生的轉換（FAILED → 重置 → 再 FAILED）每次都留。
- 重置只刪該靈魂的事件，同一個交易寫它自己的起點；查詢與匯出都只看該靈魂。
- 寫入介面沒有 trust 參數，讀回一律是 ``system``；時間是毫秒整數。

全部在 tmp 資料庫（``async_db.get_db_path`` 指到 tmp_path），不碰 ``data/``。
"""

from __future__ import annotations

import inspect
from dataclasses import fields
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from src.models.identity import AgentIdentity
from src.utils import async_db
from src.utils import continuity_events_db as db_mod
from src.utils.async_db import get_async_db, get_system_setting, init_db_async
from src.utils.continuity_events_db import EventRow

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

SOUL = AgentIdentity.for_role(agent_id="T23DbSoul", role="Owner")
OTHER = AgentIdentity.for_role(agent_id="T23DbOther", role="Owner")
FIRST_EPOCH_MS = 1_760_000_000_000


@pytest.fixture(autouse=True)
def _tmp_db(tmp_path: Path) -> Iterator[None]:
    with patch("src.utils.async_db.get_db_path", return_value=tmp_path / "sessions.db"):
        yield


def _row(
    event_id: str,
    kind: str,
    *,
    at: int,
    subject: str = "m1/T1",
    agent: AgentIdentity = SOUL,
    session_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> EventRow:
    return EventRow(
        event_id=event_id,
        agent=agent.agent_id,
        kind=kind,
        occurred_at=at,
        subject=subject,
        session_id=session_id,
        metadata=metadata or {},
    )


async def _all() -> list[dict[str, Any]]:
    async with get_async_db() as db, db.execute(
        "SELECT * FROM continuity_events ORDER BY occurred_at, rowid"
    ) as cur:
        return [dict(row) for row in await cur.fetchall()]


async def test_init_creates_table_index_and_epoch_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(async_db, "get_current_epoch_ms", lambda: FIRST_EPOCH_MS)
    await init_db_async()
    monkeypatch.setattr(async_db, "get_current_epoch_ms", lambda: FIRST_EPOCH_MS + 999)
    await init_db_async()

    async with get_async_db() as db, db.execute(
        "SELECT type, name FROM sqlite_master WHERE tbl_name = 'continuity_events'"
    ) as cur:
        objects = {(row["type"], row["name"]) for row in await cur.fetchall()}
    assert ("table", "continuity_events") in objects
    assert ("index", "idx_continuity_events_agent_kind_time") in objects
    stored = await get_system_setting(async_db.TRUSTED_TIMELINE_EPOCH_KEY)
    assert stored == str(FIRST_EPOCH_MS)  # 第二次 init 不改起點


async def test_same_event_id_is_kept_once() -> None:
    await init_db_async()
    row = _row("memory_saved:T23DbSoul:f1", "memory_saved", at=1, subject="f1")
    assert await db_mod.insert_event(row) is True
    assert await db_mod.insert_event(row) is False
    assert len(await _all()) == 1


@pytest.mark.parametrize(
    ("sequence", "kept"),
    [
        (["task_doing", "task_doing"], 1),  # DOING 中補產出：同一狀態不另記
        (["task_doing", "task_blocked", "task_doing"], 3),
        (["task_doing", "task_failed", "task_todo", "task_doing", "task_failed"], 5),
        (["task_doing", "task_done", "task_done"], 2),
    ],
)
async def test_task_status_rewrites_skip_but_repeated_transitions_stay(
    sequence: list[str], kept: int
) -> None:
    await init_db_async()
    for index, kind in enumerate(sequence, start=1):
        await db_mod.insert_event(_row(f"{kind}:T23DbSoul:m1/T1:{index}", kind, at=index))
    assert len(await _all()) == kept


async def test_task_dedup_is_per_task_and_per_agent() -> None:
    await init_db_async()
    await db_mod.insert_event(_row("a", "task_doing", at=1, subject="m1/T1"))
    await db_mod.insert_event(_row("b", "task_doing", at=2, subject="m1/T2"))
    await db_mod.insert_event(_row("c", "task_doing", at=3, subject="m1/T1", agent=OTHER))
    assert len(await _all()) == 3


async def test_purge_only_that_soul_and_writes_its_start(monkeypatch: pytest.MonkeyPatch) -> None:
    await init_db_async()
    for index in range(3):
        await db_mod.insert_event(_row(f"s{index}", "memory_saved", at=index, subject=f"f{index}"))
    await db_mod.insert_event(_row("o1", "memory_saved", at=9, subject="f9", agent=OTHER))

    assert await db_mod.purge_agent_events(SOUL, marker_ms=FIRST_EPOCH_MS) == 3
    assert await db_mod.count_agent_events(SOUL) == 0
    assert await db_mod.count_agent_events(OTHER) == 1
    assert await get_system_setting(db_mod.agent_epoch_key(SOUL)) == str(FIRST_EPOCH_MS)
    assert await get_system_setting(db_mod.agent_epoch_key(OTHER)) is None

    # 再重置一次：沒有事件也不出錯，起點更新
    assert await db_mod.purge_agent_events(SOUL, marker_ms=FIRST_EPOCH_MS + 5) == 0
    assert await get_system_setting(db_mod.agent_epoch_key(SOUL)) == str(FIRST_EPOCH_MS + 5)


async def test_list_is_scoped_and_parses_metadata() -> None:
    await init_db_async()
    await db_mod.insert_event(
        _row("t1", "task_done", at=5, session_id="s1", metadata={"mission_id": "m1", "n": 2})
    )
    await db_mod.insert_event(_row("o1", "task_done", at=6, agent=OTHER))

    events = await db_mod.list_agent_events(SOUL)
    assert events == [
        {
            "event_id": "t1",
            "kind": "task_done",
            "occurred_at": 5,
            "session_id": "s1",
            "subject": "m1/T1",
            "trust": "system",
            "metadata": {"mission_id": "m1", "n": 2},
        }
    ]
    assert await db_mod.count_agent_events(OTHER) == 1


async def test_only_system_trust_and_millisecond_integers() -> None:
    assert list(inspect.signature(db_mod.insert_event).parameters) == ["row"]
    assert "trust" not in {item.name for item in fields(EventRow)}
    await init_db_async()
    await db_mod.insert_event(_row("u1", "user_turn", at=FIRST_EPOCH_MS, subject="msg"))
    (row,) = await _all()
    assert row["trust"] == "system"
    assert isinstance(row["occurred_at"], int) and row["occurred_at"] == FIRST_EPOCH_MS


async def test_snapshot_reads_only_this_soul_and_leaves_out_this_turn() -> None:
    await init_db_async()
    for row in (
        _row("u1", "user_turn", at=10, subject="m-old", session_id="chat-a"),
        _row("u2", "user_turn", at=20, subject="m-other-chat", session_id="chat-b"),
        _row("u3", "user_turn", at=30, subject="m-now", session_id="chat-a"),  # 這一輪
        _row("h1", "heartbeat_started", at=40, subject="run-2"),
        _row("h2", "heartbeat_finished", at=35, subject="run-1", metadata={"end": "completed"}),
        _row("t1", "task_done", at=5, subject="m/T0"),  # 在時間窗之前
        _row("t2", "task_doing", at=50, subject="m/T1"),  # 不是完成
        _row("t3", "task_done", at=60, subject="m/T2"),
        _row("t4", "mission_completed", at=70, subject="m"),
        _row("t5", "task_done", at=65, subject="m/T3", session_id="chat-a"),
        _row("o1", "user_turn", at=99, subject="m-x", session_id="chat-a", agent=OTHER),
    ):
        await db_mod.insert_event(row)
    await async_db.set_system_setting(async_db.TRUSTED_TIMELINE_EPOCH_KEY, "3")
    await async_db.set_system_setting(db_mod.agent_epoch_key(SOUL), "7")

    snapshot = await db_mod.read_snapshot(
        SOUL, session_id="chat-a", exclude_message_id="m-now", since_ms=6, limit=3
    )

    assert snapshot.last_turn_here_ms == 10
    assert snapshot.last_human_ms == 20
    assert snapshot.last_run == ("heartbeat_finished", 35, {"end": "completed"})
    # 每段對話的完成都讀，另外標是不是這段對話的（ADR-0343 §24）
    assert [(kind, at, here) for kind, at, _subject, _meta, here in snapshot.recent] == [
        ("mission_completed", 70, False),
        ("task_done", 65, True),
        ("task_done", 60, False),
    ]
    assert snapshot.records_start_ms == 7  # 全域與這個靈魂的起點取較晚的
    # 空字串和寫入時一樣當成沒有對話：不標
    blank = await db_mod.read_snapshot(
        SOUL, session_id="", exclude_message_id=None, since_ms=6, limit=3
    )
    assert [here for *_rest, here in blank.recent] == [None, None, None]
    empty = await db_mod.read_snapshot(
        OTHER, session_id=None, exclude_message_id=None, since_ms=0, limit=3
    )
    assert (empty.last_turn_here_ms, empty.last_human_ms, empty.recent) == (None, 99, ())


async def test_snapshot_can_read_only_this_conversations_completions() -> None:
    """一般對話只讀這段對話的完成（ADR-0343 §28）：先濾再取，上限在過濾之後算.

    沒有對話編號（None 或空字串，和寫入時一樣）時照舊讀每段對話的。
    """
    await init_db_async()
    for row in (
        _row("a1", "task_done", at=10, subject="m/A1", session_id="chat-a"),
        _row("a2", "mission_completed", at=12, subject="m-a", session_id="chat-a"),
        _row("a5", "task_done", at=13, subject="m/A5", session_id="chat-a"),
        _row("a3", "task_done", at=14, subject="m/A3", session_id="chat-a"),
        _row("a4", "mission_finalized", at=16, subject="m-a2", session_id="chat-a"),
        _row("b1", "task_done", at=20, subject="m/B1", session_id="chat-b"),
        _row("b2", "task_done", at=30, subject="m/B2", session_id="chat-b"),
        _row("b3", "task_done", at=40, subject="m/B3", session_id="chat-b"),
        _row("n1", "task_done", at=50, subject="m/N1"),  # 不屬於任何對話
        _row("o1", "task_done", at=60, subject="m/O1", session_id="chat-a", agent=OTHER),
        _row("d1", "task_doing", at=70, subject="m/A6", session_id="chat-a"),  # 不是完成
    ):
        await db_mod.insert_event(row)

    async def recent(session_id: str | None) -> list[tuple[str, int, bool | None]]:
        snapshot = await db_mod.read_snapshot(
            SOUL, session_id=session_id, exclude_message_id=None, since_ms=11, limit=3,
            recent_here_only=True,
        )
        return [(kind, at, here) for kind, at, _subject, _meta, here in snapshot.recent]

    # 時間窗內這段對話有 4 筆（10 在時間窗之前）：只回最新 3 筆
    assert await recent("chat-a") == [
        ("mission_finalized", 16, True),
        ("task_done", 14, True),
        ("task_done", 13, True),
    ]
    assert await recent("chat-c") == []
    # 沒有對話編號：照舊每段對話的最新 3 筆、不標
    unscoped = [("task_done", 50, None), ("task_done", 40, None), ("task_done", 30, None)]
    assert await recent(None) == unscoped
    assert await recent("") == unscoped


async def test_snapshot_lists_the_latest_earlier_turns_in_this_conversation() -> None:
    """這段對話較早幾輪的 user_turn：舊到新、只取最近幾筆、不含這一輪、別的對話與靈魂不算."""
    await init_db_async()
    for row in (
        _row("u1", "user_turn", at=10, subject="m1", session_id="chat-a"),
        _row("u2", "user_turn", at=20, subject="m2", session_id="chat-a"),
        _row("u3", "user_turn", at=30, subject="m3", session_id="chat-a"),
        _row("u4", "user_turn", at=25, subject="m-b", session_id="chat-b"),
        _row("u5", "user_turn", at=40, subject="m-now", session_id="chat-a"),  # 這一輪
        _row("g1", "group_turn", at=35, subject="g1", session_id="chat-a"),
        _row("o1", "user_turn", at=45, subject="m-x", session_id="chat-a", agent=OTHER),
    ):
        await db_mod.insert_event(row)

    snapshot = await db_mod.read_snapshot(
        SOUL,
        session_id="chat-a",
        exclude_message_id="m-now",
        since_ms=0,
        limit=3,
        turns_here_limit=2,
    )
    assert snapshot.turns_here_ms == (20, 30)

    no_session = await db_mod.read_snapshot(
        SOUL, session_id=None, exclude_message_id=None, since_ms=0, limit=3, turns_here_limit=2
    )
    not_asked = await db_mod.read_snapshot(
        SOUL, session_id="chat-a", exclude_message_id="m-now", since_ms=0, limit=3
    )
    assert no_session.turns_here_ms == () and not_asked.turns_here_ms == ()


async def test_snapshot_finds_the_latest_long_break_in_this_conversation() -> None:
    """最近一次和前一輪隔了夠久的那一輪：不含這一輪，別的對話與靈魂不算；沒要就不查."""
    await init_db_async()
    for row in (
        _row("u1", "user_turn", at=100, subject="m1", session_id="chat-a"),
        _row("u2", "user_turn", at=1_000, subject="m2", session_id="chat-a"),  # 隔 900
        _row("u3", "user_turn", at=1_050, subject="m3", session_id="chat-a"),
        _row("u4", "user_turn", at=1_500, subject="m4", session_id="chat-a"),  # 隔 450
        _row("u5", "user_turn", at=9_000, subject="m-now", session_id="chat-a"),  # 這一輪
        _row("b1", "user_turn", at=1_200, subject="m-b", session_id="chat-b"),
        _row("o1", "user_turn", at=1_400, subject="m-x", session_id="chat-a", agent=OTHER),
    ):
        await db_mod.insert_event(row)

    async def latest(min_gap: int) -> tuple[int, int] | None:
        snapshot = await db_mod.read_snapshot(
            SOUL,
            session_id="chat-a",
            exclude_message_id="m-now",
            since_ms=0,
            limit=3,
            turns_here_limit=2,
            turns_break_ms=min_gap,
        )
        return snapshot.latest_break_here

    assert await latest(400) == (1_500, 450)  # 最近的那一次
    assert await latest(450) == (1_500, 450)  # 剛好等於也算
    assert await latest(500) == (1_000, 900)
    assert await latest(1_000) is None
    not_asked = await db_mod.read_snapshot(
        SOUL,
        session_id="chat-a",
        exclude_message_id="m-now",
        since_ms=0,
        limit=3,
        turns_here_limit=2,
    )
    assert not_asked.latest_break_here is None
