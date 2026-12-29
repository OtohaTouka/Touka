"""History Management Utilities for ToukaProxy.

Handles tree-based and linear dialogue histories, including sanitization of hallucinations.
"""

import logging
import re
import uuid
from typing import Any, Literal

from .time_utils import get_current_epoch
from .tool_record_marks import split_record_segments
from .turn_notices import strip_legacy_log_lines

logger = logging.getLogger(__name__)


class FixedNodeConflict(ValueError):
    """固定回合節點不能覆蓋既有節點或接到不存在的 parent。"""

    def __init__(self) -> None:
        super().__init__("Fixed conversation node conflicts with its base")


def archived_node(
    node: dict[str, Any], how: Literal["trim", "split"] | None = None
) -> dict[str, Any]:
    """一則訊息存進舊對話庫的樣子：整則去掉 childrenIds，加上整則的記號（ADR-0264 修訂）。

    ``how``：這一則是剪裁或切分搬走的，記在 ``archived_cut``；換家存的是複本，不給。
    節點收得下任意欄位，它自己帶來的記號不算數。
    """
    kept = {k: v for k, v in node.items() if k not in {"childrenIds", "archived_cut"}}
    text = node.get("content")
    whole = {**kept, "content": "" if text is None else text, "archived_whole": True}
    return {**whole, "archived_cut": how} if how else whole


class TreeMessageManager:
    """專門處理樹狀對話歷史 (Tree History) 的管理類別。

    符合 Open WebUI 的字典格式與 currentId 指針邏輯。
    """

    @staticmethod
    def create_empty_tree() -> dict[str, Any]:
        """建立一個空的樹狀對話歷史。"""
        return {"messages": {}, "currentId": None}

    @staticmethod
    def get_linear_path(
        tree_history: dict[str, Any] | list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """從 currentId 開始往回追溯 parentId，還原出一條線性的對話路徑。

        支援樹狀字典格式或扁平陣列格式。
        """
        if not tree_history:
            return []

        # 如果已經是列表格式，直接回傳
        if isinstance(tree_history, list):
            return tree_history

        if (
            not isinstance(tree_history, dict)
            or "messages" not in tree_history
            or not tree_history.get("currentId")
        ):
            return []

        messages_map = tree_history["messages"]
        curr_id = tree_history["currentId"]

        path = []
        visited = set()

        while curr_id and curr_id in messages_map and curr_id not in visited:
            node = messages_map[curr_id]
            # 複製一份以免影響原始資料
            path.insert(0, dict(node))
            visited.add(curr_id)
            curr_id = node.get("parentId")

        return path

    @staticmethod
    def append_node(
        tree_history: dict[str, Any],
        role: str,
        content: str,
        name: str | None = None,
        parent_id: str | None = None,
        *,
        node_id: str | None = None,
        reply_id: str | None = None,
    ) -> dict[str, Any]:
        """在對話樹中新增一個節點。

        - parent_id: 如果未指定，則預設接在目前的 currentId 後面。
        - name: 用於標記具體的 Agent ID (特別是在 ToukaGroup 群聊中)。
        - reply_id: 先定好的新編號（完整紀錄已經記在它底下）；和 node_id 不同，不檢查上一則。
        """
        if not tree_history or "messages" not in tree_history:
            tree_history = TreeMessageManager.create_empty_tree()

        new_id = node_id if node_id is not None else (reply_id or str(uuid.uuid4()))
        # 如果沒指定 parent_id，則接在當前葉子節點後
        current_id = tree_history.get("currentId")
        final_parent_id = parent_id if parent_id is not None else current_id
        if node_id is not None and (
            node_id in tree_history["messages"] or final_parent_id not in tree_history["messages"]
        ):
            raise FixedNodeConflict

        node = {
            "id": new_id,
            "role": role,
            "content": content,
            "parentId": final_parent_id,
            "timestamp": int(get_current_epoch() * 1000),
        }
        if name:
            node["name"] = name

        tree_history["messages"][new_id] = node
        if node_id is not None:
            parent = tree_history["messages"][final_parent_id]
            parent["childrenIds"] = [*parent.get("childrenIds", []), new_id]
        tree_history["currentId"] = new_id

        return tree_history

    @staticmethod
    def move_before(tree_history: dict[str, Any], node_id: str, follower: str) -> None:
        """剛接上的 ``node_id`` 改放在它的上一則與 ``follower`` 之間；主線不分岔."""
        nodes = tree_history["messages"]
        parent = nodes[nodes[node_id]["parentId"]]
        parent["childrenIds"] = [child for child in parent["childrenIds"] if child != follower]
        nodes[node_id]["childrenIds"] = [follower]
        nodes[follower]["parentId"] = node_id

    @staticmethod
    def add_new_fields(
        tree_history: dict[str, Any], node_id: str, fields: dict[str, Any]
    ) -> None:
        """把節點還沒有的欄位加上去（例如工具步驟）；已有的欄位（id、角色、內容、父節點…）不蓋掉."""
        node = tree_history["messages"][node_id]
        for key, value in fields.items():
            node.setdefault(key, value)


def _scrub(text: str, regex: re.Pattern[str]) -> str:
    while True:
        text, count = regex.subn("\n", text)
        if count == 0:
            return text


def sanitize_history(messages: list[dict | Any]) -> None:
    """清理歷史訊息中的工具執行記錄與幻覺警告。

    系統組的工具紀錄段（ADR-0319）不清：裡面的結果開頭可能有日期，日期規則會吃掉。
    先用和組歷史同一份清單拿掉舊日誌行（ADR-0322 PR 2b；含時間記錄的開頭與粗體警告），
    再套下面這些更舊的格式。
    """
    patterns = [
        r"\n?(?:> 正在執行工具：|\(開始調用工具\)).*?(?:✅|❌|✓|✕)[^\n]*",
        r"\n?(?:時間記錄：|Time:)\s*?\d{4}-\d{2}-\d{2}[^\n]*",
        # 整行就是那種時間（日期、時分，後面一定有星期或 Asia/Taipei）才拿掉；別的是內容
        r"(?:\A|\n)[ \t\[(（]*20\d{2}-\d{2}-\d{2}[ T]\d{2}:\d{2}[\d:]*+[^\w\n]*"
        r"(?:(?:週\w|(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day|Asia/Taipei)[^\w\n]*)+(?=\n|\Z)",
        r"\n?⚠️\s*?\[(?:工具|記憶)幻覺警告\][^\n]*",
    ]
    regex = re.compile("|".join(patterns), re.IGNORECASE | re.DOTALL)

    for msg in messages:
        if isinstance(msg, dict):
            role = msg.get("role", "")
            content = msg.get("content", "")
        else:
            role = getattr(msg, "role", "")
            content = getattr(msg, "content", "")

        if role == "assistant" and isinstance(content, str):
            new_content = "".join(
                part if is_record else _scrub(strip_legacy_log_lines(part), regex)
                for is_record, part in split_record_segments(content)
            ).strip()
            if new_content != content:
                logger.info("🛡️ Sanitized persistent hallucination from history.")
                if isinstance(msg, dict):
                    msg["content"] = new_content
                else:
                    msg.content = new_content


def get_linear_messages_from_tree(tree_history: dict[str, Any]) -> list[dict[str, Any]]:
    """相容性封裝：呼叫 TreeMessageManager 獲取線性路徑。"""
    return TreeMessageManager.get_linear_path(tree_history)


def count_rounds_from_linear(messages: list[dict[str, Any]]) -> int:
    """計算線性訊息序列中完整的來回數（SSOT）。

    定義：user + 其後緊接的 assistant = 1 round。
    - 跳過 system/nudge 等非對話角色。
    - 末尾沒有 assistant 配對的 user 訊息不計入。
    """
    rounds = 0
    i = 0
    while i < len(messages):
        if messages[i].get("role") == "user":
            j = i + 1
            while j < len(messages) and messages[j].get("role") not in ("user", "assistant"):
                j += 1
            if j < len(messages) and messages[j].get("role") == "assistant":
                rounds += 1
                i = j + 1
            else:
                i += 1
        else:
            i += 1
    return rounds


def append_message_to_history(history: dict | list, role: str, content: str) -> dict | list:
    """相容性封裝：支援舊有的列表格式與新的樹狀格式。"""
    if isinstance(history, dict) and "messages" in history:
        return TreeMessageManager.append_node(history, role, content)

    if isinstance(history, list):
        history.append(
            {
                "role": role,
                "content": content,
                "timestamp": int(get_current_epoch() * 1000),
            }
        )
        return history

    return [{"role": role, "content": content, "timestamp": int(get_current_epoch() * 1000)}]
