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

import logging
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from src.models.review_grants import ReviewGrantView
from src.utils.grant_evidence import (
    GrantRecord,
    GrantState,
    StoredGrant,
    citable,
    reviewer_mark,
)
from src.utils.owner_message import in_current_scope
from src.utils.sent_messages_db import (
    last_spoke,
    next_seq,
    own_messages,
    scope_of_session,
    still_sent,
)
from src.utils.time_utils import get_current_epoch_ms

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    import aiosqlite

    from src.utils.owner_message import OwnMessage

logger = logging.getLogger(__name__)

PROJECT_DELETED: Final = "project_deleted"
FOLDER_CHANGED: Final = "folder_changed"
MAX_REVIEW_GRANTS_PER_PROJECT: Final = 50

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
    "SELECT g.id, g.quote, g.scope_text, g.session_only_id, g.source_session_id, "
    "g.source_root_node_id, g.created_at "
    "FROM project_review_grants AS g JOIN projects AS p ON p.id = g.project_id "
    "WHERE g.project_id = ? AND g.revoked_seq IS NULL AND g.scope_token = p.scope_token "
    "AND p.root_path = p.scope_root AND g.created_by = p.owner_user_id ORDER BY g.seq DESC"
)
_SAID_BY = (
    "SELECT project_id, quote, scope_text, reason, review_model, session_only_id, "
    "source_session_id, source_node_id, created_at, revoked_at "
    "FROM project_review_grants WHERE created_by = ? ORDER BY seq"
)
_OWNER_OF_PROJECT = "SELECT owner_user_id FROM projects WHERE id = ?"
# 撤銷紀錄跟著專案，也跟著來源的對話：對話換到別的專案，之前的撤銷照樣算
_LAST_REVOKED = (
    "SELECT COALESCE(MAX(revoked_seq), 0) FROM project_review_grants "
    "WHERE (project_id = ? OR source_session_id = ?) AND revoked_by IS NOT ?"
)
_RECORDS_OF_SESSION = (
    "SELECT source_root_node_id, revoked_seq, revoked_by FROM project_review_grants "
    "WHERE source_session_id = ?"
)
_INSERT = (
    "INSERT INTO project_review_grants (id, project_id, scope_token, seq, session_only_id, "
    "created_at, created_by, source_session_id, source_node_id, source_root_node_id, quote, "
    "scope_text, review_model, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_ANY_REVOKED = (
    "SELECT 1 FROM project_review_grants WHERE source_session_id = ? AND revoked_seq IS NOT NULL"
)
# 人刪的是審查員剛取消的那筆（側欄還沒更新）：改記成人刪的，先後從現在算
_FIND_REVOCABLE = (
    "SELECT 1 FROM project_review_grants WHERE project_id = ? AND id = ? "
    "AND (revoked_seq IS NULL OR (? AND revoked_by LIKE 'reviewer:%'))"
)
_REVOKE_ONE = (
    "UPDATE project_review_grants SET revoked_seq = ?, revoked_at = ?, revoked_by = ?, "
    "quote = '', scope_text = '', reason = '' WHERE project_id = ? AND id = ? "
    "AND (revoked_seq IS NULL OR (? AND revoked_by LIKE 'reviewer:%'))"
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
    return [
        ReviewGrantView(
            id=grant.id,
            quote=grant.quote,
            scope_text=grant.scope_text,
            session_only=grant.session_only_id is not None,
            source_session_id=grant.source_session_id,
            created_at=grant.created_at,
        )
        for grant in await _current(db, project_id)
    ]


async def said_by(db: aiosqlite.Connection, user_id: str) -> list[dict[str, Any]]:
    """依這個人說的話記下的每一筆，含已撤銷的（個人資料匯出）."""
    cursor = await db.execute(_SAID_BY, (user_id,))
    return [dict(row) for row in await cursor.fetchall()]


async def _current(db: aiosqlite.Connection, project_id: str) -> tuple[StoredGrant, ...]:
    cursor = await db.execute(_LIST_CURRENT, (project_id,))
    return tuple(StoredGrant(**dict(row)) for row in await cursor.fetchall())


async def _one(db: aiosqlite.Connection, statement: str, *args: str | None) -> Any:
    cursor = await db.execute(statement, args)
    row = await cursor.fetchone()
    return row[0] if row is not None else None


async def _records_of(db: aiosqlite.Connection, session_id: str) -> dict[str, GrantRecord]:
    """這段對話裡當過依據的每一則（編輯鏈最早那一則）."""
    cursor = await db.execute(_RECORDS_OF_SESSION, (session_id,))
    return {row[0]: GrantRecord(row[1], row[2]) for row in await cursor.fetchall()}


async def read_state(
    db: aiosqlite.Connection, session_id: str, latest_node_id: str
) -> GrantState | None:
    """一次送審要看的全部，呼叫端要先開讀交易；沒有專案回 None."""
    scope = await scope_of_session(db, session_id)
    if scope is None:
        return None
    return GrantState(
        scope=scope,
        owner_id=await _one(db, _OWNER_OF_PROJECT, scope.project_id),
        grants=await _current(db, scope.project_id),
        last_revoked=await _one(db, _LAST_REVOKED, scope.project_id, session_id, None),
        last_revoked_besides_latest=await _one(
            db,
            _LAST_REVOKED,
            scope.project_id,
            session_id,
            reviewer_mark(session_id, latest_node_id),
        ),
        records=await _records_of(db, session_id),
        last_spoke=await last_spoke(db, session_id),
    )


async def quotable(
    db: aiosqlite.Connection, session: dict[str, Any], node_id: str, author_id: str
) -> list[OwnMessage]:
    """這一輪那則（``node_id``）之前，他說過、現在還能當依據的話；呼叫端要先開讀交易."""
    state = await read_state(db, session["id"], node_id)
    if state is None:
        return []
    said = await own_messages(db, session, node_id, author_id)
    return [message for message in said if citable(message, state, author_id)]


@dataclass(frozen=True)
class NewGrant:
    """審查員要記下的一筆；``from_latest``：依據是這一輪那則，不是引用."""

    source: OwnMessage
    from_latest: bool
    scope_text: str
    session_only: bool
    review_model: str
    reason: str
    still_wanted: Callable[[], bool]  # 輪到寫的時候再問：人又開口、按了停止就不記


async def settle(
    db: aiosqlite.Connection,
    project_id: str,
    session_id: str,
    owner_id: str,
    latest_node_id: str,
    revoke: Sequence[str],
    new: NewGrant | None,
) -> tuple[list[str], str | None]:
    """審查員的撤銷與建立，回（真的撤銷的, 新的編號）；呼叫端要先 ``BEGIN IMMEDIATE``.

    撤銷記下是因為這一輪那則話。「改掉一筆」是撤銷舊的、用那則話建新的，兩步可能分在同一輪的兩次
    審查，所以依據是那則時不算它自己造成的撤銷；引用較早的話就全部都算。建立不成只退回建立，撤銷
    照樣生效。
    """
    mark = reviewer_mark(session_id, latest_node_id)
    revoked = [found for found in revoke if await revoke_one(db, project_id, found, mark)]
    if new is None:
        return revoked, None
    await db.execute("SAVEPOINT new_review_grant")
    try:
        created = await _add(db, session_id, owner_id, latest_node_id, new)
    except Exception:
        logger.warning("The review grant was not created", exc_info=True)
        await db.execute("ROLLBACK TO new_review_grant")
        created = None
    await db.execute("RELEASE new_review_grant")
    return revoked, created


async def _add(
    db: aiosqlite.Connection, session_id: str, owner_id: str, latest_node_id: str, new: NewGrant
) -> str | None:
    """每個條件都在寫入的同一個交易裡再查一次：問模型的那幾秒，人可能刪了一筆、換了專案."""
    source = new.source
    state = await read_state(db, session_id, latest_node_id)
    if state is None:
        return None
    floor = state.last_revoked_besides_latest if new.from_latest else state.last_revoked
    if (
        not in_current_scope(source, state.scope)
        or state.owner_id != owner_id
        or source.root_node_id in state.records
        or source.seq <= floor
        or len(state.grants) >= MAX_REVIEW_GRANTS_PER_PROJECT
        or not await still_sent(db, session_id, owner_id, source)
        or not new.still_wanted()
    ):
        return None
    grant_id = uuid.uuid4().hex
    await db.execute(
        _INSERT,
        (
            grant_id, state.scope.project_id, state.scope.scope_token, await next_seq(db),
            session_id if new.session_only else None, get_current_epoch_ms(), owner_id,
            session_id, source.node_id, source.root_node_id, source.text, new.scope_text,
            new.review_model, new.reason,
        ),
    )  # fmt: skip
    return grant_id


async def any_revoked(db: aiosqlite.Connection, session_id: str) -> bool:
    """這段對話的話記下的授權，有沒有被撤銷過的；表不在就是從來沒記過."""
    if await _one(db, _HAS_TABLE) is None:
        return False
    return await _one(db, _ANY_REVOKED, session_id) is not None


async def revoke_one(
    db: aiosqlite.Connection,
    project_id: str,
    grant_id: str,
    revoked_by: str,
    *,
    by_human: bool = False,
) -> bool:
    """撤銷這個專案的一筆；沒有這一筆、或已經撤銷回 False。呼叫端要先 ``BEGIN IMMEDIATE``.

    ``by_human``：審查員取消過的也算（人的刪除要留下自己的紀錄，之前說的話才不能再當依據）。
    """
    which = (project_id, grant_id, by_human)
    cursor = await db.execute(_FIND_REVOCABLE, which)
    if await cursor.fetchone() is None:
        return False
    await db.execute(_REVOKE_ONE, (await next_seq(db), get_current_epoch_ms(), revoked_by, *which))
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
