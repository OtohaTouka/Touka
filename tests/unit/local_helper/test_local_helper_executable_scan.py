"""開放成可以跑程式之前的唯讀走訪（ADR-0353 PR 3b）."""

from __future__ import annotations

import hashlib
import time
import tracemalloc

import pytest
from touka_local import executable_scan as scan_module
from touka_local.errors import Refused
from touka_local.executable_scan import (
    MAX_SHOWN_PER_KIND,
    AutoRunItem,
    ScanJob,
    scan_folder,
    shown_items,
)
from touka_local.git_files import points_to
from touka_local.rules import RANK_REPO, RANK_TOOL, RANK_TOP_REPO

ROOT = "D:\\AI\\ComfyUI"
PATHEXT = (".EXE", ".BAT", ".CMD", ".PY")


class Fs:
    """假檔案系統加上讀不到的資料夾。"""

    def __init__(self, base) -> None:
        self.base = base
        self.locked: set[str] = set()

    def __getattr__(self, name):
        return getattr(self.base, name)

    def children(self, path: str) -> list[str]:
        if path.casefold() in {p.casefold() for p in self.locked}:
            raise PermissionError(path)
        return self.base.children(path)


def _scan(fs, **kwargs):
    options = {
        "fs": fs,
        "clock": lambda: 50.0,
        "pathext": PATHEXT,
        "special_acl": lambda _path: False,
    }
    options.update(kwargs)
    return scan_folder(ROOT, **options)


def test_an_ordinary_clone_is_listed(fs) -> None:
    fs.add_dir(f"{ROOT}\\.git\\objects")
    fs.add_file(f"{ROOT}\\.git\\hooks\\post-checkout", b"hook")
    fs.add_file(f"{ROOT}\\.git\\hooks\\pre-commit.sample", b"sample")
    fs.add_file(f"{ROOT}\\.git\\config", b"[core]")
    fs.add_file(f"{ROOT}\\main.py", b"print(1)")
    fs.add_file(f"{ROOT}\\.env", b"KEY=1")
    fs.add_file(f"{ROOT}\\venv\\Scripts\\python.exe", b"MZ")
    result = _scan(fs)
    assert result.path == ROOT
    assert result.finished_at == 50.0
    assert [item.rel for item in result.auto_run] == [
        ".git\\config",
        ".git\\hooks\\post-checkout",
        "venv\\Scripts\\python.exe",
    ]
    hook = result.auto_run[1]
    assert hook == AutoRunItem(
        rel=".git\\hooks\\post-checkout",
        sha256=hashlib.sha256(b"hook").hexdigest(),
        rank=RANK_TOP_REPO,
    )
    assert result.secrets == (".env",)
    assert result.entries_seen == 11


@pytest.mark.parametrize("where", ["link", "sub\\link"])
def test_a_link_anywhere_refuses(fs, where) -> None:
    fs.add_dir(f"{ROOT}\\sub")
    fs.add_dir(f"{ROOT}\\{where}", reparse=True)
    with pytest.raises(Refused) as caught:
        _scan(fs)
    assert caught.value.code == "link"
    assert caught.value.detail == where


@pytest.mark.parametrize("links", [0, 2])
def test_a_hard_link_or_an_unknown_count_refuses(fs, links) -> None:
    fs.add_file(f"{ROOT}\\model.bin", links=links)
    with pytest.raises(Refused) as caught:
        _scan(fs)
    assert caught.value.code == "hard_link"
    assert caught.value.detail == "model.bin"


def test_an_unreadable_folder_refuses(fs) -> None:
    fs.add_file(f"{ROOT}\\locked\\x.txt")
    wrapped = Fs(fs)
    wrapped.locked.add(f"{ROOT}\\locked")
    with pytest.raises(Refused) as caught:
        _scan(wrapped)
    assert caught.value.code == "unreadable"
    assert caught.value.detail == "locked"


def test_too_many_entries_refuses(fs, monkeypatch) -> None:
    monkeypatch.setattr(scan_module, "MAX_EXEC_SCAN_ENTRIES", 3)
    for index in range(4):
        fs.add_file(f"{ROOT}\\f{index}.txt")
    with pytest.raises(Refused) as caught:
        _scan(fs)
    assert caught.value.code == "too_many"


def test_cancelling_stops_the_walk(fs) -> None:
    fs.add_file(f"{ROOT}\\a.txt")
    with pytest.raises(Refused) as caught:
        _scan(fs, cancelled=lambda: True)
    assert caught.value.code == "cancelled"


def test_progress_is_reported(fs) -> None:
    for index in range(3):
        fs.add_file(f"{ROOT}\\f{index}.txt")
    seen: list[int] = []
    _scan(fs, progress=seen.append)
    assert seen[-1] == 3


def test_the_folder_itself_must_still_be_there(fs) -> None:
    with pytest.raises(Refused) as caught:
        _scan(fs)
    assert caught.value.code == "not_found"


def test_special_permissions_are_listed_for_folders_and_auto_run_items(fs) -> None:
    fs.add_dir(f"{ROOT}\\shared")
    fs.add_file(f"{ROOT}\\shared\\data.txt")
    fs.add_file(f"{ROOT}\\git.bat")
    asked: list[str] = []

    def special(path: str) -> bool:
        asked.append(path)
        return path.endswith(("shared", "git.bat"))

    result = _scan(fs, special_acl=special)
    assert result.special_acl == ("git.bat", "shared")
    assert f"{ROOT}\\shared\\data.txt" not in asked


def test_unreadable_permissions_are_listed_too(fs) -> None:
    fs.add_dir(f"{ROOT}\\odd")

    def broken(_path: str) -> bool:
        raise OSError

    assert _scan(fs, special_acl=broken).special_acl == ("odd",)


def test_odd_names_are_listed_not_refused(fs) -> None:
    fs.add_file(f"{ROOT}\\a\u200bb.txt")
    assert _scan(fs).odd_names == ("a\u200bb.txt",)


def test_hashing_has_a_limit_for_the_whole_walk(fs, monkeypatch) -> None:
    monkeypatch.setattr(scan_module, "MAX_HASH_BYTES", 8)
    fs.add_file(f"{ROOT}\\a\\git.exe", b"MZ!!")
    fs.add_file(f"{ROOT}\\b\\git.exe", b"MZ!!")
    assert len(_scan(fs).auto_run) == 2
    fs.add_file(f"{ROOT}\\c\\git.exe", b"M")
    assert _refused(fs) == ("too_big", "c\\git.exe")


# --- 定期檢查（ADR-0353 PR 4e）：上限、git 資料夾、設定指到的檔、籠子還能寫的時候 ---


def _refused(fs, **options) -> tuple[str, str]:
    with pytest.raises(Refused) as caught:
        _scan(fs, **options)
    return caught.value.code, caught.value.detail


def _live(fs, **options):
    return _scan(fs, opened=lambda _path: "", **options)


def _rels(result) -> list[str]:
    return [item.rel for item in result.auto_run]


def test_a_folder_too_deep_refuses(fs, monkeypatch) -> None:
    """越深越慢：沒有這條，籠子裡的程式能讓一次檢查跑上一小時。"""
    monkeypatch.setattr(scan_module, "MAX_DEPTH", 3)
    fs.add_file(f"{ROOT}\\a\\b\\x.txt")
    _scan(fs)
    fs.add_dir(f"{ROOT}\\a\\b\\c")
    assert _refused(fs) == ("too_deep", "a\\b\\c")


def test_names_are_counted_when_they_are_listed(fs, monkeypatch) -> None:
    """不等一項一項看完：一個資料夾就放滿時，馬上停。"""
    monkeypatch.setattr(scan_module, "MAX_EXEC_SCAN_ENTRIES", 5)
    for index in range(6):
        fs.add_file(f"{ROOT}\\many\\f{index}.txt")
    seen: list[int] = []
    assert _refused(fs, progress=seen.append) == ("too_many", "many")


def test_the_list_itself_has_a_limit(fs, monkeypatch) -> None:
    monkeypatch.setattr(scan_module, "MAX_LIST_CHARS", 500)
    fs.add_file(f"{ROOT}\\a.lnk")
    fs.add_file(f"{ROOT}\\b.lnk")
    assert len(_scan(fs).auto_run) == 2
    fs.add_file(f"{ROOT}\\c.lnk")
    assert _refused(fs) == ("too_much", "c.lnk")


@pytest.mark.parametrize(
    ("folder", "names"),
    [
        ("sub\\store", ("HEAD", "objects", "refs")),
        # commondir 指到的地方沒有 HEAD；是檔案也算；大小寫不同也算
        ("sub\\store", ("Objects", "REFS")),
        ("sub\\store", ("head", "commondir")),
    ],
)
def test_a_repository_without_the_usual_name_is_seen(fs, folder, names) -> None:
    for name in names:
        fs.add_file(f"{ROOT}\\{folder}\\{name}")
    fs.add_file(f"{ROOT}\\{folder}\\config", b"[core]")
    fs.add_file(f"{ROOT}\\{folder}\\hooks\\post-checkout")
    fs.add_file(f"{ROOT}\\sub\\hooks\\post-checkout")
    fs.add_file(f"{ROOT}\\a\\config")
    fs.add_file(f"{ROOT}\\z\\config")
    found = [rel for rel in _rels(_scan(fs)) if not rel.endswith("commondir")]
    assert found == [f"{folder}\\config", f"{folder}\\hooks\\post-checkout"]
    assert {i.rank for i in _scan(fs).auto_run} == {RANK_REPO}


def test_the_opened_folder_itself_can_be_one(fs) -> None:
    """兩套規則都看：放兩個空檔，不能讓整個資料夾的捷徑與同名程式看不到。"""
    for rel in (".vscode\\tasks.json", "a.lnk", "git.bat", "config", "hooks\\pre-push"):
        fs.add_file(f"{ROOT}\\{rel}")
    before = set(_rels(_scan(fs)))
    assert before == {".vscode\\tasks.json", "a.lnk", "git.bat"}
    fs.add_file(f"{ROOT}\\objects")
    fs.add_file(f"{ROOT}\\refs")
    assert set(_rels(_scan(fs))) == before | {"config", "hooks\\pre-push"}


def test_what_a_git_setting_points_to_is_seen_too(fs) -> None:
    config = b"[core]\n\thooksPath = .husky\n[include]\n\tpath = ../shared.cfg\n"
    fs.add_file(f"{ROOT}\\x\\.git\\config", config)
    fs.add_file(f"{ROOT}\\x\\.Husky\\_\\pre-commit", b"1")
    fs.add_file(f"{ROOT}\\x\\shared.cfg", b'[filter "a"]\n\tclean = python tools/clean.py\n')
    fs.add_file(f"{ROOT}\\x\\tools\\clean.py", b"2")
    fs.add_file(f"{ROOT}\\x\\tools\\other.py", b"3")
    result = _scan(fs)
    # 名稱是磁碟上的寫法；排在同名程式前面
    assert sorted(_rels(result)) == [
        "x\\.Husky\\_\\pre-commit",
        "x\\.git\\config",
        "x\\shared.cfg",
        "x\\tools\\clean.py",
    ]
    assert {item.rank for item in result.auto_run} == {RANK_REPO}
    lines = {item.rel: [text for text, _beyond in item.lines] for item in result.auto_run}
    assert lines["x\\.git\\config"] == ["core.hookspath = .husky", "include.path = ../shared.cfg"]
    assert lines["x\\shared.cfg"] == ["filter.a.clean = python tools/clean.py"]
    # 已經走過的不再算一次
    assert result.entries_seen == _scan(fs).entries_seen == 10


def test_every_name_that_looks_the_same_is_followed(fs) -> None:
    """只看第一個的話，放一個長得一樣的當幌子，git 真的會跑的那個就沒有人看。"""
    other = ".hus\u212ay"
    fs.add_file(f"{ROOT}\\x\\.git\\config", f"[core]\nhooksPath = {other}\n".encode())
    fs.add_file(f"{ROOT}\\x\\.husky\\pre-commit")

    class Twins(Fs):
        """假檔案系統分不出這兩個名稱：第二個借第一個的內容。"""

        def __getattr__(self, name):
            return lambda path, *rest: getattr(fs, name)(path.replace(other, ".husky"), *rest)

        def children(self, path: str) -> list[str]:
            names = fs.children(path.replace(other, ".husky"))
            return [*names, other] if ".husky" in names else names

    assert set(_rels(_scan(Twins(fs)))) == {
        "x\\.git\\config",
        "x\\.husky\\pre-commit",
        f"x\\{other}\\pre-commit",
    }


@pytest.mark.parametrize("top", ["", "a\\", "a\\.git\\b\\"])
def test_a_repository_inside_another_works_in_its_own_folder(fs, top) -> None:
    """外面那一層多放兩個空檔，不能讓裡面的設定被當成從外面算起。"""
    for name in ("objects", "refs"):
        fs.add_file(f"{ROOT}\\{name}")
    fs.add_file(f"{ROOT}\\{top}x\\.git\\config", b"[core]\nhooksPath = .husky\n")
    fs.add_file(f"{ROOT}\\{top}x\\.husky\\pre-commit")
    assert f"{top}x\\.husky\\pre-commit" in _rels(_scan(fs))


def test_a_submodule_is_not_listed_file_by_file(fs) -> None:
    """git 自己寫的 core.worktree 指到整個子模組：只用來算 hook 在哪裡。"""
    config = b"[core]\nworktree = ../../../../ext/lib\nhooksPath = .husky\n"
    config += b"[extensions]\npartialClone = origin\n"
    fs.add_file(f"{ROOT}\\.git\\modules\\ext\\lib\\config", config)
    fs.add_file(f"{ROOT}\\ext\\lib\\readme.txt")
    fs.add_file(f"{ROOT}\\ext\\lib\\.husky\\pre-commit")
    assert set(_rels(_scan(fs))) == {
        ".git\\modules\\ext\\lib\\config",
        "ext\\lib\\.husky\\pre-commit",
    }


def test_a_work_tree_that_is_the_whole_folder_counts_too(fs) -> None:
    fs.add_file(f"{ROOT}\\a\\b\\HEAD")
    fs.add_file(f"{ROOT}\\a\\b\\commondir")
    fs.add_file(f"{ROOT}\\a\\b\\config", b"[core]\nhooksPath = .husky\nworktree = ../..\n")
    fs.add_file(f"{ROOT}\\.husky\\pre-commit")
    assert ".husky\\pre-commit" in _rels(_scan(fs))


@pytest.mark.parametrize(
    ("config", "other", "text"),
    [
        ("worktree = ../sub\n[include]\npath = x.cfg", "x.cfg", "hooksPath = .husky"),
        ("hooksPath = .husky\n[include]\npath = x/config", "x\\config", "worktree = ../sub"),
        (
            "hooksPath = .husky\n[extensions]\nworktreeConfig = true",
            "config.worktree",
            "worktree = ../sub",
        ),
        (
            "worktree = ../sub\n[extensions]\nworktreeConfig = true",
            "config.worktree",
            "hooksPath = .husky",
        ),
    ],
)
def test_a_work_tree_and_hooks_set_in_two_files_are_put_together(fs, config, other, text) -> None:
    """git 兩個檔一起算；hook 在工作資料夾裡，不在原本的位置。"""
    fs.add_file(f"{ROOT}\\.git\\config", f"[core]\n{config}\n".encode())
    fs.add_file(f"{ROOT}\\.git\\{other}", f"[core]\n{text}\n".encode())
    fs.add_file(f"{ROOT}\\sub\\.husky\\pre-commit")
    assert "sub\\.husky\\pre-commit" in _rels(_scan(fs))


def test_a_setting_two_repositories_share_is_followed_from_both(fs) -> None:
    """只算先看到的那一個的話，多放一個倉庫就能讓真的那個沒有人看。"""
    fs.add_file(f"{ROOT}\\shared.cfg", b"[core]\nhooksPath = .husky\n")
    for name in "ab":
        fs.add_file(f"{ROOT}\\{name}\\.git\\config", b"[include]\npath = ../../shared.cfg\n")
        fs.add_file(f"{ROOT}\\{name}\\.husky\\pre-commit")
    assert {"a\\.husky\\pre-commit", "b\\.husky\\pre-commit"} <= set(_rels(_scan(fs)))


def test_settings_included_from_too_many_places_refuse(fs) -> None:
    fs.add_file(f"{ROOT}\\.git\\config", b"[include]\npath = ../0/x.cfg\n")
    for number in range(400):
        inside = f"[include]\npath = ../{number + 1}/x.cfg\n"
        fs.add_file(f"{ROOT}\\{number}\\x.cfg", inside.encode())
    assert _refused(fs)[0] == "too_much"


def test_a_long_section_name_is_not_kept_once_for_every_line(fs) -> None:
    """每一行的鍵都帶著整段名稱：一起留著的話，1 MB 的設定會用光整台電腦的記憶體。"""
    data = b'[a "' + b"n" * 900 + b'"]\n' + b"x\n" * 30_000
    fs.add_file(f"{ROOT}\\.git\\config", data)
    tracemalloc.start()
    try:
        item = _scan(fs).auto_run[0]
        most = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert item.more
    assert most < 10_000_000


def test_many_words_in_a_work_tree_are_one_place(fs, monkeypatch) -> None:
    words = b" ".join(b"%d" % number for number in range(240))
    config = b"[core]\nworktree = " + words + b"\n[a]\n" + b"x = a b c d e f g h\n" * 190
    fs.add_file(f"{ROOT}\\.git\\modules\\x\\config", config)
    asked: list[int] = []

    def counting(value, root, bases):
        asked.append(len(value))
        return points_to(value, root, bases)

    monkeypatch.setattr(scan_module, "points_to", counting)
    began = time.perf_counter()
    assert _scan(fs).auto_run[0].more
    assert time.perf_counter() - began < 5
    assert max(asked) == scan_module.MAX_LINE_CHARS


def test_settings_next_to_a_work_tree_it_cannot_follow_are_marked(fs) -> None:
    """不知道從哪裡算起，那一份裡看起來找得到的也不保證對。"""
    tree = f"{ROOT}\\'sub'".replace("\\", "/")
    config = f"[core]\nworktree = {tree}\nhooksPath = .husky\n".encode()
    fs.add_file(f"{ROOT}\\.git\\modules\\x\\config", config)
    fs.add_file(f"{ROOT}\\'sub'\\.husky\\pre-commit")
    (item,) = _scan(fs).auto_run
    assert [beyond for _text, beyond in item.lines] == [True, True]


def test_a_line_it_cannot_read_is_shown_as_it_is(fs) -> None:
    fs.add_file(f"{ROOT}\\.git\\config", b'[core]\nbare = false \\\n[alias]\n\ta = "x\n')
    fs.add_file(f"{ROOT}\\x")
    (item,) = _scan(fs).auto_run
    assert item.lines == (("bare = false \\", True), ("[alias]", True), ('a = "x', True))
    assert item.more == 0


def _marks(fs, rel: str = ".git\\config") -> dict[str, bool]:
    return dict(next(item for item in _scan(fs).auto_run if item.rel == rel).lines)


def test_a_place_outside_from_where_git_starts_is_marked(fs) -> None:
    """hook 與指令從工作資料夾算起，include 與工作資料夾從那一份設定自己的位置算起。"""
    config = b"[core]\nhooksPath = ../out\n[include]\npath = ../a.cfg\n"
    fs.add_file(f"{ROOT}\\.git\\config", config)
    fs.add_file(f"{ROOT}\\a.cfg", b"[include]\npath = b.cfg\n")
    fs.add_file(f"{ROOT}\\b.cfg", b"[core]\npager = x\n")
    fs.add_file(f"{ROOT}\\out\\pre-commit")
    assert _marks(fs) == {"core.hookspath = ../out": True, "include.path = ../a.cfg": False}
    assert {"out\\pre-commit", "a.cfg", "b.cfg"} <= set(_rels(_scan(fs)))
    assert _marks(fs, "a.cfg") == {"include.path = b.cfg": False}


def test_a_clone_with_its_submodules_is_not_listed_file_by_file(fs) -> None:
    """``git clone --recurse-submodules`` 自己寫的：值是一個點，不是指到整個資料夾。"""
    fs.add_file(f"{ROOT}\\x\\.git\\config", b"[core]\n\tbare = false\n[submodule]\n\tactive = .\n")
    for name in ("x\\.git\\index", "x\\.git\\objects\\aa\\b", "x\\main.py"):
        fs.add_file(f"{ROOT}\\{name}")
    assert _rels(_scan(fs)) == ["x\\.git\\config"]
    assert _marks(fs, "x\\.git\\config") == {}


def test_an_included_work_tree_is_counted_from_every_place_it_may_start(fs) -> None:
    """git 用 ``--git-dir`` 開的時候採用 include 進來的，從倉庫的位置算：這裡是外面。"""
    fs.add_file(f"{ROOT}\\.git\\config", b"[include]\npath = x/a.cfg\n")
    fs.add_file(f"{ROOT}\\.git\\x\\a.cfg", b"[core]\nworktree = ../../sub\nhooksPath = .h\n")
    assert _marks(fs, ".git\\x\\a.cfg") == {
        "core.worktree = ../../sub": True,
        "core.hookspath = .h": True,
    }


def test_settings_git_wrote_for_a_submodule_are_not_marked(fs) -> None:
    config = b"[core]\nworktree = ../../../../ext/lib\n"
    fs.add_file(f"{ROOT}\\.git\\modules\\ext\\lib\\config", config)
    assert list(_marks(fs, ".git\\modules\\ext\\lib\\config").values()) == [False]


@pytest.mark.parametrize("deep", ["a", "z"])
def test_settings_read_again_from_somewhere_else_keep_what_was_found(fs, deep) -> None:
    """從深的地方算起在裡面，不能蓋掉從最上層算起在外面的；排在哪裡也不能變。"""
    fs.add_file(f"{ROOT}\\.git\\config", b"[core]\nhooksPath = ../out\n")
    config = b"[include]\npath = ../../../.git/config\n"
    fs.add_file(f"{ROOT}\\{deep}\\b\\.git\\config", config)
    (top,) = (item for item in _scan(fs).auto_run if item.rel == ".git\\config")
    assert (top.lines, top.rank) == ((("core.hookspath = ../out", True),), RANK_TOP_REPO)


def test_a_folder_is_listed_once_however_often_it_is_named(fs) -> None:
    names = b"".join(b"x = tools/n%d\n" % number for number in range(50))
    fs.add_file(f"{ROOT}\\.git\\config", b"[a]\n" + names)
    fs.add_dir(f"{ROOT}\\tools")
    asked: list[str] = []

    class Counting(Fs):
        def children(self, path: str) -> list[str]:
            asked.append(path)
            return fs.children(path)

    _scan(Counting(fs))
    # 走訪一次、跟設定一次
    assert asked.count(f"{ROOT}\\tools") == 2


def test_a_folder_gone_before_settings_are_followed_is_no_trouble(fs) -> None:
    class Gone(Fs):
        def children(self, path: str) -> list[str]:
            raise FileNotFoundError(path)

    walking = scan_module._Walk(ROOT, Gone(fs), pathext=PATHEXT)
    walking.leads = [(("tools", "x"), False, ())]
    walking.follow()
    assert walking.auto_run == {}


def test_names_that_branch_into_too_many_places_refuse(fs) -> None:
    """區分大小寫的資料夾裡同一個名稱可以有好幾個，每一層都乘二：照額度停下來。"""

    class Twins(Fs):
        def children(self, path: str) -> list[str]:
            return ["a", "A"]

    tries = iter(range(300_000))
    walking = scan_module._Walk(
        ROOT, Twins(fs), pathext=PATHEXT, cancelled=lambda: next(tries, None) is None
    )
    walking.leads = [((*["a"] * 40, "missing"), False, ())]
    with pytest.raises(Refused) as caught:
        walking.follow()
    assert caught.value.code == "too_much"


def test_only_the_program_itself_may_leave_out_exe(fs) -> None:
    fs.add_file(f"{ROOT}\\.git\\config", b"[core]\npager = tools/a/b\n")
    fs.add_file(f"{ROOT}\\tools.exe\\a\\b")
    fs.add_file(f"{ROOT}\\tools\\a.exe\\b")
    fs.add_file(f"{ROOT}\\tools\\a\\b.exe")
    assert [rel for rel in _rels(_scan(fs)) if rel.startswith("tools")] == ["tools\\a\\b.exe"]


def test_a_program_a_setting_names_without_its_exe_is_looked_at(fs) -> None:
    """git 照樣會執行它。"""
    fs.add_file(
        f"{ROOT}\\.git\\config", b"[core]\nsshCommand = ./tools/Evil\npager = tools/b.exe\n"
    )
    for name in ("evil.EXE", "evil", "b.exe", "evil.txt"):
        fs.add_file(f"{ROOT}\\tools\\{name}")
    assert set(_rels(_scan(fs))) >= {"tools\\evil.EXE", "tools\\evil", "tools\\b.exe"}
    assert "tools\\evil.txt" not in _rels(_scan(fs))


def test_a_command_in_the_name_of_a_section_is_marked(fs) -> None:
    fs.add_file(f"{ROOT}\\.git\\config", b'[url "ext::sh sub/a.sh "]\ninsteadOf = https://\n')
    assert [beyond for _text, beyond in _scan(fs).auto_run[0].lines] == [True]


def test_a_line_it_cannot_read_may_change_what_the_others_mean(fs) -> None:
    """後面看不懂的可能就是工作資料夾或 include：前面找得到的也不保證對，子模組的也照樣整個看。"""
    config = b"[core]\nhooksPath = .husky\nworktree = ../../../lib\n"
    fs.add_file(f"{ROOT}\\.git\\modules\\x\\config", config)
    fs.add_file(f"{ROOT}\\lib\\a.txt")
    fs.add_file(f"{ROOT}\\lib\\.husky\\pre-commit")
    items = {item.rel: item for item in _scan(fs).auto_run}
    assert [beyond for _text, beyond in items[".git\\modules\\x\\config"].lines] == [False, False]
    assert "lib\\a.txt" not in items
    fs.add_file(f"{ROOT}\\.git\\modules\\x\\config", config + b"[a] # b\n")
    items = {item.rel: item for item in _scan(fs).auto_run}
    assert [beyond for _text, beyond in items[".git\\modules\\x\\config"].lines] == [True] * 3
    assert {"lib\\a.txt", "lib\\.husky\\pre-commit"} <= items.keys()


def test_another_repository_a_setting_names_is_not_listed_file_by_file(fs) -> None:
    """指到的倉庫自己就認得出來；用網址欄位跑指令的寫法照樣跟著看。"""
    config = b'[remote "a"]\nurl = ../other\n[remote "b"]\nurl = ext::python run.py %S\n'
    config += b"[alias]\ncurl = !tool.sh\n"
    fs.add_file(f"{ROOT}\\.git\\config", config)
    for rel in ("other\\readme.txt", "other\\.git\\hooks\\pre-push", "run.py", "tool.sh"):
        fs.add_file(f"{ROOT}\\{rel}")
    assert set(_rels(_scan(fs))) == {
        ".git\\config",
        "other\\.git\\hooks\\pre-push",
        "run.py",
        "tool.sh",
    }


def test_settings_folders_and_permissions_count_towards_the_limit(fs, monkeypatch) -> None:
    monkeypatch.setattr(scan_module, "MAX_LIST_CHARS", 3_000)
    # 太長的行只留開頭，留下來的照樣算
    fs.add_file(f"{ROOT}\\.git\\config", b"[a]\n" + b"x = " * 100 + b"\n")
    assert len(_scan(fs).auto_run) == 1
    fs.add_file(f"{ROOT}\\.git\\config", b"[a]\n" + (b"x = " * 100 + b"\n") * 8)
    assert _refused(fs) == ("too_much", "")
    # 指到外面的不用去看，但每一個起點都要算一次
    fs.add_file(f"{ROOT}\\.git\\config", b"[a]\n" + b"x = ../../y\n" * 5)
    assert _refused(fs) == ("too_much", "")
    fs.add_file(f"{ROOT}\\.git\\config", b"[core]\nhooksPath = .husky\n")
    assert len(_scan(fs).auto_run) == 1
    for number in range(20):
        fs.add_dir(f"{ROOT}\\.husky\\{number}")
    assert _refused(fs) == ("too_much", "")
    fs.add_file(f"{ROOT}\\.git\\config")
    assert len(_scan(fs).auto_run) == 1
    assert _refused(fs, opened=lambda _path: "to A") == ("too_much", "")


def test_looking_for_where_settings_lead_can_be_stopped(fs) -> None:
    fs.add_file(f"{ROOT}\\.git\\config", b"[core]\nhooksPath = a/b\n")
    fs.add_dir(f"{ROOT}\\a")
    asked: list[str] = []

    class Counting(Fs):
        def children(self, path: str) -> list[str]:
            asked.append(path)
            return fs.children(path)

    assert _refused(Counting(fs), cancelled=lambda: asked.count(ROOT) > 1) == ("cancelled", "")


def test_where_settings_lead_has_a_limit_too(fs, monkeypatch) -> None:
    """很多短短的字，每一個都要記著去看：一樣算進額度。"""
    monkeypatch.setattr(scan_module, "MAX_LIST_CHARS", 10_000)
    fs.add_file(f"{ROOT}\\.git\\config", b"[a]\nb = " + b" ".join([b"%d" % n for n in range(60)]))
    assert _refused(fs) == ("too_much", "")


def test_settings_that_point_at_each_other_end(fs) -> None:
    fs.add_file(f"{ROOT}\\.git\\config", b"[include]\npath = ../a.cfg")
    fs.add_file(f"{ROOT}\\a.cfg", b"[include]\npath = b.cfg\npath = a.cfg\npath = .")
    fs.add_file(f"{ROOT}\\b.cfg", b"[include]\npath = a.cfg")
    assert _rels(_scan(fs)) == [".git\\config", "a.cfg", "b.cfg"]


@pytest.mark.parametrize("opened", [None, lambda _path: ""])
def test_a_setting_that_leads_nowhere_is_no_problem(fs, opened) -> None:
    value = b"[core]\nhooksPath = nowhere/x\npager = .git/config/x\neditor = link\n"
    fs.add_file(f"{ROOT}\\.git\\config", value)
    assert _rels(_scan(fs, opened=opened)) == [".git\\config"]


def test_a_file_a_setting_points_to_that_cannot_be_read_refuses(fs) -> None:
    """占住它就不會被發現改過的話，等於放行。"""
    fs.add_file(f"{ROOT}\\.git\\config", b"[core]\nhooksPath = .husky\n")
    fs.add_file(f"{ROOT}\\.husky\\pre-commit")

    class Locked(Fs):
        def digest(self, path: str, size: int, beat) -> str:
            raise PermissionError

    assert _refused(Locked(fs), opened=lambda _path: "") == ("unreadable", ".husky\\pre-commit")


def test_a_network_path_in_a_setting_is_never_asked_about(fs) -> None:
    """拿去問檔案在不在，就會用使用者的身分連到那台主機。"""
    value = b"[core]\nhooksPath = //host/share\npager = \\\\\\\\host\\\\share\\\\x\n"
    fs.add_file(f"{ROOT}\\.git\\config", value)
    asked: list[str] = []

    class Watching(Fs):
        def __getattr__(self, name):
            return lambda path, *rest: (asked.append(path), getattr(fs, name)(path, *rest))[1]

    result = _scan(Watching(fs))
    assert [beyond for _text, beyond in result.auto_run[0].lines] == [True, True]
    assert asked and all(path.startswith(ROOT) for path in asked)


def test_a_setting_file_with_too_many_lines_says_so(fs, monkeypatch) -> None:
    monkeypatch.setattr(scan_module, "MAX_SETTING_LINES", 2)
    fs.add_file(f"{ROOT}\\.git\\config", b"[alias]\na = 1\nb = 2\nc = 3\nd = .husky\n")
    fs.add_file(f"{ROOT}\\.husky\\x")
    item = _scan(fs).auto_run[0]
    assert ([text for text, _beyond in item.lines], item.more) == (
        ["alias.a = 1", "alias.b = 2"],
        2,
    )


def test_a_setting_line_too_long_to_show_counts_as_not_shown(fs) -> None:
    fs.add_file(f"{ROOT}\\.git\\config", b"[alias]\na = x" + b" " * 5000 + b"y\n")
    item = _scan(fs).auto_run[0]
    assert item.more == 1
    assert len(item.lines[0][0]) <= scan_module.MAX_LINE_CHARS


def test_a_very_large_setting_file_is_read_only_at_the_start(fs, monkeypatch) -> None:
    monkeypatch.setattr(scan_module, "MAX_SETTING_BYTES", 20)
    data = b"[alias]\na = 1\n" + b"#" * 30
    fs.add_file(f"{ROOT}\\.git\\config", data)
    item = _scan(fs).auto_run[0]
    assert (item.sha256, item.more) == (hashlib.sha256(data).hexdigest(), 1)


def test_setting_files_have_a_limit_for_the_whole_walk(fs, monkeypatch) -> None:
    monkeypatch.setattr(scan_module, "MAX_SETTINGS_BYTES", 20)
    fs.add_file(f"{ROOT}\\a\\.git\\config", b"x" * 15)
    fs.add_file(f"{ROOT}\\b\\.git\\config", b"x" * 15)
    assert _refused(fs) == ("too_big", "b\\.git\\config")


def test_hard_links_and_odd_names_are_fine_while_a_cage_can_write(fs) -> None:
    """籠子裡的硬連結連不到外面；每一項都用原樣的名稱開，不怕 Windows 改寫。"""
    fs.add_file(f"{ROOT}\\model.bin", links=2)
    fs.add_file(f"{ROOT}\\git.bat", links=2)
    fs.add_file(f"{ROOT}\\aux")
    fs.add_file(f"{ROOT}\\a\u3000b.png")
    fs.add_file(f"{ROOT}\\.env")
    result = _live(fs)
    assert _rels(result) == ["git.bat"]
    # 這兩類只有開放前給人看；定期檢查也收的話，幾萬張圖就會用完額度
    assert (result.odd_names, result.secrets) == ((), ())


class Vanishing(Fs):
    """列出來之後就不見了的。"""

    def __init__(self, base, *gone: str) -> None:
        super().__init__(base)
        self.gone = {f"{ROOT}\\{rel}" for rel in gone}

    def lstat(self, path: str):
        return None if path in self.gone else self.base.lstat(path)


def test_things_that_vanish_meanwhile_are_skipped(fs) -> None:
    fs.add_file(f"{ROOT}\\a.lnk")
    fs.add_file(f"{ROOT}\\b.lnk")
    vanishing = Vanishing(fs, "a.lnk")
    assert _rels(_live(vanishing)) == ["b.lnk"]
    # 開放之前照舊要人再檢查一次
    assert _refused(vanishing) == ("scan_changed", "a.lnk")


@pytest.mark.parametrize("error", [FileNotFoundError, NotADirectoryError])
def test_folders_and_contents_that_vanish_are_skipped(fs, error) -> None:
    fs.add_file(f"{ROOT}\\sub\\a.lnk")
    fs.add_file(f"{ROOT}\\b.lnk")

    class Gone(Fs):
        def children(self, path: str) -> list[str]:
            if path.endswith("sub"):
                raise error
            return self.base.children(path)

        def digest(self, path: str, size: int, beat) -> str:
            raise FileNotFoundError

    assert _rels(_live(Gone(fs))) == []
    assert _refused(Gone(fs))[0] == "unreadable"


def test_what_cannot_be_read_still_refuses_while_a_cage_can_write(fs) -> None:
    fs.add_file(f"{ROOT}\\git.bat")

    class Locked(Fs):
        def digest(self, path: str, size: int, beat) -> str:
            raise PermissionError

    assert _refused(Locked(fs), opened=lambda _path: "") == ("unreadable", "git.bat")


def test_what_is_opened_to_others_is_listed_once_more(fs) -> None:
    """資料夾與自動執行的檔；權限的內容也記著，之後再多開放給一個人看得出來。"""
    fs.add_file(f"{ROOT}\\shared\\data.txt")
    fs.add_file(f"{ROOT}\\git.bat")
    table = {
        f"{ROOT}\\shared": "to A",
        f"{ROOT}\\git.bat": "to B",
        f"{ROOT}\\shared\\data.txt": "x",
    }
    result = _scan(fs, opened=lambda path: table.get(path, ""))
    assert [(i.rel, i.opened, i.sha256) for i in result.auto_run if i.opened] == [
        ("git.bat", True, hashlib.sha256(b"to B").hexdigest()),
        ("shared", True, hashlib.sha256(b"to A").hexdigest()),
    ]
    assert _rels(result) == ["git.bat", "git.bat", "shared"]


def test_the_clock_is_looked_at_while_hashing_too(fs) -> None:
    """一個大檔就能讀很久：讀到一半也停得下來。"""
    fs.add_file(f"{ROOT}\\git.bat")
    stop: list[bool] = []

    class Slow(Fs):
        def digest(self, path: str, size: int, beat) -> str:
            stop.append(True)
            beat()
            raise AssertionError

    assert _refused(Slow(fs), cancelled=lambda: bool(stop))[0] == "cancelled"


def test_only_what_fits_is_shown() -> None:
    """放不下的留到下一批；一份設定的行算進去。"""

    def item(rel: str, rank: int, lines: int = 0) -> AutoRunItem:
        shown = tuple(("x", False) for _ in range(lines))
        return AutoRunItem(rel, "a", rank, lines=shown)

    many = [item(f"a{i:03}", RANK_TOOL) for i in range(250)]
    picked = shown_items([*many, item("z", RANK_REPO)])
    assert len(picked) == MAX_SHOWN_PER_KIND
    assert [one.rel for one in picked[:2]] == ["z", "a000"]
    configs = [item(f"c{i:02}", RANK_REPO, 200) for i in range(20)]
    assert [one.rel for one in shown_items(configs)] == [f"c{i:02}" for i in range(9)]


# --- 背景走訪（視窗每隔一下來看）---


def _code(job: ScanJob) -> str | None:
    refused = job.state()[3]
    return None if refused is None else refused.code


class Later:
    """假的背景執行緒：先收著，測試決定什麼時候跑。"""

    def __init__(self) -> None:
        self.work: list = []

    def __call__(self, work) -> None:
        self.work.append(work)

    def run(self) -> None:
        for work in self.work:
            work()


def test_a_job_reports_progress_then_the_result(fs) -> None:
    fs.add_file(f"{ROOT}\\a.txt")
    later = Later()
    job = ScanJob(lambda **kw: _scan(fs, **kw), spawn=later)
    job.start()
    assert job.state() == ("running", 0, None, None)
    later.run()
    state, seen, result, refused = job.state()
    assert (state, seen, refused) == ("done", 1, None)
    assert result is not None and result.entries_seen == 1


def test_cancelling_a_job_stops_it(fs) -> None:
    fs.add_file(f"{ROOT}\\a.txt")
    later = Later()
    job = ScanJob(lambda **kw: _scan(fs, **kw), spawn=later)
    job.start()
    job.cancel()
    later.run()
    assert job.state()[0] == "refused"
    assert _code(job) == "cancelled"


@pytest.mark.parametrize("cancelled", [False, True])
def test_waiting_for_a_job_ends_when_it_does(fs, cancelled: bool) -> None:
    """做完或停下來就不再等；還沒動的，等滿就走。"""
    later = Later()
    job = ScanJob(lambda **kw: _scan(fs, **kw), spawn=later)
    job.start()
    before = time.monotonic()
    job.wait(0.05)
    assert time.monotonic() - before >= 0.04
    if cancelled:
        job.cancel()
    later.run()
    before = time.monotonic()
    job.wait(5)
    assert time.monotonic() - before < 2


def test_a_refusal_keeps_the_relative_path(fs) -> None:
    fs.add_dir(f"{ROOT}\\link", reparse=True)
    later = Later()
    job = ScanJob(lambda **kw: _scan(fs, **kw), spawn=later)
    job.start()
    later.run()
    refused = job.state()[3]
    assert refused is not None
    assert (refused.code, refused.detail) == ("link", "link")


def test_an_unexpected_failure_becomes_internal(fs) -> None:
    def broken(**_kw):
        raise RuntimeError

    later = Later()
    job = ScanJob(broken, spawn=later)
    job.start()
    later.run()
    assert _code(job) == "internal"


def test_a_read_failure_becomes_unreadable(fs) -> None:
    def broken(**_kw):
        raise OSError

    later = Later()
    job = ScanJob(broken, spawn=later)
    job.start()
    later.run()
    assert _code(job) == "unreadable"


# --- 審查後補的（ADR-0353 PR 3b DEV-B）---


def test_a_root_that_is_a_link_refuses(fs) -> None:
    fs.add_dir(ROOT, reparse=True)
    with pytest.raises(Refused) as caught:
        _scan(fs)
    assert caught.value.code == "link"


@pytest.mark.parametrize("name", ["lib.", "node_modules ", "con.txt", "PROGRA~1", "x.{0}"])
def test_names_windows_would_rewrite_refuse(fs, name) -> None:
    """結尾的點或空白、裝置名、短檔名：一般路徑會被 Windows 改寫成別的項目，連結檢查會看錯。"""
    fs.add_dir(f"{ROOT}\\sub")
    fs.add_file(f"{ROOT}\\sub\\{name}")
    with pytest.raises(Refused) as caught:
        _scan(fs)
    assert caught.value.code == "bad_path"
    assert caught.value.detail == f"sub\\{name}"
