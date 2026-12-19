"""讀 git 的服務的上限與界線（ADR-0341 PR 1b）.

repo 是代理人寫得到的，讀的人是畫面、「看」的工具與回合卡片：

- 全系統同時 ``MAX_PARALLEL_READS`` 個；被取消的請求等執行緒真的結束才釋出名額。
- 每個請求有時限（時間到是 ``timeout``，不是例外漏出去）；走訪項目、單一資料夾項目、為了比內容
  讀進的位元組、物件讀取次數都有上限；資料夾項目數到上限就算太大（列的時候少列不能當完整）。
- ``.env`` 類、私鑰、Touka 密碼檔名與 hardlink（``st_nlink > 1``）不給內容、行數與編號。
- 路徑、base、expect 不合格是 ``bad_request``；gitdir 在專案根外是 ``outside``；根包含代理人
  資料夾是 ``unsupported``（原因 ``git_zone``）；忽略規則超量時新檔不列、快照拒絕。
- index 裡不安全的名稱不碰檔案系統（先過 ``split_repo_path``）。
"""

from __future__ import annotations

import asyncio
import functools
import gc
import os
import stat
import threading
from typing import TYPE_CHECKING

import pytest
from memory_server.utils import no_follow
from memory_server.utils.zone_paths import Anchor, MarkerState, ZoneMarkers, ZonePathRequiredError
from src.services import git_read
from src.services import resource_manager as rm_module
from src.services.resource_manager import resource_manager as rm
from src.utils import git_ignore
from src.utils.git_objects import (
    GIT_INVALID,
    GIT_LINK,
    GIT_TIMEOUT,
    GIT_TOO_LARGE,
    GIT_ZONE,
    GitReadError,
    ObjectStore,
)
from src.utils.repo_paths import is_repo_part
from src.utils.secrets import SecretScanIncompleteError
from src.utils.time_utils import get_monotonic_ms

from tests.support.git_builders import index_entry, index_file, loose
from tests.support.real_git import real_git
from tests.support.zone_records import expect_zone_refusal

if TYPE_CHECKING:
    from pathlib import Path

SETTINGS = ("core.autocrlf=false", "init.defaultBranch=main")


STAT_FIELDS = ("st_mode", "st_ino", "st_dev", "st_nlink", "st_uid", "st_gid", "st_size",
               "st_atime", "st_mtime", "st_ctime")  # fmt: skip


@pytest.fixture(autouse=True)
def _free_slots(monkeypatch):
    monkeypatch.setattr(git_read._Slots, "used", dict.fromkeys(git_read._Slots.used, 0))


def _write(root: Path, name: str, data: str | bytes) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode() if isinstance(data, str) else data)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    git = real_git(monkeypatch, tmp_path / "home", SETTINGS)
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    for name in ["a.txt", "b.txt", "c.txt"]:
        _write(root, name, f"{name}\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "one")
    return git, root


def _status(root: Path) -> git_read.GitStatus:
    return asyncio.run(git_read.status(str(root)))


def _diff(root: Path, path, **kwargs) -> git_read.FileDiff:
    return asyncio.run(git_read.file_diff(str(root), path, **kwargs))


def _refused(call) -> git_read.GitStateError:
    with pytest.raises(git_read.GitStateError) as caught:
        asyncio.run(call)
    return caught.value


# --- 同時數與時限 --------------------------------------------------------------------------------


def test_parallel_reads_are_capped_and_a_cancelled_read_keeps_its_slot(monkeypatch):
    gate = threading.Event()

    def slow(_root, _budget):
        gate.wait(30)
        raise git_read.GitStateError(git_read.NO_GIT)

    monkeypatch.setattr(git_read, "_open", slow)

    async def scenario() -> None:
        first = asyncio.create_task(git_read.status("p"))
        second = asyncio.create_task(git_read.head_summary("p"))
        await asyncio.sleep(0)
        assert git_read._Slots.used[git_read.READS] == git_read.MAX_PARALLEL_READS
        with pytest.raises(git_read.GitBusyError):
            await git_read.log("p")
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        with pytest.raises(git_read.GitBusyError):  # 執行緒還在跑：名額不還
            await git_read.branches("p")
        gate.set()
        assert (await second).state == git_read.NO_GIT
        for _ in range(1000):
            if git_read._Slots.used[git_read.READS] == 0:
                break
            await asyncio.sleep(0.01)
        assert git_read._Slots.used[git_read.READS] == 0
        assert (await git_read.status("p")).state == git_read.NO_GIT

    asyncio.run(scenario())


def test_a_read_past_its_time_limit_is_timeout(repo, monkeypatch):
    _git, root = repo
    _write(root, "a.txt", "changed\n")
    ticks = iter(range(0, 10**15, 10**6))  # 每次問時間就過了 1,000 秒
    monkeypatch.setattr(git_read, "get_monotonic_ms", lambda: next(ticks))
    assert _status(root).state == git_read.TIMEOUT
    assert asyncio.run(git_read.snapshot(str(root))).state == git_read.TIMEOUT
    assert _refused(git_read.file_diff(str(root), "a.txt")).state == git_read.TIMEOUT
    assert _refused(git_read.log(str(root))).state == git_read.TIMEOUT


# --- 上限 ---------------------------------------------------------------------------------------


def test_too_many_paths_or_folder_entries_are_too_large(repo, monkeypatch):
    _git, root = repo
    for i in range(6):
        _write(root, f"new{i}.txt", "n\n")
    assert _status(root).state == git_read.OK
    monkeypatch.setattr(git_read, "MAX_STATUS_PATHS", 8)  # 3 個 tracked，走訪最多 5 項
    assert _status(root).state == git_read.TOO_LARGE
    monkeypatch.setattr(git_read, "MAX_STATUS_PATHS", 100)
    monkeypatch.setattr(git_read, "MAX_SNAPSHOT_PATHS", 5)
    assert asyncio.run(git_read.snapshot(str(root))).state == git_read.TOO_LARGE
    monkeypatch.setattr(git_read, "MAX_DIR_ENTRIES", 10)  # 根剛好 10 項：數到上限就算太大
    assert _status(root).state == git_read.TOO_LARGE
    monkeypatch.setattr(git_read, "MAX_DIR_ENTRIES", 11)
    assert _status(root).state == git_read.OK


def test_files_under_the_gitdir_count_toward_the_snapshot_cap(repo, monkeypatch):
    """根只有 4 項（走訪過得了），加上 ``.git`` 底下要記 stat 的項目就超過."""
    _git, root = repo
    monkeypatch.setattr(git_read, "MAX_SNAPSHOT_PATHS", 8)
    assert asyncio.run(git_read.snapshot(str(root))).state == git_read.TOO_LARGE
    monkeypatch.setattr(git_read, "MAX_SNAPSHOT_PATHS", 100)
    assert asyncio.run(git_read.snapshot(str(root))).state == git_read.OK


def test_reaching_the_listing_cap_counts_as_too_large(tmp_path):
    for name in ["a", "b", "c"]:
        _write(tmp_path, f"d/{name}", "x")
    assert rm.git_list(tmp_path, ("d",), 4) == [("a", "file"), ("b", "file"), ("c", "file")]
    with pytest.raises(GitReadError) as caught:
        rm.git_list(tmp_path, ("d",), 3)
    assert caught.value.reason == GIT_TOO_LARGE


def test_a_listing_read_to_its_cap_is_too_large_even_if_entries_vanish(tmp_path, monkeypatch):
    """名稱讀到上限就算太大：讀名稱和 lstat 之間不見的（lstat 回 None）不能讓它看起來沒滿."""
    for i in range(6):
        _write(tmp_path, f"d/n{i}", "x")
    _lstat_as(monkeypatch, lambda name, found: None if name in {"n0", "n1"} else found)
    with pytest.raises(GitReadError) as caught:
        rm.git_list(tmp_path, ("d",), 5)
    assert caught.value.reason == GIT_TOO_LARGE


def test_the_file_list_is_cut_but_the_counts_are_whole(repo, monkeypatch):
    _git, root = repo
    for i in range(6):
        _write(root, f"new{i}.txt", "n\n")
    monkeypatch.setattr(git_read, "MAX_STATUS_FILES", 2)
    found = _status(root)
    assert len(found.files) == 2 and found.truncated
    assert found.counts["untracked"] == 6


def test_bytes_read_to_compare_contents_are_capped(repo, monkeypatch):
    _git, root = repo
    _write(root, "a.txt", "A.TXT\n")  # 同大小：要讀內容才知道改了
    _write(root, "b.txt", "B.TXT\n")
    for name in ["a.txt", "b.txt"]:
        info = (root / name).stat()
        os.utime(root / name, ns=(info.st_atime_ns, info.st_mtime_ns + 5_000_000_000))
    assert {(f.path, f.worktree) for f in _status(root).files} == {("a.txt", "M"), ("b.txt", "M")}
    monkeypatch.setattr(git_read, "MAX_HASH_BYTES", 10)  # 兩個檔各 6 位元組
    assert _status(root).state == git_read.TOO_LARGE


def test_object_reads_per_store_are_capped_and_timed(repo):
    git, root = repo
    head = git(root, "rev-parse", "HEAD").stdout.decode().strip()
    calls: list[int] = []
    store = ObjectStore(rm, root, (".git", "objects"), max_reads=2, on_read=lambda: calls.append(1))
    with store:
        store.read(head)
        store.read(head)
        with pytest.raises(GitReadError) as caught:
            store.read(head)
    assert caught.value.reason == GIT_TOO_LARGE and calls == [1, 1]


def test_each_request_uses_one_object_store(repo, monkeypatch):
    _git, root = repo
    _write(root, "a.txt", "changed\n")
    made: list[int] = []
    real = git_read.ObjectStore

    def counting(*args, **kwargs):
        made.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(git_read, "ObjectStore", counting)
    for call in (
        git_read.status(str(root)),
        git_read.file_diff(str(root), "a.txt"),
        git_read.log(str(root)),
        git_read.head_summary(str(root)),
        git_read.snapshot(str(root)),
    ):
        made.clear()
        asyncio.run(call)
        assert made == [1]


def test_limits_on_log_and_diff_lines_are_clamped(repo):
    _git, root = repo
    _write(root, "a.txt", "".join(f"{i}\n" for i in range(50)))
    assert len(asyncio.run(git_read.log(str(root), -5))) == 0
    found = _diff(root, "a.txt", max_lines=10**9)
    assert len(found.lines) == 52 and not found.truncated


# --- 不顯示內容 -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [".env", "conf/.env.local", "id_rsa", "keys/server.PEM", "users.json",
     "ToukaHeartbeat/config.json", "deploy/app.keystore", ".git-credentials", ".netrc",
     "web/.npmrc", "vault/x.KDBX"],
)  # fmt: skip
def test_secret_files_never_show_content_or_ids(repo, name):
    git, root = repo
    _write(root, name, "secret=1\n")
    git(root, "add", "-f", name)
    git(root, "commit", "-q", "-m", "s")
    _write(root, name, "secret=2\n")
    found = _diff(root, name, expect="0" * 40)
    assert found.hidden and found.status == "modified"
    assert (found.lines, found.hash, found.additions) == ((), None, None)
    assert not found.changed_since


def test_a_secret_file_cannot_be_compared_with_any_commit(repo):
    """拿自己做的 commit 當基準就能驗證猜的內容：隱藏檔只能和 HEAD、index 比."""
    git, root = repo
    _write(root, ".env", "TOKEN=1\n")
    git(root, "add", "-f", ".env")
    git(root, "commit", "-q", "-m", "s")
    guess = git(root, "rev-parse", "HEAD").stdout.decode().strip()
    _write(root, "a.txt", "x\n")
    git(root, "commit", "-qam", "later")
    refused = _refused(git_read.file_diff(str(root), ".env", base=guess))
    assert (refused.state, refused.reason) == (git_read.BAD_REQUEST, "base")
    assert _diff(root, ".env").hidden and _diff(root, ".env", base=git_read.BASE_INDEX).hidden


def test_a_deleted_secret_file_shows_no_line_counts(repo):
    git, root = repo
    _write(root, ".env", "A=1\nB=2\n")
    git(root, "add", "-f", ".env")
    git(root, "commit", "-q", "-m", "s")
    before = asyncio.run(git_read.snapshot(str(root)))
    (root / ".env").unlink()
    after = asyncio.run(git_read.compare_snapshots(str(root), before))
    assert [(f.path, f.change, f.additions, f.deletions) for f in after.files] == [
        (".env", "deleted", None, None)
    ]


def test_a_broken_parent_commit_is_an_error_not_a_shorter_history(repo):
    """只有找不到的父 commit（淺複製）能略過；壞掉的（雜湊不對）不能讓 log、commit 數少算."""
    git, root = repo
    before = asyncio.run(git_read.snapshot(str(root)))
    for i in range(3):
        _write(root, "a.txt", f"{i}\n")
        git(root, "commit", "-qam", f"c{i}")
    middle = git(root, "rev-parse", "HEAD~1").stdout.decode().strip()
    obj = root / ".git" / "objects" / middle[:2] / middle[2:]
    obj.chmod(0o644)
    obj.write_bytes(loose("commit", b"tree " + b"0" * 40 + b"\n\nforged\n"))
    refused = _refused(git_read.log(str(root)))
    assert (refused.state, refused.reason) == (git_read.UNSUPPORTED, "git_invalid")
    after = asyncio.run(git_read.compare_snapshots(str(root), before))
    assert (after.state, after.reason) == (git_read.UNSUPPORTED, "git_invalid")


def test_a_missing_commit_off_the_shallow_edge_is_an_error_not_a_shorter_history(repo):
    """缺的 commit 只有 ``shallow`` 列了它的子 commit 才是邊界；其他的 log 照丟、commit 數不知道."""
    git, root = repo
    before = asyncio.run(git_read.snapshot(str(root)))
    for i in range(3):
        _write(root, "a.txt", f"{i}\n")
        git(root, "commit", "-qam", f"c{i}")
    middle = git(root, "rev-parse", "HEAD~1").stdout.decode().strip()
    obj = root / ".git" / "objects" / middle[:2] / middle[2:]
    obj.chmod(0o644)
    obj.unlink()
    refused = _refused(git_read.log(str(root)))
    assert (refused.state, refused.reason) == (git_read.UNSUPPORTED, "git_missing")
    after = asyncio.run(git_read.compare_snapshots(str(root), before))
    assert (after.state, after.commits) == (git_read.OK, None)


@pytest.mark.parametrize("field", ["st_ino", "st_nlink"])
def test_a_file_that_changes_while_it_is_opened_is_refused(repo, monkeypatch, field):
    """開檔前的 lstat 與開檔後的 fstat 要是同一個檔、連結數相同（換掉、剛好拿掉 hardlink）."""
    _git, root = repo
    os.link(root / "a.txt", root / "twin.txt")  # 開檔前 nlink 是 2
    real = rm_module.open_read_no_follow

    def changed(path):
        handle, info = real(path)
        values = [getattr(info, name) for name in STAT_FIELDS]
        values[STAT_FIELDS.index(field)] = 1 if field == "st_nlink" else info.st_ino + 1
        return handle, os.stat_result(values)

    monkeypatch.setattr(rm_module, "open_read_no_follow", changed)
    with pytest.raises(GitReadError) as caught:
        rm.project_read(str(root), ("twin.txt",), 100)
    assert caught.value.reason == "git_invalid"


def test_a_hardlinked_file_is_hidden(repo):
    """``is_secret_path`` 只看名稱：hardlink 能把 ``.env`` 換名字，``st_nlink > 1`` 也不給."""
    _git, root = repo
    _write(root, ".env", "TOKEN=1\n")
    os.link(root / ".env", root / "notes.txt")
    found = _diff(root, "notes.txt")
    assert found.hidden and found.lines == () and found.hash is None
    assert not _diff(root, "a.txt").hidden


def test_turn_cards_do_not_count_or_hash_secret_files(repo):
    _git, root = repo
    before = asyncio.run(git_read.snapshot(str(root)))
    _write(root, ".env", "TOKEN=1\n")
    _write(root, "id_ed25519", "key\n")
    _write(root, "plain.txt", "p\n")
    after = asyncio.run(git_read.compare_snapshots(str(root), before))
    shown = {f.path: (f.change, f.additions, f.deletions, f.hash is None) for f in after.files}
    assert shown == {
        ".env": ("added", None, None, True),
        "id_ed25519": ("added", None, None, True),
        "plain.txt": ("added", 1, 0, False),
    }


# --- 不合格的請求與讀不了的 repo ------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "",
        "../x",
        "a/../b",
        "/abs",
        ".git/config",
        "a//b",
        "GIT~1/config",
        "con",
        "a:b",
        "x/",
        b"a.txt",
    ],
)
def test_bad_paths_are_refused(repo, path):
    _git, root = repo
    refused = _refused(git_read.file_diff(str(root), path))
    assert (refused.state, refused.reason) == (git_read.BAD_REQUEST, "path")


def test_bad_against_base_and_expect_are_refused(repo):
    git, root = repo
    blob = git(root, "rev-parse", "HEAD:a.txt").stdout.decode().strip()
    refused = _refused(git_read.file_diff(str(root), "a.txt", against="bogus"))
    assert (refused.state, refused.reason) == (git_read.BAD_REQUEST, "path")
    for base in ["HEAD~1", "abc", "0" * 40, blob, "INDEX "]:
        refused = _refused(git_read.file_diff(str(root), "a.txt", base=base))
        assert (refused.state, refused.reason) == (git_read.BAD_REQUEST, "base"), base
    for expect in ["zz", "A" * 40]:
        refused = _refused(git_read.file_diff(str(root), "a.txt", expect=expect))
        assert (refused.state, refused.reason) == (git_read.BAD_REQUEST, "expect")


def test_a_gitdir_outside_the_project_is_outside(tmp_path, monkeypatch):
    git = real_git(monkeypatch, tmp_path / "home", SETTINGS)
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "--separate-git-dir", str(tmp_path / "elsewhere"))
    assert _status(root).state == git_read.OUTSIDE
    assert asyncio.run(git_read.head_summary(str(root))).state == git_read.OUTSIDE
    assert asyncio.run(git_read.snapshot(str(root))).state == git_read.OUTSIDE
    assert _refused(git_read.branches(str(root))).state == git_read.OUTSIDE


def test_no_git_and_unsupported_repos_say_so(repo, tmp_path):
    _git, root = repo
    plain = tmp_path / "plain"
    plain.mkdir()
    assert _status(plain).state == git_read.NO_GIT
    assert _refused(git_read.log(str(plain))).state == git_read.NO_GIT
    _write(root, ".git/config", "[core]\n\trepositoryformatversion = 1\n")
    found = _status(root)
    assert (found.state, found.reason) == (git_read.UNSUPPORTED, "repository_format_version")


def test_a_project_root_holding_an_agent_folder_says_so(zone_data_root):
    (zone_data_root / "personal_drive" / "Alice").mkdir(parents=True)
    root = zone_data_root.parent
    (root / ".git").mkdir()
    with expect_zone_refusal(ZonePathRequiredError):
        found = _status(root)
    assert (found.state, found.reason) == (git_read.UNSUPPORTED, GIT_ZONE)


def test_a_root_not_made_by_git_root_is_checked_again_or_refused(zone_data_root):
    """``GitRoot`` 只由 ``git_root`` 給：自己包的，讀檔拒絕、找 gitdir 與走訪照字串重驗（B2）."""
    (zone_data_root / "personal_drive" / "Alice").mkdir(parents=True)
    root = zone_data_root.parent
    (root / ".git").mkdir()
    forged = rm_module.GitRoot(str(root))
    with pytest.raises(GitReadError) as caught:
        rm.git_read(forged, (".git", "HEAD"), 100)
    assert caught.value.reason == GIT_INVALID
    with expect_zone_refusal(ZonePathRequiredError), pytest.raises(GitReadError) as caught:
        rm.git_dir_of(forged)
    assert caught.value.reason == GIT_ZONE


def test_with_ignorecase_a_tracked_file_under_another_case_is_still_watched(repo):
    """``core.ignorecase``：被忽略的 ``build/`` 裡有 tracked 的 ``Build/kept.o``：照樣進去（B3）."""
    git, root = repo
    git(root, "config", "core.ignorecase", "true")
    _write(root, ".gitignore", "build/\n")
    _write(root, "build/kept.o", "old\n")
    oid = git(root, "hash-object", "-w", "build/kept.o").stdout.decode().strip()
    git(root, "update-index", "--add", "--cacheinfo", f"100644,{oid},Build/kept.o")
    before = asyncio.run(git_read.snapshot(str(root)))
    _write(root, "build/kept.o", "new content\n")
    after = asyncio.run(git_read.compare_snapshots(str(root), before))
    assert [f.path for f in after.files] == ["build/kept.o"]


def test_with_ignorecase_a_tracked_file_differing_only_in_case_marks_the_status(repo):
    """index 是 ``readme.md``、磁碟上是 ``README.md``：狀態會說刪掉（git 不會），標可能不準."""
    git, root = repo
    git(root, "config", "core.ignorecase", "true")
    _write(root, "readme.md", "r\n")
    git(root, "add", "readme.md")
    git(root, "commit", "-q", "-m", "readme")
    assert not _status(root).approximate
    (root / "readme.md").rename(root / "README.md")
    assert _status(root).approximate


def test_with_ignorecase_two_tracked_names_differing_only_in_case_mark_the_status(repo):
    """index 有 ``a.txt`` 與 ``A.txt``、磁碟上只有一個：狀態說其中一個刪掉，標可能不準（F4）."""
    git, root = repo
    git(root, "config", "core.ignorecase", "true")
    _write(root, "a.txt", "a\n")
    git(root, "add", "a.txt")
    blob = git(root, "hash-object", "-w", "a.txt").stdout.decode().strip()
    git(root, "update-index", "--add", "--cacheinfo", f"100644,{blob},A.txt")
    found = _status(root)
    assert {(f.path, f.staged + f.worktree) for f in found.files} >= {("A.txt", "AD")}
    assert found.approximate


def test_a_case_blind_file_system_is_found_by_looking_up_dot_git_in_capitals(repo):
    """真的檔案系統：Windows 上 ``.GIT`` 找得到（標可能不準），Linux 上找不到（不多標）."""
    git, root = repo
    git(root, "config", "core.ignorecase", "false")
    assert _status(root).approximate == (root / ".GIT").exists()


@pytest.mark.parametrize("ignored", [False, True])
def test_without_ignorecase_on_a_case_blind_file_system_the_card_is_approximate(
    repo, monkeypatch, ignored
):
    """沒開 ignorecase、檔名不分大小寫：index 是 ``Notes.txt``、磁碟上是 ``notes.txt``，改內容."""
    git, root = repo
    _write(root, "Notes.txt", "n\n")
    git(root, "add", "Notes.txt")
    git(root, "commit", "-q", "-m", "notes")
    real = git_read.rm.project_lstat  # 模擬不分大小寫（Linux 也測得到）：.GIT 找得到
    blind = lambda base, parts: real(base, (".git",) if parts == (".GIT",) else parts)  # noqa: E731
    monkeypatch.setattr(git_read.rm, "project_lstat", blind)
    git(root, "config", "core.ignorecase", "true")
    assert not _status(root).approximate  # 對照：ignorecase=true 照舊
    git(root, "config", "core.ignorecase", "false")
    (root / "Notes.txt").rename(root / "notes.txt")
    _write(root, ".gitignore", "notes.txt\n" if ignored else "")
    before = asyncio.run(git_read.snapshot(str(root)))
    _write(root, "notes.txt", "changed\n")
    after = asyncio.run(git_read.compare_snapshots(str(root), before))
    assert after.approximate and _status(root).approximate  # git 是 Notes.txt .M；卡片漏列或列錯


def test_a_broken_index_is_unsupported(repo):
    _git, root = repo
    _write(root, ".git/index", b"DIRC" + b"\0" * 40)
    found = _status(root)
    assert found.state == git_read.UNSUPPORTED and found.reason.startswith("index_")


def test_running_out_of_ignore_work_mid_walk_stops_listing_new_files(repo, monkeypatch):
    _git, root = repo
    _write(root, ".gitignore", "*.log\nbuild/\n")
    for i in range(20):
        _write(root, f"new{i}.txt", "n\n")
    monkeypatch.setattr(git_read, "Ignores", functools.partial(git_ignore.Ignores, max_work=5))
    found = _status(root)
    assert found.state == git_read.OK and not found.untracked_listed
    assert found.counts["untracked"] == 0


def test_too_many_ignore_rules_hide_new_files_but_not_changes(repo, monkeypatch):
    _git, root = repo
    monkeypatch.setattr(git_ignore, "MAX_RULES", 20)  # 不真的編 1 萬條：快照的時限不會先到
    _write(root, ".gitignore", "x\n" * (git_ignore.MAX_RULES + 1))
    _write(root, "new.txt", "n\n")
    _write(root, "a.txt", "changed\n")
    found = _status(root)
    assert found.state == git_read.OK and not found.untracked_listed
    assert [(f.path, f.staged + f.worktree) for f in found.files] == [("a.txt", ".M")]
    assert found.counts["untracked"] == 0
    snap = asyncio.run(git_read.snapshot(str(root)))
    assert (snap.state, snap.reason) == (git_read.TOO_LARGE, "ignore_rules")


def test_a_racily_clean_entry_is_compared_by_content(repo):
    """stat 和 index 記的一樣、但不早於 index 本身（racy git）：要比內容，狀態與快照都是."""
    git, root = repo
    _write(root, "a.txt", "A.TXT\n")  # 同大小、內容不同
    info = (root / "a.txt").stat()
    word, ns = 0xFFFFFFFF, 1_000_000_000
    same = (
        (info.st_ctime_ns // ns) & word, info.st_ctime_ns % ns,
        (info.st_mtime_ns // ns) & word, info.st_mtime_ns % ns,
        0, info.st_ino & word, 0, 0, info.st_size,
    )  # fmt: skip
    oids = {n: git(root, "rev-parse", f"HEAD:{n}.txt").stdout.decode().strip() for n in "abc"}
    entries = [index_entry(b"a.txt", oid=oids["a"], stat=same)]
    entries += [index_entry(f"{n}.txt".encode(), oid=oids[n]) for n in "bc"]
    _write(root, ".git/index", index_file(entries))
    os.utime(root / ".git" / "index", ns=(info.st_atime_ns, info.st_mtime_ns))
    found = _status(root)
    assert [(f.path, f.staged + f.worktree) for f in found.files] == [("a.txt", ".M")]
    assert "a.txt" not in asyncio.run(git_read.snapshot(str(root))).clean


def test_unsafe_index_names_never_reach_the_file_system(repo, monkeypatch):
    _git, root = repo
    oid = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
    names = [b"../evil", b"GIT~1/x", b"a.txt", b"ok/../../x"]
    _write(root, ".git/index", index_file([index_entry(name, oid=oid) for name in sorted(names)]))
    seen: list[tuple[str, ...]] = []
    real = rm.project_read

    def watched(root_, parts, max_bytes):
        seen.append(parts)
        return real(root_, parts, max_bytes)

    monkeypatch.setattr(git_read.rm, "project_read", watched)
    found = _status(root)
    assert found.state == git_read.OK and found.approximate
    assert all(is_repo_part(part) for parts in seen for part in parts)
    assert {"../evil", "GIT~1/x", "ok/../../x"} <= {f.path for f in found.files}


# --- DEV-B：每個請求只驗一次根、走一次樹（ADR-0341 PR 1b） ------------------------------------


def test_one_request_checks_the_project_root_once(repo, monkeypatch):
    """根的檢查（字面上的區、身分記號）每個請求一次，不是每個資料夾、每個檔一次."""
    _git, root = repo
    for i in range(5):
        _write(root, f"d{i}/x.txt", "x\n")
    _write(root, "a.txt", "changed\n")
    calls: list[str] = []
    real = rm_module._plain_tree

    def counting(path, method):
        calls.append(method)
        return real(path, method)

    monkeypatch.setattr(rm_module, "_plain_tree", counting)
    for call in (git_read.status, git_read.snapshot, git_read.head_summary):
        calls.clear()
        asyncio.run(call(str(root)))
        assert len(calls) == 1, calls
    calls.clear()
    _diff(root, "a.txt")
    assert len(calls) == 1, calls


def test_a_snapshot_of_a_few_hundred_folders_fits_its_time_limit(repo):
    """每個資料夾的固定成本：300 個資料夾的快照要在回合開始的 1.5 秒內拍完."""
    _git, root = repo
    for i in range(300):
        _write(root, f"d{i:03d}/f.txt", "x\n")
    started = get_monotonic_ms()
    snap = asyncio.run(git_read.snapshot(str(root)))
    assert snap.state == git_read.OK, (snap.state, get_monotonic_ms() - started)
    assert len(snap.files) == 303


def test_turn_snapshots_have_their_own_slots(monkeypatch):
    """畫面與工具的讀取佔滿時，回合快照仍拿得到名額（各自一組）."""
    gate = threading.Event()

    def slow(_root, _budget):
        gate.wait(30)
        raise git_read.GitStateError(git_read.NO_GIT)

    monkeypatch.setattr(git_read, "_open", slow)

    async def scenario() -> None:
        full = range(git_read.MAX_PARALLEL_READS)
        reads = [asyncio.create_task(git_read.status("p")) for _ in full]
        await asyncio.sleep(0)
        with pytest.raises(git_read.GitBusyError):
            await git_read.log("p")
        snap = asyncio.create_task(git_read.snapshot("p"))
        await asyncio.sleep(0)
        gate.set()
        assert (await snap).state == git_read.NO_GIT
        await asyncio.gather(*reads)

    asyncio.run(scenario())


class _MountedZone(ZoneMarkers):
    """名為 ``mounted`` 的資料夾當成代理人資料夾（模擬經別的掛載路徑碰到的區，字面看不出來）."""

    def child(self, parent, path, name, info):
        if name == "mounted":
            return MarkerState("zone", Anchor.PERSONAL_DRIVE, ("Alice",))
        return super().child(parent, path, name, info)


def test_a_folder_that_is_an_agent_folder_by_identity_is_refused(repo, monkeypatch):
    _git, root = repo
    _write(root, "mounted/secret.txt", "s\n")
    monkeypatch.setattr(rm_module, "ZoneMarkers", _MountedZone, raising=False)
    monkeypatch.setattr(no_follow, "ZoneMarkers", _MountedZone)  # 走訪也認身分
    with expect_zone_refusal(ZonePathRequiredError):
        refused = _refused(git_read.file_diff(str(root), "mounted/secret.txt"))
    assert (refused.state, refused.reason) == (git_read.UNSUPPORTED, GIT_ZONE)
    with expect_zone_refusal(ZonePathRequiredError):
        found = _status(root)
    assert (found.state, found.reason) == (git_read.UNSUPPORTED, GIT_ZONE)


def test_finding_the_gitdir_checks_folders_on_the_way_by_identity(tmp_path, monkeypatch):
    """``.git`` 檔指到的 gitdir 路上有區（以身分）：讀 ``commondir`` 前就拒絕（B7）."""
    root = tmp_path / "plain"
    (root / "mounted" / "gd").mkdir(parents=True)
    _write(root, ".git", "gitdir: mounted/gd\n")
    monkeypatch.setattr(rm_module, "ZoneMarkers", _MountedZone, raising=False)
    with expect_zone_refusal(ZonePathRequiredError), pytest.raises(GitReadError) as caught:
        rm.git_dir_of(str(root))
    assert caught.value.reason == GIT_ZONE


def test_a_very_deep_index_is_too_large_without_running_for_minutes(repo):
    """2,000 項、每項 1,000 層的 index：狀態與快照在明確上限內回 too_large（不是每層建前綴）."""
    _git, root = repo
    deep = b"/".join([b"d"] * 1000)
    names = sorted(deep + b"/f%04d" % i for i in range(2000))
    _write(root, ".git/index", index_file([index_entry(name) for name in names]))
    gc.disable()  # 量時間時不讓垃圾回收插進來
    try:
        started = get_monotonic_ms()
        calls = (git_read.status, git_read.snapshot)
        found = [asyncio.run(call(str(root))).state for call in calls]
        took = get_monotonic_ms() - started
    finally:
        gc.enable()
    assert found == [git_read.TOO_LARGE, git_read.TOO_LARGE]
    assert took < 5_000, took


def test_reading_to_compare_stops_at_the_request_budget(repo, monkeypatch):
    """比內容的額度：剩下的不夠就整個請求太大，讀的上限是剩下的額度（不先照讀）."""
    _git, root = repo
    before = asyncio.run(git_read.snapshot(str(root)))
    for name in ("big1.txt", "big2.txt"):
        _write(root, name, "x" * 3000)
    monkeypatch.setattr(git_read, "MAX_HASH_BYTES", 4000)
    asked: list[int] = []
    real = rm.project_read

    def watched(root_, parts, max_bytes):
        asked.append(max_bytes)
        return real(root_, parts, max_bytes)

    monkeypatch.setattr(git_read.rm, "project_read", watched)
    after = asyncio.run(git_read.compare_snapshots(str(root), before))
    assert after.state == git_read.TOO_LARGE
    assert asked == [4000, 1000]


def test_a_file_over_the_object_cap_is_too_large_alone_even_near_the_budget(repo, monkeypatch):
    """額度不到單檔上限時，超過單檔上限的檔只標它太大，整個請求照常（B5）."""
    _git, root = repo
    before = asyncio.run(git_read.snapshot(str(root)))
    _write(root, "big.txt", "x" * 5000)
    _write(root, "small.txt", "s\n")
    monkeypatch.setattr(git_read, "MAX_OBJECT_BYTES", 1000)
    monkeypatch.setattr(git_read, "MAX_HASH_BYTES", 900)
    after = asyncio.run(git_read.compare_snapshots(str(root), before))
    assert after.state == git_read.OK
    shown = {f.path: (f.additions, f.hash is None) for f in after.files}
    assert shown == {"big.txt": (None, True), "small.txt": (1, False)}


def test_a_link_on_the_way_makes_only_the_worktree_side_unreadable(repo, monkeypatch):
    """``file_diff`` 路上有一層是連結：工作區那邊讀不到（同回合卡片），不是整個請求失敗（B6）."""
    _git, root = repo
    real_lstat = git_read.rm.project_lstat

    def link(*_args):
        raise GitReadError(GIT_LINK)

    def lstat(base, parts):  # 只有工作區的 a.txt 路上是連結；_open 查 .GIT 那次照原本的
        return link() if parts == ("a.txt",) else real_lstat(base, parts)

    monkeypatch.setattr(git_read.rm, "project_lstat", lstat)
    monkeypatch.setattr(git_read.rm, "project_read", link)
    found = _diff(root, "a.txt")
    assert (found.status, found.lines, found.hash) == ("modified", (), None)


def test_a_diff_of_a_folder_is_a_bad_request(repo):
    _git, root = repo
    _write(root, "d/x.txt", "x")
    refused = _refused(git_read.file_diff(str(root), "d"))
    assert (refused.state, refused.reason) == (git_read.BAD_REQUEST, "path")


# --- DEV-B 第 2 輪（ADR-0341 PR 1b） ------------------------------------------------------------


def _lstat_as(monkeypatch, fake) -> None:
    """走訪的 lstat 換成 ``fake(名稱, 真的結果)``（Windows 與 POSIX 兩種走訪都換）."""
    for tree in (no_follow._PathTree, no_follow._FdTree):

        def lstat(self, holder, name, shown, real=tree.lstat):
            return fake(name, real(self, holder, name, shown))

        monkeypatch.setattr(tree, "lstat", lstat)


def test_a_folder_read_to_its_cap_is_too_large_even_if_entries_vanish(repo, monkeypatch):
    """名稱讀到上限就算太大：讀名稱和 lstat 之間被刪的（lstat 回 None）不能讓它看起來沒滿."""
    _git, root = repo
    for i in range(6):
        _write(root, f"new{i}.txt", "n\n")
    _lstat_as(monkeypatch, lambda name, found: None if name.startswith("new") else found)
    monkeypatch.setattr(git_read, "MAX_DIR_ENTRIES", 10)  # 根剛好 10 個名稱，6 個 lstat 時不見了
    assert _status(root).state == git_read.TOO_LARGE
    monkeypatch.setattr(git_read, "MAX_DIR_ENTRIES", 11)
    assert _status(root).state == git_read.OK


def test_names_gone_when_looked_up_mark_the_status_and_the_card_approximate(repo, monkeypatch):
    """lstat 說不存在（中途被刪，或 Windows 沒開長路徑時的長路徑）：沒列到的不能無聲漏掉."""
    _git, root = repo
    _write(root, "deep/new.txt", "n\n")
    assert not _status(root).approximate
    before = asyncio.run(git_read.snapshot(str(root)))
    _lstat_as(monkeypatch, lambda name, found: None if name == "new.txt" else found)
    found = _status(root)
    assert found.approximate and found.files == ()
    assert asyncio.run(git_read.compare_snapshots(str(root), before)).approximate


KEYS = {  # PGP 與 PuTTY 的私鑰等共用的金鑰樣式補上（PR 4a）
    "id_ed25519_work": b"-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXkt\n-----END OPENSSH",
    ".ssh/deploy_key": b"-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA",
    "private.asc": b"-----BEGIN ENCRYPTED PRIVATE KEY-----\nMIIFHDBOBgkqhkiG\n-----END",
}


@pytest.mark.parametrize("name", sorted(KEYS))
def test_a_private_key_under_any_name_is_hidden_by_its_content(repo, name):
    """檔名看不出來的私鑰：開頭 8 KiB 有私鑰（``find_secrets``）就當隱藏檔（不給內容與行數）."""
    _git, root = repo
    before = asyncio.run(git_read.snapshot(str(root)))
    _write(root, name, b"# notes\n" + KEYS[name] + b"\n")
    found = _diff(root, name)
    assert found.hidden and found.lines == () and (found.hash, found.additions) == (None, None)
    after = asyncio.run(git_read.compare_snapshots(str(root), before))
    assert [(f.path, f.change, f.additions, f.hash) for f in after.files] == [
        (name, "added", None, None)
    ]
    _write(root, name, b"x" * git_read._KEY_BYTES + KEYS[name])  # 記號整個在看的範圍之後
    assert not _diff(root, name).hidden


LONGEST_MARK = b"-----BEGIN " + b"A" * 64 + b"PRIVATE KEY-----"  # 1b 的 secrets 認得的最長標記
# 4a 的 secrets 另認 ` BLOCK`（PGP）：64 字標籤接 ` BLOCK` 是最長的標記，97 位元組
LONGEST_BLOCK_MARK = b"-----BEGIN " + b"A" * 64 + b"PRIVATE KEY BLOCK-----"


@pytest.mark.parametrize(
    ("start", "key"),
    [(at, KEYS["id_ed25519_work"]) for at in (8170, 8181, 8185, 8192)]
    + [(8191, LONGEST_MARK), (8191, LONGEST_BLOCK_MARK)],
)
def test_a_key_mark_starting_in_the_first_8_kib_is_found_across_the_edge(repo, start, key):
    """標記從開頭 8 KiB 內開始、跨過邊界：照樣認得（多看一個標記的長度）."""
    _git, root = repo
    _write(root, "notes.txt", b"x" * (start - 1) + b"\n" + key)
    assert _diff(root, "notes.txt").hidden


def test_a_key_scan_that_cannot_finish_counts_as_a_key(repo, monkeypatch):
    _git, root = repo
    _write(root, "notes.txt", "plain\n")

    def incomplete(_text):
        raise SecretScanIncompleteError

    monkeypatch.setattr(git_read, "find_secrets", incomplete)
    assert _diff(root, "notes.txt").hidden


def test_a_diff_whose_old_side_is_a_private_key_is_hidden(repo):
    """HEAD 那邊是私鑰、工作區改成一般文字：diff 照樣隱藏（不然刪掉的行就是私鑰）."""
    git, root = repo
    _write(root, "notes.txt", b"# notes\n" + KEYS["id_ed25519_work"] + b"\n")
    git(root, "add", "notes.txt")
    git(root, "commit", "-q", "-m", "key")
    _write(root, "notes.txt", "plain\n")
    found = _diff(root, "notes.txt")
    assert found.hidden and found.lines == () and (found.deletions, found.hash) == (None, None)


def test_a_card_gives_no_line_counts_when_the_head_side_is_a_private_key(repo):
    """回合卡片：HEAD 那邊是私鑰，改成別的內容或刪掉，都不給行數."""
    git, root = repo
    _write(root, "notes.txt", b"# notes\n" + KEYS["id_ed25519_work"] + b"\n")
    git(root, "add", "notes.txt")
    git(root, "commit", "-q", "-m", "key")
    for change, edit in (("modified", lambda: _write(root, "notes.txt", "plain\n")),
                         ("deleted", lambda: (root / "notes.txt").unlink())):  # fmt: skip
        before = asyncio.run(git_read.snapshot(str(root)))
        edit()
        after = asyncio.run(git_read.compare_snapshots(str(root), before))
        shown = [(f.path, f.change, f.additions, f.deletions) for f in after.files]
        assert shown == [("notes.txt", change, None, None)]


def test_the_time_limit_stops_the_walk_midway(repo, monkeypatch):
    """時限一到，走訪中途就停（每 64 項查一次），不是走完整棵、比檔的時候才發現."""
    _git, root = repo
    for i in range(300):
        _write(root, f"n{i:03d}.txt", "n\n")
    walked: list[tuple[str, ...]] = []
    real = rm.git_walk

    def counted(root_, **options):
        for entry in real(root_, **options):
            walked.append(entry.parts)
            yield entry

    def late(_self):
        raise GitReadError(GIT_TIMEOUT)

    monkeypatch.setattr(git_read.rm, "git_walk", counted)
    monkeypatch.setattr(git_read._Budget, "check", late)  # 第一次查就到時限
    monkeypatch.setattr(git_read._Walker, "_file", lambda *_args: pytest.fail("走完才擋"))
    assert _status(root).state == git_read.TIMEOUT
    assert 0 < len(walked) < 300, len(walked)


def test_compiling_ignore_rules_checks_the_time_limit(repo, monkeypatch):
    """很長的 ``.gitignore``：編譯規則途中就查時限，不是編完全部才發現（B1）."""
    _git, root = repo
    _write(root, ".gitignore", "".join(f"rule{i}/x*\n" for i in range(5000)))
    built: list[str] = []
    real = git_ignore._Rule

    def counted(line, fold):
        built.append(line)
        return real(line, fold)

    def late(_self):
        raise GitReadError(GIT_TIMEOUT)

    monkeypatch.setattr(git_ignore, "_Rule", counted)
    monkeypatch.setattr(git_read._Budget, "check", late)
    assert _status(root).state == git_read.TIMEOUT
    assert len(built) < 100, len(built)


def test_ignore_files_read_in_one_request_are_capped(repo, monkeypatch):
    _git, root = repo
    _write(root, ".gitignore", "*.log\n")
    _write(root, "sub/.gitignore", "*.tmp\n" * 20)
    assert _status(root).state == git_read.OK
    monkeypatch.setattr(git_read, "MAX_IGNORE_TOTAL", 100)  # 兩份合計 126 位元組
    assert _status(root).state == git_read.TOO_LARGE


def test_special_files_mark_the_status_approximate(repo, monkeypatch):
    """FIFO、裝置這類（走訪的種類是 ``other``）不讀，但不能無聲：標 ``approximate``."""
    _git, root = repo
    _write(root, "pipe", "")
    assert not _status(root).approximate
    fifo = os.stat_result((stat.S_IFIFO | 0o644, *(0,) * 9))
    _lstat_as(monkeypatch, lambda name, found: fifo if name == "pipe" else found)
    assert _status(root).approximate
