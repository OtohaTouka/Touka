"""UI 會話與專案管理路由 (UI Sessions & Projects Router).

負責處理前端對話會話的儲存、檢索、家會話設定，以及專案結構與工作區設定管理。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request  # noqa: TC002
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from fastapi.routing import APIRoute
from memory_server.services.mission_manager import (
    DISPATCH_AGENT_ID,
    ConversationKeyError,
    MissionBookUnreadableError,
    MissionManager,
    is_valid_conversation_key,
)
from memory_server.utils.no_follow import LinkRefusedError
from memory_server.utils.zone_paths import ZoneSegmentError
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from src.config import DEFAULT_WORKSPACE_ROOT
from src.core.exceptions import ErrorCode, ToukaException
from src.models.history import TreeHistory
from src.models.identity import SYSTEM_AGENT_IDS, AgentIdentity  # noqa: TC001
from src.models.project_local_folders import (
    LeavingTouka,
    NoDownload,
    ProjectPlaceView,  # noqa: TC001
    ProjectPlaceWish,  # noqa: TC001
)
from src.models.session_activity import (
    ACTIVITY_GOAL_CHARS,
    ACTIVITY_LABEL_CHARS,
    BackgroundActivity,
    BackgroundCommandsResponse,
    FinishedActivity,
    RunningSubagentActivity,
    SessionActivityResponse,
)
from src.models.session_persistence import (
    AbsentSessionSnapshot,
    BufferedStreamState,
    FailedResult,
    MessagePatch,  # noqa: TC001 — SessionModel 的欄位型別，執行時要在
    PresentSessionSnapshot,
    SavedResult,
    SessionChanges,
    SessionContentError,
    SessionDocument,
    SessionSaveResponse,
    SessionSnapshotResponse,  # noqa: TC001 — FastAPI resolves the return annotation at runtime.
    SessionStreamStateResponse,
    SoulCopyView,
    UnknownResult,
)
from src.models.task_list import TaskListResponse
from src.routers.subagent_runs import subagent_visible
from src.services import (
    background_commands,
    mission_boards,
    project_download,
    project_workspaces,
    recall_service,
    soul_copies,
    soul_prelude_service,
)
from src.services.activity_registry import activity_registry
from src.services.after_turn import after_turn
from src.services.agent_service import agent_service
from src.services.authorization_gateway import (
    can_access_session,
    require_admin_authority,
    require_authenticated,
    require_fresh_now,
)
from src.services.autonomy import autonomy_service
from src.services.away_permits import away_permits
from src.services.chat_trim_wait import closing_saves
from src.services.hooks.lifecycle import notify_config_change
from src.services.identity_router import get_verified_identity
from src.services.isolation import profiles, project_binding, project_space
from src.services.local_folder_recheck import look_again, look_again_soon, taken_from_project
from src.services.process_registry import process_registry, terminate_processes
from src.services.project_place import refuse_if_on_computer
from src.services.project_root_gate import OUTSIDE_WORKSPACE
from src.services.resource_manager import resource_manager
from src.services.rhythm_service import rhythm_service
from src.services.running_commands import running_commands, session_scope
from src.services.stream_buffer_service import stream_buffer_service
from src.services.subagent_registry import subagent_registry
from src.utils import avatar_sources_db, away_permits_db, project_folders_db
from src.utils.activity_visibility import agent_visibility, record_agent
from src.utils.async_db import (
    PLACEHOLDER_PROJECT_ID,
    SessionPersistenceError,
    forget_project_avatar_sources,
    get_async_db,
    get_project_root_path,
    get_system_setting,
    session_service,
    set_system_setting,
)
from src.utils.auth_mode import (  # noqa: TC001
    AuthMode,
    authorize_auth_mode,
    normalize_auth_mode,
    raises_auth_mode,
)
from src.utils.history_manager import count_rounds_from_linear, get_linear_messages_from_tree
from src.utils.mcp_request_identity import is_group_model
from src.utils.message_patch import apply_patch
from src.utils.review_grants_db import FOLDER_CHANGED, PROJECT_DELETED, revoke_project
from src.utils.sent_messages_db import PROJECT_INTERNAL_COLUMNS, scope_for_write
from src.utils.task_list_events import task_list_view
from src.utils.temp_file_response import TempFileResponse
from src.utils.time_utils import get_current_epoch, get_current_epoch_ms
from src.utils.touka_dirs import SCAN_LIMIT

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/ui", tags=["UI Sessions"])
_MS_PER_SECOND = 1000
# 刪除閘回的錯誤碼：檢查之後才變成舊家時照樣回「交接完成前不能刪」（ADR-0306）
_OLD_HOME_NOT_DELETABLE_ID = ToukaException(ErrorCode.SESSION_OLD_HOME_NOT_DELETABLE).error_id

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from starlette.responses import Response

    from src.models.task_list import TaskListView
    from src.utils.async_db import SessionBinding


class SessionPersistenceRoute(APIRoute):
    """只收斂新保存入口的驗證錯誤；既有其他 UI 錯誤契約保持。"""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        """把新保存路由的輸入驗證錯誤映射為固定安全錯誤。"""
        handler = super().get_route_handler()

        async def safe_handler(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError:
                raise ToukaException(ErrorCode.VALIDATION_ERROR) from None

        return safe_handler


persistence_router = APIRouter(
    prefix="/sessions", tags=["UI Sessions"], route_class=SessionPersistenceRoute
)


# Grandfather Batch-2 fix: session/project/settings management requires authentication
# Require any valid authenticated identity to access session/project data.
_require_authenticated = require_authenticated


# DA4-followup: global system-setting writes require admin.
#
# Any authenticated user could otherwise repoint where the server
# reads project files (workspace root).
_require_admin_role = require_admin_authority


_can_access_session = can_access_session  # ADR-0245 修補：共用授權閘道


def _is_registered_agent(candidate_id: str) -> bool:
    """指派防護的名冊判定：``candidate_id`` 是否為真 agent（soul/custom/group/registry）。

    參數刻意為裸字串而非 AgentIdentity——它是「待判定的候選標籤」（可能是裸模型
    id、根本不是身分），判定結果才決定要不要進入身分防護。save_session 的「不得把
    session 掛到別人 agent 名下」檢查只對真 agent 有意義；裸模型 id（如
    ``gemini-2.5-flash``）是顯示標籤而非身分指派，一律放行——否則 normal 使用者的
    模型對話永遠 403（ui_sessions.db 長年空白的成因之一）。
    名冊不可用時 fail-closed 回 True（當作 agent、維持嚴格防護）。
    """
    try:
        return any(a.get("id") == candidate_id for a in agent_service.get_all_agents())
    except Exception:
        logger.exception("Agent registry unavailable; failing closed for %s", candidate_id)
        return True


async def _can_access_project(caller: AgentIdentity, project_id: str | None) -> bool:
    """DA3-follow-up: READ scope for a project — derived from its sessions.

    Projects have no owner column; a project is owned by whoever owns its
    sessions' agents. admin/Debugger see all; otherwise the caller must own at
    least one agent with a session in the project. Projects with no sessions
    have no derivable owner, so are readable only by admin/Debugger.
    """
    if caller.is_admin_or_debugger():
        return True
    if not project_id:
        return False
    # ADR-0107: explicit human owner takes precedence (owner-scoped access).
    owner = await session_service.get_project_owner(project_id)
    if owner:
        return caller.is_human and caller.agent_id == owner
    # Ownerless (legacy/pre-ADR-0107) → fall back to session-derived ownership.
    agent_ids = await session_service.get_project_agent_ids(project_id)
    return any(_can_access_session(caller, aid) for aid in agent_ids)


async def _can_modify_project(caller: AgentIdentity, project_id: str | None) -> bool:
    """WRITE scope for a project (save/delete).

    Explicit owner (ADR-0107) takes precedence; otherwise session-derived. A
    brand-new (not-yet-persisted) project is creatable by any authenticated
    caller, but an EXISTING ownerless + sessionless project is a legacy/orphaned
    row with no derivable owner → admin/Debugger only.

    E-fix: the old `if not agent_ids: return True` also fired for an existing
    orphan, letting any user modify/DELETE it (and NULL other users' session
    links). It now only allows a not-yet-persisted id (a genuine create).
    """
    if caller.is_admin_or_debugger():
        return True
    if not project_id:
        return True
    owner = await session_service.get_project_owner(project_id)
    if owner:
        return caller.is_human and caller.agent_id == owner
    agent_ids = await session_service.get_project_agent_ids(project_id)
    if agent_ids:
        return any(_can_access_session(caller, aid) for aid in agent_ids)
    # No explicit owner and no sessions: allow only when creating a NEW project
    # (id not yet in the DB). An existing orphan is admin/Debugger only (above).
    return not await session_service.project_exists(project_id)


async def _refuse_unless_mine(allowed: bool, identity: AgentIdentity, project_id: str) -> None:
    """不可以就 403；專案其實是他的（剛才那次讀不到主人）就放行，還是讀不到請他再試（ADR-0378）."""
    if allowed:
        return
    now = await project_workspaces.now_of(project_id)
    if now is None or now.owner is None or now.owner != project_workspaces.person_of(identity):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)


_ROOT_REFUSED = (
    "Project root_path must be inside the workspace root and outside the folders Touka protects."
)
_ROOT_CHECK_UNFINISHED = (
    "Touka could not finish checking this project root (too many folders, a folder it cannot "
    "read, or the check is still running). Try again shortly, or choose a smaller folder."
)


async def _project_root_problem(caller: AgentIdentity, root_path: str | None) -> str | None:
    """[A-fix] 專案 root_path 必須位於工作區 jail 之內 (path-disclosure 防護)；回不能用的原因.

    save_project 原樣存任意 root_path、get_project_files 直接掃描之，使非 admin 可
    把專案指向主機任一目錄再枚舉其檔案樹。本述詞把專案根目錄收斂在設定的
    workspace_root 之下 (SSOT: resource_manager.is_within_workspace)。

    admin/Debugger 放行 (受信任，且 workspace_root 設定本就由其掌控)——與
    `_can_access_project` / `_can_modify_project` 的 admin/Debugger bypass 一致。

    其他人另外不能用 Touka 保護的地方（設定與 hooks、資料、程式碼；ADR-0292），
    判定與專案檔案工具相同（``profiles.project_root_reason``：受保護的位置，或檢查沒做完）。
    """
    if caller.is_admin_or_debugger():
        return None
    if not await resource_manager.is_within_workspace(root_path or ""):
        return OUTSIDE_WORKSPACE
    target = Path(await resource_manager.translate_path(root_path or ""))
    return await profiles.project_root_reason(target, profiles.current_layout())


async def _project_root_allowed(caller: AgentIdentity, root_path: str | None) -> bool:
    """``_project_root_problem`` 沒有原因時才可以."""
    return await _project_root_problem(caller, root_path) is None


async def _check_project_root(caller: AgentIdentity, root_path: str | None) -> None:
    """登記與下載專案時檢查根目錄；不行就回 422 並說明原因（檢查沒做完和受保護的位置分開說）."""
    problem = await _project_root_problem(caller, root_path)
    if problem is not None:
        raise ToukaException(
            ErrorCode.VALIDATION_ERROR,
            detail_override=_ROOT_CHECK_UNFINISHED if problem == SCAN_LIMIT else _ROOT_REFUSED,
            reason=problem,
        )


# Pydantic schema for parsing requests
class SessionModel(BaseModel):
    """會話資料模型，包含對話樹、元數據與關聯 Agent。"""

    id: str
    title: str
    messages: dict[str, Any] | None = None
    message_patch: MessagePatch | None = None  # 和 messages 剛好帶一個（ADR-0387）
    updatedAt: int
    is_home: bool | None = None
    home_for_agent: AgentIdentity | None = None  # Identity SSOT
    agent_id: AgentIdentity | None = None  # Identity SSOT
    project_id: str | None = None
    active_skills: list[str] = Field(default_factory=list)
    active_mcp_servers: list[str] = Field(default_factory=list)
    context_summary: str | None = None
    revision: str | None = None
    # HITL 模式（hitl-unification H1；ADR-0246 三模式）：AuthSwitcher 的選擇經此持久化到
    # user_sessions.auth_level（工具閘門 ToolLayer 的 SSOT）。None＝本次不變更（upsert
    # 保留舊值、新建落 DB 預設 'Manual'）。只收新名稱；Auto／YOLO 另經 save 的模式授權。
    auth_level: AuthMode | None = None

    @model_validator(mode="after")
    def validate_changes(self) -> SessionModel:
        """將保存專屬型別檢查留在 request validation 邊界，避免原輸入進 error log。"""
        if (self.messages is None) == (self.message_patch is None):
            raise SessionContentError
        self.to_changes()
        return self

    def to_changes(self) -> SessionChanges:
        """家欄位只由 set_home 改動；auth_level 的 None 表示保留。"""
        fields = self.model_fields_set - {
            "id", "revision", "is_home", "home_for_agent", "message_patch",
        }
        if self.auth_level is None:
            fields.discard("auth_level")
        return SessionChanges(**{name: getattr(self, name) for name in fields})

    @field_validator("messages", mode="before")
    @classmethod
    def ensure_tree_format(cls, v: Any) -> Any:
        """沿 TreeHistory 將扁平列表轉成 JSON 樹，既有樹保留原始欄位。"""
        if isinstance(v, list):
            return TreeHistory.from_flat_list(v).model_dump(mode="json", exclude_unset=True)
        TreeHistory.model_validate(v)
        return v

    @field_validator("updatedAt", mode="before")
    @classmethod
    def ensure_int_timestamp(cls, v: Any) -> int:
        """確保更新時間為整數時間戳。"""
        if isinstance(v, int):
            return v
        if isinstance(v, (str, float)):
            with contextlib.suppress(ValueError, TypeError):
                return int(float(v))
        msg = "updatedAt must be a valid integer timestamp"
        raise ValueError(msg)


class ProjectModel(BaseModel):
    """專案元數據模型。"""

    id: str
    name: str
    root_path: str
    description: str | None = ""
    updatedAt: int | None = None
    place: ProjectPlaceWish | None = Field(
        default=None,
        description="資料夾在哪裡（ADR-0378）。專案主人每次存都帶：seen 來自 GET …/place，"
        "新專案是 null；別的管理員、沒有主人的專案不帶。放在電腦上時 root_path 送空的",
    )

    @model_validator(mode="after")
    def _one_place(self) -> ProjectModel:
        if self.place and (self.place.to == "touka") != bool(self.root_path.strip()):
            msg = "root_path is for a folder in Touka, and place.folders for the computer"
            raise ValueError(msg)
        return self

    @field_validator("updatedAt", mode="before")
    @classmethod
    def ensure_int_timestamp(cls, v: Any) -> int:
        """確保專案更新時間為整數時間戳，若無則核發當前時間。"""
        if v is None:
            return int(get_current_epoch() * 1000)
        if isinstance(v, int):
            return v
        with contextlib.suppress(ValueError, TypeError):
            return int(float(v))
        return int(get_current_epoch() * 1000)


class SetHomeRequest(BaseModel):
    """設定會話為家請求模型。"""

    session_id: str
    agent_id: AgentIdentity  # Identity SSOT
    is_home: bool


@router.get("/sessions")
async def list_sessions(
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> list[dict[str, Any]]:
    """Retrieve chat sessions the caller may access, sorted by updatedAt desc."""
    try:
        sessions = await session_service.get_all_sessions()
    except SessionPersistenceError:
        raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None
    accessible = []
    for s in sessions:
        if _can_access_session(identity, s.get("agent_id"), s.get("owner_user_id")):
            s.pop("owner_user_id", None)  # internal authz field — not exposed to clients
            s.pop("session_scope_version", None)
            accessible.append(s)
    return accessible


@router.get("/sessions/{session_id}")
async def get_session(
    session_id: str,
    snapshot: bool = False,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> dict[str, Any] | SessionSnapshotResponse:
    """Retrieve a specific chat session by its ID."""
    try:
        current = await session_service.read_persistence_snapshot(session_id, identity)
    except SessionPersistenceError:
        raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None
    session = current.session
    if session is None:
        if snapshot:
            return AbsentSessionSnapshot(exists=False, revision=current.revision, session=None)
        raise ToukaException(ErrorCode.SESSION_NOT_FOUND)
    if not _can_access_session(identity, session.get("agent_id"), session.get("owner_user_id")):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    public = {
        key: value
        for key, value in session.items()
        if key not in {"owner_user_id", "session_scope_version"}
    }
    public["is_home"] = bool(public["is_home"])
    if snapshot:
        return PresentSessionSnapshot(
            exists=True, revision=current.revision, session=SessionDocument(**public)
        )
    return {
        **public,
        "revision": current.revision,
        "round_count": count_rounds_from_linear(get_linear_messages_from_tree(public["messages"])),
    }


async def _current_home(soul: AgentIdentity) -> dict[str, Any] | None:
    """設家前的現任家（搬它的舊摘要用）；讀不到或矛盾時當作沒有."""
    try:
        snapshot = await session_service.read_home_snapshot(soul)
    except (ToukaException, SessionPersistenceError):
        return None
    return snapshot.session if snapshot else None


@router.post("/sessions/set_home")
async def set_home_session(
    req: SetHomeRequest,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> dict[str, Any]:
    """將特定對話設定為 Agent 的家。每個 Agent 只能有一個家。"""
    # ADR-0245 修補（R-U2-SESSION 第 3 次）：檢查只加不減。
    # R1（復原舊檢查）：呼叫者必須能用 req.agent_id 本身——否則沒有靈魂的使用者可把自己的
    # session 標成 ToukaSoul<別人>／ToukaGroup 再設家（這類標籤無人擁有，is_owner 為否）。
    if not _can_access_session(identity, req.agent_id.agent_id):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    # R2：req.agent_id 必須是正式靈魂 ID（ToukaSoul 前綴、群聊、模型名一律拒，admin 亦同）。
    req_passport = agent_service.identify_agent(req.agent_id.agent_id)
    if (
        not req_passport
        or not req_passport["is_toukasoul"]
        or (req_passport["agent_id"] != req.agent_id.agent_id)
    ):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    # R3：目標 session 必須存在。
    target = await session_service.get_session_by_id(req.session_id)
    if target is None:
        raise ToukaException(ErrorCode.SESSION_NOT_FOUND)
    # R4：綁定經 identify_agent 正規化後必須等於 req.agent_id（去 ToukaSoul 前綴後比對）。
    # R5：呼叫者必須能存取目標 session 本身。兩者皆否即拒（判斷不了就保護）。
    bound = target.get("agent_id")
    bound_passport = agent_service.identify_agent(bound) if bound else None
    bound_norm = bound_passport["agent_id"] if bound_passport else bound
    if bound_norm != req.agent_id.agent_id or not _can_access_session(
        identity, bound, target.get("owner_user_id")
    ):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    outgoing = await _current_home(req.agent_id)
    success = await session_service.set_home(req.session_id, req.agent_id, req.is_home)
    if not success:
        raise ToukaException(ErrorCode.SESSION_SAVE_FAILED)
    # 舊家變唯讀：沒做完的任務清單搬到新家；搬不了不影響設家（ADR-0343）
    await mission_boards.carry_home_board(
        req.agent_id, outgoing, req.session_id, is_home=req.is_home
    )
    # 舊家與新家升級前的舊摘要搬進前情（ADR-0305；只搬一次）；搬不了不影響設家
    for session in (outgoing, target if req.is_home else None):
        if session is None:
            continue
        try:
            await soul_prelude_service.migrate_legacy_summary(req.agent_id, session)
        except Exception:
            logger.warning(
                "Prelude: old summary of %s not carried over", session.get("id"), exc_info=True
            )

    return {
        "status": "success",
        "agent_id": req.agent_id.agent_id,
        "session_id": req.session_id if req.is_home else None,
    }


async def _patched(session: SessionModel, existing: dict[str, Any] | None) -> SessionModel:
    """只送有變的：接到剛核對過版本的存檔上，之後和整棵送來的走同一條路（ADR-0387）.

    對不上（還沒有這段對話、接法指到沒有的那則、有一則的格式不對）→ 422，網頁改送整棵。
    """
    if session.message_patch is None:
        return session
    try:
        if existing is None:
            raise SessionContentError
        tree = await asyncio.to_thread(
            apply_patch, existing["messages"], session.message_patch
        )
    except ValueError:
        raise ToukaException(ErrorCode.VALIDATION_ERROR) from None
    return session.model_copy(update={"messages": tree})


@persistence_router.post("/{session_id}")
async def save_session(
    session_id: str,
    session: SessionModel,
    request: Request,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> SessionSaveResponse:
    """Create or update a specific chat session.

    模式往上切到 Auto／YOLO（對話還不存在時當作從 Manual）要當下驗證（ADR-0352 PR 2a D7-1）；
    切回 Manual 不用驗，可以用 ``POST /ui/sessions/{id}/manual``。
    """
    if session_id != session.id:
        raise ToukaException(ErrorCode.SESSION_ID_MISMATCH)

    try:
        current = await session_service.read_persistence_snapshot(session_id, identity)
    except SessionPersistenceError:
        return SessionSaveResponse(
            session_id=session_id,
            persistence=UnknownResult(
                status="unknown",
                error_code=ToukaException(ErrorCode.SESSION_SAVE_FAILED).error_id,
            ),
        )
    existing = current.session

    # DA3: must own the existing session (no overwriting others) and the agent
    # being assigned (no reassigning a session to an agent you do not own).
    if existing and not _can_access_session(
        identity, existing.get("agent_id"), existing.get("owner_user_id")
    ):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    if not session.revision or session.revision != current.revision:
        return SessionSaveResponse(
            session_id=session_id,
            persistence=FailedResult(
                status="failed",
                error_code=ToukaException(ErrorCode.SESSION_SAVE_FAILED).error_id,
            ),
        )
    session = await _patched(session, existing)
    # 指派防護只對「真 agent」執行（_is_registered_agent）：裸模型 id 是顯示標籤，
    # 一律放行——否則 normal 使用者的模型對話永遠 403（owner attribution 白做）。
    new_agent_id = session.agent_id.agent_id if session.agent_id else None
    if (
        new_agent_id
        and _is_registered_agent(new_agent_id)
        and not _can_access_session(identity, new_agent_id)
    ):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)

    # E-residual: a session may only be (newly) linked to a project the caller can
    # access. Otherwise any user could attach their own session to a victim's
    # ownerless/orphan project_id and gain session-derived modify/delete on it
    # (bypassing the _can_modify_project direct-path fix). Re-saves with an unchanged
    # project_id skip the check. Internal autonomous flows (heartbeat/dispatch) call
    # upsert_session directly and bypass this route, so they are unaffected.
    existing_project_id = existing["project_id"] if existing else None
    project_linked = bool(session.project_id) and session.project_id != existing_project_id
    if project_linked:
        if not await _can_access_project(identity, session.project_id):
            raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
        await project_workspaces.refuse_moving_in(session.project_id, existing, identity)

    changes = _authorized_changes(session, existing, identity)
    fields = changes.model_fields_set
    before_mode = existing["auth_level"] if existing else "Manual"
    after_mode = changes.auth_level if changes.auth_level is not None else before_mode
    if raises_auth_mode(before_mode, after_mode):
        await require_fresh_now(request)
    target_id = (
        (changes.agent_id.agent_id if changes.agent_id else None)
        if "agent_id" in fields
        else (existing["agent_id"] if existing else None)
    )
    passport = agent_service.identify_agent(target_id) if target_id else None
    target = (
        AgentIdentity(
            agent_id=passport["agent_id"] if passport and passport["is_toukasoul"] else target_id
        )
        if target_id
        else None
    )
    result = await session_service.save_ui_session(
        session.id, session.revision, changes, identity, target
    )
    if "project_id" in fields and (session.project_id or None) != (existing_project_id or None):
        look_again_soon()  # 搬離專案就不能再用它的電腦資料夾；存檔結果不明時也看（ADR-0378）
    if result.status != "saved":
        return SessionSaveResponse(session_id=session_id, persistence=result)
    recall_service.after_change(session_id)
    closing_saves.saved(session_id)  # 叫醒等畫面收尾保存的剪裁（ADR-0302）
    return SessionSaveResponse(session_id=session.id, persistence=result)


def _authorized_changes(
    session: SessionModel, existing: dict[str, Any] | None, identity: AgentIdentity
) -> SessionChanges:
    """模式授權（ADR-0246）：存檔後是 Auto／YOLO 的對話，只有 admin 或該靈魂的擁有者能寫。

    其他人的寫入照 AGENTS.md §2 降成 Manual。看存檔後的模式與靈魂，所以改掛靈魂也會重驗。
    """
    changes = session.to_changes()
    fields = changes.model_fields_set
    mode = changes.auth_level if "auth_level" in fields else None
    if mode is None:
        mode = existing["auth_level"] if existing else "Manual"
    if "agent_id" in fields:
        agent_id = session.agent_id.agent_id if session.agent_id else None
    else:
        agent_id = existing["agent_id"] if existing else None
    allowed = authorize_auth_mode(
        mode,
        is_admin=identity.is_admin_authority(),
        owns_agent=bool(agent_id) and agent_id in identity.owned_agents,
    )
    if allowed == mode:
        return changes
    logger.warning(
        "🛡️ [Security] %s may not set auth mode %s on agent %s; saving Manual.",
        identity.agent_id,
        mode,
        agent_id,
    )
    return changes.model_copy(update={"auth_level": allowed})


async def _authorized_stream_state(
    session_id: str, identity: AgentIdentity
) -> dict[str, Any] | None:
    """UI 綁 requester；只有無痕免 DB，其餘仍驗當前 owner 與同一串流代。"""
    state = stream_buffer_service.get_state(session_id)
    stream_id = state["stream_id"] if state else None
    if state is not None and state.get("started") is not None:
        if not stream_buffer_service.is_owned_by(session_id, identity):
            raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
        if stream_buffer_service.persistence_mode(session_id, stream_id) == "incognito":
            return state
        try:
            snapshot = await session_service.read_persistence_snapshot(session_id, identity)
        except SessionPersistenceError:
            raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None
        session = snapshot.session
    else:
        session = await session_service.get_session_by_id(session_id)
    if not session or not _can_access_session(
        identity, session.get("agent_id"), session.get("owner_user_id")
    ):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    # DB await 期間任何替換均須重新授權；同 requester 也不能將舊操作套到新串流。
    state = stream_buffer_service.get_state(session_id)
    if (state["stream_id"] if state else None) != stream_id:
        raise ToukaException(ErrorCode.STREAM_NOT_FOUND)
    if (
        state is not None
        and state.get("started") is not None
        and not stream_buffer_service.is_owned_by(session_id, identity)
    ):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    return state


async def ensure_own_session(session_id: str, identity: AgentIdentity) -> None:
    """只有對話主人本人：管理員、代打、靈魂和沒有主人的對話都是 403（ADR-0374）."""
    try:
        bound = await session_service.session_binding(session_id)
    except SessionPersistenceError:
        raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None
    if bound is None:
        raise ToukaException(ErrorCode.SESSION_NOT_FOUND)
    if not identity.is_human or bound.owner_user_id != identity.agent_id:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)


async def _stop_permit(session_id: str, *, checked: bool = True) -> None:
    """按停止也結束離開許可（ADR-0374）、取消在等的心跳（ADR-0393）；沒查過權限的不做，做不到只記錄."""
    if not checked:
        return
    after_turn.discard(session_id, "stopped")
    try:
        await away_permits.end(session_id, "stopped")
    except Exception:
        logger.exception("Stopping %s could not end its away permit", session_id)


@router.get("/sessions/{session_id}/stream/state", response_model=SessionStreamStateResponse)
async def get_session_stream_state(
    session_id: str,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> SessionStreamStateResponse:
    """取得重新授權後的同代串流狀態。"""
    state = await _authorized_stream_state(session_id, identity)
    return SessionStreamStateResponse(
        state=BufferedStreamState.model_validate(state) if state is not None else None
    )


@router.post("/sessions/{session_id}/manual", response_model=SessionSaveResponse)
async def downgrade_session_to_manual(
    session_id: str,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> SessionSaveResponse:
    """把對話切回 Manual（ADR-0352 PR 2a D7-2）：沒驗證也能做（等級 ``NONE``），只會往下降.

    權限同存檔（能寫這段對話；交易內重驗，不通過回 403）。不收前端帶的版本；本來就是 Manual
    時不寫、回目前的版本；對話不存在（含無痕）回 ``SESSION_NOT_FOUND``。回應的版本可以直接拿來
    做下一次整份存檔。不影響正在跑的那一輪（模式在每輪開頭讀），要立刻停下來用停止。
    """
    try:
        current = await session_service.read_persistence_snapshot(session_id, identity)
    except SessionPersistenceError:
        return SessionSaveResponse(
            session_id=session_id,
            persistence=UnknownResult(
                status="unknown",
                error_code=ToukaException(ErrorCode.SESSION_SAVE_FAILED).error_id,
            ),
        )
    existing = current.session
    if existing is None:
        raise ToukaException(ErrorCode.SESSION_NOT_FOUND)
    if not _can_access_session(identity, existing.get("agent_id"), existing.get("owner_user_id")):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    if normalize_auth_mode(existing.get("auth_level")) == "Manual":
        return SessionSaveResponse(
            session_id=session_id,
            persistence=SavedResult(
                status="saved", representation="full", revision=current.revision
            ),
        )
    result = await session_service.downgrade_ui_session(session_id, identity)
    return SessionSaveResponse(session_id=session_id, persistence=result)


@router.post("/sessions/{session_id}/stop")
async def stop_session_tasks(
    session_id: str,
    stream_id: str | None = None,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> dict[str, Any]:
    """Mark a session to stop all autonomous ReAct tasks."""
    if stream_id is None and stream_buffer_service.has_pending_request(session_id, identity):
        # ADR-0292：這個人在這個對話的請求還沒開始串流（hook 執行中、組上下文中）。只停這個人
        # 在等的請求，不碰串流緩衝（不能停到之後開始的那一代）。對話已存在時要有權限，這時也和
        # 有串流時一樣停整個對話；查不到對話（無痕、還沒存過）時對話 id 是請求自己帶的，不能拿來
        # 停整個對話（可能是別人的）。
        session = await session_service.get_session_by_id(session_id)
        allowed = session is None or _can_access_session(
            identity, session.get("agent_id"), session.get("owner_user_id")
        )
        if allowed and stream_buffer_service.stop_pending_requests(session_id, identity):
            killed = 0
            if session is not None:
                rhythm_service.interrupt_session(session_id)
                after_turn.discard(session_id, "stopped")
                procs = process_registry.pop_session(session_id)
                killed = await asyncio.to_thread(terminate_processes, procs, session_id)
                await _stop_permit(session_id)
            return {
                "status": "success",
                "session_id": session_id,
                "message": f"Interruption signal sent; terminated {killed} running process(es).",
            }
    try:
        state = await _authorized_stream_state(session_id, identity)
    except ToukaException as exc:
        if exc.code is ErrorCode.STREAM_NOT_FOUND:  # 權限查過了，只是那一輪剛好被換掉
            await _stop_permit(session_id)
        raise
    # 無痕的串流沒有查過資料庫，對話編號是請求自己帶的：不能拿來結束別人的許可
    checked = state is None or stream_buffer_service.persistence_mode(
        session_id, state["stream_id"]) != "incognito"  # fmt: skip
    if state is not None and state.get("started") is not None and state["stream_id"] != stream_id:
        await _stop_permit(session_id, checked=checked)  # 畫面拿著舊編號按停止也算
        raise ToukaException(ErrorCode.STREAM_NOT_FOUND)
    rhythm_service.interrupt_session(session_id)
    # 許可現在就不能用；寫進資料庫可能要等，收行程與取消不等它
    ending = asyncio.create_task(_stop_permit(session_id, checked=checked))
    # 硬中斷：除了設軟中斷旗標，真正終止該會話正在跑的子進程（如 bash）。先在事件迴圈上
    # 取出登記，再到執行緒裡逐一殺（Windows taskkill 是同步的，不能卡事件迴圈）。
    procs = process_registry.pop_session(session_id)
    killed = await asyncio.to_thread(terminate_processes, procs, session_id)
    # ADR-0081：取消可恢復串流（producer task + 緩衝終態，喚醒所有訂閱者）
    await stream_buffer_service.cancel(
        session_id, stream_id=state["stream_id"] if state else stream_id
    )
    # 等行程收掉的期間可能剛好又開了一張，再結束一次
    await asyncio.gather(ending, _stop_permit(session_id, checked=checked))
    return {
        "status": "success",
        "session_id": session_id,
        "message": f"Interruption signal sent; terminated {killed} running process(es).",
    }


@router.get("/sessions/{session_id}/stream")
async def resume_session_stream(
    session_id: str,
    starting_after: int = -1,
    stream_id: str | None = None,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> Any:
    """ADR-0081：接回進行中（或 TTL 內已完成）的對話串流——重播＋跟流。

    ``starting_after`` 為已收到的最後 seq（chunk index）；-1 表示從頭重播。
    回應為 SSE，與對話串流同格式，前端以同一套解析重建訊息樹。
    """
    state = await _authorized_stream_state(session_id, identity)
    if state is None or (state.get("started") is not None and state["stream_id"] != stream_id):
        raise ToukaException(ErrorCode.STREAM_NOT_FOUND)
    return StreamingResponse(
        stream_buffer_service.subscribe(
            session_id, starting_after=starting_after, stream_id=state["stream_id"]
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/streams/active")
async def list_active_streams(
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> dict[str, Any]:
    """ADR-0081：列出呼叫者可存取的進行中串流（重整後前端據此接回）。

    逐條套用 _can_access_session 過濾（IDOR 防護，DA3 同款述詞）。
    """
    items: list[dict[str, Any]] = []
    for state in stream_buffer_service.list_active():
        try:
            authorized = await _authorized_stream_state(state["session_id"], identity)
        except ToukaException:
            continue
        if (
            authorized
            and authorized["stream_id"] == state["stream_id"]
            and authorized["status"] == "active"
        ):
            items.append(authorized)
    return {"streams": items}


def _souls_seen_by(identity: AgentIdentity) -> Callable[[object], bool]:
    """這個人看得到哪些靈魂的活動."""
    return agent_visibility(lambda agent: _can_access_session(identity, agent))


@router.get("/activity", response_model=SessionActivityResponse)
async def get_session_activity(
    since: int | None = Query(default=None, ge=0),
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> SessionActivityResponse:
    """側欄的工作狀態：只看記憶體、不碰對話資料庫，前端每 8 秒查一次（ADR-0300）。

    ``cursor`` 只隨呼叫者看得到的結束紀錄前進：別人的心跳結束時回應逐字不變，不洩漏次數。
    第一次查詢（沒帶 ``since``）只拿游標，之前結束的不算。
    """
    can_see = _souls_seen_by(identity)
    background: list[BackgroundActivity] = []
    for session_id, record in activity_registry.snapshot().items():
        if not can_see(record_agent(record)) or not isinstance(record, dict):
            continue
        fields = {key: record.get(key) for key in ("kind", "current", "total")}
        try:
            background.append(
                BackgroundActivity.model_validate({"session_id": session_id, **fields})
            )
        except ValidationError:
            logger.warning("Skipping malformed background activity record")
    if since is None:
        finished: list[FinishedActivity] = []
        cursor = get_current_epoch_ms()
    else:
        finished = [
            FinishedActivity(session_id=record["session_id"], finished_at=record["finished_at"])
            for record in activity_registry.finished_since(since)
            if can_see(record_agent(record))
        ]
        cursor = max([since, *(row.finished_at for row in finished)])
    return SessionActivityResponse(
        streams=stream_buffer_service.active_session_ids_of(identity),
        background=background,
        finished=finished,
        subagents=_running_subagents(identity, can_see),
        commands=background_commands.sessions_with_commands(can_see),
        cursor=cursor,
    )


def _running_subagents(
    identity: AgentIdentity, can_see: Callable[[object], bool]
) -> list[RunningSubagentActivity]:
    """還在跑的子代理（ADR-0342）：看得到派它的靈魂才列；派它的靈魂一律不回。

    無痕對話別人打不開，它的子代理只回給送出那一輪的人（``subagent_visible``），而且不回目標。
    一列壞掉只略過那一列，工作狀態其他部分照回（同 ``background``）。
    """
    rows: list[RunningSubagentActivity] = []
    for entry in subagent_registry.running():
        if entry.session_id is None or not subagent_visible(
            entry.parent_agent_id,
            identity,
            can_see,
            incognito=entry.incognito,
            requester=entry.requester,
        ):
            continue
        try:
            rows.append(
                RunningSubagentActivity(
                    call_id=entry.call_id,
                    session_id=entry.session_id,
                    label=entry.label[:ACTIVITY_LABEL_CHARS],
                    goal_preview=None if entry.incognito else entry.goal[:ACTIVITY_GOAL_CHARS],
                    started_at=round(entry.started_at * _MS_PER_SECOND),
                    waiting=entry.waiting,
                )
            )
        except (ValidationError, TypeError):
            logger.warning("Skipping malformed running subagent record")
    return rows


async def _deletable(session_id: str, identity: AgentIdentity) -> dict[str, Any] | None:
    """他要刪的這段對話；不能刪就丟例外，本來就不在回 None."""
    try:
        current = await session_service.read_persistence_snapshot(session_id, identity)
    except SessionPersistenceError:
        raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None
    session = current.session
    if session is None:
        return None
    if not _can_access_session(identity, session.get("agent_id"), session.get("owner_user_id")):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    if session["is_home"]:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    try:
        if await session_service.old_home_blocks_delete(session_id):  # ADR-0306
            raise ToukaException(ErrorCode.SESSION_OLD_HOME_NOT_DELETABLE)
    except SessionPersistenceError:
        raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None
    return session


@router.get("/sessions/{session_id}/soul-copy", response_model=SoulCopyView)
async def get_soul_copy(
    session_id: str, identity: Annotated[AgentIdentity, Depends(_require_authenticated)]
) -> SoulCopyView:
    """刪除之前先問：靈魂那裡有沒有另外留一份、他能不能一起刪。"""
    return await soul_copies.look(session_id, await _deletable(session_id, identity), identity)


@router.delete("/sessions/{session_id}")
async def delete_session(
    session_id: str,
    if_match: str | None = Header(default=None),
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
    with_soul_copy: bool = False,
) -> dict[str, Any]:
    """刪除一段對話；``with_soul_copy``：靈魂那份也刪，沒帶就只刪這邊的。"""
    captured_stream = stream_buffer_service.get_state(session_id)
    session = await _deletable(session_id, identity)
    if session is None:
        # 別處先刪了對話、靈魂那份還在（或查不出來）：不能說一起刪好了
        if with_soul_copy and (await soul_copies.look(session_id, None, identity)).kind != "none":
            raise ToukaException(ErrorCode.SESSION_NOT_FOUND)
        # 沿既有刪除冪等合約；只確認目前不存在，不宣稱先前 DELETE 的提交時點。
        return {"status": "success", "session_id": session_id}
    revision = if_match or ""
    if with_soul_copy:
        result = await soul_copies.delete_both(session, revision, identity)
    else:
        result = await session_service.conditional_delete_session(session_id, revision, identity)
    if result.status != "saved":
        if result.error_code == _OLD_HOME_NOT_DELETABLE_ID:  # 檢查之後才變成舊家
            raise ToukaException(ErrorCode.SESSION_OLD_HOME_NOT_DELETABLE)
        raise ToukaException(ErrorCode.SESSION_SAVE_FAILED)
    if captured_stream is not None:
        stream_buffer_service.retire_persistent(session_id, captured_stream["stream_id"])
    rhythm_service.interrupt_session(session_id)  # 它派的背景子代理，含排隊的
    after_turn.discard(session_id, None)
    autonomy_service.clear_interrupted_run(session_id)  # 「上次沒做完的事」不再列它
    await running_commands.stop({session_scope(session_id)})  # 它的背景指令（ADR-0363）
    # 這段對話的任務清單一起刪；失敗只記 log，重開時清孤兒會再清（ADR-0343）
    await mission_boards.forget_conversation_board(session.get("agent_id"), session_id)
    await soul_copies.drop_model_copy(session_id, session, identity)
    recall_service.after_change(session_id)
    return {"status": "success", "session_id": session_id}


# --- Projects Endpoints ---


@router.get("/projects/list")
async def list_projects(
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> list[dict[str, Any]]:
    """列出呼叫者可存取的專案（依擁有權過濾）。"""
    projects = await session_service.get_all_projects() or []
    said = await project_workspaces.shown_to(identity)
    accessible = []
    for project in projects:
        if await _can_access_project(identity, project.get("id")):
            owner = project.pop("owner_user_id", None)  # internal authz — not exposed to clients
            accessible.append(project | said(project, owner))
    return accessible


@router.get("/projects/{project_id}/place")
async def get_project_place(
    project_id: str, identity: Annotated[AgentIdentity, Depends(_require_authenticated)]
) -> ProjectPlaceView:
    """專案的資料夾在哪裡，和改它時要送回來的比對碼；只有專案主人看得到（ADR-0378）。"""
    await _refuse_unless_mine(await _can_access_project(identity, project_id), identity, project_id)
    now = await project_workspaces.now_of(project_id)
    if now is None or project_id == PLACEHOLDER_PROJECT_ID:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    view = project_workspaces.view_of(now, project_workspaces.person_of(identity))
    if view.where == "touka" and identity.is_admin_human():
        view.leaving = await _leaving_touka(identity, project_id, now.root)
    return view


async def _leaving_touka(identity: AgentIdentity, project_id: str, root_path: str) -> LeavingTouka:
    """只是提醒：查的時候出錯就說查不出來，專案照樣改得了；資料夾用不了時，形象本來就讀不到."""
    refused: NoDownload | None = None
    souls: list[str] = []
    try:
        _, folder = await _folder_to_pack(identity, project_id, root_path)
        souls = await avatar_sources_db.souls_showing(project_id, identity.agent_id)
        await asyncio.to_thread(project_download.index_entries, folder)
    except ToukaException as exc:
        refused = NoDownload(code=exc.code.value, reason=exc.detail.get("reason"))
    except Exception:
        logger.exception("Could not tell whether project %s can be downloaded.", project_id)
        refused, souls = NoDownload(code=ErrorCode.SYSTEM_ERROR.value), []
    return LeavingTouka(no_download=refused, avatar_of=souls)


@router.post("/projects/save")
async def save_project(
    project: ProjectModel,
    request: Request,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> dict[str, Any]:
    """儲存或更新專案。

    新建專案、換資料夾、多出電腦上的資料夾時要當下驗證（ADR-0352 PR 2a D7-5；資料夾決定靈魂碰得到
    什麼）；哪一種改動由 ``project_workspaces.change_of`` 在鎖裡對照當下那一列（ADR-0378）。
    只改名稱、說明照路由等級（1 小時）。
    """
    # 佔位編號不是專案：誰都不能建立（ADR-0304 2026-11-16 補記）
    if project.id == PLACEHOLDER_PROJECT_ID:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    await _refuse_unless_mine(await _can_modify_project(identity, project.id), identity, project.id)
    # A-fix: 非 admin 不得把專案根目錄指向工作區 jail 之外 (path disclosure 防護)。
    if project.root_path.strip():
        await _check_project_root(identity, project.root_path)
    # 專用空間（ADR-0332）：一資料夾一專案、綁定前先清 HOME；檢查到寫入整段一把鎖
    async with project_binding.binding_lock:
        # 等鎖時（別人清 HOME 最長 60 秒）同一個編號可能已被別人建好：鎖裡再查一次權限
        allowed = await _can_modify_project(identity, project.id)
        await _refuse_unless_mine(allowed, identity, project.id)
        now = await project_workspaces.now_of(project.id)
        change = project_workspaces.change_asked(now, project.root_path, project.place, identity)
        if change.kind.fresh:
            await require_fresh_now(request)
        try:
            if change.in_touka:
                await project_binding.prepare_binding(project.id, change.root)
        except project_binding.BindingRefusedError as exc:
            raise _binding_refused(exc) from exc
        await _write_project(project, identity, project_workspaces.seen_of(now))
        # 換了資料夾就停掉舊的指令（ADR-0363）；在電腦上的專案原本登記的位置要從那一列拿
        await project_binding.leave_folder(project.id, now.root if now else None, change.root)
    left = await look_again(project_workspaces.folders_lost(now, change))  # 電腦上的（ADR-0378）
    return {"status": "success", "project_id": project.id, **asdict(left)}


def _binding_refused(exc: project_binding.BindingRefusedError) -> ToukaException:
    """專用空間的登記被拒（ADR-0332）轉成錯誤碼；原因只是代碼，畫面靠它挑說明."""
    extra = {"reason": exc.reason} if exc.reason else {}
    return ToukaException(ErrorCode[exc.code], detail_override=exc.detail, **extra)


async def _write_project(
    project: ProjectModel,
    identity: AgentIdentity,
    seen: str | None = project_workspaces.ANY_SEEN,
) -> None:
    """``seen``：檢查時看到的樣子；等驗證、清 HOME 的時候被刪掉或改過就不寫."""
    try:
        async with get_async_db() as db:
            updated_at = project.updatedAt or int(get_current_epoch() * 1000)

            # ADR-0107: attribute new projects to the creating human (JWT sub == agent_id
            # for humans). On update, owner_user_id is preserved (not in the UPDATE set).
            owner_user_id = identity.agent_id if identity.is_human else None
            # 換了資料夾就換專案世代，同一個交易裡讀和寫：先前對這個專案說的話不再算
            await db.execute("BEGIN IMMEDIATE")
            change = await project_workspaces.settle(
                db, project.id, project.root_path, project.place, identity, seen
            )
            scope_token, scope_root = await scope_for_write(
                db, project.id, change.root, renew=change.kind.new_scope
            )
            await db.execute(
                """
                INSERT INTO projects (id, name, root_path, description, owner_user_id, updatedAt,
                    scope_token, scope_root)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    root_path=excluded.root_path,
                    description=excluded.description,
                    updatedAt=excluded.updatedAt,
                    scope_token=excluded.scope_token,
                    scope_root=excluded.scope_root
            """,
                (
                    project.id,
                    project.name,
                    change.root,
                    project.description,
                    owner_user_id,
                    updated_at,
                    scope_token,
                    scope_root,
                ),
            )
            await project_workspaces.write_listing(db, project.id, change)
            await revoke_project(db, project.id, FOLDER_CHANGED, keep_scope=scope_token)
            await away_permits_db.end_if_moved(db, project.id, scope_token)  # 離開許可（ADR-0374）
            await db.commit()
    except ToukaException:
        raise
    except Exception as e:
        logger.exception("Failed to save project %s", project.id)
        raise ToukaException(ErrorCode.SYSTEM_ERROR) from e


@router.delete("/projects/{project_id}")
async def delete_project(
    project_id: str,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> dict[str, Any]:
    """刪除專案標記（不影響實體檔案）。"""
    # 佔位編號誰都不能刪：刪除會把所有人家對話的專案欄一起清掉（搶建的列反正不會被使用）
    if project_id == PLACEHOLDER_PROJECT_ID:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    await _refuse_unless_mine(await _can_modify_project(identity, project_id), identity, project_id)
    try:
        async with get_async_db() as db:
            await db.execute("BEGIN IMMEDIATE")
            now = await project_workspaces.read_now(db, project_id)
            project_workspaces.refuse_if_someone_elses(now, identity)
            await db.execute("DELETE FROM projects WHERE id = ?", (project_id,))
            await project_folders_db.forget(db, project_id)
            await db.execute(
                "UPDATE user_sessions SET project_id = NULL WHERE project_id = ?",
                (project_id,),
            )
            await forget_project_avatar_sources(db, project_id)  # ADR-0351
            await revoke_project(db, project_id, PROJECT_DELETED)  # 授權清單（ADR-0357）
            await away_permits_db.forget_project(db, project_id)  # 離開許可（ADR-0374）
            await db.commit()
    except ToukaException:
        raise
    except Exception as e:
        logger.exception("Failed to delete project %s", project_id)
        raise ToukaException(ErrorCode.SYSTEM_ERROR) from e
    # 停掉它的程式與指令（ADR-0378、ADR-0363），互相不等；專用空間再盡力清 HOME（ADR-0332）
    left, _ = await asyncio.gather(
        look_again(taken_from_project(now.folders if now else None, None)),
        project_binding.project_deleted({project_id: now.last_root if now else None}),
    )
    return {"status": "success", "project_id": project_id, **asdict(left)}


# --- Project Overview & Files ---


@router.get("/settings/workspace")
async def get_workspace_settings(
    _identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> dict[str, Any]:
    """獲取目前的工作區路徑設定。

    ``project_space`` 是登記專用空間的專案時要寫的位置；這個部署沒有專用空間時是 null。
    """
    root = await get_system_setting("workspace_root", DEFAULT_WORKSPACE_ROOT)
    return {
        "workspace_root": root,
        "project_space": await project_binding.space_to_register_under(),
    }


class WorkspaceSettings(BaseModel):
    """工作區設定模型。"""

    workspace_root: str = Field(..., description="工作區根目錄")


@router.post("/settings/workspace")
async def update_workspace_settings(
    payload: WorkspaceSettings,
    _identity: AgentIdentity = Depends(_require_admin_role),  # noqa: B008
) -> dict[str, Any]:
    """更新工作區路徑設定（DA4-followup：全域系統設定，限 admin）。"""
    new_root = payload.workspace_root
    if not await set_system_setting("workspace_root", new_root):
        raise ToukaException(ErrorCode.CONFIG_SAVE_FAILED)
    resource_manager.invalidate_cache()
    notify_config_change("workspace")
    return {"status": "success", "workspace_root": new_root}


@router.get("/projects/{project_id}/overview")
async def get_project_overview(
    project_id: str,
    identity: AgentIdentity = Depends(get_verified_identity),  # noqa: B008
) -> dict[str, Any]:
    """取得專案概觀：最近紀錄、參與模型、相關會話。

    N10 fix: requires authenticated identity to prevent IDOR attacks.
    admin/Debugger can access any project; others only their own.
    """
    if not identity:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    if not await _can_access_project(identity, project_id):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    async with get_async_db() as db:
        async with db.execute("SELECT * FROM projects WHERE id = ?", (project_id,)) as cursor:
            project = await cursor.fetchone()
        if not project:
            msg = "Project not found"
            raise ToukaException(ErrorCode.SESSION_NOT_FOUND, detail_msg=msg)

        try:
            async with db.execute(
                "SELECT * FROM project_audit WHERE project_id = ? ORDER BY timestamp DESC LIMIT 5",
                (project_id,),
            ) as cursor:
                audits = await cursor.fetchall()

            async with db.execute(
                "SELECT id, title, agent_id, updatedAt FROM user_sessions "
                "WHERE project_id = ? ORDER BY updatedAt DESC",
                (project_id,),
            ) as cursor:
                sessions = await cursor.fetchall()

            agents = list({s["agent_id"] for s in sessions if s["agent_id"]})

            internal = {"owner_user_id", *PROJECT_INTERNAL_COLUMNS}
            project_public = {k: v for k, v in dict(project).items() if k not in internal}
            place = await project_folders_db.read_place(db, project_id)
            project_public["on_computer"] = place is not None and project_folders_db.on_computer(
                place["root_path"], listed=place["listed"] is not None
            )
            said = await project_workspaces.shown_to(identity)
            return {
                # 授權用與專案世代的欄位不給用戶端
                "project": project_public | said(project_public, project["owner_user_id"]),
                "recent_audits": [dict(a) for a in audits],
                "sessions": [dict(s) for s in sessions],
                "agents": agents,
            }
        except Exception as e:
            logger.exception("Failed to get project overview for %s", project_id)
            raise ToukaException(ErrorCode.SYSTEM_ERROR) from e


# 專案檔案清單頁（ADR-0332）：最多四層；這些名稱與點開頭的名稱不列
FILE_TREE_DEPTH = 4
_NOT_UTF8 = re.compile("[\ud800-\udfff]")
_FILE_TREE_SKIPPED = frozenset({"node_modules", "__pycache__", "venv"})


def _hidden_in_file_tree(name: str) -> bool:
    if _NOT_UTF8.search(name):  # 回應編不出這種檔名，列了整份清單都拿不到
        return True
    return name.startswith(".") or name in _FILE_TREE_SKIPPED


def _file_tree(entries: list[tuple[tuple[str, ...], str, int]]) -> list[dict[str, Any]]:
    """走訪結果排成檔案樹：資料夾在前、名稱不分大小寫排序；第四層的資料夾 children 是空的.

    ``other_projects``：專用空間，裡面是別的專案，不列（ADR-0332）。
    """
    folders: dict[tuple[str, ...], list[dict[str, Any]]] = {(): []}
    for parts, kind, size in sorted(entries):  # 上層一定排在它底下的項目前面
        node: dict[str, Any] = {"name": parts[-1], "path": "/".join(parts)}
        if kind == "file":
            node |= {"type": "file", "size": size}
        else:
            node |= {"type": "directory", "children": []}
            folders[parts] = node["children"]
            if kind == "projects":
                node["other_projects"] = True
        folders.setdefault(parts[:-1], []).append(node)
    for children in folders.values():
        children.sort(key=lambda n: (n["type"] != "directory", n["name"].lower()))
    return folders[()]


@router.get("/projects/{project_id}/files")
async def get_project_files(
    project_id: str,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> dict[str, Any]:
    """遞迴掃描專案目錄並生成 JSON 格式的檔案樹。"""
    if not await _can_access_project(identity, project_id):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    # 讀取專案根目錄 (SSOT: get_project_root_path，與 project_tools 同源)。
    root_path_raw = await get_project_root_path(project_id)
    if not root_path_raw:
        await refuse_if_on_computer(project_id)
        raise ToukaException(
            ErrorCode.SESSION_NOT_FOUND, detail_override="Project root path not found"
        )

    # A-fix: workspace 包含性檢查 (對 legacy / 非前端寫入的列做縱深防禦，非 admin 受限)。
    if not await _project_root_allowed(identity, root_path_raw):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    # 專用空間的規則（ADR-0332）：錨點本身、第二層以下、路上有連結（含根本身之後被換成連到
    # 專用空間的連結）一律不列，和終端、檔案工具相同
    if (await project_binding.project_scope(root_path_raw)).kind == "refused":
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)

    root_path_str = await resource_manager.translate_path(root_path_raw)
    root_path = Path(root_path_str)

    if not root_path.exists():
        raise ToukaException(
            ErrorCode.SESSION_NOT_FOUND,
            detail_override=f"Physical path not found: {root_path}",
        )

    try:
        entries = await asyncio.to_thread(  # 輸入框每次打 @ 都會叫：走訪時不能停住別人的請求
            resource_manager.tree_entries,
            root_path, hidden=_hidden_in_file_tree, list_depth=FILE_TREE_DEPTH,
        )
        tree = _file_tree(entries)
    except Exception as e:
        logger.exception("Failed to scan files for project %s", project_id)
        raise ToukaException(ErrorCode.SYSTEM_ERROR) from e
    else:
        return {"tree": tree, "root_path": str(root_path)}


_NOT_DEDICATED = "Only projects in the dedicated project space can be downloaded."


async def _can_download_project(caller: AgentIdentity, project_id: str) -> bool:
    """下載的權限（ADR-0332 PR B）：專案主人本人；沒有主人的舊專案只給人類管理員.

    比讀取窄：管理員看得到別人的專案，但不能整包帶走；管理員代打、靈魂與診斷身分都不行。
    """
    if not caller.is_human:
        return False
    owner = await session_service.get_project_owner(project_id)
    if owner:
        return caller.agent_id == owner
    return caller.is_admin_human()


async def _folder_to_pack(
    identity: AgentIdentity, project_id: str, root_path: str
) -> tuple[str, Path]:
    """能下載的專案資料夾（名稱、位置）；不能就丟出原因."""
    scope = await project_binding.project_scope(root_path)
    if scope.kind == "outside":
        raise ToukaException(
            ErrorCode.VALIDATION_ERROR,
            detail_override=_NOT_DEDICATED,
            reason=project_download.NOT_DEDICATED_SPACE,
        )
    if scope.kind == "refused":
        raise ToukaException(ErrorCode.VALIDATION_ERROR, reason=scope.reason)
    if not project_space.is_project_folder(scope) or scope.name is None or scope.path is None:
        raise ToukaException(ErrorCode.PROJECT_FOLDER_MISSING)  # 先看在不在：不在時掃描也會失敗
    await _check_project_root(identity, root_path)
    if not await project_binding.owns_folder(project_id, scope):
        raise ToukaException(ErrorCode.PROJECT_FOLDER_TAKEN)  # 舊資料裡別的專案也綁著
    return scope.name, scope.path


@router.get("/projects/{project_id}/download")
async def download_project(
    project_id: str,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> TempFileResponse:
    """下載專用空間的專案（ADR-0332 PR B）：只放 git 名單上的檔案，zip 送完就刪."""
    if not await _can_download_project(identity, project_id):
        logger.warning(
            "AUDIT: %s was refused a download of project %r", identity.agent_id, project_id
        )
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    root_path = await get_project_root_path(project_id)
    if not root_path:
        await refuse_if_on_computer(project_id)
        raise ToukaException(
            ErrorCode.SESSION_NOT_FOUND, detail_override="Project root path not found"
        )
    name, folder = await _folder_to_pack(identity, project_id, root_path)
    try:
        archive = await project_download.download_project_zip(name, folder)
    except ToukaException as exc:
        logger.warning(
            "AUDIT: %s download of project %r refused (%s, %s)",
            identity.agent_id, project_id, exc.code.value, exc.detail.get("reason"),
        )
        raise
    logger.warning(
        "AUDIT: %s downloaded project %r (%d files, %d skipped, %d bytes)",
        identity.agent_id, project_id, archive.files, archive.skipped, archive.size,
    )
    return TempFileResponse(
        archive.path,
        remove=resource_manager.remove_file,
        media_type="application/zip",
        filename=f"{name}.zip",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/sessions/{session_id}/task-list", response_model=TaskListResponse)
async def get_session_task_list(
    session_id: str,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> TaskListResponse:
    """這段對話的任務清單完整版（ADR-0343 PR 3）；能看這段對話的人才讀得到（同 ``get_session``）.

    清單擁有者是對話存檔綁的代理人（正規化），不看任何客戶端標頭（禁令 16）。對話不存在、群聊、
    外部派工、標籤沒人認得、編號不能當清單的鍵、清單檔讀不懂、路上有連結，都回 ``board: null``；
    清單鎖逾時與其他系統錯誤回固定的 500，不帶細節。
    """
    binding = await _visible_binding(session_id, identity)
    if binding is None:
        return TaskListResponse(board=None)
    return TaskListResponse(board=await _session_task_list(session_id, binding.agent_id))


async def _visible_binding(session_id: str, identity: AgentIdentity) -> SessionBinding | None:
    """這段對話屬於誰；看不到的拒絕，沒存過的（無痕、新對話）回 None."""
    try:
        binding = await session_service.session_binding(session_id)
    except SessionPersistenceError:
        raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None
    if binding and not _can_access_session(identity, binding.agent_id, binding.owner_user_id):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    return binding


@router.get("/sessions/{session_id}/commands", response_model=BackgroundCommandsResponse)
async def get_session_commands(
    session_id: str, identity: Annotated[AgentIdentity, Depends(_require_authenticated)]
) -> BackgroundCommandsResponse:
    """這段對話還沒結束、或 10 分鐘內結束的背景指令（ADR-0363 PR 2b、ADR-0365）.

    ``activity`` 說有的時候前端才來查。
    """
    if await _visible_binding(session_id, identity) is None:  # 沒存過的也拒絕，不說它在不在
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    rows = background_commands.commands_of(session_id, _souls_seen_by(identity))
    return BackgroundCommandsResponse(commands=rows)


@router.post("/sessions/{session_id}/commands/{execution_id}/stop", status_code=204)
async def stop_session_command(
    session_id: str,
    execution_id: str,
    identity: Annotated[AgentIdentity, Depends(_require_authenticated)],
) -> None:
    """停掉其中一條；已經結束的（清單上也會列，ADR-0365）當成停好了、不動.

    停止不用本人驗證，所以不回任何內容（ADR-0352）。
    """
    if await _visible_binding(session_id, identity) is None:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    await background_commands.stop_command_in(session_id, execution_id, _souls_seen_by(identity))


async def _session_task_list(session_id: str, bound: str | None) -> TaskListView | None:
    passport = agent_service.identify_agent(bound) if bound else None
    # 沒人認得的標籤不進 MissionManager（每個標籤都會永久多一把鎖）；系統代理人不一定在註冊表
    owner = passport["agent_id"] if passport else (bound if bound in SYSTEM_AGENT_IDS else None)
    if (
        not owner
        or is_group_model(owner)
        or owner == DISPATCH_AGENT_ID  # 外部派工一律用不屬於對話的那張，不出現在對話裡
        or not is_valid_conversation_key(session_id)
    ):
        return None
    try:
        mission = await MissionManager().get_current_mission(
            AgentIdentity(agent_id=owner), conversation=session_id
        )
    except (LinkRefusedError, ZoneSegmentError, MissionBookUnreadableError, ConversationKeyError):
        # 看板的資料夾被換成連結（ADR-0293）、清單檔讀不懂（ADR-0343）：當成沒有
        logger.warning("Task list of a session refused; shown as none")
        return None
    return task_list_view(mission) if mission else None


router.include_router(persistence_router)
