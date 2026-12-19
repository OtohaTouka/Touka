"""靈魂形象來源端點的請求與回應（ADR-0351）.

形象來源＝一個靈魂、一位人類，指到那位人類自己在專用空間裡的一個專案；畫面從專案的
``touka-avatar/`` 讀入口程式與同一層的圖片。清單不給路徑，只給檔名、大小與內容編號。
"""

from __future__ import annotations

from pydantic import BaseModel, Field

MAX_ID_CHARS = 128


class AvatarSourceRequest(BaseModel):
    """設定形象來源：哪個靈魂（正式 ID）、哪個專案."""

    agent_id: str = Field(min_length=1, max_length=MAX_ID_CHARS)
    project_id: str = Field(min_length=1, max_length=MAX_ID_CHARS)


class AvatarSourceView(BaseModel):
    """設好的形象來源；``updated_at`` 是 epoch 毫秒."""

    agent_id: str
    project_id: str
    updated_at: int


class AvatarSourceCleared(BaseModel):
    """清掉形象來源；``removed`` 是原本有沒有設."""

    agent_id: str
    removed: bool


class AvatarImageInfo(BaseModel):
    """清單裡的一張圖：檔名（只有一段）、位元組數、內容的 sha256."""

    name: str
    size: int
    hash: str


class AvatarSkipped(BaseModel):
    """略過的一張圖與原因代碼（``too_large``、``too_many``、``total_too_large``、``not_image``…）."""

    name: str
    reason: str


class AvatarManifest(BaseModel):
    """形象清單.

    ``changed`` 是 False 時（``since`` 和 ``version`` 相同）不給內容與圖片，畫面沿用手上的。
    """

    agent_id: str
    project_id: str
    version: str
    changed: bool
    content: str | None = None
    images: list[AvatarImageInfo] = Field(default_factory=list)
    skipped: list[AvatarSkipped] = Field(default_factory=list)
