"""輸入框 ``@檔案`` 端點的回應（ADR-0363 PR 6）."""

from __future__ import annotations

from pydantic import BaseModel


class ProjectFileText(BaseModel):
    """一個檔的全文；``path`` 照請求的寫法."""

    path: str
    text: str
