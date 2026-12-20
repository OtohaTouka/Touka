"""git 從哪裡讀設定與 hook（ADR-0353 PR 4e）：只看名稱與字串，不碰磁碟。"""

from __future__ import annotations

import time

import pytest
from touka_local.git_files import is_git_folder, points_to, unusual_settings

ROOT = "D:\\AI\\ComfyUI"


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (["HEAD", "objects", "refs"], True),
        # commondir 指到的地方不用有 HEAD；名稱不分大小寫
        (["Objects", "REFS", "x"], True),
        (["head", "CommonDir"], True),
        (["HEAD", "objects"], False),
        (["HEAD", "refs"], False),
        (["commondir"], False),
        ([], False),
    ],
)
def test_the_shapes_git_accepts(names, expected) -> None:
    """2026-12-20 用 git 2.53 在暫存資料夾逐一試過。"""
    assert is_git_folder(names) is expected


def _listed(text: str) -> list[str]:
    return [f"{key} = {value}" for key, value in unusual_settings(text)]


ORDINARY = """
[core]
\trepositoryformatversion = 0
\tfilemode = false
\tbare = false
\tlogallrefupdates = true
\tsymlinks = false
\tignorecase = true
\tautocrlf = input
\tfsmonitor = true
[remote "origin"]
\turl = https://github.com/a/b.git
\tpushurl = git@github.com:a/b.git
\tfetch = +refs/heads/*:refs/remotes/origin/*
\tgh-resolved = base
[branch "main"]
\tremote = origin
\tmerge = refs/heads/main
\tvscode-merge-base = origin/main
\tgh-merge-base = dev
[submodule "libs/foo"]
\tactive = true
\turl = ssh://git@host/x
[user]
\tname = A
\temail = a@b
[lfs]
\trepositoryformatversion = 0
"""


def test_what_a_fresh_clone_has_is_not_listed() -> None:
    assert _listed(ORDINARY) == []


@pytest.mark.parametrize(
    "line",
    [
        "core.hookspath = .husky",
        "core.fsmonitor = tools/x",
        "core.worktree = ..",
        "core.symlinks = true",
        "core.protectntfs = false",
        "core.protecthfs = false",
        "core.sshcommand = x",
        "include.path = ../x",
        "includeif.gitdir:d/.path = x",
        "alias.st = !x",
        "pager.log = x",
        "remote.origin.url = ext::x",
        "remote.origin.url = D:/x",
        "remote.origin.url = http::x",
        "submodule.a.url = ../x",
        "submodule.a.update = !x",
        "remote.origin.uploadpack = x",
        "remote.origin.receivepack = x",
        "remote.origin.vcs = x",
        "remote.origin.proxy = x",
        "branch.main.mergeoptions = -s x",
        "branch.main.remote = https://x/y",
        "extensions.worktreeconfig = true",
        "user.signingkey = x",
        "http.proxy = x",
        "url.x.insteadof = y",
        "protocol.ext.allow = always",
        "lfs.url = x",
        "filter.x.clean = y",
        "credential.helper = !x",
        # git 以後加的新東西：不認得就列
        "brandnew.key = x",
    ],
)
def test_everything_not_known_to_be_harmless_is_listed(line) -> None:
    key, _equals, value = line.partition(" = ")
    section, _dot, name = key.rpartition(".")
    top, dot, sub = section.partition(".")
    header = f'[{top} "{sub}"]' if dot else f"[{top}]"
    assert _listed(f"{ORDINARY}\n{header}\n{name} = {value}\n") == [line]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("[core]hooksPath=x", ["core.hookspath = x"]),
        ("[CORE]\r\n  HooksPath   =  x  \r\n", ["core.hookspath = x"]),
        ("[core]\nhooksPath = a\\\nb", ["core.hookspath = ab"]),
        ('[core]\nhooksPath = "a b" # c', ["core.hookspath = a b"]),
        ('[core]\nhooksPath = "a#b;c"', ["core.hookspath = a#b;c"]),
        ('[core]\nhooksPath = a\\\\b\\"c', ['core.hookspath = a\\b"c']),
        ("[core]\nfoo", ["core.foo = "]),
        ('[a "b\\"]c"]\nx = 1', ['a.b"]c.x = 1']),
        # 舊寫法的子區段
        ("[remote.origin]\nurl = https://x/y\nvcs = z", ["remote.origin.vcs = z"]),
        ("# a = b\n; [core]\n[core] # x\n\n", []),
        ("x = 1\n[unfinished\ny = 2", [".x = 1", ".[unfinished = ", ".y = 2"]),
        ("", []),
    ],
)
def test_the_ways_a_setting_can_be_written(text, expected) -> None:
    assert _listed(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # 註解裡的反斜線不接下一行
        ("[core]\n# a \\\nhooksPath = x", ["core.hookspath = x"]),
        ("[core]\nbare = true ; a \\\nhooksPath = x", ["core.hookspath = x"]),
        # 兩個反斜線是一個字，不接下一行；三個才接
        ("[user]\nname = a\\\\\n[core]\nhooksPath = x", ["core.hookspath = x"]),
        ("[core]\nhooksPath = a\\\\\\\nb", ["core.hookspath = a\\b"]),
        ("[core]\nhooksPath = a\\\n\n", ["core.hookspath = a"]),
        # 結尾的特殊空白是名稱的一部分，git 真的會去那個資料夾
        ("[core]\nhooksPath = a\u3000 \t\r\n", ["core.hookspath = a\u3000"]),
        ("[core]\nhooksPath = a\xa0", ["core.hookspath = a\xa0"]),
        # 引號裡的也接，裡面的井字號不是註解
        ('[core]\r\nhooksPath = "a#\\\r\nb;c" ; d', ["core.hookspath = a#b;c"]),
        # git 只認 LF 換行
        *[
            (f'[core]\n# a{other}[branch "a"]\nrebase = x', ["core.rebase = x"])
            for other in "\v\f\r\x1c\x1d\x1e\x85\u2028\u2029"
        ],
    ],
)
def test_a_line_ends_where_git_ends_it(text, expected) -> None:
    """接錯行的話，git 會照做的設定就不列出來；2026-12-20 用 git 2.53 逐一試過。"""
    assert _listed(text) == expected


@pytest.mark.parametrize(
    ("header", "name", "key"),
    [
        ('submodule "x.update\0"', "active", "submodule.x.update"),
        ('remote "o.uploadpack\0"', "fetch", "remote.o.uploadpack"),
        ('branch "m.remote\0"', "rebase", "branch.m.remote"),
        ('core "hookspath\0x"', "url", "core.hookspath"),
    ],
)
def test_a_name_git_reads_only_the_start_of_is_listed(header, name, key) -> None:
    """git 讀到 NUL 就當成名稱結束：看起來無害的，其實是會跑指令的那一個。"""
    assert _listed(f"[{header}]\n{name} = x\0y") == [f"{key} = x"]


@pytest.mark.parametrize(
    "text",
    ["[a" + " " * 200_000 + "!", "[a]" * 300_000, '[a "' + "\\" * 10**6, "a = " + '"\\' * 400_000],
    ids=["spaces", "sections", "backslashes", "quotes"],
)
def test_a_very_long_line_does_not_take_long(text) -> None:
    """正規式算的時候整個小幫手都停著：不能隨長度平方變慢。"""
    began = time.perf_counter()
    list(unusual_settings(text))
    assert time.perf_counter() - began < 10


def test_a_very_long_section_name_is_cut_short() -> None:
    """每一行的鍵都帶著它。"""
    ((key, _value),) = unusual_settings('[a "' + "n" * 100_000 + '"]\nx = 1')
    assert 300 < len(key) < 2_000
    ((key, _value),) = unusual_settings("[" + "n" * 100_000 + "]\nx = 1")
    assert 300 < len(key) < 2_000


def _points(value: str, *bases: tuple[str, ...]):
    return points_to(value, ROOT, bases or ((".git",), ()))


@pytest.mark.parametrize(
    ("value", "inside"),
    [
        (".husky", [(".git", ".husky"), (".husky",)]),
        ("../.gitconfig", [(".gitconfig",)]),
        ("D:/AI/ComfyUI/tools/x.sh", [("tools", "x.sh")]),
        ("/d/ai/comfyui/tools/x.sh", [("tools", "x.sh")]),
        ("!python tools\\a.py", [(".git", "tools", "a.py"), ("tools", "a.py")]),
        ("'D:/AI/ComfyUI/a.exe' -m x", [("a.exe",)]),
        # 引號與驚嘆號可能是寫法，也可能是名稱的一部分
        ("'.husky'", [(".git", ".husky"), (".git", "'.husky'")]),
        ("!.husky", [(".git", ".husky"), (".git", "!.husky")]),
        ("!", [(".git", "!")]),
        # 和這個資料夾同一顆磁碟、沒有根的：從目前的位置算起
        ("D:x", [(".git", "x"), ("x",)]),
        ("/AI/ComfyUI/x", [("x",)]),
        # 開頭是減號的也是名稱
        ("-d/extra", [(".git", "-d", "extra")]),
    ],
)
def test_places_inside_the_folder(value, inside) -> None:
    found, _beyond = _points(value)
    for parts in inside:
        assert parts in found


@pytest.mark.parametrize(
    "value",
    [
        "\\\\host\\share\\x",
        "//host/share/x",
        "~/x",
        "%(prefix)/x",
        "C:/x/y",
        "C:x",
        "/etc/x",
        # 不合法的 UTF-8：git 會換成別的字再去找
        "../.hus\ufffdky",
        "\\\\?\\D:\\AI\\ComfyUI\\x",
        "../../x",
        # 指到整個資料夾：列不完，當成看不到
        "..",
        # Windows 會改寫成別的名稱：不知道真的指到哪裡
        "../HUSKYF~1",
        "../.husky./x",
        "../.husky.",
        "../.husky::$INDEX_ALLOCATION",
        ".husky::$INDEX_ALLOCATION",
    ],
)
def test_places_that_cannot_be_watched_are_marked(value) -> None:
    found, beyond = _points(value, (".git",))
    assert (found, beyond) == ([], True)


def test_one_word_that_cannot_be_watched_is_enough_to_be_marked() -> None:
    found, beyond = _points("C:\\x.exe ok")
    assert (("ok",) in found, beyond) == (True, True)


@pytest.mark.parametrize("value", ["true", "", "-x", "https://host/a", "git@host:a/b"])
def test_words_and_sites_are_not_marked(value) -> None:
    assert _points(value)[1] is False
