"""他的記憶頁（ADR-0403）：一位主人看得到的、這個靈魂記下的事."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class NotePart(BaseModel):
    """一件事的一句."""

    id: str
    text: str
    origin: Literal["he_said", "my_thought", "looked_up", "unsure"] | None  # None＝沒記是誰說的
    at: int | None  # 毫秒；讀不出來是 None
    state: Literal["counts", "replaced", "away_by_him", "away_by_soul"]
    joined: Literal["changed", "added"] | None  # 怎麼接上來的；第一句是 None


class SoulNote(BaseModel):
    """一件事."""

    id: str  # 最新那一句的編號
    ids: list[str]  # 每一句的編號，含併進來、沒有另外列的那一筆；灰字用它對
    title: str  # 沒有標題是空的
    away: bool
    parts: list[NotePart]  # 舊到新


class SoulNotes(BaseModel):
    """一整頁；讀不到一律是錯誤，不會是空的一頁."""

    in_view_on: bool
    in_view_text: str  # 新開的對話眼前會看到的全文；關著、或一件都沒有是空的
    notes: list[SoulNote]  # 新到舊，收起來的也在裡面


class SoulNoteAction(BaseModel):
    """他按的."""

    action: Literal["put_away", "bring_back"]
