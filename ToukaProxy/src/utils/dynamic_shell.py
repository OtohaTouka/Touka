r"""Auto 的動態 shell：寫成平常的樣子再判（ADR-0375，C2；純函式，禁令 18）.

動態 shell（寫檔的 ``>``、heredoc、變數）在 Auto 只有人能核准，因為看到的字和跑的不一定一樣。這裡把
值代進去、去掉引號，寫出所有可能的**平常寫法**；``models/safety.py`` 拿今天的底線與黑名單判每一種，
全部過了才改交審查員。平常寫法今天就交審查員的（``curl … | bash``）這裡不另外擋：那是底線的事。

讀法要和 bash 一模一樣：**認得的才算**，其他一律 ``None``。不共用 ``shell_parse``：那邊看不懂時盡量
多看到，這裡看不懂就停。

``chain_forms`` 用同一套讀法看 YOLO 的串接（ADR-0379，C5）：拆成一句一句分開下要做一樣的事，政策再判
整條與每一句單獨下的平常寫法。
"""

from __future__ import annotations

import math
import posixpath
import re
import shlex
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from itertools import chain, pairwise, product
from typing import Final, NamedTuple

from src.utils.card_text import problems
from src.utils.command_safety import dynamic_shell_kind, has_chaining_metacharacters
from src.utils.git_command import GIT_COMMAND_WORDS
from src.utils.hard_floor import DELETE_WORDS, MOVE_WORDS, PROGRAM_STARTERS, REMOVE_CALL_RE
from src.utils.readonly_command import is_readonly_command

DYNAMIC_SHELL_REVIEW: Final = "dynamic_shell_review"  # 政策 environment 與設定檔的開關鍵
YOLO_CHAINS: Final = "yolo_chains"  # 同上；也是放行的原因（ADR-0379）
MAX_DYNAMIC_COMMAND_CHARS: Final = 8_000  # 含 heredoc 內文
MAX_PLAIN_FORMS: Final = 32  # 幾組值；也是一個變數的值、``cd`` 可能停在的資料夾的上限
MAX_PLAIN_CHARS: Final = 12_000  # 全部寫法合計：判斷是同步的，底線看長的很慢
MAX_CHAIN_FORMS: Final = 100  # 串接的寫法，每一種都要判一次
MAX_GLOB_CHARS: Final = 255  # 檔名最長 255；一長串沒收尾的 ``[`` 比對要好幾秒

_NAME: Final = r"[A-Za-z_][A-Za-z0-9_]*+"
_VARIABLE: Final = rf"\$(?:{_NAME}|\{{{_NAME}\}}|[!?])"
_PATH: Final = r"(?![/-]|(?:[^\s'\"]*/)?\.\.(?![\w@%+=,.-]))[\w@%+=,./-]+"  # 專案裡字面的相對路徑
_END: Final = r"(?=[\s;&|]|\Z)"
_TOKEN_RE: Final = re.compile(
    r"(?P<blank>[ \t](?:[ \t]|\\\n)*)"
    rf"|(?P<heredoc><<[ \t]*(?P<q1>['\"])(?P<end>[\w.-]+)(?P=q1){_END})"
    rf"|(?P<redirect>[0-9]?>&[0-9-]{_END}"
    rf"|(?P<sign>&>>?|[0-9]?>>?|<)[ \t]*(?P<q2>['\"]?)(?P<target>/dev/null|{_PATH})(?P=q2){_END})"
    r"|(?P<operator>&&|\|\||;(?!;)|\|(?!&)|&(?!>)|\n)"
    rf"|(?P<variable>{_VARIABLE})"
    r"|'(?P<single>[^']*)'"
    rf"|\"(?P<double>(?:[^\"\\$`]|\\[^\n$`]|{_VARIABLE})*+)\""
    r"|(?P<comment>#[^\n]*)"
    r"|(?P<plain>[\w./:=@%+,*?^!\[\]#-]+)"
)
_ASSIGN_RE: Final = re.compile(rf"({_NAME})=(.*)", re.DOTALL)
_COMMAND_RE: Final = re.compile(r"[\w.+/-]+|[:\[]")
_UNSPLIT_RE: Final = re.compile(r"[\w@%+=:,./-]*")  # 沒加引號也不會拆開、不會展開的值
_WORD_END_RE: Final = re.compile(r"[^\w./-]+")  # 引號裡的程式碼也拆成字
# 底線算成刪除、搬走或清空的；另有 ``git clean``
_REMOVES: Final = DELETE_WORDS | MOVE_WORDS | {"rsync", "robocopy", "-delete"}
_BARE_RE: Final = re.compile(r"[\w@%+=:,./*?\[\]^-]+")  # 重寫時不加引號；萬用字元讓底線看到


def _set(text: str) -> frozenset[str]:
    return frozenset(text.split())


_HEADS: Final = _set("if then elif else fi while until do done !")
_BUILTINS: Final = _set("echo printf test [ : true false kill wait cd pwd exit break continue set")
_SET_RE: Final = re.compile(r"set(?: -[eux]+)*(?: -[eux]*o pipefail)?")  # 只會少跑，不改變讀法
# 其他內建指令與關鍵字：會改值、換資料夾或改變之後怎麼讀（測試和真的 bash 核對有沒有漏）
_UNREAD: Final = _HEADS | _set(
    ". alias bg bind builtin caller command compgen complete compopt coproc declare dirs disown "
    "enable eval exec export fc fg getopts hash help history jobs let local logout mapfile popd "
    "pushd read readarray readonly return shift shopt source suspend times trap type typeset "
    "ulimit umask unalias unset case esac for function in select time [[ ]] { }"
)
# 會改別的變數：printf -v、printf %n、wait -p；test -v 的註標當算術算
_CHANGES_RE: Final = re.compile(
    r"(?s)(?:printf|wait)\0-|(?:test|\[)\0(?:.*\0)?-[vR]\0"
    r"|printf\0[^\0]*%[-+ #'0-9.*]*[hjlLtz]*n"
)
# bash 自己給值，或會改變 bash 怎麼讀的：不能用，也只能寫在別的程式前面（``LC_ALL=C sort``）。
# ``RANDOM=IFS=1`` 真的會設 IFS；測試和真的 bash（compgen -v）核對
_BASH_NAMES_RE: Final = re.compile(
    r"_|IFS|PPID|(?:OLD)?PWD|CDPATH|GLOB\w*|EXECIGNORE|POSIXLY_CORRECT|S?RANDOM|SECONDS|LINENO"
    r"|E?UID|REPLY|GROUPS|DIRSTACK|PIPESTATUS|MAPFILE|COPROC(?:_PID)?|LINES|COLUMNS|PS\d|TMOUT"
    r"|TIMEFORMAT|(?:HOST|MACH|OS)TYPE|HOST(?:NAME|FILE)|SHELL(?:OPTS)?|SHLVL|OPT(?:IND|ARG|ERR)"
    r"|LANG(?:UAGE)?|FUNC(?:NAME|NEST)|EPOCH(?:REALTIME|SECONDS)|COMPREPLY|(?:BASH|COMP_|HIST|LC_)\w*"
)
# 執行器給值：可以設，不能用（不一定是這條指令設的那個值）；測試和執行器的環境變數名單核對
_GIVEN_RE: Final = re.compile(
    r"PATH|HOME|TMP(?:DIR)?|TEMP|TZ|TERM|NO_COLOR|(?:PYTHON|XDG_|GIT_|PIP_|PYTEST_|UV_|TOUKA_)\w*"
)
# $? 是任何結束代碼，$! 是空的或任何行程編號（不會是 1）：今天的規則只特別看 1 和 9。
# 黏著字母或數字就代表不了（``python$?`` 可能是 python3），不收；``\0`` 是還沒代進去的數字
_NUMBERS: Final = {"?": ("1", "9"), "!": ("", "9")}
_GLUED_RE: Final = re.compile(r"[A-Za-z0-9]\0|\0[A-Za-z0-9\0]")
_STILL: Final = _set("mkdir printf test sleep wait true false exit set")
# 別的程式正開著的檔與管線：同一條裡還在跑，別句拿得到；等前一句跑完再下就沒有這件事
_OPEN_RE: Final = re.compile(
    r"/proc(?![\w.-])|/dev/(?:[\w.-]*/)*(?:fd|std(?:in|out|err))(?![\w.-])"
)
_OPEN_NAMES: Final = ("proc", "dev", "fd", "stdin", "stdout", "stderr")
_WORD_START_RE: Final = re.compile(r"(?:(?<![\w.*?\[\]%+/~-])|(?<=\s-\w))(?=[\w.*?\[%+])")


class _Unclear(Exception):
    """看不懂（只在這個模組裡用）."""


class _Part(NamedTuple):
    text: str  # 字面，或變數名
    variable: bool = False
    quoted: bool = False


_Word = list[_Part]
_Set = tuple[str, tuple[str, ...], bool]  # 變數名、可能的值、裡面有沒有 $?、$!


@dataclass
class _Statement:
    joiner: str = ""  # 和前一句中間的符號
    words: list[_Word] = field(default_factory=list)
    redirects: list[tuple[str, str]] = field(default_factory=list)
    redirect_at: float = math.inf  # 第一個重導向前面有幾個字
    body: str = ""  # heredoc 內文
    raw: str = ""  # 原文，不含接續符號與註解
    signs: set[str | None] = field(default_factory=set)  # 變數，與引號、內文裡的 ``$``、``>``
    writes: bool = False
    before: list[str] = field(default_factory=list)  # 寫好的保留字與賦值
    after: list[str] = field(default_factory=list)  # 寫好的內文與重導向


# 一條管線的每一段：那一句、代完值的字、會展開的程式名
_Pipe = list[tuple[_Statement, list[str], set[str]]]


def plain_forms(command: str) -> list[str] | None:
    """這條指令所有可能的平常寫法；``None``＝看不懂，照舊只有人能核准.

    第一段是每一組值的整條（值代完、引號只留必要的、寫入的檔接上 ``cd`` 到的資料夾）接在一起：前後
    兩句、迴圈的前後兩圈可以用到不同時候的值。後面每一組值再各寫一次只有字的（沒有引號、賦值與重
    導向）：黑名單有的規則只比開頭或結尾。
    """
    try:
        return _plain_forms(command)
    except _Unclear:
        return None


def chain_forms(command: str) -> list[str] | None:
    """YOLO 的串接：整條與每一句單獨下的平常寫法；``None``＝不等於一句一句下，照舊擋（ADR-0379）."""
    try:
        _need(has_chaining_metacharacters(command))
        command = re.sub(r"(?<=HEAD)~(?=\d)", "^", command)  # 字中間的 ~ 只是字
        return [*_plain_forms(command), *_each_alone(_split(command)[0])]
    except _Unclear:
        return None


def _each_alone(statements: list[_Statement]) -> list[str]:
    # 狀態只有 ``cd``：之後的每一句接上每個可能的資料夾。不收 ``ln``：之後的路徑不是看到的那個
    folders, forms = [""], dict[str, None]()
    for now in statements:
        raw, places, _values = now.raw.strip(), folders[1:], _read(now, folders)
        _need(now.words and not _HEADS & {*now.before} and _literal(now.words[0])[-2:] != "ln")
        alone = now.joiner != "|" and "<" not in raw and not has_chaining_metacharacters(raw)
        _need(alone or _only_looks(now))
        own = _plain_forms(raw)  # 只有這一句：別句設的變數在這裡沒有值
        _need(not any(map(_OPEN_RE.search, (raw, *own))) and not any(map(_may_be_open, now.words)))
        forms |= dict.fromkeys(s for f in (raw, *own) for s in (f, f.replace("HEAD^", "HEAD~")))
        for at, line in product(places, own[1:]):  # . ＝沒寫路徑時讀的地方；第二種給 ``^rm prod/``
            head, _space, rest = line.partition(" ")
            forms[line + _WORD_START_RE.sub(f"./{at}/", f" {rest} . {raw}")] = None
            forms[f"{line if head == 'git' else head} {_WORD_START_RE.sub(f'{at}/', rest)}"] = None
        _need(len(forms) <= MAX_CHAIN_FORMS and sum(map(len, forms)) <= MAX_PLAIN_CHARS)
    return [*forms]


def _may_be_open(word: _Word) -> bool:
    """從 ``/`` 開始或往上走的萬用字元，可能比到 ``_OPEN_RE`` 那些（變數可能是空的）."""
    path = re.sub(r"\[[^/]*", "*", "".join(p.text for p in word if not p.variable))
    away = _has_glob(word) and (path[:1] == "/" or ".." in path)
    globs = [part for part in path.split("/") if re.search(r"[*?]", part)]
    return away and any(fnmatchcase(name, glob) for glob in globs for name in _OPEN_NAMES)


def _only_looks(now: _Statement) -> bool:
    """放在 ``|`` 後面也不會跑、不會刪它讀到的：C1 的只看不改、``_STILL``、``tee``."""
    argv = [*map(_literal, now.words)]  # 有變數就不收：``$!`` 可能是空的，後面那半就變成選項
    tee = argv[0] == "tee" and all(w == "-a" or re.fullmatch(_PATH, w) for w in argv[1:])
    plain = re.sub(r"[$`<>(){}\\~#!]", "x", shlex.join(argv))  # 引號裡的這些只是字
    looks = tee or argv[0] in _STILL or is_readonly_command(plain)
    return looks and not now.before and not any(map(_has_glob, now.words))


def _need(ok: object) -> None:
    if not ok:
        raise _Unclear


def _plain_forms(command: str) -> list[str]:
    _need(len(command) <= MAX_DYNAMIC_COMMAND_CHARS)
    _need(dynamic_shell_kind(command) != "eval" and not problems(command, executed=True))
    statements, outside = _split(command)
    _need(_nothing_runs_inside(outside))
    values: dict[str, set[str]] = {}
    numbers = set(_NUMBERS)
    folders, certain, flows = [""], True, False
    for now, following in pairwise([*statements, _Statement()]):
        found = _read(now, folders)
        inside = {"for", *_HEADS} & {*now.before}
        flows |= bool(now.joiner == "|" and inside)
        flows |= bool(following.joiner == "|" and inside & {"fi", "done"})
        # 開頭一連串的賦值一定執行到（中間的 set、cd 用不到變數）；其他的值也可能是空的
        # （``A=1 && B=2 &`` 兩個都在背景）
        idle = not now.words or (not found and _bare(now.words[0]) in {"set", "cd"})
        certain = certain and now.redirect_at == math.inf and following.joiner in {"", ";", "\n"}
        certain = certain and idle and not inside
        for name, choices, number in found:
            numbers |= {name} if number else set()
            if not (_BASH_NAMES_RE.fullmatch(name) or _GIVEN_RE.fullmatch(name)):
                values.setdefault(name, set() if certain else {""}).update(choices)
    _need(len(folders) == 1 or not any({"for", "while", "until"} & {*s.before} for s in statements))
    # 管線流進或流出 if、for、while：看不出內文給了裡面的誰
    _need(not (flows and any(s.body.strip() for s in statements)))
    names = {part.text for s in statements for word in s.words for part in word if part.variable}
    used = {name: _NUMBERS.get(name) or sorted(values.get(name, ())) for name in sorted(names)}
    _need(0 < math.prod(map(len, used.values())) <= MAX_PLAIN_FORMS)  # 沒設過的變數沒有值：0 種
    picks = [dict(zip(used, pick, strict=True)) for pick in product(*used.values())]
    limit = MAX_PLAIN_CHARS // len(picks)
    written = [_write(statements, pick, numbers, limit) for pick in picks]
    texts, words = zip(*written, strict=True)
    forms = ["\n".join(texts), *words]
    _need(sum(map(len, forms)) <= MAX_PLAIN_CHARS)
    return forms


def _split(command: str) -> tuple[list[_Statement], str]:
    """從頭一個接一個比，比不到就停；回（每一句, heredoc 內文以外的原文）."""
    statements, outside, at = [_Statement()], [""], 0
    word: _Word | None = None  # 正在拼的字
    closing, fed = "", statements[0]  # 換行後要找的 heredoc 結尾行、內文給誰
    while at < len(command):
        token = _TOKEN_RE.match(command, at)
        if token is None:
            raise _Unclear
        kind, now, at = token.lastgroup or "", statements[-1], token.end()
        outside.append(token[0])
        _need(kind == "operator" or not (closing and "\n" in token[0]))
        now.raw += {"operator": "", "comment": "", "blank": " "}.get(kind, token[0])
        if kind in {"variable", "single", "double", "plain"}:
            if word is None:
                word = []
                now.words.append(word)
            word += _pieces(kind, token[kind])
            continue
        # ``hi>f`` 只有一種讀法；``12>f``、``"a"1>f`` 不是，數字、引號與變數後面都不收
        glued = _bare(word[-1:]) if word and kind == "redirect" else ""
        _need(word is None or kind in {"blank", "operator"} or not glued[-1:].isdigit() and glued)
        word = None
        if kind in {"redirect", "heredoc"}:
            now.redirect_at = min(now.redirect_at, len(now.words))
        if kind == "redirect" and token["target"]:
            now.redirects.append((token["sign"], token["target"]))
        elif kind == "redirect":  # ``2>&1``
            now.after.append(token[0])
        elif kind == "heredoc":
            _need(not closing)
            closing, fed = token["end"], now
        elif kind == "operator":
            if token[0] == "\n" and closing:
                close = re.compile(rf"(?m)^{re.escape(closing)}$").search(command, at)
                if close is None:
                    raise _Unclear
                fed.body, at, closing = command[at : close.start()], close.end(), ""
            if now.words or now.redirect_at == 0:
                statements.append(_Statement(token[0]))
            else:
                _need(token[0] == "\n")
    _need(not closing)
    return [s for s in statements if s.words or s.redirect_at == 0], "".join(outside)


def _pieces(kind: str, text: str) -> _Word:
    quoted = kind in {"single", "double"}
    if kind in {"single", "plain"}:
        return [_Part(text, quoted=quoted)]
    return [  # 單數位置是變數
        _Part(piece.strip("${}"), variable=True, quoted=quoted)
        if index % 2
        else _Part(re.sub(r"\\([\"\\])", r"\1", piece), quoted=quoted)
        for index, piece in enumerate(re.split(f"({_VARIABLE})", text))
    ]


def _read(now: _Statement, folders: list[str]) -> list[_Set]:
    """把這一句分成保留字、賦值與指令，檢查寫法，``cd`` 記進 ``folders``；回設了哪些值."""
    words, found = now.words, list[_Set]()
    # 引號裡的 ``$X``、``>`` 交給另一個 shell 又會是變數、寫檔
    scripts = ["".join("$" * part.variable + part.text for part in word) for word in words]
    now.signs = {*map(dynamic_shell_kind, [*scripts, now.body])} - {None}
    while words and (head := _bare(words[0])) in _HEADS:
        now.before.append(head)
        words = words[1:]
    if words and _bare(words[0]) == "for":
        _need(len(words) > 2 and re.fullmatch(_NAME, _bare(words[1])) and _bare(words[2]) == "in")
        _need(now.redirect_at == math.inf and not any(map(_has_glob, words[3:])))
        choices = tuple(text for word in words[3:] for text in _all_texts(word))
        found = [(_bare(words[1]), choices, any(map(_has_variable, words[3:])))]
        now.before += ["for", _bare(words[1]), "in", *map(_quote, choices)]
        words = []
    exported = words[1:] if words and _bare(words[0]) == "export" else []
    words = exported or words
    while words and (pair := _assignment(words[0])):
        found.append(pair)
        now.before += [f"{pair[0]}={_quote(value)}" for value in pair[1]]
        words = words[1:]
    _need(not (exported and words))
    # 重導向後面的保留字與賦值是別的意思
    _need(now.redirect_at >= len(now.words) - len(words) + bool(words))
    now.words = words
    command = _literal(words[0]) if words else ""
    _need(not words or (_COMMAND_RE.fullmatch(command) and command not in _UNREAD))
    if command in {"", *_BUILTINS}:
        _need(not any(_BASH_NAMES_RE.fullmatch(name) for name, *_rest in found))
    _need(command != "set" or _SET_RE.fullmatch(" ".join(map(_literal, words))))
    _need(command not in {"printf", "wait", "test", "["} or not any(map(_has_glob, words[1:])))
    now.writes = any(sign != "<" and target != "/dev/null" for sign, target in now.redirects)
    if body := now.body.rstrip("\n"):  # 結尾的換行與前面的 ``2>&1`` 會讓底線把內文和指令拆開看
        _need(not {"fi", "done"} & {*now.before})  # 讀內文的是裡面的指令：``if xargs rm; … fi``
        now.after.insert(0, f"-c {shlex.quote(body)}")
    _need(sum(map(len, folders)) * len(now.redirects) <= MAX_PLAIN_CHARS)
    for sign, target in now.redirects:  # join：``/dev/null`` 前面的資料夾不算
        paths = (posixpath.normpath(posixpath.join(folder, target)) for folder in folders)
        # ``&>`` 的 & 會被底線當成斷句
        now.after += [f"{sign.lstrip('&')} {path}" for path in dict.fromkeys(paths)]
    if command == "cd":
        _need(len(words) == 2 and re.fullmatch(_PATH, _literal(words[1])))
        folders += [posixpath.join(folder, _literal(words[1])) for folder in folders]
        _need(len(folders) <= MAX_PLAIN_FORMS)
    return found


def _bare(word: _Word) -> str:
    """整個字都是沒加引號的字面時的內容；不是就回空字串."""
    return word[0].text if len(word) == 1 and not (word[0].quoted or word[0].variable) else ""


def _has_variable(word: _Word) -> bool:
    return any(part.variable for part in word)


def _literal(word: _Word) -> str:
    _need(not _has_variable(word))
    return "".join(part.text for part in word)


def _has_glob(word: _Word) -> bool:
    return any(re.search(r"[*?\[]", p.text) for p in word if not (p.quoted or p.variable))


def _assignment(word: _Word) -> _Set | None:
    first = word[0]
    found = None if first.quoted or first.variable else _ASSIGN_RE.fullmatch(first.text)
    return found and (found[1], _all_texts([_Part(found[2]), *word[1:]]), _has_variable(word))


def _all_texts(word: _Word) -> tuple[str, ...]:
    """賦值與 ``for`` 的一個值：只准用 ``$?``、``$!``，每一種都列."""
    _need(all(part.text in _NUMBERS for part in word if part.variable))
    _need_apart(word, dict.fromkeys(_NUMBERS, "\0"))
    choices = [_NUMBERS[part.text] if part.variable else (part.text,) for part in word]
    _need(math.prod(map(len, choices)) <= MAX_PLAIN_FORMS)
    texts = tuple(map("".join, product(*choices)))
    _need(all(map(_nothing_runs_inside, texts)))  # ``X='$''(id)'``：原文拆開寫，合起來才看得到
    return texts


def _need_apart(word: _Word, values: dict[str, str]) -> None:
    text = "".join(values[part.text] if part.variable else part.text for part in word)
    _need(not _GLUED_RE.search(text))


def _write(
    statements: list[_Statement], pick: dict[str, str], numbers: set[str], limit: int
) -> tuple[str, str]:
    text, words = list[str](), list[str]()
    pipes = list[_Pipe]()
    marked = {**pick, **dict.fromkeys(numbers, "\0")}
    size = 0
    for now in statements:
        parts = [[pick[p.text] if p.variable else p.text for p in word] for word in now.words]
        size += sum(map(len, chain(now.before, now.after, *parts)))
        _need(size <= limit)  # 先量再寫：8,000 字可以寫成幾百 MB
        bare = [part.text for w in now.words for part in w if part.variable and not part.quoted]
        _need(all(_UNSPLIT_RE.fullmatch(pick[name]) for name in bare))
        for word in now.words:
            _need_apart(word, marked)
        # 沒加引號、代完是空的字會消失
        filled = [*zip(map("".join, parts), now.words, strict=True)]
        argv = [f for f, w in filled if f or any(p.quoted for p in w)]
        globs = {posixpath.basename(f).lower() for f, w in filled if _has_glob(w)}
        _need(not _CHANGES_RE.match("\0".join([*argv, ""])))
        # 代完值再看：``X=bash; timeout 5 $X -c …``
        programs = {posixpath.basename(word).lower() for word in argv}
        _need(not (now.signs and _may_run(programs, globs, PROGRAM_STARTERS)))
        dollars = now.signs - {"write_redirect"}  # 引號裡的也算：``PAGER='…$D…' git log``
        _need(not ((dollars or now.writes) and _may_run(programs, globs, GIT_COMMAND_WORDS)))
        text += [now.joiner, *now.before, *map(_quote, argv), *now.after]
        words += [now.joiner, *argv] if argv else []
        if now.joiner != "|":
            pipes.append([])
        pipes[-1].append((now, argv, globs))
    _need(all(map(_body_stays_put, pipes)))
    plain = " ".join(words).lstrip(";&|\n ")
    _need(_nothing_runs_inside(plain))
    return " ".join(filter(None, text)), plain


def _body_stays_put(pipe: _Pipe) -> bool:
    """這條管線的 heredoc 內文，寫成 ``-c 內文`` 底線就看得全；沒有內文也算.

    交給啟動器（``xargs rm``）時內文是別人的參數；交給 shell 時，還沒跑的行是裡面那支程式的輸入。
    還有參數、賦值或別段管線時，刪的可能是那裡的路徑。底線要在同一句看到路徑和刪除，這裡寫不出可靠的
    那一句，所以停，不猜。
    """
    bodies = "\n".join(now.body for now, *_rest in pipe if now.body.strip())
    if not bodies:
        return True
    assigned = [word for now, *_rest in pipe for word in now.before if "=" in word]
    words = "\n".join(chain(assigned, *(argv for _now, argv, _globs in pipe)))
    outside, inside = (
        {posixpath.basename(word).lower() for word in _WORD_END_RE.split(text)}
        for text in (words, bodies)
    )
    globs = set[str]().union(*(globs for _now, _argv, globs in pipe))
    if _may_run(outside, globs, PROGRAM_STARTERS | _REMOVES) or _may_remove(outside, words):
        return False
    alone = len(pipe) == 1 and not assigned and pipe[0][1][1:] in ([], ["-"])
    return alone or not _may_remove(inside, bodies)


def _may_remove(words: set[str], text: str) -> bool:
    return bool(words & _REMOVES or {"git", "clean"} <= words or REMOVE_CALL_RE.search(text))


def _may_run(programs: set[str], globs: set[str], known: frozenset[str]) -> bool:
    """``/bin/ba?h``、``/bin/b[^x]sh`` 也算：中括號當成 *；整個都是 * 的不算（``rm $X/*``）."""
    _need(all(len(glob) <= MAX_GLOB_CHARS for glob in globs))
    patterns = [re.sub(r"(?s)\[.*\]", "*", glob) for glob in globs if glob.strip("*")]
    return bool(programs & known) or any(
        fnmatchcase(word, pattern) for pattern in patterns for word in known
    )


def _nothing_runs_inside(text: str) -> bool:
    r"""沒有 ``$(…)``、反引號、``<(…)``、``eval`` 與 ``%VAR%``（單引號裡的也算）."""
    kind = dynamic_shell_kind(text)
    return kind not in {"eval", "substitution"} and not re.search(r"%\w+%", text)


def _quote(text: str) -> str:
    return text if _BARE_RE.fullmatch(text) else shlex.quote(text)
