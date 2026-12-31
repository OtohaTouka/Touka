"""後端記下工具步驟（ADR-0319 PR 2）.

心跳、網頁文字版存檔（分頁關掉時）與 SNS 寫回時，讀同一條 SSE 的工具事件，組成和前端
``ToolStep`` 同形狀的步驟，存在助理節點的 ``steps``；下一輪由 ``utils/tool_records`` 寫成工具紀錄，
畫面也照常顯示。配對規則同前端 ``ToukaChat/src/lib/stream_tree.ts`` 的 ``applyEventToTree``，
不同的地方：

- 核准只存結果（``approval.decision``）：存下來的是事後紀錄，沒有可以再按的核准資料。
- MCP 表單互動不是工具呼叫，不存。
- 有存檔上限（結果、工具名與參數鍵名、每個參數值、整組參數、每則步驟數），超過的註明截斷；
  步驟滿了丟最舊的已完成步驟、留新的（停下時正在跑的不會不見）；丟掉的步驟數記在節點上。
  看了以前照片的那一步不丟：沒有先問他，回覆裡要留得住（ADR-0277 修訂；一次回覆最多幾張有上限）。
- 帶 NaN／Infinity 的事件整個略過（存檔不接受這種值；前端 ``JSON.parse`` 失敗也是整個略過）。

對話紀錄照順序（chat-readability A2）：

- 步驟記下建立時這則回覆已經寫了多少字（``textAt``，UTF-16 字元數，算法見
  ``utils/text_position``），
  畫面照這個位置把文字和工具穿插；存檔時位置跟著實際存的文字移（``node_fields`` 的
  ``text_shift``／``text_length``）。
- 結果與工具例外帶的完成時間（``finished_at``，epoch 毫秒整數）與耗時（``duration_ms``）存成
  ``finishedAt``／``durationMs``；不是數字（或完成時間不是整數）就不存。
- 沒有對應步驟的結果（被擋下、叫了不存在的工具、沒帶參數就被退回）也建成一步；失敗的標
  ``blocked``（沒有執行）。被擋下的步驟有自己的上限 ``MAX_BLOCKED_STEPS``，不占執行過的
  ``MAX_STORED_STEPS``；已經因為上限丟掉的步驟，結果來了也不再建。

系統結束這一輪的原因（``generation_failure`` 帶固定代碼，ADR-0372）存在 ``endedBy``。

畫面上的小提示（``turn_notice``，ADR-0322 PR 2b）也在這裡收：存在同一個節點的 ``notices``
（種類與參數，每則有上限）；看到中斷的小提示就標 ``generationStopped``（心跳、SNS 這類
不經網頁的路徑，停止時不會丟例外，下一輪靠這個旗標知道上一輪被停了）。

回合卡片（``turn_files``，ADR-0341 PR 3）也在這裡收：驗證過形狀的存在 ``changedFiles``。
"""

from __future__ import annotations

import json
import math
from typing import Any, NoReturn, Protocol

from src.utils.interrupted_turn import ENDED_BY_FIELD, STEPS_DROPPED_FIELD
from src.utils.progress_events import GENERATION_FAILURE_KIND, PROGRESS_EVENT_TYPE, SYSTEM_ENDS
from src.utils.secrets import mask_record_secret_keys
from src.utils.text_position import sse_text_delta, utf16_len
from src.utils.tool_events import (
    TOOL_APPROVAL_REQUEST,
    TOOL_APPROVAL_RESOLVED,
    TOOL_ERROR,
    TOOL_RESULT,
    TOOL_START,
    TOOL_STREAM,
)
from src.utils.turn_files import CHANGED_FILES_FIELD, TURN_FILES_EVENT, stored_turn_files
from src.utils.turn_notices import (
    NOTICE_ENVIRONMENT_CHANGED,
    NOTICE_INTERRUPTED,
    NOTICE_RECALLED,
    NOTICES_FIELD,
    TURN_NOTICE_EVENT,
    add_notice,
    stored_notice,
)

# 存檔上限（code point）：紀錄只讀結果開頭 80 字與參數開頭 40 字，這裡留給畫面看
MAX_STORED_RESULT_CHARS = 2000
MAX_STORED_ARG_CHARS = 500
MAX_STORED_ARGS_CHARS = 4000  # 整組參數序列化後的上限，超過就改存截斷的 JSON 字串
MAX_STORED_NAME_CHARS = 200  # 工具名與參數鍵名
MAX_STORED_STEPS = 30
MAX_BLOCKED_STEPS = 10  # 被擋下、沒有執行的步驟另外算
TRUNCATED_NOTE = "…（存檔時截斷）"

_STATUS_RUNNING = "running"
_STATUS_AWAITING = "awaiting_approval"
_STATUS_SUCCESS = "success"
_STATUS_ERROR = "error"
_FINISHED = (_STATUS_SUCCESS, _STATUS_ERROR)
_SSE_DATA = "data: "


def _cap(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + TRUNCATED_NOTE


def _capped_value(value: Any, limit: int) -> Any:
    """字串照字數截；其他值序列化後超過上限就改存截斷的 JSON 字串.

    變成字串後，下一輪的紀錄就不能再照鍵名遮蔽（``password`` 這類鍵），所以先把秘密鍵的值換掉；
    用紀錄專用的鍵名（含 ``Authorization``，ADR-0324）。
    """
    if isinstance(value, str):
        return _cap(value, limit)
    try:
        dumped = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return _cap(str(mask_record_secret_keys(value)), limit)
    if len(dumped) <= limit:
        return value
    return _cap(json.dumps(mask_record_secret_keys(value), ensure_ascii=False), limit)


def _capped_args(args: Any) -> Any:
    if not isinstance(args, dict):
        return None if args is None else _capped_value(args, MAX_STORED_ARG_CHARS)
    capped = {
        _cap(str(key), MAX_STORED_NAME_CHARS): _capped_value(value, MAX_STORED_ARG_CHARS)
        for key, value in args.items()
    }
    return _capped_value(capped, MAX_STORED_ARGS_CHARS)


def _epoch_ms(value: Any) -> int | None:
    """完成時間：整數值（布林不算；``1.0`` 這類算，和前端 ``Number.isInteger`` 一樣）、不是負數."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not value.is_integer():
        return None
    return int(value) if value >= 0 else None


def _duration_ms(value: Any) -> int | float | None:
    """耗時：有限的數字（布林不算）、不是負數."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value if value >= 0 else None


def _saw_old_photo(step: dict[str, Any]) -> bool:
    asked = step["args"] if step["tool"] == "memory_tools" else None
    return isinstance(asked, dict) and asked.get("photo") is True and step["status"] == "success"


def _reject_constant(name: str) -> NoReturn:
    """``json.loads`` 遇到 NaN、Infinity 時呼叫：讓這個事件解析失敗、整個略過."""
    raise ValueError(name)


class RecordSink(Protocol):
    """收截短之前的事件（完整紀錄，``services/turn_records``）."""

    def feed(self, event: dict[str, Any]) -> None:
        """讀一個串流事件；不能往外丟例外."""


class ToolStepCollector:
    """一個回覆（網頁一輪、心跳一個脈衝、SNS 一則）的工具步驟."""

    def __init__(self, records: RecordSink | None = None) -> None:
        self.records = records
        self._steps: list[dict[str, Any]] = []
        self._by_call_id: dict[str, dict[str, Any]] = {}
        self._dropped: set[str] = set()
        self._executed = 0  # 不是 blocked 的步驟數（上限 MAX_STORED_STEPS）
        self._blocked = 0  # blocked 的步驟數（上限 MAX_BLOCKED_STEPS）
        self._text_len = 0  # 這則回覆到目前寫了多少字（UTF-16）
        self._notices: list[dict[str, Any]] = []
        self._stopped = False
        self._changed: dict[str, Any] | None = None
        self._ended_by: str | None = None  # 系統結束的原因代碼
        self._version = 0  # 文字與工具串流輸出以外的事件數：存檔點據此在工具邊界寫（ADR-0364）

    def feed_sse(self, chunk: str) -> None:
        """讀一段 SSE 文字（可含多個事件）；不是 JSON 物件的資料行略過."""
        for raw in chunk.split("\n"):
            line = raw.strip()
            if not line.startswith(_SSE_DATA):
                continue
            try:
                event = json.loads(line[len(_SSE_DATA):], parse_constant=_reject_constant)
            except ValueError:
                continue
            if isinstance(event, dict):
                self.feed(event)

    def feed(self, event: dict[str, Any]) -> None:
        """讀一個已解析的事件；回覆文字只記長度，不是工具事件的略過（MCP 表單互動也略過）."""
        if self.records is not None:
            self.records.feed(event)
        text = sse_text_delta(event)
        if text:
            self._text_len += utf16_len(text)
            return
        kind = event.get("type")
        if isinstance(kind, str) and kind != TOOL_STREAM:
            self._version += 1
        if kind == TOOL_START:
            self._start(event)
        elif kind == TOOL_APPROVAL_REQUEST:
            self._awaiting(event)
        elif kind == TOOL_APPROVAL_RESOLVED:
            step = self._by_call_id.get(str(event.get("call_id") or ""))
            if step is not None and isinstance(event.get("decision"), str):
                step["approval"] = {"decision": event["decision"]}
        elif kind == TOOL_RESULT:
            self._result(event)
        elif kind == TOOL_STREAM:
            self._stream(event)
        elif kind == TURN_NOTICE_EVENT:
            self._notice(event)
        elif kind == TURN_FILES_EVENT:
            self._changed = stored_turn_files(event)
        elif kind == PROGRESS_EVENT_TYPE:
            self._progress(event)
        elif kind == TOOL_ERROR:
            step = self._by_call_id.get(str(event.get("id") or ""))
            if step is not None:
                step["status"] = _STATUS_ERROR
                message = event.get("message")
                step["result"] = _cap(message, MAX_STORED_RESULT_CHARS) if isinstance(
                    message, str) else message
                self._times(step, event)

    @property
    def version(self) -> int:
        """工具邊界的計數：開始、等核准、核准結果、結果、錯誤、小提示、插話送達這類事件都加 1."""
        return self._version

    @property
    def stopped(self) -> bool:
        """看到中斷的小提示（使用者按了停止）."""
        return self._stopped

    @property
    def steps(self) -> list[dict[str, Any]]:
        """目前的步驟（複本）."""
        return [dict(step) for step in self._steps]

    def node_fields(self, *, text_shift: int = 0, text_length: int | None = None) -> dict[str, Any]:
        """要存進助理節點的欄位；沒有步驟回空 dict（節點不多欄位）.

        存下的文字和串流的不一樣時，位置跟著移：``text_shift``＝開頭去掉幾個字（往前移，不會變負數），
        ``text_length``＝存下的文字有多長（超過的收到結尾）。字數都是 UTF-16。
        """
        fields: dict[str, Any] = {}
        if self._steps:
            steps = self.steps
            for step in steps:
                at = step.get("textAt")
                if isinstance(at, int):
                    at = max(0, at - text_shift)
                    step["textAt"] = at if text_length is None else min(at, text_length)
            fields["steps"] = steps
        if self._dropped:
            fields[STEPS_DROPPED_FIELD] = len(self._dropped)
        if self._notices:
            fields[NOTICES_FIELD] = [dict(notice) for notice in self._notices]
        if self._stopped:
            fields["generationStopped"] = True
        if self._changed is not None:
            fields[CHANGED_FILES_FIELD] = dict(self._changed)
        if self._ended_by is not None:
            fields[ENDED_BY_FIELD] = self._ended_by
        return fields

    def did_something(self) -> bool:
        """除了系統在第一個字之前送的小提示，有沒有要存的；只有那些的回覆算什麼都沒說."""
        fields = self.node_fields()
        ours = {NOTICE_RECALLED, NOTICE_ENVIRONMENT_CHANGED}
        said = [one for one in fields.pop(NOTICES_FIELD, ()) if one["kind"] not in ours]
        return bool(said or fields)

    def _progress(self, event: dict[str, Any]) -> None:
        reason = event.get("error_type")
        if (
            event.get("kind") == GENERATION_FAILURE_KIND
            and isinstance(reason, str)
            and reason in SYSTEM_ENDS
        ):
            self._ended_by = reason

    def _notice(self, event: dict[str, Any]) -> None:
        notice = stored_notice(event)
        if notice is None:
            return
        if notice["kind"] == NOTICE_INTERRUPTED:
            self._stopped = True
        add_notice(self._notices, notice)

    def _make_room(self) -> bool:
        """執行過的滿了就丟掉最舊的已完成步驟；全部都在跑或等核准時沒得丟，回 False."""
        if self._executed < MAX_STORED_STEPS:
            return True
        done = (s for s in self._steps if not s.get("blocked") and s["status"] in _FINISHED)
        oldest = next((s for s in done if not _saw_old_photo(s)), None)
        if oldest is None:
            return False
        self._steps.remove(oldest)
        del self._by_call_id[oldest["id"]]
        self._dropped.add(oldest["id"])
        self._executed -= 1
        return True

    def _add(self, step: dict[str, Any]) -> dict[str, Any] | None:
        step["textAt"] = self._text_len
        if step.get("blocked"):
            if self._blocked >= MAX_BLOCKED_STEPS:
                self._dropped.add(step["id"])
                return None
            self._blocked += 1
        else:
            if not self._make_room():
                self._dropped.add(step["id"])
                return None
            self._executed += 1
        self._steps.append(step)
        self._by_call_id[step["id"]] = step
        return step

    @staticmethod
    def _times(step: dict[str, Any], event: dict[str, Any]) -> None:
        """跟著這次的結果：事件沒帶（或帶的不是數字）就不留舊的（同前端）."""
        step.pop("finishedAt", None)
        step.pop("durationMs", None)
        finished = _epoch_ms(event.get("finished_at"))
        if finished is not None:
            step["finishedAt"] = finished
        duration = _duration_ms(event.get("duration_ms"))
        if duration is not None:
            step["durationMs"] = duration

    def _reuse_blocked(self, step: dict[str, Any], event: dict[str, Any], status: str) -> None:
        """同一個編號先被擋下、後來真的開始：那一步讓給後來的.

        例如存下的舊回覆裡，群聊兩位 Gemini 成員都用 ``gcall_1``（ADR-0342 起每次執行換一組編號）。

        位置、工具名稱與參數都換成後來那一個；從被擋下的名額移到執行過的名額。騰不出位置就丟掉
        （記進 ``stepsDropped``），和一般的新步驟一樣。
        """
        call_id = step["id"]
        self._blocked -= 1
        if not self._make_room():
            self._steps.remove(step)
            del self._by_call_id[call_id]
            self._dropped.add(call_id)
            return
        step.clear()
        step.update({
            "id": call_id,
            "tool": _cap(str(event.get("tool") or ""), MAX_STORED_NAME_CHARS),
            "args": _capped_args(event.get("args")),
            "status": status,
            "textAt": self._text_len,
        })
        self._executed += 1

    def _start(self, event: dict[str, Any]) -> None:
        call_id = str(event.get("id") or "")
        step = self._by_call_id.get(call_id)
        if step is not None and step.get("blocked"):
            self._reuse_blocked(step, event, _STATUS_RUNNING)
            return
        if step is None:
            self._add({
                "id": call_id,
                "tool": _cap(str(event.get("tool") or ""), MAX_STORED_NAME_CHARS),
                "args": _capped_args(event.get("args")),
                "status": _STATUS_RUNNING,
            })
            return
        # 核准後的 tool_start：同一步升級成執行中，參數換成完整的（核准卡只有預覽）
        step["status"] = _STATUS_RUNNING
        if event.get("args") is not None:
            step["args"] = _capped_args(event["args"])

    def _awaiting(self, event: dict[str, Any]) -> None:
        call_id = str(event.get("call_id") or "")
        step = self._by_call_id.get(call_id)
        if step is not None and step.get("blocked"):
            self._reuse_blocked(step, event, _STATUS_AWAITING)
            return
        if step is not None:  # 前端會另外新增一步；同一個 id 只留一步（現在的事件順序不會發生）
            step["status"] = _STATUS_AWAITING
            return
        self._add({
            "id": call_id,
            "tool": _cap(str(event.get("tool") or ""), MAX_STORED_NAME_CHARS),
            "args": _capped_args(event.get("args")),
            "status": _STATUS_AWAITING,
        })

    def _result(self, event: dict[str, Any]) -> None:
        call_id = str(event.get("id") or "")
        step = self._by_call_id.get(call_id)
        if step is None:
            step = self._orphan(call_id, event)
        if step is None:
            return
        step["status"] = _STATUS_ERROR if event.get("status") == _STATUS_ERROR else _STATUS_SUCCESS
        result = event.get("result")
        if result is None:
            step.pop("result", None)
        else:
            step["result"] = _capped_value(result, MAX_STORED_RESULT_CHARS)
        # 跟著這次的結果：事件沒帶種類就不留舊的（同前端）
        step.pop("errorClass", None)
        if isinstance(event.get("error_class"), str):
            step["errorClass"] = event["error_class"]
        self._times(step, event)

    def _orphan(self, call_id: str, event: dict[str, Any]) -> dict[str, Any] | None:
        """沒有開始事件的結果建成一步；失敗的是被擋下、沒有執行（chat-readability A2）."""
        if not call_id or call_id in self._dropped:
            return None
        step: dict[str, Any] = {
            "id": call_id,
            "tool": _cap(str(event.get("tool") or ""), MAX_STORED_NAME_CHARS),
            "args": {},
            "status": _STATUS_ERROR,
        }
        if event.get("status") == _STATUS_ERROR:
            step["blocked"] = True
        return self._add(step)

    def _stream(self, event: dict[str, Any]) -> None:
        step = self._by_call_id.get(str(event.get("id") or ""))
        chunk = event.get("chunk")
        if step is None or not isinstance(chunk, str):
            return
        current = step.get("result")
        # 每接一段都截回上限：長輸出不會一直變大（截斷後再接的部分會被截掉）
        step["result"] = _cap((current if isinstance(current, str) else "") + chunk,
                              MAX_STORED_RESULT_CHARS)
