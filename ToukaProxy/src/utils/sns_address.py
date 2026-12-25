"""外人的訊息在叫誰（ADR-0327 修訂）：哪些 ``@`` 是點名，名字偵測前先拿掉信箱與網址.

純函式。白名單由呼叫端傳入（小寫別名 → 靈魂）。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from src.utils.group_member_view import ALIAS_CHAR_CLASS

if TYPE_CHECKING:
    from collections.abc import Mapping

# 前面緊接英數字、底線、減號的 @ 是信箱之類，「英數字/@」是網址，都不是點名；
# 別名最多 50 字（M3：量詞有上限）
MENTION = re.compile(
    rf"(?<![a-zA-Z0-9_\-])(?<![a-zA-Z0-9]/)@({ALIAS_CHAR_CLASS}{{1,50}})(?!{ALIAS_CHAR_CLASS})"
)
# 開頭有 lookbehind、中間不回頭，所以很長的一串字也是線性時間
_ADDRESS = re.compile(r"https?://[!-~]+|(?<![\w.+-])[\w.+-]++@[\w.-]+", re.ASCII | re.IGNORECASE)


def group_mentions_only(text: str, souls: Mapping[str, str]) -> str | None:
    """點到白名單裡的名字時，回「其他 @ 都換成全形」的文字給群聊解析；沒有點到人回 ``None``.

    同一個靈魂只算第一次：一則外人訊息最多讓每個靈魂各回一次。
    """
    first = {souls.get(m[1].lower()): m.start() for m in reversed([*MENTION.finditer(text)])}
    named = {at for soul, at in first.items() if soul is not None}
    if not named:
        return None
    return "".join("＠" if ch == "@" and i not in named else ch for i, ch in enumerate(text))


def without_addresses(text: str) -> str:
    """拿掉信箱與網址：``ann@example.com`` 不是在叫 Ann."""
    return _ADDRESS.sub(" ", text)
