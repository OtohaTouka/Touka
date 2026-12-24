"""``project_local_folders``：專案放在使用者電腦上的哪幾個資料夾（ADR-0378）.

只有這張表的讀寫；怎麼解讀在 ``services/project_place.py``，怎麼改在 ``project_workspaces.py``。
一個專案一列。``folders`` 是 JSON（名稱與路徑指紋，不存完整路徑），``touka_root`` 是改到電腦上之前在
Touka 裡的位置。另開一張表，舊版不會動到；還原進來的舊備份還沒有它，讀和刪都當成沒有。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final

from .time_utils import get_current_epoch_ms

if TYPE_CHECKING:
    import aiosqlite

    from src.models.project_local_folders import ProjectFolders

CREATE_TABLE: Final = (
    "CREATE TABLE IF NOT EXISTS project_local_folders ("
    "project_id TEXT PRIMARY KEY, person TEXT NOT NULL, folders TEXT NOT NULL, main TEXT, "
    "touka_root TEXT, updated_at INTEGER NOT NULL)"
)
_HAS_TABLE = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'project_local_folders'"
_PLACE = (
    "SELECT p.name, p.root_path, f.project_id AS listed, f.person, f.folders, f.main, f.touka_root "
    "FROM projects AS p LEFT JOIN project_local_folders AS f ON f.project_id = p.id WHERE p.id = ?"
)
_PLACE_BEFORE = (
    "SELECT name, root_path, NULL AS listed, NULL AS touka_root FROM projects WHERE id = ?"
)
# 專案已經不在的列不算（舊版刪的專案會留下，重開時清）
_LISTED = (
    "SELECT f.project_id, f.project_id AS listed, f.person, f.folders, f.main, f.touka_root, "
    "p.name, p.root_path "
    "FROM project_local_folders AS f JOIN projects AS p ON p.id = f.project_id"
)
# 對話的內容和這幾欄在同一列、排在前面：不走這個索引，每問一次都要讀完整段對話
CREATE_PLACE_INDEX: Final = (
    "CREATE INDEX IF NOT EXISTS idx_user_sessions_place "
    "ON user_sessions (id, project_id, owner_user_id)"
)
OF_CONVERSATION: Final = (
    "SELECT s.owner_user_id AS talker, s.project_id, p.owner_user_id AS project_owner, "
    "p.root_path, f.project_id AS listed, f.person, f.folders, f.main "
    "FROM user_sessions AS s INDEXED BY idx_user_sessions_place "
    "JOIN projects AS p ON p.id = s.project_id "
    "JOIN project_local_folders AS f ON f.project_id = p.id WHERE s.id = ?"
)
_WRITE = (
    "INSERT OR REPLACE INTO project_local_folders "
    "(project_id, person, folders, main, touka_root, updated_at) VALUES (?, ?, ?, ?, ?, ?)"
)
_FORGET = "DELETE FROM project_local_folders WHERE project_id = ?"
_FORGET_LEFTOVERS = (
    "DELETE FROM project_local_folders WHERE project_id NOT IN (SELECT id FROM projects)"
)


async def prepare(db: aiosqlite.Connection) -> None:
    """啟動時建表，順便清掉專案已經不在的列（舊版刪專案、刪帳號時不會刪它）."""
    await db.execute(CREATE_TABLE)
    await db.execute(_FORGET_LEFTOVERS)


async def _has_table(db: aiosqlite.Connection) -> bool:
    cursor = await db.execute(_HAS_TABLE)
    return await cursor.fetchone() is not None


def on_computer(root_path: str | None, *, listed: bool) -> bool:
    """真的專案：沒有 Touka 裡的位置，或選過電腦上的資料夾."""
    return listed or not (root_path or "").strip()


async def read_place(db: aiosqlite.Connection, project_id: str) -> aiosqlite.Row | None:
    """專案的名稱、根目錄和清單那一列（``listed`` 是 NULL＝沒有選過）；沒有這個專案回 None."""
    cursor = await db.execute(_PLACE if await _has_table(db) else _PLACE_BEFORE, (project_id,))
    return await cursor.fetchone()


async def listed_rows(db: aiosqlite.Connection) -> list[aiosqlite.Row]:
    """選過電腦上的資料夾的全部專案."""
    if not await _has_table(db):
        return []
    return list(await (await db.execute(_LISTED)).fetchall())


async def write(
    db: aiosqlite.Connection, project_id: str, listing: ProjectFolders, touka_root: str
) -> None:
    """換成這份清單；呼叫端負責 commit."""
    folders = json.dumps([one.model_dump() for one in listing.folders], ensure_ascii=False)
    values = (project_id, listing.person, folders, listing.main, touka_root)
    await db.execute(CREATE_TABLE)
    await db.execute(_WRITE, (*values, get_current_epoch_ms()))


async def forget(db: aiosqlite.Connection, project_id: str) -> None:
    """專案刪了、改回 Touka 裡：那一列一起刪；呼叫端負責 commit."""
    if await _has_table(db):
        await db.execute(_FORGET, (project_id,))
