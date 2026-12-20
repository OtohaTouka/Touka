"""git 寫入工具的核心（ADR-0341 PR 4a）：proxy 讀 ``.git`` 檢查，執行器裡跑真的 git.

proxy 這邊只讀（RM 的不跟隨連結方法，不啟動子程序）；執行器那邊只用不跑 filter、不讀工作區屬性
的指令，每次都加 ``git_command.hardened_git_argv`` 的固定前綴。commit（計畫附錄 A5）：

1. 讀 HEAD、config、index 並檢查（格式、分支、index 狀態、``info/attributes`` 的 filter、暫存區
   沒有清單以外的改動），記下舊 commit 與這些路徑原本的 index 項目。
2. 不跟隨連結讀每個檔：名稱規則、一般檔、算 blob 編號、掃金鑰（只報 HEAD 版本沒有的行）。
3. 執行器 ``hash-object --no-filters -w``：編號要等於第 2 步算的，不同就是檔案在檢查時被改了。
4. ``update-index --add --cacheinfo`` → ``write-tree`` 得 T。
5. proxy 讀 T 和預期比：不同（中間有別的指令動了暫存區）就拒絕。
6. ``commit-tree`` → ``update-ref --no-deref``（帶舊值比對；全零代表分支必須還不存在）。

第 4 步之後任何一步被拒，都把這些路徑還原成第 1 步的項目；還原失敗在錯誤裡說（不蓋掉原因）。

新分支：同樣的 HEAD、config 檢查；``update-ref --no-deref <新> <HEAD> 全零`` → ``symbolic-ref``。
被拒一律丟 ``GitWriteRefused``，訊息只寫檔名、行號與種類，不寫檔案內容。
"""

from __future__ import annotations

import asyncio
import codecs
import re
import stat
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from src.services.hooks.tool_hooks import STOPPED_REASON
from src.services.resource_manager import resource_manager
from src.services.tool_errors import (
    PERMISSION_DENIED,
    RESOURCE_NOT_FOUND,
    TIMEOUT_EXCEEDED,
    UPSTREAM_ERROR,
    VALIDATION_ERROR,
    build_tool_error,
)
from src.utils.archive_names import shown, shown_raw
from src.utils.git_command import (
    GIT_STEP_SECONDS,
    MAX_COMMIT_BYTES,
    MAX_COMMIT_PATHS,
    ZERO_OID,
    blocked_commit_name,
    hardened_git_argv,
    has_bidi_control,
    is_commit_message,
    is_writable_branch,
)
from src.utils.git_config import MAX_CONFIG_BYTES, parse_config
from src.utils.git_index import NO_GIT, GitIndexError, read_index_entries
from src.utils.git_objects import (
    GIT_LINK,
    GIT_TOO_LARGE,
    GIT_UNSUPPORTED,
    MAX_TREE_ENTRIES,
    GitReadError,
    ObjectStore,
    flatten_tree,
    object_id,
    parse_commit,
)
from src.utils.git_refs import (
    GIT_SYMBOLIC,
    GITDIR_OK,
    MAX_PACKED_REFS_BYTES,
    MAX_REF_BYTES,
    is_branch_name,
    parse_packed_refs,
    read_branch,
    read_head,
)
from src.utils.hard_floor import is_secret_path
from src.utils.repo_paths import is_safe_part, split_repo_path
from src.utils.secrets import (
    PRIVATE_KEY,
    SECRET_SCAN_MS,
    SecretScanIncompleteError,
    find_secrets,
    redact_secrets_from_content,
)
from src.utils.time_utils import get_monotonic_ms

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from src.models.identity import AgentIdentity
    from src.utils.git_index import IndexEntry
    from src.utils.secrets import SecretHit

MAX_INDEX_BYTES = 64 * 1024 * 1024
MAX_ATTRIBUTES_BYTES = 1024 * 1024
MAX_SHOWN_SECRETS = 20
MAX_OUTPUT_SHOWN = 2000
_REGULAR, _EXECUTABLE = 0o100644, 0o100755
_TYPE_MASK, _FILE_TYPE = 0o170000, 0o100000
_OID_LINE = re.compile(r"[0-9a-f]{40}")
# 讀 git 被拒的原因 →（錯誤種類, reason, 給模型的說明）
_READ_REFUSALS: dict[str, tuple[str, str, str]] = {
    GIT_LINK: (PERMISSION_DENIED, "link", "A link was found on the way to git data or a file."),
    GIT_TOO_LARGE: (
        VALIDATION_ERROR,
        "too_large",
        "The repository data (its tree, staging area or a git file) is too large for git_write.",
    ),
    GIT_SYMBOLIC: (
        PERMISSION_DENIED,
        "symbolic_branch",
        "The current branch is a symbolic ref; git_write does not follow it.",
    ),
    GIT_UNSUPPORTED: (
        PERMISSION_DENIED,
        "repo_unsupported",
        "This repository's format is not supported.",
    ),
}


class GitWriteRefused(Exception):
    """git_write 沒做（或做到一半停下）；``tool_error`` 是給模型的結構化錯誤."""

    def __init__(self, error_class: str, reason: str, message: str, **fields: Any) -> None:
        super().__init__(reason)
        self.reason, self.error_class, self.message, self.fields = (
            reason,
            error_class,
            message,
            fields,
        )

    @property
    def tool_error(self) -> str:
        """結構化錯誤（還原失敗時另有 ``index_restored: false``）."""
        return build_tool_error(self.error_class, self.message, reason=self.reason, **self.fields)

    def index_not_restored(self) -> None:
        """暫存區沒能還原：原本的原因不變，另外說清楚（禁令 59）."""
        self.fields["index_restored"] = False
        self.message += " The staging area could not be put back; check it with git status."


@dataclass(frozen=True)
class GitStep:
    """執行器跑完一次 git：``code`` 是 None 表示逾時（已收掉）；``output`` 是合併的輸出."""

    code: int | None
    output: str


class GitRunner(Protocol):
    """在這個專案的執行器裡跑一次 argv（cwd 是專案根）；正式的由工具組，測試換成本機 git."""

    async def __call__(self, argv: Sequence[str]) -> GitStep:
        """跑完回結束碼與輸出."""
        ...


@dataclass(frozen=True)
class RepoState:
    """第 1 步讀到的 repo；``index``、``tree`` 只在 commit 時讀."""

    root: str
    git_dir: tuple[str, ...]
    common: tuple[str, ...]
    branch: str
    head: str | None
    filemode: bool
    index: dict[bytes, IndexEntry] = field(default_factory=dict)
    tree: dict[bytes, tuple[int, str]] = field(default_factory=dict)


@dataclass(frozen=True)
class PathChange:
    """一個要 commit 的路徑：``oid`` 是 None 表示刪掉；``original`` 是原本的 index 項目."""

    path: str
    parts: tuple[str, ...]
    mode: int
    oid: str | None
    original: IndexEntry | None

    @property
    def index_key(self) -> bytes:
        """在 index 與 tree 裡的名稱."""
        return self.path.encode("utf-8")


@dataclass(frozen=True)
class CommitPlan:
    """第 2 步的結果：每個路徑的新內容與 commit 後預期的整棵 tree."""

    state: RepoState
    changes: tuple[PathChange, ...]
    expected: dict[bytes, tuple[int, str]]


def _refuse(error_class: str, reason: str, message: str, **fields: Any) -> GitWriteRefused:
    return GitWriteRefused(error_class, reason, message, **fields)


def _read_refusal(exc: GitReadError) -> GitWriteRefused:
    error_class, reason, message = _READ_REFUSALS.get(
        exc.reason,
        (PERMISSION_DENIED, "repo_invalid", f"The git data is not readable safely ({exc.reason})."),
    )
    return _refuse(error_class, reason, message)


# --- 第 1 步：HEAD、config、index -------------------------------------------------------------


def read_repo(root: str, *, with_index: bool = True) -> RepoState:
    """讀 repo 並做第 1 步的檢查（同步，呼叫端放進執行緒）."""
    try:
        return _read_repo(root, with_index)
    except GitReadError as exc:
        raise _read_refusal(exc) from exc
    except GitIndexError as exc:
        message = f"The staging area cannot be used ({exc.reason})."
        raise _refuse(PERMISSION_DENIED, "repo_unsupported", message) from exc


def _read_repo(root: str, with_index: bool) -> RepoState:
    dirs = resource_manager.git_dir_of(root)
    if dirs.state == NO_GIT:
        raise _refuse(RESOURCE_NOT_FOUND, "no_repo", "This project is not a git repository.")
    if dirs.state != GITDIR_OK:
        raise _refuse(
            PERMISSION_DENIED, "repo_unsupported", f"The git folder cannot be used ({dirs.state})."
        )
    filemode = _check_config(root, dirs.common_dir)
    for folder in dict.fromkeys((dirs.git_dir, dirs.common_dir)):
        _check_attributes(root, folder)
    head = read_head(resource_manager, root, dirs.git_dir)
    if head.branch is None:
        raise _refuse(
            PERMISSION_DENIED, "detached_head", "HEAD is detached; switch to a branch first."
        )
    oid = read_branch(resource_manager, root, dirs.common_dir, head.branch)
    state = RepoState(root, dirs.git_dir, dirs.common_dir, head.branch, oid, filemode)
    if not with_index:
        return state
    return RepoState(
        root, dirs.git_dir, dirs.common_dir, head.branch, oid, filemode,
        index=_read_index(root, dirs.git_dir), tree=_head_tree(root, dirs.common_dir, oid),
    )  # fmt: skip


def _check_config(root: str, common: tuple[str, ...]) -> bool:
    """格式不支援或有 include（裡面的設定 Touka 看不到）就拒絕；回 ``core.filemode`` 是否生效."""
    config = parse_config(
        resource_manager.git_read(root, (*common, "config"), MAX_CONFIG_BYTES) or b""
    )
    reason = config.unsupported() or ("include" if config.has_include else None)
    if reason:
        raise _refuse(
            PERMISSION_DENIED,
            "repo_unsupported",
            f"This repository's format or settings are not supported by git_write ({reason}).",
        )
    return config.filemode is not False


def _check_attributes(root: str, folder: tuple[str, ...]) -> None:
    """``info/attributes`` 提到 filter 就拒絕（那裡的 filter 不受 ``--attr-source`` 影響）."""
    data = resource_manager.git_read(root, (*folder, "info", "attributes"), MAX_ATTRIBUTES_BYTES)
    if data and b"filter" in data.lower():
        raise _refuse(
            PERMISSION_DENIED,
            "attributes_filter",
            "The repository's info/attributes sets a filter; git_write does not run filters.",
        )


def _read_index(root: str, git_dir: tuple[str, ...]) -> dict[bytes, IndexEntry]:
    data = resource_manager.git_read(root, (*git_dir, "index"), MAX_INDEX_BYTES)
    if data is None:
        return {}
    index: dict[bytes, IndexEntry] = {}
    for entry in read_index_entries(data, max_entries=MAX_TREE_ENTRIES):
        if entry.stage or entry.intent_to_add or entry.skip_worktree or entry.assume_unchanged:
            raise _refuse(
                PERMISSION_DENIED,
                "index_state",
                "The staging area has an entry git_write cannot handle (a conflict, "
                f"intent-to-add, skip-worktree or assume-unchanged): {shown_raw(entry.name)}",
            )
        index[entry.name] = entry
    return index


def _head_tree(root: str, common: tuple[str, ...], oid: str | None) -> dict[bytes, tuple[int, str]]:
    if oid is None:
        return {}
    with ObjectStore(resource_manager, root, (*common, "objects")) as store:
        tree = flatten_tree(store, parse_commit(store.read(oid, kind="commit").data).tree)
    # 照 git 的 canon_mode：一般檔只有 100644／100755（舊式 100664 讀進 index 就是 100644）
    return {name: (_canon_mode(mode), blob) for name, (mode, blob) in tree.items()}


def _canon_mode(mode: int) -> int:
    if mode & _TYPE_MASK != _FILE_TYPE:
        return mode
    return _EXECUTABLE if mode & stat.S_IXUSR else _REGULAR


# --- 第 2 步：要 commit 的檔 ---------------------------------------------------------------------


def plan_commit(state: RepoState, branch: str, paths: Sequence[str], message: str) -> CommitPlan:
    """檢查分支、路徑與暫存區，讀檔、掃金鑰（訊息也掃），算出預期的 tree（同步，放進執行緒）."""
    try:
        _check_branch(state, branch)
        targets = _targets(state, paths)
        _check_staged(state, {parts_name(parts) for parts in targets})
        changes = _read_changes(state, targets, message)
    except GitReadError as exc:
        raise _read_refusal(exc) from exc
    expected = dict(state.tree)
    for change in changes:
        if change.oid is None:
            expected.pop(change.index_key, None)
        else:
            expected[change.index_key] = (change.mode, change.oid)
    if expected == state.tree:
        raise _refuse(
            VALIDATION_ERROR, "nothing_to_commit", "These files are the same as the last commit."
        )
    return CommitPlan(state, tuple(changes), expected)


def parts_name(parts: tuple[str, ...]) -> bytes:
    """段落在 index 與 tree 裡的名稱."""
    return "/".join(parts).encode("utf-8")


def _check_branch(state: RepoState, branch: str) -> None:
    if not is_writable_branch(state.branch):
        raise _refuse(
            PERMISSION_DENIED,
            "protected_branch",
            "git_write does not commit to this branch (main or master in any part, HEAD, *_HEAD or "
            "a name like a commit id, a name starting with refs/, heads/, remotes/ or tags/, or "
            "non-ASCII); create a feature branch with new_branch first.",
        )
    if branch != state.branch:
        raise _refuse(
            VALIDATION_ERROR,
            "branch_mismatch",
            f"The current branch is '{shown(state.branch)}', not '{shown(branch)}'.",
        )
    _check_not_shadowed(state, branch, *(() if state.head else ("heads/",)))


def _check_not_shadowed(state: RepoState, branch: str, *extra: str) -> None:
    """refs、remotes、tags（新分支加 heads）已有同名或其下的 ref（不分大小寫）就拒絕."""
    refs = [f"refs/{kind}{branch}" for kind in ("", "remotes/", "tags/", *extra)]
    refs.append(f"refs/remotes/{branch.split('/')[0]}")  # 第一段是已有的遠端：會遮住之後 fetch 的
    try:
        packed = resource_manager.git_read(
            state.root, (*state.common, "packed-refs"), MAX_PACKED_REFS_BYTES
        )
        # 上限照檔案大小（每行至少 42 位元組）：和讀分支一樣，不因 ref 多而拒絕
        names = parse_packed_refs(packed or b"", max_refs=MAX_PACKED_REFS_BYTES)
    except GitReadError as exc:
        raise _read_refusal(exc) from exc
    packed_hit = any(f"{n}/".upper().startswith(f"{r}/".upper()) for n in names for r in refs)
    if packed_hit or any(_loose_ref(state, ref) for ref in refs):
        raise _refuse(
            VALIDATION_ERROR,
            "bad_branch_name",
            f"'{shown(branch)}' clashes with a branch, tag, remote or other ref (any case).",
        )


def _loose_ref(state: RepoState, ref: str) -> bool:
    try:
        parts = (*state.common, *ref.split("/"))
        return resource_manager.git_read(state.root, parts, MAX_REF_BYTES) is not None
    except GitReadError:  # 是資料夾（底下有 ref）、連結或太大：都當作這個名字有人用了
        return True


def _inside(parts: tuple[str, ...], folder: tuple[str, ...]) -> bool:
    return parts[: len(folder)] == folder


def _targets(state: RepoState, paths: Sequence[str]) -> list[tuple[str, ...]]:
    """每個路徑的段落：名稱安全、不重複、不在 git 資料夾裡、名稱裡沒有金鑰、不是金鑰類或交班檔."""
    targets: list[tuple[str, ...]] = []
    if len(paths) > MAX_COMMIT_PATHS:
        raise _refuse(VALIDATION_ERROR, "bad_path", f"At most {MAX_COMMIT_PATHS} paths per commit.")
    for path in paths:
        parts = split_repo_path(path) if isinstance(path, str) else None
        if parts is None or parts in targets or has_bidi_control(path) or not path.isprintable():
            raise _refuse(
                VALIDATION_ERROR, "bad_path", f"Not a usable repository path: {shown(str(path))}"
            )
        if _inside(parts, state.git_dir) or _inside(parts, state.common):
            raise _refuse(PERMISSION_DENIED, "git_folder", f"{shown(path)} is in the git folder.")
        if is_secret_path(parts) or blocked_commit_name(parts) or find_secrets(path):
            raise _refuse(
                PERMISSION_DENIED,
                "blocked_file",
                f"{shown(path)} has a secret in its name or looks like a key, credential, .env, "
                "Touka password or handover file; git_write does not commit it.",
            )
        targets.append(parts)
    return targets


def _check_staged(state: RepoState, requested: set[bytes]) -> None:
    """暫存區和 HEAD 不同的路徑都要在清單裡（審批卡看到的就是這個 commit 的全部）."""
    for name in sorted(state.index.keys() | state.tree.keys()):
        if name in requested:
            continue
        entry = state.index.get(name)
        if (None if entry is None else (entry.mode, entry.oid)) != state.tree.get(name):
            raise _refuse(
                PERMISSION_DENIED,
                "staged_outside_paths",
                f"The staging area also changes {shown_raw(name)}, which is not in paths; list "
                "it or unstage it first.",
            )


def _read_changes(
    state: RepoState, targets: list[tuple[str, ...]], message: str
) -> list[PathChange]:
    """不跟隨連結讀檔、算編號、掃金鑰（commit 訊息先掃）；合計 ≤ ``MAX_COMMIT_BYTES``.

    掃描：每個檔新舊兩版各 ≤ 60 秒；開始下一個檔前合計已過 60 秒就停（最多約 180 秒）。
    """
    deadline = get_monotonic_ms() + SECRET_SCAN_MS
    changes: list[PathChange] = []
    found = [f"(commit message):{hit.line} ({hit.kind})" for hit in find_secrets(message)]
    total = 0
    with ObjectStore(resource_manager, state.root, (*state.common, "objects")) as store:
        for parts in targets:
            change, data = _read_change(state, parts, MAX_COMMIT_BYTES - total)
            total += len(data)
            changes.append(change)
            if data:
                found += _new_secrets(store, state, change, data, deadline)
    if found:
        raise _refuse(
            PERMISSION_DENIED,
            "secret_found",
            "Possible secrets found (file:line, kind); nothing was committed. Remove them or ask "
            "the user to commit it themselves.",
            secrets=found[:MAX_SHOWN_SECRETS],
        )
    return changes


def _read_change(state: RepoState, parts: tuple[str, ...], room: int) -> tuple[PathChange, bytes]:
    path, name = "/".join(parts), parts_name(parts)
    original, committed = state.index.get(name), state.tree.get(name)
    prior = original.mode if original else (committed[0] if committed else None)
    info = resource_manager.project_lstat(state.root, parts)
    if info is None:
        if prior is None:
            raise _refuse(VALIDATION_ERROR, "path_not_found", f"{shown(path)} does not exist.")
        return PathChange(path, parts, _REGULAR, None, original), b""
    if not stat.S_ISREG(info.st_mode) or (prior is not None and prior & _TYPE_MASK != _FILE_TYPE):
        raise _refuse(
            PERMISSION_DENIED, "not_a_file", f"{shown(path)} is a link or not a regular file."
        )
    if info.st_size > room:
        raise _refuse(
            VALIDATION_ERROR,
            "too_large",
            "The files to commit add up to more than 32 MiB; commit them in smaller batches.",
        )
    data = resource_manager.git_read(state.root, parts, room)
    if data is None:
        raise _refuse(VALIDATION_ERROR, "path_not_found", f"{shown(path)} does not exist.")
    # 執行位元：照原本的項目（git 的 core.filemode=false 也是這樣）；新檔照 git 只看擁有者的位元
    if prior is None:
        executable = state.filemode and bool(info.st_mode & stat.S_IXUSR)
    else:
        executable = prior == _EXECUTABLE
    mode = _EXECUTABLE if executable else _REGULAR
    return PathChange(path, parts, mode, object_id("blob", data), original), data


def _new_secrets(
    store: ObjectStore, state: RepoState, change: PathChange, data: bytes, deadline: float
) -> list[str]:
    """疑似金鑰，只回「檔名:行號 (種類)」.

    HEAD 版本裡已經有同一種、同一段命中文字的不算（舊檔原有的不擋）；私鑰只命中 BEGIN 標記、看不到
    金鑰本身，一律算。
    """
    if get_monotonic_ms() > deadline:
        raise _refuse(TIMEOUT_EXCEEDED, "scan_timeout", "Scanning the files took too long.")
    text = _decoded(data)
    hits = _scan(change, text)
    if not hits:
        return []
    committed = state.tree.get(change.index_key)
    old = _decoded(store.read(committed[1], kind="blob").data) if committed else ""
    known = {(h.kind, old[h.start : h.end]) for h in _scan(change, old) if h.kind != PRIVATE_KEY}
    return [
        f"{shown(change.path)}:{hit.line} ({hit.kind})"
        for hit in hits
        if (hit.kind, text[hit.start : hit.end]) not in known
    ]


def _decoded(data: bytes) -> str:
    """有 UTF-32／16 的 BOM 就照它解碼（不然字與字之間夾著 NUL，樣式比不到）；其他照 UTF-8."""
    # 有 BOM 時再接上 UTF-8 解的那份（BOM 後面其實是 UTF-8 也掃得到；後面幾份的行號多算前面的）
    text = data.decode("utf-8", "replace")
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = data.decode("utf-16", "replace") + "\n" + text
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return data.decode("utf-32", "replace") + "\n" + text
    return text


def _scan(change: PathChange, text: str) -> list[SecretHit]:
    try:
        return find_secrets(text) if text else []
    except SecretScanIncompleteError as exc:
        raise _refuse(
            PERMISSION_DENIED,
            "secret_scan_incomplete",
            f"{shown(change.path)} could not be fully scanned for secrets.",
        ) from exc


# --- 第 3～6 步：執行器 -------------------------------------------------------------------------


def _unless_stopped(runner: GitRunner, stopped: Callable[[], bool] | None) -> GitRunner:
    """每一步之前看一次停止（ADR-0318 2026-12-16 修訂）；正在跑的那一步讓它做完.

    還原暫存區用原本的 ``runner``：停止之後一定要能還原。
    """

    async def run(argv: Sequence[str]) -> GitStep:
        if stopped is not None and stopped():
            raise _refuse(
                PERMISSION_DENIED,
                STOPPED_REASON,
                "git_write did not go on: this turn was stopped or has ended, or the project, "
                "the soul or the account it works for changed.",
            )
        return await runner(argv)

    return run


async def _git(runner: GitRunner, prefix: list[str], args: list[str]) -> str:
    step = await runner([*prefix, *args])
    if step.code is None:
        raise _refuse(
            TIMEOUT_EXCEEDED,
            "git_timeout",
            f"git {args[0]} did not finish within {GIT_STEP_SECONDS} seconds.",
        )
    if step.code != 0:
        text, _changed = redact_secrets_from_content(step.output[-MAX_OUTPUT_SHOWN:])
        raise _refuse(
            UPSTREAM_ERROR, "git_failed", f"git {args[0]} failed (exit {step.code}).", output=text
        )
    return step.output


def _oids(output: str) -> list[str]:
    return [line.strip() for line in output.splitlines() if _OID_LINE.fullmatch(line.strip())]


def _one_oid(output: str, step: str) -> str:
    found = _oids(output)
    if len(found) != 1:
        raise _refuse(UPSTREAM_ERROR, "git_output", f"git {step} did not print one object id.")
    return found[0]


def _index_args(changes: Sequence[tuple[str, int, str | None]]) -> list[str]:
    """``update-index``：有編號的用 ``--cacheinfo``，沒有的 ``--force-remove``（放在 ``--`` 後）."""
    args = ["update-index", "--add"]
    for path, mode, oid in changes:
        if oid is not None:
            args += ["--cacheinfo", f"{mode:o},{oid},{path}"]
    removed = [path for path, _mode, oid in changes if oid is None]
    return args + (["--force-remove", "--", *removed] if removed else [])


def _tree_matches(state: RepoState, tree_id: str, expected: dict[bytes, tuple[int, str]]) -> bool:
    try:
        with ObjectStore(resource_manager, state.root, (*state.common, "objects")) as store:
            return flatten_tree(store, tree_id) == expected
    except GitReadError as exc:  # 讀不到新 tree 照讀 git 的原因回，不說成暫存區被改
        raise _read_refusal(exc) from exc


async def commit(
    root: str,
    runner: GitRunner,
    identity: AgentIdentity,
    *,
    branch: str,
    message: str,
    paths: list[str],
    stopped: Callable[[], bool] | None = None,
) -> str:
    """把這些檔 commit 到目前的分支，回新的 commit 編號；``stopped`` 成立就停在下一步之前."""
    steps = _unless_stopped(runner, stopped)
    if not is_commit_message(message):
        raise _refuse(
            VALIDATION_ERROR,
            "bad_message",
            "The message must be 1 to 4,000 characters with no control characters except newline "
            "and tab (invisible format characters such as bidi controls are not allowed either).",
        )
    state = await asyncio.to_thread(read_repo, root)
    plan = await asyncio.to_thread(plan_commit, state, branch, paths, message)
    prefix = hardened_git_argv("/".join(state.git_dir), identity.agent_id)
    files = [change for change in plan.changes if change.oid is not None]
    if files:
        hashed = await _git(
            steps, prefix, ["hash-object", "--no-filters", "-w", "--", *(c.path for c in files)]
        )
        if _oids(hashed) != [change.oid for change in files]:
            raise _refuse(
                PERMISSION_DENIED,
                "changed_during_check",
                "A file changed while it was being checked; nothing was committed. Try again.",
            )
    await _git(steps, prefix, _index_args([(c.path, c.mode, c.oid) for c in plan.changes]))
    try:
        return await _finish(steps, prefix, plan, branch, message)
    except GitWriteRefused as exc:
        await _restore(runner, prefix, plan, exc)
        raise


async def _finish(
    runner: GitRunner, prefix: list[str], plan: CommitPlan, branch: str, message: str
) -> str:
    """第 4～6 步（update-index 之後）：任何一步失敗，呼叫端都把暫存區還原."""
    state = plan.state
    tree = _one_oid(await _git(runner, prefix, ["write-tree"]), "write-tree")
    if not await asyncio.to_thread(_tree_matches, state, tree, plan.expected):
        raise _refuse(
            PERMISSION_DENIED,
            "index_changed",
            "The staging area changed during the commit (another command touched it); nothing was "
            "committed.",
        )
    parents = ["-p", state.head] if state.head else []
    args = ["commit-tree", "--no-gpg-sign", *parents, "-m", message, tree]
    new = _one_oid(await _git(runner, prefix, args), "commit-tree")
    ref = f"refs/heads/{branch}"
    await _git(runner, prefix, ["update-ref", "--no-deref", ref, new, state.head or ZERO_OID])
    return new


async def _restore(
    runner: GitRunner, prefix: list[str], plan: CommitPlan, error: GitWriteRefused
) -> None:
    """把這些路徑的 index 項目還原成第 1 步讀到的（原本沒有的拿掉）；失敗時補進 ``error``."""
    originals = [
        (c.path, c.original.mode if c.original else 0, c.original.oid if c.original else None)
        for c in plan.changes
    ]
    try:
        restored = (await runner([*prefix, *_index_args(originals)])).code == 0
    except Exception:  # 還原自己出錯（執行器不在、正在重置）：不蓋掉原本的原因
        restored = False
    if not restored:
        error.index_not_restored()


def _check_new_branch(branch: str) -> None:
    valid = is_branch_name(branch) and all(is_safe_part(part) for part in branch.split("/"))
    if not valid or not is_writable_branch(branch):
        raise _refuse(
            VALIDATION_ERROR,
            "bad_branch_name",
            "Not a usable new branch name (ASCII, git's ref rules, no main/master part, not HEAD, "
            "*_HEAD or like a commit id, not starting with refs/, heads/, remotes/ or tags/).",
        )


def _branch_exists(state: RepoState, branch: str) -> bool:
    try:
        return read_branch(resource_manager, state.root, state.common, branch) is not None
    except GitReadError as exc:
        if exc.reason == GIT_SYMBOLIC:
            return True
        raise _read_refusal(exc) from exc


async def new_branch(
    root: str,
    runner: GitRunner,
    identity: AgentIdentity,
    *,
    branch: str,
    stopped: Callable[[], bool] | None = None,
) -> None:
    """從目前的 commit 建新分支並讓 HEAD 指過去（不動工作區與暫存區）.

    ``stopped`` 只在動手之前看：建好 ref 之後一定切過去，不留下沒切過去的空分支。
    """
    _check_new_branch(branch)
    state = await asyncio.to_thread(read_repo, root, with_index=False)
    if await asyncio.to_thread(_branch_exists, state, branch):
        raise _refuse(VALIDATION_ERROR, "branch_exists", f"Branch '{branch}' already exists.")
    await asyncio.to_thread(_check_not_shadowed, state, branch, "heads/")
    prefix = hardened_git_argv("/".join(state.git_dir), identity.agent_id)
    ref = f"refs/heads/{branch}"
    first = _unless_stopped(runner, stopped)
    if state.head:
        await _git(first, prefix, ["update-ref", "--no-deref", ref, state.head, ZERO_OID])
    await _git(runner if state.head else first, prefix, ["symbolic-ref", "HEAD", ref])
