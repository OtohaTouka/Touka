"""Pure Heartbeat contracts; generated Proxy projection is never hand-edited."""

import hashlib
import json
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

# Proxy recognizes a schedule by a fingerprint of its words. Changing this sentence makes every
# schedule without words of its own wait for its owner to confirm it again.
DEFAULT_WAKE_PROMPT = "這是妳的「自主心跳時間」，請檢查是否有需要處理的事項？"


def schedules_revision(schedules: list[dict[str, Any]]) -> str:
    """Fingerprint only canonical schedule content, never service credentials."""
    canonical = json.dumps(
        schedules, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return '"' + hashlib.sha256(canonical.encode("utf-8")).hexdigest() + '"'


def parse_daily_time(value: str) -> tuple[int, int]:
    """Preserve accepted integer time spellings; canonicalize only job identity."""
    hour, minute = map(int, value.split(":"))
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise ValueError("daily time outside clock range")  # noqa: TRY003, RAISE_STRING_BAN
    return hour, minute


class HeartbeatSchedule(BaseModel):
    """Known schedule fields are typed; compatible extension fields round-trip."""

    model_config = ConfigDict(extra="allow", strict=True)
    id: str | None = Field(default=None, min_length=1)
    agent_id: str = Field(min_length=1)
    active: bool = True
    mode: Literal["interval", "daily", "once"] = "interval"
    interval_minutes: int | None = 60
    daily_times: list[str] | None = Field(default_factory=list)
    # Daily schedules only, in Taipei time: 0 is Monday, empty means every day.
    weekdays: list[Annotated[int, Field(ge=0, le=6)]] = Field(default_factory=list)
    once_datetime: int | None = None
    pulse_count: int = Field(default=1, ge=1)
    pulse_slots: int | None = Field(default=None, ge=0)
    init_prompt: str | None = None
    model_override: str | None = None
    security_level: str = "safe"
    session_mode: str = "home"
    session_id: str = "home"

    @model_validator(mode="after")
    def validate_trigger(self) -> Self:
        """Reject unusable active triggers without rewriting compatible fields."""
        if not self.active:
            return self
        if self.mode == "interval" and (
            self.interval_minutes is None or self.interval_minutes <= 0
        ):
            raise ValueError("active interval requires positive minutes")  # noqa: TRY003, RAISE_STRING_BAN
        if self.mode == "daily":
            if not self.daily_times:
                raise ValueError("active daily schedule requires valid HH:MM entries")  # noqa: TRY003, RAISE_STRING_BAN
            clock_times = [parse_daily_time(value) for value in self.daily_times]
            if any(len(set(entries)) != len(entries) for entries in (clock_times, self.weekdays)):
                raise ValueError("daily entries must be unique")  # noqa: TRY003, RAISE_STRING_BAN
        if self.mode == "once" and (self.once_datetime is None or self.once_datetime <= 0):
            raise ValueError("active once schedule requires epoch milliseconds")  # noqa: TRY003, RAISE_STRING_BAN
        return self

    def wake_prompt(self) -> str:
        """Return the words a soul is woken with."""
        return self.init_prompt or DEFAULT_WAKE_PROMPT

    def when(self) -> str:
        """Return the time setting as one canonical text, only the fields this mode uses."""
        fields = {
            "interval": {"interval_minutes": self.interval_minutes},
            "daily": {"daily_times": self.daily_times, "weekdays": self.weekdays},
            "once": {"once_datetime": self.once_datetime},
        }[self.mode]
        return json.dumps({"mode": self.mode, **fields}, sort_keys=True, separators=(",", ":"))


class HeartbeatConfig(BaseModel):
    """Validate saved data while retaining field presence and extension content."""

    model_config = ConfigDict(extra="allow", strict=True)
    api_base_url: str = "http://touka-proxy:8000"
    heartbeat_token: str = ""
    trigger_port: int = Field(default=8082, ge=1, le=65535)
    schedules: list[HeartbeatSchedule] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_identifiers(self) -> Self:
        """Require unique persisted schedule identities before any engine I/O."""
        identifiers = [schedule.id for schedule in self.schedules]
        if any(not identifier for identifier in identifiers):
            raise ValueError("persisted schedules require IDs")  # noqa: TRY003, RAISE_STRING_BAN
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("persisted schedule IDs must be unique")  # noqa: TRY003, RAISE_STRING_BAN
        return self
