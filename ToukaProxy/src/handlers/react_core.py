"""ReAct 迴圈核心（react-core-extraction；單一實作＝SSOT）。

曾在三 handler 各養一份的狀態機（ADR-0155 修掉六個漂移 bug 的病灶）收攏於此：
身分回填／ADR-0146 工具輪保險絲／雙中斷閘（**刻意不對稱**：呼叫前中斷不發遙測、
回合後中斷發遙測）／react_slots 進度／工具 fan-out／guard 呼叫／C4 計時／遙測收尾
／**唯一一份 SSE 方言**（ADR-0081 重播＋Guard #38 封套＋ADR-0152 reasoning 頻道）。

供應商差異一律經 ``ProviderAdapter``（`src.handlers.adapters.base`）進出；
行為凍結由特徵化 golden 套件把關（tests/proxy/characterization）。
"""

from __future__ import annotations

import asyncio
import functools
import logging
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable

    from src.models.interjection import Interjection
    from src.services.interjection_queue import InterjectionQueue
    from src.services.turn_spend import TurnSpend

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.session_persistence import UiGenerationStopped
from src.services import tool_errors
from src.services.auto_reviewer import attended_cell, unattended_breakers
from src.services.autonomy import autonomy_service
from src.services.compactor import (
    KEEP_STEPS,
    CompactionMemo,
    compact,
    opening_tokens,
    worth_compacting,
)
from src.services.context_breakdown import compute_context_breakdown
from src.services.context_room import ContextRoom
from src.services.dev_channel_failures import record_tool_outcomes
from src.services.guard_service import guard_service
from src.services.hooks.lifecycle import (
    notify_post_compact,
    notify_pre_compact,
    notify_stop_failure,
)
from src.services.hooks.stop_hooks import schedule_stop_hooks
from src.services.hooks.stopping import request_stopped
from src.services.interjection_queue import (
    interjection_queue,
    round_interrupted_by_user_event,
)
from src.services.models.context_window_registry import get_context_window
from src.services.models.model_rules import rules_for
from src.services.parent_turn import CUT_FOR_PERSON, YIELDS_TO_PERSON, should_stop
from src.services.permission_service import permission_service
from src.services.project_rules_context import forget_shown_rules
from src.services.rhythm_service import HEADLESS_FALLBACK_ROUNDS, rhythm_service
from src.services.skill_files import forget_given_skills
from src.services.stream_buffer_service import stream_buffer_service
from src.services.telemetry import (
    accumulate_token_usage,
    is_long_prompt,
    log_usage_audit,
    run_cost_usd,
)
from src.services.tool_executor import ToolExecutor, fallback_call_id
from src.services.tool_images import SentImages, ToolImages
from src.services.turn_spend import follow_permit, turn_spend
from src.utils.ask_user_stop import ask_user_stop_text
from src.utils.away_permit import flush_permit
from src.utils.isolation_policy import TERMINAL_TOOLS
from src.utils.presence import TURN_STREAM_ID, is_human_present, take_breaker_reset, turn_lapsed
from src.utils.progress_events import (
    TURN_PROVIDER_BUSY,
    TURN_PROVIDER_QUOTA,
    TURN_SPEND_CAP,
    compaction_event,
    generation_failure_event,
    provider_wait_done_event,
    provider_wait_event,
    react_slots_event,
    token_usage_event,
    turn_spend_event,
)
from src.utils.sse import sse_line
from src.utils.time_utils import get_current_epoch
from src.utils.token_estimator import split_images
from src.utils.tool_events import ToolCallEvent, stamp_finished_at
from src.utils.tool_usage import ToolUsage, executed_tools, record_tool_usage
from src.utils.turn_notices import (
    CONTEXT_COMPACTED_TEXT,
    CONTEXT_STUCK_TEXT,
    CONTEXT_TRIMMED_TEXT,
    NOTICE_AUTO_CONTINUED,
    NOTICE_CONTEXT_COMPACTED,
    NOTICE_CONTEXT_STUCK,
    NOTICE_CONTEXT_TRIMMED,
    NOTICE_COST_EXHAUSTED,
    NOTICE_INTERRUPTED,
    NOTICE_MEMORY_HALLUCINATION,
    NOTICE_OUTPUT_TRUNCATED,
    NOTICE_PERSON_FIRST,
    NOTICE_PRESENCE_LAPSED,
    NOTICE_PRESENCE_RESTORED,
    NOTICE_PRESENCE_ROUNDS_EXHAUSTED,
    NOTICE_RECORD_IMITATION,
    NOTICE_REFUSAL,
    NOTICE_REVIEWER_STOPPED,
    NOTICE_ROUNDS_EXHAUSTED,
    NOTICE_SAFETY,
    NOTICE_TOOL_HALLUCINATION,
    OUTPUT_TRUNCATED_TEXT,
    turn_notice_event,
)

from .adapters import retry
from .adapters.base import (  # noqa: TC001
    ProviderAdapter,
    RoundError,
    StopReason,
    ToolCall,
    ToolResult,
    Turn,
    interjection_text,
)
from .adapters.usage import PartialUsage, estimate_unreported, input_reported, sent_request
from .interjections import InterjectionRound

logger = logging.getLogger(__name__)

_KEEPALIVE_S = 5.0  # 上游未回應時的 SSE 心跳間隔（ADR-0157 K1：原 claude-only 升三家）
# 3b-U5a 主迴圈重試（附註 3）：同一模型最多送幾次（四家共用；人工 live probe 設 1＝不重試，
# 也不久等、不停下等「繼續」，禁令 61 核准的次數才不會變多，ADR-0373）。
MAX_SEND_ATTEMPTS = 3
MAX_CONTINUATIONS = 3  # 回覆寫到輸出上限時，整次最多自動接著寫幾次（用過工具不歸零，ADR-0373）
WAIT_CHECK_S = 0.5  # 等的時候多久看一次有沒有按停止、Ctrl+Enter、花到上限
RETRY_BACKOFF_S = 2.0  # 第 n 次重試前等 n×2 秒（沿用 Gemini 舊階梯）；廠商給 retry-after 就照它
# 下游終端 chunk 的 finish_reason（停止原因 error＝缺欄或未知值，維持 stop）。
_FINISH_REASONS = {"max_tokens": "length", "safety": "content_filter", "refusal": "content_filter"}
# 系統說明都是畫面上的小提示，不混進回覆文字（ADR-0322 PR 2b）；文字只給 VS Code 擴充顯示
_SAFETY_NOTICE = "⚠️ 回應被廠商的安全過濾擋下。"
_REFUSAL_NOTICE = "⚠️ 模型拒絕回答。"
_INTERRUPTED_NOTICE = "⏹️ 已由使用者中斷。"
_PERSON_FIRST_NOTICE = "⏸️ 先回這裡的訊息，剩下的之後再做。"
# 「在場」降級與恢復（ADR-0366）：給擴充顯示的那一行，網頁照種類翻譯
_PRESENCE_NOTICES = {
    NOTICE_PRESENCE_LAPSED: "⏸️ 改用沒人在場的規則（你先離開了，或超過 1 小時沒有操作）。",
    NOTICE_PRESENCE_RESTORED: "▶️ 你回來了，恢復有人在場的規則。",
}
# SNS 頻道裡是外人：不帶廠商名稱、狀態碼與原文，想知道原因看 hook 或本機紀錄
SNS_FAILURE_NOTICE = "⚠️ 這一輪回覆失敗，請稍後再試。"
# 人按停止時要一起收掉的工具（ADR-0312）：人放棄之後，使用者電腦上不能再動手。
# 同步派的子代理也一樣（ADR-0318），不然它照樣跑完、花額度。其他工具維持原本的行為（背景跑完）。
_TOOLS_TIED_TO_THE_TURN = frozenset(
    {"local_files", "local_terminal", "dispatch_subagent", "dispatch_subagent_group"}
)
# 等子代理結果也綁在這一輪（ADR-0323）：沒人收的等候不再空等，被取消時不標讀過；看板其他動作不綁
_AWAIT_TIED = ("mission_tools", "await_dispatch_result")
# 寫到輸出上限被切斷的工具呼叫（ADR-0254 2026-12-10 修訂）：參數不完整（Claude SDK 把沒寫完的
# 字串整個丟掉，OpenAI 相容變成 {}），不執行，回結構化錯誤（禁令 59）
CUT_OFF_REASON = "output_truncated"
_CUT_OFF_MESSAGE = (
    "This tool call was not run: your reply hit the output token limit while writing it, "
    "so its arguments are incomplete."
)
_CUT_OFF_SUGGESTION = (
    "Make the call again with less content per call, for example write the file in several "
    "parts or use several smaller edit calls."
)
# 參數不是一個 JSON 物件（ADR-0254 2026-12-23 修訂）：照原樣執行會做錯事，當成沒有參數模型看不懂
UNREADABLE_ARGS_REASON = "arguments_unreadable"
_UNREADABLE_MESSAGE = (
    "This tool call was not run: its arguments could not be read. "
    "They must be one JSON object."
)
_UNREADABLE_SUGGESTION = (
    "Make the call again with a single JSON object of named arguments, not wrapped in a list "
    "or in another string."
)
NO_NAME_REASON = "tool_name_missing"
_NO_NAME_MESSAGE = "This tool call was not run: it had no tool name."
# 工具這一段程式自己丟了例外（同上）：固定文字，不帶例外原文
CALL_FAILED_REASON = "call_failed"
_CALL_FAILED_MESSAGE = "Touka hit an internal error while handling this tool call."
_CALL_FAILED_SUGGESTION = (
    "It usually did not run, but check the current state before you try again. "
    "If it keeps failing, tell the user."
)


def _tied_to_the_turn(name: str, args: Any) -> bool:
    """這個呼叫要不要在人按停止時一起收掉：看工具名，``mission_tools`` 另看動作。"""
    if name in _TOOLS_TIED_TO_THE_TURN:
        return True
    tool, action = _AWAIT_TIED
    return name == tool and isinstance(args, dict) and args.get("action") == action


def _cancel_turn_bound_tools(
    tasks: list[tuple[str, str, asyncio.Task[Any], bool]], context: dict[str, Any]
) -> None:
    """收掉綁在這一輪的呼叫；子代理的迴圈被收掉時，它的工具全部一起停（ADR-0318）.

    系統結束這一輪時（ADR-0372）前景指令也收掉：使用者馬上能按「繼續」，兩次會同時改同一個資料夾。
    背景指令有自己的 task、照跑；git 寫入不從中間殺（會留下 ``index.lock``），它在下一步之前自己停。
    """
    everything = bool(context.get("subagent_run"))
    ended = stream_buffer_service.system_end(
        context.get("session_id"), context.get(TURN_STREAM_ID)
    )
    for _call_id, name, task, tied in tasks:
        if everything or tied or (ended is not None and name in TERMINAL_TOOLS):
            task.cancel()  # 做完的不受影響


async def _collect_results(
    tasks: list[tuple[str, str, asyncio.Task[Any], bool]], boxes: list[ToolImages],
    handed: list[list[str]],
) -> list[ToolResult]:
    """照呼叫的順序收結果，每個配上它帶回的圖（ADR-0363 PR 3a）與接上的背景指令通知（ADR-0368）。"""
    return [
        ToolResult(call_id, name, await task, tuple(images.items), "".join(notices))
        for (call_id, name, task, _tied), images, notices in zip(tasks, boxes, handed, strict=True)
    ]


def _read_stop_reason(adapter: ProviderAdapter, state: Any, raw: Any) -> StopReason:
    """停止原因；讀不出來當 ``error``。"""
    try:
        return adapter.stop_reason(state, raw)
    except Exception:
        logger.exception("Stop reason could not be read; finish_reason stays stop")
        return "error"


def _cut_off_call(adapter: ProviderAdapter, state: Any, raw: Any, turn: Turn) -> ToolCall | None:
    """停在輸出上限時，這一輪最後一個工具呼叫是寫到一半被切斷的；其他情況回 None。

    不分廠商：核心看不到區塊順序（``raw_assistant`` 不透明），工具呼叫在文字之後、截斷在最後。
    剛好寫完才碰到上限的完整呼叫也會被擋，模型重寫一次就好（多一輪，沒有副作用）。
    """
    if not turn.tool_calls or _read_stop_reason(adapter, state, raw) != "max_tokens":
        return None
    return turn.tool_calls[-1]


async def _failed_call(
    name: str, call_id: str, queue: asyncio.Queue[Any], error_class: str, message: str,
    **fields: str,
) -> str:
    """這個呼叫沒有結果：畫面收到一筆失敗，模型收到同一份結構化錯誤（禁令 59）。"""
    result = tool_errors.build_tool_error(error_class, message, **fields)
    await queue.put(ToolCallEvent(
        call_id=call_id, tool_name=name, arguments={}, status="error",
        error_class=error_class, result_text=result,
    ).to_result_sse())
    return result


async def _run_call(
    execute: Callable[..., Awaitable[str]], call: ToolCall, queue: asyncio.Queue[Any],
    request_id: str, context: dict[str, Any], *, cut_off: bool, used: set[str], images: ToolImages,
    notices: list[str],
) -> str:
    """跑一個工具呼叫，一定回文字；取消照舊往外傳。

    被切斷的、沒有名稱的（都不算試過）和參數讀不懂的不執行、不跳卡、不找審查員。執行器自己丟例外（政策、
    審查員、hook 出錯）時也回一筆失敗：不然模型少一個結果，別的工具的結果也一起丟掉。
    """
    call_id = call.id or fallback_call_id()  # 廠商沒給編號：畫面每一步都用這一個，模型照舊
    failed = functools.partial(_failed_call, call.name, call_id, queue)
    if cut_off:
        logger.warning("Tool call %s was cut off at the output limit and was not run", call.name)
        return await failed(
            tool_errors.VALIDATION_ERROR, _CUT_OFF_MESSAGE,
            suggestion=_CUT_OFF_SUGGESTION, reason=CUT_OFF_REASON,
        )
    if not call.name.strip():
        logger.warning("A tool call had no tool name and was not run")
        return await failed(
            tool_errors.VALIDATION_ERROR, _NO_NAME_MESSAGE,
            suggestion="Make the call again with the name of the tool.", reason=NO_NAME_REASON,
        )
    if call.unreadable:
        record_tool_usage(used, call.name, None)
        logger.warning("Tool call %s had unreadable arguments and was not run", call.name)
        return await failed(
            tool_errors.VALIDATION_ERROR, _UNREADABLE_MESSAGE,
            suggestion=_UNREADABLE_SUGGESTION, reason=UNREADABLE_ARGS_REASON,
        )
    try:
        return await execute(
            call.name, call.args, request_id, context, queue, call_id=call_id,
            actually_used_tools=used,
            for_model=True,  # 太長的結果只截給模型的這份（ADR-0323）
            images=images, notices=notices,
        )
    except Exception:
        logger.exception("Tool call %s failed outside the tool itself", call.name)
        return await failed(
            tool_errors.INTERNAL_ERROR, _CALL_FAILED_MESSAGE,
            suggestion=_CALL_FAILED_SUGGESTION, reason=CALL_FAILED_REASON,
        )


async def _next_event(queue: asyncio.Queue[Any], running: set[asyncio.Task[str]]) -> Any | None:
    """下一個要轉給畫面的事件；每個 task 都結束而且事件都拿完了才回 None。

    結束只認 task 本身：它的 done callback 放進來一次，一定排在它送的事件後面，丟例外、被取消也有。
    執行器自己送的 ``None`` 不算，才不會多算或少算（ADR-0254 2026-12-23 修訂）。
    """
    while running:
        event = await queue.get()
        if isinstance(event, asyncio.Task):
            running.discard(event)
        elif event is not None:
            return event
    return None


def _no_reply(adapter: ProviderAdapter, state: Any, raw: Any, turn: Turn) -> bool:
    """回 200 但沒有回覆：沒有文字也沒有工具呼叫，停止原因又是 ``error``。

    被安全過濾擋下、拒答、模型正常結束或被截斷卻沒有字，都不算。
    """
    if (turn.visible_text or "").strip() or turn.tool_calls:
        return False
    return _read_stop_reason(adapter, state, raw) == "error"


def _failed_round(
    adapter: ProviderAdapter, state: Any, raw: Any, turn: Turn, provider: str
) -> RoundError | None:
    """回 200 卻算失敗：沒有回覆，或讀到 context window 上限被切斷（ADR-0368）；其他 None."""
    if _no_reply(adapter, state, raw, turn):
        return retry.no_reply_error(provider, raw)
    if _read_stop_reason(adapter, state, raw) == "context_too_long":
        return retry.context_full_error(provider)
    return None


def _estimated_size(partial: PartialUsage | None) -> tuple[int, int]:
    """廠商沒回報用量時給 ContextRoom 的總輸入與輸出：估計的整份請求（ADR-0368）；估不出來 (0, 0).

    主動清理才看得到系統提示與歷史；這也是成功的一輪，被動自救之後可以再來一次。
    """
    if partial is None:
        return 0, 0
    return partial.total_input, partial.usage.get("completion_tokens", 0)


def _clear_results(
    adapter: ProviderAdapter, state: Any, room: ContextRoom, context: dict[str, Any],
    keep_last: int,
) -> str | None:
    """清掉較早的工具結果；有清才重設已帶過的子資料夾規則，回小提示那一行（ADR-0368）.

    小提示帶這一輪到目前為止的總數，存檔與畫面用它蓋掉前一則（``REPLACED_NOTICE_KINDS``）。
    """
    cleared = adapter.clear_old_tool_results(state, keep_last)
    room.cleared(keep_last)
    if not cleared:
        return None
    room.trimmed += cleared
    forget_shown_rules(context)  # 規則接在被清掉的結果後面：用到時再帶
    return sse_line(turn_notice_event(NOTICE_CONTEXT_TRIMMED, CONTEXT_TRIMMED_TEXT,
                                      count=room.trimmed))


def _clear_to_fit(
    adapter: ProviderAdapter, state: Any, room: ContextRoom, context: dict[str, Any]
) -> str | None:
    """估計下一次送出超過門檻時，從最舊的開始清（一次清一大段）."""
    keep_last = room.keep_last_to_fit()
    if keep_last is None:
        return None
    return _clear_results(adapter, state, room, context, keep_last)


def _resend_lines(
    error: RoundError, *, adapter: ProviderAdapter, state: Any, room: ContextRoom,
    sent_images: SentImages, context: dict[str, Any], model: str,
    record_partial: Callable[[], object] | None,
) -> list[str] | None:
    """廠商拒絕、換掉一部分可以再送一次時：先記用量、換掉，回要先發的幾行；不行回 None.

    ``record_partial`` 是 None＝這一輪已經入帳（200 之後才算失敗）：只處理內容太長，圖片前例
    照舊只看送出失敗。內容太長時最近一步以外可以清的全部清掉、圖也換掉（不算拒絕），只再送一次。
    """
    if record_partial is not None and sent_images.to_blame(error.error_type):
        record_partial()  # 先估再換：送出去的那份有圖
        sent_images.take_out()
        logger.warning("%s refused images (%s); resending without them",
                       model, error.detail or error.user_message)
        return [sse_line({"type": "touka_status",
                          "status": "Images refused, retrying without them..."})]
    if error.error_type != retry.CONTEXT_TOO_LONG:
        return None
    keep_last = room.keep_last_to_resend(has_images=sent_images.has_any())
    if keep_last is None:
        return None
    if record_partial is not None:
        record_partial()
    trimmed = _clear_results(adapter, state, room, context, keep_last)
    sent_images.drop_all()
    room.resent = True
    logger.warning("%s said the request is too long (%s); resending with older tool results "
                   "cleared", model, error.detail or error.user_message)
    status = sse_line({"type": "touka_status",
                       "status": "Context too long, retrying with older tool results cleared..."})
    return [status] if trimmed is None else [trimmed, status]


@dataclass(frozen=True)
class _Room:
    """一輪內騰空間（清理與整理，ADR-0368、ADR-0369）要用到的東西."""

    adapter: ProviderAdapter
    state: Any
    room: ContextRoom
    sent_images: SentImages
    context: dict[str, Any]
    identity: Any
    request: Any
    usage_model: str
    memo: CompactionMemo = field(default_factory=CompactionMemo)

    def send(self) -> AsyncGenerator[Any]:
        """送出這一步；不送的時候回一個沒送出的失敗（不記用量）.

        這一輪花到上限（ADR-0372）；或整理過仍降不下來，當成內容太長（ADR-0369）。
        """
        if turn_spend(self.context).reached():
            return _single(_unsent(SPEND_CAP_ROUND))
        return _single(_unsent(STUCK_ROUND)) if self.room.stuck() else self.adapter.send_round(
            self.state)


# 整理兩次都降不下來：沒送出，這一輪照「內容太長」結束（計畫 B4「停下，給清楚的失敗提示」）
STUCK_ROUND = RoundError(retry.CONTEXT_FULL_TEXT, error_type=retry.CONTEXT_TOO_LONG,
                         detail="compacted and still over the limit; not sent")
SPEND_CAP_ROUND = RoundError("⚠️ 這一輪的花費到了上限，已停下。", error_type=TURN_SPEND_CAP)


def _never_sent(error: RoundError) -> bool:
    return error is STUCK_ROUND or error is SPEND_CAP_ROUND


async def _unsent(error: RoundError) -> RoundError:
    return error


@dataclass
class _Recovery:
    """廠商拒絕之後：換掉了一部分、可以再送一次."""

    go_on: bool = False


async def _single(awaitable: Any) -> AsyncGenerator[Any]:
    """等一個結果，包成只有一項的一輪交給 pump（等的時候照發心跳）."""
    yield await awaitable


async def _await_summary(space: _Room, job: Any, found: list[Any]) -> AsyncGenerator[str]:
    """等摘要；每收到一次心跳看一下該不該停，該停就收掉（``found`` 空著）."""
    async with aclosing(pump_send_round(_single(job))) as items:
        async for item in items:
            if not isinstance(item, str):
                found.append(item)
            elif should_stop(space.context):
                return
            else:
                yield item


async def _compact(
    space: _Room, outcome: _Recovery, *, record_partial: Callable[[], object] | None,
) -> AsyncGenerator[str]:
    """把較早的內容換成摘要（ADR-0369）；沒東西可整理、失敗或按停止時請求不改."""
    room, context = space.room, space.context
    await follow_permit(context)
    if turn_spend(context).reached():  # 下一步不會送，摘要也不花
        return
    cut = space.adapter.replace_history(space.state, KEEP_STEPS)
    if cut is None or not worth_compacting(cut):  # 沒花錢，不算沒效：步數多了還能整理
        return
    room.seed(lambda: opening_tokens(space.request))
    yield sse_line(compaction_event("running"))
    session_id, before = context.get("session_id"), room.guess
    # 無痕與子代理不發 PreCompact／PostCompact（ADR-0292）
    hooks = bool(session_id) and not (context.get("incognito") or context.get("subagent_run"))
    if hooks:
        notify_pre_compact(space.identity, session_id, pre_tokens=before)
    job = compact(cut, context=context, identity=space.identity,
                  model=context.get("model") or space.usage_model, window=room.window,
                  request=space.request, memo=space.memo,
                  before_replace=record_partial or (lambda: None))
    found: list[Any] = []
    async for _line in _await_summary(space, job, found):
        yield _line
    if not found:  # 按了停止：交給迴圈開頭的停止處理
        if record_partial is not None:
            record_partial()
        outcome.go_on = True
        return
    done = found[0]
    if done is None:
        room.ineffective += 1
        yield sse_line(compaction_event("failed"))
        return
    room.compacted(dropped_results=cut.dropped_results, freed=done[1])
    space.sent_images.forget_first(cut.dropped_images)
    forget_shown_rules(context)  # 規則接在被換掉的結果後面：用到時再帶
    forget_given_skills(context)  # 用結果給的技能說明也換掉了：再開一次會再給
    yield sse_line(turn_notice_event(NOTICE_CONTEXT_COMPACTED, CONTEXT_COMPACTED_TEXT,
                                     before_k=round(before / 1000),
                                     after_k=round(room.guess / 1000)))
    yield sse_line(compaction_event("done"))
    if hooks:
        notify_post_compact(space.identity, session_id, done[0])
    outcome.go_on = True


async def _make_room(space: _Room) -> AsyncGenerator[str]:
    """工具結果接完：太多就清掉較早的（ADR-0368），清完還太滿就整理（ADR-0369）."""
    trimmed = _clear_to_fit(space.adapter, space.state, space.room, space.context)
    if trimmed is not None:
        yield trimmed
    if space.room.needs_compaction() and not space.context.get("sns_source"):  # SNS 不整理
        async for _line in _compact(space, _Recovery(), record_partial=None):
            yield _line


async def _recover(
    space: _Room, error: RoundError, outcome: _Recovery, *,
    record_partial: Callable[[], object] | None,
) -> AsyncGenerator[str]:
    """廠商拒絕：先照 A4 換圖或清理；說太長而沒得清就整理；都不行時 ``outcome.go_on`` 留 False."""
    if error is STUCK_ROUND:
        yield sse_line(turn_notice_event(NOTICE_CONTEXT_STUCK, CONTEXT_STUCK_TEXT))
    if _never_sent(error):  # 沒送出：不清、不整理
        return
    lines = _resend_lines(error, adapter=space.adapter, state=space.state, room=space.room,
                          sent_images=space.sent_images, context=space.context,
                          model=space.usage_model, record_partial=record_partial)
    if lines is not None:
        outcome.go_on = True
        for _line in lines:
            yield _line
        return
    if error.error_type != retry.CONTEXT_TOO_LONG:
        return
    space.room.too_long_after_compaction()
    if space.room.may_compact() and not space.context.get("sns_source"):
        async for _line in _compact(space, outcome, record_partial=record_partial):
            yield _line
    if not outcome.go_on and space.room.compactions > 0:
        yield sse_line(turn_notice_event(NOTICE_CONTEXT_STUCK, CONTEXT_STUCK_TEXT))


def _spend_lines(context: dict[str, Any]) -> list[str]:
    """這一輪到目前花了多少（ADR-0372）；只給網頁."""
    if context.get("ui_authorized") is not True:
        return []
    spend = turn_spend(context)
    cap = spend.shown_cap_usd()
    return [sse_line(turn_spend_event(spend.spent_usd, cap, estimated=spend.estimated))]


def _closing_lines(stop: StopReason, turn: Turn, context: dict[str, Any]) -> list[str]:
    """回合正常結束時的提示：拒答、安全過濾、純文字被截斷，和這一輪的花費."""
    notice = None
    if stop == "refusal":
        detail = turn.refusal_text.strip()
        notice = turn_notice_event(
            NOTICE_REFUSAL,
            f"{_REFUSAL_NOTICE[:-1]}：{detail}" if detail else _REFUSAL_NOTICE,
            detail=detail,
        )
    elif stop == "safety":
        notice = turn_notice_event(NOTICE_SAFETY, _SAFETY_NOTICE)
    elif stop == "max_tokens" and not turn.tool_calls:
        notice = turn_notice_event(NOTICE_OUTPUT_TRUNCATED, OUTPUT_TRUNCATED_TEXT)
    return [*([sse_line(notice)] if notice else []), *_spend_lines(context)]


async def _guard_notice_lines(
    allow_react: bool, response_text: str,
    actually_used_tools: ToolUsage, tool_registry: Any, memory_tool_registry: Any,
    protocol_manager: Any, context: dict[str, Any],
) -> list[str]:
    """防幻覺打臉機制（Guard Service）的三種小提示；不允許 ReAct 時沒有."""
    if not allow_react:
        return []
    lines: list[str] = []
    # 已知工具集走 guard_service SSOT——涵蓋動態 MCP 工具（禁令 59(c)）。
    all_known_tools = await guard_service.collect_known_tool_names(
        tool_registry, memory_tool_registry, protocol_manager,
        extra_names=context.get("user_scoped_tool_names"),
    )
    hallucination_warnings = guard_service.detect_tool_hallucinations(
        response_text, actually_used_tools, all_known_tools
    )
    if hallucination_warnings:
        lines.append(sse_line(turn_notice_event(
            NOTICE_TOOL_HALLUCINATION,
            guard_service.get_hallucination_warning_message(hallucination_warnings),
            tools=", ".join(hallucination_warnings),
        )))
    if guard_service.detect_record_imitation(response_text):  # ADR-0319：照抄工具紀錄
        lines.append(sse_line(turn_notice_event(
            NOTICE_RECORD_IMITATION, guard_service.get_record_imitation_warning_message()
        )))
    if guard_service.check_memory_hallucination(response_text, actually_used_tools):
        lines.append(sse_line(turn_notice_event(
            NOTICE_MEMORY_HALLUCINATION, guard_service.get_memory_warning_message()
        )))
    return lines


async def _stopped_lines(context: dict[str, Any], unsent: list[str]) -> AsyncGenerator[str]:
    """使用者按停：先回還沒送達的插話；UI 對話收流（拋 UiGenerationStopped），其他回中斷小提示.

    心跳沒有被按停止就是讓人先（ADR-0393）：做到的不標成停止，記下這個脈衝沒做完。
    """
    for _line in unsent:
        yield _line
    if context.get(YIELDS_TO_PERSON) is not None and not request_stopped(context):
        context[CUT_FOR_PERSON] = True
        yield sse_line(turn_notice_event(NOTICE_PERSON_FIRST, _PERSON_FIRST_NOTICE))
        return
    if context.get("ui_authorized") is True:
        raise UiGenerationStopped("cancelled")
    yield sse_line(turn_notice_event(NOTICE_INTERRUPTED, _INTERRUPTED_NOTICE))


async def _retry_sleep(seconds: float) -> None:
    """重試前的等待（測試替換點）；取消照常往外傳。"""
    await asyncio.sleep(seconds)


async def _backoff(seconds: float, ended: Callable[[], bool]) -> AsyncGenerator[Any]:
    """退避等待包成沒有項目的一輪交給 pump，等待期間照樣發心跳（ADR-0157 K1；R-3b ② L1）。

    ``ended`` 說不用等了就提早結束；等待本身出錯照拋。
    """
    nap = asyncio.ensure_future(_retry_sleep(seconds))
    try:
        while not nap.done() and not ended():
            await asyncio.wait({nap}, timeout=WAIT_CHECK_S)
        if nap.done():
            nap.result()
    finally:
        if not nap.done():
            nap.cancel()
            await asyncio.wait({nap})
    for _beat in ():  # 沒有項目，只為了讓這個函式是 async generator
        yield _beat


@dataclass
class _RunUsage:
    """整次 run 的用量帳（ADR-0244）：四欄逐輪加總＋最後一輪的總輸入（context 佔用）。

    ``long_totals``＝落在長提示檔那幾輪的加總（r55）：整次金額每輪照自己的檔位算再相加。
    ``spend``＝這一輪的帳（ADR-0372）：主迴圈每一步只從這裡記進去一次。
    """

    model: str | None = None
    spend: TurnSpend | None = None
    totals: dict[str, int] = field(default_factory=dict)
    long_totals: dict[str, int] = field(default_factory=dict)
    last_input: int = 0
    estimated: bool = False  # 有任何一輪是估的（3b 裁定 6；標記只進畫面事件與日誌）

    def add(self, usage: dict[str, int], total_input: int) -> None:
        long = is_long_prompt(usage, model=self.model)
        for key, value in usage.items():
            self.totals[key] = self.totals.get(key, 0) + value
            if long:
                self.long_totals[key] = self.long_totals.get(key, 0) + value
        self.last_input = total_input
        if self.spend is not None:
            self.spend.book_usage(usage, model=self.model)

    def book_unreported(
        self, partial: PartialUsage | None, state: Any, turn: Turn,
        reported: dict[str, int] | None = None,
    ) -> None:
        """這一步成功卻不知道用了多少，也估不出來（非串流的自訂連線）：估一個，只記進這一輪的帳.

        回報輸入是 0 的等於沒回報，不然上限永遠不動。
        """
        if partial is None and self.spend is not None and not input_reported(reported):
            said = f"{turn.reasoning_text}{turn.visible_text}{[c.args for c in turn.tool_calls]}"
            self.spend.book_usage(estimate_unreported(state, said, reported), model=self.model)

    @property
    def cost_usd(self) -> float:
        """整次 run 金額（畫面事件與稽核 CSV 共用）。"""
        return run_cost_usd(self.totals, self.long_totals, model=self.model)

    @property
    def total_tokens(self) -> int:
        """畫面事件的 token 數＝未快取輸入＋快取讀＋快取寫＋輸出（四欄相加）。"""
        return sum(self.totals.values())


@dataclass
class _LapseWatch:
    """上一個工具輪是不是已降級（ADR-0366）：轉換時才送一則小提示。"""

    lapsed: bool = False


def _lapse_cap(context: dict[str, Any]) -> int | None:
    """已降級的一輪從那一刻起最多再跑幾輪；沒降級回 None（ADR-0366）；離開許可照它的輪數."""
    if not turn_lapsed(context, get_current_epoch()):
        return None
    permit = turn_spend(context).permit()
    return HEADLESS_FALLBACK_ROUNDS if permit is None else permit.max_rounds


def _reviewer_stopped(context: dict[str, Any]) -> bool:
    """照離開許可做事時審查員擋下太多次（ADR-0374）：沒有人能按卡，這一輪收尾；剛開許可的先歸零."""
    cell = attended_cell(context, unattended_breakers)
    if cell is None or turn_spend(context).permit() is None:
        return False
    if take_breaker_reset(context):
        cell.human_approved()
    return cell.tripped_code() is not None


def _round_budget(
    identity: AgentIdentity, request_id: str, context: dict[str, Any], watch: _LapseWatch
) -> tuple[list[str], str | None]:
    """工具輪預算閘＋進度事件：回要送的 SSE 行與收尾原因（None＝這一輪的工具照跑）.

    成本閘同點檢查；耗盡／超額＝本輪工具零執行（fail-closed），改走最後一次無工具收尾呼叫。
    降級（ADR-0366）時從那一刻起最多再跑沒人在場的 ``HEADLESS_FALLBACK_ROUNDS`` 輪。
    """
    lines = _spend_lines(context)
    lapse_cap = _lapse_cap(context)
    lapsed = lapse_cap is not None
    if lapsed != watch.lapsed:
        watch.lapsed = lapsed
        kind = NOTICE_PRESENCE_LAPSED if lapsed else NOTICE_PRESENCE_RESTORED
        lines.append(sse_line(turn_notice_event(kind, _PRESENCE_NOTICES[kind])))
    over_budget = autonomy_service.is_over_budget(identity)
    if over_budget:
        reason = "已達總量上限（累計成本）"
        notice = turn_notice_event(NOTICE_COST_EXHAUSTED, f"⚠️ {reason}，進行最後總結。")
        lines.append(sse_line(notice))
        return lines, reason
    if _reviewer_stopped(context):
        reason = "審查員擋下太多次"
        notice = turn_notice_event(NOTICE_REVIEWER_STOPPED, f"⚠️ {reason}，進行最後總結。")
        lines.append(sse_line(notice))
        return lines, reason
    if not rhythm_service.consume_round(request_id, lapse_cap=lapse_cap):
        if lapse_cap is not None and rhythm_service.lapse_used(request_id) >= lapse_cap:
            reason = f"改用沒人在場的規則後，沒人在場的 {lapse_cap} 輪已用完"
            kind, rounds = NOTICE_PRESENCE_ROUNDS_EXHAUSTED, lapse_cap
        else:
            rounds = rhythm_service.get_total_rounds(request_id)
            reason = f"工具輪額度已盡（{rounds} 輪）"
            kind = NOTICE_ROUNDS_EXHAUSTED
        notice = turn_notice_event(kind, f"⚠️ {reason}，進行最後總結。", rounds=rounds)
        lines.append(sse_line(notice))
        return lines, reason
    # 有限 run 的結構化進度事件（wire 形狀沿用；不限 run 不發）
    total_rounds = rhythm_service.get_total_rounds(request_id)
    if total_rounds > 0:
        lines.append(
            sse_line(
                react_slots_event(
                    current=rhythm_service.get_used_rounds(request_id), total=total_rounds
                )
            )
        )
    return lines, None


@dataclass(frozen=True)
class RoundInterrupted:
    """pump 的最後一項：Ctrl+Enter 打斷這一輪（第 4b 段）；``started``＝已經送出。"""

    started: bool


async def pump_send_round(
    round_gen: Any, urgent: asyncio.Event | None = None
) -> AsyncGenerator[Any]:
    """抽乾 adapter 的 send_round 並於上游久候時發 SSE 心跳（K1＝核心單一實作）。

    每 ``_KEEPALIVE_S`` 秒無新項即 yield 一行 SSE heartbeat comment（防前端
    超時斷線）；其餘項目原樣透傳。原為 claude adapter 內建（wait_for+shield
    輪詢），推廣三家時**升核心**而非複製三份——三家的慢上游（openai 長 POST/
    gemini 503 退避/claude SDK 呼叫）自此同享一份實作。收流或被取消時先等那一輪結束（上游
    已關）再 aclose round_gen（ADR-0248 D3）。

    ``urgent``（ADR-0249 第 4b 段）：收到本輪結果之前 set＝使用者 Ctrl+Enter，yield
    ``RoundInterrupted`` 就結束，收流時走上面同一條路（取消這一輪、關上游、不回半輪）。
    本輪結果到了之後不再打斷；set 之後又被收回（clear）的不算。
    """
    started = False
    try:
        while True:
            if urgent is not None and urgent.is_set():  # 還沒送出就先到：這一輪不送
                yield RoundInterrupted(started=started)
                return
            started = True
            next_task = asyncio.ensure_future(round_gen.__anext__())
            wake = None if urgent is None else asyncio.ensure_future(urgent.wait())
            try:
                while not next_task.done():
                    watch = {next_task} if wake is None else {next_task, wake}
                    done, _pending = await asyncio.wait(
                        watch, timeout=_KEEPALIVE_S, return_when=asyncio.FIRST_COMPLETED
                    )
                    if next_task in done:
                        break
                    if urgent is not None and urgent.is_set():  # Ctrl+Enter 先到
                        yield RoundInterrupted(started=True)
                        return
                    if urgent is not None and wake is not None and wake.done():
                        wake = asyncio.ensure_future(urgent.wait())  # 被收回了：繼續等
                    elif not done:
                        yield ": heartbeat\n\n"
            finally:
                # 消費端提前收流（GeneratorExit）或被取消時不遺留孤兒任務
                leftovers = {t for t in (next_task, wake) if t is not None and not t.done()}
                for task in leftovers:
                    task.cancel()
                if leftovers:
                    await asyncio.wait(leftovers)
            try:
                item = next_task.result()
            except StopAsyncIteration:
                return
            if not isinstance(item, str):
                urgent = None  # 本輪結果已到：之後不再打斷
            yield item
    finally:
        await round_gen.aclose()


def _web_turn(context: dict[str, Any]) -> bool:
    """真人自己在網頁開的那一輪（不含子代理）：忙線時久等、顯示倒數."""
    requester = context.get("ui_requester")
    return (context.get("ui_authorized") is True and isinstance(requester, AgentIdentity)
            and requester.is_human and not context.get("subagent_run"))


def _long_turn(context: dict[str, Any]) -> bool:
    """停下之後有地方按「繼續」的：網頁那一輪，和心跳自己的脈衝."""
    return _web_turn(context) or bool(
        context.get("heartbeat_run") and not context.get("subagent_run"))


def _pause_code(context: dict[str, Any], error: RoundError) -> str | None:
    """廠商忙線或額度用完時改用的停下原因（可以按「繼續」）；其他失敗回 None."""
    if MAX_SEND_ATTEMPTS == 1 or not _long_turn(context):
        return None
    if error.error_type == "billing_error":
        return TURN_PROVIDER_QUOTA
    return TURN_PROVIDER_BUSY if error.busy else None


@dataclass
class _Continuation:
    """寫到輸出上限後自動接著寫（ADR-0373）；``used`` 整次不歸零."""

    used: int = 0
    said: str = ""  # 前幾段的文字：檢查與 Stop hook 要看接起來的全文
    last: tuple[Turn, Any, str] | None = None  # 接續還沒成功時可以退回的那一段，和它之前的文字

    def forget(self) -> None:
        """用過工具、矯正或插話之後：照舊只看最後一段，也沒有可以退回的."""
        self.said, self.last = "", None

    def whole(self, turn: Turn) -> Turn:
        """檢查要看接起來的全文，不是只有最後一段."""
        return replace(turn, visible_text=self.said + turn.visible_text) if self.said else turn

    def can_fall_back(self, error: RoundError, pause: str | None) -> bool:
        """接續那次失敗能不能當成沒接過；可以按「繼續」的照停下處理."""
        return self.last is not None and pause is None and error is not SPEND_CAP_ROUND

    def fall_back(self, error: RoundError, model: str) -> tuple[Turn, Any]:
        """退回前一段。畫面只說沒寫完，所以記下是哪一種失敗（不記廠商原文）."""
        logger.warning("Auto-continue failed for %s (%s); keeping the part already written",
                       model, error.error_type)
        turn, raw, self.said = self.last
        return turn, raw


def _may_continue(
    space: _Room, cont: _Continuation, turn: Turn, raw: Any, *, wrapping_up: bool,
    allow_react: bool,
) -> bool:
    """這一段該不該接著寫；只判斷，不改任何東西（ADR-0373）.

    呼叫端自己給的上限（含自訂模型設的）是他要的長度，不接。思考沒寫完就被切斷的不接：
    原樣送回去可能被拒，再送也可能還是沒有字。
    """
    if MAX_SEND_ATTEMPTS == 1 or not _long_turn(space.context) or not allow_react or wrapping_up:
        return False
    request = space.request
    if "max_tokens" in request.model_fields_set and request.max_tokens is not None:
        return False
    return (_read_stop_reason(space.adapter, space.state, raw) == "max_tokens"
            and bool(turn.visible_text.strip()) and turn.ends_with_text
            and cont.used < MAX_CONTINUATIONS
            and not autonomy_service.is_over_budget(space.identity))


def _continue_after_cut(
    space: _Room, cont: _Continuation, turn: Turn, raw: Any, *, wrapping_up: bool,
    allow_react: bool,
) -> tuple[list[str], bool]:
    """該接的話把這一段放回去、請模型接著寫；回要送的幾行，和有沒有接成.

    放不下時只清較早的工具結果，不花錢整理。沒人在場或已降級時扣一輪，放最後才不會白扣。
    """
    if not _may_continue(space, cont, turn, raw, wrapping_up=wrapping_up,
                         allow_react=allow_react):
        return [], False
    context = space.context
    trimmed = _clear_to_fit(space.adapter, space.state, space.room, context)
    lines = [] if trimmed is None else [trimmed]
    if space.room.over():
        return lines, False
    lapse_cap = _lapse_cap(context)
    if (lapse_cap is not None or not is_human_present(context)) and not (
            rhythm_service.consume_round(context.get("request_id") or "", lapse_cap=lapse_cap)):
        return lines, False
    cont.used += 1
    cont.last = (turn, raw, cont.said)
    cont.said += turn.visible_text
    space.adapter.append_continuation(space.state, turn)
    text = f"✂️ 寫到輸出上限，自動接著寫（{cont.used}/{MAX_CONTINUATIONS}）。"
    lines.append(sse_line(turn_notice_event(NOTICE_AUTO_CONTINUED, text,
                                            n=cont.used, max=MAX_CONTINUATIONS)))
    return [*lines, *_spend_lines(context)], True


def _final_text(space: _Room, cont: _Continuation, raw: Any) -> str:
    """最後的可見文字，接續過的把前幾段接上；Gemini 本來就是累積的全文."""
    text = space.adapter.extract_final_text(space.state, raw)
    if not cont.said or space.adapter.cumulative_final_text:
        return text
    return cont.said + text


@dataclass
class _Sent:
    """一步送出的結果；``upstream_s`` 只算送出花的時間，不含等待."""

    raw: Any = None
    interrupted: RoundInterrupted | None = None
    urgent_items: list[Interjection] = field(default_factory=list)
    stopped: bool = False
    upstream_s: float = 0.0


@dataclass
class _Tries:
    """同一步已經失敗幾次；久等的忙線另外數，每一步重新算."""

    plain: int = 0
    busy: int = 0


def _next_wait(
    context: dict[str, Any], error: RoundError, tries: _Tries, took_s: float
) -> tuple[float, int, bool] | None:
    """重試前等幾秒、這是第幾次、是不是久等；不再送回 None（ADR-0373）.

    久等時，被拒絕那次花的 ``took_s`` 和要等的時間都先記進這一輪的總時間。
    """
    if error.retry_note is None or MAX_SEND_ATTEMPTS == 1:
        return None
    if error.busy and _web_turn(context):
        ledger = turn_spend(context)
        ledger.waited_s += took_s
        tries.busy += 1
        wait = retry.patient_wait(error, tries.busy, ledger.waited_s)
        if wait is None:
            return None
        ledger.waited_s += wait
        return wait, tries.busy, True
    tries.plain += 1
    if tries.plain >= MAX_SEND_ATTEMPTS:
        return None
    if error.retry_after is None:
        return RETRY_BACKOFF_S * tries.plain, tries.plain, False
    return min(error.retry_after, retry.MAX_RETRY_AFTER_S), tries.plain, False


async def _wait_before_retry(
    seconds: float, nth: int, *, countdown: bool, ended: Callable[[], bool]
) -> AsyncGenerator[str]:
    """等到能重試；久等的另送倒數的開始與結束."""
    if countdown:
        until_ms = int((get_current_epoch() + seconds) * 1000)
        yield sse_line(provider_wait_event(seconds, until_ms, nth, retry.BUSY_RETRIES))
    async with aclosing(pump_send_round(_backoff(seconds, ended))) as beats:
        async for _beat in beats:
            yield _beat
    if countdown:
        yield sse_line(provider_wait_done_event())


async def _send_step(
    space: _Room, sent: _Sent, urgent: asyncio.Event | None, *,
    take_urgent: Callable[[], list[Interjection]], record_partial: Callable[[], object],
) -> AsyncGenerator[str]:
    """送出這一步，結果寫進 ``sent``；呼叫端要用 ``aclosing`` 包，收流時才會先關上游再入帳.

    send_round＝async generator：str 項＝SSE 事件即時轉發（pump 注入的 keepalive 心跳）；最後的
    非 str 項＝本輪結果（raw 或 RoundError）。adapter 標成可重試的 RoundError 在這裡退避重送
    （3b-U5a）：被放棄的那次照裁定 6 記帳，等待時被取消照常往外傳（不再記一次）。
    """
    context, tries = space.context, _Tries()

    def ended() -> bool:
        return (should_stop(context) or (urgent is not None and urgent.is_set())
                or turn_spend(context).reached())

    while True:
        await follow_permit(context)  # 離開許可可能在工具跑、等廠商的時候才開或結束（ADR-0374）
        sent.raw, t_send = None, get_current_epoch()
        try:
            async with aclosing(pump_send_round(space.send(), urgent)) as rounds:
                async for _item in rounds:
                    if isinstance(_item, str):
                        yield _item
                    elif isinstance(_item, RoundInterrupted):
                        # 同一步取出（中間沒有 await）：之後才到的收回一律 409
                        sent.interrupted, sent.urgent_items = _item, take_urgent()
                        break
                    else:
                        sent.raw = _item
        except (asyncio.CancelledError, GeneratorExit):
            record_partial()
            raise
        took_s = get_current_epoch() - t_send
        sent.upstream_s += took_s
        if sent.interrupted is not None or not isinstance(sent.raw, RoundError):
            return
        plan = _next_wait(context, sent.raw, tries, took_s)
        if plan is None:
            return
        wait_s, nth, patient = plan
        record_partial()
        note = f"{sent.raw.retry_note}, retrying... (attempt {nth})"
        logger.warning("Retrying %s round (%s)", space.usage_model, note)
        yield sse_line({"type": "touka_status", "status": note})
        async with aclosing(
            _wait_before_retry(wait_s, nth, countdown=patient, ended=ended)
        ) as beats:
            async for _beat in beats:
                yield _beat
        # 等完先看使用者有沒有按停（R-3b ② L2）：按了就交給迴圈開頭的硬中斷處理
        if should_stop(context):
            sent.stopped = True
            return


def _failure_detail_for_viewer(context: dict[str, Any], error: RoundError) -> str | None:
    """廠商原文只給人類 admin 看；``identity`` 可能是換過的靈魂身分，要看發請求的人。"""
    requester = context.get("ui_requester")
    if isinstance(requester, AgentIdentity) and requester.is_admin_human():
        return error.detail
    return None


async def run_react_loop(  # noqa: PLR0915
    adapter: ProviderAdapter,
    request: Any,
    context: dict[str, Any],
    *,
    interjections: InterjectionQueue = interjection_queue,
    stream_state: Callable[[str], dict[str, Any] | None] = stream_buffer_service.get_state,
) -> AsyncGenerator[str]:
    """以 provider adapter 驅動統一 ReAct 迴圈（自 openai_handler 移植，行為凍結）。

    ``interjections``／``stream_state``：插話佇列與串流查詢（ADR-0249 第 4a 段；測試替換點）。
    第 4b 段：接收上游時 Ctrl+Enter 打斷這一輪（見 ``pump_send_round``）。
    """
    protocol_manager = context.get("protocol_manager")
    tool_registry = context.get("tool_registry")
    memory_tool_registry = context.get("memory_tool_registry")
    request_id = context.get("request_id")
    t0 = context.get("t0", get_current_epoch())
    agent_id = context.get("agent_id")
    identity = context.get("identity")

    # 確保 identity 物件存在 (Identity SSOT)
    if not identity and agent_id:
        role = permission_service.get_role_key(AgentIdentity(agent_id=agent_id))
        identity = AgentIdentity.for_role(agent_id, role)

    # 預設 fail-closed（ADR-0155 C5/D8；生產 ctx＝PipelineContext 欄位恆存在）。
    is_toukasoul = context.get("is_toukasoul", False)
    enable_autonomy = context.get("enable_autonomy", False)

    # 只要是靈魂或者是獲得授權的自主任務，都視為允許執行 ReAct
    allow_react = is_toukasoul or enable_autonomy
    tool_executor = ToolExecutor(
        protocol_manager,
        tool_registry,
        memory_tool_registry,
        enforce_advertised=True,
    )
    # 模型迴圈只執行這一輪列給模型的工具：開關沒開就在送出上游之前停下（不用 assert）。
    # 用真假值判斷，不寫 `is not True`：既有測試會把執行器換成 MagicMock。
    if not tool_executor.enforce_advertised:
        logger.error("Model-loop ToolExecutor built without advertised-tool enforcement")
        raise ToukaException(ErrorCode.SYSTEM_ERROR)

    # --- [SSOT: 初始化工具輪預算（ADR-0146）] ---
    # 每個 run 都初始化：互動預設不限（0）、無人（enable_autonomy＝heartbeat 鏈路）
    # 一律有限（排程 pulse_rounds＞全域保險絲＞保底 50）。每日配額改由 heartbeat
    # 在 pulse 派發時扣（互動聊天不再消耗自主配額）。
    _headless = bool(context.get("enable_autonomy"))
    _rounds = rhythm_service.get_effective_rounds(
        autonomy_service.config, context.get("pulse_rounds"), headless=_headless
    )
    rhythm_service.initialize_session(request_id, _rounds)
    lapse_watch = _LapseWatch()  # 降級與恢復的小提示只在轉換時送（ADR-0366）

    state = await adapter.prepare_request(request, context)
    # 遙測/計費標籤歸 adapter（claude＝ingress 轉換後的實名，餘家＝request.model）；
    # prepare 後即固定，每輪入帳與 run 結束共用。
    provider = adapter.resolve_provider_label(state)
    usage_model = adapter.telemetry_model(state, request)
    run_usage = _RunUsage(model=usage_model, spend=turn_spend(context))
    _, carried = split_images(sent_request(state))
    sent_images = SentImages(visible=rules_for(usage_model).sees_tool_images, carried=carried)
    room = ContextRoom(window=get_context_window(usage_model))  # 一輪內清舊工具結果（ADR-0368）
    space = _Room(adapter, state, room, sent_images, context, identity, request, usage_model)
    cont = _Continuation()
    # ADR-0249 第 4a 段：插話只在 UI 對話取出；佇列空的時候什麼都不送（golden 零差異）
    interjection_round = InterjectionRound.begin(context, interjections, stream_state)
    restore_tool_choice: Callable[[], None] | None = None  # urgent 那一輪之後還原
    tool_step = 0

    def interjection_finish() -> list[str]:
        """回合結束時還沒送達的插話（只送一次）。"""
        return interjection_round.finish() if interjection_round is not None else []

    def take_urgent() -> list[Interjection]:
        """Ctrl+Enter 打斷時取出全部排隊中的，urgent 優先。"""
        return interjection_round.drain(step=tool_step, urgent_first=True
                                        ) if interjection_round is not None else []

    # 第 4b 段：接收上游時同時等 Ctrl+Enter（只有 UI 對話拿得到）
    urgent = interjection_round.urgent_signal() if interjection_round is not None else None

    def deliver(items: list[Interjection], *, interrupted: bool = False) -> None:
        """取出的插話接進 state；有 urgent 就讓下一輪 tool_choice=none（已經壓著就不再壓）。"""
        nonlocal restore_tool_choice
        if not items:
            return
        cont.forget()  # 使用者的話還沒回答：之後失敗就是失敗，不能退回上一段當成寫完
        adapter.append_interjection(state, items, interrupted=interrupted)
        space.memo.interjections += [interjection_text([i], interrupted=interrupted) for i in items]
        if restore_tool_choice is None and any(item.urgent for item in items):
            restore_tool_choice = adapter.hold_tool_choice(state, "none")

    actually_used_tools = ToolUsage()  # 試過／執行過／存成功由執行器記（T3）
    final_raw: Any = {}
    turn = Turn()
    wrapping_up = False  # ADR-0146：額度耗盡後的「最後一次無工具收尾呼叫」旗標
    t1 = get_current_epoch()
    # C4（ADR-0155 D5，拍板 B）：pure_gen_ms＝各輪上游呼叫耗時累加（送出→回應到達，
    # 不含工具執行/本地處理）——三家同語意可比。
    upstream_gen_s = 0.0

    def yield_delta(content: str) -> str:
        """將內容片段包裝為 OpenAI 相容的 SSE chunk 格式（下游 wire 凍結）。"""
        chunk = {
            "id": f"chatcmpl-{request_id}",
            "object": "chat.completion.chunk",
            "created": int(get_current_epoch()),
            "model": state.chunk_model,
            "choices": [{"delta": {"content": content}, "index": 0, "finish_reason": None}],
        }
        return sse_line(chunk)

    def yield_reasoning_delta(reasoning: str) -> str:
        """思考片段走獨立頻道 ``delta.reasoning_content``（ADR-0152 思考分頻）。

        沿用 DeepSeek 串流慣例的欄位名——OpenAI 相容 chunk 形狀不變（additive），
        舊前端忽略未知 delta 欄位＝零破壞；ToukaChat 據此摺疊顯示而非混入正文。
        """
        chunk = {
            "id": f"chatcmpl-{request_id}",
            "object": "chat.completion.chunk",
            "created": int(get_current_epoch()),
            "model": state.chunk_model,
            "choices": [
                {"delta": {"reasoning_content": reasoning}, "index": 0, "finish_reason": None}
            ],
        }
        return sse_line(chunk)

    def record_partial_usage() -> PartialUsage | None:
        """沒完成的一輪照記（3b 裁定 6；估計標記只進日誌與畫面事件）；失敗不蓋掉取消。"""
        try:
            partial = adapter.partial_usage(state)
            if not isinstance(partial, PartialUsage):
                return None
            accumulate_token_usage(identity, provider, partial.usage, model=usage_model)
            run_usage.add(partial.usage, partial.total_input)
            run_usage.estimated = run_usage.estimated or partial.estimated
        except Exception:
            logger.exception("Unfinished round usage could not be recorded")
            return None
        logger.warning("Unfinished or unreported round usage for %s (estimated=%s): %s",
                       usage_model, partial.estimated, partial.usage)
        return partial

    async def fail_round(
        error: RoundError, *, booked: bool = False, ended_by: str | None = None
    ) -> AsyncGenerator[str]:
        """這一輪失敗：通知、入帳（``booked`` 是已經記過）、收尾。

        UI 由 producer 標失敗，其他路徑把訊息當回覆。``ended_by``＝改記成可以按「繼續」的停下；
        hook 仍收到原本的錯誤名稱（ADR-0373）。
        """
        error_type = ended_by or error.error_type
        notify_stop_failure(context, retry.stop_failure_type(error.error_type),
                            error.user_message)
        context["model_failed"] = True
        context["model_error_type"] = error_type
        partial = None if booked else record_partial_usage()
        if (partial is not None or (booked and run_usage.totals)
                ) and adapter.emits_usage_event(state):
            estimated = run_usage.estimated if partial is None else partial.estimated
            yield sse_line(token_usage_event(run_usage.total_tokens, run_usage.cost_usd,
                                             estimated=estimated))
        for _line in interjection_finish():
            yield _line
        for _line in _spend_lines(context):  # 最後的數字先到，畫面才和「已到上限」對得上
            yield _line
        if context.get("ui_authorized") is True:
            yield sse_line(generation_failure_event(
                error_type, _failure_detail_for_viewer(context, error)))
            raise UiGenerationStopped("error")
        failure_text = SNS_FAILURE_NOTICE if context.get("sns_source") else error.user_message
        # 一律記下（舊串流存檔靠它把失敗句從存下的文字拿掉，ADR-0323）。子代理的失敗由派工端用
        # 固定說法交回（ADR-0318）；呼叫端要自己送時不混進回覆文字（ADR-0322）
        context["model_failure_text"] = failure_text
        if not context.get("caller_sends_failure_text") and not context.get("subagent_run"):
            yield yield_delta(failure_text)
        yield "data: [DONE]\n\n"

    try:
        while True:
            # 硬中斷：使用者按停 → 在呼叫 LLM 前就停（**刻意不發遙測**，凍結語意）
            # 不只看旗標：同一段對話的下一則訊息會清掉它，心跳照樣要認得自己被停止過
            if should_stop(context):
                async for _line in _stopped_lines(context, interjection_finish()):
                    yield _line
                yield "data: [DONE]\n\n"
                return

            sent = _Sent()  # 送出這一步；忙線與暫時的失敗在裡面等完重送
            async with aclosing(_send_step(space, sent, urgent, take_urgent=take_urgent,
                                           record_partial=record_partial_usage)) as lines:
                async for _line in lines:
                    yield _line
            if sent.stopped:
                continue
            raw, interrupted = sent.raw, sent.interrupted
            if interrupted is not None:
                # 第 4b 段：不是錯誤也不是按停——不重試、不拋 UiGenerationStopped、不算一步；
                # 半截內容（沒有解析）全部丟掉，取出的插話接上去馬上送下一輪
                if interrupted.started:
                    record_partial_usage()
                    yield sse_line(round_interrupted_by_user_event(step=tool_step))
                if not sent.urgent_items:  # 訊號和佇列對不上：這一回合不再理會訊號（防空轉）
                    urgent = None
                deliver(sent.urgent_items, interrupted=True)  # 打斷的範本（不是工具執行期間）
                continue
            if isinstance(raw, RoundError):
                pause = _pause_code(context, raw)
                if cont.can_fall_back(raw, pause):
                    # 接續那次失敗：前面寫好的照正常結束，不為了接續去清理或整理（ADR-0373）
                    if raw is not STUCK_ROUND:
                        record_partial_usage()
                    turn, final_raw = cont.fall_back(raw, usage_model)
                    break
                outcome = _Recovery()  # 圖、較早的工具結果或內容換掉，再送一次
                async for _line in _recover(space, raw, outcome,
                                            record_partial=record_partial_usage):
                    yield _line
                if outcome.go_on:
                    continue
                async for _line in fail_round(raw, booked=_never_sent(raw),
                                              ended_by=pause):
                    yield _line
                return
            upstream_gen_s += sent.upstream_s  # C4：本輪上游耗時入帳（不含等待）

            turn = adapter.parse_round(state, raw)
            # 每輪 parse 後就入帳（ADR-0244）：下方成本閘看得到本次 run 正在花的錢。
            # 同步寫檔＝讀改寫之間不讓出事件迴圈，同行程的並行 run 不互蓋。
            round_usage, round_input, round_output = adapter.extract_usage(state, raw)
            if round_usage:
                accumulate_token_usage(identity, provider, round_usage, model=usage_model)
                run_usage.add(round_usage, round_input)
                run_usage.book_unreported(None, state, turn, reported=round_usage)
            else:  # 串流完成卻沒回報用量：照裁定 6 估算，不靜默不入帳（裁定 5）
                partial = record_partial_usage()
                run_usage.book_unreported(partial, state, turn)
                round_input, round_output = _estimated_size(partial)
            # 沒有回覆、或讀到上限被切斷：用量照記，插話算沒送到，半截回覆不顯示也不執行
            failure = _failed_round(adapter, state, raw, turn, provider)
            if failure is not None:
                if cont.last is not None:  # 用量上面已經記過
                    turn, final_raw = cont.fall_back(failure, usage_model)
                    break
                outcome = _Recovery()
                async for _line in _recover(space, failure, outcome, record_partial=None):
                    yield _line
                if outcome.go_on:
                    continue
                async for _line in fail_round(failure, booked=True):
                    yield _line
                return
            cont.last = None
            room.reported(round_input, round_output)
            # 插話：下一輪送出成功才算送達；urgent 的 tool_choice=none 只維持這一輪
            if interjection_round is not None:
                for _line in interjection_round.delivered():
                    yield _line
            if restore_tool_choice is not None:
                restore_tool_choice()
                restore_tool_choice = None
            if turn.empty:
                final_raw = raw
                break

            # 思考先於正文發射（時序＝模型實際產出順序，ADR-0152）；逐段＝保真
            # claude 多 thinking block 的 chunk 邊界（openai 單段、gemini 無）。
            for _reasoning_part in turn.reasoning_parts:
                yield yield_reasoning_delta(_reasoning_part)

            # 即時輸出本輪的文字內容（逐段＝保真各方言 chunk 邊界）
            for _text_part in turn.text_parts:
                yield yield_delta(_text_part)

            # 中斷：使用者按停 → 不再執行工具、不再續呼下一輪（發遙測收尾）
            # 讓人先只在還有工具要跑時才算：已經寫完的是做完，不是做到一半
            if should_stop(context, more=bool(turn.tool_calls) and not wrapping_up):
                async for _line in _stopped_lines(context, interjection_finish()):
                    yield _line
                final_raw = raw
                break

            await follow_permit(context)  # 一次模型呼叫可能很久：先重查，輪數與金額才照現在的
            if not turn.tool_calls:
                cont_lines, go_on = _continue_after_cut(
                    space, cont, turn, raw, wrapping_up=wrapping_up, allow_react=allow_react)
                for _line in cont_lines:
                    yield _line
                if go_on:
                    continue
                turn = cont.whole(turn)
                # 方言介入點（gemini Honesty Guard，拍板 K2＝維持 gemini-only）：
                # 回 MidLoopAction＝yield 警告後重入迴圈（注入矯正輪）。
                hook = adapter.mid_loop_hook(state, turn, actually_used_tools, allow_react)
                if hook is not None:
                    for _notice in hook.notices:
                        yield sse_line(_notice)
                    cont.forget()
                    continue
                # ADR-0146：純文字＝回合結束（nudge 自主續圈已移除——與主流
                # harness 一致；心跳的多回合由 pulse_count 與模型自覺承擔）。
                final_raw = raw
                break

            cont.forget()
            # ADR-0146：收尾輪（tool_choice=none）若模型仍吐出工具調用，
            # 一律忽略並以本輪文字作結（防禦性，杜絕收尾迴圈）。
            if wrapping_up:
                final_raw = raw
                break

            # 工具輪預算閘：每輪（一次含工具的模型回合）扣 1；成本閘與降級同點檢查（ADR-0366）
            budget_lines, reason = _round_budget(identity, request_id, context, lapse_watch)
            for _line in budget_lines:
                yield _line
            if reason is not None:
                adapter.build_denied_turn(state, turn, reason)
                adapter.set_tool_choice(state, "none")
                wrapping_up = True
                continue

            adapter.append_assistant_turn(state, turn)
            cut_off = _cut_off_call(adapter, state, raw, turn)  # 寫到上限被切斷的那一個不執行

            event_queue: asyncio.Queue = asyncio.Queue()
            execution_tasks = []
            boxes = [ToolImages(visible=sent_images.visible) for _ in turn.tool_calls]
            handed: list[list[str]] = [[] for _ in turn.tool_calls]  # 接上的通知，清掉時留著
            for tc, images, notices in zip(turn.tool_calls, boxes, handed, strict=True):
                task = asyncio.create_task(_run_call(
                    tool_executor.execute_to_queue, tc, event_queue, request_id, context,
                    cut_off=tc is cut_off, used=actually_used_tools, images=images,
                    notices=notices,
                ))
                task.add_done_callback(event_queue.put_nowait)  # 結束記號（``_next_event``）
                execution_tasks.append((tc.id, tc.name, task, _tied_to_the_turn(tc.name, tc.args)))

            try:
                # 監聽事件佇列並轉發
                running = {task for _id, _name, task, _tied in execution_tasks}
                while (event := await _next_event(event_queue, running)) is not None:
                    # 工具的小提示也只是事件，不接進回覆文字（ADR-0322 PR 2b）；子代理只收文字，
                    # 事件不會擠掉它的結論。結果與工具例外蓋上轉發時間＝完成時間
                    # （chat-readability A2）
                    yield sse_line(stamp_finished_at(event, int(get_current_epoch() * 1000)))

                # 收集結果並回報給模型
                results = await _collect_results(execution_tasks, boxes, handed)
            finally:
                _cancel_turn_bound_tools(execution_tasks, context)
            # 開發者通道的最近工具失敗（ADR-0335）：不看開關、自己接住例外
            record_tool_outcomes(context, turn.tool_calls, results)
            sent_images.add(await adapter.append_tool_results(state, results))
            room.add_step(results)
            # 問使用者問題沒等到回答：這一輪到此為止，不再呼叫模型（沒回覆不算同意）
            ask_stop = ask_user_stop_text(context, executed_tools(actually_used_tools))
            if ask_stop is not None:
                yield yield_delta(ask_stop)
                final_raw = raw
                break
            async for _line in _make_room(space):  # 太多就清掉較早的、再不夠就整理
                yield _line
            # 取出點（ADR-0249 裁定 4）：工具結果寫回之後、進下一輪之前；不在迴圈頂端、
            # 不在重試迴圈裡（重試會重複附加）
            tool_step += 1
            if interjection_round is not None:  # urgent 的 tool_choice 見 deliver（裁定 5）
                deliver(interjection_round.drain(step=tool_step))
            continue
    finally:
        rhythm_service.forget_lapse(request_id)
        await adapter.close(state)
        await flush_permit(context)

    for _line in interjection_finish():  # 回合結束：還沒送達的回給前端（[DONE] 之前）
        yield _line

    # 3b-U5a：截斷、拒答、安全過濾照實回報；拒答與安全過濾另給一則可讀提示。
    stop = _read_stop_reason(adapter, state, final_raw)
    context["final_stop_reason"] = stop  # 子代理據此認出最後一輪被切斷（ADR-0254 修訂）
    for _line in _closing_lines(stop, turn, context):
        yield _line

    # === [防幻覺打臉機制 (Guard Service)] ===
    for _line in await _guard_notice_lines(
        allow_react, _final_text(space, cont, final_raw), actually_used_tools, tool_registry,
        memory_tool_registry, protocol_manager, context,
    ):
        yield _line

    # ADR-0292：Stop hook 在背景執行，回覆不等它
    schedule_stop_hooks(context, lambda: _final_text(space, cont, final_raw))

    t3 = get_current_epoch()
    gen_time = upstream_gen_s  # C4：Σ上游耗時

    latency_info = {
        "request_id": request_id,
        "total_ms": int((t3 - t0) * 1000),
        "local_ms": int((t1 - t0) * 1000),
        "pure_gen_ms": int(gen_time * 1000),
    }

    if run_usage.totals:
        # 用量已逐輪入帳。稽核 CSV 每次 run 一列；token 與 cost_usd 為整次 run 加總（含快取，A5）。
        log_usage_audit(identity, request_id, provider, latency_info, run_usage.totals,
                        model=usage_model, cost_usd=run_usage.cost_usd)
        if adapter.emits_usage_event(state):
            # P3：整次 run 的 token 用量＋估算成本（含快取；活動列即時顯示資源耗費）。
            # ADR-0092 Phase B：context 占用用最後一輪的總輸入（分解 v1 僅 Claude＝該家
            # 事件另附完整 context_breakdown，餘家事件形狀凍結不變）。
            _bd = compute_context_breakdown(
                *adapter.context_breakdown_args(state), usage_model, run_usage.last_input
            )
            _usage_extras: dict[str, Any] = {"usage_pct": _bd["usage_pct"]}
            if adapter.emits_context_breakdown:
                _usage_extras["context_breakdown"] = _bd
            yield sse_line(
                token_usage_event(
                    run_usage.total_tokens,
                    run_usage.cost_usd,
                    **_usage_extras,
                    estimated=run_usage.estimated,
                )
            )

    # 發送遙測
    yield sse_line({"type": "touka_status", "telemetry": latency_info})

    terminal = adapter.finalize(state, final_raw, request_id, latency_info)
    if terminal.get("choices"):  # OpenAI 形狀才有；Claude native egress 不動
        terminal["choices"][0]["finish_reason"] = _FINISH_REASONS.get(stop, "stop")
    yield sse_line(terminal)
    yield "data: [DONE]\n\n"
