"""核准卡統計端點（ADR-0355）：只給人類管理員、天數有界、回應只有固定分類.

統計服務換成測試資料夾裡的實例；只用合成 ID，不讀 data/。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from src.main import app
from src.models.identity import AgentIdentity
from src.routers import stats as stats_router
from src.services.approval_stats import ApprovalStatsService, CardStatsTag
from src.services.identity_router import get_verified_identity

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

ADMIN = AgentIdentity.for_role(agent_id="zz-stats-admin", role="admin", is_human=True)
ASSUMED_ADMIN = AgentIdentity.for_role(agent_id="zz-stats-assumed", role="admin")  # 代打
USER = AgentIdentity.for_role(agent_id="zz-stats-user", role="normal", is_human=True)
SOUL = AgentIdentity.for_role(agent_id="zz-stats-soul", role="Owner")
TAG = CardStatsTag(reason="auto_review", surface="tool", skip=False, review_code="p7_breaker")


def _drain() -> None:
    ApprovalStatsService._executor.submit(int).result(timeout=10)


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ApprovalStatsService:
    svc = ApprovalStatsService(stats_dir=lambda: tmp_path)
    monkeypatch.setattr(stats_router, "approval_stats", svc)
    return svc


@pytest.fixture
def as_identity() -> Iterator[list[AgentIdentity | None]]:
    holder: list[AgentIdentity | None] = [ADMIN]
    app.dependency_overrides[get_verified_identity] = lambda: holder[0]
    try:
        yield holder
    finally:
        app.dependency_overrides.pop(get_verified_identity, None)


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.mark.parametrize("who", [ASSUMED_ADMIN, USER, SOUL, None])
@pytest.mark.parametrize("path", ["/v1/stats/approvals", "/stats/approvals"])
def test_only_human_admins(service, as_identity, client, who, path) -> None:
    as_identity[0] = who
    assert client.get(path).status_code in (401, 403)


@pytest.mark.parametrize("path", ["/v1/stats/approvals", "/stats/approvals"])
def test_admin_sees_counts_without_free_text(service, as_identity, client, path) -> None:
    service.record_card(TAG, "execute_command", "rejected")
    service.record_review("execute_command", "failed:over_budget", "escalate")
    _drain()
    response = client.get(path)
    assert response.status_code == 200
    body = response.json()
    assert body["cards_total"] == 1
    assert body["by_review_code"] == [{"code": "p7_breaker", "count": 1}]
    assert body["reviews_by_code"] == [{"code": "failed_not_sent", "count": 1}]
    assert body["reviews_asked_model"] == 0
    assert body["days"] == 7
    text = response.text
    for leaked in ("zz-stats", "session", "s1", "reason_text"):
        assert leaked not in text


def test_admin_sees_why_cards_were_human_only_and_blocks(service, as_identity, client) -> None:
    """第二批 A3：只有人能核准的原因、沒跳卡就被擋的次數；都是封閉的碼."""
    human_only = CardStatsTag(reason="human_only", surface="tool", skip=False, detail="variable")
    service.record_card(human_only, "execute_command", "rejected")
    service.record_block("execute_command", "yolo_chained", skip=False)
    service.record_auto_allow("execute_command", "readonly_command", skip=False)
    _drain()
    body = client.get("/v1/stats/approvals").json()
    assert body["by_human_only_detail"] == [{"code": "variable", "count": 1}]
    assert body["blocks_by_code"] == [{"code": "yolo_chained", "count": 1}]
    assert body["auto_allows_by_code"] == [{"code": "readonly_command", "count": 1}]
    assert body["cards_total"] == 1


@pytest.mark.parametrize("days", [0, 31, -1])
def test_days_are_bounded(service, as_identity, client, days) -> None:
    assert client.get(f"/v1/stats/approvals?days={days}").status_code == 422


@pytest.mark.parametrize("days", [1, 30])
def test_day_edges(service, as_identity, client, days) -> None:
    assert client.get(f"/v1/stats/approvals?days={days}").json()["days"] == days


def test_bad_rows_are_counted_not_fatal(service, as_identity, client, tmp_path: Path) -> None:
    service.record_card(TAG, "execute_command", "approved")
    _drain()
    with (tmp_path / "approval_cards.csv").open("ab") as handle:
        handle.write(b"123,card,x\x00y,,,,policy,tool,approved\n")
        handle.write(b"=HYPERLINK(1),card,execute_command,,,,policy,tool,approved\n")
    body = client.get("/v1/stats/approvals").json()
    assert body["cards_total"] == 1
    assert body["skipped_rows"] == 2


def test_unreadable_stats_are_503(service, as_identity, client, monkeypatch) -> None:
    def broken(*_a: object, **_k: object) -> tuple[bytes, bool]:
        raise PermissionError

    monkeypatch.setattr("src.services.approval_stats.resource_manager.read_file_tail", broken)
    assert client.get("/v1/stats/approvals").status_code == 503
