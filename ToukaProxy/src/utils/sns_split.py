"""把要送到外部平台的文字切成平台收得下的幾則（ADR-0327 修訂）.

長度一律用 UTF-16 算：一定大於或等於字元數，平台不管用哪一種單位都收得下。純函式。
"""

from __future__ import annotations

from typing import NamedTuple

from src.utils.text_position import utf16_len

# 一則回覆最多切成幾段；再長就停在這裡，最後一段寫明
MAX_SNS_PARTS = 10
OMITTED_NOTE = "\n\n（內容太長，後面的沒有送出。）"


class SplitText(NamedTuple):
    """切好的每一段，以及後面有沒有因為太長而省略."""

    parts: list[str]
    omitted: bool


def _cut(text: str, limit: int) -> tuple[str, str]:
    """第一段（最多 ``limit``）與剩下的：在後半段最後一個換行切，沒有就空白，再沒有就硬切."""
    end = min(len(text), limit)
    while (over := utf16_len(text[:end]) - limit) > 0:
        end -= (over + 1) // 2  # 一個字最多算 2，不會切過頭，也不會把一個字切成兩半
    if end == len(text):
        return text, ""
    for breaks in ("\n", " \t\u3000"):
        at = max(text.rfind(ch, end // 2, end + 1) for ch in breaks)
        if at > 0:
            return text[:at], text[at + 1 :]
    return text[:end], text[end:]


def split_message(text: str, limit: int) -> SplitText:
    """切成最多 ``MAX_SNS_PARTS`` 段；只有空白的段不算（平台不收）."""
    parts: list[str] = []
    while text and len(parts) < MAX_SNS_PARTS:
        part, text = _cut(text, limit)
        if part.strip():
            parts.append(part)
    omitted = bool(text.strip())
    if omitted:
        parts[-1] = _cut(parts[-1], limit - utf16_len(OMITTED_NOTE))[0] + OMITTED_NOTE
    return SplitText(parts, omitted)
