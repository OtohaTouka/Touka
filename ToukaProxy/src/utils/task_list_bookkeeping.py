"""Manual 下不跳卡的內部記帳：這次是不是只改自己的任務清單（ADR-0354）。純函式（禁令 18）。

只判斷參數；「這段對話的清單」（``mission_conversation.board_conversation``）由執行器另外查。
目標代理人的判斷和 ``MissionManager._resolve_target_agent_id`` 一致（沒給、空字串或自己＝自己的；
其他值一律不算），``tests/unit/test_manual_task_list_bookkeeping.py`` 釘住兩邊。
"""

from typing import Any

from src.models.safety import MANUAL_NO_CARD_ACTIONS

# 加步驟時帶了「考卷」（驗證指令或審查設定）照舊要按卡：值是什麼都算
EXAM_KEYS: tuple[str, ...] = ("verification_cmd", "review_required", "review_risk")


def own_task_list_bookkeeping(
    tool_name: str, action: Any, args: dict[str, Any], agent_id: str | None
) -> bool:
    """四個記帳動作之一、目標是自己的清單、加步驟時沒帶考卷。"""
    if (tool_name, action) not in MANUAL_NO_CARD_ACTIONS:
        return False
    target = args.get("target_agent_id")
    if not (target is None or target == "" or (agent_id is not None and target == agent_id)):
        return False
    if action != "add_tasks":
        return True
    tasks = args.get("tasks")
    if not isinstance(tasks, list):
        return False
    return all(
        isinstance(task, dict) and not any(key in task for key in EXAM_KEYS) for task in tasks
    )
