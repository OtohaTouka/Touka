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
    return [f"{key} = {value}" if key else value for key, value in unusual_settings(text)]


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
        ("[CORE]\r\n  HooksPath   =  x  \r\n", ["core.hookspath = x"]),
        ('[core]\nhooksPath = "a#b;c"', ["core.hookspath = a#b;c"]),
        ("[core]\nfoo", ["core.foo = "]),
        ('[core]\nfoo = ""\n\tbar =', ["core.foo = ", "core.bar = "]),
        # 舊寫法的子區段；名稱照原樣，區段不分大小寫
        ("[Remote.origin]\nurl = https://x/y\nvcs = z", ["remote.origin.vcs = z"]),
        ('[Remote "A.b"]\nvcs = z', ["remote.A.b.vcs = z"]),
        # 註解裡寫什麼都不算，也不接下一行
        (
            "# a = b \\\n; [core] \x0b[x]\n\n[core]\n\t# \u3000 \\\nhooksPath = x",
            ["core.hookspath = x"],
        ),
        ("", []),
    ],
)
def test_the_plain_ways_a_setting_is_written(text, expected) -> None:
    assert _listed(text) == expected


@pytest.mark.parametrize(
    "odd",
    [
        # 接到下一行的、引號只有一半的：下一行的意思會變
        "name = a\\",
        "name = a\\\\",
        'name = "a',
        'name = "a" b',
        'name = a "b" c',
        "name = a # b",
        "bare = true ; \\",
        "name = a\\tb",
        'name = "a\\\\b"',
        # 區段與設定在同一行、寫到一半的、名稱裡有跳脫的
        "[core]hooksPath = x",
        "[core] # x",
        "[unfinished",
        "[ core ]",
        '[a "b\\"c"]',
        "名稱 = a",
        # 整行只有特殊空白：前面接下來的話，它是值的一部分
        "\u3000",
        # 別的程式看起來像換行、空白或什麼都沒有的字；git 讀到 NUL 就停
        *[f"name = a{character}b" for character in "\0\v\f\r\x1c\x85\xa0\u2028\u3000\u200b\ufeff"],
        # 在結尾的也是值的一部分
        *[f"name = a{character}" for character in "\v\f\x1c\x85\xa0\u2028\u3000"],
        '[submodule "x.update\0"]',
        '[core "hookspath\0"]',
        # 不合法的 UTF-8
        "name = a\ufffd",
        # 太長的
        "name = " + "a" * 1_000,
        '[remote "' + "o" * 1_000 + '.uploadpack\0"]',
    ],
    ids=ascii,
)
def test_from_a_line_it_cannot_read_everything_is_shown_as_it_is(odd) -> None:
    """不猜 git 會怎麼讀：那一行起原樣列出來，後面看起來無害的也是。"""
    rest = [odd, "[user]", "name = x", "key = c", "# y"]
    text = "\r\n\t ".join(["[user]", "name = a", "key = b", "", *rest, "", ""])
    assert list(unusual_settings(text)) == [("user.key", "b"), *(("", line) for line in rest)]


@pytest.mark.parametrize(
    "text",
    ["[a" + " " * 200_000 + "!", "[a]" * 300_000, '[a "' + "\\" * 10**6, "a = " + '"\\' * 400_000],
    ids=["spaces", "sections", "backslashes", "quotes"],
)
def test_a_very_long_line_does_not_take_long(text) -> None:
    """正規式算的時候整個小幫手都停著：不能隨長度平方變慢。"""
    began = time.perf_counter()
    assert len(list(unusual_settings(text))) == 1
    assert time.perf_counter() - began < 10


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
        # 和這個資料夾同一顆磁碟、沒有根的：從目前的位置算起
        ("D:x", [(".git", "x"), ("x",)]),
        ("/AI/ComfyUI/x", [("x",)]),
        ("my hooks", [(".git", "my hooks"), (".git", "my"), (".git", "hooks")]),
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
        "C:/x/y",
        "C:x",
        "/etc/x",
        "\\\\?\\D:\\AI\\ComfyUI\\x",
        "../../x",
        # 從一個地方算起在裡面、從另一個算起在外面：git 用的可能是外面那個
        "../x",
        # 只有這幾種網址是連到別的電腦；別的是這台電腦的檔，或叫得出指令
        "file:///D:/AI/ComfyUI/x",
        "custom://x",
        # 指到整個資料夾：列不完，當成看不到
        "..",
        # Windows 會改寫成別的名稱：不知道真的指到哪裡
        "../.husky./x",
        "../.husky.",
        "../.husky::$INDEX_ALLOCATION",
        ".husky::$INDEX_ALLOCATION",
    ],
)
def test_places_that_cannot_be_watched_are_marked(value) -> None:
    found, beyond = _points(value)
    assert (found, beyond) == ([("x",)] if value == "../x" else [], True)


@pytest.mark.parametrize(
    "value",
    [
        "~/x",
        "%(prefix)/x",
        "../HUSKYF~1",
        "!x",
        "!../../../x.sh",
        "'.husky'",
        ".a$b",
        "(x)",
        "-x",
        "ssh -oProxyCommand=sub/a.sh",
        "python -m x",
        "a=sub/b",
        "a\u200bb",
    ],
)
def test_anything_but_plain_names_is_marked(value) -> None:
    """照樣試著看，但不保證就是 git 用的那一個。"""
    assert _points(value)[1] is True


def test_one_word_that_cannot_be_watched_is_enough_to_be_marked() -> None:
    found, beyond = _points("C:\\x.exe ok")
    assert (("ok",) in found, beyond) == (True, True)


@pytest.mark.parametrize(
    "value", ["true", "", "a-b", "https://host/a", "http://h/a", "ssh://h/a", "git@host:a/b"]
)
def test_words_and_sites_are_not_marked(value) -> None:
    assert _points(value)[1] is False
