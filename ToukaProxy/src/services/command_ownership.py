"""一次工具呼叫開的行程屬於誰（ADR-0363）；終端、互審驗證指令與 git 寫入共用."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from src.models.identity import AgentIdentity
from src.services.isolation.profiles import configured_projects_root
from src.services.isolation.project_space import structural_scope
from src.services.running_commands import RUNS_FOR_KEY, TURN_MARK_KEY, command_owner
from src.utils.presence import PARENT_IDENTITY, PARENT_SESSION_ID

if TYPE_CHECKING:
    from pathlib import Path

    from src.services.running_commands import CommandOwner


def shown_in(
    identity: AgentIdentity, ctx: Any, session_id: str | None
) -> tuple[str, str] | None:
    """畫面把這條指令列在哪段對話、看得到哪個靈魂的人才列；子代理的列在派它的那段對話.

    無痕對話的不列（None）：別人打不開那段對話，也查不到它是誰的。
    """
    session = ctx.get(PARENT_SESSION_ID) or session_id
    if not session or ctx.get("incognito"):
        return None
    dispatcher = ctx.get(PARENT_IDENTITY)
    soul = dispatcher if isinstance(dispatcher, AgentIdentity) else identity
    return session, soul.agent_id


def call_owner(
    identity: AgentIdentity,
    ctx: Any,
    session_id: str | None,
    project_id: str | None,
    project_root: Path | None,
    since: int,
) -> CommandOwner:
    """``since`` 要在讀專案之前取；子代理的也算在派它的對話、靈魂與人頭上."""
    space = structural_scope(project_root, configured_projects_root())
    dispatcher = ctx.get(PARENT_IDENTITY)
    person = identity.agent_id if identity.is_human else None  # 除錯頁直接以人的身分執行
    return command_owner(
        identity,
        user_id=ctx.get("human_principal_id") or person,
        asked_by=ctx.get(RUNS_FOR_KEY),
        sessions=(session_id, ctx.get(PARENT_SESSION_ID)),
        project_id=project_id,
        folder=space.name if space.dedicated else None,
        since=since,
        turn_since=ctx.get(TURN_MARK_KEY),
        dispatcher=dispatcher if isinstance(dispatcher, AgentIdentity) else None,
    )
