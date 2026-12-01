"""讀 repo 自己的 ``.git/config``（``utils/git_config.py``）.

只讀 repo 的 config，不跟隨 include（有 include 只記下 ``has_include``，狀態算成「近似」）、不讀全域
設定。用到的鍵：``core.repositoryformatversion``、``extensions.*``、``core.worktree``、``core.bare``、
``core.filemode``、``core.autocrlf``、``remote.*.promisor``。``unsupported`` 回 git 寫入工具不支援的
原因（版本不是 0、有 extensions、promisor、``core.worktree``、``core.bare``）。
"""

from __future__ import annotations

import pytest
from src.utils import git_config, git_objects
from src.utils.git_config import parse_config
from src.utils.git_objects import GitReadError


def _reason(data: bytes, **kwargs) -> str:
    with pytest.raises(GitReadError) as raised:
        parse_config(data, **kwargs)
    return raised.value.reason


def test_a_plain_repository_config():
    data = b"""[core]
\trepositoryformatversion = 0
\tfilemode = false
\tbare = false
\tlogallrefupdates = true
\tautocrlf = input
[remote "origin"]
\turl = https://example.com/x.git
\tfetch = +refs/heads/*:refs/remotes/origin/*
"""
    found = parse_config(data)
    assert found.format_version == 0 and found.filemode is False and found.bare is False
    assert found.autocrlf == "input" and found.worktree is None
    assert not found.promisor and not found.has_include and found.extensions == ()
    assert found.unsupported() is None


def test_names_are_case_insensitive_and_subsections_are_not():
    data = b'[CORE]\n\tFileMode = TRUE\n[Remote "Origin"]\n\tPromisor = yes\n[core.Bare]\n'
    found = parse_config(data)
    assert found.filemode is True and found.promisor


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b"[core]\n\trepositoryformatversion = 1\n", git_config.UNSUPPORTED_VERSION),
        (b"[extensions]\n\tobjectformat = sha256\n", git_config.UNSUPPORTED_EXTENSIONS),
        (b"[extensions]\n\tworktreeConfig\n", git_config.UNSUPPORTED_EXTENSIONS),
        (b'[remote "o"]\n\tpromisor = true\n', git_config.UNSUPPORTED_PROMISOR),
        (b"[core]\n\tworktree = ../outside\n", git_config.UNSUPPORTED_WORKTREE),
        (b"[core]\n\tbare = true\n", git_config.UNSUPPORTED_BARE),
    ],
)
def test_unsupported_repositories_are_named(data, reason):
    assert parse_config(data).unsupported() == reason


def test_includes_are_noted_and_not_followed():
    data = (
        b"[include]\n\tpath = /etc/evil\n"
        b'[includeIf "gitdir:/x/"]\n\tpath = y\n[core]\n\tbare = false\n'
    )
    found = parse_config(data)
    assert found.has_include and found.bare is False


def test_values_quotes_escapes_and_comments():
    data = b'[core]\n\tworktree = "a \\"b\\" ; not comment" ; comment\n\tautocrlf = true # c\n'
    found = parse_config(data)
    assert found.worktree == 'a "b" ; not comment' and found.autocrlf == "true"


def test_continuation_lines_join():
    data = b"[core]\n\tworktree = a\\\nb\n"
    assert parse_config(data).worktree == "ab"


def test_a_key_without_value_is_true():
    assert parse_config(b"[core]\n\tbare\n").bare is True


def test_the_last_value_wins():
    assert parse_config(b"[core]\nbare = true\n[core]\nbare = false\n").bare is False


@pytest.mark.parametrize(
    "data",
    [
        b"[core\n",
        b"bare = true\n",
        b"[core]\n\tbare = maybe\n",
        b"[core]\n\t1bad = x\n",
        b'[core]\n\tworktree = "unterminated\n',
        b"[core]\n\tworktree = a\\q\n",
        b'[remote "a\nb"]\n',
        b"[core]\n\trepositoryformatversion = x\n",
        b"\xff\xfe",
        b"[core]\n\tbare = \0\n",
    ],
)
def test_broken_configs_are_invalid(data):
    assert _reason(data) == git_objects.GIT_INVALID


def test_too_many_entries_is_too_large():
    data = b"[core]\n" + b"".join(f"\tk{i} = v\n".encode() for i in range(6))
    assert _reason(data, max_entries=5) == git_objects.GIT_TOO_LARGE
