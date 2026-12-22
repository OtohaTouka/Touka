"""被 Touka 重開打斷的那一輪（A1，ADR-0364）：合併回對話時節點多的欄位（純函式）.

- 沿用失敗標示 ``generationFailed``，另加 ``interrupted``（A2 再做專屬畫面）。
- 重開時正在跑的步驟（``running``）標 ``resultUnknown``：可能做了，也可能沒做；工具紀錄照這個寫
  「結果不明」。已經核准、還沒看到開始的（``awaiting_approval``＋``approved``）可能已經開始跑，
  照跑到一半的處理（改成 ``running``＋``resultUnknown``）。
- 其餘等核准的步驟沒有執行，核准卡隨重開結束：標 ``notRun``，畫面寫「沒有執行」（不是一張按不了的
  核准卡），工具紀錄寫「沒有執行（Touka 重開時還在等核准）」。
"""

from __future__ import annotations

from typing import Any, Final

GENERATION_FAILED_FIELD: Final = "generationFailed"
INTERRUPTED_FIELD: Final = "interrupted"
RESULT_UNKNOWN_FIELD: Final = "resultUnknown"
NOT_RUN_FIELD: Final = "notRun"

_RUNNING: Final = "running"
_AWAITING: Final = "awaiting_approval"
_APPROVED: Final = "approved"
_FINISHED: Final = frozenset({"success", "error"})


def _approved(step: dict[str, Any]) -> bool:
    approval = step.get("approval")
    return isinstance(approval, dict) and approval.get("decision") == _APPROVED


def _marked_step(step: Any) -> Any:
    """一個步驟被重開打斷後的樣子；不是物件、做完的照舊."""
    if not isinstance(step, dict):
        return step
    status = step.get("status")
    if status == _RUNNING or (status == _AWAITING and _approved(step)):
        return {**step, "status": _RUNNING, RESULT_UNKNOWN_FIELD: True}
    if status == _AWAITING:
        return {**step, NOT_RUN_FIELD: True}
    return step


def interrupted_node_fields(node_fields: dict[str, Any]) -> dict[str, Any]:
    """存檔點的節點欄位加上被打斷的標記；不改傳進來的那份."""
    fields = dict(node_fields)
    steps = fields.get("steps")
    if isinstance(steps, list):
        fields["steps"] = [_marked_step(step) for step in steps]
    fields[GENERATION_FAILED_FIELD] = True
    fields[INTERRUPTED_FIELD] = True
    return fields


def step_counts(steps: Any) -> tuple[int, int]:
    """（做完的步數, 結果不明的步數）；合併前後的步驟都照合併後算；被擋下、沒執行的不算.

    不是清單回 (0, 0)。
    """
    if not isinstance(steps, list):
        return 0, 0
    statuses = [
        step.get("status")
        for step in map(_marked_step, steps)
        if isinstance(step, dict) and not step.get("blocked")
    ]
    return (
        sum(status in _FINISHED for status in statuses),
        sum(status == _RUNNING for status in statuses),
    )
