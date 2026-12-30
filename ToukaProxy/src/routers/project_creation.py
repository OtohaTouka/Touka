"""按一個鈕開新專案（ADR-0395）：在專用空間建一個新資料夾並登記."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.projects import NewFolderProject, ProjectCreated
from src.services import project_creation
from src.services.authorization_gateway import require_authenticated, require_fresh_now

router = APIRouter(prefix="/ui/projects", tags=["UI Sessions"])
_require_authenticated = require_authenticated  # 授權閘道（ADR-0245；Guard #24 認 _require_）


@router.post("/new-folder")
async def create_in_new_folder(
    wanted: NewFolderProject,
    request: Request,
    identity: Annotated[AgentIdentity, Depends(_require_authenticated)],
) -> ProjectCreated:
    """在專用空間建一個新資料夾並登記成專案；主人是按下去的這個人，每次都要當下驗證.

    名稱不能用是 422（``new_folder_name``）；已經有了是 409 ``PROJECT_FOLDER_EXISTS``；現在不能建是
    409 ``PROJECT_FOLDER_NOT_CREATED`` 帶 ``reason``。能不能建先問 ``GET /ui/settings/workspace``。
    """
    if not identity.is_human:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    await project_creation.check(wanted.folder)
    await require_fresh_now(request)
    return await project_creation.create(identity, wanted)
