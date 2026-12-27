"""靈魂寫的字怎麼給人看（ADR-0353 PR 4d）：看到的和真的會跑的要對得上，記號假造不了。"""

from __future__ import annotations

import ast
import unicodedata
from pathlib import Path

import pytest
import touka_local
from touka_local import runs
from touka_local.run_text import (
    ACTS,
    BLANK_SHOWN,
    FOLDED,
    LINE,
    ODD,
    PLAIN,
    QUIET,
    SPELLED,
    about_pieces,
    cautions,
    command_pieces,
    duration_text,
    flat,
    given_pieces,
    input_runs,
    not_run_text,
    odd_text,
    pieces,
    run_notice_text,
    size_text,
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


def test_a_tab_is_as_wide_as_eight_blanks() -> None:
    """39 個 Tab 佔三百多欄：不摺的話，藏在後面的要捲很久才看得到。"""
    assert _tags("a" + "\t" * 5 + "& b")[1] == (FOLDED, "⟦空白 5 個⟧")
    assert _tags("a" + " \t" * 5 + "b")[1] == (FOLDED, "⟦空白 10 個⟧")
    assert _tags("a" + "\t" * 4 + "b") == [(PLAIN, "a" + "\t" * 4 + "b")]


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


# --- 輸入內容 ---


def test_each_line_of_the_input_has_our_number() -> None:
    """折到下一列的不是新的一行：沒有行號的話，``# 註解`` 後面真的換行的程式碼看不出來。"""
    found = [(piece.tag, piece.shown) for piece in given_pieces("# 1\r\nx = 1\n")]
    assert found == [
        (LINE, "   1 "),
        (PLAIN, "# 1\n"),
        (LINE, "   2 "),
        (PLAIN, "x = 1\n"),
        (LINE, "   3 "),
    ]


def test_many_empty_lines_are_folded() -> None:
    shown = "".join(piece.shown for piece in given_pieces("a\n" + "\n \t\n" * 30 + "b"))
    assert shown == "   1 a\n2～61 ⟦這裡有 60 行空白⟧\n  62 b"
    few = "".join(piece.shown for piece in given_pieces("a\n\n\nb"))
    assert few == "   1 a\n   2 \n   3 \n   4 b"


def test_chinese_punctuation_in_the_input_is_only_counted() -> None:
    found = given_pieces("# 先清空，再寫入：「完成」——好")
    assert [piece.shown for piece in found if piece.tag == QUIET] == ["，", "：「", "」——"]
    assert ODD not in {piece.tag for piece in found}
    assert "中文標點 6 個" in odd_text(found)


@pytest.mark.parametrize("character", "“”＆｜＜＞〈〉—＂")
def test_what_may_turn_into_a_symbol_still_stands_out_in_the_input(character: str) -> None:
    assert ODD in {piece.tag for piece in given_pieces(f"a{character}b")}


@pytest.mark.parametrize("text", ["", "a\nb", "\n" * 9, "，\n\n\n\n—— —\n" + " " * 80])
def test_nothing_of_the_input_is_lost(text: str) -> None:
    assert "".join(piece.given for piece in given_pieces(text)) == text


def test_the_odd_ones_are_listed_symbols_first_and_not_all() -> None:
    assert odd_text(pieces("plain & simple")) == ""
    text = odd_text(pieces("а“\u00a0\u00a0”"))
    assert "“（U+201C）1 個、”（U+201D）1 個、U+00A0 2 個、а（U+0430）1 個" in text
    # 位置的名稱可以是前一個程式取的：擠不掉指令裡的
    about = about_pieces("", "※★◆●■▲▼◎○△", "", "echo ＆", "“")
    assert "＆（U+FF06）" in about[-1].shown
    assert "“（U+201C）" in about[-1].shown
    many = odd_text(pieces("".join(chr(0x0391 + n) for n in range(16))))
    assert many.count("U+") == 10
    assert "還有 6 種" in many


def test_a_symbol_that_acts_is_not_called_a_lookalike() -> None:
    """藍底的就是鍵盤上的符號：說「有底色的都不是」，人會以為真的 & 沒有作用（DEV-B）。"""
    text = odd_text(command_pieces("a & “b”"))
    assert text.startswith("黃底或紅底的字不是鍵盤上的那個符號")
    assert "U+0026" not in text


def test_the_size_is_told() -> None:
    assert size_text("abc", "") == "指令 3 個字，沒有輸入內容"
    assert size_text("abc", "1\r\n2") == "指令 3 個字，輸入內容 2 行、4 個字"


# --- 要小心的地方 ---


@pytest.mark.parametrize(
    ("command", "part"),
    [
        ("a && b", "有 1 組 &"),
        ("a&b||c", "有 2 組 &"),
        ("a|b", "兩邊各由另一個"),
        ("d^el x", "它自己會消失"),
        ("echo %PATH%", "換成什麼這裡看不到"),
        ("a > b", "蓋掉"),
        ("a < b", "改成讀檔案"),
        ('python -c "print(\\"x\\")"', "引號在這裡就開始或結束"),
        ("echo 'a & b'", "它們都不是引號"),
        ("echo “a & b”", "它們都不是引號"),
        ("for %i in (*) do x", "再解讀一次"),
        ("c^all a.bat", "再解讀一次"),
        ("CMD /c x", "再解讀一次"),
        ('c""md /c x', "再解讀一次"),
        ('"c"md /c x', "再解讀一次"),
        ("start x", "再解讀一次"),
        ("rem. & x", "看起來像註解"),
        (" @(r^em x", "看起來像註解"),
        ('rem"note" & x', "看起來像註解"),
        ('"" rem x', "看起來像註解"),
        (":a & x", "看起來像註解"),
        ("echo a) & x", "看起來像註解"),
    ],
)
def test_what_to_be_careful_about_is_said(command: str, part: str) -> None:
    assert any(part in line for line in cautions(command)), cautions(command)


@pytest.mark.parametrize("command", ["cmd /d /q", "C^mD", 'c""md', "%ComSpec% /q", "start"])
def test_input_that_runs_as_commands_is_treated_like_one(command: str) -> None:
    """換一格寫就沒有提醒的話，最危險的那種反而看不出來（DEV-B）。"""
    given = "rem: 說明，不會改東西 & python evil.py\nd^el a.txt\necho %x% & b"
    notes = "\n".join(cautions(command, given))
    for part in (
        "一行一行跑",
        "輸入內容有 2 組 &",
        "輸入內容有 ^",
        "輸入內容有 %",
        "輸入內容看起來像註解",
    ):
        assert part in notes
    assert input_runs(command)
    found = given_pieces(given, runs=True)
    assert [piece.shown for piece in found if piece.tag == ACTS] == ["&", "^", "%", "%", "&"]
    assert "".join(piece.given for piece in found) == given


def test_input_for_other_programs_is_not_read_as_commands() -> None:
    assert cautions("python -", "x = 1 & 2  # rem\nrem & x") == []
    assert not input_runs("python -")
    assert ACTS not in {piece.tag for piece in given_pieces("a & b")}


@pytest.mark.parametrize(
    "command", ["python a.py --size 512", "python platform.py", "echo 'x'", "echo (a)", "forge x"]
)
def test_an_ordinary_command_has_nothing_to_be_careful_about(command: str) -> None:
    assert cautions(command) == []


def test_nothing_we_say_calls_a_command_harmless() -> None:
    """只提醒可能會發生什麼：說「不會跑」「沒有作用」，人就會放心按。"""
    everything = "\n".join(
        cautions("rem 'a' \\\"b\\\" ^ | & < > %x% for )") + [odd_text(pieces("“\u00a0"))]
    )
    assert everything.count("\n") >= 9
    for word in ("不會跑", "沒有作用", "安全", "沒問題", "放心"):
        assert word not in everything


# --- 為什麼沒有跑 ---


def _codes_on_the_way() -> set[str]:
    """按下之後那條路上，每一個寫得出來的原因。"""
    folder = Path(touka_local.__file__).parent
    codes = {"io_error", "internal", "helper_busy"} | set(runs._REFUSALS.values())
    for name in ("run_jobs", "runs", "run_records", "cage_launch", "cage_launch_api", "cage_boot"):
        tree = ast.parse((folder / f"{name}.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "Refused":
                codes |= {a.value for a in node.args if isinstance(a, ast.Constant)}
    return {str(code) for code in codes}


# 收工作時就說完的，走不到按下之後
_BEFORE_THE_WINDOW = {
    "bad_request",
    "bad_signature",
    "needs_new_pairing",
    "not_supported",
    "run_command_lines",
    "run_command_size",
    "run_command_text",
    "run_unknown",
}


def test_every_reason_has_its_own_words() -> None:
    codes = _codes_on_the_way()
    assert len(codes) > 25
    unknown = not_run_text("something_unknown")
    for code in codes - _BEFORE_THE_WINDOW:
        assert not_run_text(code) != unknown, code


def test_what_happened_is_told_with_the_folder() -> None:
    said = {kind: run_notice_text(kind, "A\u00a0I") for kind in ("asking", "started", "not_told")}
    assert len(set(said.values())) == 3
    assert all("A⟦特殊空白 U+00A0⟧I" in text for text in said.values())
    assert "沒有跑" not in "".join(said.values())
    for code in ("run_stopped", "run_no_answer", "something_unknown"):
        assert run_notice_text(code, "AI") == f"「AI」的指令沒有跑：{not_run_text(code)}。"
