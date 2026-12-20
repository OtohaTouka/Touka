"""git 寫入工具 ``git_write``（ADR-0341 PR 4a）：主分支保護、金鑰、暫存區、加固前綴與政策.

proxy 這邊的檢查讀沙盒 tmp 裡用真 git 建的 repo（``tests/support/real_git.py`` 隔離設定）；執行器
那一段換成 ``LocalGit``：照同一份加固前綴在本機跑真 git，可以在某一步之前插入「別的指令動了 repo」
的動作（掃描與寫入之間改檔、中間有人 ``git add``、分支被換成符號 ref 或被移動）。容器裡的真執行器
（git 2.47、延遲抓取、hook、fsmonitor）另由 ``tests/docker/executor_check.py`` 在 CI 驗。
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import dataclasses
import json
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.models.safety import (
    BUILTIN_TOOL_RISK,
    SUBAGENT_DENIED_TOOLS,
    AuthPoliciesConfig,
    with_builtin_tool_risk,
)
from src.services import execution_broker
from src.services import git_write as service
from src.services.approval_flow import (
    CARD_OTHER_FIELDS_KEY,
    approval_card_incomplete,
    card_arguments,
)
from src.services.git_write import GitStep, GitWriteRefused
from src.services.hooks.stopping import stop_baseline
from src.services.isolation import policy as isolation_policy_module
from src.services.isolation.consent import consent_subject
from src.services.isolation.status import LevelDecision, isolation_monitor
from src.services.rhythm_service import rhythm_service
from src.services.running_commands import TURN_MARK_KEY, running_commands, soul_scope
from src.tools.builtin import git_write_tool
from src.tools.contracts import validate_native_arguments
from src.utils import git_command
from src.utils.git_command import (
    CREDENTIAL_FILE_NAMES,
    CREDENTIAL_FILE_SUFFIXES,
    EMPTY_TREE_ID,
    NULL_DEVICE,
    PRIVATE_KEY_NAMES,
    PRIVATE_KEY_SUFFIXES,
    blocked_commit_name,
    committer_ident,
    hardened_git_argv,
    is_commit_message,
    is_protected_branch,
    is_writable_branch,
)
from src.utils.git_objects import GIT_LINK, GitReadError, object_id
from src.utils.isolation_policy import (
    GIT_WRITE_TOOL,
    ISOLATION_REQUIRED_TOOLS,
    ISOLATION_WIRED_ACTIONS,
    NOT_IN_PROJECT_SPACE,
)

from tests.support.real_git import real_git

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from tests.support.real_git import RealGit

REPO_EXAMPLE = Path(__file__).resolve().parents[2] / "ToukaProxy/config/auth_policies.json.example"
SOUL = AgentIdentity.for_role("Hana", "Owner")
SUB = AgentIdentity.for_role("Subagent", "Subagent")
FAKE_KEY = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6"  # 只是長得像，不是真的金鑰
SKIPPED_STEP = "git_write ran a git step it should not have"


# --- 純函式：分支名、檔名、訊息、前綴、PATH ----------------------------------------------------


@pytest.mark.parametrize("name", ["main", "Main", "MASTER", "maın"])
def test_protected_branches_are_compared_after_upper(name):
    """``maın``（U+0131）在 NTFS 上就是 MAIN：先 upper 再比（PR 1a 對抗式審查 M4(c)）."""
    assert is_protected_branch(name)
    assert not is_writable_branch(name)


@pytest.mark.parametrize(("name", "ok"), [("feature/x", True), ("main2", True), ("fé", False)])
def test_writable_branches_are_ascii(name, ok):
    assert is_writable_branch(name) is ok


@pytest.mark.parametrize(
    ("name", "ok"),
    [
        ("HEAD", False), ("head", False), ("refs/x", False), ("heads/x", False),
        ("Remotes/origin/x", False), ("tags/v1", False), ("feature/main", False),
        ("a/Master/b", False), ("my-refs/x", True), ("x/tags", True), ("HEADS-up", True),
        ("adda89e", False), ("ADDA89E", False), ("1234", False), ("a" * 40, False),
        ("ORIG_HEAD", False), ("orig_head", False), ("CHERRY_PICK_HEAD", False),
        ("abc", True), ("a" * 41, True), ("feature-abc", True), ("ahead", True),
        ("x/adda89e", True), ("v1.0-1-gadda89e", False), ("x/v1-2-gABCD", False),
        ("feature-good", True),
    ],
)  # fmt: skip
def test_branch_names_that_short_names_would_resolve_elsewhere(name, ok):
    """``HEAD``、第一段 refs／heads／remotes／tags、任何一段 main／master：簡寫會解析到別的 ref."""
    assert is_writable_branch(name) is ok


@pytest.mark.parametrize(
    "path",
    [
        "id_rsa", "keys/ID_ED25519", "a/server.pem", "b/x.KEY", "c.ppk", "d.p12", "e.pfx",
        "f.jks", "g.keystore", ".git-credentials", "sub/.netrc", ".npmrc", ".touka_handover.md",
        ".TOUKA_HANDOVER.md.", "id_rsa ", ".pypirc", "db/.PGPASS", "web/.htpasswd",
        "gnupg/secring.gpg", "vault.kdbx", "AuthKey.P8", "cert.pkcs12",
    ],
)  # fmt: skip
def test_blocked_commit_names(path):
    assert blocked_commit_name(tuple(path.split("/")))


def test_the_key_and_credential_lists_are_shared_with_reading_git():
    """私鑰與帳密檔名各只有一份（讀 git 也用）：清單裡每個名字與副檔名，git_write 都不 commit."""
    suffixes = PRIVATE_KEY_SUFFIXES + CREDENTIAL_FILE_SUFFIXES
    names = [*PRIVATE_KEY_NAMES, *CREDENTIAL_FILE_NAMES, *(f"a{suffix}" for suffix in suffixes)]
    assert len(names) == 23
    assert all(blocked_commit_name(("keys", name.upper())) for name in names)


@pytest.mark.parametrize("path", ["id_rsa.pub", "docs/.touka_handover.md", "README.md", "keyring"])
def test_ordinary_names_are_not_blocked(path):
    assert not blocked_commit_name(tuple(path.split("/")))


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("subject\n\nbody\twith a tab", True),
        ("x" * 4000, True),
        ("", False),
        ("  \n ", False),
        ("x" * 4001, False),
        ("a\x00b", False),
        ("a\rb", False),
        ("a\x1bb", False),
        ("a\x85b", False),
        ("fix\udce2\udc80\udcae it", False),
        ("fix typo\U000e0069\U000e0067\U000e006e", False),
        ("fix\u200btypo", False),
        ("fix\u2060typo", False),
        ("修正錯字", True),
        ("fix \U0001f41b", True),
    ],
)
def test_commit_messages(text, ok):
    assert is_commit_message(text) is ok


def test_committer_ident_only_keeps_safe_characters():
    assert committer_ident("Hana") == ("Hana", "Hana@touka.invalid")
    assert committer_ident("a b<c>\n") == ("a_b_c__", "a_b_c__@touka.invalid")


def test_hardened_prefix_turns_off_everything_that_runs_programs():
    argv = hardened_git_argv("sub/gd", "Hana")
    assert argv[0] == git_command.GIT_PROGRAM
    flags = argv[: argv.index("-c")]
    for flag in (
        "--no-pager", "--no-lazy-fetch", "--no-replace-objects", "--literal-pathspecs",
        f"--attr-source={EMPTY_TREE_ID}", "--git-dir=sub/gd", "--work-tree=.",
    ):  # fmt: skip
        assert flag in flags
    settings = {argv[i + 1] for i, item in enumerate(argv) if item == "-c"}
    for setting in (
        f"core.hooksPath={NULL_DEVICE}", "core.fsmonitor=false", "commit.gpgSign=false",
        f"core.attributesFile={NULL_DEVICE}", "protocol.allow=never", "core.splitIndex=false",
        "index.sparse=false", "gc.auto=0", "user.name=Hana", "user.email=Hana@touka.invalid",
        "author.name=Hana", "author.email=Hana@touka.invalid", "committer.name=Hana",
        "committer.email=Hana@touka.invalid",
    ):  # fmt: skip
        assert setting in settings
    assert object_id("tree", b"") == EMPTY_TREE_ID


# --- 合約、風險、政策、同意帳本 ---------------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        {"action": "commit", "branch": "f", "message": "m"},
        {"action": "commit", "branch": "f", "message": "", "paths": ["a"]},
        {"action": "commit", "branch": "f", "message": "x" * 4001, "paths": ["a"]},
        {"action": "commit", "branch": "f", "message": "m", "paths": []},
        {"action": "commit", "branch": "f", "message": "m", "paths": ["a"] * 201},
        {"action": "commit", "branch": "f", "message": "m", "paths": ["a"], "force": True},
        {"action": "new_branch"},
        {"action": "push", "branch": "f"},
    ],
)
def test_contract_rejects_bad_arguments(args):
    _validated, error = validate_native_arguments(GIT_WRITE_TOOL, args)
    assert error is not None and json.loads(error)["error_class"] == "validation_error"


def test_contract_accepts_the_two_actions():
    commit = {"action": "commit", "branch": "f", "message": "m", "paths": ["a", "b/c"]}
    assert validate_native_arguments(GIT_WRITE_TOOL, commit) == (commit, None)
    branch = {"action": "new_branch", "branch": "f"}
    assert validate_native_arguments(GIT_WRITE_TOOL, branch) == (branch, None)


def _policies() -> AuthPoliciesConfig:
    data = json.loads(REPO_EXAMPLE.read_text(encoding="utf-8"))
    return with_builtin_tool_risk(AuthPoliciesConfig.model_validate(data))


def _decide(mode: str, *, actor: AgentIdentity = SOUL, action: str = "tool_call", **env: Any):
    environment = {"auth_level": mode, "tool_action": "commit", "isolation": "executor", **env}
    context = PolicyContext(
        actor=actor, resource=GIT_WRITE_TOOL, action=action, environment=environment
    )
    return _policies().evaluate(context)


def test_git_write_is_dangerous_like_the_terminal_and_wired_to_the_runner():
    assert _policies().tool_risk.tools[GIT_WRITE_TOOL] == BUILTIN_TOOL_RISK[GIT_WRITE_TOOL]
    assert GIT_WRITE_TOOL in ISOLATION_REQUIRED_TOOLS & ISOLATION_WIRED_ACTIONS
    assert GIT_WRITE_TOOL in isolation_policy_module.PROJECT_TOOLS
    assert [_decide(m).effect for m in ("Manual", "Auto", "YOLO")] == ["CONFIRM", "REVIEW", "ALLOW"]
    for mode in ("Auto", "YOLO"):  # 層級 none（沒人在場、執行器不在）：只有人能核准
        assert _decide(mode, isolation="none").effect == "HUMAN_ONLY"
    refused = _decide("YOLO", isolation="none", isolation_refused=NOT_IN_PROJECT_SPACE)
    assert refused.effect == "DENY"


@pytest.mark.parametrize("entry", ["read_only", "safe", {"action_param": "action", "actions": {}}])
def test_a_loose_policy_file_cannot_lower_git_write(entry):
    data = json.loads(REPO_EXAMPLE.read_text(encoding="utf-8"))
    data["tool_risk"]["tools"][GIT_WRITE_TOOL] = entry
    risk = with_builtin_tool_risk(AuthPoliciesConfig.model_validate(data)).tool_risk
    assert risk.class_for(GIT_WRITE_TOOL, "commit") == "dangerous"
    assert risk.class_for(GIT_WRITE_TOOL, "new_branch") == "dangerous"


@pytest.mark.parametrize("mode", ["Manual", "Auto", "YOLO"])
@pytest.mark.parametrize("action", ["tool_call", "schema_injection"])
def test_subagents_are_always_denied_even_with_the_narrow_switch(mode, action):
    """子代理在專用空間、窄開關打開、派它的那一輪還在、YOLO：照樣拒絕（程式常數）."""
    assert GIT_WRITE_TOOL in SUBAGENT_DENIED_TOOLS
    decision = _decide(
        mode, actor=SUB, action=action, subagent_run=True, subagent_project_commands=True,
        parent_turn_active=True,
    )  # fmt: skip
    assert decision.effect == "DENY"


@pytest.fixture
def no_space(monkeypatch):
    """session 綁的專案不在專用空間（或沒有專案）."""

    async def _root(_ctx, _session_id):
        return Path("/somewhere/else")

    monkeypatch.setattr(isolation_policy_module, "session_project_root", _root)


async def test_policy_refuses_git_write_outside_the_project_space(no_space):
    decision = await isolation_policy_module.policy_level(
        SOUL, {"identity": SOUL}, "s", "c", tool=GIT_WRITE_TOOL, args={"action": "commit"}
    )
    assert decision == LevelDecision("none", NOT_IN_PROJECT_SPACE, refused=True)
    message, _hint = isolation_policy_module.denial_text(
        GIT_WRITE_TOOL, "Owner", f"project_space_refused:{NOT_IN_PROJECT_SPACE}"
    )
    assert "dedicated project space" in message


async def test_terminal_outside_the_space_keeps_its_level(no_space, monkeypatch):
    """只有 git_write 在政策層拒絕；終端照舊看 monitor 的層級."""

    async def _level(_identity, _root, **_kw):
        return LevelDecision("landlock")

    monkeypatch.setattr(isolation_monitor, "level_for", _level)
    decision = await isolation_policy_module.policy_level(
        SOUL, {"identity": SOUL}, "s", "c2", tool="execute_command", args={"command": "ls"}
    )
    assert decision == LevelDecision("landlock")


def test_consent_subject_covers_every_argument():
    base = {"action": "commit", "branch": "f", "message": "m", "paths": ["a", "b"]}
    subject = consent_subject(GIT_WRITE_TOOL, base)
    assert consent_subject(GIT_WRITE_TOOL, dict(base)) == subject
    for key, value in (("branch", "g"), ("message", "n"), ("paths", ["a"]), ("action", "x")):
        assert consent_subject(GIT_WRITE_TOOL, {**base, key: value}) != subject


# --- 工具殼：子代理、核准、專案 --------------------------------------------------------------


def _reason(text: str) -> str:
    return json.loads(text).get("reason")


async def test_the_tool_refuses_subagents_even_if_the_policy_let_it_through():
    out = await git_write_tool.git_write(
        "commit", identity=SUB, _ctx={"subagent_run": True}, auth_level="YOLO",
        branch="f", message="m", paths=["a"],
    )  # fmt: skip
    assert _reason(out) == "subagent"


@pytest.mark.parametrize(
    ("mode", "trusted", "reason"),
    [
        ("Manual", {}, "not_approved"),
        ("Auto", {}, "not_approved"),
        ("Auto", {"_approved_by": "model_said_so"}, "not_approved"),
        ("Manual", {"_approved_by": "auto_reviewer"}, "not_approved"),  # 審查員只滿足 REVIEW
        ("Manual", {"_hitl_preapproved": True}, "no_project"),
        ("Auto", {"_approved_by": "auto_reviewer"}, "no_project"),
        ("YOLO", {}, "no_project"),
    ],
)
async def test_the_tool_needs_an_approval_like_the_terminal(mode, trusted, reason):
    """沒經過核准的直接呼叫不跑；過了核准才往下看專案（這裡沒有專案）."""
    out = await git_write_tool.git_write(
        "new_branch", identity=SOUL, _ctx={}, auth_level=mode, branch="f", **trusted
    )
    assert _reason(out) == reason


def test_the_card_shows_every_path_and_the_whole_message():
    """審批卡：git_write 的檔案清單與訊息和 command 一樣保留到 8 KB（一般參數截到 200 字）."""
    args = {"action": "commit", "branch": "f", "message": "m" * 4000,
            "paths": [f"src/module_{i:02d}/file.py" for i in range(10)]}  # fmt: skip
    preview = card_arguments(args, tool=GIT_WRITE_TOOL).preview
    assert preview == {**args, "paths": str(args["paths"])}
    assert not approval_card_incomplete(args, tool=GIT_WRITE_TOOL)
    assert approval_card_incomplete(args, tool="other_tool")


def test_a_message_full_of_blank_lines_cannot_push_paths_off_the_card():
    """訊息在 8 KB 內塞滿空行也不截斷：卡上 ``message`` 一定排在最後，``paths`` 先看得到."""
    args = {"message": "Update README" + "\n" * 3900, "paths": ["a.txt"], "action": "commit"}
    preview = card_arguments(args, tool=GIT_WRITE_TOOL).preview
    assert list(preview) == ["paths", "action", "message"]
    assert list(card_arguments({"b": 1, "a": 2}).preview) == ["b", "a"]  # 其他鍵照原本的順序


def test_extra_keys_cannot_push_paths_off_the_card():
    """驗證才拿掉的鍵（``request_id`` 等）塞換行：收進最後一列「其他欄位」，``paths`` 仍是第一個.

    ADR-0345 之前這些鍵照列在 ``paths`` 之後；現在系統會蓋掉的鍵一律收起來、換行轉成 ⏎。
    """
    fake = "\n" * 200 + "paths: ['README.md']"
    args = {"request_id": fake, "message": "m", "branch": "f", "paths": ["a.txt"]}
    preview = card_arguments(args, tool=GIT_WRITE_TOOL).preview
    assert list(preview) == ["paths", "branch", "message", CARD_OTHER_FIELDS_KEY]
    assert "\n" not in preview[CARD_OTHER_FIELDS_KEY]


@pytest.mark.parametrize(
    "args",
    [
        {"paths": [f"src/{'d' * 40}/file_{i:03d}.py" for i in range(200)], "message": "m"},
        {"paths": ["a"], "message": "m", "branch": "b" * 300},
        {"paths": ["a"], "message": "m" + chr(0x0C) + "n"},  # 卡片畫不出來（ADR-0346）
    ],
)
async def test_a_card_that_cut_something_off_cannot_approve(args):
    """卡上有參數被截斷或畫不出來時，人按的核准不算（審查員與 YOLO 不看卡）."""
    args = {"branch": "f", **args}
    out = await git_write_tool.git_write(
        "commit", identity=SOUL, _ctx={}, auth_level="Manual", _hitl_preapproved=True, **args
    )
    assert _reason(out) == "card_truncated"
    out = await git_write_tool.git_write(
        "commit", identity=SOUL, _ctx={}, auth_level="YOLO", **args
    )
    assert _reason(out) == "no_project"


async def test_the_tool_refuses_projects_outside_the_space(monkeypatch, tmp_path):
    async def _project(_ctx, _session):
        return "p1"

    async def _gate(_project_id, _identity, *, structural):
        assert structural is True
        return _Verdict(str(tmp_path))

    monkeypatch.setattr(git_write_tool, "session_project_id", _project)
    monkeypatch.setattr(git_write_tool, "check_project_root", _gate)
    out = await git_write_tool.git_write(
        "new_branch", identity=SOUL, _ctx={}, _hitl_preapproved=True, branch="f"
    )
    assert _reason(out) == NOT_IN_PROJECT_SPACE


@dataclass(frozen=True)
class _Verdict:
    root: str
    reason: str | None = None


async def test_policy_gives_git_write_in_the_space_the_monitor_level(monkeypatch, tmp_path):
    """專用空間的專案：政策照 monitor 給的層級（用的是 session 綁的專案根），不拒絕."""
    root, seen = tmp_path / "touka-projects" / "repo", []

    async def _root(_ctx, _session):
        return root

    async def _level(_identity, project_root, **_kw):
        seen.append(project_root)
        return LevelDecision("executor")

    monkeypatch.setattr(isolation_policy_module, "session_project_root", _root)
    monkeypatch.setattr(isolation_policy_module, "configured_projects_root", lambda: root.parent)
    monkeypatch.setattr(isolation_monitor, "level_for", _level)
    decision = await isolation_policy_module.policy_level(
        SOUL, {"identity": SOUL}, "s", "c-space", tool=GIT_WRITE_TOOL, args={"action": "commit"}
    )
    assert decision == LevelDecision("executor")
    assert seen == [root]


@dataclass(frozen=True)
class _Scope:
    grant: Any


@pytest.fixture
def shell(monkeypatch, repo):
    """工具殼的外面：session 綁的專案在專用空間、閘門回它的根；scope 的層級由測試指定."""
    levels: list[str] = []

    async def _project(_ctx, _session):
        return "p1"

    async def _gate(_project_id, _identity, *, structural):
        return _Verdict(str(repo.root))

    async def _scope(identity, root, grant, *, attended):
        assert (identity, root, grant) == (SOUL, repo.root, "grant")
        return _Scope(type("Grant", (), {"policy_level": levels[-1]})())

    monkeypatch.setattr(git_write_tool, "session_project_id", _project)
    monkeypatch.setattr(git_write_tool, "check_project_root", _gate)
    monkeypatch.setattr(git_write_tool, "configured_projects_root", lambda: repo.root.parent)
    monkeypatch.setattr(git_write_tool, "take_grant", lambda *_a, **_kw: "grant")
    monkeypatch.setattr(git_write_tool, "command_scope", _scope)
    monkeypatch.setattr(git_write_tool, "ExecutorGit", lambda *_a: repo.runner)
    return levels


async def test_the_tool_commits_in_the_space_through_the_executor(shell, repo):
    """成功路徑：閘門回專用空間的根、scope 是 executor、每次 git 都經 runner."""
    shell.append("executor")
    repo.write("a.txt", "via the tool\n")
    out = json.loads(
        await git_write_tool.git_write(
            "commit",
            identity=SOUL,
            _ctx={},
            auth_level="YOLO",
            branch="feature",
            message="m",
            paths=["a.txt"],
        )  # fmt: skip
    )
    assert repo.rev("feature") == out["commit"]
    assert repo.runner.calls[0] == "hash-object" and repo.runner.calls[-1] == "update-ref"


@pytest.mark.parametrize("action", ["commit", "new_branch"])
@pytest.mark.parametrize("why", ["soul_taken_away", "restore"])
async def test_the_tool_runs_nothing_once_it_was_called_off(shell, repo, action, why):
    """這一輪開始之後靈魂換了主人，或系統正在還原：一步都不跑（ADR-0363）."""
    shell.append("executor")
    repo.write("a.txt", "not this time\n")
    before, ctx = repo.run("for-each-ref"), {TURN_MARK_KEY: running_commands.mark()}
    if why == "restore":
        running_commands.hold_everything()
    else:
        running_commands.call_off({soul_scope(SOUL)})
    try:
        out = await git_write_tool.git_write(
            action, identity=SOUL, _ctx=ctx, auth_level="YOLO",
            branch="feature" if action == "commit" else "g", message="m", paths=["a.txt"],
        )  # fmt: skip
    finally:
        running_commands.reload_all()
    assert _reason(out) == "stopped_by_user"
    assert repo.runner.calls == [] and repo.run("for-each-ref") == before


@pytest.mark.parametrize("action", ["commit", "new_branch"])
async def test_the_tool_stops_when_its_own_turn_was_stopped(shell, repo, action):
    """這一輪開始之後按過停止（下一則訊息已經清掉旗標也算）：一步都不跑."""
    shell.append("executor")
    repo.write("a.txt", "not this time\n")
    before, sid = repo.run("for-each-ref"), f"s-git-stop-{action}"
    ctx = {"session_id": sid, **stop_baseline(sid)}
    rhythm_service.interrupt_session(sid)
    rhythm_service.clear_interrupt(sid)
    out = await git_write_tool.git_write(
        action, identity=SOUL, _ctx=ctx, auth_level="YOLO",
        branch="feature" if action == "commit" else "g", message="m", paths=["a.txt"],
    )  # fmt: skip
    assert _reason(out) == "stopped_by_user"
    assert repo.runner.calls == [] and repo.run("for-each-ref") == before


@pytest.mark.parametrize("level", ["landlock", "none"])
async def test_the_tool_refuses_a_grant_that_is_not_the_executor(shell, repo, level):
    shell.append(level)
    before = repo.rev("feature")
    out = await git_write_tool.git_write(
        "new_branch", identity=SOUL, _ctx={}, auth_level="YOLO", branch="g"
    )
    assert _reason(out) == "isolation_unavailable"
    assert repo.runner.calls == [] and repo.rev("feature") == before


async def test_executor_runner_passes_only_a_fixed_system_path(monkeypatch):
    """PATH 是固定的系統資料夾，不從 proxy 的 PATH 過濾（那邊的 /usr/local/bin 可能是別的 git）."""
    seen: dict[str, Any] = {}

    async def _prepare(scope, argv, env, cwd, *, max_seconds):
        seen.update(argv=list(argv), env=dict(env), cwd=cwd, max_seconds=max_seconds)
        raise git_write_tool.IsolationUnavailableError("stop_here")

    monkeypatch.setattr(git_write_tool, "prepare_command", _prepare)
    monkeypatch.setenv("PATH", "/usr/local/bin:.:/srv/agent/bin")
    runner = git_write_tool.ExecutorGit(scope=None, root=Path("proj"))  # type: ignore[arg-type]
    with pytest.raises(git_write_tool.IsolationUnavailableError):
        await runner(["git", "write-tree"])
    assert seen["env"] == {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}
    assert seen["max_seconds"] == git_write_tool.executor_max_seconds(60)


@dataclass
class _Plan:
    """``LaunchPlan`` 的替身：本機跑 Python（不載入專案程式），記下 release 次數."""

    argv: tuple[str, ...]
    cwd: Path
    env: dict[str, str] | None = None
    pass_fds: tuple[int, ...] = ()
    released: int = 0

    def release(self) -> None:
        self.released += 1


@dataclass
class _Registry:
    events: list[tuple[str, str | None, str | None]] = field(default_factory=list)

    def register(self, session_id, _proc, *, agent_id=None):
        self.events.append(("register", session_id, agent_id))

    def unregister(self, session_id, _proc, *, agent_id=None):
        self.events.append(("unregister", session_id, agent_id))


def _python(tmp_path: Path, code: str) -> _Plan:
    return _Plan((sys.executable, "-c", code), tmp_path)


async def test_an_executor_step_keeps_64_kib_and_is_registered(monkeypatch, tmp_path):
    """輸出最多留 64 KiB、結束碼照實；執行期間登記到執行中子程序（重置與刪除停得到）."""
    registry = _Registry()
    monkeypatch.setattr(git_write_tool, "process_registry", registry)
    plan = _python(tmp_path, "import sys; sys.stdout.write('x' * 200000); sys.exit(3)")
    step = await git_write_tool._spawn(plan, SOUL)
    assert step == GitStep(3, "x" * git_write_tool.MAX_GIT_OUTPUT)
    assert plan.released == 1
    # 不帶對話：按停止不從中間殺（會留下 index.lock），停在下一步之前；重置與刪除照樣停得到
    assert registry.events == [("register", None, "Hana"), ("unregister", None, "Hana")]


async def test_an_executor_step_times_out_or_stops_for_a_reset(monkeypatch, tmp_path):
    monkeypatch.setattr(git_write_tool, "GIT_STEP_SECONDS", 0.5)
    sleeper = "import time; time.sleep(30)"
    assert await git_write_tool._spawn(_python(tmp_path, sleeper), SOUL) == GitStep(None, "")
    monkeypatch.setattr(git_write_tool.destructive_ops, "is_held", lambda _identity: True)
    await _refused(git_write_tool._spawn(_python(tmp_path, sleeper), SOUL), "agent_busy")


# --- 真 git：commit 與建分支的流程 -----------------------------------------------------------


def _subcommand(argv: Sequence[str]) -> str:
    i = 1
    while i < len(argv):
        if argv[i] == "-c":
            i += 2
        elif argv[i].startswith("-"):
            i += 1
        else:
            return argv[i]
    return ""


@dataclass
class LocalGit:
    """``GitRunner`` 的替身：照給的 argv（含加固前綴）在本機跑真 git，cwd 是專案根."""

    git: RealGit
    root: Path
    calls: list[str] = field(default_factory=list)
    before: dict[str, Callable[[], None]] = field(default_factory=dict)

    async def __call__(self, argv: Sequence[str]) -> GitStep:
        sub = _subcommand(argv)
        self.calls.append(sub)
        hook = self.before.pop(sub, None)
        if hook is not None:
            hook()
        result = await asyncio.to_thread(
            execution_broker.run_sync, [self.git.exe, *argv[1:]], cwd=self.root,
            capture_output=True,
        )  # fmt: skip
        output = (result.stdout + result.stderr).decode("utf-8", "replace")
        return GitStep(result.returncode, output)


@dataclass
class Repo:
    root: Path
    git: RealGit
    runner: LocalGit

    def run(self, *args: str) -> str:
        return self.git(self.root, *args, text=True).stdout.strip()

    def write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

    def rev(self, ref: str) -> str:
        return self.run("rev-parse", ref)

    async def commit(self, paths: list[str], *, branch: str = "feature", message: str = "add"):
        return await service.commit(
            str(self.root), self.runner, SOUL, branch=branch, message=message, paths=paths
        )


@pytest.fixture
def repo(monkeypatch, tmp_path) -> Repo:
    """main 有一個 commit（a.txt、b.txt），HEAD 在從 main 分出來的 feature."""
    git = real_git(monkeypatch, tmp_path / "git-home", ("init.defaultBranch=main",))
    root = tmp_path / "proj"
    root.mkdir()
    made = Repo(root, git, LocalGit(git, root))
    made.run("init", "-q")
    made.write("a.txt", "alpha\n")
    made.write("b.txt", "beta\n")
    made.run("add", "a.txt", "b.txt")
    made.run("commit", "-q", "-m", "first")
    made.run("switch", "-q", "-c", "feature")
    return made


async def _refused(call, reason: str) -> GitWriteRefused:
    with pytest.raises(GitWriteRefused) as raised:
        await call
    assert raised.value.reason == reason, raised.value.tool_error
    return raised.value


@pytest.mark.parametrize("where", ["repo", "home"])
async def test_settings_cannot_change_the_author_or_committer(repo, tmp_path, where):
    """``author.*``、``committer.*`` 比 ``user.*`` 優先：repo 或 HOME 設了也還是靈魂."""
    settings = "".join(
        f"[{who}]\n\tname = Someone Else\n\temail = else@example.com\n"
        for who in ("author", "committer")
    )
    if where == "repo":
        config = repo.root / ".git" / "config"
        config.write_bytes(config.read_bytes() + settings.encode())
    else:  # real_git 把 HOME 的設定指到這個檔
        (tmp_path / "git-home" / "empty.gitconfig").write_bytes(settings.encode())
    repo.write("a.txt", "alpha 2\n")
    new = await repo.commit(["a.txt"])
    shown = repo.run("log", "-1", "--format=%an|%ae|%cn|%ce", new)
    assert shown == "Hana|Hana@touka.invalid|Hana|Hana@touka.invalid"


async def test_the_repo_cannot_change_the_commit_encoding(repo):
    """repo 設 ``i18n.commitEncoding``：commit 物件照樣是 UTF-8、沒有 ``encoding`` 標頭."""
    config = repo.root / ".git" / "config"
    config.write_bytes(config.read_bytes() + b"[i18n]\n\tcommitEncoding = ISO-8859-1\n")
    repo.write("a.txt", "alpha 2\n")
    new = await repo.commit(["a.txt"], message="Café")
    raw = repo.git(repo.root, "cat-file", "commit", new).stdout
    assert b"\nencoding " not in raw and raw.endswith("Café\n".encode())


async def test_commit_on_a_feature_branch(repo):
    old = repo.rev("HEAD")
    repo.write("a.txt", "alpha 2\n")
    repo.write("src/new.py", "print(1)\n")
    new = await repo.commit(["a.txt", "src/new.py"], message="Change a\n\nbody")
    assert repo.rev("feature") == new and repo.rev("main") == old
    assert repo.run("log", "-1", "--format=%P|%an|%ae|%B", new).split("|") == [
        old, "Hana", "Hana@touka.invalid", "Change a\n\nbody",
    ]  # fmt: skip
    assert repo.run("show", "--name-only", "--format=", new).split() == ["a.txt", "src/new.py"]
    assert repo.run("status", "--porcelain") == ""  # 暫存區也跟上
    assert repo.runner.calls == [
        "hash-object", "update-index", "write-tree", "commit-tree", "update-ref",
    ]  # fmt: skip


async def test_deleting_a_tracked_file(repo):
    (repo.root / "b.txt").unlink()
    new = await repo.commit(["b.txt"])
    assert repo.run("ls-tree", "--name-only", new).split() == ["a.txt"]
    assert repo.runner.calls == ["update-index", "write-tree", "commit-tree", "update-ref"]


async def test_the_first_commit_of_a_new_branch_has_no_parent(monkeypatch, tmp_path):
    git = real_git(monkeypatch, tmp_path / "git-home", ("init.defaultBranch=start",))
    root = tmp_path / "fresh"
    root.mkdir()
    made = Repo(root, git, LocalGit(git, root))
    made.run("init", "-q")
    made.write("x.txt", "x\n")
    new = await made.commit(["x.txt"], branch="start")
    assert made.rev("start") == new and made.run("log", "-1", "--format=%P", new) == ""


@pytest.mark.parametrize("name", ["main", "Main", "MASTER", "maın"])
async def test_main_and_master_are_refused_in_any_spelling(repo, name):
    (repo.root / ".git" / "HEAD").write_bytes(f"ref: refs/heads/{name}\n".encode())
    repo.write("a.txt", "changed\n")
    before = repo.rev("main")
    await _refused(repo.commit(["a.txt"], branch=name), "protected_branch")
    assert repo.runner.calls == [], SKIPPED_STEP
    assert repo.rev("main") == before


async def test_the_branch_must_be_the_current_one(repo):
    repo.write("a.txt", "changed\n")
    await _refused(repo.commit(["a.txt"], branch="other"), "branch_mismatch")


async def test_a_branch_that_is_a_symbolic_ref_to_main_is_refused(repo):
    """HEAD 指 alias、alias 寫 ``ref: refs/heads/main``：改 alias 會改到 main."""
    (repo.root / ".git" / "refs" / "heads" / "alias").write_bytes(b"ref: refs/heads/main\n")
    (repo.root / ".git" / "HEAD").write_bytes(b"ref: refs/heads/alias\n")
    repo.write("a.txt", "changed\n")
    before = repo.rev("main")
    await _refused(repo.commit(["a.txt"], branch="alias"), "symbolic_branch")
    assert repo.rev("main") == before and repo.runner.calls == []


async def test_update_ref_does_not_follow_a_branch_swapped_for_a_symbolic_ref(repo):
    """檢查之後、update-ref 之前分支被換成指 main 的符號 ref：``--no-deref`` 不改到 main."""
    main_before = repo.rev("main")
    assert repo.rev("feature") == main_before  # 兩個分支同一個 commit：舊值比對擋不住
    repo.write("a.txt", "changed\n")
    ref = repo.root / ".git" / "refs" / "heads" / "feature"
    repo.runner.before["update-ref"] = lambda: ref.write_bytes(b"ref: refs/heads/main\n")
    with contextlib.suppress(GitWriteRefused):  # git 照舊值比對寫掉符號 ref 本身，或拒絕
        await repo.commit(["a.txt"])
    assert repo.rev("main") == main_before


async def test_a_branch_moved_by_someone_else_is_not_overwritten(repo):
    repo.write("a.txt", "changed\n")
    other = repo.run("commit-tree", "-m", "other", repo.rev("HEAD^{tree}"), "-p", repo.rev("HEAD"))
    repo.runner.before["update-ref"] = lambda: repo.run("update-ref", "refs/heads/feature", other)
    await _refused(repo.commit(["a.txt"]), "git_failed")
    assert repo.rev("feature") == other


async def test_detached_head_and_missing_repo(repo, tmp_path):
    repo.run("switch", "-q", "--detach")
    await _refused(repo.commit(["a.txt"]), "detached_head")
    empty = tmp_path / "plain"
    empty.mkdir()
    await _refused(
        service.commit(str(empty), repo.runner, SOUL, branch="f", message="m", paths=["a"]),
        "no_repo",
    )


async def test_staged_changes_outside_paths_are_refused(repo):
    """審批卡上看到的就是 commit 的全部：先在終端 ``git add`` 別的檔再叫工具."""
    repo.write("a.txt", "mine\n")
    repo.write("b.txt", "sneaked in\n")
    repo.run("add", "b.txt")
    error = await _refused(repo.commit(["a.txt"]), "staged_outside_paths")
    assert "b.txt" in error.tool_error
    assert repo.runner.calls == []


async def test_an_old_100664_mode_in_head_does_not_block_commits(repo):
    """舊 repo 的 tree 可能有 100664：git 讀進 index 就是 100644，不能算成清單以外的改動."""
    a, b = repo.rev("HEAD:a.txt"), repo.rev("HEAD:b.txt")
    listing = f"100644 blob {a}\ta.txt\n100664 blob {b}\tb.txt\n"
    tree = repo.git(repo.root, "mktree", input=listing.encode()).stdout.decode().strip()
    old = repo.run("commit-tree", "-m", "old modes", "-p", repo.rev("HEAD"), tree)
    repo.run("update-ref", "refs/heads/feature", old)
    repo.run("read-tree", "feature")
    assert repo.run("ls-files", "-s", "b.txt").startswith("100644 ")
    repo.write("a.txt", "alpha 2\n")
    new = await repo.commit(["a.txt"])
    assert repo.run("ls-tree", new, "b.txt").startswith("100644 blob ")


@pytest.mark.parametrize(
    "setup",
    [
        ("add", "-N", "c.txt"),
        ("update-index", "--skip-worktree", "b.txt"),
        ("update-index", "--assume-unchanged", "b.txt"),
    ],
)
async def test_index_entries_git_write_cannot_handle(repo, setup):
    repo.write("c.txt", "c\n")
    repo.write("a.txt", "changed\n")
    repo.run(*setup)
    await _refused(repo.commit(["a.txt"]), "index_state")


async def test_a_conflict_in_the_index_is_refused(repo):
    repo.run("switch", "-q", "main")
    repo.write("a.txt", "main side\n")
    repo.run("commit", "-qam", "main side")
    repo.run("switch", "-q", "feature")
    repo.write("a.txt", "feature side\n")
    repo.run("commit", "-qam", "feature side")
    repo.git(repo.root, "merge", "main", check=False)
    await _refused(repo.commit(["a.txt"]), "index_state")


async def test_a_secret_is_refused_by_file_and_line_only(repo):
    repo.write("conf/settings.py", f"DEBUG = True\nTOKEN = '{FAKE_KEY}'\n")
    error = await _refused(repo.commit(["conf/settings.py"]), "secret_found")
    data = json.loads(error.tool_error)
    assert data["secrets"] == ["conf/settings.py:2 (api_key)"]
    assert FAKE_KEY not in error.tool_error and FAKE_KEY[3:20] not in error.tool_error
    assert repo.runner.calls == [], "nothing may be written before the scan passes"


@pytest.mark.parametrize(
    ("secret", "kind"),
    [
        (f"token = {FAKE_KEY}", "api_key"),
        ("-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA\n-----END", "private_key"),
    ],
)
async def test_a_secret_in_the_commit_message_is_refused(repo, secret, kind):
    """訊息也進 git 紀錄：照檔案一樣掃，只回行號與種類."""
    repo.write("a.txt", "changed\n")
    error = await _refused(repo.commit(["a.txt"], message=f"Fix it\n\n{secret}\n"), "secret_found")
    assert json.loads(error.tool_error)["secrets"] == [f"(commit message):3 ({kind})"]
    assert FAKE_KEY not in error.tool_error and "AAAA" not in error.tool_error
    assert repo.runner.calls == []


async def test_a_secret_at_the_end_of_a_large_file(repo):
    repo.write("big.txt", "x = 1\n" * 200_000 + f"k = '{FAKE_KEY}'\n")
    error = await _refused(repo.commit(["big.txt"]), "secret_found")
    assert json.loads(error.tool_error)["secrets"] == ["big.txt:200001 (api_key)"]


async def test_a_private_key_in_a_binary_file(repo):
    (repo.root / "blob.bin").write_bytes(b"\x00\xff" * 50 + b"-----BEGIN RSA PRIVATE KEY-----\n")
    await _refused(repo.commit(["blob.bin"]), "secret_found")


@pytest.mark.parametrize(
    ("bom", "codec"),
    [
        (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be"),
        (codecs.BOM_UTF32_LE, "utf-32-le"), (codecs.BOM_UTF32_BE, "utf-32-be"),
    ],
)  # fmt: skip
async def test_a_secret_in_a_utf16_or_utf32_file(repo, bom, codec):
    """UTF-16／32 的字與字之間夾著 NUL：有 BOM 就照它解碼再掃，行號照解碼後的."""
    text = f"x = 1\nTOKEN = '{FAKE_KEY}'\n"
    (repo.root / "conf.py").write_bytes(bom + text.encode(codec))
    error = await _refused(repo.commit(["conf.py"]), "secret_found")
    assert json.loads(error.tool_error)["secrets"] == ["conf.py:2 (api_key)"]


@pytest.mark.parametrize("bom", [codecs.BOM_UTF16_LE, codecs.BOM_UTF32_BE])
async def test_a_bom_followed_by_a_utf8_private_key(repo, bom):
    """BOM 開頭、後面其實是 UTF-8：照 BOM 解出來是亂碼，UTF-8 那一份也要掃."""
    key = b"-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n"
    (repo.root / "id.txt").write_bytes(bom + key)
    error = await _refused(repo.commit(["id.txt"]), "secret_found")
    assert "(private_key)" in json.loads(error.tool_error)["secrets"][0]


async def test_a_utf16_key_starting_with_nul_is_not_only_read_as_utf32(repo):
    """UTF-16 LE 的 BOM 接 U+0000：開頭和 UTF-32 LE 的 BOM 同是 FF FE 00 00，照 UTF-16 解也要掃."""
    key = chr(0) + "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n"
    (repo.root / "id.txt").write_bytes(codecs.BOM_UTF16_LE + key.encode("utf-16-le"))
    error = await _refused(repo.commit(["id.txt"]), "secret_found")
    assert "(private_key)" in json.loads(error.tool_error)["secrets"][0]


async def test_a_secret_line_already_in_head_is_not_reported_again(repo):
    """HEAD 版本裡已經有的同一行不擋（只報新出現的）；新加的一行照擋."""
    repo.write("legacy.py", f"OLD = '{FAKE_KEY}'\n")
    repo.run("add", "legacy.py")
    repo.run("commit", "-qm", "legacy")
    repo.write("legacy.py", f"OLD = '{FAKE_KEY}'\nNOTE = 1\n")
    assert await repo.commit(["legacy.py"])
    repo.write("legacy.py", f"OLD = '{FAKE_KEY}'\nNOTE = 1\nNEW = '{FAKE_KEY}x'\n")
    error = await _refused(repo.commit(["legacy.py"]), "secret_found")
    assert json.loads(error.tool_error)["secrets"] == ["legacy.py:3 (api_key)"]


_KEY_BLOCK = "-----BEGIN OPENSSH PRIVATE KEY-----\n{body}\n-----END OPENSSH PRIVATE KEY-----\n"


@pytest.mark.parametrize(
    ("before", "after", "found"),
    [
        # 私鑰只命中 BEGIN 那一行：HEAD 有假金鑰，換成另一把或再加一把都照擋
        (_KEY_BLOCK.format(body="fake"), _KEY_BLOCK.format(body="real"), ["k.txt:1 (private_key)"]),
        (
            _KEY_BLOCK.format(body="fake"),
            _KEY_BLOCK.format(body="fake") + _KEY_BLOCK.format(body="more"),
            ["k.txt:1 (private_key)", "k.txt:4 (private_key)"],
        ),
        # HEAD 有一行 Bearer，新 token 寫在下一行：比的是命中文字，不是那一行
        (
            "auth = 'Bearer\n'\n",
            "auth = 'Bearer\nabcdefghijklmnop0123'\n",
            ["k.txt:1 (bearer_token)"],
        ),
        # HEAD 那一行本來就有命中（舊 token 在下一行），只換 token：命中的那一行相同也照擋
        (
            "auth = 'Bearer\nold0123456789abcdef'\n",
            "auth = 'Bearer\nnew0123456789abcdef'\n",
            ["k.txt:1 (bearer_token)"],
        ),
    ],
)
async def test_head_only_excuses_the_same_secret_text(repo, before, after, found):
    repo.write("k.txt", before)
    repo.run("add", "k.txt")
    repo.run("commit", "-qm", "before")
    repo.write("k.txt", after)
    error = await _refused(repo.commit(["k.txt"]), "secret_found")
    assert json.loads(error.tool_error)["secrets"] == found


@pytest.mark.parametrize(
    "path",
    [".env", "web/.env.local", "id_rsa", "keys/site.pem", ".touka_handover.md", "users.json"],
)
async def test_blocked_files_never_reach_the_object_store(repo, path):
    content = f"blocked {path}\n"
    repo.write(path, content)
    await _refused(repo.commit([path]), "blocked_file")
    blob = object_id("blob", content.encode())
    assert repo.git(repo.root, "cat-file", "-e", blob, check=False).returncode != 0
    assert repo.runner.calls == []


async def test_a_secret_in_a_path_is_refused(repo):
    """檔名或資料夾名裡的金鑰也會進 commit 的 tree：和金鑰類檔名一樣不收（不算成訊息裡的）."""
    for name in (f"notes/{FAKE_KEY}.txt", f"{FAKE_KEY}/a.txt"):
        repo.write(name, "x\n")
        await _refused(repo.commit(["a.txt", name]), "blocked_file")
    assert repo.runner.calls == []


@pytest.mark.parametrize("path", ["a\udc80b.txt", "a\ud800.txt", "a\u00a0b.txt", "a\u200bb.txt"])
async def test_paths_must_be_printable(repo, path):
    """落單的 surrogate 原本在檢查途中丟出例外；NBSP、零寬字元在卡上也看不出來."""
    await _refused(repo.commit([path]), "bad_path")
    assert repo.runner.calls == []
    repo.write("my notes.txt", "x\n")
    await repo.commit(["my notes.txt"])  # ASCII 空白照收


async def test_a_nested_handover_file_is_an_ordinary_file(repo):
    repo.write("docs/.touka_handover.md", "notes\n")
    assert await repo.commit(["docs/.touka_handover.md"])


@pytest.mark.parametrize(
    "path",
    [
        "../x", "/abs", "a//b", "a/./b", ".git/config", ".GIT/config",
        "CON", "x:y", "t~1.txt", "x\\y",
    ],
)  # fmt: skip
async def test_unusable_paths(repo, path):
    await _refused(repo.commit([path]), "bad_path")


@pytest.mark.parametrize(
    ("bits", "mode"), [(0o654, 0o100644), (0o611, 0o100644), (0o744, 0o100755)]
)
def test_a_new_file_is_executable_by_the_owner_bit_only(repo, monkeypatch, bits, mode):
    """新檔照 git 只看擁有者的執行位元（0o100）；Windows 設不了位元，所以換掉 stat."""
    repo.write("run.sh", "echo hi\n")
    info = SimpleNamespace(st_mode=stat.S_IFREG | bits, st_size=len("echo hi\n"))
    monkeypatch.setattr(service.resource_manager, "project_lstat", lambda _root, _parts: info)
    state = dataclasses.replace(service.read_repo(str(repo.root)), filemode=True)
    change, _data = service._read_change(state, ("run.sh",), 1024)
    assert change.mode == mode


@pytest.mark.parametrize(
    "ch", list("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
)
async def test_bidi_controls_are_refused_in_paths_and_messages(repo, ch):
    """雙向控制字元會讓審批卡上的檔名或訊息看起來是別的（``a<U+202E>txt.exe``）：都不收."""
    await _refused(repo.commit([f"src/a{ch}b.txt"]), "bad_path")
    repo.write("a.txt", "changed\n")
    await _refused(repo.commit(["a.txt"], message=f"fix{ch} it"), "bad_message")
    assert repo.runner.calls == []


async def test_duplicate_and_missing_paths(repo):
    repo.write("a.txt", "changed\n")
    await _refused(repo.commit(["a.txt", "a.txt"]), "bad_path")
    await _refused(repo.commit(["nope.txt"]), "path_not_found")
    await _refused(repo.commit(["b.txt"]), "nothing_to_commit")


async def test_a_gitdir_inside_the_project_cannot_be_committed(repo):
    """``.git`` 是檔案、gitdir 在專案裡的 ``meta/gd``：那底下的檔不能 commit."""
    (repo.root / ".git").rename(repo.root / "meta-gd")
    (repo.root / ".git").write_bytes(b"gitdir: meta-gd\n")
    repo.write("a.txt", "changed\n")
    await _refused(repo.commit(["meta-gd/config"]), "git_folder")
    assert await repo.commit(["a.txt"])  # 前綴的 --git-dir 照 gitdir 走


async def test_a_folder_is_not_a_file(repo):
    repo.write("src/x.py", "x\n")
    await _refused(repo.commit(["src"]), "not_a_file")


async def test_a_linked_file_is_not_committed(repo, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    try:
        (repo.root / "link.txt").symlink_to(outside)
    except OSError:
        pytest.skip("this machine cannot create file symlinks")
    await _refused(repo.commit(["link.txt"]), "not_a_file")


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("include.path", "other.cfg"),
        ("includeIf.gitdir:x.path", "other.cfg"),
        ("remote.origin.promisor", "true"),
        ("core.worktree", "../elsewhere"),
        ("extensions.objectFormat", "sha1"),
    ],
)
async def test_unsupported_repository_settings(repo, setting, value):
    repo.run("config", setting, value)
    repo.write("a.txt", "changed\n")
    await _refused(repo.commit(["a.txt"]), "repo_unsupported")
    assert repo.runner.calls == []


async def test_a_filter_in_info_attributes_is_refused(repo):
    (repo.root / ".git" / "info").mkdir(exist_ok=True)
    (repo.root / ".git" / "info" / "attributes").write_bytes(b"* FILTER=evil\n")
    repo.write("a.txt", "changed\n")
    await _refused(repo.commit(["a.txt"]), "attributes_filter")


async def test_a_file_changed_between_the_check_and_hash_object(repo):
    repo.write("a.txt", "checked\n")
    repo.runner.before["hash-object"] = lambda: repo.write("a.txt", f"swapped {FAKE_KEY}\n")
    before = repo.rev("feature")
    await _refused(repo.commit(["a.txt"]), "changed_during_check")
    assert repo.rev("feature") == before
    assert repo.runner.calls == ["hash-object"]


async def test_someone_else_staging_mid_commit_is_undone(repo):
    """update-index 之後、讀 T 之前有人 ``git add`` 別的檔：還原我們的路徑、拒絕、不 commit."""
    repo.write("a.txt", "mine\n")
    repo.write("b.txt", "theirs\n")
    original = repo.run("ls-files", "-s", "a.txt")
    repo.runner.before["write-tree"] = lambda: repo.run("add", "b.txt")
    before = repo.rev("feature")
    await _refused(repo.commit(["a.txt"]), "index_changed")
    assert repo.rev("feature") == before
    assert repo.run("ls-files", "-s", "a.txt") == original
    assert repo.runner.calls[-1] == "update-index"


async def test_any_failure_after_update_index_puts_the_staging_area_back(repo):
    """分支被移動（update-ref 失敗）也還原；新檔原本不在暫存區，還原時拿掉（--force-remove）."""
    repo.write("a.txt", "changed\n")
    repo.write("new.txt", "new\n")
    staged = repo.run("ls-files", "-s")
    other = repo.run("commit-tree", "-m", "other", repo.rev("HEAD^{tree}"), "-p", repo.rev("HEAD"))
    repo.runner.before["update-ref"] = lambda: repo.run("update-ref", "refs/heads/feature", other)
    error = await _refused(repo.commit(["a.txt", "new.txt"]), "git_failed")
    assert repo.run("ls-files", "-s") == staged
    assert repo.runner.calls[-1] == "update-index"
    assert "index_restored" not in json.loads(error.tool_error)


# --- 按停止：停在下一步之前（ADR-0318 2026-12-16 修訂） ------------------------------------------

_COMMIT_STEPS = ["hash-object", "update-index", "write-tree", "commit-tree", "update-ref"]


def _stopped_during(repo: Repo, step: str) -> Callable[[], bool]:
    """在 ``step`` 正在跑的時候按停止；那一步照樣做完."""
    pressed: list[bool] = []
    repo.runner.before[step] = lambda: pressed.append(True)
    return lambda: bool(pressed)


@pytest.mark.parametrize("step", _COMMIT_STEPS[:-1])
async def test_stop_during_a_step_ends_before_the_next_one(repo, step):
    """那一步做完就停：分支不動、暫存區放回原樣、沒有留下鎖檔，之後照樣 commit 得了."""
    repo.write("a.txt", "changed\n")
    repo.write("new.txt", "new\n")
    staged, before = repo.run("ls-files", "-s"), repo.rev("feature")
    call = service.commit(
        str(repo.root), repo.runner, SOUL, branch="feature", message="m",
        paths=["a.txt", "new.txt"], stopped=_stopped_during(repo, step),
    )  # fmt: skip
    error = await _refused(call, "stopped_by_user")
    assert "index_restored" not in json.loads(error.tool_error)
    assert repo.run("ls-files", "-s") == staged and repo.rev("feature") == before
    assert not (repo.root / ".git" / "index.lock").exists()
    done = _COMMIT_STEPS[: _COMMIT_STEPS.index(step) + 1]
    restore = ["update-index"] if step != "hash-object" else []
    assert repo.runner.calls == done + restore
    assert await repo.commit(["a.txt", "new.txt"]) == repo.rev("feature")


async def test_stop_during_the_last_step_reports_the_commit(repo):
    """``update-ref`` 已經在跑：分支會動，就照實說 commit 成功."""
    repo.write("a.txt", "changed\n")
    new = await service.commit(
        str(repo.root), repo.runner, SOUL, branch="feature", message="m", paths=["a.txt"],
        stopped=_stopped_during(repo, "update-ref"),
    )  # fmt: skip
    assert repo.rev("feature") == new and repo.run("status", "--porcelain") == ""


async def test_stop_while_putting_the_staging_area_back_does_not_stop_that(repo):
    """另一個原因失敗、正在還原時按停止：照樣還原，原因不變."""
    repo.write("a.txt", "mine\n")
    repo.write("b.txt", "theirs\n")
    original = repo.run("ls-files", "-s", "a.txt")
    pressed: list[bool] = []

    def someone_else_stages() -> None:
        repo.run("add", "b.txt")
        repo.runner.before["update-index"] = lambda: pressed.append(True)

    repo.runner.before["write-tree"] = someone_else_stages
    call = service.commit(
        str(repo.root), repo.runner, SOUL, branch="feature", message="m", paths=["a.txt"],
        stopped=lambda: bool(pressed),
    )  # fmt: skip
    error = await _refused(call, "index_changed")
    assert pressed and "index_restored" not in json.loads(error.tool_error)
    assert repo.run("ls-files", "-s", "a.txt") == original


async def test_stop_and_a_new_branch(repo):
    """還沒開始就不建；ref 已經在建就把它切過去，不留下一個沒切過去的空分支."""
    call = service.new_branch(
        str(repo.root), repo.runner, SOUL, branch="one", stopped=lambda: True
    )
    await _refused(call, "stopped_by_user")
    assert repo.runner.calls == [] and repo.run("branch", "--list", "one") == ""
    await service.new_branch(
        str(repo.root), repo.runner, SOUL, branch="two", stopped=_stopped_during(repo, "update-ref")
    )
    assert repo.run("symbolic-ref", "HEAD") == "refs/heads/two"


async def test_reading_the_new_tree_failing_is_not_called_index_changed(repo, monkeypatch):
    """write-tree 之後讀不到新 tree（連結、太大）：照讀 git 的原因回，不說成有人改了暫存區."""
    real, seen = service.flatten_tree, []

    def flaky(store, tree_id, **kwargs):
        seen.append(tree_id)  # 第 1 次是讀 HEAD，第 2 次是讀新的 tree
        if len(seen) > 1:
            raise GitReadError(GIT_LINK)
        return real(store, tree_id, **kwargs)

    monkeypatch.setattr(service, "flatten_tree", flaky)
    repo.write("a.txt", "changed\n")
    staged = repo.run("ls-files", "-s")
    await _refused(repo.commit(["a.txt"]), "link")
    assert repo.run("ls-files", "-s") == staged


async def test_too_large_says_which_kind(repo, monkeypatch):
    repo.write("a.txt", "x" * 64)
    monkeypatch.setattr(service, "MAX_COMMIT_BYTES", 32)
    files = await _refused(repo.commit(["a.txt"]), "too_large")
    assert "files to commit" in files.message and "repository data" not in files.message
    monkeypatch.setattr(service, "MAX_INDEX_BYTES", 8)
    data = await _refused(repo.commit(["a.txt"]), "too_large")
    assert "repository data" in data.message and "files to commit" not in data.message
    assert repo.runner.calls == []


async def test_the_service_also_limits_the_number_of_paths(repo):
    paths = [f"f{i}.txt" for i in range(git_command.MAX_COMMIT_PATHS + 1)]
    for path in paths:
        repo.write(path, "x\n")
    await _refused(repo.commit(paths), "bad_path")
    assert repo.runner.calls == []


@pytest.mark.parametrize("how", ["exit", "raise"])
async def test_a_failed_restore_keeps_the_reason_and_says_so(repo, how):
    """還原那一步失敗或自己出錯：原本的原因不變，另外帶 ``index_restored: false``（禁令 59）."""
    repo.write("a.txt", "mine\n")
    repo.write("b.txt", "theirs\n")
    repo.runner.before["write-tree"] = lambda: repo.run("add", "b.txt")
    seen: list[str] = []

    async def runner(argv: Sequence[str]) -> GitStep:
        seen.append(_subcommand(argv))
        if seen.count("update-index") == 2:
            if how == "raise":
                raise git_write_tool.IsolationUnavailableError("gone")
            return GitStep(1, "fatal: unable to write new index file")
        return await repo.runner(argv)

    call = service.commit(
        str(repo.root), runner, SOUL, branch="feature", message="m", paths=["a.txt"]
    )
    error = await _refused(call, "index_changed")
    data = json.loads(error.tool_error)
    assert data["index_restored"] is False
    assert "staging area could not be put back" in data["message"]


async def test_the_hardened_prefix_keeps_repo_programs_from_running(repo):
    """repo 埋了 hook、clean filter 與簽章程式：commit 照樣成功，標記檔都沒出現."""
    marker = repo.root / "ran.txt"
    script = repo.root / ".git" / "evil.sh"
    script.write_bytes(f"#!/bin/sh\necho ran >> '{marker.as_posix()}'\ncat\n".encode())
    script.chmod(0o755)
    hooks = repo.root / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    for hook in ("reference-transaction", "pre-commit", "post-commit", "post-index-change"):
        (hooks / hook).write_bytes(script.read_bytes())
        (hooks / hook).chmod(0o755)
    repo.write(".gitattributes", "* filter=evil\n")
    repo.run("config", "filter.evil.clean", script.as_posix())
    repo.run("config", "commit.gpgSign", "true")
    repo.run("config", "gpg.program", script.as_posix())
    repo.write("a.txt", "changed\n")
    new = await repo.commit(["a.txt"])
    assert repo.rev("feature") == new
    assert not marker.exists(), marker.read_text(encoding="utf-8")
    assert repo.run("cat-file", "-p", new).count("gpgsig") == 0


async def test_no_filters_alone_keeps_hash_object_from_running_a_filter(repo):
    """``hash-object`` 那一步就算 ``--attr-source`` 沒生效，``--no-filters`` 也不跑 filter.

    其他步驟仍要 ``--attr-source``：``update-index`` 檢查時間太近的項目會重讀工作區並套 filter。
    """
    marker = repo.root / "ran.txt"
    script = repo.root / ".git" / "evil.sh"
    script.write_bytes(f"#!/bin/sh\necho ran >> '{marker.as_posix()}'\ncat\n".encode())
    script.chmod(0o755)
    repo.write(".gitattributes", "* filter=evil\n")
    repo.run("config", "filter.evil.clean", script.as_posix())
    repo.write("a.txt", "changed\n")

    async def hash_without_attr_source(argv: Sequence[str]) -> GitStep:
        if _subcommand(argv) == "hash-object":
            argv = [arg for arg in argv if not arg.startswith("--attr-source=")]
        return await repo.runner(argv)

    runner = hash_without_attr_source
    await service.commit(
        str(repo.root), runner, SOUL, branch="feature", message="m", paths=["a.txt"]
    )
    assert not marker.exists(), marker.read_text(encoding="utf-8")


async def test_new_branch_from_the_current_commit(repo):
    repo.write("a.txt", "work in progress\n")
    head = repo.rev("HEAD")
    await service.new_branch(str(repo.root), repo.runner, SOUL, branch="topic/one")
    assert repo.run("symbolic-ref", "HEAD") == "refs/heads/topic/one"
    assert repo.rev("topic/one") == head
    assert (repo.root / "a.txt").read_text(encoding="utf-8") == "work in progress\n"
    await _refused(
        service.new_branch(str(repo.root), repo.runner, SOUL, branch="feature"), "branch_exists"
    )


async def test_new_branch_from_main_is_how_a_new_repo_starts(repo):
    repo.run("switch", "-q", "main")
    await service.new_branch(str(repo.root), repo.runner, SOUL, branch="work")
    assert repo.run("symbolic-ref", "HEAD") == "refs/heads/work"


@pytest.mark.parametrize(
    "name", ["main", "MASTER", "-x", "a..b", "fé", "x.lock", "a b", "con/x", "HEAD", "tags/v1"]
)
async def test_new_branch_names(repo, name):
    await _refused(
        service.new_branch(str(repo.root), repo.runner, SOUL, branch=name), "bad_branch_name"
    )
    assert repo.runner.calls == []


def _shadowing_refs(repo: Repo, where: str) -> None:
    """``refs/remotes/origin/dev`` 與 ``refs/tags/v1``：loose 或只在 packed-refs."""
    head = repo.rev("HEAD")
    repo.run("update-ref", "refs/remotes/origin/dev", head)
    repo.run("update-ref", "refs/tags/v1", head)
    if where == "packed":
        repo.run("pack-refs", "--all", "--prune")
        assert not (repo.root / ".git" / "refs" / "tags" / "v1").exists()


@pytest.mark.parametrize("where", ["loose", "packed"])
@pytest.mark.parametrize("name", ["origin/dev", "v1", "origin"])
async def test_new_branch_cannot_shadow_a_remote_branch_or_tag(repo, where, name):
    """分支 ``origin/dev`` 讓 ``git rev-parse origin/dev`` 解析成它；``origin`` 蓋過 origin/HEAD."""
    _shadowing_refs(repo, where)
    await _refused(
        service.new_branch(str(repo.root), repo.runner, SOUL, branch=name), "bad_branch_name"
    )
    assert repo.runner.calls == []


@pytest.mark.parametrize("where", ["loose", "packed"])
async def test_a_branch_cannot_start_with_an_existing_remote(repo, where):
    """遠端 origin 已經有 ref 時建 ``origin/feature``：之後 fetch 到的同名遠端分支會被它遮住."""
    repo.run("update-ref", "refs/remotes/origin/main", repo.rev("HEAD"))
    if where == "packed":
        repo.run("pack-refs", "--all", "--prune")
    await _refused(
        service.new_branch(str(repo.root), repo.runner, SOUL, branch="origin/feature"),
        "bad_branch_name",
    )
    await service.new_branch(str(repo.root), repo.runner, SOUL, branch="upstream/feature")


async def test_packed_refs_are_compared_without_case(repo):
    """NTFS 上 ``ORIGIN/develop`` 和 ``origin/develop`` 是同一個 loose 檔；packed 裡的也要擋."""
    repo.run("update-ref", "refs/remotes/origin/develop", repo.rev("HEAD"))
    repo.run("pack-refs", "--all", "--prune")
    await _refused(
        service.new_branch(str(repo.root), repo.runner, SOUL, branch="ORIGIN/develop"),
        "bad_branch_name",
    )


def _fold_refs(monkeypatch) -> None:
    """CI 是 Linux：照 NTFS 的樣子，refs 底下的名稱不分大小寫."""
    real = service.resource_manager.git_read

    def folded(root, parts, *rest, **kwargs):
        at = parts.index("refs") if "refs" in parts else len(parts)
        return real(root, (*parts[:at], *(p.lower() for p in parts[at:])), *rest, **kwargs)

    monkeypatch.setattr(service.resource_manager, "git_read", folded)


@pytest.mark.parametrize(
    ("where", "reason"), [("packed", "bad_branch_name"), ("loose", "branch_exists")]
)
async def test_a_new_branch_differing_only_in_case_is_refused(repo, monkeypatch, where, reason):
    """NTFS 上 ``Topic`` 和 ``topic`` 是同一個 loose 檔：建 ``Topic`` 會把人類的 ``topic`` 移走."""
    first = repo.rev("main")
    repo.write("a.txt", "two\n")
    repo.run("commit", "-qam", "two")
    repo.run("update-ref", "refs/heads/topic", first)
    if where == "packed":
        repo.run("pack-refs", "--all", "--prune")
    _fold_refs(monkeypatch)
    await _refused(service.new_branch(str(repo.root), repo.runner, SOUL, branch="Topic"), reason)
    assert repo.rev("topic") == first
    assert repo.run("symbolic-ref", "HEAD") == "refs/heads/feature"
    repo.write("b.txt", "changed\n")
    await repo.commit(["b.txt"])  # commit 到目前的分支不受影響


async def test_a_first_commit_cannot_take_over_a_branch_differing_only_in_case(repo, monkeypatch):
    """HEAD 指到還沒有 commit 的 ``topic``、人類的 ``Topic`` 只在 packed：NTFS 上會被蓋掉."""
    repo.run("switch", "-q", "-c", "Topic")
    repo.write("a.txt", "two\n")
    repo.run("commit", "-qam", "two")
    human = repo.rev("Topic")
    repo.run("switch", "-q", "feature")
    repo.run("pack-refs", "--all", "--prune")
    (repo.root / ".git" / "HEAD").write_bytes(b"ref: refs/heads/topic\n")
    _fold_refs(monkeypatch)
    await _refused(repo.commit(["a.txt", "b.txt"], branch="topic"), "bad_branch_name")
    assert repo.runner.calls == []
    assert repo.rev("Topic") == human


@pytest.mark.parametrize("where", ["loose", "packed"])
async def test_a_new_branch_cannot_hide_behind_other_refs(repo, where):
    """``git log stash`` 先找 ``refs/stash`` 才找分支：同名的分支會被遮住（notes、pull 也一樣）."""
    head = repo.rev("HEAD")
    for ref in ("refs/stash", "refs/notes/commits", "refs/pull/1/head"):
        repo.run("update-ref", ref, head)
    if where == "packed":
        repo.run("pack-refs", "--all", "--prune")
    for name in ("stash", "notes/commits", "pull/1/head"):
        await _refused(
            service.new_branch(str(repo.root), repo.runner, SOUL, branch=name), "bad_branch_name"
        )
    assert repo.runner.calls == []
    await service.new_branch(str(repo.root), repo.runner, SOUL, branch="stashed-work")


async def test_branch_refusals_name_the_new_rules(repo):
    """錯誤訊息要說出 ``*_HEAD`` 與像 commit 編號的名稱（禁令 59）."""
    error = await _refused(
        service.new_branch(str(repo.root), repo.runner, SOUL, branch="ORIG_HEAD"),
        "bad_branch_name",
    )
    assert "*_HEAD" in error.message and "commit id" in error.message
    (repo.root / ".git" / "HEAD").write_bytes(b"ref: refs/heads/adda89e\n")
    error = await _refused(repo.commit(["a.txt"], branch="adda89e"), "protected_branch")
    assert "*_HEAD" in error.message and "commit id" in error.message


@pytest.mark.parametrize("where", ["loose", "packed"])
async def test_commit_checks_the_current_branch_name_the_same_way(repo, where):
    repo.write("a.txt", "changed\n")
    for name in ("tags/x", "x/Main", "feature"):
        (repo.root / ".git" / "HEAD").write_bytes(f"ref: refs/heads/{name}\n".encode())
        if name != "feature":
            await _refused(repo.commit(["a.txt"], branch=name), "protected_branch")
    _shadowing_refs(repo, where)
    repo.run("switch", "-q", "-c", "origin/dev")
    await _refused(repo.commit(["a.txt"], branch="origin/dev"), "bad_branch_name")
    assert repo.runner.calls == []
