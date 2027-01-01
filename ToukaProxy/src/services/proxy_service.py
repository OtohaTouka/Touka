"""代理服務模組，負責處理請求管道並轉發至對應的模型服務。"""

import json
import logging
from contextlib import nullcontext
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from src.core.exceptions import ErrorCode, ToukaException
from src.middleware.layers.dev_channel import DevChannelLayer
from src.middleware.layers.environment_notice import EnvironmentChangesLayer
from src.middleware.layers.hooks import HookLayer
from src.middleware.layers.local_folders import LocalFoldersLayer
from src.middleware.layers.monitor import turn_session_id
from src.models.identity import AgentIdentity
from src.services import human_voice
from src.services.chat_trim_wait import closing_saves
from src.services.dispatchers.route_family import same_route_family
from src.services.notes_in_view import without_notes
from src.services.resource_manager import resource_manager
from src.services.stream_buffer_service import stream_buffer_service
from src.utils.async_db import SessionPersistenceError, session_service
from src.utils.log_pictures import without_pictures

from ..middleware.layers.context import ContextLayer
from ..middleware.layers.custom_model_layer import CustomModelLayer
from ..middleware.layers.monitor import MonitorLayer
from ..middleware.layers.native_model_layer import NativeModelLayer
from ..middleware.layers.skill import SkillLayer
from ..middleware.layers.soul import SoulLayer
from ..middleware.layers.tool import ToolLayer
from ..middleware.pipeline import ProxyPipeline
from ..models.context import PipelineContext
from ..services.dispatcher import dispatch_request
from ..utils.brain_persistence import (
    get_last_working_brain,
    record_working_brain,
)
from ..utils.time_utils import get_current_epoch, get_current_taipei_iso

logger = logging.getLogger(__name__)

# Initialize Global Pipeline
pipeline = ProxyPipeline([
    MonitorLayer(),
    HookLayer(),        # ADR-0292：UserPromptSubmit hook（只在 ctx.run_hooks 時）
    ContextLayer(),
    NativeModelLayer(),  # ADR-0111：原生模型預設參數（在 custom/soul 之前→被其覆蓋）
    CustomModelLayer(), # Level 2 自定義模型注入
    SoulLayer(),        # Level 1 靈魂注入
    SkillLayer(),
    ToolLayer(),
    LocalFoldersLayer(),  # ADR-0376：這個靈魂能用電腦上的哪些資料夾
    DevChannelLayer(),  # ADR-0335：有沒看的開發者公告時附一行提醒（暫時功能）
    EnvironmentChangesLayer(),  # ADR-0397：設定改過了；放最後，固定說明寫的是「最尾端」
])

# Note: get_project_context lives in src/utils/async_db.py; home messages come from the mainline

def log_payload(request_id: str, identity: AgentIdentity, model: str, payload: Any) -> None:
    """紀錄請求 Payload 至旋轉日誌檔案；圖片只記是什麼、多大，眼前的筆記只記幾個字."""
    log_path = Path(resource_manager.get_base_path()) / "logs" / "proxy_payload.log"
    resource_manager.make_dir(log_path.parent)

    payload_logger = logging.getLogger("payload_logger")
    if not payload_logger.handlers:
        payload_logger.setLevel(logging.INFO)
        payload_handler = RotatingFileHandler(
            log_path, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        payload_logger.addHandler(payload_handler)
        payload_logger.propagate = False

    log_entry = {
        "timestamp": get_current_taipei_iso(),
        "request_id": request_id,
        "agent_id": identity.agent_id,
        "model": model,
        "payload": without_pictures(payload),
    }
    payload_logger.info(without_notes(json.dumps(log_entry, ensure_ascii=False)))


async def process_proxy_request(
    request: Any, ctx: PipelineContext, is_anthropic: bool = True
) -> Any:
    """處理請求管道：採用中介軟體式架構 (SOLID)。"""
    # UI 請求在開始串流前先登記請求者，hook 執行中也停得下來；停止標在這一則請求上，
    # HookLayer 與開始串流前各看一次（ADR-0292）
    requester = ctx.get("ui_requester")
    session_id = getattr(request, "session_id", None)
    waiting = (
        stream_buffer_service.pending_request(
            session_id, requester, incognito=bool(ctx.get("incognito"))
        )
        if isinstance(requester, AgentIdentity) and isinstance(session_id, str) and session_id
        else nullcontext()
    )
    with waiting as pending:
        ctx["ui_pending"] = pending
        try:
            return await _run_request(request, ctx, is_anthropic)
        except ToukaException as exc:
            # 畫面會把被 hook 擋下的那一則拿掉再存：在等的心跳等它存好，才讀不到它（ADR-0393）
            blocked = exc.code is ErrorCode.HOOK_PROMPT_BLOCKED
            if blocked and pending is not None and not pending.incognito:
                closing_saves.hold_for_screen(session_id, pending.requester)
            raise


async def _refuse_old_home(request: Any, ctx: PipelineContext) -> None:
    """舊家不能開新的一輪：在 hook、組主線、記錄這一輪之前先擋（ADR-0306）.

    對話編號和 MonitorLayer 用同一個解析（本文、兩個標頭）。網頁（帶 ``ui_persistence``）在准入
    交易裡重驗並記新家開始用；IDE 舊路徑、SNS 家模式與外部相容路徑沒有准入交易，在這裡記，主人
    開了口的記號也在這裡留（ADR-0357）。
    請求者不能用這段對話時什麼都不記、不回舊家狀態，交給後面的層照原樣拒絕。
    讀不到紀錄時讓這一輪失敗（不放寬）。
    """
    session_id = turn_session_id(request, ctx.get("headers") or {})
    if session_id is None:
        return
    web = getattr(request, "ui_persistence", None) is not None
    unadmitted = not web and not ctx.get("incognito")
    requester = ctx.get("identity")
    try:
        old = await session_service.check_old_home(
            session_id,
            mark_started=unadmitted,
            requester=requester if isinstance(requester, AgentIdentity) else None,
        )
    except SessionPersistenceError:
        raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None
    if old:
        raise ToukaException(ErrorCode.SESSION_OLD_HOME_READ_ONLY)
    speaker_id = ctx.get("human_principal_id")  # 用 X-Agent-ID 換成靈魂身分之前，背後那個人
    if unadmitted and speaker_id:
        await human_voice.spoke_outside_web(session_id, speaker_id)


async def _run_request(request: Any, ctx: PipelineContext, is_anthropic: bool) -> Any:
    await _refuse_old_home(request, ctx)
    # 真的請求才跑 UserPromptSubmit hook（上下文預覽直接呼叫 pipeline，不經這裡；ADR-0292）
    ctx["run_hooks"] = True
    # 執行處理管道 (Pipeline執行所有的 Middleware Layers)
    await pipeline.execute(request, ctx)
    
    t0 = ctx.get("t0", get_current_epoch())
    request_id = ctx.get("request_id", "unknown")
    identity: AgentIdentity | None = ctx.get("identity")
    is_toukasoul = ctx.get("is_toukasoul", False)
    
    # 指派處理後的 model_name (可能已被 SoulLayer 更改)
    model_name = getattr(request, "model", "Unknown")
    
    # 紀錄 Payload（ADR-0086：無痕模式不寫 payload 日誌——零殘留）
    if not ctx.get("incognito"):
        payload_data = request.model_dump(exclude_none=True) if hasattr(request, "model_dump") else str(request)
        log_payload(request_id, identity or AgentIdentity(agent_id="System"), model_name, payload_data)

    if is_anthropic:
        ctx.update({"is_native": True})

    try:
        response = await dispatch_request(
            model_name, request, identity or AgentIdentity(agent_id="System"), request_id, t0, ctx
        )
        if is_toukasoul and identity and identity.agent_id.lower() != "system":
            record_working_brain(identity, model_name)
        return response
    except ValueError as ve:
        logger.exception("Request to %s failed", model_name)
        raise ToukaException(ErrorCode.SYSTEM_ERROR) from ve
    except Exception as e:
        if isinstance(e, ToukaException) and e.code in (
            ErrorCode.PROMPT_STOPPED, ErrorCode.AUTH_PERMISSION_DENIED,
        ):
            raise  # 按了停止（ADR-0292）、失去存取（ADR-0372）：不記錯誤、不換備援
        logger.exception(f"⚠️ Primary brain ({model_name}) failed")
        if is_toukasoul and identity:
            fallback_model = get_last_working_brain(identity)
            if fallback_model and fallback_model.lower() != model_name.lower():
                if not same_route_family(model_name, fallback_model):
                    logger.warning(
                        "⛔ 跨廠商備援已關閉：主要模型 %s 失敗，不改用其他家族的 %s",
                        model_name,
                        fallback_model,
                    )
                    raise
                logger.info(
                    f"🔄 Attempting fallback to reliable brain: {fallback_model}"
                )
                request.model = fallback_model
                try:
                    return await dispatch_request(
                        fallback_model, request, identity or AgentIdentity(agent_id="System"), request_id, t0, ctx
                    )
                except Exception as fe:
                    logger.error(
                        f"❌ Fallback brain ({fallback_model}) also failed: {fe}"
                    )
        raise e