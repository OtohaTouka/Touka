"""git 指令的名單（ADR-0341，SSOT）：底線 F8 與之後的 git 工具都從這裡取.

``GIT_BUILTIN_COMMANDS`` 取自 git 2.47 原始碼的 ``command-list.txt``（Touka 映像
``python:3.12-slim-trixie`` 用 apt 裝的 git 是 2.47）；git 升版時對照新版的清單更新。名單
少一個名字，那個子指令就多擋（F8 只會更嚴）。

選項一律比完整字串、區分大小寫：git 接受的短旗標合寫（``-fq``）與長旗標縮寫（``--forc``）
不是完整字串，所以都不在准許清單裡。
"""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING, Final

from src.utils.repo_paths import folded_name

if TYPE_CHECKING:
    from collections.abc import Sequence

GIT_LIST_SOURCE_VERSION: Final = "2.47"

# git 2.47 command-list.txt 的指令（不含 gitk、gitweb 這類不是 ``git <子指令>`` 的）
GIT_BUILTIN_COMMANDS: Final[frozenset[str]] = frozenset(
    {
        "add", "am", "annotate", "apply", "archimport", "archive", "bisect", "blame",
        "branch", "bugreport", "bundle", "cat-file", "check-attr", "check-ignore",
        "check-mailmap", "check-ref-format", "checkout", "checkout-index", "cherry",
        "cherry-pick", "citool", "clean", "clone", "column", "commit", "commit-graph",
        "commit-tree", "config", "count-objects", "credential", "credential-cache",
        "credential-store", "cvsexportcommit", "cvsimport", "cvsserver", "daemon",
        "describe", "diagnose", "diff", "diff-files", "diff-index", "diff-tree",
        "difftool", "fast-export", "fast-import", "fetch", "fetch-pack", "filter-branch",
        "fmt-merge-msg", "for-each-ref", "for-each-repo", "format-patch", "fsck", "gc",
        "get-tar-commit-id", "grep", "gui", "hash-object", "help", "hook", "http-backend",
        "http-fetch", "http-push", "imap-send", "index-pack", "init", "instaweb",
        "interpret-trailers", "log", "ls-files", "ls-remote", "ls-tree", "mailinfo",
        "mailsplit", "maintenance", "merge", "merge-base", "merge-file", "merge-index",
        "merge-one-file", "merge-tree", "mergetool", "mktag", "mktree",
        "multi-pack-index", "mv", "name-rev", "notes", "p4", "pack-objects",
        "pack-redundant", "pack-refs", "patch-id", "prune", "prune-packed", "pull",
        "push", "quiltimport", "range-diff", "read-tree", "rebase", "receive-pack",
        "reflog", "refs", "remote", "repack", "replace", "replay", "request-pull",
        "rerere", "reset", "restore", "rev-list", "rev-parse", "revert", "rm",
        "send-email", "send-pack", "sh-i18n", "sh-setup", "shell", "shortlog", "show",
        "show-branch", "show-index", "show-ref", "sparse-checkout", "stage", "stash",
        "status", "stripspace", "submodule", "svn", "switch", "symbolic-ref", "tag",
        "unpack-file", "unpack-objects", "update-index", "update-ref",
        "update-server-info", "upload-archive", "upload-pack", "var", "verify-commit",
        "verify-pack", "verify-tag", "version", "whatchanged", "worktree", "write-tree",
    }
)  # fmt: skip

# 不分甲乙：推送與對外送出的子指令（任何位置都算 F8；subtree 是 contrib，不在內建名單）
GIT_REMOTE_COMMANDS: Final[frozenset[str]] = frozenset(
    {"push", "send-pack", "http-push", "send-email", "imap-send", "svn", "p4", "subtree"}
)
# 代管平台的命令列工具：在指令位置一律算 F8
GIT_HOSTING_CLIS: Final[frozenset[str]] = frozenset({"gh", "glab", "hub", "tea"})
# git 一類的指令名：指令裡完全沒有這些詞（或 git- 開頭的詞）就不可能是 F8
GIT_COMMAND_WORDS: Final[frozenset[str]] = frozenset({"git", *GIT_HOSTING_CLIS})
# 指令拆不了時只看這幾個（hub、tea 也是常見英文字）
GIT_COMMON_WORDS: Final[frozenset[str]] = frozenset({"git", "gh", "glab"})
# 代管平台的工具在任何位置、後面第一個不是選項的詞是下面這些（會寫入或執行）時就算 F8
GIT_HOSTING_REMOTE_ACTIONS: Final[frozenset[str]] = frozenset(
    {
        "pr", "mr", "repo", "release", "api", "gist", "issue", "workflow", "secret", "variable",
        "label", "run", "auth", "ruleset", "project", "cache", "pull-request", "create", "fork",
        "sync", "push", "ci-status", "pulls", "issues", "releases", "repos", "labels", "login",
    }
)  # fmt: skip
# gh、glab 帶值的全域選項（跳過它的值再找動作）
GIT_HOSTING_VALUE_OPTIONS: Final[frozenset[str]] = frozenset({"-R", "--repo", "--hostname"})

# 第 1 題甲：看與整理暫存區的子指令，照原本的模式規則（參數不限）
GIT_LOCAL_COMMANDS: Final[frozenset[str]] = frozenset(
    {
        "status", "diff", "log", "show", "ls-files", "ls-tree", "cat-file", "rev-parse",
        "rev-list", "describe", "grep", "blame", "shortlog", "check-ignore", "check-attr",
        "show-ref", "for-each-ref", "help", "version", "add", "rm", "mv", "restore", "init",
        "merge-base",
    }
)  # fmt: skip
# 「看」的子指令也會照這些選項跑外部程式：算 F8（長選項的縮寫、短選項合寫也算）
GIT_PROGRAM_OPTIONS: Final[dict[str, frozenset[str]]] = {
    "grep": frozenset({"-O", "--open-files-in-pager", "--textconv"}),
    "cat-file": frozenset({"--textconv", "--filters"}),
    **dict.fromkeys(
        ("diff", "log", "show", "reflog", "blame"), frozenset({"--ext-diff", "--textconv"})
    ),
}
# 和會跑程式的選項同字首的一般選項：完全相同時照 git 的規則不算縮寫
GIT_PLAIN_OPTIONS: Final[frozenset[str]] = frozenset({"--text"})
# 這幾個子指令只准「看」的動作（第一個不是選項的參數；"" 是不帶動作）；config 另外准讀取選項
GIT_READ_ACTIONS: Final[dict[str, frozenset[str]]] = {
    "remote": frozenset({"", "show", "get-url"}),
    "reflog": frozenset({"", "show"}),
    "worktree": frozenset({"list"}),
    "config": frozenset({"get", "list"}),
}
GIT_CONFIG_READ_OPTIONS: Final[frozenset[str]] = frozenset(
    {"--get", "--get-all", "--get-regexp", "--list", "-l"}
)
# 第 1 題甲：這幾個子指令只准這些選項（``=`` 前面比完整字串）；其他 ``-`` 開頭的參數一律算 F8
GIT_ALLOWED_OPTIONS: Final[dict[str, frozenset[str]]] = {
    name: frozenset(options.split())
    for name, options in {
        "switch": "-c --create -d --detach -t --track --no-track -q --quiet --progress"
        " --no-progress --guess --no-guess -",
        "checkout": "-b --detach -t --track --no-track -q --quiet --progress --no-progress"
        " --guess --no-guess - --",
        "branch": "--list -l -v -vv --verbose -a --all -r --remotes --show-current --contains"
        " --no-contains --merged --no-merged --points-at --color --no-color --column --no-column"
        " --sort --format",
        "tag": "--list -l -n --contains --no-contains --merged --no-merged --points-at --column"
        " --no-column --sort --format",
    }.items()
}
# stash 只准不帶參數，或第一個參數是這些（後面的參數不限，都是看）
GIT_STASH_READ_ACTIONS: Final[frozenset[str]] = frozenset({"list", "show"})

# git 的全域選項（git 2.47 ``git.c`` 的 handle_options）；認不得的在指令位置算 F8
GIT_GLOBAL_VALUE_OPTIONS: Final[frozenset[str]] = frozenset(
    {
        "-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env",
        "--attr-source", "--shallow-file",
    }
)  # fmt: skip
GIT_GLOBAL_EQUALS_OPTIONS: Final[frozenset[str]] = frozenset({"--exec-path", "--list-cmds"})
# 呼叫時就改 git 設定或換執行程式的全域選項：帶值就算 F8（等同改 git 設定，多擋可以接受）
GIT_GLOBAL_OVERRIDE_OPTIONS: Final[frozenset[str]] = frozenset(
    {"-c", "--config-env", "--exec-path"}
)
# 改 git 設定與執行程式的環境變數（GIT_DIR、GIT_CONFIG_*、GIT_EXTERNAL_DIFF…）的開頭
GIT_ENV_PREFIX: Final = "GIT_"
GIT_GLOBAL_FLAGS: Final[frozenset[str]] = frozenset(
    {
        "-p", "--paginate", "-P", "--no-pager", "--no-replace-objects", "--no-lazy-fetch",
        "--no-optional-locks", "--no-advice", "--bare", "--literal-pathspecs",
        "--glob-pathspecs", "--noglob-pathspecs", "--icase-pathspecs", "--exec-path",
        "--html-path", "--man-path", "--info-path", "--version", "-v", "--help", "-h",
    }
)  # fmt: skip

# 包裝指令：後面前幾個不是選項的詞可能是另一條指令（find 看 -exec 這類；exec、time 由前綴規則處理）
F8_WRAPPER_COMMANDS: Final[frozenset[str]] = frozenset(
    {"uvx", "npx", "watch", "script", "flock", "parallel", "coproc", "strace", "ltrace"}
)
# 兩、三個詞的包裝指令
F8_WRAPPER_PREFIXES: Final[frozenset[tuple[str, ...]]] = frozenset(
    {
        ("uv", "run"), ("uv", "tool", "run"), ("poetry", "run"), ("pipx", "run"),
        ("npm", "exec"), ("pnpm", "exec"), ("yarn", "exec"),
    }
)  # fmt: skip
# 從標準輸入或 ``:::`` 補參數：帶出 git 一類的指令就算（看不到子指令）
F8_ARGUMENT_FEEDERS: Final[frozenset[str]] = frozenset({"xargs", "parallel"})

# 受保護的分支名：git_write 不 commit 到這裡（PR 4a）；比對看 ``is_protected_branch``
PROTECTED_BRANCHES: Final[frozenset[str]] = frozenset({"main", "master"})

# 私鑰一類的檔名（比對前先 repo_paths.folded_name）：
# 讀 git 不顯示內容（PR 1b）、git_write 不 commit（PR 4a）
PRIVATE_KEY_NAMES: Final[frozenset[str]] = frozenset(
    {"id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "id_ecdsa_sk", "id_ed25519_sk"}
)
PRIVATE_KEY_SUFFIXES: Final = (".pem", ".key", ".ppk", ".p12", ".pfx", ".jks", ".keystore")
# 帳密一類的檔名（同上，兩邊共用）
CREDENTIAL_FILE_NAMES: Final[frozenset[str]] = frozenset(
    {".git-credentials", ".netrc", ".npmrc", ".pypirc", ".pgpass", ".htpasswd", "secring.gpg"}
)
CREDENTIAL_FILE_SUFFIXES: Final = (".kdbx", ".p8", ".pkcs12")

# --- git_write（PR 4a）：在執行器裡跑的 git 的固定前綴與檢查 --------------------------------------
GIT_PROGRAM: Final = "git"  # 由執行器照 ``GIT_SEARCH_PATH`` 找
# 執行器的 PATH：固定的系統資料夾（映像的 git 是 apt 裝的），不從 proxy 自己的 PATH 過濾
GIT_SEARCH_PATH: Final = "/usr/bin:/bin"
EMPTY_TREE_ID: Final = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
ZERO_OID: Final = "0" * 40
NULL_DEVICE: Final = "/dev/null"  # 執行器一律是 Linux
GIT_STEP_SECONDS: Final = 60  # 每次執行器呼叫的上限
MAX_COMMIT_MESSAGE_CHARS: Final = 4000
MAX_COMMIT_PATHS: Final = 200
MAX_COMMIT_BYTES: Final = 32 * 1024 * 1024  # 要 commit 的檔案合計（超過請它分批）
# 關掉會讓 git 順便執行程式或改格式的設定（repo 的設定較不具體，``-c`` 蓋得過）
GIT_HARDENING_SETTINGS: Final[tuple[str, ...]] = (
    f"core.hooksPath={NULL_DEVICE}",
    "core.fsmonitor=false",
    f"core.attributesFile={NULL_DEVICE}",
    "core.pager=cat",
    "commit.gpgSign=false",
    "tag.gpgSign=false",
    "gc.auto=0",
    "maintenance.auto=false",
    "submodule.recurse=false",
    "protocol.allow=never",
    "core.splitIndex=false",
    "index.skipHash=false",
    "index.sparse=false",
    "i18n.commitEncoding=UTF-8",
)
# 不能 commit 的檔名（``.env`` 類與 Touka 密碼檔名由 ``hard_floor.is_secret_path`` 判斷）
BLOCKED_COMMIT_NAMES: Final[frozenset[str]] = PRIVATE_KEY_NAMES | CREDENTIAL_FILE_NAMES
HANDOVER_FILE: Final = ".touka_handover.md"  # 只擋專案根的（ADR-0341 決定 6）
# 分支名的第一段不能是這些（先 ``upper()``）：``remotes/x`` 這類簡寫會解析到別的 ref
RESERVED_BRANCH_PREFIXES: Final[frozenset[str]] = frozenset({"REFS", "HEADS", "REMOTES", "TAGS"})
# 整個分支名不能像縮寫的 commit 編號或 HEAD、ORIG_HEAD 這類（git 先解析成它們）
_REF_LOOKALIKE = re.compile(r"(?:.*-g)?[0-9a-f]{4,40}|(?:[A-Z_]*_)?HEAD", re.IGNORECASE)
_IDENT_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")
# 雙向控制字元：審批卡上的檔名或訊息會被它偽裝（git_write 的路徑與訊息不收）
_BIDI_CONTROLS = re.compile("[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def has_bidi_control(text: str) -> bool:
    """有沒有 U+061C、U+200E/F、U+202A～202E、U+2066～2069."""
    return _BIDI_CONTROLS.search(text) is not None


def is_protected_branch(name: str) -> bool:
    """``main``、``master``：先 ``upper()``（NTFS 把 ``maın`` 的 ı 也當 I），再比."""
    return name.upper() in {branch.upper() for branch in PROTECTED_BRANCHES}


def is_writable_branch(name: str) -> bool:
    """git_write 能 commit 或新建的分支名（git 規則、同名的遠端分支與 tag 另查）.

    只收 ASCII；不像 commit 編號（含 describe 的 ``-g<編號>``）、HEAD 或 ``*_HEAD``；第一段不是
    refs／heads／remotes／tags；沒有一段是受保護的分支。
    """
    parts = name.upper().split("/")
    reserved = _REF_LOOKALIKE.fullmatch(name) or parts[0] in RESERVED_BRANCH_PREFIXES
    return name.isascii() and not reserved and not any(map(is_protected_branch, parts))


def blocked_commit_name(parts: Sequence[str]) -> bool:
    """私鑰、帳密檔名與專案根的交班檔（比對照 Windows、macOS 的寫法：``folded_name``）."""
    name = folded_name(parts[-1])
    root_handover = len(parts) == 1 and name == HANDOVER_FILE
    suffixes = PRIVATE_KEY_SUFFIXES + CREDENTIAL_FILE_SUFFIXES
    return root_handover or name in BLOCKED_COMMIT_NAMES or name.endswith(suffixes)


def is_commit_message(text: str) -> bool:
    """1～4,000 字、不是全空白；不收換行與 tab 以外的 Cc、Cf（含雙向控制）與 surrogate."""
    if not 1 <= len(text) <= MAX_COMMIT_MESSAGE_CHARS or not text.strip():
        return False
    if has_bidi_control(text):
        return False
    return not any(unicodedata.category(c) in ("Cc", "Cs", "Cf") and c not in "\n\t" for c in text)


def committer_ident(agent_id: str) -> tuple[str, str]:
    """作者與 committer：靈魂 ID（只留英數與 ``._-``），email 是 ``<ID>@touka.invalid``."""
    name = _IDENT_UNSAFE.sub("_", agent_id)[:64] or "soul"
    return name, f"{name}@touka.invalid"


def hardened_git_argv(git_dir: str, agent_id: str) -> list[str]:
    """每次執行器呼叫的固定前綴；cwd 是專案根，``git_dir`` 是相對專案根的 gitdir."""
    name, email = committer_ident(agent_id)
    argv = [
        GIT_PROGRAM, "--no-pager", "--no-lazy-fetch", "--no-replace-objects",
        "--literal-pathspecs", f"--attr-source={EMPTY_TREE_ID}", f"--git-dir={git_dir}",
        "--work-tree=.",
    ]  # fmt: skip
    # author.*、committer.* 比 user.* 優先：四個都蓋掉，repo 或 HOME 的設定換不了名字
    for setting in (
        *GIT_HARDENING_SETTINGS,
        *(f"{who}.name={name}" for who in ("user", "author", "committer")),
        *(f"{who}.email={email}" for who in ("user", "author", "committer")),
    ):
        argv += ["-c", setting]
    return argv
