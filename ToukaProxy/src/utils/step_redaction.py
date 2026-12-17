"""子代理步驟給畫面看之前遮金鑰（ADR-0359 PR 2）；純函式（禁令 18）.

步驟是 ``ToolStepCollector`` 收的形狀。收集器先截短才輪到這裡遮，截斷處可能留下半把金鑰：樣式認不出
半把，所以截過的文字把結尾那一段像金鑰的字也拿掉。掃描沒做完就整格換成固定說法，不給原文。
"""

from __future__ import annotations

import re
from typing import Any, Final

from src.utils.secrets import (
    MASK,
    SecretScanIncompleteError,
    mask_found_secrets,
    mask_record_key_values,
    mask_record_secret_keys,
)
from src.utils.tool_step_collector import TRUNCATED_NOTE

SCAN_FAILED_NOTE: Final = "（這段沒有顯示：檢查金鑰時沒有做完）"
# 截斷處的半把金鑰：結尾一串金鑰會用的字，或還沒看到結尾引號的 "鍵名": "值
_HALF_TOKEN_RE = re.compile(r"[A-Za-z0-9_.+/=~-]{6,}$", re.ASCII)
_HALF_VALUE_RE = re.compile(r'("[A-Za-z0-9_.-]{1,64}" *: *)"(?:[^"\\]|\\[^\n])*\\?$', re.ASCII)


def mask_text(text: str) -> str:
    """一段文字：金鑰樣式與 ``"password": "…"`` 這類寫法換掉；截斷過的另外處理結尾。"""
    cut = text.endswith(TRUNCATED_NOTE)
    body = text.removesuffix(TRUNCATED_NOTE)
    try:
        masked = mask_record_key_values(mask_found_secrets(body))
    except SecretScanIncompleteError:
        return SCAN_FAILED_NOTE
    if not cut:
        return masked
    masked = _HALF_VALUE_RE.sub(rf'\1"{MASK}', masked)
    return _HALF_TOKEN_RE.sub("", masked) + TRUNCATED_NOTE


def _mask_strings(value: Any) -> Any:
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, dict):
        return {key: _mask_strings(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_mask_strings(item) for item in value]
    return value


def mask_step(step: dict[str, Any]) -> dict[str, Any]:
    """一個步驟的複本，參數與結果遮過；其他欄位（編號、工具名、狀態、時間）原樣。"""
    masked = dict(step)
    for field in ("args", "result"):
        if field in masked:
            masked[field] = _mask_strings(mask_record_secret_keys(masked[field]))
    return masked
