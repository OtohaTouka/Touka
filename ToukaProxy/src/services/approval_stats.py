"""核准卡統計的寫入與讀取（ADR-0355）.

每次審查員的判決、每張核准卡的結局各寫一列到全域 ``stats/approval_cards.csv``。寫入只同步
submit 到自己的單一 worker、絕不往外丟例外：統計壞了不能拖慢或弄壞核准、停止與審查。讀取也排進
同一個 worker，和寫入、輪替自然排隊，兩個檔在同一個工作裡讀完。
"""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, get_args

from src.core.exceptions import ErrorCode, ToukaException
from src.models.approval_stats import NotCountedSurface
from src.services.audit_service import audit_service
from src.services.resource_manager import resource_manager
from src.utils.approval_stats_rows import (
    HEADERS,
    auto_allow_row,
    block_row,
    card_row,
    grant_row,
    minute_of,
    parse_lines,
    review_row,
    summarize,
)
from src.utils.review_codes import (
    normalize_review_code,
)
from src.utils.time_utils import get_current_epoch

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from src.utils.review_codes import (
        AutoAllowCode,
        BlockCode,
        CardOutcome,
        CardReason,
        CardSurface,
        GrantCode,
        HumanOnlyDetail,
        ReviewCode,
    )

logger = logging.getLogger(__name__)

MAX_APPROVAL_STATS_BYTES: Final = 2 * 1024 * 1024
APPROVAL_STATS_READ_TIMEOUT_S: Final = 10.0
STATS_FILE: Final = "approval_cards.csv"
ROTATED_FILE: Final = "approval_cards.1.csv"
# 不經共用核准函式、所以不算進統計的審批面（畫面依碼寫「不含…」）
NOT_COUNTED: Final = get_args(NotCountedSurface)  # 單一來源是回應模型的 Literal


@dataclass(frozen=True)
class CardStatsTag:
    """一張卡的統計分類：為什麼跳卡、哪一種卡、要不要略過（無痕）、審查員的碼、只有人能核准的原因."""

    reason: CardReason
    surface: CardSurface
    skip: bool
    review_code: ReviewCode | None = None
    detail: HumanOnlyDetail | None = None


def skip_for(ctx: object) -> bool:
    """無痕、或不知道是不是無痕都不記（ADR-0086 零殘留）.

    ctx 可能是 dict，也可能是聊天路徑的 ``PipelineContext``（Pydantic，有 ``get`` 但不是 Mapping），
    所以只看有沒有 ``get``。dict 缺這個鍵、讀不了都算不知道；``PipelineContext`` 的欄位預設 False
    （兩個聊天端點一律設定它）。
    """
    getter = getattr(ctx, "get", None)
    if not callable(getter):
        return True
    try:
        return getter("incognito") is not False
    except Exception:
        return True


class ApprovalStatsService:
    """統計檔的寫入器與讀取器；檔案位置沿用稽核的 ``stats`` 資料夾（SSOT）."""

    _executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="approval-stats")

    def __init__(self, stats_dir: Callable[[], Path] | None = None) -> None:
        """``stats_dir`` 測試可注入；預設跟著稽核服務的資料夾."""
        self._stats_dir = stats_dir or (lambda: audit_service.stats_dir)

    def _paths(self) -> tuple[Path, Path]:
        folder = self._stats_dir()
        return folder / STATS_FILE, folder / ROTATED_FILE

    def record_review(self, tool: object, code: object, verdict: object) -> None:
        """記一次審查判決；任何錯誤只記警告."""
        try:
            row = review_row(
                minute_of(get_current_epoch()),
                tool,
                normalize_review_code(code),
                verdict if isinstance(verdict, str) else "",
            )
            self._executor.submit(self._append, row)
        except Exception:
            logger.warning("Approval stats: a review was not recorded", exc_info=True)

    def record_card(self, tag: CardStatsTag, tool: object, outcome: CardOutcome) -> None:
        """記一張卡的結局（無痕不記）；任何錯誤只記警告."""
        try:
            if tag.skip:
                return
            row = card_row(
                minute_of(get_current_epoch()),
                tool,
                reason=tag.reason,
                surface=tag.surface,
                review_code=tag.review_code,
                outcome=outcome,
                detail=tag.detail,
            )
            self._executor.submit(self._append, row)
        except Exception:
            logger.warning("Approval stats: a card was not recorded", exc_info=True)

    def record_grant(self, tool: object, code: GrantCode) -> None:
        """記一次授權清單的變動（ADR-0357）；任何錯誤只記警告."""
        try:
            row = grant_row(minute_of(get_current_epoch()), tool, code)
            self._executor.submit(self._append, row)
        except Exception:
            logger.warning("Approval stats: a grant change was not recorded", exc_info=True)

    def record_block(self, tool: object, code: BlockCode, *, skip: bool) -> None:
        """記一次沒有跳卡就被擋（舊終端通道，ADR-0355 第二批 A3）；無痕不記、任何錯誤只記警告."""
        try:
            if skip:
                return
            row = block_row(minute_of(get_current_epoch()), tool, code)
            self._executor.submit(self._append, row)
        except Exception:
            logger.warning("Approval stats: a block was not recorded", exc_info=True)

    def record_auto_allow(self, tool: object, code: AutoAllowCode, *, skip: bool) -> None:
        """記一次沒問審查員就放行（ADR-0371）；無痕不記、任何錯誤只記警告."""
        try:
            if skip:
                return
            row = auto_allow_row(minute_of(get_current_epoch()), tool, code)
            self._executor.submit(self._append, row)
        except Exception:
            logger.warning("Approval stats: an auto allow was not recorded", exc_info=True)

    def _append(self, row: list[str]) -> None:
        try:
            current, rotated = self._paths()
            size = resource_manager.file_size(current)
            if size is not None and size >= MAX_APPROVAL_STATS_BYTES:
                resource_manager.move_file(current, rotated)
            resource_manager.append_csv_row(current, row, headers=HEADERS)
        except Exception:
            logger.warning("Approval stats: write failed", exc_info=True)

    def _read_sync(self, days: int, now: float) -> dict[str, Any]:
        rows = []
        skipped = 0
        for path in reversed(self._paths()):  # 先讀較舊的 .1
            data, from_start = resource_manager.read_file_tail(path, MAX_APPROVAL_STATS_BYTES)
            part, bad = parse_lines(data, from_start=from_start, now=now)
            rows.extend(part)
            skipped += bad
        summary = summarize(rows, days=days, now=now, skipped_rows=skipped)
        summary["not_counted"] = list(NOT_COUNTED)
        return summary

    async def summary(self, days: int) -> dict[str, Any]:
        """最近 ``days`` 天的彙總；讀不到或逾時回 503."""
        loop = asyncio.get_running_loop()
        now = get_current_epoch()
        try:
            async with asyncio.timeout(APPROVAL_STATS_READ_TIMEOUT_S):
                return await loop.run_in_executor(self._executor, self._read_sync, days, now)
        except (TimeoutError, OSError) as exc:
            logger.warning("Approval stats: read failed (%s)", type(exc).__name__)
            raise ToukaException(ErrorCode.APPROVAL_STATS_UNAVAILABLE) from exc


approval_stats = ApprovalStatsService()
