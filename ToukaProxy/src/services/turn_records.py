"""一則回覆的完整紀錄（ADR-0382）：步驟、思考、附上的檔、子代理的全文，截短之前存一份.

- 接在 ``ToolStepCollector`` 截短之前，讀同一批事件；網頁、舊串流、心跳、社群機器人與子代理共用。
- 工具做完就交給背景寫：遮金鑰與壓縮在自己的幾條執行緒裡（``PACK_WORKERS``；很多則同時收尾時
  不佔用整個 Touka 共用的），寫資料庫一次一批。聊天不等它；只有收尾時等最後幾筆
  （``SETTLE_SECONDS``），才知道要不要在那則回覆標「可能沒有存齊」（禁令 59）。等不到的照樣在背景
  寫完，關機時也先寫完手上的。
- 出什麼錯都只記 log 與那個標記，不往外丟：紀錄壞了，聊天照常。
- 無痕、沒有對話（IDE、社群群聊）的不記：``start_records`` 回 None。
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, Final

from src.utils import turn_records_db
from src.utils.async_db import get_db_path, guarded_db, session_generation
from src.utils.command_output_buffer import CommandOutput
from src.utils.secrets import SecretScanIncompleteError
from src.utils.step_redaction import SCAN_FAILED_NOTE
from src.utils.task_utils import spawn_logged
from src.utils.text_position import sse_reasoning_delta
from src.utils.time_utils import get_current_epoch_ms, get_monotonic_ms
from src.utils.tool_events import (
    TOOL_APPROVAL_REQUEST,
    TOOL_ERROR,
    TOOL_RESULT,
    TOOL_START,
    TOOL_STREAM,
)
from src.utils.turn_notices import NOTICE_RECORD_NOT_KEPT, RECORD_NOT_KEPT_TEXT, turn_notice_event
from src.utils.turn_record_body import label, pack, sent_files
from src.utils.turn_records_db import TurnRecord

if TYPE_CHECKING:
    from collections.abc import Mapping, MutableMapping, Sequence

    from src.adapters.schemas import AnthropicRequest, OpenAIChatRequest
    from src.models.session_persistence import PersistedStreamAdmission
    from src.utils.tool_step_collector import ToolStepCollector

logger = logging.getLogger(__name__)

TURN_RECORDS_KEY: Final = "turn_records"  # ctx 裡這一輪的紀錄；子代理從父 ctx 拿到同一個
# 開始時對話還沒建立（舊串流）：建立之後它是第幾代，寫進去時照這個核對
AWAITED_GENERATION_KEY: Final = "turn_records_generation"
SETTLE_SECONDS: Final = 5  # 收尾時每一批最多等多久，再久就先說可能沒存齊：不讓這一則晚很久才結束
WRITE_EVERY_MS: Final = 1000  # 處理了這麼久就先把好的寫進去，不讓一筆很慢的拖住（或拖掉）整批
MAX_REPLY_BYTES: Final = 200 * 1024 * 1024  # 一則回覆（含它派的子代理）最多存多少，壓縮前
MIN_FREE_BYTES: Final = 1024 * 1024 * 1024  # 硬碟剩不到這麼多就不寫，留給對話本身
PACK_WORKERS: Final = 2  # 一則很大的在處理時，別則不用等它；再多也不會快（搶 GIL），只會拖慢聊天
_pack_pool = ThreadPoolExecutor(PACK_WORKERS, thread_name_prefix="turn-records")

type _Waiting = tuple[TurnRecord, dict[str, Any]]


class _Shelf:
    """一則回覆共用的寫入：照順序遮蔽、壓縮、寫進資料庫；同時只有一個在寫."""

    def __init__(self, session_id: str, generation: int) -> None:
        self.failed = False
        self._session_id = session_id
        self._generation = generation  # 只寫進這一代的對話
        self._waiting: list[_Waiting] = []
        self._task: asyncio.Task[None] | None = None
        self._bytes = 0

    def put(self, record: TurnRecord, fields: dict[str, Any]) -> None:
        self._waiting.append((record, fields))
        if self._task is None or self._task.done():
            self._start()

    def _start(self) -> None:
        self._task = spawn_logged(self._write(), "turn-records")

    async def _write(self) -> None:
        batch, self._waiting = deque(self._waiting), []
        work = asyncio.create_task(self._store(batch))
        try:
            await asyncio.shield(work)
        except asyncio.CancelledError:  # 關機：先寫完手上的；再取消一次才真的停
            await work
        if self._waiting:
            self._start()

    async def _store(self, batch: deque[_Waiting]) -> None:
        loop = asyncio.get_running_loop()
        try:
            while batch:
                ready = await loop.run_in_executor(_pack_pool, self._packed, batch)
                if not ready:  # 剩下的都處理不成，``_packed`` 已經說了
                    return
                async with guarded_db() as db:
                    if await turn_records_db.add(db, ready):
                        self._check_same_session()  # 這時已經有寫入鎖，不會剛好又被重建
                        await db.commit()
                    elif session_generation(self._session_id) < self._generation:
                        self.failed = True  # 對話還沒建立：之後建好了，這幾筆也補不回來
                    else:
                        return  # 對話刪掉了：後面的也不用處理，不算沒存齊
        except asyncio.CancelledError as exc:
            self.lost(exc)
            raise
        except Exception as exc:
            self.lost(exc)

    def lost(self, exc: BaseException) -> None:
        """只記例外的種類：訊息可能帶內容."""
        self.failed = True
        logger.warning("A full record may be incomplete (%s)", type(exc).__name__)

    def _check_same_session(self) -> None:
        """重置後頻道會用同一個編號重建：舊的背景子代理晚交來的不寫進新的那一段."""
        if session_generation(self._session_id) != self._generation:
            raise LookupError

    def _packed(self, batch: deque[_Waiting]) -> list[TurnRecord]:
        """從 ``batch`` 拿出來處理，到 ``WRITE_EVERY_MS`` 為止；至少處理一筆."""
        ready: list[TurnRecord] = []
        started = get_monotonic_ms()
        while batch and (not ready or get_monotonic_ms() - started < WRITE_EVERY_MS):
            record, fields = batch.popleft()
            try:
                self._check_room()
                body, size, whole = pack(fields)
                kept = record._replace(
                    run_id=label(record.run_id), call_id=label(record.call_id),
                    name=label(record.name), size=size, body=body,
                )  # fmt: skip
            except Exception as exc:
                self.lost(exc)
                continue
            if not whole or SCAN_FAILED_NOTE in (kept.run_id, kept.call_id, kept.name):
                self.lost(SecretScanIncompleteError())
            # 編號是網頁給的，沒有長度上限：一起算
            self._bytes += size + len(record.session_id) + len(record.node_id)
            ready.append(kept)
        return ready

    def _check_room(self) -> None:
        free = shutil.disk_usage(get_db_path().parent).free
        if self._bytes > MAX_REPLY_BYTES or free < MIN_FREE_BYTES:
            raise OSError

    async def settle(self) -> None:
        """等目前為止的都寫完；太久就先標「可能沒有存齊」，剩下的背景照樣寫."""
        for _ in range(2):  # 正在寫的那批，和排在它後面的那批；背景子代理之後交來的不等
            if self._task is None or self._task.done():
                return
            _done, late = await asyncio.wait([self._task], timeout=SETTLE_SECONDS)
            if late:
                self.lost(TimeoutError())
                return


class TurnRecorder:
    """收一則回覆（或它派的一個子代理）的事件；``node_id`` 是這則回覆在對話裡的編號."""

    def __init__(self, session_id: str, node_id: str, run_id: str | None, shelf: _Shelf) -> None:
        self.node_id = node_id
        self._session_id = session_id
        self._run_id = run_id
        self._shelf = shelf
        self._open: dict[str, dict[str, Any]] = {}
        self._thinking: list[str] = []
        self._files: tuple[str, str] | None = None  # （他那一則, 附上的檔），還沒交出去

    def for_run(self, run_id: str | None) -> TurnRecorder | None:
        """它派的子代理：記在同一則底下、共用同一個寫入；沒有編號的不記."""
        if not run_id:
            return None
        return TurnRecorder(self._session_id, self.node_id, run_id, self._shelf)

    def keep_sent_files(
        self, node_id: str, session: Mapping[str, Any], messages: Sequence[Any]
    ) -> None:
        """記下他這一則（``session`` 裡的 ``node_id``）附的 ``@檔案``；第一個事件來了才寫."""
        try:
            node = session["messages"]["messages"].get(node_id)
            sent = [message.content for message in messages if message.role == "user"]
            if not (sent and node and node.get("role") == "user"):
                return
            if text := sent_files(sent[-1], node):
                self._files = (node_id, text)
        except Exception as exc:
            self._shelf.lost(exc)

    def feed(self, event: dict[str, Any]) -> None:
        """讀一個串流事件；出什麼錯都不影響這一輪."""
        try:
            self._take(event)
        except Exception as exc:
            self._shelf.lost(exc)

    def _take(self, event: dict[str, Any]) -> None:
        if self._files is not None:
            (node_id, text), self._files = self._files, None
            self._put("file", {"text": text}, node_id=node_id)
        if thought := sse_reasoning_delta(event):
            self._thinking.append(thought)
            return
        kind = event.get("type")
        call_id = str(event.get("call_id") or event.get("id") or "")  # 核准卡的 id 是卡的編號
        if kind in (TOOL_START, TOOL_APPROVAL_REQUEST):
            self._end_thinking()
            step = {"tool": event.get("tool"), "args": event.get("args")}
            if kind == TOOL_START or call_id not in self._open:  # 核准卡上的參數只有預覽
                self._open[call_id] = step
        elif kind == TOOL_STREAM and call_id in self._open:
            said = self._open[call_id].setdefault("said", CommandOutput())
            said.append(str(event.get("chunk") or ""))
        elif kind in (TOOL_RESULT, TOOL_ERROR):
            self._end_thinking()
            result = event.get("result") if kind == TOOL_RESULT else event.get("message")
            status = event.get("status") if kind == TOOL_RESULT else "error"
            self._step(call_id, {"tool": event.get("tool")}, status=status, result=result)

    def _step(self, call_id: str, default: dict[str, Any], **ending: Any) -> None:
        step = self._open.pop(call_id, default)
        step.pop("said", None)
        name = str(step.pop("tool", None) or "")
        self._put("step", {**step, **ending}, call_id=call_id, name=name)

    def _end_thinking(self) -> None:
        if self._thinking:
            text, self._thinking = "".join(self._thinking), []
            self._put("thinking", {"text": text})

    def _put(
        self,
        kind: str,
        fields: dict[str, Any],
        *,
        node_id: str | None = None,
        call_id: str | None = None,
        name: str | None = None,
    ) -> None:
        record = TurnRecord(
            self._session_id, node_id or self.node_id, kind, self._run_id, call_id, name,
            get_current_epoch_ms(), 0, b"",
        )  # fmt: skip
        self._shelf.put(record, fields)

    def seal(self, report: str | None = None) -> None:
        """不會再有事件了：最後一段思考、沒等到結果的步驟（附上已經印出來的）也交出去.

        ``report`` 是子代理交回的全文。和 ``feed`` 一樣，出什麼錯都不往外丟。
        """
        try:
            self._end_thinking()
            for call_id, step in list(self._open.items()):
                said = step.get("said")
                self._step(call_id, {}, status="unfinished", result=said.text() if said else None)
            if report is not None:
                self._put("report", {"text": report})
        except Exception as exc:
            self._shelf.lost(exc)

    async def close(self) -> dict[str, Any] | None:
        """收尾：等寫完；可能沒存齊時回一則小提示事件."""
        self.seal()
        await self._shelf.settle()
        if not self._shelf.failed:
            return None
        return turn_notice_event(NOTICE_RECORD_NOT_KEPT, RECORD_NOT_KEPT_TEXT)


def start_records(
    ctx: MutableMapping[str, Any], session_id: str | None, node_id: str
) -> TurnRecorder | None:
    """開始記一則回覆，放進 ``ctx`` 給子代理；無痕、沒有對話的不記（也蓋掉前一則的）."""
    recorder = None
    if session_id and not ctx.get("incognito"):
        generation = ctx.get(AWAITED_GENERATION_KEY, session_generation(session_id))
        recorder = TurnRecorder(session_id, node_id, None, _Shelf(session_id, generation))
    ctx[TURN_RECORDS_KEY] = recorder
    return recorder


def start_web_records(
    ctx: MutableMapping[str, Any],
    request: OpenAIChatRequest | AnthropicRequest,
    admission: PersistedStreamAdmission,
    session: Mapping[str, Any],
) -> None:
    """網頁的一輪，核對過對話之後叫；``@檔案`` 只有這時候分得出來，之後會往同一則加別的字."""
    records = start_records(ctx, request.session_id, admission.assistant_node_id)
    if records is not None:
        records.keep_sent_files(admission.user_parent_id, session, request.messages)


def records_for_run(ctx: Any, run_id: str | None) -> TurnRecorder | None:
    """派出子代理時：這一輪有在記才記它."""
    recorder = ctx.get(TURN_RECORDS_KEY)
    return recorder.for_run(run_id) if isinstance(recorder, TurnRecorder) else None


def seal_records(steps: ToolStepCollector, report: str | None = None) -> None:
    """被取消的一輪、結束的子代理（``report`` 是它交回的全文）：剩下的都交出去，不等寫完."""
    if isinstance(steps.records, TurnRecorder):
        steps.records.seal(report)


async def close_records(steps: ToolStepCollector) -> dict[str, Any] | None:
    """一則回覆收尾，在組節點欄位之前叫；沒寫成的小提示放進步驟欄位，也回傳給有畫面的送出去."""
    event = await steps.records.close() if isinstance(steps.records, TurnRecorder) else None
    if event is not None:
        steps.feed(event)
    return event
