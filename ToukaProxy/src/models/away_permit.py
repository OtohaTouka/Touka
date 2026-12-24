"""離開許可的模型（ADR-0374）."""

from __future__ import annotations

from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator
from src.models.autonomy import MAX_AWAY_PERMIT_USD
from src.utils.hidden_text import has_hidden_characters
from src.utils.time_utils import get_current_epoch

DEFAULT_HOURS, MAX_HOURS = 12, 168  # 7 天：多次傳訊息後離開不用重開；一輪本身最長 12 小時
DEFAULT_ROUNDS, MAX_ROUNDS = 200, 1000
MAX_GOAL_CHARS: Final = 1000

# 為什麼結束，畫面照碼翻譯。closed＝你按結束、stopped＝按停止、spent＝花完或算不出來、
# account_changed＝改密碼、登出所有地方、停權、刪除、失去那個靈魂、other＝之後的版本寫的
EndReason = Literal["closed", "stopped", "expired", "spent", "manual_mode", "conversation_changed",
                    "project_changed", "account_changed", "not_allowed", "other"]  # fmt: skip

# 為什麼現在不能開：帳號不能用、沒有正在回覆的一輪，或 ``AWAY_PERMIT_NOT_USABLE`` 的原因
BlockedReason = Literal["not_allowed", "needs_project", "needs_auto_mode", "already_open",
                        "turn_started_manual", "turn_not_supported",
                        "reviewer_stopped", "no_active_turn"]  # fmt: skip


class AwayPermitView(BaseModel):
    """給主人看的一張；許可編號、帳號記號、專案世代與資料夾不給。時間是 epoch 秒."""

    model_config = ConfigDict(from_attributes=True)
    goal: str
    max_total_usd: float
    max_rounds: int
    spent_usd: float
    opened_at: float
    expires_at: float
    ended_at: float | None
    ended_reason: EndReason | None

    @computed_field
    @property
    def expires_in_seconds(self) -> float:
        """還有幾秒到期（伺服器算的，畫面不用自己的時鐘比）；已結束是 0."""
        if self.ended_at is not None:
            return 0.0
        return max(0.0, self.expires_at - get_current_epoch())


class AwayPermitStatus(BaseModel):
    """現在能不能開（None＝能）、一張最多多少（None＝不能用），和目前或上一張."""

    blocked_reason: BlockedReason | None
    maximum_usd: float | None
    permit: AwayPermitView | None


class AwayPermitOpenRequest(BaseModel):
    """開一張許可：這次要做什麼、最多花多少、多久、幾個工具輪."""

    model_config = ConfigDict(extra="forbid")
    goal: str = Field(min_length=1, max_length=MAX_GOAL_CHARS)
    max_total_usd: float = Field(gt=0, le=MAX_AWAY_PERMIT_USD, allow_inf_nan=False)
    hours: int = Field(default=DEFAULT_HOURS, ge=1, le=MAX_HOURS)
    max_rounds: int = Field(default=DEFAULT_ROUNDS, ge=1, le=MAX_ROUNDS)

    @field_validator("goal")
    @classmethod
    def _shown_as_written(cls, value: str) -> str:
        """審查員會照著讀：有看不見的字元就拒收，不偷偷改掉."""
        if not value.strip() or has_hidden_characters(value, allowed="\n\r\t", ignorable=True):
            msg = "contains characters that cannot be shown, or is blank"
            raise ValueError(msg)
        return value
