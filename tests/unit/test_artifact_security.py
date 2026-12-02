"""Unit tests for artifact path traversal and IDOR security fixes (TDD)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from memory_server.models.mission import Task, TaskStatus
from pydantic import ValidationError
from src.main import app
from src.models.identity import AgentIdentity
from src.routers import ui_sessions
from src.services.agent_service import agent_service
from src.services.identity_router import get_verified_identity
from src.utils.async_db import SessionBinding

# 定義測試身份
SUPERVISOR_IDENTITY = AgentIdentity.for_role(
    agent_id="MockSupervisorAgent_Test",
    role="base",
    capabilities=["can_supervise_dispatch"],
)


def _override(identity):
    app.dependency_overrides[get_verified_identity] = lambda: identity


def _clear():
    app.dependency_overrides.clear()


# ===========================================================================
# 1. Pydantic validation tests (Path Traversal 防禦)
# ===========================================================================

def test_task_artifact_ref_safe_paths():
    """驗證安全的相對路徑能通過驗證。"""
    t1 = Task(
        id="t1",
        description="safe file",
        status=TaskStatus.TODO,
        artifact_ref="src/main.py",
    )
    assert t1.artifact_ref == "src/main.py"

    t2 = Task(
        id="t2",
        description="safe files list",
        status=TaskStatus.TODO,
        artifact_refs=["src/main.py", "tests/test.py"],
    )
    assert t2.artifact_refs == ["src/main.py", "tests/test.py"]


def test_task_artifact_ref_traversal_rejected():
    """驗證包含 .. 的路徑穿越被拒絕。"""
    with pytest.raises(ValidationError) as exc_info:
        Task(
            id="t1",
            description="traversal file",
            status=TaskStatus.TODO,
            artifact_ref="../etc/passwd",
        )
    assert "Path traversal detected" in str(exc_info.value)

    with pytest.raises(ValidationError) as exc_info:
        Task(
            id="t2",
            description="traversal files list",
            status=TaskStatus.TODO,
            artifact_refs=["src/main.py", "../../users.json"],
        )
    assert "Path traversal detected" in str(exc_info.value)


def test_task_artifact_ref_absolute_rejected():
    """驗證絕對路徑被拒絕。"""
    # Unix 絕對路徑
    with pytest.raises(ValidationError) as exc_info:
        Task(
            id="t1",
            description="absolute file",
            status=TaskStatus.TODO,
            artifact_ref="/etc/passwd",
        )
    assert "Absolute paths are not allowed" in str(exc_info.value)

    # Windows 絕對路徑
    with pytest.raises(ValidationError) as exc_info:
        Task(
            id="t2",
            description="absolute file win",
            status=TaskStatus.TODO,
            artifact_ref="C:" + "\\Windows\\system32\\cmd.exe",
        )
    assert "Absolute paths are not allowed" in str(exc_info.value)

    with pytest.raises(ValidationError) as exc_info:
        Task(
            id="t3",
            description="absolute file win drive",
            status=TaskStatus.TODO,
            artifact_ref="d:" + "/Touka/config/users.json",
        )
    assert "Absolute paths are not allowed" in str(exc_info.value)

    # List 包含絕對路徑
    with pytest.raises(ValidationError) as exc_info:
        Task(
            id="t4",
            description="absolute files list",
            status=TaskStatus.TODO,
            artifact_refs=["src/main.py", "/etc/passwd"],
        )
    assert "Absolute paths are not allowed" in str(exc_info.value)


# ===========================================================================
# 2. 任務清單讀取入口（ADR-0343 PR 4 拿掉舊的 /ui/mission）
# ===========================================================================
# 舊入口的登入、越權、標頭與回應形狀檢查，由 test_task_list_endpoint_security.py 接手（對照表在
# PR 4 交件）。這裡留督導那條：舊入口讓帶 can_supervise_dispatch 的代理人用標頭讀外部派工那張；
# 新入口不看標頭，外部派工那張也不出現在對話裡。


def test_task_list_supervisor_header_does_not_reach_the_dispatch_board(monkeypatch):
    """督導帶 X-Touka-Soul-ID: DispatchAgent：讀的仍是存檔綁的那個代理人的這段對話."""
    read = []

    class _SpyManager:
        async def get_current_mission(self, identity, target_agent_id=None, *, conversation=None):
            read.append((identity.agent_id, target_agent_id, conversation))

    async def binding(_session_id):
        return SessionBinding(SUPERVISOR_IDENTITY.agent_id, None)

    monkeypatch.setattr(ui_sessions.session_service, "session_binding", binding)
    monkeypatch.setattr(agent_service, "identify_agent", lambda value: {"agent_id": value})
    monkeypatch.setattr(ui_sessions, "MissionManager", lambda: _SpyManager())
    _override(SUPERVISOR_IDENTITY)
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/ui/sessions/chat/task-list", headers={"X-Touka-Soul-ID": "DispatchAgent"})
    _clear()
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"board": None}
    assert read == [(SUPERVISOR_IDENTITY.agent_id, None, "chat")]
