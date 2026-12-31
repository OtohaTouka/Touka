"""對話忙的時候來的執行先排著，這一輪收尾之後才輪到（忙時延後，ADR-0393）.

只有登記與「有事件就看一下」：沒有計時器、輪詢或迴圈（守衛 ``test_after_turn_security``）。
每一種「忙」結束時呼叫 ``turn_ended``，少一種就會一直等下去；靈魂正在重置或刪除時先留著，
標記放開時再看。忙不忙的判斷在 ``main`` 啟動時綁進來，這裡不匯入串流緩衝、dispatcher 或前情維護
（會循環匯入）。

只在記憶體：Touka 重開時在等的就沒了。除了「結束了」和「標記放開」都只在事件迴圈上呼叫，不需要鎖。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import weakref
from contextvars import Context
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

from src.services import destructive_ops
from src.services.rhythm_service import rhythm_service
from src.utils.task_utils import spawn_logged
from src.utils.time_utils import get_current_epoch

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from src.models.identity import AgentIdentity
    from src.services.continuity_events import HeartbeatSkip

logger = logging.getLogger(__name__)

MAX_WAITING: Final = 8  # 一段對話最多幾筆，再多就當略過
SCHEDULE_WAIT_SECONDS: Final = 3600  # 定時的等更久就不跑（同 Heartbeat 的 misfire_grace_time）
# schedule 定時、once 一次性排程、manual 手動、rest 跑到一半讓人先時剩下的、graft 做到的接回去
WaitingKind = Literal["schedule", "once", "manual", "rest", "graft"]
_NEWEST_ONLY: Final = ("schedule", "manual")


@dataclass(eq=False)
class Claim:
    """佔住一段對話：決定要跑到登記為「在跑」之間；沒有人拿著就自己放掉."""

    session_id: str
    stops: int  # 佔住時這段對話被停止過幾次：之後變多就是按了停止（ADR-0292）


@dataclass(eq=False)
class Waiting:
    """一筆待辦；``dropped`` 收到略過的原因，靈魂被重置或對話被刪掉時是 ``None``."""

    soul: AgentIdentity
    session_id: str
    kind: WaitingKind
    asked_at: float  # 原本要跑的時間，決定先後
    since: int  # 入口當時的代數：之後被重置或刪除就不跑（ADR-0287）
    start: Callable[[Claim], Awaitable[None]]
    dropped: Callable[[HeartbeatSkip | None], None]
    key: str = ""  # 哪一個排程：編號；沒帶編號的（手動、舊 Heartbeat）用提示（ADR-0400）


def _outdated(item: Waiting) -> bool:
    """排進來之後靈魂被重置或刪除叫停過；只有標記的不算，可能還沒動手就擋下."""
    return destructive_ops.generation(item.soul) not in (None, item.since)


class AfterTurn:
    """每段對話在等的執行，和誰佔著哪段對話."""

    def __init__(self) -> None:
        self._busy: Callable[[AgentIdentity, str], bool] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._waiting: dict[str, list[Waiting]] = {}
        self._claims: weakref.WeakValueDictionary[str, Claim] = weakref.WeakValueDictionary()

    def bind(self, busy: Callable[[AgentIdentity, str], bool] | None) -> None:
        """綁上忙不忙的判斷；沒綁（啟動前、開始關機）就不開跑."""
        self._busy = busy
        destructive_ops.when_released(self._look_again)

    def _drop_outdated(self, session_id: str) -> None:
        """重置前排的不等那一輪結束就丟：不占位子、不算太忙，當掉後也不列成「上次沒做完的事」."""
        for one in [one for one in self._waiting.get(session_id, ()) if _outdated(one)]:
            self._take(one)
            self._drop(one, None)

    def defer(self, item: Waiting) -> bool:
        """排進去；定時與手動的，同一個排程只留最新一筆，太多時這一筆不排、回 ``False``."""
        self._loop = asyncio.get_running_loop()
        self._drop_outdated(item.session_id)
        line = self._waiting.get(item.session_id, [])
        same = [
            one for one in line
            if item.kind in _NEWEST_ONLY and (one.kind, one.key) == (item.kind, item.key)
        ]
        gone = min([*same, item], key=lambda one: one.asked_at) if same else None
        full = sum(one.kind != "graft" for one in line) >= MAX_WAITING  # 接回不開新的一輪，不佔位
        if gone is item or (gone is None and full and item.kind != "graft"):
            self._drop(item, "busy")
            return False
        self._waiting[item.session_id] = [*(one for one in line if one is not gone), item]
        if gone is not None:
            self._drop(gone, "busy")
        self.turn_ended(item.session_id)  # 看過在忙之後、排進來之前剛好結束的（別的執行緒）
        return True

    def turn_ended(self, session_id: str) -> None:
        """這段對話有一件事結束了（任何執行緒都能叫）：下一刻看能不能輪到在等的.

        用乾淨的執行環境：剛結束的那一輪自己的記號（無痕不記事件、花費的帳）不能帶過去。
        """
        if self._loop is not None and session_id in self._waiting:
            with contextlib.suppress(RuntimeError):  # 事件迴圈已經關了
                self._loop.call_soon_threadsafe(self._look, session_id, context=Context())

    def _look_again(self) -> None:
        """有一個重置、清除或刪除放開了標記（任何執行緒）：被它擋著的再看一次."""
        for session_id in list(self._waiting):
            self.turn_ended(session_id)

    def _look(self, session_id: str) -> None:
        """不忙就讓最早的一筆開跑；看忙與佔住之間沒有 ``await``."""
        self._drop_outdated(session_id)
        for item in sorted(self._waiting.get(session_id, ()), key=lambda one: one.asked_at):
            if self._busy is None or self._busy(item.soul, session_id):
                return
            now = destructive_ops.generation(item.soul)
            if now is None:  # 正在重置、清除或刪除，還不知道會不會叫停：留著，放開標記時再看
                continue
            self._take(item)
            if now != item.since:
                self._drop(item, None)
            elif (
                item.kind == "schedule"
                and get_current_epoch() - item.asked_at > SCHEDULE_WAIT_SECONDS
            ):
                self._drop(item, "busy")
            else:
                claim = self.claim(session_id)
                spawn_logged(self._start(item, claim), f"after_turn:{session_id}")
                return

    async def _start(self, item: Waiting, claim: Claim) -> None:
        try:
            await item.start(claim)
        finally:
            self.release(claim)

    def _take(self, item: Waiting) -> None:
        left = [one for one in self._waiting.pop(item.session_id, ()) if one is not item]
        if left:
            self._waiting[item.session_id] = left

    @staticmethod
    def _drop(item: Waiting, reason: HeartbeatSkip | None) -> None:
        logger.info("A %s run waiting for %s was dropped (%s).", item.kind, item.session_id, reason)
        try:
            item.dropped(reason)
        except Exception:
            logger.exception("Dropping a waiting run could not be recorded.")

    def discard(self, session_id: str, reason: HeartbeatSkip | None) -> None:
        """這段對話在等的都不跑了（按停止、刪對話）."""
        for item in self._waiting.pop(session_id, ()):
            self._drop(item, reason)

    def has_waiting(self, session_id: str) -> bool:
        """這段對話有沒有在等的."""
        return session_id in self._waiting

    def work_waiting(self, session_id: str) -> bool:
        """有沒有還要開跑的（接回做到的內容不算）."""
        return any(item.kind != "graft" for item in self._waiting.get(session_id, ()))

    def counts(self) -> int:
        """幾筆在等或正要開跑；只看不動，靈魂已經被重置或刪除的不算."""
        waiting = sum(not _outdated(one) for line in self._waiting.values() for one in line)
        return waiting + len(self._claims)

    def claim(self, session_id: str) -> Claim:
        """佔住這段對話；呼叫端剛看過不忙，中間沒有 ``await``."""
        claim = Claim(session_id, rhythm_service.stop_count(session_id))
        self._claims[session_id] = claim
        weakref.finalize(claim, self.turn_ended, session_id)  # 拿著的那個背景工作沒跑成
        return claim

    def release(self, claim: Claim | None) -> None:
        """放掉自己佔的；已經放掉或換人佔時不動."""
        if claim is not None and self._claims.get(claim.session_id) is claim:
            del self._claims[claim.session_id]
            self.turn_ended(claim.session_id)

    def is_claimed(self, session_id: str) -> bool:
        """這段對話有一次執行正要開始."""
        return session_id in self._claims

    def reload_all(self) -> None:
        """清掉在等的與佔著的（供測試環境使用）."""
        self._waiting.clear()
        self._claims.clear()


after_turn = AfterTurn()
