"""在使用者電腦上跑的指令，政策怎麼決定（ADR-0353 PR 5；禁令 64 ①）.

不看 F1–F8（那是照容器寫的），看 ``utils/local_command`` 的允許名單：看不懂的三種模式都只有人能
核准。
少給一個值一律往嚴的方向；設定檔寫什麼都放不寬。
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.models.safety import (
    SUBAGENT_DENIED_TOOLS,
    AuthPoliciesConfig,
    with_builtin_tool_risk,
)
from src.services import tool_executor as executor_module
from src.tools.builtin import BUILTIN_EXECUTION_BINDINGS
from src.tools.execution_policy import ToolExecutionClass
from src.utils.audit_resource import audit_resource_for
from src.utils.isolation_policy import (
    LOCAL_EXECUTE_ACTION,
    LOCAL_TERMINAL_TOOL,
    TERMINAL_TOOLS,
    requires_isolation,
)

from tests.support.hook_wiring import executor_with, run_tool
from tests.support.local_commands import PLAIN, UNCLEAR

if TYPE_CHECKING:
    from src.models.policy import PolicyDecision

_EXAMPLE = (
    Path(__file__).resolve().parents[2] / "ToukaProxy" / "config" / "auth_policies.json.example"
)
_ACTOR = AgentIdentity.for_role(agent_id="LocalProbe", role="Owner", is_human=False)
COMMAND = r".\.venv\Scripts\python.exe main.py"
MODES = ["Manual", "Auto", "YOLO"]
FINE: dict[str, Any] = {
    "given": "",
    "own_web_turn": True,
    "own_words": True,
    "person_present": True,
    "refused_this_turn": False,
    "subagent_run": False,
    "read_only_run": False,
}


def _config(**changes: Any) -> AuthPoliciesConfig:
    raw = json.loads(_EXAMPLE.read_text(encoding="utf-8")) | changes
    return with_builtin_tool_risk(AuthPoliciesConfig.model_validate(raw))


def _decide(
    command: str = COMMAND,
    *,
    config: AuthPoliciesConfig | None = None,
    action: str = LOCAL_EXECUTE_ACTION,
    without: str | None = None,
    **environment: Any,
) -> PolicyDecision:
    values = {"auth_level": "YOLO"} | FINE | environment
    if without is not None:
        del values[without]
    context = PolicyContext(actor=_ACTOR, resource=command, action=action, environment=values)
    return (config or _config()).evaluate(context)


@pytest.mark.parametrize(
    ("mode", "effect"),
    [("Manual", "CONFIRM"), ("Auto", "REVIEW"), ("YOLO", "ALLOW"), ("Whatever", "CONFIRM")],
)
@pytest.mark.parametrize("command", list(PLAIN))
def test_a_command_we_can_read(command: str, mode: str, effect: str) -> None:
    decision = _decide(command, auth_level=mode)
    assert decision.effect == effect
    assert decision.metadata["local_command"] == "plain"


@pytest.mark.parametrize("mode", [*MODES, "Whatever"])
def test_any_other_command_is_for_a_human(mode: str) -> None:
    config = _config(policies={"critical_blacklist": []})  # 黑名單另外測
    for command in (one for group in UNCLEAR.values() for one in group):
        decision = _decide(command, config=config, auth_level=mode)
        assert decision.effect == "HUMAN_ONLY", command
        assert decision.metadata["local_command"] == "unclear"


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("given", ["x\ry", "# coding: cp037\n", "\u202e", None, 1])
def test_text_we_cannot_read_is_for_a_human(mode: str, given: object) -> None:
    assert _decide(auth_level=mode, given=given).effect == "HUMAN_ONLY"


@pytest.mark.parametrize("mode", MODES)
def test_text_that_was_not_passed_on_is_for_a_human(mode: str) -> None:
    assert _decide(auth_level=mode, without="given").effect == "HUMAN_ONLY"


@pytest.mark.parametrize("value", [False, None, "yes", 1])
def test_without_the_persons_own_words_auto_asks(value: object) -> None:
    assert _decide(auth_level="Auto", own_words=value).effect == "HUMAN_ONLY"
    assert _decide(auth_level="Auto", without="own_words").effect == "HUMAN_ONLY"
    # 另外兩種模式不看：Manual 本來就問人，YOLO 不看原意
    assert _decide(auth_level="Manual", own_words=value).effect == "CONFIRM"
    assert _decide(auth_level="YOLO", own_words=value).effect == "ALLOW"


@pytest.mark.parametrize("value", [False, None, "yes", 1])
def test_yolo_is_auto_unless_the_person_is_surely_there(value: object) -> None:
    for away in ({"person_present": value}, {"without": "person_present"}):
        assert _decide(**away).effect == "REVIEW"
        assert _decide(**away, own_words=False).effect == "HUMAN_ONLY"
        # 另外兩種模式不看
        assert _decide(auth_level="Auto", **away).effect == "REVIEW"
        assert _decide(auth_level="Manual", **away).effect == "CONFIRM"


@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
@pytest.mark.parametrize("value", [True, None, "no", 0])
def test_after_a_no_every_command_is_for_the_human(mode: str, value: object) -> None:
    for refused in ({"refused_this_turn": value}, {"without": "refused_this_turn"}):
        decision = _decide(auth_level=mode, **refused)
        assert decision.effect == "HUMAN_ONLY"
        assert decision.metadata["why"] == "refused"


def test_the_window_is_told_why() -> None:
    assert _decide("dir").metadata["why"] == "unclear"
    assert _decide(auth_level="Manual").metadata["why"] == "manual"
    assert _decide(auth_level="Auto", own_words=False).metadata["why"] == "no_words"


def test_subagents_are_on_the_fixed_list_too() -> None:
    """政策、閘門都擋得住子代理；這份程式寫死的名單是第三道，不能因為別的擋得住就拿掉."""
    assert LOCAL_TERMINAL_TOOL in SUBAGENT_DENIED_TOOLS


@pytest.mark.parametrize("mode", MODES)
def test_looking_and_stopping_need_the_exact_action(mode: str) -> None:
    def follow(action: object, **environment: Any) -> str:
        facts = {"auth_level": mode, "tool_action": action} | environment
        return _decide(LOCAL_TERMINAL_TOOL, action="tool_call", **facts).effect

    assert follow("result") == follow("stop") == "ALLOW"
    for action in ("run", "Stop", "stop ", "", None, "results"):
        assert follow(action) == "DENY", action
    for missing in ({"own_web_turn": False}, {"subagent_run": True}, {"read_only_run": True}):
        assert follow("stop", **missing) == "DENY"
    # 指令本身不能借這條路
    borrowed = {"tool": LOCAL_TERMINAL_TOOL, "tool_action": "stop"}
    assert _decide(COMMAND, action="tool_call", **borrowed).effect == "DENY"


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", [COMMAND, "dir"])
@pytest.mark.parametrize(
    "environment",
    [
        {"own_web_turn": False},
        {"own_web_turn": None},
        {"own_web_turn": "yes"},
        {"without": "own_web_turn"},
        {"subagent_run": True},
        {"read_only_run": True},
    ],
    ids=repr,
)
def test_only_in_a_web_turn_the_person_started(
    mode: str, command: str, environment: dict[str, Any]
) -> None:
    assert _decide(command, auth_level=mode, **environment).effect == "DENY"


@pytest.mark.parametrize("mode", MODES)
def test_the_blacklist(mode: str) -> None:
    raw = json.loads(_EXAMPLE.read_text(encoding="utf-8"))
    raw["policies"]["critical_blacklist"] = [r"forbidden\s+word"]
    config = _config(**raw)
    assert _decide(r".\a.exe forbidden word", config=config, auth_level=mode).effect == "DENY"
    # 黑名單是照 shell 的指令寫的：出現在程式碼裡很常見，要人看，不是誰都不能核准
    decision = _decide(config=config, auth_level=mode, given="# forbidden word\n")
    assert decision.effect == "HUMAN_ONLY"
    assert decision.metadata["local_command"] == "unclear"


def test_no_setting_makes_it_looser() -> None:
    loose = {
        "default": "read_only",
        "tools": {LOCAL_TERMINAL_TOOL: "read_only", LOCAL_EXECUTE_ACTION: "read_only"},
    }
    config = _config(tool_risk=loose)
    assert _decide("dir", config=config).effect == "HUMAN_ONLY"
    assert _decide(config=config, auth_level="Manual").effect == "CONFIRM"
    assert _decide(config=config, auth_level="Auto").effect == "REVIEW"
    assert _decide(config=config, own_web_turn=False).effect == "DENY"
    assert _decide(LOCAL_TERMINAL_TOOL, config=config, action="tool_call").effect == "DENY"


@pytest.mark.parametrize("mode", MODES)
def test_the_tool_by_its_name_alone_never_runs(mode: str) -> None:
    """動作名稱沒有換成 ``local_execute`` 就走到這裡：往嚴的方向壞掉，不照一般工具的表."""
    assert _decide(LOCAL_TERMINAL_TOOL, action="tool_call", auth_level=mode).effect == "DENY"
    # 別的伺服器同名的工具照 MCP 的規則，列出工具時也不擋
    theirs = _decide(
        LOCAL_TERMINAL_TOOL,
        action="tool_call",
        auth_level=mode,
        mcp_server="theirs",
        human_present=True,
    )
    assert theirs.effect == {"Manual": "CONFIRM", "Auto": "REVIEW", "YOLO": "ALLOW"}[mode]
    assert _decide(LOCAL_TERMINAL_TOOL, action="schema_injection").effect != "DENY"


@pytest.mark.parametrize("mode", MODES)
def test_it_is_never_a_container_terminal(mode: str) -> None:
    """歸成終端的話 resource 是指令：看工具名稱，不照容器的規則（底線、隔離層級）決定."""
    environment = {"auth_level": mode, "tool": LOCAL_TERMINAL_TOOL, "isolation": "executor"}
    assert _decide(action="terminal_execute", **environment).effect == "DENY"
    assert _decide(action="terminal_execute", **{**environment, "tool": "bash"}).effect != "DENY"
    assert LOCAL_TERMINAL_TOOL not in TERMINAL_TOOLS
    assert BUILTIN_EXECUTION_BINDINGS[LOCAL_TERMINAL_TOOL].kind is ToolExecutionClass.LOCAL
    local = [n for n, b in BUILTIN_EXECUTION_BINDINGS.items() if b.kind is ToolExecutionClass.LOCAL]
    assert local == [LOCAL_TERMINAL_TOOL]
    assert not requires_isolation(LOCAL_EXECUTE_ACTION, COMMAND)


@pytest.mark.parametrize("terminal", [False, True])
async def test_the_executor_never_runs_it_like_another_tool(
    monkeypatch: pytest.MonkeyPatch, terminal: bool
) -> None:
    """真的執行器：還沒用自己的動作名稱接好之前，當成一般工具或終端都不跑，YOLO 也一樣."""
    ran: list[Any] = []

    async def handler(**given: Any) -> str:
        ran.append(given)
        return "ran"

    executor = executor_with(monkeypatch, {LOCAL_TERMINAL_TOOL: handler})
    if terminal:
        bindings = dict(executor_module.BUILTIN_EXECUTION_BINDINGS)
        bindings[LOCAL_TERMINAL_TOOL] = replace(bindings["bash"], handler=handler)
        monkeypatch.setattr(executor_module, "BUILTIN_EXECUTION_BINDINGS", bindings)
    args = {"action": "run", "folder": "Games", "command": COMMAND}
    result, _ = await run_tool(executor, LOCAL_TERMINAL_TOOL, args, mode="YOLO")
    assert ran == []
    # 不是本人從網頁開始的一輪；硬歸成終端也過不了政策
    expected = "needs its own action" if terminal else "local_terminal_unavailable"
    assert expected in result


@pytest.mark.parametrize(
    ("command", "program"),
    [(COMMAND, "python.exe"), ("dir", "dir"), ("token=abc", "?"), ("a:b/c", "c")],
)
def test_the_audit_log_has_only_the_program(command: str, program: str) -> None:
    """和容器的終端指令一樣：程式名稱與長度，沒有參數（ADR-0283）."""
    written = audit_resource_for(LOCAL_EXECUTE_ACTION, command)
    assert written == f"[command program={program} chars={len(command)}]"
