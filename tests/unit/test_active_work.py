"""開發者通道查有沒有工作在跑（ADR-0335 PR 1b）：八類各自算得到，合計是總和.

第 2 題甲的 Docker 更新只在合計是零時做，所以每一類都要真的從各自的登記表算出來。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from src.models.identity import AgentIdentity
from src.services import active_work, reply_in_flight, system_backup
from src.services.active_work import active_work_counts
from src.services.process_registry import ProcessRegistry
from src.services.stream_buffer_service import StreamBufferService
from src.services.subagent_registry import subagent_registry

_ZERO = {
    "streams": 0,
    "activities": 0,
    "sns_replies": 0,
    "subagents": 0,
    "processes": 0,
    "pending_approvals": 0,
    "maintenance": 0,
    "waiting": 0,
}


@pytest.fixture
def quiet(monkeypatch: pytest.MonkeyPatch) -> dict[str, MagicMock]:
    """八個來源都換成空的，各測試再放一筆。"""
    doubles = {
        "stream_buffer_service": MagicMock(
            list_active=MagicMock(return_value=[]), pending_total=MagicMock(return_value=0)
        ),
        "activity_registry": MagicMock(snapshot=MagicMock(return_value={})),
        "subagent_registry": MagicMock(count=MagicMock(return_value=0)),
        "process_registry": MagicMock(total=MagicMock(return_value=0)),
        "approval_service": MagicMock(pending_count=MagicMock(return_value=0)),
    }
    for name, double in doubles.items():
        monkeypatch.setattr(active_work, name, double)
    monkeypatch.setattr(active_work.reply_in_flight, "total", lambda: 0)
    monkeypatch.setattr(active_work, "running_backup_jobs", lambda: 0)
    monkeypatch.setattr(active_work.after_turn, "counts", lambda: 0)
    monkeypatch.setattr(active_work.destructive_ops, "conversations_with_heartbeats", set)
    return doubles


def test_nothing_running_is_zero(quiet: dict[str, MagicMock]) -> None:
    counts = active_work_counts(restoring=False)
    assert counts.model_dump() == {**_ZERO, "total": 0}


@pytest.mark.parametrize(
    ("field", "arrange"),
    [
        (
            "streams",
            lambda d, m: d["stream_buffer_service"].list_active.configure_mock(return_value=[{}]),
        ),
        (
            "streams",
            lambda d, m: d["stream_buffer_service"].pending_total.configure_mock(return_value=1),
        ),
        (
            "activities",
            lambda d, m: d["activity_registry"].snapshot.configure_mock(return_value={"s": {}}),
        ),
        (  # 已經開跑、第一個脈衝還沒登記背景活動的心跳（例如還在看模型健康）
            "activities",
            lambda d, m: m.setattr(
                active_work.destructive_ops, "conversations_with_heartbeats", lambda: {"s"}
            ),
        ),
        ("sns_replies", lambda d, m: m.setattr(active_work.reply_in_flight, "total", lambda: 1)),
        ("subagents", lambda d, m: d["subagent_registry"].count.configure_mock(return_value=1)),
        ("processes", lambda d, m: d["process_registry"].total.configure_mock(return_value=1)),
        (
            "pending_approvals",
            lambda d, m: d["approval_service"].pending_count.configure_mock(return_value=1),
        ),
        ("maintenance", lambda d, m: m.setattr(active_work, "running_backup_jobs", lambda: 1)),
        ("waiting", lambda d, m: m.setattr(active_work.after_turn, "counts", lambda: 1)),
    ],
)
def test_each_kind_counts(
    quiet: dict[str, MagicMock], monkeypatch: pytest.MonkeyPatch, field: str, arrange: object
) -> None:
    arrange(quiet, monkeypatch)  # type: ignore[operator]
    counts = active_work_counts(restoring=False).model_dump()
    assert counts == {**_ZERO, field: 1, "total": 1}


def test_a_heartbeat_that_shows_as_an_activity_is_counted_once(
    quiet: dict[str, MagicMock], monkeypatch: pytest.MonkeyPatch
) -> None:
    quiet["activity_registry"].snapshot.return_value = {"s": {}, "sub": {}}
    monkeypatch.setattr(
        active_work.destructive_ops, "conversations_with_heartbeats", lambda: {"s", "t"}
    )
    assert active_work_counts(restoring=False).activities == 3


def test_a_restore_in_progress_counts_as_maintenance(quiet: dict[str, MagicMock]) -> None:
    assert active_work_counts(restoring=True).maintenance == 1


# --- 三個登記表新加的計數 ---


def test_sns_reply_total_counts_running_replies() -> None:
    assert reply_in_flight.total() == 0
    with (
        reply_in_flight.replying("s1"),
        reply_in_flight.replying("s1"),
        reply_in_flight.replying("s2"),
    ):
        assert reply_in_flight.total() == 3
    assert reply_in_flight.total() == 0


def test_pending_requests_are_counted_until_they_leave() -> None:
    """網頁請求還沒開始串流時（例如在跑 hook）也算在跑。"""
    service = StreamBufferService()
    user = AgentIdentity.for_role("user-1", "normal", is_human=True)
    with (
        service.pending_request("s1", user),
        service.pending_request("s1", user),
        service.pending_request("s2", user),
    ):
        assert service.pending_total() == 3  # 同一個對話兩則也要各算
    assert service.pending_total() == 0


def test_subagent_count() -> None:
    assert subagent_registry.count() == 0
    subagent_registry._running[1] = SimpleNamespace()  # type: ignore[assignment]
    assert subagent_registry.count() == 1


def test_process_total_counts_each_process_once() -> None:
    """同一個行程可能同時登記在對話表與代理人表；只在其中一張表的也要算到。"""
    registry = ProcessRegistry()
    shared, agent_only, session_only = object(), object(), object()
    registry._session_processes["s1"] = {shared, session_only}
    registry._agent_processes["hana"] = {shared, agent_only}
    assert registry.total() == 3


@pytest.mark.asyncio
async def test_backup_jobs_are_counted_while_running() -> None:
    seen: list[int] = []
    await system_backup.run_backup_job(lambda: seen.append(system_backup.running_backup_jobs()))
    assert seen == [1]
    assert system_backup.running_backup_jobs() == 0
