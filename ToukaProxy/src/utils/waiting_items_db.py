"""「等你回來」清單的存取（ADR-0374）：你離開之後被擋下的動作，一個一列.

- 只有存在、而且有主人的對話寫得進去：對話刪掉之後晚到的寫入、心跳自己建的家都不會留下列。
- 刪對話的觸發器一起刪；每段對話最多 200 列、每列最久 30 天；還原失效時整張表換成自己建的空表。
- 過期的在啟動、寫入、讀取時順手刪，不加排程；讀取自己也帶時間條件，所以刪不掉也不會顯示。

``created_at`` 是毫秒。交易由呼叫端開始與提交；這裡的 SQL 全部是字面量（禁令 24）。對外一律經
``SessionService``。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Final

import aiosqlite
from pydantic import ValidationError

from src.models.waiting_list import WaitingItem
from src.utils.time_utils import get_current_epoch_ms

if TYPE_CHECKING:
    from src.models.waiting_list import WaitingReason

logger = logging.getLogger(__name__)

MAX_WAITING_ITEMS: Final = 200  # 每段對話
WAITING_ITEM_KEEP_MS: Final = 30 * 24 * 3600 * 1000
# 記錄與清理不值得等：拒絕要先回給模型，清單要先回給畫面（平常等 ``DATABASE_WAIT_SECONDS``）
SHORT_WAIT: Final = "PRAGMA busy_timeout = 1000"

_CREATE_TABLE = (
    "CREATE TABLE IF NOT EXISTS waiting_items ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, "
    "tool TEXT NOT NULL, preview TEXT NOT NULL, reason_code TEXT NOT NULL, "
    "created_at INTEGER NOT NULL)"
)
# 登記在 sent_messages_db.KNOWN_TRIGGERS，還原失效時由 forget_all 重建
_CREATE_TRIGGER = (
    "CREATE TRIGGER IF NOT EXISTS waiting_items_follow_session "
    "AFTER DELETE ON user_sessions BEGIN "
    "DELETE FROM waiting_items WHERE session_id = OLD.id; END"
)
DROP_TRIGGER: Final = "DROP TRIGGER IF EXISTS waiting_items_follow_session"
_ADD = (
    "INSERT INTO waiting_items (session_id, tool, preview, reason_code, created_at) "
    "SELECT s.id, ?, ?, ?, ? FROM user_sessions AS s "
    "WHERE s.id = ? AND s.owner_user_id IS NOT NULL"
)
_TRIM = (
    "DELETE FROM waiting_items WHERE session_id = ? AND id NOT IN ("
    "SELECT id FROM waiting_items WHERE session_id = ? ORDER BY id DESC LIMIT ?)"
)
_ANY_EXPIRED = "SELECT 1 FROM waiting_items WHERE created_at <= ? LIMIT 1"
_EXPIRE = "DELETE FROM waiting_items WHERE created_at <= ?"
_LIST = (
    "SELECT w.id, w.tool, w.preview, w.reason_code, w.created_at "
    "FROM waiting_items AS w JOIN user_sessions AS s ON s.id = w.session_id "
    "WHERE s.id = ? AND s.owner_user_id = ? AND w.created_at > ? ORDER BY w.id DESC"
)
# 編號只增不重用（還原重建整張表才從頭算）：看完之後才進來的編號更大，不會沒看到就被清掉。
# 主人條件在同一句，中途換主人也刪不到
_CLEAR = (
    "DELETE FROM waiting_items WHERE session_id = ? AND id <= ? AND EXISTS ("
    "SELECT 1 FROM user_sessions WHERE id = ? AND owner_user_id = ?)"
)


def _oldest_kept() -> int:
    return get_current_epoch_ms() - WAITING_ITEM_KEEP_MS


async def create_table(db: aiosqlite.Connection) -> None:
    """每次啟動建表；``user_sessions`` 在才建觸發器（舊備份可能缺這張表，留給正常啟動建）."""
    await db.execute(_CREATE_TABLE)
    cursor = await db.execute("PRAGMA table_info(user_sessions)")
    if await cursor.fetchone() is not None:
        await db.execute(_CREATE_TRIGGER)


async def drop_expired(db: aiosqlite.Connection) -> None:
    """啟動與讀取時順手刪掉滿 30 天的（所有對話）；做不到只寫一行 log，不擋啟動、不擋讀取.

    先看有沒有：刪除就算一列都沒有也要拿寫入鎖，會和正在存的對話互相等。
    """
    oldest = _oldest_kept()
    try:
        await db.execute(SHORT_WAIT)
        async with db.execute(_ANY_EXPIRED, (oldest,)) as cursor:
            if await cursor.fetchone() is None:
                return
        await db.execute(_EXPIRE, (oldest,))
        await db.commit()
    except aiosqlite.Error as exc:
        logger.warning("Expired entries of the waiting list were not removed (%s)", exc)


async def add_item(
    db: aiosqlite.Connection, session_id: str, tool: str, preview: str, reason_code: WaitingReason
) -> None:
    """記一列，再刪掉這段對話超過上限的與所有過期的；資料庫忙就放棄，不久等."""
    await db.execute(SHORT_WAIT)
    await db.execute(_ADD, (tool, preview, reason_code, get_current_epoch_ms(), session_id))
    await db.execute(_TRIM, (session_id, session_id, MAX_WAITING_ITEMS))
    await db.execute(_EXPIRE, (_oldest_kept(),))


async def list_items(
    db: aiosqlite.Connection, session_id: str, owner_user_id: str
) -> list[WaitingItem]:
    """這個人自己的這段對話還沒過期的列，新的在前；不是他的對話是空的.

    原因碼不認得的那一列略過：之後的版本加了新的碼、映像又退回來時，其他列照樣看得到。
    """
    cursor = await db.execute(_LIST, (session_id, owner_user_id, _oldest_kept()))
    items: list[WaitingItem] = []
    for row in await cursor.fetchall():
        try:
            items.append(WaitingItem.model_validate(dict(row)))
        except ValidationError:
            logger.warning("The waiting list has an entry this version does not know")
    return items


async def clear_items(
    db: aiosqlite.Connection, session_id: str, owner_user_id: str, through_id: int
) -> int:
    """刪掉主人看過的，回刪了幾列；資料庫忙就放棄，不久等."""
    await db.execute(SHORT_WAIT)
    cursor = await db.execute(_CLEAR, (session_id, through_id, session_id, owner_user_id))
    return cursor.rowcount


async def forget_all(db: aiosqlite.Connection) -> None:
    """還原失效：備份帶回來的清單不信，整張表與觸發器換成自己建的（觸發器不會跟著表刪）."""
    await db.execute(DROP_TRIGGER)
    await db.execute("DROP TABLE IF EXISTS waiting_items")
    await create_table(db)
