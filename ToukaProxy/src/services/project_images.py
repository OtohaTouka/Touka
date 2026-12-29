"""讀專案裡的一張圖片，兩種用途，上限只在這裡定義.

- 給模型與形象（``read_project_image``，ADR-0351）：png、jpg、webp，``MAX_PROJECT_IMAGE_BYTES``。
- 在網頁給人看（``read_shown_picture``，ADR-0386）：多 gif、svg，``MAX_SHOWN_PICTURE_BYTES``。
- 兩種都是副檔名和內容要同一種；經 ``resource_manager.project_read``：根不解析、整條路不跟隨
  連結，開檔前後比對同一個檔。
- 硬連結、金鑰類檔名或內容、Touka 的密碼檔名當成看不到（``git_read.hidden_file``，
  和讀 git 同一份）。

被拒丟 ``ProjectImageError``，``reason`` 只是代碼（不帶路徑），呼叫端照代碼說明或略過。
同步函式（會讀檔），非同步的呼叫端用 ``asyncio.to_thread``。
"""

from __future__ import annotations

import hashlib
import stat
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.services.avatar_service import MEDIA_TYPES, detect_image
from src.services.git_read import hidden_file
from src.services.resource_manager import resource_manager
from src.utils.git_objects import GIT_LINK, GIT_TOO_LARGE, GitReadError
from src.utils.repo_paths import split_repo_path

if TYPE_CHECKING:
    import os

# 單張圖片的上限：Gemini 1K PNG 約 1～2 MB，留一倍餘裕
MAX_PROJECT_IMAGE_BYTES = 4 * 1024 * 1024
MAX_SHOWN_PICTURE_BYTES = 20 * 1024 * 1024  # 給人看的：4K 的 PNG 常超過 4 MB
SVG_HEAD_BYTES = 8 * 1024  # ``<svg`` 要在開頭這一段（前面可以有宣告與註解）
VERSION_CHARS = 32
SHOWN_MEDIA_TYPES = (*MEDIA_TYPES, "image/gif", "image/svg+xml")
_KINDS = {".png": "png", ".jpg": "jpg", ".jpeg": "jpg", ".webp": "webp"}

MISSING = "missing"
NOT_IMAGE = "not_image"
TOO_LARGE = "too_large"
HIDDEN = "hidden"
LINK = "link"
INVALID = "invalid"
NOT_ALLOWED = "not_allowed"  # 給人看的只說這個：不說是連結、金鑰還是壞路徑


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


@dataclass(frozen=True)
class ShownPicture:
    """給人看的一張圖：內容、媒體類型、版本（換過檔就不同）、修改時間（秒）."""

    data: bytes
    media_type: str
    version: str
    modified: float


def _version(info: os.stat_result) -> str:
    """檔案資料的雜湊，不露出原值；不看 ctime：Windows 上 lstat 和開檔後的 fstat 給的不同."""
    marks = (info.st_ino, info.st_size, info.st_mtime_ns)
    return hashlib.sha256(repr(marks).encode()).hexdigest()[:VERSION_CHARS]


def _shown_type(name: str, data: bytes) -> str | None:
    """副檔名和內容是同一種時回媒體類型；svg 只認得是不是文字，能不能跑靠回應的標頭與網頁."""
    if name.endswith(".gif"):
        return "image/gif" if data[:6] in {b"GIF87a", b"GIF89a"} else None
    if name.endswith(".svg"):
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return None
        return "image/svg+xml" if "<svg" in text[:SVG_HEAD_BYTES] and "\0" not in text else None
    detected = detect_image(data)
    return detected[1] if detected and detected[0] == image_kind(name) else None


def read_shown_picture(root: str, path: str, since: str | None = None) -> ShownPicture | None:
    """讀一張給人看的圖；``since`` 還是現在的版本回 None，不合格丟 ``ProjectImageError``."""
    parts = split_repo_path(path)
    if parts is None:
        raise ProjectImageError(NOT_ALLOWED)
    name = parts[-1].casefold()
    if image_kind(name) is None and not name.endswith((".gif", ".svg")):
        raise ProjectImageError(NOT_IMAGE)
    try:
        # 「沒變」也是在回答這個檔的事：不給看的、連結（lstat 回的是連結自己的資料）不走這條
        now = resource_manager.project_lstat(root, parts) if since else None
        plain = now is not None and stat.S_ISREG(now.st_mode) and not hidden_file(parts, now)
        if now and plain and _version(now) == since:
            return None
        found = resource_manager.project_read(root, parts, MAX_SHOWN_PICTURE_BYTES)
    except GitReadError as exc:
        reason = TOO_LARGE if exc.reason == GIT_TOO_LARGE else NOT_ALLOWED
        raise ProjectImageError(reason) from exc
    if found is None:
        raise ProjectImageError(MISSING)
    data, info = found
    if hidden_file(parts, info, data):
        raise ProjectImageError(NOT_ALLOWED)
    media_type = _shown_type(name, data)
    if media_type is None:
        raise ProjectImageError(NOT_IMAGE)
    return ShownPicture(data, media_type, _version(info), info.st_mtime)
