"""技能資料夾和底線 F3（ADR-0387）：跑裡面的腳本、往裡面寫，三種模式都只有人能核准；讀不是底線.

``<skill_files>`` 告訴靈魂技能附檔的位置之後，這就是擋住腳本直接跑的那一條。這支只釘現在的行為，
沒有改底線。路徑從三份 compose 裡執行器的掛載位置讀，再加這個 repo 自己的位置：沙盒的設定資料夾在
暫存區，會變成別的底線或沒有底線，測試照綠卻什麼都沒證明。
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import pytest
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.models.safety import AuthPoliciesConfig
from src.utils.dynamic_shell import DYNAMIC_SHELL_REVIEW, YOLO_CHAINS
from src.utils.hard_floor import classify_shell_paths
from src.utils.presence import RELAXABLE_TURN
from src.utils.readonly_command import READONLY_COMMANDS

from tests.unit.test_executor_compose_security import COMPOSES, EXECUTOR, _mounts, _service

if TYPE_CHECKING:
    from src.models.policy import PolicyDecision

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "ToukaProxy" / "config" / "auth_policies.json.example"
ACTOR = AgentIdentity.for_role(agent_id="SkillFloorProbe", role="Owner", is_human=False)
MODES = ("Manual", "Auto", "YOLO")


def _skill_roots() -> list[str]:
    """執行器真的掛技能的位置（三份 compose），與原始碼模式、原生安裝的位置."""
    mounted = {
        mount.target
        for rel in COMPOSES
        for mount in _mounts(_service(rel, EXECUTOR))
        if PurePosixPath(mount.target).name == "skills"
    }
    assert mounted, "執行器要掛著技能資料夾"
    return [*sorted(mounted), (ROOT / "ToukaProxy" / "config" / "skills").as_posix()]


SKILLS = _skill_roots()

# {at}＝技能資料夾
NEEDS_A_PERSON = {
    "python": "python {at}/scripts/make.py",
    "python3": "python3 {at}/scripts/make.py --out a.svg",
    "project-python": ".venv/bin/python {at}/scripts/make.py",
    "node": "node {at}/scripts/make.js",
    "bash": "bash {at}/scripts/make.sh",
    "sh": "sh {at}/scripts/make.sh",
    "cd-then-python": "cd {at} && python scripts/make.py",
    "copy-out": "cp {at}/assets/base.svg .",
    "copy-in": "cp notes.md {at}/references/a.md",
    "redirect-out": "cat {at}/references/a.md > notes.md",
    "drop-errors": "cat {at}/references/a.md 2>/dev/null",
    "tee": "cat {at}/references/a.md | tee notes.md",
    "sed": "sed -n 1,20p {at}/references/a.md",
    "remove": "rm {at}/references/a.md",
}
ONLY_LOOKS = {
    "cat": "cat {at}/references/a.md",
    "cat-several": "cat {at}/references/a.md {at}/references/b.md {at}/scripts/make.py",
    "head": "head -n 40 {at}/references/a.md",
    "head-several": "head -n 40 {at}/references/a.md {at}/scripts/install.sh",
    "tail": "tail -n 40 {at}/references/a.md",
    "ls": "ls -la {at}/scripts",
    "wc": "wc -l {at}/references/a.md",
    "grep": "grep -rn width {at}/references",
    "find": "find {at} -name '*.md'",
    "errors-with-output": "cat {at}/references/a.md 2>&1",
}


def _decide(mode: str, command: str) -> PolicyDecision:
    """最寬的那一輪：在執行器裡、有人在場、每一個放寬的開關都開著."""
    policy = AuthPoliciesConfig.model_validate(json.loads(EXAMPLE.read_text(encoding="utf-8")))
    environment = {
        "auth_level": mode,
        "isolation": "executor",
        "human_present": True,
        RELAXABLE_TURN: True,
        READONLY_COMMANDS: True,
        DYNAMIC_SHELL_REVIEW: True,
        YOLO_CHAINS: True,
    }
    return policy.evaluate(
        PolicyContext(
            actor=ACTOR, resource=command, action="terminal_execute", environment=environment
        )
    )


@pytest.mark.parametrize("root", SKILLS)
@pytest.mark.parametrize("command", NEEDS_A_PERSON.values(), ids=NEEDS_A_PERSON)
def test_running_or_writing_there_needs_a_person_in_every_mode(root: str, command: str) -> None:
    text = command.format(at=f"{root}/my-skill")
    assert classify_shell_paths(text) == "F3"
    for mode in MODES:
        decision = _decide(mode, text)
        assert (decision.effect, decision.metadata["hard_floor"]) == ("HUMAN_ONLY", "F3"), mode


@pytest.mark.parametrize("root", SKILLS)
@pytest.mark.parametrize("command", ONLY_LOOKS.values(), ids=ONLY_LOOKS)
def test_reading_there_is_not_the_floor(root: str, command: str) -> None:
    """不是底線：Manual 跳卡、Auto 送審查員（完整路徑不算「只看不改」）、YOLO 直接跑."""
    text = command.format(at=f"{root}/my-skill")
    assert classify_shell_paths(text) is None
    assert [_decide(mode, text).effect for mode in MODES] == ["CONFIRM", "REVIEW", "ALLOW"]


@pytest.mark.parametrize("name", [".env", "users.json", "connections.json", "hooks.json"])
def test_a_file_named_like_a_secret_needs_a_person_even_to_read(name: str) -> None:
    text = f"cat {SKILLS[0]}/my-skill/assets/{name}"
    assert classify_shell_paths(text) == "F2"
    assert {_decide(mode, text).effect for mode in MODES} == {"HUMAN_ONLY"}
