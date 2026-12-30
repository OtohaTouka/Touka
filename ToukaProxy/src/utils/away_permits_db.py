"""離開許可的存取（ADR-0374）：一段對話一列，目前或上一張.

- 刪對話的觸發器一起刪；刪專案、清除我的資料、刪帳號在同一筆交易刪（``forget_project``）；還原
  失效時整張表換成自己建的空表。
- 結束（沒人看過就從到期算）滿 30 天刪：啟動、寫入、看的時候順手做，不加排程；讀取自己也帶時間條件。
- 改了對話、專案或模式，在寫那一列的同一筆交易結束（``end_if_changed``、``end_if_moved``），之後改
  回來也不復活。那時還在記憶體裡的花費不寫，許可已經結束了。
- 改金額與結束都帶 ``permit_id`` 與 ``ended_at IS NULL``：晚到的寫入動不到下一張，也不改結束原因。

資料表存毫秒，程式裡都是秒，只在這裡換算。交易由呼叫端開始與提交；SQL 全部是字面量（禁令 24）。
"""

from __future__ import annotations

import logging
import math
from dataclasses import astuple, dataclass, fields
from typing import TYPE_CHECKING, Any, Final, get_args

import aiosqlite

from src.models.away_permit import EndReason
from src.utils.auth_mode import AUTO_MODES, normalize_auth_mode
from src.utils.time_utils import get_current_epoch_ms
from src.utils.waiting_items_db import SHORT_WAIT

if TYPE_CHECKING:
    from src.utils.auth_mode import AuthMode

logger = logging.getLogger(__name__)

PERMIT_KEEP_MS: Final = 30 * 24 * 3600 * 1000

_CREATE_TABLE = (
    "CREATE TABLE IF NOT EXISTS away_permits ("
    "session_id TEXT PRIMARY KEY, permit_id TEXT NOT NULL, agent_id TEXT NOT NULL, "
    "owner_user_id TEXT NOT NULL, account_mark TEXT NOT NULL, project_id TEXT NOT NULL, "
    "scope_token TEXT NOT NULL, folder TEXT NOT NULL, goal TEXT NOT NULL, "
    "max_total_usd REAL NOT NULL CHECK (max_total_usd > 0), "
    "max_rounds INTEGER NOT NULL CHECK (max_rounds > 0), opened_at INTEGER NOT NULL, "
    "expires_at INTEGER NOT NULL, spent_usd REAL NOT NULL DEFAULT 0, "
    "ended_at INTEGER, ended_reason TEXT)"
)
# 登記在 sent_messages_db.KNOWN_TRIGGERS，還原失效時由 forget_all 重建
_CREATE_TRIGGER = (
    "CREATE TRIGGER IF NOT EXISTS away_permits_follow_session "
    "AFTER DELETE ON user_sessions BEGIN "
    "DELETE FROM away_permits WHERE session_id = OLD.id; END"
)
DROP_TRIGGER: Final = "DROP TRIGGER IF EXISTS away_permits_follow_session"
_PUT = (
    "INSERT OR REPLACE INTO away_permits (session_id, permit_id, agent_id, owner_user_id, "
    "account_mark, project_id, scope_token, folder, goal, max_total_usd, max_rounds, opened_at, "
    "expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
# 許可、對話、專案接起來一次讀，三者是同一刻的；專案照對話現在的
_READ = (
    "SELECT s.owner_user_id AS now_owner, s.agent_id AS now_agent, s.project_id AS now_project, "
    "s.auth_level AS now_mode, p.owner_user_id AS now_project_owner, p.scope_token AS now_scope, "
    "p.root_path AS now_root, p.scope_root AS now_scope_root, a.* "
    "FROM user_sessions AS s LEFT JOIN projects AS p ON p.id = s.project_id "
    "LEFT JOIN away_permits AS a "
    "ON a.session_id = s.id AND COALESCE(a.ended_at, a.expires_at) > ? WHERE s.id = ?"
)
_OPEN = "SELECT session_id, owner_user_id FROM away_permits WHERE ended_at IS NULL"
_SAVE_SPENT = (
    "UPDATE away_permits SET spent_usd = MAX(spent_usd, ?) "
    "WHERE session_id = ? AND permit_id = ? AND ended_at IS NULL"
)
_END = (
    "UPDATE away_permits SET spent_usd = MAX(spent_usd, ?), ended_at = ?, ended_reason = ? "
    "WHERE session_id = ? AND permit_id = ? AND ended_at IS NULL"
)
_ANY_EXPIRED = "SELECT 1 FROM away_permits WHERE COALESCE(ended_at, expires_at) <= ? LIMIT 1"
_EXPIRE = "DELETE FROM away_permits WHERE COALESCE(ended_at, expires_at) <= ?"
_FORGET_PROJECT = "DELETE FROM away_permits WHERE project_id = ?"
_HAS_TABLE = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'away_permits'"
_END_IF_CHANGED = (
    "UPDATE away_permits SET ended_at = :now, ended_reason = CASE "
    "WHEN agent_id IS NOT :agent THEN 'conversation_changed' "
    "WHEN project_id IS NOT :project THEN 'project_changed' ELSE 'manual_mode' END "
    "WHERE session_id = :session AND ended_at IS NULL "
    "AND (agent_id IS NOT :agent OR project_id IS NOT :project OR :manual)"
)
_END_IF_MOVED = (
    "UPDATE away_permits SET ended_at = ?, ended_reason = 'project_changed' "
    "WHERE project_id = ? AND scope_token IS NOT ? AND ended_at IS NULL"
)


@dataclass(frozen=True)
class PermitRecord:
    """一張許可；時間是秒。``account_mark``、``scope_token``、``folder`` 不給前端."""

    session_id: str
    permit_id: str
    agent_id: str
    owner_user_id: str
    account_mark: str
    project_id: str
    scope_token: str
    folder: str
    goal: str
    max_total_usd: float
    max_rounds: int
    opened_at: float
    expires_at: float
    spent_usd: float = 0.0
    ended_at: float | None = None
    ended_reason: EndReason | None = None


@dataclass(frozen=True)
class PermitState:
    """對話與它的專案現在的樣子，和這段對話的許可（沒有是 None）；順序同 ``_READ``."""

    owner_id: str | None
    agent_id: str | None
    project_id: str | None
    stored_mode: str | None
    project_owner_id: str | None
    scope_token: str | None
    root_path: str | None
    scope_root: str | None
    permit: PermitRecord | None

    @property
    def mode(self) -> AuthMode:
        """現在的權限模式；不認得的是 Manual."""
        return normalize_auth_mode(self.stored_mode)


async def create_table(db: aiosqlite.Connection) -> None:
    """每次啟動建表；``user_sessions`` 在才建觸發器（舊備份可能缺這張表，留給正常啟動建）."""
    await db.execute(_CREATE_TABLE)
    cursor = await db.execute("PRAGMA table_info(user_sessions)")
    if await cursor.fetchone() is not None:
        await db.execute(_CREATE_TRIGGER)


async def put(db: aiosqlite.Connection, record: PermitRecord) -> None:
    """寫一張新的，換掉這段對話的上一張；順手刪掉太舊的."""
    values = astuple(record)[:-5]  # 後五欄是兩個時間（換算）與還沒有的花費、結束
    await db.execute(_EXPIRE, (get_current_epoch_ms() - PERMIT_KEEP_MS,))
    times = [round(seconds * 1000) for seconds in (record.opened_at, record.expires_at)]
    await db.execute(_PUT, (*values, *times))


async def read_state(db: aiosqlite.Connection, session_id: str) -> PermitState | None:
    """這段對話現在的樣子與許可；沒有這段對話是 None."""
    cursor = await db.execute(_READ, (get_current_epoch_ms() - PERMIT_KEEP_MS, session_id))
    row = await cursor.fetchone()
    if row is None:
        return None
    return PermitState(*tuple(row)[:8], _record(row) if row["permit_id"] is not None else None)


async def open_permits(db: aiosqlite.Connection) -> list[tuple[str, str]]:
    """還沒結束的：（對話, 主人）."""
    if not await _has_table(db):
        return []
    cursor = await db.execute(_OPEN)
    return [(row["session_id"], row["owner_user_id"]) for row in await cursor.fetchall()]


async def save_spent(
    db: aiosqlite.Connection, session_id: str, permit_id: str, spent_usd: float
) -> None:
    """寫已花多少，只增不減；這張已經結束或換掉就不寫."""
    await db.execute(_SAVE_SPENT, (_amount(spent_usd), session_id, permit_id))


async def end(
    db: aiosqlite.Connection, session_id: str, permit_id: str, spent_usd: float, reason: EndReason
) -> bool:
    """結束，同一句寫金額與原因；已經結束或換掉就是 False."""
    values = (_amount(spent_usd), get_current_epoch_ms(), reason, session_id, permit_id)
    cursor = await db.execute(_END, values)
    return cursor.rowcount == 1


async def end_if_changed(db: aiosqlite.Connection, row: dict[str, Any]) -> None:
    """要寫這一列對話：換了靈魂、換了專案或改成 Manual 就結束它的許可."""
    if await _has_table(db):
        manual = normalize_auth_mode(row["auth_level"]) not in AUTO_MODES
        await db.execute(_END_IF_CHANGED, {
            "now": get_current_epoch_ms(), "session": row["id"], "agent": row["agent_id"],
            "project": row["project_id"], "manual": manual,
        })  # fmt: skip


async def end_if_moved(db: aiosqlite.Connection, project_id: str, scope_token: str) -> None:
    """專案換了資料夾（世代不同）：在它裡面的許可結束."""
    if await _has_table(db):
        await db.execute(_END_IF_MOVED, (get_current_epoch_ms(), project_id, scope_token))


async def drop_expired(db: aiosqlite.Connection) -> None:
    """啟動與看的時候順手刪掉太舊的；做不到只寫一行 log，不擋啟動、不擋讀取.

    先看有沒有，理由和 ``waiting_items_db.drop_expired`` 相同。
    """
    oldest = get_current_epoch_ms() - PERMIT_KEEP_MS
    try:
        await db.execute(SHORT_WAIT)
        async with db.execute(_ANY_EXPIRED, (oldest,)) as cursor:
            if await cursor.fetchone() is None:
                return
        await db.execute(_EXPIRE, (oldest,))
        await db.commit()
    except aiosqlite.Error as exc:
        logger.warning("Old away permits were not removed (%s)", exc)


async def forget_project(db: aiosqlite.Connection, project_id: str) -> None:
    """專案刪了：它的許可（連目標的文字）一起刪；對話會保留，觸發器不會跑."""
    if await _has_table(db):
        await db.execute(_FORGET_PROJECT, (project_id,))


async def forget_all(db: aiosqlite.Connection) -> None:
    """還原失效：備份帶回來的許可一律不算，整張表與觸發器換成自己建的."""
    await db.execute(DROP_TRIGGER)
    await db.execute("DROP TABLE IF EXISTS away_permits")
    await create_table(db)


async def _has_table(db: aiosqlite.Connection) -> bool:
    """還原到舊備份、還沒重啟時沒有這張表：就是沒有許可，別的寫入不能跟著失敗."""
    cursor = await db.execute(_HAS_TABLE)
    return await cursor.fetchone() is not None


def _amount(spent_usd: float) -> float:
    """算不出來的不寫：給 0，``MAX`` 會留下原本的（SQLite 把 NaN 當 NULL，整句會失敗）."""
    return spent_usd if math.isfinite(spent_usd) else 0.0


def _record(row: aiosqlite.Row) -> PermitRecord:
    values = {field.name: row[field.name] for field in fields(PermitRecord)}
    for name in ("opened_at", "expires_at", "ended_at"):
        values[name] = None if values[name] is None else values[name] / 1000
    if values["ended_at"] is not None and values["ended_reason"] not in get_args(EndReason):
        values["ended_reason"] = "other"  # 之後的版本寫的，映像又退回來
    return PermitRecord(**values)
