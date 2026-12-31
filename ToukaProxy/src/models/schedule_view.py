"""排程頁看到的排程（ADR-0400）：Heartbeat 那一筆，加上主程式自己記的誰排的、為什麼不會跑."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from src.models.heartbeat_schedule import HeartbeatSchedule


class ScheduleView(HeartbeatSchedule):
    """一個排程；別人排的只說是別人，不給名字與編號."""

    made_by: Literal["you", "other", "unknown"] | None = None
    needs_confirm: bool = False
    stopped_reason: str | None = None  # conversation_gone、changed_outside


class ConfirmSchedules(BaseModel):
    """看過之後要記到自己名下的那幾個."""

    model_config = ConfigDict(extra="forbid")
    ids: list[str] = Field(min_length=1)
