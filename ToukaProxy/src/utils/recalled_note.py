"""「系統當時想起」（ADR-0385）：這一輪的小提示，和下一輪起留在歷史裡的那一行.

那一行由後端組好、和小提示一起存在回覆裡（參數 ``note``），前後端組歷史時都只核對樣子、原樣接在
回覆前面，不各自組字，所以一字不差（前端 ``lib/chat/recalledNote.ts``，黃金案例檔鎖住）。只有日期與
編號：沒有原話，也沒有對話名稱，之後他刪掉那段對話，名稱不會每一輪再送出去。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, NamedTuple

from memory_server.utils.legacy_time import format_taipei

from src.utils.turn_notices import MAX_NOTICE_CHARS, NOTICE_RECALLED, turn_notice_event

if TYPE_CHECKING:
    from collections.abc import Sequence

_OPEN = "〔系統當時想起（系統附加，回覆時不要寫這段）："
_CLOSE = "〕"
# 存檔的樹是瀏覽器寫的：只收後端真的寫得出來的，塞不進別的話。先後固定：最多一段「哪幾天 的對話」、
# 最多八段「日期 #編號」、最多兩段「你記下的 日期」、最後最多一段「提過「詞」n 次」；詞是
# ``recall_select`` 切得出的三種（兩個中文字、英數、日期）。至少一段，最後不能多一個分隔。前端同一條
_DATE = "(?:[0-9]{4}/[0-9]{2}/[0-9]{2}|日期不明)"
_NEXT = f"(?:；(?!{_CLOSE})|(?={_CLOSE}))"
_WORD = "提過「(?:[㐀-鿿]{2}|[a-z0-9_]{2,20}|[0-9]{1,2}(?:月|/[0-9]{1,2}))」[0-9]{1,7} 次"
_NOTE_RE = re.compile(
    f"{_OPEN}(?!{_CLOSE})(?:{_DATE}(?:～{_DATE})? 的對話{_NEXT})?"
    f"(?:{_DATE} #[0-9a-f]{{16}}{_NEXT}){{0,8}}"
    f"(?:你記下的 {_DATE}{_NEXT}){{0,2}}(?:{_WORD})?{_CLOSE}"
)


class Shown(NamedTuple):
    """放到靈魂面前的一則（給人看的部分）；欄位名就是小提示的參數名."""

    session: str
    title: str
    at: int  # 毫秒；不明是 0，存檔裡的怪數字也可能原樣在這裡
    ref: str
    project: str = ""  # 專案名稱；不在專案裡是空的


class Often(NamedTuple):
    """「提過幾次」那一行；日期是毫秒，都不明是 None（小提示就不帶）."""

    word: str
    times: int
    first: int | None
    last: int | None


def recalled_notice(
    shown: Sequence[Shown], often: Often | None, noted: Sequence[int] = (),
    days: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """這一輪的小提示：每則一組參數（``title_1``、``at_1``…）、提過幾次、歷史那一行.

    ``noted``：靈魂自己記下的那幾件是哪天記的；``days``：列了哪一段時間（他在問日期）。
    """
    parts = [f"{_day(one.at)} #{one.ref}" for one in shown]
    params: dict[str, Any] = {"count": len(shown)}
    for number, one in enumerate(shown, 1):
        params |= {f"{name}_{number}": value for name, value in one._asdict().items()}
    text = f"💭 想起了 {len(shown)} 則以前說過的話"
    if noted:
        params |= {"noted": len(noted), **{f"noted_{n}": at for n, at in enumerate(noted, 1)}}
        parts += [f"你記下的 {_day(at)}" for at in noted]
        text = text if shown else f"💭 想起了 {len(noted)} 件自己記下的事"
    if days is not None:
        params |= {"day_from": days[0], "day_to": days[1]}
        span = "～".join(dict.fromkeys(map(_day, days)))
        parts.insert(0, f"{span} 的對話")
        text = f"{text}，翻了 {span} 的對話" if shown or noted else f"💭 翻了 {span} 的對話"
    if often is not None:
        params |= often._asdict()
        parts.append(f"提過「{often.word}」{often.times} 次")
        text = text if shown or noted or days else f"💭 想起以前常提到「{often.word}」"
    note = f"{_OPEN}{'；'.join(parts)}{_CLOSE}"
    if len(note) >= MAX_NOTICE_CHARS:  # 八則、兩件都放滿時裝不下「提過」：不寫它，整行才不會被截斷
        note = f"{_OPEN}{'；'.join(parts[:-1])}{_CLOSE}"
    return turn_notice_event(NOTICE_RECALLED, text, note=note, **params)


def _day(at: int) -> str:
    # 用斜線：``sanitize_history`` 會把「2026-09-12…」整行當成模型抄的時間拿掉
    day = format_taipei(at, with_time=False, unknown="日期不明")
    return day.removesuffix(" Asia/Taipei").replace("-", "/")


def recall_note(node: dict[str, Any]) -> str:
    """這則回覆的「系統當時想起」；沒有、或樣子不對回空字串."""
    notices = node.get("notices")
    for notice in notices if isinstance(notices, list) else ():
        if isinstance(notice, dict) and notice.get("kind") == NOTICE_RECALLED:
            params = notice.get("params")
            note = params.get("note") if isinstance(params, dict) else None
            return note if isinstance(note, str) and _NOTE_RE.fullmatch(note) else ""
    return ""
