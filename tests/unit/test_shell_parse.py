"""拆句器搬到 ``utils/shell_parse`` 共用（ADR-0371）：底線與「只看不改」用同一份，拆法一字不變。

拆句結果用字面值鎖住（搬移前後同一組期望值）；``shell_words`` 另外標出沒加引號的萬用字元。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from src.utils.shell_parse import shell_statements, shell_words, substitutions

_HARD_FLOOR = Path(__file__).resolve().parents[2] / "ToukaProxy" / "src" / "utils" / "hard_floor.py"
_TOKENIZER = {
    "_shell_statements",
    "_paren_pairs",
    "_substitution_end",
    "_redirect_end",
    "_read_word_part",
    "_read_double_quoted",
    "_substitutions",
}


def test_hard_floor_has_no_tokenizer_of_its_own():
    tree = ast.parse(_HARD_FLOOR.read_text(encoding="utf-8"))
    defined = {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
    assert not defined & _TOKENIZER
    imported = {
        node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module
    }
    assert "src.utils.shell_parse" in imported


@pytest.mark.parametrize(
    ("text", "posix", "expected"),
    [
        ("ls -la", True, [["ls", "-la"]]),
        ("cat a | head -n 2", True, [["cat", "a"], ["head", "-n", "2"]]),
        ("echo \"a b\" 'c d'", True, [["echo", "a b", "c d"]]),
        ("echo $(id) x", True, [["echo", "$(id)", "x"]]),
        ("echo `id`", True, [["echo", "`id`"]]),
        ("ls > out 2>&1", True, [["ls"]]),
        ("a; b && c || d", True, [["a"], ["b"], ["c"], ["d"]]),
        ("echo hi # comment", True, [["echo", "hi"]]),
        ("echo a\\ b", True, [["echo", "a b"]]),
        ("type a\\b", False, [["type", "a\\b"]]),
        ("a\nb", True, [["a"], ["b"]]),
        ('echo "x\\"y"', True, [["echo", 'x"y']]),
        ("echo $'a'", True, [["echo", "a"]]),
    ],
)
def test_statements_are_unchanged(text: str, posix: bool, expected: list[list[str]]):
    assert shell_statements(text, posix=posix) == expected


def test_substitutions_take_the_outermost_ones():
    assert substitutions("echo $(a $(b)) `x`") == ["a $(b)", "x"]


def test_shell_words_marks_unquoted_globs():
    (words,) = shell_words("ls *.py \"a*\" 'b?' c\\*") or [[]]
    assert [w.text for w in words] == ["ls", "*.py", "a*", "b?", "c*"]
    assert [w.globbed for w in words[1:]] == [True, False, False, False]
    (brackets,) = shell_words('ls [ab] "[x]"') or [[]]
    assert [w.bracket for w in brackets[1:]] == [True, False]
    assert not any(w.bracket for w in words)


def test_shell_words_split_like_the_statements():
    statements = shell_words("cd sub && ls -la | head") or []
    assert [[w.text for w in s] for s in statements] == [["cd", "sub"], ["ls", "-la"], ["head"]]


@pytest.mark.parametrize("text", ['echo "a', "echo 'a", "echo a\\"])
def test_unbalanced_quote_is_none(text: str):
    assert shell_statements(text) is None
    assert shell_words(text) is None
