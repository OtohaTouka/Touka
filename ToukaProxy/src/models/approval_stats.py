"""核准卡統計的回應合約（ADR-0355）.

每一種分類都是 ``[{code, count}]``，``code`` 是封閉的 ``Literal``：產生的前端型別會帶出 union，
後端加碼時前端的窮舉對照表型別檢查會失敗，直到補上翻譯。回應不帶對話、使用者或任何自由文字。
"""

# Pydantic 在執行時讀這些型別：不延後求值
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from src.utils.review_codes import (
    AutoAllowCode,
    BlockCode,
    CardOutcome,
    CardReason,
    CardSurface,
    GrantCode,
    HumanOnlyDetail,
    ReviewCode,
)

NotCountedSurface = Literal[
    "mcp_forms", "async_terminal", "skill_install", "mcp_creation", "ide", "local_helper"
]
ReviewVerdict = Literal["allow", "escalate", "deny"]


class _Count(BaseModel):
    model_config = ConfigDict(extra="forbid")

    count: int = Field(ge=0)


class ReviewCodeCount(_Count):
    """審查員分類碼的次數。"""

    code: ReviewCode


class CardOutcomeCount(_Count):
    """卡的結局次數。"""

    code: CardOutcome


class CardReasonCount(_Count):
    """為什麼跳卡的次數。"""

    code: CardReason


class CardSurfaceCount(_Count):
    """哪一種卡的次數。"""

    code: CardSurface


class ReviewVerdictCount(_Count):
    """審查員判決的次數（``stopped`` 不算轉人，不在這裡）。"""

    code: ReviewVerdict


class GrantCodeCount(_Count):
    """授權清單變動的次數（ADR-0357）。"""

    code: GrantCode


class HumanOnlyDetailCount(_Count):
    """只有人能核准的卡，原因的次數（第二批 A3）。"""

    code: HumanOnlyDetail


class BlockCodeCount(_Count):
    """沒有跳卡就被擋的次數（舊終端通道，第二批 A3）。"""

    code: BlockCode


class AutoAllowCodeCount(_Count):
    """沒問審查員就放行的次數（ADR-0371：Auto 下只看不改的指令）。"""

    code: AutoAllowCode


class ToolCount(_Count):
    """某個工具跳卡的次數（工具名已過固定樣式）。"""

    tool: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")


class DayCount(_Count):
    """台北日期（YYYY-MM-DD）的卡數。"""

    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


class ApprovalStatsResponse(BaseModel):
    """``GET /stats/approvals``：最近 N 天的核准卡與審查判決統計。"""

    model_config = ConfigDict(extra="forbid")

    days: int = Field(ge=1, le=30)
    oldest_epoch: int | None = Field(
        description="最舊那個檔第一列有效資料的時間；輪替可能讓 30 天不完整"
    )
    cards_total: int = Field(ge=0)
    by_outcome: list[CardOutcomeCount]
    by_reason: list[CardReasonCount]
    by_surface: list[CardSurfaceCount]
    by_review_code: list[ReviewCodeCount]
    by_human_only_detail: list[HumanOnlyDetailCount]
    top_tools: list[ToolCount] = Field(max_length=20)
    reviews_total: int = Field(ge=0)
    reviews_asked_model: int = Field(ge=0)
    reviews_by_code: list[ReviewCodeCount]
    reviews_by_verdict: list[ReviewVerdictCount]
    grants_by_code: list[GrantCodeCount]
    blocks_by_code: list[BlockCodeCount]
    auto_allows_by_code: list[AutoAllowCodeCount]
    per_day: list[DayCount]
    skipped_rows: int = Field(ge=0)
    not_counted: list[NotCountedSurface]
