"""git 寫入工具 ``git_write``（ADR-0341 PR 4a）：主分支保護、金鑰、暫存區、加固前綴與政策.

proxy 這邊的檢查讀沙盒 tmp 裡用真 git 建的 repo（``tests/support/real_git.py`` 隔離設定）；執行器
那一段換成 ``LocalGit``：照同一份加固前綴在本機跑真 git，可以在某一步之前插入「別的指令動了 repo」
的動作（掃描與寫入之間改檔、中間有人 ``git add``、分支被換成符號 ref 或被移動）。容器裡的真執行器
（git 2.47、延遲抓取、hook、fsmonitor）另由 ``tests/docker/executor_check.py`` 在 CI 驗。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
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
from src.services.git_write import GitStep, GitWriteRefused
from src.services.isolation import policy as isolation_policy_module
from src.services.isolation.consent import consent_subject
from src.services.isolation.status import LevelDecision, isolation_monitor
from src.tools.builtin import git_write_tool
from src.tools.contracts import validate_native_arguments
from src.utils import git_command
from src.utils.git_command import (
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
    safe_exec_path,
)
from src.utils.git_objects import object_id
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
    "path",
    [
        "id_rsa", "keys/ID_ED25519", "a/server.pem", "b/x.KEY", "c.ppk", "d.p12", "e.pfx",
        "f.jks", "g.keystore", ".git-credentials", "sub/.netrc", ".npmrc", ".touka_handover.md",
        ".TOUKA_HANDOVER.md.", "id_rsa ",
    ],
)  # fmt: skip
def test_blocked_commit_names(path):
    assert blocked_commit_name(tuple(path.split("/")))


def test_the_private_key_list_is_shared_with_reading_git():
    """私鑰檔名只有一份（讀 git 也用）：那份清單的每個名字與副檔名，git_write 都不 commit."""
    names = [*PRIVATE_KEY_NAMES, *(f"a{suffix}" for suffix in PRIVATE_KEY_SUFFIXES)]
    assert len(names) == 13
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
    ):  # fmt: skip
        assert setting in settings
    assert object_id("tree", b"") == EMPTY_TREE_ID


def test_exec_path_keeps_only_absolute_system_folders():
    value = "/usr/local/bin:/usr/bin::.:bin:/srv/agent/bin:/usr/../tmp:/bin:/opt/x:/usr/bin"
    assert safe_exec_path(value, ("/usr", "/bin")) == "/usr/local/bin:/usr/bin:/bin"
    assert safe_exec_path(":.:", ("/usr",)) == ""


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


async def test_executor_runner_passes_only_a_system_path(monkeypatch):
    seen: dict[str, Any] = {}

    async def _prepare(scope, argv, env, cwd, *, max_seconds):
        seen.update(argv=list(argv), env=dict(env), cwd=cwd, max_seconds=max_seconds)
        raise git_write_tool.IsolationUnavailableError("stop_here")

    monkeypatch.setattr(git_write_tool, "prepare_command", _prepare)
    monkeypatch.setattr(
        git_write_tool.EvolutionPathGuard,
        "get_clean_env",
        staticmethod(lambda: {"PATH": ".:/srv/agent/bin:/usr/bin", "SECRET": "x"}),
    )
    runner = git_write_tool.ExecutorGit(scope=None, root=Path("proj"))  # type: ignore[arg-type]
    with pytest.raises(git_write_tool.IsolationUnavailableError):
        await runner(["git", "write-tree"])
    assert seen["env"] == {"PATH": "/usr/bin", "LC_ALL": "C"}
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
    """輸出最多留 64 KiB、結束碼照實；執行期間登記到執行中子程序（停止與重置停得到）."""
    registry = _Registry()
    monkeypatch.setattr(git_write_tool, "process_registry", registry)
    plan = _python(tmp_path, "import sys; sys.stdout.write('x' * 200000); sys.exit(3)")
    step = await git_write_tool._spawn(plan, SOUL, "s1")
    assert step == GitStep(3, "x" * git_write_tool.MAX_GIT_OUTPUT)
    assert plan.released == 1
    assert registry.events == [("register", "s1", "Hana"), ("unregister", "s1", "Hana")]


async def test_an_executor_step_times_out_or_stops_for_a_reset(monkeypatch, tmp_path):
    monkeypatch.setattr(git_write_tool, "GIT_STEP_SECONDS", 0.5)
    sleeper = "import time; time.sleep(30)"
    assert await git_write_tool._spawn(_python(tmp_path, sleeper), SOUL, None) == GitStep(None, "")
    monkeypatch.setattr(git_write_tool.destructive_ops, "is_held", lambda _identity: True)
    await _refused(git_write_tool._spawn(_python(tmp_path, sleeper), SOUL, None), "agent_busy")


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


async def test_a_secret_at_the_end_of_a_large_file(repo):
    repo.write("big.txt", "x = 1\n" * 200_000 + f"k = '{FAKE_KEY}'\n")
    error = await _refused(repo.commit(["big.txt"]), "secret_found")
    assert json.loads(error.tool_error)["secrets"] == ["big.txt:200001 (api_key)"]


async def test_a_private_key_in_a_binary_file(repo):
    (repo.root / "blob.bin").write_bytes(b"\x00\xff" * 50 + b"-----BEGIN RSA PRIVATE KEY-----\n")
    await _refused(repo.commit(["blob.bin"]), "secret_found")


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


@pytest.mark.parametrize("name", ["main", "MASTER", "-x", "a..b", "fé", "x.lock", "a b", "con/x"])
async def test_new_branch_names(repo, name):
    await _refused(
        service.new_branch(str(repo.root), repo.runner, SOUL, branch=name), "bad_branch_name"
    )
    assert repo.runner.calls == []
