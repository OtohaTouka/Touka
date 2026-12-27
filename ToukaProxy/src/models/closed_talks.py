"""靈魂想不起來的舊對話（ADR-0277）：列出來、由主人打開."""

from __future__ import annotations

from typing import Annotated, Final

from pydantic import BaseModel, Field, StringConstraints

MAX_OPEN: Final = 10_000  # 一次最多打開幾段
_SessionId = Annotated[str, StringConstraints(min_length=1, max_length=200)]


class ClosedTalksResponse(BaseModel):
    """名稱、日期、幾則由畫面從自己的對話清單拿."""

    session_ids: list[str]
    left_out: int = Field(description="不能打開的有幾段：不知道是誰聊的，或存檔讀不了")


class OpenTalksRequest(BaseModel):
    """他挑的."""

    session_ids: Annotated[list[_SessionId], Field(min_length=1, max_length=MAX_OPEN)]


class OpenTalksResponse(BaseModel):
    """真的打開了幾段；中間換了靈魂、被刪掉的不算."""

    opened: int
