"""這個測試裡的靈魂，主人全是管理員.

寫進全系統設定的五個工具只給這種靈魂用（ADR-0377 決定 14），沙盒裡的靈魂預設沒有主人。測工具的
其他行為時掛上 ``admins_own_souls``；擋住誰，由 ``test_system_tools_ownership_security.py`` 測。
"""

from __future__ import annotations

import pytest
from src.tools.builtin import creation


@pytest.fixture
def admins_own_souls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(creation, "only_admins_own", lambda _identity: True)
