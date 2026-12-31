"""設定變動的兩張表（ADR-0397）：上次看到的樣子，和什麼時候從什麼變成什麼.

- ``environment_seen``：一種設定、一個範圍（哪個人）一列；``items`` 是 JSON，項目 → [值, 名稱]。
- ``environment_changes``：一次變動一列。順序看 ``seq``，不看時間：電腦的時鐘會被調。清掉舊的之後
  號碼不重用；新建的表從當時的毫秒數開始，一定比刪掉的那張大。
- 能不能做什麼的判斷不讀這兩張表。不存路徑，資料夾用指紋認。
- 不掛觸發器：還原只放行認得的，舊版會還原不了新備份。刪對話的路徑自己呼叫 ``forget_strays``。

交易由呼叫端開始與提交；SQL 全部是字面量（禁令 24）。
"""

from __future__ import annotations

import contextlib
import json
import logging
from typing import TYPE_CHECKING, Any, Final, NamedTuple

from pydantic import TypeAdapter

from src.models.environment import ChangeKind, EnvironmentChange, is_value
from src.utils.time_utils import get_current_epoch_ms

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    import aiosqlite

logger = logging.getLogger(__name__)

KEEP_MS: Final = 180 * 24 * 60 * 60 * 1000
MAX_CHANGES: Final = 5_000  # 每個人各自算：一直斷線又連上時不會愈來愈大，也擠不掉別人的
MOST_READ: Final = 1_000  # 說給靈魂時一次最多往回看這麼多筆

_CREATE_SEEN = (
    "CREATE TABLE IF NOT EXISTS environment_seen (kind TEXT NOT NULL, "
    "scope TEXT NOT NULL DEFAULT '', items TEXT NOT NULL, at_ms INTEGER NOT NULL, "
    "PRIMARY KEY (kind, scope))"
)
_CREATE_CHANGES = (
    "CREATE TABLE IF NOT EXISTS environment_changes (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
    "kind TEXT NOT NULL, subject TEXT NOT NULL DEFAULT '', name TEXT NOT NULL DEFAULT '', "
    "person TEXT NOT NULL DEFAULT '', soul TEXT NOT NULL DEFAULT '', "
    "session TEXT NOT NULL DEFAULT '', told TEXT, before TEXT NOT NULL, value TEXT NOT NULL, "
    "by TEXT NOT NULL, since_ms INTEGER NOT NULL, after_ms INTEGER, CHECK (before <> value))"
)
_FIRST_NUMBER = (
    "INSERT INTO sqlite_sequence (name, seq) SELECT 'environment_changes', ? "
    "WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name = 'environment_changes')"
)
_SAVE_SEEN = (
    "INSERT INTO environment_seen (kind, scope, items, at_ms) VALUES (?, ?, ?, ?) "
    "ON CONFLICT (kind, scope) DO UPDATE SET items = excluded.items, at_ms = excluded.at_ms"
)
_ADD = (
    "INSERT INTO environment_changes (kind, subject, name, person, soul, session, told, before, "
    "value, by, since_ms, after_ms) VALUES (:kind, :subject, :name, :person, :soul, :session, "
    ":told, :before, :value, :by, :since_ms, :after_ms)"
)
_DROP_OLD = "DELETE FROM environment_changes WHERE since_ms < ?"
_DROP_EXTRA = (
    "DELETE FROM environment_changes WHERE seq IN (SELECT seq FROM (SELECT seq, ROW_NUMBER() OVER "
    "(PARTITION BY person ORDER BY seq DESC) AS place FROM environment_changes) WHERE place > ?)"
)
_FORGET_STRAYS = (
    "DELETE FROM environment_changes WHERE session <> '' "
    "AND session NOT IN (SELECT id FROM user_sessions)"
)
_FORGET_SOUL = "DELETE FROM environment_changes WHERE soul IN (?, ?)"
_NOT_TOLD = (
    "UPDATE environment_changes SET told = json_set(told, '$.souls', (SELECT json_group_array("
    "value) FROM json_each(told, '$.souls') WHERE value NOT IN (?, ?))) WHERE json_valid(told)"
)
# 項目是「資料夾的指紋 靈魂」
_NEVER_GIVEN = (
    "UPDATE environment_seen SET items = (SELECT json_group_object(key, json(value)) FROM "
    "json_each(items) WHERE substr(key, instr(key, ' ') + 1) NOT IN (?, ?)) "
    "WHERE kind IN ('given', 'shared') AND json_valid(items)"
)
_FORGET_PERSON = "DELETE FROM environment_changes WHERE person = ?"
_FORGET_PERSON_SEEN = "DELETE FROM environment_seen WHERE scope = ?"
_OF_PERSON = (
    "SELECT kind, name, soul, session, before, value, by, since_ms, after_ms "
    "FROM environment_changes WHERE person = ? ORDER BY seq"
)
_RECENT = (
    "SELECT seq, kind, subject, name, person, soul, session, told, before, value, by, since_ms, "
    "after_ms, (SELECT seq FROM sqlite_sequence WHERE name = 'environment_changes') AS latest "
    "FROM environment_changes WHERE person = ? ORDER BY seq DESC LIMIT ?"
)

_ITEMS: Final = TypeAdapter(dict[str, tuple[str, str]])


class Seen(NamedTuple):
    """上次看到的樣子：項目 → (值, 名稱)，和上次比對的時間."""

    items: dict[str, tuple[str, str]]
    at_ms: int
    saved_ms: int = 0  # 這兩個只在記憶體：哪時存的、那時有沒有沒列出來的
    partial: bool = False


async def create_table(db: aiosqlite.Connection) -> None:
    """每次啟動與還原之後：建表；同名但缺欄位的改名留著、另建空的，不讓啟動或還原失敗."""
    cursor = await db.execute("SELECT * FROM pragma_table_info('environment_seen')")
    if _lacks({row[1] for row in await cursor.fetchall()}, ("kind", "scope", "items", "at_ms")):
        await db.execute("DROP TABLE environment_seen")  # 只拿來比，沒有就當第一次看到
    cursor = await db.execute("SELECT * FROM pragma_table_info('environment_changes')")
    if _lacks({row[1] for row in await cursor.fetchall()}, EnvironmentChange.model_fields):
        await db.execute("DROP TABLE IF EXISTS environment_changes_unknown")
        await db.execute("ALTER TABLE environment_changes RENAME TO environment_changes_unknown")
    await db.execute(_CREATE_SEEN)
    await db.execute(_CREATE_CHANGES)
    await db.execute(_FIRST_NUMBER, (get_current_epoch_ms(),))


def _lacks(columns: set[str], wanted: Iterable[str]) -> bool:
    lacking = bool(columns) and not columns.issuperset(wanted)
    if lacking:
        logger.warning("A table of setting changes lacks columns; Touka starts a new one")
    return lacking


async def start(db: aiosqlite.Connection, people: set[str]) -> dict[tuple[ChangeKind, str], Seen]:
    """清掉太久以前的，回上次看到的全部；看不懂的那一列當成沒看過，不會說成剛改的."""
    await db.execute(_DROP_OLD, (get_current_epoch_ms() - KEEP_MS,))
    seen = {}
    for kind, scope, items, at_ms in await db.execute_fetchall(
        "SELECT kind, scope, items, at_ms FROM environment_seen"
    ):
        if scope not in people:  # 範圍現在都是人；帳號不在了，刪的時候沒刪成
            await forget_person(db, scope)
            continue
        try:
            found, known = ChangeKind(kind), _ITEMS.validate_json(items)
        except ValueError:
            continue
        if all(is_value(found, value) for value, _name in known.values()):
            seen[found, scope] = Seen(known, at_ms, at_ms)
    return seen


async def save(
    db: aiosqlite.Connection,
    seen: Mapping[tuple[ChangeKind, str], Seen],
    changes: Iterable[EnvironmentChange],
) -> None:
    """樣子與變動在同一個交易裡寫."""
    looks = [(k, scope, json.dumps(one.items), one.at_ms) for (k, scope), one in seen.items()]
    await db.executemany(_SAVE_SEEN, looks)
    rows = [one.model_dump() | {"told": one.told and one.told.model_dump_json()} for one in changes]
    await db.executemany(_ADD, rows)
    await db.execute(_DROP_EXTRA, (MAX_CHANGES,))


async def forget_strays(db: aiosqlite.Connection) -> None:
    """刪掉對話之後（同一個交易）：只屬於已經不在的對話的一起刪."""
    await db.execute(_FORGET_STRAYS)


async def forget_soul(db: aiosqlite.Connection, names: tuple[str, str], *, gone: bool) -> None:
    """只給這個靈魂的整筆刪；和別人一起要告訴的，把它拿掉。``gone``：連給過它的也忘掉."""
    await db.execute(_FORGET_SOUL, names)
    await db.execute(_NOT_TOLD, names)
    if gone:
        await db.execute(_NEVER_GIVEN, names)


async def forget_person(db: aiosqlite.Connection, person: str) -> None:
    """帳號刪掉了：他的變動，和他的電腦上次的樣子."""
    await db.execute(_FORGET_PERSON, (person,))
    await db.execute(_FORGET_PERSON_SEEN, (person,))


async def recent(db: aiosqlite.Connection, person: str) -> tuple[list[EnvironmentChange], int]:
    """這個人的，由舊到新，和發出過的最大號碼（刪掉的也算）；看不懂的那一列跳過."""
    found, latest = list[EnvironmentChange](), 0
    for row in await db.execute_fetchall(_RECENT, (person, MOST_READ)):
        fields = dict(row)
        latest = fields.pop("latest")
        with contextlib.suppress(ValueError):
            fields["told"] = json.loads(fields["told"]) if fields["told"] else None
            found.append(EnvironmentChange.model_validate(fields))
    return found[::-1], latest


async def of_person(db: aiosqlite.Connection, person: str) -> list[dict[str, Any]]:
    """匯出給本人的：不含資料夾的指紋和要告訴誰."""
    return [dict(row) for row in await db.execute_fetchall(_OF_PERSON, (person,))]
