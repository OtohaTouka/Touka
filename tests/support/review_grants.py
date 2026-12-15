"""測試用：直接放一筆授權清單（產品裡新增在第二批 PR-B2 才有），並讀回整張表."""

from __future__ import annotations

from typing import Any

from src.utils import async_db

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
