"""小幫手的版本資料夾：清單、指標，以及開啟前的核對（ADR-0358）。

安裝時複製成兩份：版本資料夾裡的這一份，和啟動檔旁邊的那一份。啟動檔載入不到 ``touka_local``，
所以這個檔只用標準函式庫，不匯入小幫手的其他檔（測試釘住）。一鍵更新不會換啟動檔旁邊的那份：改這裡
之前先想舊的啟動檔還開不開得了新版，開不了就把 ``LAYOUT`` 加一。

核對擋的是裝到一半、檔案壞掉、混進別的檔。擋不到用同一個 Windows 帳號執行的程式，也不證明
這一版是官方的。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

# 安裝版面：資料夾怎麼放、清單與指標的格式、啟動檔怎麼開。不同就只能用一行指令重裝
LAYOUT: Final = 2
MANIFEST_FILE: Final = "manifest.json"
POINTER_FILE: Final = "current.json"
LAUNCHER_FILE: Final = "__main__.py"
PACKAGE: Final = "touka_local"
MAX_FILES: Final = 128
MAX_FILE_BYTES: Final = 1024 * 1024
_MAX_MANIFEST_BYTES: Final = 64 * 1024
_MAX_POINTER_BYTES: Final = 4 * 1024
# 指標換檔時有一瞬間正式檔與暫存檔都讀不到
_RETRY_SECONDS: Final = 0.2

# 代理人改得到電腦上 Touka 資料夾裡的 README，所以不寫「照 README」
REINSTALL_HELP: Final = (
    "請到 GitHub 的 Touka 官方頁面（https://github.com/OtohaTouka/Touka），"
    "選和你的 Touka 同一個分支（main 或 dev），打開 ToukaLocal 資料夾的說明，複製那一行重新安裝。"
    "不要用這台電腦上 Touka 資料夾裡的那份，也不要貼聊天裡給的。"
)

SWITCH_STATE: Final = "switch_state"
SWITCH_PYTHON: Final = "switch_python"
NOT_NEWER: Final = "not_newer"
LESS_SAFE: Final = "less_safe"

_HASH: Final = re.compile(r"[0-9a-f]{64}")
_RELEASE: Final = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}")
_FOLDER: Final = re.compile(r"app-([0-9a-f]{64})")
_MODULE: Final = re.compile(PACKAGE + r"/([a-z_][a-z0-9_]*)\.py")
# Windows 把這些名字（加副檔名也算）當裝置
_DEVICES: Final = frozenset(
    {"con", "prn", "aux", "nul", *(f"{port}{n}" for port in ("com", "lpt") for n in range(10))}
)
_NEEDED: Final = frozenset(
    f"{PACKAGE}/{name}.py" for name in ("__init__", "app", "fsops", "versions")
)
_NUMBERS: Final = ("layout", "state_format", "security_level", "protocol")
_RELEASES: Final = ("version", "python")
_HASHES: Final = ("python_sha256", "launcher_sha256")


class VersionUnusable(Exception):
    """這個版本或指標不能用；內容是給人看的原因。"""


@dataclass(frozen=True)
class Manifest:
    """一個版本的清單。"""

    layout: int
    # 紀錄格式：不同就不能直接換過去
    state_format: int
    # 修一次安全問題就加一，只增不減
    security_level: int
    protocol: int
    version: str
    python: str
    python_sha256: str
    launcher_sha256: str
    files: Mapping[str, str]


@dataclass(frozen=True)
class Pointer:
    """目前開哪一版、上一版是哪一版（清單的 sha256）。"""

    current: str
    previous: str | None


def digest_of(data: bytes) -> str:
    """sha256，小寫。"""
    return hashlib.sha256(data).hexdigest()


def folder_name(digest: str) -> str:
    """版本資料夾的名稱。"""
    return f"app-{digest}"


def running_digest(helper_dir: Path, module_file: Path) -> str | None:
    """正在跑的程式是哪一版；不是從版本資料夾跑起來的（例如開發時）就是 None。"""
    folder = module_file.parent.parent
    match = _FOLDER.fullmatch(folder.name)
    return match[1] if match is not None and folder.parent == helper_dir else None


def _no_repeats(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _load(data: bytes, limit: int, what: str) -> dict[str, Any]:
    payload: object = None
    if len(data) <= limit:
        with contextlib.suppress(ValueError, RecursionError):
            payload = json.loads(data.decode("utf-8"), object_pairs_hook=_no_repeats)
    if not isinstance(payload, dict):
        raise VersionUnusable(f"{what}讀不懂")
    return payload


def _is_text(value: object, pattern: re.Pattern[str]) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _is_file_list(value: object) -> bool:
    if not isinstance(value, dict) or len(value) > MAX_FILES or not set(value) >= _NEEDED:
        return False
    for name, sha256 in value.items():
        match = _MODULE.fullmatch(name)
        if match is None or match[1] in _DEVICES or not _is_text(sha256, _HASH):
            return False
    return True


def parse_manifest(data: bytes) -> Manifest:
    """讀清單；欄位不多不少，檔名只收 ``touka_local`` 裡的模組。"""
    payload = _load(data, _MAX_MANIFEST_BYTES, "版本清單")
    good = (
        set(payload) == {*_NUMBERS, *_RELEASES, *_HASHES, "files"}
        # True 也是 int，所以比型別
        and all(type(payload[name]) is int and payload[name] > 0 for name in _NUMBERS)
        and all(_is_text(payload[name], _RELEASE) for name in _RELEASES)
        and all(_is_text(payload[name], _HASH) for name in _HASHES)
        and _is_file_list(payload["files"])
    )
    if not good:
        raise VersionUnusable("版本清單讀不懂")
    return Manifest(**payload)


def pointer_text(pointer: Pointer) -> str:
    """指標檔的內容。"""
    return json.dumps({"current": pointer.current, "previous": pointer.previous})


def parse_pointer(data: bytes) -> Pointer:
    """讀指標。"""
    payload = _load(data, _MAX_POINTER_BYTES, "目前版本的紀錄")
    if set(payload) == {"current", "previous"}:
        current, previous = payload["current"], payload["previous"]
        if _is_text(current, _HASH) and (
            previous is None or (_is_text(previous, _HASH) and previous != current)
        ):
            return Pointer(current, previous)
    raise VersionUnusable("目前版本的紀錄讀不懂")


def _read(path: Path, limit: int) -> bytes:
    """多讀一個位元組：超過上限的檔由呼叫的人擋下。"""
    with path.open("rb") as handle:
        return handle.read(limit + 1)


def _read_pointer_bytes(file: Path) -> bytes | None:
    """正式檔不在才讀暫存檔，和 ``fsops.read_durable_text`` 相同（測試核對）。"""
    for candidate in (file, file.with_name(f"{file.name}.new")):
        try:
            return _read(candidate, _MAX_POINTER_BYTES)
        except FileNotFoundError:
            continue
        except OSError:
            return None
    return None


def read_pointer(helper_dir: Path) -> Pointer:
    """讀目前版本；讀不到隔一下再試一次。"""
    file = helper_dir / POINTER_FILE
    data = _read_pointer_bytes(file)
    if data is None:
        time.sleep(_RETRY_SECONDS)
        data = _read_pointer_bytes(file)
    if data is None:
        raise VersionUnusable("找不到目前版本的紀錄")
    return parse_pointer(data)


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _names(folder: Path) -> set[str]:
    if _is_link(folder) or not folder.is_dir():
        raise VersionUnusable("版本的資料夾不見了或不對")
    return {entry.name for entry in folder.iterdir()}


def _checked_file(path: Path, limit: int, sha256: str) -> bytes:
    if not _is_link(path) and path.is_file():
        data = _read(path, limit)
        if len(data) <= limit and digest_of(data) == sha256:
            return data
    raise VersionUnusable(f"版本裡的檔案不對：{path.name}")


def _verify(folder: Path, digest: str) -> Manifest:
    top, modules = _names(folder), _names(folder / PACKAGE)
    manifest = parse_manifest(_checked_file(folder / MANIFEST_FILE, _MAX_MANIFEST_BYTES, digest))
    if manifest.layout != LAYOUT:
        raise VersionUnusable("安裝的方式和這一版不同")
    if top != {MANIFEST_FILE, PACKAGE} or modules != {n.split("/")[1] for n in manifest.files}:
        raise VersionUnusable("版本的資料夾裡有多的或少的檔案")
    for name, sha256 in manifest.files.items():
        _checked_file(folder / name, MAX_FILE_BYTES, sha256)
    return manifest


def verify(helper_dir: Path, digest: str) -> Manifest:
    """整個版本資料夾和指紋相符才回傳清單：不多不少、沒有連結。"""
    try:
        return _verify(helper_dir / folder_name(digest), digest)
    except OSError as exc:
        raise VersionUnusable(f"版本的檔案讀不到（{exc}）") from exc


def open_current(helper_dir: Path) -> Path:
    """啟動檔用：核對目前的版本，回傳要載入的資料夾。"""
    digest = read_pointer(helper_dir).current
    verify(helper_dir, digest)
    return helper_dir / folder_name(digest)


@dataclass(frozen=True)
class WayBack:
    """換回上一版要寫的指標，以及它的版號。"""

    pointer: str
    version: str


def way_back(helper_dir: Path, opened: Path) -> WayBack | None:
    """剛打開就壞的那一版能不能換回上一版：指標還指著它、兩版都完整、不會少掉安全修補。"""
    try:
        pointer = read_pointer(helper_dir)
        if folder_name(pointer.current) != opened.name or pointer.previous is None:
            return None
        mine, other = verify(helper_dir, pointer.current), verify(helper_dir, pointer.previous)
    except VersionUnusable:
        return None
    if switch_problem(mine, other) is not None or other.security_level < mine.security_level:
        return None
    return WayBack(pointer_text(Pointer(pointer.previous, pointer.current)), other.version)


def switch_problem(mine: Manifest, other: Manifest) -> str | None:
    """兩個都核對過的版本能不能直接換；版面不同的核對時就擋下了。"""
    if mine.state_format != other.state_format:
        return SWITCH_STATE
    if (mine.python, mine.python_sha256) != (other.python, other.python_sha256):
        return SWITCH_PYTHON
    return None


def release_key(version: str) -> tuple[int, ...]:
    """版號用數字比：``0.10.0`` 比 ``0.9.0`` 新，用字串比剛好相反。"""
    if _RELEASE.fullmatch(version) is None:
        raise VersionUnusable("版號讀不懂")
    return tuple(int(part) for part in version.split("."))


def upgrade_problem(mine: Manifest, new: Manifest) -> str | None:
    """從網路來的版本能不能一鍵換上：只升不降（換回上一版看 ``switch_problem``）。"""
    if release_key(new.version) <= release_key(mine.version):
        return NOT_NEWER
    if (mine.python, mine.python_sha256) != (new.python, new.python_sha256):
        return SWITCH_PYTHON
    if new.security_level < mine.security_level or new.state_format < mine.state_format:
        return LESS_SAFE
    return None
