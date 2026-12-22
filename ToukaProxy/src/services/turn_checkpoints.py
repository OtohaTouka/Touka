"""回合存檔點（A1，ADR-0364）：網頁持久對話的一輪做到一半，Touka 重開時留得下來.

- 一輪開始時（``admit_ui_stream`` 的同一個交易）建一列；開始生成時標 ``began``；工具步驟的邊界、
  以及至少每 30 秒寫一次到目前的文字與步驟（和正式存檔同一份欄位，遮蔽與上限一樣），另帶這一代
  已送達的插話。寫入失敗只記 log。
- 正常存檔在同一個交易刪；完成但沒存成、按停止、被取代、對話被刪後晚到的都另外刪。生成失敗時後端
  存失敗那則（同一個交易刪）；系統結束（孤兒清掃、片段上限）時在背景存失敗那則。
- 關機（這一輪還在跑時被取消）：最多等 2 秒寫最後一次，列留著；重開時 ``merge_interrupted_turns``
  合併成標了 ``interrupted`` 的失敗回覆，記在「上次未完成」（只在記憶體，只給請求者本人看）。

存取一律經 ``SessionService``；這裡不開資料庫連線。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Literal

from src.services.authorization_gateway import can_access_session
from src.services.interjection_queue import interjection_queue
from src.utils.async_db import SessionPersistenceError, session_service
from src.utils.interrupted_turn import step_counts
from src.utils.task_utils import spawn_logged
from src.utils.text_position import utf16_len
from src.utils.time_utils import get_current_epoch

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from src.models.identity import AgentIdentity
    from src.services.stream_buffer_service import StreamEntry
    from src.utils.async_db import AfterWrite
    from src.utils.tool_step_collector import ToolStepCollector

logger = logging.getLogger(__name__)

CHECKPOINT_EVERY_SECONDS: Final = 30
LAST_WRITE_SECONDS: Final = 2
_MS_PER_SECOND: Final = 1000

type TurnEnding = Literal["running", "stopped", "system"]
# 從外面結束這一輪的狀態（StreamEntry.terminated）→ 怎麼收；沒有就是關機或其他外部取消
_ENDINGS: Final[dict[str, TurnEnding]] = {"cancelled": "stopped", "error": "system"}


@dataclass(frozen=True)
class InterruptedTurn:
    """重開時合併回對話的一輪（只在記憶體；重開兩次就不見，節點上的標記還在）."""

    session_id: str
    assistant_node_id: str
    requester_id: str
    agent: str | None  # 綁的靈魂（存檔原文）
    started_at: int  # epoch 毫秒
    steps_done: int
    steps_unknown: int


_interrupted: dict[str, InterruptedTurn] = {}


class TurnCheckpoint:
    """一輪的存檔點；``turn_checkpoint`` 沒有 token 時給 ``NO_CHECKPOINT``（什麼都不做）."""

    def __init__(
        self, session_id: str, assistant_node_id: str, token: str, entry: StreamEntry
    ) -> None:
        """記下這一輪的對話、助理節點、token 與串流."""
        self._session_id = session_id
        self._node_id = assistant_node_id
        self._token = token
        self._entry = entry
        self._version = 0
        self._written_at = get_current_epoch()
        self._delivered: list[dict[str, Any]] = []

    async def begin(self) -> None:
        """基底驗過、開始生成：沒開始的列重開時直接丟."""
        self._written_at = get_current_epoch()
        await session_service.mark_turn_began(self._session_id, self._node_id, self._token)

    async def progress(self, content: str, steps: ToolStepCollector) -> None:
        """工具邊界，或距離上次寫入 30 秒以上，才寫."""
        now = get_current_epoch()
        if steps.version == self._version and now - self._written_at < CHECKPOINT_EVERY_SECONDS:
            return
        self._version, self._written_at = steps.version, now
        await self._save(content, steps)

    def ending(self) -> TurnEnding:
        """這一輪被取消時怎麼收：停止、取代、刪除→刪；系統結束→存失敗那則；其餘（關機）→留."""
        return _ENDINGS.get(self._entry.terminated or "", "running")

    def delete_with_save(self) -> AfterWrite | None:
        """給這一輪的存檔：同一個交易刪列."""
        return session_service.turn_checkpoint_after_write(
            self._session_id, self._node_id, self._token
        )

    async def discard(self) -> None:
        """刪掉這一輪的列（token 不同就不動）."""
        await session_service.discard_turn_checkpoint(self._session_id, self._node_id, self._token)

    async def end_abruptly(
        self,
        ending: TurnEnding,
        content: str,
        steps: ToolStepCollector,
        save_failed: Callable[[], Awaitable[object]],
    ) -> None:
        """被取消時收尾；系統結束與停止在背景做，這時這個 task 可能已經被取消."""
        if ending == "running":
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._save(content, steps), LAST_WRITE_SECONDS)
            return
        spawn_logged(
            save_failed() if ending == "system" else self.discard(),
            f"turn-checkpoint:{self._session_id}",
        )

    async def _save(self, content: str, steps: ToolStepCollector) -> None:
        fields = steps.node_fields(text_length=utf16_len(content))
        # ADR-0249：插話存在助理節點；串流結束時佇列會清掉，所以留著上次讀到的
        self._delivered = [
            item.model_dump(mode="json")
            for item in interjection_queue.list_items(self._session_id, self._entry.stream_id)
            if item.status == "delivered"
        ] or self._delivered
        if self._delivered:
            fields["interjections"] = self._delivered
        await session_service.save_turn_progress(
            self._session_id, self._node_id, self._token, content, fields
        )


class _NoCheckpoint(TurnCheckpoint):
    """無痕、沒建成存檔點的一輪：什麼都不做."""

    def __init__(self) -> None:
        pass

    async def begin(self) -> None:
        return

    async def progress(self, content: str, steps: ToolStepCollector) -> None: ...

    def ending(self) -> TurnEnding:
        return "stopped"

    def delete_with_save(self) -> AfterWrite | None:
        return None

    async def discard(self) -> None:
        return

    async def end_abruptly(
        self,
        ending: TurnEnding,
        content: str,
        steps: ToolStepCollector,
        save_failed: Callable[[], Awaitable[object]],
    ) -> None: ...


NO_CHECKPOINT: Final[TurnCheckpoint] = _NoCheckpoint()


def turn_checkpoint(
    session_id: str, assistant_node_id: str, entry: StreamEntry, *, token: str | None
) -> TurnCheckpoint:
    """這一輪的存檔點；沒有 token（無痕、沒建成）給 ``NO_CHECKPOINT``."""
    if token is None:
        return NO_CHECKPOINT
    return TurnCheckpoint(session_id, assistant_node_id, token, entry)


async def merge_interrupted_turns() -> list[InterruptedTurn]:
    """啟動時（開始服務之前）把上次沒做完的一輪合併回對話；不丟例外.

    新的先合併；合併成功的記進「上次未完成」。重置、刪除的登記只在記憶體，這時一定是空的：
    重置在 sessions 那一步已刪掉的對話，列由觸發器一起刪；還沒刪到的對話照常合併。
    """
    merged: list[InterruptedTurn] = []
    try:
        rows = await session_service.turn_checkpoints()
    except Exception:
        logger.warning("Turn checkpoints could not be read; nothing merged", exc_info=True)
        return merged
    for row in rows:
        if not await session_service.merge_turn_checkpoint(row):
            continue
        done, unknown = step_counts((row.node_fields or {}).get("steps"))
        turn = InterruptedTurn(
            session_id=row.session_id,
            assistant_node_id=row.assistant_node_id,
            requester_id=row.requester_id,
            agent=row.agent_id,
            started_at=row.started_at,
            steps_done=done,
            steps_unknown=unknown,
        )
        _interrupted[row.session_id] = turn
        merged.append(turn)
    if merged:
        logger.warning("Merged %d turn(s) cut off by the last restart.", len(merged))
    return merged


def interrupted_turn(session_id: str) -> InterruptedTurn | None:
    """這段對話上一輪被重開打斷（還沒開新的一輪）；沒有回 None."""
    return _interrupted.get(session_id)


def forget_interrupted_turn(session_id: str) -> None:
    """這段對話開了新的一輪：「上次未完成」不再列."""
    _interrupted.pop(session_id, None)


async def interrupted_turns_for(identity: AgentIdentity) -> list[dict[str, Any]]:
    """給 ``/stats`` 的 ``interrupted_runs``：只有那一輪的請求者本人、現在還看得到那段對話才列.

    對話已刪就從記憶體清掉；失去存取或讀不到時不列（讀不到不放寬，ADR-0367）。不帶內容與請求者。
    """
    runs: list[dict[str, Any]] = []
    if not identity.is_human:
        return runs
    for turn in list(_interrupted.values()):  # 迴圈裡會清掉已刪的，走複本
        if turn.requester_id != identity.agent_id:
            continue
        try:
            binding = await session_service.session_binding(turn.session_id)
        except SessionPersistenceError:
            continue
        if binding is None:
            forget_interrupted_turn(turn.session_id)
            continue
        if not can_access_session(identity, binding.agent_id, binding.owner_user_id):
            continue
        runs.append(
            {
                "kind": "turn",
                "session_id": turn.session_id,
                "agent": turn.agent,
                "started_at": turn.started_at / _MS_PER_SECOND,
                "steps_unknown": turn.steps_unknown,
            }
        )
    return runs
