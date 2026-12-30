"""子代理登記表：給主代理下一輪的 ``<continuity>`` 看.

- 還沒結束的（ADR-0318 PR 2）：只記標籤、派它的靈魂、對話與開始時間；不放 task、不做取消（取消由
  每個子代理自己的停止監看負責）。派出時登記成排隊中（``waiting``），輪到名額時 `start`，
  結束時（不論成敗或取消）`finish`。
- 最近結束的（ADR-0319 PR 4）：背景派出的子代理結束時記標籤、結果種類（固定值）、結束時間、讀結果的
  憑證與讀過沒有；每段對話只留最新 ``FINISHED_PER_CONVERSATION`` 筆，``FINISHED_KEEP_SECONDS``
  之後清掉。等它做完與群組的，結果放不下、全文另存時才記（讀取編號，ADR-0359），另外算
  ``OUTPUTS_PER_CONVERSATION`` 筆，不擠掉背景的。

畫面（chat-readability A2 PR B，ADR-0342）：還在跑的另外記派工那一步的工具編號（群組是
``<編號>#<序號>``）、目標前 ``GOAL_KEEP_CHARS`` 字、是不是無痕對話與送出那一輪的人，給
``/v1/ui/activity`` 對上那張卡（無痕的只給送出的人）。目標只給畫面，不進 ``<continuity>`` 與審查員。

都只在記憶體，Touka 重啟就清空。
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity
    from src.models.subagent_run import SubagentOutcome

FINISHED_PER_CONVERSATION = 5
OUTPUTS_PER_CONVERSATION = 8  # 群組一次最多派 8 個
FINISHED_KEEP_SECONDS = 2 * 3600
GOAL_KEEP_CHARS = 200


@dataclass(frozen=True)
class RunningSubagent:
    """一個還在跑的子代理。``label`` 是模型給的 task_id，顯示前要先中和。

    ``call_id`` 是派它的那一步的工具編號（沒有就是 None），``goal`` 已截到 ``GOAL_KEEP_CHARS`` 字；
    ``requester`` 是送出那一輪的人（心跳等沒有人送出的是 None）；``token`` 是背景派出的讀結果憑證，
    ``time_limit`` 是這一次最多跑幾秒（輪到才有）。
    """

    label: str
    parent_agent_id: str
    session_id: str | None
    started_at: float
    call_id: str | None = None
    goal: str = ""
    incognito: bool = False
    requester: AgentIdentity | None = None
    waiting: bool = False
    token: str = ""
    time_limit: float = 0.0


@dataclass(frozen=True)
class FinishedSubagent:
    """一個已經結束的子代理；``token`` 是系統產生的讀結果憑證（背景派出的才有）.

    ``output_id`` 是讀全文的編號（結果放不下才有，ADR-0359）。
    """

    label: str
    parent_agent_id: str
    session_id: str
    finished_at: float
    outcome: SubagentOutcome
    token: str
    read: bool = False
    output_id: str = ""


class SubagentRegistry:
    """子代理登記表（同一個事件迴圈內使用，不需要鎖）。"""

    def __init__(self) -> None:
        self._running: dict[int, RunningSubagent] = {}
        self._finished: list[FinishedSubagent] = []
        self._keys = itertools.count(1)

    def add(self, entry: RunningSubagent) -> int:
        """登記，回傳之後移除用的鍵。"""
        key = next(self._keys)
        self._running[key] = entry
        return key

    def start(self, key: int, now_s: float, time_limit: float) -> None:
        """輪到它了：從現在起算（排隊的時間不算）。"""
        self._running[key] = replace(
            self._running[key], waiting=False, started_at=now_s, time_limit=time_limit
        )

    def with_token(self, token: str) -> RunningSubagent | None:
        """這個憑證的子代理（在跑或在排隊）；結束了或不是站內派的回 None。"""
        return next((entry for entry in self._running.values() if entry.token == token), None)

    def finish(self, key: int) -> None:
        """結束時移除（重複移除不報錯）。"""
        self._running.pop(key, None)

    def count(self) -> int:
        """全系統還沒結束的子代理數，含排隊的（開發者通道查工作用，ADR-0335）。"""
        return len(self._running)

    def running(self) -> list[RunningSubagent]:
        """全系統還在跑的子代理（早派的在前），給畫面的工作狀態；誰看得到由路由決定。"""
        return sorted(self._running.values(), key=lambda entry: entry.started_at)

    def running_in(self, parent_agent_id: str, session_id: str | None) -> list[RunningSubagent]:
        """這個靈魂在這段對話派出、還在跑的子代理（早派的在前；ID 不分大小寫）。

        沒有對話（IDE 等）時不列：分不出是哪個視窗派的。
        """
        if session_id is None:
            return []
        parent = parent_agent_id.casefold()
        return sorted(
            (
                entry
                for entry in self._running.values()
                if entry.parent_agent_id.casefold() == parent and entry.session_id == session_id
            ),
            key=lambda entry: entry.started_at,
        )

    def record_finished(self, entry: FinishedSubagent) -> None:
        """子代理結束時記下；同一段對話只留最新幾筆（有沒有憑證分開算），過期的順便清掉。"""
        self._drop_expired(entry.finished_at)
        self._finished.append(entry)
        listed = self._finished_for(entry.parent_agent_id, entry.session_id)
        same = [old for old in listed if bool(old.token) == bool(entry.token)]
        keep = FINISHED_PER_CONVERSATION if entry.token else OUTPUTS_PER_CONVERSATION
        stale = {id(old) for old in same[:-keep]}
        self._finished = [kept for kept in self._finished if id(kept) not in stale]

    def mark_read(self, token: str) -> None:
        """這個憑證的結果讀到了（``await_dispatch_result`` 拿到結果時）。"""
        self._finished = [
            replace(entry, read=True) if entry.token == token else entry for entry in self._finished
        ]

    def finished_in(
        self, parent_agent_id: str, session_id: str | None, now_s: float
    ) -> list[FinishedSubagent]:
        """這個靈魂在這段對話最近結束的子代理（新的在前）；沒有對話時不列（同 ``running_in``）。"""
        self._drop_expired(now_s)
        if session_id is None:
            return []
        return self._finished_for(parent_agent_id, session_id)[::-1]

    def _finished_for(self, parent_agent_id: str, session_id: str) -> list[FinishedSubagent]:
        parent = parent_agent_id.casefold()
        return [
            entry
            for entry in self._finished
            if entry.parent_agent_id.casefold() == parent and entry.session_id == session_id
        ]

    def _drop_expired(self, now_s: float) -> None:
        self._finished = [
            entry for entry in self._finished if now_s - entry.finished_at < FINISHED_KEEP_SECONDS
        ]

    def reset_for_test(self) -> None:
        """測試之間清空（conftest 呼叫）。"""
        self._running.clear()
        self._finished.clear()


subagent_registry = SubagentRegistry()
