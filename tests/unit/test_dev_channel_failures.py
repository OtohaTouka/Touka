"""開發者通道的最近工具失敗（ADR-0335）：只記失敗、以對話分開、子代理記在父對話、排除無痕群聊 SNS.

在每一輪收齊工具結果時記（``run_react_loop``），所以提早 return 的驗證錯誤、政策拒絕、執行器例外的
結果都在內；判斷成功與否和執行器同一個函式。
"""

from __future__ import annotations

import inspect
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from src.handlers import react_core
from src.models.dev_channel import FAILURES_PER_CONVERSATION, MAX_TRACKED_CONVERSATIONS
from src.models.identity import AgentIdentity
from src.services import dev_channel_failures as failures
from src.services.tool_errors import PERMISSION_DENIED, VALIDATION_ERROR, build_tool_error
from src.utils.mcp_request_identity import GROUP_MEMBER_FLAG
from src.utils.presence import PARENT_IDENTITY, PARENT_SESSION_ID
from src.utils.tool_outcome import result_counts_as_success

SOUL = AgentIdentity.for_role("Hana", "Owner")
FAIL = build_tool_error(VALIDATION_ERROR, "Missing 'path'.")


@pytest.fixture(autouse=True)
def _fresh_recorder():
    failures._recent.clear()
    failures._logged_errors.clear()
    yield
    failures._recent.clear()
    failures._logged_errors.clear()


def _ctx(**overrides: Any) -> dict[str, Any]:
    ctx: dict[str, Any] = {"identity": SOUL, "agent_id": "Hana", "session_id": "s1"}
    ctx.update(overrides)
    return ctx


def _call(call_id: str, name: str = "write", args: dict | None = None) -> Any:
    return SimpleNamespace(id=call_id, name=name, args=args or {"path": "a.txt"})


def _record(ctx: dict[str, Any], *outcomes: tuple[str, str]) -> None:
    calls = [_call(f"c{i}", name) for i, (name, _text) in enumerate(outcomes)]
    results = [(f"c{i}", name, text) for i, (name, text) in enumerate(outcomes)]
    failures.record_tool_outcomes(ctx, calls, results)


def test_only_failures_are_recorded() -> None:
    _record(_ctx(), ("read", "file content"), ("write", FAIL))
    notes = failures.recent_for(_ctx())
    assert [(n.tool, n.error_class) for n in notes] == [("write", VALIDATION_ERROR)]
    assert "a.txt" in notes[0].args


def test_policy_denials_and_unstructured_failures_count() -> None:
    denied = build_tool_error(PERMISSION_DENIED, "Denied by policy.")
    _record(_ctx(), ("bash", denied), ("execute_command", "Error: boom"))
    assert [n.error_class for n in failures.recent_for(_ctx())] == [PERMISSION_DENIED, "failed"]


def test_success_rule_is_shared_with_the_executor() -> None:
    assert result_counts_as_success("read", "hello") is True
    assert result_counts_as_success("write", FAIL) is False
    assert result_counts_as_success("execute_command", "Error: x") is False


def test_dev_channel_itself_is_not_recorded() -> None:
    _record(_ctx(), ("dev_channel", FAIL))
    assert failures.recent_for(_ctx()) == []


def test_conversations_are_kept_apart() -> None:
    _record(_ctx(), ("write", FAIL))
    assert failures.recent_for(_ctx(session_id="s2")) == []
    other = AgentIdentity.for_role("Mei", "Owner")
    assert failures.recent_for(_ctx(identity=other, agent_id="Mei")) == []


def test_subagent_failures_go_to_the_parent_conversation() -> None:
    sub = _ctx(
        identity=AgentIdentity.for_role("Subagent", "Subagent"),
        agent_id="Subagent",
        session_id=None,
        subagent_run=True,
        **{PARENT_IDENTITY: SOUL, PARENT_SESSION_ID: "s1"},
    )
    _record(sub, ("grep", FAIL))
    assert [n.tool for n in failures.recent_for(_ctx())] == ["grep"]
    assert [n.tool for n in failures.recent_for(sub)] == ["grep"]


@pytest.mark.parametrize(
    "overrides",
    [{"incognito": True}, {GROUP_MEMBER_FLAG: True}, {"sns_source": True}, {"session_id": None}],
)
def test_excluded_conversations(overrides: dict[str, Any]) -> None:
    ctx = _ctx(**overrides)
    _record(ctx, ("write", FAIL))
    assert failures.recent_for(ctx) == []
    assert failures.recent_for(_ctx()) == []


def test_keeps_only_the_latest_per_conversation() -> None:
    for i in range(FAILURES_PER_CONVERSATION + 3):
        _record(_ctx(), (f"tool{i}", FAIL))
    tools = [n.tool for n in failures.recent_for(_ctx())]
    assert tools == [f"tool{i}" for i in range(3, FAILURES_PER_CONVERSATION + 3)]


def test_tracks_a_bounded_number_of_conversations() -> None:
    for i in range(MAX_TRACKED_CONVERSATIONS + 1):
        _record(_ctx(session_id=f"s{i}"), ("write", FAIL))
    assert failures.recent_for(_ctx(session_id="s0")) == []
    assert len(failures.recent_for(_ctx(session_id=f"s{MAX_TRACKED_CONVERSATIONS}"))) == 1


def test_snippets_are_redacted_and_short() -> None:
    failures.record_tool_outcomes(
        _ctx(),
        [_call("c0", "bash", {"command": "export OPENAI_KEY=plainvalue42 && " + "x" * 300})],
        [("c0", "bash", build_tool_error(VALIDATION_ERROR, "bad " + "y" * 300))],
    )
    note = failures.recent_for(_ctx())[0]
    assert "plainvalue42" not in note.args
    assert len(note.args) <= 80
    assert len(note.result) <= 80


@pytest.mark.parametrize(
    "args",
    [
        {"command": "AWS_ACCESS_KEY=abc123 ./deploy.sh"},
        {"path": "a.txt", "content": "x\nDEPLOY_CREDENTIAL=abc123\n"},
        {"headers": {"X-Api-Key": "abc123"}},
        {"headers": {"Authorization": ["abc123"]}},  # 不是字串的值只有鍵名那一步遮得到
    ],
)
def test_secret_shaped_arguments_are_masked(args: dict[str, Any]) -> None:
    """參數的每個字串值各自遮（值的開頭算行首），紀錄要遮的鍵名整個值換掉。"""
    failures.record_tool_outcomes(
        _ctx(), [_call("c0", "bash", args)], [("c0", "bash", "Error: failed")]
    )
    assert "abc123" not in failures.recent_for(_ctx())[0].args


def test_unknown_error_classes_are_not_stored_verbatim() -> None:
    """結果開頭是 {"error_class" 的任何文字都會被當成結構化錯誤：只收已知的種類。"""
    hostile = json.dumps({"error_class": "password=hunter2 sk-" + "A" * 30 + " " + "X" * 30000})
    failures.record_tool_outcomes(_ctx(), [_call("c0", "fetch")], [("c0", "fetch", hostile)])
    note = failures.recent_for(_ctx())[0]
    assert note.error_class == "failed"
    assert "hunter2" not in note.result


def test_errors_inside_the_recorder_never_escape(caplog: pytest.LogCaptureFixture) -> None:
    with patch.object(failures, "_record", side_effect=RuntimeError("boom")):
        failures.record_tool_outcomes(_ctx(), [_call("c0")], [("c0", "write", FAIL)])
        failures.record_tool_outcomes(_ctx(), [_call("c0")], [("c0", "write", FAIL)])
    assert sum("tool failure" in r.getMessage() for r in caplog.records) == 1


def test_react_loop_records_every_turn_of_results() -> None:
    source = inspect.getsource(react_core.run_react_loop)
    assert "record_tool_outcomes(context, turn.tool_calls, results)" in source
    record_at = source.index("record_tool_outcomes(context, turn.tool_calls, results)")
    assert source.index("results = await _collect_results(") < record_at
    assert record_at < source.index("await adapter.append_tool_results(state, results)")
