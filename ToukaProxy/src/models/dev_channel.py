"""開發者通道的資料合約與上限（ADR-0335，暫時功能）.

上限只在輸入（``tools/contracts.py``）與儲存邏輯（``services/dev_channel_store.py``）執行；
讀檔用的模型只驗結構與型別、不驗長度與筆數，日後調小上限或有一筆超長，也不會讓整個檔被當成壞檔。
"""

from __future__ import annotations

from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from src.utils.hidden_text import has_hidden_characters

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
# PR 1b 開發者入口
DEFAULT_REPORT_PAGE: Final = 50
MAX_REPORT_PAGE: Final = 200
MAX_ANNOUNCEMENT_TARGETS: Final = 20
MAX_AGENT_ID_CHARS: Final = 100
# 公告會進靈魂的工具結果：內文可以有換行與 tab，其他看不見的字元（utils.hidden_text）一律拒收
ANNOUNCEMENT_ALLOWED_SPACING: Final = "\n\t"

ReportCategory = Literal["awkward_tool", "bug", "missing_feature", "workflow"]
ReportStatus = Literal["new", "seen", "handled"]
REPORT_STATUS_ORDER: Final[tuple[ReportStatus, ...]] = ("new", "seen", "handled")


class _Stored(BaseModel):
    model_config = ConfigDict(extra="ignore")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DevChannelState(_Stored):
    """開關：打開時記下是哪位管理員（只有他擁有的靈魂能用）；開發者憑證只存雜湊（PR 1b）。"""

    enabled: bool = False
    enabled_by: str | None = None
    enabled_at: float | None = None
    token_hash: str | None = None


class DevChannelStatus(_Strict):
    """管理員看的開關狀態（不含雜湊）。"""

    enabled: bool
    enabled_by: str | None
    enabled_at: float | None
    has_credential: bool


class DevChannelSwitch(_Strict):
    """打開或關閉。"""

    enabled: bool


class DevCredentialCreated(_Strict):
    """新憑證：明文只在這次回應出現。"""

    token: str = Field(repr=False)


class DevReportPage(_Strict):
    """一頁回報（舊到新）與目前最新的編號。"""

    reports: list[DevReport]
    latest_id: int


class DevReportStatusIn(_Strict):
    """標狀態：只往前（new → seen → handled）。"""

    status: Literal["seen", "handled"]


class DevAnnouncementIn(_Strict):
    """發公告；``targets`` 是 None 時給全部靈魂。"""

    text: str = Field(min_length=1, max_length=MAX_ANNOUNCEMENT_CHARS)
    targets: list[str] | None = Field(default=None, min_length=1)

    @field_validator("text")
    @classmethod
    def _safe_text(cls, value: str) -> str:
        if has_hidden_characters(value, allowed=ANNOUNCEMENT_ALLOWED_SPACING) or not value.strip():
            msg = "contains characters that cannot be shown, or is blank"
            raise ValueError(msg)
        return value

    @field_validator("targets")
    @classmethod
    def _clean_targets(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        unique = list(dict.fromkeys(value))
        if len(unique) > MAX_ANNOUNCEMENT_TARGETS or any(
            not 1 <= len(t) <= MAX_AGENT_ID_CHARS or has_hidden_characters(t) for t in unique
        ):
            msg = "too many targets, or a target id is empty, too long or unsafe"
            raise ValueError(msg)
        return unique


class DevAnnouncementCreated(_Strict):
    """新公告的編號。"""

    announcement_id: int


class ActiveWork(_Strict):
    """正在跑的工作，只有數量（第 2 題甲的 Docker 更新看 ``total`` 是不是零）。"""

    streams: int
    activities: int
    sns_replies: int
    subagents: int
    processes: int
    pending_approvals: int
    maintenance: int
    waiting: int
    total: int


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


class DevChannelHistory(_Strict):
    """管理員看的全部回報與公告（舊到新，PR 2）；不含各靈魂的「看過」紀錄。

    ``unreadable``：``channel.json`` 讀不到或格式不對（清單是空的不代表沒有回報）。
    ``set_aside_files``：先前壞掉、被改名留在旁邊的檔有幾份（裡面的舊回報不在清單裡）。
    """

    reports: list[DevReport]
    announcements: list[Announcement]
    unreadable: bool
    set_aside_files: int
