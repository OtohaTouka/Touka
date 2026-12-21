"""在使用者電腦上跑的指令，看得懂嗎（ADR-0353 PR 5；禁令 64 ①）.

那裡的指令由 Windows 的 ``cmd`` 跑，而 ``cmd`` 有很多寫法看起來是一回事、跑起來是另一回事。所以用
允許名單：只有「資料夾裡的一個 ``.exe`` 加普通參數」算看得懂，交給審查員或 YOLO；其他一律只有人能
核准，不猜哪些危險。看得懂的整行沒有 ``cmd`` 會處理的字、引號成對，看到的字就是跑的字。

這不是牆：同樣的事寫進程式碼再跑，這裡分不出來，改過名的程式也認不出來；牆是籠子。

只用標準函式庫：小幫手有完全相同的一份（``touka_local/local_command.py``），自己再核一次。
"""

from __future__ import annotations

import re
from typing import Final

MAX_LOCAL_COMMAND_CHARS: Final = 7_000  # 再長 ``cmd`` 就跑不了（和小幫手相同）

# 會再解讀一次文字的程式，與推送、改紀錄的 git 工具（既有底線 F8）；``git-`` 開頭的也算
READS_AGAIN: Final = frozenset(
    {
        "cmd", "cscript", "installutil", "msbuild", "mshta", "powershell", "powershell_ise", "pwsh",
        "regsvr32", "rundll32", "wscript", "wsl",
        "ash", "bash", "busybox", "csh", "dash", "fish", "ksh", "mksh", "sh", "zsh",
        "gh", "git", "glab", "hub", "tea",
    }
)  # fmt: skip
RESERVED_NAMES: Final = frozenset({"con", "prn", "aux", "nul"}) | {
    f"{port}{number}" for port in ("com", "lpt") for number in range(10)
}

# 不用 ``\w``：它連別種文字都收
_WORD: Final = r"[A-Za-z0-9_\-./\\:=+@#,\[\]]"
_COMMAND: Final = re.compile(
    rf'(?P<program>"[^"]+"|[^" ]+)(?P<rest>(?: (?:{_WORD}+|"(?:{_WORD}| )*(?:(?!\\){_WORD}| )"))*)'
)
_ARGUMENT: Final = re.compile(r'"([^"]+)"|([^" ]+)')
# 一段名稱：開頭是英數或底線（``.venv`` 這種點開頭的只有資料夾可以），結尾不是點或空白
_FOLDER: Final = re.compile(r"(?:\.?[A-Za-z0-9]|_)(?:[A-Za-z0-9_.\- ]*[A-Za-z0-9_\-])?")
_FILE: Final = re.compile(r"([a-z0-9_](?:[a-z0-9_.\- ]*[a-z0-9_\-])?)\.exe", re.IGNORECASE)

# 輸入內容：ASCII 可見字元、換行、tab、中日文字、假名、注音，和逐字列出的標點。全形英數與全形底線
# 不收：Python 會把它們當成一般的英數與底線
_TEXT: Final = re.compile(
    r"[\t\n\x20-\x7e\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U0002a6df"
    r"\u3005\u3007\u3041-\u3096\u309d\u309e\u30a1-\u30fe\u3105-\u312f"
    r"\u02c7\u02ca\u02cb\u02d9"
    r"、。〈〉《》「」『』【】〔〕〖〗〜…—–‘’“”•※→←↑↓"
    r"！＂＃＄％＆＇（）＊＋，－．／：；＜＝＞？＠［＼］｛｜｝～￥]*"
)
_DECLARED: Final = re.compile(r"coding[:=][ \t]*([-\w.]+)", re.ASCII)
_UTF8: Final = frozenset({"utf-8", "utf8"})


def read_local_command(command: object, given: object) -> tuple[str, ...] | None:
    """看得懂就回程式和它會收到的參數；看不懂、沒給回 ``None``。``given`` 是輸入內容."""
    if not isinstance(command, str) or not isinstance(given, str):
        return None
    line = _COMMAND.fullmatch(command) if len(command) <= MAX_LOCAL_COMMAND_CHARS else None
    if line is None:
        return None
    program = line["program"].strip('"')
    if not _is_program(program) or not _is_readable(given):
        return None
    return (program, *(quoted or bare for quoted, bare in _ARGUMENT.findall(line["rest"])))


def why_unclear(command: str, given: str) -> str:
    """看不懂的是哪一部分（給模型改寫用的固定句子，不重複內容）；看得懂回空字串."""
    if read_local_command(command, given) is not None:
        return ""
    if not _is_readable(given):
        return (
            "input has characters that cannot be shown for what they are, or declares an encoding "
            "other than UTF-8"
        )
    program = _ARGUMENT.match(command)
    if program is None or not _is_program(program[1] or program[2]):
        return (
            "the command has to start with one .exe inside the folder, written like "
            r".\.venv\Scripts\python.exe; programs that read commands again (shells, git) always "
            "need a person"
        )
    return (
        "the arguments have more than plain words: only letters, digits and _-./\\:=+@#,[] with "
        "one space between them, or that inside double quotes. Put anything else into input"
    )


def _is_program(path: str) -> bool:
    """從資料夾（``.``）開始，一段一段都只有一種讀法，最後是一個 ``.exe``."""
    start, *names = path.split("\\")
    file = _FILE.fullmatch(names[-1]) if names else None
    return (
        start == "."
        and file is not None
        and file[1].casefold() not in READS_AGAIN
        and not file[1].casefold().startswith("git-")
        and all(_FOLDER.fullmatch(one) for one in names)
        and not any(one.split(".", 1)[0].rstrip(" ").casefold() in RESERVED_NAMES for one in names)
    )


def _is_readable(given: str) -> bool:
    """沒有藏字，也沒有宣告別的編碼（Python 的前兩行；那樣後面的字會變成別的意思）."""
    text = given.replace("\r\n", "\n")
    return _TEXT.fullmatch(text) is not None and all(
        name.casefold() in _UTF8
        for line in text.split("\n", 2)[:2]
        if line.lstrip(" \t").startswith("#")
        for name in _DECLARED.findall(line)
    )
