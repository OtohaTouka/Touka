"""讀 git 的 refs（``utils/git_refs.py``）：HEAD、loose 與 packed-refs、分支清單、gitdir、worktrees.

主分支保護靠「HEAD 一定指一般分支、那個 ref 不能是符號 ref 或連結」：``refs/heads/alias`` 寫
``ref: refs/heads/main``、HEAD 指 alias 時，``update-ref`` 改到的其實是 main（計畫 A1 實測）。
這裡釘住：HEAD 只接受 ``ref: refs/heads/<合法名稱>``（或 detached 的編號，只給畫面用）；
讀分支時遇到符號 ref 丟 ``GIT_SYMBOLIC``、遇到連結丟 ``GIT_LINK``（RM 的部分另有測試）；
名稱照 ``git check-ref-format``；``.git`` 是檔案時的 gitdir 與 ``commondir`` 只解析成
專案根內的段落。
"""

from __future__ import annotations

import contextlib
import errno
import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from memory_server.utils.no_follow import LinkRefusedError
from src.services import resource_manager as rm_module
from src.services.resource_manager import resource_manager
from src.utils import git_config, git_index, git_objects, git_refs
from src.utils.git_objects import GitReadError
from src.utils.git_refs import (
    GitDirs,
    is_branch_name,
    list_branches,
    list_worktrees,
    parse_commondir,
    parse_gitdir_file,
    parse_head,
    parse_packed_refs,
    parse_ref,
    read_branch,
    read_head,
    resolve_inside,
)

from tests.support.git_builders import MemoryFiles
from tests.support.links import LINK_FOLLOWED, make_dir_link
from tests.support.real_git import real_git

if TYPE_CHECKING:
    from tests.support.real_git import RealGit

A, B, C = "a" * 40, "b" * 40, "c" * 40
GIT = (".git",)


def _reason(call) -> str:
    with pytest.raises(GitReadError) as raised:
        call()
    return raised.value.reason


def test_head_on_a_branch_and_detached():
    head = parse_head(b"ref: refs/heads/feature/x\n")
    assert head.branch == "feature/x" and head.detached is None
    head = parse_head(A.encode() + b"\n")
    assert head.branch is None and head.detached == A


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b"ref: refs/tags/v1\n", git_objects.GIT_UNSUPPORTED),
        (b"ref: refs/remotes/origin/main\n", git_objects.GIT_UNSUPPORTED),
        (b"ref: HEAD\n", git_objects.GIT_UNSUPPORTED),
        (b"ref: refs/heads/../main\n", git_objects.GIT_INVALID),
        (b"ref: refs/heads/a b\n", git_objects.GIT_INVALID),
        (b"ref: refs/heads/\n", git_objects.GIT_INVALID),
        (b"ref: refs/heads/main\nextra\n", git_objects.GIT_INVALID),
        (b"refs/heads/main\n", git_objects.GIT_INVALID),
        (A.upper().encode(), git_objects.GIT_INVALID),
        (b"", git_objects.GIT_INVALID),
        (b"ref: refs/heads/\xff\n", git_objects.GIT_INVALID),
    ],
)
def test_head_must_name_a_branch_or_a_commit(data, reason):
    assert _reason(lambda: parse_head(data)) == reason


@pytest.mark.parametrize(
    "name",
    ["main", "feature/login", "fix-1.2", "用戶/分支", "a.b", "x@y", "MASTER"],
)
def test_valid_branch_names(name):
    assert is_branch_name(name)


@pytest.mark.parametrize(
    "name",
    [
        "",
        "/a",
        "a/",
        "a//b",
        ".a",
        "a/.b",
        "a..b",
        "a.lock",
        "a/b.lock",
        "a.",
        "@",
        "a@{b",
        "a b",
        "a~b",
        "a^b",
        "a:b",
        "a?b",
        "a*b",
        "a[b",
        "a\\b",
        "a\x00b",
        "a\x7fb",
        "a\tb",
        "-a",
        "x" * 256,
    ],
)
def test_invalid_branch_names(name):
    assert not is_branch_name(name)


def test_loose_refs_and_symbolic_refs():
    assert parse_ref(A.encode() + b"\n") == A
    assert _reason(lambda: parse_ref(b"ref: refs/heads/main\n")) == git_refs.GIT_SYMBOLIC
    assert _reason(lambda: parse_ref(b"zzz\n")) == git_objects.GIT_INVALID


def test_packed_refs_are_parsed_and_peeled_lines_skipped():
    data = (
        b"# pack-refs with: peeled fully-peeled sorted \n"
        + A.encode()
        + b" refs/heads/main\n"
        + B.encode()
        + b" refs/tags/v1\n^"
        + C.encode()
        + b"\n"
        + C.encode()
        + b" refs/heads/feature/x\n"
    )
    assert parse_packed_refs(data) == {
        "refs/heads/main": A,
        "refs/tags/v1": B,
        "refs/heads/feature/x": C,
    }


@pytest.mark.parametrize(
    "data",
    [
        b"zzz refs/heads/main\n",
        A.encode() + b"\n",
        b"^" + A.encode() + b"\n",
        A.encode() + b" refs/heads/a..b\n",
    ],
)
def test_broken_packed_refs_are_invalid(data):
    assert _reason(lambda: parse_packed_refs(data)) == git_objects.GIT_INVALID


def test_too_many_packed_refs_is_too_large():
    data = b"".join(A.encode() + f" refs/heads/b{i}\n".encode() for i in range(5))
    assert _reason(lambda: parse_packed_refs(data, max_refs=4)) == git_objects.GIT_TOO_LARGE


def _repo(head: bytes = b"ref: refs/heads/main\n") -> MemoryFiles:
    files = MemoryFiles()
    files.files[(*GIT, "HEAD")] = head
    return files


def test_read_head_and_branch_prefer_loose_over_packed():
    files = _repo()
    files.files[(*GIT, "packed-refs")] = (
        A.encode() + b" refs/heads/main\n" + B.encode() + b" refs/heads/old\n"
    )
    files.files[(*GIT, "refs", "heads", "main")] = C.encode() + b"\n"
    assert read_head(files, "/p", GIT).branch == "main"
    assert read_branch(files, "/p", GIT, "main") == C
    assert read_branch(files, "/p", GIT, "old") == B
    assert read_branch(files, "/p", GIT, "unborn") is None


def test_a_branch_that_is_a_symbolic_ref_is_refused():
    """HEAD 指 alias、alias 指 main：改 alias 會改到 main."""
    files = _repo(b"ref: refs/heads/alias\n")
    files.files[(*GIT, "refs", "heads", "alias")] = b"ref: refs/heads/main\n"
    files.files[(*GIT, "refs", "heads", "main")] = A.encode() + b"\n"
    head = read_head(files, "/p", GIT)
    assert _reason(lambda: read_branch(files, "/p", GIT, head.branch)) == git_refs.GIT_SYMBOLIC


def test_reading_a_branch_with_a_bad_name_never_touches_files():
    files = _repo()
    assert _reason(lambda: read_branch(files, "/p", GIT, "../../config")) == git_objects.GIT_INVALID


def test_a_missing_head_is_invalid():
    assert _reason(lambda: read_head(MemoryFiles(), "/p", GIT)) == git_objects.GIT_INVALID


def test_branches_are_listed_from_loose_and_packed_refs():
    files = _repo()
    files.files[(*GIT, "packed-refs")] = (
        A.encode() + b" refs/heads/main\n" + B.encode() + b" refs/tags/v\n"
    )
    files.files[(*GIT, "refs", "heads", "main")] = C.encode() + b"\n"
    files.files[(*GIT, "refs", "heads", "feature", "x")] = B.encode() + b"\n"
    files.files[(*GIT, "refs", "heads", "alias")] = b"ref: refs/heads/main\n"  # 不列符號 ref
    files.files[(*GIT, "refs", "heads", "bad..name")] = A.encode() + b"\n"  # 不列不合法的名稱
    assert list_branches(files, "/p", GIT) == [("feature/x", B), ("main", C)]


def test_too_many_branches_is_too_large():
    files = _repo()
    for i in range(6):
        files.files[(*GIT, "refs", "heads", f"b{i}")] = A.encode() + b"\n"
    assert _reason(lambda: list_branches(files, "/p", GIT, max_refs=5)) == git_objects.GIT_TOO_LARGE


def test_the_head_branch_is_found_in_a_packed_refs_with_many_refs():
    """列清單有 1 萬個上限；讀單一分支只受位元組上限限制（tag 很多的 repo 也讀得到 HEAD）."""
    files = _repo()
    tags = b"".join(A.encode() + f" refs/tags/t{i}\n".encode() for i in range(git_refs.MAX_REFS))
    files.files[(*GIT, "packed-refs")] = tags + B.encode() + b" refs/heads/main\n"
    assert read_branch(files, "/p", GIT, "main") == B
    assert _reason(lambda: list_branches(files, "/p", GIT)) == git_objects.GIT_TOO_LARGE


@pytest.mark.parametrize("name", ["aux", "a|b", 'say"hi', "x<y", "lpt1.txt"])
def test_windows_unsafe_branch_names_are_skipped_alike_loose_or_packed(name):
    """git 收這些名稱，但 Windows 上不是同一個檔名：loose、packed 都不列，讀它是 ``GIT_INVALID``."""
    files = _repo()
    files.files[(*GIT, "packed-refs")] = A.encode() + f" refs/heads/{name}\n".encode()
    files.files[(*GIT, "refs", "heads", "sub", name)] = B.encode() + b"\n"
    files.files[(*GIT, "refs", "heads", "ok")] = C.encode() + b"\n"
    assert list_branches(files, "/p", GIT) == [("ok", C)]
    assert _reason(lambda: read_branch(files, "/p", GIT, name)) == git_objects.GIT_INVALID


@pytest.mark.parametrize(
    "data",
    [b"ref:refs/heads/main\n", b"ref: refs/heads/main \n\n", b"ref:\trefs/heads/main\r\n"],
)
def test_head_spellings_git_accepts(data):
    """git 讀 ref 時先去掉結尾空白，``ref:`` 後面的空白可有可無."""
    assert parse_head(data) == git_refs.Head("main", None)


def test_a_ref_with_trailing_whitespace_is_read():
    assert parse_ref(A.encode() + b" \r\n\n") == A
    assert parse_head(A.encode() + b"\t\n") == git_refs.Head(None, A)


def test_worktrees_are_listed_for_display_only():
    files = _repo()
    files.files[(*GIT, "worktrees", "wt1", "HEAD")] = b"ref: refs/heads/feature\n"
    files.files[(*GIT, "worktrees", "wt1", "gitdir")] = b"/somewhere/else/wt1/.git\n"
    files.files[(*GIT, "worktrees", "wt2", "HEAD")] = A.encode() + b"\n"
    files.files[(*GIT, "worktrees", "wt2", "gitdir")] = b"/x/wt2/.git\n"
    files.files[(*GIT, "worktrees", "wt3", "HEAD")] = b"garbage"
    found = list_worktrees(files, "/p", GIT)
    assert [(w.name, w.branch, w.path) for w in found] == [
        ("wt1", "feature", "/somewhere/else/wt1"),
        ("wt2", None, "/x/wt2"),
        ("wt3", None, ""),
    ]


def test_too_many_worktrees_is_too_large():
    files = _repo()
    for i in range(4):
        files.files[(*GIT, "worktrees", f"w{i}", "HEAD")] = A.encode()
    assert (
        _reason(lambda: list_worktrees(files, "/p", GIT, max_worktrees=3))
        == git_objects.GIT_TOO_LARGE
    )


def test_gitdir_files():
    assert parse_gitdir_file(b"gitdir: ../main/.git/worktrees/x\n") == "../main/.git/worktrees/x"
    for bad in (b"gitdir:\n", b"gitdir: a\nb\n", b"nope: x", b"gitdir: a\0b", b""):
        assert _reason(lambda bad=bad: parse_gitdir_file(bad)) == git_objects.GIT_INVALID


@pytest.mark.parametrize(
    "call",
    [
        lambda: parse_gitdir_file(b"gitdir:  ../x\n"),
        lambda: parse_gitdir_file(b"gitdir: ../x \n"),
        lambda: parse_gitdir_file(b"gitdir: ../x\t\r\n"),
        lambda: parse_commondir(b"  ../x\n"),
        lambda: parse_commondir(b"../x \n"),
    ],
)
def test_locations_with_extra_whitespace_are_invalid(call):
    """git 只去掉結尾的換行與 CR：其他空白會讓 Touka 和 git 讀到不同位置，不猜."""
    assert _reason(call) == git_objects.GIT_INVALID


def test_locations_keep_git_line_endings():
    assert parse_gitdir_file(b"gitdir: ../x\r\n") == "../x"
    assert parse_commondir(b"../..\n\n") == "../.."


def test_walking_loose_refs_has_a_total_limit():
    """每個資料夾都沒超過，但走過的項目（符號 ref、子資料夾）加起來太多也停."""
    files = _repo()
    for folder in range(4):
        for i in range(5):
            files.files[(*GIT, "refs", "heads", f"d{folder}", f"s{i}")] = b"ref: refs/heads/x\n"
    assert _reason(lambda: list_branches(files, "/p", GIT, max_refs=5)) == (
        git_objects.GIT_TOO_LARGE
    )


ROOT = Path(__file__).resolve().parent / "project"


@pytest.mark.parametrize(
    ("base", "text", "expected"),
    [
        ((), "sub/.gitdir", ("sub", ".gitdir")),
        ((".git", "worktrees", "x"), "../..", (".git",)),
        ((), str(ROOT / ".real-git"), (".real-git",)),
        ((), "../other/.git", None),
        ((), "..", None),
        ((), ".", None),
        ((), str(ROOT.parent / "elsewhere"), None),
        ((".git",), "../../x", None),
        ((), "GITDIR~1", None),  # 8.3 短名：Windows 上是別的資料夾的別名
        ((), "sub/git~1/x", None),
        ((), "sub/../gd", None),  # 中間的 ..：sub 是連結時 git 走到別處（F2）
        ((), ".git/../gd", None),
        ((".git",), ".../..", None),  # 第一段由點組成：Linux 上 ... 是合法名稱、可以是連結
        ((), ".../../gd", None),
        ((), str(ROOT / "sub" / ".." / "gd"), None),
        ((), f"{ROOT.drive or 'C:'}gd", None),  # 有磁碟代號、沒有根：git 照那顆磁碟的目前位置
        (("sub",), "../.git/modules/sub", (".git", "modules", "sub")),  # 子模組：開頭的 .. 照收
        ((".git", "worktrees", "x"), "./../..", (".git",)),
    ],
)
def test_paths_resolve_only_inside_the_project(base, text, expected):
    assert resolve_inside(ROOT, base, text) == expected


# --- ResourceManager：不跟隨連結、gitdir 與 commondir 在專案根內 ----------------------------


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / ".git" / "refs" / "heads").mkdir(parents=True)
    (root / ".git" / "HEAD").write_bytes(b"ref: refs/heads/main\n")
    (root / ".git" / "refs" / "heads" / "main").write_bytes(A.encode() + b"\n")
    return root


def test_rm_reads_and_lists_git_files_without_following_links(project):
    assert resource_manager.git_dir_of(project) == GitDirs(git_refs.GITDIR_OK, GIT, GIT)
    assert read_head(resource_manager, project, GIT).branch == "main"
    assert read_branch(resource_manager, project, GIT, "main") == A
    assert resource_manager.git_read(project, (*GIT, "nope"), 10) is None
    assert ("main", "file") in resource_manager.git_list(project, (*GIT, "refs", "heads"), 10)
    assert resource_manager.git_list(project, (*GIT, "nope"), 10) is None
    assert resource_manager.project_lstat(project, (*GIT, "HEAD")).st_size == len(
        b"ref: refs/heads/main\n"
    )
    assert resource_manager.project_lstat(project, ("nope",)) is None


def test_rm_limits_and_bad_parts(project):
    with pytest.raises(GitReadError) as raised:
        resource_manager.git_read(project, (*GIT, "HEAD"), 5)
    assert raised.value.reason == git_objects.GIT_TOO_LARGE
    with pytest.raises(GitReadError) as raised:
        resource_manager.git_list(project, (*GIT, "refs", "heads"), 0)
    assert raised.value.reason == git_objects.GIT_TOO_LARGE
    for parts in [
        (),
        ("..", "x"),
        (".git", "a/b"),
        ("C:",),
        ("con",),
        (".git", "refs\\x"),
        (" x",),
    ]:
        with pytest.raises(GitReadError) as raised:
            resource_manager.git_read(project, parts, 10)
        assert raised.value.reason == git_objects.GIT_INVALID, parts
    with pytest.raises(GitReadError) as raised:
        resource_manager.git_read(project, (*GIT, "refs"), 10)  # 資料夾
    assert raised.value.reason == git_objects.GIT_INVALID


def test_a_linked_git_folder_is_not_followed(project, tmp_path):
    outside = tmp_path / "outside"
    (outside / "objects").mkdir(parents=True)
    (outside / "HEAD").write_bytes(b"ref: refs/heads/main\n")
    linked = tmp_path / "linked"
    linked.mkdir()
    make_dir_link(linked / ".git", outside)
    assert resource_manager.git_dir_of(linked).state == git_index.GIT_IS_LINK, LINK_FOLLOWED
    with pytest.raises(GitReadError) as raised:
        resource_manager.git_read(linked, (*GIT, "HEAD"), 100)
    assert raised.value.reason == git_objects.GIT_LINK, LINK_FOLLOWED


def test_a_linked_folder_inside_git_is_not_followed(project, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_bytes(b"outside")
    make_dir_link(project / ".git" / "objects", outside)
    for call in (
        lambda: resource_manager.git_read(project, (*GIT, "objects", "secret"), 100),
        lambda: resource_manager.git_list(project, (*GIT, "objects"), 10),
        lambda: resource_manager.git_pack(project, (*GIT, "objects", "secret")),
    ):
        with pytest.raises(GitReadError) as raised:
            call()
        assert raised.value.reason == git_objects.GIT_LINK, LINK_FOLLOWED
    assert ("objects", "link") in resource_manager.git_list(project, GIT, 10)
    with pytest.raises(GitReadError) as raised:
        resource_manager.project_lstat(project, (*GIT, "objects", "secret"))
    assert raised.value.reason == git_objects.GIT_LINK
    assert isinstance(raised.value.__cause__, LinkRefusedError)


def test_a_linked_ref_is_not_followed(project, tmp_path):
    """分支的 ref 是連結（指到別的檔）：不跟隨（POSIX 才建得了檔案連結；CI 在 Linux 跑）."""
    target = tmp_path / "other_ref"
    target.write_bytes(B.encode() + b"\n")
    ref = project / ".git" / "refs" / "heads" / "main"
    ref.unlink()
    try:
        ref.symlink_to(target)
    except OSError:
        pytest.skip("this machine cannot create file symlinks")
    with pytest.raises(GitReadError) as raised:
        read_branch(resource_manager, project, GIT, "main")
    assert raised.value.reason == git_objects.GIT_LINK, LINK_FOLLOWED
    assert resource_manager.project_lstat(project, (*GIT, "refs", "heads", "main")) is not None


@pytest.mark.parametrize(
    ("content", "state"),
    [
        (b"gitdir: ../outside-git\n", git_refs.GITDIR_OUTSIDE),
        (b"gitdir: /\n", git_refs.GITDIR_OUTSIDE),
        (b"gitdir: real-git\n", git_refs.GITDIR_OK),
        (b"gitdir: sub/../real-git\n", git_refs.GITDIR_OUTSIDE),  # 中間的 .. 不照字面整理
        (b"gitdir: missing-git\n", git_refs.GITDIR_INVALID),
        (b"nonsense\n", git_refs.GITDIR_INVALID),
    ],
)
def test_a_git_file_must_point_inside_the_project(tmp_path, content, state):
    root = tmp_path / "wt"
    (root / "real-git").mkdir(parents=True)
    (tmp_path / "outside-git").mkdir()
    (root / ".git").write_bytes(content)
    found = resource_manager.git_dir_of(root)
    assert found.state == state
    if state == git_refs.GITDIR_OK:
        assert found.git_dir == ("real-git",) == found.common_dir


def test_commondir_must_stay_inside_the_project(project, tmp_path):
    worktree = project / ".git" / "worktrees" / "w"
    worktree.mkdir(parents=True)
    (worktree / "commondir").write_bytes(b"../..\n")
    (project / "wt").mkdir()
    (project / "wt" / ".git").write_bytes(b"gitdir: " + str(worktree).encode() + b"\n")
    found = resource_manager.git_dir_of(project / "wt")
    assert found.state == git_refs.GITDIR_OUTSIDE  # wt 的專案根是 project/wt，gitdir 在它外面
    found = resource_manager.git_dir_of(project)
    assert found == GitDirs(git_refs.GITDIR_OK, GIT, GIT)
    (project / ".git" / "commondir").write_bytes(b"../../elsewhere\n")
    assert resource_manager.git_dir_of(project).state == git_refs.GITDIR_OUTSIDE
    (project / ".git" / "commondir").write_bytes(b"worktrees/w\n")
    assert resource_manager.git_dir_of(project) == GitDirs(
        git_refs.GITDIR_OK, GIT, (".git", "worktrees", "w")
    )


def test_a_linked_commondir_file_is_a_link_not_invalid(project, tmp_path):
    """``.git/commondir`` 本身是連結：狀態是 ``git_is_link``（和其他連結一樣），不是 ``invalid``."""
    outside = tmp_path / "outside-commondir"
    outside.mkdir()
    make_dir_link(project / ".git" / "commondir", outside)
    assert resource_manager.git_dir_of(project).state == git_index.GIT_IS_LINK, LINK_FOLLOWED


def test_a_linked_gitdir_target_is_refused(tmp_path):
    root = tmp_path / "wt"
    root.mkdir()
    real = tmp_path / "real"
    real.mkdir()
    make_dir_link(root / "inner", real)
    (root / ".git").write_bytes(b"gitdir: inner\n")
    assert resource_manager.git_dir_of(root).state == git_index.GIT_IS_LINK, LINK_FOLLOWED


def test_no_git_and_a_linked_root(tmp_path, project):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert resource_manager.git_dir_of(plain).state == git_index.NO_GIT
    link = tmp_path / "rootlink"
    make_dir_link(link, project)
    with pytest.raises(GitReadError) as raised:
        resource_manager.git_dir_of(link)
    assert raised.value.reason == git_objects.GIT_LINK, LINK_FOLLOWED


def test_rm_git_methods_raise_only_git_errors(project, monkeypatch):
    """``GitFiles`` 的合約只有 ``GitReadError``：底下的 I/O 錯誤轉成 ``GIT_INVALID``."""

    def broken(_path):
        raise OSError(errno.EIO, "synthetic I/O error")

    assert resource_manager.git_read(project, (*GIT, "HEAD", "under-a-file"), 100) is None
    monkeypatch.setattr(rm_module, "open_read_no_follow", broken)
    for call in (
        lambda: resource_manager.git_read(project, (*GIT, "HEAD"), 100),
        lambda: resource_manager.git_pack(project, (*GIT, "HEAD")),
    ):
        with pytest.raises(GitReadError) as raised:
            call()
        assert raised.value.reason == git_objects.GIT_INVALID
        assert isinstance(raised.value.__cause__, OSError)


def test_small_git_files_are_read_by_their_size(project, monkeypatch):
    """上限 64 MiB 時讀 20 位元組的 HEAD 不先配置 64 MiB."""
    asked: list[int] = []
    real = rm_module.open_read_no_follow

    def recording(path):
        handle, info = real(path)
        read = handle.read
        handle.read = lambda size=-1: asked.append(size) or read(size)
        return handle, info

    monkeypatch.setattr(rm_module, "open_read_no_follow", recording)
    assert resource_manager.git_read(project, (*GIT, "HEAD"), 64 * 1024 * 1024)
    assert asked and max(asked) <= len(b"ref: refs/heads/main\n") + 1


def test_listing_a_huge_folder_stops_reading_early(project, monkeypatch):
    """資料夾有幾百萬項時不整份讀進記憶體：讀到上限加一就停."""
    folder = project / ".git" / "big"
    folder.mkdir()
    for i in range(60):
        (folder / f"f{i:02}").write_bytes(b"")
    pulled: list[str] = []
    real = os.scandir

    @contextlib.contextmanager
    def counting(target):
        with real(target) as entries:
            yield (pulled.append(entry.name) or entry for entry in entries)

    monkeypatch.setattr(os, "scandir", counting)
    with pytest.raises(GitReadError) as raised:
        resource_manager.git_list(project, (*GIT, "big"), 5)
    assert raised.value.reason == git_objects.GIT_TOO_LARGE
    assert len([name for name in pulled if name.startswith("f") and len(name) == 3]) <= 6


# --- 和真的 git 比對（沙盒 tmp 裡產生）-----------------------------------------------------

@pytest.fixture
def git(monkeypatch, tmp_path) -> RealGit:
    """沙盒裡的 git（不讀開發機的設定、不跑 hook）."""
    return real_git(monkeypatch, tmp_path / "git-home")


def test_refs_worktrees_and_config_written_by_git(tmp_path, git):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "a.txt").write_text("a", encoding="utf-8")
    git(root, "add", "a.txt")
    git(root, "commit", "-q", "-m", "first")
    for name in ("feature/x", "old", "zz"):
        git(root, "branch", name)
    git(root, "pack-refs", "--all")
    git(root, "branch", "fresh")  # loose，蓋過不了 packed 的其他分支
    git(root, "worktree", "add", "-q", str(tmp_path / "wt"), "zz")
    dirs = resource_manager.git_dir_of(root)
    assert dirs == GitDirs(git_refs.GITDIR_OK, GIT, GIT)
    assert read_head(resource_manager, root, dirs.git_dir).branch == "main"
    listed = git(
        root, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads", text=True
    ).stdout
    expected = sorted(tuple(line.split()) for line in listed.splitlines())
    assert list_branches(resource_manager, root, dirs.common_dir) == expected
    (worktree,) = list_worktrees(resource_manager, root, dirs.common_dir)
    assert worktree.name == "wt" and worktree.branch == "zz"
    assert Path(worktree.path).resolve() == (tmp_path / "wt").resolve()
    assert resource_manager.git_dir_of(tmp_path / "wt").state == git_refs.GITDIR_OUTSIDE
    raw = resource_manager.git_read(root, (*GIT, "config"), git_config.MAX_CONFIG_BYTES)
    assert git_config.parse_config(raw).unsupported() is None
