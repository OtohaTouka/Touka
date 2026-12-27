"""核准卡統計檔的列（ADR-0355）：寫出的欄位固定、讀回嚴格、只收固定分類."""

from __future__ import annotations

import csv
import io

import pytest
from src.utils.approval_stats_rows import (
    HEADERS,
    LEGACY_HEADERS,
    MAX_APPROVAL_STATS_LINE,
    StatsRow,
    auto_allow_row,
    block_row,
    card_row,
    grant_row,
    minute_of,
    parse_lines,
    review_row,
    summarize,
)

NOW = 1_800_000_000.0
DAY = 86_400


def _csv(
    *rows: list[str], header: bool = True, bom: bool = True, headers: list[str] = HEADERS
) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    if header:
        writer.writerow(headers)
    for row in rows:
        writer.writerow(row)
    text = buffer.getvalue()
    return (("\ufeff" if bom else "") + text).encode("utf-8")


def _card(epoch: float = NOW - 60, **kw: str) -> list[str]:
    base = {
        "tool": "execute_command",
        "reason": "auto_review",
        "surface": "tool",
        "review_code": "p7_breaker",
        "outcome": "approved",
        "detail": "",
    }
    base.update(kw)
    return card_row(
        minute_of(epoch),
        base["tool"],
        reason=base["reason"],  # type: ignore[arg-type]
        surface=base["surface"],  # type: ignore[arg-type]
        review_code=base["review_code"] or None,  # type: ignore[arg-type]
        outcome=base["outcome"],  # type: ignore[arg-type]
        detail=base["detail"] or None,  # type: ignore[arg-type]
    )


def test_headers_are_fixed() -> None:
    assert HEADERS == [
        "minute_epoch",
        "kind",
        "tool",
        "review_code",
        "asked_model",
        "verdict",
        "reason",
        "surface",
        "outcome",
        "detail",
    ]
    assert HEADERS[:-1] == LEGACY_HEADERS  # 第二批 A3 之前的表頭


def test_minute_rounds_down() -> None:
    assert minute_of(1_800_000_059.9) == 1_800_000_000 - 1_800_000_000 % 60


def test_review_row_columns_and_stopped_has_no_verdict() -> None:
    row = review_row(120, "execute_command", "model", "allow")
    assert row == ["120", "review", "execute_command", "model", "1", "allow", "", "", "", ""]
    assert review_row(120, "execute_command", "stopped", "escalate")[5] == ""
    assert review_row(120, "execute_command", "p7_breaker", "escalate")[4] == "0"


def test_review_row_filters_tool_names() -> None:
    assert review_row(120, "=1+1", "model", "allow")[2] == "other"


def test_card_row_columns() -> None:
    row = card_row(
        180,
        "git_write",
        reason="hook",
        surface="tool",
        review_code=None,
        outcome="stopped",
    )
    assert row == ["180", "card", "git_write", "", "", "", "hook", "tool", "stopped", ""]


def test_card_row_writes_the_human_only_reason_only_for_human_only_cards() -> None:
    row = card_row(
        180,
        "execute_command",
        reason="human_only",
        surface="tool",
        review_code=None,
        outcome="rejected",
        detail="write_redirect",
    )
    assert row[-1] == "write_redirect"
    other = card_row(
        180,
        "execute_command",
        reason="policy",
        surface="tool",
        review_code=None,
        outcome="rejected",
        detail="write_redirect",
    )
    assert other[-1] == ""


def test_block_row_columns() -> None:
    row = block_row(240, "execute_command", "yolo_chained")
    assert row == ["240", "block", "execute_command", "", "", "", "", "", "yolo_chained", ""]
    assert grant_row(240, "execute_command", "grant_created")[-1] == ""


def test_rows_written_before_the_new_column_still_read() -> None:
    """舊檔（9 欄表頭與列）照讀，表頭不算略過；新舊表頭混在同一個檔也一樣."""
    legacy_card = ["120", "card", "execute_command", "", "", "", "human_only", "tool", "rejected"]
    legacy_review = ["120", "review", "execute_command", "model", "1", "allow", "", "", ""]
    legacy_grant = ["120", "grant", "execute_command", "", "", "", "", "", "grant_created"]
    old = _csv(legacy_card, legacy_review, legacy_grant, headers=LEGACY_HEADERS)
    rows, skipped = parse_lines(old, from_start=True, now=NOW)
    assert skipped == 0
    assert [r.kind for r in rows] == ["card", "review", "grant"]
    assert rows[0].detail == ""
    mixed = old + _csv(_card(reason="human_only", detail="F8"), bom=False)
    rows, skipped = parse_lines(mixed, from_start=True, now=NOW)
    assert skipped == 0
    assert [r.detail for r in rows] == ["", "", "", "F8"]


def test_parse_round_trip_and_header_not_counted() -> None:
    data = _csv(_card(), review_row(minute_of(NOW - 120), "execute_command", "model", "deny"))
    rows, skipped = parse_lines(data, from_start=True, now=NOW)
    assert skipped == 0
    assert [r.kind for r in rows] == ["card", "review"]
    assert rows[1].verdict == "deny"
    assert rows[1].asked_model is True


@pytest.mark.parametrize(
    "bad",
    [
        ["x", "card", "execute_command", "", "", "", "policy", "tool", "approved"],
        ["nan", "card", "execute_command", "", "", "", "policy", "tool", "approved"],
        ["120", "card", "execute_command", "", "", "", "policy", "tool"],
        ["120", "nope", "execute_command", "", "", "", "policy", "tool", "approved"],
        ["120", "card", "bad name", "", "", "", "policy", "tool", "approved"],
        ["120", "card", "execute_command", "invented", "", "", "policy", "tool", "approved"],
        ["120", "card", "execute_command", "", "", "", "made_up", "tool", "approved"],
        ["120", "card", "execute_command", "", "", "", "policy", "screen", "approved"],
        ["120", "card", "execute_command", "", "", "", "policy", "tool", "exploded"],
        ["120", "review", "execute_command", "model", "2", "allow", "", "", ""],
        ["120", "review", "execute_command", "model", "1", "maybe", "", "", ""],
        ["120", "grant", "execute_command", "", "", "", "", "", ""],
        ["120", "grant", "execute_command", "", "", "", "", "", "approved"],
        ["120", "grant", "execute_command", "", "", "", "policy", "", "grant_created"],
        ["120", "card", "execute_command", "", "", "", "policy", "tool", "grant_created"],
        # 第二批 A3：只有人能核准的原因只收在 human_only 的卡、碼要認得
        ["120", "card", "execute_command", "", "", "", "policy", "tool", "approved", "F8"],
        ["120", "card", "execute_command", "", "", "", "human_only", "tool", "approved", "F9"],
        ["120", "review", "execute_command", "model", "1", "allow", "", "", "", "F8"],
        ["120", "grant", "execute_command", "", "", "", "", "", "grant_created", "F8"],
        ["120", "block", "execute_command", "", "", "", "", "", "yolo_chained", "F8"],
        ["120", "block", "execute_command", "", "", "", "", "", "approved", ""],
        ["120", "block", "execute_command", "", "", "", "policy", "", "yolo_chained", ""],
        ["120", "block", "execute_command", "model", "", "", "", "", "yolo_chained", ""],
        ["120", "card", "execute_command", "", "", "", "policy", "tool", "approved", "", ""],
        # ADR-0371：沒問審查員就放行的列也只有結局那一欄
        ["120", "auto_allow", "execute_command", "", "", "", "", "", "approved", ""],
        ["120", "auto_allow", "execute_command", "", "", "", "", "", "yolo_chained", ""],
        ["120", "auto_allow", "execute_command", "", "", "", "policy", "", "readonly_command", ""],
        ["120", "auto_allow", "execute_command", "", "", "", "", "", "readonly_command", "F8"],
        ["120", "block", "execute_command", "", "", "", "", "", "readonly_command", ""],
    ],
)
def test_bad_rows_are_skipped_and_counted(bad: list[str]) -> None:
    rows, skipped = parse_lines(_csv(bad, _card()), from_start=True, now=NOW)
    assert len(rows) == 1
    assert skipped == 1


def test_grant_changes_round_trip_and_are_counted_apart() -> None:
    """授權清單的變動（ADR-0357）：只有碼，不混進卡與審查的數字."""
    codes = ["grant_created", "grant_created", "grant_rejected"]
    written = [grant_row(minute_of(NOW - 60), "execute_command", code) for code in codes]  # type: ignore[arg-type]
    rows, skipped = parse_lines(_csv(*written, _card()), from_start=True, now=NOW)
    assert skipped == 0
    summary = summarize(rows, days=7, now=NOW, skipped_rows=0)
    assert summary["grants_by_code"] == [
        {"code": "grant_created", "count": 2},
        {"code": "grant_rejected", "count": 1},
    ]
    assert (summary["cards_total"], summary["reviews_total"]) == (1, 0)


def test_future_rows_are_skipped() -> None:
    rows, skipped = parse_lines(_csv(_card(epoch=NOW + 3_600)), from_start=True, now=NOW)
    assert rows == []
    assert skipped == 1


def test_long_lines_nul_and_bad_bytes_skip_only_that_line() -> None:
    good = _csv(_card(), header=False, bom=False)
    long_line = b"120," + b"a" * MAX_APPROVAL_STATS_LINE + b"\n"
    nul_line = b"120,card,execute\x00command,,,,policy,tool,approved\n"
    bad_bytes = b"120,card,\xff\xfe,,,,policy,tool,approved\n"
    data = _csv() + long_line + nul_line + bad_bytes + good
    rows, skipped = parse_lines(data, from_start=True, now=NOW)
    assert len(rows) == 1
    assert skipped == 3


def test_reading_from_the_middle_drops_the_first_partial_line() -> None:
    data = _csv(_card(), _card(outcome="rejected"), header=False, bom=False)
    tail = data[5:]
    rows, skipped = parse_lines(tail, from_start=False, now=NOW)
    assert [r.outcome for r in rows] == ["rejected"]
    assert skipped == 0
    rows, _ = parse_lines(data, from_start=True, now=NOW)
    assert len(rows) == 2


def test_last_line_without_newline_is_dropped() -> None:
    data = _csv(_card()) + b"120,card,execute_command,,,,policy,tool,appr"
    rows, skipped = parse_lines(data, from_start=True, now=NOW)
    assert len(rows) == 1
    assert skipped == 0


def _row(**kw: object) -> StatsRow:
    values: dict[str, object] = {
        "minute_epoch": minute_of(NOW - 60),
        "kind": "card",
        "tool": "execute_command",
        "review_code": None,
        "asked_model": None,
        "verdict": "",
        "reason": "policy",
        "surface": "tool",
        "outcome": "approved",
        "detail": "",
    }
    values.update(kw)
    return StatsRow(**values)  # type: ignore[arg-type]


def test_summarize_counts_by_category_and_window() -> None:
    rows = [
        _row(minute_epoch=minute_of(NOW - 10 * DAY)),  # 檔案裡最舊的一列在最前面
        _row(),
        _row(reason="auto_review", review_code="p7_breaker", outcome="rejected"),
        _row(reason="human_only", surface="verification_cmd", review_code="model"),
        _row(
            kind="review",
            review_code="model",
            asked_model=True,
            verdict="allow",
            reason="",
            surface="",
            outcome="",
        ),
        _row(
            kind="review",
            review_code="stopped",
            asked_model=False,
            verdict="",
            reason="",
            surface="",
            outcome="",
        ),
    ]
    summary = summarize(rows, days=7, now=NOW, skipped_rows=2)
    assert summary["cards_total"] == 3
    assert {c["code"]: c["count"] for c in summary["by_outcome"]} == {
        "approved": 2,
        "rejected": 1,
    }
    assert {c["code"]: c["count"] for c in summary["by_reason"]} == {
        "policy": 1,
        "auto_review": 1,
        "human_only": 1,
    }
    assert {c["code"]: c["count"] for c in summary["by_surface"]} == {
        "tool": 2,
        "verification_cmd": 1,
    }
    # 帶碼的卡不論 reason 都算進原因統計
    assert {c["code"]: c["count"] for c in summary["by_review_code"]} == {
        "p7_breaker": 1,
        "model": 1,
    }
    assert summary["reviews_total"] == 2
    assert summary["reviews_asked_model"] == 1
    assert {c["code"]: c["count"] for c in summary["reviews_by_verdict"]} == {"allow": 1}
    assert summary["skipped_rows"] == 2
    assert summary["oldest_epoch"] == minute_of(NOW - 10 * DAY)
    assert summary["top_tools"] == [{"tool": "execute_command", "count": 3}]


def test_oldest_epoch_is_the_first_row_not_the_minimum() -> None:
    """取最舊那個檔第一列有效資料：後面一列被寫成 1970 也不會讓畫面說資料從 1970 起."""
    rows = [_row(minute_epoch=minute_of(NOW - 2 * DAY)), _row(minute_epoch=0)]
    assert summarize(rows, days=7, now=NOW, skipped_rows=0)["oldest_epoch"] == minute_of(
        NOW - 2 * DAY
    )


def test_per_day_uses_taipei_dates() -> None:
    """台北的一天從 UTC 16:00 開始：分天照台北日期，不照 UTC."""
    midnight_utc = 1_800_000_000 - (1_800_000_000 % DAY)  # 2027-01-15 00:00 UTC
    rows = [
        _row(minute_epoch=midnight_utc - 8 * 3600 - 60),  # 01-14 15:59 UTC＝01-14 23:59 台北
        _row(minute_epoch=midnight_utc - 8 * 3600),  # 01-14 16:00 UTC＝01-15 00:00 台北
        _row(minute_epoch=midnight_utc - 1_800),  # 01-14 23:30 UTC＝01-15 07:30 台北
    ]
    summary = summarize(rows, days=7, now=midnight_utc, skipped_rows=0)
    assert summary["per_day"] == [
        {"date": "2027-01-14", "count": 1},
        {"date": "2027-01-15", "count": 2},
    ]


def test_oldest_epoch_is_none_without_rows() -> None:
    assert summarize([], days=7, now=NOW, skipped_rows=0)["oldest_epoch"] is None


def test_top_tools_capped() -> None:
    rows = [_row(tool=f"tool_{i}") for i in range(30)]
    assert len(summarize(rows, days=7, now=NOW, skipped_rows=0)["top_tools"]) == 20


def test_summarize_counts_human_only_reasons_and_blocks_apart() -> None:
    """原因只算 human_only 的卡；沒跳卡就被擋的另外算，不混進卡數、每天與工具排行."""
    rows = [
        _row(reason="human_only", detail="write_redirect"),
        _row(reason="human_only", detail="write_redirect"),
        _row(reason="human_only", detail="F8"),
        _row(reason="human_only"),  # 舊列：沒有原因
        _row(kind="block", tool="execute_command", reason="", surface="", outcome="yolo_chained"),
        _row(kind="block", tool="other_tool", reason="", surface="", outcome="yolo_chained"),
        _row(kind="block", reason="", surface="", outcome="legacy_unisolated"),
    ]
    summary = summarize(rows, days=7, now=NOW, skipped_rows=0)
    assert summary["by_human_only_detail"] == [
        {"code": "F8", "count": 1},
        {"code": "write_redirect", "count": 2},
    ]
    assert summary["blocks_by_code"] == [
        {"code": "yolo_chained", "count": 2},
        {"code": "legacy_unisolated", "count": 1},
    ]
    assert summary["cards_total"] == 4
    assert sum(day["count"] for day in summary["per_day"]) == 4
    assert summary["top_tools"] == [{"tool": "execute_command", "count": 4}]


def test_auto_allows_round_trip_and_are_counted_apart() -> None:
    """沒問審查員就放行（ADR-0371）：只有碼，不算卡、不進每天與工具排行."""
    row = auto_allow_row(240, "execute_command", "readonly_command")
    expected = ["240", "auto_allow", "execute_command", "", "", "", "", "", "readonly_command", ""]
    assert row == expected
    written = [
        auto_allow_row(minute_of(NOW - 60), "execute_command", "readonly_command")
        for _ in range(3)
    ]
    rows, skipped = parse_lines(_csv(*written, _card()), from_start=True, now=NOW)
    assert skipped == 0
    summary = summarize(rows, days=7, now=NOW, skipped_rows=0)
    assert summary["auto_allows_by_code"] == [{"code": "readonly_command", "count": 3}]
    assert summary["cards_total"] == 1
    assert sum(day["count"] for day in summary["per_day"]) == 1
    assert summary["blocks_by_code"] == []
