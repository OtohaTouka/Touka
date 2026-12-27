"""輸入框的 ``@檔案``：讀專案裡一個文字檔的內容（ADR-0363 PR 6）.

誰能看和專案的 git 畫面相同（看得到專案，而且專案根過得了共用閘門）。不能附的一律 422
``VALIDATION_ERROR``，``reason`` 是 ``missing``、``too_large``、``not_text`` 或 ``not_allowed``。
"""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.project_files import ProjectFileText
from src.routers.project_git import readable_root
from src.services.authorization_gateway import require_authenticated
from src.services.project_text import ProjectTextError, read_project_text

router = APIRouter(prefix="/ui/projects", tags=["Project files"])
_require_authenticated = require_authenticated  # 授權閘道（ADR-0245；Guard #24 認 _require_）

MAX_PATH_CHARS = 4096


@router.get("/{project_id}/file-text")
async def get_file_text(
    project_id: str,
    identity: Annotated[AgentIdentity, Depends(_require_authenticated)],
    path: Annotated[str, Query(max_length=MAX_PATH_CHARS)],
) -> ProjectFileText:
    """一個檔的全文，最多 64 KB."""
    root = await readable_root(project_id, identity)
    try:
        text = await asyncio.to_thread(read_project_text, root, path)
    except ProjectTextError as exc:
        raise ToukaException(ErrorCode.VALIDATION_ERROR, reason=exc.reason) from exc
    return ProjectFileText(path=path, text=text)
