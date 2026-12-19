"""gitignore 自寫比對（讀 git，ADR-0341 PR 1b）：語意、和真 git 對照、上限與經過時間.

規則檔是代理人寫得到的，比對不用 ``re``（不放 GIL）也不用 pathspec（特殊寫法會拖住）：每條規則
編成位元 NFA，時間和「規則數 × 路徑長」成正比；規則太多、太長、``**`` 太多或工作量超過上限就丟
``IgnoreLimitError``（呼叫端把新檔標成「不列」）。真 git 只在沙盒 tmp 跑（``real_git`` 隔離設定）。
"""

from __future__ import annotations

import contextlib
import gc
import os
import sys
from typing import TYPE_CHECKING

import pytest
from src.utils import git_ignore
from src.utils.git_ignore import IgnoreLimitError, Ignores
from src.utils.time_utils import get_monotonic_ms

from tests.support.real_git import real_git

if TYPE_CHECKING:
    from pathlib import Path


def _ignores(text: str, base: tuple[str, ...] = (), *, fold: bool = False) -> Ignores:
    ignores = Ignores(ignorecase=fold)
    ignores.add(base, text.encode())
    return ignores


def _is(text: str, path: str, *, is_dir: bool = False, fold: bool = False) -> bool:
    return _ignores(text, fold=fold).ignored(tuple(path.split("/")), is_dir)


@pytest.mark.parametrize(
    ("rules", "path", "is_dir", "expected"),
    [
        ("*.log", "a.log", False, True),
        ("*.log", "src/a.log", False, True),
        ("*.log", "a.logx", False, False),
        ("/build", "build", True, True),
        ("/build", "src/build", True, False),
        ("build/", "build", False, False),
        ("build/", "src/build", True, True),
        ("doc/*.txt", "doc/a.txt", False, True),
        ("doc/*.txt", "doc/x/a.txt", False, False),
        ("doc/*.txt", "src/doc/a.txt", False, False),
        ("**/foo", "foo", False, True),
        ("**/foo", "a/b/foo", False, True),
        ("a/**/b", "a/b", False, True),
        ("a/**/b", "a/x/y/b", False, True),
        ("a/**", "a/x/y", False, True),
        ("a/**", "a", True, False),
        ("a/**b", "a/x/b", False, False),  # ** 後面不是斜線：當一般的 *
        ("a**b", "axxb", False, True),
        ("a/b**", "a/bc/d", False, False),  # 走訪時資料夾 a/bc 本身先被比到（見對照測試）
        ("a/b**", "a/bc", True, True),
        ("c/**y", "c/x/y", False, False),
        ("foo**/bar", "foo/x/bar", False, False),  # ** 前面不是斜線：當一般的 *
        ("foo**/bar", "foobar", False, False),
        ("foo**/bar", "fooX/bar", False, True),
        ("[Ll]ibrary/", "Library", True, True),
        ("[!a]*.c", "b.c", False, True),
        ("[!a]*.c", "a.c", False, False),
        ("[^a]*.c", "a.c", False, False),
        ("[a-c]x", "bx", False, True),
        ("[a-c]x", "dx", False, False),
        ("[]]x", "]x", False, True),
        ("[a\\-c]x", "-x", False, True),  # 字元集裡的跳脫：- 不是範圍
        ("[a\\-c]x", "bx", False, False),
        ("[[:digit:]]*", "9z", False, True),
        ("[[:bogus:]]*", "9z", False, False),  # 寫壞的字元類：git 不比對
        ("[abc", "[abc", False, False),  # 沒有結尾的 [
        ("a[/]b", "a/b", False, False),
        ("\\#x", "#x", False, True),
        ("#x", "#x", False, False),
        ("\\!x", "!x", False, True),
        ("x\\ ", "x ", False, True),
        ("x  ", "x", False, True),
        ("x\t", "x", False, False),  # 只去掉空格
        ("?", "a", False, True),
        ("a?c", "a/c", False, False),
        ("*", "anything/at/all", False, True),
        ("a\\", "a", False, False),  # 結尾的反斜線
        ("*.log\n!keep.log", "keep.log", False, False),
        ("*.log\n!keep.log", "x.log", False, True),
        ("!keep.log\n*.log", "keep.log", False, True),  # 最後一條比到的算數
        ("\ufeff*.log", "a.log", False, True),
        ("*.log\r\n", "a.log", False, True),
    ],
)
def test_rule_semantics(rules, path, is_dir, expected):
    assert _is(rules, path, is_dir=is_dir) is expected


def test_ignorecase_folds_patterns_paths_and_sets():
    assert _is("*.LOG", "a.log", fold=True)
    assert _is("[a-c]x", "BX", fold=True)
    assert _is("[[:upper:]]x", "ax", fold=True)
    assert not _is("*.LOG", "a.log")


def test_nearer_files_beat_farther_ones_and_exclude_is_last():
    ignores = Ignores(ignorecase=False)
    ignores.add(None, b"*.cfg\n!keep.txt\n")
    ignores.add((), b"*.txt\n")
    ignores.add(("sub",), b"!*.txt\n")
    assert ignores.ignored(("a.txt",), False)
    assert not ignores.ignored(("sub", "a.txt"), False)
    assert ignores.ignored(("keep.txt",), False)  # 根的 .gitignore 先於 info/exclude
    assert ignores.ignored(("sub", "x.cfg"), False)
    # 有斜線的規則相對自己的資料夾
    ignores.add(("sub",), b"/local\n")
    assert ignores.ignored(("sub", "local"), False)
    assert not ignores.ignored(("sub", "deeper", "local"), False)


@pytest.mark.parametrize(
    "text",
    [
        "x" * (git_ignore.MAX_RULE_CHARS + 1),
        "/".join(["**"] * (git_ignore.MAX_DOUBLE_STARS + 1)),
        "a\n" * (git_ignore.MAX_RULES + 1),
    ],
)
def test_rule_limits_refuse_the_whole_repo(text):
    with pytest.raises(IgnoreLimitError):
        _ignores(text)


def test_limits_count_across_files():
    ignores = Ignores(ignorecase=False)
    ignores.add((), b"a\n" * git_ignore.MAX_RULES)
    with pytest.raises(IgnoreLimitError):
        ignores.add(("sub",), b"b\n")


def test_work_budget_stops_matching():
    ignores = Ignores(ignorecase=False, max_work=1000)
    ignores.add((), "\n".join(f"*[a-z]*{i}?" for i in range(50)).encode())
    with pytest.raises(IgnoreLimitError):
        for i in range(1000):
            ignores.ignored((f"file{i}-name.txt",), False)


@contextlib.contextmanager
def _no_gc():
    enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if enabled:
            gc.enable()


def _elapsed_ms(action) -> float:
    with _no_gc():
        started = get_monotonic_ms()
        with contextlib.suppress(IgnoreLimitError):
            action()
        return get_monotonic_ms() - started


def test_hostile_rules_are_bounded_in_time():
    """最長的規則、最多的 ``**``、大範圍字元集對最長的路徑：線性，幾十毫秒內."""
    long_path = tuple(["a" * 200] * 20)
    rules = [
        "*a" * (git_ignore.MAX_RULE_CHARS // 2 - 1) + "b",
        "/".join(["**", "a"] * git_ignore.MAX_DOUBLE_STARS) + "/b",
        "[\x00-\U0010ffff]" * 100 + "b",
        "?" * 1000 + "b",
    ]
    for rule in rules:
        ignores = _ignores(rule)
        assert _elapsed_ms(lambda i=ignores: i.ignored(long_path, False)) < 2000


def test_many_rules_against_many_paths_hit_the_budget_quickly():
    """1 萬條規則對 2 萬條路徑：工作量上限先到，幾秒內停下（不靠逾時；平常不到 1 秒）."""
    text = "\n".join(f"*x*y*z*{i}[ab]" for i in range(git_ignore.MAX_RULES))
    ignores = _ignores(text)

    def run():
        for i in range(20_000):
            ignores.ignored(("src", f"some-long-file-name-{i}.txt"), False)

    assert _elapsed_ms(run) < 10_000
    with pytest.raises(IgnoreLimitError):
        run()


# --- 和真 git 對照 --------------------------------------------------------------------------------

RULES = {
    (): "*.log\n!keep.log\n/build/\ndoc/*.txt\n**/cache\na/**/z\n[Tt]emp/\nfoo**/bar\n"
    "\\#hash\n\\!bang\n*.tmp   \n# comment\nbr[a-c]ket?\nq/b**\nr/**y\n",
    ("sub",): "!important.log\n/local\n*.cfg\n",
    ("deep", "x"): "!*.log\n",
}
EXCLUDE = "secret*\n"
FILES = [
    "a.log", "keep.log", "b.txt", "build/out.o", "src/build/y.o", "doc/a.txt", "doc/sub/b.txt",
    "cache/c", "src/cache/d", "x/cache/e/f", "a/z", "a/q/z", "a/q/r/z", "Temp/t", "src/temp/t2",
    "foobar", "foo/k/bar", "fooX/bar", "#hash", "!bang", "sub/important.log", "sub/other.log",
    "sub/local", "sub/deeper/local", "sub/conf.cfg", "deep/x/y.log", "deep/z.log",
    "secret.txt", "src/secret2", "readme.md", "d.tmp", "bracket1", "brdcket1", "Library/x",
    "q/bc/d", "r/x/y", "r/xy",
]  # fmt: skip


def _not_ignored(root: Path, ignores: Ignores) -> set[str]:
    found: set[str] = set()

    def walk(parts: tuple[str, ...]) -> None:
        folder = root.joinpath(*parts)
        if (folder / ".gitignore").is_file():
            ignores.add(parts, (folder / ".gitignore").read_bytes())
        for entry in sorted(os.scandir(folder), key=lambda e: e.name):
            child = (*parts, entry.name)
            if entry.name == ".git":
                continue
            if entry.is_dir(follow_symlinks=False):
                if not ignores.ignored(child, True):
                    walk(child)
            elif not ignores.ignored(child, False):
                found.add("/".join(child))

    walk(())
    return found


@pytest.mark.parametrize("fold", [False, True])
def test_matches_real_git(tmp_path, monkeypatch, fold):
    git = real_git(monkeypatch, tmp_path / "home", (f"core.ignorecase={str(fold).lower()}",))
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    for name in FILES:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(b"x")
    for base, text in RULES.items():
        (root.joinpath(*base) / ".gitignore").write_text(text, encoding="utf-8", newline="")
    (root / ".git" / "info").mkdir(exist_ok=True)
    (root / ".git" / "info" / "exclude").write_text(EXCLUDE, encoding="utf-8", newline="")
    listed = git(root, "ls-files", "--others", "--exclude-standard", "-z").stdout
    expected = {name.decode() for name in listed.split(b"\0") if name}
    ignores = Ignores(ignorecase=fold)
    ignores.add(None, EXCLUDE.encode())
    assert _not_ignored(root, ignores) == expected
    assert "keep.log" in expected and "sub/important.log" in expected  # 對照組不是空的


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 不能建結尾是空格的檔名")
def test_escaped_trailing_space_matches_real_git(tmp_path, monkeypatch):
    git = real_git(monkeypatch, tmp_path / "home")
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    for name in ["x ", "x", "y", "y "]:
        (root / name).write_bytes(b"x")
    (root / ".gitignore").write_bytes(b"x\\ \ny  \n")
    listed = git(root, "ls-files", "--others", "--exclude-standard", "-z").stdout
    expected = {name.decode() for name in listed.split(b"\0") if name}
    assert _not_ignored(root, Ignores(ignorecase=False)) == expected
