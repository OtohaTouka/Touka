"""專案的 git 畫面端點（ADR-0341 PR 2；禁令 20 對應安全測試）.

- 誰能看：看得到專案的人（同 ``/files``）；另外過共用專案根閘門（``structural=True``）。
- 同時數：讀滿了回 429 ``PROJECT_GIT_BUSY``，不是排隊。
- 讀不了：頂列與側欄照 ``state`` 回 200；diff 回 409 ``PROJECT_GIT_UNSUPPORTED``（帶 state
  與原因）；路徑、base、expect 不合格 422 ``VALIDATION_ERROR``。
- ``.env`` 類的檔 diff 只說隱藏，不給內容。
- repo 設定讓「不帶參數的 push」可能推到 main 或 master 時，頂列與側欄都帶 ``push_to_main``
  （寧可多報：簡寫、萬用字元、同名推同名、matching、mirror、include、上游是 main 都算）。
- 同一個人同時只能讀一個（全系統名額只有幾個）；請求斷線時名額等讀完才放。

用這個測試自己的資料庫與 tmp 裡的 repo（沙盒的真 git），不碰 ``data/``；端點直接呼叫函式。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.main import CORE_ROUTERS, app
from src.models.identity import AgentIdentity
from src.routers import project_git, ui_sessions
from src.services import git_read
from src.services.project_root_gate import ProjectRootVerdict
from src.services.resource_manager import resource_manager
from src.utils.async_db import get_async_db, init_db_async
from src.utils.git_objects import GIT_ZONE, MAX_COMMIT_TEXT_BYTES
from src.utils.one_at_a_time import KeyBusyError, OneAtATime

from tests.support.real_git import real_git

OWNER = AgentIdentity.for_role(agent_id="userA", role="Base", is_human=True, capabilities=[])
OTHER = AgentIdentity.for_role(agent_id="userB", role="Base", is_human=True, capabilities=[])
SOUL = AgentIdentity.for_role("soulZ", "Owner", is_human=False, capabilities=[])
REPO, PLAIN = "p_repo", "p_plain"
SETTINGS = ("core.autocrlf=false", "init.defaultBranch=main")


@pytest.fixture(autouse=True)
def _free_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(git_read._Slots, "used", dict.fromkeys(git_read._Slots.used, 0))


@pytest.fixture(autouse=True)
def _fresh_per_person(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(project_git, "_PER_PERSON", OneAtATime())


@pytest.fixture
async def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Path]:
    db_path = tmp_path / "git.db"
    monkeypatch.setattr("src.utils.async_db.get_db_path", lambda: db_path)
    await init_db_async()
    workspace = (tmp_path / "workspace").resolve()
    repo, plain = workspace / "repo", workspace / "plain"
    repo.mkdir(parents=True)
    plain.mkdir()
    async with get_async_db() as conn:
        for project_id, root in ((REPO, repo), (PLAIN, plain)):
            await conn.execute(
                "INSERT INTO projects (id, name, root_path, owner_user_id, updatedAt) "
                "VALUES (?, ?, ?, ?, ?)",
                (project_id, project_id, str(root), OWNER.agent_id, 1),
            )
        await conn.commit()
    monkeypatch.setattr(resource_manager, "_get_workspace_root", AsyncMock(return_value=workspace))
    monkeypatch.setattr(resource_manager, "_is_docker", False)
    monkeypatch.setattr(ui_sessions, "_can_access_session", lambda _caller, _agent: False)
    git = real_git(monkeypatch, tmp_path / "home", SETTINGS)
    git(repo, "init", "-q")
    (repo / "a.txt").write_bytes(b"one\ntwo\n")
    (repo / ".env").write_bytes(b"TOKEN=abc\n")
    git(repo, "add", "a.txt")
    git(repo, "commit", "-q", "-m", "first")
    (repo / "a.txt").write_bytes(b"one\nTWO\nthree\n")
    return git, repo


async def _refused(call: Any) -> ToukaException:
    with pytest.raises(ToukaException) as caught:
        await call
    return caught.value


def _is(error: ToukaException, code: ErrorCode) -> bool:
    return error.error_id == ToukaException(code).error_id


# --- 看得到的內容 -----------------------------------------------------------------------------


@pytest.mark.usefixtures("project")
async def test_the_owner_sees_branch_head_status_and_recent_commits():
    head = await project_git.get_git_head(REPO, OWNER)
    assert (head.state, head.branch, head.detached) == ("ok", "main", None)
    assert head.head is not None
    assert head.head.subject == "first"
    assert head.push_to_main is False
    status = await project_git.get_git_status(REPO, OWNER)
    assert [c.subject for c in status.recent_commits] == ["first"]
    files = {f.path: (f.staged, f.worktree) for f in status.files}
    assert files == {"a.txt": (".", "M"), ".env": ("?", "?")}
    assert status.counts == {"staged": 0, "unstaged": 1, "untracked": 1, "conflicts": 0}


@pytest.mark.usefixtures("project")
async def test_a_diff_against_the_last_commit_has_lines_and_counts():
    diff = await project_git.get_git_diff(REPO, OWNER, path="a.txt")
    assert (diff.status, diff.additions, diff.deletions, diff.hidden) == ("modified", 2, 1, False)
    assert "+TWO" in diff.lines
    assert "-two" in diff.lines
    assert diff.hash is not None
    again = await project_git.get_git_diff(REPO, OWNER, path="a.txt", expect="0" * 40)
    assert again.changed_since is True


@pytest.mark.usefixtures("project")
async def test_env_files_are_hidden_in_the_diff():
    diff = await project_git.get_git_diff(REPO, OWNER, path=".env")
    assert diff.hidden is True
    assert (diff.lines, diff.additions, diff.hash) == ([], None, None)


@pytest.mark.usefixtures("project")
async def test_a_project_without_git_reports_the_state_instead_of_failing():
    head = await project_git.get_git_head(PLAIN, OWNER)
    status = await project_git.get_git_status(PLAIN, OWNER)
    assert (head.state, status.state, status.files) == ("no_git", "no_git", [])
    refused = await _refused(project_git.get_git_diff(PLAIN, OWNER, path="a.txt"))
    assert _is(refused, ErrorCode.PROJECT_GIT_UNSUPPORTED)
    assert refused.detail["state"] == "no_git"


# --- 誰能看 -------------------------------------------------------------------------------------


@pytest.mark.usefixtures("project")
@pytest.mark.parametrize("identity", [OTHER, SOUL])
async def test_people_who_cannot_see_the_project_get_403_on_every_endpoint(identity):
    for call in (
        project_git.get_git_head(REPO, identity),
        project_git.get_git_status(REPO, identity),
        project_git.get_git_diff(REPO, identity, path="a.txt"),
    ):
        assert _is(await _refused(call), ErrorCode.AUTH_PERMISSION_DENIED)


@pytest.mark.usefixtures("project")
async def test_nothing_reads_git_before_the_access_check(monkeypatch):
    def explode(*_args: object, **_kwargs: object) -> None:
        raise AssertionError

    for name in ("head_summary", "status", "file_diff"):
        monkeypatch.setattr(git_read, name, explode)
    for call in (
        project_git.get_git_head(REPO, OTHER),
        project_git.get_git_status(REPO, OTHER),
        project_git.get_git_diff(REPO, OTHER, path="a.txt"),
    ):
        assert (await _refused(call)).status_code == 403


def test_the_reasons_the_web_ui_names_exist_on_the_backend():
    """前端 ``gitStateKey`` 寫死的原因碼要和後端一樣（git_zone、ignore_rules）."""
    root = Path(__file__).resolve().parents[2]
    shown = (root / "ToukaChat/src/lib/git_display.ts").read_text(encoding="utf-8")
    read = (root / "ToukaProxy/src/services/git_read.py").read_text(encoding="utf-8")
    assert GIT_ZONE == "git_zone"
    assert '"git_zone"' in shown
    assert '"ignore_rules"' in shown
    assert '"ignore_rules"' in read


@pytest.mark.usefixtures("project")
async def test_the_shared_project_root_gate_is_used_with_the_structural_check(monkeypatch):
    seen: list[tuple[str, bool]] = []

    async def refuse(project_id: str, identity: Any, *, structural: bool = False) -> Any:
        seen.append((project_id, structural))
        return ProjectRootVerdict("x", agent=False, reason="project_space_anchor")

    monkeypatch.setattr(project_git, "check_project_root", refuse)
    for call in (
        project_git.get_git_head(REPO, OWNER),
        project_git.get_git_status(REPO, OWNER),
        project_git.get_git_diff(REPO, OWNER, path="a.txt"),
    ):
        assert _is(await _refused(call), ErrorCode.AUTH_PERMISSION_DENIED)
    assert seen == [(REPO, True)] * 3


# --- 上限 ---------------------------------------------------------------------------------------


@pytest.mark.usefixtures("project")
async def test_full_read_slots_answer_429_busy(monkeypatch):
    monkeypatch.setattr(git_read._Slots, "used", {**git_read._Slots.used, git_read.READS: 99})
    for call in (
        project_git.get_git_head(REPO, OWNER),
        project_git.get_git_status(REPO, OWNER),
        project_git.get_git_diff(REPO, OWNER, path="a.txt"),
    ):
        refused = await _refused(call)
        assert _is(refused, ErrorCode.PROJECT_GIT_BUSY)
        assert refused.status_code == 429


@pytest.mark.usefixtures("project")
async def test_one_person_reads_one_at_a_time_and_a_dropped_request_keeps_its_slot(monkeypatch):
    """同一個人：第二個讀取回忙碌；請求斷線時等讀完才放（不然斷線重送能一直佔名額）."""
    gate, real = asyncio.Event(), git_read.head_summary

    async def slow(root: str) -> git_read.HeadSummary:
        await gate.wait()
        return await real(root)

    monkeypatch.setattr(git_read, "head_summary", slow)
    first = asyncio.create_task(project_git.get_git_head(REPO, OWNER))
    await asyncio.sleep(0)
    for _ in range(100):
        if not first.done() and await _busy_for(OWNER):
            break
        await asyncio.sleep(0.01)
    assert await _busy_for(OWNER)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert await _busy_for(OWNER)  # 斷線了，讀取還在跑：名額不放
    gate.set()
    for _ in range(100):
        if not await _busy_for(OWNER):
            break
        await asyncio.sleep(0.01)
    assert (await project_git.get_git_head(REPO, OWNER)).state == "ok"


async def _busy_for(identity: AgentIdentity) -> bool:
    try:
        await project_git._PER_PERSON.run(identity.agent_id, asyncio.sleep(0))
    except KeyBusyError:
        return True
    return False


async def test_one_at_a_time_only_blocks_the_same_key():
    limiter, gate = OneAtATime(), asyncio.Event()
    first = asyncio.create_task(limiter.run("a", gate.wait()))
    await asyncio.sleep(0)
    with pytest.raises(KeyBusyError):
        await limiter.run("a", asyncio.sleep(0))
    assert await limiter.run("b", asyncio.sleep(0, result=1)) == 1
    gate.set()
    await first
    assert await limiter.run("a", asyncio.sleep(0, result=2)) == 2


@pytest.mark.usefixtures("project")
@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"path": "../outside.txt"}, "path"),
        ({"path": ".git/config"}, "path"),
        ({"path": "/etc/passwd"}, "path"),
        ({"path": "a.txt", "base": "INDEX"}, "base"),
        ({"path": "a.txt", "base": "main"}, "base"),
        ({"path": "a.txt", "base": "f" * 40}, "base"),
        ({"path": "a.txt", "expect": "nothex"}, "expect"),
    ],
)
async def test_bad_diff_parameters_are_422(kwargs, reason):
    refused = await _refused(project_git.get_git_diff(REPO, OWNER, **kwargs))
    assert _is(refused, ErrorCode.VALIDATION_ERROR)
    assert refused.detail["reason"] == reason


# --- 推到 main 的提示 ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ((("push.default", "upstream"), ("branch.feature.merge", "refs/heads/main")), True),
        ((("push.default", "tracking"), ("branch.feature.merge", "refs/heads/Master")), True),
        ((("push.default", "upstream"), ("branch.feature.merge", "main")), True),
        ((("push.default", "upstream"), ("branch.feature.merge", "heads/main")), True),  # 簡寫
        # 上游是 main：push.default 可能寫在看不到的全域設定，不看它
        ((("push.default", "simple"), ("branch.feature.merge", "refs/heads/main")), True),
        ((("branch.feature.merge", "refs/heads/main"),), True),
        ((("push.default", "upstream"), ("branch.other.merge", "refs/heads/main")), False),
        ((("branch.feature.merge", "refs/heads/feature"),), False),
        ((("remote.origin.push", "HEAD:refs/heads/main"),), True),
        ((("remote.origin.push", "HEAD:heads/main"),), True),
        ((("remote.origin.push", "+refs/heads/feature:main"),), True),
        # 多個值每一個都算：推到 main 的那個在前面也要看到
        (
            (
                ("remote.origin.push", "HEAD:refs/heads/main"),
                ("remote.origin.push", "a:refs/heads/a"),
            ),
            True,
        ),
        ((("remote.origin.push", "^refs/heads/feature:main"),), False),
        # 同名推同名也算：本機的 main 代理人改 ref 檔就能移動
        ((("remote.origin.push", "refs/heads/main:refs/heads/main"),), True),
        ((("remote.origin.push", "refs/heads/*:refs/heads/*"),), True),  # 萬用字元
        ((("remote.origin.push", "refs/heads/wip/*:refs/heads/*"),), True),
        ((("remote.origin.push", ":"),), True),  # matching
        ((("remote.origin.push", "refs/heads/feature:refs/heads/feature"),), False),
        ((("remote.origin.push", "HEAD"),), False),  # 推到同名的 feature
        ((("push.default", "matching"),), True),
        ((("push.default", "current"),), False),
        ((("remote.origin.mirror", "true"),), True),
        ((("remote.origin.mirror", "false"),), False),
        # 看不懂的值：git 到 push 時才報錯，這裡當成會推（不讓整塊變不支援）
        ((("remote.origin.mirror", "maybe"),), True),
        ((("include.path", "more.cfg"),), True),  # include 讀不全：當成可能
    ],
)
async def test_push_to_main_is_flagged_when_a_bare_push_would_land_on_main(
    project, settings, expected
):
    git, repo = project
    git(repo, "switch", "-q", "-c", "feature")
    for key, value in settings:
        git(repo, "config", "--add", key, value)
    head = await project_git.get_git_head(REPO, OWNER)
    status = await project_git.get_git_status(REPO, OWNER)
    assert (head.branch, head.push_to_main, status.push_to_main) == ("feature", expected, expected)


async def test_main_pushing_to_its_own_upstream_is_not_flagged(project):
    git, repo = project
    git(repo, "config", "push.default", "upstream")
    git(repo, "config", "branch.main.merge", "refs/heads/main")
    head = await project_git.get_git_head(REPO, OWNER)
    assert (head.branch, head.push_to_main) == ("main", False)


async def test_long_commit_subjects_and_authors_are_cut(project, tmp_path):
    """訊息第一行與作者名有上限：一個 commit 物件可到 32 MiB，原樣交出去會卡住 proxy 與瀏覽器."""
    git, repo = project
    message = tmp_path / "message.txt"
    message.write_text("x" * 200_000 + "\n\nbody", encoding="utf-8")
    git(repo, "-c", f"user.name={'n' * 500}", "commit", "-q", "--allow-empty", "-F", str(message))
    head = await project_git.get_git_head(REPO, OWNER)
    status = await project_git.get_git_status(REPO, OWNER)
    for commit in (head.head, status.recent_commits[0]):
        assert commit.subject == "x" * git_read.MAX_SUBJECT_CHARS + "\u2026"
        assert commit.author == "n" * git_read.MAX_AUTHOR_CHARS + "\u2026"
    assert status.recent_commits[1].subject == "first"


async def test_a_first_line_cut_inside_blank_space_still_ends_with_a_cut_mark(project, tmp_path):
    """讀 commit 時第一行被切掉，去掉空白後變短：仍要接「…」，不然看起來像完整的訊息."""
    git, repo = project
    message = tmp_path / "message.txt"
    message.write_bytes(b"a" * 900 + b" " * (3 * MAX_COMMIT_TEXT_BYTES) + b"tail\n")
    git(repo, "commit", "-q", "--allow-empty", "-F", str(message))
    head = await project_git.get_git_head(REPO, OWNER)
    assert head.head.subject == "a" * 900 + "\u2026"


# --- 掛載 ---------------------------------------------------------------------------------------


def test_the_router_is_mounted_with_and_without_v1():
    assert project_git.router in CORE_ROUTERS
    paths = {route.path for route in app.routes}
    for suffix in ("/git/head", "/git", "/git/diff"):
        assert f"/ui/projects/{{project_id}}{suffix}" in paths
        assert f"/v1/ui/projects/{{project_id}}{suffix}" in paths
