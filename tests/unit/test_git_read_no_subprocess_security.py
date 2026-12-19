"""讀 git 的路徑完全不啟動子程序（ADR-0332 決定 9 的延伸：讀取擴大到物件與 refs，仍不跑 git）.

repo 是代理人寫得到的；跑 git 會讓 repo 設定的 filter、fsmonitor、延遲抓取在不需要核准的「看」裡
執行程式。這裡把每個能啟動子程序的入口（``execution_broker``、``subprocess``、``os`` 的 exec／spawn
家族）換成會失敗的替身，再用 RM 讀一個手工組的 repo（loose、pack、delta、refs、config、index、
worktrees）——全部仍要成功，替身一次都沒被叫到。repo 用 ``git_builders`` 寫，不需要 git。
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest
from src.services import execution_broker, git_read
from src.services.resource_manager import resource_manager
from src.utils import git_index, git_refs
from src.utils.git_config import MAX_CONFIG_BYTES, parse_config
from src.utils.git_index import read_index_entries
from src.utils.git_objects import ObjectStore, flatten_tree, parse_commit
from src.utils.repo_paths import split_repo_path
from src.utils.secrets import find_secrets

from tests.support.git_builders import (
    REGULAR,
    TREE,
    PackBuilder,
    commit,
    index_entry,
    index_file,
    loose,
    object_id,
    tree,
)

if TYPE_CHECKING:
    from pathlib import Path

GIT = (".git",)
SPAWNERS = [
    (execution_broker, "spawn_exec"),
    (execution_broker, "run_sync"),
    (subprocess, "Popen"),
    (subprocess, "run"),
    (subprocess, "call"),
    (subprocess, "check_call"),
    (subprocess, "check_output"),
    (os, "system"),
    (os, "popen"),
    *[(os, name) for name in dir(os) if name.startswith(("exec", "spawn", "posix_spawn"))],
]


def _write(root: Path, parts: tuple[str, ...], data: bytes) -> None:
    path = root.joinpath(*parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "project"
    base = b"shared line\n" * 50
    readme = b"# readme\n"
    _write(root, ("README.md",), readme)
    _write(root, (".git", "HEAD"), b"ref: refs/heads/main\n")
    _write(root, (".git", "config"), b"[core]\n\trepositoryformatversion = 0\n\tbare = false\n")
    builder = PackBuilder()
    blob = builder.add("blob", base)
    newer = builder.add_ofs_delta(blob, base + b"more\n")
    sub = builder.add("tree", tree([(REGULAR, b"a.txt", newer)]))
    readme_id = object_id("blob", readme)
    _write(root, (".git", "objects", readme_id[:2], readme_id[2:]), loose("blob", readme))
    top_data = tree([(REGULAR, b"README.md", readme_id), (TREE, b"src", sub)])
    top = object_id("tree", top_data)
    _write(root, (".git", "objects", top[:2], top[2:]), loose("tree", top_data))
    head_data = commit(top)
    head = object_id("commit", head_data)
    _write(root, (".git", "objects", head[:2], head[2:]), loose("commit", head_data))
    pack, idx = builder.build()
    name = "pack-" + "f" * 40
    _write(root, (".git", "objects", "pack", name + ".pack"), pack)
    _write(root, (".git", "objects", "pack", name + ".idx"), idx)
    _write(root, (".git", "refs", "heads", "main"), head.encode() + b"\n")
    _write(root, (".git", "packed-refs"), head.encode() + b" refs/heads/old\n")
    _write(root, (".git", "worktrees", "w", "HEAD"), b"ref: refs/heads/old\n")
    _write(root, (".git", "index"), index_file([index_entry(b"README.md", oid=readme_id)]))
    return root, head


@pytest.fixture
def no_spawning(monkeypatch) -> list[str]:
    called: list[str] = []
    for owner, name in SPAWNERS:

        def refuse(*_args, _name=name, **_kwargs):
            called.append(_name)
            message = f"a read started a process: {_name}"
            raise AssertionError(message)

        monkeypatch.setattr(owner, name, refuse)
    return called


def test_every_read_path_works_without_starting_a_process(repo, no_spawning):
    root, head = repo
    dirs = resource_manager.git_dir_of(root)
    assert dirs.state == git_refs.GITDIR_OK
    assert git_refs.read_head(resource_manager, root, dirs.git_dir).branch == "main"
    assert git_refs.read_branch(resource_manager, root, dirs.common_dir, "main") == head
    assert git_refs.list_branches(resource_manager, root, dirs.common_dir) == [
        ("main", head),
        ("old", head),
    ]
    worktrees = git_refs.list_worktrees(resource_manager, root, dirs.common_dir)
    assert [w.branch for w in worktrees] == ["old"]
    raw = resource_manager.git_read(root, (*dirs.git_dir, "config"), MAX_CONFIG_BYTES)
    assert parse_config(raw).unsupported() is None
    with ObjectStore(resource_manager, root, (*dirs.common_dir, "objects")) as store:
        top = parse_commit(store.read(head, kind="commit").data)
        flat = flatten_tree(store, top.tree)
        assert set(flat) == {b"README.md", b"src/a.txt"}
        assert store.read(flat[b"src/a.txt"][1]).data.endswith(b"more\n")
    status, data = resource_manager.read_git_index(root, 1 << 20)
    assert status == git_index.INDEX_OK
    (entry,) = read_index_entries(data, max_entries=100)
    assert split_repo_path(entry.name) == ("README.md",)
    assert resource_manager.project_lstat(root, ("README.md",)) is not None
    assert find_secrets("sk-" + "x" * 20) != []
    assert no_spawning == []


def test_the_git_read_service_works_without_starting_a_process(repo, no_spawning):
    """PR 1b 的服務層（狀態、diff、log、分支、HEAD、快照與比較）也一樣，執行緒裡也不跑."""
    root, head = repo
    found = asyncio.run(git_read.status(str(root)))
    assert found.state == git_read.OK and found.head.id == head
    assert {(f.path, f.staged + f.worktree) for f in found.files} == {("src/a.txt", "D.")}
    assert asyncio.run(git_read.head_summary(str(root))).branch == "main"
    assert [c.id for c in asyncio.run(git_read.log(str(root)))] == [head]
    assert asyncio.run(git_read.branches(str(root)))[0] == "main"
    deleted = asyncio.run(git_read.file_diff(str(root), "src/a.txt"))
    assert (deleted.status, deleted.deletions) == ("deleted", 51)
    before = asyncio.run(git_read.snapshot(str(root)))
    (root / "README.md").write_bytes(b"# changed\n")
    after = asyncio.run(git_read.compare_snapshots(str(root), before))
    assert [(f.path, f.change) for f in after.files] == [("README.md", "modified")]
    assert no_spawning == []


def test_the_stand_ins_really_refuse(no_spawning):
    """替身真的換上了：呼叫就失敗並記下（不然上一條的「沒叫到」沒有意義）."""
    with pytest.raises(AssertionError):
        execution_broker.run_sync([sys.executable, "-c", "pass"])
    with pytest.raises(AssertionError):
        subprocess.Popen([sys.executable, "-c", "pass"])
    assert no_spawning == ["run_sync", "Popen"]
