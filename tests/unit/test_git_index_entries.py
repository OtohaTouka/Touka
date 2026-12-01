"""index 的每一項（狀態、快照、commit 檢查用）：``read_index_entries``.

和 ``read_index`` 同一套檢查（版本、擴充段、檢查碼、長度上限），另外回每一項的 stat（含 ctime）、
物件編號、stage 與三個旗標（intent-to-add、skip-worktree、assume-unchanged）。``read_index`` 的
行為不變（``test_git_index_security.py`` 照舊釘住）。
"""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

import pytest
from src.services import execution_broker
from src.utils import git_index
from src.utils.git_index import GitIndexError, read_index, read_index_entries

from tests.support.git_builders import (
    EXECUTABLE,
    GITLINK,
    LINK,
    REGULAR,
    TREE,
    index_entry,
    index_file,
    resign,
)

if TYPE_CHECKING:
    from pathlib import Path

LIMIT = 100
BLOB = "0123456789abcdef0123456789abcdef01234567"


def test_every_field_of_an_entry_is_read():
    data = index_file(
        [
            index_entry(
                b"src/app.py", EXECUTABLE, oid=BLOB, stat=(11, 12, 13, 14, 15, 16, 17, 18, 19)
            )
        ]
    )
    (entry,) = read_index_entries(data, max_entries=LIMIT)
    assert entry.name == b"src/app.py" and entry.mode == EXECUTABLE and entry.oid == BLOB
    assert entry.ctime == (11, 12) and entry.mtime == (13, 14)
    assert (entry.dev, entry.ino, entry.uid, entry.gid, entry.size) == (15, 16, 17, 18, 19)
    assert entry.stage == 0 and entry.kind == "file"
    assert not (entry.intent_to_add or entry.skip_worktree or entry.assume_unchanged)


def test_flags_and_stages_are_reported_per_entry():
    data = index_file(
        [
            index_entry(b"a.txt", stage=1),
            index_entry(b"a.txt", stage=2),
            index_entry(b"a.txt", stage=3),
            index_entry(b"hidden", assume=True),
            index_entry(b"new.txt", extended=0x2000),
            index_entry(b"sparse.txt", extended=0x4000),
            index_entry(b"link", LINK),
            index_entry(b"vendor", GITLINK),
        ],
        version=3,
    )
    entries = read_index_entries(data, max_entries=LIMIT)
    assert [(e.name, e.stage) for e in entries[:3]] == [(b"a.txt", 1), (b"a.txt", 2), (b"a.txt", 3)]
    by_name = {e.name: e for e in entries[3:]}
    assert by_name[b"hidden"].assume_unchanged
    assert by_name[b"new.txt"].intent_to_add and not by_name[b"new.txt"].skip_worktree
    assert by_name[b"sparse.txt"].skip_worktree and not by_name[b"sparse.txt"].intent_to_add
    assert by_name[b"link"].kind == "link" and by_name[b"vendor"].kind == "submodule"


def test_unknown_extended_flag_bits_are_refused():
    """git 只定義兩個延伸旗標，其他位元是保留的：讀不懂就不猜."""
    data = index_file([index_entry(b"x", extended=0x0001)], version=3)
    with pytest.raises(GitIndexError) as raised:
        read_index_entries(data, max_entries=LIMIT)
    assert raised.value.reason == git_index.INDEX_UNSUPPORTED


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (index_file([index_entry(b"x")] * 3), git_index.INDEX_TOO_LARGE),
        (index_file([index_entry(b"d", TREE)]), git_index.INDEX_UNSUPPORTED),  # sparse 的資料夾項目
        (index_file([index_entry(b"x", 0o060644)]), git_index.INDEX_INVALID),  # 區塊裝置
        (
            index_file([index_entry(b"x")], extensions=b"link" + bytes(4)),
            git_index.INDEX_UNSUPPORTED,
        ),
        (resign(index_file([index_entry(b"x")])[:-21]), git_index.INDEX_INVALID),
    ],
)
def test_the_same_checks_as_read_index(data, reason):
    with pytest.raises(GitIndexError) as raised:
        read_index_entries(data, max_entries=2)
    assert raised.value.reason == reason


def test_read_index_is_unchanged():
    data = index_file(
        [index_entry(b"a", stage=1), index_entry(b"a", stage=2), index_entry(b"l", LINK)]
    )
    found = read_index(data, max_entries=LIMIT)
    assert found.files == (b"a",) and found.links == (b"l",)


def test_regular_mode_variants_stay_files():
    data = index_file([index_entry(b"x", REGULAR), index_entry(b"y", 0o100664)])
    assert [e.kind for e in read_index_entries(data, max_entries=LIMIT)] == ["file", "file"]


# --- 真的 git 產生的 index ----------------------------------------------------------------

GIT = shutil.which("git")
_NEUTRAL = (
    "-c",
    "core.splitIndex=false",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "feature.manyFiles=false",
)


def _git(repo: Path, *args: str) -> str:
    assert GIT is not None
    done = execution_broker.run_sync(
        [GIT, "-C", str(repo), *_NEUTRAL, *args], capture_output=True, check=True, text=True
    )
    return done.stdout


@pytest.mark.parametrize("version", ["2", "3", "4"])
def test_entries_written_by_git_match_ls_files(tmp_path, version):
    if GIT is None:
        pytest.skip("git is not installed here")
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    for rel in ("a.txt", "src/b.py", "src/c.py"):
        (repo / rel).write_text(rel, encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "a.txt", "src/b.py")
    _git(repo, "add", "-N", "src/c.py")
    _git(repo, "update-index", "--skip-worktree", "src/b.py")
    _git(repo, "update-index", "--index-version", version)
    entries = read_index_entries((repo / ".git" / "index").read_bytes(), max_entries=LIMIT)
    listed = {}
    for line in _git(repo, "ls-files", "-s").splitlines():
        meta, path = line.split("\t")
        listed[path.encode()] = meta.split()[1]
    assert {e.name: e.oid for e in entries} == listed
    by_name = {e.name: e for e in entries}
    assert by_name[b"src/b.py"].skip_worktree and by_name[b"src/c.py"].intent_to_add
    assert by_name[b"a.txt"].size == len("a.txt") and by_name[b"a.txt"].mtime[0] > 0
