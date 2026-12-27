"""靈魂的形象來源表（``ui_sessions.db`` 的 ``avatar_sources``）的讀寫（ADR-0351）.

一個靈魂（正式 ID）、一位人類一列，記那位人類選的專案。表在 ``async_db.init_db_async`` 建；
這裡只經 ``get_async_db()`` 讀寫，不直接用 sqlite3。

- 只認範圍版本 1 的列；同名重建、還原備份時 ``async_db`` 的失效函式把它改成 0（和前情、
  換家紀錄同一套，ADR-0276、0305、0306），失效的列當成沒設，重新設定時改回 1。
- 重置靈魂（家紀錄的清除）、刪靈魂（解除綁定）、刪專案與刪使用者的專案時刪列，也在 ``async_db``。
- 設定時在同一個交易裡再確認專案還是那位人類的（檢查完到寫入之間被刪或換主人就不寫）；
  刪帳號時那位人類設的列全部刪（``clear_projects_owned_by``）。
- 讀寫失敗直接丟例外，由呼叫端決定怎麼處理。時間一律 epoch 毫秒。
"""

from __future__ import annotations

from dataclasses import dataclass

from src.utils import async_db
from src.utils.async_db import get_async_db

_UPSERT = (
    "INSERT INTO avatar_sources (agent_id, owner_user_id, project_id, scope_version, updated_at) "
    "VALUES (?, ?, ?, 1, ?) ON CONFLICT(agent_id, owner_user_id) DO UPDATE SET "
    "project_id = excluded.project_id, scope_version = 1, updated_at = excluded.updated_at"
)
_GET = (
    "SELECT project_id, updated_at FROM avatar_sources "
    "WHERE agent_id = ? AND owner_user_id = ? AND scope_version = 1"
)
_SHOWING = (
    "SELECT agent_id FROM avatar_sources "
    "WHERE project_id = ? AND owner_user_id = ? AND scope_version = 1 ORDER BY agent_id"
)
_OWNS_PROJECT = "SELECT 1 FROM projects WHERE id = ? AND owner_user_id = ?"
_HAS_TABLE = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'avatar_sources'"
_LIST_PERSON = (
    "SELECT agent_id, project_id, scope_version, updated_at FROM avatar_sources "
    "WHERE owner_user_id = ? ORDER BY agent_id"
)
# 清掉時連失效的列一起刪（不留孤兒）；回報的「原本有沒有」只看有效的
_DELETE = "DELETE FROM avatar_sources WHERE agent_id = ? AND owner_user_id = ?"


@dataclass(frozen=True)
class AvatarSource:
    """一列形象來源."""

    agent_id: str
    owner_user_id: str
    project_id: str
    updated_at: int


async def set_source(
    agent_id: str, owner_user_id: str, project_id: str, now: int
) -> AvatarSource | None:
    """設定（或換掉）這位人類給這個靈魂選的專案；專案已經不是這位人類的就不寫、回 None."""
    async with get_async_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(_OWNS_PROJECT, (project_id, owner_user_id)) as cursor:
            owned = await cursor.fetchone() is not None
        if not owned:
            await db.rollback()
            return None
        await db.execute(_UPSERT, (agent_id, owner_user_id, project_id, now))
        await db.commit()
    return AvatarSource(agent_id, owner_user_id, project_id, now)


async def get_source(agent_id: str, owner_user_id: str) -> AvatarSource | None:
    """這位人類給這個靈魂設的形象來源；沒設或已失效回 None."""
    async with get_async_db() as db, db.execute(_GET, (agent_id, owner_user_id)) as cursor:
        row = await cursor.fetchone()
    if row is None:
        return None
    return AvatarSource(agent_id, owner_user_id, row["project_id"], int(row["updated_at"]))


async def souls_showing(project_id: str, owner_user_id: str) -> list[str]:
    """這位人類把這個專案設成哪些靈魂的形象來源（有效的）."""
    async with (
        get_async_db() as db,
        db.execute(_SHOWING, (project_id, owner_user_id)) as cursor,
    ):
        return [row["agent_id"] for row in await cursor.fetchall()]


async def clear_source(agent_id: str, owner_user_id: str) -> bool:
    """清掉這位人類給這個靈魂設的形象來源；回原本有沒有（有效的）."""
    async with get_async_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(_GET, (agent_id, owner_user_id)) as cursor:
            existed = await cursor.fetchone() is not None
        await db.execute(_DELETE, (agent_id, owner_user_id))
        await db.commit()
    return existed


async def list_person_sources(owner_user_id: str) -> list[dict[str, object]]:
    """這位人類設過的全部列（含失效的、給不是自己擁有的靈魂設的；個資匯出用）.

    只讀：資料庫還沒建立或沒有這張表時回空清單，不建檔。
    """
    if not async_db.get_db_path().exists():  # 照模組取，測試換資料庫位置時一起換
        return []
    async with get_async_db() as db:
        async with db.execute(_HAS_TABLE) as cursor:
            if await cursor.fetchone() is None:
                return []
        async with db.execute(_LIST_PERSON, (owner_user_id,)) as cursor:
            return [dict(row) for row in await cursor.fetchall()]
