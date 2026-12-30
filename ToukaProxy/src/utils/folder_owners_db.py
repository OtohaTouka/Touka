"""``project_folder_owners``：專用空間的資料夾最後是誰的專案（ADR-0332「上一位主人」）.

專案刪掉、改用別的資料夾之後，資料夾和檔案還在：靠這張表知道原本是誰的，不給別人登記。只有這張表的
讀寫，誰能登記在 ``services/isolation/project_binding.py``。
存登記時的寫法，不在這裡解析；是不是同一個資料夾，和登記一樣由那邊比。另開一張表，舊版不會動到；
剛還原的舊備份還沒有它，讀的時候當成沒有記錄。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from src.services.isolation.executor_session import PROJECT_ROOT_NAME

from . import project_folders_db

if TYPE_CHECKING:
    import aiosqlite

# ``seq`` 越大越新：同一個資料夾有幾種寫法時看最後一列；``owner`` 空的是沒有主人
_CREATE: Final = (
    "CREATE TABLE IF NOT EXISTS project_folder_owners "
    "(seq INTEGER PRIMARY KEY, root TEXT NOT NULL UNIQUE, owner TEXT NOT NULL)"
)
_HAS_TABLE: Final = (
    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'project_folder_owners'"
)


async def note(db: aiosqlite.Connection, project_id: str) -> None:
    """記下這個專案在專用空間裡的資料夾是它主人的；登記之後、放開之前，同一個交易裡叫."""
    place = await project_folders_db.read_place(db, project_id)
    if place is None:
        return
    await db.execute(_CREATE)
    for root in (place["root_path"], place["touka_root"]):  # 改到電腦上的，原本那個還算它的
        if root and PROJECT_ROOT_NAME in root.casefold():
            await db.execute(
                "INSERT OR REPLACE INTO project_folder_owners (root, owner) "
                "SELECT ?, COALESCE(owner_user_id, '') FROM projects WHERE id = ?",
                (root, project_id),
            )


async def forget_person(db: aiosqlite.Connection, user_id: str) -> None:
    """帳號刪掉了：不留他的編號，那些資料夾當成沒有主人；呼叫端負責 commit."""
    await db.execute(_CREATE)
    await db.execute("UPDATE project_folder_owners SET owner = '' WHERE owner = ?", (user_id,))


async def all_rows(db: aiosqlite.Connection) -> list[tuple[str, str | None]]:
    """全部的（主人, 登記的寫法），舊的在前."""
    if await (await db.execute(_HAS_TABLE)).fetchone() is None:
        return []
    cursor = await db.execute("SELECT owner, root FROM project_folder_owners ORDER BY seq")
    return [(row["owner"], row["root"]) for row in await cursor.fetchall()]
