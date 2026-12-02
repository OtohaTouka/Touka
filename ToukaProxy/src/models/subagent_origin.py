"""子代理統計資料夾裡的 ``subagent.json``：誰派的、做什麼（chat-readability A2 PR B，ADR-0342）。

派出時寫一次，統計頁（``/v1/stats`` 的 ``subagents``）讀它。無痕對話只記派它的靈魂與時間，
不記代號與目標。讀到看不懂的就當沒有（畫面顯示「舊紀錄」）。
"""

from __future__ import annotations

from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ORIGIN_FILE = "subagent.json"
ORIGIN_LABEL_CHARS = 80
ORIGIN_GOAL_CHARS = 120


class SubagentOrigin(BaseModel):
    """``started_at`` 是 epoch 毫秒。"""

    model_config = ConfigDict(extra="forbid")

    parent_agent_id: str = Field(min_length=1)
    label: str | None = Field(default=None, max_length=ORIGIN_LABEL_CHARS)
    goal: str | None = Field(default=None, max_length=ORIGIN_GOAL_CHARS)
    started_at: int = Field(ge=0)
    incognito: bool = False

    @field_validator("parent_agent_id")
    @classmethod
    def _named(cls, value: str) -> str:
        if not value.strip():
            msg = "parent_agent_id is blank"
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def _incognito_keeps_nothing(self) -> Self:
        if self.incognito and (self.label is not None or self.goal is not None):
            msg = "incognito origin carries a label or goal"
            raise ValueError(msg)
        return self
