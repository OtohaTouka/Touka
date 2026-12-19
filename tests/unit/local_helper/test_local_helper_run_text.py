"""靈魂寫的字怎麼給人看（ADR-0353 PR 4d）：看到的和真的會跑的要對得上，記號假造不了。"""

from __future__ import annotations

import unicodedata

import pytest
from touka_local.run_text import (
    ACTS,
    BLANK_SHOWN,
    FOLDED,
    ODD,
    PLAIN,
    SPELLED,
    command_pieces,
    duration_text,
    flat,
    pieces,
)

# 沒有底色、照原樣給人看的字，只能在這幾段（U+0020～007E 以外）
_OWN_LETTERS = ((0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0x3041, 0x3096), (0x30A1, 0x30FA))


def _tags(text: str) -> list[tuple[str, str]]:
    return [(piece.tag, piece.shown) for piece in pieces(text)]


def test_ordinary_text_is_one_plain_piece() -> None:
    text = "python -c \"print('中文 かな 한글')\"\t2>1 & x"
    assert _tags(text) == [(PLAIN, text)]


def test_every_letter_has_one_way_to_be_shown() -> None:
    """全部掃一遍：照原樣又沒有底色的，只能是鍵盤上的字與常用的中日韓文字。"""
    for code in range(0x10000):
        if 0xD800 <= code <= 0xDFFF:
            continue
        character = chr(code)
        (piece,) = pieces(character)
        category, turns = unicodedata.category(character), unicodedata.bidirectional(character)
        raw = piece.shown == character
        if piece.tag == PLAIN:
            keyboard = 0x20 <= code <= 0x7E or character in "\t\n"
            known = any(low <= code <= high for low, high in (*_OWN_LETTERS, (0xAC00, 0xD7A3)))
            assert raw, hex(code)
            assert keyboard or (known and category == "Lo" and turns == "L"), hex(code)
        elif raw:
            assert piece.tag == ODD, hex(code)
            assert category[0] not in "ZCM", hex(code)
            assert turns not in {"R", "AL", "AN"}, hex(code)
        else:
            assert piece.tag == SPELLED, hex(code)
            assert piece.shown.endswith(f" U+{code:04X}⟧")


@pytest.mark.parametrize(
    ("character", "name"),
    [
        ("\u00a0", "特殊空白"),
        ("\u3000", "特殊空白"),
        ("\u2028", "特殊空白"),
        ("\u2800", "特殊空白"),
        ("\u0338", "疊字記號"),
        ("\u05d0", "由右到左的字"),
        ("\u0663", "由右到左的字"),
        ("\u200b", "看不見的字"),
        ("\u3164", "看不見的字"),
        ("\r", "看不見的字"),
        ("\ue000", "特殊字"),
        ("\ufffc", "特殊字"),
        ("\U0001f600", "特殊字"),
        ("⟦", "特殊字"),
        ("⟧", "特殊字"),
    ],
)
def test_what_could_fool_the_eye_is_spelled_out(character: str, name: str) -> None:
    assert _tags(f"a{character}b") == [
        (PLAIN, "a"),
        (SPELLED, f"⟦{name} U+{ord(character):04X}⟧"),
        (PLAIN, "b"),
    ]


@pytest.mark.parametrize(
    "character", "“”‘’＆｜＜＞＾％＂＇–—−／＼∕：，。а１①✅ーｶｰﾍㄟㅣ丨丿乁へヘくニノ"
)
def test_what_looks_like_a_symbol_is_coloured(character: str) -> None:
    assert _tags(f"a{character}b") == [(PLAIN, "a"), (ODD, character), (PLAIN, "b")]


def test_several_of_the_same_are_counted_together() -> None:
    assert _tags("\u05d0" * 200) == [(SPELLED, "⟦由右到左的字 200 個⟧")]
    assert _tags("\u00a0\u3000") == [(SPELLED, "⟦特殊空白 2 個⟧")]
    assert [shown for _tag, shown in _tags("\u05d0\u00a0")] == [
        "⟦由右到左的字 U+05D0⟧",
        "⟦特殊空白 U+00A0⟧",
    ]


def test_long_blanks_are_folded_with_their_size() -> None:
    blank = " " * (BLANK_SHOWN + 1)
    assert _tags(f"a{blank}& b") == [
        (PLAIN, "a"),
        (FOLDED, f"⟦空白 {BLANK_SHOWN + 1} 個⟧"),
        (PLAIN, "& b"),
    ]
    assert _tags("a" + " " * BLANK_SHOWN) == [(PLAIN, "a" + " " * BLANK_SHOWN)]
    assert _tags("\t" * 300)[0][1] == "⟦空白 300 個⟧"


def test_a_mark_written_by_the_soul_does_not_look_like_ours() -> None:
    shown = "".join(piece.shown for piece in pieces("⟦空白 9 個⟧"))
    assert shown == "⟦特殊字 U+27E6⟧空白 9 個⟦特殊字 U+27E7⟧"


@pytest.mark.parametrize(
    "text",
    ["", "a", "⟦空白 9 個⟧", "x" + " " * 99 + "&\u00a0\u05d0\u05d1“y”", "\t" * 50 + "\u3000" * 3],
)
def test_nothing_is_lost_or_added(text: str) -> None:
    for found in (pieces(text), command_pieces(text)):
        assert "".join(piece.given for piece in found) == text


def test_symbols_that_act_stand_out_in_a_command() -> None:
    found = [(piece.tag, piece.shown) for piece in command_pieces("a&&b|c>%d%^e<f＆")]
    assert found == [
        (PLAIN, "a"),
        (ACTS, "&&"),
        (PLAIN, "b"),
        (ACTS, "|"),
        (PLAIN, "c"),
        (ACTS, ">%"),
        (PLAIN, "d"),
        (ACTS, "%^"),
        (PLAIN, "e"),
        (ACTS, "<"),
        (PLAIN, "f"),
        (ODD, "＆"),
    ]


def test_one_line_of_it_for_a_label() -> None:
    assert flat("python a.py", 60) == "python a.py"
    assert flat("x" * 61, 60) == "x" * 60 + "…"
    assert flat("a\u00a0b\nc\td", 60) == "a⟦特殊空白 U+00A0⟧b c d"


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (0.4, "0 秒"),
        (59.9, "59 秒"),
        (60, "1 分"),
        (125, "2 分"),
        (3600, "1 小時"),
        (9_000, "2 小時 30 分"),
    ],
)
def test_how_long_it_has_been_running(seconds: float, text: str) -> None:
    assert duration_text(seconds) == text
