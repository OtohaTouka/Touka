"""git 會從哪裡讀設定與 hook（ADR-0353 PR 4e）：認倉庫、看設定、找它指到的檔。

只看名稱與字串，不碰磁碟：設定是籠子裡的程式寫得到的，拿裡面的網路路徑去問檔案在不在，就會用使用者
的身分連到那台主機。
"""

from __future__ import annotations

import ntpath
import re
from typing import TYPE_CHECKING, Final

from touka_local.paths import is_plain_absolute, is_same_or_inside, parts_of, same_path

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

# git 只讀這兩個名稱的設定
SETTINGS_FILES: Final = frozenset({"config", "config.worktree"})
_SHAPES: Final = (frozenset({"objects", "refs"}), frozenset({"head", "commondir"}))
_SECTION: Final = re.compile(r'\[\s*([^\s\]"]+)\s*(?:"((?:[^"\\]|\\.)*)")?\s*\]')
_CONTINUED: Final = re.compile(r"\\\r?\n")
_PIECE: Final = re.compile(r"\\(.)|(.)")
_ESCAPES: Final = {"n": "\n", "t": "\t", "b": ""}
_SITE: Final = re.compile(r"(https|ssh)://.*|git@[\w.-]+:.*")
# git 自己會寫、看了也沒有用的：要整個鍵都對，值也要對。不認得的一律列給人看，漏列比較危險
_HARMLESS: Final = re.compile(
    r"core\.(repositoryformatversion|filemode|bare|logallrefupdates|ignorecase|autocrlf|eol|longpaths)"
    r"|remote\.\*\.fetch|submodule\.\*\.active|branch\.\*\.(merge|rebase)|user\.(name|email)"
    r"|lfs\.repositoryformatversion"
)
_HARMLESS_VALUES: Final = {
    "core.symlinks": re.compile("false"),
    "core.fsmonitor": re.compile("true|false"),
    "remote.*.url": _SITE,
    "remote.*.pushurl": _SITE,
    "submodule.*.url": _SITE,
    "branch.*.remote": re.compile(r"[\w.-]+"),
}
# Git Bash 的寫法：/d/x 就是 D:\x
_SHELL_DRIVE: Final = re.compile(r"\\([A-Za-z])(\\.*)")


def is_git_folder(names: Iterable[str]) -> bool:
    """裡面有這些名稱的資料夾，git 會當成倉庫，或當成倉庫共用的那一份（不用叫 ``.git``）。

    是檔案還是資料夾都一樣；git 2.53 逐一試過。
    """
    found = {name.casefold() for name in names}
    return any(shape <= found for shape in _SHAPES)


def unusual_settings(text: str) -> Iterator[tuple[str, str]]:
    """一份 git 設定裡，不是常見無害的每一行（完整的鍵、值）。"""
    section, inner = "", ""
    for raw in _CONTINUED.sub("", text).splitlines():
        line = raw.strip()
        while (found := _SECTION.match(line)) is not None:
            section, _dot, inner = found[1].lower().partition(".")
            if found[2] is not None:
                inner = re.sub(r"\\(.)", r"\1", found[2])
            line = line[found.end() :].strip()
        if not line or line[0] in "#;":
            continue
        name, _equals, written = line.partition("=")
        name, value = name.strip().lower(), _unquoted(written.strip())
        kind = f"{section}.*.{name}" if inner else f"{section}.{name}"
        harmless = _HARMLESS_VALUES.get(kind)
        if not (_HARMLESS.fullmatch(kind) or (harmless and harmless.fullmatch(value))):
            yield ".".join((section, inner, name) if inner else (section, name)), value


def _unquoted(written: str) -> str:
    """拿掉引號、反斜線與後面的註解。"""
    value, quoted = [], False
    for piece in _PIECE.finditer(written):
        escaped, plain = piece.groups()
        if escaped is not None:
            value.append(_ESCAPES.get(escaped, escaped))
        elif plain == '"':
            quoted = not quoted
        elif plain in "#;" and not quoted:
            break
        else:
            value.append(plain)
    return "".join(value).strip()


def points_to(
    value: str, root: str, bases: Sequence[tuple[str, ...]]
) -> tuple[list[tuple[str, ...]], bool]:
    """設定的值指到 ``root`` 裡的哪些位置（相對路徑），與有沒有指到看不到的地方。

    整個值與用空白拆開的每一段都看；相對路徑從每一個 ``bases`` 算起。在不在由走訪去看。
    """
    inside: list[tuple[str, ...]] = []
    beyond = False
    words = dict.fromkeys((value, *value.split()))
    for word in words:
        text = word.lstrip("!").strip("'\"").replace("/", "\\")
        if not text or text.startswith("-") or re.match(r"[^\\]{2,}:", text):
            # 選項，或網址與 git@主機: 這類
            continue
        drive = _SHELL_DRIVE.fullmatch(text)
        text = text if drive is None else f"{drive[1]}:{drive[2]}"
        relative = text[:1] not in "\\~%" and text[1:2] != ":"
        places = [ntpath.join(root, *base, text) for base in bases] if relative else [text]
        found = [
            parts_of(place)[len(parts_of(root)) :]
            for place in map(ntpath.normpath, places)
            if is_plain_absolute(place)
            and is_same_or_inside(place, root)
            and not same_path(place, root)
        ]
        inside += found
        beyond = beyond or not found
    return inside, beyond
