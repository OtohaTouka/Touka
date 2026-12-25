"""Long texts for a platform are cut into parts it accepts; which names are one soul."""

from __future__ import annotations

import random

import pytest
from src.utils.agent_spellings import is_same_agent
from src.utils.sns_split import MAX_SNS_PARTS, OMITTED_NOTE, split_message
from src.utils.text_position import utf16_len

EMOJI = "😀"


@pytest.mark.parametrize("text", ["", "   ", "\n\n", "hi", "a" * 2000, EMOJI * 1000])
def test_short_text_is_one_part(text):
    parts, omitted = split_message(text, 2000)
    assert parts == ([text] if text.strip() else []) and not omitted


@pytest.mark.parametrize(("length", "limit", "sizes"), [
    (2001, 2000, [2000, 1]), (2500, 2000, [2000, 500]), (4097, 4096, [4096, 1]),
])
def test_hard_cut(length, limit, sizes):
    parts, omitted = split_message("a" * length, limit)
    assert [len(p) for p in parts] == sizes and not omitted


def test_emoji_is_never_cut_in_half():
    parts, omitted = split_message("a" + EMOJI * 2500, 2000)
    assert [utf16_len(p) for p in parts] == [1999, 2000, 1002]
    assert "".join(parts) == "a" + EMOJI * 2500 and not omitted
    assert all(p.encode("utf-8") for p in parts)


@pytest.mark.parametrize(("text", "parts"), [
    ("aaaa bbbb\ncc", ["aaaa bbbb", "cc"]),        # newline before the blank
    ("aaaaaa bbbb", ["aaaaaa", "bbbb"]),           # blank
    ("a\nbbbbbbbbbbbb", ["a\nbbbbbbbb", "bbbb"]),  # a newline in the first half is not used
    ("aaaaaaaaaa\nbb", ["aaaaaaaaaa", "bb"]),      # the break sits right after a full part
    ("a" * 10 + " " * 25 + "b", ["a" * 10, "  b"]),  # blank-only parts are not sent
    ("中中中中中中　文文文文文", ["中中中中中中", "文文文文文"]),
])
def test_where_it_is_cut(text, parts):
    assert split_message(text, 10) == (parts, False)


def test_part_limit_and_note():
    limit = 100
    exact = "b" * (limit * MAX_SNS_PARTS)
    assert split_message(exact, limit) == ([exact[:limit]] * MAX_SNS_PARTS, False)
    assert split_message(exact + " \n ", limit).omitted is False  # only blanks were left
    parts, omitted = split_message(exact + "c", limit)
    assert omitted and len(parts) == MAX_SNS_PARTS
    assert parts[-1].endswith(OMITTED_NOTE) and all(utf16_len(p) <= limit for p in parts)
    assert parts[:-1] == [exact[:limit]] * (MAX_SNS_PARTS - 1)


def test_random_texts_keep_every_visible_character():
    rnd = random.Random(38)  # noqa: S311
    for _ in range(400):
        text = "".join(rnd.choices("ab中" + EMOJI + " \n\t　", k=rnd.randrange(400)))
        parts, omitted = split_message(text, 64)
        assert not omitted and all(p.strip() and utf16_len(p) <= 64 for p in parts)
        assert "".join("".join(parts).split()) == "".join(text.split())


def test_long_input_ends_soon():
    """300,000 of one character: never more than the part limit (and it does not hang)."""
    for unit in ("a", " ", "\n", EMOJI, "\r\n"):
        parts, _omitted = split_message(unit * 300_000, 2000)
        assert len(parts) <= MAX_SNS_PARTS


@pytest.mark.parametrize(("one", "other", "same"), [
    ("Alice", "Alice", True), ("ToukaSoulAlice", "Alice", True), ("Alice", "ToukaSoulAlice", True),
    ("Alice", "alice", False), ("Alice", "Bob", False), ("", "Alice", False),
])
def test_same_agent(one, other, same):
    assert is_same_agent(one, other) is same
