"""指令可以跑多久、同時幾個（ADR-0363 第 2 節；純函式，禁令 18）."""

from __future__ import annotations

from typing import Final

FOREGROUND_DEFAULT_SECONDS: Final = 120
FOREGROUND_MAX_SECONDS: Final = 600
BACKGROUND_DEFAULT_SECONDS: Final = 600
BACKGROUND_MIN_SECONDS: Final = 60
BACKGROUND_MAX_SECONDS: Final = 8 * 3600
# 子代理（結束時指令一起收掉，讓它跑幾小時沒有意義）與無痕對話的背景指令：照舊 10 分鐘
SHORT_BACKGROUND_MAX_SECONDS: Final = 600
MAX_RUNNING_IN_BACKGROUND: Final = 4  # 每個代理人同時還在跑的背景指令


def time_limit(requested: object, *, background: bool, short: bool) -> int | str:
    """這條指令跑多久就停（秒）；給的值不行時回原因（英文一句，給模型看）.

    ``short``：子代理或無痕對話。超過上限時照實拒絕，不默默縮短：靈魂以為有 8 小時、其實 10 分鐘就
    被殺，比一開始就知道更糟。
    """
    if background:
        low, default = BACKGROUND_MIN_SECONDS, BACKGROUND_DEFAULT_SECONDS
        high = SHORT_BACKGROUND_MAX_SECONDS if short else BACKGROUND_MAX_SECONDS
    else:
        low, default, high = 1, FOREGROUND_DEFAULT_SECONDS, FOREGROUND_MAX_SECONDS
    if requested is None:
        return default
    if type(requested) is int and low <= requested <= high:
        return requested
    where = "background" if background else "foreground"
    hint = "" if background or short else " Use background=true for anything longer."
    return f"timeout_seconds for a {where} command here must be a whole number {low}-{high}.{hint}"
