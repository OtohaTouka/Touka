"""回合卡片：這一回合改了哪些檔（ADR-0341 PR 3）.

網頁串流泵與心跳脈衝迴圈在回合開始與結束各拍一次專案快照（``services/git_turn_changes``），
送一個 ``turn_files`` 事件：

- 網頁照事件畫卡片，存在助理節點的 ``changedFiles``；網頁的後端存檔與心跳由
  ``utils/tool_step_collector`` 存同一個欄位（只存驗證過形狀的，見 ``stored_turn_files``）。
- 不送給模型：組歷史只送內容（測試釘住）。

和前端 ``ToukaChat/src/lib/chat/turnFiles.ts`` 同名常數一字不差（測試比對）。
"""

from __future__ import annotations

import re
from typing import Any

TURN_FILES_EVENT = "turn_files"
CHANGED_FILES_FIELD = "changedFiles"
MAX_TURN_FILES = 200
MAX_TURN_COMMITS = 50
MAX_PATH_CHARS = 4096
MAX_PROJECT_CHARS = 200
BUSY = "busy"  # 快照名額滿了：卡片說忙碌，不能無聲
FAILED = "failed"  # 拍快照或比對時意外出錯：卡片說比對出錯，不能無聲
# no_git／outside／unsupported／too_large 只在一頭是那樣時送（開始和結束都是的不送卡片）
_NOT_COMPARED = ("too_large", "timeout", "unsupported", "no_git", "outside")
TURN_FILES_STATES = ("ok", BUSY, FAILED, *_NOT_COMPARED)
FILE_CHANGES = ("added", "modified", "deleted", "unreadable")

_OID = re.compile(r"[0-9a-f]{40}")
_FLAGS = ("config_changed", "truncated", "approximate")


def _count(value: Any, limit: int | None = None) -> bool:
    ok = isinstance(value, int) and not isinstance(value, bool) and value >= 0
    return ok and (limit is None or value <= limit)


def _oid(value: Any) -> bool:
    return value is None or (isinstance(value, str) and _OID.fullmatch(value) is not None)


def _file(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    path, change = item.get("path"), item.get("change")
    lines = [item.get(key) for key in ("additions", "deletions")]
    if (
        not isinstance(path, str)
        or not path
        or len(path) > MAX_PATH_CHARS
        or change not in FILE_CHANGES
        or not _oid(item.get("hash"))
        or not all(value is None or _count(value) for value in lines)
    ):
        return None
    return {"path": path, "change": change, "additions": lines[0], "deletions": lines[1],
            "hash": item.get("hash")}  # fmt: skip


def stored_turn_files(event: Any) -> dict[str, Any] | None:
    """要存進節點的卡片（不含 ``type``）；形狀不對（種類、編號、上限）就整個不存，回 None."""
    if not isinstance(event, dict) or event.get("state") not in TURN_FILES_STATES:
        return None
    project, commits, files = event.get("project"), event.get("commits"), event.get("files")
    named = isinstance(project, str) and 0 < len(project) <= MAX_PROJECT_CHARS
    project_ok = project is None or named
    if (
        not project_ok
        or not _oid(event.get("base"))
        or not _oid(event.get("head"))
        or not (commits is None or _count(commits, MAX_TURN_COMMITS))
        or not _count(event.get("unlisted"))
        or not all(isinstance(event.get(flag), bool) for flag in _FLAGS)
        or not isinstance(files, list)
        or len(files) > MAX_TURN_FILES
    ):
        return None
    stored = [_file(item) for item in files]
    if any(item is None for item in stored):
        return None
    kept = {key: event[key] for key in ("project", "state", "base", "head", "commits", *_FLAGS)}
    return {**kept, "unlisted": event["unlisted"], "files": stored}
