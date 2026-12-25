"""讀到一半被取消的工作（例如按停止的那一輪）留在記憶體裡時，資料庫也要馬上放開，別人才存得進去.

串流紀錄會把結束的那一輪留十分鐘，它的例外抓著還沒讀完的查詢；sqlite 等查詢不見才真的關閉。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import aiosqlite
import pytest
from src.services import feedback_store
from src.utils import async_db

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine
    from contextlib import AbstractAsyncContextManager
    from pathlib import Path

    Opener = Callable[[], AbstractAsyncContextManager[aiosqlite.Connection]]

DATABASES = [
    pytest.param((async_db, "get_db_path", "get_async_db"), id="conversations"),
    pytest.param((feedback_store, "get_feedback_db_path", "_get_db"), id="feedback"),
]


@pytest.fixture(params=DATABASES)
async def database(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Opener, Path]:
    """自己的資料庫檔，一張有三列的表；鎖住了也不連累別的測試."""
    module, path_name, opener_name = request.param
    path = tmp_path / "probe.db"
    monkeypatch.setattr(module, path_name, lambda: path)
    opener: Opener = getattr(module, opener_name)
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
