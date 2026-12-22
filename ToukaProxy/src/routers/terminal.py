"""Terminal Router — bash 執行審核與 SSE 串流。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, Request  # noqa: TC002
from fastapi.responses import StreamingResponse

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity  # noqa: TC001
from src.models.terminal import TerminalApprovalRequest  # noqa: TC001
from src.services.authorization_gateway import require_admin_human
from src.services.stream_buffer_service import stream_buffer_service
from src.utils.csrf_guard import require_trusted_origin
from src.utils.time_utils import get_current_taipei_iso

if TYPE_CHECKING:
    from asyncio import Queue
    from collections.abc import AsyncGenerator, Awaitable, Callable

router = APIRouter(prefix="/terminal", tags=["terminal"])
logger = logging.getLogger(__name__)

# ── 全局狀態 ──────────────────────────────────────────────────────────────────

# 待審核的危險指令 {id: asyncio.Event}
pending_approvals: dict[str, asyncio.Event] = {}
# 審核結果 {id: "approved" | "rejected"}
approval_results: dict[str, str] = {}
# 審核附帶數據 {id: payload_dict}
approval_payloads: dict[str, Any] = {}
# 申請來自哪段對話 {id: session_id}：按核准、拒絕算那一輪的操作（ADR-0366）
approval_sessions: dict[str, str] = {}
# SSE 訂閱者佇列列表
sse_subscribers: list[Queue] = []
# 執行歷史（最近 200 筆）
terminal_history: list[dict[str, Any]] = []

MAX_HISTORY = 200
APPROVAL_TIMEOUT = 60  # 每次等待秒數
APPROVAL_RETRIES = 3  # 最多等待次數
STOP_CHECK_SECONDS = 0.5  # 等人核准時多久看一次使用者有沒有按停止
# M2 fix: cap the number of concurrent pending approvals to prevent memory exhaustion
MAX_PENDING_APPROVALS: int = 50
# N5 fix: asyncio.Lock to prevent TOCTOU race between approve/reject/request_approval
# Python's GIL makes simple dict reads/writes atomic, but check-then-set patterns
# (e.g., `if exec_id not in pending_approvals: ... pending_approvals[exec_id] = ...`)
# can interleave across await points and cause exec_id confusion.
_approval_lock: asyncio.Lock = asyncio.Lock()


def _push_event(event: dict[str, Any]) -> None:
    """廣播事件給所有 SSE 訂閱者，並記錄歷史。"""
    terminal_history.append(event)
    if len(terminal_history) > MAX_HISTORY:
        terminal_history.pop(0)
    for q in sse_subscribers:
        with contextlib.suppress(asyncio.QueueFull):
            q.put_nowait(event)


async def _answered(event: asyncio.Event, stopped: Callable[[], bool] | None) -> bool:
    """等人回答：答了回 True、這一輪被停止回 False；等滿 ``APPROVAL_TIMEOUT`` 丟 TimeoutError。"""
    if stopped is None:
        await asyncio.wait_for(asyncio.shield(event.wait()), timeout=APPROVAL_TIMEOUT)
        return True
    async with asyncio.timeout(APPROVAL_TIMEOUT):
        while not event.is_set():
            if stopped():
                return False
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(event.wait(), timeout=STOP_CHECK_SECONDS)
    return True


def _withdraw(exec_id: str, identity: AgentIdentity, command: str) -> None:
    """沒人回答就收掉申請（等滿次數、這一輪被停止），並告訴訂閱者。"""
    pending_approvals.pop(exec_id, None)
    approval_results.pop(exec_id, None)
    approval_payloads.pop(exec_id, None)
    approval_sessions.pop(exec_id, None)
    _push_event(
        {
            "type": "bash_approval_timeout",
            "id": exec_id,
            "agent_id": identity.agent_id,
            "command": command,
            "timestamp": get_current_taipei_iso(),
        }
    )


def _note_owner_action(exec_id: str, identity: AgentIdentity) -> None:
    """申請有帶對話時，那一輪的請求者按核准或拒絕算一次操作（別人按的不算，ADR-0366）。"""
    session_id = approval_sessions.get(exec_id)
    if session_id:
        stream_buffer_service.note_owner_action(
            session_id, stream_buffer_service.active_stream_id(session_id), identity
        )


async def request_approval(
    exec_id: str,
    identity: AgentIdentity,
    command: str,
    type: str = "bash_approval_request",
    extra_data: dict[str, Any] | None = None,
    emit: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    stopped: Callable[[], bool] | None = None,
    session_id: str | None = None,
) -> tuple[bool, dict[str, Any]]:
    """廣播審核請求，等待使用者批准或拒絕。

    M2 fix: rejects immediately when pending_approvals is at MAX_PENDING_APPROVALS
    to prevent unbounded memory growth via approval-request flooding.

    H2（hitl-unification）：可選 ``emit``＝當前聊天 SSE 佇列的 emitter（工具的
    ``_emit_event`` kwarg）——審批請求**同時**推進對話串流，ToukaChat 的審批卡
    因此收得到（其從未訂閱 /terminal/stream）。無任何通道（無訂閱者且無 emit）
    時**快速拒絕**，不再空等 3×60s 逾時（headless fail-closed）。

    ``stopped`` 說這一輪被停止了就收掉申請、回 False：之後才按核准的人拿到「申請已過期」
    （``TERMINAL_APPROVAL_NOT_FOUND``），不會以為成功了（ADR-0318 2026-12-16 修訂）。
    ``session_id`` 是申請來自的對話：那一輪的請求者按核准或拒絕算一次操作（ADR-0366）。

    回傳 (是否核准, 附帶數據)。
    """
    if not sse_subscribers and emit is None:
        logger.warning(
            "🚫 [Terminal] No approval channel (no ToukaUI subscriber, no chat emitter) "
            "for %s — fast-rejecting (fail-closed).", exec_id,
        )
        return False, {}

    # N5 fix: guard queue check-and-insert under the lock to prevent TOCTOU
    async with _approval_lock:
        if len(pending_approvals) >= MAX_PENDING_APPROVALS:
            logger.warning(
                "🚫 [Terminal] Approval queue full (%d/%d). Rejecting exec_id=%s.",
                len(pending_approvals), MAX_PENDING_APPROVALS, exec_id,
            )
            return False, {}

        event = asyncio.Event()
        pending_approvals[exec_id] = event
        if session_id:
            approval_sessions[exec_id] = session_id

    for attempt in range(1, APPROVAL_RETRIES + 1):
        payload = {
            "type": type,
            "id": exec_id,
            "agent_id": identity.agent_id,
            "command": command,
            "attempt": attempt,
            "max_attempts": APPROVAL_RETRIES,
            "timeout": APPROVAL_TIMEOUT,
            "timestamp": get_current_taipei_iso(),
        }
        if extra_data:
            payload.update(extra_data)

        _push_event(payload)
        if emit is not None:
            try:
                await emit(payload)
            except Exception:
                logger.warning("[Terminal] chat-stream emit failed for %s", exec_id)

        try:
            answered = await _answered(event, stopped)
        except TimeoutError:
            if attempt < APPROVAL_RETRIES:
                logger.warning(
                    "[Terminal] Approval timeout (attempt %s/%s) for %s",
                    attempt,
                    APPROVAL_RETRIES,
                    exec_id,
                )
                continue
            logger.warning(
                "[Terminal] All approval attempts exhausted for %s, auto-rejecting.", exec_id
            )
            _withdraw(exec_id, identity, command)
            return False, {}
        except asyncio.CancelledError:  # 指令先被停掉了：卡片不能還在等人按
            _withdraw(exec_id, identity, command)
            raise
        else:
            if not answered:
                _withdraw(exec_id, identity, command)
                return False, {}
            # 事件被設定，檢查結果
            result = approval_results.pop(exec_id, "rejected")
            payload = approval_payloads.pop(exec_id, {})
            pending_approvals.pop(exec_id, None)
            approval_sessions.pop(exec_id, None)
            return result == "approved", payload
    return False, {}


def push_bash_start(
    exec_id: str, identity: AgentIdentity, command: str, is_dangerous: bool
) -> None:
    """推送 Bash 執行開始事件。"""
    _push_event(
        {
            "type": "bash_start",
            "id": exec_id,
            "agent_id": identity.agent_id,
            "command": command,
            "is_dangerous": is_dangerous,
            "timestamp": get_current_taipei_iso(),
        }
    )


def push_bash_result(
    exec_id: str,
    identity: AgentIdentity,
    command: str,
    exit_code: int,
    output: str,
    duration_ms: int,
) -> None:
    """推送 Bash 執行結果事件。"""
    _push_event(
        {
            "type": "bash_result",
            "id": exec_id,
            "agent_id": identity.agent_id,
            "command": command,
            "exit_code": exit_code,
            "output": output,
            "duration_ms": duration_ms,
            "timestamp": get_current_taipei_iso(),
        }
    )


# ── API Endpoints ─────────────────────────────────────────────────────────────


@router.get("/stream")
async def terminal_stream(
    identity: AgentIdentity = Depends(require_admin_human),  # noqa: ARG001, B008
) -> StreamingResponse:
    """SSE 串流：推送所有代理人的 bash 事件，只給人類管理員本人（外部審查第 12 項）。"""
    queue: Queue = asyncio.Queue(maxsize=100)
    sse_subscribers.append(queue)

    async def event_generator() -> AsyncGenerator[str]:
        # 先推送最近歷史（最多 50 筆）
        for event in terminal_history[-50:]:
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=30)
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                except TimeoutError:
                    # 心跳
                    yield ": heartbeat\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            sse_subscribers.remove(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/approve/{exec_id}")
async def approve_command(
    exec_id: str,
    http_request: Request,
    identity: AgentIdentity = Depends(require_admin_human),  # noqa: B008
    request: TerminalApprovalRequest | None = None,
) -> dict[str, Any]:
    """批准審核請求，可附帶 Payload (如環境變數)。

    C8 fix（2026-11-24 收緊）: only a human admin, not an impersonated soul or agent token.
    M1 fix（2026-11-24 收緊）: the Origin header is required and must be trusted.
    """
    require_trusted_origin(http_request)

    # N5 fix: serialize state mutation under the lock
    async with _approval_lock:
        if exec_id not in pending_approvals:
            raise ToukaException(ErrorCode.TERMINAL_APPROVAL_NOT_FOUND)

        approval_results[exec_id] = "approved"
        has_payload = False
        if request and request.payload:
            approval_payloads[exec_id] = request.payload
            has_payload = True

        pending_approvals[exec_id].set()
        _note_owner_action(exec_id, identity)
    # 只記誰核准哪一筆；payload 可能帶金鑰，不寫進 log（禁令 23）。
    logger.info("✅ [Terminal] %s approved %s", identity.agent_id, exec_id)
    return {"status": "approved", "id": exec_id, "has_payload": has_payload}


@router.post("/reject/{exec_id}")
async def reject_command(
    exec_id: str,
    http_request: Request,
    identity: AgentIdentity = Depends(require_admin_human),  # noqa: B008
) -> dict[str, Any]:
    """拒絕危險指令執行。

    C8 fix（2026-11-24 收緊）: only a human admin, not an impersonated soul or agent token.
    M1 fix（2026-11-24 收緊）: the Origin header is required and must be trusted.
    N5 fix: serialized under _approval_lock.
    """
    require_trusted_origin(http_request)

    async with _approval_lock:
        if exec_id not in pending_approvals:
            raise ToukaException(ErrorCode.TERMINAL_APPROVAL_NOT_FOUND)
        approval_results[exec_id] = "rejected"
        pending_approvals[exec_id].set()
        _note_owner_action(exec_id, identity)
    logger.info("🚫 [Terminal] %s rejected %s", identity.agent_id, exec_id)
    return {"status": "rejected", "id": exec_id}


@router.get("/history")
async def get_history(
    limit: int = 100,
    _identity: AgentIdentity = Depends(require_admin_human),  # noqa: B008
) -> dict[str, Any]:
    """取得最近執行歷史：所有代理人的指令與輸出，只給人類管理員本人."""
    return {"history": terminal_history[-limit:]}