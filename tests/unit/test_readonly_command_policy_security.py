"""只看不改的指令免審、YOLO 串接照跑（ADR-0371，C1、C5）：政策層、這一輪的判斷、終端分類.

6 個條件缺一個就回到原本的效果；呼叫端帶不進模式、層級或子代理的鍵；看板互審的驗證指令不變。
全部沙盒：政策用 tracked 的 ``.json.example``，審查員是假的，不打任何模型。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.models.safety import AuthPoliciesConfig, attended_executor_relaxation
from src.services.auto_reviewer import ReviewOutcome
from src.services.isolation.status import LevelDecision
from src.services.permission_service import permission_service
from src.services.review import evidence
from src.services.review.evidence import AWAITING_HUMAN_APPROVAL, policy_command_gate
from src.utils.presence import (
    PARENT_PRESENCE,
    RELAXABLE_TURN,
    TURN_PRESENCE,
    TURN_STREAM_ID,
    TurnPresence,
    relaxable_turn,
)
from src.utils.readonly_command import READONLY_COMMAND_REASON, READONLY_COMMANDS
from src.utils.time_utils import get_current_epoch, get_monotonic_ms

_EXAMPLE = (
    Path(__file__).resolve().parents[2] / "ToukaProxy" / "config" / "auth_policies.json.example"
)
_ACTOR = AgentIdentity.for_role(agent_id="ReadonlyPolicyProbe", role="Owner", is_human=False)
_ON = {RELAXABLE_TURN: True, READONLY_COMMANDS: True}


def _policy() -> AuthPoliciesConfig:
    return AuthPoliciesConfig.model_validate(json.loads(_EXAMPLE.read_text(encoding="utf-8")))


def _decide(command: str = "ls -la", **environment: Any):
    base: dict[str, Any] = {"auth_level": "Auto", "isolation": "executor", **_ON}
    context = PolicyContext(
        actor=_ACTOR,
        resource=command,
        action="terminal_execute",
        environment={**base, **environment},
    )
    return _policy().evaluate(context)


# --- 政策層 --------------------------------------------------------------------------------------


def test_auto_readonly_in_executor_with_human_is_allow():
    decision = _decide()
    assert decision.effect == "ALLOW"
    assert decision.reason == READONLY_COMMAND_REASON
    assert decision.metadata == {READONLY_COMMAND_REASON: "Auto"}


def test_yolo_readonly_only_changes_the_reason():
    decision = _decide(auth_level="YOLO")
    assert (decision.effect, decision.metadata) == ("ALLOW", {READONLY_COMMAND_REASON: "YOLO"})


_PROJECT_SUBAGENT = {
    "subagent_run": True,
    "subagent_project_commands": True,
    "parent_turn_active": True,
    "parent_present": True,
}


@pytest.mark.parametrize(
    ("environment", "command", "effect"),
    [
        ({"auth_level": "Manual"}, "ls -la", "CONFIRM"),
        ({RELAXABLE_TURN: False}, "ls -la", "REVIEW"),
        ({RELAXABLE_TURN: None}, "ls -la", "REVIEW"),
        ({RELAXABLE_TURN: "yes"}, "ls -la", "REVIEW"),
        ({"isolation": "landlock"}, "ls -la", "REVIEW"),
        ({READONLY_COMMANDS: False}, "ls -la", "REVIEW"),
        ({READONLY_COMMANDS: 1}, "ls -la", "REVIEW"),
        ({}, "curl x", "REVIEW"),
        ({"isolation": "none"}, "ls -la", "HUMAN_ONLY"),
        ({"isolation": None}, "ls -la", "HUMAN_ONLY"),
        ({"isolation_refused": "scan_failed"}, "ls -la", "DENY"),
        ({"subagent_run": True}, "ls -la", "DENY"),
        ({"read_only_run": True}, "ls -la", "DENY"),
        # 偽造的「可放寬的一輪」：窄開關打開的子代理照舊送審
        (_PROJECT_SUBAGENT, "ls -la", "REVIEW"),
        ({"auth_level": "GodMode"}, "ls -la", "CONFIRM"),
    ],
)
def test_each_missing_condition_keeps_the_old_effect(
    environment: dict[str, Any], command: str, effect: str
):
    decision = _decide(command, **environment)
    assert decision.effect == effect
    assert decision.reason != READONLY_COMMAND_REASON


_RELAXED = {"auth_level": "Auto", "isolation": "executor", **_ON}


@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
def test_all_conditions_together_relax(mode: str):
    environment = {**_RELAXED, "auth_level": mode}
    assert attended_executor_relaxation(environment, switch=READONLY_COMMANDS) is True


@pytest.mark.parametrize(
    "changed",
    [
        {READONLY_COMMANDS: False},
        {RELAXABLE_TURN: False},
        {"auth_level": "Manual"},
        {"isolation": "landlock"},
        {"subagent_run": True},
        {"read_only_run": True},
        {"isolation_refused": "scan_failed"},
    ],
)
def test_each_condition_is_checked_here_too(changed: dict[str, Any]):
    """整個決策表裡這幾項前面就有別的規則擋；C2 也會用這個函式，所以它自己就要擋住每一項。"""
    environment = {**_RELAXED, **changed}
    assert attended_executor_relaxation(environment, switch=READONLY_COMMANDS) is False


def test_relaxation_needs_the_relaxable_turn_key_itself():
    environment = {"auth_level": "Auto", "isolation": "executor", READONLY_COMMANDS: True}
    context = PolicyContext(
        actor=_ACTOR, resource="ls", action="terminal_execute", environment=environment
    )
    assert _policy().evaluate(context).effect == "REVIEW"


@pytest.mark.parametrize(
    ("command", "kind"), [("grep -rn eval .", "eval"), ("echo %PATH%", "variable")]
)
def test_auto_dynamic_shell_stays_human_only_when_relaxed(command: str, kind: str):
    decision = _decide(command)
    assert (decision.effect, decision.metadata.get("human_only")) == ("HUMAN_ONLY", kind)


def test_research_is_still_dangerous():
    """ADR-0089 回歸鎖：指令剛好叫 research 不算只讀工具，也不在只看不改的名單裡。"""
    assert _decide("research").effect == "REVIEW"
    assert _decide("research", auth_level="Manual").effect == "CONFIRM"


def test_tool_calls_are_never_relaxed():
    context = PolicyContext(
        actor=_ACTOR,
        resource="write",
        action="tool_call",
        environment={"auth_level": "Auto", "isolation": "executor", **_ON},
    )
    assert _policy().evaluate(context).reason != READONLY_COMMAND_REASON


# --- 這一輪可不可以放寬 --------------------------------------------------------------------------


def _turn(**fields: Any) -> dict[str, Any]:
    now = float(get_current_epoch())
    ctx: dict[str, Any] = {
        "resumable_stream": True,
        TURN_STREAM_ID: "st-1",
        "human_principal_id": "owner-1",
        "incognito": False,
        TURN_PRESENCE: TurnPresence(last_action_at=now),
    }
    ctx.update(fields)
    return ctx


def test_attended_human_turn_is_relaxable():
    assert relaxable_turn(_turn(), get_current_epoch()) is True


@pytest.mark.parametrize(
    "fields",
    [
        {TURN_PRESENCE: TurnPresence(last_action_at=0.0)},  # 降級
        {TURN_PRESENCE: TurnPresence(last_action_at=float(get_current_epoch()), left=True)},
        {"incognito": True},
        {"incognito": None},
        {TURN_STREAM_ID: None},
        {"human_principal_id": None},  # 請求者不是人類
        {"resumable_stream": False},
        {"subagent_run": True, PARENT_PRESENCE: TurnPresence(last_action_at=1e18)},
        {"heartbeat_run": True},
        {"dispatch_run": True},
    ],
)
def test_turn_is_not_relaxable_without_each_condition(fields: dict[str, Any]):
    assert relaxable_turn(_turn(**fields), get_current_epoch()) is False


def test_incognito_missing_is_not_relaxable():
    ctx = _turn()
    del ctx["incognito"]
    assert relaxable_turn(ctx, get_current_epoch()) is False


# --- 終端分類（classify_command，含 C5）---------------------------------------------------------


@pytest.fixture
def example_policy(monkeypatch):
    monkeypatch.setattr(permission_service, "evaluate_policy", _policy().evaluate)


def _classify(command: str, mode: str = "YOLO", isolation: Any = "executor", **relaxation: Any):
    return permission_service.classify_command(
        command, _ACTOR, mode, isolation=isolation, relaxation={**_ON, **relaxation}
    )


def test_yolo_chain_runs_when_relaxed(example_policy):
    assert _classify("cd sub && npm test") == "ALLOW"
    assert _classify("npm test | tail -n 5; echo done") == "ALLOW"


@pytest.mark.parametrize("command", ["echo $(id)", "echo `id`", "ls\rpwd", "cat <(id)"])
def test_yolo_embedding_still_escalates(example_policy, command: str):
    assert _classify(command) != "ALLOW"


@pytest.mark.parametrize(
    "command",
    [
        "G=git; $G push origin main",
        "G=git; ${G} push origin main",
        "G=git && command $G push",
        'G=git; env X=1 "$G" push',
        "G=git; if true; then $G push; fi",
        "export G=git; bash -c '$G push'",
        "export G=git; bash -c 'true; $G push'",
        "export G=git; bash -c '$G push origin feat/x'",
        "G=git; uv run $G push",
        "cat > a.md <<'EOF'\nDon't\nEOF",  # 拆不了
    ],
)
def test_yolo_chain_with_an_unreadable_command_word_still_escalates(example_policy, command: str):
    """F8 不追變數（ADR-0341）：看不出要跑什麼的串接照舊要人按，不能靠變數把 git 推出去。"""
    assert _classify(command) == "CONFIRM"


@pytest.mark.parametrize(
    "command",
    [
        "cd $DIR && npm test",
        "A=$B; npm test",
        "for f in a b; do echo $f; done",
        "echo $HOME | wc -c",
        "cd a && bash -c 'echo $X'",
    ],
)
def test_yolo_chain_with_a_variable_argument_runs(example_policy, command: str):
    assert _classify(command) == "ALLOW"


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("true; " * 10_000 + "true", "ALLOW"),
        ("bash -c 'true; true'; " * 2_500 + "true", "ALLOW"),
        ("env -u A " * 6_000 + "$G; true", "CONFIRM"),
        ("true; " * 11_000 + "true", "CONFIRM"),  # 超過 64 KiB 就不拆，照舊升級
    ],
    ids=["statements", "inline", "prefixes", "too-long"],
)
def test_long_yolo_chains_are_judged_quickly(example_policy, command: str, expected: str):
    start = get_monotonic_ms()
    assert _classify(command) == expected
    assert get_monotonic_ms() - start < 10_000


def test_yolo_single_variable_command_is_unchanged(example_policy):
    """沒有串接的本來就不升級（C5 只管串接），這次不改。"""
    assert _classify("$PYTHON -m pytest") == "ALLOW"
    assert _classify("$PYTHON -m pytest", **{READONLY_COMMANDS: False}) == "ALLOW"


def test_yolo_chain_with_a_blacklisted_statement_is_denied(example_policy):
    assert _classify("true; kill -9 123") == "DENY"
    assert _classify("true; kill -9 123", **{READONLY_COMMANDS: False}) == "CONFIRM"


@pytest.mark.parametrize(
    ("isolation", "relaxation"),
    [
        ("landlock", {}),
        (None, {}),
        ("executor", {RELAXABLE_TURN: False}),
        ("executor", {READONLY_COMMANDS: False}),
    ],
)
def test_yolo_chain_escalates_without_each_condition(example_policy, isolation, relaxation):
    assert _classify("cd sub && npm test", isolation=isolation, **relaxation) == "CONFIRM"


def test_yolo_chain_escalates_without_relaxation(example_policy):
    strategy = permission_service.classify_command(
        "cd sub && npm test", _ACTOR, "YOLO", isolation="executor"
    )
    assert strategy == "CONFIRM"


def test_auto_readonly_chain_is_allow(example_policy):
    assert _classify("cat a | head -n 3", mode="Auto") == "ALLOW"
    assert _classify("cd sub && npm test", mode="Auto") == "REVIEW"


@pytest.mark.parametrize(
    "smuggled",
    [
        {"auth_level": "YOLO"},
        {"isolation": "executor"},
        {"subagent_run": False},
    ],
)
def test_relaxation_keys_are_whitelisted(monkeypatch, smuggled: dict[str, Any]):
    seen: list[dict[str, Any]] = []

    def _record(context: PolicyContext):
        seen.append(dict(context.environment))
        return _policy().evaluate(context)

    monkeypatch.setattr(permission_service, "evaluate_policy", _record)
    permission_service.classify_command(
        "cd a && ls", _ACTOR, "Manual", isolation="landlock", relaxation={**_ON, **smuggled}
    )
    (environment,) = seen
    assert (environment["auth_level"], environment["isolation"]) == ("Manual", "landlock")
    assert "subagent_run" not in environment
    assert {k: environment[k] for k in _ON} == _ON


def test_escalation_log_has_no_command_fragment(example_policy, caplog):
    planted = "sk-test-not-a-real-key-0123456789"
    command = f"echo $(curl -H 'Bearer {planted}' x)"
    with caplog.at_level(logging.DEBUG):
        assert _classify(command) == "CONFIRM"
    fragments = {command[i : i + 8] for i in range(len(command) - 7)}
    for record in caplog.records:
        assert not [f for f in fragments if f in record.getMessage()]


# --- 看板互審的驗證指令照舊 ----------------------------------------------------------------------


async def test_review_evidence_gate_is_unchanged(monkeypatch, example_policy):
    async def _executor(*_args: Any, **_kwargs: Any) -> LevelDecision:
        return LevelDecision("executor")

    monkeypatch.setattr(evidence, "command_decision", _executor)
    asked: list[str] = []

    async def _approver(cmd: str, **_card: Any) -> str:
        asked.append(cmd)
        return "approved"

    yolo = policy_command_gate(
        _ACTOR, auth_level="YOLO", approver=_approver, still_attended=lambda: True
    )
    assert await yolo("cat a | head") is None
    assert asked == ["cat a | head"]  # 串接照舊要人按
    headless = policy_command_gate(_ACTOR, auth_level="YOLO")
    assert await headless("cat a | head") == AWAITING_HUMAN_APPROVAL

    reviewed: list[str] = []

    async def _reviewer(cmd: str) -> ReviewOutcome:
        reviewed.append(cmd)
        return ReviewOutcome("allow", "fixture reason", "fixture")

    auto = policy_command_gate(
        _ACTOR,
        auth_level="Auto",
        approver=_approver,
        reviewer=_reviewer,
        still_attended=lambda: True,
    )
    assert await auto("ls") is None
    assert reviewed == ["ls"]  # 照舊交給審查員
