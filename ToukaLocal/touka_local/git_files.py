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
# 這兩個都寫成不回頭的：一行可以很長，回頭算的話 Python 整個程式會停在那裡
_SECTION: Final = re.compile(r'\s*+\[\s*+([^\s\]"]++)\s*+(?:"((?:[^"\\]|\\.)*+)"\s*+)?\]')
# git 算的一行：反斜線接下一行，註解裡的不算；只有 LF 換行
_LINE: Final = re.compile(
    r'(?:[^"\\#;\n]++|\\(?:\r?\n|.)?|"(?:[^"\\\n]++|\\(?:\r?\n|.)?)*+"?)*+(?:[#;].*+)?'
)
# 每一行的鍵都帶著區段名稱：太長的截短，反正會說沒有列完
_LONGEST: Final = 1_000
_PIECE: Final = re.compile(r"\\(\r?\n|.)|(.)")
_ESCAPES: Final = {"n": "\n", "t": "\t", "b": "", "\n": "", "\r\n": ""}
_SITE: Final = re.compile(r"(https|ssh)://.*|git@[\w.-]+:.*")
# git、gh、VS Code 自己會寫、看了沒有用的：整個鍵都要對，值也要對。不認得的一律列：漏列比較危險
_HARMLESS: Final = re.compile(
    r"core\.(repositoryformatversion|filemode|bare|logallrefupdates|ignorecase|autocrlf|eol|longpaths)"
    r"|remote\.\*\.(fetch|gh-resolved)|branch\.\*\.(merge|rebase|(vscode|gh)-merge-base)"
    r"|submodule\.\*\.active|user\.(name|email)|lfs\.repositoryformatversion"
)
_HARMLESS_VALUES: Final = {
    "core.symlinks": re.compile("false"),
    "core.fsmonitor": re.compile("true|false"),
    "remote.*.url": _SITE,
    "remote.*.pushurl": _SITE,
    "submodule.*.url": _SITE,
    "branch.*.remote": re.compile(r"[\w.-]+"),
}
# 會被當成別的名稱的寫法（短檔名、串流、不合法的字、結尾的點或空白）：不知道真的指到哪裡
_REWRITTEN: Final = re.compile("~[0-9]|:|\ufffd|[. ](\\\\|$)")
_ADDRESS: Final = re.compile(r"[\w+.-]{2,}:\\|[\w.-]+@[\w.-]+:")
# Git Bash 的寫法：/d/x 就是 D:\x
_SHELL_DRIVE: Final = re.compile(r"\A\\([A-Za-z])(?=\\)")


def is_git_folder(names: Iterable[str]) -> bool:
    """裡面有這些名稱（檔案或資料夾都一樣），git 就當成倉庫，不用叫 ``.git``；git 2.53 逐一試過。"""
    found = {name.casefold() for name in names}
    return any(shape <= found for shape in _SHAPES)


def unusual_settings(text: str) -> Iterator[tuple[str, str]]:
    """一份 git 設定裡，不是常見無害的每一行（完整的鍵、值）。"""
    section, inner = "", ""
    for whole in _LINE.findall(text):
        start = 0
        while (found := _SECTION.match(whole, start)) is not None:
            section, _dot, inner = found[1][:_LONGEST].lower().partition(".")
            if found[2] is not None:
                inner = re.sub(r"\\(.)", r"\1", found[2][:_LONGEST])
            start = found.end()
        line = whole[start:].lstrip()
        if not line or line[0] in "#;":
            continue
        name, _equals, written = line.partition("=")
        name, value = name.strip().lower(), _unquoted(written)
        kind = f"{section}.*.{name}" if inner else f"{section}.{name}"
        rule = _HARMLESS_VALUES.get(kind)
        # git 只讀到 NUL 為止：看起來無害的鍵，其實是別的；列出來的是它讀到的
        if "\0" in inner or not (_HARMLESS.fullmatch(kind) or (rule and rule.fullmatch(value))):
            yield (f"{section}.{inner}.{name}" if inner else kind).split("\0")[0], value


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
    # git 只拿掉這幾種：別的空白是名稱的一部分
    return "".join(value).strip(" \t\r\n").split("\0")[0]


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
        # 驚嘆號與引號可能是寫法，也可能真的是名稱：兩種都看
        bare = word.lstrip("!").strip("'\"")
        texts = [_SHELL_DRIVE.sub(r"\1:", one.replace("/", "\\")) for one in sorted({word, bare})]
        if not word or any(map(_ADDRESS.match, texts)):
            continue
        places = [ntpath.join(root, *base, t) for t in texts for base in bases if t[:1] not in "~%"]
        found = [
            parts_of(place)[len(parts_of(root)) :]
            for place in map(ntpath.normpath, places)
            if is_plain_absolute(place)
            and is_same_or_inside(place, root)
            and not same_path(place, root)
            and not _REWRITTEN.search(place[len(root) :])
        ]
        inside += found
        beyond = beyond or not found
    return inside, beyond
