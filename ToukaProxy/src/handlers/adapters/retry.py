"""主迴圈重試的錯誤分類（ADR-0248 3b-U5a；DEV-A 附註 3、29；R-3b ② M1、L3、L5）。

adapter 只把「這次失敗可以重試」標在 RoundError 上（``retry_note``＝重試狀態文字的前半、
``retry_after``＝廠商要求的等待秒數），真正的退避與重送在 react_core。可重試的有：

- 狀態碼 408／409／429 與 5xx（含 529）；400 等其他狀態一律直接顯示；
- 串流還沒收到 200 就斷（標頭在生成前就回，計費風險低）；非串流只重試連不上（``ConnectError``／
  ``ConnectTimeout``／``PoolTimeout``）——讀逾時、讀到一半斷線表示請求已送出、廠商可能還在生成；
- 200 之後才收到的錯誤本文，型別或代碼等同 429／5xx（``overloaded_error``、``UNAVAILABLE``…）；
- 還沒有任何輸出時的首事件逾時與閒置逾時。整輪上限、已經收到輸出之後的閒置逾時不重試
  （避免卡好幾個整輪、輸出重複計費）。

「忙線」（``RoundError.busy``，ADR-0373）只指廠商開始做之前就擋下的：429，和串流收到的 503、529。
真人自己在網頁開的那一輪對它久等（``patient_wait``）；非串流的 503、529 可能是上游做完、中轉站才
回錯，200 之後才說忙的可能已經計費，兩種都照一般失敗。廠商說 ``x-should-retry: false``、額度用完
（``billing_error``）的不重試。

串流開了之後的斷線、半截串流、壞資料不重試。complete_once 不看這些標記（R3：只送 1 次）。

內容超過模型能讀的範圍（``context_too_long``，ADR-0368）不重試；react_core 清掉較早的工具結果後
只再送一次。只從本文的代碼或原文認出來，狀態碼表不變（400／413 仍是 ``invalid_request``）。
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import replace
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Any

import httpx
import httpx2

from src.utils.progress_events import SYSTEM_ENDS, TURN_SPEND_CAP
from src.utils.time_utils import get_current_epoch

from .base import RoundError

if TYPE_CHECKING:
    from .stream_timeout import RoundClock

RETRYABLE_STATUS = frozenset({408, 409, 429})
_SERVER_ERRORS = range(500, 600)  # 5xx（含 529）也可重試
MAX_RETRY_AFTER_S = 30.0  # 一般重試：廠商要求等更久時照這個上限（react_core 用；禁令 18）
# 忙線時的耐心等待（ADR-0373）：同一步最多重試幾次、單次與同一輪累計最多等多久、第一次等多久
BUSY_RETRIES = 8
MAX_BUSY_WAIT_S = 300.0
MAX_TURN_WAIT_S = 900.0
BUSY_BACKOFF_S = 2.0
_BUSY_STATUS = frozenset({503, 529})  # 429 之外，串流時才算忙線
# 200 之後的錯誤本文：這些型別／代碼等同 429／5xx（Anthropic、OpenAI、Gemini 的寫法）
_BUSY_ERROR_TYPES = frozenset({"overloaded_error", "api_error", "rate_limit_error",
                               "server_error"})
# 連不上（請求還沒送出）：非串流路徑只有這些能重試（R-3b ② N1）
_CONNECT_FAILURES = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout,
                     httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.PoolTimeout)
_BUSY_ERROR_CODES = frozenset({"UNAVAILABLE", "RESOURCE_EXHAUSTED", "INTERNAL",
                               "server_error", "rate_limit_exceeded",
                               "server_is_overloaded", "slow_down"})
# 帳戶的額度或花費上限用完（429）：重試沒有用（查證 2026-12-23）。OpenAI：
# https://developers.openai.com/api/docs/guides/error-codes；最後一個是 Anthropic 的
# ``error.details.error_code``：https://platform.claude.com/docs/en/api/errors
_QUOTA_CODES = frozenset({
    "insufficient_quota", "credit_balance_exhausted", "organization_spend_limit_exceeded",
    "project_spend_limit_exceeded", "api_key_spend_limit_exceeded",
    "organization_usage_limit_exceeded", "enforced_spend_limit_reached",
})
# Anthropic 自己設的花費上限回 400，只能從原文的開頭認（查證 2026-12-23）：
# https://platform.claude.com/docs/en/api/rate-limits
_SPEND_LIMIT_OPENINGS = ("You have reached your specified API usage limits",
                         "You have reached your specified workspace API usage limits")
_MAX_CAUSE_DEPTH = 8  # 例外鏈最多往下找幾層（禁令 18；循環的鏈也會停）
_NO_REPLY_DETAIL_CHARS = 200  # 沒有回覆時，錯誤訊息最多附多少上游內容
_NO_REPLY_ERROR_FIELDS = ("type", "code", "status", "message")
_RETRY_DELAY = re.compile(r"(\d+(?:\.\d+)?)s")  # RetryInfo 的 retryDelay，如 "27s"
# StopFailure hook 的錯誤類型（名稱照 Claude Code）
AUTHENTICATION_FAILED = "authentication_failed"
_STATUS_ERROR_TYPES = {
    400: "invalid_request",
    413: "invalid_request",
    415: "invalid_request",
    422: "invalid_request",
    401: AUTHENTICATION_FAILED,
    403: AUTHENTICATION_FAILED,
    402: "billing_error",
    404: "model_not_found",
    429: "rate_limit",
    529: "overloaded",
}
_BODY_ERROR_TYPES = {
    "overloaded_error": "overloaded",
    "rate_limit_error": "rate_limit",
    "rate_limit_exceeded": "rate_limit",
    "server_is_overloaded": "overloaded",
    "slow_down": "rate_limit",
    "RESOURCE_EXHAUSTED": "rate_limit",
    "api_error": "server_error",
    "server_error": "server_error",
    "INTERNAL": "server_error",
    "UNAVAILABLE": "server_error",
    "invalid_request_error": "invalid_request",
    "request_too_large": "invalid_request",
    "authentication_error": AUTHENTICATION_FAILED,
    "permission_error": AUTHENTICATION_FAILED,
    "not_found_error": "model_not_found",
    "billing_error": "billing_error",
}
# 內容超過模型能讀的範圍（ADR-0368）。誤判的後果只是多清一次再送，不放寬任何權限。
CONTEXT_TOO_LONG = "context_too_long"
_CONTEXT_CODES = frozenset({"context_length_exceeded"})  # OpenAI Chat／Responses（沒查證）
_CONTEXT_MESSAGES = re.compile(
    # Anthropic 400 invalid_request_error（查證 2026-12-22：
    # https://platform.claude.com/docs/en/build-with-claude/context-windows）
    r"prompt is too long"
    r"|exceed context limit"  # Anthropic 舊型號：input length and max_tokens exceed（沒查證）
    r"|maximum context length is"  # OpenAI Chat 與相容（DeepSeek 等）（沒查證）
    r"|exceeds the context window"  # OpenAI Responses（沒查證）
    r"|maximum prompt length is"  # xAI（沒查證）
    # Gemini 400 INVALID_ARGUMENT（沒查證）；"token count" 會被遮憑證的規則遮掉，不比對那幾個字
    r"|input .{0,60}exceeds the maximum number of tokens",
    re.IGNORECASE,
)
CONTEXT_FULL_TEXT = "❌ **API 發生錯誤**\n\n`這一輪的內容超過模型能讀的範圍（context window）`"
# StopFailure hook 的名稱照 Claude Code（ADR-0292）：內容太長對 hook 仍是 invalid_request，
# 一輪的花費上限它沒有對應的名稱
_STOP_FAILURE_NAMES = {CONTEXT_TOO_LONG: "invalid_request", TURN_SPEND_CAP: "unknown"}
# 失敗種類只會是這些；交給模型或寫進紀錄前對照它，表外的一律當 unknown（ADR-0318）
KNOWN_ERROR_TYPES = frozenset(
    {*_STATUS_ERROR_TYPES.values(), *_BODY_ERROR_TYPES.values(), "server_error", "unknown",
     CONTEXT_TOO_LONG, *SYSTEM_ENDS}
)


def retryable_status(status: int) -> bool:
    """408／409／429 與 5xx 可重試。"""
    return status in RETRYABLE_STATUS or status in _SERVER_ERRORS


def error_type_for_status(status: int) -> str:
    """HTTP 狀態對應的錯誤類型；其他 5xx 是 server_error，對不上的是 unknown。"""
    if status in _STATUS_ERROR_TYPES:
        return _STATUS_ERROR_TYPES[status]
    return "server_error" if status in _SERVER_ERRORS else "unknown"


def retry_after_s(headers: Any) -> float | None:
    """``retry-after-ms``／``retry-after``（秒或 HTTP 日期）→ 秒數；看不懂回 None。"""
    if not headers:
        return None
    candidates = [(headers.get("retry-after-ms"), 1000.0), (headers.get("retry-after"), 1.0)]
    for value, scale in candidates:
        if not value:
            continue
        try:
            seconds = float(value) / scale
        except ValueError:
            try:
                seconds = parsedate_to_datetime(value).timestamp() - get_current_epoch()
            except (TypeError, ValueError):
                continue
        if math.isfinite(seconds):
            return max(seconds, 0.0)
    return None


def retry_info_s(body: Any) -> float | None:
    """Google 錯誤本文的 RetryInfo（``error.details[].retryDelay``）→ 秒數；看不懂回 None。"""
    try:
        details = (json.loads(body) if isinstance(body, str | bytes) else body)["error"]["details"]
    except (ValueError, TypeError, KeyError):
        return None
    for detail in details if isinstance(details, list) else []:
        delay = detail.get("retryDelay") if isinstance(detail, dict) else None
        match = _RETRY_DELAY.fullmatch(delay) if isinstance(delay, str) else None
        if match:
            return float(match.group(1))
    return None


def error_message(body: Any) -> str | None:
    """廠商錯誤本文裡的 ``error.message``；不是預期的形狀就 None（不帶外框或 HTML 錯誤頁）。"""
    if isinstance(body, str | bytes):
        try:
            body = json.loads(body)
        except (ValueError, RecursionError):
            return None
    if not isinstance(body, dict):
        return None
    error = body.get("error", body)
    message = error.get("message") if isinstance(error, dict) else error
    return message if isinstance(message, str) and message else None


def _quota_code(error: dict[str, Any]) -> str | None:
    """額度用完的代碼；廠商放在 ``code``、``type`` 或 ``details.error_code``，都不是就 None。"""
    details = error.get("details")
    inner = details.get("error_code") if isinstance(details, dict) else None
    return next((code for code in (error.get("code"), error.get("type"), inner)
                 if isinstance(code, str) and code in _QUOTA_CODES), None)


def error_code(body: Any) -> Any:
    """廠商錯誤本文裡的 ``error.code``（解析同 ``error_message``），額度用完的優先；沒有就 None。"""
    if isinstance(body, str | bytes):
        try:
            body = json.loads(body)
        except (ValueError, RecursionError):
            return None
    if not isinstance(body, dict):
        return None
    error = body.get("error", body)
    return _quota_code(error) or error.get("code") if isinstance(error, dict) else None


def says_context_too_long(code: Any, message: str | None) -> bool:
    """錯誤代碼或原文說內容超過模型能讀的範圍。"""
    if isinstance(code, str) and code in _CONTEXT_CODES:
        return True
    return isinstance(message, str) and _CONTEXT_MESSAGES.search(message) is not None


def context_full_error(label: str) -> RoundError:
    """回 200，但模型讀到 context window 上限、回覆被切斷（Claude）；不重試。"""
    return RoundError(CONTEXT_FULL_TEXT, error_type=CONTEXT_TOO_LONG,
                      detail=f"{label}: the reply stopped at the model's context window")


def stop_failure_type(error_type: str) -> str:
    """給 StopFailure hook 的錯誤名稱（照 Claude Code，ADR-0292）。"""
    return _STOP_FAILURE_NAMES.get(error_type, error_type)


def on_status(error: RoundError, status: int, headers: Any, note: str,
              body: Any = None, *, streaming: bool, code: Any = None) -> RoundError:
    """標上錯誤類型；可重試的狀態碼再標重試文字與等待秒數（標頭優先，再看 RetryInfo）。

    ``code``：本文的錯誤代碼，用來認出內容太長（400）與額度用完（429）。``streaming``：這次是不是
    串流送出，503、529 只有串流時算忙線。
    """
    error = replace(error, error_type=error_type_for_status(status))
    if status == 400 and says_context_too_long(code, error.detail):
        return replace(error, error_type=CONTEXT_TOO_LONG)
    if (status == 429 and isinstance(code, str) and code in _QUOTA_CODES) or (
            status == 400 and (error.detail or "").startswith(_SPEND_LIMIT_OPENINGS)):
        return replace(error, error_type="billing_error")
    if not retryable_status(status):
        return error
    after = retry_after_s(headers)
    refused = bool(headers) and headers.get("x-should-retry") == "false"  # 廠商說不要重試
    return replace(error, retry_note=None if refused else note,
                   busy=status == 429 or (streaming and status in _BUSY_STATUS),
                   retry_after=retry_info_s(body) if after is None and body is not None else after)


def patient_wait(error: RoundError, nth: int, waited_s: float) -> float | None:
    """同一步第 ``nth`` 次忙線重試前等幾秒；次數用完、這次太久、會超過一輪的總時間都回 None。"""
    if nth > BUSY_RETRIES or error.retry_note is None:
        return None
    wait = max(error.retry_after or 0.0, BUSY_BACKOFF_S * 2 ** (nth - 1))
    return None if wait > min(MAX_BUSY_WAIT_S, MAX_TURN_WAIT_S - waited_s) else wait


def on_connect(error: RoundError, opened: bool, note: str) -> RoundError:
    """串流還沒收到 200 就斷可重試；串流開了之後才斷（半截）不重試。"""
    return error if opened else replace(error, retry_note=note)


def on_post_failure(error: RoundError, cause: BaseException, note: str) -> RoundError:
    """非串流送出失敗：只有連不上可重試；SDK 例外沿 ``__cause__`` 找原本的傳輸錯誤。"""
    seen: BaseException | None = cause
    for _ in range(_MAX_CAUSE_DEPTH):
        if isinstance(seen, _CONNECT_FAILURES):
            return replace(error, retry_note=note)
        if seen is None:
            break
        seen = seen.__cause__
    return error


def reports_usage(body: dict[str, Any]) -> bool:
    """回應帶了非零用量：廠商已經計費。形狀不對或全是 0 都不算。"""
    usage = body.get("usage")
    return isinstance(usage, dict) and any(
        isinstance(value, int | float) and value > 0 for value in usage.values()
    )


def _finish_reason(raw: Any) -> str | None:
    """回應為什麼結束（OpenAI、Gemini 是 dict，Claude 是 SDK 物件）；沒有就 None。"""
    if not isinstance(raw, dict):
        reason = getattr(raw, "stop_reason", None)
        return reason if isinstance(reason, str) else None
    for key, field in (("choices", "finish_reason"), ("candidates", "finishReason")):
        items = raw.get(key)
        first = items[0] if isinstance(items, list) and items else None
        reason = first.get(field) if isinstance(first, dict) else None
        if isinstance(reason, str):
            return reason
    return None


def _code_number(code: Any) -> Any:
    """``"429"`` → 429；看起來是數字卻轉不了（``"²"``、位數過多）就照原樣。"""
    if not (isinstance(code, str) and code.isdigit()):
        return code
    try:
        return int(code)
    except ValueError:
        return code


def no_reply_error(label: str, raw: Any) -> RoundError:
    """回 200 但沒有回覆：只取錯誤的固定欄位（整份回應可能帶我們送出的系統提示）。"""
    body = raw if isinstance(raw, dict) else {}
    upstream = body.get("error")
    fields: dict[str, Any] = {}
    if isinstance(upstream, dict):
        fields = {key: upstream[key] for key in _NO_REPLY_ERROR_FIELDS
                  if isinstance(upstream.get(key), str | int)}
    elif isinstance(upstream, str):
        fields = {"message": upstream}
    shown = dict(fields)
    if isinstance(body.get("status"), str):
        shown["response_status"] = body["status"]
    incomplete = body.get("incomplete_details")
    if isinstance(incomplete, dict) and isinstance(incomplete.get("reason"), str):
        shown["incomplete_reason"] = incomplete["reason"]
    finish = _finish_reason(raw)
    if finish is not None:
        shown["finish_reason"] = finish
    detail = "沒有回覆內容"
    if shown:
        detail = json.dumps(shown, ensure_ascii=False)[:_NO_REPLY_DETAIL_CHARS]
    return on_error_body(RoundError(f"{label} API Error (200)\n\n`{detail}`"), fields, label)


def _body_error_type(names: list[str], status: int | None) -> str:
    """錯誤本文的類型：先照表、再照狀態碼；OpenAI 圖片類的代碼是請求的問題。"""
    known = next((_BODY_ERROR_TYPES[name] for name in names if name in _BODY_ERROR_TYPES), None)
    if known is not None:
        return known
    if status is not None:
        return error_type_for_status(status)
    return "invalid_request" if any("image" in name for name in names) else "unknown"


def on_error_body(error: RoundError, body: Any, label: str) -> RoundError:
    """200 之後才收到的錯誤本文：標上錯誤類型；型別或代碼等同 429／5xx 就比照狀態碼可重試。"""
    if not isinstance(body, dict):
        return error
    if error.detail is None:
        error = replace(error, detail=error_message(body))
    code = body.get("code")
    number = _code_number(code)
    busy = (body.get("type") in _BUSY_ERROR_TYPES or body.get("status") in _BUSY_ERROR_CODES
            or code in _BUSY_ERROR_CODES
            or (isinstance(number, int) and retryable_status(number)))
    kind = body.get("status") or code or body.get("type")
    names = [name for name in (body.get("type"), body.get("status"), code) if isinstance(name, str)]
    error = replace(error, error_type=_body_error_type(
        names, number if isinstance(number, int) else None))
    if says_context_too_long(code, error.detail or body.get("message")):
        return replace(error, error_type=CONTEXT_TOO_LONG)
    if _quota_code(body) is not None:
        return replace(error, error_type="billing_error")
    return replace(error, retry_note=f"{label} busy ({kind})") if busy else error


def on_timeout(error: RoundError, clock: RoundClock) -> RoundError:
    """還沒有輸出時的首事件／閒置逾時可重試；整輪上限、已有輸出之後的閒置不重試。"""
    if clock.phase == "round" or clock.saw_output:
        return error
    return replace(error, retry_note=clock.timeout_text)
