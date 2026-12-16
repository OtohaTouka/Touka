"""這一輪那則的送出紀錄：測試用的可用狀態與現在的專案世代（第二批 PR-B0）."""

from __future__ import annotations

from typing import Any

from src.utils.owner_message import ProjectScopeNow, SentState
from src.utils.user_intent import chat_intent_attended

SCOPE_NOW = ProjectScopeNow("game", "token-1", folder_matches=True)


def sent_state(author: str = "human", **changes: Any) -> SentState:
    """``author`` 這一輪剛從輸入框送出的那則（「跑測試」）；專案世代和 ``SCOPE_NOW`` 相同."""
    values: dict[str, Any] = {
        "author_user_id": author,
        "content_matches": True,
        "project_id": SCOPE_NOW.project_id,
        "scope_token": SCOPE_NOW.scope_token,
        "seq": 7,
        "edit_root_node_id": "u1",
        "written_now": True,
        "is_latest": True,
        "intent": chat_intent_attended([{"role": "user", "content": "跑測試"}]),
        **changes,
    }
    return SentState(**values)


class ScopeNow:
    """假的「現在的專案世代」：可以中途換掉或丟例外，並數被讀了幾次."""

    def __init__(self) -> None:
        self.value: ProjectScopeNow | Exception | None = SCOPE_NOW
        self.reads = 0

    async def __call__(self, _session_id: str | None) -> ProjectScopeNow | None:
        self.reads += 1
        if isinstance(self.value, Exception):
            raise self.value
        return self.value
