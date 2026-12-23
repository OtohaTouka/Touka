"""「等你回來」清單的模型（ADR-0374）：你離開之後，這段對話裡被擋下的動作."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# 為什麼沒做：固定的碼，畫面照碼翻譯；對照表在 ``services/waiting_list.py``
WaitingReason = Literal[
    "presence_lapsed",  # 你離開了，照沒人在場的規則不做
    "human_only",  # 只有你能核准（底線、動態 shell）
    "hook",  # hook 要人確認
    "breaker",  # 審查員這一輪擋下太多次
    "review_denied",  # 審查員不准
    "review_unavailable",  # 審查員沒設定、忙線或失敗
    "review_escalated",  # 審查員交給人決定
    "approval_required",  # Manual 下每次都要人核准
]


class WaitingItem(BaseModel):
    """一個被擋下的動作；文字已遮過金鑰、截短，是靈魂寫的字，不能當成人說的話."""

    id: int
    tool: str
    preview: str = Field(description="指令或檔案位置的開頭；MCP 工具一律是空的")
    reason_code: WaitingReason
    created_at: int = Field(description="UNIX epoch，毫秒")


class WaitingListResponse(BaseModel):
    """這段對話最近 30 天的清單，新的在前（最多 200 筆）."""

    items: list[WaitingItem]
