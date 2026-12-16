"""測試用：直接放授權清單與送出紀錄、讀回整張表，和一份新標準的判決."""

from __future__ import annotations

import json
from typing import Any

from src.utils import async_db
from src.utils.owner_message import OwnMessage, content_fingerprint

PROJECT = "game"


async def sql(statement: str, args: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    async with async_db.get_async_db() as db:
        cursor = await db.execute(statement, args)
        rows = [dict(row) for row in await cursor.fetchall()]
        await db.commit()
        return rows


async def add_grant(grant_id: str = "g1", **changes: Any) -> None:
    """放一筆有效的；沒指定記號就用那個專案現在的."""
    row: dict[str, Any] = {
        "id": grant_id,
        "project_id": PROJECT,
        "seq": 1,
        "revoked_seq": None,
        "session_only_id": None,
        "created_at": 1000,
        "created_by": "scope-human",
        "source_session_id": "chat",
        "source_node_id": f"{grant_id}-node",
        "source_root_node_id": f"{grant_id}-node",
        "quote": "以後 npm test 不用問",
        "scope_text": "在這個專案跑 npm test",
        "review_model": "test:model",
        "reason": "standing",
        "revoked_at": None,
        "revoked_by": None,
    } | changes
    if "scope_token" not in row:
        tokens = await sql("SELECT scope_token FROM projects WHERE id = ?", (row["project_id"],))
        row["scope_token"] = tokens[0]["scope_token"]
    await sql(
        "INSERT INTO project_review_grants (id, project_id, scope_token, seq, revoked_seq, "
        "session_only_id, created_at, created_by, source_session_id, source_node_id, "
        "source_root_node_id, quote, scope_text, review_model, reason, revoked_at, revoked_by) "
        "VALUES (:id, :project_id, :scope_token, :seq, :revoked_seq, :session_only_id, "
        ":created_at, :created_by, :source_session_id, :source_node_id, :source_root_node_id, "
        ":quote, :scope_text, :review_model, :reason, :revoked_at, :revoked_by)",
        row,  # type: ignore[arg-type]
    )


async def grants() -> dict[str, dict[str, Any]]:
    """整張表（含撤銷的），用編號當鍵."""
    return {row["id"]: row for row in await sql("SELECT * FROM project_review_grants")}


async def add_sent(node_id: str = "u1", seq: int = 100, **changes: Any) -> OwnMessage:
    """放一筆送出紀錄（這個專案現在的世代），回同一則的 ``OwnMessage``."""
    text = changes.pop("text", "以後在這個專案跑 npm test 都不用問我")
    (project,) = await sql("SELECT scope_token FROM projects WHERE id = ?", (PROJECT,))
    row: dict[str, Any] = {
        "session_id": "chat",
        "node_id": node_id,
        "author_user_id": "scope-human",
        "content_sha256": content_fingerprint(text),
        "project_id": PROJECT,
        "scope_token": project["scope_token"],
        "seq": seq,
        "sent_at": 1000,
        "kind": "typed",
        "edit_root_node_id": node_id,
    } | changes
    await sql(
        "INSERT INTO human_sent_messages (session_id, node_id, author_user_id, content_sha256, "
        "project_id, scope_token, seq, sent_at, kind, edit_root_node_id) VALUES (:session_id, "
        ":node_id, :author_user_id, :content_sha256, :project_id, :scope_token, :seq, :sent_at, "
        ":kind, :edit_root_node_id)",
        row,  # type: ignore[arg-type]
    )
    await sql("UPDATE review_seq SET value = MAX(value, ?)", (seq,))
    return OwnMessage(
        node_id, row["edit_root_node_id"], seq, row["project_id"], row["scope_token"], text
    )


def verdict_text(**changes: Any) -> str:
    """新標準的一份完整判決（七個鍵）."""
    return json.dumps(
        {
            "verdict": "allow",
            "reason": "ordinary project work",
            "grant": "none",
            "grant_source": "none",
            "grant_scope": "",
            "grant_session_only": False,
            "revoke": [],
        }
        | changes,
        ensure_ascii=False,
    )


STANDING = {"grant": "standing", "grant_source": "latest", "grant_scope": "在這個專案跑 npm test"}
