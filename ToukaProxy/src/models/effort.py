"""思考強度選單的回應（ADR-0363 PR 7）."""

from __future__ import annotations

from pydantic import BaseModel


class EffortLevels(BaseModel):
    """能選的等級，低到高."""

    levels: list[str]
