"""把要寫進偵錯紀錄的內容裡的圖片與檔案，換成一句「是什麼、多大」；文字照舊."""

import re
from typing import Any, Final

_MIN_CHARS: Final = 200  # 更短的是文字裡舉的例子，不是真的圖
# 參數最多認 8 個：不設上限時，很長的一串參數會吃掉幾百 MB 記憶體
_DATA_URL: Final = re.compile(
    r'data:([\w.+-]+/[\w.+-]+)?(?:; ?(?!base64,)[\w=."-]+){0,8}; ?base64,'
    rf"([\w+/=-]{{{_MIN_CHARS},}})",
    re.IGNORECASE | re.ASCII,
)
_KIND_KEYS: Final = ("media_type", "mime_type", "mimeType", "format")


def _note(kind: str | None, data: str) -> str:
    return f"［{kind or '檔案'}，約 {len(data) * 3 // 4 // 1024} KB，紀錄裡不放內容］"


def without_pictures(value: Any) -> Any:
    """回新的一份，原本的不動；要送給模型的就是原本那一份."""
    if isinstance(value, str):
        if "base64," not in value and "BASE64," not in value:
            return value
        return _DATA_URL.sub(lambda found: _note(found[1], found[2]), value)
    if isinstance(value, list):
        return [without_pictures(one) for one in value]
    if not isinstance(value, dict):
        return value
    left = {key: without_pictures(one) for key, one in value.items()}
    kind = next((str(value[key]) for key in _KIND_KEYS if value.get(key)), "")
    data = value.get("data")
    if kind and not kind.startswith("text/") and isinstance(data, str) and len(data) >= _MIN_CHARS:
        left["data"] = _note(kind, data)
    return left
