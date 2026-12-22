"""P5c：/stats 回應內含『上次未完成的背景任務』(interrupted_runs)。

沿用 daily_quota / background_activity 的 /stats fold 技巧（免改 openapi/api.ts）。
"""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from src.main import app
from src.models.identity import AgentIdentity
from src.routers import stats
from src.services import turn_checkpoints
from src.services.autonomy import autonomy_service
from src.services.identity_router import get_verified_identity
from src.services.resource_manager import resource_manager
from src.utils.async_db import SessionBinding, SessionPersistenceError


def test_stats_includes_interrupted_runs():
    """/stats 折入 interrupted_runs，內容反映服務偵測到的未完成背景任務。"""
    sample = [{"session_id": "s1", "agent": "Alice", "total": 5, "started_at": 100.0}]
    app.dependency_overrides[get_verified_identity] = lambda: AgentIdentity.for_role(
        agent_id="QuotaTester", role="admin"
    )
    try:
        with TestClient(app) as client:
            # lifespan 啟動掃描會先重設 _interrupted_runs；於掃描後再注入，確保被讀到
            autonomy_service._interrupted_runs = sample
            resp = client.get("/v1/stats")
        assert resp.status_code == 200
        body = resp.json()
        assert "interrupted_runs" in body
        runs = body["interrupted_runs"]
        assert isinstance(runs, list)
        assert len(runs) == 1
        assert runs[0]["agent"] == "Alice"
        assert runs[0]["total"] == 5
    finally:
        autonomy_service._interrupted_runs = []
        app.dependency_overrides.clear()


def _turn() -> turn_checkpoints.InterruptedTurn:
    return turn_checkpoints.InterruptedTurn(
        session_id="t1",
        assistant_node_id="a",
        requester_id="turn-owner",
        agent="Alice",
        started_at=5000,
        steps_done=1,
        steps_unknown=2,
    )


def _runs_seen_by(monkeypatch, viewer, binding) -> list[dict]:
    """``binding``：對話現在綁誰、誰的（``session_binding`` 的回傳值或丟出的例外）."""
    lookup = (
        AsyncMock(side_effect=binding)
        if isinstance(binding, Exception)
        else AsyncMock(return_value=binding)
    )
    monkeypatch.setattr(turn_checkpoints.session_service, "session_binding", lookup)
    app.dependency_overrides[get_verified_identity] = lambda: viewer
    try:
        with TestClient(app) as client:
            monkeypatch.setattr(turn_checkpoints, "_interrupted", {"t1": _turn()})
            autonomy_service._interrupted_runs = []
            body = client.get("/v1/stats").json()
    finally:
        app.dependency_overrides.clear()
    return body["interrupted_runs"]


_OWNER = AgentIdentity.for_role("turn-owner", "normal", is_human=True)


@pytest.mark.parametrize(
    ("viewer", "listed"),
    [
        (_OWNER, ["t1"]),
        (AgentIdentity.for_role("turn-admin", "admin", is_human=True), []),
        (AgentIdentity.for_role("Alice", "Owner"), []),
    ],
)
def test_stats_lists_an_interrupted_turn_only_for_its_requester(monkeypatch, viewer, listed):
    """網頁那一輪（kind=turn，ADR-0364）只給那一輪的請求者本人看；管理員、靈魂都看不到."""
    runs = _runs_seen_by(monkeypatch, viewer, SessionBinding("Alice", "turn-owner"))
    assert [run["session_id"] for run in runs] == listed
    for run in runs:
        assert run == {
            "kind": "turn", "session_id": "t1", "agent": "Alice", "started_at": 5.0,
            "steps_unknown": 2,
        }


def test_turn_hidden_after_session_deleted(monkeypatch):
    """對話已刪：不列，也從記憶體清掉（ADR-0364 已知限制，A2 解除）."""
    assert _runs_seen_by(monkeypatch, _OWNER, None) == []
    assert turn_checkpoints.interrupted_turn("t1") is None


def test_turn_hidden_when_requester_loses_access(monkeypatch):
    """對話換了主人、綁的靈魂也不是他的：不列，但留在記憶體（存取可能恢復）."""
    monkeypatch.setattr(resource_manager, "is_owner", lambda _target, _caller: False)
    assert _runs_seen_by(monkeypatch, _OWNER, SessionBinding("Alice", "someone-else")) == []
    assert turn_checkpoints.interrupted_turn("t1") is not None


def test_turn_hidden_when_binding_unreadable(monkeypatch):
    """讀不到對話：不列（讀不到不放寬），也不清掉."""
    assert _runs_seen_by(monkeypatch, _OWNER, SessionPersistenceError()) == []
    assert turn_checkpoints.interrupted_turn("t1") is not None


def test_stats_interrupted_runs_empty_by_default():
    """無未完成任務時 interrupted_runs 為空清單（鍵恆存在）。"""
    app.dependency_overrides[get_verified_identity] = lambda: AgentIdentity.for_role(
        agent_id="QuotaTester", role="admin"
    )
    try:
        with TestClient(app) as client:
            autonomy_service._interrupted_runs = []
            resp = client.get("/v1/stats")
        assert resp.status_code == 200
        assert resp.json().get("interrupted_runs") == []
    finally:
        app.dependency_overrides.clear()



def test_stats_lists_failed_handovers_only_for_souls_you_can_see(monkeypatch):
    """交接失敗要看得到（ADR-0078、ADR-0307）；別人靈魂的不給。"""
    rows = [
        {"agent": "Mine", "old_session": "a", "new_session": "b", "failures": 3, "updated_at": 1},
        {"agent": "Theirs", "old_session": "c", "new_session": "d", "failures": 3, "updated_at": 2},
    ]
    monkeypatch.setattr(stats, "list_failed_handovers", AsyncMock(return_value=rows))
    monkeypatch.setattr(stats, "can_access_session", lambda _who, agent: agent == "Mine")
    app.dependency_overrides[get_verified_identity] = lambda: AgentIdentity.for_role(
        "owner-1", "normal", is_human=True
    )
    try:
        with TestClient(app) as client:
            resp = client.get("/v1/stats")
        assert resp.status_code == 200
        assert [row["agent"] for row in resp.json()["failed_handovers"]] == ["Mine"]
    finally:
        app.dependency_overrides.clear()


def test_stats_still_answers_when_failed_handovers_cannot_be_read(monkeypatch):
    monkeypatch.setattr(stats, "list_failed_handovers", AsyncMock(side_effect=OSError("db")))
    app.dependency_overrides[get_verified_identity] = lambda: AgentIdentity.for_role(
        agent_id="QuotaTester", role="admin"
    )
    try:
        with TestClient(app) as client:
            resp = client.get("/v1/stats")
        assert resp.status_code == 200
        assert resp.json()["failed_handovers"] == []
    finally:
        app.dependency_overrides.clear()
