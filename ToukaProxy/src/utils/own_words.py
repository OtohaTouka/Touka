"""一則訊息裡自己說的部分：拿掉程式碼區塊與引文（第二批 PR-B2，ADR-0357；純函式，禁令 18）."""

from __future__ import annotations

import re

_FENCE_LINE = re.compile(r"\s*(`{3,}|~{3,})(.*)")
_FENCE_START = re.compile(r"`{3,}|^\s*~{3,}")
_SAME_LINE_FENCE = re.compile(r"`{3,}[^`]+`{3,}")


def own_words(text: str) -> str:
    """拿掉程式碼區塊與 ``>`` 開頭的引文行；區塊沒關就拿到最後."""
    kept: list[str] = []
    fence = ""
    for line in text.splitlines():
        if fence:
            closing = _FENCE_LINE.match(line)
            if closing and closing[1].startswith(fence) and not closing[2].strip():
                fence = ""
            continue
        if line.lstrip().startswith(">"):
            continue
        rest = _SAME_LINE_FENCE.sub(" ", line)
        opening = _FENCE_START.search(rest)
        if opening is not None:
            rest, fence = rest[: opening.start()], opening[0].strip()
            if not rest.strip():
                continue
        kept.append(rest)
    return "\n".join(kept).strip()


def flat(text: str) -> str:
    """連續空白與換行當成一個空白."""
    return " ".join(text.split())
