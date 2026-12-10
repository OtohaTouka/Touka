"""開放成可以跑程式之前的唯讀走訪（ADR-0353 PR 3b）."""

from __future__ import annotations

import hashlib

import pytest
from touka_local import executable_scan as scan_module
from touka_local.errors import Refused
from touka_local.executable_scan import AutoRunItem, ScanJob, scan_folder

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
        ".git",
        ".git\\config",
        ".git\\hooks",
        ".git\\hooks\\post-checkout",
        "venv\\Scripts\\python.exe",
        ".git\\hooks\\pre-commit.sample",
    ]
    hook = next(i for i in result.auto_run if i.rel == ".git\\hooks\\post-checkout")
    assert hook == AutoRunItem(
        rel=".git\\hooks\\post-checkout",
        dir=False,
        size=4,
        mtime_ns=1,
        sha256=hashlib.sha256(b"hook").hexdigest(),
    )
    assert next(i for i in result.auto_run if i.rel == ".git").sha256 is None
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


def test_large_auto_run_files_are_not_hashed(fs, monkeypatch) -> None:
    monkeypatch.setattr(scan_module, "MAX_HASH_BYTES", 2)
    fs.add_file(f"{ROOT}\\git.exe", b"MZ!!")
    item = _scan(fs).auto_run[0]
    assert item.sha256 is None
    assert item.size == 4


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
