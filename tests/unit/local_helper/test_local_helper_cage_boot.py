"""靈魂寫的指令能不能收（ADR-0353 PR 4c-1）：PR 4c-2 的開頭那段在籠子裡用同一組測資再檢查一次。"""

from __future__ import annotations

import pytest
from touka_local.cage_boot import MAX_COMMAND_BYTES, check_command
from touka_local.errors import Refused

GOOD = [
    "python main.py",
    "echo 1\necho 2\n",
    "echo 1\r\necho 2\r\n",
    "if ($x) {\n\tpython a.py\n}",
    "Write-Output '中文、ｆｕｌｌ　ｗｉｄｔｈ、😀'",
    "Write-Output “彎引號” — `",
    "x" * MAX_COMMAND_BYTES,
    "中" * (MAX_COMMAND_BYTES // 3) + "x",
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
    "lone carriage return": "\r",
    "carriage return twice": "\r\r\n",
    "lone high surrogate": "\ud83d",
    "lone low surrogate": "\ude00",
}


@pytest.mark.parametrize("text", GOOD, ids=range(len(GOOD)))
def test_ordinary_commands_are_taken(text: str) -> None:
    check_command(text)


@pytest.mark.parametrize("hidden", HIDDEN.values(), ids=HIDDEN.keys())
@pytest.mark.parametrize("place", ["{0}echo 1", "echo {0}1", "echo 1{0}"])
def test_characters_a_person_cannot_see_are_not(hidden: str, place: str) -> None:
    with pytest.raises(Refused) as refused:
        check_command(place.format(hidden))
    assert refused.value.code == "run_command_text"


@pytest.mark.parametrize(
    "text",
    ["", " ", "\n\t \r\n", "x" * (MAX_COMMAND_BYTES + 1), "中" * (MAX_COMMAND_BYTES // 3 + 1)],
    ids=["empty", "space", "only blank lines", "one byte too many", "counted in bytes"],
)
def test_the_length_is_counted_in_bytes(text: str) -> None:
    with pytest.raises(Refused) as refused:
        check_command(text)
    assert refused.value.code == "run_command_size"
