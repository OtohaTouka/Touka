"""在使用者電腦上跑的指令看不看得懂（ADR-0353 PR 5；禁令 64 ①）.

看得懂的只有一種：資料夾裡的一個 ``.exe`` 加普通參數。收錯一個寫法，就是審查員看到的和 ``cmd`` 跑的
不一樣，所以字元逐一掃過整個 Unicode，不靠例子。
"""

from __future__ import annotations

import random
import sys
import unicodedata
from pathlib import Path

import pytest
from src.utils import hard_floor, local_command
from src.utils.git_command import GIT_COMMON_WORDS, GIT_HOSTING_CLIS
from src.utils.isolation_policy import WINDOWS_RESERVED_NAMES
from src.utils.local_command import (
    MAX_LOCAL_COMMAND_CHARS,
    read_local_command,
    why_unclear,
)
from touka_local import cage_boot

from tests.support.local_commands import (
    COMMAND_CHARACTERS,
    INTERPRETERS,
    PLAIN,
    PROGRAM_CHARACTERS,
    UNCLEAR,
)

ALL_CHARACTERS = [chr(point) for point in range(sys.maxunicode + 1)]


@pytest.mark.parametrize(
    ("command", "given", "about"),
    [
        (r".\a.exe x", "", ""),
        (r".\a.exe 中", "", "the arguments"),
        (r".\a.exe  x", "", "the arguments"),
        (r".\a.exe x && y", "", "the arguments"),
        ("python x", "", "the command has to start"),
        (r".\cmd.exe /c x", "", "the command has to start"),
        ("", "", "the command has to start"),
        (r".\a.exe -", "x\u200by", "input has"),
    ],
)
def test_the_soul_is_told_which_part_was_unclear(command: str, given: str, about: str) -> None:
    said = why_unclear(command, given)
    assert said.startswith(about)
    assert bool(said) is (read_local_command(command, given) is None)


@pytest.mark.parametrize(("command", "arguments"), PLAIN.items(), ids=list(PLAIN))
def test_a_plain_command_is_split_the_way_the_program_gets_it(
    command: str, arguments: list[str]
) -> None:
    words = read_local_command(command, "")
    assert words is not None
    assert list(words[1:]) == arguments
    assert words[0].startswith(".\\")


@pytest.mark.parametrize("command", [one for group in UNCLEAR.values() for one in group], ids=ascii)
def test_everything_else_is_unclear(command: str) -> None:
    assert read_local_command(command, "") is None


@pytest.mark.parametrize("value", [None, 1, b".\\a.exe", [".\\a.exe"]])
def test_a_missing_value_is_unclear(value: object) -> None:
    """漏傳不能當成空的：那樣就沒有人看到輸入內容."""
    assert read_local_command(value, "") is None
    assert read_local_command(r".\a.exe", value) is None


def test_the_length_is_the_same_as_the_helper() -> None:
    assert cage_boot.MAX_COMMAND_CHARS == MAX_LOCAL_COMMAND_CHARS
    head = r".\a.exe "
    room = MAX_LOCAL_COMMAND_CHARS - len(head)
    assert read_local_command(head + "x" * room, "") is not None
    assert read_local_command(head + "x" * (room + 1), "") is None


@pytest.mark.parametrize(
    ("around", "allowed"),
    [
        (".\\a.exe x{}x", COMMAND_CHARACTERS),
        ('.\\a.exe "x{}x"', COMMAND_CHARACTERS),
        (".\\x{}x.exe", PROGRAM_CHARACTERS - {" "}),
        ('".\\x{}x.exe"', PROGRAM_CHARACTERS),
        (".\\x{}x\\a.exe", PROGRAM_CHARACTERS - {" "}),
    ],
)
def test_every_other_character_is_unclear(around: str, allowed: frozenset[str]) -> None:
    taken = {one for one in ALL_CHARACTERS if read_local_command(around.format(one), "")}
    assert taken == allowed


def test_names_windows_keeps_for_itself() -> None:
    """自己的一份（PR 6 要整份複製到小幫手）：和別處的相同，只少了本來就收不到的字."""
    known = {name for name in WINDOWS_RESERVED_NAMES if name.isascii() and "$" not in name}
    assert known == local_command.RESERVED_NAMES
    for name in known:
        assert read_local_command(rf".\{name}.exe", "") is None
        assert read_local_command(rf".\{name.upper()}.x\a.exe", "") is None


def test_the_program_list_is_pinned() -> None:
    assert set(INTERPRETERS) == local_command.READS_AGAIN
    # 底線 F8 認得的都在裡面；它加了新的，這裡也要加
    shells = hard_floor._SHELL_WORDS | hard_floor._F8_SHELLS
    assert shells | GIT_HOSTING_CLIS | GIT_COMMON_WORDS <= local_command.READS_AGAIN


def test_the_module_stands_alone() -> None:
    """PR 6 把整份複製到小幫手：只用標準函式庫."""
    source = Path(local_command.__file__).read_text(encoding="utf-8")
    imports = [one for one in source.splitlines() if one.startswith(("import ", "from "))]
    assert imports == [
        "from __future__ import annotations",
        "import re",
        "from typing import Final",
    ]


def _plain_lines(rng: random.Random, count: int) -> list[tuple[str, list[str]]]:
    """照規則產生看得懂的指令，和應該切出來的詞."""
    bare = sorted(COMMAND_CHARACTERS - {" "})
    quoted = sorted(COMMAND_CHARACTERS)
    lines = []
    for _ in range(count):
        spaced = rng.random() < 0.3
        names = ["".join(rng.choices("abcXYZ019_", k=rng.randint(1, 6))) for _ in range(3)]
        program = "\\".join([".", *(f"{n} {n}" if spaced else n for n in names)]) + "x.exe"
        parts, words = [f'"{program}"' if spaced else program], [program]
        for _ in range(rng.randint(0, 6)):
            text = "".join(rng.choices(bare, k=rng.randint(1, 12)))
            if rng.random() < 0.4:
                text = "".join(rng.choices(quoted, k=rng.randint(1, 12))).rstrip("\\") or "q"
                parts.append(f'"{text}"')
            else:
                parts.append(text)
            words.append(text)
        lines.append((" ".join(parts), words))
    return lines


def test_made_up_plain_commands_and_one_character_too_many() -> None:
    rng = random.Random(20261220)
    outside = [one for one in ALL_CHARACTERS if one not in COMMAND_CHARACTERS and one != '"']
    for command, words in _plain_lines(rng, 2_000):
        assert read_local_command(command, "") == tuple(words), command
        at = rng.randint(0, len(command))
        # 一半用 cmd 會處理的符號，一半任意挑
        extra = rng.choice("&|<>^%!();'\t\n*?~") if rng.random() < 0.5 else rng.choice(outside)
        assert read_local_command(command[:at] + extra + command[at:], "") is None, command


PROGRAM = r".\a.exe -"
CODE = """# 中文註解：不會影響
import os

def main() -> None:
\tprint("完成！", f"{1 + 1:>3}")  # ok

if __name__ == "__main__":
    main()
"""


@pytest.mark.parametrize(
    "given",
    [
        "",
        CODE,
        CODE.replace("\n", "\r\n"),
        "# -*- coding: utf-8 -*-\nx = 1\n",
        "#!/usr/bin/python\n# vim: set fileencoding=UTF8 :\n",
        # 不在前兩行的註解裡就不是宣告
        "x = 1\ny = 2\n# coding: cp037\n",
        "open('x', encoding='cp950')\n",
        "encoding = cp950\n",
        "ひらがな カタカナ ㄅㄆㄇˊˋ 々〇 「」『』、。！？（）：；，",
    ],
    ids=ascii,
)
def test_text_a_reviewer_can_read(given: str) -> None:
    assert read_local_command(PROGRAM, given) is not None


@pytest.mark.parametrize(
    "given",
    [
        "x\ry",
        "x\r\r\ny",
        "# coding: cp037\n",
        "#coding=utf-7\n",
        "\n \t# -*- coding:  raw_unicode_escape -*-\n",
        "# coding: utf-8 coding: cp037\n",
        "# coding: utf-8-sig\n",
        "x\r\n# coding: cp037\r\n",
        "x\ufeff",
        "\uff4f\uff53",
        "os\uff3fx",
        "\uff10",
        "\u2460",
        "\ufb01le",
        "пусто",
        "é",
        "e\u0301",
        "\U0001f600",
        "\u3000",
        "\u00a0",
        "\u200b",
        "\u202e",
        "\u2800",
        "\uf900",
        "\u2f00",
        "\ud800",
        "\x00",
        "\x1b",
        "\x0c",
        "\x7f",
    ],
    ids=ascii,
)
def test_text_that_can_hide_something(given: str) -> None:
    assert read_local_command(PROGRAM, given) is None


def test_every_character_that_may_be_in_the_text() -> None:
    """ASCII 可見字元、中日文字、注音與假名、逐字列出的標點；其他都不收."""
    taken = {one for one in ALL_CHARACTERS if read_local_command(PROGRAM, f"x{one}x")}
    visible = {chr(point) for point in range(0x20, 0x7F)}
    assert {one for one in taken if one.isascii()} == visible | {"\t", "\n"}
    others = {one for one in taken if not one.isascii()}
    for one in others:
        # Python 把名稱正規化之後才比：變成英數或底線的，看起來和跑起來就不一樣
        plain = unicodedata.normalize("NFKC", one)
        assert not any(c == "_" or (c.isascii() and c.isalnum()) for c in plain), ascii(one)
        # 不是看不見的、空白、接在別的字上的，也還沒有分配的
        assert unicodedata.category(one)[0] in "LNPS", ascii(one)
    words = {one for one in others if unicodedata.category(one) in {"Lo", "Lm"}}
    assert all(
        unicodedata.name(one).startswith(
            (
                "CJK UNIFIED",
                "HIRAGANA",
                "KATAKANA",
                "BOPOMOFO",
                "IDEOGRAPHIC ITER",
                "CARON",
                "MODIFIER",
            )
        )
        for one in words
    )
    assert len(others - words) < 80
