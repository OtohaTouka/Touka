"""心跳路由 (Heartbeat Router).

處理心跳喚醒與連通性測試。
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import uuid
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from collections.abc import AsyncIterable, Awaitable, Callable

    from pydantic import ValidationInfo

    from src.services.after_turn import Claim, WaitingKind
    from src.services.continuity_events import HeartbeatEnd, HeartbeatSkip
    from src.services.schedule_book import Booked
    from src.services.turn_checkpoints import TurnCheckpoint

    # 一段迴圈怎麼結束：deferred 是讓人先，剩下的在等，這次心跳還沒結束
    _LoopEnd = HeartbeatEnd | Literal["deferred"]

import httpx
import jwt
from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request, Response  # noqa: TC002
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from memory_server.utils.content_guard import sanitize_memory_content
from pydantic import BaseModel, Field, field_validator

from src.adapters.schemas import OpenAIChatRequest, OpenAIMessage
from src.config import HEARTBEAT_EXTERNAL_URL, HEARTBEAT_TOKEN
from src.core.exceptions import ErrorCode, ToukaException
from src.core.security import AuthSecretManager
from src.middleware.layers.context import inject_openai_system, project_block
from src.middleware.layers.dev_channel import DevChannelLayer
from src.middleware.layers.tool import ToolLayer
from src.models.context import PipelineContext
from src.models.heartbeat_schedule import HeartbeatSchedule
from src.models.identity import AgentIdentity  # noqa: TC001
from src.models.schedule_view import ConfirmSchedules, ScheduleView  # noqa: TC001
from src.models.session_persistence import SavedResult, SessionChanges
from src.models.user import User  # noqa: TC001
from src.routers.auth import get_auth_service, get_current_user
from src.routers.ui_sessions import _can_access_session
from src.services import destructive_ops, home_handover, recall_service, schedule_book
from src.services.activity_registry import activity_registry
from src.services.after_turn import Waiting, after_turn
from src.services.auth_service import AuthService  # noqa: TC001
from src.services.authorization_gateway import project_requester, require_admin_authority
from src.services.auto_reviewer import NO_REVIEW_USAGE, REVIEW_USAGE_CTX
from src.services.autonomy import autonomy_service
from src.services.chat_trim_wait import closing_saves
from src.services.command_place import PROJECT_SPACE
from src.services.continuity_events import (
    heartbeat_run_key,
    record_heartbeat_finished,
    record_heartbeat_skipped,
    record_heartbeat_started,
)
from src.services.continuity_service import (
    HEARTBEAT_PROJECT,
    HEARTBEAT_TRIGGERS,
    RETRIGGER,
    SCHEDULE_MODES,
    HeartbeatWake,
    inject_continuity,
    inject_heartbeat_minimal_continuity,
)
from src.services.dispatcher import dispatch_request
from src.services.git_turn_changes import turn_files_tracker
from src.services.heartbeat_schedule_bridge import HeartbeatScheduleBridge
from src.services.hooks.lifecycle import notify_heartbeat_start, notify_heartbeat_stop
from src.services.hooks.stopping import (
    STOP_BASELINE_KEY,
    request_stopped,
    stop_baseline,
    stopped_since_start,
)
from src.services.identity_router import get_verified_identity
from src.services.identity_service import identity_service
from src.services.isolation.policy import owner_refusal, usable_project
from src.services.mainline_service import inject_mainline
from src.services.model_manager import model_manager
from src.services.parent_turn import CUT_BEFORE, CUT_FOR_PERSON, YIELDS_TO_PERSON, person_waiting
from src.services.permission_service import permission_service
from src.services.project_place import PROJECT_ELSEWHERE
from src.services.project_rules_context import PROJECT_RULES_KEY
from src.services.resource_manager import resource_manager
from src.services.rhythm_service import rhythm_service
from src.services.running_commands import (
    RUNS_FOR_KEY,
    TURN_MARK_KEY,
    running_commands,
    soul_scope,
    user_scope,
)
from src.services.sliding_window_service import sliding_window_service
from src.services.soul_service import soul_service
from src.services.stream_buffer_service import stream_buffer_service
from src.services.turn_checkpoints import NO_CHECKPOINT, pulse_checkpoint
from src.services.turn_records import close_records, start_records
from src.services.turn_spend import TURN_SPEND
from src.services.web_access import WEB_ACCESS_KEY, web_access_for
from src.utils import user_intent
from src.utils.async_db import (
    PLACEHOLDER_PROJECT_ID,
    SessionPersistenceError,
    new_home_after_write,
    session_service,
)
from src.utils.auth_mode import AuthMode, authorize_auth_mode, mode_for_level  # noqa: TC001
from src.utils.brain_persistence import get_active_brain
from src.utils.history_manager import TreeMessageManager
from src.utils.interrupted_turn import (
    ENDED_BY_FIELD,
    GENERATION_FAILED_FIELD,
    interrupted_node_fields,
)
from src.utils.progress_events import TURN_LIMIT_ENDS, TURN_SPEND_CAP
from src.utils.secret_text import sanitize_error_text
from src.utils.session_scope import channel_session_id
from src.utils.task_utils import spawn_logged
from src.utils.text_position import utf16_len
from src.utils.time_utils import format_epoch_to_taipei, get_current_epoch
from src.utils.tool_records import RECORD_DETAILED, annotate_history
from src.utils.tool_step_collector import ToolStepCollector
from src.utils.turn_notices import NOTICES_FIELD


def verify_heartbeat_token(
    request: Request,  # noqa: TC002  — for X-Heartbeat-Token header
    req: HeartbeatAwakenRequest,  # body token as fallback (SSOT: single source)
) -> str:
    """Validate and return the heartbeat service token (SOLID-SRP SSOT).

    Owns ALL token-validation logic so awaken_agent body stays clean.
    Supports two token sources (header wins over body) and two validation
    strategies (plain secret comparison, then JWT):

    1. Extract: X-Heartbeat-Token header  OR  req.token body field
    2. Validate:
       a. If HEARTBEAT_TOKEN is set and matches → accepted
       b. Otherwise → decode as service JWT (sub="heartbeat", type="service")
    3. Raise ToukaException(HEARTBEAT_INVALID_TOKEN) on any failure
    """
    service_token: str = request.headers.get("X-Heartbeat-Token") or req.token

    if not service_token:
        raise ToukaException(ErrorCode.HEARTBEAT_INVALID_TOKEN)

    # Strategy A: plain secret comparison (fast path for scripts / Heartbeat service)
    # #2/#5 fix: constant-time comparison (secrets.compare_digest) to remove the
    # token-length/prefix timing side-channel, matching the project's compare_digest
    # standard for shared secrets. bytes operands avoid a non-ascii TypeError.
    if HEARTBEAT_TOKEN and secrets.compare_digest(service_token.encode(), HEARTBEAT_TOKEN.encode()):
        return service_token

    # Strategy B: JWT validation (standard inter-service auth)
    try:
        payload = jwt.decode(service_token, AuthSecretManager.get_secret(), algorithms=["HS256"])
        if payload.get("type") != "service" or payload.get("sub") != "heartbeat":
            raise ToukaException(ErrorCode.HEARTBEAT_INVALID_TOKEN)  # noqa: TRY301
    except ToukaException:
        raise
    except Exception:
        raise ToukaException(ErrorCode.HEARTBEAT_INVALID_TOKEN) from None

    return service_token


router = APIRouter(prefix="/heartbeat", tags=["heartbeat"])
logger = logging.getLogger(__name__)


class HeartbeatScheduleRoute(APIRoute):
    """Sanitize input errors only for human schedule management routes."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        """Keep authentication while replacing raw Pydantic diagnostics."""
        original = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await original(request)
            except RequestValidationError:
                raise ToukaException(ErrorCode.HEARTBEAT_SCHEDULE_INVALID) from None

        return handle


schedule_router = APIRouter(
    prefix="/schedules", tags=["heartbeat"], route_class=HeartbeatScheduleRoute
)


def _human_identity(user: User) -> AgentIdentity:
    return AgentIdentity(
        agent_id=user.id,
        is_human=True,
        human_role="admin" if user.role == "admin" else "normal",
        owned_agents=user.owned_agents,
    )


def _human_schedule_bridge(user: User) -> HeartbeatScheduleBridge:
    identity = _human_identity(user)

    def can_manage(agent_id: str) -> bool:  # noqa: IDENTITY_SSOT
        return resource_manager.is_owner(AgentIdentity(agent_id=agent_id), identity)

    return HeartbeatScheduleBridge(HEARTBEAT_EXTERNAL_URL, HEARTBEAT_TOKEN, can_manage, user.id)


@schedule_router.get("", response_model=list[ScheduleView])
async def list_human_heartbeat_schedules(
    response: Response,
    user: User = Depends(get_current_user),  # noqa: B008
) -> list[ScheduleView]:
    """List schedules visible to the freshly authenticated human owner."""
    schedules, revision = await _human_schedule_bridge(user).list()
    response.headers["ETag"] = revision
    return schedules


@schedule_router.post("", response_model=HeartbeatSchedule)
async def upsert_human_heartbeat_schedule(
    schedule: HeartbeatSchedule,
    if_match: str | None = Header(default=None),  # noqa: B008
    user: User = Depends(get_current_user),  # noqa: B008
) -> HeartbeatSchedule:
    """Upsert an owned schedule through the revision-checked service bridge."""
    return await _human_schedule_bridge(user).upsert(schedule, if_match)


@schedule_router.post("/confirm")
async def confirm_human_heartbeat_schedules(
    which: ConfirmSchedules,
    if_match: str | None = Header(default=None),  # noqa: B008
    user: User = Depends(get_current_user),  # noqa: B008
) -> dict[str, str]:
    """Put schedules Touka does not recognize under this person's name, all or none."""
    await _human_schedule_bridge(user).confirm(which.ids, if_match)
    return {"status": "confirmed"}


@schedule_router.delete("/{schedule_id:path}")
async def delete_human_heartbeat_schedule(
    schedule_id: str,
    if_match: str | None = Header(default=None),  # noqa: B008
    user: User = Depends(get_current_user),  # noqa: B008
) -> dict[str, str]:
    """Delete an owned schedule without revealing inaccessible identifiers."""
    await _human_schedule_bridge(user).delete(schedule_id, if_match)
    return {"status": "deleted"}


router.include_router(schedule_router)


# 心跳只跑 ToolLayer（KF-4）；不跑 MonitorLayer：它會清掉中斷旗標、改寫 session 與原意
_HEARTBEAT_TOOL_LAYER = ToolLayer()
# ADR-0335：有沒看的開發者公告時附一行（同聊天 pipeline 的最後一層；暫時功能）
_HEARTBEAT_DEV_CHANNEL_LAYER = DevChannelLayer()


def _resolve_request_auth_level(req: HeartbeatAwakenRequest) -> str:
    """設定時決定的會話權限（hitl-unification H1，決策 3）。

    明確 ``auth_level``（三模式，Literal 已驗證）優先；未帶則沿用 security_level
    舊映射（DA24 fail-safe）。回傳值即整個 heartbeat 會話的 ctx.auth_level。
    """
    if req.auth_level:
        return req.auth_level
    resolved = mode_for_level(req.security_level)
    if resolved == "Manual":
        logger.warning(
            "⚠️ [Heartbeat] Unknown security_level %r — failing safe to Manual.",
            req.security_level,
        )
    return resolved


WAKE_FIELD_MAX = 32  # /awaken 的 trigger、schedule_mode 最長幾個字（ADR-0322 PR 3）
DUE_AT_MAX = 9_999_999_999_999  # /awaken 的 due_at 最晚到幾毫秒（2286 年）；再大資料庫放不下
# 補充句在固定開頭之後寫第幾個脈衝（ADR-0322 PR 3 心跳-2）
PULSE_NUDGE_COUNT = "（第 {pulse}／{total} 個脈衝）"
RERUN_SESSION = "rerun_session"  # ctx 的鍵：重新觸發的是哪段對話；只有 /retrigger 會寫
PUT_BACK_NEXT = "put_back_next"  # ctx 的鍵：這個脈衝寫的還沒進對話，剩下的要等它接回（ADR-0393）
SCHEDULE_RUN = "schedule_run"  # ctx 的鍵：這是哪個排程的哪一次；只有排程到點會寫（ADR-0400）
_NOT_RUN = {"status": "skipped", "message": "This schedule does not run now.", "session_id": None}


class HeartbeatAwakenRequest(BaseModel):
    """心跳喚醒請求模型。"""

    token: str
    # Identity SSOT — override via request body。validate_default=True 確保字串預設值
    # 也經過 AgentIdentity 的 before-validator 轉為物件（Pydantic v2 預設不驗證 default）。
    agent_id: AgentIdentity = Field(default="DebugAgent", validate_default=True)
    session_id: str = "pulse_channel_default"
    session_mode: str = "independent"  # "independent" | "home"
    security_level: str = "safe"  # "safe" | "full"
    # hitl-unification H1（決策 3）：無人 session 的權限在「設定時」就明確決定——
    # 本欄位優先於 security_level 映射，只收三模式新名稱；None＝沿用 safe/full 映射。
    # 整個 heartbeat 會話（全部 pulse）都以此 ctx.auth_level 運行（ToolLayer 保留這個值、
    # 不採 session row 的模式；也不回寫 session row——home 模式共用人類的家會話，不得
    # 踩掉人類 AuthSwitcher 的選擇）。
    auth_level: AuthMode | None = None
    pulse_count: int = 1  # 總共要發動幾次 Pulse (叫醒次數)
    # 每次 Pulse 的工具輪上限 (None＝全域保險絲，全域 0 時退無人保底 50)
    pulse_slots: int | None = None
    init_prompt: str = (  # default prompt for heartbeat awakening
        "妳剛從沉睡中醒來。這是妳的「自主心跳時間」，請檢查記憶與檔案，看看是否有需要整理的事項或新的發現？"
    )
    model_override: str | None = None
    # 被誰叫醒（ADR-0322 PR 3）：ToukaHeartbeat 帶；舊版不帶、看不懂的值都當「沒有說明」，
    # 不回 422（兩邊版本不一致時排程不會失敗）。內部的重跑值從這裡進不來。
    trigger: str | None = Field(default=None, max_length=WAKE_FIELD_MAX)
    schedule_mode: str | None = Field(default=None, max_length=WAKE_FIELD_MAX)
    schedule_id: str | None = None  # 排程到點才帶，三個一起（ADR-0400）；誰排的不收
    due_at: int | None = Field(default=None, ge=1, le=DUE_AT_MAX)  # 原定時間，毫秒
    when: str | None = None  # 時間設定（``HeartbeatSchedule.when()``）

    @field_validator("trigger", "schedule_mode")
    @classmethod
    def _known_or_unstated(cls, value: str | None, info: ValidationInfo) -> str | None:
        known = HEARTBEAT_TRIGGERS if info.field_name == "trigger" else SCHEDULE_MODES
        if value is None or value in known:
            return value
        logger.warning("💓 [Awaken] Unrecognized %s; treated as not stated.", info.field_name)
        return None


class HeartbeatRetriggerRequest(BaseModel):
    """UI 一鍵重新觸發請求（重跑上次中斷的背景會話）。"""

    agent_id: AgentIdentity  # Identity SSOT
    session_id: str
    pulse_count: int | None = None  # 沒帶就跑上次剩下的（ADR-0393）


def _resolve_pulse_model(identity: AgentIdentity, model_override: str | None) -> str:
    """脈衝送出用的模型名，和聊天同一個入口（ADR-0250 A5）；沒設或名字模糊丟出真正的碼（A3）。"""
    brain = model_override or get_active_brain(identity)
    if not brain:
        raise ToukaException(ErrorCode.AGENT_BRAIN_NOT_SET)
    return model_manager.request_model_name(brain)


def _pulse_model_name(identity: AgentIdentity, model_override: str | None) -> str | None:
    """背景迴圈每個脈衝用：解析不出來記 log 回 None，由迴圈結束這次 run。"""
    try:
        return _resolve_pulse_model(identity, model_override)
    except ToukaException as exc:
        logger.warning("💓 [Pulse] %s has no usable model (%s); run ended.", identity.agent_id,
                       exc.code.name)
        return None


_LIMIT_LOG = {"quota": "Daily autonomy quota exhausted", "budget": "Cost cap reached"}


def _autonomy_limit(identity: AgentIdentity) -> Literal["quota", "budget"] | None:
    """每日自主配額用完回 quota、到花費上限回 budget（ADR-0146）；入口與每個脈衝前共用。"""
    if not autonomy_service.check_quota(identity):
        return "quota"
    if autonomy_service.is_over_budget(identity):
        return "budget"
    return None


@dataclass
class _Run:
    """一次心跳做到哪：中途讓人先時，剩下的帶著它接著數（ADR-0393）."""

    key: str
    total: int
    home: bool
    t0: float
    prompt: str = ""  # 排程的提示；重新觸發的沒有
    started: bool = False  # 已經記過開始
    done: int = 0
    turns: int = 0
    error: object = None
    booked: Booked | None = None  # 排程的哪一次，結束時記下來（ADR-0400）


def _why_stop(
    session_id: str, identity: AgentIdentity, run_stop: dict[str, Any], since: int, run: _Run
) -> _LoopEnd | None:
    """下一個脈衝開始之前：重置、按過停止、配額或花費用完就結束；有人在用這段對話就讓他先.

    寫進去會移走那一輪的基底，它做過的事就存不進去（ADR-0372）。
    """
    if destructive_ops.disturbed(identity, since):
        logger.info(
            "🛑 [Heartbeat-BG] %s is being reset or deleted before pulse %d; stopping.",
            identity.agent_id, run.done + 1,
        )
        return "interrupted"
    if request_stopped(run_stop):
        logger.info(
            "🛑 [Heartbeat-BG] Interrupted before pulse %d; stopping remaining pulses.",
            run.done + 1,
        )
        return "interrupted"
    # ADR-0146：每日自主配額（決策 2：只計無人 pulse）與成本上限閘的
    # 前置執法點——耗盡即停剩餘 pulses；和入口共用同一組檢查（ADR-0323）。
    limit = _autonomy_limit(identity)
    if limit is not None:
        logger.warning(
            "⛔ [Heartbeat-BG] %s for %s; skipping remaining pulses (%d/%d done).",
            _LIMIT_LOG[limit], identity.agent_id, run.done, run.total,
        )
        return limit
    if home_handover.conversation_busy(
        identity, session_id, incognito=False, own_heartbeat=False
    ):
        logger.info(
            "💓 [Heartbeat-BG] %s has a turn running; pulse %d of %s waits for it.",
            session_id, run.done + 1, identity.agent_id,
        )
        return "deferred"
    return None


async def _run_pulse(
    session_id: str, identity: AgentIdentity, model_override: str | None, ctx: PipelineContext,
    pulse_slots: int | None, run: _Run,
) -> _LoopEnd | None:
    """跑下一個脈衝，記下做到第幾個；沒有可用的模型、模型失敗或讓人先時回結束的原因."""
    # P4：背景活動登記（→ /stats background_activity → UI「背景跑中」脈衝 i/N）
    activity_registry.set_activity(
        session_id,
        {
            "kind": "heartbeat",
            "current": run.done + 1,
            "total": run.total,
            "agent": identity.agent_id,
        },
    )
    logger.info("🌈 [Heartbeat-BG] Executing Pulse %d/%d...", run.done + 1, run.total)
    # ctx 由每個脈衝共用：先清掉上一次留下的模型失敗記號與種類，審查員花費的累計也從零算，
    # 每個脈衝是一則回覆
    wake = ctx.get("heartbeat_wake")  # 入口給的被誰叫醒；沒給就是沒有說明
    wake = wake if isinstance(wake, HeartbeatWake) else HeartbeatWake()
    rounds = rhythm_service.get_effective_rounds(
        autonomy_service.config, pulse_slots, headless=True
    )
    ctx["heartbeat_wake"] = replace(wake, pulse=run.done + 1, total=run.total, rounds=rounds)
    ctx["model_failed"] = False
    ctx["model_error_type"] = None
    ctx[REVIEW_USAGE_CTX] = NO_REVIEW_USAGE
    ctx[TURN_SPEND] = None  # 每個脈衝一本新的帳、一份上限（ADR-0372）
    ctx[CUT_BEFORE] = bool(ctx.get(CUT_FOR_PERSON))  # 這次是被切斷的那個脈衝重跑
    ctx[CUT_FOR_PERSON] = ctx[PUT_BACK_NEXT] = False
    ctx[YIELDS_TO_PERSON] = get_current_epoch()  # 從這裡起有人說話，下一步就停下（ADR-0393）
    turns = await _execute_single_pulse(
        session_id, identity, model_override, ctx, pulse_slots, run.t0, run.prompt
    )
    if turns is None:  # 沒有可用的模型（ADR-0250 A3）：已記 log，結束這次迴圈
        return "no_model"
    if not ctx[CUT_FOR_PERSON]:  # 做到一半的不算做完，之後再跑一次
        run.done += 1
    run.turns += turns
    autonomy_service.mark_pulse_done(identity, run.key, run.done)
    if ctx.get("model_failed"):  # StopFailure 已發；剩下的不跑，免得重複寫錯誤、扣配額
        # 花到這個脈衝的上限也停：再跑下去那則底下就有節點，不能按「繼續」了
        run.error = ctx.get("model_error_type")  # 記事件時對照白名單（ADR-0318）
        return "budget" if run.error == TURN_SPEND_CAP else "model_error"
    if run.done < run.total and (ctx[CUT_FOR_PERSON] or ctx[PUT_BACK_NEXT]):
        return "interrupted" if request_stopped(ctx) else "deferred"
    return None


def _finish_run(
    identity: AgentIdentity, session_id: str, run: _Run, since: int, end: HeartbeatEnd
) -> None:
    """整次做完或不做了：通知、記結束、清掉「沒做完」的標記；都不 await（被取消時也安全）."""
    try:
        if run.started:  # 重置或刪除中也要通知
            notify_heartbeat_stop(
                identity, session_id, pulses_total=run.total, pulses_done=run.done, end=end
            )
        # 丙-4：正在或開跑之後曾經重置、刪除，結束事件不寫
        if run.started and not destructive_ops.disturbed(identity, since):
            record_heartbeat_finished(
                identity, session_id, run.key, pulses_total=run.total, pulses_done=run.done,
                turns=run.turns, end=end, error=run.error,
            )
    finally:
        # P5c：背景迴圈結束（正常或例外），清除 in-flight 標記（不再算「未完成」）。被取消（Touka
        # 正在關機）的留著，重開後列在「上次沒做完的事」
        if end != "cancelled" or destructive_ops.disturbed(identity, since):
            autonomy_service.clear_heartbeat_in_flight(identity, run.key)
        if run.booked and end != "cancelled":
            ends = {"completed": "done", "interrupted": "stopped", "busy": "refused"}
            to = ends.get(end, "failed")
            reason = {"done": None, "stopped": "stopped"}.get(to, end)
            spawn_logged(schedule_book.note(run.booked, to, reason), "schedule_run_end")


def _wait_for_the_rest(
    session_id: str, identity: AgentIdentity, model_override: str | None, ctx: PipelineContext,
    pulse_slots: int | None, run: _Run, since: int,
) -> None:
    """剩下的脈衝排到那一輪收尾之後；不跑了才記這次心跳的結束（ADR-0393）."""

    def dropped(reason: HeartbeatSkip | None) -> None:
        _finish_run(
            identity, session_id, run, since, "busy" if reason == "busy" else "interrupted"
        )

    async def start(claim: Claim) -> None:
        try:
            person = run.booked and run.booked.person_id
            now_as, _since = _check_owner(identity, get_auth_service(), person)  # 角色可能換過
            scopes = {soul_scope(identity)}
            if person := ctx.get(RUNS_FOR_KEY):
                scopes.add(user_scope(person))
            if running_commands.lost_since(scopes, ctx.get(TURN_MARK_KEY)):
                raise ToukaException(ErrorCode.HEARTBEAT_ORPHAN_AGENT)  # noqa: TRY301
            await _refuse_old_home(session_id, identity)
            now = (await session_service.read_execution_snapshot(session_id, identity)).session
            if now is None:
                raise ToukaException(ErrorCode.SESSION_NOT_FOUND)  # noqa: TRY301
            linear = TreeMessageManager.get_linear_path(now["messages"])
            # 重新觸發的原意是人最後說的話：讓他先說的那一句也算；沒有人回過的（被擋下的）不算
            if ctx.get(RERUN_SESSION) and not user_intent.said_in(linear[-1] if linear else {}):
                ctx["user_intent"] = user_intent.retrigger_intent(linear)
        except Exception:
            logger.warning("💓 [Heartbeat] The rest of a run did not start.", exc_info=True)
            dropped(None)
            return
        ctx[STOP_BASELINE_KEY] = claim.stops
        await _process_heartbeat_loop(
            session_id, now_as, model_override, ctx, run.total, pulse_slots, run.t0, "",
            run.home, not_disturbed_since=since, claim=claim, run=run,
        )

    after_turn.defer(Waiting(identity, session_id, "rest", run.t0, since, start, dropped))


def _failed_pulse_fields(ctx: PipelineContext, fields: dict[str, Any]) -> dict[str, Any]:
    """模型失敗的脈衝那則的欄位.

    已經寫出的文字照存，節點加旗標，記號由組歷史時加（ADR-0318）；一個字都沒寫也留一個節點
    （ADR-0322 PR 2）。花費上限、廠商忙線或額度用完停下的可以按「繼續」（ADR-0372、ADR-0373）；
    原因事件只送網頁，這裡看 ctx。
    """
    if not ctx.get("model_failed"):
        return fields
    reason = ctx.get("model_error_type")
    if reason in TURN_LIMIT_ENDS:
        return {**interrupted_node_fields(fields), ENDED_BY_FIELD: reason}
    return {**fields, GENERATION_FAILED_FIELD: True}


def _refuse_unrunnable(
    identity: AgentIdentity, model_override: str | None, since: int, session_id: str
) -> None:
    """跑不了就不寫初始提示（ADR-0323）：模型、每日配額、花費上限先看。

    擋下時記一筆略過原因（找或建對話期間開始重置、清除或刪除的不記，ADR-0287），回真正的錯誤碼；
    配額與花費共用 ``AUTONOMY_LIMIT_REACHED``，原因只寫在略過事件裡。
    """
    reason: HeartbeatSkip | None = None
    error: ToukaException | None = None
    try:
        _resolve_pulse_model(identity, model_override)
    except ToukaException as exc:
        error = exc
        reason = "no_brain" if exc.code is ErrorCode.AGENT_BRAIN_NOT_SET else "no_model"
    if error is None:
        reason = _autonomy_limit(identity)
        if reason is not None:
            error = ToukaException(ErrorCode.AUTONOMY_LIMIT_REACHED)
    if error is None or reason is None:
        return
    logger.warning("💓 [Heartbeat] %s cannot run (%s); not awakened.", identity.agent_id, reason)
    if not destructive_ops.disturbed(identity, since):
        record_heartbeat_skipped(identity, reason, session_id=session_id)
    raise error


async def _read_pulse(
    stream: AsyncIterable[str | bytes],
    ctx: PipelineContext,
    steps: ToolStepCollector,
    checkpoint: TurnCheckpoint,
) -> str:
    """讀完一個脈衝的串流，回傳寫出的文字；dispatcher 沒接住的例外照模型失敗收：留著、標出錯."""
    said = ""
    try:
        async for chunk in stream:
            if isinstance(chunk, bytes):
                chunk = chunk.decode("utf-8")
            steps.feed_sse(chunk)
            said += _pulse_text(chunk)
            await checkpoint.progress(said, steps)
    except Exception:
        logger.exception("💓 [Pulse] The stream broke; what was done so far is kept.")
        ctx["model_failed"] = True
    finally:  # 關機、或讀完還沒存進對話就被重開：全部的字都在，重開時接回
        await checkpoint.end_abruptly("running", said, steps)
    return said


def _pulse_text(chunk: str) -> str:
    """一段 SSE 裡的回覆文字；小提示（ADR-0322 PR 2b）由收集器存進節點，不接進回覆."""
    text = ""
    for line in chunk.split("\n\n"):
        line = line.strip()
        if not line.startswith("data: ") or line == "data: [DONE]":
            continue
        try:
            data = json.loads(line[6:])
            if data.get("choices"):
                text += data["choices"][0].get("delta", {}).get("content") or ""
            elif data.get("type") == "content_block_delta":
                text += data.get("delta", {}).get("text", "")
        except Exception:  # noqa: S112
            continue
    return text


async def _store_pulse(
    save: Callable[[], Awaitable[None]], checkpoint: TurnCheckpoint, identity: AgentIdentity,
    ctx: PipelineContext, text: str, fields: dict[str, Any],
) -> None:
    """這個脈衝寫的存進對話；有人在等或存不進去時定稿，輪到時接在他那句前面（ADR-0393）."""
    if checkpoint is NO_CHECKPOINT or not person_waiting(ctx):
        try:
            await save()
        except (ToukaException, SessionPersistenceError) as exc:
            refused = isinstance(exc, ToukaException) and exc.code != ErrorCode.SESSION_SAVE_FAILED
            if refused or checkpoint is NO_CHECKPOINT:  # 換了主人、對話不在了：不再跑
                await checkpoint.keep(text, fields)
                raise
        else:
            return
    await checkpoint.keep(text, fields, next_for=identity)
    ctx[PUT_BACK_NEXT] = True


async def _project_for_pulse(
    ctx: PipelineContext, session: dict[str, Any], identity: AgentIdentity
) -> str:
    """這段對話綁的專案：對話主人還能用這個靈魂，他（重新觸發時是按的那個人）又看得到才帶.

    專案的 AGENTS.md 只在對話主人就是專案主人、擁有這個靈魂，重新觸發也是他按的時候帶。有記是誰
    排的，他也要看得到，檔案、git、指令也照他核對（ADR-0400）；更新前就有的，那些工具不核對。
    """
    users = get_auth_service().get_all_users()
    owner = next(
        (u for u in users if u.id == session.get("owner_user_id") and u.is_active), None
    )
    if owner is None or not resource_manager.is_owner(identity, _human_identity(owner)):
        return ""
    project_id = session.get("project_id")
    if not ctx.get(RERUN_SESSION):
        owns = {"session_project_requester": project_requester(_human_identity(owner))}
        project_id = await usable_project(owns, project_id)
    project_id = await usable_project(ctx, project_id)
    if project_id is None:
        return ""
    project_owner = await session_service.get_project_owner(project_id)
    ctx["project_rules_allowed"] = (
        identity.agent_id in owner.owned_agents
        and project_owner == owner.id == ctx.get(RUNS_FOR_KEY, owner.id)  # 不知道誰排的不寫這格
    )
    return await project_block(project_id, ctx)


async def _add_project(
    request: OpenAIChatRequest, ctx: PipelineContext, session: dict[str, Any],
    identity: AgentIdentity,
) -> None:
    """專案說明與規則接在 system 後面（ADR-0393）；讀不到就不帶、心跳照跑。每個脈衝重讀一次."""
    ctx["project_rules_allowed"] = ctx[PROJECT_ELSEWHERE] = ctx[HEARTBEAT_PROJECT] = False
    ctx[PROJECT_RULES_KEY] = ctx[PROJECT_SPACE] = None
    try:
        block = await _project_for_pulse(ctx, session, identity)
    except Exception:
        logger.exception("💓 [Pulse] The project of this conversation could not be read.")
        return
    if block:
        inject_openai_system(request.messages, block)
        ctx[HEARTBEAT_PROJECT] = True


async def _execute_single_pulse(
    final_session_id: str,
    identity: AgentIdentity,
    model_override: str | None,
    ctx: PipelineContext,
    pulse_slots: int | None,
    t0: float,
    init_prompt: str,
) -> int | None:
    """執行單次脈衝任務：載入最新歷史 -> 確保以 User 結尾 -> 調度請求 -> 解析並持久化。

    沒有可用的模型時回 None（已記 log、沒有任何寫入），由背景迴圈結束這次 run（ADR-0250 A3）。
    """
    request_id = str(uuid.uuid4())
    model_name = _pulse_model_name(identity, model_override)
    if model_name is None:
        return None
    # 重新觸發的第一個脈衝真的開始了，「上次沒做完」那筆才拿掉：全部略過時還能再按（ADR-0372）
    autonomy_service.clear_interrupted_run(str(ctx.get(RERUN_SESSION) or ""))

    # 0. 載入最新會話狀態
    snapshot = await session_service.read_execution_snapshot(final_session_id, identity)
    session_data = snapshot.session
    if not session_data:
        logger.error(f"❌ [Pulse] Session {final_session_id} not found.")
        return 0

    tree_history = session_data["messages"]
    revision = snapshot.revision

    async def save_pulse() -> None:
        nonlocal revision
        result = await session_service.conditional_save_session(
            final_session_id,
            revision,
            SessionChanges(messages=tree_history, updatedAt=int(get_current_epoch() * 1000)),
            identity,
        )
        if not isinstance(result, SavedResult):
            # CAS 失敗也可能是綁定在串流期間改變，先保留精確的歸屬拒絕；
            # 對話不在了（刪掉、又建了別的）、它接在後面的那一則被刪掉的也分開。
            now = await session_service.read_execution_snapshot(final_session_id, identity)
            above = tree_history["messages"][tree_history["currentId"]].get("parentId")
            if now.session is None or above not in now.session["messages"]["messages"]:
                raise ToukaException(ErrorCode.SESSION_NOT_FOUND)
            last = TreeMessageManager.get_linear_path(now.session["messages"])[-1:]
            if {n["id"] for n in last if n["role"] == "user"} - {above} and not person_waiting(ctx):
                # 他那則存好了（可能只有附件）、請求還在路上：等它先到，現在改對話會讓它對不上版本
                closing_saves.expect_next(final_session_id)
            raise ToukaException(ErrorCode.SESSION_SAVE_FAILED)
        revision = result.revision

    # nudge 前綴與 <continuity> 的現在時間用同一個值（同一時鐘、同為台北時間）
    now_s = get_current_epoch()

    # 0.1 角色結構檢查 (修正 Claude 400 Error)
    linear_before = TreeMessageManager.get_linear_path(tree_history)
    # 他改了更早的訊息或重新產生時，排程的提示留在原本那一版：在現在這一版再寫一次（ADR-0393）
    unseen = bool(init_prompt) and not any(
        str(node["content"]).endswith(init_prompt)
        and (node.get("timestamp") or 0) >= int(t0 * 1000)  # 昨天同一個排程寫的不算
        for node in linear_before
    )
    if linear_before:
        last_msg = linear_before[-1]
        if unseen or last_msg["role"] == "assistant":
            # 自動補上一條微小的脈衝觸發訊息，維持 User-Assistant 交替
            t_now, _ = format_epoch_to_taipei(now_s)
            wake = ctx.get("heartbeat_wake")
            count = (
                PULSE_NUDGE_COUNT.format(pulse=wake.pulse, total=wake.total)
                if isinstance(wake, HeartbeatWake) and wake.pulse > 0 else ""
            )
            nudge_content = (
                _init_content(init_prompt, None)
                if unseen
                else f"{user_intent.PULSE_NUDGE_PREFIX}{t_now}】{count}"
                "\n\n請繼續執行您的任務或檢查進度。"
            )

            # 重要：更新 tree_history 物件本身
            tree_history = TreeMessageManager.append_node(
                tree_history, "user", nudge_content,
                name=None if unseen else user_intent.SYSTEM_SPEAKER,
            )
            # 同步到 DB 以便前端觀察
            await save_pulse()
            logger.info(
                f"⚡ [Pulse] Injected user nudge to fix role sequence for {identity.agent_id}"
            )

    # 0.2 準備線性歷史作為 Context (現在 tree_history 已經是更新過的了)
    linear = TreeMessageManager.get_linear_path(tree_history)
    # 插話放回那一則 AI 回覆（ADR-0249）；存下的工具步驟寫成詳細紀錄、假標記換掉（ADR-0319）
    messages = [
        OpenAIMessage(role=m["role"], content=m["content"])
        for m in annotate_history(linear, level=RECORD_DETAILED, named_for=identity.agent_id)
        if m.get("role") != "system"
    ]
    # 記憶來源：觸發這次脈衝的 user 節點（已保存；存記憶時讀它算指紋）
    trigger = linear[-1] if linear and linear[-1].get("role") == "user" else {}

    # 0.5 決定大腦（model_name 已在開頭經 _pulse_model_name 決定）
    agent_id = identity.agent_id
    chat_req = OpenAIChatRequest(model=f"toukasoul-{agent_id}", messages=messages, stream=True)
    # 心跳的請求由伺服器自己組，沒有用戶端送來的 system（ADR-0316）
    soul_service.apply_soul_to_request(chat_req, identity, client_system=())
    if soul_service.is_toukasoul(identity):  # 主線的前情（ADR-0305）；心跳不帶家原文
        await inject_mainline(
            chat_req, identity, mode="heartbeat", session_id=final_session_id,
            notes_ctx=ctx, notes_owner=session_data.get("owner_user_id"),
        )
    chat_req.model = model_name
    _soul_text, soul_config = soul_service.get_soul_data(identity)
    if soul_config and "enabled_tools" in soul_config:  # 與 SoulLayer 同：靈魂設定收斂工具
        ctx["desired_tools"] = soul_config["enabled_tools"]

    logger.info(f"💓 [Pulse] Starting pulse for {agent_id} using {model_name} (REQ: {request_id})")

    # 1. 解析本次 pulse 的工具輪上限（ADR-0146：無人 run 一律有限——排程值＞
    #    全域保險絲＞保底 50）並扣一次每日配額（決策 2：配額只計無人 pulse；
    #    工具輪預算的初始化由 handler 統一負責，透過 ctx.pulse_rounds 傳遞——
    #    舊制 heartbeat/handler 雙重初始化時，handler 以全域預設覆寫排程值，
    #    排程的 Slots 旋鈕實質失效）。
    effective_rounds = rhythm_service.get_effective_rounds(
        autonomy_service.config, pulse_slots, headless=True
    )
    autonomy_service.consume_quota(identity, request_id, rounds=effective_rounds)

    # 2. 調度請求
    # 更新 Context 以授權本次心跳的自主行動權
    # 身分、無人在場標記與靈魂旗標由脈衝保證；模式由 ToolLayer 保留設定時決定的值
    # （heartbeat_run，缺值或看不懂一律 Manual）。
    ctx.update(
        {
            "session_id": final_session_id,
            "identity": identity,
            "agent_id": agent_id,
            # 搜尋找到的與讀過的頁裡的連結才抓得到；排程的提示不算人打的字（ADR-0363 PR 5）
            WEB_ACCESS_KEY: web_access_for((agent_id, final_session_id)),
            "is_model_overridden": bool(model_override),
            "enable_autonomy": True,
            "pulse_rounds": pulse_slots,
            "heartbeat_run": True,
            "is_toukasoul": soul_service.is_toukasoul(identity),
            "source_message_id": trigger.get("id"),
            # 每個脈衝自己的編號：工具輪計數照它分開，兩個心跳同時跑不再共用（ADR-0323）
            "request_id": request_id,
            # 失敗句不當成這個靈魂的回覆存：節點只加出錯旗標（ADR-0322 PR 2）
            "caller_sends_failure_text": True,
        }
    )
    await _add_project(chat_req, ctx, session_data, identity)
    # KF-4（ADR-0246 心跳）：dispatch 前組裝工具；仍受地板、HUMAN_ONLY 與無人在場規則約束
    await _HEARTBEAT_TOOL_LAYER.process(chat_req, ctx)
    # continuity v1（心跳模式）：只附在這次送出的請求，不寫回對話樹。不是靈魂的代理人
    # （例如 DebugAgent）拿精簡版：時間、沒人在場、第幾個脈衝與被誰叫醒（ADR-0323）
    if ctx.get("is_toukasoul"):
        await inject_continuity(chat_req, ctx, identity, now_s=now_s)
    else:
        inject_heartbeat_minimal_continuity(chat_req, ctx, now_s=now_s)
    await _HEARTBEAT_DEV_CHANNEL_LAYER.process(chat_req, ctx)
    # 回合卡片（ADR-0341 PR 3）：這個脈衝改了哪些檔，存在它寫的那一則；按停止的脈衝不比對
    turn_files = await turn_files_tracker(ctx, final_session_id, identity)
    reply_id = str(uuid.uuid4())  # 完整紀錄邊跑邊寫，先定好這則的編號（ADR-0382）
    records = start_records(ctx, final_session_id, reply_id)
    await turn_files.start()

    response = await dispatch_request(
        model_name=model_name,
        request=chat_req,
        identity=identity,
        request_id=request_id,
        start_time=t0,
        context=ctx,  # PipelineContext 支援 dict-like 存取
    )

    # 3. 解析串流，整個脈衝存一則（ADR-0323：拿掉舊的「--- … 自主行動」切段與「請繼續」）
    turn_count = 0
    # ADR-0319 PR 2：這個脈衝的工具步驟，存在這個脈衝寫入的助理節點
    tool_steps = ToolStepCollector(records)
    checkpoint = await pulse_checkpoint(final_session_id, trigger.get("id"), reply_id, identity)
    current_turn_text = await _read_pulse(response.body_iterator, ctx, tool_steps, checkpoint)

    await turn_files.finish_into(tool_steps, stopped=stopped_since_start(ctx))
    await close_records(tool_steps)
    # 存的是去掉前後空白的文字：工具的文字位置跟著往前移、收到結尾（chat-readability A2）
    kept_text = current_turn_text.strip()
    reply_fields = _failed_pulse_fields(ctx, tool_steps.node_fields(
        text_shift=utf16_len(current_turn_text) - utf16_len(current_turn_text.lstrip()),
        text_length=utf16_len(kept_text),
    ))
    if ctx.get(CUT_FOR_PERSON) and not kept_text and set(reply_fields) <= {NOTICES_FIELD}:
        reply_fields = {}  # 還沒做出什麼就停下：不留空的一則，之後整個再跑
    if kept_text or reply_fields:
        # 只用了工具、一個字都沒寫的脈衝也寫一則，步驟才留得下來
        turn_count += 1
        tree_history = TreeMessageManager.append_node(
            tree_history, "assistant", kept_text, name=agent_id, reply_id=reply_id
        )
        if reply_fields:
            TreeMessageManager.add_new_fields(
                tree_history, tree_history["currentId"], reply_fields
            )
        await _store_pulse(save_pulse, checkpoint, identity, ctx, kept_text, reply_fields)
    else:
        await checkpoint.discard()

    return turn_count


def _mark_started(session_id: str, identity: AgentIdentity, run: _Run) -> None:
    """P5c：落盤 in-flight 標記——當機/被強制關閉時殘留，供啟動掃描偵測未跑完的背景迴圈；再記開始."""
    autonomy_service.mark_heartbeat_in_flight(
        identity,
        run.key,
        {
            "session_id": session_id,
            "agent": identity.agent_id,
            "total": run.total,
            "done": 0,
            "started_at": run.t0,
        },
    )
    record_heartbeat_started(
        identity, session_id, run.key, pulses_total=run.total, home=run.home
    )
    run.started = True
    notify_heartbeat_start(identity, session_id, pulses_total=run.total, home=run.home)


async def _process_heartbeat_loop(
    final_session_id: str,
    identity: AgentIdentity,
    model_override: str | None,
    ctx: PipelineContext,
    pulse_count: int,
    pulse_slots: int | None,
    t0: float,
    init_prompt: str,
    is_home_mode: bool = False,
    not_disturbed_since: int | None = None,
    claim: Claim | None = None,
    run: _Run | None = None,
) -> None:
    """真正的總控背景任務：管理多個脈衝循環。

    ``not_disturbed_since``：入口檢查時的破壞性操作代數（丙-4）；之後這個靈魂被刪除、重置或
    清除過就不開跑。``claim``：入口佔住的對話，登記好就放掉。``run``：接著跑中途讓人先的那一次。
    """
    agent_id = identity.agent_id
    logger.info(
        f"⚡ [Heartbeat-BG] Master loop started for {agent_id} "
        f"(Pulses: {pulse_count}, Slots/Pulse: {pulse_slots})"
    )
    # 可信活動事件：in-flight 標記寫入後記開始、finally 記結束（被取消時維持 cancelled）
    run = run or _Run(
        heartbeat_run_key(final_session_id, t0), pulse_count, home=is_home_mode, t0=t0,
        prompt=init_prompt, booked=ctx.get(SCHEDULE_RUN),
    )
    end: _LoopEnd = "cancelled"

    # 丙-4（ADR-0287）：這個靈魂正在（或入口檢查之後曾經）刪除、重置、清除就不開跑、什麼都
    # 不寫；看標記和登記之間沒有 await。登記到 finally 剪裁做完才拿掉，刪除據此判斷「還有心跳
    # 在跑」。
    started_at = destructive_ops.start_heartbeat(
        identity, final_session_id, since=not_disturbed_since
    )
    after_turn.release(claim)
    if started_at is None:
        logger.warning(
            "[Heartbeat-BG] %s is being reset, scrubbed or deleted; heartbeat not started.",
            agent_id,
        )
        if run.started or run.booked:
            _finish_run(identity, final_session_id, run, not_disturbed_since or 0, "interrupted")
        return
    # 中斷旗標：每個新背景 run 起點清除殘留（只影響本次 run 期間按下的 stop）。登記成功之後才清
    # （中間沒有 await）：被擋下的不會清掉同一個對話裡另一次心跳收到的停止，登記之後才叫停的也
    # 不會被這裡清掉。
    rhythm_service.clear_interrupt(final_session_id)
    # 整次心跳的停止起點（ADR-0292）：之後同一個對話的請求會清掉旗標，脈衝之間與工具 hook 跑完時
    # 仍認得這次心跳被停止過（ctx 由每個脈衝共用）；入口佔住對話時就記下的照用
    if ctx.get(STOP_BASELINE_KEY) is None:
        ctx.update(stop_baseline(final_session_id))
    run_stop = {
        "session_id": final_session_id, STOP_BASELINE_KEY: ctx.get(STOP_BASELINE_KEY)
    }

    try:
        if not run.started:
            _mark_started(final_session_id, identity, run)
        # 0. Pre-flight: 更新模型健康狀態 (只需做一次)
        try:
            await model_manager.check_models_health()
        except Exception as e:
            logger.warning(f"⚠️ [Heartbeat-BG] Health check failed: {e}")

        while run.done < run.total:
            why = _why_stop(
                final_session_id, identity, run_stop, started_at, run
            ) or await _run_pulse(
                final_session_id, identity, model_override, ctx, pulse_slots, run
            )
            if why is not None:
                end = why
                break
            # 如果不是最後一個 Pulse，休息一下防止 DB 鎖定或 API 過熱
            if run.done < run.total:
                await asyncio.sleep(3)
        else:
            end = "completed"

        logger.info(
            f"✅ [Heartbeat-BG] All pulses completed for {agent_id}. "
            f"Total pulses: {pulse_count}, Total turns: {run.turns}"
        )

    except (ToukaException, SessionPersistenceError) as exc:
        end = "error"
        code = exc.code.name if isinstance(exc, ToukaException) else "SESSION_SAVE_FAILED"
        logger.warning("%s", code)
    except Exception as e:
        end = "error"
        error_msg = sanitize_error_text(f"❌ [Heartbeat-BG] 多脈衝任務執行失敗: {e}")
        logger.exception(error_msg)
        try:
            # 丙-4：重置或刪除中不寫進對話（可能把清掉的對話重新建出來）。
            # 對話裡只留一則空的出錯節點，錯誤原文只進 log（ADR-0322 PR 2）
            # 有一輪正在跑時也不寫：寫了會移走它的基底（ADR-0372）
            quiet = destructive_ops.disturbed(
                identity, started_at
            ) or home_handover.conversation_busy(
                identity, final_session_id, incognito=False, own_heartbeat=False
            )
            if not quiet and not await session_service.append_message_to_session(
                final_session_id,
                "assistant",
                "",
                name="System",
                identity=identity,
                extra_fields={"generationFailed": True},
            ):
                logger.warning("SESSION_SAVE_FAILED")
        except ToukaException as exc:
            logger.warning("%s", exc.code.name)

    finally:
        # 丙-4：正在或開跑之後曾經重置、刪除，結束事件不寫、也不剪裁（剪裁會寫舊對話庫）。
        blocked = destructive_ops.disturbed(identity, started_at)
        try:
            if end == "deferred":  # 還沒結束：標記留著，重開後列在「上次沒做完的事」
                _wait_for_the_rest(
                    final_session_id, identity, model_override, ctx, pulse_slots, run, started_at
                )
            else:
                _finish_run(identity, final_session_id, run, started_at, end)
            # PostHeartbeat hook：僅家對話觸發滑動視窗（子對話排除）
            # hook 失敗不影響 heartbeat 整體結果
            # 對話有一輪正在跑時不剪（禁令 28，ADR-0372）：那一輪結束時自己會剪
            if is_home_mode and end not in ("error", "deferred") and not blocked:
                try:
                    await sliding_window_service.check_and_trim(
                        identity, final_session_id,
                        lambda _stored: closing_saves.is_waiting(final_session_id)
                        or stream_buffer_service.is_busy(final_session_id, incognito=False),
                    )
                except Exception:
                    logger.exception(
                        "[SlidingWindow] PostHeartbeat hook 失敗，略過。 Session: %s",
                        final_session_id,
                    )
        finally:
            # 剪裁做完才拿掉（丙-4）：剪裁期間畫面仍顯示「背景跑中」，刪除也看得到這次心跳在跑。
            # P4：背景活動結束，清除登記（UI 不再顯示「背景跑中」）
            activity_registry.clear(final_session_id)
            destructive_ops.end_heartbeat(identity, final_session_id)
            # 放在最後（ADR-0300）：側欄看到紀錄就會下載這段對話，太早記會下載到剪裁前的內容。
            # 靈魂由這裡傳：第一輪前就停的沒登記過活動，同一對話重疊跑時也可能被另一次清掉。
            if run.started:
                activity_registry.record_finished(final_session_id, "heartbeat", agent_id)
            # 前情維護（交接、子對話回報，ADR-0307）：靈魂至少完成一個脈衝才排；這時登記已拿掉，
            # 只排背景工作、不 await（被取消時也安全）。跑在獨立頻道時順便替它寫回報（ADR-0319）
            if run.done and not blocked and soul_service.is_toukasoul(identity):
                home_handover.schedule(identity, channel=final_session_id)
                recall_service.after_change(final_session_id)
            after_turn.turn_ended(final_session_id)


def _record_refusal(requested: AgentIdentity, reason: HeartbeatSkip) -> None:
    """心跳在入口被擋時記一筆（ADR-0318）；重置、清除或刪除中不記（ADR-0287）。

    出錯只記 log，不改變原本要回的錯誤。
    """
    try:
        identity = identity_service.get_identity(requested.agent_id)
        if destructive_ops.generation(identity) is not None:
            record_heartbeat_skipped(identity, reason, session_id=None)
    except Exception:
        logger.warning(
            "Heartbeat refusal for %s was not recorded.", requested.agent_id, exc_info=True
        )


@router.post("/awaken", status_code=202, response_model=dict)
async def awaken_agent(
    req: HeartbeatAwakenRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
    _svc_token: str = Depends(verify_heartbeat_token),  # noqa: B008
) -> dict | JSONResponse:
    """接收喚醒請求，立即回傳 202 並在背景執行多脈衝任務.

    對話有一輪在跑時回 ``deferred``，那一輪收尾之後才跑（ADR-0393）。Service token 由
    ``verify_heartbeat_token`` 驗；其餘檢查都在 ``_awaken_checked``，延後的開跑時整套重做。
    排程到點的帶著哪個排程的哪一次，同一次只跑一遍、不認得的不跑（ADR-0400）。
    """
    client_host = request.client.host if request.client else "unknown"
    logger.info(
        "💓 [Heartbeat] Received awaken request from %s for Agent: %s (Pulse Count: %s)",
        client_host,
        req.agent_id,
        req.pulse_count,
    )
    logger.info("🛡️ [Heartbeat] Service token validated from %s", client_host)
    context = request.app.state.context
    named = [bool(part) for part in (req.schedule_id, req.due_at, req.when)]
    if not any(named) and not req.init_prompt.startswith(schedule_book.PLACEHOLDER):
        return await _awaken_checked(req, auth_service, context, background_tasks)
    if not all(named):
        raise ToukaException(ErrorCode.HEARTBEAT_SCHEDULE_INVALID)
    booked, told = await _book(req), _NOT_RUN  # 先記下這一次，再照常檢查
    if booked:
        told = await _awaken_booked(booked, req, auth_service, context, background_tasks)
    return JSONResponse(told, 202, {schedule_book.RUN_HEADER: told["status"]})


async def _book(req: HeartbeatAwakenRequest) -> Booked | None:
    """記下排程的這一次；不能跑、已經來過是 ``None``."""
    if not await schedule_book.copied():
        try:
            await HeartbeatScheduleBridge(
                HEARTBEAT_EXTERNAL_URL, HEARTBEAT_TOKEN, lambda _soul: True
            ).known()
        except ToukaException as exc:  # 這一個照叫醒帶的內容記，其他的下次再抄
            logger.warning("The schedules in Heartbeat were not copied yet (%s).", exc.code.name)
    now = schedule_book.content(
        str(req.schedule_id), req.agent_id.agent_id, req.init_prompt,
        _resolve_request_auth_level(req), req.session_mode, req.session_id, str(req.when),
    )
    return await schedule_book.admit(now, req.due_at or 0)


async def _awaken_booked(booked: Booked | None, *asked: Any) -> dict:
    """同 ``_awaken_checked``；是排程的哪一次時，擋下的原因記到那一次."""
    try:
        return await _awaken_checked(*asked, booked=booked)
    except Exception as exc:
        ours = exc if isinstance(exc, ToukaException) else None
        if booked:
            reason = ours and ours.detail.get("reason")
            await schedule_book.note(booked, "refused", reason or "error")
        if booked and ours:
            ours.headers = {schedule_book.RUN_HEADER: "refused"}
        raise


@dataclass(frozen=True)
class _Waited:
    """忙時延後、現在輪到的那一次：原本什麼時候、當時的代數與序號、佔著的對話（ADR-0393）."""

    asked_at: float
    since: int
    mark: int
    claim: Claim


def _check_owner(
    agent: AgentIdentity, auth_service: AuthService, person: str | None = None
) -> tuple[AgentIdentity, int]:
    """這個靈魂現在能不能被叫醒（守衛 B，有 ``person`` 查他）；回正式身分與代數，不行就丟出原因."""
    users = auth_service.get_all_users()

    agent_id = agent.agent_id
    owner = next((u for u in users if agent_id in u.owned_agents), None)
    if owner and person:
        his = [u for u in users if u.id == person]
        owner = next((u for u in his if resource_manager.is_owner(agent, _human_identity(u))), None)
    if not owner:
        logger.warning(f"🚨 [Heartbeat] Agent {agent_id} is orphaned. Denying pulse.")
        raise ToukaException(ErrorCode.HEARTBEAT_ORPHAN_AGENT, reason="not_yours")

    now_sec = int(get_current_epoch())
    owner_refresh_exp = owner.latest_refresh_exp()  # 所有裝置裡最晚的續期卡
    # 停權中的擁有者一律拒絕（停權會撤銷全部；升級前就停權、session 還留著的帳號也擋下）
    expired = not owner_refresh_exp or now_sec >= (owner_refresh_exp + 30)  # P26: 30s grace
    if not owner.is_active or expired:
        why = "is suspended" if not owner.is_active else "refresh token expired"
        logger.warning(f"🚨 [Heartbeat] Owner {owner.id} {why}. Denying pulse for {agent_id}.")
        # 常見的靜默停擺：記下來，下一次心跳看得到（ADR-0318）
        _record_refusal(agent, "owner_login_expired")
        reason = "owner_login_expired" if owner.is_active else "account_disabled"
        raise ToukaException(ErrorCode.HEARTBEAT_ORPHAN_AGENT, reason=reason)

    # 1.5 獲取身分並檢查權限 (Identity & Capability SSOT)
    identity = identity_service.get_identity(agent_id)
    if not permission_service.can_awaken(identity):
        logger.warning(
            f"🚫 [Heartbeat] Agent '{agent_id}' 未獲得心跳喚醒授權 (Capability Denied)。"
        )
        raise ToukaException(ErrorCode.HEARTBEAT_UNAUTHORIZED_AGENT, agent_id=agent_id)
    # 丙-4：正在重置、清除或刪除這個靈魂時不喚醒，也不寫初始提示；讓排程端知道（409）
    since = destructive_ops.generation(identity)
    if since is None:
        logger.warning("💓 [Heartbeat] %s is being reset or deleted; not awakened.", agent_id)
        raise ToukaException(ErrorCode.AGENT_RESET_IN_PROGRESS)
    return identity, since


async def _home_for_waking(identity: AgentIdentity) -> str:
    """這個靈魂現在的家；沒有就建一個."""
    home = await session_service.read_home_snapshot(identity)
    if home:
        return home.session["id"]
    session_id = f"home_{identity.agent_id}_{str(uuid.uuid4())[:8]}"
    snapshot = await session_service.read_execution_snapshot(session_id, identity)
    if snapshot.session is not None:
        raise ToukaException(ErrorCode.SESSION_SCOPE_MISMATCH)
    result = await session_service.conditional_save_session(
        session_id, snapshot.revision,
        SessionChanges(
            title=f"🏠 {identity.agent_id} 的家",
            messages=TreeMessageManager.create_empty_tree(),
            agent_id=identity,
            is_home=True,
            home_for_agent=identity,
            project_id=PLACEHOLDER_PROJECT_ID,
        ),
        identity,
        # 建家和設家走同一套交接紀錄，同一個交易裡確認沒有別的家（ADR-0306）
        after_write=new_home_after_write(identity, session_id),
    )
    if not isinstance(result, SavedResult):
        raise ToukaException(ErrorCode.SESSION_SAVE_FAILED)
    return session_id


async def _session_for_waking(
    req: HeartbeatAwakenRequest, identity: AgentIdentity, *, may_create: bool
) -> str:
    """這次在哪段對話跑：家、心跳頻道或指定的；排程與延後的不把刪掉的對話建回來（ADR-0400）."""
    if _wants_home(req):
        return await _home_for_waking(identity)
    title = f"Pulse: {identity.agent_id}"
    if "session_id" not in req.model_fields_set or req.session_id in {
        "", "pulse_channel_default", channel_session_id("heartbeat", identity.agent_id)
    }:
        return await session_service.open_channel_session("heartbeat", identity, title=title)
    if req.session_id.startswith("touka."):
        raise ToukaException(ErrorCode.SESSION_SCOPE_MISMATCH)
    if may_create:
        changes = SessionChanges(
            title=title,
            messages=TreeMessageManager.create_empty_tree(),
            agent_id=identity,
            project_id=PLACEHOLDER_PROJECT_ID,
        )
        await session_service.open_reused_session(req.session_id, changes, identity)
    elif not (await session_service.read_execution_snapshot(req.session_id, identity)).session:
        raise ToukaException(ErrorCode.SESSION_NOT_FOUND, reason="conversation_gone")
    return req.session_id


def _wants_home(req: HeartbeatAwakenRequest) -> bool:
    return req.session_mode == "home" or (
        "session_id" in req.model_fields_set and req.session_id == "home"
    )


def _waiting_kind(req: HeartbeatAwakenRequest) -> WaitingKind:
    if req.trigger != "schedule":
        return "manual"
    return "once" if req.schedule_mode == "once" else "schedule"


def _wait_for_the_turn(
    req: HeartbeatAwakenRequest,
    auth_service: AuthService,
    app_context: dict[str, Any],
    identity: AgentIdentity,
    session_id: str,
    waited: tuple[float, int, int],
    begun: Claim | None,
    booked: Booked | None,
) -> dict:
    """這段對話有一輪在跑：排到它收尾之後，什麼都不寫（ADR-0372、ADR-0393）.

    ``begun``：上次輪到它時佔住的那一筆；重查途中按過停止就不再排。
    """
    asked_at, since, mark = waited

    def dropped(reason: HeartbeatSkip | None) -> None:
        if booked:
            to = "refused" if reason == "busy" else "stopped"
            spawn_logged(schedule_book.note(booked, to, reason), "schedule_run_dropped")
        if reason is not None:
            record_heartbeat_skipped(identity, reason, session_id=session_id)

    async def start(claim: Claim) -> None:
        tasks = BackgroundTasks()
        try:
            again = _Waited(asked_at, since, mark, claim)
            await _awaken_booked(booked, req, auth_service, app_context, tasks, again)
        except ToukaException as exc:  # 原因已經照入口的樣子記下
            logger.warning(
                "💓 [Heartbeat] The delayed run of %s did not start (%s).",
                identity.agent_id, exc.code.name,
            )
            return
        await tasks()

    item = Waiting(
        identity, session_id, _waiting_kind(req), asked_at, since, start, dropped,
        req.schedule_id or req.init_prompt,
    )
    if booked:
        spawn_logged(schedule_book.note(booked, "waiting", None, session_id), "schedule_run_waits")
    stopped = begun is not None and rhythm_service.stop_count(session_id) > begun.stops
    if stopped:
        dropped("stopped")
    waits = not stopped and after_turn.defer(item)
    logger.info(
        "💓 [Heartbeat] %s: %s has a turn running; %s.", identity.agent_id, session_id,
        "it runs after that turn" if waits else "skipped",
    )
    return {
        "status": "deferred" if waits else "skipped",
        "message": "The conversation has a turn running.",
        "session_id": session_id,
    }


async def _awaken_checked(
    req: HeartbeatAwakenRequest,
    auth_service: AuthService,
    app_context: dict[str, Any],
    background_tasks: BackgroundTasks,
    waited: _Waited | None = None,
    booked: Booked | None = None,
) -> dict:
    """叫醒的全部檢查、寫初始提示、排背景工作；``waited`` 是忙時延後、現在輪到的那一次."""
    person = booked and booked.person_id  # 誰排的：登入與專案都查他；沒有就照舊
    turn_mark = running_commands.mark()  # 讀帳號之前：指令從這裡起算（ADR-0363）
    # 2. 驗證人類授權與 Refresh Token (守衛 B)
    identity, since = _check_owner(req.agent_id, auth_service, person)
    agent_id = identity.agent_id
    if waited is not None and (
        since != waited.since or running_commands.lost_since({soul_scope(identity)}, waited.mark)
    ):
        logger.warning("💓 [Heartbeat] %s was reset or got another owner while waiting.", agent_id)
        if booked:
            await schedule_book.note(booked, "stopped")
        return {"status": "skipped", "message": "The soul changed.", "session_id": None}

    logger.debug("Heartbeat checks passed for %s", req.agent_id)

    is_probe = agent_id == "heartbeat_probe"
    t0 = get_current_epoch()

    # 2. 準備上下文
    ctx = PipelineContext(**app_context.copy())

    # 3. 安全過濾 (SSOT: 指派授權等級)
    # 設定時決定（H1 決策 3）：明確 auth_level 三模式優先；否則 security_level 映射
    # （DA24／U2c-5：僅 "full" 給 YOLO，看不懂的值一律 Manual）。
    auth_level = _resolve_request_auth_level(req)
    ctx.auth_level = auth_level
    ctx.identity = identity
    ctx[TURN_MARK_KEY] = turn_mark
    ctx.t0 = t0
    ctx.agent_id = agent_id
    ctx[SCHEDULE_RUN] = booked
    if person:
        who = next(user for user in auth_service.get_all_users() if user.id == person)
        ctx[RUNS_FOR_KEY] = person
        ctx.session_project_requester = project_requester(_human_identity(who))
    logger.info(f"💓 [Heartbeat] Context Security Level mapped to: {auth_level}")

    # 4. 尋找或建立會話
    may_create = waited is None and booked is None
    final_session_id = await _session_for_waking(req, identity, may_create=may_create)

    # 4.5 舊家不能開新的一輪（家模式讀到家之後才被換走、頻道、指定對話都一樣）；新家這一輪
    #     就是開始用（ADR-0306）
    await _refuse_old_home(final_session_id, identity)

    # 5. 寫入初始提示詞 (立即持久化)
    # DA24: the caller-controlled init_prompt enters the agent's privileged LLM context,
    # so pass it through the H3 content guard first (truncate + injection detection) —
    # the same boundary the memory/dispatch paths use.
    safe_init_prompt, _flagged = sanitize_memory_content(req.init_prompt)
    if _flagged:
        logger.warning("⚠️ [Heartbeat] init_prompt sanitized by ContentGuard for %s.", agent_id)
    # 無人在場的排程 run（U2c-2）：原意＝消毒後的 init_prompt（給審查員的資料）
    ctx["heartbeat_run"] = True
    ctx["heartbeat_wake"] = HeartbeatWake(trigger=req.trigger, schedule_mode=req.schedule_mode)
    ctx["user_intent"] = user_intent.heartbeat_intent(safe_init_prompt)
    # 丙-4：上面找或建對話時有 await，這段期間開始的重置或刪除也擋（寫初始提示之前再看一次）
    if destructive_ops.disturbed(identity, since):
        raise ToukaException(ErrorCode.AGENT_RESET_IN_PROGRESS)
    claim: Claim | None = None
    # 跑得了才寫提示（ADR-0323）：模型、配額、花費先看，跑不了家裡不會疊出沒人回的提示。
    # 探針照舊先寫再回、不檢查（ADR-0250 A3 的大腦檢查原本也排在探針之後）。
    if not is_probe:
        _refuse_unrunnable(identity, req.model_override, since, final_session_id)
        # 從這裡到佔住之間沒有 await：兩個同時到的不會都開跑（ADR-0393）
        # 延後的從輪到它的那一刻算起：重查期間按的停止也認得（換了家的從現在算）
        begun = waited.claim if waited and waited.claim.session_id == final_session_id else None
        if waited is not None:
            after_turn.release(waited.claim)
        if home_handover.conversation_busy(identity, final_session_id, incognito=False):
            first = (waited.asked_at, since, waited.mark) if waited else (t0, since, turn_mark)
            return _wait_for_the_turn(
                req, auth_service, app_context, identity, final_session_id, first, begun, booked
            )
        claim = after_turn.claim(final_session_id)
        ctx[STOP_BASELINE_KEY] = (begun or claim).stops
    saved = False
    try:
        if booked and not await schedule_book.start(booked, final_session_id):
            return _NOT_RUN
        saved = await session_service.append_message_to_session(
            final_session_id, "user", _init_content(safe_init_prompt, waited), identity=identity
        )
    finally:
        if not saved:
            after_turn.release(claim)
    if not saved:
        raise ToukaException(ErrorCode.SESSION_SAVE_FAILED)

    # 6. 如果是探針則直接結束
    if is_probe:
        return {"status": "accepted", "message": "Probe persisted.", "session_id": final_session_id}

    # 7. 啟動多脈衝背景任務（模型、配額、花費已在寫提示之前檢查過，ADR-0323）
    logger.info(
        f"💓 [Heartbeat] Dispatching background loop for {agent_id} "
        f"(Identity Type: {type(identity)})"
    )
    background_tasks.add_task(
        _process_heartbeat_loop,
        final_session_id,
        identity,
        req.model_override,
        ctx,
        req.pulse_count,
        req.pulse_slots,
        t0,
        safe_init_prompt,  # DA24: forward the sanitized prompt, not the raw input
        _wants_home(req),
        not_disturbed_since=since,
        claim=claim,
    )

    return {
        "status": "accepted",
        "message": f"Multi-pulse task ({req.pulse_count}) dispatched to background.",
        "session_id": final_session_id,
    }


def _init_content(prompt: str, waited: _Waited | None) -> str:
    """初始提示：真正開跑的時間、這是排程送出的，延後的多一句原本幾點."""
    time_str, weekday = format_epoch_to_taipei(get_current_epoch())
    # 開頭那行之後寫明這是排程送出的預設提示（ADR-0323）；開頭那行不變（審查員、前端靠它）
    note = user_intent.HEARTBEAT_INIT_NOTE
    if waited is not None:
        planned = format_epoch_to_taipei(waited.asked_at)[0][11:16]
        note += f"（原本是 {planned}，那時這段對話有一輪在跑，延到現在。）"
    return f"{user_intent.HEARTBEAT_INIT_PREFIX}{time_str} ({weekday})】\n{note}\n\n{prompt}"


@router.get("/test")
async def test_heartbeat_connectivity(
    _admin: AgentIdentity = Depends(require_admin_authority),  # noqa: B008
) -> dict:
    """測試心跳端點的對外連通性（只有管理員能呼叫）。"""
    webhook_url = HEARTBEAT_EXTERNAL_URL
    if not webhook_url:
        return {"status": "error", "message": "HEARTBEAT_EXTERNAL_URL not configured."}

    if not HEARTBEAT_TOKEN:
        return {"status": "error", "message": "HEARTBEAT_TOKEN is not configured. Set the env var."}

    # H5 fix: use only the configured token; no insecure hardcoded fallback.
    payload = {
        "token": HEARTBEAT_TOKEN,
        "agent_id": "heartbeat_probe",
        "session_mode": "test",
    }

    try:
        async with httpx.AsyncClient(follow_redirects=False) as client:
            resp = await client.post(webhook_url, json=payload, timeout=5.0)
            return {"status": "ok", "http_code": resp.status_code, "data": resp.json()}
    except Exception as e:
        # 例外原文只寫進 log，不回給呼叫者（ADR-0304，CodeQL #67）
        logger.warning("Heartbeat connectivity test failed: %s", e)
        return {
            "status": "error",
            "message": "Heartbeat endpoint is unreachable; see the server log.",
        }


async def _refuse_old_home(session_id: str, requester: AgentIdentity) -> None:
    """心跳與重跑開新的一輪之前：舊家擋下，還沒開始用的新家記開始用；讀不到紀錄就失敗."""
    try:
        old = await session_service.check_old_home(
            session_id, mark_started=True, requester=requester
        )
    except SessionPersistenceError:
        raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None
    if old:
        raise ToukaException(ErrorCode.SESSION_OLD_HOME_READ_ONLY)


def _pulses_left(run: dict[str, Any]) -> int:
    """上次沒做完的還剩幾個脈衝；舊版的標記沒記做到第幾個，算全部，看不懂就一個."""
    total, done = run.get("total"), run.get("done", 0)
    return total - done if isinstance(total, int) and isinstance(done, int) else 1


@router.post("/retrigger", status_code=202)
async def retrigger_heartbeat(
    req: HeartbeatRetriggerRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    identity: AgentIdentity = Depends(get_verified_identity),  # noqa: B008
) -> dict:
    """UI 一鍵重新觸發：對既有（上次中斷的）會話派發延續性背景脈衝 (P5c bonus)。

    與 /awaken 不同：以「人類擁有者」身分驗證（非 service token），強制 Auto、
    不新建會話／不重寫 init prompt——延續既有會話歷史（_execute_single_pulse 會在
    上一則為 assistant 時自動補 user nudge 以續跑）。供系統面板「上次沒做完的事」裡
    心跳那幾筆的重新觸發按鈕使用（網頁那一輪改在對話裡按「繼續」，ADR-0367）。
    """
    turn_mark = getattr(request.state, TURN_MARK_KEY, None)  # 驗登入卡之前記下的
    if not identity:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    agent_id = req.agent_id.agent_id

    # 擁有權守衛：呼叫者須擁有該 agent（重用 resource_manager.is_owner SSOT）。重跑一律以 Auto
    # 執行，所以再過 session 寫入同一個模式授權：只有 admin 或人類擁有者，Debugger 的 is_owner
    # 旁路與代理身分都不算（R-2c ③ #2，只在這條路徑收緊）。
    may_run_auto = authorize_auth_mode(
        "Auto",
        is_admin=identity.is_admin_authority(),
        owns_agent=agent_id in identity.owned_agents,
    )
    if not resource_manager.is_owner(req.agent_id, identity) or may_run_auto != "Auto":
        logger.warning("🚫 [Retrigger] %s 無權重新觸發 %s。", identity.agent_id, agent_id)
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)

    # 能力守衛：與 /awaken 一致，未獲心跳喚醒授權者不可重跑
    target_identity = identity_service.get_identity(agent_id)
    if not permission_service.can_awaken(target_identity):
        raise ToukaException(ErrorCode.HEARTBEAT_UNAUTHORIZED_AGENT, agent_id=agent_id)

    # 會話須存在（重新觸發的是「既有」中斷會話，非新建）
    snapshot = await session_service.read_execution_snapshot(req.session_id, target_identity)
    session_data = snapshot.session
    if not session_data:
        raise ToukaException(ErrorCode.SESSION_NOT_FOUND)
    # 對話必須屬於這個靈魂、呼叫者也要能存取它：否則知道別人 session id 就能讓自己的靈魂在
    # 那個對話跑（讀到別人的對話、拿別人最後一則訊息當原意、存檔時把對話改掛到自己的靈魂）。
    session_agent_id = session_data.get("agent_id")
    if not _can_access_session(
        identity, session_agent_id, session_data.get("owner_user_id")
    ):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    # 對話綁的專案是別人的：派了也做不成，還會把那一筆「上次沒做完」用掉（ADR-0377）
    requester = project_requester(identity)
    bound = {"session_project_requester": requester, "project_id": session_data.get("project_id")}
    if await owner_refusal(bound, None):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    await _refuse_old_home(req.session_id, identity)  # 舊家不重跑；新家記開始用（ADR-0306）
    # 丙-4：正在重置、清除或刪除這個靈魂時不重跑，「上次未完成」照留。放在最後一個 await 之後，
    # 從這裡到派發之間沒有 await。
    since = destructive_ops.generation(target_identity)
    if since is None:
        raise ToukaException(ErrorCode.AGENT_RESET_IN_PROGRESS)
    if home_handover.conversation_busy(target_identity, req.session_id, incognito=False):
        # 人就在畫面前：照實說，那一筆留著，等一下再按
        raise ToukaException(ErrorCode.SESSION_TURN_RUNNING)

    t0 = get_current_epoch()
    ctx_dict = request.app.state.context.copy()
    ctx = PipelineContext(**ctx_dict)
    ctx.auth_level = mode_for_level("safe")  # UI 重跑＝safe（Auto），不升級自主權
    ctx.identity = target_identity
    ctx[TURN_MARK_KEY] = turn_mark
    ctx[RUNS_FOR_KEY] = getattr(request.state, "human_principal_id", None)  # 代打時也是真正的人
    ctx.session_project_requester = requester  # 跑到一半才綁上的專案也照同一個人核對
    ctx["heartbeat_run"] = True  # 背景脈衝無人在場；原意＝最後一則人類節點（U2c-2）
    ctx[RERUN_SESSION] = req.session_id
    linear = TreeMessageManager.get_linear_path(session_data.get("messages") or {})
    ctx["user_intent"] = user_intent.retrigger_intent(linear)
    interrupted: dict[str, Any] = next(
        (r for r in autonomy_service.get_interrupted_runs()
         if r.get("session_id") == req.session_id),
        {},
    )
    started = interrupted.get("started_at")
    ctx["heartbeat_wake"] = HeartbeatWake(
        trigger=RETRIGGER, rerun_started_at=started if isinstance(started, int | float) else None
    )
    ctx.t0 = t0
    ctx.agent_id = agent_id

    wanted = _pulses_left(interrupted) if req.pulse_count is None else req.pulse_count
    pulse_count = max(1, min(wanted, 5))  # 夾在 1..5 防濫用
    is_home_mode = bool(session_data.get("is_home"))

    logger.info(
        "🔁 [Retrigger] %s 重新觸發 %s 背景脈衝（session=%s, pulses=%d）。",
        identity.agent_id,
        agent_id,
        req.session_id,
        pulse_count,
    )
    ctx.update(stop_baseline(req.session_id))
    background_tasks.add_task(
        _process_heartbeat_loop,
        req.session_id,
        target_identity,
        None,  # model_override：沿用持久化大腦
        ctx,
        pulse_count,
        None,  # pulse_slots：使用全域預算
        t0,
        "",  # init_prompt：重跑不寫新的提示，說明在每個脈衝的 <continuity>（ADR-0322 PR 3）
        is_home_mode,
        not_disturbed_since=since,
        claim=after_turn.claim(req.session_id),  # 看過不忙之後沒有 await
    )
    return {
        "status": "accepted",
        "message": f"已重新觸發 {agent_id} 的背景脈衝（{pulse_count}）。",
        "session_id": req.session_id,
    }


# 舊版白名單管理端點已移除，現在請直接修改 config/identity_map.json 的 capabilities。
