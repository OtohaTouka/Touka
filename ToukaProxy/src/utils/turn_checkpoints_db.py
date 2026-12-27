"""回合存檔點的存取（A1，ADR-0364）：網頁持久對話做到一半的一輪，跨重啟留得下來.

- 一輪一列，鍵是（對話, 助理節點）。``token`` 是開始那一輪時產生的：同一個節點重送時新的一輪蓋掉
  舊列，被取代的舊 producer 晚到的寫入與刪除比不到 token，動不到新的那一輪。
- 新增只在 ``open_checkpoint``（網頁由 ``admit_ui_stream``、心跳由 ``open_pulse_checkpoint``
  呼叫）；之後只改不增，對話被刪之後晚到的寫入不會把列寫回來。
- 刪對話的觸發器一起刪（涵蓋所有刪對話的路徑）；還原失效時整張表換成自己建的空表。
- 不寫進對話樹：版本不變、不算剪裁點；重開時、或結束後沒有人存，才由
  ``SessionService.merge_turn_checkpoint`` 合併。

交易由呼叫端開始與提交；這裡的 SQL 全部是字面量（禁令 24）。對外一律經 ``SessionService``。
"""

from __future__ import annotations

import json
import logging
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from src.utils.time_utils import get_current_epoch_ms

if TYPE_CHECKING:
    import aiosqlite

    from src.models.session_persistence import PersistedStreamAdmission

logger = logging.getLogger(__name__)

_CREATE_TABLE = (
    "CREATE TABLE IF NOT EXISTS turn_checkpoints ("
    "session_id TEXT NOT NULL, assistant_node_id TEXT NOT NULL, token TEXT NOT NULL, "
    "user_parent_id TEXT NOT NULL, requester_id TEXT NOT NULL, owner_user_id TEXT, agent_id TEXT, "
    "scope_version INTEGER NOT NULL, model_name TEXT NOT NULL, began INTEGER NOT NULL DEFAULT 0, "
    "started_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, "
    "content TEXT NOT NULL DEFAULT '', node_fields TEXT NOT NULL DEFAULT '{}', "
    "PRIMARY KEY (session_id, assistant_node_id))"
)
# 刪對話時一起刪；登記在 sent_messages_db.KNOWN_TRIGGERS，還原失效時由 forget_all 重建
_CREATE_TRIGGER = (
    "CREATE TRIGGER IF NOT EXISTS turn_checkpoints_follow_session "
    "AFTER DELETE ON user_sessions BEGIN "
    "DELETE FROM turn_checkpoints WHERE session_id = OLD.id; END"
)
DROP_TRIGGER: Final = "DROP TRIGGER IF EXISTS turn_checkpoints_follow_session"
_OPEN = (
    "INSERT OR REPLACE INTO turn_checkpoints (session_id, assistant_node_id, token, "
    "user_parent_id, requester_id, owner_user_id, agent_id, scope_version, model_name, began, "
    "started_at, updated_at, content, node_fields) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, '', '{}')"
)
_BEGIN = (
    "UPDATE turn_checkpoints SET began = 1, updated_at = ? "
    "WHERE session_id = ? AND assistant_node_id = ? AND token = ?"
)
_PROGRESS = (
    "UPDATE turn_checkpoints SET content = ?, node_fields = ?, updated_at = ? "
    "WHERE session_id = ? AND assistant_node_id = ? AND token = ?"
)
_DISCARD = (
    "DELETE FROM turn_checkpoints WHERE session_id = ? AND assistant_node_id = ? AND token = ?"
)
_ALL = "SELECT * FROM turn_checkpoints ORDER BY started_at DESC"
_OF_SESSION = "SELECT assistant_node_id, token FROM turn_checkpoints WHERE session_id = ?"
# ``node_fields`` 裡的記號：內容已經定稿，合併時照寫、不再標被打斷（合併時拿掉，不進節點）
SETTLED: Final = "settled"
# 照原樣讀出來的欄位（began、node_fields 另外轉）
_PLAIN_COLUMNS: Final = (
    "session_id",
    "assistant_node_id",
    "token",
    "user_parent_id",
    "requester_id",
    "owner_user_id",
    "agent_id",
    "scope_version",
    "model_name",
    "started_at",
    "content",
)


@dataclass(frozen=True)
class CheckpointRow:
    """一列存檔點；``node_fields`` 讀不懂時是 None（合併時丟掉）."""

    session_id: str
    assistant_node_id: str
    token: str
    user_parent_id: str
    requester_id: str
    owner_user_id: str | None
    agent_id: str | None
    scope_version: int
    model_name: str
    began: bool
    started_at: int
    content: str
    node_fields: dict[str, Any] | None


async def create_table(db: aiosqlite.Connection) -> None:
    """每次啟動建表；``user_sessions`` 在才建觸發器（舊備份可能缺這張表，留給正常啟動建）."""
    await db.execute(_CREATE_TABLE)
    cursor = await db.execute("PRAGMA table_info(user_sessions)")
    if await cursor.fetchone() is not None:
        await db.execute(_CREATE_TRIGGER)


async def open_checkpoint(
    db: aiosqlite.Connection,
    session: dict[str, Any],
    admission: PersistedStreamAdmission,
    requester_id: str,
    model_name: str,
) -> str | None:
    """開始一輪時建一列，回傳 token；寫不進去就退回這裡寫的、回 None，這一輪照常開始."""
    token = secrets.token_hex(16)
    now = get_current_epoch_ms()
    await db.execute("SAVEPOINT turn_checkpoint")
    try:
        await db.execute(
            _OPEN,
            (
                session["id"],
                admission.assistant_node_id,
                token,
                admission.user_parent_id,
                requester_id,
                session.get("owner_user_id"),
                session.get("agent_id"),
                session["session_scope_version"],
                model_name,
                now,
                now,
            ),
        )
    except Exception:
        logger.warning("The turn checkpoint was not opened; the turn starts anyway", exc_info=True)
        await db.execute("ROLLBACK TO turn_checkpoint")
        token = None
    await db.execute("RELEASE turn_checkpoint")
    return token


async def mark_began(
    db: aiosqlite.Connection, session_id: str, assistant_node_id: str, token: str
) -> None:
    """基底驗過、開始生成了；沒開始的列重開時直接丟."""
    await db.execute(_BEGIN, (get_current_epoch_ms(), session_id, assistant_node_id, token))


async def save_progress(
    db: aiosqlite.Connection,
    session_id: str,
    assistant_node_id: str,
    token: str,
    content: str,
    node_fields: dict[str, Any],
) -> None:
    """寫到目前的文字與節點欄位（只改，不增）."""
    await db.execute(
        _PROGRESS,
        (
            content,
            json.dumps(node_fields, ensure_ascii=False, allow_nan=False),
            get_current_epoch_ms(),
            session_id,
            assistant_node_id,
            token,
        ),
    )


async def discard(
    db: aiosqlite.Connection, session_id: str, assistant_node_id: str, token: str
) -> None:
    """刪掉自己這一輪的列（token 不同就不動）."""
    await db.execute(_DISCARD, (session_id, assistant_node_id, token))


async def follow_save(db: aiosqlite.Connection, session: dict[str, Any]) -> None:
    """存對話的同一個交易：那一則已經在對話裡，不論誰存的，它的存檔點都刪掉.

    所以同一則不會存兩次，存過又被刪掉的也不會再接回來。
    """
    cursor = await db.execute(_OF_SESSION, (session["id"],))
    for node_id, token in await cursor.fetchall():
        if node_id in session["messages"]["messages"]:
            await discard(db, session["id"], node_id, token)


def _node_fields(raw: str) -> dict[str, Any] | None:
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


async def all_checkpoints(db: aiosqlite.Connection) -> list[CheckpointRow]:
    """全部的列，新的先（同一個 user 底下有兩列時，新的先合進去，舊的當成另一個版本）."""
    cursor = await db.execute(_ALL)
    return [
        CheckpointRow(
            **{name: row[name] for name in _PLAIN_COLUMNS},
            began=bool(row["began"]),
            node_fields=_node_fields(row["node_fields"]),
        )
        for row in await cursor.fetchall()
    ]


async def forget_all(db: aiosqlite.Connection) -> None:
    """還原失效：備份帶回來的半截內容一律不信，整張表與觸發器換成自己建的.

    觸發器掛在 ``user_sessions`` 上，刪表不會帶走它；同名的舊觸發器不先刪，
    重建時看到同名的就不建了。不靠呼叫端先刪。
    """
    await db.execute(DROP_TRIGGER)
    await db.execute("DROP TABLE IF EXISTS turn_checkpoints")
    await create_table(db)
