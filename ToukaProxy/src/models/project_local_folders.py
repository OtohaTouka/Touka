"""專案放在使用者電腦上的哪幾個開放資料夾（ADR-0378；``project_local_folders`` 的一列）."""

from __future__ import annotations

from typing import Final

from pydantic import BaseModel, ConfigDict, Field, model_validator
from src.models.local_bridge import MAX_OPEN_NAME_CHARS
from src.models.local_folder_souls import FolderKey  # noqa: TC002

MAX_PROJECT_FOLDERS: Final = 8


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ProjectFolder(_Strict):
    """一個開放資料夾：路徑的指紋與最後看到的名稱。不存完整路徑（ADR-0330）。"""

    key: FolderKey
    name: str = Field(min_length=1, max_length=MAX_OPEN_NAME_CHARS)


class ProjectFolders(_Strict):
    """``person`` 是配對的那個人；``main`` 是沒特別說時用的那一個，可以沒有."""

    person: str = Field(min_length=1)
    folders: list[ProjectFolder] = Field(max_length=MAX_PROJECT_FOLDERS)
    main: FolderKey | None = None

    @model_validator(mode="after")
    def _main_is_one_of_them(self) -> ProjectFolders:
        keys = {one.key for one in self.folders}
        if len(keys) != len(self.folders) or (self.main is not None and self.main not in keys):
            msg = "a folder is listed twice, or the main one is not listed"
            raise ValueError(msg)
        return self
