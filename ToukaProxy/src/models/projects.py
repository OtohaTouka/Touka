"""專案登記與「建一個新資料夾」（ADR-0397）的模型：端點與服務共用."""

from __future__ import annotations

import contextlib
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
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


class NotCreated(StrEnum):
    """不能建新資料夾的原因；前三個一打開表單就知道，後兩個要真的建了才知道."""

    SWITCHED_OFF = "switched_off"
    NO_SPACE = "no_space"
    NOT_WRITABLE = "space_not_writable"
    FULL = "space_full"
    FAILED = "make_failed"


class NewFolderState(BaseModel):
    """專案頁現在能不能「建一個新資料夾」；不能時 ``reason`` 是為什麼."""

    available: bool
    reason: NotCreated | None = None


class WorkspaceView(BaseModel):
    """工作區設定，加上專案頁新增專案要知道的."""

    workspace_root: str
    project_space: str | None = Field(
        description="登記專用空間的專案時要寫的位置；這個部署沒有專用空間時是 null"
    )
    new_folder: NewFolderState


class NewFolderProject(BaseModel):
    """建一個新資料夾並登記成專案；編號由伺服器產生."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1)
    folder: str = Field(description="專用空間第一層的名稱：英數開頭，之後英數、- 與 _，最多 64 字")
    description: str = ""


class ProjectCreated(BaseModel):
    """建好的專案；``root_path`` 是登記的位置."""

    project_id: str
    root_path: str
