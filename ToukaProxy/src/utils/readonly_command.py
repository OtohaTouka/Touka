r"""只看不改的指令（ADR-0371，C1）：整條指令每一句都只讀專案或開著的技能附的檔（純函式，禁令 18）.

在執行器裡、有人在場的那一輪，這種指令在 Auto 不送審查員（``models/safety.py``）；YOLO 的串接裡
``|`` 後面能用的程式也看這裡（ADR-0379）。判斷寧可誤判成「不算」：不算的照舊交給審查員或跳卡，
算錯了才是放寬。依序：

0. 動態 shell（``dynamic_shell_kind``）一律不算：Auto 下由人或審查員核准（ADR-0375），不能直接放行。
1. 長度 1～``MAX_READONLY_COMMAND_CHARS``、最多 ``MAX_READONLY_STATEMENTS`` 句；看不見的字元與一般
   空白以外的空白一律不算。
2. 原文出現 ``$``、反引號、``< > ( ) { } \ ~ # !``、換行、``\r``，或拿掉 ``&&`` 後還有
   ``&``，不管在不在引號裡都不算（``grep "a>b"`` 交給審查員）。
3. 照 POSIX 拆句（執行器一律是 Linux 的 bash）；每一句的第一個字正好是
   ``READONLY_PROGRAMS`` 裡的名字。
4. 參數只收逐指令列出的名單（不用排除法）。帶值旗標的值預設要過路徑檢查，只有樣式與格式（``-e``、
   ``-name``、``-c``）不用；跟著連結走、會執行程式、會寫檔或永遠不結束的旗標都不在名單裡。
5. 沒加引號的 ``*``、``?`` 只有幾個程式可以有，展開後也不能以 ``-`` 開頭（第一個字元是普通字元，
   或前面有 ``--``）；沒加引號的 ``[`` 一律不算。
6. 路徑不以 ``/`` 開頭、沒有 ``..`` 這一段、沒有磁碟代號；``cd`` 只收一個相對路徑。例外只有這段對話
   開著的技能的資料夾底下（``_in_skill``，ADR-0394）：哪幾個由伺服器給，沒給就沒有例外。
7. 底線（F1～F7）看的是原文，這裡再拿 bash 真的會看到的字看一次：去掉引號、接上 ``cd`` 過的資料夾、
   拆開黏在短旗標上的值（``_touches_floor``；總字數有上限）。讀內容的程式碰到隱藏檔、私鑰與帳密檔、放金鑰的
   資料夾，或萬用字元展開後可能是這些的也不算（``_needs_review``）；沒給路徑就當作讀現在的資料夾
   （``cd .git && rg x``）。
8. 挑檔案的旗標（``rg -g``、``-t``，``grep --include``）只收 ``SOURCE_KINDS`` 的程式碼副檔名與
   ``_SOURCE_TYPES`` 的類型：rg 連比對到的隱藏檔都搜。黏在短旗標後面的 ``=`` 不收（``-f=/x``：
   rg 會拿掉 ``=``）。

不收 ``git``（ADR-0341：repo 設定可能讓 git 執行程式；看 git 用唯讀的 git 工具）。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from itertools import combinations
from typing import Final

from src.utils.command_safety import dynamic_shell_kind
from src.utils.git_command import (
    BLOCKED_COMMIT_NAMES,
    CREDENTIAL_FILE_SUFFIXES,
    PRIVATE_KEY_SUFFIXES,
)
from src.utils.hard_floor import (
    SECRET_FILES,
    SECRET_TAILS,
    classify_shell_paths,
    may_match_secret,
)
from src.utils.hidden_text import has_hidden_characters
from src.utils.repo_paths import folded_name
from src.utils.shell_parse import ShellWord, shell_words

MAX_READONLY_COMMAND_CHARS: Final = 10_000
MAX_READONLY_STATEMENTS: Final = 50  # 一條管線同時開這麼多行程
READONLY_PROGRAMS: Final[frozenset[str]] = frozenset(
    {"ls", "cat", "head", "tail", "wc", "grep", "rg", "find", "pwd", "echo", "stat", "du"}
    | {"which", "diff", "file", "sort", "uniq", "cut", "tr", "cd"}
)
READONLY_COMMANDS: Final = "readonly_commands"  # 政策 environment 與設定檔的開關鍵
SKILL_FOLDERS: Final = "skill_folders"  # 政策 environment 的鍵：開著的技能的資料夾（ADR-0394）
READONLY_COMMAND_REASON: Final = "readonly_command"  # 稽核原因、metadata 鍵、統計碼共用

_RAW_REJECT: Final = frozenset("$`<>(){}\\~#!\n\r")
_EXPLICIT_PATTERN_FLAGS: Final = frozenset({"-e", "-f", "--regexp", "--file"})
# 挑檔案的旗標只收這些副檔名（``*.py``）：rg 連比對到的隱藏檔都搜，所以不收設定與 shell 的
SOURCE_KINDS: Final[frozenset[str]] = frozenset(
    {"py", "js", "jsx", "ts", "tsx", "css", "html", "md", "go", "rs", "rust", "java", "c", "h"}
    | {"cpp"}
)
# rg 的類型是一組樣式，不是一個副檔名：java 還包括 *.properties（設定檔）
_SOURCE_TYPES: Final = SOURCE_KINDS - {"java"}
# ``cat *.X`` 只收這些：``*.bak``、``*.old`` 可能展開成金鑰的備份
_GLOB_KINDS: Final = SOURCE_KINDS | {"txt", "log", "csv"}
_NAMES_ONLY: Final = frozenset({"ls", "du", "stat", "echo", "find", "cd", "pwd"})  # 不讀內容
_LISTS_NAMES: Final = _NAMES_ONLY - {"echo", "cd", "pwd"}  # 技能資料夾本身只給這幾個看
_MAX_CDS: Final = 3  # 每個 cd 成不成功都要看，組合數是 2 的次方
_MAX_FLOOR_CHARS: Final = 40_000  # 再看一次底線時最多交出去幾個字：判斷在事件迴圈裡同步跑
_ECHO_FLAG_RE: Final = re.compile(r"-[neE]+")  # bash 的 echo 只認這幾個，其他 - 開頭的字照印
_LOOKS_BLANK: Final = frozenset({chr(0x2800), chr(0xFE0E), chr(0xFE0F)})
_NUMBER_RE: Final = re.compile(r"[+-]?[0-9]+[bcwkKMGTPE]?")
_LEGACY_COUNT_RE: Final = re.compile(r"-[0-9]+")  # head -20
_DRIVE_RE: Final = re.compile(r"[A-Za-z]:")
# 檔名裡有名單上的金鑰檔名或副檔名（後面加什麼都算，``id_rsa.bak``、``server.key.old``）、名稱.env、
# 主機的 SSH 私鑰；前後接著字母的不算（``keys.py``、``monkey.keys``）
_KEY_COPY_RE: Final = re.compile(
    rf"(?<![a-z0-9])(?:{'|'.join(map(re.escape, BLOCKED_COMMIT_NAMES | SECRET_FILES))}|ssh_host_)"
    rf"|(?:{'|'.join(map(re.escape, (*PRIVATE_KEY_SUFFIXES, *CREDENTIAL_FILE_SUFFIXES)))}|\.env)"
    r"(?![a-z])"
)
# 看上層資料夾才算金鑰的檔名（心跳的 config.json、小幫手的 pairing.json），同樣連備份一起認
_TAIL_COPY_RE: Final = re.compile(
    rf"(?<![a-z0-9])(?:{'|'.join(sorted({re.escape(tail[-1]) for tail in SECRET_TAILS}))})"
)


@dataclass(frozen=True)
class _Spec:
    """一個程式收哪些參數；名單以外的都不算只看不改."""

    flags: frozenset[str] = frozenset()  # 不帶值的旗標（短旗標可以合寫）
    valued: frozenset[str] = frozenset()  # 帶值的旗標（-n 5、-n5、--max-depth=2）
    pattern_values: frozenset[str] = frozenset()  # 值是樣式或格式、不是路徑的
    numeric: frozenset[str] = frozenset()  # 值必須是數字的（可帶 + -）
    file_globs: frozenset[str] = frozenset()  # 值只收「*.程式碼副檔名」的
    file_types: frozenset[str] = frozenset()  # 值只收程式碼類型的
    legacy_count: bool = False  # head／tail 的 -20 寫法
    max_args: int | None = None  # 位置參數上限
    min_args: int = 0
    globs: bool = False  # 可以有沒加引號的萬用字元
    path_args: bool = True  # 位置參數要過路徑檢查
    pattern_first: bool = False  # 第一個位置參數是樣式（沒給 -e、-f 時）
    names_only: bool = False  # 位置參數是程式名，不能有 /（which）
    prints: bool = False  # 不是旗標的字都照印，- 開頭的也是（echo）


@dataclass
class _Reads:
    """解析一句時記下的：會碰的路徑、有沒有用 -e／-f 給樣式（這時第一個位置參數是檔案）.

    ``folders`` 是開著的技能的資料夾（一段一段），``lists`` 是這個程式只列名稱。
    """

    paths: list[ShellWord] = field(default_factory=list)
    explicit: bool = False
    folders: list[list[str]] = field(default_factory=list)
    lists: bool = False


def _set(text: str) -> frozenset[str]:
    return frozenset(text.split())


_GREP_PATTERNS = _set("-e --regexp --exclude --exclude-dir --color --colour")
_GREP_NUMBERS = _set("-m --max-count -A -B -C --after-context --before-context --context")
_RG_PATTERNS = _set("-e --regexp -T --type-not --color")
_RG_NUMBERS = _set("-m --max-count -A -B -C --after-context --before-context --context")
_SPECS: Final[dict[str, _Spec]] = {
    "ls": _Spec(
        flags=_set(
            "-a -A -l -h -R -1 -d -F -r -t -S -s -i -n -g -o -G -p -x -C -m -Q -U -X -v -c -u "
            "--all --almost-all --human-readable --recursive --reverse --size --classify "
            "--directory --inode --numeric-uid-gid --no-group --literal --quote-name "
            "--group-directories-first"
        ),
        valued=_set("--sort --color -I --ignore -w --width"),
        pattern_values=_set("--sort --color -I --ignore"),
        numeric=_set("-w --width"),
        globs=True,
    ),
    "cat": _Spec(
        flags=_set(
            "-n -b -A -E -T -v -s -e -t --number --number-nonblank --show-all --show-ends "
            "--show-tabs --squeeze-blank --show-nonprinting"
        ),
        globs=True,
    ),
    "head": _Spec(
        flags=_set("-q -v -z --quiet --silent --verbose"),
        valued=_set("-n -c --lines --bytes"),
        numeric=_set("-n -c --lines --bytes"),
        legacy_count=True,
        globs=True,
    ),
    "tail": _Spec(
        flags=_set("-q -v -z --quiet --silent --verbose"),
        valued=_set("-n -c --lines --bytes"),
        numeric=_set("-n -c --lines --bytes"),
        legacy_count=True,
    ),
    "wc": _Spec(
        flags=_set("-l -w -c -m -L --lines --words --bytes --chars --max-line-length"),
        globs=True,
    ),
    "grep": _Spec(
        flags=_set(
            "-n -i -v -c -l -L -h -H -o -q -s -w -x -r -E -F -G -P -a -I -z "
            "--line-number --ignore-case --invert-match --count --files-with-matches "
            "--files-without-match --no-filename --with-filename --only-matching --quiet "
            "--silent --no-messages --word-regexp --line-regexp --recursive "
            "--extended-regexp --fixed-strings --basic-regexp --perl-regexp --text"
        ),
        valued=_GREP_PATTERNS | _GREP_NUMBERS | _set("-f --file --exclude-from --include"),
        pattern_values=_GREP_PATTERNS,
        file_globs=_set("--include"),
        numeric=_GREP_NUMBERS,
        globs=True,
        pattern_first=True,
    ),
    "rg": _Spec(
        flags=_set(
            "-n -N -i -S -s -v -c -l -w -x -F -U -o -q -H -P --line-number --no-line-number "
            "--ignore-case --smart-case --case-sensitive --invert-match --count "
            "--files-with-matches --files-without-match --word-regexp --line-regexp "
            "--fixed-strings --multiline --only-matching --quiet --with-filename --no-heading "
            "--heading --vimgrep --json --pcre2"
        ),
        valued=_RG_PATTERNS
        | _RG_NUMBERS
        | _set("--max-depth -f --file -g --glob --iglob -t --type"),
        pattern_values=_RG_PATTERNS,
        file_globs=_set("-g --glob --iglob"),
        file_types=_set("-t --type"),
        numeric=_RG_NUMBERS | _set("--max-depth"),
        pattern_first=True,
    ),
    "pwd": _Spec(max_args=0),
    "echo": _Spec(flags=_set("-n -e -E"), globs=True, path_args=False, prints=True),
    "stat": _Spec(
        flags=_set("-t -f --terse --file-system"),
        valued=_set("-c --format --printf"),
        pattern_values=_set("-c --format --printf"),
        globs=True,
    ),
    "du": _Spec(
        flags=_set(
            "-s -h -a -c -k -m -b -x --summarize --human-readable --all --total "
            "--one-file-system --apparent-size"
        ),
        valued=_set("-d --max-depth --exclude -X --exclude-from -t --threshold"),
        pattern_values=_set("--exclude"),
        numeric=_set("-d --max-depth -t --threshold"),
        globs=True,
    ),
    "which": _Spec(flags=_set("-a"), path_args=False, names_only=True),
    "diff": _Spec(
        flags=_set(
            "-u -q -w -b -B -i -y -s -a -c --brief "
            "--ignore-all-space --ignore-space-change --ignore-blank-lines --ignore-case "
            "--side-by-side --report-identical-files --text"
        ),
        valued=_set("-U --unified -x --exclude -X --exclude-from --color"),
        pattern_values=_set("-x --exclude --color"),
        numeric=_set("-U --unified"),
        max_args=2,
    ),
    "file": _Spec(flags=_set("-b -i -h -k --mime --mime-type --brief --no-dereference")),
    "sort": _Spec(
        flags=_set(
            "-n -r -u -f -b -d -g -h -M -V -s -c -C -z --numeric-sort --reverse --unique "
            "--ignore-case --ignore-leading-blanks --general-numeric-sort --human-numeric-sort "
            "--month-sort --version-sort --stable --check"
        ),
        valued=_set("-k --key -t --field-separator"),
        pattern_values=_set("-k --key -t --field-separator"),
    ),
    "uniq": _Spec(
        flags=_set("-c -d -u -i --count --repeated --unique --ignore-case"),
        valued=_set("-f -s -w --skip-fields --skip-chars --check-chars"),
        numeric=_set("-f -s -w --skip-fields --skip-chars --check-chars"),
        max_args=1,  # 第二個參數是寫出去的檔
    ),
    "cut": _Spec(
        flags=_set("-s --only-delimited --complement"),
        valued=_set("-d -f -c -b --delimiter --fields --characters --bytes --output-delimiter"),
        pattern_values=_set(
            "-d -f -c -b --delimiter --fields --characters --bytes --output-delimiter"
        ),
    ),
    "tr": _Spec(
        flags=_set("-d -s -c -C -t --delete --squeeze-repeats --complement --truncate-set1"),
        max_args=2,
        path_args=False,
    ),
    "cd": _Spec(max_args=1, min_args=1),
}

# find 的述詞：起點寫在前面，之後只收這些（-exec、-delete、-fprint*、-L 都不在裡面）
_FIND_SWITCHES: Final = _set("-print -print0 -empty -not -o -a")
_FIND_PATTERNS: Final = _set("-name -iname -path -ipath -regex -iregex -type")
_FIND_NUMBERS: Final = _set("-maxdepth -mindepth -size -mtime")
_FIND_PATHS: Final = _set("-newer")


def is_readonly_command(command: str, skill_folders: object = ()) -> bool:
    """整條指令每一句都只看不改（見模組說明）；拆不了或有任何疑問都回 False.

    ``skill_folders``：伺服器給的 ``SKILL_FOLDERS``；沒給或看不懂時只有專案裡的檔算。
    """
    # 長度先看：動態 shell 的比對對很長的指令是平方時間
    if not _raw_ok(command) or dynamic_shell_kind(command) is not None:
        return False
    folders = _folder_parts(skill_folders)
    parsed = [(words, _statement_reads(words, folders)) for words in shell_words(command) or []]
    if len(parsed) > MAX_READONLY_STATEMENTS:
        return False
    checked = [(words, paths) for words, paths in parsed if paths is not None]
    return bool(parsed) and len(checked) == len(parsed) and not _touches_floor(checked)


def _raw_ok(command: str) -> bool:
    if not 1 <= len(command) <= MAX_READONLY_COMMAND_CHARS:
        return False
    if has_hidden_characters(command, allowed="\t", ignorable=True):
        return False
    if any(_looks_blank(ch) or ch in _RAW_REJECT for ch in command):
        return False
    return "&" not in command.replace("&&", "")


def _looks_blank(ch: str) -> bool:
    """一般空白以外、看起來像空白的字（不換行空白、全形空白、點字空白、表情選擇符）."""
    return ch in _LOOKS_BLANK or (ch != " " and unicodedata.category(ch) == "Zs")


def _folder_parts(folders: object) -> list[list[str]]:
    """只收 tuple 裡以 ``/`` 開頭、至少兩段的字串；其他的不算，寫錯時照舊送審，不會全部放行."""
    given = folders if isinstance(folders, tuple) else ()
    split = [folder.split("/") for folder in given if isinstance(folder, str)]
    return [parts for parts in split if not parts[0] and len(parts) > 2]


def _statement_reads(words: list[ShellWord], folders: list[list[str]]) -> list[ShellWord] | None:
    """這一句會碰的路徑；不是只看不改就回 None."""
    program = words[0]
    if program.globbed or program.bracket or program.text not in READONLY_PROGRAMS:
        return None
    reads = _Reads(folders=folders, lists=program.text in _LISTS_NAMES)
    if program.text == "find":
        return reads.paths if _find_ok(words[1:], reads) else None
    return reads.paths if _args_ok(_SPECS[program.text], words[1:], reads) else None


def _touches_floor(parsed: list[tuple[list[ShellWord], list[ShellWord]]]) -> bool:
    """去引號、接上 ``cd`` 之後（bash 真的會看到的字）碰不碰底線 F1～F7，或讀到不免審的檔.

    ``cd`` 不一定成功，在管線裡也只影響那一段，所以每一種「哪幾個成功」都看；太多或太長就當作碰到。
    F8 不看：每一句的程式都在名單裡，沒有 git。
    """
    moves = [paths[0].text for words, paths in parsed if words[0].text == "cd"]
    joins = sum(1 + len(paths) for _words, paths in parsed)  # 每個 cd 的路徑接幾次
    plain = sum(len(w.text) + 1 for words, paths in parsed for w in (*words, *paths))
    longest = plain + joins + sum(len(move) + 1 for move in moves) * joins
    if len(moves) > _MAX_CDS or longest * 2 ** len(moves) > _MAX_FLOOR_CHARS:
        return True
    for chosen in (c for size in range(len(moves) + 1) for c in combinations(moves, size)):
        base = "".join(f"{move}/" for move in chosen)
        lines = [
            " ".join([*(w.text for w in words), base, *(base + p.text for p in paths)])
            for words, paths in parsed
        ]
        if classify_shell_paths("\n".join(lines)) is not None:
            return True
        reads = (p for words, paths in parsed if words[0].text not in _NAMES_ONLY for p in paths)
        if any(_needs_review(base + p.text) for p in reads):
            return True
    return False


def _needs_review(path: str) -> bool:
    """讀內容時不免審的路徑：隱藏檔與隱藏資料夾、私鑰與帳密檔名、金鑰檔，或萬用字元可能展開成這些."""
    parts = path.split("/")
    name = folded_name(parts[-1])
    copied = _TAIL_COPY_RE.search(name)
    return (
        any(part.startswith(".") and part != "." for part in parts)
        or _KEY_COPY_RE.search(name) is not None
        or may_match_secret(parts)
        or (copied is not None and may_match_secret([*parts[:-1], copied[0]]))
        or (("*" in name or "?" in name) and name.rpartition(".")[2] not in _GLOB_KINDS)
    )


def _args_ok(spec: _Spec, words: list[ShellWord], reads: _Reads) -> bool:
    positional: list[tuple[ShellWord, bool]] = []
    pending: str | None = None  # 下一個字是這個旗標的值
    dashdash = False
    for word in words:
        if word.bracket:
            return False
        if pending is not None:
            if not _value_ok(spec, pending, word, reads):
                return False
            pending = None
        elif dashdash or not word.text.startswith("-") or word.text == "-":
            positional.append((word, dashdash))
        elif word.text == "--":
            dashdash = True
        elif spec.prints and _ECHO_FLAG_RE.fullmatch(word.text) is None:
            positional.append((word, False))
        else:
            flag = _flag_ok(spec, word, reads)
            if flag is False:
                return False
            pending = flag if isinstance(flag, str) else None
    return pending is None and _positional_ok(spec, positional, reads)


def _flag_ok(spec: _Spec, word: ShellWord, reads: _Reads) -> bool | str:
    """旗標收不收：False＝不收；True＝收了；字串＝收了、值在下一個字（字串是旗標名）."""
    text = word.text
    if text.startswith("--"):
        # 長旗標的值只收 --x=值：--color 這種可有可無的值，後面的字其實是檔案
        name, equals, value = text.partition("=")
        # --include=*.py 展開出來的每個檔名也是 --include= 開頭、.py 結尾；其他旗標不收萬用字元
        if word.globbed and name not in spec.file_globs:
            return False
        if not equals:
            return name in spec.flags
        return name in spec.valued and _value_ok(spec, name, _plain(value), reads)
    if word.globbed:
        return False
    if spec.legacy_count and _LEGACY_COUNT_RE.fullmatch(text):
        return True
    for index, char in enumerate(text[1:], start=1):
        flag = f"-{char}"
        if flag in spec.flags:
            continue
        if flag not in spec.valued:
            return False
        rest = text[index + 1 :]
        if rest.startswith("="):  # rg 會拿掉這個 =，打開的就不是我們檢查的那個路徑
            return False
        return _value_ok(spec, flag, _plain(rest), reads) if rest else flag
    return True


def _plain(text: str) -> ShellWord:
    return ShellWord(text, globbed=False, bracket=False)


def _value_ok(spec: _Spec, flag: str, word: ShellWord, reads: _Reads) -> bool:
    if word.globbed or word.bracket:
        return False
    reads.explicit = reads.explicit or flag in _EXPLICIT_PATTERN_FLAGS
    if flag in spec.numeric:
        return _NUMBER_RE.fullmatch(word.text) is not None
    if flag in spec.file_globs:
        return word.text[:2] == "*." and word.text[2:] in SOURCE_KINDS
    if flag in spec.file_types:
        return word.text in _SOURCE_TYPES
    return flag in spec.pattern_values or _path_ok(word, reads)


def _positional_ok(spec: _Spec, positional: list[tuple[ShellWord, bool]], reads: _Reads) -> bool:
    count = len(positional)
    if count < spec.min_args or (spec.max_args is not None and count > spec.max_args):
        return False
    named = False
    for index, (word, after_dashdash) in enumerate(positional):
        if word.globbed and not (spec.globs and _glob_ok(word, after_dashdash=after_dashdash)):
            return False
        if spec.pattern_first and index == 0 and not reads.explicit:
            if word.globbed:
                return False
            continue
        if spec.names_only and ("/" in word.text or not word.text):
            return False
        if spec.legacy_count and word.text.startswith("+"):  # tail 的舊寫法 +1f：永遠不結束
            return False
        # echo 的字不是路徑，但沒加引號的萬用字元會把那裡的檔名列出來
        if (spec.path_args or word.globbed) and not _path_ok(word, reads):
            return False
        named = True
    if spec.path_args and not named:  # rg、grep -r 沒給路徑就搜現在的資料夾；讀標準輸入的也照這樣算
        reads.paths.append(_plain("."))
    return True


def _glob_ok(word: ShellWord, *, after_dashdash: bool) -> bool:
    """展開後不能以 - 開頭；以 . 開頭又帶萬用字元的一段不收（``.*`` 可能展開成 ``..``）."""
    if not after_dashdash and word.text[:1] in {"-", "*", "?"}:
        return False
    return not any(
        part.startswith(".") and ("*" in part or "?" in part) for part in word.text.split("/")
    )


def _path_ok(word: ShellWord, reads: _Reads) -> bool:
    """專案裡的相對路徑：不以 / 或 - 開頭、沒有 .. 這一段、沒有磁碟代號、不是空字串；合格就記下."""
    token = word.text
    reads.paths.append(word)
    if _in_skill(token, reads):
        return True
    if not token or token.startswith(("/", "-")) or _DRIVE_RE.match(token):
        return False
    return ".." not in token.split("/")


def _in_skill(token: str, reads: _Reads) -> bool:
    """開著的技能的資料夾底下，而且底下沒有點開頭的一段（``..`` 也是）；逐段比、分大小寫.

    那裡有 Touka 自己的設定檔，所以比專案嚴：不分程式與旗標，整個資料夾也只給列名稱的程式。
    """
    if not token.startswith("/"):
        return False
    parts = ["", *(part for part in token.split("/") if part not in {"", "."})]
    for folder in reads.folders:
        if parts[: len(folder)] == folder:
            inside = parts[len(folder) :]
            hidden = any(part.startswith(".") for part in inside)
            return not hidden and (bool(inside) or reads.lists)
    return False


def _find_ok(words: list[ShellWord], reads: _Reads) -> bool:
    """find：起點（相對路徑）寫在述詞之前，之後只收名單上的述詞與它們的值."""
    index = 0
    while index < len(words) and not words[index].text.startswith("-"):
        start = words[index]
        if start.globbed or start.bracket or not _path_ok(start, reads):
            return False
        index += 1
    while index < len(words):
        name = words[index].text
        if name in _FIND_SWITCHES:
            index += 1
            continue
        if index + 1 >= len(words):
            return False
        value = words[index + 1]
        if value.globbed or value.bracket or not _find_value_ok(name, value, reads):
            return False
        index += 2
    return True


def _find_value_ok(name: str, value: ShellWord, reads: _Reads) -> bool:
    if name in _FIND_PATTERNS:
        return True
    if name in _FIND_NUMBERS:
        return _NUMBER_RE.fullmatch(value.text) is not None
    return name in _FIND_PATHS and _path_ok(value, reads)
