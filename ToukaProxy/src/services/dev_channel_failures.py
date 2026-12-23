"""開發者通道：這段對話最近的工具失敗（ADR-0335，暫時功能）.

``run_react_loop`` 每一輪收齊工具結果時呼叫 ``record_tool_outcomes``：交回模型的結果都經過那裡
（提早 return 的驗證錯誤、政策拒絕、執行器例外的結果都在內），主對話與子代理都跑那個迴圈。
只放記憶體、以（靈魂、對話）分開，子代理記在派它的靈魂與對話名下；重啟清空。
不看開關：開關打開前發生的失敗也能附上。每一輪都會跑，所以自己接住所有例外、同一種錯誤只記一次。
"""

from __future__ import annotations

import json
import logging
from collections import OrderedDict, deque
from typing import TYPE_CHECKING, Any

from src.models.dev_channel import (
    FAILURE_SNIPPET_CHARS,
    FAILURES_PER_CONVERSATION,
    MAX_TOOL_NAME_CHARS,
    MAX_TRACKED_CONVERSATIONS,
    FailureNote,
)
from src.models.identity import AgentIdentity
from src.services import tool_errors
from src.utils.dev_channel_gate import conversation_excluded
from src.utils.dev_channel_redact import known_error_class, redact_report_text
from src.utils.presence import PARENT_IDENTITY, PARENT_SESSION_ID
from src.utils.secrets import mask_record_secret_keys
from src.utils.time_utils import get_current_epoch
from src.utils.tool_outcome import result_counts_as_success

if TYPE_CHECKING:
    from collections.abc import Sequence

logger = logging.getLogger(__name__)

DEV_CHANNEL_TOOL = "dev_channel"

_recent: OrderedDict[tuple[str, str], deque[FailureNote]] = OrderedDict()
_logged_errors: set[str] = set()


def conversation_of(ctx: Any) -> tuple[str, str] | None:
    """（靈魂、對話）；子代理先換成派它的那一個，換完仍沒有對話編號就不記。"""
    if ctx.get("subagent_run"):
        owner, session_id = ctx.get(PARENT_IDENTITY), ctx.get(PARENT_SESSION_ID)
    else:
        owner, session_id = ctx.get("identity"), ctx.get("session_id")
    if not isinstance(owner, AgentIdentity) or not isinstance(session_id, str) or not session_id:
        return None
    return owner.agent_id, session_id


def _redact_values(value: Any) -> Any:
    """每個字串值各自遮（每個值的開頭就是行首，金鑰樣的「名稱＝值」才遮得到）。"""
    if isinstance(value, str):
        return redact_report_text(value, FAILURE_SNIPPET_CHARS)
    if isinstance(value, dict):
        return {key: _redact_values(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_values(item) for item in value]
    return value


def _args_text(args: Any) -> str:
    if isinstance(args, str):
        return args
    masked = _redact_values(mask_record_secret_keys(args))
    return json.dumps(masked, ensure_ascii=False, default=str)


def _record(ctx: Any, tool_calls: Sequence[Any], results: Sequence[tuple[Any, ...]]) -> None:
    excluded = conversation_excluded(ctx, request_model=None, request_incognito=False)
    key = None if excluded else conversation_of(ctx)
    if key is None:
        return
    args_by_call = {getattr(call, "id", None): getattr(call, "args", None) for call in tool_calls}
    now = get_current_epoch()
    for call_id, name, text, *_images in results:
        if name == DEV_CHANNEL_TOOL or result_counts_as_success(name, text):
            continue
        note = FailureNote(
            tool=redact_report_text(str(name or ""), MAX_TOOL_NAME_CHARS),
            error_class=known_error_class(tool_errors.extract_error_class(text)),
            args=redact_report_text(_args_text(args_by_call.get(call_id)), FAILURE_SNIPPET_CHARS),
            result=redact_report_text(text, FAILURE_SNIPPET_CHARS),
            at=now,
        )
        notes = _recent.pop(key, None) or deque(maxlen=FAILURES_PER_CONVERSATION)
        notes.append(note)
        _recent[key] = notes
        while len(_recent) > MAX_TRACKED_CONVERSATIONS:
            _recent.popitem(last=False)


def record_tool_outcomes(
    ctx: Any, tool_calls: Sequence[Any], results: Sequence[tuple[Any, ...]]
) -> None:
    """記下這一輪沒成功的工具結果；出錯只記 log，不影響對話。"""
    try:
        _record(ctx, tool_calls, results)
    except Exception as exc:
        kind = type(exc).__name__
        if kind not in _logged_errors:
            _logged_errors.add(kind)
            logger.exception("Could not record a tool failure for the dev channel (%s).", kind)


def recent_for(ctx: Any) -> list[FailureNote]:
    """這段對話最近的工具失敗（舊的在前）。"""
    key = conversation_of(ctx)
    return list(_recent.get(key, ())) if key is not None else []
