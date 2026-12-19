"""讀 git 的服務和真 git 對照（ADR-0341 PR 1b）：狀態、diff、log、分支、HEAD 摘要、回合快照.

repo 由真 git 在沙盒 tmp 建（``real_git`` 隔離設定）；Touka 這邊只讀檔案、不跑 git。狀態對照
``git status --porcelain=v2 -uall``（不開改名偵測、不改 index），diff 對照 ``git diff -U3``
（不開縮排啟發）與 ``--numstat``，log 對照 ``git log``（同一秒的 commit 也要同順序）。
和 git 不同的地方：gitdir 在專案根裡時 git 把它列成新檔，Touka 不列（見最後一段）。
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import os
import re
import shutil
import sys
from typing import TYPE_CHECKING

import pytest
from src.services import git_read

from tests.support.real_git import real_git

if TYPE_CHECKING:
    from pathlib import Path

SETTINGS = (
    "status.renames=false",
    "diff.renames=false",
    "core.autocrlf=false",
    "init.defaultBranch=main",
)
ON_WINDOWS = sys.platform == "win32"
EPOCH = 1_700_000_000  # git 不收太小的時間


@pytest.fixture
def repo(tmp_path, monkeypatch):
    git = real_git(monkeypatch, tmp_path / "home", SETTINGS)
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    return git, root


def _write(root: Path, name: str, data: str | bytes) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode() if isinstance(data, str) else data)


def _head(git, root) -> str:
    return git(root, "rev-parse", "HEAD").stdout.decode().strip()


def _commit(git, root, message: str = "c") -> str:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)
    return _head(git, root)


def _git_status(git, root) -> set[tuple[str, str]]:
    args = ("--no-optional-locks", "status", "--porcelain=v2", "-z", "-uall")
    found = set()
    for item in git(root, *args).stdout.decode().split("\0"):
        if item.startswith("? "):
            found.add((item[2:], "??"))
        elif item.startswith("1 "):
            fields = item.split(" ", 8)
            found.add((fields[8], fields[1]))
        elif item.startswith("u "):
            fields = item.split(" ", 10)
            found.add((fields[10], fields[1]))
        else:
            assert not item, item  # 沒開改名偵測，不會有 2
    return found


def _status(root: Path) -> git_read.GitStatus:
    return asyncio.run(git_read.status(str(root)))


def _mine(found: git_read.GitStatus) -> set[tuple[str, str]]:
    assert found.state == git_read.OK, found
    return {(f.path, f.staged + f.worktree) for f in found.files}


CONFLICTS = {"UU", "AA", "DD", "AU", "UA", "DU", "UD"}  # porcelain v2 的 u 行


def _counts(expected: set[tuple[str, str]]) -> dict[str, int]:
    normal = [xy for _path, xy in expected if xy not in CONFLICTS]
    return {
        "staged": sum(xy[0] not in ".?" for xy in normal),
        "unstaged": sum(xy[1] not in ".?" for xy in normal),
        "untracked": sum(xy == "??" for xy in normal),
        "conflicts": len(expected) - len(normal),
    }


# --- 狀態 ----------------------------------------------------------------------------------------


def test_status_matches_git(repo):
    git, root = repo
    for name in ["a.txt", "b.txt", "c.txt", "d.txt", "e.txt", "f.txt", "g.txt", "keep/k.txt"]:
        _write(root, name, f"{name}\n" * 3)
    _write(root, ".gitignore", "build/\n*.log\n")
    _write(root, "build/kept.o", "old\n")
    git(root, "add", "-A")
    git(root, "add", "-f", "build/kept.o")
    first = _commit(git, root, "one\n\nbody")
    _write(root, "a.txt", "changed\n")  # .M
    _write(root, "b.txt", "staged\n")
    git(root, "add", "b.txt")  # M.
    _write(root, "c.txt", "staged\n")
    git(root, "add", "c.txt")
    _write(root, "c.txt", "again\n")  # MM
    (root / "d.txt").unlink()  # .D
    git(root, "rm", "-q", "--cached", "e.txt")  # D. 加上新檔 e.txt
    git(root, "rm", "-q", "keep/k.txt")  # D.
    _write(root, "f.txt", "f.TXT\n" * 3)  # 同大小（多半和 index 同一秒：要比內容）
    _write(root, "g.txt", "g.txt\n" * 3)  # 碰過、內容一樣
    _write(root, "n.txt", "new\n")
    git(root, "add", "n.txt")  # A.
    _write(root, "m.txt", "new\n")
    git(root, "add", "m.txt")
    _write(root, "m.txt", "more\n")  # AM
    _write(root, "ita.txt", "x\n")
    git(root, "add", "-N", "ita.txt")  # .A
    _write(root, "build/kept.o", "new\n")  # 被忽略的資料夾裡的 tracked 檔：.M
    for name in ["u.txt", "deep/x/y.txt", "build/new.o", "z.log", "nested/inner.txt"]:
        _write(root, name, "u\n")
    git(root / "nested", "init", "-q")  # 另一個 repo：git 列成一個資料夾
    expected = _git_status(git, root)
    found = _status(root)
    assert _mine(found) == expected
    must = {("a.txt", ".M"), ("e.txt", "D."), ("e.txt", "??"), ("nested/", "??"), ("ita.txt", ".A")}
    assert must | {("f.txt", ".M"), ("build/kept.o", ".M"), ("m.txt", "AM")} <= expected
    assert found.counts == _counts(expected)
    assert found.branch == "main" and found.detached is None and not found.truncated
    assert found.head.id == first and found.head.subject == "one" and found.head.author == "t"
    assert [c.id for c in found.recent_commits] == [first]
    assert found.untracked_listed and found.approximate  # 另一個 repo 裡面不看


def test_conflicts_match_git(repo):
    git, root = repo
    for name in ["both.txt", "du.txt", "ud.txt"]:
        _write(root, name, "base\n")
    _commit(git, root, "base")
    git(root, "checkout", "-q", "-b", "other")
    _write(root, "both.txt", "other\n")
    _write(root, "aa.txt", "other\n")
    _write(root, "du.txt", "other\n")
    (root / "ud.txt").unlink()
    _commit(git, root, "other")
    git(root, "checkout", "-q", "main")
    _write(root, "both.txt", "main\n")
    _write(root, "aa.txt", "main\n")
    (root / "du.txt").unlink()
    _write(root, "ud.txt", "main\n")
    _commit(git, root, "main")
    assert git(root, "merge", "-q", "other", check=False).returncode != 0
    expected = _git_status(git, root)
    found = _status(root)
    assert _mine(found) == expected
    assert expected == {("both.txt", "UU"), ("aa.txt", "AA"), ("du.txt", "DU"), ("ud.txt", "UD")}
    assert found.counts == _counts(expected) == {
        "staged": 0, "unstaged": 0, "untracked": 0, "conflicts": 4,
    }  # fmt: skip


@pytest.mark.skipif(ON_WINDOWS, reason="Windows 的 git 不看執行位元也不建連結")
def test_mode_and_type_changes_match_git(repo):
    git, root = repo
    for name in ["run.sh", "plain.txt", "staged.txt"]:
        _write(root, name, "x\n")
    _commit(git, root)
    (root / "run.sh").chmod(0o744)  # .M
    (root / "plain.txt").unlink()
    os.symlink("run.sh", root / "plain.txt")  # .T
    (root / "staged.txt").unlink()
    os.symlink("run.sh", root / "staged.txt")
    git(root, "add", "staged.txt")  # T.
    expected = _git_status(git, root)
    assert _mine(_status(root)) == expected
    assert {("run.sh", ".M"), ("plain.txt", ".T"), ("staged.txt", "T.")} == expected


def test_skip_worktree_and_assume_unchanged_match_git(repo):
    git, root = repo
    for name in ["skip.txt", "assume.txt"]:
        _write(root, name, "x\n")
    _commit(git, root)
    git(root, "update-index", "--skip-worktree", "skip.txt")
    git(root, "update-index", "--assume-unchanged", "assume.txt")
    for name in ["skip.txt", "assume.txt"]:
        _write(root, name, "changed\n")
    assert _mine(_status(root)) == _git_status(git, root) == set()


@pytest.mark.parametrize("fold", ["true", "false"])
def test_ignore_rules_follow_core_ignorecase_like_git(repo, fold):
    git, root = repo
    git(root, "config", "core.ignorecase", fold)
    _write(root, ".gitignore", "*.LOG\nBuild/\n")
    for name in ["x.log", "build/y.txt", "keep.txt"]:
        _write(root, name, "x\n")
    expected = _git_status(git, root)
    assert _mine(_status(root)) == expected
    assert (("x.log", "??") in expected) is (fold == "false")


def test_a_submodule_matches_git(repo, tmp_path):
    """子模組（index 裡的 gitlink）不往下列，也不當成另一個 repo 列成新資料夾."""
    git, root = repo
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q")
    _write(other, "o.txt", "o\n")
    _commit(git, other)
    _write(root, "a.txt", "a\n")
    _commit(git, root)
    git(root, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(other), "sub")
    _commit(git, root, "add sub")
    _write(root, "b.txt", "b\n")
    assert _mine(_status(root)) == _git_status(git, root) == {("b.txt", "??")}
    assert asyncio.run(git_read.snapshot(str(root))).approximate  # 子模組裡的改變看不到


def test_a_repo_inside_another_untracked_repo_is_listed_once_like_git(repo):
    """名稱排在 ``.git`` 前面的子資料夾（``-sub``）先被當成另一個 repo，外層也是時只列外層（B4）."""
    git, root = repo
    _write(root, "a.txt", "a\n")
    _commit(git, root)
    for folder in ("outer/-sub", "outer"):
        (root / folder).mkdir(parents=True, exist_ok=True)
        git(root / folder, "init", "-q")
    _write(root, "outer/-sub/x.txt", "x\n")
    assert _mine(_status(root)) == _git_status(git, root) == {("outer/", "??")}


def test_a_repo_without_commits_matches_git(repo):
    git, root = repo
    _write(root, "a.txt", "a\n")
    _write(root, "b.txt", "b\n")
    git(root, "add", "a.txt")
    expected = _git_status(git, root)
    found = _status(root)
    assert _mine(found) == expected == {("a.txt", "A."), ("b.txt", "??")}
    assert found.branch == "main" and found.head is None and found.recent_commits == ()
    added = _diff(root, "a.txt")  # 還沒有 HEAD：舊的那邊是空的
    assert (added.status, added.additions) == ("added", 1)


# --- diff ----------------------------------------------------------------------------------------


def _git_diff(git, root, *args: str) -> tuple[list[str], tuple[int, int]]:
    flags = ("--no-color", "--no-ext-diff", "--no-indent-heuristic", "-U3")
    shown = git(root, "diff", *flags, *args).stdout.decode().split("\n")
    start = next((i for i, line in enumerate(shown) if line.startswith("@@")), len(shown))
    hunks = [re.sub(r"^(@@ [^@]+ @@).*$", r"\1", line) for line in shown[start:] if line]
    numstat = git(root, "diff", "--numstat", *args).stdout.split()
    return hunks, (int(numstat[0]), int(numstat[1]))


def _diff(root: Path, path: str, **kwargs) -> git_read.FileDiff:
    return asyncio.run(git_read.file_diff(str(root), path, **kwargs))


def _same(found: git_read.FileDiff, expected: tuple[list[str], tuple[int, int]]) -> None:
    hunks, (additions, deletions) = expected
    assert list(found.lines) == hunks
    assert (found.additions, found.deletions) == (additions, deletions)


@pytest.fixture
def history(repo):
    git, root = repo
    lines = [f"line {i}\n" for i in range(40)]
    _write(root, "a.txt", "".join(lines))
    _write(root, "c.txt", "".join(lines))
    _write(root, "d.txt", "gone\nsoon\n")
    _write(root, "tail.txt", "no newline")
    first = _commit(git, root, "first")
    lines[5] = "changed 5\n"
    _write(root, "a.txt", "".join(lines))
    _commit(git, root, "second")
    lines[30] = "worktree 30\n"
    lines.insert(20, "inserted\n")
    _write(root, "a.txt", "".join(lines))
    _write(root, "c.txt", "staged\n" + "".join(lines[:39]))
    git(root, "add", "c.txt")
    _write(root, "c.txt", "staged\n" + "".join(lines[:38]) + "more\n")
    (root / "d.txt").unlink()
    _write(root, "tail.txt", "no newline\nnow two")
    return git, root, first


def test_diff_against_head_index_and_a_commit_match_git(history):
    git, root, first = history
    _same(_diff(root, "a.txt"), _git_diff(git, root, "HEAD", "--", "a.txt"))
    _same(_diff(root, "a.txt", base=first), _git_diff(git, root, first, "--", "a.txt"))
    _same(_diff(root, "c.txt", base="INDEX"), _git_diff(git, root, "--", "c.txt"))
    _same(_diff(root, "c.txt", against="index"), _git_diff(git, root, "--cached", "--", "c.txt"))
    _same(_diff(root, "tail.txt"), _git_diff(git, root, "HEAD", "--", "tail.txt"))
    deleted = _diff(root, "d.txt")
    _same(deleted, _git_diff(git, root, "HEAD", "--", "d.txt"))
    assert deleted.status == "deleted" and deleted.hash is None
    found = _diff(root, "a.txt")
    assert found.status == "modified" and not found.binary and not found.hidden
    assert found.hash == git(root, "hash-object", "a.txt").stdout.decode().strip()


def test_diff_of_new_unchanged_binary_and_large_files(history):
    git, root, _first = history
    _write(root, "new.txt", "one\ntwo\n")
    added = _diff(root, "new.txt")
    assert (added.status, added.additions, added.deletions) == ("added", 2, 0)
    assert added.lines == ("@@ -0,0 +1,2 @@", "+one", "+two")
    unchanged = _diff(root, "tail.txt", base="INDEX", against="index")
    assert unchanged.status == "unchanged" and unchanged.lines == () and unchanged.additions == 0
    _write(root, "bin.dat", b"a\0b")
    assert _diff(root, "bin.dat").binary
    _write(root, "big.txt", "x\n" * (git_read.MAX_DIFF_BYTES // 2 + 1))
    big = _diff(root, "big.txt")
    assert big.too_large and big.additions is None and big.hash is not None
    missing = _diff(root, "nowhere.txt")
    assert missing.status == "unchanged" and missing.hash is None


def test_files_too_large_to_compare(repo, monkeypatch):
    git, root = repo
    _write(root, "big.txt", "x\n" * (git_read.MAX_DIFF_BYTES // 2 + 1))
    _write(root, "small.txt", "s\n")
    _commit(git, root)
    _write(root, "big.txt", "changed\n")  # 舊的那邊太大：不整份讀進來
    old_big = _diff(root, "big.txt")
    assert (old_big.status, old_big.too_large, old_big.additions) == ("modified", True, None)
    _write(root, "new/dir/x.txt", "x\n")  # HEAD 裡沒有這個資料夾
    assert _diff(root, "new/dir/x.txt").status == "added"
    monkeypatch.setattr(git_read, "MAX_OBJECT_BYTES", 4)  # 工作區的檔超過就不讀內容
    _write(root, "small.txt", "longer\n")
    new_big = _diff(root, "small.txt")
    assert (new_big.status, new_big.too_large, new_big.hash) == ("modified", True, None)
    found = _status(root)
    assert ("small.txt", ".M") in _mine(found) and found.approximate


def test_changed_since_compares_the_content_id(history):
    git, root, _first = history
    now = git(root, "hash-object", "a.txt").stdout.decode().strip()
    assert not _diff(root, "a.txt", expect=now).changed_since
    assert _diff(root, "a.txt", expect="0" * 40).changed_since
    assert not _diff(root, "a.txt").changed_since


def test_max_lines_cuts_the_output(history):
    _git, root, _first = history
    found = _diff(root, "a.txt", max_lines=2)
    assert len(found.lines) == 2 and found.truncated
    assert (found.additions, found.deletions) == (2, 1)


# --- log、分支、HEAD ------------------------------------------------------------------------------


def _commit_at(git, root, monkeypatch, name: str, when: int) -> str:
    monkeypatch.setenv("GIT_COMMITTER_DATE", f"{EPOCH + when} +0000")
    monkeypatch.setenv("GIT_AUTHOR_DATE", f"{EPOCH + when} +0000")
    _write(root, name, name)
    return _commit(git, root, name)


def test_a_shallow_clone_logs_up_to_its_edge(repo, tmp_path):
    """淺複製：``shallow`` 列的 commit 的父 commit 不在，log 到那裡為止（和 git 一樣）."""
    git, root = repo
    for i in range(4):
        _write(root, "a.txt", f"{i}\n")
        _commit(git, root, f"c{i}")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--depth", "2", root.as_uri(), str(clone))
    expected = git(clone, "log", "--format=%H").stdout.decode().split()
    assert [c.id for c in asyncio.run(git_read.log(str(clone)))] == expected
    assert len(expected) == 2


def test_log_order_matches_git_even_within_one_second(repo, monkeypatch):
    git, root = repo
    _commit_at(git, root, monkeypatch, "c1", 100)
    _commit_at(git, root, monkeypatch, "c2", 200)
    git(root, "checkout", "-q", "-b", "side")
    _commit_at(git, root, monkeypatch, "s1", 300)
    _commit_at(git, root, monkeypatch, "s2", 300)
    git(root, "checkout", "-q", "main")
    _commit_at(git, root, monkeypatch, "m1", 300)
    _commit_at(git, root, monkeypatch, "m2", 300)
    monkeypatch.setenv("GIT_COMMITTER_DATE", f"{EPOCH + 300} +0000")
    git(root, "merge", "-q", "--no-ff", "-m", "merge", "side")
    expected = git(root, "log", "--format=%H").stdout.decode().split()
    found = asyncio.run(git_read.log(str(root)))
    assert [c.id for c in found] == expected and len(expected) == 7
    assert found[0].subject == "merge" and found[0].time == EPOCH + 300
    assert [c.id for c in asyncio.run(git_read.log(str(root), 3))] == expected[:3]
    assert asyncio.run(git_read.log(str(root), 0)) == []
    assert len(asyncio.run(git_read.log(str(root), 10_000))) == 7


def test_branches_and_head_summary_match_git(repo, tmp_path):
    git, root = repo
    _write(root, "a.txt", "a\n")
    head = _commit(git, root, "subject line\n\nbody")
    git(root, "branch", "side")
    git(root, "branch", "feature/x")
    git(root, "pack-refs", "--all")
    git(root, "branch", "loose")
    git(root, "worktree", "add", "-q", "-b", "wtb", str(tmp_path / "wt"))
    refs = git(root, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads")
    expected = [tuple(line.split()) for line in refs.stdout.decode().splitlines()]
    branch, listed = asyncio.run(git_read.branches(str(root)))
    assert branch == "main" and listed == sorted(expected)
    summary = asyncio.run(git_read.head_summary(str(root)))
    shown = git(root, "log", "-1", "--format=%H%x00%s%x00%an%x00%ct").stdout.decode().strip()
    oid, subject, author, when = shown.split("\0")
    assert (summary.state, summary.branch, summary.detached) == (git_read.OK, "main", None)
    assert summary.head == git_read.CommitInfo(oid, oid[:7], subject, int(when), author)
    assert oid == head and [(w.name, w.branch) for w in summary.worktrees] == [("wt", "wtb")]
    git(root, "checkout", "-q", "--detach")
    detached = asyncio.run(git_read.head_summary(str(root)))
    assert (detached.branch, detached.detached) == (None, head)


# --- 回合快照 ------------------------------------------------------------------------------------


def _later(root: Path, name: str) -> None:
    """mtime 往後挪（同一秒內重寫也看得出碰過）."""
    path = root / name
    info = path.stat()
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 5_000_000_000))


def test_turn_changes_list_what_the_turn_changed(repo):
    git, root = repo
    for name in ["a.txt", "b.txt", "c.txt", "dirty.txt", "x/keep.txt"]:
        _write(root, name, f"{name}\n" * 4)
    _write(root, ".gitignore", "*.log\n")
    base = _commit(git, root, "base")
    _write(root, "dirty.txt", "dirty before the turn\n")
    before = asyncio.run(git_read.snapshot(str(root)))
    assert before.state == git_read.OK and before.head == base
    assert "a.txt" in before.clean and "dirty.txt" not in before.clean
    _write(root, "a.txt", "a.txt\n" * 3 + "changed\n")
    (root / "b.txt").unlink()
    _write(root, "c.txt", "c.txt\n" * 4)  # 碰過、內容一樣：開始時乾淨就不列
    _later(root, "c.txt")
    _write(root, "dirty.txt", "dirty before the turn\n")  # 開始時就髒：碰過就列
    _later(root, "dirty.txt")
    _write(root, "new.txt", "one\ntwo\n")
    _write(root, "skip.log", "ignored\n")
    _write(root, "committed.txt", "c\n")
    git(root, "add", "committed.txt")
    git(root, "commit", "-q", "-m", "during the turn")
    after = asyncio.run(git_read.compare_snapshots(str(root), before))
    assert after.state == git_read.OK and after.base == base and after.head == _head(git, root)
    assert after.commits == 1 and not after.config_changed and not after.truncated
    shown = {f.path: (f.change, f.additions, f.deletions) for f in after.files}
    assert shown == {
        "a.txt": ("modified", 1, 1),
        "b.txt": ("deleted", 0, 4),
        "dirty.txt": ("modified", 1, 4),
        "new.txt": ("added", 2, 0),
        "committed.txt": ("added", 1, 0),
    }
    a_txt = next(f for f in after.files if f.path == "a.txt")
    assert a_txt.hash == git(root, "hash-object", "a.txt").stdout.decode().strip()


def test_turn_changes_count_commits_and_cut_long_lists(repo, monkeypatch):
    git, root = repo
    _write(root, "a.txt", "a\n")
    _commit(git, root)
    before = asyncio.run(git_read.snapshot(str(root)))
    for i in range(3):
        _write(root, f"n{i}.txt", "n\n")
        _commit(git, root, f"c{i}")
    monkeypatch.setattr(git_read, "MAX_TURN_FILES", 2)
    after = asyncio.run(git_read.compare_snapshots(str(root), before))
    assert (after.commits, after.truncated, len(after.files)) == (3, True, 2)


def test_going_back_to_an_older_commit_adds_no_commits(repo, monkeypatch):
    """回合中 ``reset`` 回舊的 commit：開始的 HEAD 的祖先不算新的；祖先數不完時是不知道（None）."""
    git, root = repo
    for i in range(4):
        _write(root, "a.txt", f"{i}\n")
        _commit(git, root, f"c{i}")
    before = asyncio.run(git_read.snapshot(str(root)))
    git(root, "reset", "-q", "--hard", "HEAD~2")
    assert asyncio.run(git_read.compare_snapshots(str(root), before)).commits == 0
    monkeypatch.setattr(git_read, "MAX_TURN_ANCESTORS", 1)  # 只標得到開始的 HEAD
    assert asyncio.run(git_read.compare_snapshots(str(root), before)).commits is None


def _count(git, root, base: str) -> int:
    return int(git(root, "rev-list", "--count", f"{base}..HEAD").stdout)


def test_turn_commits_through_a_merge_match_git(repo):
    git, root = repo
    _write(root, "a.txt", "0\n")
    old = _commit(git, root, "old")
    _write(root, "a.txt", "1\n")
    base = _commit(git, root, "base")
    before = asyncio.run(git_read.snapshot(str(root)))
    git(root, "checkout", "-q", "-b", "side", old)  # 從開始的 HEAD 之前分出去
    _write(root, "s.txt", "s\n")
    _commit(git, root, "side")
    git(root, "checkout", "-q", "main")
    git(root, "merge", "-q", "--no-edit", "side")
    after = asyncio.run(git_read.compare_snapshots(str(root), before))
    assert after.commits == _count(git, root, base) == 2


def test_reset_then_commit_counts_like_git(repo):
    git, root = repo
    for i in range(4):
        _write(root, "a.txt", f"{i}\n")
        base = _commit(git, root, f"c{i}")
    before = asyncio.run(git_read.snapshot(str(root)))
    git(root, "reset", "-q", "--hard", "HEAD~2")
    _write(root, "a.txt", "z\n")
    _commit(git, root, "z")
    after = asyncio.run(git_read.compare_snapshots(str(root), before))
    assert after.commits == _count(git, root, base) == 1


def _fast_commits(git, root, count: int) -> None:
    """``git fast-import`` 一次在 ``tip`` 分支建 ``count`` 個 commit（一個一個 commit 太慢）."""
    stream = b""
    for i in range(count):
        message, content = b"c%d\n" % i, b"%d\n" % i
        stream += b"commit refs/heads/tip\ncommitter t <t@t> %d +0000\n" % (EPOCH + i)
        stream += b"data %d\n%s" % (len(message), message)
        stream += b"M 644 inline a.txt\ndata %d\n%s\n" % (len(content), content)
    git(root, "fast-import", "--quiet", input=stream)


def _amend_turn(git, root, start: str) -> int | None:
    git(root, "checkout", "-q", "-f", "-B", "main", start)
    before = asyncio.run(git_read.snapshot(str(root)))
    git(root, "commit", "-q", "--amend", "-m", "amended")
    return asyncio.run(git_read.compare_snapshots(str(root), before)).commits


def test_long_histories_say_unknown_rather_than_a_wrong_count(repo):
    """祖先超過 ``MAX_TURN_ANCESTORS``、又有路沒停在開始的 HEAD：回 None，不給可能錯的數字."""
    git, root = repo
    _fast_commits(git, root, 320)
    git(root, "checkout", "-q", "-B", "main", "tip")
    base = _head(git, root)
    before = asyncio.run(git_read.snapshot(str(root)))
    git(root, "reset", "-q", "--hard", "tip~260")  # 回到很舊的再 commit：git 說 1
    _write(root, "a.txt", "z\n")
    _commit(git, root, "z")
    after = asyncio.run(git_read.compare_snapshots(str(root), before))
    assert (after.commits, _count(git, root, base)) == (None, 1)
    git(root, "checkout", "-q", "-B", "main", "tip~60")
    before = asyncio.run(git_read.snapshot(str(root)))
    git(root, "reset", "-q", "--soft", "tip")  # 260 個舊的加 60 個新的：便宜的方法和上面分不出來
    assert asyncio.run(git_read.compare_snapshots(str(root), before)).commits is None
    assert _amend_turn(git, root, "tip~60") is None  # 260 個
    assert _amend_turn(git, root, "tip~220") == 1  # 100 個：祖先標得完


def test_config_and_ignore_rule_changes_are_flagged(repo):
    git, root = repo
    _write(root, "a.txt", "a\n")
    _commit(git, root)
    before = asyncio.run(git_read.snapshot(str(root)))
    git(root, "config", "core.fake", "1")
    assert asyncio.run(git_read.compare_snapshots(str(root), before)).config_changed
    before = asyncio.run(git_read.snapshot(str(root)))
    _write(root, "sub/.gitignore", "*\n")
    changed = asyncio.run(git_read.compare_snapshots(str(root), before))
    assert changed.config_changed and changed.commits == 0


def _turn(root, change) -> git_read.TurnChanges:
    before = asyncio.run(git_read.snapshot(str(root)))
    change()
    return asyncio.run(git_read.compare_snapshots(str(root), before))


def test_turn_changes_show_other_repos_and_names_they_do_not_read(repo):
    """回合卡片不無聲藏東西：另一個 repo 列成一個資料夾，不安全的名稱列成「無法顯示」."""
    git, root = repo
    _write(root, "keep~1.py", "k\n")
    _commit(git, root)

    def change() -> None:
        for folder in ("tools", "empty", "short"):
            _write(root, f"{folder}/x.txt", "x\n")
        (root / "tools" / ".git").mkdir()
        _write(root, "empty/.git", b"")
        (root / "short" / "git~1").mkdir()
        for name in ("evil~1.py", "run~12", "dir~1/in.txt"):
            _write(root, name, "e\n")
        _write(root, "keep~1.py", "changed\n")
        _later(root, "keep~1.py")

    after = _turn(root, change)
    shown = {f.path: (f.change, f.additions, f.hash) for f in after.files}
    folder, odd = ("added", None, None), ("unreadable", None, None)
    assert shown == {
        "tools/": folder, "empty/": folder, "short/": folder,
        "evil~1.py": odd, "run~12": odd, "keep~1.py": odd,
    }  # fmt: skip
    assert after.approximate and after.unlisted == 1  # dir~1 裡面沒看


def test_a_new_file_from_before_the_turn_deleted_in_it_is_listed(repo):
    """回合開始時還沒進 git 的檔，回合中被刪：卡片列成刪除（沒有行數）."""
    git, root = repo
    _write(root, "a.txt", "a\n")
    _commit(git, root)
    _write(root, "scratch.txt", "s\n")
    after = _turn(root, lambda: (root / "scratch.txt").unlink())
    shown = [(f.path, f.change, f.additions, f.deletions, f.hash) for f in after.files]
    assert shown == [("scratch.txt", "deleted", None, None, None)]


def test_a_folder_taken_as_another_repo_marks_the_card_approximate(repo):
    """假的或空的 ``.git`` 也讓那個資料夾整個當成另一個 repo（裡面看不到）：標 ``approximate``."""
    git, root = repo
    _write(root, "a.txt", "a\n")
    _commit(git, root)
    assert not _turn(root, lambda: _write(root, "b.txt", "b\n")).approximate
    assert _turn(root, lambda: (root / "tools" / ".git").mkdir(parents=True)).approximate
    shutil.rmtree(root / "tools")
    assert _turn(root, lambda: _write(root, "empty/.git", b"")).approximate


@pytest.mark.skipif(ON_WINDOWS, reason="Windows 不能建這些名稱")
def test_turn_changes_show_names_windows_cannot_have(repo):
    git, root = repo
    _write(root, "a.txt", "a\n")
    _commit(git, root)

    def change() -> None:
        for name in ("a:b", "con.py", "dot.", "bell\x07.txt"):
            _write(root, name, "n\n")

    shown = {f.path: f.change for f in _turn(root, change).files}
    assert shown == dict.fromkeys(["a:b", "con.py", "dot.", "bell\\x07.txt"], "unreadable")


def test_names_with_lone_surrogates_are_unreadable_not_errors(repo):
    """孤立代理字元的名稱（Linux 上是非 UTF-8 的位元組）編不成 UTF-8：不讀、不列進狀態、不丟例外."""
    git, root = repo
    _write(root, "a.txt", "a\n")
    _commit(git, root)
    odd = "x\udcff.txt"
    after = _turn(root, lambda: [_write(root, name, "n\n") for name in (odd, "visible.txt")])
    assert {f.path: f.change for f in after.files} == {
        "x\\udcff.txt": "unreadable", "visible.txt": "added",
    }  # fmt: skip
    assert after.approximate and after.unlisted == 1
    found = _status(root)
    assert found.approximate and _mine(found) == {("visible.txt", "??")}
    with pytest.raises(git_read.GitStateError) as caught:
        asyncio.run(git_read.file_diff(str(root), odd))
    assert (caught.value.state, caught.value.reason) == (git_read.BAD_REQUEST, "path")


@pytest.mark.skipif(not ON_WINDOWS, reason="只有 Windows 會把這些名稱當成別的檔")
def test_names_windows_turns_into_other_files_are_never_looked_up(repo):
    r"""``\\?\`` 建的結尾點、結尾空白與裝置名稱：lstat 會拿到別的東西或沒有，一律記成不讀的."""
    git, root = repo
    _write(root, "dot", "plain\n")  # 「dot.」照一般路徑 lstat 拿到的是它
    _commit(git, root)
    names = ("dot.", "space ", "con.py", "nul.txt", "aux")
    raw = [f"\\\\?\\{root}\\{name}" for name in names]

    def create() -> None:
        for path in raw:
            with open(path, "wb") as handle:
                handle.write(b"n\n")

    def remove() -> None:
        for path in raw:
            with contextlib.suppress(FileNotFoundError):
                os.remove(path)

    try:
        created = _turn(root, create)
        assert created.approximate and created.unlisted == len(names)
        removed = _turn(root, remove)  # 出現與消失都看得到
        for after in (created, removed):
            assert {f.path: f.change for f in after.files} == dict.fromkeys(names, "unreadable")
    finally:
        remove()


def test_a_snapshot_that_could_not_be_taken_carries_its_state(tmp_path):
    root = tmp_path / "plain"
    root.mkdir()
    before = asyncio.run(git_read.snapshot(str(root)))
    assert before.state == git_read.NO_GIT
    after = asyncio.run(git_read.compare_snapshots(str(root), before))
    assert (after.state, after.files, after.commits) == (git_read.NO_GIT, (), None)


def test_a_card_that_could_not_be_read_has_no_commit_count(repo):
    """回合中 HEAD 改成 tag：卡片讀不了，commit 數是 None（不是 0，F3）."""
    git, root = repo
    _write(root, "a.txt", "a\n")
    _commit(git, root)
    turn = _turn(root, lambda: _write(root, ".git/HEAD", "ref: refs/tags/v1\n"))
    assert (turn.state, turn.commits) == (git_read.UNSUPPORTED, None)


# --- 和 git 不同：gitdir 在專案根裡 ---------------------------------------------------------


def test_a_gitdir_inside_the_project_is_not_listed_as_new_files(tmp_path, monkeypatch):
    """``git init --separate-git-dir src/fake``：git 把 gitdir 列成新檔，Touka 不列也不進快照."""
    git = real_git(monkeypatch, tmp_path / "home", SETTINGS)
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    git(root, "init", "-q", "--separate-git-dir", "src/fake")
    _write(root, "a.txt", "a\n")
    _write(root, "src/real.txt", "r\n")
    git(root, "add", "a.txt")
    expected = {(p, xy) for p, xy in _git_status(git, root) if not p.startswith("src/fake/")}
    assert any(p.startswith("src/fake/") for p, _xy in _git_status(git, root))  # git 會列
    assert _mine(_status(root)) == expected == {("a.txt", "A."), ("src/real.txt", "??")}
    snap = asyncio.run(git_read.snapshot(str(root)))
    assert not any(p.startswith("src/fake/") for p in snap.files)
    assert "src/fake/config" in snap.meta
    with pytest.raises(git_read.GitStateError) as caught:  # gitdir 裡的檔不給 diff
        asyncio.run(git_read.file_diff(str(root), "src/fake/config"))
    assert (caught.value.state, caught.value.reason) == (git_read.BAD_REQUEST, "path")


def _separate(tmp_path, monkeypatch, gitdir: str):
    git = real_git(monkeypatch, tmp_path / "home", SETTINGS)
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "--separate-git-dir", gitdir)
    _write(root, "a.txt", "a\n")
    return root


def test_the_gitdir_is_matched_without_case(tmp_path, monkeypatch):
    """gitdir 逐段不分大小寫比：``GD/config`` 在 Windows 上就是 ``gd/config``，也不給 diff."""
    root = _separate(tmp_path, monkeypatch, "gd")
    with pytest.raises(git_read.GitStateError) as caught:
        asyncio.run(git_read.file_diff(str(root), "GD/config"))
    assert (caught.value.state, caught.value.reason) == (git_read.BAD_REQUEST, "path")


@pytest.mark.skipif(not ON_WINDOWS, reason="分大小寫的檔案系統上 GD 和 gd 是兩個資料夾")
def test_a_gitdir_written_in_another_case_is_still_the_gitdir(tmp_path, monkeypatch):
    """``.git`` 寫 ``gitdir: GD``、磁碟上是 ``gd``：狀態不列 git 內部檔，改設定看得到."""
    root = _separate(tmp_path, monkeypatch, "gd")
    (root / ".git").unlink()  # Windows 上 git 把它設成隱藏檔，不能直接覆寫
    _write(root, ".git", "gitdir: GD\n")
    found = _status(root)
    assert found.approximate and _mine(found) == {("a.txt", "??")}  # 只差大小寫：標可能不準
    before = asyncio.run(git_read.snapshot(str(root)))
    with (root / "gd" / "config").open("a") as handle:
        handle.write("[core]\n\tfake = 1\n")
    assert asyncio.run(git_read.compare_snapshots(str(root), before)).config_changed


@pytest.mark.skipif(ON_WINDOWS, reason="Windows 上 GD 和 gd 是同一個資料夾")
def test_a_folder_differing_from_the_gitdir_only_in_case_is_left_out_as_approximate(
    tmp_path, monkeypatch
):
    root = _separate(tmp_path, monkeypatch, "gd")
    _write(root, "GD/x.txt", "x\n")
    found = _status(root)
    assert found.approximate and _mine(found) == {("a.txt", "??")}


def test_a_gitdir_or_commondir_elsewhere_in_the_project_marks_everything_approximate(repo):
    """gitdir／commondir 是專案根裡別的資料夾：裡面的檔不列，狀態與卡片一律標可能不準（F1）."""
    git, root = repo
    _write(root, "src/main.py", "m\n")
    _commit(git, root)
    assert not _status(root).approximate  # 一般的 .git 不標
    (root / "src" / "gd").mkdir()
    for name in os.listdir(root / ".git"):  # objects、refs、config 在 src，HEAD 與 index 在 src/gd
        place = ("src", "gd") if name in {"HEAD", "index"} else ("src",)
        os.replace(root / ".git" / name, root.joinpath(*place, name))
    _write(root, "src/gd/commondir", "..\n")
    (root / ".git").rmdir()
    _write(root, ".git", "gitdir: src/gd\n")
    turn = _turn(root, lambda: _write(root, "src/main.py", "changed\n"))
    assert turn.approximate and _status(root).approximate  # git 是 " M"，這裡看不到
    renamed = root.parent / "renamed"  # .git 改名成 gd：回合中只在 gd 裡新增檔
    renamed.mkdir()
    git(renamed, "init", "-q", "--separate-git-dir", "gd")
    turn = _turn(renamed, lambda: _write(renamed, "gd/objects/stash/tool.py", "t\n"))
    assert turn.approximate and _status(renamed).approximate  # git 會列成 ??


def _short_name(path: Path) -> str:
    """Windows 的 8.3 短名；別的平台（或磁碟沒開短名）用字面值，測拒絕那一段."""
    buffer = ctypes.create_unicode_buffer(1024)
    if ON_WINDOWS and ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, 1024):
        short = os.path.basename(buffer.value)
        return short if "~" in short else "GITDIR~1"
    return "GITDIR~1"


def test_a_gitdir_written_as_a_short_name_is_refused(tmp_path, monkeypatch):
    """``gitdir: GITDIR~1``：Windows 上是 gitdirectorylong，逐段比不出來（內容會被當成工作區檔）."""
    root = _separate(tmp_path, monkeypatch, "gitdirectorylong")
    short = _short_name(root / "gitdirectorylong")
    (root / ".git").unlink()
    _write(root, ".git", f"gitdir: {short}\n")
    assert _status(root).state == git_read.OUTSIDE
    with pytest.raises(git_read.GitStateError) as caught:
        asyncio.run(git_read.file_diff(str(root), "gitdirectorylong/config"))
    assert caught.value.state == git_read.OUTSIDE
