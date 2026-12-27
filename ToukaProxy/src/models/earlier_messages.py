"""往上滑看到的、已經從對話剪掉的訊息（ADR-0302 修訂）."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class EarlierMessage(BaseModel):
    """一則剪掉的訊息；只給人看，不會再送給模型."""

    node: dict[str, Any] = Field(
        description="和對話裡的節點同樣的欄位，沒有 parentId 與 childrenIds：照清單的先後接"
    )
    whole: bool = Field(
        description="整則都在；false 是以前存的，可能只留下文字（圖片、步驟當時沒存）"
    )


class EarlierMessagesResponse(BaseModel):
    """一頁剪掉的訊息，由舊到新."""

    messages: list[EarlierMessage]
    more: bool = Field(description="這一頁之前還有沒有；拿第一則的編號當 before 再問")
