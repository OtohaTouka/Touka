"""任務清單轉成畫面資料、串流事件（ADR-0340 PR 3）：型別常數與建構函式，只在這裡產生.

``mission_tools`` 寫好清單後經工具執行器的事件通道送進這一輪的串流。前端 ``lib/connections.ts``
的事件白名單要對應 ``TASK_LIST_EVENT_TYPE``（PR 4 加）；VS Code 擴充的白名單沒有它，會略過。
事件不存進回覆：清單的正本只有 ``MissionManager`` 的檔，畫面要完整版（審查狀態、測試紀錄、產出）
就讀 ``GET /v1/ui/sessions/{session_id}/task-list``。
"""

from typing import Any, Final

from memory_server.models.mission import MissionState, Task
from memory_server.services.mission_manager import (
    MAX_REMOVED_RECORDS,
    REMOVED_IDS_KEY,
    REMOVED_TASKS_KEY,
)
from pydantic import BaseModel

from src.models.task_list import (
    TaskListEvent,
    TaskListRemovedStep,
    TaskListSummary,
    TaskListSummaryStep,
    TaskListView,
    TaskListViewStep,
)
from src.services.mission_status import task_reason

TASK_LIST_EVENT_TYPE: Final = "task_list"


def _screen[M: BaseModel](model: type[M], source: Task | MissionState, **computed: Any) -> M:
    """只取畫面模型有的欄位（白名單就是模型的欄位）；``computed`` 是存檔裡沒有、另外算的欄位."""
    taken = source.model_dump(include=set(model.model_fields) - set(computed), mode="json")
    return model(**taken, **computed)


def _removed_count(state: MissionState) -> int:
    ids = state.metadata.get(REMOVED_IDS_KEY)
    return len(ids) if isinstance(ids, list) else 0


def _removed_steps(state: MissionState) -> list[TaskListRemovedStep]:
    """拿掉的紀錄是 metadata 裡的原始資料：形狀不對的略過，不讓整張讀不出來；取最新的幾筆."""
    records = state.metadata.get(REMOVED_TASKS_KEY)
    kept = [r for r in records if isinstance(r, dict)] if isinstance(records, list) else []
    return [
        TaskListRemovedStep(
            id=str(r.get("id", "")),
            description=str(r.get("description", "")),
            removed_at=r["removed_at"] if isinstance(r.get("removed_at"), int | float) else None,
        )
        for r in kept[-MAX_REMOVED_RECORDS:]
    ]


def task_list_summary(state: MissionState) -> TaskListSummary:
    """清單 → 串流事件用的精簡版."""
    steps = [_screen(TaskListSummaryStep, t, reason=task_reason(t)) for t in state.tasks]
    return _screen(TaskListSummary, state, tasks=steps, removed_count=_removed_count(state))


def task_list_view(state: MissionState) -> TaskListView:
    """清單 → 讀取入口用的完整版."""
    steps = [_screen(TaskListViewStep, t, reason=task_reason(t)) for t in state.tasks]
    return _screen(
        TaskListView,
        state,
        tasks=steps,
        removed_count=_removed_count(state),
        removed_tasks=_removed_steps(state),
    )


def task_list_event(session_id: str, state: MissionState) -> dict[str, Any]:
    """這段對話的清單現在長這樣（精簡版）；回可以直接送進串流的 dict."""
    return TaskListEvent(session_id=session_id, board=task_list_summary(state)).model_dump(
        mode="json"
    )
