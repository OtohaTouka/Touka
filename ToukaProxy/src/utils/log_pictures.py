"""把要寫進偵錯紀錄的內容裡的圖片，換成一句「是什麼、多大」."""

import re
from typing import Any, Final

_MIN_CHARS: Final = 200  # 更短的是文字裡舉的例子，不是真的圖
_DATA_URL: Final = re.compile(
    rf"data:([\w.+-]+/[\w.+-]+)(?:;[\w=.-]+)*;base64,([\w+/=-]{{{_MIN_CHARS},}})"
)
_KIND_KEYS: Final = ("media_type", "mime_type")  # Anthropic、Gemini


def _note(kind: str, data: str) -> str:
    return f"［{kind}，約 {len(data) * 3 // 4 // 1024} KB，紀錄裡不放內容］"


def without_pictures(value: Any) -> Any:
    """回新的一份，原本的不動；要送給模型的就是原本那一份."""
    if isinstance(value, str):
        if ";base64," not in value:
            return value
        return _DATA_URL.sub(lambda found: _note(found[1], found[2]), value)
    if isinstance(value, list):
        return [without_pictures(one) for one in value]
    if not isinstance(value, dict):
        return value
    left = {key: without_pictures(one) for key, one in value.items()}
    kind = next((value[key] for key in _KIND_KEYS if value.get(key)), None)
    data = value.get("data")
    if kind and isinstance(data, str) and len(data) >= _MIN_CHARS:
        left["data"] = _note(str(kind), data)
    return left
