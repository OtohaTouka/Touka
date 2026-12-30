"""讀 git 的服務：狀態、diff、log、分支、HEAD 摘要、回合快照與比較（ADR-0341 PR 1b）.

畫面（PR 2）、「看」的工具（PR 4b）與回合卡片（PR 3）都只經這裡讀 git；專案根要先過共用閘門
（``project_root_gate``，呼叫端負責）。repo 是代理人寫得到的：

- **不跑 git**：全部由 ``utils/git_*`` 自己解析，I/O 只經 ``ResourceManager`` 不跟隨連結的方法。
- **一次請求一個 ``ObjectStore``**：工作量預算與讀取次數才算數；每次讀物件前查時限。
- **上限**：畫面與工具同時 ``MAX_PARALLEL_READS`` 個，回合快照另外 ``MAX_PARALLEL_SNAPSHOTS`` 個
  （滿了丟 ``GitBusyError``；被取消的請求等它的執行緒真的結束才釋出名額）；每個請求有時限、根只驗
  一次、專案只走一次；index 的段落、走訪的項目數、每個資料夾的項目數、為了比內容讀進的位元組
  都有上限，超過是 ``too_large``，時限到是 ``timeout``。
- **gitdir 可以在專案根內任何位置**：走訪排除實際的 gitdir 與 commondir，任何一層叫 ``.git`` 的
  項目也不列（子資料夾裡有 ``.git`` 的當成另一個 repo，整個列成一個新資料夾）。
- **不顯示內容**：``.env`` 類、Touka 的密碼檔名、私鑰與帳密檔名（``git_command``），以及
  ``st_nlink > 1`` 的檔（hardlink 能把上面這些換個名字）。
- 和 git 不同的地方（``approximate``）：不讀全域 excludesFile、config 的 include、換行轉換與
  ``.gitattributes``、子模組的工作區、連結的內容、別的專案的資料夾（ADR-0332）。不偵測改名。
"""

from __future__ import annotations

import asyncio
import bisect
import contextlib
import functools
import heapq
import itertools
import stat
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

from src.services.resource_manager import resource_manager as rm
from src.utils import git_index, git_refs
from src.utils.git_command import (
    CREDENTIAL_FILE_NAMES,
    CREDENTIAL_FILE_SUFFIXES,
    PRIVATE_KEY_NAMES,
    PRIVATE_KEY_SUFFIXES,
    is_protected_branch,
)
from src.utils.git_config import MAX_CONFIG_BYTES, parse_config
from src.utils.git_diff import MAX_DIFF_BYTES, MAX_DIFF_LINES, is_binary, text_diff
from src.utils.git_ignore import MAX_IGNORE_BYTES, IgnoreLimitError, Ignores
from src.utils.git_index import GitIndexError, read_index_entries
from src.utils.git_objects import (
    GIT_INVALID,
    GIT_LINK,
    GIT_MISSING,
    GIT_OTHER_PROJECTS,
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
from src.utils.secrets import PRIVATE_KEY, SecretScanIncompleteError, find_secrets
from src.utils.time_utils import get_monotonic_ms
from src.utils.turn_files import MAX_TURN_COMMITS, MAX_TURN_FILES

if TYPE_CHECKING:
    import os
    from collections.abc import Callable, Iterable

    from memory_server.utils.no_follow import WalkEntry

    from src.utils.git_config import RepoConfig
    from src.utils.git_index import IndexEntry
    from src.utils.git_objects import Commit

MAX_PARALLEL_READS = 2  # 畫面與工具
MAX_PARALLEL_SNAPSHOTS = 2  # 回合快照與比較：另一組，不和畫面搶
READS, SNAPSHOTS = "reads", "snapshots"
MAX_STATUS_PATHS = 50_000  # index 項目加走訪到的項目
MAX_INDEX_SEGMENTS = 1_000_000  # index 所有路徑的段落合計（很深的路徑逐層處理會很慢）
MAX_SNAPSHOT_PATHS = 20_000
MAX_DIR_ENTRIES = 10_000  # 一個資料夾
MAX_INDEX_BYTES = 64 * 1024 * 1024
MAX_HASH_BYTES = 256 * 1024 * 1024  # 一次請求為了比內容讀進的檔案合計
MAX_IGNORE_TOTAL = 4 * 1024 * 1024  # 一次請求讀進的忽略規則檔合計
MAX_STATUS_FILES = 500
MAX_LOG = 50
DEFAULT_LOG = 20  # git 工具的 log 不給 limit 時
# commit 訊息第一行與作者名的上限（commit 物件可到 32 MiB，原樣交出去會卡住回應與顯示）
MAX_SUBJECT_CHARS = 1_000
MAX_AUTHOR_CHARS = 200
CUT_MARK = "\u2026"
RECENT_COMMITS = 5
MAX_TURN_ANCESTORS = 200  # 數回合中的 commit 時，開始的 HEAD 最多往回標幾個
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
    GIT_OTHER_PROJECTS: OUTSIDE,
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
_folded = functools.lru_cache(maxsize=4096)(folded_name)  # 走訪時每一項都比 gitdir
_KEY_BYTES = 8 * 1024 + 128  # 8 KiB 內開始的私鑰標記都認得：跟著 secrets 最長標記（標籤、BLOCK）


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
    """頂列：``state`` 不是 ``ok`` 時其他欄位是空的.

    ``push_to_main``：照 repo 自己的設定，人在終端不帶參數 ``git push`` 會推到 main 或 master
    （``push.default`` 是 upstream 而這個分支的 merge 指到它們，或 ``remote.*.push`` 把別的
    分支推過去）。
    """

    state: str
    reason: str | None = None
    branch: str | None = None
    detached: str | None = None
    head: CommitInfo | None = None
    worktrees: tuple[git_refs.Worktree, ...] = ()
    push_to_main: bool = False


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
    """回合開始時的專案：``files``／``meta`` 是（路徑 → stat）；``clean``：stat 同 index 的.

    ``files`` 也記另一個 repo（路徑結尾是 ``/``，stat 是它的 ``.git``）與名稱不安全的檔。
    """

    state: str
    reason: str | None = None
    head: str | None = None
    files: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    meta: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    clean: dict[str, str] = field(default_factory=dict)
    approximate: bool = False
    unlisted: int = 0


@dataclass(frozen=True)
class TurnFile:
    """這一回合改的一個檔；隱藏的、太大的、另一個 repo（結尾是 ``/``）、不讀的沒有行數與編號.

    ``unreadable``：名稱不安全、不讀內容（不可印的字元照 Python 的 ``repr`` 跳脫）。
    """

    path: str
    change: str  # added／modified／deleted／unreadable
    additions: int | None
    deletions: int | None
    hash: str | None


@dataclass(frozen=True)
class TurnChanges:
    """回合卡片：``commits`` 是回合中新增的 commit 數（≤ ``MAX_TURN_COMMITS``）.

    ``approximate``：有和 git 不同或沒讀的地方；``unlisted``：名稱不安全、沒進去看的資料夾數。
    """

    state: str
    reason: str | None = None
    base: str | None = None
    head: str | None = None
    commits: int | None = None  # None：算不出來（state 不是 ok 時也是）
    config_changed: bool = False
    files: tuple[TurnFile, ...] = ()
    truncated: bool = False
    approximate: bool = False
    unlisted: int = 0


# --- 名額與時限 ---------------------------------------------------------------------------------


class _Slots:
    used: ClassVar[dict[str, int]] = {READS: 0, SNAPSHOTS: 0}


class _Budget:
    def __init__(self, seconds: float) -> None:
        self.deadline = get_monotonic_ms() + seconds * 1000
        self.hashed = 0

    def check(self) -> None:
        if get_monotonic_ms() > self.deadline:
            raise GitReadError(GIT_TIMEOUT)

    def read(self, root: str, parts: tuple[str, ...]) -> tuple[bytes, os.stat_result] | None:
        """讀工作區的檔案拿來比內容：一個檔超過 ``MAX_OBJECT_BYTES`` 丟 ``GIT_TOO_LARGE``.

        整個請求合計 ``MAX_HASH_BYTES``：剩下的額度不夠就是整個請求太大（讀的上限是剩下的額度）。
        """
        self.check()
        left = MAX_HASH_BYTES - self.hashed
        try:
            found = rm.project_read(root, parts, min(MAX_OBJECT_BYTES, left))
        except GitReadError as exc:
            whole = exc.reason == GIT_TOO_LARGE and left < MAX_OBJECT_BYTES  # 超過單檔上限的只標它
            if whole and getattr(rm.project_lstat(root, parts), "st_size", 0) <= MAX_OBJECT_BYTES:
                raise GitStateError(TOO_LARGE, GIT_TOO_LARGE) from exc
            raise
        self.hashed += len(found[0]) if found else 0
        return found


async def _run[R](
    work: Callable[..., R], *args: Any, seconds: float = READ_SECONDS, pool: str = READS
) -> R:
    limit = MAX_PARALLEL_SNAPSHOTS if pool == SNAPSHOTS else MAX_PARALLEL_READS
    if _Slots.used[pool] >= limit:
        raise GitBusyError
    _Slots.used[pool] += 1
    task = asyncio.ensure_future(asyncio.to_thread(work, *args, _Budget(seconds)))

    def release(done: asyncio.Future[R]) -> None:
        _Slots.used[pool] -= 1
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


def _open(text: str, budget: _Budget) -> _Repo:
    root = rm.git_root(text)  # 根與區這個請求只驗一次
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
    loose |= dirs.git_dir + dirs.common_dir != (".git", ".git")  # 在別的資料夾：裡面的檔不列
    loose |= not config.ignorecase and rm.project_lstat(root, (".GIT",)) is not None  # 不分大小寫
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


def _cut(text: str, limit: int, *, cut: bool = False) -> str:
    """超過 ``limit`` 字（或讀的時候已經切過）就切掉並接 ``CUT_MARK``."""
    return text[:limit] + CUT_MARK if cut or len(text) > limit else text


def _info(oid: str, commit: Commit) -> CommitInfo:
    author = _cut(commit.author.split(" <", 1)[0], MAX_AUTHOR_CHARS)
    subject = _cut(commit.subject, MAX_SUBJECT_CHARS, cut=commit.subject_cut)
    return CommitInfo(oid, oid[:SHORT_ID], subject, commit.time, author)


def _tree_of(repo: _Repo, commit_id: str | None) -> dict[bytes, tuple[int, str]]:
    return flatten_tree(repo.store, _commit(repo, commit_id).tree) if commit_id else {}


def _index(repo: _Repo) -> tuple[IndexEntry, ...]:
    data = rm.git_read(repo.root, (*repo.dirs.git_dir, "index"), MAX_INDEX_BYTES)
    entries = read_index_entries(data, max_entries=MAX_STATUS_PATHS) if data else ()
    if sum(e.name.count(b"/") + 1 for e in entries) > MAX_INDEX_SEGMENTS:
        raise GitReadError(GIT_TOO_LARGE)
    return entries


def hidden_file(parts: tuple[str, ...], info: os.stat_result | None, *data: bytes | None) -> bool:
    """金鑰類檔名或內容、Touka 的密碼檔、硬連結：當成看不到（讀 git 與讀專案圖片共用）."""
    name = folded_name(parts[-1])
    private = name in PRIVATE_KEY_NAMES | CREDENTIAL_FILE_NAMES
    private |= name.endswith(PRIVATE_KEY_SUFFIXES + CREDENTIAL_FILE_SUFFIXES)
    private |= any(_private_key(text) for text in data if text)
    return private or is_secret_path(parts) or (info is not None and info.st_nlink > 1)


def _private_key(data: bytes) -> bool:
    """開頭 ``_KEY_BYTES`` 有私鑰（``find_secrets`` 的種類，金鑰樣式只有那一份；掃不完當成有）."""
    try:
        hits = find_secrets(data[:_KEY_BYTES].decode("utf-8", "replace"))
    except SecretScanIncompleteError:
        return True
    return any(hit.kind == PRIVATE_KEY for hit in hits)


def _git_part(repo: _Repo, parts: tuple[str, ...]) -> bool:
    """在 gitdir 或 commondir 底下：逐段不分大小寫比（只差大小寫的也排除，標 ``approximate``）."""
    for base in (repo.dirs.git_dir, repo.dirs.common_dir):
        head = parts[: len(base)]
        if len(head) == len(base) and tuple(map(_folded, head)) == tuple(map(_folded, base)):
            repo.approximate |= head != base
            return True
    return False


# --- 走訪工作區 ----------------------------------------------------------------------------------


@dataclass
class _Scan:
    stats: dict[str, os.stat_result] = field(default_factory=dict)  # tracked 與沒被忽略的新檔
    untracked: list[str] = field(default_factory=list)
    meta: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    nested: dict[tuple[str, ...], os.stat_result | None] = field(default_factory=dict)  # 別的 repo
    odd: dict[str, os.stat_result | None] = field(default_factory=dict)  # 不讀的（None：沒 lstat）
    listed: bool = True
    approximate: bool = False
    unlisted: int = 0  # 名稱不安全、沒 lstat 的項目與沒進去看的資料夾
    seen: int = 0


def _key(info: os.stat_result) -> tuple[Any, ...]:
    kind = "link" if stat.S_ISLNK(info.st_mode) else "file"
    return kind, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino


class _Walker:
    """走訪專案根一次：不跟隨連結、不進被忽略且沒有 tracked 檔的資料夾、巢狀 repo 與子模組.

    gitdir 與 commondir 不列；``git_meta`` 時改成記下裡面會影響狀態的檔（config、hook…）的 stat。
    走訪先給一個資料夾的檔案再進子資料夾，所以 ``.gitignore`` 在判斷子資料夾前就讀到；檔案的
    忽略判斷等整棵走完再算。
    """

    def __init__(
        self, repo: _Repo, entries: Iterable[IndexEntry], cap: int, *, git_meta: bool = False
    ) -> None:
        self.repo, self.cap, self.git_meta = repo, cap, git_meta
        self.tracked = {e.name.decode("utf-8", "replace"): e.kind for e in entries}
        self.fold = str.casefold if repo.config.ignorecase else str  # 是不是 tracked 照設定比大小寫
        self.folded = {self.fold(p) for p in self.tracked}
        self.paths = sorted(tuple(self.fold(p).split("/")) for p in self.tracked)  # 二分搜尋
        self.ignores = Ignores(ignorecase=repo.config.ignorecase)
        self.scan = _Scan(approximate=len(self.folded) < len(self.tracked))  # tracked 只差大小寫
        self.hidden: set[tuple[str, ...]] = set()  # 被忽略、因為下面有 tracked 檔才進去的資料夾
        self.started: dict[tuple[str, ...], int] = {}  # 資料夾 → 進去時 found 的長度
        self.found: list[tuple[tuple[str, ...], os.stat_result | None]] = []
        self.rule_bytes = 0
        self.names = 0  # git_walk 問過的名稱；有下落的（列出、略過、不 lstat）都在 scan.seen

    def _has_tracked(self, parts: tuple[str, ...]) -> bool:
        parts = tuple(map(self.fold, parts))
        at = bisect.bisect_right(self.paths, parts)  # parts 本身是 tracked 檔時排在下面的前面
        return at < len(self.paths) and self.paths[at][: len(parts)] == parts

    def _count(self) -> None:
        self.scan.seen += 1
        if self.scan.seen > self.cap:
            raise GitReadError(GIT_TOO_LARGE)
        if self.scan.seen % 64 == 0:
            self.repo.budget.check()

    def _ignored(self, parts: tuple[str, ...], is_dir: bool) -> bool:
        try:
            return not self.scan.listed or self.ignores.ignored(parts, is_dir)  # 超量後全當忽略
        except IgnoreLimitError:
            self.scan.listed = False
            return True

    def _rules(self, base: tuple[str, ...] | None, parts: tuple[str, ...]) -> None:
        data = b""
        with contextlib.suppress(GitReadError):  # 規則檔是連結：git 也不讀
            data = rm.git_read(self.repo.root, parts, MAX_IGNORE_BYTES) or b""
        self.rule_bytes += len(data)
        if self.rule_bytes > MAX_IGNORE_TOTAL:  # 一個請求讀進的規則檔合計
            raise GitReadError(GIT_TOO_LARGE)
        try:
            self.ignores.add(base, data, self.repo.budget.check)
        except IgnoreLimitError:
            self.scan.listed = False

    def run(self) -> _Scan:
        self._rules(None, (*self.repo.dirs.common_dir, "info", "exclude"))
        walk = rm.git_walk(self.repo.root, skip_dir=self._skip, skip_name=self._odd,
                           max_names=MAX_DIR_ENTRIES)  # fmt: skip
        for entry in walk:
            self._entry(entry)
        self.scan.approximate |= self.names > self.scan.seen  # lstat 時不見了（含 Windows 長路徑）
        for at, (parts, info) in enumerate(self.found):
            if at % 256 == 0:
                self.repo.budget.check()
            self._file(parts, info)
        if not self.scan.listed:
            self.scan.untracked.clear()
        return self.scan

    def _odd(self, parts: tuple[str, ...]) -> bool:
        """``git_walk`` 在 lstat 前問每個名稱：Windows 上會變成別的檔的不 lstat，記成不讀的."""
        self.names += 1
        if is_safe_part(parts[-1]):
            return False
        self._count()
        if not _git_part(self.repo, parts) and parts[:-1] not in self.scan.nested:
            self.found.append((parts, None))
        return True

    def _skip(self, child: tuple[str, ...]) -> bool:
        """``git_walk`` 問要不要略過這個資料夾（每個子資料夾問一次，也在這裡數）."""
        parent, name = child[:-1], child[-1]
        self._count()
        if parent in self.scan.nested:
            return True
        if _git_part(self.repo, child):
            return not self.git_meta or name in _GIT_SKIP
        if self.tracked.get("/".join(child)) == "submodule":
            self.scan.approximate = True  # 子模組：git 不往下列，裡面的改變看不到
            return True
        if is_git_name(name):
            self._nested(child, None)
            return True
        hide = parent in self.hidden or self._ignored(child, True)
        if hide and not self._has_tracked(child):
            return True
        if not is_repo_part(name):  # 不安全的名稱不碰（Windows 上會變成別的檔）：裡面沒看
            self.scan.approximate, self.scan.unlisted = True, self.scan.unlisted + 1
            return True
        if hide:
            self.hidden.add(child)
        return False

    def _entry(self, entry: WalkEntry) -> None:
        parts, kind, info = entry
        if kind == "dir":
            self.started[parts] = len(self.found)
            return
        self._count()
        name = parts[-1]
        if _git_part(self.repo, parts):
            if self.git_meta and name not in _GIT_SKIP_FILES and not name.endswith(".lock"):
                self.scan.meta["/".join(parts)] = _key(info)
        elif parts[:-1] in self.scan.nested:
            return
        elif is_git_name(name):
            self._nested(parts, info)
        elif kind in {"file", "link"}:
            if name == ".gitignore" and kind == "file" and self.scan.listed:
                self._rules(parts[:-1], parts)
            self.found.append((parts, info))
        self.scan.approximate |= kind == "other"  # FIFO、裝置、專用空間（ADR-0332）：不讀也不列

    def _nested(self, parts: tuple[str, ...], info: os.stat_result | None) -> None:
        """``.git`` 一類的名稱：上一層沒有 tracked 檔就是另一個 repo（假的記號也算，裡面不看）."""
        parent = parts[:-1]
        self.scan.approximate |= parts[-1] != ".git"
        if parent and parent not in self.scan.nested and not self._has_tracked(parent):
            self.scan.approximate = True
            del self.found[self.started[parent] :]  # 先走到的檔都在它下面（深度優先）
            for inner in [p for p in self.scan.nested if p[: len(parent)] == parent]:
                del self.scan.nested[inner]  # 名稱排在 .git 前面、先被當成另一個 repo 的
                self.scan.untracked = [u for u in self.scan.untracked if u != "/".join(inner) + "/"]
            self.scan.nested[parent] = info or rm.project_lstat(self.repo.root, parts)
            self.scan.untracked.append("/".join(parent) + "/")

    def _file(self, parts: tuple[str, ...], info: os.stat_result | None) -> None:
        path = "/".join(parts)
        known = self.fold(path) in self.folded  # tracked（core.ignorecase 時不分大小寫）
        self.scan.approximate |= known and path not in self.tracked  # 只差大小寫：狀態會說刪掉
        if info and parts[-1] in {".gitignore", ".gitattributes"}:
            self.scan.meta[path] = _key(info)
            self.scan.approximate |= parts[-1] == ".gitattributes"
        if not known and (parts[:-1] in self.hidden or self._ignored(parts, False)):
            return
        if info is None or not is_repo_part(parts[-1]):  # 不讀內容：短名只記 stat，其他只記名稱
            self.scan.approximate, self.scan.odd[path] = True, info
            self.scan.unlisted += info is None
        else:
            self.scan.stats[path] = info
            if not known:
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


def _staged(entry: IndexEntry, head: tuple[int, str] | None) -> str:
    if entry.intent_to_add:
        return "."
    if head is None:
        return "A"
    if _KINDS.get(head[0], "submodule") != entry.kind:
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
    for at, entry in enumerate(entries):
        if at % 1024 == 0:
            repo.budget.check()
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
    closed = functools.cache(functools.partial(_in_space, repo))
    shown = [f for f in out if not closed(f.path.rpartition("/")[0])]
    repo.approximate |= len(shown) < len(out)
    return shown + [FileState(path, "?", "?") for path in scan.untracked]


def _in_space(repo: _Repo, folder: str) -> bool:
    """Git 記得的這個資料夾是別的專案的（ADR-0332）；查不了的（例如名稱太長）當成不是."""
    repo.budget.check()
    try:
        parts = tuple(itertools.takewhile(is_safe_part, folder.split("/")))
        rm.project_lstat(repo.root, parts)
    except (GitReadError, OSError) as exc:
        return getattr(exc, "reason", None) == GIT_OTHER_PROJECTS
    return False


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
    fields = {"branch": branch, "detached": detached, "head": head, "worktrees": tuple(worktrees)}
    return fields | {"push_to_main": _push_to_main(repo.config, branch)}


def _branch_name(ref: str) -> str:
    """推送目的地的簡寫（照 git）：``refs/heads/main``、``heads/main``、``main`` 都是 main."""
    return ref.removeprefix("refs/").removeprefix("heads/")


def _push_to_main(config: RepoConfig, branch: str | None) -> bool:
    """不帶參數的 push 可能推到 main 或 master（只看 repo 自己的設定；寧可多報）.

    算的：``remote.*.push`` 的目的地是 main／master（簡寫、同名推同名也算：本機的 main 代理人改
    ref 檔就能移動）、有萬用字元或是 ``:``；``push.default=matching``；任何 ``remote.*.mirror``；
    config 有 include（讀不全）；目前的分支不是 main／master，而它的上游（``branch.<b>.merge``）是
    （``push.default`` 可能寫在看不到的全域設定）。目前就在 main 上時不算（人推 main 是預期的）。
    """
    if config.has_include or config.mirror or config.push_default == "matching":
        return True
    for spec in config.push_specs:
        if spec.startswith("^"):
            continue
        source, colon, target = spec.removeprefix("+").partition(":")
        # 沒寫目的地的 HEAD 是推目前的分支到同名，和沒設定時一樣（目前就在 main 上時不算）
        target = (target if colon else source).strip()
        if not target or "*" in target or is_protected_branch(_branch_name(target)):
            return True
    if branch is None or is_protected_branch(branch):
        return False
    merge = dict(config.merges).get(branch)
    return merge is not None and is_protected_branch(_branch_name(merge))


def _status(repo: _Repo) -> GitStatus:
    entries = _index(repo)
    scan = _Walker(repo, entries, MAX_STATUS_PATHS - len(entries)).run()
    files = sorted(_states(repo, entries, scan), key=lambda f: f.path)
    return GitStatus(
        OK, **_head_fields(repo), recent_commits=tuple(_log(repo, RECENT_COMMITS)),
        counts=_counts(files), files=tuple(files[:MAX_STATUS_FILES]),
        truncated=len(files) > MAX_STATUS_FILES, approximate=repo.approximate or scan.approximate,
        untracked_listed=scan.listed,
    )  # fmt: skip


def _log(repo: _Repo, limit: int) -> list[CommitInfo]:
    """照 commit 時間由新到舊（同時間先進先出，和 ``git log`` 一樣）；停在淺複製的邊界."""
    if not repo.head_id:
        return []
    edge = rm.git_read(repo.root, (*repo.dirs.common_dir, "shallow"), MAX_CONFIG_BYTES)
    shallow = set((edge or b"").split())  # 這些 commit 的父 commit 本來就不在
    heap = [(0, 0, repo.head_id, _commit(repo, repo.head_id))]
    seen, out = {repo.head_id}, []
    while heap and len(out) < limit:
        _time, _order, oid, commit = heapq.heappop(heap)
        out.append(_info(oid, commit))
        for parent in commit.parents:
            if parent in seen:
                continue
            seen.add(parent)
            found = _commit_or_missing(repo, parent)
            if found is None and oid.encode() not in shallow:
                raise GitReadError(GIT_MISSING)  # 不在邊界上缺 commit：歷史不能無聲變短
            if found is not None:
                heapq.heappush(heap, (-(found.time or 0), len(seen), parent, found))
    return out


def _commit_or_missing(repo: _Repo, oid: str) -> Commit | None:
    """找不到的 commit 回 None；壞掉的、時限、上限照丟."""
    try:
        return _commit(repo, oid)
    except GitReadError as exc:
        if exc.reason != GIT_MISSING:
            raise
        return None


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

    不存在是（None, None, True），連結、不是一般檔案或這個檔太大是（None, None, False）。
    """
    if against == AGAINST_INDEX:
        oid = _old_side(repo, parts, BASE_INDEX)
        return (repo.store.read(oid, kind="blob").data if oid else None), None, True
    try:
        found = repo.budget.read(repo.root, parts)
    except GitReadError as exc:
        if exc.reason not in {GIT_LINK, GIT_INVALID, GIT_TOO_LARGE}:  # 區、時限照丟
            raise
        return None, None, False
    return (found[0], found[1], True) if found else (None, None, True)


def _diff(repo: _Repo, request: tuple[str, ...], base: str, against: str, extra: tuple) -> FileDiff:
    expect, max_lines = extra
    try:  # 看 index 也先問：別的專案的不給（ADR-0332）
        where = rm.project_lstat(repo.root, request)
    except GitReadError as exc:
        if exc.reason != GIT_LINK:
            raise
        where = None  # 路上是連結：只有工作區那邊讀不到（和 _new_side 一樣）
    folder = where is not None and stat.S_ISDIR(where.st_mode)
    if _git_part(repo, request) or (folder and against == AGAINST_WORKTREE):
        raise GitStateError(BAD_REQUEST, "path")  # gitdir 裡的檔、資料夾都不給 diff
    old_id = _old_side(repo, request, base)
    new, info, readable = _new_side(repo, request, against)
    new_id = object_id("blob", new) if new is not None else None
    shown: dict[str, Any] = {"path": "/".join(request), "status": _change(old_id, new_id, readable)}
    old = _blob(repo, old_id) if readable else None
    if hidden_file(request, info, new, old):
        if base not in {BASE_HEAD, BASE_INDEX}:  # 拿自己做的 commit 當基準就能驗證猜的內容
            raise GitStateError(BAD_REQUEST, "base")
        return FileDiff(**shown, hidden=True)  # 編號也不比（不然能拿編號猜內容）
    shown |= {"changed_since": expect is not None and expect != new_id, "hash": new_id}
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


def _snapshot(repo: _Repo) -> Snapshot:
    entries = [e for e in _index(repo) if not e.stage]
    tracked = {e.name.decode("utf-8", "replace"): e for e in entries}
    scan = _Walker(repo, entries, MAX_SNAPSHOT_PATHS, git_meta=True).run()
    if not scan.listed:
        raise GitStateError(TOO_LARGE, "ignore_rules")  # 新檔看不到，卡片會漏
    racy = _racy_from(repo)
    clean = {  # stat 相同的才算；和 index 同一秒寫的（racy）另外比內容
        path: e.oid for path, e in tracked.items()
        if path in scan.stats and _same_stat(e, scan.stats[path], _NEVER_RACY)
        and _worktree(repo, e, (tuple(path.split("/")), scan.stats[path]), racy) == "."
    }  # fmt: skip
    files = {path: _key(info) if info else () for path, info in (scan.stats | scan.odd).items()}
    files |= {"/".join(p) + "/": _key(info) for p, info in scan.nested.items() if info}
    return Snapshot(
        OK, head=repo.head_id, files=files, meta=scan.meta, clean=clean,
        approximate=scan.approximate or repo.approximate, unlisted=scan.unlisted,
    )  # fmt: skip


def _turn_file(
    repo: _Repo, path: str, before: Snapshot, base: dict[bytes, tuple[int, str]]
) -> TurnFile | None:
    parts = tuple(path.split("/"))
    old_id = base[path.encode()][1] if path.encode() in base else None
    new, info, readable = _new_side(repo, parts, AGAINST_WORKTREE)
    new_id = object_id("blob", new) if new is not None else None
    if new is None and readable:  # 開始時還沒進 git 的也列（沒有行數）
        hide = old_id is None or hidden_file(parts, None)
        counts = (None, None) if hide else _counts_of(repo, old_id, b"")
        return TurnFile(path, "deleted", *counts, None)
    if old_id is not None and old_id == new_id and before.clean.get(path) == old_id:
        return None  # 開始時乾淨、現在也和 HEAD 一樣（只是碰過）
    change = "modified" if old_id else "added"
    if hidden_file(parts, info, new) or new is None:
        return TurnFile(path, change, None, None, None)
    return TurnFile(path, change, *_counts_of(repo, old_id, new), new_id)


def _unread(path: str, before: Snapshot, after: Snapshot) -> TurnFile:
    """另一個 repo（結尾是 ``/``）與名稱不安全的檔：只比 stat，不讀內容."""
    if not path.endswith("/"):
        shown = "".join(c if c.isprintable() else repr(c)[1:-1] for c in path)
        return TurnFile(shown, "unreadable", None, None, None)
    gone, had = path not in after.files, path in before.files
    return TurnFile(path, "deleted" if gone else "modified" if had else "added", None, None, None)


def _counts_of(repo: _Repo, old_id: str | None, new: bytes) -> tuple[int | None, int | None]:
    old = _blob(repo, old_id)
    if old is None or _private_key(old):  # HEAD 那邊是私鑰：改了或刪了都不給行數
        return None, None
    found = text_diff(old, new, max_lines=0, check=repo.budget.check)
    return (found.additions, found.deletions) if found else (None, None)


def _reachable(repo: _Repo, start: str | None, stop: set[str], limit: int) -> tuple[set[str], set]:
    """從 ``start`` 往回、碰到 ``stop`` 就停，最多 ``limit`` 個；回（走到的, 沒停的原因）.

    原因是 ``full``（數到上限，只有它）、``missing``（缺 commit）、``root``（走到第一個 commit）。
    """
    found: set[str] = set()
    stack, why = ([start] if start and start not in stop else []), set()
    while stack:
        oid = stack.pop()
        if oid in found:
            continue
        if len(found) >= limit:
            return found, {"full"}
        found.add(oid)
        commit = _commit_or_missing(repo, oid)
        parents = commit.parents if commit else ()
        if not parents:
            why.add("root" if commit else "missing")
        stack += [p for p in parents if p not in stop]
    return found, why


def _commits_between(repo: _Repo, base: str | None, head: str | None) -> int | None:
    """回合中新增的 commit 數（``base..head``；數到 ``MAX_TURN_COMMITS`` 是「上限以上」）.

    有路沒停在開始的 HEAD（例如 reset 回舊的）或數到上限，就先標它的祖先（最多
    ``MAX_TURN_ANCESTORS`` 個）再數沒標過的；祖先沒標完、有缺的 commit 時是 None（不給錯的數字）。
    """
    new, why = _reachable(repo, head, {base} if base else set(), MAX_TURN_COMMITS)
    if why:  # 數到上限時數到的可能是舊的
        old, how = _reachable(repo, base, set(), MAX_TURN_ANCESTORS)
        new, why = _reachable(repo, head, old, MAX_TURN_COMMITS)
        if how - {"root"}:  # 祖先沒標完：數到的可能是舊的
            return None
    return None if "missing" in why else len(new)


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
        odd = path.endswith("/") or split_repo_path(path) is None
        found = _unread(path, before, after) if odd else _turn_file(repo, path, before, base)
        files += [found] if found else []
    else:
        changed = []
    commits = _commits_between(repo, before.head, after.head)
    return TurnChanges(
        OK, base=before.head, head=after.head, commits=commits,
        config_changed=before.meta != after.meta, files=tuple(files), truncated=bool(changed),
        approximate=after.approximate, unlisted=after.unlisted,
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
    return await _run(_or_state, HeadSummary, lambda r: HeadSummary(OK, **_head_fields(r)), root)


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
    return await _run(
        _or_state, Snapshot, _snapshot, root, seconds=SNAPSHOT_START_SECONDS, pool=SNAPSHOTS
    )


async def compare_snapshots(root: str, before: Snapshot) -> TurnChanges:
    """回合結束時再拍一次，和 ``before`` 比出這一回合改的檔（``SNAPSHOT_END_SECONDS`` 內）."""
    if before.state != OK:
        return TurnChanges(before.state, before.reason)
    work = functools.partial(_compare, before=before)
    return await _run(
        _or_state, TurnChanges, work, root, seconds=SNAPSHOT_END_SECONDS, pool=SNAPSHOTS
    )
