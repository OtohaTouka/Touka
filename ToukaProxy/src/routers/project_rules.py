"""專案的「給審查員的規則」（第 22 項 E3，ADR-0340，禁令 70）.

Auto 審查員原本判放行時，另外拿這一欄檢查一次（``auto_reviewer``）；規則只能把放行改成轉人。

- 讀：看得到專案的人都能讀，回應另外說這個人能不能改。
- 存、從 ``AGENTS.md`` 匯入：只有人類的專案主人或人類管理員（管理員代打、靈魂、Debugger 都不行）；
  沒有主人的舊專案只有人類管理員。條件在 ``authorization_gateway.can_edit_project_reviewer_rules``，
  不沿用 ``/projects/save`` 的權限。
- 匯入只回檔案內容給畫面，不存；使用者刪改後按存才寫進欄位。8,000 字只在存的時候擋。
- 看不見的字元（換行與 tab 以外）：存的時候拒收；匯入時拿掉，回拿掉幾個給畫面說明。
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends
from memory_server.utils.no_follow import LinkRefusedError
from memory_server.utils.zone_paths import ZonePathRequiredError
from pydantic import BaseModel, Field

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity  # noqa: TC001
from src.routers.ui_sessions import _can_access_project
from src.services.authorization_gateway import (
    can_edit_project_reviewer_rules,
    require_authenticated,
)
from src.services.project_place import refuse_if_on_computer
from src.services.resource_manager import resource_manager
from src.utils import project_rules_file as rules_file
from src.utils.async_db import session_service
from src.utils.hidden_text import has_hidden_characters, remove_hidden_characters
from src.utils.project_rules_db import (
    MAX_REVIEWER_RULES_CHARS,
    RULES_ALLOWED_SPACING,
    read_reviewer_rules,
    write_reviewer_rules,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/ui", tags=["Project reviewer rules"])
_require_authenticated = require_authenticated  # 授權閘道（ADR-0245；Guard #24 認 _require_）

_PROJECT_NOT_FOUND = "Project not found"
_FILE_ERRORS = {
    rules_file.RULES_FILE_MISSING: ErrorCode.PROJECT_RULES_FILE_MISSING,
    rules_file.RULES_FILE_NOT_FILE: ErrorCode.PROJECT_RULES_FILE_UNREADABLE,
    rules_file.RULES_FILE_TOO_LARGE: ErrorCode.PROJECT_RULES_FILE_TOO_LARGE,
}


class ReviewerRulesView(BaseModel):
    """專案目前的規則；``can_edit``＝這個人能不能存與匯入."""

    rules: str
    can_edit: bool
    max_chars: int


class ReviewerRulesUpdate(BaseModel):
    """要存的規則；只有空白＝清掉."""

    rules: str = Field(max_length=MAX_REVIEWER_RULES_CHARS)


class ReviewerRulesImport(BaseModel):
    """``AGENTS.md`` 的內容（還沒存）.

    ``too_long``＝超過欄位上限，要先刪短才存得進去；``hidden_removed``＝拿掉了幾個看不見的字元。
    """

    text: str
    chars: int
    too_long: bool
    hidden_removed: int


async def _can_edit_rules(caller: AgentIdentity, project_id: str) -> bool:
    owner = await session_service.get_project_owner(project_id)
    return can_edit_project_reviewer_rules(caller, owner)


async def _refuse_unless_editor(caller: AgentIdentity, project_id: str) -> None:
    if not await _can_edit_rules(caller, project_id):
        logger.warning(
            "AUDIT: %s was refused editing reviewer rules of project %r",
            caller.agent_id,
            project_id,
        )
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    if not await session_service.project_exists(project_id):
        raise ToukaException(ErrorCode.SESSION_NOT_FOUND, detail_override=_PROJECT_NOT_FOUND)


@router.get("/projects/{project_id}/reviewer-rules", response_model=ReviewerRulesView)
async def get_reviewer_rules(
    project_id: str,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> ReviewerRulesView:
    """讀專案的規則（看得到專案就能讀）."""
    if not await _can_access_project(identity, project_id):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    rules = await read_reviewer_rules(project_id)
    return ReviewerRulesView(
        rules=rules or "",
        can_edit=await _can_edit_rules(identity, project_id),
        max_chars=MAX_REVIEWER_RULES_CHARS,
    )


@router.put("/projects/{project_id}/reviewer-rules")
async def save_reviewer_rules(
    project_id: str,
    body: ReviewerRulesUpdate,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> dict[str, str]:
    """存專案的規則（人類的專案主人或人類管理員）."""
    await _refuse_unless_editor(identity, project_id)
    if has_hidden_characters(body.rules, allowed=RULES_ALLOWED_SPACING, ignorable=True):
        raise ToukaException(ErrorCode.PROJECT_RULES_HIDDEN_CHARACTERS)
    if not await write_reviewer_rules(project_id, body.rules):
        raise ToukaException(ErrorCode.SESSION_NOT_FOUND, detail_override=_PROJECT_NOT_FOUND)
    logger.info("AUDIT: %s saved reviewer rules of project %r", identity.agent_id, project_id)
    return {"status": "success"}


@router.get("/projects/{project_id}/reviewer-rules/import", response_model=ReviewerRulesImport)
async def import_reviewer_rules(
    project_id: str,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> ReviewerRulesImport:
    """讀專案根目錄的 ``AGENTS.md`` 給畫面（不存）."""
    await _refuse_unless_editor(identity, project_id)
    root = await resource_manager.get_project_path(project_id, identity)
    if not root:
        await refuse_if_on_computer(project_id)
        raise ToukaException(ErrorCode.SESSION_NOT_FOUND, detail_override=_PROJECT_NOT_FOUND)
    try:
        status, data = await asyncio.to_thread(
            resource_manager.read_project_rules_file, root, rules_file.IMPORT_READ_LIMIT_BYTES
        )
    except (LinkRefusedError, ZonePathRequiredError, OSError) as exc:
        raise ToukaException(ErrorCode.PROJECT_RULES_FILE_UNREADABLE) from exc
    if status != rules_file.RULES_FILE_OK:
        raise ToukaException(_FILE_ERRORS[status])
    text, removed = remove_hidden_characters(
        rules_file.decode_rules_file(data), allowed=RULES_ALLOWED_SPACING, ignorable=True
    )
    return ReviewerRulesImport(
        text=text,
        chars=len(text),
        too_long=len(text) > MAX_REVIEWER_RULES_CHARS,
        hidden_removed=removed,
    )
