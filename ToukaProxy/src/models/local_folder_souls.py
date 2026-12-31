"""電腦上的每個開放資料夾給哪些靈魂用（ADR-0376）：名單檔與設定頁的請求."""

from __future__ import annotations

from pathlib import PureWindowsPath
from typing import Annotated, Final, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from src.models.local_bridge import (
    MAX_OPEN_NAME_CHARS,
    MAX_OPEN_PATH_CHARS,
    LocalFolderList,
    LocalFolderSeen,
    LocalWorkspaceRequest,
)

MAX_SOULS_PER_FOLDER: Final = 500
MAX_SOUL_CHARS: Final = 200

FolderKey = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
_Soul = Annotated[str, StringConstraints(min_length=1, max_length=MAX_SOUL_CHARS)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class FolderSouls(_Strict):
    """一個資料夾：路徑的指紋、最後看到的名稱、能用的靈魂。不存完整路徑（ADR-0330）。"""

    key: FolderKey
    name: str = Field(min_length=1, max_length=MAX_OPEN_NAME_CHARS)
    souls: list[_Soul] = Field(min_length=1, max_length=MAX_SOULS_PER_FOLDER)


class FolderSoulsRecord(_Strict):
    """名單檔。``human_id`` 是配對的那個人；不是他的就當沒有紀錄."""

    human_id: str = Field(min_length=1)
    folders: list[FolderSouls]

    @model_validator(mode="after")
    def _one_entry_per_folder(self) -> FolderSoulsRecord:
        if len({entry.key for entry in self.folders}) != len(self.folders):
            msg = "a folder is listed twice"
            raise ValueError(msg)
        return self


class LocalFolderSoulsRequest(_Strict):
    """設定頁給或拿掉靈魂；資料夾用清單上的 ``id`` 指."""

    id: FolderKey
    souls: list[_Soul] = Field(min_length=1, max_length=MAX_SOULS_PER_FOLDER)


class LocalFolderSoulsResult(BaseModel):
    """拿掉之後還有幾個程式沒確認停下來（背景會一直送）."""

    still_stopping: int = 0
    # 看不到小幫手的程式清單：可能還有 Touka 不認得的在跑
    unseen: bool = False


class LocalFolderProject(BaseModel):
    """用這個資料夾的專案（ADR-0378）；只有這個人自己的."""

    model_config = ConfigDict(frozen=True)

    id: str
    name: str


class LocalFolderView(LocalFolderSeen):
    """設定頁的一列：小幫手回報的，加上誰能用."""

    id: FolderKey
    souls: list[str]
    projects: list[LocalFolderProject] = Field(default_factory=list)


class LocalFolderRemembered(BaseModel):
    """清單上沒有、但還記得給誰的（沒有開放，或小幫手沒有回報它）；再開放就沿用."""

    id: FolderKey
    name: str
    souls: list[str]
    projects: list[LocalFolderProject] = Field(default_factory=list)


class LocalSoulChoice(BaseModel):
    """可以挑的靈魂。``shared``：還有別的擁有者，不能挑；``missing_tools``：還沒勾的本機工具."""

    id: str
    shared: bool = False
    missing_tools: list[str] = Field(default_factory=list)


class LocalWorkspaceWish(LocalWorkspaceRequest):
    """設定頁新增（``adding``）或放寬一個工作區；五格設定的規則和 ``LocalWorkspaceRequest`` 一樣.

    ``souls``：做好之後給哪些靈魂用；``project``：從哪個專案的表單送的，只給人看。放寬不改靈魂.
    """

    adding: bool
    souls: list[_Soul] = Field(max_length=MAX_SOULS_PER_FOLDER)
    project: str | None = Field(default=None, max_length=MAX_SOUL_CHARS)

    @field_validator("path")
    @classmethod
    def _as_the_helper_writes_it(cls, path: str) -> str:
        """照小幫手的寫法整理，才對得上名單；整理後可能多一個字."""
        tidy = str(PureWindowsPath(path))
        if len(tidy) > MAX_OPEN_PATH_CHARS:
            msg = "the path is too long"
            raise ValueError(msg)
        return tidy

    @model_validator(mode="after")
    def _only_when_adding(self) -> LocalWorkspaceWish:
        if not self.adding and (self.souls or self.project is not None or self.create):
            msg = "souls, project and create are only for a new workspace"
            raise ValueError(msg)
        return self


class LocalWorkspaceProgress(BaseModel):
    """送出去的那一份做到哪裡。``asking``：等人在小幫手按；``unsure`` 不能說成沒有做.

    ``souls_saved``：這次勾的靈魂存進名單了沒；沒有勾、還沒存的是 ``None``。不說完整路徑.
    ``lease``：順便開的 7 天租約怎樣了，只照小幫手說的（ADR-0398）；沒有要求的是 ``None``.
    """

    ticket: str
    state: Literal["asking", "checking", "done", "not_done", "unsure"]
    code: str | None = None
    id: FolderKey
    name: str
    adding: bool
    souls_saved: bool | None = None
    lease: Literal["waiting", "started", "paused", "already", "not_started", "unsure"] | None = None


class LocalFolderPage(LocalFolderList):
    """設定頁看的：開放名單、誰能用、還能挑誰."""

    folders: list[LocalFolderView] | None = None  # type: ignore[assignment]
    remembered: list[LocalFolderRemembered] = Field(default_factory=list)
    choices: list[LocalSoulChoice] = Field(default_factory=list)
    # 名單檔讀不懂：誰都不能用，要重新挑
    souls_unreadable: bool = False
    # 讀不到有哪些專案在用；不能說成沒有
    projects_unread: bool = False
    # 這個人送出去的工作區設定；小幫手收不收得下（``None``：沒連上，不知道）
    workspace: LocalWorkspaceProgress | None = None
    sets_workspaces: bool | None = None
    # 會不會照設定建資料夾、順便開租約（ADR-0398）；``None`` 也是沒連上
    creates_folders: bool | None = None
