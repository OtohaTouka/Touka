"""被 Touka 重開打斷的那一輪（A1，ADR-0364）：合併回對話時節點多的欄位（純函式）.

- 沿用失敗標示 ``generationFailed``，另加 ``interrupted``（A2 再做專屬畫面）。
- 重開時正在跑的步驟（``running``）標 ``resultUnknown``：可能做了，也可能沒做；工具紀錄照這個寫
  「結果不明」。等核准的步驟本來就沒執行，照舊是「沒有結果」。
"""

from __future__ import annotations

from typing import Any, Final

GENERATION_FAILED_FIELD: Final = "generationFailed"
INTERRUPTED_FIELD: Final = "interrupted"
RESULT_UNKNOWN_FIELD: Final = "resultUnknown"

_RUNNING: Final = "running"
_FINISHED: Final = frozenset({"success", "error"})


def interrupted_node_fields(node_fields: dict[str, Any]) -> dict[str, Any]:
    """存檔點的節點欄位加上被打斷的標記；不改傳進來的那份."""
    fields = dict(node_fields)
    steps = fields.get("steps")
    if isinstance(steps, list):
        fields["steps"] = [
            {**step, RESULT_UNKNOWN_FIELD: True}
            if isinstance(step, dict) and step.get("status") == _RUNNING
            else step
            for step in steps
        ]
    fields[GENERATION_FAILED_FIELD] = True
    fields[INTERRUPTED_FIELD] = True
    return fields


def step_counts(steps: Any) -> tuple[int, int]:
    """（做完的步數, 結果不明的步數）；被擋下、沒執行的不算；不是清單回 (0, 0)."""
    if not isinstance(steps, list):
        return 0, 0
    statuses = [
        step.get("status") for step in steps if isinstance(step, dict) and not step.get("blocked")
    ]
    return (
        sum(status in _FINISHED for status in statuses),
        sum(status == _RUNNING for status in statuses),
    )
