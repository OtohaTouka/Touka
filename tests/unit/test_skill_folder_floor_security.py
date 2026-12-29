"""技能資料夾和底線 F3（ADR-0387）：這裡列的跑腳本、寫檔寫法只有人能核准；讀不是底線.

``<skill_files>`` 告訴靈魂技能附檔的位置之後，這就是擋住腳本直接跑的那一條。這支只釘現在的行為，
沒有改底線。路徑從三份 compose 裡執行器的掛載位置讀，再加這個 repo 自己的位置：沙盒的設定資料夾在
暫存區，會變成別的底線或沒有底線，測試照綠卻什麼都沒證明。

這段對話開著的技能，讀它附的檔算「只看不改」（ADR-0388）：伺服器說哪幾個開著，沒說的照舊送審。這
一半只用 compose 掛載的位置：repo 自己的位置在 Windows 是磁碟代號開頭，結果和 CI 不同。
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import pytest
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.models.safety import AuthPoliciesConfig
from src.services.skill_files import COPY_ONCE
from src.utils.dynamic_shell import DYNAMIC_SHELL_REVIEW, YOLO_CHAINS
from src.utils.hard_floor import classify_shell_paths
from src.utils.presence import RELAXABLE_TURN
from src.utils.readonly_command import READONLY_COMMAND_REASON, READONLY_COMMANDS, SKILL_FOLDERS

from tests.unit.test_executor_compose_security import COMPOSES, EXECUTOR, _mounts, _service

if TYPE_CHECKING:
    from src.models.policy import PolicyDecision

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "ToukaProxy" / "config" / "auth_policies.json.example"
ACTOR = AgentIdentity.for_role(agent_id="SkillFloorProbe", role="Owner", is_human=False)
MODES = ("Manual", "Auto", "YOLO")


def _mounted_skill_roots() -> list[str]:
    """執行器真的掛技能的位置（三份 compose）."""
    mounted = {
        mount.target
        for rel in COMPOSES
        for mount in _mounts(_service(rel, EXECUTOR))
        if PurePosixPath(mount.target).name == "skills"
    }
    assert mounted, "執行器要掛著技能資料夾"
    return sorted(mounted)


MOUNTED = _mounted_skill_roots()
# 再加原始碼模式、原生安裝的位置
SKILLS = [*MOUNTED, (ROOT / "ToukaProxy" / "config" / "skills").as_posix()]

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


def _decide(mode: str, command: str, **environment_too: Any) -> PolicyDecision:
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
        **environment_too,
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
        for opened in ((), (f"{root}/my-skill",)):  # 技能開著也一樣
            decision = _decide(mode, text, **{SKILL_FOLDERS: opened})
            floor = (decision.effect, decision.metadata["hard_floor"])
            assert floor == ("HUMAN_ONLY", "F3"), (mode, opened)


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
    opened = {SKILL_FOLDERS: (f"{SKILLS[0]}/my-skill",)}
    assert {_decide(mode, text, **opened).effect for mode in MODES} == {"HUMAN_ONLY"}


# ── 這段對話開著的技能：讀它附的檔不送審（ADR-0388）────────────────────────────


AT = f"{MOUNTED[0]}/my-skill"


def _opened(command: str, root: str = MOUNTED[0], mode: str = "Auto", **changed: Any) -> str:
    """``my-skill`` 開著時的結果；``{at}``＝它的資料夾."""
    at = f"{root}/my-skill"
    return _decide(mode, command.format(at=at), **{SKILL_FOLDERS: (at,), **changed}).effect


@pytest.mark.parametrize("root", MOUNTED)
@pytest.mark.parametrize("name", ONLY_LOOKS)
def test_reading_an_open_skill_runs_directly(root: str, name: str) -> None:
    """Auto 不送審；Manual 照舊跳卡。``2>&1`` 照舊不算只看不改."""
    in_auto = "REVIEW" if name == "errors-with-output" else "ALLOW"
    effects = [_opened(ONLY_LOOKS[name], root, mode) for mode in MODES]
    assert effects == ["CONFIRM", in_auto, "ALLOW"]


def test_the_audit_says_it_only_looked() -> None:
    decision = _decide("Auto", ONLY_LOOKS["cat"].format(at=AT), **{SKILL_FOLDERS: (AT,)})
    assert (decision.effect, decision.reason) == ("ALLOW", READONLY_COMMAND_REASON)


SAME_FOLDER = {
    "plain": "{at}",
    "slash": "{at}/",
    "dot": "{at}/.",
    "dots": "{at}/././",
    "slashes": "{at}//",
    "slashes-first": "/{at}",
    "dot-first": "/.{at}",
}


@pytest.mark.parametrize("same", SAME_FOLDER.values(), ids=SAME_FOLDER)
def test_the_folder_itself_is_only_for_listing_names(same: str) -> None:
    """整個資料夾的內容裡有 Touka 的設定檔：列名稱可以，讀內容、``cd`` 進去照舊送審."""
    for listing in ("ls -la {0}", "find {0} -name '*.md'", "du -sh {0}", "stat {0}"):
        assert _opened(listing.format(same)) == "ALLOW", listing
    for reading in (
        f"grep -rn width {same}",
        f"rg width {same}",
        f"cat {same}",
        f"wc -l {same}",
        f"diff {same} src",
        f"file {same}",
        f"cd {same}",
        f"cd {same} && ls",
        f"cd {same} && cat references/a.md",
    ):
        assert _opened(reading) == "REVIEW", reading


HIDDEN_THERE = {
    "read": "cat {at}/.mcp.json",
    "quoted": "cat '{at}/.mcp.json'",
    "list": "ls -la {at}/.mcp.json",
    "stat": "stat {at}/.touka_source.json",
    "find-from": "find {at}/.git -name config",
    "find-value": "find src -newer {at}/.mcp.json",
    "du-value": "du -X {at}/.mcp.json src",
    "grep-value": "grep -f {at}/.mcp.json a.txt",
    "grep-long-value": "grep -rn --exclude-from={at}/.mcp.json x src",
    "deeper": "ls {at}/references/.cache/a.md",
    "echo-names": "echo {at}/.git/*",
    "cd": "cd {at}/.git",
    "glob": "cat {at}/.mcp*",
}
ELSEWHERE = {
    "another-skill": "cat {at}/../other/references/a.md",
    "another-skill-by-name": "cat " + MOUNTED[0] + "/other/references/a.md",
    "up-and-back": "cat {at}/references/../../other/a.md",
    "a-longer-name": "cat {at}-2/references/a.md",
    "another-case": "cat " + MOUNTED[0] + "/My-Skill/references/a.md",
    "any-skill": "cat " + MOUNTED[0] + "/*/references/a.md",
    "all-skills": "ls " + MOUNTED[0],
    "dispatcher": "cat " + MOUNTED[0] + "/system-skill-dispatcher/SKILL.md",
    "settings": "ls {at}/../..",
    "one-of-two": "cat {at}/references/a.md " + MOUNTED[0] + "/other/references/a.md",
    "somewhere-else": "cat /etc/hostname",
}


@pytest.mark.parametrize("command", HIDDEN_THERE.values(), ids=HIDDEN_THERE)
def test_a_name_with_a_leading_dot_there_is_still_reviewed(command: str) -> None:
    """不分程式，也不分是參數還是旗標的值：那裡有 Touka 自己的設定檔."""
    assert _opened(command) == "REVIEW"


@pytest.mark.parametrize("command", ELSEWHERE.values(), ids=ELSEWHERE)
def test_only_the_open_skill_is_added(command: str) -> None:
    assert _opened(command) == "REVIEW"


def test_with_two_skills_open_both_can_be_read() -> None:
    """一條指令同時讀兩個也算；第三個沒開的照舊."""
    other, third = f"{MOUNTED[0]}/other", f"{MOUNTED[0]}/third"
    both = {SKILL_FOLDERS: (AT, other)}
    for reading in (f"cat {AT}/a.md", f"cat {other}/a.md", f"cat {AT}/a.md {other}/a.md"):
        assert _opened(reading, **both) == "ALLOW", reading
    assert _opened(f"cat {AT}/a.md {third}/a.md", **both) == "REVIEW"


@pytest.mark.parametrize(
    "command",
    [
        "cat {at}/assets/id_rsa",
        "cat {at}/assets/id_rsa.bak",
        "cat {at}/users.json.bak",
        "cat {at}/*",
        "grep -rn x {at}/*/",
    ],
)
def test_names_that_may_be_keys_are_still_reviewed_there(command: str) -> None:
    """不在底線上、但像金鑰的檔名，與不知道會展開成什麼的萬用字元：和專案裡一樣送審."""
    assert classify_shell_paths(command.format(at=AT)) is None
    assert _opened(command) == "REVIEW"


NOT_FOLDERS = {
    "text": AT,
    "list": [AT],
    "set": {AT},
    "true": True,
    "none": None,
    "empty": (),
    "empty-text": ("",),
    "root": ("/",),
    "one-part": ("/app",),
    "drive": (f"D:{AT}",),
    "relative": (AT.removeprefix("/"),),
    "not-text": (1, None, Path(AT)),
}


@pytest.mark.parametrize("folders", NOT_FOLDERS.values(), ids=NOT_FOLDERS)
def test_a_value_that_is_not_a_list_of_folders_adds_nothing(folders: object) -> None:
    """寫錯時是照舊送審，不是全部放行."""
    for command in (f"cat {AT}/references/a.md", "cat /etc/hostname", "ls /"):
        assert _opened(command, **{SKILL_FOLDERS: folders}) == "REVIEW", command
    assert _opened("cat a.txt", **{SKILL_FOLDERS: folders}) == "ALLOW"  # 專案裡的照舊


PROJECT_SUBAGENT = {
    "subagent_run": True,
    "subagent_project_commands": True,
    "parent_turn_active": True,
    "parent_present": True,
}


@pytest.mark.parametrize(
    "changed",
    [
        {READONLY_COMMANDS: False},
        {RELAXABLE_TURN: False},
        {"isolation": "landlock"},
        PROJECT_SUBAGENT,
    ],
    ids=["switch-off", "nobody-here", "no-executor", "subagent"],
)
def test_the_other_conditions_still_apply(changed: dict[str, Any]) -> None:
    """子代理組裝時會有自己的一份名單，不是空的：擋它的是政策看的 ``subagent_run``."""
    assert _opened(ONLY_LOOKS["cat"]) == "ALLOW"
    assert _opened(ONLY_LOOKS["cat"], **changed) == "REVIEW"


@pytest.mark.parametrize("root", MOUNTED)
def test_the_copy_the_soul_is_taught_needs_one_approval_in_every_mode(root: str) -> None:
    """教的就是這一條：由人按一次，之後從專案裡的那一份跑，不再碰技能資料夾."""
    command = COPY_ONCE.format(sid="my-skill", folder=f"{root}/my-skill")
    assert classify_shell_paths(command) == "F3"
    for mode in MODES:
        assert _opened(command, root, mode) == "HUMAN_ONLY"
    run = "python skill-copies/my-skill/scripts/make.py"
    assert classify_shell_paths(run) is None
    assert [_opened(run, root, mode) for mode in MODES] == ["CONFIRM", "REVIEW", "ALLOW"]
