"""滑動視窗設定的讀取（從 sliding_window_service 拆出，ADR-0305）.

主線組法（mainline_service）也要讀前情上限，但不能匯入剪裁服務（會經摘要員繞回群聊派送）；
讀設定只靠 resource_manager。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Final

from src.models.sliding_window import SlidingWindowConfig
from src.services.resource_manager import resource_manager

logger = logging.getLogger(__name__)

_CONFIG_FILE_NAME = "sliding_window.json"
_DEFAULT_CONFIG = SlidingWindowConfig()
RECALL_BY_DEFAULT = True  # 沒選過時自動想起開不開（ADR-0385）
NOTES_IN_VIEW_BY_DEFAULT = False  # 沒選過時把記下的事放在眼前嗎（ADR-0402）
NOTES_IN_VIEW_CHARS: Final = 4_500
_CHOICES: Final = ("recall_enabled", "notes_in_view_enabled", "notes_in_view_chars")


def config_path() -> Path:
    """設定檔在哪裡：data 底下的 ``config/``，不在設定資料夾（讀、存、匯出匯入都問這裡）.

    一定是完整路徑：data 根可以是相對的，接在設定資料夾後面就會變成另一個檔。
    """
    return Path(resource_manager.get_base_path()).absolute() / "config" / _CONFIG_FILE_NAME


def load_sliding_window_config() -> SlidingWindowConfig:
    """從 sliding_window.json 載入設定，失效時回退預設值。"""
    return _read() or _DEFAULT_CONFIG


def choices() -> dict[str, Any]:
    """沒選過就照預設的那幾欄裡，他選過的；檔在但讀不懂時都當成關（不把他關掉的又打開）."""
    config = _read()
    if config is None:
        return {"recall_enabled": False, "notes_in_view_enabled": False}
    return config.model_dump(include={*_CHOICES}, exclude_none=True)


def in_use() -> dict[str, Any]:
    """那幾欄現在真正在用的值；沒選過照預設."""
    return {
        "recall_enabled": RECALL_BY_DEFAULT,
        "notes_in_view_enabled": NOTES_IN_VIEW_BY_DEFAULT,
        "notes_in_view_chars": NOTES_IN_VIEW_CHARS,
    } | choices()


def recall_enabled() -> bool:
    """自動想起現在開著嗎."""
    return in_use()["recall_enabled"]


def notes_in_view() -> int:
    """靈魂記下的事放在它眼前，兩份合計最多幾個字；關著回 0."""
    now = in_use()
    return now["notes_in_view_chars"] if now["notes_in_view_enabled"] else 0


def _read() -> SlidingWindowConfig | None:
    """沒有設定檔回預設值；檔在但讀不懂回 None."""
    try:
        path = config_path()
        if not resource_manager.exists(path):
            return _DEFAULT_CONFIG
        return SlidingWindowConfig.model_validate(resource_manager.read_json(path))
    except Exception:
        logger.warning("sliding_window.json is unreadable; using defaults, recall and notes off")
        return None
