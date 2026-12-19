"""硬地板（ADR-0246 底線）：設定檔關不掉的程式常數判斷，純函式（禁令 18）。

``AuthPoliciesConfig.evaluate`` 最前面呼叫 ``classify_hard_floor``：

- F1 資料、F2 金鑰、F3 權限設定、F4 原始碼、F7 系統破壞：三種模式都只有人能核准
  （``HUMAN_ONLY_CATEGORIES``）；黑名單的 DENY 照舊優先。
- F5 能力擴張與身分、F6 對外發言：Auto 下只有人能核准（``AUTO_HUMAN_ONLY_CATEGORIES``，
  ADR-0246 決定 6）；Manual 照常 CONFIRM，YOLO 放行。
- F8 推送、開 PR 與改 git 紀錄、分支或設定的終端指令（ADR-0341）：三種模式都只有人能核准。
  F1–F7 都沒命中才看；名單在 ``utils/git_command.py``。

工具（F5、F6）依原生工具名＋動詞判斷，是確定性的。shell 文字只能盡力而為：路徑／檔名
token 加危險動詞（受保護根目錄動態解析）；變數、萬用字元、編碼、``cd`` 後的相對路徑、
先寫腳本再執行都能繞過，真正的地板是隔離執行環境（第 5 段）。
"""

from __future__ import annotations

import fnmatch
import functools
import posixpath
import re
from itertools import pairwise, takewhile
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Final, Literal, NamedTuple

from src.config import (
    get_config_dir,
    resolve_env_file_path,
)
from src.services.isolation.profiles import configured_projects_root
from src.services.resource_manager import resource_manager
from src.utils.git_command import (
    F8_ARGUMENT_FEEDERS,
    F8_WRAPPER_COMMANDS,
    F8_WRAPPER_PREFIXES,
    GIT_ALLOWED_OPTIONS,
    GIT_BUILTIN_COMMANDS,
    GIT_COMMAND_WORDS,
    GIT_COMMON_WORDS,
    GIT_CONFIG_READ_OPTIONS,
    GIT_ENV_PREFIX,
    GIT_GLOBAL_EQUALS_OPTIONS,
    GIT_GLOBAL_FLAGS,
    GIT_GLOBAL_OVERRIDE_OPTIONS,
    GIT_GLOBAL_VALUE_OPTIONS,
    GIT_HOSTING_CLIS,
    GIT_HOSTING_REMOTE_ACTIONS,
    GIT_HOSTING_VALUE_OPTIONS,
    GIT_LOCAL_COMMANDS,
    GIT_PLAIN_OPTIONS,
    GIT_PROGRAM_OPTIONS,
    GIT_READ_ACTIONS,
    GIT_REMOTE_COMMANDS,
    GIT_STASH_READ_ACTIONS,
)
from src.utils.repo_paths import folded_name

if TYPE_CHECKING:
    from collections.abc import Sequence

FloorCategory = Literal["F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8"]

HUMAN_ONLY_CATEGORIES: Final[frozenset[str]] = frozenset({"F1", "F2", "F3", "F4", "F7", "F8"})
AUTO_HUMAN_ONLY_CATEGORIES: Final[frozenset[str]] = frozenset({"F5", "F6"})
FLOOR_LABELS: Final[dict[str, str]] = {
    "F1": "Touka data",
    "F2": "secrets",
    "F3": "permission settings",
    "F4": "Touka source code",
    "F5": "capabilities or identity",
    "F6": "external messages",
    "F7": "system damage",
    "F8": "git push or history changes",
}

# --- 工具（F5、F6）：原生工具名＋動詞 ---
_F5_TOOLS: Final = frozenset(
    {
        "request_skill_install", "create_skill", "create_mcp", "scaffold_mcp",
        "request_mcp_creation", "connect_mcp_server", "evolution_implement_and_verify",
        "write_mcp_implementation", "verify_mcp_locally",  # 演化的兩個舊別名（shim）
        "edit_soul", "update_my_soul",
    }
)  # fmt: skip
_F5_TOOL_ACTIONS: Final = frozenset({("agent_control", "switch_brain")})
_F6_TOOLS: Final = frozenset({"send_message", "sns_control"})

# --- shell 文字 ---
_SEGMENT_RE: Final = re.compile(r"[;&|\n\r`(){}]|\$\(")
_STAGE_RE: Final = re.compile(r"\||`|\$\(")  # 一句裡另一個指令的開頭（管線、子指令）
_OCTAL_RE: Final = re.compile(r"\\([0-7]{3})")  # mountinfo 的 \040 這類跳脫
_REMOVE_CALL_RE: Final = re.compile(  # 直譯器裡的刪除、搬移呼叫
    r"\b(?:shutil\.)?rmtree\s*\(|\bos\.(?:remove|unlink|rmdir|removedirs|rename|replace)\s*\("
    r"|\bshutil\.move\s*\(|\bfs\.(?:rm|rmdir|unlink)\s*\(|\b(?:rm|rmdir|unlink)sync\s*\("
    r"|\bremove_tree\b|\brimraf\b",
    re.I,
)
_SEGMENT_OR_QUOTE_RE: Final = re.compile(r"[;&|\n\r`(){}\"']|\$\(")
_STATEMENT_RE: Final = re.compile(r"\|\||&&|[;&\n\r]")  # 切完剩下的 | 是管線
_PATH_SPLIT_RE: Final = re.compile(r"[\s\"'=,;&|<>(){}`]+")
_REDIRECT_RE: Final = re.compile(r">(?!&)")
_DRIVE_RE: Final = re.compile(r"[a-z]:")
_DEVICE_PREFIX_RE: Final = re.compile(r"^//[?.]/")  # \\?\、\\.\
_NUMERIC_RE: Final = re.compile(r"\+?\d+(?:\.\d+)?[smhd]?|0x[0-9a-f]+|\d+(?:[-,]\d+)+", re.I)
_ENV_FILE_RE: Final = re.compile(r"\.env(?:\.(?!(?:example|sample|template)$)[\w.-]+)?")
_POLICY_FILE_RE: Final = re.compile(
    r"(?:auth_policies|identity_map|autonomy|dispatch_hooks|server_config|group_whitelist"
    r"|permissions|hooks)\.json(?:\.example)?|auth_policies|identity_map"
)
_RECURSIVE_FLAG_RE: Final = re.compile(r"-[a-z]*r[a-z]*|--recursive|/s")
_UNIX_RECURSE_RE: Final = re.compile(r"-[A-Za-z]*[rRa][A-Za-z]*|--recursive|--archive")
_TAR_CREATE_RE: Final = re.compile(r"-?[A-Za-z]*c[A-Za-z]*|--create")
_CMD_FLAG_RE: Final = re.compile(r"-.*|/[a-z?]")  # 旗標（含 cmd 的 /s、/q），不是刪除目標

_PS_WORDS: Final = frozenset({"powershell", "pwsh"})
_PS_SWITCHES: Final = ("-noprofile", "-noninteractive", "-nologo", "-noexit", "-sta", "-mta")
# 前綴指令 → 需要值的選項（其他選項當作不帶值；PowerShell 的選項一律可能帶值）
_PREFIX_VALUE_OPTIONS: Final = {
    name: frozenset(options.split())
    for name, options in {
        "sudo": "-u -g -h -p -C -D -r -t -U -T --user --group --host --prompt --chdir",
        "doas": "-u -C",
        "env": "-u -C -S --unset --chdir --split-string",
        "nice": "-n --adjustment",
        "ionice": "-c -n -p -P -u --class --classdata",
        "stdbuf": "-i -o -e --input --output --error",
        "timeout": "-s -k --signal --kill-after",
        "time": "-f -o --format --output",
        "xargs": "-a -d -E -I -L -n -P -s --arg-file --delimiter --max-args --max-procs",
    }.items()
}
_PREFIX_WORDS: Final = frozenset(
    {*_PREFIX_VALUE_OPTIONS, *_PS_WORDS, "nohup", "exec", "command", "busybox", "setsid"}
    | {"chrt", "taskset", "builtin"}
)
_HEDGES: Final = 2  # 帶值選項後面的字也當指令試，每段最多試幾次（ADR-0341）
_SHELL_WORDS: Final = frozenset({"bash", "sh", "zsh", "cmd", "powershell", "pwsh"})
_INLINE_FLAGS: Final = frozenset({"-c", "/c", "/k", "-command"})  # 後面整段是另一條指令
_POWER_WORDS: Final = frozenset(
    {
        "shutdown", "reboot", "halt", "poweroff", "dd", "diskpart", "stop-computer",
        "restart-computer", "format-volume", "clear-disk", "initialize-disk",
        "pkill", "killall", "taskkill", "stop-process",
    }
)  # fmt: skip
_POWER_ARGS: Final = frozenset({"poweroff", "reboot", "halt", "--shutdown", "kexec"})
_CONTAINER_WORDS: Final = frozenset({"docker", "docker-compose", "podman"})
_CONTAINER_STOP: Final = frozenset({"up", "down", "stop", "restart", "kill", "rm", "prune"})
_DELETE_WORDS: Final = frozenset({"rm", "rmdir", "rd", "del", "erase", "remove-item", "ri"})
_MOVE_WORDS: Final = frozenset({"mv", "move", "move-item", "mi", "ren", "rename", "rename-item"})
_PATH_BACKSLASH_RE: Final = re.compile(r"\\(?=[\w.])")  # D:\proj 的反斜線是路徑；\( \; 是跳脫
_HOME_WORDS: Final = frozenset({"~", "$home", "${home}", "%userprofile%", "$env:userprofile"})
_FIND_NAME_FILTERS: Final = frozenset({"-name", "-iname", "-path", "-ipath", "-regex", "-iregex"})
_FIND_EXEC: Final = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
_GIT_WRITE: Final = frozenset(
    {"checkout", "restore", "apply", "clean", "reset", "rm", "mv", "am", "stash", "switch"}
)
_WRITE_WORDS: Final = _DELETE_WORDS | frozenset(
    {
        "mv", "move", "move-item", "mi", "ren", "rename", "rename-item",
        "cp", "copy", "copy-item", "cpi", "xcopy", "robocopy", "rsync", "scp",
        "tee", "truncate", "shred", "ln", "mklink", "chmod", "chown", "icacls", "attrib",
        "set-content", "sc", "add-content", "ac", "out-file", "clear-content", "new-item",
        "sed", "perl", "python", "python3", "py", "node", "ruby", "php", "deno", "bun",
        "bash", "sh", "zsh", "powershell", "pwsh", "cmd", "sqlite3", "patch", "invoke-webrequest",
        "tar", "unzip", "7z", "zip", "expand-archive", "compress-archive", "curl", "wget", "iwr",
    }
)  # fmt: skip
# 遞迴讀取：一定遞迴的；要帶遞迴旗標的（grep -r、cp -r、gci -Recurse、xcopy /s…）
_ALWAYS_RECURSIVE: Final = frozenset({"find", "rg", "ag", "ack", "compress-archive"})
_UNIX_RECURSIVE: Final = frozenset({"grep", "egrep", "zgrep", "cp", "scp", "rsync", "zip"})
_PS_RECURSIVE: Final = frozenset({"get-childitem", "gci", "copy-item", "cpi"})
_CMD_RECURSIVE: Final = frozenset({"findstr", "xcopy", "robocopy"})
_COPY_WORDS: Final = frozenset({"cp", "scp", "rsync", "copy-item", "cpi", "xcopy", "robocopy"})
# 路徑元件（小寫）：資料、金鑰、政策目錄、原始碼
_DATA_PARTS: Final = frozenset({"data", "soul", "legacy"})
# hooks.json：http hook 的標頭照字面存，可能有權杖（ADR-0292），讀和寫都算金鑰
_SECRET_FILES: Final = frozenset({"users.json", "connections.json", "hooks.json"})
# 心跳存 heartbeat_token 的 config.json：awaken._resolve_config_file 的預設位置
# ToukaHeartbeat/config.json，與 compose 掛進心跳容器的 ToukaHeartbeat/config/
_HB: Final = "toukaheartbeat"
# 小幫手的配對檔存著蓋章用的鑰匙（ADR-0317）：local_bridge_pairing 的位置
_PAIRING: Final = "local_bridge"
_SECRET_TAILS: Final = (
    (_HB, "config.json"),
    (_HB, "config", "config.json"),
    (_PAIRING, "pairing.json"),
)
_SECRET_DIR_TAILS: Final = ((_HB,), (_HB, "config"), (_PAIRING,))
_CONFIG_DIRS: Final = (("app", "config"), ("toukaproxy", "config"))
_SOURCE_DIRS: Final = (("toukaproxy", "src"),)
_SOURCE_PARTS: Final = frozenset(
    {
        "toukamemory",
        "toukadispatch",
        "toukaheartbeat",
        "toukachat",
        "toukaide",
        "toukalocal",
        "host_root",
    }
)
_REPO_ROOT: Final = Path(__file__).resolve().parents[3]
_MOUNTINFO: Final = Path("/proc") / "self" / "mountinfo"  # Linux 核心介面，不是部署路徑
# Docker named volume 在宿主上的資料佈局慣例 …/volumes/<名稱>/_data（只比 mountinfo root 欄位
# 的片段；不是部署路徑，也不寫死 Docker 的資料根目錄）
_DOCKER_VOLUME_LAYOUT: Final = ("volumes", "_data")
# --- F8：git（ADR-0341）---
_CONTINUATION_RE: Final = re.compile(r"\\\r?\n")  # 反斜線接換行＝同一行
_SHELL_OPERATORS: Final = frozenset("();<>|&\n\r`")  # 沒有引號時分句；< > 是重導向
_SHELL_PLAIN_RE: Final = re.compile(r"[^\s\\'\"$();<>|&`]+")  # POSIX：反斜線是跳脫
_WINDOWS_PLAIN_RE: Final = re.compile(r"[^\s'\"$();<>|&`]+")  # cmd、PowerShell：反斜線是路徑
_DOUBLE_QUOTED_RE: Final = re.compile(r'[^"\\]+')
_DOUBLE_QUOTE_ESCAPES: Final = frozenset('"\\$`')  # 雙引號裡反斜線只跳脫這幾個
_REDIRECT_OP_RE: Final = re.compile(r"&?[<>]+[&|-]?")  # 2>&1、> out、<<-EOF、<<<'x'、&>
_HEREDOC_RE: Final = re.compile(  # 引號、跳脫、註解裡的 << 不算（先吃掉）
    r"\\.|'[^']*(?:'|\Z)|\"(?:[^\"\\]|\\.)*(?:\"|\Z)|(?<![^\s;&|()])#[^\n]*"
    r"|(?<!<)<<(?!<)-?[ \t]*(['\"]?)([\w.-]+)\1(?![^\s;&|<>()])"
)
_SHELL_RESERVED: Final = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!", "{"})
_F8_SHELLS: Final = _SHELL_WORDS | frozenset(
    {"dash", "ksh", "mksh", "ash", "fish", "csh", "busybox"}
)
_F8_INLINE_OWNERS: Final = _F8_SHELLS | frozenset({"su", "runuser", "flock", "script", "npx"})
_STDIN_READERS: Final = _F8_SHELLS | frozenset({"source", "."})
_STDIN_PATHS: Final = frozenset({"/dev/stdin", "/proc/self/fd/0", "-"})
_F8_INLINE_FLAGS: Final = _INLINE_FLAGS | frozenset({"--command", "--call"})  # flock、npx
_SHORT_C_RE: Final = re.compile(r"[-+][A-Za-z]*c[A-Za-z]*")  # bash -lc、sh -ec、bash +c
_RAW_WORD_RE: Final = re.compile(r"[\s\"'<>=]+")
_TOKEN_WORD_RE: Final = re.compile(r"[\s;&|()`{}<>\"'=]+|\$\(")  # 詞裡還有的指令文字
_UNQUOTE_RE: Final = re.compile(r"\$(?=['\"])|[\"'\\`^]")  # 引號與跳脫（bash、PowerShell、cmd）
_QUOTED_RE: Final = re.compile(r"\\.|'[^']*(?:'|\Z)|\"(?:[^\"\\]|\\.)*(?:\"|\Z)")
_BRACE_RE: Final = re.compile(r"\{([^\s{}]*)\}")  # 大括號展開：裡面有 , 或 .. 才是
_GLOB_RE: Final = re.compile(r"[\[*?]")
_REL_PATH_RE: Final = re.compile(r"(?![/\\.~]|\w:)\S*[/\\]")  # tests/git，不是 /usr/bin/git
_GIT_WORDS: Final = "|".join(map(re.escape, sorted(GIT_COMMAND_WORDS)))
_GIT_WORD_RE: Final = re.compile(r"(?<![\w.-])(?:(?:" + _GIT_WORDS + r")(?![\w-])|git-)", re.I)
_COMMON_GIT_WORDS: Final = GIT_COMMON_WORDS | {"git-"}
_GIT_NAMES: Final = (  # 萬用字元的指令名拿來比對
    *GIT_COMMAND_WORDS,
    *(f"git-{c}" for c in GIT_BUILTIN_COMMANDS | GIT_REMOTE_COMMANDS),
)
_WINDOWS_GIT_RE: Final = re.compile(r"\\(?:" + _GIT_WORDS + r")(?:\.exe)?(?![\w-])|\\git-", re.I)
_SUBSTITUTION_RE: Final = re.compile(r"\$\(|`")  # 沒加引號的 heredoc 內文會執行這兩種
_GIT_ENV_RE: Final = re.compile(r"(?<![\w-])" + re.escape(GIT_ENV_PREFIX) + r"\w*\s*=", re.I)
_F8_PARSE_MAX: Final = 64 * 1024  # 超過就不拆，看得到 git、gh、glab 就算
_F8_DEPTH: Final = 3  # 內嵌指令與包裝指令最多拆幾層，再深就看有沒有 git 一類的詞
_F8_TRIES: Final = 4  # 包裝指令後面最多試幾個不是選項的詞當指令開頭
_F8_SCAN_MAX: Final = 16  # git、gh 後面最多跳過幾個全域選項，超過算 F8


class _AbsPath(NamedTuple):
    drive: str  # 空字串＝沒寫磁碟代號
    path: PurePosixPath


def classify_hard_floor(
    action: str,
    resource: str,
    *,
    tool_action: str | None = None,
    is_mcp: bool = False,
) -> FloorCategory | None:
    """回傳命中的地板類別；``terminal_execute`` 看指令文字，其他看原生工具名＋動詞。"""
    if action == "terminal_execute":
        return _classify_shell(resource)
    if is_mcp:
        return None
    if resource in _F5_TOOLS or (resource, tool_action) in _F5_TOOL_ACTIONS:
        return "F5"
    if resource in _F6_TOOLS:
        return "F6"
    return None


def floor_tool_action(tool: str, args: dict[str, Any]) -> str | None:
    """F5 工具的動詞：executor 直接從 ``args["action"]`` 取，不依賴設定檔的 action_param。"""
    verb = args.get("action") if any(tool == n for n, _v in _F5_TOOL_ACTIONS) else None
    return verb if isinstance(verb, str) else None


def _classify_shell(command: str) -> FloorCategory | None:
    """F1–F7 看路徑與動詞；都沒命中才看 F8（同時命中時回報原本的類別，效果相同）。"""
    return _classify_paths(command) or ("F8" if _is_git_floor(command) else None)


def _classify_paths(command: str) -> FloorCategory | None:
    segments = [*_SEGMENT_RE.split(command), *_SEGMENT_OR_QUOTE_RE.split(command)]
    finds = _find_commands(command)
    words = [*(w for segment in segments for w in _command_candidates(segment)), *finds]
    if any(_is_system_damage(w[0], w[1:]) for w in words) or _piped_delete_wipes(command):
        return "F7"
    tokens = [t for t in _PATH_SPLIT_RE.split(command) if t]
    paths = [p for p in map(_path_parts, tokens) if p]
    data, source, plain, secret, aliases = _protected_roots()
    reads = any(_reads_secret_dir(w, secret, aliases) for w in words)
    if any(_is_secret(p) for p in paths) or reads:
        return "F2"
    writes = bool(_REDIRECT_RE.search(command) or _REMOVE_CALL_RE.search(command)) or any(
        _is_write(w[0], w[1:]) for w in words
    )
    if not writes:
        return None
    if any(_is_policy(p) for p in paths):
        return "F3"
    if any(_is_source(p) for p in paths):
        return "F4"
    if any(_is_data(p) for p in paths):
        return "F1"
    starts = [t for w in finds if _removes(w) for t in map(_abs_path, _find_starts(w[1:])) if t]
    found = [*_root_targets(command), *((t, True) for t in starts)]
    targets = [(a, r) for t, r in found for a in _alias_paths(t, aliases)]
    return _root_category(targets, data, source, plain)


def _command_candidates(segment: str) -> list[list[str]]:
    tokens = [t.strip("\"'") for t in segment.split()]
    return _candidates([t for t in tokens if t])


def _candidates(tokens: list[str]) -> list[list[str]]:
    """去掉 VAR=x 與 sudo／timeout 等前綴（連同參數），回可能的指令開頭。

    帶值選項後面那個字照「是值」往下找，前 ``_HEDGES`` 個也當指令試（選項表可能不準）。照（位置、
    前綴指令、前一個是不是帶值選項）記住走過的地方：一長串前綴也是線性時間、不遞迴（原本兩種
    解讀都遞迴試，是指數時間；ADR-0341）。
    """
    flags: tuple[list[int], list[int], list[bool]] | None = None
    found: dict[int, None] = {}
    seen: set[tuple[int, str, bool]] = set()
    todo, hedges = [(0, "", False)], _HEDGES
    while todo:
        state = todo.pop()
        i, owner, maybe = state
        if state in seen or i >= len(tokens):
            continue
        seen.add(state)
        token = tokens[i]
        if owner and (token.startswith("-") or "=" in token or _NUMERIC_RE.fullmatch(token)):
            switch = len(token) > 3 and any(w.startswith(token.lower()) for w in _PS_SWITCHES)
            takes_value = token in _PREFIX_VALUE_OPTIONS.get(owner, ())
            todo.append((i + 1, owner, takes_value or (owner in _PS_WORDS and not switch)))
        elif owner:  # 前一個是帶值選項：是值（往下找），也試當指令；不然就是指令開頭
            if maybe:
                todo.append((i + 1, owner, False))
            if not maybe or hedges > 0:
                todo.append((i, "", False))
                hedges -= maybe
        elif "=" in token and not token.startswith("-"):
            todo.append((i + 1, "", False))
        else:
            flags = flags or _flag_positions(tokens)
            name, (inline, command, script) = _command_name(token), flags
            at = min(inline[i + 1], command[i + 1] if name in _PS_WORDS else len(tokens))
            if name in _SHELL_WORDS and at < len(tokens):
                todo.append((at + 1, "", False))
            elif name not in _PREFIX_WORDS or (name in _PS_WORDS and script[i + 1]):
                found[i] = None
            else:
                todo.append((i + 1, name, False))
    return [[_command_name(tokens[i]), *tokens[i + 1 :]] for i in found]


def _flag_positions(tokens: list[str]) -> tuple[list[int], list[int], list[bool]]:
    """每個位置起第一個內嵌旗標、第一個 ``-Command`` 縮寫的位置，與後面有沒有 ``-File``。"""
    n = len(tokens)
    inline, command, script = [n] * (n + 1), [n] * (n + 1), [False] * (n + 1)
    for j in range(n - 1, -1, -1):
        inline[j] = j if tokens[j].lower() in _INLINE_FLAGS else inline[j + 1]
        command[j] = j if _ps_abbrev(tokens[j], "-command") else command[j + 1]
        script[j] = _ps_abbrev(tokens[j], "-file") or script[j + 1]
    return inline, command, script


def _command_name(token: str) -> str:
    return posixpath.basename(token.replace("\\", "/")).lower().removesuffix(".exe")


def _ps_abbrev(token: str, option: str) -> bool:
    return len(token) > 1 and option.startswith(token.lower())


def _is_system_damage(word: str, args: list[str]) -> bool:
    lowered = [a.lower() for a in args]
    if word in _POWER_WORDS or word.startswith("mkfs"):
        return True
    if word == "format":
        return bool(lowered) and _DRIVE_RE.fullmatch(lowered[0].rstrip("\\/")) is not None
    if word in {"systemctl", "wsl"}:
        return any(a in _POWER_ARGS for a in lowered)
    if word in _CONTAINER_WORDS:
        return any(a in _CONTAINER_STOP for a in lowered)
    if word == "kill":
        return any(a in {"1", "-1"} for a in lowered)
    if word == "find":
        deletes = _find_runs(lowered, _DELETE_WORDS)
        return deletes and any(_is_wipe_target(t) for t in _find_starts(lowered))
    if word in _DELETE_WORDS:
        recursive = any(_RECURSIVE_FLAG_RE.fullmatch(a) for a in lowered)
        targets = [a for a in lowered if not _CMD_FLAG_RE.fullmatch(a)]
        return recursive and any(_is_wipe_target(a) for a in targets)
    return False


def _find_runs(lowered: list[str], words: frozenset[str]) -> bool:
    """``find`` 帶 ``-delete``，或 ``-exec``／``-ok`` 接 ``words`` 裡的指令。"""
    return "-delete" in lowered or any(
        flag in _FIND_EXEC and _command_name(command) in words
        for flag, command in pairwise(lowered)
    )


def _find_starts(lowered: list[str]) -> list[str]:
    """``find`` 的起點（預設 ``.``）；有檔名篩選時 ``.``／``*`` 不算整片刪除。"""
    starts = list(takewhile(lambda a: not a.startswith(("-", "(", "!")), lowered)) or ["."]
    if any(a in _FIND_NAME_FILTERS for a in lowered):
        return [s for s in starts if any(p != "*" for p in _path_parts(s))]
    return starts


def _find_commands(text: str, depth: int = 0) -> list[list[str]]:
    r"""整句的 ``find``，含內嵌指令與子指令裡的：括號、``{}``、``\;`` 是它的參數，不在那裡切開。

    其他地方把括號當斷句，起點和後面的 ``-delete`` 就不在同一段。拆不了或太長時只剩那一層。
    """
    if depth > _F8_DEPTH or len(text) > _F8_PARSE_MAX or "find" not in text.lower():
        return []
    text = _PATH_BACKSLASH_RE.sub("/", _CONTINUATION_RE.sub("", text))
    statements = _shell_statements(text) or _shell_statements(_executed_text(text)) or []
    inner = [*_substitutions(text), *(t for s in statements for t in _inline_commands(s))]
    return [
        *(w for s in statements for w in _f8_candidates(s) if w[0] == "find"),
        *(w for t in dict.fromkeys(inner) for w in _find_commands(t, depth + 1)),
    ]


def _piped_delete_wipes(command: str) -> bool:
    """``A | xargs rm -rf``、``A | Remove-Item``：刪除指令沿用左邊的目標。"""
    pairs = (
        (source, words)
        for statement in _STATEMENT_RE.split(command)
        for left, right in pairwise(statement.split("|"))
        for words in _command_candidates(right)
        if words[0] in _DELETE_WORDS
        for source in _command_candidates(left)
    )
    for source, words in pairs:
        flags = [a.lower() for a in [*source[1:], *words[1:]]]
        targets = [a for a in flags[: len(source) - 1] if not _CMD_FLAG_RE.fullmatch(a)]
        recursive = source[0] == "find" or any(_RECURSIVE_FLAG_RE.fullmatch(a) for a in flags)
        if recursive and any(_is_wipe_target(t) for t in targets):
            return True
    return False


def _is_wipe_target(arg: str) -> bool:
    """根目錄、第一層系統目錄、家目錄、``.``／``*``，或往上跳出工作目錄的路徑。"""
    parts = [p for p in _path_parts(arg) if p != "*"]
    if parts[:1] == ["/"]:
        return len(parts) <= 2
    return not parts or parts[0] == ".." or (len(parts) == 1 and parts[0] in _HOME_WORDS)


def _is_write(word: str, args: list[str]) -> bool:
    if word == "git":
        return any(a.lower() in _GIT_WRITE for a in args)
    if word == "find":
        return _find_runs([a.lower() for a in args], _WRITE_WORDS)
    return word in _WRITE_WORDS


def _is_recursive_read(word: str, args: list[str]) -> bool:
    if word == "tar":  # 建立封存：模式寫在第一個參數或 - 開頭的旗標
        return any(
            _TAR_CREATE_RE.fullmatch(a) for i, a in enumerate(args) if i == 0 or a[:1] == "-"
        )
    if word in _PS_RECURSIVE:
        return any(_ps_abbrev(a, "-recurse") for a in args)
    if word in _CMD_RECURSIVE:
        return any(a.lower() in {"/s", "/e", "/mir"} for a in args)
    flagged = word in _UNIX_RECURSIVE and any(_UNIX_RECURSE_RE.fullmatch(a) for a in args)
    return flagged or word in _ALWAYS_RECURSIVE


def _reads_secret_dir(words: list[str], secret: tuple, aliases: tuple) -> bool:
    """遞迴讀取放金鑰的目錄或它的上層，或往上跳出工作目錄（終端在 Touka 資料夾底下）。"""
    if not _is_recursive_read(words[0], words[1:]):
        return False
    targets = [a for a in words[1:] if not _CMD_FLAG_RE.fullmatch(a.lower())]
    for arg in targets[:-1] if words[0] in _COPY_WORDS else targets:  # 複製的目的地不算讀
        parts, target = _path_parts(arg), _abs_path(arg)
        if parts[:1] == ("..",) or _ends_with(parts, _SECRET_DIR_TAILS):
            return True
        if target and any(
            _related(a, root, above=True) for a in _alias_paths(target, aliases) for root in secret
        ):
            return True
    return False


def _normalize(token: str) -> str:
    """小寫、斜線統一、去裝置前綴；每段去 NTFS 資料串流與結尾的點和空白（Win32 會忽略）。"""
    text = _DEVICE_PREFIX_RE.sub("", token.replace("\\", "/").lower())
    drive = text[:2] if _DRIVE_RE.match(text) else ""
    cleaned = [
        p if p in {".", ".."} or p.startswith("$") else p.split(":")[0].rstrip(". ")
        for p in text[len(drive) :].split("/")
    ]
    return drive + "/".join(cleaned)


def _abs_path(token: str) -> _AbsPath | None:
    text = _normalize(token)
    drive = text[:2] if _DRIVE_RE.match(text) else ""
    rest = text[len(drive) :]
    if not (drive or rest.startswith("/")):
        return None
    path = posixpath.normpath("/" + rest.lstrip("/"))
    while path != "/" and posixpath.basename(path) in {"*", "**", "*.*"}:  # 裡面全部＝清空它本身
        path = posixpath.dirname(path)
    return _AbsPath(drive, PurePosixPath(path))


def _path_parts(token: str) -> tuple[str, ...]:
    absolute = _abs_path(token)
    if absolute is not None:
        return ("/", *absolute.path.parts[1:])
    return PurePosixPath(posixpath.normpath(_normalize(token))).parts


def _related(token: _AbsPath, root: _AbsPath, *, above: bool = False) -> bool:
    """路徑在根目錄底下（``above``：是根目錄本身或上層）；路徑寫了磁碟代號就要相同。"""
    if token.drive and token.drive != root.drive:
        return False
    inner, outer = (root.path, token.path) if above else (token.path, root.path)
    return inner.is_relative_to(outer)


def _as_roots(paths: list[Any]) -> tuple[_AbsPath, ...]:
    found = (_abs_path(str(p)) or _abs_path(str(Path(p).absolute())) for p in paths if str(p))
    return tuple(root for root in found if root is not None)


@functools.cache
def _read_mountinfo() -> str:
    """Linux 掛載表（經 ResourceManager 讀一次並快取）；讀不到回空字串＝證明不了。"""
    try:
        return resource_manager.read_file_text(_MOUNTINFO)
    except (OSError, UnicodeDecodeError):
        return ""


def mounts_separate(
    mountinfo: str, workspace: str, anchors: tuple[str, ...], project_space: str | None = None
) -> bool:
    """純函式：mountinfo 能不能證明工作區的宿主來源和每個 anchor 都不重疊。

    工作區掛載項和它底下的子掛載都要和每個 anchor 證明分開（見 ``_apart``）。解析失敗、
    工作區不是一個獨立掛載項、anchor 找不到掛載項，都算證明不了（False）。

    ``project_space`` 是專用空間（ADR-0332）的掛載點：正好掛在那裡、又是實體區塊裝置上的 Docker
    volume 的子掛載，和 anchor 在不同裝置時算分開（主機共享不可能包含 VM 磁碟裡的 volume）；
    同裝置仍比路徑。其他子掛載照舊。
    """
    mounts: list[tuple[str, PurePosixPath, _AbsPath | None]] = []
    for line in mountinfo.splitlines():
        fields = [_OCTAL_RE.sub(lambda m: chr(int(m.group(1), 8)), f) for f in line.split()]
        if len(fields) < 7 or "-" not in fields[6:]:
            return False
        mounts.append((fields[2], PurePosixPath(fields[3].casefold()), _abs_path(fields[4])))
    ws, point = _mount_source(mounts, workspace, exact=True), _abs_path(workspace)
    if ws is None or point is None:
        return False
    space = _abs_path(project_space) if project_space else None
    subs = [((d, r), p == space) for d, r, p in mounts if p and p != point and _related(p, point)]
    parts = [(ws, False), *((source, at and _docker_volume(source)) for source, at in subs)]
    found = [_mount_source(mounts, a) for a in anchors]
    return all(a is not None and all(_part_apart(w, a, v) for w, v in parts) for a in found)


def _part_apart(
    part: tuple[str, PurePosixPath], anchor: tuple[str, PurePosixPath], space_volume: bool
) -> bool:
    """工作區的一個掛載和 anchor 分開；專用空間的 volume 在不同裝置時直接算分開（ADR-0332）."""
    return (space_volume and part[0] != anchor[0]) or _apart(part, anchor)


def _apart(one: tuple[str, PurePosixPath], other: tuple[str, PurePosixPath]) -> bool:
    """兩個掛載來源能不能證明分開。

    同裝置：互不為本身或上下層（root 已 casefold）。不同裝置：兩邊都要是實體區塊裝置
    （major≠0）才算分開，9p／virtiofs／FUSE／overlay（major 0）證明不了；唯一例外是錨點
    （``other``）為實體區塊裝置上的 Docker named volume——主機共享不可能包含 VM 磁碟裡的
    volume（ghcr compose 跑在 Docker Desktop 時的設定目錄）。
    """
    if one[0] != other[0]:
        return "0" not in {one[0].split(":")[0], other[0].split(":")[0]} or _docker_volume(other)
    return not (one[1].is_relative_to(other[1]) or other[1].is_relative_to(one[1]))


def _docker_volume(source: tuple[str, PurePosixPath]) -> bool:
    """實體區塊裝置（major≠0）上、宿主來源符合 Docker volume 佈局 …/volumes/<名稱>/_data。"""
    parts, (volumes, data) = source[1].parts, _DOCKER_VOLUME_LAYOUT
    return source[0].split(":")[0] != "0" and any(
        parts[i] == volumes and parts[i + 2] == data for i in range(len(parts) - 2)
    )


def _mount_source(
    mounts: list, path: str, *, exact: bool = False
) -> tuple[str, PurePosixPath] | None:
    """路徑所在的掛載項（最深的掛載點，同深度取後掛的）換算成（裝置, 宿主來源路徑）。"""
    target, best = _abs_path(path), None
    for device, root, point in mounts:
        deeper = best is None or (point and len(point.path.parts) >= len(best[2].path.parts))
        if target and point and _related(target, point) and deeper:
            best = (device, root, point)
    if target is None or best is None or (exact and best[2] != target):
        return None
    return best[0], best[1] / target.path.relative_to(best[2].path)


def _protected_roots() -> tuple[tuple, ...]:
    """甲的受保護根目錄與乙的使用者工作區（SSOT 動態解析，禁令 41）。

    依序：資料（F1）、其他（F4）、乙的工作區、放金鑰的目錄（F2：遞迴讀取它或它的上層）、
    別名（不在 Docker 時工作區的 symlink／junction → 真實位置）。工作區和受保護根目錄重疊
    時交給甲；Docker 掛載點要 mountinfo 證明不重疊才算乙，證明不了就當作是受保護根目錄的
    上層（不豁免、遞迴讀取算 F2）。不在 Docker 時兩邊都 resolve 再比，解析失敗就整片保護。
    """
    data, env_dir, config_dir = (
        resource_manager.get_base_path(),
        resolve_env_file_path().parent,
        get_config_dir(),
    )
    groups = ([data], [_REPO_ROOT, env_dir, config_dir], [env_dir, config_dir])
    roots = [_as_roots(group) for group in groups]  # 資料、其他、金鑰目錄
    mount, container = (
        resource_manager.get_workspace_mount(),
        resource_manager.get_container_mount(),
    )
    space, aliases = _as_roots([mount] if mount is not None else []), ()
    if container is not None:
        anchors = tuple(map(str, (data, env_dir, config_dir)))
        if not mounts_separate(_read_mountinfo(), str(container), anchors, _project_space()):
            space, roots[2] = (), (*roots[2], *_as_roots([container]))
    elif mount is not None:
        try:
            roots = [(*r, *_resolved(g)) for r, g in zip(roots, groups, strict=True)]
            aliases = tuple((w, real) for w in space for real in _resolved([mount]) if real != w)
        except OSError:  # 解析不了：當作重疊，整片保護
            roots[1], space = (*roots[1], *space), ()
        reals = (*space, *(real for _w, real in aliases))
        if any(
            _related(w, r) or _related(w, r, above=True) for w in reals for r in roots[0] + roots[1]
        ):
            space = ()  # 和受保護根目錄重疊（本身、底下或上層）：交給甲
    return roots[0], roots[1], space, roots[2], aliases


def _project_space() -> str | None:
    """專用空間的掛載點（部署設定 ``TOUKA_PROJECTS_DIR``，ADR-0332）；沒有就是 None."""
    root = configured_projects_root()
    return str(root) if root is not None else None


def _resolved(paths: list[Any]) -> tuple[_AbsPath, ...]:
    """跟著 symlink／junction 解析成真實位置（只讀 metadata，不開檔）。"""
    return _as_roots([Path(path).resolve() for path in paths])


def _alias_paths(target: _AbsPath, aliases: tuple) -> list[_AbsPath]:
    """原路徑，加上經過別名工作區換成真實位置的路徑。"""
    return [target] + [
        _AbsPath(real.drive, real.path / target.path.relative_to(alias.path))
        for alias, real in aliases
        if _related(target, alias)
    ]


def _root_targets(command: str) -> list[tuple[_AbsPath, bool]]:
    """寫入檢查用的絕對路徑＋所在這一句（含整條管線）會不會刪除、搬走或清空。

    每個指令開頭要執行的程式（如 .venv 裡的 python）不是寫入目標。
    """
    targets: list[tuple[_AbsPath, bool]] = []
    for statement in _STATEMENT_RE.split(command):
        removes = bool(_REMOVE_CALL_RE.search(statement)) or any(
            _removes(w) for part in _SEGMENT_RE.split(statement) for w in _command_candidates(part)
        )
        for stage in _STAGE_RE.split(statement):
            tokens = [t for t in _PATH_SPLIT_RE.split(stage) if t]
            if tokens and stage.split()[0].strip("\"'") == tokens[0]:
                tokens = tokens[1:]
            targets += [(a, removes) for a in map(_abs_path, tokens) if a]
    return targets


def _removes(words: list[str]) -> bool:
    """刪除、搬走或清空：rm、mv 類、find -delete、rsync --delete、robocopy /MIR、git clean。"""
    name, args = words[0], [a.lower() for a in words[1:]]
    return (
        name in _DELETE_WORDS | _MOVE_WORDS
        or (name == "find" and _find_runs(args, _DELETE_WORDS))
        or (name == "rsync" and any(a.startswith("--delete") for a in args))
        or (name == "robocopy" and any(a in {"/mir", "/purge"} for a in args))
        or (name == "git" and "clean" in args)
    )


def _root_category(
    targets: list[tuple[_AbsPath, bool]], data: tuple, source: tuple, plain: tuple
) -> FloorCategory | None:
    """甲：碰到受保護根目錄本身、底下或上層（資料 F1、其他 F4）。

    乙的工作區（plain）在 repo 根底下時不因此算 F4；它本身與上層只擋刪除、搬走或清空。
    單獨的 ``/`` 不算上層（分不出除號；刪根目錄由 F7 擋）。
    """
    paths = [t for t, _removes in targets]
    above = [(t, removes) for t, removes in targets if t.path.parts[1:]]
    if any(_related(t, root) for t in paths for root in data):
        return "F1"
    if (
        any(_related(t, r) and not _in_plain(t, r, plain) for t in paths for r in source)
        or any(_related(t, r, above=True) for t, _x in above for r in source)
        or any(removes and _related(t, w, above=True) for t, removes in above for w in plain)
    ):
        return "F4"
    return "F1" if any(_related(t, r, above=True) for t, _x in above for r in data) else None


def _in_plain(token: _AbsPath, root: _AbsPath, plain: tuple) -> bool:
    """路徑落在 root 底下的乙工作區裡（例如 Docker 在 repo 根底下掛的使用者專案）。"""
    return any(_related(token, w) and _related(w, root) for w in plain)


def _ends_with(parts: tuple[str, ...], tails: tuple[tuple[str, ...], ...]) -> bool:
    return any(parts[-len(tail) :] == tail for tail in tails)


def _has_sequence(parts: tuple[str, ...], sequence: tuple[str, ...]) -> bool:
    size = len(sequence)
    return any(parts[i : i + size] == sequence for i in range(len(parts) - size + 1))


def is_env_file_name(name: str) -> bool:
    """環境變數檔的檔名（``.env``、``.env.local``…；``.example``／``.sample``／``.template`` 不算）.

    區分大小寫；要不分大小寫時呼叫端先 casefold（下載專案，ADR-0332 PR B）。
    """
    return _ENV_FILE_RE.fullmatch(name) is not None


def is_secret_path(parts: Sequence[str]) -> bool:
    """專案裡的路徑（段落）是不是金鑰檔（讀 git，ADR-0341）.

    ``.env`` 類、Touka 的密碼檔名，含要看上層資料夾的（心跳的 ``config.json``、小幫手的
    ``pairing.json``）；照 Windows、macOS 的比對（不分大小寫、結尾點與空白、忽略的字元）。8.3 短名由
    ``repo_paths.split_repo_path`` 擋。
    """
    folded = tuple(folded_name(part) for part in parts)
    return bool(folded) and _is_secret(folded)


def _is_secret(parts: tuple[str, ...]) -> bool:
    name = parts[-1]
    return (
        is_env_file_name(name)
        or name in _SECRET_FILES
        or ("proc" in parts and name == "environ")
        or _ends_with(parts, _SECRET_TAILS)
    )


def _is_policy(parts: tuple[str, ...]) -> bool:
    return _POLICY_FILE_RE.fullmatch(parts[-1]) is not None or any(
        _has_sequence(parts, seq) for seq in _CONFIG_DIRS
    )


def _is_source(parts: tuple[str, ...]) -> bool:
    return any(p in _SOURCE_PARTS for p in parts) or any(
        _has_sequence(parts, seq) for seq in _SOURCE_DIRS
    )


def _is_data(parts: tuple[str, ...]) -> bool:
    """絕對路徑碰到 data／soul／legacy；相對路徑碰到 soul，或往上跳出工作目錄。

    終端的工作目錄是靈魂自己的硬碟（位在 Touka 資料夾底下），所以往上跳就可能碰到資料。
    """
    if parts[0] == "/":
        return any(p in _DATA_PARTS for p in parts)
    return parts[0] == ".." or "soul" in parts


# --- F8：git（ADR-0341）---


def _is_git_floor(command: str, depth: int = 0) -> bool:
    """推送、開 PR、改 git 紀錄、分支或設定的終端指令（F8）。

    任何位置那層看原文、只看推送一類（寧可多擋）；heredoc 內文是資料，交給 shell 的才拆；照 POSIX
    規則拆句、去掉引號與跳脫後，指令位置才看子指令與選項。變數、腳本、編碼都不追（ADR-0341）。
    """
    raw = _CONTINUATION_RE.sub("", command)
    text = _executed_text(raw) if len(raw) <= _F8_PARSE_MAX else raw
    seen = len(_GIT_WORD_RE.findall(text))
    bare = _QUOTED_RE.sub(lambda m: re.sub(r"[\s{},]", " ", m[0].strip("$'\"\\")), text)
    expanded = _BRACE_RE.sub(_brace_first, bare)  # 展開後才看得到的 git（g{i..i}t）
    hidden = len(_GIT_WORD_RE.findall(_UNQUOTE_RE.sub("", text))) > seen
    if hidden or len(_GIT_WORD_RE.findall(expanded)) > len(_GIT_WORD_RE.findall(bare)):
        return True
    if not (seen or _GIT_WORD_RE.search(raw) or _GLOB_RE.search(text)):
        return False
    sequences = [_RAW_WORD_RE.split(raw), *map(_RAW_WORD_RE.split, _SEGMENT_RE.split(raw))]
    if any(_pushes_anywhere(words) for words in sequences):
        return True
    statements = _shell_statements(text) if len(text) <= _F8_PARSE_MAX else None
    if statements is None:  # 拆不了：hub、tea 也是常見英文字，只看 git、gh、glab
        return bool({w.lower() for w in _GIT_WORD_RE.findall(text)} & _COMMON_GIT_WORDS)
    if seen and (_GIT_ENV_RE.search(text) or expanded != bare):
        return True
    tokens = [[w for t in s for w in _TOKEN_WORD_RE.split(t) if w] for s in statements]
    if any(map(_pushes_anywhere, tokens)) or (seen and any(map(_feeds_git, statements))):
        return True
    if any(_nested_floor(t, depth) for s in statements for t in _inline_commands(s)):
        return True
    if (lines := _command_statements(text, statements)) is None:  # 子指令太深或拆不了，又有 git
        return True
    commands = [(s, _f8_candidates(s)) for s in lines]
    if _GIT_WORD_RE.search(raw) and any(_reads_stdin(c) for s, f in commands for c in [s, *f]):
        return True
    return any(_command_floor(c) for _s, found in commands for c in found)


def _command_statements(
    text: str, statements: list[list[str]], depth: int = 0
) -> list[list[str]] | None:
    """指令位置的句子，加上子指令的內容（3 層內）與照 Windows 規則拆的；不能拆又有 git 回 None。"""
    found = list(statements)
    for inner in _substitutions(text):
        parsed = _shell_statements(inner) if depth < _F8_DEPTH else None
        nested = None if parsed is None else _command_statements(inner, parsed, depth + 1)
        if nested is None and _GIT_WORD_RE.search(text):  # 配對錯了，內容可能不完整
            return None
        found += nested or []
    if _WINDOWS_GIT_RE.search(text):
        found += _shell_statements(text, posix=False) or []
    return found


def _substitutions(text: str) -> list[str]:
    """最外層 ``$(…)``、`` `…` `` 的內容（照括號配對位置取，內容含右括號也不會切錯）。"""
    spans = [(s, e) for s, e in _paren_pairs(text).items() if text[s - 1 : s] == "$"]
    spans += [(m.start(), m.end() - 1) for m in re.finditer("`[^`]*`", text)]
    last = -1  # 依開頭排序，略過包在前一段裡的
    return [text[s + 1 : (last := e)] for s, e in sorted(spans) if s > last]


def _brace_first(match: re.Match[str]) -> str:
    """大括號展開只留第一項（``{git,push}``、``{g..z}``）；不是展開的照原樣。"""
    items = match[1].split(",") if "," in match[1] else match[1].split("..")
    return items[0] if len(items) > 1 else match[0]


def _executed_text(text: str) -> str:
    """拿掉 heredoc 內文（資料）；交給 shell 或沒加引號又有 ``$(``、反引號的才留著拆。

    引號、跳脫、註解裡的 ``<<`` 不算；有 ``((`` 的行不認（算術）；找不到結尾時內文到最後。
    """
    kept, done, i, line_end, line_start, arith = [], 0, 0, -1, 0, False
    while match := _HEREDOC_RE.search(text, i):
        i = match.end()
        if match[2] is None:
            continue
        if match.start() > line_end:  # 同一行只找一次行首、行尾
            line_start = text.rfind("\n", 0, match.start()) + 1
            line_end = text.find("\n", i) % (len(text) + 1)
            arith = "((" in text[line_start:line_end]
        body = line_end + 1
        if arith or body > len(text):
            continue
        close = re.compile(r"(?m)^[ \t]*" + re.escape(match[2]) + r"[ \t]*\r?$").search(text, body)
        end = close.end() if close else len(text)
        line = {_command_name(w) for w in _RAW_WORD_RE.split(text[line_start:body])}
        runs = not match[1] and _SUBSTITUTION_RE.search(text, body, end)
        if not (line & _STDIN_READERS or runs):
            kept.append(text[done:body])
            done = end
        i = max(end, i)
    return "".join(kept) + text[done:]


def _shell_statements(text: str, *, posix: bool = True) -> list[list[str]] | None:
    """拆成一句一句、去掉引號（``posix`` 時反斜線是跳脫）；引號不成對回 None。

    不在引號裡的 ``; & | ( )``、換行才分句；重導向連同目標略過；``$(…)``、反引號整段留在詞裡。
    """
    statements: list[list[str]] = [[]]
    word: list[str] = []
    in_word, i = False, 0
    parens = _paren_pairs(text) if "$(" in text else {}
    while i < len(text):
        end = _substitution_end(text, i, parens)
        if end < 0 and (text[i] in _SHELL_OPERATORS or text[i].isspace()):
            redirect = text[i] in "<>" or text.startswith("&>", i)
            if in_word and not (redirect and "".join(word).isdigit()):  # 2>、0< 的數字不是詞
                statements[-1].append("".join(word))
            word, in_word = [], False
            i = _redirect_end(text, i, posix=posix) if redirect else i + 1
            if not redirect and text[i - 1] in _SHELL_OPERATORS:
                statements.append([])
        elif end > 0:
            word.append(text[i:end])
            i, in_word = end, True
        elif text[i] == "#" and not in_word:  # 註解到行尾
            i = text.find("\n", i) % (len(text) + 1)
        else:
            i, in_word = _read_word_part(text, i, word, posix=posix), True
        if i < 0:
            return None
    if in_word:
        statements[-1].append("".join(word))
    return [s for s in statements if s]


def _paren_pairs(text: str) -> dict[int, int]:
    pairs: dict[int, int] = {}
    stack: list[int] = []
    for match in re.finditer(r"[()]", text):
        if match[0] == "(":
            stack.append(match.start())
        elif stack:
            pairs[stack.pop()] = match.start()
    return pairs


def _substitution_end(text: str, i: int, parens: dict[int, int]) -> int:
    """``$(…)``、`` `…` `` 結尾之後的位置；不是子指令或不成對回 -1。"""
    if text[i] == "`":
        return text.find("`", i + 1) + 1 or -1
    return parens.get(i + 1, -2) + 1 if text.startswith("$(", i) else -1


def _redirect_end(text: str, i: int, *, posix: bool) -> int:
    """跳過重導向符號與它的目標（一個詞）；``<(``、``>(`` 只跳符號。引號不成對回 -1。"""
    op = _REDIRECT_OP_RE.match(text, i)
    i = op.end() if op else i + 1
    while text[i : i + 1] in {" ", "\t"}:
        i += 1
    sink: list[str] = []
    while 0 <= i < len(text) and not (text[i] in _SHELL_OPERATORS or text[i].isspace()):
        i = _read_word_part(text, i, sink, posix=posix)
    return i


def _read_word_part(text: str, i: int, out: list[str], *, posix: bool) -> int:
    """讀詞的一段（跳脫字元、單引號、雙引號或一串普通字元），回下一個位置；不成對回 -1。"""
    char = text[i]
    if posix and char == "\\":
        if i + 1 == len(text):
            return -1
        out.append(text[i + 1])
        return i + 2
    if char == "$" and text[i + 1 : i + 2] in {"'", '"'}:  # bash 的 $'…'、$"…"
        i += 1
        char = text[i]
    if char == "'":
        end = text.find("'", i + 1)
        if end < 0:
            return -1
        out.append(text[i + 1 : end])
        return end + 1
    if char == '"':
        return _read_double_quoted(text, i + 1, out, posix=posix)
    plain = (_SHELL_PLAIN_RE if posix else _WINDOWS_PLAIN_RE).match(text, i)
    out.append(plain.group() if plain else char)
    return plain.end() if plain else i + 1


def _read_double_quoted(text: str, i: int, out: list[str], *, posix: bool) -> int:
    while i < len(text):
        if text[i] == '"':
            return i + 1
        escaped = posix and text[i] == "\\" and text[i + 1 : i + 2] in _DOUBLE_QUOTE_ESCAPES
        if escaped:
            out.append(text[i + 1])
            i += 2
        else:
            run = _DOUBLE_QUOTED_RE.match(text, i)
            out.append(run.group() if run else text[i])
            i = run.end() if run else i + 1
    return -1


def _inline_commands(tokens: list[str]) -> list[str]:
    """交給 shell 執行的指令字串（``bash -lc``、``cmd /c``、``env -S``；``grep -c`` 不算）。"""
    found, owner = [], ""
    for i, token in enumerate(tokens):
        name = _command_name(token)
        if name in _F8_INLINE_OWNERS or name == "env":
            owner = name
        elif value := _inline_value(owner, token, tokens[i + 1 : i + 1 + _F8_SCAN_MAX]):
            found.append(value)
    return found


def _inline_value(owner: str, token: str, following: list[str]) -> str:
    flag, equals, value = token.partition("=")
    words = [token, *following] if owner in _F8_SHELLS and owner not in _PS_WORDS else []
    owed = [p.lower().count("o") * (p[:1] in "-+" and p[1:].isalpha()) for p in words]  # -co x
    skip = {i + k for i, n in enumerate(owed) for k in range(n)}  # 每個 o／O 各帶一個值
    named = {i for i, t in enumerate(following) if i in skip and re.fullmatch(r"[\w-]+", t)}  # zsh
    first = next((t for i, t in enumerate(following) if t[:1] not in "-+" and i not in named), "")
    if owner == "env" and len(flag) > 2 and "--split-string".startswith(flag):
        return value if equals else first
    if owner == "env":
        return (token[2:] or first) if token.startswith("-S") else ""
    inline = token.lower() in _F8_INLINE_FLAGS or bool(_SHORT_C_RE.fullmatch(token))
    return first if owner and (inline or _ps_abbrev(token, "-command")) else ""


def _nested_floor(token: str, depth: int) -> bool:
    """內嵌指令再拆一層；超過層數就看裡面有沒有 git 一類的詞。"""
    if depth < _F8_DEPTH:
        return _is_git_floor(token, depth + 1)
    return bool(_GIT_WORD_RE.search(token) or _GIT_WORD_RE.search(_UNQUOTE_RE.sub("", token)))


def _feeds_git(tokens: list[str]) -> bool:
    """xargs、parallel 從標準輸入或 ``:::`` 補參數：帶出 git 一類的指令就算（看不到子指令）。"""
    at = next((i for i, t in enumerate(tokens) if _command_name(t) in F8_ARGUMENT_FEEDERS), -1)
    rest = [t for t in tokens[at + 1 :] if not t.startswith("-")]
    if at < 0 or (_command_name(tokens[at]) == "parallel" and rest[:1] in ([], [":::"])):
        return at >= 0  # 沒有指令的 parallel 把每一行當指令跑
    runs = [*_candidates(tokens[at:]), *_f8_wrapped(tokens[at:])]
    shells = any(_command_name(t) in _F8_SHELLS for t in rest)
    return shells or any(_GIT_WORD_RE.match(run[0]) for run in runs)


def _reads_stdin(words: list[str]) -> bool:
    """從標準輸入讀指令的 shell 或 source（``| sh``、``bash /dev/stdin``、``-s``、``<(…)``）。"""
    rest = words[1 : words.index("-s") if "-s" in words else None]  # -s 後面是給腳本的參數
    return _command_name(words[0]) in _STDIN_READERS and all(
        w.startswith("-") or w in _STDIN_PATHS or _command_name(w) in _F8_SHELLS for w in rest
    )


def _pushes_anywhere(words: list[str]) -> bool:
    """任何位置：git 後面接推送一類或 ``-c``、``git-push`` 這類寫法、代管平台工具接對遠端的動作。"""
    return any(_pushes_at(words, i) for i in range(len(words)))


def _pushes_at(words: list[str], i: int) -> bool:
    word = words[i]
    if word.startswith("-"):  # 選項不是指令名（不然 -/git 連成一串會變平方時間）
        return False
    name = _command_name(word)
    if name == "git":
        at = _git_subcommand_at(words, i + 1, strict=False)
        return at < 0 or _word_at(words, at).lower() in GIT_REMOTE_COMMANDS
    if name in GIT_HOSTING_CLIS:
        at = _hosting_action_at(words, i + 1)
        return at < 0 or _word_at(words, at).lower() in GIT_HOSTING_REMOTE_ACTIONS
    return name.startswith("git-") and name[4:] in GIT_REMOTE_COMMANDS


def _word_at(words: list[str], i: int) -> str:
    return words[i] if 0 <= i < len(words) else ""


def _hosting_action_at(words: list[str], start: int) -> int:
    """代管平台工具後面第一個不是選項的詞的位置（跳過 ``-R`` 這類選項的值）；選項太多回 -1。"""
    i, scanned = start, 0
    while i < len(words) and words[i].startswith("-"):
        scanned += 1
        if scanned > _F8_SCAN_MAX:
            return -1
        i += 2 if words[i] in GIT_HOSTING_VALUE_OPTIONS else 1
    return i


def _git_subcommand_at(words: list[str], start: int, *, strict: bool) -> int:
    """跳過 git 的全域選項，回子指令的位置；-1 是算 F8（選項太多、帶值的 ``-c`` 這類改設定的）。

    ``strict``（指令位置）遇到認不得的全域選項也回 -1。
    """
    i, scanned = start, 0
    while i < len(words) and words[i].startswith("-"):
        scanned += 1
        option, equals, _value = words[i].partition("=")
        takes_value = option in GIT_GLOBAL_VALUE_OPTIONS
        overrides = option in GIT_GLOBAL_OVERRIDE_OPTIONS and (bool(equals) or takes_value)
        unknown = strict and _git_option_floor(option, bool(equals), i + 1 < len(words))
        if scanned > _F8_SCAN_MAX or overrides or unknown:
            return -1
        i += 2 if takes_value and not equals else 1
    return i


def _git_option_floor(option: str, equals: bool, has_next: bool) -> bool:
    """這個 git 全域選項在指令位置算不算 F8：認不得的、需要值卻在句尾沒有值的都算。"""
    if option in GIT_GLOBAL_VALUE_OPTIONS:
        return not (equals or has_next)
    return option not in (GIT_GLOBAL_EQUALS_OPTIONS if equals else GIT_GLOBAL_FLAGS)


def _f8_candidates(tokens: list[str]) -> list[list[str]]:
    """一句的指令開頭：先拿掉 shell 保留字（``if``、``then``、``do``、``!``…），再照前綴規則。"""
    start = 0
    while start < len(tokens) and (tokens[start] in _SHELL_RESERVED or tokens[start] == "function"):
        start += 2 if tokens[start] == "function" else 1  # function 名字 { … }
    return _candidates(tokens[start:])


def _command_floor(words: list[str], depth: int = 0, seen: dict[int, int] | None = None) -> bool:
    """指令位置：本身或包裝指令後面那幾段是 F8（同一串尾巴在同層或更淺看過就跳過；太深看 git）。"""
    seen = {} if seen is None else seen
    if (skip := seen.get(len(words), depth + 1) <= depth) or _git_command_floor(words):
        return not skip
    seen[len(words)] = depth
    wrapped = _f8_wrapped(words)
    if depth >= _F8_DEPTH:
        return any(_GIT_WORD_RE.search(j := " ".join(w)) or _GLOB_RE.search(j) for w in wrapped)
    return any(_command_floor(w, depth + 1, seen) for w in wrapped)


def _f8_wrapped(words: list[str]) -> list[list[str]]:
    """包裝指令（``find -exec``、``uv run``…）後面前幾個不是選項的詞（第二個起不看相對路徑）。"""
    name, rest = words[0], words[1:]
    skip = next((len(p) - 1 for p in F8_WRAPPER_PREFIXES if (name, *rest[: len(p) - 1]) == p), -1)
    if name == "find":
        starts = [i + 1 for i, token in enumerate(rest) if token.lower() in _FIND_EXEC]
    elif name in F8_WRAPPER_COMMANDS or skip >= 0:
        starts = [i for i, token in enumerate(rest) if i >= skip and not token.startswith("-")]
        starts = starts[:1] + [i for i in starts[1:_F8_TRIES] if not _REL_PATH_RE.match(rest[i])]
    else:
        return []
    return [c for i in starts[:_F8_TRIES] if i < len(rest) for c in _f8_candidates(rest[i:])]


def _git_command_floor(words: list[str]) -> bool:
    """指令位置：代管平台的工具、``git-xxx``、萬用字元的 git，或 git 的全域選項、子指令與選項。"""
    name = words[0]
    if name in GIT_HOSTING_CLIS or name.startswith("git-") or _globs_git(name):
        return True
    if name != "git":
        return False
    at = _git_subcommand_at(words, 1, strict=True)
    return at < 0 or (at < len(words) and _git_subcommand_floor(words[at], words[at + 1 :]))


@functools.lru_cache(maxsize=256)
def _globs_git(name: str) -> bool:
    """``gi[t]``、``g?t``、``git-*`` 這類萬用字元比對得到 git 一類的名字。"""
    return bool(_GLOB_RE.search(name)) and any(fnmatch.fnmatchcase(g, name) for g in _GIT_NAMES)


def _git_subcommand_floor(sub: str, args: list[str]) -> bool:
    """不分甲乙：推送一類、別名與外部指令；第 1 題甲：白名單以外、准許選項以外、跑外部程式的選項。

    內建子指令分大小寫、別名不分（``git Status``）：名單照原字串比，推送一類不分大小寫。
    """
    if sub.lower() in GIT_REMOTE_COMMANDS or sub not in GIT_BUILTIN_COMMANDS:
        return True
    if _runs_program(sub, args):
        return True
    if sub in GIT_LOCAL_COMMANDS:
        return False
    if sub == "stash":
        return bool(args) and args[0] not in GIT_STASH_READ_ACTIONS
    if sub == "config" and any(a == "--" or a.startswith("--c") for a in args):
        return True  # --comment、-- 讓讀取的寫法也能寫設定
    if sub in GIT_READ_ACTIONS:  # 第一個不是選項（也不是數字）的參數是動作
        action = next((a for a in args if not (a.startswith("-") or a.isdigit())), "")
        reads = sub == "config" and not GIT_CONFIG_READ_OPTIONS.isdisjoint(args)
        return not (reads or action in GIT_READ_ACTIONS[sub])
    allowed = GIT_ALLOWED_OPTIONS.get(sub)
    return allowed is None or any(a.partition("=")[0] not in allowed for a in args if a[:1] == "-")


def _runs_program(sub: str, args: list[str]) -> bool:
    """「看」的子指令帶了會跑外部程式的選項（``grep -O``、``--ext-diff``；縮寫、合寫也算）。"""
    options = GIT_PROGRAM_OPTIONS.get(sub, frozenset())
    shorts = {o[1] for o in options if len(o) == 2}
    names = [a.partition("=")[0] for a in args]
    return any(
        len(n) > 2 and n not in GIT_PLAIN_OPTIONS and any(o.startswith(n) for o in options)
        if n.startswith("--")
        else n.startswith("-") and not shorts.isdisjoint(n[1:])
        for n in names
    )
