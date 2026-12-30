"""會影響靈魂做事的設定什麼時候變了（ADR-0397）：記哪些、值只有哪幾種、一筆長什麼樣.

紀錄不是授權：能不能做什麼一律看原本的設定，不看這裡。
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Final

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator
from src.models.local_bridge import HELPER_VERSION
from src.utils.hidden_text import remove_hidden_characters

if TYPE_CHECKING:
    from collections.abc import Mapping

MAX_NAME_CHARS: Final = 40
# 「沒有這一項」：還沒開放、沒給、沒有租約、沒有配對
NONE: Final = "none"


class ChangedBy(StrEnum):
    """誰改的；分不出來就說分不出來."""

    USER = "user"  # 這一筆的 person 自己在 Touka 按的
    TOUKA = "touka"  # 有人在 Touka 的設定改的；不說是誰
    HELPER = "helper"  # 有人在小幫手視窗按的
    AUTO = "auto"  # 沒有人按：到期、斷線、更新
    SOUL = "soul"  # 靈魂自己用工具改的
    UNKNOWN = "unknown"


class ChangeKind(StrEnum):
    """記哪幾種；要告訴靈魂時照這個順序排."""

    NETWORK = "network"
    FOLDER = "folder"
    FOLDER_USABLE = "folder_usable"
    GIVEN = "given"
    SHARED = "shared"
    LEASE = "lease"
    HELPER = "helper"
    HELPER_VERSION = "helper_version"
    PAIRING = "pairing"


# 每一種收哪些值（整串符合）。讀和寫都驗，不合的不用
VALUES: Final[Mapping[ChangeKind, str]] = {
    ChangeKind.NETWORK: "off|on",
    ChangeKind.FOLDER: "none|read|write|run",
    ChangeKind.FOLDER_USABLE: "no|yes",
    ChangeKind.GIVEN: "none|yes",
    ChangeKind.SHARED: "yes",
    ChangeKind.LEASE: "none|on|paused",
    ChangeKind.HELPER: "off|on",
    ChangeKind.HELPER_VERSION: HELPER_VERSION.pattern,
    ChangeKind.PAIRING: "none|on",
}


def is_value(kind: ChangeKind, value: str) -> bool:
    """這一種收不收這個值."""
    return re.fullmatch(VALUES[kind], value) is not None


def shown_name(name: str) -> str:
    """使用者取的名稱：拿掉看不見的字元、壓成一行、截短."""
    flat = " ".join(remove_hidden_characters(name, allowed="\n\t", ignorable=True)[0].split())
    return flat[:MAX_NAME_CHARS].rstrip()


class Told(BaseModel):
    """記的當下決定要告訴誰：收回之後才查就查不到了。只拿來比對，不給模型、不匯出."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    souls: list[str]
    projects: list[str]


class EnvironmentChange(BaseModel):
    """某一項在什麼時候從什麼變成什麼."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    seq: int = Field(default=0, ge=0)  # 存好才有；順序看它，不看時間
    kind: ChangeKind
    subject: str = Field(default="", pattern=r"^([0-9a-f]{64})?$")  # 資料夾的指紋；不給模型
    name: Annotated[str, BeforeValidator(shown_name)] = ""
    person: str = ""  # 只說給這個人；空的是不限，下面兩個一樣
    soul: str = ""
    session: str = ""
    told: Told | None = None
    before: str = Field(max_length=80)
    value: str = Field(max_length=80)
    by: ChangedBy
    since_ms: int = Field(ge=0)  # 什麼時候變的（或什麼時候發現的）
    after_ms: int | None = Field(default=None, ge=0)  # None：時間是準的；不然在這和 since_ms 之間

    @model_validator(mode="after")
    def _known_values(self) -> EnvironmentChange:
        known = is_value(self.kind, self.value) and (
            self.before == NONE or is_value(self.kind, self.before)
        )
        if not known or self.before == self.value:
            msg = "not a change Touka knows"
            raise ValueError(msg)
        return self
