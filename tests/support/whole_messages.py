"""存檔裡什麼都帶著的兩則訊息，以及舊對話庫的資料列怎麼還原回一則（ADR-0264 修訂）.

剪裁、換家、切分三條路都拿它核對「存進舊對話庫再拿出來，一欄不少」。``UNSEEN`` 是只在圖片、
步驟、思考、改過的回覆原本寫的（``replacedContent``）這類欄位裡的字：查對話列出的那幾則與總數、隨機回想都不可以
出現它們。附件、插話、步驟的，查對話時另外列、讀那一則時給（ADR-0277）；
``replacedContent`` 哪裡都不給。
"""

from __future__ import annotations

import contextlib
import copy
import json
from typing import TYPE_CHECKING, Any

from memory_server.services import legacy_store

if TYPE_CHECKING:
    from pathlib import Path

ASKED_AT = 1_778_601_600_000
_IMAGE = "data:image/png;base64,UNSEENIMAGE" + "A" * 2_000
_MASKED = "Authorization: [REDACTED]"

ASKED: dict[str, Any] = {
    "id": "ask",
    "parentId": None,
    "childrenIds": ["reply"],
    "role": "user",
    "content": "please look at the photo",
    "timestamp": ASKED_AT,
    "origin": "touch",
    "attachment": {
        "type": "image", "url": _IMAGE, "name": "UNSEENNAME.png", "size": 2_000,
        "mime": "image/png", "relpath": "uploads/photo.png", "text": "UNSEENATTACHED",
    },
}
REPLY: dict[str, Any] = {
    "id": "reply",
    "parentId": "ask",
    "childrenIds": ["next"],
    "role": "assistant",
    "content": "it is a cat",
    "name": "Alice",
    "model": "synthetic-model",
    "timestamp": ASKED_AT + 60_000,
    "steps": [
        {
            "id": "s1", "tool": "read", "status": "success", "textAt": 3, "durationMs": 12,
            "args": {"path": "UNSEENPATH", "header": _MASKED}, "result": {"text": "UNSEENRESULT"},
        },
        {
            "id": "s2", "tool": "shell", "status": "error", "errorClass": "denied",
            "approval": {"decision": "rejected", "reviewReason": "UNSEENREASON"},
        },
    ],
    "progress": {"react_slots": {"kind": "react_slots", "current": 2, "total": 50}},
    "thinking": "UNSEENTHOUGHT",
    "replacedContent": "UNSEENFIRSTDRAFT",
    "interjections": [{"id": "i1", "text": "UNSEENWAIT", "status": "delivered", "step": 1}],
    "interruptions": [{"step": 1}],
    "notices": [{"kind": "tool_timing", "params": {"tool": "UNSEENNOTICE", "seconds": 3}}],
    "changedFiles": {"files": [{"path": "UNSEENFILE.py", "added": 3, "removed": 1}]},
    "generationFailed": True,
    "generationStopped": True,
    "interrupted": True,
    "endedBy": "budget",
    "stepsDropped": 4,
    "deliveryFailed": True,
    "deliveryPlatform": "discord",
}
UNSEEN = "UNSEEN"


def whole_messages() -> list[dict[str, Any]]:
    """一問一答的副本，改了不影響別的測試."""
    return copy.deepcopy([ASKED, REPLY])


def expected_whole(node: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """這則存進舊對話庫再拿出來應有的樣子：只少 ``childrenIds``、多整則的記號."""
    kept = {key: value for key, value in node.items() if key != "childrenIds"}
    return {**kept, "archived_whole": True, **changes}


def stored_count(_identity: Any, payload: list[dict[str, Any]], _label: str) -> int:
    """假的歸檔照真的那樣回：這批有幾則就確認幾則（剪裁拿它和樹核對，對不上就不剪）."""
    return sum(len(item["messages"]) for item in payload)


def archived(database: Path) -> dict[str, dict[str, Any]]:
    """舊對話庫裡的每一列還原成一則（列編號 → 那一則）；直接讀檔，不經要測的程式."""
    with contextlib.closing(legacy_store.sqlite3.connect(database)) as conn:
        rows = conn.execute(
            "SELECT id, parent_id, role, content, timestamp, metadata FROM messages ORDER BY rowid"
        ).fetchall()
    return {
        row_id: {
            "id": row_id, "parentId": parent, "role": role, "content": content,
            "timestamp": timestamp, **json.loads(metadata),
        }
        for row_id, parent, role, content, timestamp, metadata in rows
    }
