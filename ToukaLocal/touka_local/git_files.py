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
# 只認得最單純的寫法：git 讀起來只有一個意思，不用猜。每一種都不回頭，一行再長也只走一遍
_HEADER: Final = re.compile(r'\[([A-Za-z0-9.-]++)(?: ++"([^"\\]*+)")?\]')
_SETTING: Final = re.compile(r'([A-Za-z][A-Za-z0-9-]*+) *+(?:= *+(?:"([^"\\]*+)"|([^"\\#;]*+)))?')
_LONGEST: Final = 1_000
# git、gh、VS Code 自己會寫、看了沒有用的（* 是名稱）：鍵與值都要對。不認得的一律列：漏列比較危險
_HARMLESS: Final = re.compile(
    r"core\.(repositoryformatversion|filemode|bare|logallrefupdates|ignorecase|autocrlf|eol) = .*"
    r"|core\.(longpaths = .*|symlinks = false|fsmonitor = (true|false))"
    r"|remote\.\*\.(fetch|gh-resolved) = .*|submodule\.(\*\.)?active = .*|user\.(name|email) = .*"
    r"|(remote|submodule)\.\*\.(push)?url = ((https|ssh)://.*|git@[\w.-]+:.*)"
    r"|branch\.\*\.(remote = [\w.-]+|(merge|rebase|(vscode|gh)-merge-base) = .*)"
    r"|lfs\.repositoryformatversion = .*"
)
# 平常的路徑與字；有別的（引號、驚嘆號、波浪號、等號、減號開頭的選項）就不保證看得到它指到哪裡
_PLAIN: Final = re.compile(r"(?!-)([\w./:@+,-]| (?!-))*+")
# Windows 會當成別的名稱的寫法：串流、結尾的點或空白
_REWRITTEN: Final = re.compile(r":|[. ](\\|$)")
# 連到別的電腦的；file:// 是這台電腦的檔，別的寫法叫得出指令
_ADDRESS: Final = re.compile(r"(https?|ssh|git):\\|[\w.-]+@[\w.-]+:")
# Git Bash 的寫法：/d/x 就是 D:\x
_SHELL_DRIVE: Final = re.compile(r"\A\\([A-Za-z])(?=\\)")


def is_git_folder(names: Iterable[str]) -> bool:
    """裡面有這些名稱（檔案或資料夾都一樣），git 就當成倉庫，不用叫 ``.git``；git 2.53 逐一試過。"""
    found = {name.casefold() for name in names}
    return any(shape <= found for shape in _SHAPES)


def unusual_settings(text: str) -> Iterator[tuple[str, str]]:
    """一份 git 設定裡，不是常見無害的每一行（完整的鍵、值）。

    看不懂的那一行起都照寫的列出來，鍵是空的：它可能接到下一行、換掉區段，後面的意思就不能算數。
    """
    where, kinds = "", ""
    rows = text.split("\n")
    for at, row in enumerate(rows):
        line = row.removesuffix("\r").replace("\t", " ").strip(" ")
        if not line or line[0] in "#;":
            continue
        plain = line.isprintable() and "\ufffd" not in line and len(line) <= _LONGEST
        if plain and (found := _HEADER.fullmatch(line)):
            where = found[1].lower() + ("" if found[2] is None else f".{found[2]}")
            kinds = where.partition(".")[0] + (".*" if "." in where else "")
        elif plain and (found := _SETTING.fullmatch(line)):
            name, value = found[1].lower(), found[2] or (found[3] or "").strip(" ")
            if not _HARMLESS.fullmatch(f"{kinds}.{name} = {value}"):
                yield f"{where}.{name}", value
        else:
            yield from (("", rest) for one in rows[at:] if (rest := one.strip(" \t\r")))
            return


def points_to(
    value: str, root: str, bases: Sequence[tuple[str, ...]]
) -> tuple[list[tuple[str, ...]], bool]:
    """設定的值指到 ``root`` 裡的哪些位置（相對路徑），與有沒有指到看不到的地方。

    整個值與用空白拆開的每一段都看；相對路徑從每一個 ``bases`` 算起，有一個在外面就算看不到。
    """
    inside: list[tuple[str, ...]] = []
    beyond = _PLAIN.fullmatch(value) is None
    for word in dict.fromkeys((value, *value.split())):
        text = _SHELL_DRIVE.sub(r"\1:", word.strip("!'\"").replace("/", "\\"))
        if not text or _ADDRESS.match(text):
            continue
        found = [
            parts_of(place)[len(parts_of(root)) :]
            for place in (ntpath.normpath(ntpath.join(root, *base, text)) for base in bases)
            if is_plain_absolute(place)
            and is_same_or_inside(place, root)
            and not same_path(place, root)
            and not _REWRITTEN.search(place[len(root) :])
        ]
        inside += found
        beyond = beyond or len(found) < len(bases)
    return inside, beyond
