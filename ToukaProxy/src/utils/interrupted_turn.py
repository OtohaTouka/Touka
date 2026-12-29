"""沒做完就停下的那一輪（A1，ADR-0364；「繼續」是 A2，ADR-0367）：純函式.

停下的原因：Touka 重開，或系統結束（滿 12 小時、花費上限、緩衝滿、本人失去存取；``endedBy`` 記代碼，
ADR-0372）。兩種標法一樣，都可以按「繼續」。

- 沿用失敗標示 ``generationFailed``，另加 ``interrupted``；畫面在那則上方標示，可以按「繼續」。
- 重開時正在跑的步驟（``running``）標 ``resultUnknown``：可能做了，也可能沒做；工具紀錄照這個寫
  「結果不明」。已經核准、還沒看到開始的（``awaiting_approval``＋``approved``）可能已經開始跑，
  照跑到一半的處理（改成 ``running``＋``resultUnknown``）。
- 其餘等核准的步驟沒有執行，核准卡隨重開結束：標 ``notRun``，畫面寫「沒有執行」（不是一張按不了的
  核准卡），工具紀錄寫「沒有執行（這一輪停下時還在等核准）」。
- 「繼續」：伺服器在被打斷那則底下接一則固定的系統提示（``CONTINUE_PROMPT``），之後照一般網頁串流
  開始一輪。那則不是人打的：不寫送出紀錄、不套 ADR-0356 的寬鬆標準，審查員的原意取最後一則人話。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from .history_manager import TreeMessageManager
from .mcp_request_identity import is_group_model
from .user_intent import SYSTEM_NUDGE_PREFIX, SYSTEM_SPEAKER, retrigger_intent

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .user_intent import UserIntent

GENERATION_FAILED_FIELD: Final = "generationFailed"
GENERATION_STOPPED_FIELD: Final = "generationStopped"
INTERRUPTED_FIELD: Final = "interrupted"
RESULT_UNKNOWN_FIELD: Final = "resultUnknown"
NOT_RUN_FIELD: Final = "notRun"
ENDED_BY_FIELD: Final = "endedBy"  # 系統結束的原因代碼（``progress_events``）；Touka 重開的沒有
STEPS_DROPPED_FIELD: Final = "stepsDropped"  # 超過上限而沒存的步驟數，和 steps 並列

CONTINUE_ORIGIN: Final = "continue"
CONTINUE_TURN_KEY: Final = "continue_turn"  # ctx 旗標：這一輪是按「繼續」開始的
CONTINUE_PROMPT: Final = (
    SYSTEM_NUDGE_PREFIX + "上一輪還沒做完就停下了（例如 Touka 重開）。請從停下的地方接著做；"
    "結果不明的步驟先確認有沒有做過，再決定要不要重做。"
    "標「沒有執行（這一輪停下時還在等核准）」的步驟沒有跑過，"
    "需要的話重新提出（會再要核准）；被拒絕的不要再提。"
    "背景指令和子代理可能還在跑，也可能已經結束，"
    "先查再重做。（這則是使用者按「繼續」時系統送的，不是使用者說的話。）"
)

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


def stopped_node_fields(node_fields: dict[str, Any]) -> dict[str, Any]:
    """人按了停止的那則：步驟的標法和被打斷的一樣，只是不算失敗、不能按「繼續」."""
    fields = {**node_fields, GENERATION_STOPPED_FIELD: True}
    if isinstance(steps := fields.get("steps"), list):
        fields["steps"] = [_marked_step(step) for step in steps]
    return fields


def interrupted_node_fields(node_fields: dict[str, Any]) -> dict[str, Any]:
    """存檔點的節點欄位加上被打斷的標記；不改傳進來的那份."""
    fields = {**node_fields, GENERATION_FAILED_FIELD: True, INTERRUPTED_FIELD: True}
    if isinstance(steps := fields.get("steps"), list):
        fields["steps"] = [_marked_step(step) for step in steps]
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


def _is_interrupted_reply(node: Any) -> bool:
    return (
        isinstance(node, dict)
        and node.get("role") == "assistant"
        and node.get(INTERRUPTED_FIELD) is True
    )


def continuable(tree: Mapping[str, Any], node_id: str) -> bool:
    """這則可以按「繼續」：目前位置就是它、是被打斷的回覆、底下沒有任何節點、不是群聊寫的.

    不分停下的原因（``endedBy``）。
    """
    messages = tree.get("messages")
    if not isinstance(messages, dict) or tree.get("currentId") != node_id:
        return False
    node = messages.get(node_id)
    return (
        _is_interrupted_reply(node)
        and not node.get("childrenIds")
        and not is_group_model(node.get("name"))
        and not any(
            isinstance(other, dict) and other.get("parentId") == node_id
            for other in messages.values()
        )
    )


def is_continue_prompt(tree: Mapping[str, Any], user_id: str) -> bool:
    """這則是「繼續」的提示：字一字不差、標了來源與系統發言者，接在被打斷的回覆底下.

    瀏覽器也能自己存一則一樣的；認成提示沒有一項放寬（不寫送出紀錄、原意改從存檔取、不用寬鬆標準）。
    """
    messages = tree.get("messages")
    if not isinstance(messages, dict):
        return False
    node = messages.get(user_id)
    return (
        isinstance(node, dict)
        and node.get("role") == "user"
        and node.get("name") == SYSTEM_SPEAKER
        and node.get("origin") == CONTINUE_ORIGIN
        and node.get("content") == CONTINUE_PROMPT
        and _is_interrupted_reply(messages.get(node.get("parentId") or ""))
    )


def continue_turn_intent(session: Mapping[str, Any]) -> UserIntent:
    """「繼續」那一輪給審查員的原意：存檔裡最後一則人話（不看請求本文）."""
    return retrigger_intent(TreeMessageManager.get_linear_path(session["messages"]))
