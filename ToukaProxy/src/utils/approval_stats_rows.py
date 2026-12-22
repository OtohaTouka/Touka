"""核准卡統計檔的列：組列、嚴格讀回、彙總（純函式，ADR-0355）.

統計檔只放固定分類與工具名：不寫對話、使用者、代理人或任何理由文字，時間只到分鐘。讀回時逐行
解碼、逐欄核對集合，不合的列略過並計數，一列壞資料不會讓整塊統計失效。
"""

from __future__ import annotations

import csv
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from src.utils.review_codes import (
    AUTO_ALLOW_CODES,
    BLOCK_CODES,
    CARD_OUTCOMES,
    CARD_REASONS,
    CARD_SURFACES,
    GRANT_CODES,
    HUMAN_ONLY_DETAILS,
    REVIEW_CODES,
    STATS_VERDICTS,
    asked_model,
    is_stats_tool_name,
    normalize_review_code,
    stats_tool_name,
)
from src.utils.time_utils import format_epoch_to_taipei

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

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

HEADERS: Final = [
    "minute_epoch",
    "kind",
    "tool",
    "review_code",
    "asked_model",
    "verdict",
    "reason",
    "surface",
    "outcome",
    "detail",  # 第二批 A3：只有人能核准的原因（只有 human_only 的卡有）
]
# 第二批 A3 之前的檔是 9 欄：照讀，缺的那一欄當空的（輪替留下的舊檔、同一檔新舊混在一起都一樣）
LEGACY_HEADERS: Final = HEADERS[:-1]
MAX_APPROVAL_STATS_LINE: Final = 512  # 位元組；我們自己寫的列遠小於這個
FUTURE_SKEW_SECONDS: Final = 300  # 時間晚於「現在＋5 分鐘」的列不收
MAX_TOP_TOOLS: Final = 20
_SECONDS_PER_DAY: Final = 86_400
_REVIEW_VERDICTS: Final = ("allow", "escalate", "deny")
_BOM: Final = "\ufeff"  # 寫成跳脫字元：看不見的字面值容易被誤刪


@dataclass(frozen=True)
class StatsRow:
    """讀回的一列（欄位都已核對過）。"""

    minute_epoch: int
    kind: str
    tool: str
    review_code: str | None
    asked_model: bool | None
    verdict: str
    reason: str
    surface: str
    outcome: str
    detail: str = ""


def minute_of(epoch: float) -> int:
    """時間往下取整到分鐘."""
    whole = int(epoch)
    return whole - whole % 60


def review_row(minute_epoch: int, tool: object, code: ReviewCode, verdict: str) -> list[str]:
    """一次審查判決。``stopped`` 其實沒轉人，判決欄留空."""
    shown = "" if code == "stopped" or verdict not in _REVIEW_VERDICTS else verdict
    return [
        str(minute_epoch),
        "review",
        stats_tool_name(tool),
        code,
        "1" if asked_model(code) else "0",
        shown,
        "",
        "",
        "",
        "",
    ]


def card_row(
    minute_epoch: int,
    tool: object,
    *,
    reason: CardReason,
    surface: CardSurface,
    review_code: ReviewCode | None,
    outcome: CardOutcome,
    detail: HumanOnlyDetail | None = None,
) -> list[str]:
    """一張卡的結局；``detail``（只有人能核准的原因）只寫在 human_only 的卡."""
    return [
        str(minute_epoch),
        "card",
        stats_tool_name(tool),
        review_code or "",
        "",
        "",
        reason,
        surface,
        outcome,
        detail if reason == "human_only" and detail else "",
    ]


def grant_row(minute_epoch: int, tool: object, code: GrantCode) -> list[str]:
    """授權清單的一個變動（ADR-0357）：碼放在結局那一欄，不帶原話與範圍."""
    return [str(minute_epoch), "grant", stats_tool_name(tool), "", "", "", "", "", code, ""]


def block_row(minute_epoch: int, tool: object, code: BlockCode) -> list[str]:
    """沒有跳卡就被擋的一次（舊終端通道，ADR-0355 第二批 A3）：碼放在結局那一欄."""
    return [str(minute_epoch), "block", stats_tool_name(tool), "", "", "", "", "", code, ""]


def auto_allow_row(minute_epoch: int, tool: object, code: AutoAllowCode) -> list[str]:
    """沒問審查員就放行的一次（ADR-0371）：碼放在結局那一欄，不算卡."""
    return [str(minute_epoch), "auto_allow", stats_tool_name(tool), "", "", "", "", "", code, ""]


# 只有工具名和結局那一欄的列：種類 → 結局可以是哪些碼
_OUTCOME_ONLY_KINDS: Final[dict[str, tuple[str, ...]]] = {
    "grant": GRANT_CODES,
    "block": BLOCK_CODES,
    "auto_allow": AUTO_ALLOW_CODES,
}


def _complete_lines(data: bytes, *, from_start: bool) -> list[bytes]:
    lines = data.split(b"\n")
    lines.pop()  # 最後一段沒有換行：可能寫到一半（空字串時也是這一段）
    if not from_start and lines:
        lines.pop(0)  # 從檔案中間讀起，第一列不完整
    return lines


def _decode(line: bytes, *, first: bool) -> str | None:
    if len(line) > MAX_APPROVAL_STATS_LINE or b"\x00" in line:
        return None
    try:
        text = line.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if first:
        text = text.removeprefix(_BOM)
    return text.rstrip("\r")


def _epoch(text: str, now: float) -> int | None:
    try:
        value = int(text)
    except ValueError:
        return None
    if value < 0 or value > now + FUTURE_SKEW_SECONDS:
        return None
    return value


def _review_fields(fields: Sequence[str]) -> tuple[str, bool, str] | None:
    code, asked, verdict = fields[3], fields[4], fields[5]
    if code not in REVIEW_CODES or asked not in ("0", "1") or verdict not in STATS_VERDICTS:
        return None
    if asked != ("1" if asked_model(normalize_review_code(code)) else "0"):
        return None
    if any(fields[6:]):
        return None
    return code, asked == "1", verdict


def _card_fields(fields: Sequence[str]) -> tuple[str | None, str, str, str, str] | None:
    code, reason, surface, outcome, detail = fields[3], fields[6], fields[7], fields[8], fields[9]
    if code and code not in REVIEW_CODES:
        return None
    if any(fields[4:6]):
        return None
    if reason not in CARD_REASONS or surface not in CARD_SURFACES or outcome not in CARD_OUTCOMES:
        return None
    if detail and (reason != "human_only" or detail not in HUMAN_ONLY_DETAILS):
        return None
    return code or None, reason, surface, outcome, detail


def _outcome_only(fields: Sequence[str], codes: tuple[str, ...]) -> bool:
    """grant、block、auto_allow 這幾種列只有工具名和結局那一欄的碼."""
    return fields[8] in codes and not any(fields[3:8]) and not fields[9]


def _parse_fields(fields: Sequence[str], now: float) -> StatsRow | None:
    if len(fields) == len(LEGACY_HEADERS):
        fields = [*fields, ""]
    if len(fields) != len(HEADERS) or not is_stats_tool_name(fields[2]):
        return None
    epoch = _epoch(fields[0], now)
    if epoch is None:
        return None
    kind, tool = fields[1], fields[2]
    if kind == "review":
        review = _review_fields(fields)
        if review is None:
            return None
        code, asked, verdict = review
        return StatsRow(epoch, kind, tool, code, asked, verdict, "", "", "")
    if kind == "card":
        card = _card_fields(fields)
        if card is None:
            return None
        code_or_none, reason, surface, outcome, detail = card
        return StatsRow(epoch, kind, tool, code_or_none, None, "", reason, surface, outcome, detail)
    codes = _OUTCOME_ONLY_KINDS.get(kind)
    if codes is not None and _outcome_only(fields, codes):
        return StatsRow(epoch, kind, tool, None, None, "", "", "", fields[8])
    return None


def parse_lines(data: bytes, *, from_start: bool, now: float) -> tuple[list[StatsRow], int]:
    """讀回一段檔案內容：回（有效的列、略過的列數）；表頭不算略過."""
    rows: list[StatsRow] = []
    skipped = 0
    for index, raw in enumerate(_complete_lines(data, from_start=from_start)):
        text = _decode(raw, first=from_start and index == 0)
        if text is None:
            skipped += 1
            continue
        if not text:
            continue
        try:
            fields = next(csv.reader([text]))
        except (csv.Error, StopIteration):
            skipped += 1
            continue
        if fields in (HEADERS, LEGACY_HEADERS):
            continue
        row = _parse_fields(fields, now)
        if row is None:
            skipped += 1
            continue
        rows.append(row)
    return rows, skipped


def _counts(values: Iterable[str], order: Sequence[str]) -> list[dict[str, Any]]:
    counter = Counter(values)
    return [{"code": code, "count": counter[code]} for code in order if counter[code]]


def _day(epoch: int) -> str:
    return format_epoch_to_taipei(epoch)[0][:10]


def summarize(
    rows: Sequence[StatsRow], *, days: int, now: float, skipped_rows: int
) -> dict[str, Any]:
    """彙總最近 ``days`` 天；分類一律是 ``[{code, count}]``，不帶任何自由文字."""
    since = now - days * _SECONDS_PER_DAY
    recent = [row for row in rows if since <= row.minute_epoch <= now + FUTURE_SKEW_SECONDS]
    cards = [row for row in recent if row.kind == "card"]
    reviews = [row for row in recent if row.kind == "review"]
    grants = [row for row in recent if row.kind == "grant"]
    blocks = [row for row in recent if row.kind == "block"]
    auto_allows = [row for row in recent if row.kind == "auto_allow"]
    tools = Counter(row.tool for row in cards).most_common(MAX_TOP_TOOLS)
    per_day = Counter(_day(row.minute_epoch) for row in cards)
    return {
        "days": days,
        "oldest_epoch": rows[0].minute_epoch if rows else None,
        "cards_total": len(cards),
        "by_outcome": _counts((row.outcome for row in cards), CARD_OUTCOMES),
        "by_reason": _counts((row.reason for row in cards), CARD_REASONS),
        "by_surface": _counts((row.surface for row in cards), CARD_SURFACES),
        "by_review_code": _counts(
            (row.review_code for row in cards if row.review_code), REVIEW_CODES
        ),
        "by_human_only_detail": _counts(
            (row.detail for row in cards if row.detail), HUMAN_ONLY_DETAILS
        ),
        "top_tools": [{"tool": tool, "count": count} for tool, count in tools],
        "reviews_total": len(reviews),
        "reviews_asked_model": sum(1 for row in reviews if row.asked_model),
        "reviews_by_code": _counts(
            (row.review_code for row in reviews if row.review_code), REVIEW_CODES
        ),
        "reviews_by_verdict": _counts(
            (row.verdict for row in reviews if row.verdict), _REVIEW_VERDICTS
        ),
        "grants_by_code": _counts((row.outcome for row in grants), GRANT_CODES),
        "blocks_by_code": _counts((row.outcome for row in blocks), BLOCK_CODES),
        "auto_allows_by_code": _counts((row.outcome for row in auto_allows), AUTO_ALLOW_CODES),
        "per_day": [{"date": day, "count": per_day[day]} for day in sorted(per_day)],
        "skipped_rows": skipped_rows,
    }
