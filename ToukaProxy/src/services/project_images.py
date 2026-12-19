"""讀專案裡的一張圖片（ADR-0351；形象來源、之後的生圖參考圖與看圖共用）.

- 只收 png、jpg、webp：副檔名和檔頭（``avatar_service.detect_image``）都要對，而且是同一種。
- 經 ``resource_manager.project_read``：根不解析、整條路不跟隨連結，開檔前後比對同一個檔。
- 硬連結、金鑰類檔名或內容、Touka 的密碼檔名當成看不到（``git_read.hidden_file``，
  和讀 git 同一份）。
- 單張上限 ``MAX_PROJECT_IMAGE_BYTES``，只在這裡定義。

被拒丟 ``ProjectImageError``，``reason`` 只是代碼（不帶路徑），呼叫端照代碼說明或略過。
同步函式（會讀檔），非同步的呼叫端用 ``asyncio.to_thread``。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from src.services.avatar_service import detect_image
from src.services.git_read import hidden_file
from src.services.resource_manager import resource_manager
from src.utils.git_objects import GIT_LINK, GIT_TOO_LARGE, GitReadError
from src.utils.repo_paths import split_repo_path

# 單張圖片的上限：Gemini 1K PNG 約 1～2 MB，留一倍餘裕
MAX_PROJECT_IMAGE_BYTES = 4 * 1024 * 1024
_KINDS = {".png": "png", ".jpg": "jpg", ".jpeg": "jpg", ".webp": "webp"}

MISSING = "missing"
NOT_IMAGE = "not_image"
TOO_LARGE = "too_large"
HIDDEN = "hidden"
LINK = "link"
INVALID = "invalid"


class ProjectImageError(Exception):
    """這張圖讀不了；``reason`` 是上面的代碼之一."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ProjectImage:
    """一張讀到的圖片：內容、媒體類型、內容的 sha256（十六進位）."""

    data: bytes
    media_type: str
    digest: str


def image_kind(name: str) -> str | None:
    """看副檔名是哪一種圖片（``png``、``jpg``、``webp``），不是這三種回 None."""
    dot = name.rfind(".")
    return _KINDS.get(name[dot:].casefold()) if dot > 0 else None


def read_project_image(root: str, parts: tuple[str, ...]) -> ProjectImage:
    """讀專案根底下 ``parts`` 這張圖；不合格丟 ``ProjectImageError``."""
    if not parts or split_repo_path("/".join(parts)) != parts:
        raise ProjectImageError(INVALID)
    kind = image_kind(parts[-1])
    if kind is None:
        raise ProjectImageError(NOT_IMAGE)
    try:
        found = resource_manager.project_read(root, parts, MAX_PROJECT_IMAGE_BYTES)
    except GitReadError as exc:
        reason = {GIT_TOO_LARGE: TOO_LARGE, GIT_LINK: LINK}.get(exc.reason, INVALID)
        raise ProjectImageError(reason) from exc
    if found is None:
        raise ProjectImageError(MISSING)
    data, info = found
    if hidden_file(parts, info, data):
        raise ProjectImageError(HIDDEN)
    detected = detect_image(data)
    if detected is None or detected[0] != kind:
        raise ProjectImageError(NOT_IMAGE)
    return ProjectImage(data, detected[1], hashlib.sha256(data).hexdigest())
