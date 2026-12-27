"""YOLO 的串接：和一句一句分開下一樣的才直接跑（ADR-0379，C5）：判斷到 ``classify_command`` 為止.

這是經維護者核准的放寬（禁令 20 要的對應檔）。每一條測試都看同一個原則：

- 直接跑的串接，**拆成一句一句分開下做的事一樣，而且每一句單獨下今天就會直接跑**；「今天」指開關
  關著時的判決，不問 ``chain_forms`` 怎麼想。
- 沒有正面認出來的寫法、少一個條件，判決都和今天一模一樣。

一個明講的例外：``LOOKS`` 裡的程式，引號裡的 ``|``、``;`` 只當文字（單獨下今天會被誤擋）。
指令只拿來判斷，不會執行；政策用 tracked 的 ``.json.example``，不讀 data/。從執行器走到終端在
``test_readonly_command_execution_security.py``。
"""

from __future__ import annotations

import functools
import json
import random
from itertools import islice
from pathlib import Path
from typing import Any

import pytest
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.models.safety import AuthPoliciesConfig
from src.services.permission_service import permission_service
from src.utils.command_safety import has_chaining_metacharacters
from src.utils.dynamic_shell import DYNAMIC_SHELL_REVIEW, YOLO_CHAINS
from src.utils.presence import AWAY_PERMIT_COMMAND, RELAXABLE_TURN
from src.utils.readonly_command import READONLY_COMMAND_REASON, READONLY_COMMANDS
from src.utils.time_utils import get_monotonic_ms

from tests.support.yolo_chains import (
    BLOCKED,
    EVERYDAY,
    LOOKS,
    OWN_BLACKLIST,
    is_pipe,
    joined,
    moved_commands,
    only_looks,
    random_chain,
)

_EXAMPLE = (
    Path(__file__).resolve().parents[2] / "ToukaProxy" / "config" / "auth_policies.json.example"
)
_ACTOR = AgentIdentity.for_role(agent_id="YoloChainProbe", role="Owner", is_human=False)
_TODAY = {RELAXABLE_TURN: True, READONLY_COMMANDS: True, DYNAMIC_SHELL_REVIEW: True}
_PERSON = frozenset({"HUMAN_ONLY", "DENY"})


def _policy(*blacklist: str) -> AuthPoliciesConfig:
    config = AuthPoliciesConfig.model_validate(json.loads(_EXAMPLE.read_text(encoding="utf-8")))
    config.policies.critical_blacklist.extend(blacklist)
    return config


@pytest.fixture(autouse=True)
def _own_policy(monkeypatch) -> None:
    monkeypatch.setattr(permission_service, "evaluate_policy", _policy(*OWN_BLACKLIST).evaluate)


def _today(command: str, *, mode: str = "YOLO", isolation: Any = "executor", **changed: Any) -> str:
    """沒有這個開關時的判決（鍵不在，就是改之前的樣子）."""
    return permission_service.classify_command(
        command, _ACTOR, mode, isolation=isolation, relaxation={**_TODAY, **changed}
    )


def _now(command: str, **changed: Any) -> str:
    return _today(command, **{YOLO_CHAINS: True, **changed})


# --- 跑的和不跑的 ----------------------------------------------------------------------------


@pytest.mark.parametrize("command", EVERYDAY)
def test_an_ordinary_chain_runs(command: str):
    assert _today(command) == "CONFIRM"
    assert _now(command) == "ALLOW"


@pytest.mark.parametrize("command", BLOCKED)
def test_a_chain_that_is_not_the_same_one_by_one_is_blocked_as_before(command: str):
    verdict = _now(command)
    assert verdict != "ALLOW"
    assert verdict == _today(command)


@pytest.mark.parametrize("command", ["ls; pwd", "cat a.py | head -n 5", "npm test", "ls > a.txt"])
def test_what_runs_today_still_runs(command: str):
    assert _today(command) == _now(command) == "ALLOW"


@pytest.mark.parametrize("command", ["echo 'a;b' > x", 'grep -E "(a|b)" x'])
def test_quoted_signs_are_only_text_for_the_programs_on_the_list(command: str):
    """2.3 節講明的例外：只有名單裡的程式；其他程式引號裡的 ``;`` 可能是要跑的程式碼."""
    assert (_today(command), _now(command)) == ("CONFIRM", "ALLOW")
    assert _now('python3 -c "import a; b"') == "CONFIRM"
    assert _now("sed 's/a/b/;s/c/d/' x") == "CONFIRM"


def test_the_reason_says_which_rule_let_it_run():
    """稽核看得出是哪一條規則；只看不改的串接還是照原本那一條（ADR-0371）."""
    for command, reason in (
        ("npm ci && npm test", YOLO_CHAINS),
        ("ls; pwd", READONLY_COMMAND_REASON),
    ):
        decision = _decide(command)
        assert (decision.effect, decision.reason) == ("ALLOW", reason)
        assert reason in decision.metadata
    assert YOLO_CHAINS not in _decide("npm test").metadata


# --- 少一個條件就和今天相同 ------------------------------------------------------------------


_WITHOUT: dict[str, dict[str, Any]] = {
    "switch-off": {YOLO_CHAINS: False},
    "switch-is-1": {YOLO_CHAINS: 1},
    "switch-is-text": {YOLO_CHAINS: "true"},
    "not-relaxable": {RELAXABLE_TURN: False},
    "away-permit": {RELAXABLE_TURN: False, AWAY_PERMIT_COMMAND: True},
    "none": {"isolation": "none"},
    "landlock": {"isolation": "landlock"},
    "no-level": {"isolation": None},
    "Auto": {"mode": "Auto"},
    "Manual": {"mode": "Manual"},
    "unknown-mode": {"mode": "yolo"},
}


@pytest.mark.parametrize("missing", _WITHOUT.values(), ids=_WITHOUT)
def test_without_any_one_condition_nothing_changes(missing: dict[str, Any]):
    before = {key: value for key, value in missing.items() if key != YOLO_CHAINS}
    for command in (*EVERYDAY, *BLOCKED):
        verdict = _now(command, **missing)
        assert verdict == _today(command, **before), command
        assert command in BLOCKED or verdict != "ALLOW", command


def test_the_board_check_command_is_unchanged():
    """看板互審的驗證指令不帶任何放寬：串接照舊要人按."""
    for command in EVERYDAY:
        verdict = permission_service.classify_command(command, _ACTOR, "YOLO", isolation="executor")
        assert verdict == "CONFIRM", command


def _decide(command: str, *, action: str = "terminal_execute", **changed: Any):
    environment = {
        "auth_level": "YOLO",
        "isolation": "executor",
        **_TODAY,
        YOLO_CHAINS: True,
        **changed,
    }
    context = PolicyContext(actor=_ACTOR, resource=command, action=action, environment=environment)
    return _policy().evaluate(context)


@pytest.mark.parametrize(
    ("changed", "effect"),
    [
        ({"subagent_run": True}, "DENY"),
        (
            {
                "subagent_run": True,
                "subagent_project_commands": True,
                "parent_turn_active": True,
                "parent_present": True,
            },
            "ALLOW",  # 終端再照串接升級，和今天一樣
        ),
        ({"read_only_run": True}, "DENY"),
        ({"isolation_refused": "scan_failed"}, "DENY"),
    ],
    ids=["subagent", "subagent-with-commands", "read-only", "refused"],
)
def test_the_policy_itself_does_not_relax_these_runs(changed: dict[str, Any], effect: str):
    decision = _decide("npm ci && npm test", **changed)
    assert decision.effect == effect
    assert YOLO_CHAINS not in decision.metadata


def test_a_tool_whose_name_looks_like_a_chain_is_not_relaxed():
    decision = _decide("npm ci && npm test", action="tool_call")
    assert YOLO_CHAINS not in decision.metadata


@pytest.mark.parametrize(
    ("command", "readonly", "chains", "verdict"),
    [
        ("cd sub && ls", False, True, "ALLOW"),  # 只看不改的也等於一句一句下
        ("cd sub && ls", True, False, "ALLOW"),
        ("cd sub && ls", False, False, "CONFIRM"),
        ("cd sub && npm test", True, False, "CONFIRM"),
    ],
)
def test_the_two_switches_do_not_depend_on_each_other(
    command: str, readonly: bool, chains: bool, verdict: str
):
    assert _now(command, **{READONLY_COMMANDS: readonly, YOLO_CHAINS: chains}) == verdict


# --- 隨機比對 --------------------------------------------------------------------------------


def _inside(folder: str, part: str) -> str:
    """這一句改成從專案的最上層下：每個路徑參數接上資料夾."""
    first, *rest = part.split(" ")
    written = [
        word if word[:1] in "->&2'\"%$" or before in {">", ">>", "&>"} else f"{folder}/{word}"
        for before, word in zip([first, *rest], rest, strict=False)
    ]
    return " ".join([first, *written])


# 參數不是路徑的程式：接上資料夾就變成別的事
_NOT_PATHS = frozenset({"git", "npm", "npx", "make", "uv", "timeout", "kill", "find", "CI=1"})


def test_a_random_chain_runs_only_when_each_part_runs_alone_today():
    """每一句與中間的符號由產生器自己記，不靠產品的切法."""
    rng, ran, alone = random.Random(20261225), 0, functools.cache(_today)  # noqa: S311
    for _ in range(500):
        parts, joiners = random_chain(rng)
        command = joined(parts, joiners)
        verdict, before = _now(command), _today(command)
        if verdict == before:  # 照舊擋，或今天就直接跑
            continue
        assert (before, verdict) == ("CONFIRM", "ALLOW"), command
        ran += 1
        folders = {""}
        for joiner, part in zip(["", *joiners], parts, strict=True):
            program = part.split()[0]
            only_text = program in LOOKS and has_chaining_metacharacters(part)
            assert alone(part) == "ALLOW" or only_text, (command, part)
            assert program.replace('"', "") != "ln", command
            assert program in LOOKS or not is_pipe(joiner), command
            assert only_looks(part) or not (is_pipe(joiner) or only_text), (command, part)
            if program not in _NOT_PATHS | {"echo", "printf"} and len(folders) <= 4:
                for folder in folders - {""}:
                    assert alone(_inside(folder, part)) not in _PERSON, (command, folder, part)
            if program == "cd":
                move = part.split()[1].strip("'")
                folders |= {f"{folder}/{move}".strip("/") for folder in folders}
    assert ran > 150  # 真的有放行的可以查，不是全部擋掉


def test_cd_and_a_short_path_is_no_way_around():
    """把路徑寫全今天會被擋的，拆成 ``cd`` 加短路徑也要擋（挑過的寫法，不是每一種）."""
    checked = 0
    # 有上限：底線整個失效時要變紅，不是一直產生下去
    for whole, moved in islice(moved_commands(random.Random(5)), 600):  # noqa: S311
        if _today(whole) in _PERSON:
            assert _now(moved) != "ALLOW", (whole, moved)
            checked += 1
    assert checked > 300


@pytest.mark.parametrize(
    "command",
    [
        "; ".join(f"find a{index} -exec find b -exec find c" for index in range(90)),
        "; ".join(f"rm a{index} b c d e f g h i j k l m n" for index in range(45)),
        "cd a; " * 5 + "; ".join(f"x{index} " + "a " * 30 for index in range(16)),
        "npm test && " * 5_000,
        "echo '" + "a b " * 15_000 + "'; b",
    ],
    ids=["many", "many-words", "many-folders", "too-long", "long-quote"],
)
def test_a_long_chain_does_not_block_the_server(command: str):
    """判斷在事件迴圈裡同步跑（實際最久約 0.25 秒；這裡只擋變成好幾秒的）."""
    start = get_monotonic_ms()
    _now(command)
    assert get_monotonic_ms() - start < 2_000
