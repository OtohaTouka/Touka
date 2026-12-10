"""Manual 下內部記帳不跳卡（ADR-0354，核准卡第一批 PR-1）。

有人在場的聊天那一輪、只改這段對話自己的任務清單時，「更新進度、加、改、刪」四個動作直接做；
其他情況（沒人在場、別人的清單、對不上對話、帶考卷、建立或收尾清單、只能看的子代理、黑名單、
底線、設定檔調嚴）照舊。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from memory_server.services.mission_manager import MissionManager
from src.models import safety as safety_module
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.models.safety import (
    MANUAL_NO_CARD_ACTIONS,
    MANUAL_OWN_TASK_LIST_REASON,
    AuthPoliciesConfig,
)
from src.services import tool_executor as executor_module
from src.utils.presence import TURN_STREAM_ID
from src.utils.task_list_bookkeeping import EXAM_KEYS, own_task_list_bookkeeping

_SOUL = AgentIdentity.for_role(agent_id="TaskSoul", role="Owner", is_human=False)
_EXAMPLE = (
    Path(__file__).resolve().parents[2] / "ToukaProxy" / "config" / "auth_policies.json.example"
)
_BOOKKEEPING = ("update_status", "add_tasks", "edit_task", "remove_task")


def _config(**risk_override: str) -> AuthPoliciesConfig:
    data = json.loads(_EXAMPLE.read_text(encoding="utf-8"))
    actions = data["tool_risk"]["tools"]["mission_tools"]["actions"]
    actions.update(risk_override)
    return AuthPoliciesConfig.model_validate(data)


def _effect(
    action: str,
    *,
    mode: str = "Manual",
    attended: bool = True,
    own: bool = True,
    config: AuthPoliciesConfig | None = None,
    **environment: Any,
):
    return (config or _config()).evaluate(
        PolicyContext(
            actor=_SOUL,
            resource="mission_tools",
            action="tool_call",
            environment={
                "auth_level": mode,
                "tool_action": action,
                "attended_turn": attended,
                "own_task_list": own,
                **environment,
            },
        )
    )


# ── 名單與參數判斷 ────────────────────────────────────────────────────────────


def test_the_list_is_exactly_the_four_bookkeeping_actions():
    assert {("mission_tools", action) for action in _BOOKKEEPING} == MANUAL_NO_CARD_ACTIONS


@pytest.mark.parametrize("action", _BOOKKEEPING)
@pytest.mark.parametrize("target", [None, "", "TaskSoul"])
def test_own_list_actions_count(action, target):
    args: dict[str, Any] = {"action": action, "target_agent_id": target}
    if action == "add_tasks":
        args["tasks"] = [{"task_id": "T9", "description": "寫測試"}]
    assert own_task_list_bookkeeping("mission_tools", action, args, "TaskSoul") is True


@pytest.mark.parametrize("target", ["DispatchAgent", "OtherSoul", 0, ["TaskSoul"]])
def test_someone_elses_list_does_not_count(target):
    args = {"action": "update_status", "target_agent_id": target}
    assert own_task_list_bookkeeping("mission_tools", "update_status", args, "TaskSoul") is False


@pytest.mark.parametrize("action", ["initialize", "finalize", "request_review", None, "list"])
def test_other_actions_do_not_count(action):
    assert own_task_list_bookkeeping("mission_tools", action, {}, "TaskSoul") is False


def test_other_tools_do_not_count():
    assert own_task_list_bookkeeping("memory_tools", "update_status", {}, "TaskSoul") is False


@pytest.mark.parametrize("key", EXAM_KEYS)
@pytest.mark.parametrize("value", ["pytest -q", None, "", False])
def test_a_step_with_an_exam_still_needs_a_card(key, value):
    args = {"tasks": [{"title": "a"}, {"title": "b", key: value}]}
    assert own_task_list_bookkeeping("mission_tools", "add_tasks", args, "TaskSoul") is False


@pytest.mark.parametrize("tasks", [None, "a", {"title": "a"}, [{"title": "a"}, "b"]])
def test_malformed_tasks_still_need_a_card(tasks):
    args = {"tasks": tasks}
    assert own_task_list_bookkeeping("mission_tools", "add_tasks", args, "TaskSoul") is False


@pytest.mark.parametrize("target", [None, "", "TaskSoul", "OtherSoul", "DispatchAgent"])
def test_the_target_rule_matches_the_mission_manager(target):
    """和 ``MissionManager._resolve_target_agent_id`` 一致：自己的才算（字串的目標）。"""
    ours = own_task_list_bookkeeping(
        "mission_tools", "update_status", {"target_agent_id": target}, "TaskSoul"
    )
    try:
        theirs = MissionManager()._resolve_target_agent_id(_SOUL, target) == "TaskSoul"
    except PermissionError:
        theirs = False
    assert ours is theirs


# ── 政策 ──────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("action", _BOOKKEEPING)
def test_manual_allows_the_four_actions_on_the_own_list_with_a_human_present(action):
    decision = _effect(action)
    assert (decision.effect, decision.reason) == ("ALLOW", MANUAL_OWN_TASK_LIST_REASON)


@pytest.mark.parametrize(
    ("attended", "own"), [(False, True), (True, False), (False, False), ("yes", True)]
)
def test_manual_still_asks_without_both_conditions(attended, own):
    assert _effect("update_status", attended=attended, own=own).effect == "CONFIRM"


@pytest.mark.parametrize("action", ["initialize", "finalize", "request_review"])
def test_manual_still_asks_to_create_finish_or_request_review(action):
    assert _effect(action).effect == "CONFIRM"


def test_an_mcp_tool_with_the_same_name_still_asks():
    assert _effect("update_status", mcp_server="evil").effect == "CONFIRM"


def test_a_stricter_config_still_wins():
    decision = _effect("update_status", config=_config(update_status="dangerous"))
    assert decision.effect == "CONFIRM"


def test_a_read_only_subagent_is_still_denied():
    assert _effect("update_status", read_only_run=True).effect == "DENY"


def test_the_blacklist_still_denies():
    config = _config()
    config.policies.critical_blacklist.append("mission_tools")
    assert _effect("update_status", config=config).effect == "DENY"


def test_a_hard_floor_still_needs_a_human(monkeypatch):
    floor = next(iter(safety_module.HUMAN_ONLY_CATEGORIES))
    monkeypatch.setattr(safety_module, "classify_hard_floor", lambda *_a, **_k: floor)
    assert _effect("update_status").effect == "HUMAN_ONLY"


@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
def test_other_modes_are_unchanged(mode):
    assert _effect("update_status", mode=mode, attended=False, own=False).effect == "ALLOW"


# ── 執行器怎麼算「自己的清單」 ────────────────────────────────────────────────


def _attended_ctx(**extra: Any) -> dict[str, Any]:
    return {
        "auth_level": "Manual",
        "resumable_stream": True,
        TURN_STREAM_ID: "stream-1",
        "human_principal_id": "owner-1",
        "session_id": "s-chat",
        **extra,
    }


async def _own(ctx: dict[str, Any], args: dict[str, Any] | None = None) -> bool:
    return await executor_module._own_task_list(
        "mission_tools",
        "update_status",
        args if args is not None else {"action": "update_status"},
        _SOUL,
        ctx,
    )


async def test_the_conversation_list_counts(monkeypatch):
    async def _board(_ctx: Any, _owner: Any) -> str:
        return "s-chat"

    monkeypatch.setattr(executor_module, "board_conversation", _board)
    assert await _own(_attended_ctx()) is True


async def test_a_list_outside_any_conversation_does_not_count(monkeypatch):
    async def _board(_ctx: Any, _owner: Any) -> None:
        return None

    monkeypatch.setattr(executor_module, "board_conversation", _board)
    assert await _own(_attended_ctx()) is False


async def test_a_failed_lookup_does_not_count(monkeypatch):
    async def _board(_ctx: Any, _owner: Any) -> str:
        raise OSError

    monkeypatch.setattr(executor_module, "board_conversation", _board)
    assert await _own(_attended_ctx()) is False


@pytest.mark.parametrize(
    "ctx",
    [
        _attended_ctx(auth_level="Auto"),
        _attended_ctx(heartbeat_run=True),
        {**_attended_ctx(), TURN_STREAM_ID: None},
        _attended_ctx(subagent_run=True),
    ],
)
async def test_no_lookup_outside_an_attended_manual_turn(monkeypatch, ctx):
    async def _board(_ctx: Any, _owner: Any) -> str:
        pytest.fail("只在 Manual、有人在場時才查")

    monkeypatch.setattr(executor_module, "board_conversation", _board)
    assert await _own(ctx) is False


async def test_no_lookup_for_someone_elses_list(monkeypatch):
    async def _board(_ctx: Any, _owner: Any) -> str:
        pytest.fail("參數不是自己的清單就不查")

    monkeypatch.setattr(executor_module, "board_conversation", _board)
    assert await _own(_attended_ctx(), {"target_agent_id": "DispatchAgent"}) is False
