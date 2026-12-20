"""背景指令給畫面看的文字（ADR-0363 PR 2b）：遮金鑰在截短之前，控制字元不能把金鑰切開."""

from __future__ import annotations

import pytest
from src.utils import command_preview
from src.utils.command_preview import READ_CHARS, SHOWN_CHARS, last_line, shown_command
from src.utils.secrets import SecretScanIncompleteError

KEY = "sk-" + "a1B2c3D4" * 5
WHOLE_ONLY = "AKIA" + "A1B2" * 4  # 長度剛好才認得：切掉一點就對不上樣式


def test_the_start_of_the_command_on_one_line():
    assert shown_command("echo  a \\\n  && ls\n") == "echo a \\ && ls"
    assert shown_command("x" * 5_000) == "x" * SHOWN_CHARS


@pytest.mark.parametrize("key", [KEY, WHOLE_ONLY])
@pytest.mark.parametrize("before", [0, SHOWN_CHARS - 10])
def test_a_key_is_hidden_before_the_text_is_cut(before: int, key: str):
    """先截短的話，切在中間的金鑰對不上樣式，前半段就露出來."""
    shown = shown_command("y" * before + " " + key)
    assert key[:4] not in shown
    assert "1B2" not in shown


@pytest.mark.parametrize(
    ("output", "line"),
    [
        ("", None),
        ("\n \r\n", None),
        ("one\ntwo\n\n", "two"),
        ("10%\r55%\r90%", "90%"),  # 進度列蓋掉自己
        ("a\x1b7b\x1b8c", "abc"),
        ("\x1b[32mgreen\x1b(B\x1b[m\n\x1b]0;title\x07", "green"),
        (f"token: {KEY}", "[REDACTED]"),
        ("a" * 150 + "b" * SHOWN_CHARS, "b" * SHOWN_CHARS),  # 很長的一行看結尾
    ],
)
def test_the_last_line_with_text(output: str, line: str | None):
    assert last_line(output) == line


@pytest.mark.parametrize("label", ["RSA PRIVATE KEY", "PGP PRIVATE KEY BLOCK"])
def test_a_private_key_whose_end_is_out_of_sight_is_hidden(label: str):
    shown = shown_command(f"cat <<EOF\n-----BEGIN {label}-----\n" + "a1B2c3D4\n" * 1_000)
    assert shown.startswith("cat <<EOF")
    assert "a1B2" not in shown


def test_text_that_could_not_be_scanned_is_not_shown(monkeypatch: pytest.MonkeyPatch):
    def _stopped(_text: str) -> str:
        raise SecretScanIncompleteError

    monkeypatch.setattr(command_preview, "mask_found_secrets", _stopped)
    assert shown_command("deploy now") == "<redacted>"


def test_control_characters_cannot_hide_a_key_from_the_mask():
    shown = last_line(f"key is {KEY[:10]}\x1b[1m{KEY[10:]}")
    assert shown is not None
    assert "a1B2" not in shown


@pytest.mark.parametrize(
    ("after", "line"),
    [("z" * (READ_CHARS - 20), "z" * SHOWN_CHARS), (" " * (READ_CHARS - 20), None)],
)
def test_half_a_key_at_the_start_of_the_window_is_never_shown(after: str, line: str | None):
    """只看結尾一段：視窗切到金鑰中間，半截對不上樣式，也不能顯示（後面全是空白也一樣）."""
    assert last_line(KEY + after) == line


def test_half_a_key_at_the_end_of_a_long_command_is_never_shown():
    assert shown_command("run" + " " * (READ_CHARS - 13) + KEY) == "run"
