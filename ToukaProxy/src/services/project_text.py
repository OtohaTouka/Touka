"""讀專案裡的一個文字檔，給輸入框的 ``@檔案`` 附在訊息後面（ADR-0363 PR 6）.

和讀專案圖片同一套：根不解析、整條路不跟隨連結、金鑰類檔名或內容當成不能看。
同步函式（會讀檔），非同步的呼叫端用 ``asyncio.to_thread``。
"""

from __future__ import annotations

from typing import Final

from src.services.git_read import hidden_file
from src.services.resource_manager import resource_manager
from src.utils.git_objects import GIT_TOO_LARGE, GitReadError
from src.utils.repo_paths import split_repo_path

MAX_TEXT_BYTES: Final = 64 * 1024

MISSING = "missing"
NOT_TEXT = "not_text"
TOO_LARGE = "too_large"
NOT_ALLOWED = "not_allowed"


class ProjectTextError(Exception):
    """這個檔不能附；``reason`` 是上面的代碼之一."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def read_project_text(root: str, path: str) -> str:
    """讀專案根底下的 ``path``（``/`` 分隔的相對路徑）；不能附丟 ``ProjectTextError``."""
    parts = split_repo_path(path)
    if parts is None:
        raise ProjectTextError(NOT_ALLOWED)
    try:
        found = resource_manager.project_read(root, parts, MAX_TEXT_BYTES)
    except GitReadError as exc:
        reason = TOO_LARGE if exc.reason == GIT_TOO_LARGE else NOT_ALLOWED
        raise ProjectTextError(reason) from exc
    if found is None:
        raise ProjectTextError(MISSING)
    data, info = found
    if hidden_file(parts, info, data):
        raise ProjectTextError(NOT_ALLOWED)
    if b"\0" in data:
        raise ProjectTextError(NOT_TEXT)
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ProjectTextError(NOT_TEXT) from exc
