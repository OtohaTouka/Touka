"""會被你的身分自動執行或載入的檔（ADR-0353 PR 3b、4e）：開放前列給你看，之後定期比對。"""

from __future__ import annotations

import pytest
from touka_local.rules import RANK_QUIET, RANK_REPO, auto_run_rank

PATHEXT = (".COM", ".EXE", ".BAT", ".CMD", ".VBS", ".JS", ".WSF", ".MSC", ".PY")


def _rank(rel: str, pathext=PATHEXT) -> int | None:
    return auto_run_rank(tuple(rel.split("\\")), pathext=pathext)


@pytest.mark.parametrize(
    "rel",
    [
        # .git 是檔案：指到別的地方的倉庫
        "custom_nodes\\x\\.git",
        ".gitmodules",
        ".git\\hooks\\post-checkout",
        ".git\\config",
        ".git\\modules\\sub\\config",
        ".git\\modules\\sub\\hooks\\pre-push",
        ".git\\modules\\a\\modules\\b\\hooks\\pre-push",
        ".git\\modules\\libs\\foo\\hooks\\post-merge",
        ".git\\config.worktree",
        ".git\\worktrees\\w\\commondir",
        ".vscode\\tasks.json",
        ".claude\\settings.json",
        "a\\.idea\\workspace\\x.xml",
        ".gemini\\settings.json",
        ".continue\\config.json",
        ".vs\\x.json",
        "x.code-workspace",
        ".mcp.json",
        "CLAUDE.md",
        "claude.local.md",
        "agent.md",
        "agents.override.md",
        "sub\\AGENTS.md",
        "GEMINI.md",
        "Directory.Build.props",
        "src\\Directory.Build.targets",
        "Directory.Build.rsp",
        ".npmrc",
        ".yarnrc.yml",
        ".pnpmfile.cjs",
        "profile.ps1",
        "Microsoft.PowerShell_profile.ps1",
        "Desktop.INI",
        "autorun.inf",
        "x\\link.lnk",
        "site.url",
        "a.website",
        "e.scf",
        "l.library-ms",
        "s.searchConnector-ms",
        "t.theme",
        "t.themepack",
        "git.exe",
        "venv\\Scripts\\python.exe",
        "python.bat",
        "PIP.CMD",
        "node.js",
        "where.com",
        "powershell.vbs",
        "pwsh.wsf",
        "py.py",
        "claude.cmd",
        "gh.exe",
        "uvx.exe",
    ],
)
def test_files_your_identity_runs_by_itself(rel) -> None:
    assert _rank(rel) is not None


@pytest.mark.parametrize(
    "rel",
    [
        "main.py",
        "tool.exe",
        "models\\x.safetensors",
        ".git\\objects\\ab\\cdef",
        ".git\\HEAD",
        # 範例 git 不會跑；改了名字就是新的一項
        ".git\\hooks\\pre-commit.sample",
        "git.txt",
        "notes\\config",
        "hooks\\pre-commit",
        "commondir",
        "python.ps1",
        "skill.md",
        "cmakelists.txt",
    ],
)
def test_ordinary_files_are_not_listed(rel) -> None:
    assert _rank(rel) is None


def test_this_computers_pathext_is_added() -> None:
    assert _rank("git.foo", (".FOO",)) is not None
    assert _rank("git.foo", ()) is None


def _ordered(*rels: str) -> list[str]:
    return sorted(rels, key=lambda rel: (_rank(rel), rel.casefold()))


def test_git_and_command_named_items_come_before_shortcuts() -> None:
    """一類只列前 200 筆：放一堆捷徑也擠不掉真的 hook 與同名指令。"""
    assert _ordered("!a.lnk", ".git\\hooks\\post-checkout", "git.exe", "b.url") == [
        ".git\\hooks\\post-checkout",
        "git.exe",
        "!a.lnk",
        "b.url",
    ]


def test_real_hooks_and_config_of_any_repo_come_first() -> None:
    """巢狀 repo 真的 hook 與 config 也不會被一堆同名程式擠到 200 筆之後（pi M2）。"""
    real = ["zz\\.git\\config", "zz\\.git\\hooks\\post-checkout"]
    noise = ["git.exe", *(f"n{i:03}\\.git" for i in range(300))]
    assert _ordered(*noise, *real)[:2] == real


def test_the_top_repo_hooks_and_config_come_before_other_git_items() -> None:
    """一堆 git 不會讀的 config001 或巢狀 repo 的 hook，也擠不掉最上層 repo 自己的。"""
    rels = [".git\\config001", "!a\\.git\\hooks\\x", ".git\\hooks\\post-checkout", ".git\\config"]
    assert _ordered(*rels)[:2] == [".git\\config", ".git\\hooks\\post-checkout"]
    assert _rank("!a\\.git\\hooks\\x") == RANK_REPO


@pytest.mark.parametrize("folder", ["venv\\Scripts", "node\\bin", "node_modules\\.bin"])
def test_command_names_where_tools_put_them_are_quiet(folder) -> None:
    """每個 Python 環境都有 python.exe、pip.exe：只寫在那一列，不跳通知（ADR-0353 PR 4e）。"""
    assert _rank(f"{folder}\\python.exe") == RANK_QUIET


@pytest.mark.parametrize(
    "rel", ["git.bat", "sub\\git.bat", ".vscode\\bin\\python.exe", "bin\\a.lnk"]
)
def test_the_same_names_anywhere_else_are_not_quiet(rel) -> None:
    """在最上層打 git，先跑到的就是那裡的 git.bat。"""
    assert _rank(rel) < RANK_QUIET
