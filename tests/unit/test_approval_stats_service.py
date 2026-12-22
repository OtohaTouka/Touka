"""核准卡統計的寫入與讀取（ADR-0355）：只 submit、絕不往外丟、輪替、讀尾端、逾時回 503."""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING, get_args

import pytest
from src.core.exceptions import ToukaException
from src.models.approval_stats import NotCountedSurface
from src.models.context import PipelineContext
from src.services import approval_stats as stats_module
from src.services.agent_reset.primitives import RETAINED_STORES
from src.services.approval_stats import (
    NOT_COUNTED,
    ROTATED_FILE,
    STATS_FILE,
    ApprovalStatsService,
    CardStatsTag,
    skip_for,
)
from src.services.audit_service import audit_service

if TYPE_CHECKING:
    from pathlib import Path

TAG = CardStatsTag(reason="auto_review", surface="tool", skip=False, review_code="p7_breaker")


def _drain() -> None:
    ApprovalStatsService._executor.submit(int).result(timeout=10)


@pytest.fixture
def service(tmp_path: Path) -> ApprovalStatsService:
    return ApprovalStatsService(stats_dir=lambda: tmp_path)


def test_default_folder_is_the_audit_stats_folder() -> None:
    current, rotated = ApprovalStatsService()._paths()
    assert current.parent == audit_service.stats_dir
    assert (current.name, rotated.name) == (STATS_FILE, ROTATED_FILE)


@pytest.mark.parametrize(
    ("ctx", "expected"),
    [
        (None, True),
        ({}, True),
        ({"incognito": True}, True),
        ({"incognito": "yes"}, True),
        ({"incognito": False}, False),
    ],
)
def test_skip_for(ctx: dict[str, object] | None, expected: bool) -> None:
    assert skip_for(ctx) is expected


async def test_records_review_and_card_and_reads_them_back(
    service: ApprovalStatsService,
) -> None:
    service.record_review("execute_command", "model", "allow")
    service.record_review("execute_command", "failed:over_budget", "escalate")
    service.record_card(TAG, "execute_command", "rejected")
    _drain()
    summary = await service.summary(7)
    assert summary["cards_total"] == 1
    assert summary["reviews_total"] == 2
    assert summary["reviews_asked_model"] == 1
    assert summary["by_review_code"] == [{"code": "p7_breaker", "count": 1}]
    assert "local_helper" in summary["not_counted"]
    assert summary["skipped_rows"] == 0


def test_skipped_card_writes_nothing(service: ApprovalStatsService, tmp_path: Path) -> None:
    service.record_card(
        CardStatsTag(reason="policy", surface="tool", skip=True), "execute_command", "approved"
    )
    _drain()
    assert not (tmp_path / STATS_FILE).exists()


def test_record_never_raises_when_submit_fails(
    service: ApprovalStatsService, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError  # 關機後 submit 會丟 RuntimeError

    monkeypatch.setattr(ApprovalStatsService._executor, "submit", boom)
    with caplog.at_level(logging.WARNING):
        service.record_review("execute_command", "model", "allow")
        service.record_card(TAG, "execute_command", "approved")
        service.record_block("execute_command", "yolo_chained", skip=False)
        service.record_auto_allow("execute_command", "readonly_command", skip=False)
    assert caplog.text.count("not recorded") == 4


def test_record_never_raises_on_odd_input(service: ApprovalStatsService) -> None:
    service.record_review(object(), object(), object())
    service.record_card(TAG, object(), "approved")
    service.record_block(object(), "yolo_chained", skip=False)
    service.record_auto_allow(object(), "readonly_command", skip=False)
    _drain()


async def test_records_human_only_reason_and_blocks(service: ApprovalStatsService) -> None:
    """第二批 A3：只有人能核准的原因跟著卡寫；沒跳卡就被擋的另外記，無痕不記."""
    human_only = CardStatsTag(reason="human_only", surface="tool", skip=False, detail="F8")
    service.record_card(human_only, "git_write", "rejected")
    service.record_block("execute_command", "yolo_chained", skip=False)
    service.record_block("execute_command", "no_approval_channel", skip=True)
    _drain()
    summary = await service.summary(7)
    assert summary["by_human_only_detail"] == [{"code": "F8", "count": 1}]
    assert summary["blocks_by_code"] == [{"code": "yolo_chained", "count": 1}]
    assert summary["cards_total"] == 1


async def test_reads_a_rotated_file_from_before_the_new_column(
    service: ApprovalStatsService, tmp_path: Path
) -> None:
    """升級前的 9 欄檔輪替成 .1、新檔是 10 欄：兩個一起讀，一列都不略過."""
    legacy = (
        "\ufeffminute_epoch,kind,tool,review_code,asked_model,verdict,reason,surface,outcome\n"
        "120,card,execute_command,,,,human_only,tool,rejected\n"
    )
    (tmp_path / ROTATED_FILE).write_text(legacy, encoding="utf-8")
    service.record_card(TAG, "execute_command", "approved")
    _drain()
    summary = await service.summary(30)
    assert summary["skipped_rows"] == 0
    assert summary["oldest_epoch"] == 120


def test_background_write_failure_only_warns(
    service: ApprovalStatsService, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_a: object, **_k: object) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(stats_module.resource_manager, "append_csv_row", broken)
    with caplog.at_level(logging.WARNING):
        service.record_review("execute_command", "model", "allow")
        _drain()
    assert "write failed" in caplog.text


def test_rotates_when_full(
    service: ApprovalStatsService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(stats_module, "MAX_APPROVAL_STATS_BYTES", 200)
    for _ in range(10):
        service.record_card(TAG, "execute_command", "approved")
    _drain()
    assert (tmp_path / ROTATED_FILE).exists()
    assert (tmp_path / STATS_FILE).stat().st_size < 200 + 100


async def test_reads_rotated_then_current_without_double_count(
    service: ApprovalStatsService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """.1 有 5 列、現在的檔 1 列；上限設成 2.5 列：.1 從尾端讀、丟掉不完整的那列剩 2 列，
    現在的檔從檔頭讀 1 列，合計剛好 3（兩個檔任一個被讀兩次都會變多）."""
    for _ in range(5):
        service.record_card(TAG, "execute_command", "approved")
    _drain()
    (tmp_path / STATS_FILE).rename(tmp_path / ROTATED_FILE)
    service.record_card(TAG, "execute_command", "approved")
    _drain()
    rotated = (tmp_path / ROTATED_FILE).stat().st_size
    current = (tmp_path / STATS_FILE).stat().st_size
    row = (rotated - current) // 4
    header = current - row
    limit = 2 * row + row // 2
    assert header + row <= limit  # 現在的檔整個讀得到
    monkeypatch.setattr(stats_module, "MAX_APPROVAL_STATS_BYTES", limit)
    summary = await service.summary(7)
    assert summary["cards_total"] == 3


async def test_large_file_is_read_from_the_tail(
    service: ApprovalStatsService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for _ in range(5):
        service.record_card(TAG, "execute_command", "approved")
    _drain()
    monkeypatch.setattr(stats_module, "MAX_APPROVAL_STATS_BYTES", 120)
    seen: list[int] = []
    original = stats_module.resource_manager.read_file_tail

    def spy(path: Path, max_bytes: int) -> tuple[bytes, bool]:
        seen.append(max_bytes)
        return original(path, max_bytes)

    monkeypatch.setattr(stats_module.resource_manager, "read_file_tail", spy)
    summary = await service.summary(7)
    assert seen == [120, 120]
    assert summary["cards_total"] < 5


async def test_slow_read_returns_503(
    service: ApprovalStatsService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stats_module, "APPROVAL_STATS_READ_TIMEOUT_S", 0.01)

    def slow(_days: int, _now: float) -> dict[str, object]:
        threading.Event().wait(0.2)
        return {}

    monkeypatch.setattr(service, "_read_sync", slow)
    with pytest.raises(ToukaException) as caught:
        await service.summary(7)
    assert caught.value.status_code == 503
    _drain()


async def test_unreadable_file_returns_503(
    service: ApprovalStatsService, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_a: object, **_k: object) -> tuple[bytes, bool]:
        raise PermissionError("denied")

    monkeypatch.setattr(stats_module.resource_manager, "read_file_tail", broken)
    with pytest.raises(ToukaException) as caught:
        await service.summary(7)
    assert caught.value.status_code == 503


def test_reset_keeps_the_global_stats_file() -> None:
    """統計不分靈魂，重置靈魂時刻意保留；報告裡列出來，不被讀成「全部清光」。"""
    assert STATS_FILE in {name for name, _reason in RETAINED_STORES}


@pytest.mark.parametrize(
    ("ctx", "expected"),
    [
        # 正式聊天路徑的 ctx 是 PipelineContext（Pydantic，不是 Mapping）：e2e 抓到它被一律略過
        (PipelineContext(incognito=False), False),
        (PipelineContext(incognito=True), True),
        # 欄位預設 False：路由一律設定這個欄位，所以預設等於「不是無痕」
        (PipelineContext(), False),
    ],
)
def test_skip_for_reads_the_pipeline_context(ctx: PipelineContext, expected: bool) -> None:
    assert skip_for(ctx) is expected


class _BrokenGet:
    def get(self, _key: str, _default: object = None) -> object:
        raise RuntimeError


@pytest.mark.parametrize("ctx", [object(), _BrokenGet(), 3, "incognito"])
def test_skip_for_unreadable_ctx_is_skipped(ctx: object) -> None:
    assert skip_for(ctx) is True


def test_not_counted_comes_from_the_response_model() -> None:
    """不算在內的審批面只有一份來源：回應模型的 Literal."""
    assert get_args(NotCountedSurface) == NOT_COUNTED


async def test_records_auto_allows_and_skips_incognito(service: ApprovalStatsService) -> None:
    """沒問審查員就放行的一次（ADR-0371）；無痕不記."""
    service.record_auto_allow("execute_command", "readonly_command", skip=False)
    service.record_auto_allow("execute_command", "readonly_command", skip=True)
    _drain()
    summary = await service.summary(7)
    assert summary["auto_allows_by_code"] == [{"code": "readonly_command", "count": 1}]
    assert summary["cards_total"] == 0
