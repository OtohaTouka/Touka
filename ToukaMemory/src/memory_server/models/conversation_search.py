"""跨來源對話搜尋的內部資料與固定錯誤；不攜帶儲存路徑。"""

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Literal

# 舊對話庫版本列的編號字尾（``legacy_store._version_row``）：接在原編號後面，不是另一則
_VERSION_SUFFIX = re.compile(r"~v[0-9a-f]{16}\Z")
# 剪裁時沒走的分支放在「原對話編號＋這個」底下，不混進主線（ADR-0264 修訂）
BRANCHES_SUFFIX = "~branches"


class ConversationSearchError(Exception):
    """來源失敗不可退回部分結果，也不可回顯原始例外。"""

    def __init__(
        self, reason: Literal["permission_denied", "internal_error", "resource_not_found"]
    ) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ConversationRow:
    """只保留可呈現的文字欄位。"""

    source: Literal["legacy", "ui"]
    message_id: str
    session_id: str
    timestamp_ms: int | None
    role: str
    content: str
    title: str | None
    attached: int = 0  # 附件的文字有幾個字；圖片與另外存的檔不算

    @property
    def ref(self) -> str:
        """給模型指這一則用的短編號（``conversation_ref``）。"""
        return conversation_ref(self.session_id, self.message_id, self.role, self.content)

    @property
    def base_key(self) -> tuple[str, str]:
        """是哪一段對話的哪一則：沒走的分支、另存的版本列都算原本那一則。"""
        return base_session_id(self.session_id), base_message_id(self.message_id)


@dataclass(frozen=True)
class Section:
    """一則訊息的文字以外、跟著它的一份：附件、插話、一步工具.

    ``kind`` 是系統寫的；``name``（檔名、工具名）和 ``text`` 是他或模型寫的，只能放在界線裡。
    """

    kind: str
    name: str
    text: str  # 空的：讀不到內容（圖片、壞掉的紀錄）


@dataclass(frozen=True)
class Beside:
    """整句不在訊息文字裡，在它的附件、插話、工具結果，或沒走的分支裡找到的一份."""

    row: ConversationRow
    section: Section
    at: int | None
    tool: bool = False


@dataclass(frozen=True)
class Further:
    """在附件、插話、工具結果裡找到的；``until``：沒找完，只找到這個時間（毫秒）以後的."""

    hits: tuple[Beside, ...] = ()
    until: int | None = None


@dataclass(frozen=True)
class ConversationPage:
    """總數在切頁前計算；未知時間數只計符合角色及文字的訊息。

    ``matched_keys``：聊天對話這邊文字與角色符合的全部訊息（不套日期），以 ``conversation_key``
    表示；合併查詢時舊對話庫據此排除同一則（ADR-0305）。``beside``：附件、插話、沒走的分支裡
    有整句的，不算進總數。
    """

    total: int
    rows: list[ConversationRow]
    unknown_time_count: int = 0
    matched_keys: frozenset[str] = frozenset()
    beside: tuple[Beside, ...] = ()


def base_session_id(session_id: str) -> str:
    """沒走的分支屬於哪一段對話：去掉一次 ``BRANCHES_SUFFIX``；其他編號原樣。"""
    return session_id.removesuffix(BRANCHES_SUFFIX)


def base_message_id(row_id: str) -> str:
    """這一列是哪一則訊息：另存的版本列去掉編號後面那段；其他編號原樣。"""
    return _VERSION_SUFFIX.sub("", row_id)


def conversation_key(session_id: str, message_id: str) -> str:
    """同一則訊息的比對鍵：所屬對話＋訊息編號（舊對話庫歸檔時兩者都沿用聊天對話的）。"""
    return f"{session_id}\x1f{message_id}"


def conversation_ref(session_id: str, message_id: str, role: str, content: str) -> str:
    """一則訊息的短編號：對話、訊息編號、角色與全文的雜湊；只用來指是哪一則，不是憑證。

    兩個來源裡的同一則編號相同（歸檔後照樣讀得到，另存成版本列的、當成沒走的分支搬走的也一樣）；
    別段對話的同編號訊息與文字不同的版本各有自己的編號。文字改過編號就跟著變，分段讀不會前後接到
    不同版本。
    """
    text = json.dumps([base_session_id(session_id), base_message_id(message_id), role]) + content
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def sort_conversations(rows: list[ConversationRow], oldest_first: bool) -> list[ConversationRow]:
    """穩定排序依次覆蓋次要鍵；未知時間在兩種方向都排最後。"""
    ordered = sorted(rows, key=lambda row: (row.source != "legacy", row.session_id))
    ordered.sort(key=lambda row: (row.timestamp_ms or 0, row.message_id), reverse=not oldest_first)
    ordered.sort(key=lambda row: row.timestamp_ms is None)
    return ordered
