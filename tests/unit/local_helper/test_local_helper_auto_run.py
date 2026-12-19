"""會被你的身分自動執行或載入的項目（ADR-0353 PR 3b）：開放成可以跑程式之前列給你看。"""

from __future__ import annotations

import pytest
from touka_local.rules import auto_run_sort_key, is_auto_run_entry

PATHEXT = (".COM", ".EXE", ".BAT", ".CMD", ".VBS", ".JS", ".WSF", ".MSC", ".PY")


@pytest.mark.parametrize(
    ("parts", "is_dir"),
    [
        ((".git",), True),
        (("custom_nodes", "x", ".git"), True),
        (("custom_nodes", "x", ".git"), False),
        ((".gitmodules",), False),
        ((".git", "hooks"), True),
        ((".git", "hooks", "post-checkout"), False),
        ((".git", "hooks", "pre-commit.sample"), False),
        ((".git", "config"), False),
        ((".git", "modules", "sub", "config"), False),
        ((".git", "modules", "sub", "hooks", "pre-push"), False),
        ((".vscode",), True),
        (("a", ".idea"), True),
        ((".claude",), True),
        ((".codex",), True),
        ((".agents",), True),
        ((".devcontainer",), True),
        ((".continue", "config.json"), False),
        ((".zed",), True),
        ((".mcp.json",), False),
        (("CLAUDE.md",), False),
        (("sub", "AGENTS.md"), False),
        (("GEMINI.md",), False),
        (("Directory.Build.props",), False),
        (("src", "Directory.Build.targets"), False),
        (("desktop.ini",), False),
        (("Desktop.INI",), False),
        (("autorun.inf",), False),
        (("x", "link.lnk"), False),
        (("site.url",), False),
        (("a.website",), False),
        (("e.scf",), False),
        (("l.library-ms",), False),
        (("s.searchConnector-ms",), False),
        (("t.theme",), False),
        (("t.themepack",), False),
        (("git.exe",), False),
        (("venv", "Scripts", "python.exe"), False),
        (("python.bat",), False),
        (("PIP.CMD",), False),
        (("node.js",), False),
        (("where.com",), False),
        (("powershell.vbs",), False),
        (("pwsh.wsf",), False),
        (("py.py",), False),
    ],
)
def test_items_your_identity_runs_by_itself(parts, is_dir) -> None:
    assert is_auto_run_entry(parts, is_dir=is_dir, pathext=PATHEXT) is True


@pytest.mark.parametrize(
    ("parts", "is_dir"),
    [
        (("main.py",), False),
        (("tool.exe",), False),
        (("models", "x.safetensors"), False),
        ((".git", "objects", "ab", "cdef"), False),
        ((".git", "HEAD"), False),
        (("git",), True),
        (("git.txt",), False),
        (("notes", "config"), False),
        (("hooks", "pre-commit"), False),
        (("python.ps1",), False),
    ],
)
def test_ordinary_items_are_not_listed(parts, is_dir) -> None:
    assert is_auto_run_entry(parts, is_dir=is_dir, pathext=PATHEXT) is False


def test_this_computers_pathext_is_added() -> None:
    assert is_auto_run_entry(("git.foo",), is_dir=False, pathext=(".FOO",)) is True
    assert is_auto_run_entry(("git.foo",), is_dir=False, pathext=()) is False


def test_sample_hooks_are_shown_last() -> None:
    names = ["pre-commit.sample", "post-checkout", "applypatch-msg.sample", "pre-push"]
    rels = [f".git\\hooks\\{n}" for n in names]
    assert sorted(rels, key=auto_run_sort_key) == [
        ".git\\hooks\\post-checkout",
        ".git\\hooks\\pre-push",
        ".git\\hooks\\applypatch-msg.sample",
        ".git\\hooks\\pre-commit.sample",
    ]


# --- 審查後補的（ADR-0353 PR 3b DEV-B）---


@pytest.mark.parametrize(
    ("parts", "is_dir"),
    [
        ((".vscode", "tasks.json"), False),
        ((".claude", "settings.json"), False),
        (("a", ".idea", "workspace", "x.xml"), False),
        ((".cursor",), True),
        ((".gemini", "settings.json"), False),
        ((".windsurf",), True),
        ((".git", "modules", "a", "modules", "b", "hooks", "pre-push"), False),
        ((".git", "modules", "libs", "foo", "hooks", "post-merge"), False),
        ((".git", "config.worktree"), False),
        ((".git", "modules", "libs", "foo", "config"), False),
    ],
)
def test_what_tools_read_inside_their_folders_is_listed(parts, is_dir) -> None:
    """編輯器與 AI 工具資料夾裡的檔、任何深度的子模組 hooks 與 config 都列（要算雜湊）。"""
    assert is_auto_run_entry(parts, is_dir=is_dir, pathext=PATHEXT)


def test_git_and_command_named_items_come_before_shortcuts() -> None:
    """一類只列前 200 筆：放一堆捷徑也擠不掉真的 hook 與同名指令。"""
    rels = ["!a.lnk", ".git\\hooks\\post-checkout", "git.exe", "b.url", ".git\\hooks\\x.sample"]
    assert sorted(rels, key=auto_run_sort_key) == [
        ".git\\hooks\\post-checkout",
        "git.exe",
        "!a.lnk",
        "b.url",
        ".git\\hooks\\x.sample",
    ]


def test_real_hooks_and_config_of_any_repo_come_first() -> None:
    """ComfyUI 的 custom_nodes 每個都是 git clone：巢狀 repo 真的 hook 與 config 也排最前，
    不會被幾十個 clone 的 .git 資料夾與 venv 裡的 python.exe 擠到 200 筆之後（pi M2）。"""
    clones = [f"custom_nodes\\n{i:03}\\.git" for i in range(300)]
    real = [
        "custom_nodes\\zz\\.git\\hooks\\post-checkout",
        "custom_nodes\\zz\\.git\\config",
    ]
    noise = ["venv\\Scripts\\python.exe", "custom_nodes\\zz\\.git\\hooks", *clones]
    ordered = sorted(
        [*noise, *real, "custom_nodes\\zz\\.git\\hooks\\a.sample"], key=auto_run_sort_key
    )
    assert sorted(ordered[:2]) == sorted(real)
    assert ordered[-1].endswith(".sample")


def test_the_top_repo_hooks_and_config_come_before_other_git_items() -> None:
    """一堆 git 不會讀的 config001 或巢狀 repo 的 hook，也擠不掉最上層 repo 自己的。"""
    rels = [
        ".git\\config001",
        "!a\\.git\\hooks\\x",
        ".git\\hooks\\post-checkout",
        ".git\\config",
    ]
    assert sorted(rels, key=auto_run_sort_key)[:2] == [".git\\config", ".git\\hooks\\post-checkout"]
