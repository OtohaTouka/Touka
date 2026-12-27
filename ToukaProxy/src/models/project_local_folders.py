"""專案放在使用者電腦上的哪幾個開放資料夾（ADR-0378）：存的那一列、專案頁看的與送的."""

from __future__ import annotations

from typing import Final, Literal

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


class NoDownload(BaseModel):
    """不能從網頁下載的原因；和按下載時回的錯誤一樣。``SYSTEM_ERROR`` 是查不出來."""

    code: str
    reason: str | None = None


class LeavingTouka(BaseModel):
    """改到電腦上之後，這裡下載不了、形象讀不到：先說現在能不能下載、哪些靈魂的形象在裡面."""

    no_download: NoDownload | None = Field(
        description="空的是沒有看到不能下載的原因；數量與大小的上限要打包時才知道"
    )
    avatar_of: list[str]


class ProjectPlaceView(BaseModel):
    """專案的資料夾在哪裡，給專案主人改的時候看；``seen`` 送回來比對有沒有被改過."""

    where: Literal["touka", "computer"]
    chosen: bool = Field(
        description="只有 where 是 computer 時看：false＝要重新選是哪幾個；在 Touka 裡都是 false"
    )
    folders: list[ProjectFolder]
    main: str | None
    touka_root: str = Field(
        description="在 Touka 裡的位置；現在在電腦上時是原本的位置，改回來時填好用"
    )
    seen: str
    leaving: LeavingTouka | None = Field(
        default=None, description="只有現在在 Touka 裡、而且能改到電腦上的人（管理員）才有"
    )


class ProjectPlaceWish(_Strict):
    """要把專案的資料夾放在哪裡。``seen`` 是看到的比對碼，新專案是 ``null``."""

    seen: str | None
    to: Literal["touka", "computer"]
    folders: list[FolderKey] = Field(default_factory=list, max_length=MAX_PROJECT_FOLDERS)
    main: FolderKey | None = None

    @model_validator(mode="after")
    def _says_one_thing(self) -> ProjectPlaceWish:
        twice = len(set(self.folders)) != len(self.folders)
        unlisted = self.main is not None and self.main not in self.folders
        if twice or unlisted or (self.to == "touka" and self.folders):
            msg = "folders are only for the computer, each once, and the main one is one of them"
            raise ValueError(msg)
        return self
