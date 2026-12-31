"""滑動視窗設定的讀取（從 sliding_window_service 拆出，ADR-0305）.

主線組法（mainline_service）也要讀前情上限，但不能匯入剪裁服務（會經摘要員繞回群聊派送）；
讀設定只靠 resource_manager。
"""

from __future__ import annotations

import logging
from pathlib import Path

from src.models.sliding_window import SlidingWindowConfig
from src.services.resource_manager import resource_manager

logger = logging.getLogger(__name__)

_CONFIG_FILE_NAME = "sliding_window.json"
_DEFAULT_CONFIG = SlidingWindowConfig()
RECALL_BY_DEFAULT = True  # 沒選過時自動想起開不開（ADR-0385）


def config_path() -> Path:
    """設定檔在哪裡：data 底下的 ``config/``，不在設定資料夾（讀、存、匯出匯入都問這裡）.

    一定是完整路徑：data 根可以是相對的，接在設定資料夾後面就會變成另一個檔。
    """
    return Path(resource_manager.get_base_path()).absolute() / "config" / _CONFIG_FILE_NAME


def load_sliding_window_config() -> SlidingWindowConfig:
    """從 sliding_window.json 載入設定，失效時回退預設值。"""
    return _read() or _DEFAULT_CONFIG


def recall_choice() -> bool | None:
    """自動想起他選了開還是關；沒選過回 None，檔在但讀不懂當成關（不把他關掉的又打開）."""
    config = _read()
    return config.recall_enabled if config else False


def recall_enabled() -> bool:
    """自動想起現在開著嗎；沒選過照預設."""
    chosen = recall_choice()
    return RECALL_BY_DEFAULT if chosen is None else chosen


def _read() -> SlidingWindowConfig | None:
    """沒有設定檔回預設值；檔在但讀不懂回 None."""
    try:
        path = config_path()
        if not resource_manager.exists(path):
            return _DEFAULT_CONFIG
        return SlidingWindowConfig.model_validate(resource_manager.read_json(path))
    except Exception:
        logger.warning("sliding_window.json is unreadable; using defaults, recall stays off")
        return None
