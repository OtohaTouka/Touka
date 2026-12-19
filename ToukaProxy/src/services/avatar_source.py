"""讀形象來源專案裡的 ``touka-avatar/``：入口程式與同一層的圖片（ADR-0351）.

- 只看第一層，不跟隨連結（``resource_manager.git_list``、``project_lstat``、``project_read``）；
  子資料夾與其他檔案不理。
- 入口 ``index.jsx`` 最多 ``MAX_AVATAR_ENTRY_BYTES``、要是 UTF-8；圖片照 ``project_images``
  （png、jpg、webp，單張上限在那裡），最多 ``MAX_AVATAR_IMAGES`` 張、
  合計 ``MAX_AVATAR_TOTAL_BYTES``，超過的、不是圖片的、硬連結、名稱不是合法 UTF-8 的都略過並記原因
  （硬連結與怪名稱在掃描時就略過，不佔張數與總量；名稱照 ``backslashreplace`` 跳脫後才列出）。
- 版本只看名稱、大小、修改時間、ctime、裝置、inode 與連結數（不讀內容）；內容編號（sha256）
  依同一組值快取，沒變的圖不重讀。圖片端點讀到的內容改記進快取（Windows 的 ctime 是建立時間，
  原地改寫再改回修改時間認不出來，靠這一步讓下一次清單拿到新編號）。

讀不了整個形象時丟 ``AvatarUnavailableError``（``reason`` 只是代碼）。同步函式，呼叫端用
``asyncio.to_thread``。
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.services import project_images
from src.services.git_read import hidden_file
from src.services.project_images import ProjectImageError, image_kind, read_project_image
from src.services.resource_manager import resource_manager
from src.utils.git_objects import GIT_TOO_LARGE, GitReadError
from src.utils.repo_paths import split_repo_path

if TYPE_CHECKING:
    from src.services.project_images import ProjectImage

AVATAR_DIR = "touka-avatar"
AVATAR_ENTRY = "index.jsx"
# 和 React 成品的原始碼上限一樣
MAX_AVATAR_ENTRY_BYTES = 256 * 1024
# 分層加表情約 20～40 張，留餘裕；Gemini 1K PNG 約 1～2 MB
MAX_AVATAR_IMAGES = 60
MAX_AVATAR_TOTAL_BYTES = 24 * 1024 * 1024
# 資料夾第一層最多看幾項（含不理的檔案與資料夾）
MAX_AVATAR_DIR_ENTRIES = 500
# 名稱放進回應前要能編成 UTF-8；不能的跳脫後列在略過裡
_NAME_ERRORS = "backslashreplace"
HASH_CACHE_SIZE = 512
VERSION_CHARS = 16

MISSING_FOLDER = "missing_folder"
FOLDER_TOO_LARGE = "folder_too_large"
FOLDER_UNREADABLE = "folder_unreadable"
MISSING_ENTRY = "missing_entry"
ENTRY_TOO_LARGE = "entry_too_large"
ENTRY_NOT_TEXT = "entry_not_text"
ENTRY_UNREADABLE = "entry_unreadable"
TOO_MANY = "too_many"
TOTAL_TOO_LARGE = "total_too_large"


class AvatarUnavailableError(Exception):
    """整個形象讀不了；``reason`` 是上面的代碼之一."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class FileMark:
    """一個檔案的 lstat 摘要：版本與內容編號快取都看這幾個值."""

    name: str
    size: int
    mtime_ns: int
    ctime_ns: int
    dev: int
    ino: int
    nlink: int

    def cache_key(self, root: str) -> tuple[object, ...]:
        """內容編號快取的鍵：專案根加上全部摘要值."""
        return (
            root,
            self.name,
            self.size,
            self.mtime_ns,
            self.ctime_ns,
            self.dev,
            self.ino,
            self.nlink,
        )


@dataclass(frozen=True)
class AvatarScan:
    """掃描結果：入口、要給的圖、掃描時就略過的（名稱, 原因）、版本."""

    entry: FileMark
    images: tuple[FileMark, ...]
    skipped: tuple[tuple[str, str], ...]
    version: str


@dataclass(frozen=True)
class AvatarContent:
    """清單內容：入口程式、圖片（名稱, 大小, sha256）、全部略過的（名稱, 原因）."""

    content: str
    images: tuple[tuple[str, int, str], ...]
    skipped: tuple[tuple[str, str], ...]


class HashCache:
    """``FileMark.cache_key`` → sha256；最多 ``HASH_CACHE_SIZE`` 筆."""

    def __init__(self) -> None:
        """空的快取；跨執行緒用同一把鎖."""
        self._items: OrderedDict[tuple[object, ...], str] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: tuple[object, ...]) -> str | None:
        """有就回並標成最近用過."""
        with self._lock:
            found = self._items.get(key)
            if found is not None:
                self._items.move_to_end(key)
            return found

    def put(self, key: tuple[object, ...], digest: str) -> None:
        """記下；超過上限丟掉最久沒用的."""
        with self._lock:
            self._items[key] = digest
            self._items.move_to_end(key)
            while len(self._items) > HASH_CACHE_SIZE:
                self._items.popitem(last=False)


_HASHES = HashCache()


def _mark(root: str, name: str) -> FileMark | None:
    info = resource_manager.project_lstat(root, (AVATAR_DIR, name))
    if info is None:
        return None
    return FileMark(
        name,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
        info.st_dev,
        info.st_ino,
        info.st_nlink,
    )


def _shown(name: str) -> str | None:
    """不能編成 UTF-8 的名稱（Linux 的非 UTF-8 位元組、Windows 的孤立代理字元）回跳脫後的寫法."""
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return name.encode("utf-8", _NAME_ERRORS).decode("utf-8")
    return None


def _listing(root: str) -> list[tuple[str, str]]:
    try:
        # git_list 數到上限就拒絕：多給一格，剛好 MAX_AVATAR_DIR_ENTRIES 項還收
        entries = resource_manager.git_list(root, (AVATAR_DIR,), MAX_AVATAR_DIR_ENTRIES + 1)
    except GitReadError as exc:
        too_large = exc.reason == GIT_TOO_LARGE
        raise AvatarUnavailableError(FOLDER_TOO_LARGE if too_large else FOLDER_UNREADABLE) from exc
    if entries is None:
        raise AvatarUnavailableError(MISSING_FOLDER)
    return sorted(entries)


def _image_mark(root: str, name: str, kind: str) -> FileMark | str:
    """一張候選圖的 lstat 摘要，或略過的原因."""
    if kind != "file":
        return project_images.LINK if kind == "link" else project_images.INVALID
    if split_repo_path(name) != (name,):
        return project_images.INVALID
    try:
        mark = _mark(root, name)
    except GitReadError:
        return project_images.INVALID
    if mark is None:
        return project_images.MISSING
    if mark.nlink > 1:  # 硬連結：讀的時候也會拒絕，先略過才不佔張數與總量
        return project_images.HIDDEN
    return project_images.TOO_LARGE if mark.size > project_images.MAX_PROJECT_IMAGE_BYTES else mark


def scan_avatar(root: str) -> AvatarScan:
    """列 ``touka-avatar/`` 第一層：入口、要給的圖、略過的圖與版本（不讀內容）."""
    entry: FileMark | None = None
    images: list[FileMark] = []
    skipped: list[tuple[str, str]] = []
    total = 0
    for name, kind in _listing(root):
        if name == AVATAR_ENTRY:
            try:
                entry = _mark(root, name) if kind == "file" else None
            except GitReadError as exc:
                raise AvatarUnavailableError(ENTRY_UNREADABLE) from exc
            if entry is None:
                raise AvatarUnavailableError(ENTRY_UNREADABLE if kind != "file" else MISSING_ENTRY)
            continue
        if image_kind(name) is None:
            continue
        shown = _shown(name)
        if shown is not None:
            skipped.append((shown, project_images.INVALID))
            continue
        mark = _image_mark(root, name, kind)
        if isinstance(mark, str):
            skipped.append((name, mark))
        elif len(images) >= MAX_AVATAR_IMAGES:
            skipped.append((name, TOO_MANY))
        elif total + mark.size > MAX_AVATAR_TOTAL_BYTES:
            skipped.append((name, TOTAL_TOO_LARGE))
        else:
            images.append(mark)
            total += mark.size
    if entry is None:
        raise AvatarUnavailableError(MISSING_ENTRY)
    if entry.size > MAX_AVATAR_ENTRY_BYTES:
        raise AvatarUnavailableError(ENTRY_TOO_LARGE)
    marks = [list(m.cache_key("")[1:]) for m in (entry, *images)]
    digest = hashlib.sha256(json.dumps([marks, skipped]).encode("utf-8")).hexdigest()
    return AvatarScan(entry, tuple(images), tuple(skipped), digest[:VERSION_CHARS])


def _entry_text(root: str) -> str:
    parts = (AVATAR_DIR, AVATAR_ENTRY)
    try:
        found = resource_manager.project_read(root, parts, MAX_AVATAR_ENTRY_BYTES)
    except GitReadError as exc:
        too_large = exc.reason == GIT_TOO_LARGE
        raise AvatarUnavailableError(ENTRY_TOO_LARGE if too_large else ENTRY_UNREADABLE) from exc
    if found is None:
        raise AvatarUnavailableError(MISSING_ENTRY)
    data, info = found
    if hidden_file(parts, info, data):
        raise AvatarUnavailableError(ENTRY_UNREADABLE)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise AvatarUnavailableError(ENTRY_NOT_TEXT) from exc


def read_avatar(root: str, scan: AvatarScan) -> AvatarContent:
    """讀入口程式，算每張圖的內容編號（沒變的用快取）；讀不了的圖略過並記原因."""
    content = _entry_text(root)
    images: list[tuple[str, int, str]] = []
    skipped = list(scan.skipped)
    for mark in scan.images:
        key = mark.cache_key(root)
        digest = _HASHES.get(key)
        if digest is None:
            try:
                digest = read_project_image(root, (AVATAR_DIR, mark.name)).digest
            except ProjectImageError as exc:
                skipped.append((mark.name, exc.reason))
                continue
            _HASHES.put(key, digest)
        images.append((mark.name, mark.size, digest))
    return AvatarContent(content, tuple(images), tuple(skipped))


def read_listed_image(root: str, name: str) -> ProjectImage | None:
    """清單裡有這個名稱才讀；不在清單回 None，讀不了丟 ``ProjectImageError``.

    讀到的內容編號改記進快取：檔案原地改寫、摘要值全都沒變時，下一次清單才拿得到新的編號。
    """
    mark = next((m for m in scan_avatar(root).images if m.name == name), None)
    if mark is None:
        return None
    image = read_project_image(root, (AVATAR_DIR, name))
    _HASHES.put(mark.cache_key(root), image.digest)
    return image
