"""聊天輸入框的思考強度選單（ADR-0363 PR 7）."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from src.models.effort import EffortLevels
from src.models.identity import AgentIdentity
from src.services.authorization_gateway import require_authenticated
from src.services.effort import levels_for

router = APIRouter(prefix="/ui", tags=["Chat"])
_require_authenticated = require_authenticated  # 授權閘道（ADR-0245；Guard #24 認 _require_）


@router.get("/effort-levels")
def get_effort_levels(
    identity: Annotated[AgentIdentity, Depends(_require_authenticated)],
    model: Annotated[str, Query(max_length=256)],
) -> EffortLevels:
    """這個模型（或靈魂目前用的模型）收哪些等級，低到高；空的就不顯示選單."""
    return EffortLevels(levels=list(levels_for(model, identity)))
