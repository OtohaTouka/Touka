"""專案裡的一個檔給網頁用.

- ``file-text``：輸入框的 ``@檔案``，一個文字檔的內容（ADR-0363 PR 6）。
- ``image``：在回覆與檔案清單裡給人看的一張圖（ADR-0386）；每人同時 ``MAX_PICTURE_READS`` 張，
  查權限也算在名額裡，滿了 429 ``PROJECT_IMAGE_BUSY``。

誰能看和專案的 git 畫面相同（看得到專案，而且專案根過得了共用閘門）。不能給的一律 422
``VALIDATION_ERROR``，``reason`` 是 ``missing``、``too_large``、``not_text``（圖是 ``not_image``）
或 ``not_allowed``。
"""

import asyncio
from email.utils import formatdate
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.project_files import ProjectFileText
from src.routers.project_git import readable_root
from src.services.authorization_gateway import require_authenticated
from src.services.project_images import (
    SHOWN_MEDIA_TYPES,
    VERSION_CHARS,
    ProjectImageError,
    read_shown_picture,
)
from src.services.project_text import ProjectTextError, read_project_text
from src.utils.one_at_a_time import KeyBusyError, OneAtATime

router = APIRouter(prefix="/ui/projects", tags=["Project files"])
_require_authenticated = require_authenticated  # 授權閘道（ADR-0245；Guard #24 認 _require_）

MAX_PATH_CHARS = 4096
MAX_PICTURE_READS = 4
PICTURE_VERSION_HEADER = "X-Touka-Image-Version"
LAST_DATE = 32_503_679_999  # 2999 年底：檔案時間可以是任何數字，再後面的 Windows 算不出日期
_PICTURES_PER_PERSON = OneAtATime(limit=MAX_PICTURE_READS)
# svg 裡可以有程式：就算有人直接打開這個網址，也不能在 Touka 的身分下跑、不能往外載入
_PICTURE_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"
    ),
}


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


@router.get(
    "/{project_id}/image",
    response_class=Response,
    responses={
        200: {"description": "圖片本身", "content": {media: {} for media in SHOWN_MEDIA_TYPES}},
        204: {"description": "``since`` 還是現在的版本"},
    },
)
async def get_project_image(
    project_id: str,
    identity: Annotated[AgentIdentity, Depends(_require_authenticated)],
    path: Annotated[str, Query(max_length=MAX_PATH_CHARS)],
    since: Annotated[str | None, Query(max_length=VERSION_CHARS)] = None,
) -> Response:
    """一張給人看的圖，最多 20 MB；版本在標頭，下次帶 ``since`` 來問有沒有換過."""

    async def work() -> Response:
        root = await readable_root(project_id, identity)
        try:
            picture = await asyncio.to_thread(read_shown_picture, root, path, since)
        except ProjectImageError as exc:
            raise ToukaException(ErrorCode.VALIDATION_ERROR, reason=exc.reason) from exc
        if picture is None:
            return Response(status_code=204, headers=_PICTURE_HEADERS)
        about = {
            PICTURE_VERSION_HEADER: picture.version,
            "Last-Modified": formatdate(min(max(picture.modified, 0), LAST_DATE), usegmt=True),
        }
        headers = _PICTURE_HEADERS | about
        return Response(picture.data, headers=headers, media_type=picture.media_type)

    try:
        return await _PICTURES_PER_PERSON.run(identity.agent_id, work())
    except KeyBusyError as exc:
        raise ToukaException(ErrorCode.PROJECT_IMAGE_BUSY) from exc
