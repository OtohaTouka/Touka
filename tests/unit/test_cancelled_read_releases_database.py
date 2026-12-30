"""讀到一半被取消的工作（例如按停止的那一輪）留在記憶體裡時，資料庫也要馬上放開，別人才存得進去.

結束的那一輪先在串流紀錄裡留十分鐘，之後還互相指著，要等 Python 回收；它的例外抓著還沒讀完的查詢，
sqlite 等查詢不見才真的關閉。使用者登入用的 MCP 授權資料庫，多數讀取也先拿寫入鎖，WAL 一樣會
鎖住；另一個（workload）只有先讀再寫的動作會。
"""

from __future__ import annotations

import asyncio
from functools import partial
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import aiosqlite
import pytest
from src.protocols.mcp.oauth.store import OAuthSqliteStore
from src.protocols.mcp.oauth.workload.store import WorkloadOAuthStore
from src.services import feedback_store
from src.utils import async_db

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine
    from contextlib import AbstractAsyncContextManager
    from pathlib import Path

    Opener = Callable[[], AbstractAsyncContextManager[aiosqlite.Connection]]

DATABASES = ["conversations", "feedback", "mcp_oauth", "mcp_workload"]


@pytest.fixture(params=DATABASES)
async def database(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Opener, Path]:
    """自己的資料庫檔，一張有三列的表；鎖住了也不連累別的測試."""
    path = tmp_path / "probe.db"
    monkeypatch.setattr(async_db, "get_db_path", lambda: path)
    monkeypatch.setattr(feedback_store, "get_feedback_db_path", lambda: path)
    store = SimpleNamespace(_db_path=path)
    openers: dict[str, Opener] = {
        "conversations": async_db.get_async_db,
        "feedback": feedback_store._get_db,
        "mcp_oauth": partial(OAuthSqliteStore._connection, store),
        "mcp_workload": partial(WorkloadOAuthStore._connection, store),
    }
    opener = openers[request.param]
    async with opener() as db:
        await db.execute("CREATE TABLE lock_probe (n INTEGER)")
        await db.executemany("INSERT INTO lock_probe VALUES (?)", [(1,), (2,), (3,)])
        await db.commit()
    return opener, path


async def _write_elsewhere(path: Path) -> list[int]:
    """另一條連線馬上寫一筆；鎖住就丟 ``OperationalError``。回現在有哪些列."""
    async with aiosqlite.connect(str(path), timeout=0.2) as db:
        await db.execute("INSERT INTO lock_probe VALUES (9)")
        await db.commit()
        cursor = await db.execute("SELECT n FROM lock_probe ORDER BY n")
        return [row[0] for row in await cursor.fetchall()]


async def _cancel_and_keep(
    work: Callable[[asyncio.Event], Coroutine[Any, Any, None]],
) -> asyncio.Task[None]:
    """做到一半取消，和串流紀錄一樣留著那個工作，也沒有人去取它的結果."""
    reading = asyncio.Event()
    task = asyncio.create_task(work(reading))
    await reading.wait()
    task.cancel()
    await asyncio.wait({task})
    assert task.cancelled()
    return task


async def test_a_cancelled_reader_does_not_keep_the_database_locked(
    database: tuple[Opener, Path],
) -> None:
    opener, path = database

    async def turn(reading: asyncio.Event) -> None:
        async with opener() as db:
            cursor = await db.execute("SELECT n FROM lock_probe")
            assert await cursor.fetchone() is not None
            reading.set()
            await asyncio.Event().wait()

    kept = await _cancel_and_keep(turn)

    assert await _write_elsewhere(path) == [1, 2, 3, 9]
    assert kept.cancelled()


async def test_a_cancelled_writer_leaves_nothing_behind(database: tuple[Opener, Path]) -> None:
    opener, path = database

    async def turn(reading: asyncio.Event) -> None:
        async with opener() as db:
            await db.execute("BEGIN IMMEDIATE")
            await db.execute("INSERT INTO lock_probe VALUES (5)")
            cursor = await db.execute("SELECT n FROM lock_probe")
            assert await cursor.fetchone() is not None
            reading.set()
            await asyncio.Event().wait()

    kept = await _cancel_and_keep(turn)

    assert await _write_elsewhere(path) == [1, 2, 3, 9]  # 沒提交的那一筆退回了
    assert kept.cancelled()


async def test_conversations_wait_long_enough_for_someone_elses_big_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """20 MB 的對話在 Docker 掛進來的資料夾上存一次約 10 秒；預設的 5 秒會讓別段對話存不進去."""
    monkeypatch.setattr(async_db, "get_db_path", lambda: tmp_path / "probe.db")
    for opened in (async_db.get_async_db, async_db.guarded_db):
        async with opened() as db:
            cursor = await db.execute("PRAGMA busy_timeout")
            assert tuple(await cursor.fetchone() or ()) == (30_000,)


async def test_closing_twice_is_harmless(tmp_path: Path) -> None:
    db = async_db.ReleasingConnection(tmp_path / "probe.db")
    cursor = db.execute("SELECT 1 UNION SELECT 2")
    assert cursor.fetchone() == (1,)
    db.close()
    db.close()


async def test_a_reader_that_only_failed_also_lets_go(database: tuple[Opener, Path]) -> None:
    opener, path = database

    async def turn() -> None:
        async with opener() as db:
            cursor = await db.execute("SELECT n FROM lock_probe")
            assert await cursor.fetchone() is not None
            raise LookupError

    kept = asyncio.create_task(turn())
    await asyncio.wait({kept})

    assert await _write_elsewhere(path) == [1, 2, 3, 9]
    assert isinstance(kept.exception(), LookupError)
