"""工具生命週期事件封套 SSOT（提案 `p1-telemetry-envelope-plan.md`）。

把四散的工具事件（tool_start / tool_stream / tool_result / error）收斂成
**單一封套**——「一份事實、兩個投影」：

- **一份事實**：``ToolCallEvent`` dataclass，屬性名對齊 OpenTelemetry GenAI
  semantic conventions（``tool_name``←gen_ai.tool.name、``call_id``←gen_ai.tool.call.id、
  ``arguments``←gen_ai.tool.call.arguments、``operation``←gen_ai.operation.name、
  ``error_class``←error.type、``duration_ms``←span duration）。
- **人面投影**：``to_result_sse()`` → 既有 ``tool_result`` SSE 事件。**wire 欄位凍結**
  （前端 connections.ts customEventTypes / stream_tree.ts 依賴 id/tool/args/status/
  result/chunk）；新屬性（``duration_ms`` / ``error_class``）一律 **additive** 附加，
  前端忽略未知鍵，人面卡片重整留待 P3。
- **模型面投影**：沿用 ``src.services.tool_errors`` 的結構化 JSON（``result_text``），
  ``error_class`` 由 ``tool_errors.extract_error_class`` 抬成一級屬性。

設計原則（鏡像 ``progress_events.py``）：純函式、每次回傳全新 dict、無副作用。
本模組是工具生命週期事件型別的**單一定義處**（wire 常量），供 guard 與 handler 引用。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.utils import approval_window

# --- wire 事件型別常量（與前端 connections.ts customEventTypes 的凍結契約）---
TOOL_START = "tool_start"
TOOL_STREAM = "tool_stream"
TOOL_RESULT = "tool_result"
TOOL_ERROR = "error"
# hitl-unification H2：統一審批 broker 的請求／解算事件（審批卡走聊天 SSE 本身）
TOOL_APPROVAL_REQUEST = "tool_approval_request"
TOOL_APPROVAL_RESOLVED = "tool_approval_resolved"
# 這個工具正在使用者電腦上的小幫手視窗等人按（ADR-0353 PR 7a）；步驟照舊是執行中
TOOL_WAITING = "tool_waiting"
MCP_INTERACTION_REQUEST = "mcp_interaction_request"
MCP_INTERACTION_RESOLVED = "mcp_interaction_resolved"

# --- OTel gen_ai：工具執行的 operation 名 ---
OPERATION_EXECUTE_TOOL = "execute_tool"

# --- wire status 值（前端以字串比對：'error' → 紅，其餘 → 綠）---
_STATUS_SUCCESS = "success"
_STATUS_ERROR = "error"


def tool_start_event(*, call_id: str, tool: str, args: Any) -> dict[str, Any]:
    """人面投影：工具開始事件（wire 凍結：type/id/tool/args）。"""
    return {"type": TOOL_START, "id": call_id, "tool": tool, "args": args}


def tool_stream_event(*, call_id: str, chunk: str) -> dict[str, Any]:
    """人面投影：工具串流片段（wire 凍結：type/id/chunk）。"""
    return {"type": TOOL_STREAM, "id": call_id, "chunk": chunk}


def tool_waiting_event(*, call_id: str, waiting: bool) -> dict[str, Any]:
    """人面投影：開始等、或不用等人在小幫手視窗按了。只給畫面看，不存檔."""
    return {"type": TOOL_WAITING, "id": call_id, "waiting": waiting}


def tool_error_event(*, call_id: str, message: str) -> dict[str, Any]:
    """人面投影：例外事件（wire 凍結：type/id/message）。"""
    return {"type": TOOL_ERROR, "id": call_id, "message": message}


def tool_approval_request_event(
    *,
    exec_id: str,
    call_id: str,
    tool: str,
    args_preview: dict[str, Any],
    agent_id: str,
    risk: str,
    timeout_s: float | None,
    review_reason: str | None = None,
    hook_reason: str | None = None,
    human_only: bool = False,
    isolation: dict[str, Any] | None = None,
    preview: dict[str, Any] | None = None,
    review_code: str | None = None,
    waits_for_owner: bool = False,
) -> dict[str, Any]:
    """人面投影：審批請求（H2）。

    ``id``＝exec_id（approve/reject 端點的解算鍵）；``call_id`` 供前端把卡片對到
    同一工具步驟；``args`` 為截斷後預覽（非全量）。有值才帶（ADR-0246）：
    ``review_reason``＝Auto 審查員轉人的理由；``hook_reason``＝管理員設定的 hook 要求人核准
    （hook 沒給理由時是空字串，ADR-0292）；兩個理由都畫成卡上的字（看不見的字變記號，ADR-0347）；
    ``human_only``＝只有人能核准（硬地板）；
    ``isolation``＝隔離標示 ``{level, fallback?, features, reason, reason_detail}``；
    ``preview``＝小幫手掃描到的清單 ``{text, complete, helper_window, ack?}``（ADR-0317）；
    ``review_code``＝審查員的固定分類碼（``review_codes.ReviewCode``），前端依碼寫卡上第一句
    （ADR-0355）。``waits_for_owner``＝這張卡等到你回來（C4，ADR-0370）：``timeout`` 是 null。
    這些欄位只進前端，不進模型看得到的工具紀錄。
    """
    event: dict[str, Any] = {
        "type": TOOL_APPROVAL_REQUEST,
        "id": exec_id,
        "call_id": call_id,
        "tool": tool,
        "args": args_preview,
        "agent_id": agent_id,
        "risk": risk,
        "timeout": timeout_s,
    }
    # 理由是模型或 hook 程式寫的字：照卡片規則畫（ADR-0347），換行照留
    if review_reason is not None:
        event["review_reason"] = approval_window.shown(review_reason, multiline=True)
    if hook_reason is not None:
        event["hook_reason"] = approval_window.shown(hook_reason, multiline=True)
    if human_only:
        event["human_only"] = True
    if waits_for_owner:
        event["waits_for_owner"] = True
    if review_code is not None:
        event["review_code"] = review_code
    if isolation is not None:
        event["isolation"] = isolation
    if preview is not None:
        event["preview"] = preview
    return event


def tool_approval_resolved_event(
    *, exec_id: str, call_id: str, tool: str, decision: str
) -> dict[str, Any]:
    """人面投影：審批解算（H2）。

    ``decision``："approved"|"rejected"|"timeout"——卡片據此收斂狀態
    （含另一分頁解算、逾時自動拒的同步）。
    """
    return {
        "type": TOOL_APPROVAL_RESOLVED,
        "id": exec_id,
        "call_id": call_id,
        "tool": tool,
        "decision": decision,
    }


def mcp_interaction_request_event(
    *,
    interaction_id: str,
    call_id: str,
    tool: str,
    message: str,
    schema: dict[str, Any],
    timeout_s: float,
) -> dict[str, Any]:
    """MRTR form interaction；只含 local ID，永不投影 requestState。"""
    return {
        "type": MCP_INTERACTION_REQUEST,
        "id": interaction_id,
        "call_id": call_id,
        "tool": tool,
        "kind": "elicitation_form",
        "message": message,
        "schema": schema,
        "timeout": timeout_s,
    }


def mcp_interaction_resolved_event(
    *,
    interaction_id: str,
    call_id: str,
    tool: str,
    decision: str,
) -> dict[str, Any]:
    """MRTR interaction 終態；不含 response 或上游 state。"""
    return {
        "type": MCP_INTERACTION_RESOLVED,
        "id": interaction_id,
        "call_id": call_id,
        "tool": tool,
        "decision": decision,
    }


@dataclass(frozen=True)
class ToolCallEvent:
    """一次工具調用的規範事實（OTel gen_ai 命名）。

    由執行層在調用結束時建構一次，再投影成人面 SSE 與模型面結構化錯誤，
    確保兩個投影同源（single source of truth）。
    """

    call_id: str  # ← gen_ai.tool.call.id
    tool_name: str  # ← gen_ai.tool.name
    arguments: dict[str, Any]  # ← gen_ai.tool.call.arguments
    status: str  # "ok" | "error"（span status）
    error_class: str | None = None  # ← error.type（沿用 tool_errors 五類）
    duration_ms: float | None = None  # ← span duration
    result_text: str | None = None  # 模型面/人面共用結果文字
    operation: str = OPERATION_EXECUTE_TOOL  # ← gen_ai.operation.name

    def status_wire(self) -> str:
        """把內部 span status（ok/error）映射為前端字串（success/error）。"""
        return _STATUS_SUCCESS if self.status == "ok" else _STATUS_ERROR

    def to_result_sse(self) -> dict[str, Any]:
        """人面投影：tool_result SSE 事件。

        wire 凍結四鍵（type/id/result/status）恆在；``tool`` 也恆在（chat-readability A2：
        沒有開始事件的結果——被擋下、叫了不存在的工具——畫面才知道是哪個工具）；``error_class`` 與
        ``duration_ms`` 僅在有值時 additive 附加（前端忽略未知鍵）。完成時間 ``finished_at``
        由轉發給畫面的那一層蓋（``stamp_finished_at``）。
        """
        ev: dict[str, Any] = {
            "type": TOOL_RESULT,
            "id": self.call_id,
            "tool": self.tool_name,
            "result": self.result_text,
            "status": self.status_wire(),
        }
        if self.error_class:
            ev["error_class"] = self.error_class
        if self.duration_ms is not None:
            ev["duration_ms"] = self.duration_ms
        return ev


# chat-readability A2：工具完成時間（epoch 毫秒整數），轉發給畫面時才蓋
FINISHED_AT_FIELD = "finished_at"
_STAMPED_EVENTS = (TOOL_RESULT, TOOL_ERROR)


def stamp_finished_at(event: Any, epoch_ms: int) -> Any:
    """``tool_result`` 與工具例外的 ``error`` 回傳加上完成時間的新 dict.

    其他事件原樣回傳（同一個物件）。
    """
    if isinstance(event, dict) and event.get("type") in _STAMPED_EVENTS:
        return {**event, FINISHED_AT_FIELD: epoch_ms}
    return event
