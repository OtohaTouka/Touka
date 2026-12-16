"""請審查員看使用者較早說過的那句（第二批 PR-B2b，ADR-0357）：一輪的狀態與比對（禁令 18）.

代理人交的字只用來找是哪一則；給審查員看的、記進授權清單的都是伺服器存的原文。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from src.utils.own_words import flat, own_words

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.utils.owner_message import OwnMessage

MIN_QUOTE_CHARS: Final = 8
MAX_QUOTE_CHARS: Final = 200
MAX_CITATIONS_PER_TURN: Final = 3  # 記滿就拒絕，不擠掉舊的
MAX_CITE_ATTEMPTS_PER_TURN: Final = 10


@dataclass(eq=False)
class TurnCitations:
    """這一輪請審查員看的話；``candidates`` 是第一次引用時讀的，之後同一輪都用這份."""

    attempts: int = 0
    cited: list[OwnMessage] = field(default_factory=list)
    candidates: list[OwnMessage] | None = None


def find_quote(quote: str, candidates: Sequence[OwnMessage]) -> list[OwnMessage]:
    """自己說的部分（不含程式碼區塊與引文）含這段字的訊息；太短、太長一律找不到.

    同一句話一字不差說過好幾次的，只算最新那則（``candidates`` 新的在前）。
    """
    wanted = flat(quote)
    if not MIN_QUOTE_CHARS <= len(wanted) <= MAX_QUOTE_CHARS:
        return []
    found: dict[str, OwnMessage] = {}
    for message in candidates:
        if wanted in flat(own_words(message.text)):
            found.setdefault(message.text, message)
    return list(found.values())
