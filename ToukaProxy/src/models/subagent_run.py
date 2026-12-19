"""子代理做了什麼：存檔與讀取入口的形狀（ADR-0359 PR 2）；多的欄位一律擋下."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

SubagentRunState = Literal["running", "finished", "none"]
SubagentOutcome = Literal["done", "partial", "failed", "cancelled"]
MAX_CALL_ID_CHARS = 256  # 派工那一步的工具編號（群組再加 ``#<序號>``）


class _RunModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SubagentSteps(_RunModel):
    """步驟與小提示，和回覆節點存的同形狀（前端 ``ToolStep``、``TurnNotice``）；金鑰已經遮過。"""

    steps: list[dict[str, Any]] = []
    steps_dropped: int = 0
    notices: list[dict[str, Any]] = []


class SubagentRunRecord(SubagentSteps):
    """一個結束的子代理的紀錄（存檔用）；時間是 epoch 毫秒。

    ``parent_agent_id`` 用來判斷誰看得到，不放進回應。``output`` 太長時中間沒有保存，
    ``output_chars`` 是遮過金鑰、還沒省略中間之前的字數。
    """

    parent_agent_id: str
    label: str
    outcome: SubagentOutcome
    started_at: int
    finished_at: int
    output: str
    output_chars: int


class SubagentRunResponse(SubagentSteps):
    """子代理的步驟；沒有紀錄、過期與看不到，都是 ``state="none"``、其他欄位空著.

    ``output_chars`` 是完整輸出的字數，全文另外讀：這個入口在跑的時候每幾秒查一次。
    """

    state: SubagentRunState = "none"
    label: str = ""
    outcome: SubagentOutcome | None = None
    started_at: int | None = None
    finished_at: int | None = None
    output_chars: int = 0


class SubagentOutputResponse(_RunModel):
    """子代理的完整輸出（遮過金鑰）；``cut``：太長，中間沒有保存。"""

    state: SubagentRunState = "none"
    text: str = ""
    total_chars: int = 0
    cut: bool = False
