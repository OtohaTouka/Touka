"""設定檔讀寫工具 (Config Warden)。

負責 ToukaProxy 中所有 JSON 設定檔的持久化管理。
提供對 mcp_config.json 與 skill_market.json 的專屬支援。
"""

import json
import logging
from pathlib import Path
from typing import Any

from src.config import CONFIG_DIR
from src.services.resource_manager import resource_manager
from src.utils.atomic_file import read_again, really_missing

logger = logging.getLogger(__name__)
MCP_CONFIG_FILENAME = "server_config.json"


def config_exists(filename: str) -> bool:
    """檢查設定檔是否存在。"""
    return not really_missing(CONFIG_DIR / filename)


def read_config_json(filename: str | Path) -> dict[str, Any] | None:
    """讀取 JSON 設定檔；給完整路徑就用那一個。"""
    path = CONFIG_DIR / filename
    if really_missing(path):
        return None

    try:
        return json.loads(read_again(Path.read_text, path, encoding="utf-8"))
    except Exception:
        logger.exception(f"Error reading config {filename}")
        return None


def read_config_json_with_fallback(filename: str) -> dict[str, Any] | None:
    """讀取 JSON 設定檔，並具備 UTF-16 回退機制。"""
    path = CONFIG_DIR / filename
    if really_missing(path):
        return None

    try:
        # 優先嘗試 UTF-8
        return json.loads(read_again(Path.read_text, path, encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        try:
            # 回退到 UTF-16
            with path.open(encoding="utf-16") as f:
                return json.load(f)
        except Exception:
            logger.exception(f"Failed to read config {filename} with fallback")
            return None


def config_file_exists(filename: str) -> bool:
    """設定檔在不在（分得出「還沒有」與「讀不出來」）。"""
    return not really_missing(CONFIG_DIR / filename)


def save_config_json(filename: str | Path, data: dict[str, Any]) -> None:
    """儲存 JSON 設定檔，並自動建立目錄；先寫好暫存檔再換過去，出錯時原檔不變（檔名同上）。"""
    path = CONFIG_DIR / filename
    try:
        resource_manager.write_json(path, data)
    except Exception:
        logger.exception(f"Error saving config {filename}")
        raise
