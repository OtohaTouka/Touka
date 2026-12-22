"""靈魂寫的指令能不能收，與籠子裡固定的那一行（ADR-0353 PR 4c-1、4c-2）。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from touka_local.cage_boot import (
    MAX_COMMAND_BYTES,
    MAX_COMMAND_CHARS,
    PYTHON_PATCH,
    check_command,
    check_names,
    start_line,
)
from touka_local.errors import Refused

GOOD = [
    "python main.py",
    'cd a && python b.py | findstr "x" > c.txt',
    "echo\t1",
    "echo 中文、ｆｕｌｌ　ｗｉｄｔｈ、😀",
    "echo “彎引號” — `",
    "x" * MAX_COMMAND_CHARS,
    "中" * 5_461,
    "😀" * 3_500,
]
# 名稱 → 夾在指令中間的字元
HIDDEN = {
    "nul": "\0",
    "bell": "\a",
    "vertical tab": "\v",
    "form feed": "\f",
    "escape": "\x1b",
    "delete": "\x7f",
    "c1 control": "\x85",
    "soft hyphen": "\u00ad",
    "arabic letter mark": "\u061c",
    "zero width space": "\u200b",
    "zero width non joiner": "\u200c",
    "zero width joiner": "\u200d",
    "left to right mark": "\u200e",
    "right to left mark": "\u200f",
    "line separator": "\u2028",
    "paragraph separator": "\u2029",
    "bidi embedding": "\u202a",
    "bidi override": "\u202e",
    "word joiner": "\u2060",
    "bidi isolate": "\u2066",
    "pop isolate": "\u2069",
    "byte order mark": "\ufeff",
    "combining grapheme joiner": "\u034f",
    "hangul filler": "\u115f",
    "hangul filler, wide": "\u3164",
    "hangul filler, half width": "\uffa0",
    "mongolian selector": "\u180b",
    "symmetric swapping": "\u206a",
    "emoji selector": "\ufe0f",
    "interlinear annotation": "\ufff9",
    "arabic number sign": "\u0600",
    "musical control": "\U0001d173",
    "tag letter": "\U000e0041",
    "extra selector": "\U000e0100",
    "empty braille": "\u2800",
    "lone high surrogate": "\ud83d",
    "lone low surrogate": "\ude00",
}


@pytest.mark.parametrize("text", GOOD, ids=range(len(GOOD)))
def test_ordinary_commands_are_taken(text: str) -> None:
    check_command(text, "")


@pytest.mark.parametrize(
    "given",
    ["a\n\tb\n", "a\r\nb", "\n", " ", "中文", "x" * (MAX_COMMAND_BYTES - 1)],
    ids=["lines", "windows lines", "empty line", "space", "chinese", "longest"],
)
def test_the_input_can_have_many_lines(given: str) -> None:
    check_command("x", given)


@pytest.mark.parametrize("hidden", HIDDEN.values(), ids=HIDDEN.keys())
@pytest.mark.parametrize("place", ["{0}echo 1", "echo {0}1", "echo 1{0}"])
def test_characters_a_person_cannot_see_are_not(hidden: str, place: str) -> None:
    assert _refused(place.format(hidden)) == "run_command_text"
    # 輸入內容也是
    assert _refused("x", f"a\n{place.format(hidden)}\n") == "run_command_text"


def _refused(text: str, given: str = "") -> str:
    with pytest.raises(Refused) as refused:
        check_command(text, given)
    return refused.value.code


@pytest.mark.parametrize(
    "text",
    [
        "",
        " ",
        "\t \t",
        "x" * (MAX_COMMAND_CHARS + 1),
        "😀" * 3_501,
        "中" * 5_462,
    ],
    ids=["empty", "space", "only blanks", "one too many", "emoji count as two", "in bytes"],
)
def test_how_long_a_command_can_be(text: str) -> None:
    """超過 cmd 的上限時什麼都不跑、還回 0（2026-12-19 量過）：一定要先擋。"""
    assert _refused(text) == "run_command_size"


def test_the_command_and_the_input_share_the_bytes() -> None:
    check_command("中", "x" * (MAX_COMMAND_BYTES - 3))
    assert _refused("中", "x" * (MAX_COMMAND_BYTES - 2)) == "run_command_size"


@pytest.mark.parametrize("given", ["a\rb", "a\r\r\n", "a\r"])
def test_a_lone_carriage_return_in_the_input_is_not_taken(given: str) -> None:
    """印出來會蓋掉同一行前面的字。"""
    assert _refused("x", given) == "run_command_text"


@pytest.mark.parametrize("end", ["\n", "\r\n", "\r", "\r\r\n"])
@pytest.mark.parametrize("place", ["echo 1{0}echo 2", "echo 1{0}", "{0}echo 1"])
def test_a_command_is_one_line(end: str, place: str) -> None:
    """cmd 只跑第一行，後面的不見了也不報錯。"""
    assert _refused(place.format(end)) == "run_command_lines"


@pytest.mark.parametrize("symbol", "&^()%")
def test_a_name_with_symbols_and_a_percent_sign(symbol: str) -> None:
    """``echo %CD%`` 會把名稱的後半段當成指令：整條路徑都要看，不只最後一段。"""
    place = f"AI/a{symbol}b/games"
    with pytest.raises(Refused) as refused:
        check_names("echo %CD%", place)
    assert refused.value.code == "run_command_names"
    check_names("echo 1", place)
    check_names("echo %CD%", "AI/AI's ’n 中文!/games")


def test_the_line_is_always_the_same() -> None:
    """沒有指令，也沒有資料夾的名稱：值都等整行的結構看完才換進來。"""
    assert start_line("Windows/cmd.exe") == (
        '"Windows/cmd.exe" /d /s /e:on /v:on /c "'
        '(if /i not "!CD!"=="!TOUKA_PLACE!" '
        "(echo touka: this is not the folder to run in&exit 190))"
        "&chcp.com 65001|findstr.exe /c:touka"
        '&"!ComSpec!" /d /s /e:on /v:off /c "!TOUKA_COMMAND!""'
    )


# Windows 說「沒有權限」、而 ctypes 還不能用的時候。不是 Windows 的也能跑：缺的兩個名稱補成假的
_ASK = """
import importlib.util, ntpath, sys, types
def refused(path):
    raise PermissionError(path)
ntpath._getfinalpathname = refused
if sys.platform != 'win32':
    sys.modules['_winapi'] = types.SimpleNamespace(CreateProcess=None)
half = types.ModuleType('ctypes')
half.__path__ = list(importlib.util.find_spec('ctypes').submodule_search_locations)
sys.modules['ctypes'] = half if sys.argv[2] == 'half loaded' else None
exec(open(sys.argv[1], encoding='utf-8').read(), {'__name__': 'patch', '__file__': sys.argv[1]})
try:
    ntpath._getfinalpathname('asked')
except PermissionError as error:
    print(ntpath._getfinalpathname is not refused, error)
"""


@pytest.mark.parametrize("ctypes", ["half loaded", "missing"])
def test_the_python_patch_never_turns_no_permission_into_another_error(
    tmp_path: Path, ctypes: str
) -> None:
    """ctypes 載入到一半會問 Python 在哪裡（3.14.10）：回別的錯，那個程式就當掉。"""
    patch = tmp_path / "patch.py"
    patch.write_text(PYTHON_PATCH, encoding="utf-8")
    done = subprocess.run(
        [sys.executable, "-S", "-c", _ASK, str(patch), ctypes],
        env={},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert (done.returncode, done.stderr, done.stdout.split()) == (0, "", ["True", "asked"])
