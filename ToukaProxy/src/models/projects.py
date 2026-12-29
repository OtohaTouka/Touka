"""專案登記的請求模型：端點與 ``services/project_workspaces`` 共用."""

from __future__ import annotations

import contextlib
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator
from src.models.project_local_folders import ProjectPlaceWish  # noqa: TC002
from src.utils.time_utils import get_current_epoch


class ProjectModel(BaseModel):
    """專案元數據模型。"""

    id: str
    name: str
    root_path: str
    description: str | None = ""
    updatedAt: int | None = None
    place: ProjectPlaceWish | None = Field(
        default=None,
        description="資料夾在哪裡（ADR-0378）。專案主人每次存都帶：seen 來自 GET …/place，"
        "新專案是 null；別的管理員、沒有主人的專案不帶。放在電腦上時 root_path 送空的",
    )

    @model_validator(mode="after")
    def _one_place(self) -> ProjectModel:
        if self.place and (self.place.to == "touka") != bool(self.root_path.strip()):
            msg = "root_path is for a folder in Touka, and place.folders for the computer"
            raise ValueError(msg)
        return self

    @field_validator("updatedAt", mode="before")
    @classmethod
    def ensure_int_timestamp(cls, v: Any) -> int:
        """確保專案更新時間為整數時間戳，若無則核發當前時間。"""
        if v is None:
            return int(get_current_epoch() * 1000)
        if isinstance(v, int):
            return v
        with contextlib.suppress(ValueError, TypeError):
            return int(float(v))
        return int(get_current_epoch() * 1000)
