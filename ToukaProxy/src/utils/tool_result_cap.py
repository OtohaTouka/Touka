"""工具結果給模型的上限（ADR-0323 前景-11）.

只截給模型的那一份：畫面的工具卡、成功判定、hook 與 ``/debug/execute`` 拿完整版。例外是讀檔：一個檔
最多 50 MB，超過 ``MAX_SCREEN_CHARS`` 時畫面那份也只留頭尾，不把串流緩衝塞滿（ADR-0363）。
超過上限時保留開頭與結尾（指令的開頭與最後的錯誤通常在這兩段），中間換成一行固定說明。只處理字串。
"""

from __future__ import annotations

# 給模型的工具結果最多幾個字（約 1 萬到 2 萬 token）
MAX_TOOL_RESULT_CHARS = 40_000
MAX_SCREEN_CHARS = 200_000  # 讀檔的結果給畫面最多幾個字
_READS_FILES = frozenset({"read", "project_tools", "vault_tools"})
TRUNCATION_NOTE_TEMPLATE = (
    "〔工具結果過長，系統截斷：原本 {total} 字，略去中間 {omitted} 字；"
    "需要時用 view_range、背景執行或縮小範圍再查〕"
)


def cap_tool_result(text: str) -> str:
    """超過 ``MAX_TOOL_RESULT_CHARS`` 時保留頭尾各一半，中間換成截斷說明；沒超過原樣回傳。"""
    return _keep_ends(text, MAX_TOOL_RESULT_CHARS)


def cap_for_screen(name: str, text: str) -> str:
    """畫面的那一份：只有讀檔的工具有上限（``MAX_SCREEN_CHARS``）。"""
    return _keep_ends(text, MAX_SCREEN_CHARS) if name in _READS_FILES else text


def _keep_ends(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    keep = limit // 2
    note = TRUNCATION_NOTE_TEMPLATE.format(total=len(text), omitted=len(text) - 2 * keep)
    return f"{text[:keep]}\n{note}\n{text[-keep:]}"
