"""進度事件 (touka_progress) 純函式建構器 (SSOT)。

統一 Agent「複數行動」過程中各 emit 點的結構化進度事件形狀，讓前端
useProgress 能依 `kind` 分流渲染（ReAct 自主迴圈、終端自我修復、群聊
roster、創建流水線、工具內部重試）。

設計原則（禁令18：跨切面純函式抽離，可單測）：
- 全部為無副作用純函式，每次回傳全新 dict。
- 外層統一為 {"type": "touka_progress", "kind": <str>, ...}。
- 由呼叫端決定傳輸方式：handler/dispatcher 以 ``yield f"data: {json.dumps(ev)}\\n\\n"``
  推送；tool_executor 則 ``await queue.put(ev)``。
"""
from __future__ import annotations

from typing import Literal

# SSE 事件外層 type（前端 connections.ts customEventTypes 需對應註冊）。
PROGRESS_EVENT_TYPE = "touka_progress"
# 回覆失敗的原因（前端 useProgress.ts 的同名常數要對應）。
GENERATION_FAILURE_KIND = "generation_failure"
# 系統結束這一輪的原因（ADR-0372）：做過的事存好、節點記 ``endedBy``，可以按「繼續」
TURN_TIME_LIMIT = "turn_time_limit"
TURN_SPEND_CAP = "turn_spend_cap"
TURN_BUFFER_FULL = "turn_buffer_full"
TURN_PROVIDER_BUSY = "turn_provider_busy"  # 廠商一直忙線，等到上限（ADR-0373）
TURN_PROVIDER_QUOTA = "turn_provider_quota"  # 廠商帳戶的額度用完（ADR-0373）
TURN_LIMIT_ENDS = frozenset({
    TURN_TIME_LIMIT, TURN_SPEND_CAP, TURN_BUFFER_FULL, TURN_PROVIDER_BUSY, TURN_PROVIDER_QUOTA,
})
# 開這一輪的人被停用、刪除、登出所有地方或改了密碼：同樣存好再結束，不算一輪的上限
TURN_SIGNED_OUT = "turn_signed_out"
SYSTEM_ENDS = TURN_LIMIT_ENDS | {TURN_SIGNED_OUT}


def _progress(kind: str, **fields: object) -> dict[str, object]:
    """組裝統一外層的進度事件。

    Args:
        kind (str): 進度種類（react_slots / repair / group / creation_stage / tool_retry）。
        **fields (object): 該種類專屬欄位。

    Returns:
        dict[str, object]: 結構化進度事件。
    """
    return {"type": PROGRESS_EVENT_TYPE, "kind": kind, **fields}


def generation_failure_event(error_type: str, detail: str | None = None) -> dict[str, object]:
    """這一輪回覆失敗的原因（只在 UI 路徑送）。

    Args:
        error_type (str): 失敗類型（retry.py）。
        detail (str | None): 廠商原文；呼叫端判定看的人可以看才傳，沒有就不帶這個鍵。

    Returns:
        dict[str, object]: generation_failure 進度事件。
    """
    fields: dict[str, object] = {"error_type": error_type}
    if detail:
        fields["detail"] = detail
    return _progress(GENERATION_FAILURE_KIND, **fields)


def react_slots_event(current: int, total: int) -> dict[str, object]:
    """ReAct 自主迴圈進度。

    Args:
        current (int): 已消耗的自主回合數（1-based，1 表示正進入第一個自主回合）。
        total (int): 本次會話的自主行動總額（初始 slots）。

    Returns:
        dict[str, object]: react_slots 進度事件。
    """
    return _progress("react_slots", current=current, total=total)


def repair_event(attempt: int, max_attempts: int) -> dict[str, object]:
    """終端指令自我修復進度。

    Args:
        attempt (int): 1-based 目前修復嘗試序。
        max_attempts (int): 最大修復嘗試次數。

    Returns:
        dict[str, object]: repair 進度事件。
    """
    return _progress("repair", attempt=attempt, max=max_attempts)


def group_event(index: int, total: int, agent: str) -> dict[str, object]:
    """群聊 roster 進度：正在處理第 index/total 位成員。

    Args:
        index (int): 1-based 目前成員序。
        total (int): roster 成員總數。
        agent (str): 成員顯示名稱或 ID（不寫死，由呼叫端傳入）。

    Returns:
        dict[str, object]: group 進度事件。
    """
    return _progress("group", index=index, total=total, agent=agent)


def creation_stage_event(
    stage: str, status: str, target_kind: str = ""
) -> dict[str, object]:
    """創建流水線階段進度。

    Args:
        stage (str): 階段名（VALIDATE / SMOKE / COMMIT / EVAL）。
        status (str): 階段狀態（running / ok / failed）。
        target_kind (str): 創建標的種類（如 skill / mcp），可選。

    Returns:
        dict[str, object]: creation_stage 進度事件。
    """
    return _progress("creation_stage", stage=stage, status=status, target_kind=target_kind)


def tool_retry_event(tool: str, attempt: int, max_attempts: int) -> dict[str, object]:
    """工具內部重試進度（如 research 模型 fallback）。

    Args:
        tool (str): 工具名稱。
        attempt (int): 1-based 目前嘗試序。
        max_attempts (int): 最大嘗試次數。

    Returns:
        dict[str, object]: tool_retry 進度事件。
    """
    return _progress("tool_retry", tool=tool, attempt=attempt, max=max_attempts)


def token_usage_event(
    total_tokens: int,
    cost_usd: float,
    usage_pct: float | None = None,
    context_breakdown: dict[str, object] | None = None,
    estimated: bool = False,
) -> dict[str, object]:
    """本回合 token 用量與估算成本（供活動列即時顯示資源耗費）。

    Args:
        total_tokens (int): 本回合輸入＋輸出 token 總數。
        cost_usd (float): 本回合估算成本（USD）。
        usage_pct (float | None): context window 占用百分比（input_tokens / 模型 window），
            供 ContextMeter 顯示（ADR-0092 Phase B）。None 時不附加。
        context_breakdown (dict | None): 分類別用量分解（{usage_pct, window, total_tokens,
            breakdown:{category:tokens}}），供 Claude Code /context 風格分解條。None 時不附加。
        estimated (bool): 含沒完成那一輪的估計用量（3b 裁定 6）；True 才附加 ``estimated``。

    Returns:
        dict[str, object]: token_usage 進度事件。
    """
    ev = _progress("token_usage", total=total_tokens, cost=cost_usd)
    if usage_pct is not None:
        ev["usage_pct"] = usage_pct
    if context_breakdown is not None:
        ev["context_breakdown"] = context_breakdown
    if estimated:
        ev["estimated"] = True
    return ev


def turn_spend_event(
    cost_usd: float, cap_usd: float | None, *, estimated: bool
) -> dict[str, object]:
    """這一輪到目前為止的全部花費（主代理、子代理、審查員、整理都算）與上限；每次送累計值.

    Args:
        cost_usd (float): 這一輪的花費（USD）。
        cap_usd (float | None): 一輪花費上限；None＝沒開。
        estimated (bool): 有任何一筆的單價是估的（價目表上沒有這個型號）。

    Returns:
        dict[str, object]: turn_spend 進度事件。
    """
    return _progress("turn_spend", cost=round(cost_usd, 6), cap=cap_usd, estimated=estimated)


def provider_wait_event(seconds: float, until_ms: int, attempt: int, total: int
                        ) -> dict[str, object]:
    """廠商忙線，開始等（ADR-0373）：等幾秒、等到什麼時候（毫秒 epoch）、第幾次／最多幾次."""
    return _progress("provider_wait", state="waiting", seconds=seconds, until_ms=until_ms,
                     attempt=attempt, max=total)


def provider_wait_done_event() -> dict[str, object]:
    """這次等完或提早結束：畫面收掉倒數."""
    return _progress("provider_wait", state="done")


def compaction_event(state: Literal["running", "done", "failed"]) -> dict[str, object]:
    """一輪中把較早的內容換成摘要（ADR-0369）：開始、換好了、沒成功."""
    return _progress("compaction", state=state)


def review_usage_event(total_tokens: int, cost_usd: float) -> dict[str, object]:
    """這一回合 Auto 審查員到目前為止的用量與估算成本（ADR-0342 PR C）。

    畫面顯示在本回合花費旁邊；不加進 ``token_usage``（那份要和稽核紀錄一致）。每次送累計值。

    Args:
        total_tokens (int): 審查員這一回合的 token 總數（四欄相加，和 token_usage 同算法）。
        cost_usd (float): 審查員這一回合的估算成本（USD）。

    Returns:
        dict[str, object]: review_usage 進度事件。
    """
    return _progress("review_usage", total=total_tokens, cost=cost_usd)
