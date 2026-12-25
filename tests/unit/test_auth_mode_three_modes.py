"""ADR-0246 三模式（U2c-4）：舊值讀取時對照、模式授權純函式、Auto 決策、動態 shell 寫法、
safe_whitelist 退役、MCP MRTR 等級排序。

純函式／純模型測試：不碰 singleton、不寫磁碟；規則範本只讀 tracked ``.example``。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, get_args

import pytest
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.models.safety import AuthPoliciesConfig, SafetyRules
from src.protocols.manager import _stricter_auth_level
from src.utils.auth_mode import authorize_auth_mode, normalize_auth_mode
from src.utils.command_safety import DynamicShellKind, dynamic_shell_kind

if TYPE_CHECKING:
    from src.models.policy import PolicyDecision

_EXAMPLE = (
    Path(__file__).resolve().parents[2] / "ToukaProxy" / "config" / "auth_policies.json.example"
)
_ACTOR = AgentIdentity.for_role(agent_id="ModeProbe", role="Owner", is_human=False)


def _config(**policies_override: object) -> AuthPoliciesConfig:
    data = json.loads(_EXAMPLE.read_text(encoding="utf-8"))
    data["policies"].update(policies_override)
    return AuthPoliciesConfig.model_validate(data)


def _effect(
    level: str,
    resource: str,
    *,
    action: str = "tool_call",
    tool_action: str | None = None,
    config: AuthPoliciesConfig | None = None,
) -> str:
    return _decide(level, resource, action=action, tool_action=tool_action, config=config).effect


def _decide(
    level: str,
    resource: str,
    *,
    action: str = "tool_call",
    tool_action: str | None = None,
    config: AuthPoliciesConfig | None = None,
    isolation: str = "landlock",
) -> PolicyDecision:
    environment: dict[str, object] = {"auth_level": level, "isolation": isolation}
    if tool_action is not None:
        environment["tool_action"] = tool_action
    context = PolicyContext(actor=_ACTOR, resource=resource, action=action, environment=environment)
    return (config or _config()).evaluate(context)


# ── 讀取時對照（不遷移資料庫；存檔時自然寫新名稱）─────────────────────────────


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ("Manual", "Manual"),
        ("Auto", "Auto"),
        ("YOLO", "YOLO"),
        ("ReadOnly", "Manual"),
        ("SafeAuto", "Manual"),  # 不會悄悄開始送審、也不自己多做事（ADR-0246 ③）
        ("FullYOLO", "YOLO"),
        ("", "Manual"),
        ("yolo", "Manual"),
        ("GodMode", "Manual"),
        (None, "Manual"),
        (3, "Manual"),
    ],
)
def test_stored_mode_read_mapping(stored: object, expected: str):
    assert normalize_auth_mode(stored) == expected


# ── 模式授權：只有 admin 或該靈魂的擁有者能設 Auto／YOLO ─────────────────────


@pytest.mark.parametrize(
    ("requested", "is_admin", "owns_agent", "expected"),
    [
        ("Auto", False, False, "Manual"),
        ("YOLO", False, False, "Manual"),
        ("Auto", True, False, "Auto"),
        ("YOLO", True, False, "YOLO"),
        ("Auto", False, True, "Auto"),
        ("YOLO", False, True, "YOLO"),
        ("Manual", False, False, "Manual"),
    ],
)
def test_authorize_auth_mode(requested: str, is_admin: bool, owns_agent: bool, expected: str):
    assert authorize_auth_mode(requested, is_admin=is_admin, owns_agent=owns_agent) == expected


# ── 動態 shell 寫法（ADR-0246 決定 4：只有人能核准的那一半）─────────────────────────
# 認得的範圍不變。執行器裡、可放寬的一輪，看得懂的改交審查員（ADR-0375）：哪些看得懂在
# test_dynamic_shell_security.py，政策在 test_dynamic_shell_policy_security.py。


@pytest.mark.parametrize(
    "command",
    [
        "echo $HOME",
        "echo ${PATH}",
        "ls $(pwd)",
        "echo `id`",
        "echo %USERPROFILE%",
        "diff <(ls a) <(ls b)",
        "ls > out.txt",
        "ls >> log.txt",
        "pytest 2> err.txt",
        # 檔名只是以 nul、/dev/null 開頭：仍是寫進真的檔案（/dev/null 的例外要看到名字結尾）
        "ls > nul.txt",
        "dir >nul_backup.log",
        "echo x > /dev/nullified",
        "eval ls",
        "Invoke-Expression 'ls'",
        "iex 'ls'",
        "Write-Output $env:PATH",
        "powershell -enc ZQBjAGgAbwA=",
        "pwsh -NoProfile -EncodedCommand ZQBjAGgAbwA=",
        "powershell.exe -e ZQBjAGgAbwA=",
    ],
)
def test_dynamic_shell_syntax_detected(command: str):
    assert dynamic_shell_kind(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        "ls -la",
        "git status | head -5",  # 簡單管線：之後交給審查員
        "grep -r 'foo bar' *.py",  # 引號、萬用字元：之後交給審查員
        "pytest tests/ 2>&1",
        "ls > /dev/null",
        "dir > nul",
        "grep -e pattern file.txt",
        "python evaluate.py",
        "powershell -ExecutionPolicy Bypass -File build.ps1",
        "grep 'end$' notes.txt",
    ],
)
def test_plain_commands_are_not_dynamic(command: str):
    assert dynamic_shell_kind(command) is None


# 拆成幾類之前的整串寫法（第二批 A3）：拆開後認得的範圍必須一字不差
_OLD_DYNAMIC_SHELL = (
    r"\$[\w{(?$@*#!]"
    r"|%\w+%"
    r"|`"
    r"|[<>]\("
    r"|>(?!&|\s*(?:/dev/null|nul)(?:$|[\s;&|)]))"
    r"|(?:^|[\s;&|(])(?:eval|invoke-expression|iex)(?=$|[\s;&|)])"
    r"|\b(?:powershell|pwsh)(?:\.exe)?\b.*?\s[-/]{1,2}e(?:c|n[a-z]*)?(?=$|\s)"
)
_SAME_SCOPE_CORPUS = [
    "echo $HOME",
    "echo ${PATH}",
    "ls $(pwd)",
    "echo `id`",
    "echo %USERPROFILE%",
    "diff <(ls a) <(ls b)",
    "ls > out.txt",
    "ls >> log.txt",
    "pytest 2> err.txt",
    "eval ls",
    "Invoke-Expression 'ls'",
    "iex 'ls'",
    "Write-Output $env:PATH",
    "powershell -enc ZQ=",
    "pwsh -NoProfile -EncodedCommand ZQ=",
    "powershell.exe -e ZQ=",
    "ls -la",
    "git status | head -5",
    "grep -r 'foo bar' *.py",
    "pytest tests/ 2>&1",
    "ls > /dev/null",
    "dir > nul",
    "grep -e pattern file.txt",
    "python evaluate.py",
    "powershell -ExecutionPolicy Bypass -File build.ps1",
    "grep 'end$' notes.txt",
    "$(eval x)",
    "<(eval x)",
    "echo $x; powershell -enc ZQ=",
    "echo $?",
    "echo $@",
    "a>b",
    "cat <<'EOF' > f.py",
    "x >(tee log)",
    "echo 100%",
    "echo 50% off 20%",
    "ls > nul.txt",
    "dir >nul_backup.log",
    "echo x > /dev/nullified",
    "ls > nul; pwd",
    "ls > /dev/null)",
]


@pytest.mark.parametrize("command", _SAME_SCOPE_CORPUS)
def test_split_kinds_keep_the_same_scope(command: str):
    """拆成幾類之後，哪些指令算動態 shell 和拆之前完全一樣（不放寬也不收緊）。"""
    old = bool(re.search(_OLD_DYNAMIC_SHELL, command, re.IGNORECASE))
    assert (dynamic_shell_kind(command) is not None) is old


@pytest.mark.parametrize(
    ("command", "kind"),
    [
        ("eval ls", "eval"),
        ("iex 'ls'", "eval"),
        ("powershell -enc ZQ=", "eval"),
        ("$(eval x)", "eval"),  # eval 在替換裡面：仍算 eval
        ("<(eval x)", "eval"),
        ("echo `id`", "substitution"),
        ("ls $(pwd)", "substitution"),
        ("diff <(ls a) <(ls b)", "substitution"),
        ("x >(tee log)", "substitution"),
        ("echo $HOME", "variable"),
        ("echo %USERPROFILE%", "variable"),
        ("Write-Output $env:PATH", "variable"),
        ("ls > out.txt", "write_redirect"),
        ("pytest 2> err.txt", "write_redirect"),
        ("ls > nul.txt", "write_redirect"),
        ("echo x > /dev/nullified", "write_redirect"),
        # 12/22 試用第 3、6 則
        ("cat > make_chart.py <<'EOF'\nprint(1)\nEOF", "write_redirect"),
        ("python run.py > out.log 2>&1 & PID=$!; kill $PID", "variable"),
        # 好幾種同時出現時取最強的：eval ＞ 替換 ＞ 變數 ＞ 寫檔
        ("eval `x` $Y > f", "eval"),
        ("echo `x` $Y > f", "substitution"),
        ("echo $Y > f", "variable"),
    ],
)
def test_dynamic_shell_kind(command: str, kind: str):
    assert dynamic_shell_kind(command) == kind


def test_dynamic_shell_kinds_are_in_priority_order():
    assert get_args(DynamicShellKind) == ("eval", "substitution", "variable", "write_redirect")


# ── 只有人能核准的原因寫在決策裡（第二批 A3：統計分得出為什麼要按）───────────────


@pytest.mark.parametrize(
    ("level", "resource", "action", "isolation", "expected"),
    [
        ("Auto", "ls > out.txt", "terminal_execute", "landlock", "write_redirect"),
        ("Auto", "echo $HOME", "terminal_execute", "landlock", "variable"),
        ("Auto", "eval ls", "terminal_execute", "landlock", "eval"),
        ("Auto", "send_message", "tool_call", "landlock", "F6"),
        ("Auto", "request_skill_install", "tool_call", "landlock", "F5"),
        # 沒有隔離時，動態 shell 那張卡在 C2 之後仍會跳：記沒有隔離
        ("Auto", "ls > out.txt", "terminal_execute", "none", "unisolated"),
        ("Auto", "ls -la", "terminal_execute", "none", "unisolated"),
        ("YOLO", "ls -la", "terminal_execute", "none", "unisolated"),
        # YOLO 下 F5 不是只有人能核准；真正的原因是沒有隔離（不是底線）
        ("YOLO", "create_mcp", "tool_call", "none", "unisolated"),
        # 底線優先於沒有隔離
        ("Auto", "request_skill_install", "tool_call", "none", "F5"),
    ],
)
def test_human_only_reason_is_in_metadata(
    level: str, resource: str, action: str, isolation: str, expected: str
):
    decision = _decide(level, resource, action=action, isolation=isolation)
    assert decision.effect == "HUMAN_ONLY"
    assert decision.metadata["human_only"] == expected


@pytest.mark.parametrize(
    ("level", "resource", "action"),
    [
        ("Auto", "ls -la", "terminal_execute"),  # REVIEW
        ("YOLO", "ls -la", "terminal_execute"),  # ALLOW
        ("Manual", "echo $HOME", "terminal_execute"),  # CONFIRM
        ("YOLO", "create_mcp", "tool_call"),  # 有隔離時 ALLOW，帶 hard_floor 但不是只有人能核准
    ],
)
def test_no_human_only_reason_when_not_human_only(level: str, resource: str, action: str):
    decision = _decide(level, resource, action=action)
    assert decision.effect != "HUMAN_ONLY"
    assert "human_only" not in decision.metadata


# ── Auto 決策（U2c-3：終端與 dangerous 工具交給審查員＝REVIEW）─────────────────────


@pytest.mark.parametrize(
    ("resource", "action", "tool_action", "expected"),
    [
        ("read", "tool_call", None, "ALLOW"),
        ("write", "tool_call", None, "ALLOW"),  # safe 類直接放行（ADR-0246 決定 7）
        ("memory_tools", "tool_call", "save", "ALLOW"),
        ("mission_tools", "tool_call", "request_review", "ALLOW"),
        ("delete", "tool_call", None, "REVIEW"),  # dangerous 工具交給審查員（ADR-0246 決定 3）
        ("some_unlisted_mcp_tool", "tool_call", None, "REVIEW"),
        ("request_skill_install", "tool_call", None, "HUMAN_ONLY"),  # F5（ADR-0246 決定 6）
        ("agent_control", "tool_call", "switch_brain", "HUMAN_ONLY"),  # F5
        ("send_message", "tool_call", None, "HUMAN_ONLY"),  # F6
        ("request_skill_install", "schema_injection", None, "HUMAN_ONLY"),  # 仍廣告
        ("ls -la", "terminal_execute", None, "REVIEW"),  # 交給審查員，不再有白名單
        ("pytest tests/", "terminal_execute", None, "REVIEW"),
        ("echo $HOME", "terminal_execute", None, "HUMAN_ONLY"),  # ADR-0246 決定 4
        ("ls > out.txt", "terminal_execute", None, "HUMAN_ONLY"),
        ("ls > nul.txt", "terminal_execute", None, "HUMAN_ONLY"),  # 不是 nul 裝置，是檔案
        ("echo x > /dev/nullified", "terminal_execute", None, "HUMAN_ONLY"),
        ("sudo echo $HOME", "terminal_execute", None, "DENY"),  # 黑名單仍優先
    ],
)
def test_auto_mode_decisions(resource: str, action: str, tool_action: str | None, expected: str):
    assert _effect("Auto", resource, action=action, tool_action=tool_action) == expected


@pytest.mark.parametrize(("level", "expected"), [("Manual", "CONFIRM"), ("YOLO", "ALLOW")])
def test_dynamic_shell_is_auto_only(level: str, expected: str):
    """動態 shell 寫法只在 Auto 下變成 HUMAN_ONLY；Manual 照常問人、YOLO 照常放行。

    這是放寬的開關關著或條件不符時的樣子；條件都在時 Auto 見 ADR-0375、YOLO 的串接見 ADR-0379。
    """
    assert _effect(level, "echo $HOME", action="terminal_execute") == expected


@pytest.mark.parametrize(
    ("level", "relaxable", "expected"),
    [("Manual", True, "CONFIRM"), ("Auto", True, "ALLOW"), ("Auto", False, "REVIEW"),
     ("YOLO", True, "ALLOW")],
)
def test_readonly_command_in_the_executor(level: str, relaxable: bool, expected: str):
    """執行器裡只看不改的指令（ADR-0371）：Manual 照舊跳卡；Auto 只在可以放寬的一輪不送審."""
    environment = {
        "auth_level": level,
        "isolation": "executor",
        "relaxable_turn": relaxable,
        "readonly_commands": True,
    }
    context = PolicyContext(
        actor=_ACTOR, resource="ls -la", action="terminal_execute", environment=environment
    )
    assert _config().evaluate(context).effect == expected


# ── safe_whitelist 退役：範本拿掉、舊檔留著的鍵讀得進來但不生效 ─────────────────


def test_example_has_no_safe_whitelist():
    data = json.loads(_EXAMPLE.read_text(encoding="utf-8"))
    assert "safe_whitelist" not in data["policies"]
    assert "safe_whitelist" not in SafetyRules.model_fields


def test_legacy_safe_whitelist_key_is_ignored():
    config = _config(safe_whitelist=[".*"])
    assert _effect("Auto", "ls -la", action="terminal_execute", config=config) == "REVIEW"
    assert _effect("Manual", "ls -la", action="terminal_execute", config=config) == "CONFIRM"


# ── MCP MRTR 重驗：有效等級只能維持或收緊（三級）────────────────────────────────


@pytest.mark.parametrize(
    ("original", "current", "expected"),
    [
        ("YOLO", "Auto", "Auto"),
        ("Auto", "YOLO", "Auto"),
        ("Auto", "Manual", "Manual"),
        ("YOLO", "YOLO", "YOLO"),
        ("YOLO", "FullYOLO", "Manual"),  # 舊名稱＝看不懂＝最嚴
        ("SafeAuto", "Auto", "Manual"),
    ],
)
def test_mrtr_stricter_auth_level(original: str, current: str, expected: str):
    assert _stricter_auth_level(original, current) == expected
