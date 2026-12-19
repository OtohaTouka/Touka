"""逐行比對（讀 git，ADR-0341 PR 1b）：最短編輯、hunk 格式、上限、經過時間、和真 git 對照.

內容是代理人寫得到的；比對全在 Python，兩邊 ≤ 256 KiB、≤ 2,000 行、編輯距離 ≤ 1,000，否則回
None（只給「太大」）。真 git 只在沙盒 tmp 跑（``real_git`` 隔離設定）。
"""

from __future__ import annotations

import random
import re

import pytest
from src.utils import git_diff
from src.utils.git_diff import NO_NEWLINE, is_binary, text_diff
from src.utils.time_utils import get_monotonic_ms

from tests.support.real_git import real_git


def _lcs(a: list[bytes], b: list[bytes]) -> int:
    row = [0] * (len(b) + 1)
    for x in a:
        prev, row = row, [0]
        for j, y in enumerate(b):
            row.append(prev[j] + 1 if x == y else max(prev[j + 1], row[j]))
    return row[-1]


def _apply(old: bytes, lines: tuple[str, ...]) -> bytes:
    """把 hunk 套回舊內容（測試用，只認這裡產生的格式）."""
    src = old.split(b"\n")
    src = [line + b"\n" for line in src[:-1]] + ([src[-1]] if src[-1] else [])
    out: list[bytes] = []
    pos, last = 0, ""
    for line in lines:
        if line != NO_NEWLINE:
            last = line[0]
        if line.startswith("@@"):
            found = re.match(r"@@ -(\d+)(?:,(\d+))? ", line)
            start, count = int(found.group(1)), int(found.group(2) or 1)
            start = start if count == 0 else start - 1
            out += src[pos:start]
            pos = start
        elif line == NO_NEWLINE:
            if last != "-":
                out[-1] = out[-1].removesuffix(b"\n")
        elif line[0] in " -":
            pos += 1
            if line[0] == " ":
                out.append(line[1:].encode() + b"\n")
        else:
            out.append(line[1:].encode() + b"\n")
    out += src[pos:]
    return b"".join(out)


def _lines(data: bytes) -> list[bytes]:
    parts = data.split(b"\n")
    return [p + b"\n" for p in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def test_random_edits_are_minimal_and_reconstruct():
    rng = random.Random(20261202)
    for _ in range(300):
        old = b"".join(rng.choices([b"a\n", b"b\n", b"c\n", b"d\n"], k=rng.randint(0, 25)))
        new = b"".join(rng.choices([b"a\n", b"b\n", b"c\n", b"e\n"], k=rng.randint(0, 25)))
        found = text_diff(old, new)
        a, b = _lines(old), _lines(new)
        assert found.additions + found.deletions == len(a) + len(b) - 2 * _lcs(a, b)
        assert _apply(old, found.lines) == new


def test_missing_final_newline_counts_and_is_marked():
    found = text_diff(b"a\nb", b"a\nb\n")
    assert (found.additions, found.deletions) == (1, 1)
    assert found.lines == ("@@ -1,2 +1,2 @@", " a", "-b", NO_NEWLINE, "+b")
    assert _apply(b"a\nb", found.lines) == b"a\nb\n"


def test_carriage_returns_stay_in_the_line():
    found = text_diff(b"a\r\nb\r\n", b"a\r\nc\r\n")
    assert found.lines == ("@@ -1,2 +1,2 @@", " a\r", "-b\r", "+c\r")


def test_limits_give_none():
    big = b"x\n" * (git_diff.MAX_DIFF_LINES + 1)
    assert text_diff(big, b"") is None
    assert text_diff(b"a" * (git_diff.MAX_DIFF_BYTES + 1), b"") is None
    assert text_diff(b"a\0b", b"a") is None
    assert is_binary(b"x" * 7999 + b"\0") and not is_binary(b"x" * 8000 + b"\0")
    far_old = b"".join(b"o%d\n" % i for i in range(600))
    far_new = b"".join(b"n%d\n" % i for i in range(600))
    assert text_diff(far_old, far_new) is None  # 編輯距離 1,200
    near = b"".join(b"n%d\n" % i for i in range(500))
    assert text_diff(far_old[: len(near)], near) is not None


def test_added_and_deleted_files_past_the_distance_limit_still_count():
    """只有新增或只有刪除不用找編輯：1,500 行的新檔、刪檔也有行數（距離上限只限兩邊都有的）."""
    text = b"".join(b"line %d\n" % i for i in range(1500))
    added, deleted = text_diff(b"", text), text_diff(text, b"")
    assert (added.additions, added.deletions) == (1500, 0)
    assert (deleted.additions, deleted.deletions) == (0, 1500)
    assert added.lines[0] == "@@ -0,0 +1,1500 @@" and deleted.lines[0] == "@@ -1,1500 +0,0 @@"
    first = b"".join(b"line %d\n" % i for i in range(100))
    grown = text_diff(first, text)  # 開頭相同，後面只有新增
    assert (grown.additions, grown.deletions) == (1400, 0)


def test_output_is_capped_at_max_lines():
    old = b"".join(b"%d\n" % i for i in range(100))
    new = b"".join(b"%d!\n" % i for i in range(100))
    found = text_diff(old, new, max_lines=10)
    assert len(found.lines) == 10 and found.truncated
    assert (found.additions, found.deletions) == (100, 100)


def test_check_is_called_and_can_stop_the_work():
    calls = []

    def check():
        calls.append(1)
        if len(calls) > 3:
            raise TimeoutError

    old = b"".join(b"o%d\n" % i for i in range(50))
    with pytest.raises(TimeoutError):
        text_diff(old, old.replace(b"o", b"n"), check=check)


def test_worst_case_is_bounded_in_time():
    """距離剛好在上限內、兩邊都是 2,000 行：最壞情況也在數秒內."""
    rng = random.Random(7)
    old = [b"%d\n" % rng.randint(0, 3) for _ in range(git_diff.MAX_DIFF_LINES)]
    new = list(old)
    for i in rng.sample(range(len(new)), 450):
        new[i] = b"changed %d\n" % i
    started = get_monotonic_ms()
    found = text_diff(b"".join(old), b"".join(new))
    assert get_monotonic_ms() - started < 10_000
    assert found is not None and found.additions == 450
    # 完全不同的 2,000 行：跑滿 1,000 輪才放棄，仍有上限
    started = get_monotonic_ms()
    assert text_diff(b"a\n" * git_diff.MAX_DIFF_LINES, b"b\n" * git_diff.MAX_DIFF_LINES) is None
    assert get_monotonic_ms() - started < 10_000


CASES = {
    "middle": (b"one\ntwo\nthree\nfour\nfive\n", b"one\ntwo\nTHREE\nfour\nfive\n"),
    "append": (b"one\ntwo\n", b"one\ntwo\nthree\n"),
    "remove": (b"one\ntwo\nthree\n", b"one\nthree\n"),
    "no_newline": (b"one\ntwo", b"one\ntwo\nthree"),
    "two_hunks": (
        b"".join(b"line %d\n" % i for i in range(40)),
        b"".join(b"line %d%s\n" % (i, b"!" if i in {2, 30} else b"") for i in range(40)),
    ),
    "close_hunks": (
        b"".join(b"line %d\n" % i for i in range(40)),
        b"".join(b"line %d%s\n" % (i, b"!" if i in {10, 17} else b"") for i in range(40)),
    ),
    "from_empty": (b"", b"a\nb\n"),
    "to_empty": (b"a\nb\n", b""),
}


@pytest.mark.parametrize("name", list(CASES))
def test_matches_real_git(tmp_path, monkeypatch, name):
    git = real_git(monkeypatch, tmp_path / "home", ("core.autocrlf=false",))
    old, new = CASES[name]
    (tmp_path / "old").write_bytes(old)
    (tmp_path / "new").write_bytes(new)
    args = ("diff", "--no-index", "--no-color", "--no-indent-heuristic", "-U3")
    shown = git(tmp_path, *args, "old", "new", check=False).stdout.decode()
    hunks = shown.split("\n")
    hunks = hunks[next(i for i, line in enumerate(hunks) if line.startswith("@@")) :]
    expected = [re.sub(r"^(@@ [^@]+ @@).*$", r"\1", line) for line in hunks if line]
    numstat = git(tmp_path, "diff", "--no-index", "--numstat", "old", "new", check=False).stdout
    additions, deletions = map(int, numstat.split()[:2])
    found = text_diff(old, new)
    assert (found.additions, found.deletions) == (additions, deletions)
    assert list(found.lines) == expected
