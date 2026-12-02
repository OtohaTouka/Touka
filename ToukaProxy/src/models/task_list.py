"""畫面用的任務清單（ADR-0340 PR 3）：串流事件的精簡版、讀取入口的完整版.

只有白名單欄位：不帶 ``metadata`` 的其他內容（外部派工的回呼憑證）、``evidence_digest``、
``reviewer_id``、``critic_verdict``。清單是模型寫的，畫面一律當純文字顯示。從清單轉成這些模型只在
``utils/task_list_events.py``。

純合約：``TaskListEvent`` 登記在 ``session_persistence.TRANSPORT_MODELS``，這裡只匯入 pydantic
（匯入 ``memory_server`` 會載入設定）。上限和存檔的上限（``mission_manager``）相同，測試釘住；
舊清單超過的內容在這裡截短，不讓回應驗證失敗。步數不截（新清單最多 50 步，整個檔最多 2 MiB）。
"""

from __future__ import annotations

from typing import Annotated, Final, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

TASK_LIST_EVENT_TYPE: Final = "task_list"  # 串流事件的型別字串只寫在這裡

SCREEN_LIMITS = {  # 名稱對應 mission_manager 的 MAX_* 常數
    "GOAL_CHARS": 500,
    "TASK_DESCRIPTION_CHARS": 500,
    "TASK_ID_CHARS": 64,
    "VERIFICATION_CMD_CHARS": 2000,
    "VERDICT_CHARS": 2000,
    "ARTIFACT_REF_CHARS": 512,
    "ARTIFACT_REFS": 50,
    "TASKS_PER_BOARD": 50,
    "REMOVED_RECORDS": 50,
    "TEST_LOG_CHARS": 4010,  # 開頭 1,000 字＋（中間省略）＋最後 3,000 字
    "CONVERSATION_KEY_CHARS": 128,
    "REASON_CHARS": 121,  # mission_status.REASON_LIMIT 再加截斷的「…」
}


def _clip(limit: int) -> BeforeValidator:
    return BeforeValidator(lambda value: value[:limit] if isinstance(value, str | list) else value)


_L = SCREEN_LIMITS
_Id = Annotated[str, _clip(_L["TASK_ID_CHARS"]), Field(max_length=_L["TASK_ID_CHARS"])]
_Text = Annotated[
    str, _clip(_L["TASK_DESCRIPTION_CHARS"]), Field(max_length=_L["TASK_DESCRIPTION_CHARS"])
]
_Goal = Annotated[str, _clip(_L["GOAL_CHARS"]), Field(max_length=_L["GOAL_CHARS"])]
_Log = Annotated[str, _clip(_L["TEST_LOG_CHARS"]), Field(max_length=_L["TEST_LOG_CHARS"])]
_Command = Annotated[
    str, _clip(_L["VERIFICATION_CMD_CHARS"]), Field(max_length=_L["VERIFICATION_CMD_CHARS"])
]
_Verdict = Annotated[str, _clip(_L["VERDICT_CHARS"]), Field(max_length=_L["VERDICT_CHARS"])]
_Path = Annotated[str, _clip(_L["ARTIFACT_REF_CHARS"]), Field(max_length=_L["ARTIFACT_REF_CHARS"])]
_Paths = Annotated[list[_Path], _clip(_L["ARTIFACT_REFS"]), Field(max_length=_L["ARTIFACT_REFS"])]
_Ids = Annotated[list[_Id], _clip(_L["TASKS_PER_BOARD"]), Field(max_length=_L["TASKS_PER_BOARD"])]
_Status = Literal["TODO", "DOING", "DONE", "BLOCKED", "FAILED"]


class _ScreenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TaskListSummaryStep(_ScreenModel):
    """精簡版的一步：狀態，卡住或失敗時的原因（壓成一行、最多約 120 字）."""

    id: _Id
    description: _Text
    status: _Status
    reason: Annotated[str, Field(max_length=_L["REASON_CHARS"])] | None = None


class TaskListSummary(_ScreenModel):
    """串流事件用的精簡版：沒有審查狀態、測試紀錄與產出（完整版要從讀取入口重讀）."""

    goal: _Goal
    status: _Status
    updated_at: float
    tasks: list[TaskListSummaryStep]
    removed_count: int = Field(ge=0)


class TaskListViewStep(TaskListSummaryStep):
    """完整版的一步；``artifact_ref`` 與 ``artifact_refs`` 分開（禁令 32）."""

    dependencies: _Ids = Field(default_factory=list)
    review_required: bool = False
    review_status: _Id | None = None
    verification_cmd: _Command | None = None
    test_log: _Log | None = None
    blocker_detail: _Text | None = None
    artifact_ref: _Path | None = None
    artifact_refs: _Paths = Field(default_factory=list)


class TaskListRemovedStep(_ScreenModel):
    """拿掉的步驟（只有還沒開始的才能拿掉；它的編號不能再給新步驟用）."""

    id: _Id
    description: _Text
    removed_at: float | None = None


class TaskListView(_ScreenModel):
    """讀取入口用的完整版."""

    goal: _Goal
    status: _Status
    updated_at: float
    tasks: list[TaskListViewStep]
    removed_count: int = Field(ge=0)
    final_verdict: _Verdict | None = None
    removed_tasks: Annotated[
        list[TaskListRemovedStep], Field(max_length=_L["REMOVED_RECORDS"])
    ] = Field(default_factory=list)  # 最新的幾筆（轉換時取最後 50 筆）


class TaskListEvent(_ScreenModel):
    """串流事件 ``task_list``：這段對話的清單現在長這樣；畫面以最後一則為準，不存進回覆."""

    type: Literal[TASK_LIST_EVENT_TYPE] = TASK_LIST_EVENT_TYPE
    session_id: Annotated[str, Field(max_length=_L["CONVERSATION_KEY_CHARS"])]
    board: TaskListSummary | None


class TaskListResponse(_ScreenModel):
    """``GET /v1/ui/sessions/{session_id}/task-list``；沒有清單或讀不到是 ``null``."""

    board: TaskListView | None
