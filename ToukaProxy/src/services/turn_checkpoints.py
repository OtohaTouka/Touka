"""回合存檔點（A1，ADR-0364）：網頁持久對話的一輪或心跳的一個脈衝沒走完，也留得下來.

- 一輪開始時（網頁在 ``admit_ui_stream`` 的同一個交易，心跳在 ``pulse_checkpoint``）建一列；開始生成
  時標 ``began``；工具步驟的邊界、以及至少每 30 秒寫一次到目前的文字與步驟（和正式存檔同一份欄位，
  遮蔽與上限一樣），另帶這一代的插話。寫入失敗只記 log。
- 那一則存進對話時，不論誰存的，在同一個交易刪（``turn_checkpoints_db.follow_save``）；沒有東西
  可存的另外刪。生成失敗、系統結束由 dispatcher 存失敗那則（ADR-0372）。
- 結束了但沒進對話（按停止時畫面沒存、版本對不上、資料庫忙）：內容定稿留在列裡，過
  ``LATE_SAVE_SECONDS`` 還沒有人存就由後端接回。心跳的不等：對話一空下來就接（ADR-0393）。
- 關機（這一輪還在跑時被取消）：最多等 2 秒寫最後一次，列留著；重開時 ``merge_interrupted_turns``
  合併成標了 ``interrupted`` 的失敗回覆，記在「上次未完成」（只在記憶體，只給請求者本人看）。

存取一律經 ``SessionService``；這裡不開資料庫連線。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, Final, Literal

from src.services import destructive_ops, recall_service
from src.services.activity_registry import activity_registry
from src.services.after_turn import Waiting, after_turn
from src.services.authorization_gateway import can_access_session
from src.services.interjection_queue import interjection_queue, interjections_to_keep
from src.services.stream_buffer_service import stream_buffer_service
from src.utils.async_db import SessionPersistenceError, session_service
from src.utils.interrupted_turn import step_counts, stopped_node_fields
from src.utils.task_utils import spawn_logged
from src.utils.text_position import utf16_len
from src.utils.time_utils import get_current_epoch
from src.utils.turn_checkpoints_db import SETTLED

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from src.models.identity import AgentIdentity
    from src.services.after_turn import Claim
    from src.services.stream_buffer_service import StreamEntry
    from src.utils.tool_step_collector import ToolStepCollector

logger = logging.getLogger(__name__)

CHECKPOINT_EVERY_SECONDS: Final = 30
LAST_WRITE_SECONDS: Final = 2
# 停止後等畫面自己存多久才由後端補存（畫面等停止確認最多 15 秒，剩下的留給存檔上傳，ADR-0387）
LATE_SAVE_SECONDS: Final = 60
_MS_PER_SECOND: Final = 1000

type TurnEnding = Literal["running", "stopped"]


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
        self, session_id: str, assistant_node_id: str, token: str, entry: StreamEntry | None = None
    ) -> None:
        """記下這一輪的對話、助理節點、token 與串流（心跳沒有串流緩衝）."""
        self._session_id = session_id
        self._node_id = assistant_node_id
        self._token = token
        self._entry = entry
        self._version = 0
        self._written_at = get_current_epoch()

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
        """這一輪被取消時怎麼收：停止、取代→等畫面存、沒存才補；其餘（關機）→留到重開."""
        stopped = self._entry is not None and self._entry.terminated == "cancelled"
        return "stopped" if stopped else "running"

    async def discard(self) -> None:
        """刪掉這一輪的列（token 不同就不動）."""
        await session_service.discard_turn_checkpoint(self._session_id, self._node_id, self._token)

    async def end_abruptly(
        self,
        ending: TurnEnding,
        content: str,
        steps: ToolStepCollector,
    ) -> None:
        """被取消時收尾；停止在背景做，這時這個 task 可能已經被取消."""
        if ending == "running":
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._save(content, steps), LAST_WRITE_SECONDS)
            return
        spawn_logged(self.keep_stopped(content, steps), f"turn-checkpoint:{self._session_id}")

    async def keep_stopped(self, content: str, steps: ToolStepCollector) -> None:
        """人按了停止：畫面通常自己存；它沒存成（關掉網頁、版本對不上）才由後端補存."""
        fields = steps.node_fields(text_length=utf16_len(content))
        await self.keep(content, stopped_node_fields(fields))

    async def keep(
        self, content: str, fields: dict[str, Any], *, next_for: AgentIdentity | None = None
    ) -> None:
        """這一輪結束了但還沒進對話：內容定稿，過一會兒還沒有人存就接回去.

        ``next_for``（心跳的靈魂）：對話一空下來就接，排在其他在等的前面；沒接成照舊等那一會兒。
        """
        settle = partial(self._write, content, {**fields, SETTLED: True})
        await settle()
        late = _save_late(self._session_id, self._token, settle)
        spawn_logged(late, f"late-save:{self._session_id}")
        since = next_for and destructive_ops.generation(next_for)
        if next_for is None or since is None:
            return

        async def start(_claim: Claim) -> None:
            await settle()
            await _put_back(self._session_id, self._token)

        after_turn.defer(
            Waiting(next_for, self._session_id, "graft", 0.0, since, start, lambda _reason: None)
        )

    async def _save(self, content: str, steps: ToolStepCollector) -> None:
        await self._write(content, steps.node_fields(text_length=utf16_len(content)))

    async def _write(self, content: str, fields: dict[str, Any]) -> None:
        if self._entry is not None:  # 串流結束時佇列清掉，清掉的那些留在 entry
            stream_id = self._entry.stream_id
            said = interjection_queue.list_items(self._session_id, stream_id)
            if kept := interjections_to_keep(said or self._entry.interjections):
                fields = {**fields, "interjections": kept}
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

    async def keep_stopped(self, content: str, steps: ToolStepCollector) -> None: ...

    async def keep(
        self, content: str, fields: dict[str, Any], *, next_for: AgentIdentity | None = None
    ) -> None: ...

    async def discard(self) -> None:
        return

    async def end_abruptly(
        self,
        ending: TurnEnding,
        content: str,
        steps: ToolStepCollector,
    ) -> None: ...


NO_CHECKPOINT: Final[TurnCheckpoint] = _NoCheckpoint()


def turn_checkpoint(
    session_id: str, assistant_node_id: str, entry: StreamEntry, *, token: str | None
) -> TurnCheckpoint:
    """這一輪的存檔點；沒有 token（無痕、沒建成）給 ``NO_CHECKPOINT``."""
    if token is None:
        return NO_CHECKPOINT
    return TurnCheckpoint(session_id, assistant_node_id, token, entry)


async def pulse_checkpoint(
    session_id: str, user_id: str | None, reply_id: str, identity: AgentIdentity
) -> TurnCheckpoint:
    """心跳一個脈衝的存檔點：和網頁同一張表、重開時同一套合併."""
    token = user_id and await session_service.open_pulse_checkpoint(
        session_id, user_id, reply_id, identity
    )
    return TurnCheckpoint(session_id, reply_id, token) if token else NO_CHECKPOINT


async def _put_back(session_id: str, token: str) -> bool:
    """接回定稿的那一則；存過了（列已經刪掉）也算好了，還不能接就回 ``False``."""
    try:
        rows = await session_service.turn_checkpoints()
    except Exception:
        logger.warning("Turn checkpoints could not be read; trying again", exc_info=True)
        return False
    row = next((row for row in rows if row.token == token), None)
    if row is None:
        return True
    # 還沒定稿的只有寫進度時的半截，接回去還會標成被重開打斷：不接，等下一次
    if SETTLED not in (row.node_fields or {}) or not await session_service.merge_turn_checkpoint(
        row
    ):
        return False
    activity_registry.record_finished(session_id, "late_save", row.agent_id)
    recall_service.after_change(session_id)
    return True


async def _save_late(session_id: str, token: str, settle: Callable[[], Awaitable[None]]) -> None:
    """等畫面先存；存過了（列已經刪掉）就結束，資料庫忙就等下一次。關機時被取消，重開時照樣接回."""
    while True:
        await asyncio.sleep(LATE_SAVE_SECONDS)
        await settle()  # 結束當下那次可能沒寫進去；列已經刪掉就不會寫回來
        # 這時接回會讓正在跑的那一輪或心跳存不進去
        if session_id in activity_registry.snapshot() or stream_buffer_service.is_busy(
            session_id, incognito=False
        ):
            continue
        if await _put_back(session_id, token):
            return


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
        if (row.node_fields or {}).get(SETTLED):  # 停止的、做完的：不是被重開打斷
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
        _interrupted.setdefault(row.session_id, turn)  # 同一段有兩列時，新的那則才在主線上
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
