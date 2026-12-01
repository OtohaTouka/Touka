"""讀 repo 自己的 ``.git/config``：只取判斷「支不支援、狀態準不準」要的幾個鍵.

不跟隨 include（``include``、``includeIf`` 段只記下 ``has_include``：config 被 include 的檔改掉時
Touka 算的狀態可能和 git 不同），不讀全域或系統設定，不跑 git。語法照 git 的 config 格式：段名與鍵名
不分大小寫、子段名分大小寫、引號與跳脫、``#``／``;`` 註解、行尾反斜線接下一行；看不懂就是
``GIT_INVALID``（不猜）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from src.utils.git_objects import GIT_INVALID, GIT_TOO_LARGE, GitReadError

MAX_CONFIG_BYTES = 256 * 1024
MAX_CONFIG_ENTRIES = 10_000

# git 寫入工具不支援的原因（``RepoConfig.unsupported``）
UNSUPPORTED_VERSION = "repository_format_version"
UNSUPPORTED_EXTENSIONS = "extensions"
UNSUPPORTED_PROMISOR = "promisor"
UNSUPPORTED_WORKTREE = "core_worktree"
UNSUPPORTED_BARE = "core_bare"

_SECTION = re.compile(r'\[\s*([A-Za-z0-9.-]+)(?:\s+"((?:[^"\\\n]|\\.)*)")?\s*\]\s*(?:[#;].*)?')
_KEY = re.compile(r"([A-Za-z][A-Za-z0-9-]*)\s*(?:=(.*))?")
_ESCAPES = {"n": "\n", "t": "\t", "b": "\b", '"': '"', "\\": "\\"}
_TRUE = frozenset({"true", "yes", "on", "1"})
_FALSE = frozenset({"false", "no", "off", "0", ""})
_INCLUDE_SECTIONS = frozenset({"include", "includeif"})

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


def _value(raw: str) -> str:
    """一個值：去掉前後（引號外的）空白、處理引號與跳脫、遇到引號外的註解就停."""
    out: list[str] = []
    keep, quoted, i = 0, False, 0
    text = raw.lstrip()
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            if i + 1 >= len(text) or text[i + 1] not in _ESCAPES:
                raise GitReadError(GIT_INVALID)
            out.append(_ESCAPES[text[i + 1]])
            i += 1
        elif ch == '"':
            quoted = not quoted
        elif ch in "#;" and not quoted:
            break
        else:
            out.append(ch)
        if quoted or ch == '"' or not ch.isspace():
            keep = len(out)
        i += 1
    if quoted:
        raise GitReadError(GIT_INVALID)
    return "".join(out[:keep])


def _continued(lines: list[str], i: int) -> tuple[str, int]:
    """從第 ``i`` 行起的一個鍵：行尾是沒被跳脫的反斜線就接下一行."""
    line = lines[i]
    while (len(line) - len(line.rstrip("\\"))) % 2 == 1 and i + 1 < len(lines):
        i += 1
        line = line[:-1] + lines[i]
    return line, i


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


def _entries(text: str, max_entries: int) -> Entries:
    entries: Entries = {}
    section: tuple[str, str | None] | None = None
    lines, i = text.split("\n"), 0
    while i < len(lines):
        line, i = _continued(lines, i)
        stripped = line.strip()
        i += 1
        if not stripped or stripped[0] in "#;":
            continue
        if stripped.startswith("["):
            section = _section(stripped)
            continue
        match = _KEY.fullmatch(stripped)
        if section is None or match is None:
            raise GitReadError(GIT_INVALID)
        value = None if match.group(2) is None else _value(match.group(2))
        key = (*section, match.group(1).casefold())
        entries.pop(key, None)  # 最後一個值算數
        entries[key] = value
        if len(entries) > max_entries:
            raise GitReadError(GIT_TOO_LARGE)
    return entries


def _bool(value: str | None) -> bool:
    if value is None:
        return True
    folded = value.casefold()
    if folded in _TRUE or folded in _FALSE:
        return folded in _TRUE
    raise GitReadError(GIT_INVALID)


def _optional_bool(entries: Entries, key: tuple[str, str | None, str]) -> bool | None:
    return _bool(entries[key]) if key in entries else None


def parse_config(data: bytes, *, max_entries: int = MAX_CONFIG_ENTRIES) -> RepoConfig:
    """解析 ``.git/config`` 的內容."""
    if b"\0" in data:
        raise GitReadError(GIT_INVALID)
    try:
        text = data.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError as exc:
        raise GitReadError(GIT_INVALID) from exc
    entries = _entries(text, max_entries)
    version = entries.get(("core", None, "repositoryformatversion"), "0")
    if version is None or not version.isdigit():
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
        has_include=any(section in _INCLUDE_SECTIONS for section, _sub, _key in entries)
        or bool(re.search(r"^\s*\[\s*include", text, re.IGNORECASE | re.MULTILINE)),
    )
