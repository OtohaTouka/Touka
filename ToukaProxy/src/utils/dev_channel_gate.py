"""開發者通道誰能用（ADR-0335）.

條件全在這裡；只看伺服器設定的 ctx 欄位與請求的 model／無痕旗標，不讀客戶端標頭（禁令 16）。
比照 ``local_bridge_gate``，但不要求有人在場（心跳照樣能用），允許子代理（換成派它的靈魂）。
擁有者與「是不是正式靈魂」由呼叫端注入，這裡是純函式（禁令 18）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from src.models.identity import SYSTEM_AGENT_IDS, AgentIdentity
from src.utils.mcp_request_identity import GROUP_MEMBER_FLAG, is_group_model
from src.utils.presence import PARENT_IDENTITY

if TYPE_CHECKING:
    from collections.abc import Callable

    from src.models.dev_channel import DevChannelState


def conversation_excluded(ctx: Any, *, request_model: str | None, request_incognito: bool) -> bool:
    """無痕、群聊、SNS 的對話一律不給用、不記失敗。"""
    return (
        request_incognito
        or bool(ctx.get("incognito"))
        or is_group_model(request_model)
        or bool(ctx.get(GROUP_MEMBER_FLAG))
        or bool(ctx.get("sns_source"))
    )


def _soul_of(ctx: Any) -> AgentIdentity | None:
    """這一輪是替哪個靈魂做事：子代理是派它的靈魂；管理員代打、人類、系統身分都不算。"""
    if ctx.get("subagent_run"):
        candidate = None if ctx.get("subagent_read_only") else ctx.get(PARENT_IDENTITY)
    elif ctx.get("is_toukasoul"):
        candidate = ctx.get("identity")
        if isinstance(candidate, AgentIdentity) and candidate.agent_id != ctx.get("agent_id"):
            candidate = None
    else:
        candidate = None
    if (
        not isinstance(candidate, AgentIdentity)
        or candidate.is_human
        or candidate.human_role is not None
        or candidate.agent_id in SYSTEM_AGENT_IDS
    ):
        return None
    return candidate


def channel_soul(
    ctx: Any,
    *,
    request_model: str | None,
    request_incognito: bool,
    state: DevChannelState,
    is_soul: Callable[[str], bool],
    owner_ok: Callable[[AgentIdentity, str], bool],
) -> AgentIdentity | None:
    """能用時回那個靈魂的身分，不能用回 None。

    在場的人（``human_principal_id``）有值時必須就是打開開關的管理員：任何管理員在前景和別人的
    靈魂對話時 ctx 身分會換成純靈魂身分，只有這個欄位分得出是誰。沒有值（心跳）照樣放行。
    """
    enabler = state.enabled_by
    if not state.enabled or not enabler:
        return None
    if conversation_excluded(ctx, request_model=request_model, request_incognito=request_incognito):
        return None
    soul = _soul_of(ctx)
    principal = ctx.get("human_principal_id")
    if soul is None or (principal and principal != enabler):
        return None
    if not is_soul(soul.agent_id) or not owner_ok(soul, enabler):
        return None
    return soul
