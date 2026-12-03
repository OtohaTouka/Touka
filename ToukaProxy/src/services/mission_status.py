"""看板每一格的狀態圖示、狀態字與原因（ADR-0316 2026-11-16 PR 2 補記）。

系統提示裡的看板摘要（``<mission_awareness>``）與 ``mission_tools`` 的 ``get_board`` 共用，
說法只有這一個來源。純函式。清單文字是模型寫的（外部派工的工人也寫得到），兩個呼叫端都經
``board_text`` 壓成一行、中和區塊標籤（ADR-0285；get_board 自 ADR-0343 PR 3 起）。
"""

from typing import Any

from memory_server.utils.historical_data import neutralize_tags

from src.services.prompt_blocks import ALL_BLOCK_TAGS
from src.utils.model_text import single_line

TASK_ICONS: dict[str, str] = {
    "TODO": "⬜",
    "DOING": "⏳",
    "DONE": "✅",
    "BLOCKED": "⛔",
    "FAILED": "❌",
}
# 只有卡住或失敗的才寫原因
_REASON_STATUSES = frozenset({"BLOCKED", "FAILED"})
REASON_LIMIT = 120
# 試用時靈魂對使用者說 t1、DONE、看板（2026-12-03）：清單是給模型看的，跟人說進度用一般說法。
# 清單區塊與 mission_tools 的工具說明共用（建清單的那一輪還沒有清單區塊；ADR-0343 §25、§26）
PLAIN_PROGRESS_WORDS = (
    "跟使用者說進度時用一般說法，例如「第一步做完了」，不要說 t1、TODO、DONE、看板這類編號與狀態字"
)


def _status_word(status: Any) -> str:
    """TaskStatus 列舉取它的值，字串照用（不依賴列舉的 str() 寫法）。"""
    return str(getattr(status, "value", status))


def task_status_parts(status: Any) -> tuple[str, str]:
    """（圖示, 狀態字）。看不懂的值不原樣寫出（這段會進 system）。"""
    word = _status_word(status)
    if word not in TASK_ICONS:
        return TASK_ICONS["TODO"], "?"
    return TASK_ICONS[word], word


def task_reason(task: Any, limit: int = REASON_LIMIT) -> str | None:
    """卡住或失敗的原因：先看 blocker_detail，沒有再看 test_log；壓成一行，超過截斷。"""
    if _status_word(getattr(task, "status", "")) not in _REASON_STATUSES:
        return None
    raw = getattr(task, "blocker_detail", None) or getattr(task, "test_log", None)
    if not raw:
        return None
    text = single_line(str(raw)).strip()
    return text if len(text) <= limit else f"{text[:limit]}…"


def board_text(value: Any) -> str:
    """清單文字：先壓成一行、再中和區塊 tag；編號也只做這兩件事（工具要用它完全比對）."""
    return neutralize_tags(single_line(str(value)), ALL_BLOCK_TAGS)
