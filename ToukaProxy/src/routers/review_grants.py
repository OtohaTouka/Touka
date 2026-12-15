"""專案的授權清單：看與刪（第二批 PR-B1，ADR-0357）.

審查員從專案主人說過的話記下「以後這類動作不用問」的清單。人在這裡只能看和刪，沒有新增或修改的
端點。

- 看、刪：人類的專案主人或人類管理員（管理員代打、靈魂、Debugger 都不行），和專案的審查規則同一個
  條件。清單是某個人說過的原話，所以看得到專案的其他人也不能看。
- 刪是往嚴的方向，不必當下驗證（ADR-0352 的撤銷類）。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity  # noqa: TC001
from src.models.review_grants import ReviewGrantList
from src.services.authorization_gateway import (
    can_edit_project_reviewer_rules,
    require_authenticated,
)
from src.utils import review_grants_db
from src.utils.async_db import get_async_db, session_service

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/ui", tags=["Project review grants"])
_require_authenticated = require_authenticated  # 授權閘道（ADR-0245；Guard #24 認 _require_）

_GRANT_NOT_FOUND = "Review grant not found"


async def _refuse_unless_manager(caller: AgentIdentity, project_id: str) -> None:
    owner = await session_service.get_project_owner(project_id)
    if not can_edit_project_reviewer_rules(caller, owner):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)


@router.get("/projects/{project_id}/review-grants", response_model=ReviewGrantList)
async def list_review_grants(
    project_id: str,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> ReviewGrantList:
    """這個專案現在有效的清單，新的在前."""
    await _refuse_unless_manager(identity, project_id)
    async with get_async_db() as db:
        return ReviewGrantList(grants=await review_grants_db.list_current(db, project_id))


@router.delete("/projects/{project_id}/review-grants/{grant_id}")
async def delete_review_grant(
    project_id: str,
    grant_id: str,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> dict[str, str]:
    """刪掉一筆：之後的審查看不到它，同一則原話也不能再當依據."""
    await _refuse_unless_manager(identity, project_id)
    async with get_async_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        if not await review_grants_db.revoke_one(db, project_id, grant_id, identity.agent_id):
            raise ToukaException(ErrorCode.SESSION_NOT_FOUND, detail_override=_GRANT_NOT_FOUND)
        await db.commit()
    logger.info(
        "AUDIT: %s revoked review grant %r of project %r", identity.agent_id, grant_id, project_id
    )
    return {"status": "success"}
