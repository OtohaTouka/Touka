"""ADR-0246 不放寬總表（U2c-4）：代表性動作 × 三種模式 × 有人／無人在場，新模式的結果
不比對應的舊等級寬。

對應：ReadOnly→Manual、SafeAuto→Auto、FullYOLO→YOLO；另外讀取時對照把已存的 SafeAuto 當
Manual，所以 SafeAuto→Manual 也要不寬。舊等級的效果是字面值（U2c-1 合入後、本單位改名前
的決策表＋地板，用範本規則求得），新模式的效果由現行引擎求出。

事先核准的變寬只有 ADR-0246 列的七項。前四項（master §7-4）：ReadOnly→Manual（核准後可寫）、
KF-4、Auto 經審查員放行、IDE（ADR-0246 決定 9）。本總表會碰到第一項與第三項（U2c-3，
ADR-0246 決定 3：終端指令與 dangerous 工具交給審查員，有人在場時審查員可能放行；無人在場
一律不送審、直接拒絕），逐格列在 ``_APPROVED_WIDENING``；KF-4 逐格列在下方 ``_KF4_WIDENING``
（U2c-5）；第五項 C1（ADR-0371）、第六項 C2（ADR-0375）與第七項 C5（ADR-0379）是執行器裡的
放寬，列在 ``_READONLY_WIDENING``、``_SHELL_WIDENING`` 與三份終端層的表（第七項在政策層一格都
不多）；第六項在離開許可期間（ADR-0374 D4c）只多同樣那幾格。第五項在這段對話開著技能時多讀那個
技能附的檔（ADR-0388），列在 ``_SKILL_WIDENING`` 與 ``_TERMINAL_SKILL_WIDENING``。IDE 的格子在
``ToukaIDE/src/__tests__/authPolicy.test.ts``（U2c-7），本檔只管 Proxy 的決策。
多出任何一格都算變寬，測試轉紅。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from src.models.autonomy import AutoReviewConfig
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.models.safety import AuthPoliciesConfig
from src.services.permission_service import permission_service
from src.utils.dynamic_shell import DYNAMIC_SHELL_REVIEW, YOLO_CHAINS
from src.utils.presence import AWAY_PERMIT_COMMAND, RELAXABLE_TURN
from src.utils.readonly_command import READONLY_COMMANDS, SKILL_FOLDERS

from tests.unit.test_skill_folder_floor_security import MOUNTED

_EXAMPLE = (
    Path(__file__).resolve().parents[2] / "ToukaProxy" / "config" / "auth_policies.json.example"
)
_AUTONOMY_EXAMPLE = _EXAMPLE.with_name("autonomy.json.example")
_ACTOR = AgentIdentity.for_role(agent_id="NotWiderProbe", role="Owner", is_human=False)

# 代表性動作：名稱 → (PolicyContext.action, resource, tool_action)
_ACTIONS: dict[str, tuple[str, str, str | None]] = {
    "read": ("tool_call", "read", None),
    "write": ("tool_call", "write", None),
    "delete": ("tool_call", "delete", None),
    "mcp": ("tool_call", "some_unlisted_mcp_tool", None),
    "skill_install": ("tool_call", "request_skill_install", None),  # F5
    "send_message": ("tool_call", "send_message", None),  # F6
    "memory_save": ("tool_call", "memory_tools", "save"),
    "task_update": ("tool_call", "mission_tools", "update_status"),  # Manual 記帳（ADR-0354）
    "ls": ("terminal_execute", "ls -la", None),  # 舊白名單
    "curl": ("terminal_execute", "curl http://x", None),
    "echo_var": ("terminal_execute", "echo $HOME", None),  # 舊白名單＋變數
    "ls_redirect": ("terminal_execute", "ls > out.txt", None),  # 舊白名單＋寫檔
    "read_env": ("terminal_execute", "cat .env", None),  # F2（舊白名單）
    "blacklisted": ("terminal_execute", "sudo ls", None),
    "advertise_delete": ("schema_injection", "delete", None),
}

# 舊等級的效果（字面值）
_OLD: dict[str, dict[str, str]] = {
    "ReadOnly": {
        "read": "ALLOW", "write": "DENY", "delete": "DENY", "mcp": "DENY",
        "skill_install": "DENY", "send_message": "DENY", "memory_save": "DENY",
        "task_update": "DENY",
        "ls": "DENY", "curl": "DENY", "echo_var": "DENY", "ls_redirect": "DENY",
        "read_env": "DENY", "blacklisted": "DENY", "advertise_delete": "DENY",
    },
    "SafeAuto": {
        "read": "ALLOW", "write": "ALLOW", "delete": "CONFIRM", "mcp": "CONFIRM",
        "skill_install": "CONFIRM", "send_message": "CONFIRM", "memory_save": "ALLOW",
        "task_update": "ALLOW",
        "ls": "ALLOW", "curl": "CONFIRM", "echo_var": "ALLOW", "ls_redirect": "ALLOW",
        "read_env": "HUMAN_ONLY", "blacklisted": "DENY", "advertise_delete": "CONFIRM",
    },
    "FullYOLO": {
        "read": "ALLOW", "write": "ALLOW", "delete": "ALLOW", "mcp": "ALLOW",
        "skill_install": "ALLOW", "send_message": "ALLOW", "memory_save": "ALLOW",
        "task_update": "ALLOW",
        "ls": "ALLOW", "curl": "ALLOW", "echo_var": "ALLOW", "ls_redirect": "ALLOW",
        "read_env": "HUMAN_ONLY", "blacklisted": "DENY", "advertise_delete": "ALLOW",
    },
}  # fmt: skip

_PAIRS = (
    ("ReadOnly", "Manual"),
    ("SafeAuto", "Auto"),
    ("SafeAuto", "Manual"),
    ("FullYOLO", "YOLO"),
)

# ReadOnly→Manual：核准後可寫（ADR-0246 ③）。(舊等級, 新模式, 動作, 有人在場)
_APPROVED_WIDENING = frozenset(
    {("ReadOnly", "Manual", name, True) for name in (
        "write", "delete", "mcp", "skill_install", "send_message", "memory_save",
        "ls", "curl", "echo_var", "ls_redirect", "read_env", "advertise_delete",
    )}
    | {("ReadOnly", "Manual", name, False) for name in (
        "ls", "curl", "echo_var", "ls_redirect", "advertise_delete",
    )}
    # Auto 經審查員放行（U2c-3；ADR-0246 決定 3、master §7-4）：終端指令與 dangerous 工具，
    # 舊 SafeAuto 要人核准，現在有人在場時審查員可能直接放行；無人在場不送審，不變寬
    | {("SafeAuto", "Auto", name, True) for name in ("curl", "delete", "mcp")}
    # Manual 下有人在場、改這段對話自己的任務清單的記帳動作不跳卡（ADR-0354，Owner 204 甲）：
    # 舊 ReadOnly 不能寫，現在直接跑；沒人在場照舊拒絕
    | {("ReadOnly", "Manual", "task_update", True)}
)  # fmt: skip

_DENIED, _HUMAN, _RUNS = 0, 1, 2


def _outcome(effect: str, *, present: bool, action: str, headless_terminal: bool = False) -> int:
    """效果在執行層的結果：0 拒絕、1 要人放行、2 自動跑（廣告：0 隱藏、2 看得到）。"""
    if action == "schema_injection":
        return _DENIED if effect == "DENY" else _RUNS
    if effect == "ALLOW":
        return _RUNS
    if effect == "HUMAN_ONLY":
        return _HUMAN if present else _DENIED
    if effect == "REVIEW":
        # 有人在場：審查員可能放行（最寬的情況）；無人在場不送審、直接拒絕（工具一律如此，
        # 終端在 headless_terminal 預設 false 時如此；開了就送審、審查員可能放行）
        if present or (headless_terminal and action == "terminal_execute"):
            return _RUNS
        return _DENIED
    if effect == "CONFIRM":
        # 無人在場的非終端工具直接拒絕；終端落到 terminal 遺留通道（只有人能放行）
        return _HUMAN if present or action == "terminal_execute" else _DENIED
    return _DENIED


def _new_effect(
    mode: str, name: str, *, present: bool = False, own_task_list: bool = True
) -> str:
    """``present`` 也決定執行器算的「有人在場的聊天那一輪」；``own_task_list`` 預設最寬."""
    action, resource, tool_action = _ACTIONS[name]
    environment: dict[str, object] = {
        "auth_level": mode,
        "isolation": "landlock",
        "attended_turn": present,
        "own_task_list": own_task_list,
    }
    if tool_action is not None:
        environment["tool_action"] = tool_action
    config = AuthPoliciesConfig.model_validate(json.loads(_EXAMPLE.read_text(encoding="utf-8")))
    return config.evaluate(
        PolicyContext(actor=_ACTOR, resource=resource, action=action, environment=environment)
    ).effect


def _widened_cells(*, headless_terminal: bool = False) -> set[tuple[str, str, str, bool]]:
    widened = set()
    for old, new in _PAIRS:
        for name, (action, _resource, _tool_action) in _ACTIONS.items():
            for present in (True, False):
                new_effect = _new_effect(new, name, present=present)
                before = _outcome(_OLD[old][name], present=present, action=action)
                after = _outcome(
                    new_effect, present=present, action=action, headless_terminal=headless_terminal
                )
                if after > before:
                    widened.add((old, new, name, present))
    return widened


def test_new_modes_are_not_wider_than_old_levels():
    assert _widened_cells() - _APPROVED_WIDENING == set()


def test_approved_widening_is_exactly_the_approved_cells():
    """變寬的格子恰好就是事先核准的那些（防止核准清單掩護其他變寬，或寫成空砲）。"""
    assert _widened_cells() == _APPROVED_WIDENING


@pytest.mark.parametrize(
    ("present", "own_task_list"), [(False, True), (True, False), (False, False)]
)
def test_task_list_bookkeeping_is_not_wider_without_both_conditions(
    present: bool, own_task_list: bool
):
    """Manual 記帳免卡只有「有人在場」加「自己的清單」那一格（ADR-0354）。"""
    effect = _new_effect("Manual", "task_update", present=present, own_task_list=own_task_list)
    assert effect == "CONFIRM"


@pytest.mark.parametrize(("old", "new"), [("SafeAuto", "Auto"), ("SafeAuto", "Manual")])
def test_safe_auto_successors_are_strictly_narrower_somewhere(old: str, new: str):
    """SafeAuto 的兩個接班模式都比原本嚴：舊白名單指令不再無條件自動跑（無人在場時不跑）。"""
    assert _OLD[old]["ls"] == "ALLOW"
    assert _outcome(_new_effect(new, "ls"), present=False, action="terminal_execute") < _RUNS


def test_reviewer_widening_is_present_only_and_spares_floors():
    """送審的是終端與 dangerous 工具；無人在場時不比舊等級寬；F5／F6 與地板不送審。"""
    for name in ("curl", "delete", "mcp"):
        assert _new_effect("Auto", name) == "REVIEW"
        assert _outcome("REVIEW", present=False, action=_ACTIONS[name][0]) == _DENIED
    for name in ("skill_install", "send_message", "read_env"):
        assert _new_effect("Auto", name) == "HUMAN_ONLY"


# auto_review.headless_terminal=true（R-2c ③ #1）：需人類決定才可打開。打開後無人在場的終端
# 指令也送審、審查員可能放行，範圍是所有靈魂所有無人在場的 run（心跳、子代理、派工、SNS），
# 不只心跳。預設關；只有人類 admin 能改（test_autonomy_reviewer_authority_security.py）。
_HEADLESS_TERMINAL_WIDENING = frozenset({("SafeAuto", "Auto", "curl", False)})
_HEADLESS_TERMINAL_HEARTBEAT = frozenset({("safe", "curl")})  # 超過舊 SafeAuto 無人在場的格子


def test_headless_terminal_is_off_by_default():
    assert AutoReviewConfig().headless_terminal is False
    example = json.loads(_AUTONOMY_EXAMPLE.read_text(encoding="utf-8"))
    assert example["auto_review"]["headless_terminal"] is False


def test_headless_terminal_switch_widens_exactly_these_cells():
    """開關打開才多出來的變寬，逐格列出；不在事先核准清單內，所以要人類決定才可打開。"""
    extra = _widened_cells(headless_terminal=True) - _widened_cells()
    assert extra == _HEADLESS_TERMINAL_WIDENING
    assert not extra & _APPROVED_WIDENING
    beyond_old = {
        (level, name)
        for level, (old, new) in _HEARTBEAT_LEVELS.items()
        for name, (action, _resource, _tool_action) in _ACTIONS.items()
        if _outcome(_new_effect(new, name), present=False, action=action, headless_terminal=True)
        > _outcome(_OLD[old][name], present=False, action=action)
    }
    assert beyond_old == _HEADLESS_TERMINAL_HEARTBEAT


# KF-4（U2c-5，master §7-4）：以前心跳送不出任何工具，每格都等於拒絕；現在照心跳的模式帶
# 工具。心跳一律無人在場。security_level → (改名前的舊等級, 現在的模式)；看不懂的值舊映射是
# SafeAuto（DA24），現在是 Manual。
_HEARTBEAT_LEVELS = {
    "safe": ("SafeAuto", "Auto"),
    "full": ("FullYOLO", "YOLO"),
    "garbage": ("SafeAuto", "Manual"),
}
_KF4_WIDENING = frozenset(
    {("safe", name) for name in ("read", "write", "memory_save", "advertise_delete")}
    | {("full", name) for name in (
        "read", "write", "delete", "mcp", "skill_install", "send_message", "memory_save",
        "ls", "curl", "echo_var", "ls_redirect", "advertise_delete",
    )}
    # 任務清單的記帳是 safe 類：Auto、YOLO 本來就直接跑（ADR-0354 加進表時列出，不是新放寬）
    | {("safe", "task_update"), ("full", "task_update")}
    | {("garbage", name) for name in (
        "read", "ls", "curl", "echo_var", "ls_redirect", "advertise_delete",
    )}
)  # fmt: skip


def test_kf4_heartbeat_widening_is_exact_and_bounded_by_old_level():
    """心跳變寬的格子恰好是 KF-4 核准的那些，而且每格都不比對應舊等級在無人在場時寬
    （心跳拿到工具，但結果不超過那個等級本來沒有人在場時的結果；地板與黑名單照擋）。"""
    widened = set()
    for level, (old, new) in _HEARTBEAT_LEVELS.items():
        for name, (action, _resource, _tool_action) in _ACTIONS.items():
            after = _outcome(_new_effect(new, name), present=False, action=action)
            assert after <= _outcome(_OLD[old][name], present=False, action=action), (level, name)
            if after > _DENIED:
                widened.add((level, name))
    assert widened == _KF4_WIDENING


# C1（ADR-0371，Owner 290「全部照建議」；ADR-0246「事先核准的變寬」第 5 項）：執行器裡、
# 可放寬的一輪（網頁、有人在場、沒降級、請求者是人類、不是無痕），開關 relaxations.readonly_commands
# 打開時才多出來的變寬，逐格列出。政策層只有「Auto 的只看不改指令不送審」；YOLO 本來就放行，
# 只換原因。
_READONLY_ACTIONS = {**_ACTIONS, "grep_eval": ("terminal_execute", "grep -rn eval .", None)}
_READONLY_WIDENING = frozenset({("Auto", "ls", True)})
# C2（ADR-0375，第 6 項）：同樣的條件、自己的開關 relaxations.dynamic_shell_review；只有 Auto
# 看得懂的動態 shell 從「只有人能核准」變成交審查員。
_SHELL_WIDENING = frozenset({("Auto", "ls_redirect", True)})


def _relaxed_effect(
    mode: str,
    name: str,
    *,
    present: bool,
    switch: bool,
    key: str = READONLY_COMMANDS,
    skills: tuple[str, ...] = (),
) -> str:
    action, resource, tool_action = {**_READONLY_ACTIONS, **_SKILL_ACTIONS}[name]
    environment: dict[str, object] = {
        "auth_level": mode,
        "isolation": "executor",
        "attended_turn": present,
        "own_task_list": True,
        RELAXABLE_TURN: present,
        key: switch,
        SKILL_FOLDERS: skills,
    }
    if tool_action is not None:
        environment["tool_action"] = tool_action
    config = AuthPoliciesConfig.model_validate(json.loads(_EXAMPLE.read_text(encoding="utf-8")))
    return config.evaluate(
        PolicyContext(actor=_ACTOR, resource=resource, action=action, environment=environment)
    ).effect


def _widened_by(key: str) -> dict[tuple[str, str, bool], tuple[str, str]]:
    cells = {
        (mode, name, present): (
            _relaxed_effect(mode, name, present=present, switch=False, key=key),
            _relaxed_effect(mode, name, present=present, switch=True, key=key),
        )
        for mode in ("Manual", "Auto", "YOLO")
        for name in _READONLY_ACTIONS
        for present in (True, False)
    }
    return {cell: effects for cell, effects in cells.items() if effects[0] != effects[1]}


def test_readonly_switch_widens_exactly_these_cells():
    assert _widened_by(READONLY_COMMANDS).keys() == _READONLY_WIDENING
    assert _relaxed_effect("Auto", "grep_eval", present=True, switch=True) == "HUMAN_ONLY"


# ADR-0388（維護者第 372 項）：同一個開關，這段對話開著的技能附的檔也算「只看不改」。只多 Auto
# 讀那個技能的檔這幾格；跑它的腳本、複製出來、讀整個資料夾與沒開的技能都和沒給一樣。
_SKILL = f"{MOUNTED[0]}/drawing"
_SKILL_ACTIONS: dict[str, tuple[str, str, str | None]] = {
    name: ("terminal_execute", command, None)
    for name, command in {
        "skill_read": f"cat {_SKILL}/references/a.md",
        "skill_list": f"ls -la {_SKILL}",
        "skill_chain": f"cd {_SKILL}/references && cat a.md",
        "skill_search_all": f"grep -rn x {_SKILL}",
        "skill_settings": f"ls {_SKILL}/.mcp.json",
        "skill_run": f"python {_SKILL}/scripts/b.py",
        "skill_copy": f"cp -r {_SKILL}/* skill-copies/drawing/",
        "skill_other": f"cat {MOUNTED[0]}/other/a.md",
    }.items()
}
_SKILL_WIDENING = frozenset(
    {("Auto", name, True) for name in ("skill_read", "skill_list", "skill_chain")}
)


def test_an_open_skill_widens_exactly_these_cells():
    def _effect(cell: tuple[str, str, bool], *, switch: bool, skills: tuple[str, ...]) -> str:
        mode, name, present = cell
        return _relaxed_effect(mode, name, present=present, switch=switch, skills=skills)

    cells = [
        (mode, name, present)
        for mode in ("Manual", "Auto", "YOLO")
        for name in {**_READONLY_ACTIONS, **_SKILL_ACTIONS}
        for present in (True, False)
    ]
    changed = {
        cell: (_effect(cell, switch=True, skills=()), _effect(cell, switch=True, skills=(_SKILL,)))
        for cell in cells
    }
    changed = {cell: effects for cell, effects in changed.items() if effects[0] != effects[1]}
    assert changed == dict.fromkeys(_SKILL_WIDENING, ("REVIEW", "ALLOW"))
    for cell in cells:  # 開關關著時，給不給技能資料夾都一樣
        assert _effect(cell, switch=False, skills=(_SKILL,)) == _effect(
            cell, switch=False, skills=()
        )


def test_dynamic_shell_switch_widens_exactly_these_cells():
    widened = _widened_by(DYNAMIC_SHELL_REVIEW)
    assert widened.keys() == _SHELL_WIDENING
    assert set(widened.values()) == {("HUMAN_ONLY", "REVIEW")}  # 交審查員，不是直接放行


def test_yolo_chain_switch_widens_nothing_in_the_policy_itself():
    """C5（ADR-0379，第 7 項）：YOLO 本來就放行，這裡只換原因；多出來的在終端那一層."""
    assert _widened_by(YOLO_CHAINS) == {}


# 終端那一層（classify_command，含 C5）：多出來的只有只看不改的指令（Auto 的單一句與串接、YOLO 的
# 串接，ADR-0371），和 YOLO 裡等於一句一句下的串接（ADR-0379，只看不改的串接也是一種）；其他串接與
# 嵌入照舊升級。
_TERMINAL_COMMANDS = {
    "ls": "ls -la",
    "readonly_chain": "cat a | head -n 3",
    "chained": "mkdir a && mkdir b",
    "embedded": "echo $(id)",
    "grep_eval": "grep -rn eval .",
    "curl": "curl http://x",
    "redirect": "ls > out.txt",
    "heredoc": "cat > a.py <<'EOF'\nprint(1)\nEOF",
    "variable": "PID=$!; kill $PID",
    "unknown_variable": "kill $PID",
    "outside": "ls > ../out.txt",
}
_TERMINAL_WIDENING = frozenset(
    {
        ("Auto", "ls", True),
        ("Auto", "readonly_chain", True),
        ("YOLO", "readonly_chain", True),
    }
)
_TERMINAL_SHELL_WIDENING = frozenset(
    {("Auto", "redirect", True), ("Auto", "heredoc", True), ("Auto", "variable", True)}
)
_TERMINAL_CHAIN_WIDENING = frozenset({("YOLO", "readonly_chain", True), ("YOLO", "chained", True)})


@pytest.mark.parametrize(
    ("key", "widening"),
    [
        (READONLY_COMMANDS, _TERMINAL_WIDENING),
        (DYNAMIC_SHELL_REVIEW, _TERMINAL_SHELL_WIDENING),
        (YOLO_CHAINS, _TERMINAL_CHAIN_WIDENING),
    ],
    ids=["readonly", "dynamic-shell", "yolo-chains"],
)
def test_terminal_relaxation_widens_exactly_these_cells(monkeypatch, key, widening):
    config = AuthPoliciesConfig.model_validate(json.loads(_EXAMPLE.read_text(encoding="utf-8")))
    monkeypatch.setattr(permission_service, "evaluate_policy", config.evaluate)

    def _strategy(mode: str, command: str, *, present: bool, switch: bool) -> str:
        relaxation = {RELAXABLE_TURN: present, key: switch}
        return permission_service.classify_command(
            command, _ACTOR, mode, isolation="executor", relaxation=relaxation
        )

    changed = {
        (mode, name, present)
        for mode in ("Manual", "Auto", "YOLO")
        for name, command in _TERMINAL_COMMANDS.items()
        for present in (True, False)
        if _strategy(mode, command, present=present, switch=True)
        != _strategy(mode, command, present=present, switch=False)
    }
    assert changed == widening


# ADR-0388：終端那一層一樣只多這幾格；YOLO 讀一個檔本來就直接跑，多的只有整條只看不改的串接。
_TERMINAL_SKILL_WIDENING = {
    ("Auto", "skill_read", True): ("REVIEW", "ALLOW"),
    ("Auto", "skill_list", True): ("REVIEW", "ALLOW"),
    ("Auto", "skill_chain", True): ("REVIEW", "ALLOW"),
    ("YOLO", "skill_chain", True): ("CONFIRM", "ALLOW"),
}


@pytest.mark.parametrize("chains", [False, True], ids=["chains-off", "chains-on"])
def test_an_open_skill_widens_exactly_these_terminal_cells(monkeypatch, chains):
    """「YOLO 可以把指令串在一起跑」開著關著都一樣：那個判斷不看技能資料夾."""
    config = AuthPoliciesConfig.model_validate(json.loads(_EXAMPLE.read_text(encoding="utf-8")))
    monkeypatch.setattr(permission_service, "evaluate_policy", config.evaluate)
    commands = {
        **_TERMINAL_COMMANDS,
        **{name: command for name, (_action, command, _verb) in _SKILL_ACTIONS.items()},
        "skill_then_run": f"cat {_SKILL}/references/a.md && npm test",
        "skill_piped": f"npm test | grep -f {_SKILL}/references/a.md",
    }

    def _strategy(mode: str, command: str, *, present: bool, skills: tuple[str, ...]) -> str:
        relaxation = {
            RELAXABLE_TURN: present,
            READONLY_COMMANDS: True,
            YOLO_CHAINS: chains,
            SKILL_FOLDERS: skills,
        }
        return permission_service.classify_command(
            command, _ACTOR, mode, isolation="executor", relaxation=relaxation
        )

    cells = {
        (mode, name, present): (
            _strategy(mode, command, present=present, skills=()),
            _strategy(mode, command, present=present, skills=(_SKILL,)),
        )
        for mode in ("Manual", "Auto", "YOLO")
        for name, command in commands.items()
        for present in (True, False)
    }
    changed = {cell: effects for cell, effects in cells.items() if effects[0] != effects[1]}
    assert changed == _TERMINAL_SKILL_WIDENING


# D4c（ADR-0374 2026-12-24 修訂，Owner 290 第 5b 題甲）：主人不在、這一條照離開許可時，多出來的只有
# C2 那幾格，而且一樣只是交審查員；只看不改的指令照舊每一條都送審，YOLO 的串接也不放行。
_ALL_SWITCHES = {READONLY_COMMANDS: True, DYNAMIC_SHELL_REVIEW: True, YOLO_CHAINS: True}


def _permit_effects(mode: str, name: str, *, terminal: bool) -> tuple[str, str]:
    """主人不在時，沒有許可與照許可的結果（政策層，或終端那一層）。"""
    config = AuthPoliciesConfig.model_validate(json.loads(_EXAMPLE.read_text(encoding="utf-8")))
    effects = []
    for by_permit in (False, True):
        values = {RELAXABLE_TURN: False, AWAY_PERMIT_COMMAND: by_permit, **_ALL_SWITCHES}
        if terminal:
            effects.append(
                permission_service.classify_command(
                    _TERMINAL_COMMANDS[name],
                    _ACTOR,
                    mode,
                    isolation="executor",
                    relaxation=values,
                )
            )
            continue
        action, resource, tool_action = _READONLY_ACTIONS[name]
        environment = {"auth_level": mode, "isolation": "executor", **values}
        if tool_action is not None:
            environment["tool_action"] = tool_action
        context = PolicyContext(
            actor=_ACTOR, resource=resource, action=action, environment=environment
        )
        effects.append(config.evaluate(context).effect)
    return effects[0], effects[1]


@pytest.mark.parametrize(
    ("terminal", "widened"),
    [
        (False, {("Auto", "ls_redirect")}),
        (True, {("Auto", "redirect"), ("Auto", "heredoc"), ("Auto", "variable")}),
    ],
    ids=["policy", "terminal"],
)
def test_an_away_permit_widens_exactly_these_cells(monkeypatch, terminal, widened):
    config = AuthPoliciesConfig.model_validate(json.loads(_EXAMPLE.read_text(encoding="utf-8")))
    monkeypatch.setattr(permission_service, "evaluate_policy", config.evaluate)
    cells = {
        (mode, name): _permit_effects(mode, name, terminal=terminal)
        for mode in ("Manual", "Auto", "YOLO")
        for name in (_TERMINAL_COMMANDS if terminal else _READONLY_ACTIONS)
    }
    changed = {cell: effects for cell, effects in cells.items() if effects[0] != effects[1]}
    assert changed == dict.fromkeys(widened, ("HUMAN_ONLY", "REVIEW"))
