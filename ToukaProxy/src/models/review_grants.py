"""授權清單給畫面看的樣子（第二批 PR-B1，ADR-0357）."""

from __future__ import annotations

from pydantic import BaseModel


class ReviewGrantView(BaseModel):
    """一筆有效的長期授權.

    ``quote`` 是伺服器存的完整原話；``scope_text`` 是審查員的理解，不是人的話；
    ``session_only``＝只在說這句話的那段對話有效。
    """

    id: str
    quote: str
    scope_text: str
    session_only: bool
    source_session_id: str
    created_at: int


class ReviewGrantList(BaseModel):
    """這個專案現在有效的清單，新的在前."""

    grants: list[ReviewGrantView]
