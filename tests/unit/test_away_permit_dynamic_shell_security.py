"""離開許可期間，看得懂的動態 shell 也交審查員（ADR-0374 的 2026-12-24 修訂，D4c）.

- 只多這一格：許可開著、照許可審的那一條，寫檔的 ``>``、heredoc、變數從「沒人能核准、不跑」改成交
  審查員；放行才跑。看不懂的、底線、黑名單、只看不改的指令都照舊。
- 「這一條照許可」（``AWAY_PERMIT_COMMAND``）只由伺服器算：執行器與終端各判一次，兩處都看同一個鍵；
  模型的參數、請求與 ctx 裡同名的欄位都沒有用。
- 審完到開始之間許可沒了、換了、主人回來過，都不跑。

執行器、政策、審查員、終端都是真的；模型、隔離層級與 spawn 是假的
（``tests/helpers/away_turn.py``）。
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.models.safety import AuthPoliciesConfig
from src.services.auto_reviewer import (
    AWAY_NOTE,
    MAX_CONSECUTIVE_BLOCKS,
    SYSTEM_PROMPT,
    BreakerScope,
)
from src.services.autonomy import autonomy_service
from src.services.isolation.status import LevelDecision, isolation_monitor
from src.services.permission_service import permission_service
from src.tools import terminal
from src.tools.execution_context import APPROVED_BY_AUTO_REVIEWER
from src.utils.dynamic_shell import DYNAMIC_SHELL_REVIEW
from src.utils.presence import (
    AWAY_PERMIT_COMMAND,
    PARENT_BREAKER_SCOPE,
    PARENT_IDENTITY,
    PARENT_PRESENCE,
    PARENT_PRESENCE_LAPSED,
    PARENT_SESSION_ID,
    PARENT_STREAM_ID,
    PRESENCE_LAPSED,
    RELAXABLE_TURN,
    SUBAGENT_PROJECT_COMMANDS,
    blocked_call_suggestion,
)
from src.utils.readonly_command import READONLY_COMMAND_REASON, READONLY_COMMANDS

from tests.helpers.away_turn import reason, waiting
from tests.helpers.away_turn import rig as rig
from tests.support.away import CHAT, GOAL, PROJECT, execute
from tests.support.away import away as away
from tests.support.hook_wiring import (
    REVIEW_DENY,
    cards,
    clean_approval_state,
    group,
    install_hooks,
)
from tests.support.session_scope import A
from tests.support.session_scope import scope_db as scope_db
from tests.unit.test_away_permit_security import _AT_THE_END, REVIEW_VOID
from tests.unit.test_away_permit_service_security import _NOT_THIS_TURN
from tests.unit.test_dynamic_shell_policy_security import _ORDINARY, _policy

if TYPE_CHECKING:
    from tests.helpers.away_turn import AwayTurnRig

_ACTOR = AgentIdentity.for_role(agent_id="AwayShellProbe", role="Owner", is_human=False)
_WRITE = "pytest -q > out.log 2>&1"
_RAN = "[EXIT_CODE: 0]"
_ALLOW = '{"verdict": "allow", "reason": "ok"}'
_ESCALATE = '{"verdict": "escalate", "reason": "a person should look at this"}'
_REWRITE = "If it can be written so the reviewer can read it"
_BY_PERMIT: dict[str, Any] = {
    "auth_level": "Auto",
    "isolation": "executor",
    RELAXABLE_TURN: False,  # 主人不在
    AWAY_PERMIT_COMMAND: True,
    DYNAMIC_SHELL_REVIEW: True,
    READONLY_COMMANDS: True,
}
# 看不懂的：在場時也只有人能核准（指令 → 種類）
_NOT_UNDERSTOOD = {
    "echo $(id) > o": "substitution",
    "X=ls; $X > o": "variable",
    "echo $HOME": "variable",
    "ls > /srv/o": "write_redirect",
    "git diff > a.patch": "write_redirect",
    "cat <<'E' | xargs rm > o\na\nE": "write_redirect",
    "eval ls > o": "eval",
}
# 看得懂、但平常寫法碰到底線或黑名單的：種類一樣，換寫法也沒用
_READ_BUT_STOPPED = {
    "X=/; rm -rf $X": "variable",
    "A=.e; cat ${A}nv": "variable",
    "K=-9; kill $K 123": "variable",
}
_SHELL_STAYS = {**_NOT_UNDERSTOOD, **_READ_BUT_STOPPED}
_each_ordinary = pytest.mark.parametrize(
    "command", _ORDINARY, ids=["write", "trial-3", "trial-6", "pid"]
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    terminal.reset_async_state_for_test()
    yield from clean_approval_state(monkeypatch)
    terminal.reset_async_state_for_test()


# --- 政策層 --------------------------------------------------------------------------------------


def _decide(command: str = _WRITE, **environment: Any):
    context = PolicyContext(
        actor=_ACTOR,
        resource=command,
        action="terminal_execute",
        environment={**_BY_PERMIT, **environment},
    )
    return _policy().evaluate(context)


@_each_ordinary
def test_an_understood_form_goes_to_the_reviewer_under_a_permit(command: str) -> None:
    decision = _decide(command)
    assert decision.effect == "REVIEW" and "human_only" not in decision.metadata


@pytest.mark.parametrize(
    ("environment", "effect"),
    [
        ({AWAY_PERMIT_COMMAND: False}, "HUMAN_ONLY"),
        ({AWAY_PERMIT_COMMAND: None}, "HUMAN_ONLY"),
        ({AWAY_PERMIT_COMMAND: 1}, "HUMAN_ONLY"),
        ({AWAY_PERMIT_COMMAND: "true"}, "HUMAN_ONLY"),
        ({DYNAMIC_SHELL_REVIEW: False}, "HUMAN_ONLY"),
        ({DYNAMIC_SHELL_REVIEW: None}, "HUMAN_ONLY"),
        ({"isolation": "landlock"}, "HUMAN_ONLY"),
        ({"isolation": "none"}, "HUMAN_ONLY"),
        ({"isolation": None}, "HUMAN_ONLY"),
        (
            {
                "subagent_run": True,
                "subagent_project_commands": True,
                "parent_turn_active": True,
                "parent_present": True,
            },
            "HUMAN_ONLY",
        ),
        ({"isolation_refused": "scan_failed"}, "DENY"),
        ({"read_only_run": True}, "DENY"),
        ({"auth_level": "Manual"}, "CONFIRM"),
        ({"auth_level": "GodMode"}, "CONFIRM"),
    ],
)
def test_each_missing_condition_keeps_the_old_effect(environment: dict[str, Any], effect: str):
    assert _decide(**environment).effect == effect


@pytest.mark.parametrize("command", _SHELL_STAYS)
def test_what_is_not_understood_or_stopped_stays_human_only(command: str) -> None:
    decision = _decide(command)
    kind = decision.metadata["human_only"]
    assert (decision.effect, kind) == ("HUMAN_ONLY", _SHELL_STAYS[command])


@pytest.mark.parametrize(
    ("command", "effect", "floor"),
    [
        ("ls > ../o", "HUMAN_ONLY", "F1"),
        ("cat .env > o", "HUMAN_ONLY", "F2"),
        ("X=a; echo $X; git push", "HUMAN_ONLY", "F8"),
        ("echo x > o && dd if=a of=b", "HUMAN_ONLY", "F7"),
        ("kill -9 123 > o", "DENY", None),
    ],
)
def test_the_floor_and_the_blacklist_still_win(command: str, effect: str, floor: str | None):
    decision = _decide(command)
    assert (decision.effect, decision.metadata.get("human_only")) == (effect, floor)


@pytest.mark.parametrize("command", ["ls -la", "cat a | head -n 3"])
def test_looking_only_is_still_reviewed_under_a_permit(command: str) -> None:
    """許可期間每一條都送審（決定 13）：這個鍵只管動態 shell，不讓只看不改的免審."""
    decision = _decide(command)
    assert decision.effect == "REVIEW" and decision.reason != READONLY_COMMAND_REASON
    assert _decide(command, **{RELAXABLE_TURN: True}).effect == "ALLOW"  # 在場時照舊免審


@pytest.fixture
def example_policy(monkeypatch) -> None:
    monkeypatch.setattr(permission_service, "evaluate_policy", _policy().evaluate)


def _classify(command: str, mode: str = "Auto", isolation: Any = "executor", **relaxation: Any):
    keys = (RELAXABLE_TURN, AWAY_PERMIT_COMMAND, DYNAMIC_SHELL_REVIEW, READONLY_COMMANDS)
    values = {key: _BY_PERMIT[key] for key in keys} | relaxation
    return permission_service.classify_command(
        command, _ACTOR, mode, isolation=isolation, relaxation=values
    )


@pytest.mark.usefixtures("example_policy")
@_each_ordinary
def test_the_terminal_classification_agrees(command: str) -> None:
    assert _classify(command) == "REVIEW"
    assert _classify(command, **{AWAY_PERMIT_COMMAND: False}) == "HUMAN_ONLY"
    assert _classify(command, **{DYNAMIC_SHELL_REVIEW: False}) == "HUMAN_ONLY"
    assert _classify(command, isolation="none") == "HUMAN_ONLY"
    assert _classify(command, isolation=None) == "HUMAN_ONLY"  # 不知道在哪裡跑就不放寬


@pytest.mark.usefixtures("example_policy")
def test_yolo_chains_do_not_run_by_themselves_because_of_a_permit() -> None:
    assert _classify("cat a | head -n 3", "YOLO") == "CONFIRM"
    assert _classify("cat > a.py <<'E'\nprint(1)\nE", "YOLO") == "CONFIRM"


def test_the_tool_description_mentions_the_permit() -> None:
    text = terminal.EXECUTE_COMMAND_SCHEMA["function"]["description"]
    promise = next(s for s in text.split("。") if "改由審查員看" in s)
    assert "開著離開許可時，使用者不在也算" in promise


# --- 從執行器走到終端：審查員放行才跑 ------------------------------------------------------------


def _commands(rig: AwayTurnRig) -> list[str]:
    """交給執行器的指令原文."""
    return [start["argv"][-1] for start in rig.started]


# 走到 spawn 的樣本要短：Windows 上測試用的 pipe 只裝得下約 4 KB
_SHORT = [_WRITE, "cat > a.py <<'EOF'\nprint('$HOME')\nEOF\npython3 a.py", "D=src; ls $D"]


@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
@pytest.mark.parametrize("command", _SHORT, ids=["write", "heredoc", "variable"])
async def test_a_reviewed_command_runs_as_written(
    rig: AwayTurnRig, command: str, mode: str
) -> None:
    """YOLO 的一輪離開之後當 Auto：一樣要審；審查員看得到整條指令與許可的目標."""
    await rig.leave()
    assert _RAN in await rig.run(command, mode=mode)
    assert _commands(rig) == [command]
    ((system, user),) = rig.reviewer.sent
    assert system == SYSTEM_PROMPT + AWAY_NOTE and GOAL in user
    action = user.split("<action>")[1].split("</action>")[0]
    assert json.loads(action)["arguments"]["command"] == command
    assert cards(rig.events) == [] and await waiting() == []


async def test_the_old_tool_name_goes_the_same_way(rig: AwayTurnRig) -> None:
    await rig.leave()
    assert _RAN in await rig.run(_WRITE, tool="bash", handler=terminal.bash)
    assert rig.reviewer.calls == 1 and _commands(rig) == [_WRITE]


async def _finished(started: str) -> str:
    """背景指令跑完的結果."""
    execution_id = json.loads(started)["execution_id"]
    return await terminal.get_command_result(execution_id, wait_seconds=5, identity=A)


async def test_a_background_command_is_reviewed_before_it_starts(rig: AwayTurnRig) -> None:
    await rig.leave()
    args = {"command": _WRITE, "background": True}
    assert _RAN in await _finished(await rig.run(args=args))
    assert rig.reviewer.calls == 1 and _commands(rig) == [_WRITE]
    rig.answer(REVIEW_DENY)
    assert "execution_id" not in await rig.run(args=args)
    refused = await rig.run(args={"command": "echo $(id) > o", "background": True})
    assert reason(refused) == "human_only"
    assert rig.reviewer.calls == 2 and _commands(rig) == [_WRITE]


@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
@pytest.mark.parametrize("command", [*_SHELL_STAYS, "cat .env > o"])
async def test_what_only_you_can_approve_is_refused_without_a_review(
    rig: AwayTurnRig, command: str, mode: str
) -> None:
    """原因照舊：只有人能核准、現在沒有人；不說是「你離開了」才不做."""
    await rig.leave()
    result = await rig.run(command, mode=mode)
    assert reason(result) == "human_only" and "only a human can approve" in result
    assert rig.reviewer.calls == 0 and rig.started == [] and cards(rig.events) == []
    assert await waiting() == [("execute_command", "human_only")]
    # 換個寫法就能送審的才說可以換；底線與黑名單（用變數拼出來的也是）照舊叫它不要重試、不要繞過
    suggestion = json.loads(result)["suggestion"]
    assert suggestion.endswith(blocked_call_suggestion(rig.ctx))
    assert (_REWRITE in suggestion) is (command in _NOT_UNDERSTOOD)


async def test_no_rewrite_is_suggested_when_a_hook_wants_a_person(
    rig: AwayTurnRig, monkeypatch, tmp_path
) -> None:
    """hook 要人確認時，換了寫法一樣不跑."""
    hooks = install_hooks(tmp_path, monkeypatch)
    hooks.configure({"PreToolUse": [group()]})
    hooks.http.bodies["PreToolUse"] = (
        '{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask"}}'
    )
    await rig.leave()
    result = await rig.run("echo $(id) > o")
    assert reason(result) == "human_only" and _REWRITE not in result
    assert rig.reviewer.calls == 0 and rig.started == []


async def test_the_same_work_written_another_way_goes_to_the_reviewer(rig: AwayTurnRig) -> None:
    """寫到專案外的看不準；照建議改寫進專案，一樣要審查員放行才跑."""
    await rig.leave()
    assert _REWRITE in await rig.run("pytest -q > /srv/out.log 2>&1")
    assert rig.reviewer.calls == 0
    assert _RAN in await rig.run(_WRITE)
    assert rig.reviewer.calls == 1 and _commands(rig) == [_WRITE]


async def test_three_blocked_in_a_row_end_the_reviews(rig: AwayTurnRig) -> None:
    """改成送審之後，沒放行的也算進「連續擋下 3 次」；一開始就拒絕的照舊不算."""
    await rig.leave()
    for _ in range(MAX_CONSECUTIVE_BLOCKS):
        await rig.run("echo $(id) > o")
    rig.answer(_ESCALATE)
    for _ in range(MAX_CONSECUTIVE_BLOCKS):
        await rig.run(_WRITE)
    assert rig.reviewer.calls == MAX_CONSECUTIVE_BLOCKS
    await rig.run("make clean")
    assert rig.reviewer.calls == MAX_CONSECUTIVE_BLOCKS and rig.started == []
    codes = [code for _tool, code in await waiting()]
    assert codes == ["human_only"] * 3 + ["review_escalated"] * 3 + ["breaker"]


@pytest.mark.parametrize(
    ("answer", "listed"),
    [
        (REVIEW_DENY, "review_denied"),
        (_ESCALATE, "review_escalated"),
        ("sure, go ahead", "review_unavailable"),
        ('{"verdict": "allow"}', "review_unavailable"),
    ],
)
async def test_anything_but_allow_does_not_run(rig: AwayTurnRig, answer: str, listed: str) -> None:
    await rig.leave()
    rig.answer(answer)
    result = await rig.run(_WRITE)
    assert _RAN not in result and rig.started == [] and cards(rig.events) == []
    assert rig.reviewer.calls == 1 and await waiting() == [("execute_command", listed)]


async def test_without_a_reviewer_model_nothing_runs(rig: AwayTurnRig) -> None:
    rig.config["model"] = ""
    await rig.leave()
    assert _RAN not in await rig.run(_WRITE)
    assert rig.reviewer.calls == 0 and rig.started == []


async def test_without_a_permit_nothing_changes(rig: AwayTurnRig) -> None:
    rig.step_out()
    for mode in ("Auto", "YOLO"):
        assert reason(await rig.run(_WRITE, mode=mode)) == PRESENCE_LAPSED
    assert rig.reviewer.calls == 0 and rig.started == []


async def test_the_switch_is_off(rig: AwayTurnRig, monkeypatch) -> None:
    """管理員關掉「> 與變數改交審查員」：許可期間也照舊拒絕，一般指令不受影響."""
    _switch_off(monkeypatch)
    await rig.leave()
    result = await rig.run(_WRITE)
    assert reason(result) == "human_only" and _REWRITE not in result
    assert rig.reviewer.calls == 0 and rig.started == []
    assert _RAN in await rig.run("make clean")


def _switch_off(monkeypatch) -> None:
    monkeypatch.setitem(autonomy_service.config, "relaxations", {DYNAMIC_SHELL_REVIEW: False})


async def test_the_executor_is_down(rig: AwayTurnRig) -> None:
    await rig.leave()
    rig.executor_up = False
    assert "executor_unreachable" in await rig.run(_WRITE)
    assert rig.reviewer.calls == 0 and rig.started == []


# --- 審完到開始之間 ------------------------------------------------------------------------------


async def _reviewed_but_not_started(
    rig: AwayTurnRig, when: str, act: Any, mode: str = "Auto"
) -> str:
    """``act`` 在審查員想的時候，或執行器算好參數、終端開始之前發生."""
    if when == "review":
        rig.reviewer.meanwhile = act
    else:
        rig.gap = act
    result = await rig.run(_WRITE, mode=mode)
    assert rig.gap is None and rig.reviewer.meanwhile is None, "沒有測到空檔"
    assert rig.reviewer.calls == 1 and rig.started == [] and "[EXIT_CODE" not in result
    return result


@pytest.mark.parametrize("when", ["review", "gap"])
@pytest.mark.parametrize("name", _AT_THE_END)
async def test_a_permit_that_ends_before_the_start_stops_it(
    rig: AwayTurnRig, name: str, when: str
) -> None:
    await rig.leave()

    async def _ends() -> None:
        await _AT_THE_END[name](rig.away)

    await _reviewed_but_not_started(rig, when, _ends)
    assert "[EXIT_CODE" not in await rig.run(_WRITE)  # 再叫一次也不跑
    assert rig.reviewer.calls == 1 and rig.started == []


async def _visit(rig: AwayTurnRig) -> None:
    rig.come_back()
    rig.step_out()


async def _another_permit(rig: AwayTurnRig) -> None:
    await rig.away.service.end(CHAT, "closed")
    await rig.away.open(goal="改做別的")


async def _spend(rig: AwayTurnRig) -> None:
    rules = await rig.away.valid()
    assert rules is not None
    rules.meter.add(rules.max_usd + 1)


async def _come_back(rig: AwayTurnRig) -> None:
    rig.come_back()


_YOLO_RETURN = ("YOLO", _come_back, "review")  # 唯一的例外，見下一個測試
_CHANGES = [
    pytest.param(mode, act, when, id=f"{mode}-{act.__name__}-{when}")
    for mode in ("Auto", "YOLO")
    for act in (_visit, _another_permit, _spend, _come_back)
    for when in ("review", "gap")
    if (mode, act, when) != _YOLO_RETURN
]


@pytest.mark.parametrize(("mode", "act", "when"), _CHANGES)
async def test_the_review_is_void_once_things_changed(
    rig: AwayTurnRig, mode: str, act: Any, when: str
) -> None:
    await rig.leave()
    result = await _reviewed_but_not_started(rig, when, lambda: act(rig), mode)
    assert reason(result) == REVIEW_VOID


async def test_coming_back_to_a_yolo_turn_runs_it_like_yolo(rig: AwayTurnRig) -> None:
    """決定 14 的例外：審查時你回來、對話是 YOLO，放行的照 YOLO 跑、不作廢；不准的照舊不跑.

    照 YOLO 的規則：單獨一條的、和一句一句分開下一樣的串接（ADR-0379）直接跑，其他串起來的
    照舊要你按（這裡沒有卡，所以不跑）。
    """
    await rig.leave()
    rig.reviewer.meanwhile = lambda: _come_back(rig)
    rig.answer(REVIEW_DENY)
    assert "[EXIT_CODE" not in await rig.run(_WRITE, mode="YOLO") and rig.started == []
    rig.step_out()
    rig.reviewer.meanwhile = lambda: _come_back(rig)
    rig.answer(_ALLOW)
    assert _RAN in await rig.run(_WRITE, mode="YOLO")
    assert rig.reviewer.meanwhile is None and _commands(rig) == [_WRITE]
    for chained in _SHORT[1:]:
        rig.step_out()
        rig.reviewer.meanwhile = lambda: _come_back(rig)
        assert "[EXIT_CODE" not in await rig.run(chained, mode="YOLO")
        assert rig.reviewer.meanwhile is None and _commands(rig) == [_WRITE]
    same = "make clean && make"
    rig.step_out()
    rig.reviewer.meanwhile = lambda: _come_back(rig)
    assert _RAN in await rig.run(same, mode="YOLO")
    assert rig.reviewer.meanwhile is None and _commands(rig) == [_WRITE, same]


@pytest.mark.parametrize("when", ["review", "gap"])
async def test_the_switch_goes_off_before_the_start(
    rig: AwayTurnRig, monkeypatch, when: str
) -> None:
    """終端自己再讀一次開關：許可還在也不跑，原因和一開始就關著時一樣."""
    await rig.leave()

    async def _off() -> None:
        _switch_off(monkeypatch)

    result = await _reviewed_but_not_started(rig, when, _off)
    assert reason(result) == "human_only" and "only a human can approve" in result
    assert await waiting() == [("execute_command", "human_only")]
    assert await rig.away.valid() is not None
    assert _RAN in await rig.run("make clean")  # 許可照舊有效


async def test_a_command_blocked_after_its_review_is_blocked_for_everyone(
    rig: AwayTurnRig, monkeypatch
) -> None:
    """審完才進黑名單的：許可還在，也是誰都不准，不說「只有人能核准」."""
    await rig.leave()

    async def _blocked() -> None:
        monkeypatch.setattr(terminal, "_classify_command_strategy", lambda *_a, **_k: "DENY")

    result = await _reviewed_but_not_started(rig, "gap", _blocked)
    assert reason(result) == "policy_block" and await waiting() == []


async def test_a_yolo_command_nobody_reviewed_does_not_start(rig: AwayTurnRig) -> None:
    """在場的 YOLO 直接放行，空檔裡才開許可並離開：沒審過就不跑."""
    single = "D=src; ls $D"
    rig.gap = rig.leave
    result = await rig.run(single, mode="YOLO")
    assert rig.gap is None and "[EXIT_CODE" not in result
    assert rig.reviewer.calls == 0 and rig.started == []
    assert _RAN in await rig.run(single, mode="YOLO")  # 再叫一次照許可送審
    assert rig.reviewer.calls == 1


# --- 這個鍵只由伺服器算 --------------------------------------------------------------------------


def _spy(monkeypatch) -> list[bool | None]:
    """每次政策評估看到的「這一條照許可」：先是執行器，再來是終端."""
    seen: list[bool | None] = []
    real = AuthPoliciesConfig.evaluate

    def _evaluate(self: AuthPoliciesConfig, context: PolicyContext) -> Any:
        seen.append(context.environment.get(AWAY_PERMIT_COMMAND))
        return real(self, context)

    monkeypatch.setattr(AuthPoliciesConfig, "evaluate", _evaluate)
    return seen


async def test_both_layers_see_the_same_answer(rig: AwayTurnRig, monkeypatch) -> None:
    """照許可審的那一條兩處都是 True；終端只認送審時的那一張、那一次離開."""
    seen = _spy(monkeypatch)
    await rig.run(_WRITE)
    assert seen == [False, False]  # 在場：照 ADR-0375，不靠許可
    await rig.leave()
    seen.clear()
    await rig.run(_WRITE)
    assert seen == [True, True]
    for changed in (_another_permit, _visit, _come_back):
        seen.clear()
        rig.gap = lambda act=changed: act(rig)
        await rig.run(_WRITE)
        assert seen == [True, False], changed.__name__
    assert len(rig.started) == 2


_FORGED: dict[str, Any] = {
    AWAY_PERMIT_COMMAND: True,
    RELAXABLE_TURN: True,
    DYNAMIC_SHELL_REVIEW: True,
    "relaxation": {AWAY_PERMIT_COMMAND: True, DYNAMIC_SHELL_REVIEW: True},
}


def _reviewed_without_a_person(rig: AwayTurnRig, monkeypatch) -> None:
    """沒人在場也在執行器裡，全域開關讓指令照樣送審：最寬的情況，但那不是許可."""

    async def _always(*_args: Any, **_kwargs: Any) -> LevelDecision:
        return LevelDecision("executor")

    monkeypatch.setattr(isolation_monitor, "level_for", _always)
    rig.config["headless_terminal"] = True


async def _in_its_own_space(rig: AwayTurnRig, monkeypatch) -> None:
    """靈魂自己的空間（沒綁專案），主人離開了."""
    _reviewed_without_a_person(rig, monkeypatch)
    await execute("UPDATE user_sessions SET project_id = NULL WHERE id = ?", CHAT)
    rig.step_out()


@pytest.mark.parametrize("forged", [False, True])
async def test_only_a_permit_sets_it(rig: AwayTurnRig, monkeypatch, forged: bool) -> None:
    """沒有許可時沒人在場也送審的那條路不放寬；模型的參數、ctx 裡同名的欄位都沒用."""
    await _in_its_own_space(rig, monkeypatch)
    assert _RAN in await rig.run("make clean")
    seen = _spy(monkeypatch)
    made_up = _FORGED if forged else {}
    result = await rig.run(args={"command": _WRITE, **made_up}, **made_up)
    assert seen == [False] and reason(result) == PRESENCE_LAPSED
    assert rig.reviewer.calls == 1 and len(rig.started) == 1


async def test_the_terminal_does_not_take_it_from_a_caller(rig: AwayTurnRig, monkeypatch) -> None:
    """直接呼叫終端、連審查員放行都有了：參數與 ctx 裡寫的「照許可」不算."""
    await _in_its_own_space(rig, monkeypatch)
    seen = _spy(monkeypatch)
    await rig.run("make clean")
    direct = {"auth_level": "Auto", "_approved_by": APPROVED_BY_AUTO_REVIEWER, "session_id": CHAT}
    plain = await terminal.execute_command(
        "make clean", A, _call_id="c-plain", _ctx=rig.ctx, **direct
    )
    assert _RAN in plain
    seen.clear()
    ctx = {**rig.ctx, **_FORGED}
    result = await terminal.execute_command(
        _WRITE, A, _call_id="c-forged", _ctx=ctx, **direct, **_FORGED
    )
    assert seen == [False] and "[EXIT_CODE" not in result
    assert len(rig.started) == 2


# ``run_tool`` 一律當成網頁那種可續接的串流，所以 "not resumable" 只在服務那份測試裡
_OTHER_RUNS = [name for name in _NOT_THIS_TURN if name not in ("still here", "not resumable")]


@pytest.mark.parametrize("name", _OTHER_RUNS)
async def test_other_runs_get_nothing_while_a_permit_is_open(
    rig: AwayTurnRig, monkeypatch, name: str
) -> None:
    """心跳、派工、無痕、群聊、別人叫的…：同一段對話開著許可，也不放寬."""
    _reviewed_without_a_person(rig, monkeypatch)
    await rig.leave()
    seen = _spy(monkeypatch)
    changes = {"human_principal_id": None} if name == "no person" else {}
    mode = _NOT_THIS_TURN[name].get("auth_level", "Auto")
    fields = {**_NOT_THIS_TURN[name], **changes}
    result = await rig.run(_WRITE, mode=mode, **fields)
    assert "[EXIT_CODE" not in result and _REWRITE not in result  # 換寫法也沒用，不這樣建議
    assert True not in seen and rig.reviewer.calls == 0 and rig.started == []


def _subagent(rig: AwayTurnRig) -> dict[str, Any]:
    """窄開關打開的子代理，連主對話的許可物件都抄了過來."""
    return {
        "subagent_run": True,
        "dispatch_run": True,
        "project_id": PROJECT,
        SUBAGENT_PROJECT_COMMANDS: True,
        PARENT_SESSION_ID: CHAT,
        PARENT_STREAM_ID: rig.entry.stream_id,
        PARENT_IDENTITY: A,
        PARENT_PRESENCE: rig.clock,
        PARENT_BREAKER_SCOPE: BreakerScope(),
    }


async def test_a_subagent_gets_nothing_from_it(rig: AwayTurnRig, monkeypatch) -> None:
    seen = _spy(monkeypatch)
    assert _RAN in await rig.run("make clean", **_subagent(rig))
    refused = await rig.run(_WRITE, **_subagent(rig))  # 主人在場時照舊
    assert reason(refused) == "human_only" and _REWRITE not in refused
    await rig.leave()
    for mode in ("Auto", "YOLO"):
        result = await rig.run(_WRITE, mode=mode, **_subagent(rig))
        assert PARENT_PRESENCE_LAPSED in result
    assert True not in seen
    assert rig.reviewer.calls == 1 and len(rig.started) == 1


_SRC = Path(__file__).resolve().parents[2] / "ToukaProxy" / "src"


def test_who_sets_the_key_and_who_reads_it() -> None:
    """多一處就是多一個能說「這一條照許可」的地方：要先審查再加進來."""
    users: dict[str, list[str]] = {}
    for path in _SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "AWAY_PERMIT_COMMAND" not in text:
            continue
        written = [
            ast.unparse(value)
            for node in ast.walk(ast.parse(text))
            if isinstance(node, ast.Dict)
            for key, value in zip(node.keys, node.values, strict=True)
            if isinstance(key, ast.Name) and key.id == "AWAY_PERMIT_COMMAND"
        ]
        users[path.relative_to(_SRC).as_posix()] = written
    assert users == {
        "utils/presence.py": [],
        "models/safety.py": [],
        "services/permission_service.py": [],
        "services/tool_executor.py": ["isolation.away is not None"],
        "tools/terminal.py": ["covered"],
    }
