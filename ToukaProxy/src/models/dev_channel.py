"""開發者通道的資料合約與上限（ADR-0335，暫時功能）.

上限只在輸入（``tools/contracts.py``）與儲存邏輯（``services/dev_channel_store.py``）執行；
讀檔用的模型只驗結構與型別、不驗長度與筆數，日後調小上限或有一筆超長，也不會讓整個檔被當成壞檔。
"""

from __future__ import annotations

from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_DOING_CHARS: Final = 500
MAX_EXPECTED_CHARS: Final = 500
MAX_WHAT_HAPPENED_CHARS: Final = 2000
MAX_TOOL_NAME_CHARS: Final = 100
# 防 agent 卡在迴圈裡一直留言燒額度；正常遊戲開發一小時不會到
REPORTS_PER_SOUL_PER_HOUR: Final = 20
REPORTS_PER_HOUR_TOTAL: Final = 60
RATE_WINDOW_SECONDS: Final = 3600
MAX_REPORTS: Final = 500
HANDLED_RETENTION_SECONDS: Final = 30 * 24 * 3600
# 公告由 PR 1b 的開發者入口新增；上限先在這裡定
MAX_ANNOUNCEMENTS: Final = 200
MAX_ANNOUNCEMENT_CHARS: Final = 2000
RECENT_ANNOUNCEMENTS: Final = 10
FAILURES_PER_CONVERSATION: Final = 5
MAX_TRACKED_CONVERSATIONS: Final = 200
FAILURE_SNIPPET_CHARS: Final = 80

ReportCategory = Literal["awkward_tool", "bug", "missing_feature", "workflow"]
ReportStatus = Literal["new", "seen", "handled"]


class _Stored(BaseModel):
    model_config = ConfigDict(extra="ignore")


class DevChannelState(_Stored):
    """開關：打開時記下是哪位管理員（只有他擁有的靈魂能用）。"""

    enabled: bool = False
    enabled_by: str | None = None
    enabled_at: float | None = None


class FailureNote(_Stored):
    """這段對話最近一次工具沒成功（內容已遮罩、截短）。"""

    tool: str
    error_class: str
    args: str = ""
    result: str = ""
    at: float


class DevReport(_Stored):
    """agent 寫的一則回報；靈魂與對話一律是伺服器端的值。"""

    id: int
    created_at: float
    agent_id: str
    session_id: str | None = None
    via_subagent: bool = False
    category: ReportCategory
    doing: str = ""
    what_happened: str = ""
    tool_name: str = ""
    expected: str = ""
    recent_failures: list[FailureNote] = Field(default_factory=list)
    status: ReportStatus = "new"
    status_at: float | None = None


class Announcement(_Stored):
    """開發者公告；``targets`` 是 None 時給全部靈魂。"""

    id: int
    created_at: float
    text: str
    targets: list[str] | None = None


class ChannelData(_Stored):
    """``channel.json`` 的整份內容。"""

    next_report_id: int = 1
    reports: list[DevReport] = Field(default_factory=list)
    next_announcement_id: int = 1
    announcements: list[Announcement] = Field(default_factory=list)
    seen: dict[str, list[int]] = Field(default_factory=dict)
