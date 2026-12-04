"""審批卡照實顯示看不見的字元（ADR-0346；ADR-0345 已知限制「bash 假註解」的修補）.

修補前：卡片只把換行類字元轉成 ⏎，其他看不見的字照原樣送到畫面。在井號前放換頁、零寬空白、
點字空白、希臘問號這類字，卡上像一行註解，bash 卻照樣執行後面；行尾反斜線後藏一個空白，卡上像
續行，bash 卻把下一行當成另一條指令；右到左的文字會被畫面重排。

修補後：
- ``card_text.render``：看不見的字、空白以外的空白、畫成空白的符號、沒有可見底字的附加符號、
  右到左的字、和英文符號一樣的字、卡片自己的記號，畫成「⟨U+XXXX⟩」；
- ``card_text.problems``：各執行端看法不一的換行字（任何值）；會被執行的欄位裡，井號的前一字、
  行尾反斜線或反引號到換行之間，只要不是「看得見的字」就算 → 審批不跳卡（``card_unshowable``）。

純函式測試；怪字一律用 ``chr()`` 寫，原始碼裡沒有看不見的字。
"""

from __future__ import annotations

import unicodedata
from typing import TYPE_CHECKING

import pytest
from src.utils import card_text
from src.utils.card_text import plainly_visible, problems, render
from src.utils.hidden_text import IGNORABLE_RANGES, has_hidden_characters, is_hidden_character
from src.utils.model_text import LINE_BREAK_MARK

if TYPE_CHECKING:
    from collections.abc import Iterator

BIG = 100_000
BS = chr(92)  # 反斜線
BT = chr(96)  # 反引號


def mark(code: int) -> str:
    return f"{chr(0x27E8)}U+{code:04X}{chr(0x27E9)}"


def shown(text: str, *, multiline: bool = False, name: bool = False) -> str:
    return render(text, multiline=multiline, limit=BIG, name=name).text


# ── hidden_text 的單字判斷（既有規則不變）─────────────────────────────────────


@pytest.mark.parametrize(
    "code", [0x00, 0x0B, 0x200B, 0x202E, 0x2028, 0xE000, 0x0378, 0x034F, 0xFE00]
)
def test_single_character_check_matches_the_text_check(code):
    ch = chr(code)
    assert is_hidden_character(ch, ignorable=True) is True
    assert has_hidden_characters(ch, ignorable=True) is True


def test_single_character_check_keeps_allowed_and_emoji_selectors():
    assert is_hidden_character("\t", allowed="\t\n") is False
    assert is_hidden_character("\t") is True
    assert is_hidden_character(chr(0xFE00)) is False  # 沒開 ignorable
    assert is_hidden_character(chr(0xFE0F), ignorable=True) is False  # 表情符號要用的不算


# ── 畫成記號的字 ──────────────────────────────────────────────────────────────

MARKED = {
    "NUL": 0x00,
    "BEL": 0x07,
    "VT": 0x0B,
    "FF": 0x0C,
    "lone CR": 0x0D,
    "ESC": 0x1B,
    "US": 0x1F,
    "DEL": 0x7F,
    "NEL": 0x85,
    "C1 CSI": 0x9B,
    "soft hyphen": 0x00AD,
    "ZWSP": 0x200B,
    "ZWJ": 0x200D,
    "LRM": 0x200E,
    "RLO": 0x202E,
    "RLI": 0x2067,
    "line separator": 0x2028,
    "BOM": 0xFEFF,
    "tag A": 0xE0041,
    "private use": 0xE000,
    "unassigned": 0x0378,
    "lone surrogate": 0xD800,
    "NBSP": 0x00A0,
    "en quad": 0x2000,
    "narrow NBSP": 0x202F,
    "ideographic space": 0x3000,
    "CGJ": 0x034F,
    "choseong filler": 0x115F,
    "khmer inherent": 0x17B4,
    "mongolian FVS": 0x180B,
    "hangul filler": 0x3164,
    "VS1": 0xFE00,
    "halfwidth filler": 0xFFA0,
    "VS17": 0xE0100,
    "braille blank": 0x2800,
    "null notehead": 0x1D159,
    "hebrew alef": 0x05D0,
    "arabic alef": 0x0627,
    "arabic-indic one": 0x0661,
    "greek question mark": 0x037E,
    "greek varia": 0x1FEF,
    "kelvin": 0x212A,
    "fullwidth number sign": 0xFF03,
    "small number sign": 0xFE5F,
    "angle bracket": 0x27E8,
    "return symbol": 0x23CE,
    "arrow 21B5": 0x21B5,
    "arrow 2B90": 0x2B90,
    "arrow 21B2": 0x21B2,
    "arrow 2936": 0x2936,
}


@pytest.mark.parametrize("code", MARKED.values(), ids=MARKED.keys())
def test_characters_drawn_as_markers(code):
    assert shown(f"a{chr(code)}b") == f"a{mark(code)}b"


PLAIN = [
    "echo ok # note",
    "a\tb",
    "修正：測試，完成。（#42）；、",
    chr(0x267B) + chr(0x263A) + chr(0x2728),  # 符號照原樣
    "e" + chr(0x0301) + chr(0x0302),  # 疊在字母上的附加符號
    "नमस्ते",
    chr(0xFF4F) + chr(0xFF4B),  # 全形英文字母
    chr(0xFF1B) + chr(0xFF5C),  # 全形分號、直線
    chr(0x266F) + chr(0x3008) + chr(0x3009) + chr(0x29F5) + chr(0x01C0) + chr(0x2139),
]


@pytest.mark.parametrize("text", PLAIN)
def test_ordinary_text_is_shown_as_is(text):
    assert shown(text) == text


def test_combining_marks_without_a_visible_base_are_marked():
    acute = chr(0x0301)
    assert shown(acute + "a") == mark(0x0301) + "a"
    assert shown("a " + acute) == "a " + mark(0x0301)
    assert shown("a\t" + acute) == "a\t" + mark(0x0301)
    assert shown("a\n" + acute, multiline=True) == "a\n" + mark(0x0301)
    assert shown(chr(0x200B) + acute + chr(0x0302)) == mark(0x200B) + mark(0x0301) + mark(0x0302)


def test_emoji_selector_kept_after_a_symbol_marked_elsewhere():
    vs16 = chr(0xFE0F)
    assert shown(chr(0x267B) + vs16) == chr(0x267B) + vs16
    assert shown("a" + vs16) == "a" + mark(0xFE0F)
    assert shown("1" + vs16 + chr(0x20E3)) == "1" + mark(0xFE0F) + mark(0x20E3)
    assert shown(" " + chr(0xFE0E)) == " " + mark(0xFE0E)
    assert shown(chr(0x2800) + vs16) == mark(0x2800) + mark(0xFE0F)  # 底字自己被標記
    assert shown(chr(0x267B) + chr(0x0301) + vs16) == chr(0x267B) + chr(0x0301) + mark(0xFE0F)


def test_typed_markers_cannot_pass_for_real_ones():
    assert shown(mark(0x200B)) != shown(chr(0x200B))
    assert shown(mark(0x200B)).startswith(mark(0x27E8))
    assert shown(LINE_BREAK_MARK) == mark(0x23CE)


def test_names_also_mark_spaces_and_tabs():
    assert shown("command ", name=True) == "command" + mark(0x20)
    assert shown("a\tb", name=True) == "a" + mark(0x09) + "b"
    assert shown("command", name=True) == "command"
    assert shown("command ", name=True) != shown("command", name=True)


# ── 換行與截斷 ────────────────────────────────────────────────────────────────


def test_only_lf_breaks_the_line():
    assert shown("a\nb", multiline=True) == "a\nb"
    assert shown("a\nb") == f"a{LINE_BREAK_MARK}b"
    assert shown("a\r\nb", multiline=True) == f"a{mark(0x0D)}\nb"
    assert shown("a\r\nb") == f"a{mark(0x0D)}{LINE_BREAK_MARK}b"
    assert shown("a\rb", multiline=True) == f"a{mark(0x0D)}b"
    assert shown("a\x0cb", multiline=True) == f"a{mark(0x0C)}b"


def test_cut_follows_the_drawn_length_and_never_splits_a_marker():
    cut = render("a" * 5 + chr(0x200B) + "b" * 10, multiline=False, limit=8)
    assert (cut.text, cut.cut, cut.hidden) == ("a" * 5, True, 11)
    exact = render("abc", multiline=False, limit=3)
    assert (exact.text, exact.cut, exact.hidden) == ("abc", False, 0)
    marked = render(chr(0x200B), multiline=False, limit=len(mark(0x200B)))
    assert (marked.text, marked.cut) == (mark(0x200B), False)


def test_cut_never_splits_crlf():
    cut = render("ab\r\ncd", multiline=True, limit=4)
    assert (cut.text, cut.hidden) == ("ab", 4)


def test_render_reads_only_up_to_the_limit():
    big = render("x" * 2_000_000, multiline=False, limit=200)
    assert (big.text, big.hidden) == ("x" * 200, 2_000_000 - 200)


# ── 拒絕條件 P1：各執行端看法不一的換行字（任何值）────────────────────────────

AMBIGUOUS = [0x0D, 0x0B, 0x0C, 0x1C, 0x1D, 0x1E, 0x85, 0x2028, 0x2029]


@pytest.mark.parametrize("executed", [True, False])
@pytest.mark.parametrize("code", AMBIGUOUS)
def test_line_breaks_executors_disagree_on_are_problems(code, executed):
    assert problems(f"echo ok{chr(code)}# note; echo EXECUTED", executed=executed)
    assert problems(f"a{chr(code)}b", executed=executed)


def test_lf_and_crlf_are_not_problems():
    assert problems("a\nb\r\nc", executed=True) == ()
    assert frozenset(chr(c) for c in AMBIGUOUS) == card_text.AMBIGUOUS_BREAKS


# ── 拒絕條件 P2：會被執行的欄位裡，井號的前一字 ───────────────────────────────

HASH_OK = [
    "# c",
    "a\n# c",
    "a # c",
    "a\t# c",
    "ok#c",
    "x=1;#c",
    f"echo {BS}#c",
    "中文#c",
    "e" + chr(0x0301) + "#c",
    "ok" + chr(0x200B) + " # c",
]

HASH_BAD = {
    "zwsp": "ok " + chr(0x200B),
    "combining on space": "ok " + chr(0x0301),
    "braille blank": "ok" + chr(0x2800),
    "null notehead": "ok" + chr(0x1D159),
    "return arrow": "ok " + chr(0x21B5),
    "typed return symbol": "ok " + LINE_BREAK_MARK,
    "nbsp": "ok" + chr(0x00A0),
    "ideographic space": "ok" + chr(0x3000),
    "emoji": "ok " + chr(0x1F389),
    "hangul filler": "ok " + chr(0x3164),
    "greek question mark": "ok" + chr(0x037E),
    "fullwidth semicolon": "ok" + chr(0xFF1B),
    "fullwidth comma": "完成" + chr(0xFF0C),
    "ideographic comma": "完成" + chr(0x3001),
    "fullwidth paren": "修正" + chr(0xFF08),
    "fullwidth letters": chr(0xFF4F) + chr(0xFF4B),
    "fullwidth vertical line": "ok" + chr(0xFF5C),
    "parenthesized ideograph": "ok" + chr(0x3231),
    "hebrew": "ok " + chr(0x05D0),
    "arabic-indic digit": "ok " + chr(0x0661),
    "selector after a letter": "a" + chr(0xFE0F),
    "marked selector after a symbol mark": chr(0x267B) + chr(0x0301) + chr(0xFE0F),
}


@pytest.mark.parametrize("text", HASH_OK)
def test_hash_after_a_blank_line_start_or_visible_character_is_fine(text):
    assert problems(text, executed=True) == ()


@pytest.mark.parametrize("prefix", HASH_BAD.values(), ids=HASH_BAD.keys())
def test_hash_after_anything_else_is_a_problem_in_executed_fields_only(prefix):
    text = prefix + "# note; echo EXECUTED"
    assert problems(text, executed=True)
    assert problems(text, executed=False) == ()


# ── 拒絕條件 P3：會被執行的欄位裡，行尾的反斜線與反引號 ───────────────────────

CONTINUATION_OK = [
    f"echo a {BS}\n  b",
    f"echo a {BT}\r\n  b",
    "echo a  \n  b",
    f"echo a {BS}\n   \nb",
    f"x {BS}",
    f"x {BS} ",
]

CONTINUATION_BAD = {
    "space": f"echo a {BS} \nrm x",
    "tab": f"echo a {BS}\t\nrm x",
    "cr": f"echo a {BS}\r\nrm x",
    "zwsp": f"echo a {BS}{chr(0x200B)}\nrm x",
    "selector": f"echo a {BS}{chr(0xFE0F)}\nrm x",
    "braille blank": f"echo a {BS}{chr(0x2800)}\nrm x",
    "null notehead": f"echo a {BS}{chr(0x1D159)}\nrm x",
    "combining": f"echo a {BS}{chr(0x0301)}\nrm x",
    "backtick space": f"echo a {BT} \nrm x",
    "backtick space crlf": f"echo a {BT} \r\nrm x",
    "fullwidth backslash": f"echo a {chr(0xFF3C)}\nrm x",
    "small reverse solidus": f"echo a {chr(0xFE68)}\nrm x",
    "greek varia": f"echo a {chr(0x1FEF)}\nrm x",
    "fullwidth grave": f"echo a {chr(0xFF40)}\nrm x",
    "lookalike then space": f"echo a {chr(0xFF3C)} \nrm x",
}


@pytest.mark.parametrize("text", CONTINUATION_OK)
def test_real_continuations_and_plain_line_ends_are_fine(text):
    assert problems(text, executed=True) == ()


@pytest.mark.parametrize("text", CONTINUATION_BAD.values(), ids=CONTINUATION_BAD.keys())
def test_broken_or_fake_continuations_are_problems_in_executed_fields(text):
    assert problems(text, executed=True)


def test_continuation_rule_is_not_used_outside_executed_fields():
    for text in (f"echo a {BS} \nb", f"{BT}code{BT}  \nnext", f"{BS}{BS} \n"):
        assert problems(text, executed=False) == ()


# ── 「看得見的字」與性質測試 ──────────────────────────────────────────────────


def test_plainly_visible_definition():
    assert all(plainly_visible(chr(c)) for c in range(0x21, 0x7F))
    assert not plainly_visible(" ")
    assert plainly_visible("中") and plainly_visible("é") and plainly_visible(chr(0x30A2))
    for code in (0xFF0C, 0x3001, 0xFF4F, 0xFF03, 0x3231, 0x05D0, 0x0661, 0x2800, 0x1F389, 0x0301):
        assert not plainly_visible(chr(code)), hex(code)


def _sample_codes() -> Iterator[int]:
    yield from range(0x10000)
    for start in (0x10000, 0x16FE0, 0x1D100, 0x1F000, 0x1F900, 0xE0000, 0xE0100, 0xF0000):
        yield from range(start, start + 0x200)


def _should_mark(ch: str) -> bool:
    code = ord(ch)
    return (
        unicodedata.category(ch) in {"Zs", "Zl", "Zp", "Cc", "Cf", "Co", "Cs", "Cn"}
        or any(code in span for span in IGNORABLE_RANGES)
        or unicodedata.bidirectional(ch) in {"R", "AL", "AN"}
        or ch in card_text.BLANK_LOOKING
    )


def test_every_blank_control_format_ignorable_or_rtl_character_is_marked():
    for code in _sample_codes():
        ch = chr(code)
        if ch in " \t\n" or not _should_mark(ch):
            continue
        assert shown(f"a{ch}b") == f"a{mark(code)}b", hex(code)


def test_anything_not_plainly_visible_breaks_the_hash_and_continuation_rules():
    for code in _sample_codes():
        ch = chr(code)
        if ch in " \t\n":
            continue
        hash_text = f"ok {ch}#c"
        cont_text = f"ok {BS}{ch}\nrm"
        if plainly_visible(ch):
            assert problems(f"ok{ch}#c", executed=True) == (), hex(code)
            continue
        assert problems(hash_text, executed=True), hex(code)
        assert problems(cont_text, executed=True), hex(code)
