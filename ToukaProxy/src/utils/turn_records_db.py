"""完整紀錄的存取（ADR-0382）：一則回覆用過的工具、想過的、子代理交回的，截短之前的全文.

- 一筆一列，``body`` 是壓縮過的 JSON（內容見 ``turn_record_body``）。``run_id`` 是派出子代理的
  那一步的編號，主代理自己的是 NULL。``id`` 越大越晚，順序照它。
- 不掛觸發器：還原只放行認得的觸發器，舊版還原新備份會整個失敗。所以每條刪對話的路徑都要自己
  呼叫 ``forget_session``／``forget_agent``。
- ``removed_at_ms``（他刪掉那一則的時間）先建好欄位，還沒有人寫。
- 欄位順序：``body`` 放最後，查其他欄位才不用讀過整筆內容。以後加欄位用 ``ALTER TABLE ADD COLUMN``。

交易由呼叫端開始與提交；SQL 全部是字面量（禁令 24）。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Final, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Sequence

    import aiosqlite

logger = logging.getLogger(__name__)

_COLUMNS: Final = (
    "id", "session_id", "node_id", "kind", "run_id", "call_id", "name",
    "created_at_ms", "removed_at_ms", "size", "body",
)  # fmt: skip
_CREATE_TABLE = (
    "CREATE TABLE IF NOT EXISTS turn_records ("
    "id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, node_id TEXT NOT NULL, "
    "kind TEXT NOT NULL, run_id TEXT, call_id TEXT, name TEXT, "
    "created_at_ms INTEGER NOT NULL, removed_at_ms INTEGER, "
    "size INTEGER NOT NULL, body BLOB NOT NULL)"
)
_CREATE_NODE_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_turn_records_node ON turn_records (session_id, node_id)"
)
# 對話不在（已經刪掉、還沒建立）就不寫
_ADD = (
    "INSERT INTO turn_records (session_id, node_id, kind, run_id, call_id, name, "
    "created_at_ms, size, body) SELECT ?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9 "
    "WHERE EXISTS (SELECT 1 FROM user_sessions WHERE id = ?1)"
)
_FORGET_SESSION = "DELETE FROM turn_records WHERE session_id = ?"
_FORGET_AGENT = (
    "DELETE FROM turn_records WHERE session_id IN "
    "(SELECT id FROM user_sessions WHERE agent_id IN (?, ?))"
)


class TurnRecord(NamedTuple):
    """要寫的一筆（欄位順序同 ``_ADD``）；``body`` 已經遮過、壓縮過."""

    session_id: str
    node_id: str
    kind: str
    run_id: str | None
    call_id: str | None
    name: str | None
    created_at_ms: int
    size: int
    body: bytes


async def create_table(db: aiosqlite.Connection) -> None:
    """每次啟動與還原之後：建表；同名但缺欄位的表改名留著，另建空的，不讓啟動或還原失敗."""
    cursor = await db.execute("PRAGMA table_info(turn_records)")
    columns = {row[1] for row in await cursor.fetchall()}
    if columns and not columns.issuperset(_COLUMNS):  # 多出來的欄位（更新的版本加的）照用
        logger.warning("The turn_records table lacks columns; it is kept under another name")
        await db.execute("DROP INDEX IF EXISTS idx_turn_records_node")
        await db.execute("DROP TABLE IF EXISTS turn_records_unknown")
        await db.execute("ALTER TABLE turn_records RENAME TO turn_records_unknown")
    await db.execute(_CREATE_TABLE)
    await db.execute(_CREATE_NODE_INDEX)


async def add(db: aiosqlite.Connection, records: Sequence[TurnRecord]) -> bool:
    """寫一批，回有沒有寫；對話不在就不寫，不丟例外，怎麼處理由呼叫端決定."""
    return (await db.executemany(_ADD, records)).rowcount > 0


async def forget_session(db: aiosqlite.Connection, session_id: str) -> None:
    """刪一段對話時一起刪（同一個交易）."""
    await db.execute(_FORGET_SESSION, (session_id,))


async def forget_agent(db: aiosqlite.Connection, agent: str, alias: str) -> None:
    """重置靈魂：它的對話刪掉之前先刪這些對話的紀錄（同一個交易）."""
    await db.execute(_FORGET_AGENT, (agent, alias))
