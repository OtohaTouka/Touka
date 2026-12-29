"""正在跑的工作，只有數量（開發者通道，ADR-0335 PR 1b）.

第 2 題甲的 Docker 更新只在合計是零時做：串流（含還沒開始串流的網頁請求）、背景活動、SNS 回覆、
子代理、代理人行程、待核准，加上維護作業（備份工作、還原）與等這一輪收尾才跑的（ADR-0393）。
還原的狀態在 ``routers/system``，由呼叫端傳進來。
``stream_buffer_service.list_active`` 會順手收掉逾時的串流，這是它既有的行為，數量是收完後的；
所以只能在事件迴圈上呼叫（入口是 ``async def``）。IDE／API 不串流的聊天沒有登記，算不到。
"""

from __future__ import annotations

from src.models.dev_channel import ActiveWork
from src.services import destructive_ops, reply_in_flight
from src.services.activity_registry import activity_registry
from src.services.after_turn import after_turn
from src.services.approval_service import approval_service
from src.services.process_registry import process_registry
from src.services.stream_buffer_service import stream_buffer_service
from src.services.subagent_registry import subagent_registry
from src.services.system_backup import running_backup_jobs


def active_work_counts(*, restoring: bool) -> ActiveWork:
    """八類各自的數量與合計。"""
    counts = {
        "streams": len(stream_buffer_service.list_active()) + stream_buffer_service.pending_total(),
        # 心跳從開跑就算，不等第一個脈衝登記（那之前要看模型健康，可能好幾秒）
        "activities": len(
            {*activity_registry.snapshot(), *destructive_ops.conversations_with_heartbeats()}
        ),
        "sns_replies": reply_in_flight.total(),
        "subagents": subagent_registry.count(),
        "processes": process_registry.total(),
        "pending_approvals": approval_service.pending_count(),
        "maintenance": running_backup_jobs() + int(restoring),
        "waiting": after_turn.counts(),
    }
    return ActiveWork(**counts, total=sum(counts.values()))
