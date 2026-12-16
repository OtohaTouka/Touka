"""授權清單的存取（第二批 PR-B1，ADR-0357）：審查員從專案主人的原話記下的長期授權.

名稱一律叫 review grant，和 MCP 同意（``ConsentLedger``）、權限勾選的 grant 是不同的東西。

- 一筆綁著專案和建立當下的專案世代（``scope_token``）；換資料夾、刪專案、還原之後都不算。
- 刪除＝撤銷：列留著，同一則原話（編輯鏈最早那一則）之後不能再當依據，換到別的專案也一樣。
  撤銷時清空原話、範圍與理由：那些字只有有效時才用得到，原話本來就還在對話裡。
- 先後比 ``review_seq``，和送出紀錄共用；``revoked_at`` 只給人看。
- 還原時整張表換成自己建的空表：送出紀錄同時清空，舊的話本來就不能再當依據。

交易由呼叫端開始與提交；這裡的 SQL 全部是字面量（禁令 24）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from src.models.review_grants import ReviewGrantView
from src.utils.sent_messages_db import next_seq
from src.utils.time_utils import get_current_epoch_ms

if TYPE_CHECKING:
    import aiosqlite

PROJECT_DELETED: Final = "project_deleted"
FOLDER_CHANGED: Final = "folder_changed"

_CREATE_TABLE = (
    "CREATE TABLE IF NOT EXISTS project_review_grants ("
    "id TEXT PRIMARY KEY NOT NULL, project_id TEXT NOT NULL, scope_token TEXT NOT NULL, "
    "seq INTEGER NOT NULL, revoked_seq INTEGER, session_only_id TEXT, "
    "created_at INTEGER NOT NULL, created_by TEXT NOT NULL, source_session_id TEXT NOT NULL, "
    "source_node_id TEXT NOT NULL, source_root_node_id TEXT NOT NULL, quote TEXT NOT NULL, "
    "scope_text TEXT NOT NULL, review_model TEXT NOT NULL, reason TEXT NOT NULL, "
    "revoked_at INTEGER, revoked_by TEXT, "
    "UNIQUE (source_session_id, source_root_node_id), "
    "CHECK ((revoked_seq IS NULL) = (revoked_at IS NULL)), "
    "CHECK ((revoked_seq IS NULL) = (revoked_by IS NULL)))"
)
_HAS_TABLE = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'project_review_grants'"

# 專案的資料夾和換記號那時不同（舊版本換過）也不算，和送出紀錄同一個規則；建立的人要是專案現在的主人
_LIST_CURRENT = (
    "SELECT g.id, g.quote, g.scope_text, g.session_only_id, g.source_session_id, g.created_at "
    "FROM project_review_grants AS g JOIN projects AS p ON p.id = g.project_id "
    "WHERE g.project_id = ? AND g.revoked_seq IS NULL AND g.scope_token = p.scope_token "
    "AND p.root_path = p.scope_root AND g.created_by = p.owner_user_id ORDER BY g.seq DESC"
)
_FIND_ACTIVE = (
    "SELECT 1 FROM project_review_grants WHERE project_id = ? AND id = ? AND revoked_seq IS NULL"
)
_REVOKE_ONE = (
    "UPDATE project_review_grants SET revoked_seq = ?, revoked_at = ?, revoked_by = ?, "
    "quote = '', scope_text = '', reason = '' "
    "WHERE project_id = ? AND id = ? AND revoked_seq IS NULL"
)
# ``scope_token IS NOT ?``：給 NULL 就是全部，給現在的記號就是先前世代的
_FIND_OUTSIDE = (
    "SELECT 1 FROM project_review_grants "
    "WHERE project_id = ? AND revoked_seq IS NULL AND scope_token IS NOT ?"
)
_REVOKE_OUTSIDE = (
    "UPDATE project_review_grants SET revoked_seq = ?, revoked_at = ?, revoked_by = ?, "
    "quote = '', scope_text = '', reason = '' "
    "WHERE project_id = ? AND revoked_seq IS NULL AND scope_token IS NOT ?"
)


async def create_table(db: aiosqlite.Connection) -> None:
    """每次啟動建表。不建索引：還原進來的同名表可能缺欄位，建索引失敗會讓 Proxy 開不起來."""
    await db.execute(_CREATE_TABLE)


async def list_current(db: aiosqlite.Connection, project_id: str) -> list[ReviewGrantView]:
    """這個專案現在有效的清單，新的在前.

    這裡不知道還原收尾了沒：一律經 ``SessionService.current_review_grants``.
    """
    cursor = await db.execute(_LIST_CURRENT, (project_id,))
    return [
        ReviewGrantView(
            id=row["id"],
            quote=row["quote"],
            scope_text=row["scope_text"],
            session_only=row["session_only_id"] is not None,
            source_session_id=row["source_session_id"],
            created_at=row["created_at"],
        )
        for row in await cursor.fetchall()
    ]


async def revoke_one(
    db: aiosqlite.Connection, project_id: str, grant_id: str, revoked_by: str
) -> bool:
    """撤銷這個專案的一筆；沒有這一筆、或已經撤銷回 False。呼叫端要先 ``BEGIN IMMEDIATE``."""
    cursor = await db.execute(_FIND_ACTIVE, (project_id, grant_id))
    if await cursor.fetchone() is None:
        return False
    await db.execute(
        _REVOKE_ONE,
        (await next_seq(db), get_current_epoch_ms(), revoked_by, project_id, grant_id),
    )
    return True


async def revoke_project(
    db: aiosqlite.Connection, project_id: str, reason: str, *, keep_scope: str | None = None
) -> None:
    """撤銷這個專案全部有效的；``keep_scope`` 是現在的記號時，只撤銷先前世代的.

    在呼叫端刪專案、換資料夾的同一個交易裡；沒有要撤銷的就不取序號。表不在（剛還原進來的舊備份、
    還沒重啟）就沒有東西要撤銷，不能讓存專案、刪專案跟著失敗。
    """
    cursor = await db.execute(_HAS_TABLE)
    if await cursor.fetchone() is None:
        return
    cursor = await db.execute(_FIND_OUTSIDE, (project_id, keep_scope))
    if await cursor.fetchone() is None:
        return
    await db.execute(
        _REVOKE_OUTSIDE,
        (await next_seq(db), get_current_epoch_ms(), reason, project_id, keep_scope),
    )


async def forget_all(db: aiosqlite.Connection) -> None:
    """還原失效：整張表換成自己建的空表，不沿用還原進來的（限制條件可能被拿掉）."""
    await db.execute("DROP TABLE IF EXISTS project_review_grants")
    await create_table(db)
