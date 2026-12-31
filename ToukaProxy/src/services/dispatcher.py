"""請求分發器 (Dispatcher) 模組.

作為系統請求的頂層路由中樞 (SOLID - SRP)，負責將進入的請求分發至
單模型執行器或群聊執行器，並統一處理「串流 (Streaming)」與「非串流 (Buffered)」的響應格式轉譯.
"""

import asyncio
import contextlib
import copy
import json
import logging
import uuid
from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass
from typing import Any

from fastapi.responses import JSONResponse, StreamingResponse

from src.adapters.schemas import OpenAIChatRequest
from src.core.exceptions import ErrorCode, ToukaException
from src.middleware.layers.environment_notice import NOTICE_KEY
from src.models.identity import AgentIdentity
from src.models.session_persistence import (
    FailedResult,
    PersistedStreamAdmission,
    SavedResult,
    SaveResult,
    SessionChanges,
    SkippedResult,
    UiGenerationStopped,
    UiPersistence,
    UnknownResult,
)
from src.services import home_handover, recall_service
from src.services.after_turn import after_turn
from src.services.agent_service import agent_service
from src.services.authorization_gateway import can_access_session
from src.services.chat_trim_wait import ClosingSave, closing_saves
from src.services.destructive_ops import running_heartbeats
from src.services.dispatchers import dispatch_group_stream, get_stream_generator
from src.services.git_turn_changes import NO_TURN_FILES, TurnFilesTracker, turn_files_tracker
from src.services.hooks import events as hook_events
from src.services.hooks.lifecycle import notify_stop_failure
from src.services.hooks.stopping import stopped_since_start
from src.services.identity_service import identity_service
from src.services.interjection_queue import (
    InterjectionQueue,
    interjection_queue,
    interjections_to_keep,
)
from src.services.running_commands import TURN_MARK_KEY, running_commands, turn_scopes
from src.services.sliding_window_service import sliding_window_service
from src.services.stream_buffer_service import StreamOwnershipError, stream_buffer_service
from src.services.turn_checkpoints import (
    NO_CHECKPOINT,
    TurnCheckpoint,
    forget_interrupted_turn,
    turn_checkpoint,
)
from src.services.turn_records import (
    AWAITED_GENERATION_KEY,
    TURN_RECORDS_KEY,
    TurnRecorder,
    close_records,
    seal_records,
    start_records,
)
from src.utils.async_db import (
    SessionPersistenceError,
    SessionSnapshot,
    session_generation,
    session_service,
)
from src.utils.away_permit import away_turn
from src.utils.brain_persistence import record_working_brain
from src.utils.history_manager import TreeMessageManager
from src.utils.interrupted_turn import (
    CONTINUE_TURN_KEY,
    ENDED_BY_FIELD,
    GENERATION_FAILED_FIELD,
    continue_turn_intent,
    interrupted_node_fields,
)
from src.utils.mcp_request_identity import is_group_model
from src.utils.owner_message import SENT_STATE_KEY
from src.utils.presence import TURN_PRESENCE, TURN_STREAM_ID
from src.utils.session_scope import is_ui_turn_base, made_here
from src.utils.sse import sse_line
from src.utils.task_utils import spawn_logged
from src.utils.text_position import utf16_len
from src.utils.time_utils import get_current_epoch
from src.utils.tool_step_collector import ToolStepCollector
from src.utils.turn_notices import TURN_NOTICE_EVENT

logger = logging.getLogger(__name__)

CLOSE_GENERATOR_SECONDS = 10  # 存檔前最多等生成關掉多久

@dataclass(frozen=True)
class _UiTurn:
    """一輪網頁串流不變的部分（``_pump_ui_stream`` 與它的收尾共用）."""

    session_id: str
    stream_id: str
    model_name: str
    requester: AgentIdentity
    admission: UiPersistence
    execution: AgentIdentity | None
    checkpoint: TurnCheckpoint


def _unknown_ui_save() -> UnknownResult:
    return UnknownResult(
        status="unknown", error_code=ToukaException(ErrorCode.SESSION_SAVE_FAILED).error_id
    )


def _reject_ui_save() -> FailedResult:
    return FailedResult(
        status="failed", error_code=ToukaException(ErrorCode.SESSION_SAVE_FAILED).error_id
    )


def _mark_continue_turn(context: dict[str, Any], snapshot: SessionSnapshot) -> None:
    """按「繼續」開始的一輪（ADR-0367）：標旗標，審查員的原意換成存檔裡最後一則人話.

    在 pipeline 之後、producer 開始之前：MonitorLayer 依請求本文算的原意在這裡被蓋掉。
    """
    if snapshot.continued:
        context[CONTINUE_TURN_KEY] = True
        context["user_intent"] = continue_turn_intent(snapshot.session or {"messages": {}})


def _refuse_if_stopped(context: dict[str, Any]) -> None:
    """還沒開始串流時按了停止就不往下做（ADR-0292）：換綁對話之前、開始串流之前各看一次。

    只看這次執行自己的記號；對話旗標還在時交給 ReAct 迴圈在第一輪前結束。
    """
    if stopped_since_start(context):
        raise ToukaException(ErrorCode.PROMPT_STOPPED)
    _refuse_if_lost_access(context)


def _refuse_if_lost_access(context: dict[str, Any]) -> None:
    """驗過登入卡之後、開始串流之前失去存取的不開始；建串流之前最後看一次，中間不能有 await."""
    if running_commands.lost_since(turn_scopes(context), context.get(TURN_MARK_KEY)):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)


def _failed_generation(admission: UiPersistence) -> SkippedResult | None:
    """模型失敗、後端想存失敗那則但版本已經對不上：持久對話回略過，由畫面以原版本存一次.

    ADR-0231 決定 6（ADR-0364 修訂）。無痕交給終態的預設。
    """
    if admission.mode == "persistent":
        return SkippedResult(status="skipped", reason="generation_failed")
    return None


def _valid_ui_base(snapshot: SessionSnapshot, admission: PersistedStreamAdmission) -> bool:
    if snapshot.session is None or snapshot.revision != admission.revision:
        return False
    return is_ui_turn_base(
        snapshot.session, admission.user_parent_id, admission.assistant_node_id
    )


async def _persist_ui_assistant_turn(
    session_id: str,
    content: str,
    model_name: str,
    requester: AgentIdentity,
    snapshot: SessionSnapshot,
    admission: PersistedStreamAdmission,
    *,
    stream_id: str,
    interjections: InterjectionQueue,
    execution: AgentIdentity | None = None,
    node_fields: dict[str, Any] | None = None,
    follower: str | None = None,
) -> SaveResult:
    tree = TreeMessageManager.append_node(
        copy.deepcopy(snapshot.session["messages"]),
        "assistant",
        content,
        name=model_name,
        parent_id=admission.user_parent_id,
        node_id=admission.assistant_node_id,
    )
    if follower:  # 後面已經有訊息：插在中間，人看著的位置不動
        TreeMessageManager.move_before(tree, admission.assistant_node_id, follower)
        tree["currentId"] = snapshot.session["messages"]["currentId"]
    # ADR-0249：這個串流的插話存進同一個助理節點（不算回合），沒送達的標明；沒有就不加欄位。
    # 串流結束才清空佇列（StreamBufferService._complete），這裡在 finish 之前讀。
    if kept := interjections_to_keep(interjections.list_items(session_id, stream_id)):
        tree["messages"][admission.assistant_node_id]["interjections"] = kept
    # ADR-0319 PR 2：這一輪的工具步驟（分頁關掉時也留得下來）；之後的富版存檔照舊整個覆蓋
    if node_fields:
        TreeMessageManager.add_new_fields(tree, admission.assistant_node_id, node_fields)
    changes = SessionChanges(messages=tree, updatedAt=int(get_current_epoch() * 1000))
    if execution:
        session_service.require_scope(snapshot.session, execution)
        changes = changes.model_copy(update={"agent_id": execution})
    result = await session_service.conditional_save_session(
        session_id,
        admission.revision,
        changes,
        requester,
        representation="text",
    )
    # bool False 及其他未驗證回覆不能表示已保存。
    return (
        result
        if isinstance(result, (SavedResult, FailedResult, UnknownResult))
        else _unknown_ui_save()
    )


async def _save_turn(
    turn: _UiTurn, snapshot: SessionSnapshot, content: str, node_fields: dict[str, Any]
) -> SaveResult:
    """存這一輪；進行中對話在別處改過（標題、模式）時接在最新的存檔上再存一次（ADR-0372）.

    擁有者、靈魂、範圍都沒變，目前位置還是那則、或那則後面只是多了別處寫進來的訊息（SNS 在家
    模式）才再存，只再試一次。存進去了仍回原本的「被拒」：開著的分頁拿到 saved 會用整份對話蓋
    回去，別處剛切的 Manual 又變回原本的模式；它看到被拒會自己換上存檔。
    """
    async def save(base: SessionSnapshot, follower: str | None = None) -> SaveResult:
        return await _persist_ui_assistant_turn(
            turn.session_id, content, turn.model_name, turn.requester, base,
            turn.admission.model_copy(update={"revision": base.revision}),
            stream_id=turn.stream_id, interjections=interjection_queue,
            execution=turn.execution, node_fields=node_fields, follower=follower,
        )

    result = await save(snapshot)
    if result == _reject_ui_save():
        try:
            latest = await session_service.read_persistence_snapshot(
                turn.session_id, turn.requester
            )
            if _same_scope(snapshot, latest):
                follower = _late_follower(turn, snapshot, latest)
                if follower or is_ui_turn_base(latest.session, turn.admission.user_parent_id,
                                               turn.admission.assistant_node_id):
                    await save(latest, follower)
        except Exception:
            logger.exception("The turn could not be saved onto the changed conversation")
    return result


def _same_scope(before: SessionSnapshot, latest: SessionSnapshot) -> bool:
    if latest.session is None or made_here(latest.session) != made_here(before.session):
        return False
    return all(latest.session[key] == before.session[key] for key in ("owner_user_id", "agent_id"))


def _late_follower(
    turn: _UiTurn, before: SessionSnapshot, latest: SessionSnapshot
) -> str | None:
    """這一輪進行中才接在那則問題後面的訊息；沒有、或不該插在它前面回 None.

    開始時就在的是舊的回覆（重新產生後人又切回去）。已經有下一個請求時不插：版本一動，那個請求
    就會因為對不上而開不了頭。
    """
    stored, old = latest.session["messages"], before.session["messages"]["messages"]
    if turn.admission.assistant_node_id in stored["messages"] or (
        not stream_buffer_service.is_latest_request(turn.session_id, turn.stream_id)
    ):
        return None
    asked = turn.admission.user_parent_id
    return next((node["id"] for node in TreeMessageManager.get_linear_path(stored)
                 if node.get("parentId") == asked and node["id"] not in old), None)


async def _pump_ui_stream(
    gen: AsyncGenerator[str],
    session_id: str,
    stream_id: str,
    model_name: str,
    requester: AgentIdentity,
    admission: UiPersistence,
    execution: AgentIdentity | None = None,
    turn_files: TurnFilesTracker = NO_TURN_FILES,
    checkpoint: TurnCheckpoint = NO_CHECKPOINT,
    records: TurnRecorder | None = None,
    first_notices: Sequence[dict[str, Any]] = (),
) -> None:
    """明示 UI 契約：固定基底、獨立生成/保存終態.

    生成失敗由後端存失敗那則（ADR-0364 修訂 ADR-0231 決定 2、6）；``checkpoint``：這一輪的
    存檔點，工具邊界與每 30 秒寫一次，關機被取消時留著、重開時合併。系統結束（滿 12 小時、緩衝滿、
    本人失去存取，ADR-0372）先關掉生成，再和失敗走同一個收尾：存好才送終態。
    ``turn_files``：回合卡片（ADR-0341 PR 3），生成前拍快照；正常結束與出錯時送卡片，按停止不送。
    ``first_notices``：這一輪想起了什麼、告訴了它哪些設定改過（``_first_notices``），第一個字之前送。
    """
    turn = _UiTurn(session_id, stream_id, model_name, requester, admission, execution, checkpoint)
    snapshot: SessionSnapshot | None = None
    full_content = ""
    tool_steps = ToolStepCollector(records)
    # 基底與 scope 都驗過才開始生成；之後的失敗後端存失敗那則，之前的照舊回不確定
    generating = settling = False
    generation = "completed"
    try:
        try:
            if admission.mode == "persistent":
                snapshot = await session_service.read_persistence_snapshot(session_id, requester)
                if not _valid_ui_base(snapshot, admission):
                    await checkpoint.discard()
                    await stream_buffer_service.finish(
                        session_id, "error", stream_id=stream_id, persistence=_reject_ui_save()
                    )
                    return
                if execution:
                    session_service.require_scope(snapshot.session, execution)
            generating = True
            await checkpoint.begin()
            await turn_files.start()
            await _send_first_notices(session_id, stream_id, tool_steps, first_notices)
            async for chunk in gen:
                going = await stream_buffer_service.append(session_id, chunk, stream_id=stream_id)
                if not going and stream_buffer_service.system_end(session_id, stream_id) is None:
                    await checkpoint.end_abruptly(checkpoint.ending(), full_content, tool_steps)
                    return
                full_content += _extract_delta_text(chunk)
                tool_steps.feed_sse(chunk)
                if not going:  # 碰到上限的那一格已經收下，存檔也要有它
                    break
                await checkpoint.progress(full_content, tool_steps)
        except UiGenerationStopped as stopped:
            generation = stopped.generation
        except Exception:
            generation = "error"
        end = stream_buffer_service.system_end(session_id, stream_id)
        if end is not None:
            tool_steps.feed(end)
            generation = "error"
        settling = True
        stream_buffer_service.begin_settling(session_id, stream_id)
        await _close_generator(gen)
        if generation == "completed":
            await _finish_completed_turn(turn, snapshot, full_content, tool_steps, turn_files)
        else:
            await _settle_failed(turn, snapshot, full_content, tool_steps, turn_files,
                                 generation=generation, generating=generating)
    except asyncio.CancelledError:
        end = None if settling else stream_buffer_service.system_end(session_id, stream_id)
        if end is not None:
            try:
                await _close_generator(gen)
            finally:  # 等關閉時又被取消（新的一輪、關機）也要收尾
                tool_steps.feed(end)
                spawn_logged(  # 這個 task 已經被取消，存檔在背景做；終態由它送
                    _settle_failed(turn, snapshot, full_content, tool_steps, turn_files,
                                   generation="error", generating=generating),
                    f"turn-checkpoint:{session_id}",
                )
            raise
        ending = checkpoint.ending()  # 在自己收尾之前讀：之後狀態都是 cancelled
        await stream_buffer_service.finish(session_id, "cancelled", stream_id=stream_id)
        await checkpoint.end_abruptly(ending, full_content, tool_steps)
        raise
    finally:
        seal_records(tool_steps)
        await _close_generator(gen)


def _first_notices(context: dict[str, Any]) -> list[dict[str, Any]]:
    """第一個字之前送的小提示：系統當時想起（ADR-0385）、系統當時告知（ADR-0397）."""
    return [one for key in ("recalled_notice", NOTICE_KEY) if (one := context.get(key))]


async def _send_first_notices(
    session_id: str,
    stream_id: str | None,
    tool_steps: ToolStepCollector,
    events: Sequence[dict[str, Any]],
) -> None:
    """送給畫面，也記進這一輪要存的欄位；送不出去只記 log."""
    for event in events:
        try:
            tool_steps.feed(event)
            await stream_buffer_service.append(session_id, sse_line(event), stream_id=stream_id)
        except Exception:
            logger.exception("A first notice could not be sent; the turn goes on without it.")


async def _close_generator(gen: AsyncGenerator[str]) -> None:
    """存檔前先關掉生成：上游與綁在這一輪的工具不會在存檔那幾秒還在跑；關不掉只記 log."""
    try:
        async with asyncio.timeout(CLOSE_GENERATOR_SECONDS):
            await gen.aclose()
    except Exception:
        logger.exception("The turn's generator did not close cleanly; the turn still ends.")


async def _settle_failed(
    turn: _UiTurn,
    snapshot: SessionSnapshot | None,
    content: str,
    steps: ToolStepCollector,
    turn_files: TurnFilesTracker,
    *,
    generation: str,
    generating: bool,
) -> None:
    """失敗、停止或系統結束的收尾：送卡片、存檔、最後送終態；中途出錯也一定送終態."""
    persistence: SaveResult | None = None
    try:
        await _close_records(turn, steps)
        await _send_turn_files(
            turn_files, turn.session_id, turn.stream_id, steps, started=generating,
            ending=generation,
        )
        persistence = await _failed_persistence(
            turn, generation, generating, snapshot, content, steps
        )
    except Exception:
        logger.exception("Settling the ended turn failed; its terminal is still sent.")
    finally:
        if generation != "cancelled" and turn.admission.mode != "incognito":
            closing_saves.hold_for_screen(turn.session_id, turn.requester)
        await stream_buffer_service.finish(
            turn.session_id, generation, stream_id=turn.stream_id, persistence=persistence
        )


async def _finish_completed_turn(
    turn: _UiTurn,
    snapshot: SessionSnapshot | None,
    content: str,
    steps: ToolStepCollector,
    turn_files: TurnFilesTracker,
) -> None:
    """生成正常結束：送卡片、存文字版、登記剪裁、送終態；沒存成就晚點再接一次."""
    await _close_records(turn, steps)
    await _send_turn_files(
        turn_files, turn.session_id, turn.stream_id, steps, started=True, ending="done"
    )
    fields: dict[str, Any] = {}
    if turn.admission.mode == "incognito":
        result: SaveResult = SkippedResult(status="skipped", reason="incognito")
    elif not content.strip() and not steps.did_something():
        # 沒文字、也沒有工具步驟（ADR-0319）或第一個字之前那幾種以外的小提示（ADR-0322 PR 2b）才不存
        result = SkippedResult(status="skipped", reason="no_text")
    else:
        try:
            fields = steps.node_fields(text_length=utf16_len(content))
            result = await _save_turn(turn, snapshot, content, fields)
        except Exception:
            result = _unknown_ui_save()
    if isinstance(result, SavedResult):
        # 畫面收到終態才補存富版：剪裁在送出終態前先登記等它，中間不經 await（ADR-0302）
        closing_save = closing_saves.register(
            turn.session_id, result.revision, turn.admission.assistant_node_id, turn.requester
        )
        spawn_logged(
            _maybe_trim_after_chat(turn.session_id, closing_save),
            f"sliding_window_chat:{turn.session_id}",
        )
    else:
        if isinstance(result, SkippedResult):
            await turn.checkpoint.discard()  # 沒有東西可存
        else:  # 版本對不上、資料庫忙：畫面也沒存成的話晚點接回；其實已經存進去的，列早就刪了
            await turn.checkpoint.keep(content, fields)
        if turn.admission.mode != "incognito":  # 畫面會用原本的版本自己存這一則
            closing_saves.hold_for_screen(turn.session_id, turn.requester)
    await stream_buffer_service.finish(
        turn.session_id, "done", stream_id=turn.stream_id, persistence=result
    )


async def _failed_persistence(
    turn: _UiTurn,
    generation: str,
    generating: bool,
    snapshot: SessionSnapshot | None,
    content: str,
    steps: ToolStepCollector,
) -> SaveResult | None:
    """生成失敗的終態：開始生成之後模型失敗，後端存失敗那則（同一個交易刪存檔點）.

    版本對不上回 ``generation_failed``（畫面照舊用原版本存）；提交結果不明回 unknown。
    按停止、還沒開始生成與無痕回 None（交給終態的預設）；停止那則由畫面存，它沒存成才補。
    失敗那則不排剪裁、不登記收尾存檔（禁令 28、57）。
    """
    if generating and generation == "cancelled":
        await turn.checkpoint.keep_stopped(content, steps)
        return None
    if not (generating and generation == "error" and snapshot is not None):
        await turn.checkpoint.discard()
        return None
    fields = steps.node_fields(text_length=utf16_len(content))
    if ENDED_BY_FIELD in fields:  # 系統結束：和 Touka 重開同一種標法，可以按「繼續」
        fields = interrupted_node_fields(fields)
    fields = {**fields, GENERATION_FAILED_FIELD: True}
    try:
        result = await _save_turn(turn, snapshot, content, fields)
    except Exception:
        result = _unknown_ui_save()
    if isinstance(result, SavedResult):
        return result
    await turn.checkpoint.keep(content, fields)
    return _failed_generation(turn.admission) if isinstance(result, FailedResult) else result


async def _close_records(turn: _UiTurn, steps: ToolStepCollector) -> None:
    """等這一輪的完整紀錄寫完（ADR-0382）；沒寫成的提示送給畫面，也跟著這則存下."""
    event = await close_records(steps)
    if event is not None:
        await stream_buffer_service.append(
            turn.session_id, sse_line(event), stream_id=turn.stream_id
        )


async def _send_turn_files(
    tracker: TurnFilesTracker,
    session_id: str,
    stream_id: str,
    tool_steps: ToolStepCollector,
    *,
    started: bool,
    ending: str,
) -> None:
    """回合卡片：送給畫面，也記進這一輪要存的欄位（無痕照常顯示、不存）.

    還沒開始生成、按停止的不比對；正常結束與出錯照送。送不出去只記 log，這一輪照常收尾。
    比對中被取消（最多 3 秒）：串流照取消收尾再往外丟，不留下沒收尾的串流。
    """
    if not started or ending == "cancelled":
        return
    try:
        event = await tracker.finish()
        if event is not None:
            tool_steps.feed(event)
            await stream_buffer_service.append(session_id, sse_line(event), stream_id=stream_id)
    except asyncio.CancelledError:
        await stream_buffer_service.finish(session_id, "cancelled", stream_id=stream_id)
        raise
    except Exception:
        logger.exception("Sending the turn's file card failed; the turn still ends normally.")


def _extract_delta_text(line: str) -> str:
    """從單一 SSE 行擷取增量文字（OpenAI delta / Anthropic content_block_delta）。

    非 data 行、[DONE]、解析失敗或無文字 → 回空字串（純函式，供 producer 累積
    最終回覆內容以便伺服器端持久化，ADR-0081）。
    """
    if not line.startswith("data: "):
        return ""
    data_str = line[6:].strip()
    if not data_str or data_str == "[DONE]":
        return ""
    try:
        data = json.loads(data_str)
    except json.JSONDecodeError:
        return ""
    choices = data.get("choices") if isinstance(data, dict) else None
    if choices:
        try:
            return choices[0].get("delta", {}).get("content") or ""
        except (IndexError, AttributeError):
            return ""
    if isinstance(data, dict) and data.get("type") == "content_block_delta":
        return data.get("delta", {}).get("text") or ""
    return ""


async def _persist_assistant_turn(
    session_id: str, content: str, model_name: str, identity: AgentIdentity,
    *, check_access: bool = True, node_fields: dict[str, Any] | None = None,
    reply_id: str | None = None,
) -> bool:
    """伺服器端把完成的 assistant 回覆接進 session 樹（照 heartbeat 既有範式）。

    前端若全程連線，onDone 會再以富版（含 steps）覆寫這一則——順序為本函式先寫、
    前端後寫，最終以前端富版為準；前端從未接回時本寫入即最終結果（ADR-0081）。

    人類身分只供授權與 CAS，不作為 agent_id；既有 owner 不能被回覆保存改寫。
    """
    snapshot = await session_service.read_persistence_snapshot(session_id, identity)
    session = snapshot.session
    if not session:
        logger.warning("⚠️ [Resumable] Session %s not found; skip persistence.", session_id)
        return False
    # 舊串流路徑寫回前驗存取：照路由的 session 存取規則（擁有者或 admin，ADR-0245 修補）
    owner = session.get("owner_user_id")
    if check_access and not can_access_session(identity, session.get("agent_id"), owner):
        logger.warning("⚠️ [Resumable] %s cannot write %s; skip.", identity.agent_id, session_id)
        return False
    tree = TreeMessageManager.append_node(
        session["messages"], "assistant", content, name=model_name, reply_id=reply_id
    )
    if node_fields:  # 工具步驟、小提示、停止旗標（ADR-0322 PR 2b）
        TreeMessageManager.add_new_fields(tree, tree["currentId"], node_fields)
    result = await session_service.conditional_save_session(
        session_id, snapshot.revision, SessionChanges(messages=tree), identity,
    )
    return isinstance(result, SavedResult)


async def _legacy_write_authorized(context: dict[str, Any], session_id: str) -> bool:
    """舊串流路徑該不該為這個 session 建 buffer／寫回（ADR-0245 修補，LOW 3）。

    靈魂對話沿用 SoulLayer 的綁定判定；一般模型對話照 session 存取規則。既有 session
    且呼叫者不能存取 → False（不建 buffer、不寫回、改走一般串流）；新 session（尚未建立）
    → True，但內部頻道（``touka.``）的編號算得出來，先佔住會讓那個靈魂的心跳一直略過（ADR-0372）。
    """
    if context.get("is_toukasoul"):
        return context.get("session_bound") is True
    identity = context.get("identity")
    if not isinstance(identity, AgentIdentity):
        return True
    generation = session_generation(session_id)  # 先看再查：查的時候剛好建立也對得上
    session = await session_service.get_session_by_id(session_id)
    if not session:
        context[AWAITED_GENERATION_KEY] = generation + 1  # 完整紀錄等它建立（ADR-0382）
        return not session_id.startswith("touka.")
    return can_access_session(identity, session.get("agent_id"), session.get("owner_user_id"))


def _home_soul_identity(agent_id: Any) -> AgentIdentity | None:
    """家對話歸屬（home_for_agent）的靈魂身分；判定與設家相同（正式靈魂且 ID 不需正規化）。

    身分建法與心跳相同（``identity_service.get_identity``）。不是靈魂或查不到回 None。
    """
    passport = agent_service.identify_agent(agent_id) if isinstance(agent_id, str) else None
    if not passport or not passport.get("is_toukasoul") or passport.get("agent_id") != agent_id:
        return None
    return identity_service.get_identity(agent_id)


def _bound_soul_identity(agent_id: Any) -> AgentIdentity | None:
    """對話綁的靈魂（子對話、舊家；舊前綴的寫法是同一個靈魂）；不是靈魂或查不到回 None。"""
    passport = agent_service.identify_agent(agent_id) if isinstance(agent_id, str) else None
    if not passport or not passport.get("is_toukasoul"):
        return None
    return identity_service.get_identity(passport["agent_id"])


async def _maybe_trim_after_chat(session_id: str, closing_save: ClosingSave | None = None) -> None:
    """聊天回合落盤後的背景工作（ADR-0092 Phase D / 禁令 28 第二授權觸發點；ADR-0307）。

    剪裁只剪家對話（子對話排除，對齊 heartbeat）；`check_and_trim` 內含 per-session 鎖、
    換模型冷卻與無需剪裁的早退。非阻塞背景執行（spawn_logged），失敗只記 log、
    不影響串流終態。剪裁身分是家對話所屬的靈魂（和心跳同一個），不是 UI 請求者：
    否則剪下的舊對話與摘要記帳會落到人類名下、靈魂找不到。解析不到靈魂就不剪。
    網頁版帶 ``closing_save``：先在鎖外等畫面的收尾保存，再照放棄條件剪（ADR-0302）；綁著靈魂的
    都等，交接、回報與延後的心跳才不會比畫面的富版早（ADR-0393）。對話綁著靈魂時，最後排一次
    前情維護（交接、子對話回報）。
    """
    try:
        await _after_chat(session_id, closing_save)
    finally:
        after_turn.turn_ended(session_id)


async def _after_chat(session_id: str, closing_save: ClosingSave | None) -> None:
    try:
        session = await session_service.get_session_by_id(session_id)
        is_home = bool(session and session.get("is_home"))
        soul = _home_soul_identity(session.get("home_for_agent")) if is_home else None
        owner = soul or _bound_soul_identity(session and session.get("agent_id"))
        if closing_save is not None and not await _closing_save_arrived(
            closing_save, soul if is_home else owner
        ):
            return
    finally:
        if closing_save is not None:  # 讀檔出錯也清掉，下一輪登記時才不會以為還有人在等
            closing_saves.discard(closing_save)
    try:
        if is_home:
            await _trim_home_after_chat(session_id, soul, closing_save)
    finally:
        if owner is not None:  # 剪裁失敗也排：交接和剪裁是兩件事
            home_handover.schedule(owner)
            recall_service.after_change(session_id)


async def _trim_home_after_chat(
    session_id: str, soul: AgentIdentity | None, closing_save: ClosingSave | None
) -> None:
    if soul is None:
        logger.warning("SlidingWindow: home session %s has no soul owner; skip trim", session_id)
        return
    if closing_save is None:
        await sliding_window_service.check_and_trim(soul, session_id)
        return

    def abandon(stored: dict[str, Any] | None) -> bool:
        # 心跳結束時自己會剪；有回覆在跑或在等；存檔的最後一則已不是這一輪（已送出下一則）
        return (
            session_id in running_heartbeats(soul)
            or stream_buffer_service.is_busy(session_id)
            or (
                stored is not None
                and stored.get("messages", {}).get("currentId") != closing_save.assistant_node_id
            )
        )

    await sliding_window_service.check_and_trim(soul, session_id, abandon)


async def _closing_save_arrived(closing_save: ClosingSave, soul: AgentIdentity | None) -> bool:
    """等畫面存好或逾時；被新的一輪取代回 False。

    沒有靈魂的對話不等；開始等之前存檔已離開文字版（畫面已經存了）也不等。
    """
    moved = soul is None
    if soul is not None:
        with contextlib.suppress(SessionPersistenceError):
            snapshot = await session_service.read_persistence_snapshot(
                closing_save.session_id, closing_save.requester
            )
            moved = snapshot.revision != closing_save.revision
    if moved:
        closing_save.saved.set()  # 只放掉自己：已被取代時不能替新的一輪宣告畫面存好了
    return await closing_saves.wait(closing_save)


async def _pump_stream_to_buffer(
    gen: AsyncGenerator[str],
    session_id: str,
    model_name: str,
    identity: AgentIdentity | None,
    incognito: bool = False,
    persist: bool = True,
    check_access: bool = False,
    context: dict[str, Any] | None = None,
) -> None:
    """producer：抽乾 handler 串流寫入緩衝；正常完成則先持久化再標記終態。

    與 HTTP 連線完全解耦——client 斷線只取消訂閱者，本協程續跑（ADR-0081）。
    """
    full_content = ""
    reply_id = str(uuid.uuid4())
    # 不寫回對話的（沒有身分、無痕、沒有綁定）也不記
    kept_in = session_id if identity and persist and not incognito else None
    tool_steps = ToolStepCollector(
        start_records({} if context is None else context, kept_in, reply_id)
    )
    try:
        await _send_first_notices(session_id, None, tool_steps, _first_notices(context or {}))
        async with contextlib.aclosing(gen):
            async for chunk in gen:
                full_content += _extract_delta_text(chunk)
                tool_steps.feed_sse(chunk)
                if not await stream_buffer_service.append(session_id, chunk):
                    return  # 緩衝滿、滿 12 小時：不再空跑花錢（這條路沒有存檔點）
    except asyncio.CancelledError:
        # stop 路徑：stream_buffer_service.cancel 已標記終態並喚醒訂閱者
        raise
    except Exception:
        logger.exception("🔥 [Resumable] Producer failed for %s", session_id)
        await stream_buffer_service.finish(session_id, "error")
        return
    finally:
        seal_records(tool_steps)

    # 模型失敗：節點標出錯、結尾的失敗句不存進文字（ADR-0323）；群聊靠成員的出錯記號，不標整輪
    failed = (
        context is not None and context.get("model_failed") and not is_group_model(model_name)
    )
    if failed and context is not None:
        failure = context.get("model_failure_text")
        kept = full_content.rstrip()
        if isinstance(failure, str) and failure and kept.endswith(failure):
            full_content = kept[: -len(failure)].rstrip()
    await close_records(tool_steps)
    # 拿掉失敗句後，落在它裡面的工具位置收到結尾（chat-readability A2）
    node_fields = tool_steps.node_fields(text_length=utf16_len(full_content))
    if failed:
        node_fields["generationFailed"] = True
    # 沒寫字就被停、只用了工具的回覆也存（ADR-0322 PR 2b）
    said = full_content.strip() or tool_steps.did_something() or failed
    if identity and said and not incognito and persist:
        persisted = False
        try:
            persisted = await _persist_assistant_turn(
                session_id, full_content, model_name, identity, check_access=check_access,
                node_fields=node_fields, reply_id=reply_id,
            )
        except Exception:
            logger.exception("🔥 [Resumable] Persistence failed for %s", session_id)
        # ADR-0092 Phase D：聊天回合落盤後，非阻塞觸發滑動視窗（家對話、經鎖、
        # 不阻斷 finish；禁令 28 第二觸發點、禁令 57）。沒有權限寫回就不剪。
        if persisted:
            spawn_logged(
                _maybe_trim_after_chat(session_id),
                f"sliding_window_chat:{session_id}",
            )
        else:
            await stream_buffer_service.finish(session_id, "error")
            return
    elif not identity:
        logger.warning("⚠️ [Resumable] No identity for %s; skip persistence.", session_id)

    # 先持久化、後終態：訂閱者看到 done 時資料已落盤
    await stream_buffer_service.finish(session_id, "done")


def _reassemble_final_json(
    last_json: dict[str, Any],
    full_content: str,
    *,
    openai_shape: bool = False,
    model: str = "",
    request_id: str = "",
) -> dict[str, Any]:
    """將串流 Delta 重組為標準 OpenAI 最終響應格式。

    部分供應商的終端 chunk 可能是 ``"choices": []``（如用量統計 chunk），
    直接索引 [0] 會 IndexError —— 以 truthy 檢查同時涵蓋缺鍵與空陣列。
    OpenAI 形狀的請求最後一包沒有 ``choices``（被停、只有用量）時自己組最小的
    ``chat.completion``，保留用量（ADR-0323）；其他形狀與錯誤原樣回。
    """
    if last_json.get("choices"):
        last_json["choices"][0]["message"] = {"role": "assistant", "content": full_content}
        if "delta" in last_json["choices"][0]:
            del last_json["choices"][0]["delta"]
        return last_json
    if not openai_shape or "error" in last_json:
        return last_json
    # 最後一包可能是工具事件（帶工具呼叫的編號）：只有聊天片段才沿用它的 id 與時間
    chunk = last_json if "choices" in last_json else {}
    reply: dict[str, Any] = {
        "id": chunk.get("id") or f"chatcmpl-{request_id}",
        "object": "chat.completion",
        "created": chunk.get("created") or int(get_current_epoch()),
        "model": model,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": full_content},
            "finish_reason": "stop",
        }],
    }
    if "usage" in last_json:
        reply["usage"] = last_json["usage"]
    return reply


async def dispatch_request(
    model_name: str,
    request: Any,
    identity: AgentIdentity,
    request_id: str,
    start_time: float,
    context: dict[str, Any],
) -> StreamingResponse | JSONResponse:
    """全系統統一請求分發入口.

    支援群聊路由 (ToukaGroup) 與單一模型路由. 自動根據 request 內容判斷
    是否執行串流輸出. 若為非串流模式，則會自動收集所有 Chunk 並重組成標準 JSON 格式.

    Args:
        model_name (str): 目標模型名稱.
        request (Any): 原始請求對象 (通常來自 FastAPI 或 Pydantic 模型).
        identity (AgentIdentity): 經驗證的代理人身分物件.
        request_id (str): 請求追蹤唯一識別碼.
        start_time (float): 請求開始的時間戳.
        context (dict[str, Any]): 執行上下文 (包含 session_id, auth_level 等).

    Returns:
        StreamingResponse | JSONResponse: 符合 OpenAI 規範的響應對象.
    """
    is_streaming = getattr(request, "stream", False)
    admission = getattr(request, "ui_persistence", None)

    async def stream_generator() -> AsyncGenerator[str]:
        """封裝後的內建串流產生器，負責執行實體路由轉向."""
        nonlocal model_name
        try:
            # 1. 群聊路由 (Group Routing)
            if is_group_model(model_name):
                group = dispatch_group_stream(request, request_id, start_time, context)
                async with contextlib.aclosing(group):
                    async for chunk in group:
                        yield chunk
                return

            # 2. 單一模型路由 (Single Model Routing)
            stream_gen = await get_stream_generator(
                model_name,
                request,
                identity,
                request_id,
                start_time,
                context,
                session_id=context.get("session_id"),
            )

            # 這一輪被系統結束時外面關掉的是這一層：裡面也要馬上關，不等回收
            async with contextlib.aclosing(stream_gen):
                async for chunk in stream_gen:
                    yield chunk

            # 成功執行後記錄活躍大腦 (Persistence)；guest（無身分）無腦可記
            if identity:
                record_working_brain(identity, model_name)

        except Exception as exc:
            # 模型錯誤已在 react_core 發過；UiGenerationStopped 是那次的結果或使用者按停止
            if not isinstance(exc, UiGenerationStopped):
                notify_stop_failure(context, "unknown", f"{type(exc).__name__}: {exc}")
                context["model_failed"] = True
            if admission is not None:
                # 真正 fatal 生成錯誤交給 UI producer；可恢復 tool_result 仍是普通 frame。
                raise
            logger.exception("Error occured in dispatcher stream execution")
            yield f"data: {json.dumps({'error': 'Dispatcher error during stream'})}\n\n"

    # --- [非串流模式：收集並解包 JSON] ---
    if not is_streaming:
        full_content = ""
        last_json = {}
        async for chunk in stream_generator():
            if chunk.startswith("data: "):
                data_str = chunk[6:].strip()
                if data_str == "[DONE]":
                    continue
                try:
                    data = json.loads(data_str)
                    if data.get("type") != TURN_NOTICE_EVENT:  # 小提示不是回覆的外殼
                        last_json = data
                    # 嘗試提取 content (相容 OpenAI/Anthropic 轉譯格式)
                    if "choices" in data:
                        delta = data["choices"][0].get("delta", {})
                        full_content += delta.get("content", "")
                    elif data.get("type") == "content_block_delta":
                        full_content += data.get("delta", {}).get("text", "")
                except (json.JSONDecodeError, KeyError, IndexError):
                    continue

        # 如果有完整內容，將其由 Delta 格式重組成標準 OpenAI 最終響應格式
        return JSONResponse(content=_reassemble_final_json(
            last_json, full_content, openai_shape=isinstance(request, OpenAIChatRequest),
            model=model_name, request_id=request_id,
        ))

    # --- [ADR-0081 可恢復串流：生成與連線解耦] ---
    # 僅 UI 對話端點（proxy.py 設 resumable_stream 旗標）且有 session_id 才走緩衝路徑；
    # heartbeat 脈衝與外部 API 呼叫不設旗標 → 走下方原路徑（防雙重持久化）。
    session_id = context.get("session_id")
    if admission is not None:
        requester = context.get("ui_requester")
        if (
            not isinstance(requester, AgentIdentity)
            or context.get("ui_authorized") is not True
            or not session_id
        ):
            raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
        _refuse_if_stopped(context)
        if admission.mode == "persistent":
            if not requester.is_human:
                raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
            execution = None
            if context.get("is_toukasoul"):
                passport = agent_service.identify_agent(context.get("agent_id"))
                if (
                    not passport or not passport["is_toukasoul"] or identity.is_human
                    or identity.agent_id != passport["agent_id"]
                    or context.get("identity") != identity
                ):
                    raise ToukaException(ErrorCode.SESSION_SCOPE_MISMATCH)
                execution = identity
            snapshot = await session_service.admit_ui_stream(
                session_id, admission, requester, execution, turn_model=model_name
            )
            if isinstance(snapshot, UnknownResult):
                return JSONResponse(
                    status_code=503, content={"persistence": _unknown_ui_save().model_dump()}
                )
            if not isinstance(snapshot, SessionSnapshot):
                return JSONResponse(
                    status_code=409, content={"persistence": snapshot.model_dump()}
                )
            admission = admission.model_copy(update={"revision": snapshot.revision})
            # 這一輪那則是不是他親口說的：只有這裡寫，請求本文進不了 ctx
            context[SENT_STATE_KEY] = snapshot.sent
            _mark_continue_turn(context, snapshot)
            checkpoint_token = snapshot.checkpoint
            forget_interrupted_turn(session_id)  # 開了新的一輪，「上次未完成」不再列
        else:
            execution = None
            checkpoint_token = None
        # 回合卡片的專案在建立串流之前解析：出錯時還沒有收不了尾的串流（ADR-0341 PR 3）
        turn_files = await turn_files_tracker(context, session_id, identity)
        # 換綁對話的交易期間按的停止在這裡擋下（同一對話之後的請求清不掉，見 hooks.stopping）
        _refuse_if_stopped(context)
        try:
            entry = await stream_buffer_service.create(
                session_id, identity=requester, admission=admission,
                hook_fields=hook_events.base_payload(context),
                presence=context.get(TURN_PRESENCE),  # 同一個物件：各入口更新它（ADR-0366）
                scopes=turn_scopes(context),
                away=away_turn(context),  # 這一輪開始時的事實（ADR-0374）
            )
        except StreamOwnershipError:
            raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED) from None
        context[TURN_STREAM_ID] = entry.stream_id  # 子代理只認派它的這一輪（ADR-0333）
        producer = spawn_logged(
            _pump_ui_stream(
                stream_generator(), session_id, entry.stream_id, model_name, requester, admission,
                execution, turn_files,
                turn_checkpoint(
                    session_id, admission.assistant_node_id, entry, token=checkpoint_token
                ),
                context.get(TURN_RECORDS_KEY), _first_notices(context),
            ),
            name=f"ui-stream-pump:{session_id}",
        )
        stream_buffer_service.attach_task(session_id, producer, stream_id=entry.stream_id)
        return StreamingResponse(
            stream_buffer_service.subscribe(
                session_id, starting_after=-1, stream_id=entry.stream_id
            ),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    if (
        context.get("resumable_stream") is True
        and session_id
        and await _legacy_write_authorized(context, session_id)
    ):
        _refuse_if_lost_access(context)
        try:
            entry = await stream_buffer_service.create(
                session_id, presence=context.get(TURN_PRESENCE), scopes=turn_scopes(context),
                incognito=bool(context.get("incognito")),
            )
        except StreamOwnershipError:
            raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED) from None
        context[TURN_STREAM_ID] = entry.stream_id
        producer = spawn_logged(
            _pump_stream_to_buffer(
                stream_generator(),
                session_id,
                model_name,
                context.get("identity"),
                incognito=bool(context.get("incognito")),
                # 靈魂對話只寫回綁在這個靈魂的 session（SoulLayer 判定，ADR-0245 修補）
                persist=not context.get("is_toukasoul") or context.get("session_bound") is True,
                check_access=not context.get("is_toukasoul"),  # 靈魂對話已由綁定涵蓋
                context=context,
            ),
            name=f"stream-pump:{session_id}",
        )
        stream_buffer_service.attach_task(session_id, producer)
        return StreamingResponse(
            stream_buffer_service.subscribe(session_id, starting_after=-1),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # --- [串流模式：維持 SSE 格式輸出] ---
    return StreamingResponse(stream_generator(), media_type="text/event-stream")
