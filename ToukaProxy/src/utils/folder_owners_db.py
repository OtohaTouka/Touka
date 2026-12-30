"""``project_folder_owners``：專用空間的資料夾最後是誰的專案（ADR-0332「上一位主人」）.

專案刪掉、改用別的資料夾之後，資料夾和檔案還在：靠這張表知道原本是誰的，不給別人登記。只有這張表的
讀寫，誰能登記在 ``services/isolation/project_binding.py``。
存資料夾的名稱，不存登記時的寫法：管理員改了工作區根目錄，照樣認得。不在專用空間第一層的不記。
另開一張表，舊版不會動到；剛還原的舊備份還沒有它，讀的時候當成沒有記錄。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Final

from src.services.isolation import profiles
from src.services.isolation.project_space import structural_scope
from src.services.resource_manager import resource_manager

from . import project_folders_db

if TYPE_CHECKING:
    import aiosqlite

logger = logging.getLogger(__name__)

# ``owner`` 空的是沒有主人：只有管理員能登記
_CREATE: Final = (
    "CREATE TABLE IF NOT EXISTS project_folder_owners (name TEXT PRIMARY KEY, owner TEXT NOT NULL)"
)
_HAS_TABLE: Final = (
    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'project_folder_owners'"
)


async def _folder_name(root: str | None) -> str | None:
    """登記的位置是專用空間的哪一個資料夾；不是就回 None（同 ``project_binding.project_scope``）."""
    anchor = profiles.configured_projects_root()
    if not root or anchor is None:
        return None
    return structural_scope(Path(await resource_manager.translate_path(root)), anchor).name


async def note(db: aiosqlite.Connection, project_id: str) -> None:
    """記下這個專案在專用空間裡的資料夾是它主人的；登記之後、放開之前，同一個交易裡叫."""
    place = await project_folders_db.read_place(db, project_id)
    if place is None:
        return
    await db.execute(_CREATE)
    for root in (place["root_path"], place["touka_root"]):  # 改到電腦上的，原本那個還算它的
        if name := await _folder_name(root):
            await db.execute(
                "INSERT OR REPLACE INTO project_folder_owners (name, owner) "
                "SELECT ?, COALESCE(owner_user_id, '') FROM projects WHERE id = ?",
                (name, project_id),
            )


async def note_registered(db: aiosqlite.Connection) -> None:
    """啟動時把登記著的都記一次（更新前、舊版時登記的也算）；記不了的只記 log，不擋啟動."""
    cursor = await db.execute("SELECT id FROM projects ORDER BY rowid")
    for row in await cursor.fetchall():
        try:
            await note(db, row["id"])
        except Exception:
            logger.exception("The last owner of project %s's folder was not noted", row["id"])
    await db.commit()


async def forget_person(db: aiosqlite.Connection, user_id: str) -> None:
    """帳號刪掉了：不留他的編號，那些資料夾當成沒有主人；呼叫端負責 commit."""
    await db.execute(_CREATE)
    await db.execute("UPDATE project_folder_owners SET owner = '' WHERE owner = ?", (user_id,))


async def last_owners(db: aiosqlite.Connection, name: str) -> set[str]:
    """這個資料夾上一位主人；這個名稱沒有記錄時，是只差大小寫的那幾個的主人."""
    if await (await db.execute(_HAS_TABLE)).fetchone() is None:
        return set()
    cursor = await db.execute("SELECT name, owner FROM project_folder_owners")
    known = {row["name"]: row["owner"] for row in await cursor.fetchall()}
    if name in known:
        return {known[name]}
    return {owner for one, owner in known.items() if one.casefold() == name.casefold()}
