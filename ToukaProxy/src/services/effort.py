"""這段對話選得了哪些思考強度（ADR-0363 PR 7）：看的是真正送出去的那個模型."""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.models.identity import AgentIdentity
from src.services.agent_service import agent_service
from src.services.authorization_gateway import can_drive_soul
from src.services.custom_model_service import custom_model_service
from src.services.dispatchers.route_family import effort_levels
from src.services.model_manager import model_manager
from src.utils.brain_persistence import get_active_brain

if TYPE_CHECKING:
    from collections.abc import Sequence


def levels_for(model: str, caller: AgentIdentity) -> Sequence[str]:
    """選單能列的等級，低到高；廠商不收、認不出、不是自己的靈魂都是空的."""
    return effort_levels(_sent_model(model, caller))


def _sent_model(model: str, caller: AgentIdentity) -> str | None:
    """選單上的名字 → 送給廠商的模型；靈魂看目前在用的，自訂模型看它的基礎模型."""
    target = agent_service.identify_model_target(model) or {}
    if target.get("is_toukasoul"):
        soul = AgentIdentity(agent_id=target["agent_id"])
        brain = get_active_brain(soul) if can_drive_soul(caller, soul) else None
        return model_manager.request_model_name(brain) if brain else None
    if target.get("is_custom"):
        named = AgentIdentity(agent_id=model, agent_role="Base")  # 和 CustomModelLayer 同一種找法
        return custom_model_service.get_model_data(named)[1].get("base_model")
    return model
