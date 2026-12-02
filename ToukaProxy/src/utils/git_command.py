"""git 指令的名單（ADR-0341，SSOT）：底線 F8 與之後的 git 工具都從這裡取.

``GIT_BUILTIN_COMMANDS`` 取自 git 2.47 原始碼的 ``command-list.txt``（Touka 映像
``python:3.12-slim-trixie`` 用 apt 裝的 git 是 2.47）；git 升版時對照新版的清單更新。名單
少一個名字，那個子指令就多擋（F8 只會更嚴）。

選項一律比完整字串、區分大小寫：git 接受的短旗標合寫（``-fq``）與長旗標縮寫（``--forc``）
不是完整字串，所以都不在准許清單裡。
"""

from __future__ import annotations

from typing import Final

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

# 受保護的分支名（比對前先 casefold）：git_write 不 commit 到這裡（PR 4a）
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
