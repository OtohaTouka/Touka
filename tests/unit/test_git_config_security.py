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
from src.utils.time_utils import get_monotonic_ms

from tests.support.real_git import real_git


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


@pytest.mark.parametrize(
    "version", ["²".encode(), "٠".encode(), b"9" * 5000, b"+1", b" 0x1"]
)
def test_the_format_version_must_be_ascii_digits(version):
    """``isdigit`` 收上標與其他文字的數字（``int()`` 丟例外或當成 0）：只收 1～9 個 ASCII 數字."""
    data = b"[core]\n\trepositoryformatversion = " + version + b"\n"
    assert _reason(data) == git_objects.GIT_INVALID


def test_a_config_of_only_newlines_is_linear():
    """以前找 include 段的正規式遇到全是換行是平方時間（256 KiB 約 45 秒、拿著 GIL）."""
    started = get_monotonic_ms()
    found = parse_config(b"\n" * git_config.MAX_CONFIG_BYTES)
    assert get_monotonic_ms() - started < 3000  # 本機約 0.1 秒
    assert not found.has_include


def test_an_include_section_without_keys_is_still_noted():
    assert parse_config(b"[core]\n  [ Include ]\n").has_include


@pytest.mark.parametrize(
    "data",
    [
        b"[core]\n# note \\\n\tworktree = /outside\n",  # 整行註解藏住下一行的鍵
        b"[core]\n\tbare = false ; note \\\n\tworktree = /outside\n",  # 行內註解
        b'[remote "o"]\n\turl = x # note \\\n\tpromisor = true\n',
        b"[core]\n; note \\\n[extensions]\n\tobjectformat = sha256\n",  # 藏住段頭
        b"[core] # note \\\n\tbare = true\n",  # 段頭後的註解
        b"[core]\n\tbare \\\n= true\n",  # 只有鍵名：git 不接行
    ],
)
def test_a_backslash_ending_a_comment_is_invalid(data):
    """git 只在值裡接行、註解裡不接；結尾是反斜線的註解看不懂就不猜，免得藏住下一行."""
    assert _reason(data) == git_objects.GIT_INVALID


CONTINUED = [
    b'[core]\n\tworktree = "a ; \\\nb" \\\n  c ; comment\n',
    b"[core]\n\tworktree = \\\n   lead\n",
    b"[core]\n\tworktree = x\\\\\n",
    b'[core]\n\tworktree = "q\\\\" tail \\\n',
]


@pytest.mark.parametrize("data", CONTINUED)
def test_values_continue_across_lines_like_git(data):
    expected = {
        CONTINUED[0]: "a ; b   c",
        CONTINUED[1]: "lead",
        CONTINUED[2]: "x\\",
        CONTINUED[3]: "q\\ tail ",  # 接行前的空白 git 會留下
    }
    assert parse_config(data).worktree == expected[data]


@pytest.mark.parametrize("data", CONTINUED)
def test_values_match_real_git(tmp_path, monkeypatch, data):
    git = real_git(monkeypatch, tmp_path / "git-home")
    config = tmp_path / "config"
    config.write_bytes(data)
    shown = git(tmp_path, "config", "--file", str(config), "--get", "core.worktree")
    assert parse_config(data).worktree == shown.stdout.decode("utf-8").removesuffix("\n")


def test_too_many_entries_is_too_large():
    data = b"[core]\n" + b"".join(f"\tk{i} = v\n".encode() for i in range(6))
    assert _reason(data, max_entries=5) == git_objects.GIT_TOO_LARGE
