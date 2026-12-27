"""空白的對話資料庫（``tmp_path``）：表都建好、沒有資料.

Auto 審查員原本判放行之後，會查這一輪的專案有沒有「給審查員的規則」（ADR-0340 E3，
``session_project_id_strict``）；資料庫讀不到就轉人。沙盒預設的資料庫要等別的測試先建表，單獨跑
一個檔時還沒有表；隔離替身會把「沒有表」當成沒有專案（ADR-0378），要照產品的讀法測的用這個 fixture，
不靠測試的先後順序。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest_asyncio
from src.utils import async_db

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


@pytest_asyncio.fixture
async def empty_session_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "sessions.db"
    monkeypatch.setattr(async_db, "get_db_path", lambda: path)
    await async_db.init_db_async()
    return path
