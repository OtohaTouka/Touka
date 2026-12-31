"""對話歸屬、內部頻道命名與空草稿判斷；身分須由呼叫端解析。"""

import hashlib
import json
from typing import Any, Final

from memory_server.models.conversation_search import ConversationSearchError

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity

# 列的 ``session_scope_version``；0 是舊列、還原的、換過靈魂的，只有主人自己能把它打開
MADE_HERE: Final = 1  # 受管建立的，來源可信；0 永遠升不到這裡（ADR-0276）
OPENED: Final = 2  # 主人打開的：只多了查得到、想得起來，來源照舊不可信（ADR-0277）
HEARTBEAT_CHANNEL_PREFIX = "touka.hb.v1."
_SNS_CHANNEL_PREFIX = "touka.sns.v1."


def require_conversation_actor(identity: AgentIdentity, passport: dict[str, Any] | None) -> None:
    """新搜尋只接受靈魂與精確 DebugAgent；角色不擴張可見範圍。"""
    if identity.is_human or not (
        identity.agent_id == "DebugAgent" or (passport and passport["is_toukasoul"])
    ):
        raise ConversationSearchError("permission_denied")


def is_searchable_session(row: dict[str, Any]) -> bool:
    """受管建立的，或主人打開的；退休頻道即使有標記也不可見。"""
    version = row["session_scope_version"]
    return type(version) is int and version in (MADE_HERE, OPENED) and (
        not is_retired_session(row["id"])
    )


def made_here(row: dict[str, Any]) -> bool:
    """來源可不可信。存檔版本、「中途換過靈魂嗎」都看這個：主人打開舊對話不算改過."""
    return row["session_scope_version"] == MADE_HERE


def is_retired_session(session_id: str) -> bool:
    """舊共享頻道只供讀取，不再接受續寫。"""
    return session_id == "pulse_channel_default" or session_id.startswith("sns_")


def can_be_home(session_id: str) -> bool:
    """內部頻道與退休頻道不能當家：頻道編號固定，換走、刪掉重建會一出生就是舊家（ADR-0306）."""
    return not is_retired_session(session_id) and not session_id.startswith("touka.")


def is_heartbeat_channel(session_id: str) -> bool:
    """心跳的獨立頻道（``channel_session_id("heartbeat", ...)``）."""
    return session_id.startswith(HEARTBEAT_CHANNEL_PREFIX)


def is_sns_channel(session_id: str) -> bool:
    """SNS 的獨立頻道（``channel_session_id("sns", ...)``）."""
    return session_id.startswith(_SNS_CHANNEL_PREFIX)


def can_be_reported(session_id: str) -> bool:
    """子對話回報的對象：能當家的對話，加上心跳的獨立頻道（ADR-0319 PR 3）；SNS 與舊共享頻道不寫."""
    return can_be_home(session_id) or is_heartbeat_channel(session_id)


def channel_session_id(kind: str, soul_id: str, *coordinates: str) -> str:
    """完整雜湊避免不同靈魂或含分隔符的外部頻道互相碰撞。"""
    payload = json.dumps([kind, soul_id, *coordinates], ensure_ascii=False, separators=(",", ":"))
    prefix = HEARTBEAT_CHANNEL_PREFIX if kind == "heartbeat" else _SNS_CHANNEL_PREFIX
    return prefix + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def require_session_scope(
    row: dict[str, Any], bound: str | None, target: str | None, home: str | None
) -> None:
    """角色權限不能代替精確綁定；矛盾家欄位也不能當普通對話續寫。"""
    if (
        is_retired_session(row["id"])
        or bound != target
        or (row["is_home"] and (not target or home != target))
        or (row["home_for_agent"] is not None and home != target)
    ):
        raise ToukaException(ErrorCode.SESSION_SCOPE_MISMATCH)


def can_rebind_session(row: dict[str, Any], *, human_ui: bool, target: str | None) -> bool:
    """家與內部頻道不能藉一般 UI 保存換綁，也不能經 NULL 中轉。"""
    return bool(
        human_ui
        and target
        and not row["is_home"]
        and row["home_for_agent"] is None
        and not is_retired_session(row["id"])
        and not row["id"].startswith("touka.")
    )


def is_empty_draft(row: dict[str, Any]) -> bool:
    """整棵原樹（含旁支）與摘要均空才保留建立標記。"""
    return (
        not row["messages"]["messages"]
        and row["context_summary"] is None
        and not row["is_home"]
        and row["home_for_agent"] is None
        and not is_retired_session(row["id"])
        and not row["id"].startswith("touka.")
    )


def is_ui_turn_base(row: dict[str, Any], user_id: str, assistant_id: str) -> bool:
    """生成只能接在已保存的目前 user 節點，不能覆蓋既存助理節點。"""
    tree = row["messages"]
    user = tree["messages"].get(user_id)
    return bool(
        user
        and user.get("role") == "user"
        and tree.get("currentId") == user_id
        and assistant_id not in tree["messages"]
    )
