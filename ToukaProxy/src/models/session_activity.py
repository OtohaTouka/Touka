"""GET /v1/ui/activity 的公開合約（ADR-0300）：只有對話編號與進度，不帶標題、內容與靈魂。

例外是還在跑的子代理（ADR-0342）：畫面要對上那張卡，回代號與目標前幾個字；無痕對話不回目標。
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ACTIVITY_LABEL_CHARS = 80
ACTIVITY_GOAL_CHARS = 80


class ActivityModel(BaseModel):
    """白名單輸出：多的欄位一律擋下，不會順手帶出去。"""

    model_config = ConfigDict(extra="forbid")


class BackgroundActivity(ActivityModel):
    """正在跑的背景工作（心跳第幾輪）。"""

    session_id: str
    kind: str
    current: int
    total: int


class FinishedActivity(ActivityModel):
    """``since`` 之後結束的心跳。"""

    session_id: str
    finished_at: int


class RunningSubagentActivity(ActivityModel):
    """這段對話還沒結束的子代理；``call_id`` 是派它的那一步（群組是 ``<編號>#<序號>``）。

    ``waiting``：在排隊、還沒開始，這時 ``started_at`` 是開始排的時間。
    """

    call_id: str | None
    session_id: str
    label: str = Field(max_length=ACTIVITY_LABEL_CHARS)
    goal_preview: str | None = Field(max_length=ACTIVITY_GOAL_CHARS)
    started_at: int
    waiting: bool = False


class SessionActivityResponse(ActivityModel):
    """側欄的工作狀態；``cursor`` 是下一次查詢帶的 ``since``。"""

    streams: list[str]
    background: list[BackgroundActivity]
    finished: list[FinishedActivity]
    subagents: list[RunningSubagentActivity]
    commands: list[str] = Field(
        description="有還沒結束、或 10 分鐘內結束的背景指令的對話（ADR-0363、ADR-0365）；內容另外查"
    )
    cursor: int


class BackgroundCommand(ActivityModel):
    """一條還沒結束、或 10 分鐘內結束的背景指令；指令與輸出都先遮金鑰再截短。

    結束的 ``status`` 是 ``succeeded`` 或 ``failed``（沒跑完、被拒也算失敗），帶結束時間，停不了
    （ADR-0365）；``exit_code`` 只有真的跑完才有。
    """

    execution_id: str
    command: str
    status: Literal["running", "approval_pending", "succeeded", "failed"]
    started_at: int
    last_line: str | None
    exit_code: int | None
    finished_at: int | None


class BackgroundCommandsResponse(ActivityModel):
    """這段對話還沒結束、或 10 分鐘內結束的背景指令（含它派的子代理開的）。"""

    commands: list[BackgroundCommand]
