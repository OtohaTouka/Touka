"""讀 git 的服務：狀態、diff、log、分支、HEAD 摘要、回合快照與比較（ADR-0341 PR 1b）.

畫面（PR 2）、「看」的工具（PR 4b）與回合卡片（PR 3）都只經這裡讀 git；專案根要先過共用閘門
（``project_root_gate``，呼叫端負責）。repo 是代理人寫得到的：

- **不跑 git**：全部由 ``utils/git_*`` 自己解析，I/O 只經 ``ResourceManager`` 不跟隨連結的方法。
- **一次請求一個 ``ObjectStore``**：工作量預算與讀取次數才算數；每次讀物件前查時限。
- **上限**：全系統同時 ``MAX_PARALLEL_READS`` 個（滿了丟 ``GitBusyError``；被取消的請求等它的執行緒
  真的結束才釋出名額）；每個請求有時限；走訪的項目數、每個資料夾的項目數、為了比內容讀進的位元組
  都有上限，超過是 ``too_large``，時限到是 ``timeout``。
- **gitdir 可以在專案根內任何位置**：走訪排除實際的 gitdir 與 commondir，任何一層叫 ``.git`` 的
  項目也不列（子資料夾裡有 ``.git`` 的當成另一個 repo，整個列成一個新資料夾）。
- **不顯示內容**：``.env`` 類、Touka 的密碼檔名、私鑰檔名（``git_command``），以及
  ``st_nlink > 1`` 的檔（hardlink 能把上面這些換個名字）。
- 和 git 不同的地方（``approximate``）：不讀全域 excludesFile、config 的 include、換行轉換與
  ``.gitattributes``、子模組的工作區、連結的內容。不偵測改名。
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import heapq
import stat
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from src.services.resource_manager import resource_manager as rm
from src.utils import git_index, git_refs
from src.utils.git_command import PRIVATE_KEY_NAMES, PRIVATE_KEY_SUFFIXES
from src.utils.git_config import MAX_CONFIG_BYTES, parse_config
from src.utils.git_diff import MAX_DIFF_BYTES, MAX_DIFF_LINES, is_binary, text_diff
from src.utils.git_ignore import MAX_IGNORE_BYTES, IgnoreLimitError, Ignores
from src.utils.git_index import GitIndexError, read_index_entries
from src.utils.git_objects import (
    GIT_TIMEOUT,
    GIT_TOO_DEEP,
    GIT_TOO_LARGE,
    MAX_OBJECT_BYTES,
    GitReadError,
    ObjectStore,
    check_oid,
    flatten_tree,
    object_id,
    parse_commit,
    parse_tree,
)
from src.utils.hard_floor import is_secret_path
from src.utils.repo_paths import (
    folded_name,
    is_git_name,
    is_repo_part,
    is_safe_part,
    split_repo_path,
)
from src.utils.time_utils import get_monotonic_ms

if TYPE_CHECKING:
    import os
    from collections.abc import Callable

    from src.utils.git_config import RepoConfig
    from src.utils.git_index import IndexEntry
    from src.utils.git_objects import Commit

MAX_PARALLEL_READS = 2
MAX_STATUS_PATHS = 50_000  # index 項目加走訪到的項目
MAX_SNAPSHOT_PATHS = 20_000
MAX_DIR_ENTRIES = 10_000  # 一個資料夾
MAX_INDEX_BYTES = 64 * 1024 * 1024
MAX_HASH_BYTES = 256 * 1024 * 1024  # 一次請求為了比內容讀進的檔案合計
MAX_STATUS_FILES = 500
MAX_LOG = 50
RECENT_COMMITS = 5
MAX_TURN_FILES = 200
MAX_TURN_COMMITS = 50
READ_SECONDS = 10.0
SNAPSHOT_START_SECONDS = 1.5
SNAPSHOT_END_SECONDS = 3.0
SHORT_ID = 7

OK, NO_GIT, UNSUPPORTED, OUTSIDE, TOO_LARGE, TIMEOUT = (
    "ok", "no_git", "unsupported", "outside", "too_large", "timeout",
)  # fmt: skip
BAD_REQUEST = "bad_request"
BASE_HEAD, BASE_INDEX = "HEAD", "INDEX"
AGAINST_WORKTREE, AGAINST_INDEX = "worktree", "index"
_STATES = {
    git_index.NO_GIT: NO_GIT, git_refs.GITDIR_OUTSIDE: OUTSIDE, GIT_TOO_LARGE: TOO_LARGE,
    GIT_TOO_DEEP: TOO_LARGE, GIT_TIMEOUT: TIMEOUT, git_index.INDEX_TOO_LARGE: TOO_LARGE,
}  # fmt: skip
_CONFLICTS = {
    frozenset({1, 2, 3}): "UU", frozenset({2, 3}): "AA", frozenset({1, 2}): "UD",
    frozenset({1, 3}): "DU", frozenset({2}): "AU", frozenset({3}): "UA", frozenset({1}): "DD",
}  # fmt: skip
_KINDS = {0o100644: "file", 0o100755: "file", 0o100664: "file", 0o120000: "link"}
_GIT_SKIP = frozenset({"objects", "refs", "logs", "index", "HEAD", "ORIG_HEAD", "FETCH_HEAD"})
_GIT_SKIP_FILES = _GIT_SKIP | {"COMMIT_EDITMSG"}
_WORD = 0xFFFFFFFF  # index 的 stat 欄位是 32 位元
_NEVER_RACY = (_WORD + 1, 0)
_NS = 1_000_000_000


class GitBusyError(Exception):
    """同時的 git 讀取已滿（畫面回 429）."""


class GitStateError(Exception):
    """這個請求讀不了；``state`` 見下.

    ``no_git``、``unsupported``、``outside``、``too_large``、``timeout`` 或 ``bad_request``
    （``reason`` 是 ``path``、``base``、``expect``）。
    """

    def __init__(self, state: str, reason: str | None = None) -> None:
        super().__init__(state)
        self.state, self.reason = state, reason


@dataclass(frozen=True)
class CommitInfo:
    """一個 commit：``time`` 是 committer 的 epoch 秒，``author`` 只有名字."""

    id: str
    short: str
    subject: str
    time: int | None
    author: str


@dataclass(frozen=True)
class HeadSummary:
    """頂列：``state`` 不是 ``ok`` 時其他欄位是空的."""

    state: str
    reason: str | None = None
    branch: str | None = None
    detached: str | None = None
    head: CommitInfo | None = None
    worktrees: tuple[git_refs.Worktree, ...] = ()


@dataclass(frozen=True)
class FileState:
    """``staged``／``worktree`` 照 ``git status --porcelain=v2`` 的 XY；新檔兩個都是 ``?``."""

    path: str
    staged: str
    worktree: str


@dataclass(frozen=True)
class GitStatus(HeadSummary):
    """``files`` 依路徑排序、最多 ``MAX_STATUS_FILES``；``counts`` 是全部的."""

    recent_commits: tuple[CommitInfo, ...] = ()
    counts: dict[str, int] = field(default_factory=dict)
    files: tuple[FileState, ...] = ()
    truncated: bool = False
    approximate: bool = False
    untracked_listed: bool = True  # False：忽略規則超過上限，新檔不列


@dataclass(frozen=True)
class FileDiff:
    """``hash`` 是新那邊的內容編號；``hidden`` 時不給內容、行數與編號."""

    path: str
    status: str  # added／modified／deleted／unchanged
    binary: bool = False
    too_large: bool = False
    hidden: bool = False
    additions: int | None = None
    deletions: int | None = None
    lines: tuple[str, ...] = ()
    truncated: bool = False
    changed_since: bool = False
    hash: str | None = None


@dataclass(frozen=True)
class Snapshot:
    """回合開始時的專案：``files``／``meta`` 是（路徑 → stat）；``clean``：stat 同 index 的."""

    state: str
    reason: str | None = None
    head: str | None = None
    files: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    meta: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    clean: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class TurnFile:
    """這一回合改的一個檔；隱藏的、太大的沒有行數與編號."""

    path: str
    change: str  # added／modified／deleted
    additions: int | None
    deletions: int | None
    hash: str | None


@dataclass(frozen=True)
class TurnChanges:
    """回合卡片：``commits`` 是回合中新增的 commit 數（≤ ``MAX_TURN_COMMITS``）."""

    state: str
    reason: str | None = None
    base: str | None = None
    head: str | None = None
    commits: int = 0
    config_changed: bool = False
    files: tuple[TurnFile, ...] = ()
    truncated: bool = False


# --- 名額與時限 ---------------------------------------------------------------------------------


class _Slots:
    used = 0


class _Budget:
    def __init__(self, seconds: float) -> None:
        self.deadline = get_monotonic_ms() + seconds * 1000
        self.hashed = 0

    def check(self) -> None:
        if get_monotonic_ms() > self.deadline:
            raise GitReadError(GIT_TIMEOUT)

    def read(self, root: str, parts: tuple[str, ...]) -> tuple[bytes, os.stat_result] | None:
        """讀工作區的檔案拿來比內容；合計超過 ``MAX_HASH_BYTES`` 丟 ``GIT_TOO_LARGE``."""
        self.check()
        found = rm.project_read(root, parts, MAX_OBJECT_BYTES)
        self.hashed += len(found[0]) if found else 0
        if self.hashed > MAX_HASH_BYTES:
            raise GitReadError(GIT_TOO_LARGE)
        return found


async def _run[R](work: Callable[..., R], *args: Any, seconds: float = READ_SECONDS) -> R:
    if _Slots.used >= MAX_PARALLEL_READS:
        raise GitBusyError
    _Slots.used += 1
    task = asyncio.ensure_future(asyncio.to_thread(work, *args, _Budget(seconds)))

    def release(done: asyncio.Future[R]) -> None:
        _Slots.used -= 1
        if not done.cancelled():
            done.exception()  # 沒人等的結果也取走，不留警告

    task.add_done_callback(release)
    return await asyncio.shield(task)


# --- 開 repo -------------------------------------------------------------------------------------


@dataclass
class _Repo:
    root: str
    dirs: git_refs.GitDirs
    config: RepoConfig
    head: git_refs.Head
    head_id: str | None
    store: ObjectStore
    budget: _Budget
    approximate: bool = False


def _open(root: str, budget: _Budget) -> _Repo:
    dirs = rm.git_dir_of(root)
    if dirs.state != git_refs.GITDIR_OK:
        raise GitStateError(_STATES.get(dirs.state, UNSUPPORTED), dirs.state)
    config = parse_config(rm.git_read(root, (*dirs.common_dir, "config"), MAX_CONFIG_BYTES) or b"")
    if config.unsupported():
        raise GitStateError(UNSUPPORTED, config.unsupported())
    head = git_refs.read_head(rm, root, dirs.git_dir)
    head_id = head.detached or git_refs.read_branch(rm, root, dirs.common_dir, head.branch or "")
    store = ObjectStore(rm, root, (*dirs.common_dir, "objects"), on_read=budget.check)
    autocrlf = config.autocrlf not in {None, "false"}
    loose = config.has_include or autocrlf or config.excludes_file is not None
    return _Repo(root, dirs, config, head, head_id, store, budget, loose)


def _guarded[R](work: Callable[[_Repo], R], root: str, budget: _Budget) -> R:
    """開 repo、做事、關 store；讀不了的轉成 ``GitStateError``."""
    try:
        repo = _open(root, budget)
        with repo.store:
            return work(repo)
    except GitReadError as exc:
        raise GitStateError(_STATES.get(exc.reason, UNSUPPORTED), exc.reason) from exc
    except GitIndexError as exc:
        raise GitStateError(_STATES.get(exc.reason, UNSUPPORTED), exc.reason) from exc


def _commit(repo: _Repo, oid: str) -> Commit:
    return parse_commit(repo.store.read(oid, kind="commit").data)


def _info(oid: str, commit: Commit) -> CommitInfo:
    author = commit.author.split(" <", 1)[0]
    return CommitInfo(oid, oid[:SHORT_ID], commit.subject, commit.time, author)


def _tree_of(repo: _Repo, commit_id: str | None) -> dict[bytes, tuple[int, str]]:
    return flatten_tree(repo.store, _commit(repo, commit_id).tree) if commit_id else {}


def _index(repo: _Repo) -> tuple[IndexEntry, ...]:
    data = rm.git_read(repo.root, (*repo.dirs.git_dir, "index"), MAX_INDEX_BYTES)
    return read_index_entries(data, max_entries=MAX_STATUS_PATHS) if data else ()


def _hidden(parts: tuple[str, ...], info: os.stat_result | None) -> bool:
    name = folded_name(parts[-1])
    private = name in PRIVATE_KEY_NAMES or name.endswith(PRIVATE_KEY_SUFFIXES)
    return private or is_secret_path(parts) or (info is not None and info.st_nlink > 1)


# --- 走訪工作區 ----------------------------------------------------------------------------------


@dataclass
class _Scan:
    stats: dict[str, os.stat_result] = field(default_factory=dict)  # tracked 與沒被忽略的新檔
    untracked: list[str] = field(default_factory=list)
    meta: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    listed: bool = True
    approximate: bool = False
    seen: int = 0


def _key(info: os.stat_result) -> tuple[Any, ...]:
    kind = "link" if stat.S_ISLNK(info.st_mode) else "file"
    return kind, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino


class _Walker:
    """走訪專案根：不跟隨連結、不進被忽略且沒有 tracked 檔的資料夾、不進 gitdir 與 commondir."""

    def __init__(self, repo: _Repo, tracked: set[str], cap: int) -> None:
        self.repo, self.tracked, self.cap = repo, tracked, cap
        self.dirs = {tuple(p.split("/")[:n]) for p in tracked for n in range(1, p.count("/") + 1)}
        self.skip = {repo.dirs.git_dir, repo.dirs.common_dir}
        self.ignores = Ignores(ignorecase=repo.config.ignorecase)
        self.scan = _Scan()

    def _ignored(self, parts: tuple[str, ...], is_dir: bool) -> bool:
        try:
            return not self.scan.listed or self.ignores.ignored(parts, is_dir)  # 超量後全當忽略
        except IgnoreLimitError:
            self.scan.listed = False
            return True

    def _rules(self, base: tuple[str, ...] | None, parts: tuple[str, ...]) -> None:
        with contextlib.suppress(GitReadError):  # 規則檔是連結：git 也不讀
            data = rm.git_read(self.repo.root, parts, MAX_IGNORE_BYTES)
            try:
                self.ignores.add(base, data or b"")
            except IgnoreLimitError:
                self.scan.listed = False

    def run(self) -> _Scan:
        self._rules(None, (*self.repo.dirs.common_dir, "info", "exclude"))
        stack: list[tuple[tuple[str, ...], bool]] = [((), False)]
        while stack:
            self.repo.budget.check()
            self._folder(*stack.pop(), stack)
        if not self.scan.listed:
            self.scan.untracked.clear()
        return self.scan

    def _folder(self, parts: tuple[str, ...], ignored: bool, stack: list[Any]) -> None:
        listed = rm.project_list(self.repo.root, parts, MAX_DIR_ENTRIES) or []
        self.scan.seen += len(listed)
        if self.scan.seen > self.cap:
            raise GitReadError(GIT_TOO_LARGE)
        names = {name: kind for name, kind, _info in listed}
        if parts and any(is_git_name(name) for name in names) and parts not in self.dirs:
            if not ignored and self.scan.listed:  # 另一個 repo：git 列成一個資料夾
                self.scan.untracked.append("/".join(parts) + "/")
            return
        if names.get(".gitignore") == "file" and self.scan.listed:
            self._rules(parts, (*parts, ".gitignore"))
        for name, kind, info in listed:
            self._entry((*parts, name), kind, info, ignored, stack)

    def _entry(
        self, child: tuple[str, ...], kind: str, info: os.stat_result, ignored: bool,
        stack: list[Any],
    ) -> None:  # fmt: skip
        name, path = child[-1], "/".join(child)
        if child in self.skip:
            return
        if not is_repo_part(name):  # 不安全的名稱不碰（Windows 上會變成別的檔）
            self.scan.approximate |= name != ".git"
            return
        if name in {".gitignore", ".gitattributes"}:
            self.scan.meta[path] = _key(info)
            self.scan.approximate |= name == ".gitattributes"
        if kind == "dir":
            hide = ignored or self._ignored(child, True)
            if child in self.dirs or not hide:
                stack.append((child, hide))
        elif kind in {"file", "link"}:
            if path in self.tracked:
                self.scan.stats[path] = info
            elif not ignored and not self._ignored(child, False):
                self.scan.stats[path] = info
                self.scan.untracked.append(path)


def _same_stat(entry: IndexEntry, info: os.stat_result, racy_from: tuple[int, int]) -> bool:
    mtime = ((info.st_mtime_ns // _NS) & _WORD, info.st_mtime_ns % _NS)
    ctime = ((info.st_ctime_ns // _NS) & _WORD, info.st_ctime_ns % _NS)
    same_ino = entry.ino in {0, info.st_ino & _WORD}
    same = (entry.mtime, entry.ctime, entry.size) == (mtime, ctime, info.st_size & _WORD)
    return same and same_ino and entry.mtime < racy_from  # 和 index 同時寫的要看內容（racy git）


def _racy_from(repo: _Repo) -> tuple[int, int]:
    info = rm.project_lstat(repo.root, (*repo.dirs.git_dir, "index"))
    return (0, 0) if info is None else (info.st_mtime_ns // _NS, info.st_mtime_ns % _NS)


# --- 狀態 ----------------------------------------------------------------------------------------


def _kind(mode: int) -> str:
    return _KINDS.get(mode, "submodule")


def _staged(entry: IndexEntry, head: tuple[int, str] | None) -> str:
    if entry.intent_to_add:
        return "."
    if head is None:
        return "A"
    if _kind(head[0]) != entry.kind:
        return "T"
    return "." if (entry.mode, entry.oid) == head else "M"


def _worktree(
    repo: _Repo, entry: IndexEntry, where: tuple[tuple[str, ...], os.stat_result | None], racy: Any
) -> str:
    parts, info = where
    if entry.intent_to_add:
        return "A"
    if entry.skip_worktree or entry.assume_unchanged or entry.kind == "submodule":
        repo.approximate |= entry.kind == "submodule"
        return "."
    if info is None:
        return "D"
    if ("link" if stat.S_ISLNK(info.st_mode) else "file") != entry.kind:
        return "T"
    flipped = bool(info.st_mode & stat.S_IXUSR) != (entry.mode == 0o100755)
    if entry.kind == "file" and flipped and repo.config.filemode is not False:
        return "M"
    if _same_stat(entry, info, racy):
        return "."
    if entry.kind == "link" or info.st_size > MAX_OBJECT_BYTES:  # 不讀連結的內容與太大的檔
        repo.approximate = True
        return "M"
    found = repo.budget.read(repo.root, parts)
    return "D" if found is None else "." if object_id("blob", found[0]) == entry.oid else "M"


def _states(repo: _Repo, entries: tuple[IndexEntry, ...], scan: _Scan) -> list[FileState]:
    head = _tree_of(repo, repo.head_id)
    stages: dict[bytes, set[int]] = {}
    racy = _racy_from(repo)
    out: list[FileState] = []
    for entry in entries:
        stages.setdefault(entry.name, set()).add(entry.stage)
        path = entry.name.decode("utf-8", "replace")
        if entry.stage:
            continue
        x, parts = _staged(entry, head.get(entry.name)), split_repo_path(entry.name)
        if parts is None:
            repo.approximate, y = True, "."
        else:
            y = _worktree(repo, entry, (parts, scan.stats.get(path)), racy)
        if (x, y) != (".", "."):
            out.append(FileState(path, x, y))
    for name, found in stages.items():
        if 0 not in found:
            xy = _CONFLICTS[frozenset(found)]
            out.append(FileState(name.decode("utf-8", "replace"), xy[0], xy[1]))
    out += [FileState(p.decode("utf-8", "replace"), "D", ".") for p in head if p not in stages]
    return out + [FileState(path, "?", "?") for path in scan.untracked]


def _counts(files: list[FileState]) -> dict[str, int]:
    conflict = [f.staged + f.worktree in _CONFLICTS.values() for f in files]
    normal = [f for f, bad in zip(files, conflict, strict=True) if not bad]
    return {
        "staged": sum(f.staged not in ".?" for f in normal),
        "unstaged": sum(f.worktree not in ".?" for f in normal),
        "untracked": sum(f.staged == "?" for f in normal),
        "conflicts": sum(conflict),
    }


def _head_fields(repo: _Repo) -> dict[str, Any]:
    worktrees = git_refs.list_worktrees(rm, repo.root, repo.dirs.common_dir)
    head = _info(repo.head_id, _commit(repo, repo.head_id)) if repo.head_id else None
    branch, detached = repo.head.branch, repo.head.detached
    return {"branch": branch, "detached": detached, "head": head, "worktrees": tuple(worktrees)}


def _summary(repo: _Repo) -> HeadSummary:
    return HeadSummary(OK, **_head_fields(repo))


def _status(repo: _Repo) -> GitStatus:
    entries = _index(repo)
    scan = _Walker(repo, {e.name.decode("utf-8", "replace") for e in entries},
                   MAX_STATUS_PATHS - len(entries)).run()  # fmt: skip
    files = sorted(_states(repo, entries, scan), key=lambda f: f.path)
    return GitStatus(
        OK, **_head_fields(repo), recent_commits=tuple(_log(repo, RECENT_COMMITS)),
        counts=_counts(files), files=tuple(files[:MAX_STATUS_FILES]),
        truncated=len(files) > MAX_STATUS_FILES, approximate=repo.approximate or scan.approximate,
        untracked_listed=scan.listed,
    )  # fmt: skip


def _log(repo: _Repo, limit: int) -> list[CommitInfo]:
    """照 commit 時間由新到舊（同時間先進先出，和 ``git log`` 一樣）；淺複製缺的父 commit 略過."""
    if not repo.head_id:
        return []
    heap = [(0, 0, repo.head_id, _commit(repo, repo.head_id))]
    seen, out = {repo.head_id}, []
    while heap and len(out) < limit:
        _time, _order, oid, commit = heapq.heappop(heap)
        out.append(_info(oid, commit))
        for parent in commit.parents:
            if parent in seen:
                continue
            seen.add(parent)
            with contextlib.suppress(GitReadError):
                found = _commit(repo, parent)
                heapq.heappush(heap, (-(found.time or 0), len(seen), parent, found))
    return out


# --- diff ----------------------------------------------------------------------------------------


def _blob_at(repo: _Repo, commit_id: str | None, parts: tuple[str, ...]) -> str | None:
    """這個 commit 裡這個路徑的一般檔 blob 編號（逐層讀 tree，不攤平整棵）."""
    if not commit_id:
        return None
    oid = _commit(repo, commit_id).tree
    for depth, part in enumerate(parts):
        tree = parse_tree(repo.store.read(oid, kind="tree").data)
        found = next((e for e in tree if e.name == part.encode()), None)
        if found is None or found.kind != ("file" if depth == len(parts) - 1 else "tree"):
            return None
        oid = found.oid
    return oid


def _blob(repo: _Repo, oid: str | None) -> bytes | None:
    """比對用的舊內容；沒有是空的，比 ``MAX_DIFF_BYTES`` 大回 None（不整份讀進來）."""
    try:
        return repo.store.read(oid, kind="blob", max_bytes=MAX_DIFF_BYTES).data if oid else b""
    except GitReadError as exc:
        if exc.reason != GIT_TOO_LARGE:
            raise
        return None


def _old_side(repo: _Repo, parts: tuple[str, ...], base: str) -> str | None:
    if base == BASE_INDEX:
        name = "/".join(parts).encode()
        return next((e.oid for e in _index(repo) if e.name == name and not e.stage), None)
    commit_id = repo.head_id if base == BASE_HEAD else base
    if base != BASE_HEAD:
        try:
            _commit(repo, check_oid(base))
        except GitReadError as exc:
            if exc.reason == GIT_TIMEOUT:
                raise
            raise GitStateError(BAD_REQUEST, "base") from exc
    return _blob_at(repo, commit_id, parts)


def _new_side(
    repo: _Repo, parts: tuple[str, ...], against: str
) -> tuple[bytes | None, os.stat_result | None, bool]:
    """（內容, fstat, 讀得到）.

    不存在是（None, None, True），不是一般檔案或太大是（None, None, False）。
    """
    if against == AGAINST_INDEX:
        oid = _old_side(repo, parts, BASE_INDEX)
        return (repo.store.read(oid, kind="blob").data if oid else None), None, True
    try:
        found = repo.budget.read(repo.root, parts)
    except GitReadError as exc:
        if exc.reason == GIT_TIMEOUT:
            raise
        return None, None, False
    return (found[0], found[1], True) if found else (None, None, True)


def _diff(repo: _Repo, request: tuple[str, ...], base: str, against: str, extra: tuple) -> FileDiff:
    expect, max_lines = extra
    old_id = _old_side(repo, request, base)
    new, info, readable = _new_side(repo, request, against)
    new_id = object_id("blob", new) if new is not None else None
    shown: dict[str, Any] = {"path": "/".join(request), "status": _change(old_id, new_id, readable)}
    if _hidden(request, info):
        return FileDiff(**shown, hidden=True)  # 編號也不比（不然能拿編號猜內容）
    shown |= {"changed_since": expect is not None and expect != new_id, "hash": new_id}
    old = _blob(repo, old_id) if readable else None
    if old is not None and (is_binary(old) or is_binary(new or b"")):
        return FileDiff(**shown, binary=True)
    found = None if old is None else text_diff(old, new or b"", max_lines=max_lines,
                                                  check=repo.budget.check)  # fmt: skip
    if found is None:
        return FileDiff(**shown, too_large=True)
    counts = {"additions": found.additions, "deletions": found.deletions}
    return FileDiff(**shown, **counts, lines=found.lines, truncated=found.truncated)


def _change(old_id: str | None, new_id: str | None, readable: bool) -> str:
    if old_id is None:
        return "added" if new_id or not readable else "unchanged"
    if new_id is None:
        return "modified" if not readable else "deleted"
    return "unchanged" if old_id == new_id else "modified"


# --- 回合快照 -----------------------------------------------------------------------------------


def _git_meta(repo: _Repo, scan: _Scan, cap: int) -> None:
    """記下 gitdir 與 commondir 底下會影響狀態的檔（config、info/exclude、hook…）的 stat."""
    for base in {repo.dirs.git_dir, repo.dirs.common_dir}:
        stack = [base]
        while stack:
            parts = stack.pop()
            listed = rm.project_list(repo.root, parts, MAX_DIR_ENTRIES) or []
            scan.seen += len(listed)
            if scan.seen > cap:
                raise GitReadError(GIT_TOO_LARGE)
            for name, kind, info in listed:
                if name in _GIT_SKIP_FILES or name.endswith(".lock"):
                    continue
                child = (*parts, name)
                if kind != "dir":
                    scan.meta["/".join(child)] = _key(info)
                elif is_safe_part(name):
                    stack.append(child)


def _snapshot(repo: _Repo) -> Snapshot:
    entries = [e for e in _index(repo) if not e.stage]
    tracked = {e.name.decode("utf-8", "replace"): e for e in entries}
    walker = _Walker(repo, set(tracked), MAX_SNAPSHOT_PATHS)
    scan = walker.run()
    if not scan.listed:
        raise GitStateError(TOO_LARGE, "ignore_rules")  # 新檔看不到，卡片會漏
    _git_meta(repo, scan, MAX_SNAPSHOT_PATHS)
    racy = _racy_from(repo)
    clean = {  # stat 相同的才算；和 index 同一秒寫的（racy）另外比內容
        path: e.oid for path, e in tracked.items()
        if path in scan.stats and _same_stat(e, scan.stats[path], _NEVER_RACY)
        and _worktree(repo, e, (tuple(path.split("/")), scan.stats[path]), racy) == "."
    }  # fmt: skip
    files = {path: _key(info) for path, info in scan.stats.items()}
    return Snapshot(OK, head=repo.head_id, files=files, meta=scan.meta, clean=clean)


def _turn_file(
    repo: _Repo, path: str, before: Snapshot, base: dict[bytes, tuple[int, str]]
) -> TurnFile | None:
    parts = tuple(path.split("/"))
    old_id = base[path.encode()][1] if path.encode() in base else None
    new, info, readable = _new_side(repo, parts, AGAINST_WORKTREE)
    new_id = object_id("blob", new) if new is not None else None
    if new is None and readable:
        return TurnFile(path, "deleted", *_counts_of(repo, old_id, b""), None) if old_id else None
    if old_id is not None and old_id == new_id and before.clean.get(path) == old_id:
        return None  # 開始時乾淨、現在也和 HEAD 一樣（只是碰過）
    change = "modified" if old_id else "added"
    if _hidden(parts, info) or new is None:
        return TurnFile(path, change, None, None, None)
    return TurnFile(path, change, *_counts_of(repo, old_id, new), new_id)


def _counts_of(repo: _Repo, old_id: str | None, new: bytes) -> tuple[int | None, int | None]:
    old = _blob(repo, old_id)
    found = None if old is None else text_diff(old, new, max_lines=0, check=repo.budget.check)
    return (found.additions, found.deletions) if found else (None, None)


def _commits_between(repo: _Repo, base: str | None, head: str | None) -> int:
    count, stack, seen = 0, [head] if head and head != base else [], {head}
    while stack and count < MAX_TURN_COMMITS:
        count += 1
        with contextlib.suppress(GitReadError):  # 淺複製缺的父 commit
            for parent in _commit(repo, stack.pop()).parents:
                if parent != base and parent not in seen:
                    seen.add(parent)
                    stack.append(parent)
    return count


def _compare(repo: _Repo, before: Snapshot) -> TurnChanges:
    after = _snapshot(repo)
    changed = sorted(p for p in before.files.keys() | after.files.keys()
                     if before.files.get(p) != after.files.get(p))  # fmt: skip
    base = _tree_of(repo, before.head)
    files: list[TurnFile] = []
    for at, path in enumerate(changed):
        if len(files) >= MAX_TURN_FILES:
            changed = changed[at:]
            break
        found = _turn_file(repo, path, before, base)
        files += [found] if found else []
    else:
        changed = []
    commits = _commits_between(repo, before.head, after.head)
    return TurnChanges(
        OK, base=before.head, head=after.head, commits=commits,
        config_changed=before.meta != after.meta, files=tuple(files), truncated=bool(changed),
    )  # fmt: skip


# --- 對外的入口 ----------------------------------------------------------------------------------


def _or_state[R](
    make: Callable[[str, str | None], R], work: Callable[[_Repo], R], root: str, budget: _Budget
) -> R:
    """讀不了時回 ``make(state, reason)``（畫面與回合卡片照狀態顯示）."""
    try:
        return _guarded(work, root, budget)
    except GitStateError as exc:
        return make(exc.state, exc.reason)


async def head_summary(root: str) -> HeadSummary:
    """分支、HEAD 的 commit 與 worktrees（頂列用）；滿了丟 ``GitBusyError``."""
    return await _run(_or_state, HeadSummary, _summary, root)


async def status(root: str) -> GitStatus:
    """``git status`` 加最近 5 個 commit；讀不了時 ``state`` 不是 ok；滿了丟 ``GitBusyError``."""
    return await _run(_or_state, GitStatus, _status, root)


async def log(root: str, limit: int = MAX_LOG) -> list[CommitInfo]:
    """最近 ``limit``（≤ ``MAX_LOG``）個 commit；讀不了丟 ``GitStateError``."""
    count = max(0, min(limit, MAX_LOG))
    return await _run(_guarded, lambda repo: _log(repo, count), root)


async def branches(root: str) -> tuple[str | None, list[tuple[str, str]]]:
    """（目前的分支, [(名稱, 編號)…]）；讀不了丟 ``GitStateError``."""

    def work(repo: _Repo) -> tuple[str | None, list[tuple[str, str]]]:
        return repo.head.branch, git_refs.list_branches(rm, repo.root, repo.dirs.common_dir)

    return await _run(_guarded, work, root)


async def file_diff(
    root: str, path: str, *, base: str = BASE_HEAD, against: str = AGAINST_WORKTREE,
    expect: str | None = None, max_lines: int = MAX_DIFF_LINES,
) -> FileDiff:  # fmt: skip
    """一個檔的 diff；讀不了丟 ``GitStateError``.

    ``base`` 是 ``HEAD``、``INDEX`` 或 40 位 commit 編號，``against`` 是工作區或 index；``expect``
    是之前的內容編號（不同就 ``changed_since``）。
    """
    parts = split_repo_path(path) if isinstance(path, str) else None
    if parts is None or against not in {AGAINST_WORKTREE, AGAINST_INDEX}:
        raise GitStateError(BAD_REQUEST, "path")
    try:
        expect = None if expect is None else check_oid(expect)
    except GitReadError as exc:
        raise GitStateError(BAD_REQUEST, "expect") from exc
    extra = (expect, max(0, min(max_lines, MAX_DIFF_LINES)))
    return await _run(_guarded, lambda repo: _diff(repo, parts, base, against, extra), root)


async def snapshot(root: str) -> Snapshot:
    """回合開始時拍的快照（``SNAPSHOT_START_SECONDS`` 內）；滿了丟 ``GitBusyError``."""
    return await _run(_or_state, Snapshot, _snapshot, root, seconds=SNAPSHOT_START_SECONDS)


async def compare_snapshots(root: str, before: Snapshot) -> TurnChanges:
    """回合結束時再拍一次，和 ``before`` 比出這一回合改的檔（``SNAPSHOT_END_SECONDS`` 內）."""
    if before.state != OK:
        return TurnChanges(before.state, before.reason)
    work = functools.partial(_compare, before=before)
    return await _run(_or_state, TurnChanges, work, root, seconds=SNAPSHOT_END_SECONDS)
