"""靈魂的形象來源（ADR-0351）：家對話直接掛專案裡的形象程式與圖片.

- 設定、清掉：``PUT``、``DELETE /ui/avatar-source``。只有人類，而且擁有這個靈魂（或人類管理員）；
  靈魂要用正式 ID 寫；專案必須是設的人自己的、在專用空間裡（ADR-0332），過共用專案根閘門
  （``structural=True``）、沒有被別的專案綁著。一個靈魂、一位人類一列，別人設的看不到。
- 讀：``GET /ui/avatar`` 回清單（入口程式、圖片的名稱大小與內容編號、略過的與原因）；``since``
  和現在的版本相同時不給內容。``GET /ui/avatar/image`` 逐張回圖片，名稱要在目前清單裡，``hash``
  不符回 409（畫面重抓清單）；回應不讓瀏覽器猜類型、不快取。
- 每次讀都重新檢查專案（還是那位人類的、還在專用空間），不合格回 409
  ``AVATAR_SOURCE_UNAVAILABLE`` 帶原因；沒設或已失效回 404 ``AVATAR_SOURCE_NOT_SET``。
  根檢查讀到的專案根和結構層檢查用的不同（中間被改過）就拒絕。
- 同時數：清單每人同時一個、圖片每人同時 ``MAX_IMAGE_READS`` 個，滿了 429 ``AVATAR_SOURCE_BUSY``；
  上面的檢查也算在名額裡。
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Annotated, NoReturn

from fastapi import APIRouter, Depends, Query, Response

from src.core.exceptions import ErrorCode, ToukaException
from src.models.avatar import (
    MAX_ID_CHARS,
    AvatarImageInfo,
    AvatarManifest,
    AvatarSkipped,
    AvatarSourceCleared,
    AvatarSourceRequest,  # noqa: TC001
    AvatarSourceView,
)
from src.models.identity import AgentIdentity  # noqa: TC001
from src.services import avatar_source
from src.services.agent_service import agent_service
from src.services.authorization_gateway import require_authenticated
from src.services.avatar_service import MEDIA_TYPES
from src.services.avatar_source import AvatarUnavailableError
from src.services.isolation import project_binding, project_space
from src.services.project_download import NOT_DEDICATED_SPACE
from src.services.project_images import ProjectImageError
from src.services.project_place import PROJECT_ON_COMPUTER, place_of
from src.services.project_root_gate import check_project_root
from src.services.resource_manager import resource_manager
from src.utils import avatar_sources_db
from src.utils.async_db import get_project_root_path, session_service
from src.utils.one_at_a_time import KeyBusyError, OneAtATime
from src.utils.time_utils import get_current_epoch_ms

if TYPE_CHECKING:
    from collections.abc import Awaitable

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/ui", tags=["Avatar"])
_require_authenticated = require_authenticated  # 授權閘道（ADR-0245；Guard #24 認 _require_）

MAX_IMAGE_READS = 4
MAX_NAME_CHARS = 255
HASH_CHARS = 64
_MANIFEST_PER_PERSON = OneAtATime()
_IMAGES_PER_PERSON = OneAtATime(limit=MAX_IMAGE_READS)
_NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
NOT_YOUR_PROJECT = "not_your_project"
FOLDER_MISSING = "folder_missing"
ROOT_REFUSED = "root_refused"
FOLDER_TAKEN = "folder_taken"


def _soul(raw: str) -> str:
    """正式寫法的靈魂 ID；不認得、不是靈魂、用舊前綴寫的一律拒絕."""
    passport = agent_service.identify_agent(raw)
    if not passport or not passport.get("is_toukasoul") or passport.get("agent_id") != raw:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    return raw


def _owner_of(identity: AgentIdentity, raw: str) -> str:
    """人類，而且擁有這個靈魂（或人類管理員）；靈魂、管理員代打、診斷身分不行."""
    soul = _soul(raw)
    if not identity.is_human or not (identity.is_admin_human() or soul in identity.owned_agents):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    return soul


async def _dedicated_root(identity: AgentIdentity, project_id: str, *, reading: bool) -> str:
    """設的人自己的、專用空間裡的專案根；設定時照原因拒絕，讀取時一律說「來源不能用」."""

    def refuse(code: ErrorCode, reason: str | None) -> NoReturn:
        logger.info("Avatar source %r refused for %s (%s)", project_id, identity.agent_id, reason)
        raise ToukaException(
            ErrorCode.AVATAR_SOURCE_UNAVAILABLE if reading else code, reason=reason
        )

    owner = await session_service.get_project_owner(project_id)
    if not owner or owner != identity.agent_id:
        refuse(ErrorCode.AUTH_PERMISSION_DENIED, NOT_YOUR_PROJECT)
    if (await place_of(project_id)).refusal == PROJECT_ON_COMPUTER:
        refuse(ErrorCode.PROJECT_ON_COMPUTER, PROJECT_ON_COMPUTER)
    root_path = await get_project_root_path(project_id)
    scope = await project_binding.project_scope(root_path)
    if scope.kind != "ok":
        reason = NOT_DEDICATED_SPACE if scope.kind == "outside" else scope.reason
        refuse(ErrorCode.VALIDATION_ERROR, reason)
    if not project_space.is_project_folder(scope):
        refuse(ErrorCode.PROJECT_FOLDER_MISSING, FOLDER_MISSING)
    verdict = await check_project_root(project_id, identity, structural=True)
    # 根檢查自己又讀了一次專案根：和上面檢查專用空間用的不是同一個（中間被改過）就不用
    same = root_path is not None and verdict.root == await resource_manager.translate_path(
        root_path
    )
    if verdict.reason or not verdict.root or not same:
        refuse(ErrorCode.AUTH_PERMISSION_DENIED, ROOT_REFUSED)
    if not await project_binding.owns_folder(project_id, scope):
        refuse(ErrorCode.PROJECT_FOLDER_TAKEN, FOLDER_TAKEN)
    return verdict.root


async def _source_root(identity: AgentIdentity, agent: str) -> tuple[str, str, str]:
    """（靈魂, 專案, 專案根）；沒設 404，專案不能用 409."""
    soul = _owner_of(identity, agent)
    source = await avatar_sources_db.get_source(soul, identity.agent_id)
    if source is None:
        raise ToukaException(ErrorCode.AVATAR_SOURCE_NOT_SET)
    root = await _dedicated_root(identity, source.project_id, reading=True)
    return soul, source.project_id, root


async def _limited[T](limit: OneAtATime, identity: AgentIdentity, work: Awaitable[T]) -> T:
    try:
        return await limit.run(identity.agent_id, work)
    except KeyBusyError as exc:
        raise ToukaException(ErrorCode.AVATAR_SOURCE_BUSY) from exc


@router.put("/avatar-source")
async def put_avatar_source(
    req: AvatarSourceRequest, identity: Annotated[AgentIdentity, Depends(_require_authenticated)]
) -> AvatarSourceView:
    """設定（或換掉）這個靈魂的形象來源."""
    soul = _owner_of(identity, req.agent_id)
    await _dedicated_root(identity, req.project_id, reading=False)
    saved = await avatar_sources_db.set_source(
        soul, identity.agent_id, req.project_id, get_current_epoch_ms()
    )
    if saved is None:  # 檢查完到寫入之間專案被刪或換主人
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED, reason=NOT_YOUR_PROJECT)
    logger.warning(
        "AUDIT: %s set the avatar source of %s to project %r",
        identity.agent_id,
        soul,
        req.project_id,
    )
    return AvatarSourceView(
        agent_id=saved.agent_id, project_id=saved.project_id, updated_at=saved.updated_at
    )


@router.delete("/avatar-source")
async def delete_avatar_source(
    identity: Annotated[AgentIdentity, Depends(_require_authenticated)],
    agent: Annotated[str, Query(max_length=MAX_ID_CHARS)],
) -> AvatarSourceCleared:
    """清掉這位人類給這個靈魂設的形象來源."""
    soul = _owner_of(identity, agent)
    removed = await avatar_sources_db.clear_source(soul, identity.agent_id)
    if removed:
        logger.warning("AUDIT: %s cleared the avatar source of %s", identity.agent_id, soul)
    return AvatarSourceCleared(agent_id=soul, removed=removed)


@router.get("/avatar")
async def get_avatar(
    identity: Annotated[AgentIdentity, Depends(_require_authenticated)],
    agent: Annotated[str, Query(max_length=MAX_ID_CHARS)],
    since: Annotated[str | None, Query(max_length=avatar_source.VERSION_CHARS)] = None,
) -> AvatarManifest:
    """形象清單；``since`` 和現在的版本相同時只回版本."""

    async def work() -> AvatarManifest:
        soul, project_id, root = await _source_root(identity, agent)
        try:
            scan = await asyncio.to_thread(avatar_source.scan_avatar, root)
            if since == scan.version:
                return AvatarManifest(
                    agent_id=soul, project_id=project_id, version=scan.version, changed=False
                )
            read = await asyncio.to_thread(avatar_source.read_avatar, root, scan)
        except AvatarUnavailableError as exc:
            raise ToukaException(ErrorCode.AVATAR_SOURCE_UNAVAILABLE, reason=exc.reason) from exc
        return AvatarManifest(
            agent_id=soul,
            project_id=project_id,
            version=scan.version,
            changed=True,
            content=read.content,
            images=[AvatarImageInfo(name=n, size=s, hash=h) for n, s, h in read.images],
            skipped=[AvatarSkipped(name=n, reason=r) for n, r in read.skipped],
        )

    return await _limited(_MANIFEST_PER_PERSON, identity, work())


@router.get(
    "/avatar/image",
    response_class=Response,
    responses={
        200: {
            "description": "圖片本身（不快取、不讓瀏覽器猜類型）",
            "content": {media: {} for media in MEDIA_TYPES},
        }
    },
)
async def get_avatar_image(
    identity: Annotated[AgentIdentity, Depends(_require_authenticated)],
    agent: Annotated[str, Query(max_length=MAX_ID_CHARS)],
    name: Annotated[str, Query(max_length=MAX_NAME_CHARS)],
    image_hash: Annotated[str, Query(alias="hash", max_length=HASH_CHARS)],
) -> Response:
    """清單裡的一張圖；內容編號不符 409（畫面不帶 ``since`` 重抓清單）."""

    async def work() -> Response:
        _soul_id, _project_id, root = await _source_root(identity, agent)
        try:
            image = await asyncio.to_thread(avatar_source.read_listed_image, root, name)
        except AvatarUnavailableError as exc:
            raise ToukaException(ErrorCode.AVATAR_SOURCE_UNAVAILABLE, reason=exc.reason) from exc
        except ProjectImageError as exc:
            raise ToukaException(ErrorCode.AVATAR_IMAGE_NOT_FOUND, reason=exc.reason) from exc
        if image is None:
            raise ToukaException(ErrorCode.AVATAR_IMAGE_NOT_FOUND)
        if image.digest != image_hash:
            raise ToukaException(ErrorCode.AVATAR_IMAGE_CHANGED)
        return Response(content=image.data, media_type=image.media_type, headers=_NO_STORE)

    return await _limited(_IMAGES_PER_PERSON, identity, work())
