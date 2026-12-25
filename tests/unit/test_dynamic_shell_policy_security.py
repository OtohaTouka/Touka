"""Auto 的動態 shell 改交審查員（ADR-0375，C2）：政策層、終端分類，與從執行器一路走到終端.

條件缺一個就回到「只有人能核准」；底線與黑名單照舊。執行器用真的終端，只把開行程
（``_execute_core``）換成替身；審查員是假的模型。全部沙盒，不打任何模型、不讀 data/。
哪些指令看得懂在 ``test_dynamic_shell_security.py``。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from src.models import safety
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.models.safety import AuthPoliciesConfig
from src.services import tool_executor as executor_module
from src.services.autonomy import autonomy_service
from src.services.permission_service import permission_service
from src.tools import terminal
from src.tools.execution_context import APPROVED_BY_AUTO_REVIEWER
from src.utils.dynamic_shell import DYNAMIC_SHELL_REVIEW
from src.utils.presence import PRESENCE_LAPSED, RELAXABLE_TURN, TURN_PRESENCE
from src.utils.readonly_command import READONLY_COMMANDS

from tests.support.dynamic_shell import TRIAL_3, TRIAL_6, TRIAL_6_IN_PROJECT
from tests.support.hook_wiring import (
    SOUL,
    cards,
    executor_with,
    run_tool,
    use_reviewer,
)
from tests.support.presence import fresh, lapse
from tests.support.session_db import empty_session_db as empty_session_db
from tests.unit.test_presence_lapse_permissions_security import project_space  # noqa: F401
from tests.unit.test_readonly_command_execution_security import (  # noqa: F401 — fixture
    _clean,
    _live_turn,
    _ran,
    _reason,
    _run,
    _turn,
    executor,
    own_space,
    stats,
)

pytestmark = pytest.mark.usefixtures("empty_session_db")

_EXAMPLE = (
    Path(__file__).resolve().parents[2] / "ToukaProxy" / "config" / "auth_policies.json.example"
)
_ACTOR = AgentIdentity.for_role(agent_id="DynamicShellProbe", role="Owner", is_human=False)
_ON = {RELAXABLE_TURN: True, DYNAMIC_SHELL_REVIEW: True}
_WRITE = "pytest > out.log 2>&1"
_ESCALATE = '{"verdict": "escalate", "reason": "overwrites a file"}'
# 平常寫法 → 今天的種類
_ORDINARY = {
    _WRITE: "write_redirect",
    TRIAL_3: "write_redirect",
    TRIAL_6_IN_PROJECT: "variable",
    "python3 s.py & PID=$!; sleep 1; kill $PID": "variable",
}
_each_ordinary = pytest.mark.parametrize(
    "command", _ORDINARY, ids=["write", "trial-3", "trial-6", "pid"]
)


def _policy() -> AuthPoliciesConfig:
    return AuthPoliciesConfig.model_validate(json.loads(_EXAMPLE.read_text(encoding="utf-8")))


def _decide(command: str = _WRITE, *, policy: AuthPoliciesConfig | None = None, **environment: Any):
    base: dict[str, Any] = {"auth_level": "Auto", "isolation": "executor", **_ON}
    context = PolicyContext(
        actor=_ACTOR,
        resource=command,
        action="terminal_execute",
        environment={**base, **environment},
    )
    return (policy or _policy()).evaluate(context)


# --- 政策層 --------------------------------------------------------------------------------------


@_each_ordinary
def test_ordinary_dynamic_shell_goes_to_the_reviewer_in_the_executor(command: str):
    decision = _decide(command)
    assert decision.effect == "REVIEW"
    assert "human_only" not in decision.metadata


@pytest.mark.parametrize(
    ("isolation", "kind"), [("landlock", None), ("none", "unisolated"), (None, "unisolated")]
)
@_each_ordinary
def test_outside_the_executor_it_stays_human_only(command: str, isolation: Any, kind: str | None):
    decision = _decide(command, isolation=isolation)
    assert decision.effect == "HUMAN_ONLY"
    assert decision.metadata["human_only"] == (kind or _ORDINARY[command])


@pytest.mark.parametrize(
    ("environment", "effect"),
    [
        ({DYNAMIC_SHELL_REVIEW: False}, "HUMAN_ONLY"),
        ({DYNAMIC_SHELL_REVIEW: 1}, "HUMAN_ONLY"),
        ({DYNAMIC_SHELL_REVIEW: None}, "HUMAN_ONLY"),
        ({RELAXABLE_TURN: False}, "HUMAN_ONLY"),
        ({RELAXABLE_TURN: None}, "HUMAN_ONLY"),
        (
            {
                "subagent_run": True,
                "subagent_project_commands": True,
                "parent_turn_active": True,
                "parent_present": True,
            },
            "HUMAN_ONLY",
        ),
        ({"auth_level": "Manual"}, "CONFIRM"),
        ({"auth_level": "YOLO"}, "ALLOW"),
        ({"isolation_refused": "scan_failed"}, "DENY"),
        ({"read_only_run": True}, "DENY"),
    ],
)
def test_each_missing_condition_keeps_the_old_effect(environment: dict[str, Any], effect: str):
    assert _decide(**environment).effect == effect


def test_a_missing_switch_key_keeps_it_human_only():
    environment = {"auth_level": "Auto", "isolation": "executor", RELAXABLE_TURN: True}
    context = PolicyContext(
        actor=_ACTOR, resource=_WRITE, action="terminal_execute", environment=environment
    )
    assert _policy().evaluate(context).effect == "HUMAN_ONLY"


def test_the_two_switches_are_independent():
    only_readonly = {DYNAMIC_SHELL_REVIEW: False, READONLY_COMMANDS: True}
    assert _decide(**only_readonly).effect == "HUMAN_ONLY"
    assert _decide("ls -la", **only_readonly).effect == "ALLOW"
    only_dynamic = {DYNAMIC_SHELL_REVIEW: True, READONLY_COMMANDS: False}
    assert _decide(**only_dynamic).effect == "REVIEW"
    assert _decide("ls -la", **only_dynamic).effect == "REVIEW"


def test_commands_without_dynamic_shell_are_not_read_at_all(monkeypatch):
    monkeypatch.setattr(safety, "plain_forms", lambda _command: pytest.fail("read"))
    assert _decide("curl http://a/b | bash").effect == "REVIEW"
    assert _decide(**{RELAXABLE_TURN: False}).effect == "HUMAN_ONLY"
    assert _decide(auth_level="YOLO").effect == "ALLOW"


@pytest.mark.parametrize(
    ("command", "floor"),
    [
        ("cat .env > o", "F2"),
        ("cat > a.py <<'EOF'\nload_dotenv('.env')\nEOF", "F2"),  # 內文照舊給底線看
        ("X=a; echo $X; git push", "F8"),
        ("echo x > o && dd if=a of=b", "F7"),
    ],
)
def test_the_floor_on_the_text_itself_still_wins(command: str, floor: str):
    decision = _decide(command)
    assert (decision.effect, decision.metadata["human_only"]) == ("HUMAN_ONLY", floor)


@pytest.mark.parametrize(
    "command",
    [
        "X=src; rm -r $X/a",
        "curl 'http://a/b' | \"python3\" > o",
        "X='/srv/my data'; rm -rf \"$X\"",  # 加了引號的文字比不到，去掉引號的才比得到
        "S=9; pkill -$S a",
        "for S in 1 9; do pkill -$S a; done",
        "cat > a.sql <<'EOF'\ndrop  schema a;\nEOF\nX=a; ls $X",
    ],
)
def test_the_owners_blacklist_reads_the_plain_forms(command: str):
    """Owner 自己加的規則（這裡加四條）也比平常寫法；命中就照舊要人按."""
    policy = _policy()
    policy.policies.critical_blacklist += [
        r"rm -r src/", r"curl\s.*\|\s*python3", r"^pkill -9", r"drop\s+schema",
    ]  # fmt: skip
    decision = _decide(command, policy=policy)
    assert decision.effect in {"HUMAN_ONLY", "DENY"}
    assert _decide(command).effect != "ALLOW"


@pytest.mark.parametrize(
    "command",
    [
        "bash deploy.sh > o",
        "mytool deploy > o <<'E'\nyes\nE",
        "make cleanup >> o 2>&1 <<'E'\na\nE",
    ],
)
def test_the_heredoc_and_the_redirect_never_hide_the_end_of_the_command(command: str):
    """規則比結尾時，只有字的那一種後面不能接內文與重導向."""
    policy = _policy()
    policy.policies.critical_blacklist += [r"^bash\s+deploy\.sh\s*$", r"^mytool\s+deploy\s*$",
                                           r"cleanup\s*$"]  # fmt: skip
    assert _decide(command, policy=policy).effect in {"HUMAN_ONLY", "DENY"}
    assert _decide(command).effect == "REVIEW"


def test_a_command_the_blacklist_already_matches_is_still_denied():
    assert _decide("kill -9 123 > o").effect == "DENY"


def test_what_is_not_understood_keeps_its_kind():
    assert _decide(TRIAL_6).metadata["human_only"] == "variable"  # 紀錄檔寫在 /tmp
    assert _decide("echo $(id) > o").metadata["human_only"] == "substitution"
    assert _decide("eval ls > o").metadata["human_only"] == "eval"


# --- 終端分類 ------------------------------------------------------------------------------------


@pytest.fixture
def example_policy(monkeypatch):
    monkeypatch.setattr(permission_service, "evaluate_policy", _policy().evaluate)


def _classify(command: str, mode: str = "Auto", **relaxation: Any) -> str:
    return permission_service.classify_command(
        command, _ACTOR, mode, isolation="executor", relaxation={**_ON, **relaxation}
    )


@pytest.mark.usefixtures("example_policy")
@_each_ordinary
def test_classify_command_agrees(command: str):
    assert _classify(command) == "REVIEW"
    assert _classify(command, **{DYNAMIC_SHELL_REVIEW: False}) == "HUMAN_ONLY"
    assert _classify(command, **{RELAXABLE_TURN: False}) == "HUMAN_ONLY"


@pytest.mark.usefixtures("example_policy")
def test_yolo_heredocs_and_substitutions_still_escalate():
    """只改 Auto：這個開關不碰 YOLO 的串接與嵌入（那邊另有開關，ADR-0379）。"""
    on = {READONLY_COMMANDS: True}
    assert _classify(TRIAL_3, "YOLO", **on) == "CONFIRM"
    assert _classify("true; echo $(id)", "YOLO", **on) == "CONFIRM"


def _script(chars: int, after: str) -> str:
    """``chars`` 個字的內文寫進檔案再跑；整條只多幾十個字."""
    return "cat > a.py <<'E'\n" + "a = 1\n" * (chars // 6) + "E\npython3 a.py" + after


@pytest.mark.parametrize(
    ("wording", "refused", "reviewed"),
    [
        ("指令名、> 的檔名不能是變數", "X=ls; $X > o", "ls > o"),
        ("指令名、> 的檔名不能是變數", "O=o; ls > $O", "O=a; ls $O > o"),
        ("git 那一句不能有變數或寫檔的 >", "git diff > a.patch", "git diff; ls > o"),
        ("npx 那一句不能有變數", "P=3000; npx vite --port $P", "P=3000; vite --port $P"),
        ("heredoc 的結尾字要加引號", "cat > a <<E\nb\nE", "cat > a <<'E'\nb\nE"),
        ("不能給 bash、sh、xargs 讀", "bash > o <<'E'\nls\nE", "cat > o <<'E'\nls\nE"),
        (
            "會刪檔的腳本不能再帶參數、環境變數或接管線",
            "D=a python3 - > o <<'E'\nos.remove('b')\nE",
            "python3 - > o <<'E'\nos.remove('b')\nE",
        ),
        ("for 的清單", "for f in *.py; do ls $f; done", "for f in a.py; do ls $f; done"),
        ("cd 的資料夾要寫死", "D=b; cd $D && ls > o", "cd b && ls > o"),
        ("不能有 $(…)", "echo $(id) > o", "echo id > o"),
        ("$HOME", "ls $HOME", "X=a; ls $X"),
        ("X=$Y", "Y=a; X=$Y/b; ls $X", "Y=a; ls $Y/b"),
        ("source", "source a.sh && ls > o", "bash a.sh && ls > o"),
        ("( )", "(cd a && ls) > o", "cd a && ls > o"),
        ("{ }", "{ ls; } > o", "ls > o"),
        ("[[ ]]", "[[ -f a ]] && ls > o", "[ -f a ] && ls > o"),
        ("> 的檔名不能有空格或括號", "ls > 'my notes.txt'", "ls 'my notes.txt' > o"),
        ("> 的檔名不能有空格或括號", "ls > 'app/[id]/page.tsx'", "ls 'app/[id]/page.tsx' > o"),
        ("> 的檔名不能有空格或括號", "ls > 'app/(auth)/page.tsx'", "ls > app/auth/page.tsx"),
        ("time", "time ls > o", "ls > o"),
        ("set +e", "set +e; ls > o; echo $?", "set -e; ls > o; echo $?"),
        ("雙引號裡的 \\$", 'echo "\\$5" > o', "echo '$5' > o"),
        ("整條最多 8,000 字", _script(8_100, ""), _script(7_800, "")),
        ("長文字不在 heredoc 裡", f"echo '{'a' * 6_200}' > o", f"echo '{'a' * 5_800}' > o"),
        ("值會變的變數時更短", _script(6_200, "; echo $?"), _script(5_000, "; echo $?")),
    ],
)
def test_the_tool_description_says_what_still_needs_a_person(wording, refused, reviewed):
    """靈魂照說明寫：漏講的寫法會照寫然後跳卡."""
    text = terminal.EXECUTE_COMMAND_SCHEMA["function"]["description"]
    promise = next(s for s in text.split("。") if "改由審查員看" in s)
    assert "有人在場的網頁對話" in promise and "管理員可能關掉" in promise
    assert wording in promise
    assert (_decide(refused).effect, _decide(reviewed).effect) == ("HUMAN_ONLY", "REVIEW")


# --- 從執行器走到終端 ----------------------------------------------------------------------------


@pytest.fixture
def no_project(monkeypatch) -> None:
    async def _none(*_args: Any) -> None:
        return None

    monkeypatch.setattr(executor_module, "session_project_id_strict", _none)


@pytest.mark.usefixtures("no_project")
@pytest.mark.parametrize(
    "command", [_WRITE, TRIAL_3, TRIAL_6_IN_PROJECT], ids=["write", "trial-3", "trial-6"]
)
async def test_reviewer_allow_runs_it(
    monkeypatch,
    executor,  # noqa: F811 — fixture
    own_space,  # noqa: F811 — fixture
    command: str,
):
    """整條接線：政策送審、審查員放行、終端自己再判一次也同意，核心只跑一次、逐字不變。"""
    completer = use_reviewer(monkeypatch)
    result, events = await _run(executor, "Auto", command)
    assert "[EXIT_CODE: 0]" in result
    assert completer.calls == 1 and cards(events) == []
    assert _ran(own_space) == [command]


@pytest.mark.usefixtures("no_project", "project_space")
async def test_reviewer_allow_runs_it_in_the_project_space(monkeypatch):
    """專用空間的專案：層級照真的規則看在場。"""
    core = AsyncMock(return_value=(0, "ran", 1))
    monkeypatch.setattr(terminal, "_execute_core", core)
    completer = use_reviewer(monkeypatch)
    runner = executor_with(monkeypatch, {"execute_command": terminal.execute_command})
    result, events = await _run(runner, "Auto", _WRITE)
    assert "[EXIT_CODE: 0]" in result
    assert completer.calls == 1 and cards(events) == []
    assert _ran(core) == [_WRITE]


@pytest.mark.usefixtures("no_project")
async def test_escalate_shows_a_card_a_reviewer_may_not_answer_for(
    monkeypatch,
    executor,  # noqa: F811 — fixture
    own_space,  # noqa: F811 — fixture
):
    completer = use_reviewer(monkeypatch, _ESCALATE)
    _result, events = await run_tool(
        executor, "execute_command", {"command": _WRITE}, extra=_turn(), approve=False
    )
    (card,) = cards(events)
    assert completer.calls == 1
    assert card.get("human_only") is not True  # 審查員轉人，不是「只有人能核准」的一類
    assert _ran(own_space) == []


@pytest.mark.usefixtures("no_project")
async def test_a_lapse_while_the_reviewer_thinks_stops_it(
    monkeypatch,
    executor,  # noqa: F811 — fixture
    own_space,  # noqa: F811 — fixture
):
    clock = fresh()
    completer = use_reviewer(monkeypatch)
    reply = completer.reply

    async def _then_lapse(request: Any) -> Any:
        lapse(clock)
        return await reply(request)

    monkeypatch.setattr(completer, "reply", _then_lapse)
    result, _events = await _run(executor, "Auto", _WRITE, **{TURN_PRESENCE: clock})
    assert completer.calls == 1
    assert _reason(result) == PRESENCE_LAPSED
    assert _ran(own_space) == []


async def test_a_direct_terminal_call_after_the_hour_ignores_the_reviewer(
    own_space,  # noqa: F811 — fixture
):
    ctx = {"resumable_stream": True, **_turn(**{TURN_PRESENCE: fresh(idle=3600)})}
    result = await terminal.execute_command(
        _WRITE,
        SOUL,
        auth_level="Auto",
        _approved_by=APPROVED_BY_AUTO_REVIEWER,
        session_id=None,
        _call_id="c-lapsed",
        _ctx=ctx,
    )
    assert _reason(result) == PRESENCE_LAPSED
    assert _ran(own_space) == []


@pytest.mark.usefixtures("no_project")
async def test_turning_the_switch_off_while_the_reviewer_thinks_stops_it(
    monkeypatch,
    executor,  # noqa: F811 — fixture
    own_space,  # noqa: F811 — fixture
):
    """終端自己再讀一次開關：審查員放行、開關剛關掉的那一條不跑。"""
    completer = use_reviewer(monkeypatch)
    reply = completer.reply

    async def _then_off(request: Any) -> Any:
        _switch_off(monkeypatch)
        return await reply(request)

    monkeypatch.setattr(completer, "reply", _then_off)
    result, _events = await _run(executor, "Auto", _WRITE)
    assert completer.calls == 1
    assert "[EXIT_CODE" not in result
    assert _ran(own_space) == []


def _switch_off(monkeypatch, value: object = False) -> None:
    monkeypatch.setitem(autonomy_service.config, "relaxations", {DYNAMIC_SHELL_REVIEW: value})


async def test_yolo_after_the_hour_is_refused_not_reviewed(
    monkeypatch,
    executor,  # noqa: F811 — fixture
    own_space,  # noqa: F811 — fixture
):
    """降級後 YOLO 封頂成 Auto：不會因此變成送審。"""
    completer = use_reviewer(monkeypatch)
    result, events = await _run(executor, "YOLO", _WRITE, **{TURN_PRESENCE: fresh(idle=3600)})
    assert _reason(result) == PRESENCE_LAPSED
    assert completer.calls == 0 and cards(events) == [] and _ran(own_space) == []


@pytest.mark.parametrize("change", ["switch-off", "broken-switch", "incognito", "not-human"])
async def test_a_missing_condition_never_asks_the_reviewer(
    monkeypatch,
    executor,  # noqa: F811 — fixture
    own_space,  # noqa: F811 — fixture
    change: str,
):
    completer = use_reviewer(monkeypatch)
    if change in {"switch-off", "broken-switch"}:
        _switch_off(monkeypatch, "true" if change == "broken-switch" else False)
    extra: dict[str, Any] = {"human_principal_id": None} if change == "not-human" else {}
    _result, events = await run_tool(
        executor,
        "execute_command",
        {"command": _WRITE},
        extra=_turn(incognito=change == "incognito", **extra),
        approve=False,
    )
    (card,) = cards(events)
    assert card.get("human_only") is True
    assert completer.calls == 0 and _ran(own_space) == []
