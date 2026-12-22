"""模型 Context Window 規格表 (Context Window Registry).

提供 ``get_context_window(model_id) -> int``：回傳模型的最大 context window
（token 數），作為 context 百分比量測的分母 SSOT；``get_home_window`` 是家對話滑動視窗（禁令 28）
的上限：Claude 1M 型號仍照 200K 剪，家對話不跟著變 5 倍（ADR-NNNN）；其他與覆蓋值同 context window。

來源優先序：
  1. ``config/model_context_windows.json`` 的 ``windows`` 覆蓋（人改／fetcher 補）。
  2. 內建硬編規格表 ``_BUILTIN_WINDOWS``（離線可用、code SSOT）。
  3. 保守 fallback（未知模型；預設 128K，可由 JSON 的 ``_default`` 覆蓋）。

比對採「精確 → 1M 標記 → 最長子字串」三層寬鬆匹配，容忍 provider 前綴與
版本尾綴差異。讀檔失敗一律降級至內建表，**永不拋例外**。
"""
from __future__ import annotations

import logging
from typing import NamedTuple

from src.utils import config_utils

logger = logging.getLogger(__name__)

_CONFIG_FILE_NAME = "model_context_windows.json"

# 未知模型保守預設 128K（可由 JSON 的 _default 覆蓋）。
_DEFAULT_WINDOW = 128_000



class Window(NamedTuple):
    """一個模型的上限；``home`` 是家對話滑動視窗用的上限，None＝和 ``tokens`` 一樣."""

    tokens: int
    home: int | None = None


# 家對話滑動視窗的 Claude 上限（ADR-NNNN）：1M 型號的家對話照舊在 200K 的比例剪
CLAUDE_HOME_WINDOW = 200_000
# Claude 官方模型表（https://platform.claude.com/docs/en/about-claude/models/overview，
# 2026-12-22 查證）：Opus 4.6 起、Sonnet 4.6 起與 5.x 全系列（含 Fable、Mythos 5.x）是 1M；
# Opus／Sonnet／Haiku 4.5 以前是 200K。Mythos Preview、6.x 與 OpenRouter 的點號寫法
# （claude-opus-4.8）沒查證，照舊落到 "claude" 的 200K。
_CLAUDE_1M = Window(1_000_000, home=CLAUDE_HOME_WINDOW)

# 內建硬編規格表（code SSOT，離線可用）。鍵為小寫子字串匹配片段，
# 最長匹配優先（具體勝過泛化）。
_BUILTIN_WINDOWS: dict[str, Window] = {
    # ── Anthropic Claude ──
    "claude": Window(200_000),
    "claude-3": Window(200_000),
    "claude-3-5": Window(200_000),
    "claude-3-7": Window(200_000),
    "claude-haiku-4": Window(200_000),
    "claude-sonnet-4": Window(200_000),
    "claude-opus-4": Window(200_000),
    "claude-opus-4-6": _CLAUDE_1M,
    "claude-opus-4-7": _CLAUDE_1M,
    "claude-opus-4-8": _CLAUDE_1M,
    "claude-sonnet-4-6": _CLAUDE_1M,
    "claude-opus-5": _CLAUDE_1M,
    "claude-sonnet-5": _CLAUDE_1M,
    "claude-haiku-5": _CLAUDE_1M,
    "claude-fable-5": _CLAUDE_1M,
    "claude-mythos-5": _CLAUDE_1M,
    # ── Google Gemini ──
    "gemini": Window(1_048_576),
    "gemini-1.5": Window(1_048_576),
    "gemini-1.5-pro": Window(2_097_152),
    "gemini-2.0": Window(1_048_576),
    "gemini-2.5-flash": Window(1_048_576),
    "gemini-2.5-pro": Window(1_048_576),
    # ── OpenAI ──
    "gpt-3.5": Window(16_385),
    "gpt-4": Window(8_192),
    "gpt-4-turbo": Window(128_000),
    "gpt-4o": Window(128_000),
    "gpt-4.1": Window(1_047_576),
    "o1": Window(200_000),
    "o3": Window(200_000),
    # ── xAI Grok ──
    "grok": Window(131_072),
    "grok-2": Window(131_072),
    "grok-3": Window(131_072),
    "grok-4": Window(256_000),
}

# 1M context beta 標記（如 ``claude-opus-4-8[1m]``）顯式優先於子字串匹配；家對話也照 1M。
_ONE_MILLION = Window(1_000_000)


def _load_config() -> tuple[dict[str, int], int]:
    """回傳 ``(windows_override, default_window)``；讀檔失敗回 ``({}, _DEFAULT_WINDOW)``。"""
    default = _DEFAULT_WINDOW
    overrides: dict[str, int] = {}
    try:
        data = config_utils.read_config_json(_CONFIG_FILE_NAME)
        if isinstance(data, dict):
            raw_default = data.get("_default")
            if isinstance(raw_default, (int, float)) and raw_default > 0:
                default = int(raw_default)
            windows = data.get("windows")
            if isinstance(windows, dict):
                overrides = {
                    str(k).lower(): int(v)
                    for k, v in windows.items()
                    if isinstance(v, (int, float)) and v > 0
                }
    except Exception:
        logger.debug(
            "model_context_windows.json not loaded; using builtin table",
            exc_info=True,
        )
    return overrides, default


def _longest_substring_match(mid: str, table: dict[str, Window]) -> Window | None:
    """回傳 ``table`` 中作為 ``mid`` 子字串、且鍵最長者的值（無則 None）。"""
    best_key: str | None = None
    for key in table:
        if key in mid and (best_key is None or len(key) > len(best_key)):
            best_key = key
    return table[best_key] if best_key is not None else None


def _lookup(model: str | None) -> Window:
    """查表（精確 → 1M 標記 → 最長子字串 → 預設）；JSON 覆蓋是使用者明確設的，家對話也照它。"""
    overrides, default = _load_config()
    custom = {key: Window(value) for key, value in overrides.items()}
    if not isinstance(model, str) or not model.strip():
        return Window(default)
    mid = model.strip().lower()

    # 1. 精確匹配（override 優先於內建）。
    for table in (custom, _BUILTIN_WINDOWS):
        if mid in table:
            return table[mid]

    # 2. 1M context beta 標記顯式優先。
    if "[1m]" in mid or mid.endswith("-1m") or ":1m" in mid:
        return _ONE_MILLION

    # 3. 最長子字串匹配（override 先於 builtin；具體勝過泛化）。
    for table in (custom, _BUILTIN_WINDOWS):
        match = _longest_substring_match(mid, table)
        if match is not None:
            return match

    # 4. 未知 → 保守 fallback。
    return Window(default)


def get_context_window(model: str | None) -> int:
    """回傳模型的 context window（token），未知回保守預設（128K）。永不拋例外。

    Args:
        model: 模型名稱字串（如 ``claude-opus-4-8[1m]``）。非身分物件，
            僅作規格表查詢用。
    """
    return _lookup(model).tokens


def get_home_window(model: str | None) -> int:
    """家對話滑動視窗（禁令 28）用的上限：Claude 1M 型號回 200K，其他同 context window；不拋例外."""
    window = _lookup(model)
    return window.tokens if window.home is None else window.home
