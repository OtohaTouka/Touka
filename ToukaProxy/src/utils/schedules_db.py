"""排程是誰排的、哪一次跑過了（ADR-0398）.

- ``schedule_orders``：一個排程一列：誰排的、內容的指紋、開著還是停了；什麼時候叫醒以 ToukaHeartbeat
  為準。
- ``schedule_runs``：一次一列，主鍵是排程編號加原定時間：插得進去的才跑，送來兩遍也不會跑兩遍。
- 欄位一次建好，下面沒有寫的（和 ``schedule_people``）之後的功能才用。
- 不掛觸發器：還原只放行認得的，舊版會還原不了新備份。刪對話的路徑自己呼叫 ``stop_strays``。

時間都是毫秒。交易由呼叫端開始與提交；SQL 全部是字面量（禁令 24）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final, NamedTuple

from src.utils.time_utils import get_current_epoch_ms

if TYPE_CHECKING:
    from collections.abc import Iterable

    import aiosqlite

KEEP_RUNS_MS: Final = 30 * 24 * 3600 * 1000
SAME_RUN_MS: Final = 3600 * 1000  # 清空我的資料時，剛結束的留著：要認得出是同一次

_CREATE_ORDERS = (
    "CREATE TABLE IF NOT EXISTS schedule_orders (schedule_id TEXT PRIMARY KEY NOT NULL, "
    "agent_id TEXT NOT NULL, person_id TEXT, origin TEXT NOT NULL, "
    "from_page INTEGER NOT NULL DEFAULT 0, content_by TEXT, account_mark TEXT, "
    "kind TEXT NOT NULL, when_json TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', "
    "prompt_mark TEXT NOT NULL DEFAULT '', his_words TEXT, he_added TEXT, what_to_do TEXT, "
    "session_id TEXT, mode TEXT NOT NULL, commands INTEGER NOT NULL DEFAULT 0, commands_by TEXT, "
    "commands_mark TEXT, commands_prompt TEXT, project_id TEXT, scope_token TEXT, "
    "refused_streak INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL, stopped_reason TEXT, "
    "stopped_at INTEGER, notice TEXT, notice_seen_at INTEGER, created_at INTEGER NOT NULL)"
)
_CREATE_RUNS = (
    "CREATE TABLE IF NOT EXISTS schedule_runs (schedule_id TEXT NOT NULL, "
    "due_at INTEGER NOT NULL, agent_id TEXT NOT NULL, person_id TEXT, origin TEXT, "
    "session_id TEXT, state TEXT NOT NULL, reason TEXT, times INTEGER NOT NULL DEFAULT 1, "
    "request TEXT, pending TEXT, arrived_at INTEGER NOT NULL, started_at INTEGER, "
    "ended_at INTEGER, seen_at INTEGER, PRIMARY KEY (schedule_id, due_at))"
)
_CREATE_PEOPLE = (
    "CREATE TABLE IF NOT EXISTS schedule_people (user_id TEXT PRIMARY KEY NOT NULL, "
    "paused_at INTEGER, resumed_at INTEGER, last_spoke_at INTEGER)"
)
# 欄位順序同 ``Order``
_ORDERS = (
    "SELECT schedule_id, agent_id, person_id, origin, from_page, content_by, kind, when_json, "
    "prompt_mark, session_id, mode, state, stopped_reason, stopped_at FROM schedule_orders"
)
_SAVE = (
    "INSERT OR REPLACE INTO schedule_orders (schedule_id, agent_id, person_id, origin, from_page, "
    "content_by, kind, when_json, prompt_mark, session_id, mode, state, stopped_reason, "
    "stopped_at, created_at) VALUES (?1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
    "IFNULL((SELECT created_at FROM schedule_orders WHERE schedule_id = ?1), ?))"
)
_SET_STATE = (
    "UPDATE schedule_orders SET state = ?1, stopped_reason = NULL, "
    "stopped_at = CASE ?1 WHEN 'off' THEN ?2 END WHERE schedule_id = ?3"
)
_DROP = "DELETE FROM schedule_orders WHERE schedule_id = ?"
_STOP_STRAYS = (
    "UPDATE schedule_orders SET state = 'off', stopped_reason = 'conversation_gone', "
    "stopped_at = ? WHERE state IN ('on', 'saving') AND session_id IS NOT NULL "
    "AND session_id NOT IN (SELECT id FROM user_sessions)"
)
_FORGET_SOUL = "DELETE FROM schedule_orders WHERE agent_id IN (?, ?)"
_FORGET_SOUL_RUNS = "DELETE FROM schedule_runs WHERE agent_id IN (?, ?)"
_IDS_OF_PERSON = "SELECT schedule_id FROM schedule_orders WHERE person_id = ?"
_STOP_PERSON = (
    "UPDATE schedule_orders SET state = 'off', stopped_reason = NULL, stopped_at = ?, "
    "person_id = NULL, content_by = NULL, prompt_mark = '', session_id = NULL WHERE person_id = ?"
)
_FORGET_RUNS_OF = "DELETE FROM schedule_runs WHERE person_id = ?"
_FORGET_PERSON = "DELETE FROM schedule_people WHERE user_id = ?"
_CLEAR_RUNS = "DELETE FROM schedule_runs WHERE person_id = ? AND ended_at < ?"
_ARRIVE = (
    "INSERT INTO schedule_runs (schedule_id, due_at, agent_id, person_id, origin, state, reason, "
    "arrived_at, ended_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
    "ON CONFLICT (schedule_id, due_at) DO NOTHING"
)
# 先後是 arrived、waiting、running、結束；同一次只有一個搶得到 running，結束的不再改
_MOVE = (
    "UPDATE schedule_runs SET state = ?1, reason = ?2, session_id = IFNULL(?3, session_id), "
    "started_at = CASE ?1 WHEN 'running' THEN ?4 ELSE started_at END, "
    "ended_at = CASE WHEN ?1 NOT IN ('waiting', 'running') THEN ?4 END "
    "WHERE schedule_id = ?5 AND due_at = ?6 AND (state IN ('arrived', 'waiting') "
    "OR (state = 'running' AND ?1 NOT IN ('waiting', 'running')))"
)
_DROP_OLD_RUNS = "DELETE FROM schedule_runs WHERE arrived_at < ?"
_CREATE_SETTINGS = (
    "CREATE TABLE IF NOT EXISTS system_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
)
_COPIED = "SELECT 1 FROM system_settings WHERE key = 'schedules_copied'"
MARK_COPIED = "INSERT OR REPLACE INTO system_settings VALUES ('schedules_copied', '1')"
_ORDERS_OF = (
    "SELECT schedule_id, agent_id, origin, kind, when_json, title, his_words, he_added, "
    "what_to_do, session_id, mode, state, stopped_reason, stopped_at, created_at "
    "FROM schedule_orders WHERE person_id = ? ORDER BY created_at"
)
_RUNS_OF = (
    "SELECT schedule_id, due_at, agent_id, session_id, state, reason, arrived_at, started_at, "
    "ended_at FROM schedule_runs WHERE person_id = ? ORDER BY arrived_at"
)


class Order(NamedTuple):
    """一個排程在主程式這邊的樣子；欄位順序同 ``_ORDERS``."""

    schedule_id: str
    agent_id: str
    person_id: str | None  # 誰排的；更新前就有的是 None
    origin: str | None  # page 排程頁存的，legacy 更新前就有的，還不認得的是 None
    from_page: int
    content_by: str | None
    kind: str  # once、repeat
    when_json: str
    prompt_mark: str
    session_id: str | None  # 指定的那段對話；家與心跳頻道是 None
    mode: str
    state: str  # saving、on、off
    stopped_reason: str | None = None
    stopped_at: int | None = None


async def create_table(db: aiosqlite.Connection) -> None:
    """每次啟動：建三張表."""
    for sql in (_CREATE_ORDERS, _CREATE_RUNS, _CREATE_PEOPLE):
        await db.execute(sql)


async def forget_all(db: aiosqlite.Connection) -> None:
    """還原失效：備份帶回來的一律不算，也不再抄一次：每一個排程都要等人確認."""
    await db.execute("DROP TABLE IF EXISTS schedule_orders")
    await db.execute("DROP TABLE IF EXISTS schedule_runs")
    await db.execute("DROP TABLE IF EXISTS schedule_people")
    await create_table(db)
    await db.execute(_CREATE_SETTINGS)  # 很舊的備份可能沒有
    await db.execute(MARK_COPIED)


async def stop_strays(db: aiosqlite.Connection) -> None:
    """指定的對話不在了的都停；刪對話之後在同一個交易呼叫."""
    await db.execute(_STOP_STRAYS, (get_current_epoch_ms(),))


async def orders(db: aiosqlite.Connection) -> dict[str, Order]:
    """認得的排程，用編號查；指定的對話不在了的先停下."""
    await stop_strays(db)
    return {row[0]: Order(*row) for row in await db.execute_fetchall(_ORDERS)}


async def save(db: aiosqlite.Connection, one: Order) -> None:
    """寫一列，換掉原本的."""
    await db.execute(_SAVE, (*one, get_current_epoch_ms()))


async def set_state(db: aiosqlite.Connection, schedule_id: str, state: str) -> None:
    """只改開著還是停了."""
    await db.execute(_SET_STATE, (state, get_current_epoch_ms(), schedule_id))


async def drop(db: aiosqlite.Connection, identifiers: Iterable[str]) -> None:
    """Heartbeat 那邊已經刪掉的."""
    await db.executemany(_DROP, [(one,) for one in identifiers])


async def forget_soul(db: aiosqlite.Connection, spellings: tuple[str, str]) -> None:
    """靈魂刪掉了，或名字要給新的用."""
    await db.execute(_FORGET_SOUL, spellings)
    await db.execute(_FORGET_SOUL_RUNS, spellings)


async def stop_person(db: aiosqlite.Connection, user_id: str) -> list[str]:
    """帳號刪掉了：他排的停下、去掉內容，回編號；Heartbeat 那邊也刪掉之後再 ``drop``."""
    found = [row[0] for row in await db.execute_fetchall(_IDS_OF_PERSON, (user_id,))]
    await db.execute(_STOP_PERSON, (get_current_epoch_ms(), user_id))
    await db.execute(_FORGET_RUNS_OF, (user_id,))
    await db.execute(_FORGET_PERSON, (user_id,))
    return found


async def clear_runs(db: aiosqlite.Connection, user_id: str) -> None:
    """清空我的資料：他的執行紀錄，剛結束的除外."""
    await db.execute(_CLEAR_RUNS, (user_id, get_current_epoch_ms() - SAME_RUN_MS))


async def of_person(db: aiosqlite.Connection, user_id: str) -> dict[str, list[dict[str, Any]]]:
    """匯出給本人的；不含指紋."""
    found = {"orders": _ORDERS_OF, "runs": _RUNS_OF}
    return {
        name: [dict(row) for row in await db.execute_fetchall(sql, (user_id,))]
        for name, sql in found.items()
    }


async def copied(db: aiosqlite.Connection) -> bool:
    """更新前就有的抄過了沒有."""
    return bool(await db.execute_fetchall(_COPIED))


async def arrive(db: aiosqlite.Connection, one: Order, due_at: int, refused: str | None) -> bool:
    """記下這一次；已經記過就不動、回 False。``refused``：不能跑的原因."""
    now = get_current_epoch_ms()
    await db.execute(_DROP_OLD_RUNS, (now - KEEP_RUNS_MS,))
    how = ("refused", refused, now, now) if refused else ("arrived", None, now, None)
    run = (one.schedule_id, due_at, one.agent_id, one.person_id, one.origin, *how)
    return (await db.execute(_ARRIVE, run)).rowcount == 1


async def move(
    db: aiosqlite.Connection, schedule_id: str, due_at: int, to: str, reason: str | None,
    session_id: str | None,
) -> bool:
    """這一次走到哪；搶輸的、已經結束的不動、回 False."""
    values = (to, reason, session_id, get_current_epoch_ms(), schedule_id, due_at)
    return (await db.execute(_MOVE, values)).rowcount == 1
