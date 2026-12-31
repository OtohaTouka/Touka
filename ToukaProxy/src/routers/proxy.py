"""Proxy router for handling model requests."""

import asyncio
import logging
from dataclasses import replace
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request  # noqa: TC002

from src.adapters.schemas import (
    AnthropicMessage,
    AnthropicRequest,
    OpenAIChatRequest,
    OpenAIMessage,
)
from src.core.exceptions import ErrorCode, ToukaException
from src.handlers.adapters.base import THINKING_PROFILE_KEY, ThinkingProfile
from src.middleware.layers.monitor import turn_session_id
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity  # noqa: TC001
from src.models.session_persistence import FailedResult, PersistedStreamAdmission
from src.routers.models import Viewer, list_all_models
from src.routers.ui_sessions import _can_access_project, _can_access_session
from src.services.authorization_gateway import project_requester, require_authenticated
from src.services.auto_reviewer import BreakerScope
from src.services.away_permits import away_permits
from src.services.completion import PURPOSE_INLINE_COMPLETION, thinking_profile_for
from src.services.local_execution import begin_local_turn
from src.services.model_manager import model_manager
from src.services.project_place import REQUESTED_PROJECT
from src.services.proxy_service import process_proxy_request
from src.services.running_commands import TURN_MARK_KEY
from src.services.turn_records import start_web_records
from src.utils.async_db import (
    PLACEHOLDER_PROJECT_ID,
    SessionBinding,
    SessionPersistenceError,
    canonical_agent_id,
    session_service,
)
from src.utils.auth_mode import request_is_incognito
from src.utils.away_permit import AWAY_PERMIT
from src.utils.history_manager import TreeMessageManager
from src.utils.local_bridge_gate import LOCAL_TALK_KEY, LocalTalk, Whose
from src.utils.mcp_request_identity import is_group_model
from src.utils.presence import TURN_BREAKER_SCOPE, TURN_PRESENCE, TurnPresence
from src.utils.project_rules_db import read_project_owner
from src.utils.session_scope import is_ui_turn_base
from src.utils.time_utils import get_current_epoch
from src.utils.web_history import web_history

logger = logging.getLogger(__name__)
router = APIRouter(prefix="", tags=["proxy"])

# ADR-0245：聊天端點必須有已驗證身分，沒登入回 401。首裝前的本機領卡（LDH）
# 仍在 get_verified_identity 內處理，照舊發 DebugAgent 卡。
_require_authenticated = require_authenticated

# r55：客戶端用途標頭只能讓 Claude 5.5 少想（比照禁令 16：標頭不是身分，也不碰路由、工具、
# 權限、花費上限）。只認這張表的值（ASCII、不分大小寫、去頭尾空白），其餘一律忽略。
PURPOSE_HEADER = "x-touka-purpose"
_CLIENT_PURPOSES = {"inline-completion": PURPOSE_INLINE_COMPLETION}


def _client_thinking_profile(headers: dict[str, str]) -> ThinkingProfile | None:
    """標頭 → 思考強度；不在白名單（含偽造的用途名、變形、非 ASCII）＝None，不報錯。"""
    raw = headers.get(PURPOSE_HEADER, "")
    purpose = _CLIENT_PURPOSES.get(raw.strip(" \t").lower()) if raw.isascii() else None
    return thinking_profile_for(purpose) if purpose else None


def _apply_identity_to_context(
    ctx: dict[str, Any],
    identity: AgentIdentity,
    *,
    human_principal_id: str | None = None,
) -> None:
    """Apply a verified AgentIdentity to the pipeline context (SSOT helper)."""
    ctx["agent_id"] = identity.agent_id
    ctx["role"] = identity.display_role
    ctx["capabilities"] = identity.capabilities
    ctx["identity"] = identity
    ctx["human_principal_id"] = human_principal_id


def _apply_chat_request_context(
    ctx: PipelineContext,
    request: OpenAIChatRequest | AnthropicRequest,
    fast_request: Request,
    identity: AgentIdentity,
) -> None:
    """兩個聊天端點共用：把已驗證身分、標頭與 UI 旗標寫進 pipeline context。"""
    _apply_identity_to_context(
        ctx,
        identity,
        human_principal_id=getattr(
            fast_request.state,
            "human_principal_id",
            identity.agent_id if identity.is_human else None,
        ),
    )
    ctx[TURN_MARK_KEY] = getattr(fast_request.state, TURN_MARK_KEY, None)  # 指令的起點（ADR-0363）
    ctx["headers"] = {k.lower(): v for k, v in fast_request.headers.items()}
    ctx[THINKING_PROFILE_KEY] = _client_thinking_profile(ctx["headers"])  # 只有 ClaudeAdapter 讀
    # ADR-0081：UI 對話端點顯式啟用可恢復串流（heartbeat／內部呼叫不設此旗標）
    ctx["resumable_stream"] = True
    # ADR-0354：這一輪的審查員擋下次數，建請求時就放；群聊成員與子代理複製 ctx 時共用同一份
    ctx[TURN_BREAKER_SCOPE] = BreakerScope()
    # ADR-0366：「在場」看最後一次操作；送出這則訊息就是一次操作，各入口經串流緩衝更新同一個物件
    ctx[TURN_PRESENCE] = TurnPresence(last_action_at=float(get_current_epoch()))
    # ADR-0086：無痕模式旗標（由 request body 帶入，貫穿管線觸發零殘留閘門）；兩欄任一即無痕
    ctx["incognito"] = request_is_incognito(request)
    # ADR-0087：深入研究旗標（由 request body 帶入，SkillLayer 據此注入研究協調 Skill）
    ctx["deep_research"] = request.deep_research
    # ADR-0161：MCP 動態掛載旗標（輸入列 toggle 逐則帶入，tool.py 據此啟用漸進揭露）
    ctx["mcp_dispatcher"] = request.mcp_dispatcher


async def usable_binding(identity: AgentIdentity, session_id: str) -> SessionBinding | None:
    """這個人能用的對話綁誰、是誰的；不能用 → 403，不存在 → None，讀不到 → 不放行（ADR-0377）.

    聊天與上傳共用。舊前綴的寫法是同一個靈魂：正規化再比。
    """
    try:
        bound = await session_service.session_binding(session_id)
    except SessionPersistenceError:
        raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None
    if bound is None:
        return None
    soul = canonical_agent_id(AgentIdentity(agent_id=bound.agent_id)) if bound.agent_id else None
    if not _can_access_session(identity, soul, bound.owner_user_id):
        logger.warning("Refused a conversation %s cannot use", identity.agent_id)
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    return bound


async def _authorize_request_session(
    request: OpenAIChatRequest | AnthropicRequest, ctx: PipelineContext, identity: AgentIdentity
) -> None:
    """請求帶的對話編號（本文或兩個標頭）要是這個人能用的，兩個聊天端點最先檢查（ADR-0377）.

    不能用 → 403；不存在 → 照舊當新對話；讀不到是誰的 → 不放行。無痕不存檔，但會佔住這個編號，
    一樣要查（ADR-0372）。對話綁的專案另外核對主人（``isolation.policy``），這裡只記要核對誰。

    順便記下這段對話是誰的（``LocalTalk``）：使用者電腦上的檔案只在他自己的對話裡看得到。
    """
    ctx["session_project_requester"] = project_requester(identity)
    session_id = turn_session_id(request, ctx["headers"])
    ctx[LOCAL_TALK_KEY] = LocalTalk(session_id or "", Whose.UNSAVED)
    if session_id is None:
        return
    bound = await usable_binding(identity, session_id)
    if bound is None:
        return
    whose = Whose.OWN if bound.owner_user_id == ctx.get("human_principal_id") else Whose.OTHER
    ctx[LOCAL_TALK_KEY] = LocalTalk(session_id, whose if bound.owner_user_id else Whose.NOBODY)


async def _owner_was_unread(identity: AgentIdentity, project_id: str) -> bool:
    """剛才說看不到，其實是讀不到主人（``_can_access_project`` 兩種都回 False）：再嚴格讀一次."""
    try:
        owner = await read_project_owner(project_id)
    except Exception:
        logger.exception("Could not read who owns the requested project")
        return True
    return identity.is_human and owner == identity.agent_id


async def _authorize_request_project(
    request: OpenAIChatRequest | AnthropicRequest,
    ctx: PipelineContext,
    identity: AgentIdentity,
) -> None:
    """請求帶的專案要請求的人看得到才留下（ADR-0304 2026-11-16 補記）。

    在流程換成靈魂身分之前判斷。看不到、專案不存在、核對出錯都只是這次不帶專案說明，
    不回錯誤（網頁送的是對話綁定的專案，綁定時已檢查過）。佔位編號一律當沒有專案。
    """
    project_id = request.project_id
    if not project_id:
        return
    if project_id == PLACEHOLDER_PROJECT_ID:
        request.project_id = None
        return
    try:
        readable = await _can_access_project(identity, project_id)
    except Exception:
        # 系統失效：留下紀錄，往安全的方向錯（這次不帶專案說明）
        logger.exception("Request project check failed for %s; dropping it", identity.agent_id)
        ctx[REQUESTED_PROJECT] = project_id  # 指令照樣要問它在哪裡，不當成沒有專案（ADR-0378）
        request.project_id = None
        return
    if readable:
        ctx[REQUESTED_PROJECT] = project_id
        ctx["project_authorized"] = True
        # 專案的 AGENTS.md 只在專案主人自己開口、不是群聊時帶（ADR-0363 PR 4）：管理員開別人的
        # 專案時不帶，別人寫的字才不會影響權限比較高的靈魂；查不到主人（含查詢失敗）也不帶
        owner = await session_service.get_project_owner(project_id)
        ctx["project_rules_allowed"] = (
            identity.is_human and identity.agent_id == owner and not is_group_model(request.model)
        )
        return
    logger.warning("Dropped a request project %s cannot read", identity.agent_id)
    if await _owner_was_unread(identity, project_id):
        ctx[REQUESTED_PROJECT] = project_id
    request.project_id = None


def _persistence_conflict() -> HTTPException:
    """版本或這一則對不上：固定的結果，不反射輸入."""
    result = FailedResult(
        status="failed", error_code=ToukaException(ErrorCode.SESSION_SAVE_FAILED).error_id
    )
    return HTTPException(  # noqa: ERROR_SSOT_VIOLATION — 固定 typed precommit 衝突結果，不反射輸入
        status_code=409, detail={"persistence": result.model_dump()}
    )


async def _fill_stored_history(
    request: OpenAIChatRequest | AnthropicRequest,
    session: dict[str, Any],
    admission: PersistedStreamAdmission,
) -> None:
    """本文只有這一則：換成從 ``session``（剛核對過版本的存檔）組的整段歷史（ADR-0386）.

    換完和網頁自己送整段歷史一字不差，後面每一層都不用知道是誰組的。
    """
    if not is_ui_turn_base(session, admission.user_parent_id, admission.assistant_node_id):
        raise _persistence_conflict()
    path = TreeMessageManager.get_linear_path(session["messages"])
    history = await asyncio.to_thread(
        web_history,
        path,
        request.messages[0].content,
        tool_records=not is_group_model(request.model),
        session_id=request.session_id,
        soul=canonical_agent_id(AgentIdentity(agent_id=request.model)),
    )
    if not isinstance(request, AnthropicRequest):
        request.messages = [OpenAIMessage(**one) for one in history]
        return
    # 系統那幾則放另一欄，寫法同 fetchChatStream
    system = [one["content"] for one in history if one["role"] == "system"]
    request.system = system[0] if system else request.system
    request.messages = [AnthropicMessage(**one) for one in history if one["role"] != "system"]


async def _authorize_ui_persistence(
    request: OpenAIChatRequest | AnthropicRequest,
    ctx: PipelineContext,
    identity: AgentIdentity,
) -> None:
    """在 pipeline 換身分之前驗證 owner 並捕捉 requester；版本由 dispatcher 再驗。"""
    admission = request.ui_persistence
    if admission is None:
        return
    if admission.mode == "persistent":
        if not identity.is_human:
            raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
        try:
            snapshot = await session_service.read_persistence_snapshot(request.session_id, identity)
        except SessionPersistenceError:
            raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None
        session = snapshot.session
        if session is not None and not _can_access_session(
            identity,
            session.get("agent_id"),
            session.get("owner_user_id"),
        ):
            raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
        if session is None or snapshot.revision != admission.revision:
            raise _persistence_conflict()
        if admission.stored_history:  # 要在完整紀錄（附過的檔案看最後一則）之前
            await _fill_stored_history(request, session, admission)
        # 記憶來源：這輪已保存的 user 節點（dispatcher 開始生成前會再驗它已保存）；無痕不記
        ctx["source_message_id"] = admission.user_parent_id
        start_web_records(ctx, request, admission, session)  # 完整紀錄（ADR-0382）
        # 持久模式的檢查都過了：換靈魂後的第一輪，任務清單照這一輪的靈魂用這段對話（ADR-0343）
        ctx["ui_persistent_turn"] = True
        talk = ctx.get(LOCAL_TALK_KEY)
        if isinstance(talk, LocalTalk) and talk.session_id == request.session_id:
            ctx[LOCAL_TALK_KEY] = replace(talk, web=True)
        # 在他電腦上跑程式的起點（ADR-0353 PR 6a）：驗過登入卡、這段對話是他的
        await begin_local_turn(ctx, identity, session.get("owner_user_id"))
        # 離開許可（ADR-0374）：沒開也放，跑到一半才開的才看得到；群聊、無痕、別人的對話不放
        if session.get("owner_user_id") == identity.agent_id and not is_group_model(request.model):
            ctx[AWAY_PERMIT] = away_permits.handle(request.session_id, identity.agent_id)
    ctx["ui_requester"] = identity
    ctx["ui_authorized"] = True


@router.post("/messages")
async def proxy_anthropic_messages(
    request: AnthropicRequest,
    fast_request: Request,
    identity: Annotated[AgentIdentity, Depends(_require_authenticated)],
) -> Any:
    """Proxy Anthropic messages request."""
    model_manager.mark_model_seen(AgentIdentity(agent_id=request.model))

    ctx_dict = fast_request.app.state.context.copy()
    ctx = PipelineContext(**ctx_dict)
    _apply_chat_request_context(ctx, request, fast_request, identity)
    await _authorize_request_session(request, ctx, identity)
    await _authorize_request_project(request, ctx, identity)

    await _authorize_ui_persistence(request, ctx, identity)
    response = await process_proxy_request(request, ctx, is_anthropic=True)

    # 自動補發 Token 的攔截：如果是從私有網路降級而來，我們在 Response Header 回傳新 Token
    new_token = getattr(fast_request.state, "new_auth_token", None)
    if new_token and hasattr(response, "headers"):
        response.headers["X-New-Auth-Token"] = new_token

    return response


@router.post("/chat/completions")
async def proxy_chat_completions(
    request: OpenAIChatRequest,
    fast_request: Request,
    identity: Annotated[AgentIdentity, Depends(_require_authenticated)],
) -> Any:
    """Proxy OpenAI chat completions request."""
    model_manager.mark_model_seen(AgentIdentity(agent_id=request.model))

    ctx_dict = fast_request.app.state.context.copy()
    ctx = PipelineContext(**ctx_dict)
    _apply_chat_request_context(ctx, request, fast_request, identity)
    await _authorize_request_session(request, ctx, identity)
    await _authorize_request_project(request, ctx, identity)
    await _authorize_ui_persistence(request, ctx, identity)
    return await process_proxy_request(request, ctx, is_anthropic=False)


@router.get("/models")
async def proxy_models_list(viewer: Viewer) -> Any:
    """OpenAI compatibility endpoint for listing models.

    Mounted at /v1/models.
    """
    return await list_all_models(viewer)
