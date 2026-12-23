"""對話紀錄照順序（chat-readability A2 PR A）.

工具步驟記下文字寫到哪裡、什麼時候完成，沒有執行的工具也是一步：

- 文字位置（``textAt``）：步驟建立時這則回覆已送出的文字長度（UTF-16 字元數，和前端字串長度一樣），
  算法和前端 ``sseTextDelta`` 一致；前後端共用黃金案例 ``toolTimeline.golden.json``。
- 存檔時位置跟著實際存的文字走：心跳去掉前後空白要往前移、舊串流拿掉結尾的失敗句要收到結尾。
- 沒有對應步驟的工具結果（被擋下、叫了不存在的工具等）建成一步 ``blocked``，有自己的上限（不占
  執行過的那 30 步），下一輪給 AI 的工具紀錄跳過它們。
- ``tool_result`` 帶工具名稱；轉發給畫面時 ``tool_result`` 與工具例外的 ``error`` 加上完成時間。
- 單一工具的小提示帶工具編號；審查員不准有自己的種類；備用工具編號不會重複。
全部離線：假模型、假工具，不讀 data/。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from src.models.policy import PolicyDecision
from src.services import tool_errors
from src.services import tool_executor as executor_module
from src.services.permission_service import permission_service
from src.utils.progress_events import SYSTEM_ENDS, generation_failure_event
from src.utils.text_position import sse_text_delta, utf16_len
from src.utils.tool_events import (
    TOOL_ERROR,
    TOOL_RESULT,
    ToolCallEvent,
    mcp_interaction_request_event,
    mcp_interaction_resolved_event,
    stamp_finished_at,
    tool_approval_request_event,
    tool_approval_resolved_event,
    tool_error_event,
    tool_start_event,
    tool_stream_event,
)
from src.utils.tool_records import RECORD_BRIEF, RECORD_DETAILED, render_tool_record
from src.utils.tool_step_collector import (
    MAX_BLOCKED_STEPS,
    MAX_STORED_STEPS,
    STEPS_DROPPED_FIELD,
    ToolStepCollector,
)
from src.utils.turn_notices import (
    NOTICE_REVIEW_DENIED,
    PER_TOOL_NOTICE_KINDS,
    TURN_NOTICE_EVENT,
    turn_notice_event,
)

import tests.proxy.characterization.test_golden_claude as golden_claude
from tests.proxy.characterization.harness import CLOCK_START, TOOL_S, UPSTREAM_S
from tests.support.hook_wiring import Recorder, executor_with, install_hooks, run_tool
from tests.unit.test_tool_info_and_other_paths import _pump as _legacy_pump
from tests.unit.test_tool_step_collector import _pulse, _pump  # noqa: F401
from tests.unit.test_tool_step_collector import ui as ui
from tests.unit.test_turn_notices import _frontend_list

_CHAT = Path(__file__).resolve().parents[2] / "ToukaChat" / "src" / "lib" / "chat"
_GOLDEN = json.loads((_CHAT / "__tests__" / "toolTimeline.golden.json").read_text(encoding="utf-8"))
_PROJECTION: list[str] = _GOLDEN["projection"]
_READ = {"scope": "personal", "path": "a.txt"}


def _sse(*events: dict[str, Any]) -> str:
    return "".join(f"data: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events)


def _text(text: str) -> str:
    return _sse({"choices": [{"delta": {"content": text}}]})


def _project(step: dict[str, Any]) -> dict[str, Any]:
    return {key: step[key] for key in _PROJECTION if key in step}


def _start(call_id: str, tool: str = "read") -> dict[str, Any]:
    return tool_start_event(call_id=call_id, tool=tool, args={})


def _done(call_id: str, tool: str = "read") -> dict[str, Any]:
    return ToolCallEvent(call_id, tool, {}, "ok", result_text="ok").to_result_sse()


def _blocked(call_id: str, tool: str = "no_such_tool") -> dict[str, Any]:
    text = tool_errors.build_tool_error(tool_errors.PERMISSION_DENIED, "no")
    return ToolCallEvent(call_id, tool, {}, "error",
                         error_class=tool_errors.PERMISSION_DENIED,
                         result_text=text).to_result_sse()


def _collect(*events: dict[str, Any]) -> ToolStepCollector:
    collector = ToolStepCollector()
    collector.feed_sse(_sse(*events))
    return collector


# ── 前後端共用的黃金案例 ─────────────────────────────────────────────────────


@pytest.mark.parametrize("case", _GOLDEN["cases"], ids=[c["name"] for c in _GOLDEN["cases"]])
def test_the_collector_matches_the_shared_golden_cases(case: dict[str, Any]) -> None:
    collector = ToolStepCollector()
    for payload in case["payloads"]:
        collector.feed_sse(_sse(payload))
    expected = [
        {key: value for key, value in step.items() if key != "only"}
        for step in case["steps"] if step.get("only") != "frontend"
    ]
    assert [_project(step) for step in collector.steps] == expected


# ── 文字長度的算法 ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(("payload", "text"), [
    ({"choices": [{"delta": {"content": "ab"}}]}, "ab"),
    ({"choices": [{"delta": {"reasoning_content": "想", "content": "ab"}}]}, ""),
    ({"choices": [{"delta": {"reasoning_content": "", "content": "ab"}}]}, "ab"),
    # 思考欄位不是字串（上游格式不對）：兩端都當沒有思考、照算文字（Python 與 JS 的真假值不同）
    ({"choices": [{"delta": {"reasoning_content": [], "content": "ab"}}]}, "ab"),
    ({"choices": [{"delta": {"reasoning_content": {}, "content": "ab"}}]}, "ab"),
    ({"choices": [{"delta": {"reasoning_content": ["x"], "content": "ab"}}]}, "ab"),
    ({"type": "content_block_delta", "delta": {"text": "t"}}, "t"),
    ({"type": "content_block_delta", "delta": {"text": ""}}, ""),
    ({"choices": []}, ""),
    ({"choices": [None]}, ""),
    ({"choices": [{"delta": None}]}, ""),
    ({"choices": "x"}, ""),
    ({"choices": [{"delta": {"content": None}}]}, ""),
    ([1, 2], ""),
    ("text", ""),
    (None, ""),
])
def test_text_is_counted_the_way_the_browser_counts_it(payload: Any, text: str) -> None:
    assert sse_text_delta(payload) == text


def test_lengths_are_utf16_units_like_javascript_strings() -> None:
    assert [utf16_len(s) for s in ("", "ab", "看", "🙂", "看🙂a")] == [0, 2, 1, 2, 4]
    # 落單的 surrogate（JSON 裡的 "\\ud83d"）：JS 算 1，這裡也算 1，不丟例外
    assert utf16_len(json.loads('"a\\ud83d"')) == 2


def test_a_reused_id_moves_to_the_executed_cap_and_respects_it() -> None:
    """讓出那一步就算執行過的：執行過的已經滿 30 步時丟掉最舊的，被擋下的名額空出來."""
    executed = [
        event for i in range(MAX_STORED_STEPS) for event in (_start(f"c{i}"), _done(f"c{i}"))
    ]
    collector = _collect(*executed, _blocked("x"), _start("x", "read"), _done("x", "read"),
                         *[_blocked(f"b{i}") for i in range(MAX_BLOCKED_STEPS)])
    steps = collector.steps
    executed_ids = [s["id"] for s in steps if not s.get("blocked")]
    blocked_ids = [s["id"] for s in steps if s.get("blocked")]
    assert executed_ids == [f"c{i}" for i in range(1, MAX_STORED_STEPS)] + ["x"]
    assert blocked_ids == [f"b{i}" for i in range(MAX_BLOCKED_STEPS)]
    assert collector.node_fields()[STEPS_DROPPED_FIELD] == 1
    # 名額有空出來：被擋下的再來一個就超過，算進丟掉的
    collector.feed_sse(_sse(_blocked("b_extra")))
    assert collector.node_fields()[STEPS_DROPPED_FIELD] == 2


def test_a_reused_id_dropped_at_the_cap_ignores_its_later_failure() -> None:
    """讓出時丟掉的那一步，後來又來失敗結果（例如核准被拒），不會變回一列「沒有執行」."""
    running = [_start(f"c{i}") for i in range(MAX_STORED_STEPS)]  # 都還在跑：沒得丟
    collector = _collect(*running, _blocked("x"), _start("x", "read"), _blocked("x"))
    assert all(s["id"] != "x" for s in collector.steps)
    assert collector.node_fields()[STEPS_DROPPED_FIELD] == 1


def test_a_reused_id_frees_its_blocked_place() -> None:
    collector = _collect(_blocked("x"), _start("x", "read"),
                         *[_blocked(f"b{i}") for i in range(MAX_BLOCKED_STEPS)])
    assert sum(1 for s in collector.steps if s.get("blocked")) == MAX_BLOCKED_STEPS
    assert STEPS_DROPPED_FIELD not in collector.node_fields()


def test_a_reused_id_after_a_blocked_result_is_recorded_for_the_next_turn() -> None:
    """群聊兩位 Gemini 成員都用 gcall_1：先被擋的那一步讓給後來真的執行的，工具紀錄照樣有它."""
    collector = _collect(_blocked("gcall_1", "mcp_x__search"), _start("gcall_1", "read"),
                         _done("gcall_1", "read"))
    steps = collector.steps
    assert [(s["tool"], s.get("blocked")) for s in steps] == [("read", None)]
    assert "read" in render_tool_record(steps, RECORD_DETAILED)


def test_events_that_touka_sends_never_carry_text() -> None:
    """前端先把白名單裡的事件交給 onEvent；後端不抄那份名單，靠這些事件本來就不帶文字."""
    events = [
        tool_start_event(call_id="c", tool="t", args={"content": "x"}),
        tool_stream_event(call_id="c", chunk="x"),
        tool_error_event(call_id="c", message="x"),
        _done("c"),
        tool_approval_request_event(exec_id="e", call_id="c", tool="t", args_preview={},
                                    agent_id="A", risk="high", timeout_s=1),
        tool_approval_resolved_event(exec_id="e", call_id="c", tool="t", decision="approved"),
        mcp_interaction_request_event(interaction_id="i", call_id="c", tool="t", message="x",
                                      schema={}, timeout_s=1),
        mcp_interaction_resolved_event(interaction_id="i", call_id="c", tool="t",
                                       decision="accepted"),
        turn_notice_event(NOTICE_REVIEW_DENIED, "x", tool="t", call_id="c"),
    ]
    assert [sse_text_delta(event) for event in events] == [""] * len(events)


# ── 被擋下的步驟：自己的上限、不進工具紀錄 ─────────────────────────────────


def test_blocked_steps_have_their_own_cap_and_never_push_out_executed_ones() -> None:
    blocked = [_blocked(f"b{i}") for i in range(30)]
    collector = _collect(*blocked, _start("c1"), _done("c1"))
    steps = collector.steps
    assert [s["id"] for s in steps] == [f"b{i}" for i in range(MAX_BLOCKED_STEPS)] + ["c1"]
    assert all(s["blocked"] is True for s in steps[:-1]) and "blocked" not in steps[-1]
    assert collector.node_fields()[STEPS_DROPPED_FIELD] == 30 - MAX_BLOCKED_STEPS
    # 下一輪給 AI 的工具紀錄只有真的執行過的那一個
    record = render_tool_record(steps, RECORD_DETAILED)
    assert "read" in record and "no_such_tool" not in record
    assert "no_such_tool" not in render_tool_record(steps, RECORD_BRIEF)


def test_thirty_executed_steps_still_leave_room_for_blocked_ones() -> None:
    executed = [
        event for i in range(MAX_STORED_STEPS) for event in (_start(f"c{i}"), _done(f"c{i}"))
    ]
    collector = _collect(*executed, _blocked("b1"), _start("extra"), _done("extra"))
    ids = [s["id"] for s in collector.steps]
    assert ids == [f"c{i}" for i in range(1, MAX_STORED_STEPS)] + ["b1", "extra"]
    assert collector.node_fields()[STEPS_DROPPED_FIELD] == 1


def test_the_oldest_finished_step_makes_room_not_a_running_or_waiting_one() -> None:
    """停下時正在跑、在等核准的一定留著；丟掉的那一步後來又有結果也不會變回來（ADR-0372）."""
    waiting = tool_approval_request_event(exec_id="e", call_id="wait", tool="t", args_preview={},
                                          agent_id="A", risk="high", timeout_s=1)
    executed = [
        event for i in range(MAX_STORED_STEPS) for event in (_start(f"c{i}"), _done(f"c{i}"))
    ]
    collector = _collect(_start("slow"), waiting, *executed, _done("c0"))
    ids = [s["id"] for s in collector.steps]
    assert ids == ["slow", "wait"] + [f"c{i}" for i in range(2, MAX_STORED_STEPS)]
    assert collector.node_fields()[STEPS_DROPPED_FIELD] == 2


@pytest.mark.parametrize("reason", sorted(SYSTEM_ENDS))
def test_the_reason_the_system_ended_the_turn_is_kept(reason: str) -> None:
    assert _collect(generation_failure_event(reason)).node_fields() == {"endedBy": reason}


@pytest.mark.parametrize("error_type", ["overloaded", "unknown", "", None, ["turn_time_limit"]])
def test_other_failures_are_not_a_system_end(error_type: Any) -> None:
    event = {"type": "touka_progress", "kind": "generation_failure", "error_type": error_type}
    other = {"type": "touka_progress", "kind": "token_usage", "error_type": "turn_time_limit"}
    assert _collect(event, other).node_fields() == {}


def test_a_result_for_a_dropped_step_does_not_come_back_as_blocked() -> None:
    """失敗的結果最容易被誤建：被擋下的步驟另有名額，所以這裡用失敗的結果."""
    starts = [_start(f"c{i}") for i in range(MAX_STORED_STEPS + 1)]
    collector = _collect(*starts, _blocked(f"c{MAX_STORED_STEPS}"))
    assert len(collector.steps) == MAX_STORED_STEPS
    assert all("blocked" not in s for s in collector.steps)
    assert collector.node_fields()[STEPS_DROPPED_FIELD] == 1


def test_a_successful_result_without_a_start_is_a_step_but_not_marked_not_run() -> None:
    """開始事件丟了（例如參數有 NaN、JSON 解析失敗）但結果是成功：照樣列出，不說沒有執行."""
    collector = _collect(_done("c1"))
    assert [_project(s) for s in collector.steps] == [
        {"id": "c1", "tool": "read", "status": "success", "textAt": 0}]


# ── 存檔時位置跟著實際存的文字 ───────────────────────────────────────────────


def test_saved_positions_follow_the_text_that_is_kept() -> None:
    collector = ToolStepCollector()
    collector.feed_sse(_text("  \n先看") + _sse(_start("c1"), _done("c1")))
    collector.feed_sse(_text("然後收尾。") + _sse(_start("c2")))
    assert [s["textAt"] for s in collector.steps] == [5, 10]
    shifted = collector.node_fields(text_shift=3, text_length=6)
    assert [s["textAt"] for s in shifted["steps"]] == [2, 6]
    # 往前移不會變成負數；沒給長度就不收
    assert [s["textAt"] for s in collector.node_fields(text_shift=8)["steps"]] == [0, 2]
    # 收集器自己的步驟不跟著改
    assert [s["textAt"] for s in collector.steps] == [5, 10]


async def test_a_pulse_shifts_positions_by_the_stripped_leading_space(monkeypatch) -> None:
    _turns, [node] = await _pulse(
        monkeypatch, _text("  \n先看"), _sse(_start("c1"), _done("c1")), _text("完成。  ")
    )
    assert node["content"] == "先看完成。"
    assert [s["textAt"] for s in node["steps"]] == [2]


async def test_a_pulse_keeps_a_position_inside_the_stripped_tail_at_the_end(monkeypatch) -> None:
    _turns, [node] = await _pulse(monkeypatch, _text("好了  \n"), _sse(_start("c1"), _done("c1")))
    assert node["content"] == "好了"
    assert [s["textAt"] for s in node["steps"]] == [2]


async def test_the_text_save_stores_positions_as_streamed(ui) -> None:  # noqa: F811
    _persistence, node = await _pump(
        ui, _text("先看"), _sse(_start("c1"), _done("c1")), _text("好")
    )
    assert node["content"] == "先看好"
    assert [s["textAt"] for s in node["steps"]] == [2]


async def test_the_legacy_stream_save_clamps_positions_past_the_removed_failure(
    monkeypatch,
) -> None:
    failure = "OpenAI API Error (500)"
    ctx = {"model_failed": True, "model_failure_text": failure}
    persist = await _legacy_pump(
        monkeypatch, [_text("說到一半"), _text(failure), _sse(_start("c1"), _done("c1"))], ctx
    )
    args, kwargs = persist.await_args
    assert args[1] == "說到一半"
    assert [s["textAt"] for s in kwargs["node_fields"]["steps"]] == [4]


# ── 事件欄位 ─────────────────────────────────────────────────────────────────


def test_a_tool_result_names_its_tool() -> None:
    assert _done("c1", "read")["tool"] == "read"
    assert _blocked("c2", "vault_tools")["tool"] == "vault_tools"


def test_only_tool_results_and_tool_errors_get_a_finish_time() -> None:
    result = _done("c1")
    stamped = stamp_finished_at(result, 1700000001234)
    assert stamped == {**result, "finished_at": 1700000001234}
    assert "finished_at" not in result  # 不改原本的
    error = tool_error_event(call_id="c1", message="boom")
    assert stamp_finished_at(error, 5)["finished_at"] == 5
    for other in (_start("c1"), turn_notice_event(NOTICE_REVIEW_DENIED, "x"), {"choices": []}):
        assert stamp_finished_at(other, 5) is other


async def test_the_stream_stamps_results_and_errors_when_they_are_forwarded(monkeypatch) -> None:
    def _executor(clock: dict[str, float]):
        async def _execute(
            name: str, args: dict, _rid: str, _ctx: Any, queue: Any, **kwargs: Any
        ) -> str:
            clock["now"] += TOOL_S
            call_id = kwargs["call_id"]
            if name == "boom":
                await queue.put(tool_error_event(call_id=call_id, message="x"))
            else:
                await queue.put(
                    ToolCallEvent(call_id, name, args, "ok", result_text="ok").to_result_sse()
                )
            await queue.put(None)
            return "ok"
        return _execute

    monkeypatch.setattr(golden_claude, "make_mock_executor", _executor)
    chunks = await golden_claude._drive(
        monkeypatch, "timeline_stamp",
        [golden_claude._tool_resp(("read", {}), ("boom", {})), golden_claude._text_resp("好")],
    )
    events = [json.loads(c[len("data: "):]) for c in chunks if c.startswith("data: {")]
    stamped = {e["id"]: e for e in events if e.get("type") in (TOOL_RESULT, TOOL_ERROR)}
    # 假時鐘：模型 7 秒、兩個工具各 5 秒；轉發時是兩個工具都跑完的時間
    at = int((CLOCK_START + UPSTREAM_S + 2 * TOOL_S) * 1000)
    assert {call_id: e["finished_at"] for call_id, e in stamped.items()} == {"c1": at, "c2": at}
    assert stamped["c1"]["tool"] == "read"


# ── 執行器：小提示帶工具編號、審查員不准、備用編號 ─────────────────────────────


@pytest.fixture
def hooks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    return install_hooks(tmp_path, monkeypatch)


def _notices(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in events if e.get("type") == TURN_NOTICE_EVENT]


def _result_ids(events: list[dict[str, Any]]) -> list[str]:
    return [e["id"] for e in events if e.get("type") == TOOL_RESULT]


async def test_a_finished_tool_notice_carries_the_call_id(monkeypatch, hooks) -> None:
    hooks.configure({})
    _result, events = await run_tool(executor_with(monkeypatch, {"read": Recorder()}), "read",
                                     dict(_READ))
    [notice] = _notices(events)
    assert notice["params"]["call_id"] == _result_ids(events)[0]


async def test_a_policy_block_notice_carries_the_call_id_and_names_the_tool(
    monkeypatch, hooks
) -> None:
    hooks.configure({})
    executor = executor_with(monkeypatch, {"read": Recorder()})
    monkeypatch.setattr(permission_service, "evaluate_policy",
                        lambda _ctx: PolicyDecision(effect="DENY", reason="test"))
    _result, events = await run_tool(executor, "read", dict(_READ))
    [notice] = _notices(events)
    [result] = [e for e in events if e.get("type") == TOOL_RESULT]
    assert notice["params"]["call_id"] == result["id"]
    assert result["tool"] == "read"


def test_every_per_tool_notice_kind_is_listed_and_identical_to_the_frontend() -> None:
    assert set(PER_TOOL_NOTICE_KINDS) == {
        "tool_finished", "tool_failed", "tool_exception", "tool_blocked", "hook_denied",
        "approval_blocked", "review_denied",
    }
    assert re.findall(r"'([^']*)'", _frontend_list("PER_TOOL_NOTICE_KINDS")) == list(
        PER_TOOL_NOTICE_KINDS)


def test_fallback_call_ids_never_repeat_within_the_same_millisecond(monkeypatch) -> None:
    monkeypatch.setattr(executor_module, "get_current_epoch", lambda: 1700000000.0)
    ids = {executor_module._fallback_call_id() for _ in range(50)}
    assert len(ids) == 50
    assert all(i.startswith("call_1700000000000") for i in ids)
