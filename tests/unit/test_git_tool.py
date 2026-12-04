"""靈魂看 git 的工具 ``git``（ADR-0341 PR 4b）.

- 專案只來自對話（不收參數），過共用專案根閘門（``structural=True``）；沒有專案或被拒都不讀。
- 四個動作：status、diff（有／沒有 path、staged）、log、branches；每次呼叫只讀一次 git。
- 輸出：名稱、訊息與 diff 行裡不可印的字元跳脫（diff 留 tab），整份截到 60 KB，再遮疑似金鑰；
  ``.env`` 類只說隱藏。
- 三種模式都直接放行（read_only），子代理（含只能看的）也能用。

用 tmp 裡的 repo（沙盒的真 git），不碰 ``data/``。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.models.safety import BUILTIN_TOOL_RISK, AuthPoliciesConfig, with_builtin_tool_risk
from src.services import git_read
from src.services.project_root_gate import ProjectRootVerdict
from src.tools.builtin import git_tool, tool_registry
from src.tools.contracts import validate_native_arguments
from src.utils.hidden_text import escape_hidden
from src.utils.one_at_a_time import OneAtATime
from src.utils.secrets import mask_found_secrets, redact_secrets_from_content
from src.utils.time_utils import get_monotonic_ms

from tests.support.real_git import real_git

SOUL = AgentIdentity.for_role("soulZ", "Owner", is_human=False, capabilities=[])
SETTINGS = ("core.autocrlf=false", "init.defaultBranch=main")
EXAMPLE = Path(__file__).resolve().parents[2] / "ToukaProxy/config/auth_policies.json.example"
KEY = "ghp_" + "a1B2c3D4e5F6g7H8i9J0"  # 遮罩樣式認得的形狀（假的）


@pytest.fixture(autouse=True)
def _free_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(git_read._Slots, "used", dict.fromkeys(git_read._Slots.used, 0))
    monkeypatch.setattr(git_tool, "_PER_SOUL", OneAtATime())


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Path, list]:
    """``p1`` 是對話的專案；閘門的呼叫記在第三個值."""
    git = real_git(monkeypatch, tmp_path / "home", SETTINGS)
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    (root / "a.txt").write_bytes(b"one\ntwo\n")
    (root / ".env").write_bytes(b"TOKEN=abc\n")
    git(root, "add", "a.txt", ".env")
    git(root, "commit", "-q", "-m", "first")
    (root / "a.txt").write_bytes(b"one\nTWO\nthree\n")
    (root / ".env").write_bytes(b"TOKEN=changed\n")
    gate_calls: list = []

    async def _project(ctx: Any, session_id: Any) -> str | None:
        return ctx.get("project_id")

    async def _gate(project_id: str, identity: AgentIdentity, *, structural: bool):
        gate_calls.append((project_id, identity.agent_id, structural))
        return ProjectRootVerdict(str(root), True, None)

    monkeypatch.setattr(git_tool, "session_project_id", _project)
    monkeypatch.setattr(git_tool, "check_project_root", _gate)
    return git, root, gate_calls


async def _run(action: str, ctx: dict | None = None, **args: Any) -> str:
    context = {"project_id": "p1"} if ctx is None else ctx
    return await git_tool.git(action, identity=SOUL, _ctx=context, session_id="s1", **args)


def _error(text: str) -> dict:
    payload = json.loads(text)
    assert "error_class" in payload, text
    return payload


# --- 四個動作 -----------------------------------------------------------------------------------


async def test_status_lists_branch_files_counts_and_recent_commits(repo):
    _git, _root, gate_calls = repo
    out = await _run("status")
    assert out.splitlines()[0].startswith("On branch main at ")
    assert ".M a.txt" in out.splitlines()
    assert ".M .env" in out.splitlines()  # 名稱照列，內容不在 status 裡
    assert "Staged 0, unstaged 2, untracked 0, conflicts 0." in out
    assert "first" in out
    assert gate_calls == [("p1", "soulZ", True)]


async def test_unstaged_diff_compares_the_working_tree_with_the_index(repo):
    out = await _run("diff", path="a.txt")
    assert "a.txt: modified (unstaged: index -> working tree)" in out
    assert "+2 -1" in out
    assert "+TWO" in out.splitlines()
    assert "-two" in out.splitlines()


async def test_staged_diff_compares_the_index_with_head(repo):
    git, root, _ = repo
    assert "No changes." in await _run("diff", path="a.txt", staged=True)
    git(root, "add", "a.txt")
    staged = await _run("diff", path="a.txt", staged=True)
    assert "+TWO" in staged.splitlines()
    assert "No changes." in await _run("diff", path="a.txt")


async def test_diff_without_a_path_lists_the_changed_files(repo):
    git, root, _ = repo
    out = await _run("diff")
    assert "a.txt" in out.splitlines()
    assert "+TWO" not in out
    git(root, "add", "a.txt")
    staged = await _run("diff", staged=True)
    assert "a.txt" in staged.splitlines()
    assert ".env" not in staged.splitlines()


async def test_a_secret_like_file_only_says_it_is_hidden(repo):
    out = await _run("diff", path=".env")
    assert "Content not shown" in out
    assert "TOKEN" not in out
    assert "+1" not in out


async def test_log_and_branches(repo):
    git, root, _ = repo
    git(root, "commit", "-q", "-am", "second")
    git(root, "branch", "feature")
    log = (await _run("log", limit=1)).splitlines()
    assert len(log) == 1
    assert log[0].endswith("t: second")
    branches = (await _run("branches")).splitlines()
    assert branches[0].startswith("  feature ")
    assert branches[1].startswith("* main ")


async def test_each_call_reads_git_once(repo, monkeypatch):
    """一次呼叫只開一次 repo（一個 ObjectStore），工作量上限才算數（計畫 A7、1b 交代）."""
    real, calls = git_read._run, []

    async def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(args[0])
        return await real(*args, **kwargs)

    monkeypatch.setattr(git_read, "_run", counted)
    for action, args in [("status", {}), ("diff", {}), ("diff", {"path": "a.txt"}),
                         ("log", {}), ("branches", {})]:  # fmt: skip
        calls.clear()
        await _run(action, **args)
        assert len(calls) == 1, (action, args)


# --- 顯示與上限 ---------------------------------------------------------------------------------


async def test_names_messages_and_lines_escape_characters_that_hide_or_fake_text(repo):
    git, root, _ = repo
    (root / "x\u202eexe.js").write_bytes(b"a\xe2\x80\x8bb\tc\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "evil\u202esubject\x1b[31m")
    status = await _run("status")
    assert "\u202e" not in status
    assert "x\\u202eexe.js" not in status  # 已 commit、沒改：不在檔案清單
    log = await _run("log")
    assert "evil\\u202esubject\\u001b[31m" in log
    assert "\x1b" not in log
    (root / "x\u202eexe.js").write_bytes(b"a\xe2\x80\x8bb\tc\nnew\n")
    diff = await _run("diff", path="x\u202eexe.js")
    assert "x\\u202eexe.js: modified" in diff
    assert "+new" in diff.splitlines()
    assert "\u200b" not in diff


def test_escaping_matches_the_web_ui_rule():
    """同前端 ``shownGitText``：控制、格式、私用、未指派、行段分隔、孤立代理、一般空白以外的空白."""
    assert escape_hidden("a\\b") == "a\\\\b"
    assert escape_hidden("a b") == "a b"
    for ch, code in [("\n", "\\u000a"), ("\u00a0", "\\u00a0"), ("\u2028", "\\u2028"),
                     ("\ue000", "\\ue000"), ("\U000e0041", "\\U000e0041"), ("\ud800", "\\ud800"),
                     ("\u0378", "\\u0378")]:  # fmt: skip
        assert escape_hidden(f"x{ch}y") == f"x{code}y"
    # 預設可忽略、卻不是格式字元的（組合字元連接符、蒙古文選擇符、異體字選擇符）與點字空白
    for code in (0x034F, 0x180B, 0xFE00, 0xE0100, 0x2800):
        assert escape_hidden(f"x{chr(code)}y").startswith("x\\")
    # 一般文字留下 tab、全形空白、表情符號的選擇符；名稱（分支、檔名）連它們也跳脫
    keeps = "\t" + chr(0x3000) + chr(0xFE0F)
    assert escape_hidden(f"a{keeps}b") == f"a{keeps}b"
    assert escape_hidden(f"main{chr(0xFE0F)}", name=True) == "main\\ufe0f"
    assert escape_hidden("a\tb", name=True) == "a\\u0009b"


async def test_crlf_files_do_not_show_a_cr_on_every_line(repo):
    _git, root, _ = repo
    (root / "a.txt").write_bytes(b"one\r\nTWO\r\n")
    out = await _run("diff", path="a.txt")
    assert "+TWO" in out.splitlines()
    assert "\\u000d" not in out
    assert "CRLF line endings" in out


async def test_secrets_in_the_output_are_masked(repo):
    git, root, _ = repo
    (root / "a.txt").write_bytes(f"one\ntoken = {KEY}\n".encode())
    out = await _run("diff", path="a.txt")
    assert KEY not in out
    assert "<redacted>" in out
    git(root, "commit", "-q", "-am", f"add {KEY}")
    assert KEY not in await _run("log")


def test_a_private_key_hides_everything_after_its_marker():
    text = "+ok\n+-----BEGIN RSA PRIVATE KEY-----\n+MIIEabc\n+-----END RSA PRIVATE KEY-----\n+after"
    masked = mask_found_secrets(text)
    assert masked == "+ok\n+<redacted>"
    # 前一個命中蓋到私鑰標記的開頭（標頭的值吃到 -----BEGIN）：私鑰照樣遮到最後
    header = "+Authorization: Bearer -----BEGIN RSA PRIVATE KEY-----\n+MIIEabc\n+after"
    assert mask_found_secrets(header) == "+<redacted>"


async def test_output_is_cut_at_60_kb(repo):
    _git, root, _ = repo
    added = b"".join(b"%04d" % i + b"x" * 100 + b"\n" for i in range(1900))
    (root / "a.txt").write_bytes(b"one\ntwo\n" + added)  # 只有新增：不用找編輯距離
    out = await _run("diff", path="a.txt")
    assert "+1900 -0" in out
    assert len(out.encode()) <= git_tool.MAX_OUTPUT_BYTES
    assert out.endswith(git_tool.CUT_NOTE)


@pytest.mark.parametrize(
    "added",
    [
        # 很多私鑰開頭（8 KiB 之後才出現，讀 git 不會整個檔隱藏）
        b"a" * 9000 + b"\n" + b"-----BEGIN RSA PRIVATE KEY-----\n" * 1900,
        b"-eyJ" * 16000 + b"\n",  # 一整行：JWT 樣式在這裡是平方時間（整份 60 KB 約 0.4 秒）
    ],
    ids=["private_key_marks", "jwt_line"],
)
async def test_worst_case_masking_does_not_stall_the_proxy(repo, added):
    """既有遮罩的樣式遇到這些輸入是平方時間：分段掃、在執行緒裡跑，事件迴圈每段都有機會跑."""
    _git, root, _ = repo
    (root / "a.txt").write_bytes(b"one\ntwo\n" + added)
    ticks, done = [], False

    async def ticker() -> None:
        while not done:
            ticks.append(get_monotonic_ms())
            await asyncio.sleep(0.005)

    task = asyncio.create_task(ticker())
    started = get_monotonic_ms()
    out = await _run("diff", path="a.txt")
    took, done = get_monotonic_ms() - started, True
    await task
    gaps = [b - a for a, b in zip(ticks, ticks[1:], strict=False)]
    assert "Too large" not in out  # 真的走到遮罩（diff 有內容）
    assert "Content not shown" not in out
    # 同一台機器上整份一次遮要多久（機器忙時兩邊一起變慢，所以比相對值）
    whole = "\n".join("+" + line for line in added.decode().splitlines())
    whole = whole[: git_tool.MAX_OUTPUT_BYTES]
    begin = get_monotonic_ms()
    redact_secrets_from_content(whole)
    once = get_monotonic_ms() - begin
    assert took < 5000
    assert max(gaps, default=0) < max(100, once * 0.6), (max(gaps), once)


# --- 拒絕與錯誤 ---------------------------------------------------------------------------------


async def test_no_project_or_a_refused_root_reads_nothing(repo, monkeypatch):
    _git, _root, gate_calls = repo
    assert _error(await _run("status", ctx={}))["reason"] == "no_project"
    assert gate_calls == []

    async def refused(*_args: Any, **_kwargs: Any) -> ProjectRootVerdict:
        return ProjectRootVerdict("x", True, "linked_root")

    monkeypatch.setattr(git_tool, "check_project_root", refused)
    assert _error(await _run("status"))["reason"] == "no_project"


async def test_the_project_never_comes_from_arguments(repo):
    out = await git_tool.git("status", identity=SOUL, _ctx={}, project_id="p1", path="a.txt")
    assert _error(out)["reason"] == "no_project"


async def test_states_busy_and_bad_requests_become_tool_errors(repo, tmp_path, monkeypatch):
    bad = _error(await _run("diff", path="../x"))
    assert (bad["error_class"], bad["reason"]) == ("validation_error", "path")
    assert _error(await _run("nope"))["reason"] == "bad_action"
    plain = tmp_path / "plain"
    plain.mkdir()

    async def plain_gate(*_args: Any, **_kwargs: Any) -> ProjectRootVerdict:
        return ProjectRootVerdict(str(plain), True, None)

    monkeypatch.setattr(git_tool, "check_project_root", plain_gate)
    for action in git_tool.ACTIONS:
        missing = _error(await _run(action))
        assert (missing["error_class"], missing["state"]) == ("resource_not_found", "no_git")
    monkeypatch.setattr(git_read._Slots, "used", dict.fromkeys(git_read._Slots.used, 99))
    busy = _error(await _run("status"))
    assert busy["reason"] == "busy"


async def test_one_soul_reads_one_at_a_time(repo, monkeypatch):
    """畫面與工具共用 2 個名額：同時跑的子代理不能把它們佔滿（每個靈魂同時一個）."""
    real, release = git_read.status, asyncio.Event()

    async def held(root: str) -> Any:
        await release.wait()
        return await real(root)

    monkeypatch.setattr(git_read, "status", held)
    first = asyncio.ensure_future(_run("status"))
    await asyncio.sleep(0)
    assert _error(await asyncio.wait_for(_run("status"), 5))["reason"] == "busy"
    other = AgentIdentity.for_role("soulY", "Owner", is_human=False, capabilities=[])
    ctx = {"project_id": "p1"}
    second = asyncio.ensure_future(git_tool.git("status", identity=other, _ctx=ctx))
    await asyncio.sleep(0)
    release.set()
    assert (await first).startswith("On branch main")
    assert (await second).startswith("On branch main")
    assert (await _run("status")).startswith("On branch main")


async def test_a_read_only_subagent_can_use_it(repo):
    ctx = {"project_id": "p1", "subagent_run": True, "read_only_run": True}
    assert (await _run("status", ctx=ctx)).startswith("On branch main")


# --- 合約、政策、權限 ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        {"action": "diff", "max_lines": 2001},
        {"action": "diff", "max_lines": 0},
        {"action": "log", "limit": 51},
        {"action": "status", "path": "a.txt"},
        {"action": "push"},
        {"action": "diff", "path": "a" * 4097},
    ],
)
def test_contract_rejects_bad_arguments(args):
    _validated, error = validate_native_arguments("git", args)
    assert error is not None and json.loads(error)["error_class"] == "validation_error"


def test_contract_accepts_the_four_actions():
    diff = {"action": "diff", "path": "a.txt", "staged": True, "max_lines": 2000}
    log = {"action": "log", "limit": 50}
    for args in [{"action": "status"}, {"action": "branches"}, log, diff]:
        assert validate_native_arguments("git", args)[1] is None, args


@pytest.mark.parametrize("mode", ["Manual", "Auto", "YOLO"])
@pytest.mark.parametrize("action", ["status", "diff", "log", "branches"])
@pytest.mark.parametrize("env", [{}, {"subagent_run": True, "read_only_run": True}])
def test_every_action_is_read_only_and_allowed_in_every_mode(mode, action, env):
    assert BUILTIN_TOOL_RISK["git"].actions[action] == "read_only"
    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    policies = with_builtin_tool_risk(AuthPoliciesConfig.model_validate(data))
    context = PolicyContext(
        actor=SOUL,
        resource="git",
        action="tool_call",
        environment={"auth_level": mode, "tool_action": action, **env},
    )
    assert policies.evaluate(context).effect == "ALLOW"


@pytest.mark.parametrize("listed", [True, False])  # False：還沒有 git 這一項的舊設定檔
def test_read_only_subagents_get_it_listed(listed):
    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    if not listed:
        del data["tool_risk"]["tools"]["git"]
    policies = with_builtin_tool_risk(AuthPoliciesConfig.model_validate(data))
    environment = {"auth_level": "Manual", "subagent_run": True, "read_only_run": True}
    for action, extra in [("schema_injection", {}), ("tool_call", {"tool_action": "diff"})]:
        context = PolicyContext(
            actor=SOUL, resource="git", action=action, environment={**environment, **extra}
        )
        assert policies.evaluate(context).effect == "ALLOW", action


def test_registered_for_the_model():
    assert tool_registry["git"] is git_tool.git
