"""讀 repo 自己的 ``.git/config``：只取判斷「支不支援、狀態準不準」要的幾個鍵.

不跟隨 include（``include``、``includeIf`` 段只記下 ``has_include``：config 被 include 的檔改掉時
Touka 算的狀態可能和 git 不同），不讀全域或系統設定，不跑 git。語法照 git 的 config 格式：段名與鍵名
不分大小寫、子段名分大小寫、引號與跳脫、``#``／``;`` 註解、值裡的行尾反斜線接下一行；看不懂就是
``GIT_INVALID``（不猜）——結尾是反斜線的註解也是（git 不接行，舊寫法會接，藏住下一行）。整份是
線性時間。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from src.utils.git_objects import GIT_INVALID, GIT_TOO_LARGE, GitReadError, controlled

MAX_CONFIG_BYTES = 256 * 1024
MAX_CONFIG_ENTRIES = 10_000

# git 寫入工具不支援的原因（``RepoConfig.unsupported``）
UNSUPPORTED_VERSION = "repository_format_version"
UNSUPPORTED_EXTENSIONS = "extensions"
UNSUPPORTED_PROMISOR = "promisor"
UNSUPPORTED_WORKTREE = "core_worktree"
UNSUPPORTED_BARE = "core_bare"

_SECTION = re.compile(r'\[\s*([A-Za-z0-9.-]+)(?:\s+"((?:[^"\\\n]|\\.)*)")?\s*\]\s*(?:[#;].*)?')
_KEY = re.compile(r"([A-Za-z][A-Za-z0-9-]*)[ \t]*(=?)")
_SPACE = " \t\r"  # git 的 isspace（換行另外處理）
_ESCAPES = {"n": "\n", "t": "\t", "b": "\b", '"': '"', "\\": "\\"}
_TRUE = frozenset({"true", "yes", "on", "1"})
_FALSE = frozenset({"false", "no", "off", "0", ""})
_INCLUDE_SECTIONS = frozenset({"include", "includeif"})
_VERSION = re.compile(r"[0-9]{1,9}")  # isdigit 也收上標與其他文字的數字

Entries = dict[tuple[str, str | None, str], str | None]  # （段, 子段, 鍵）→ 值（只有鍵時 None）


@dataclass(frozen=True)
class RepoConfig:
    """用到的鍵；沒設的布林值是 None."""

    format_version: int
    extensions: tuple[str, ...]
    worktree: str | None
    bare: bool | None
    filemode: bool | None
    autocrlf: str | None
    promisor: bool
    has_include: bool
    ignorecase: bool = False
    excludes_file: str | None = None  # 讀 git 不讀它（狀態標成可能不準）
    push_default: str | None = None  # 不帶參數 push 的規則（畫面提示會不會推到 main，PR 2）
    merges: tuple[tuple[str, str], ...] = ()  # （分支, branch.<分支>.merge）
    push_specs: tuple[str, ...] = ()  # 所有 remote.*.push（可以有很多個，每個都算）
    mirror: bool = False  # 有任何 remote.*.mirror（不帶參數 push 會整份強推）

    def unsupported(self) -> str | None:
        """不支援 git 寫入工具的原因；支援回 None."""
        checks = (
            (self.format_version != 0, UNSUPPORTED_VERSION),
            (bool(self.extensions), UNSUPPORTED_EXTENSIONS),
            (self.promisor, UNSUPPORTED_PROMISOR),
            (self.worktree is not None, UNSUPPORTED_WORKTREE),
            (self.bare is True, UNSUPPORTED_BARE),
        )
        return next((reason for failed, reason in checks if failed), None)


def _value(lines: list[str], i: int, text: str) -> tuple[str, int]:
    """第 ``i`` 行 ``=`` 後的 ``text`` 起的值（照 git 的 parse_value），回（值, 用到的最後一行）.

    引號外的空白只在後面還有內容時算一個空格；行尾反斜線接下一行；引號外的 ``#``／``;`` 起是註解。
    """
    out: list[str] = []
    space, quoted, pos = 0, False, 0
    while True:
        if pos == len(text):
            if quoted:
                raise GitReadError(GIT_INVALID)
            return "".join(out), i
        ch, pos = text[pos], pos + 1
        if ch in _SPACE and not quoted:
            space += 1 if out else 0
            continue
        if ch in "#;" and not quoted:
            if text.endswith("\\"):
                raise GitReadError(GIT_INVALID)
            return "".join(out), i
        out.extend(" " * space)
        space = 0
        if ch == "\\" and pos == len(text):  # 接下一行（最後一行就是值的結尾）
            i, text, pos = (i + 1, lines[i + 1], 0) if i + 1 < len(lines) else (i, "", 0)
        elif ch == "\\":
            if text[pos] not in _ESCAPES:
                raise GitReadError(GIT_INVALID)
            out.append(_ESCAPES[text[pos]])
            pos += 1
        elif ch == '"':
            quoted = not quoted
        else:
            out.append(ch)


def _section(line: str) -> tuple[str, str | None]:
    match = _SECTION.fullmatch(line)
    if match is None:
        raise GitReadError(GIT_INVALID)
    name, sub = match.group(1), match.group(2)
    if sub is not None:
        return name.casefold(), re.sub(r"\\(.)", r"\1", sub)
    if "." in name:  # 舊寫法 [section.subsection]：子段名轉小寫
        head, _dot, tail = name.partition(".")
        return head.casefold(), tail.casefold()
    return name.casefold(), None


def _entries(text: str, max_entries: int) -> tuple[Entries, bool, tuple[str, ...]]:
    """所有鍵、有沒有 include 段（沒有鍵的 include 段也算），以及每一個 ``remote.*.push`` 值."""
    entries: Entries = {}
    pushes: list[str] = []
    section: tuple[str, str | None] | None = None
    include, lines, i = False, text.split("\n"), -1
    while i + 1 < len(lines):
        i += 1
        line = lines[i].lstrip(_SPACE)
        if not line.rstrip(_SPACE):
            continue
        if line[0] in "#;[":
            if line.endswith("\\"):  # 註解與段頭 git 不接行
                raise GitReadError(GIT_INVALID)
            if line[0] == "[":
                section = _section(line.rstrip(_SPACE))
                include = include or section[0] in _INCLUDE_SECTIONS
            continue
        match = _KEY.match(line)
        rest = line[match.end() :] if match else ""
        if section is None or match is None or (not match.group(2) and rest.strip(_SPACE)):
            raise GitReadError(GIT_INVALID)
        value, i = _value(lines, i, rest) if match.group(2) else (None, i)
        key = (*section, match.group(1).casefold())
        entries.pop(key, None)  # 最後一個值算數
        entries[key] = value
        if key[0] == "remote" and key[2] == "push" and value is not None:
            pushes.append(value)  # 多值的鍵：每一個都會用到
        if len(entries) > max_entries or len(pushes) > max_entries:
            raise GitReadError(GIT_TOO_LARGE)
    return entries, include, tuple(pushes)


def _bool(value: str | None) -> bool:
    if value is None:
        return True
    folded = value.casefold()
    if folded in _TRUE or folded in _FALSE:
        return folded in _TRUE
    raise GitReadError(GIT_INVALID)


def _maybe_true(value: str | None) -> bool:
    """看不懂的值當成 True（寧可多報；git 要到用的時候才報錯，這裡報錯會讓整個 git 畫面不支援）."""
    return value is None or value.casefold() not in _FALSE


def _optional_bool(entries: Entries, key: tuple[str, str | None, str]) -> bool | None:
    return _bool(entries[key]) if key in entries else None


@controlled
def parse_config(data: bytes, *, max_entries: int = MAX_CONFIG_ENTRIES) -> RepoConfig:
    """解析 ``.git/config`` 的內容."""
    if b"\0" in data:
        raise GitReadError(GIT_INVALID)
    try:
        text = data.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError as exc:
        raise GitReadError(GIT_INVALID) from exc
    entries, include, pushes = _entries(text, max_entries)
    version = entries.get(("core", None, "repositoryformatversion"), "0")
    if version is None or not _VERSION.fullmatch(version):
        raise GitReadError(GIT_INVALID)
    return RepoConfig(
        format_version=int(version),
        extensions=tuple(sorted(key for section, _sub, key in entries if section == "extensions")),
        worktree=entries.get(("core", None, "worktree")),
        bare=_optional_bool(entries, ("core", None, "bare")),
        filemode=_optional_bool(entries, ("core", None, "filemode")),
        autocrlf=entries.get(("core", None, "autocrlf")),
        promisor=any(
            _bool(value)
            for (section, sub, key), value in entries.items()
            if section == "remote" and sub is not None and key == "promisor"
        ),
        has_include=include,
        ignorecase=bool(_optional_bool(entries, ("core", None, "ignorecase"))),
        excludes_file=entries.get(("core", None, "excludesfile")),
        push_default=entries.get(("push", None, "default")),
        merges=tuple(
            (sub, value)
            for (section, sub, key), value in entries.items()
            if section == "branch" and sub is not None and key == "merge" and value is not None
        ),
        push_specs=pushes,
        mirror=any(
            _maybe_true(value)
            for (section, sub, key), value in entries.items()
            if section == "remote" and sub is not None and key == "mirror"
        ),
    )
