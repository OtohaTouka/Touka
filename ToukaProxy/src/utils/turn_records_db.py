"""完整紀錄的存取（ADR-0382）：一則回覆用過的工具、想過的、子代理交回的，截短之前的全文.

- 一筆一列，``body`` 是壓縮過的 JSON（內容見 ``turn_record_body``）。``run_id`` 是派出子代理的
  那一步的編號，主代理自己的是 NULL。``id`` 越大越晚，順序照它。
- 不掛觸發器：還原只放行認得的觸發器，舊版還原新備份會整個失敗。所以每條刪對話的路徑都要自己
  呼叫 ``forget_session``／``forget_agent``。
- ``kind='removed'`` 是移除標記、沒有內容：``removed_at_ms`` 是他在網頁刪掉那一則的時間，只決定
  什麼時候刪（``turn_record_cleanup``）。另放一列：改原本那幾列，SQLite 會把整筆內容重寫一次，存對話
  的交易就會佔住資料庫好幾秒。讀的人略過它：先在現在的對話或舊對話庫找到那一則，找不到就當沒有。
- 欄位順序：``body`` 放最後，查其他欄位才不用讀過整筆內容。以後加欄位用 ``ALTER TABLE ADD COLUMN``。

交易由呼叫端開始與提交；SQL 全部是字面量（禁令 24）。
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any, Final, NamedTuple

from src.utils.time_utils import get_current_epoch_ms

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Sequence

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
_CREATE_REMOVED_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_turn_records_removed ON turn_records (removed_at_ms) "
    "WHERE removed_at_ms IS NOT NULL"
)
# 對話不在（已經刪掉、還沒建立）就不寫；同一則重新產生、附的檔和上一次一樣時不再存一份
_ADD = (
    "INSERT INTO turn_records (session_id, node_id, kind, run_id, call_id, name, "
    "created_at_ms, size, body) SELECT ?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9 "
    "WHERE EXISTS (SELECT 1 FROM user_sessions WHERE id = ?1) "
    "AND NOT (?3 = 'file' AND ?9 IS (SELECT body FROM turn_records "
    "WHERE session_id = ?1 AND node_id = ?2 AND kind = 'file' ORDER BY id DESC LIMIT 1))"
)
_HAS_SESSION = "SELECT 1 FROM user_sessions WHERE id = ?"
_TREE = "SELECT messages FROM user_sessions WHERE id = ?"
_MARK = (
    "INSERT INTO turn_records (session_id, node_id, kind, created_at_ms, removed_at_ms, "
    "size, body) VALUES (?1, ?2, 'removed', ?3, ?3, 0, x'')"
)
_UNMARK = "DELETE FROM turn_records WHERE session_id = ? AND node_id = ? AND kind = 'removed'"
_FORGET_SESSION = "DELETE FROM turn_records WHERE session_id = ?"
_FORGET_AGENT = (
    "DELETE FROM turn_records WHERE session_id IN "
    "(SELECT id FROM user_sessions WHERE agent_id IN (?, ?))"
)
# 先從索引找出不在的對話：直接寫 NOT IN 會把每一筆的內容讀過一遍，每次啟動都占住寫入鎖好幾秒
_FORGET_STRAYS = (
    "DELETE FROM turn_records WHERE session_id IN (SELECT session_id FROM turn_records "
    "WHERE session_id NOT IN (SELECT id FROM user_sessions))"
)
# 不加 DISTINCT：加了 SQLite 會改成整張掃（50 萬列要 2.7 秒）
_REMOVED_BEFORE = "SELECT session_id, node_id FROM turn_records WHERE removed_at_ms <= ?"
_FORGET_REMOVED = (
    "DELETE FROM turn_records WHERE session_id = ?1 AND node_id = ?2 AND EXISTS (SELECT 1 "
    "FROM turn_records WHERE session_id = ?1 AND node_id = ?2 AND removed_at_ms <= ?3)"
)

# 一則最多 200 MB：加到 64 MB 以後的只給種類與名稱，內容是空的
_OF_MESSAGE = (
    "SELECT kind, run_id, call_id, name, size, CASE WHEN SUM(ABS(size)) OVER (ORDER BY id) "
    "<= 64000000 THEN body ELSE x'' END AS body FROM turn_records "
    "WHERE session_id = ? AND node_id = ? AND kind != 'removed' ORDER BY id"
)
# 找字用，由新到舊；``wanted``（要不要找）與 ``holds``（有沒有）由呼叫端先登記在連線上，要找的才
# 解開。查對話的工具自己的結果不找：那是以前的查詢結果，不是原文。附上的檔只認最後一次給的，和讀的
# 時候一樣。``+session_id``：不走那段對話的索引，走了要先把整段的內容讀出來排序，慢好幾倍
_NEWEST = (
    "SELECT session_id, node_id, kind, run_id, call_id, name, created_at_ms, size, body "
    "FROM turn_records one WHERE id > ? AND id <= ? AND kind IN (SELECT value FROM json_each(?)) "
    "AND name IS NOT 'memory_tools' AND +session_id IN (SELECT value FROM json_each(?)) "
    "AND wanted(created_at_ms) AND holds(size, body) AND (kind != 'file' OR NOT EXISTS "
    "(SELECT 1 FROM turn_records later WHERE later.session_id = one.session_id "
    "AND later.node_id = one.node_id AND later.kind = 'file' AND later.id > one.id)) "
    "ORDER BY id DESC"
)
_BATCH: Final = 200  # 看完一批就放開：查詢開著時別人的對話存不進來，等超過 5 秒就存失敗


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
        await db.execute("DROP INDEX IF EXISTS idx_turn_records_removed")
        await db.execute("DROP TABLE IF EXISTS turn_records_unknown")
        await db.execute("ALTER TABLE turn_records RENAME TO turn_records_unknown")
    await db.execute(_CREATE_TABLE)
    await db.execute(_CREATE_NODE_INDEX)
    await db.execute(_CREATE_REMOVED_INDEX)


async def add(db: aiosqlite.Connection, records: Sequence[TurnRecord]) -> bool:
    """寫一批（同一段對話的），回對話在不在；不在就不寫，不丟例外，怎麼處理由呼叫端決定."""
    await db.executemany(_ADD, records)  # 寫了幾筆不能當答案：存過的檔不重複存，可能是 0
    cursor = await db.execute(_HAS_SESSION, (records[0].session_id,))
    return await cursor.fetchone() is not None


async def of_message(
    db: aiosqlite.Connection, session_id: str, node_id: str
) -> list[dict[str, Any]]:
    """一則的全部紀錄，由舊到新；呼叫的人先找到那一則、也確認看得到那段對話（決定 16）."""
    return [dict(row) for row in await db.execute_fetchall(_OF_MESSAGE, (session_id, node_id))]


async def newest_records(
    db: aiosqlite.Connection, kinds: Sequence[str], sessions: Sequence[str]
) -> AsyncIterator[dict[str, Any]]:
    """這幾種、這幾段對話裡符合的，由新到舊，一批一個查詢；每一筆仍要找到它屬於的那一則."""
    ((last,),) = await db.execute_fetchall("SELECT max(id) FROM turn_records")
    for top in range(last or 0, 0, -_BATCH):
        asked = top - _BATCH, top, json.dumps(kinds), json.dumps(sessions)
        for row in await db.execute_fetchall(_NEWEST, asked):
            yield dict(row)


async def follow_save(
    db: aiosqlite.Connection,
    before: dict[str, Any] | None,
    after: dict[str, Any],
    *,
    by_hand: bool,
) -> None:
    """存對話的同一個交易：他在網頁刪掉的那幾則標成移除，放回來的清掉標記.

    只看網頁存檔（``by_hand``）：剪裁與切分搬走的還在舊對話庫，不算刪。標不成只記 log、對話照存。
    """
    if not by_hand or before is None:
        return
    old, new = before["messages"]["messages"].keys(), after["messages"]["messages"].keys()
    sid, now = after["id"], get_current_epoch_ms()
    # 存檔點：整個交易被退回時（例如硬碟滿了）``ROLLBACK TO`` 會失敗，才不會把沒存成的說成存好了
    await db.execute("SAVEPOINT turn_records")
    try:
        # 之前的標記一律先拿掉：放回來的不再有，又刪一次的從這次算起
        await db.executemany(_UNMARK, [(sid, node) for node in old ^ new])
        await db.executemany(_MARK, [(sid, node, now) for node in old - new])
    except Exception:
        logger.warning("The full records did not follow the saved conversation", exc_info=True)
        await db.execute("ROLLBACK TO turn_records")
    await db.execute("RELEASE turn_records")


async def forget_session(db: aiosqlite.Connection, session_id: str) -> None:
    """刪一段對話時一起刪（同一個交易）."""
    await db.execute(_FORGET_SESSION, (session_id,))


async def forget_agent(db: aiosqlite.Connection, agent: str, alias: str) -> None:
    """重置靈魂：它的對話刪掉之前先刪這些對話的紀錄（同一個交易）."""
    await db.execute(_FORGET_AGENT, (agent, alias))


async def forget_strays(db: aiosqlite.Connection) -> None:
    """對話已經不在的（退回舊版那段時間刪的，舊版不認得這張表）."""
    await db.execute(_FORGET_STRAYS)


async def removed_before(db: aiosqlite.Connection, cutoff_ms: int) -> dict[str, set[str]]:
    """這個時間以前標成移除的：對話 → 那幾則."""
    cursor = await db.execute(_REMOVED_BEFORE, (cutoff_ms,))
    removed: dict[str, set[str]] = {}
    for session_id, node_id in await cursor.fetchall():
        removed.setdefault(session_id, set()).add(node_id)
    return removed


async def in_tree(db: aiosqlite.Connection, session_id: str) -> set[str]:
    """現在的對話裡有哪幾則；存著的樣子看不懂就丟例外，不當成沒有."""
    cursor = await db.execute(_TREE, (session_id,))
    row = await cursor.fetchone()
    return set(json.loads(row[0])["messages"].keys()) if row is not None else set()


async def forget_removed(
    db: aiosqlite.Connection, session_id: str, nodes: set[str], keep: set[str], cutoff_ms: int
) -> None:
    """刪掉這幾則；其實還在的（``keep``）不刪、清掉標記."""
    await db.executemany(_UNMARK, [(session_id, node) for node in nodes & keep])
    await db.executemany(_FORGET_REMOVED, [(session_id, node, cutoff_ms) for node in nodes - keep])
