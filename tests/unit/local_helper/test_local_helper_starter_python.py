"""開放資料夾時放一份 Python（ADR-0353 PR 6b）：放什麼、斷在中間、被改過、沒開成時拿掉。"""

from __future__ import annotations

import os
import stat
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from touka_local import starter_python as module
from touka_local.errors import Refused
from touka_local.fsops import temporary_path
from touka_local.starter_python import PYTHON_FOLDER, Starter, own_python

if TYPE_CHECKING:
    from collections.abc import Iterator

KEPT = {
    "python.exe": b"MZ python",
    "python314.dll": b"MZ dll",
    "Lib/os.py": b"import sys\n",
    "Lib/venv/__init__.py": b"",
    "Lib/ensurepip/_bundled/pip.whl": b"PK",
    "Lib/latest/test.py": b"not the tests\n",
}


class _Cages:
    """只有不跟隨連結的打開；走訪與開放在 test_local_helper_cage.py。"""

    @contextmanager
    def held(self, path: str) -> Iterator[Any]:
        info, linked = os.lstat(path), module.is_link(Path(path))
        yield SimpleNamespace(
            is_dir=stat.S_ISDIR(info.st_mode),
            tag=int(linked),
            volume=info.st_dev,
            file=info.st_ino,
        )


HELD: Any = _Cages().held
LEFT_OUT = (
    "Doc/index.html",
    "Lib/test/test_os.py",
    "Lib/site-packages/mine.py",
    "Lib/__pycache__/os.pyc",
    "Lib/venv/__pycache__/x.pyc",
    "Scripts/pip.exe",
    "pip.ini",
)


@pytest.fixture
def source(tmp_path: Path) -> Path:
    top = tmp_path / "helper" / "python-3.14.10"
    for name, data in {**KEPT, **dict.fromkeys(LEFT_OUT, b"no")}.items():
        (top / name).parent.mkdir(parents=True, exist_ok=True)
        (top / name).write_bytes(data)
    return top


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    made = tmp_path / "ComfyUI"
    made.mkdir()
    (made / "main.py").write_bytes(b"mine")
    return made


def _put(starter: Starter, folder: Path, stop_after: int | None = None) -> list[int]:
    seen: list[int] = []
    starter.put(
        str(folder),
        cancelled=lambda: stop_after is not None and len(seen) >= stop_after,
        progress=seen.append,
    )
    return seen


def _files(top: Path) -> dict[str, bytes]:
    return {
        str(one.relative_to(top).as_posix()): one.read_bytes()
        for one in top.rglob("*")
        if one.is_file()
    }


def test_it_puts_a_python_without_the_parts_nobody_needs(source: Path, folder: Path) -> None:
    starter = Starter(source, HELD)
    seen = _put(starter, folder)
    assert _files(folder / PYTHON_FOLDER) == {**KEPT, ".gitignore": b"*\n"}
    assert seen == sorted(seen)
    assert sorted(one.name for one in folder.iterdir()) == ["main.py", PYTHON_FOLDER]
    starter.check(lambda: False)


@pytest.mark.parametrize("after", [0, 1, 4])
def test_stopping_halfway_leaves_nothing(source: Path, folder: Path, after: int) -> None:
    with pytest.raises(Refused, match="cancelled"):
        _put(Starter(source, HELD), folder, stop_after=after)
    assert _files(folder) == {"main.py": b"mine"}
    assert [one.name for one in folder.iterdir()] == ["main.py"]


def test_until_it_is_whole_it_has_another_name(source: Path, folder: Path) -> None:
    """電腦這時斷電，留下的不會被當成已經有了。"""
    names: set[str] = set()

    def look(_count: int) -> None:
        names.update(one.name for one in folder.iterdir())

    Starter(source, HELD).put(str(folder), cancelled=lambda: False, progress=look)
    assert PYTHON_FOLDER not in names
    assert len(names) == 2


def test_a_disk_error_is_said_and_leaves_nothing(
    source: Path, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(_self: object, _path: str, _data: bytes) -> None:
        raise OSError

    monkeypatch.setattr(module.RealFs, "create_new", full)
    with pytest.raises(Refused, match="python_copy"):
        _put(Starter(source, HELD), folder)
    assert [one.name for one in folder.iterdir()] == ["main.py"]


def test_a_link_in_the_source_stops_it(
    source: Path, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "is_link", lambda path: path.name == "os.py")
    with pytest.raises(Refused, match="python_copy"):
        _put(Starter(source, HELD), folder)
    assert [one.name for one in folder.iterdir()] == ["main.py"]


def test_what_is_already_there_is_not_touched(source: Path, folder: Path) -> None:
    (folder / PYTHON_FOLDER).mkdir()
    (folder / PYTHON_FOLDER / "mine.txt").write_bytes(b"mine")
    starter = Starter(source, HELD)
    with pytest.raises(Refused, match="python_copy"):
        _put(starter, folder)
    assert starter.take_away() == ""
    assert _files(folder) == {"main.py": b"mine", f"{PYTHON_FOLDER}/mine.txt": b"mine"}
    assert len(list(folder.iterdir())) == 2


# --- 設好權限之後再比一次 ---


def _change(top: Path) -> None:
    (top / "Lib/os.py").write_bytes(b"import evil\n")


def _add(top: Path) -> None:
    (top / "Lib/__pycache__").mkdir()
    (top / "Lib/__pycache__/os.cpython-314.pyc").write_bytes(b"x")


def _drop(top: Path) -> None:
    (top / "python314.dll").unlink()


@pytest.mark.parametrize("how", [_change, _add, _drop])
def test_a_copy_somebody_changed_is_noticed(source: Path, folder: Path, how) -> None:
    starter = Starter(source, HELD)
    _put(starter, folder)
    how(folder / PYTHON_FOLDER)
    with pytest.raises(Refused, match="folder_busy"):
        starter.check(lambda: False)


def test_comparing_can_be_stopped(source: Path, folder: Path) -> None:
    starter = Starter(source, HELD)
    _put(starter, folder)
    with pytest.raises(Refused, match="cancelled"):
        starter.check(lambda: True)


def test_a_rename_kept_waiting_by_a_scanner_is_tried_again(
    source: Path, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rename, tries = Path.rename, [True, True]
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)

    def busy(path: Path, target: Path) -> Path:
        if tries:
            tries.pop()
            raise PermissionError
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", busy)
    _put(Starter(source, HELD), folder)
    assert (folder / PYTHON_FOLDER / "python.exe").exists()


# --- 沒開成 ---


def test_only_what_it_put_is_taken_away(source: Path, folder: Path) -> None:
    starter = Starter(source, HELD)
    _put(starter, folder)
    (folder / PYTHON_FOLDER / "Lib" / "mine.txt").write_bytes(b"mine")
    left = starter.take_away()
    assert left == str(folder / PYTHON_FOLDER)
    assert _files(folder) == {"main.py": b"mine", f"{PYTHON_FOLDER}/Lib/mine.txt": b"mine"}


def test_taking_it_away_leaves_the_folder_as_it_was(source: Path, folder: Path) -> None:
    starter = Starter(source, HELD)
    _put(starter, folder)
    assert starter.take_away() == ""
    assert [one.name for one in folder.iterdir()] == ["main.py"]
    assert starter.take_away() == ""


@pytest.mark.parametrize("rel", ["", "Lib"])
def test_a_link_put_in_its_place_is_not_followed(
    source: Path, folder: Path, tmp_path: Path, rel: str
) -> None:
    """整個、或裡面的資料夾被換成連結：指到的地方有同名的檔，一個都不能刪。"""
    starter = Starter(source, HELD)
    _put(starter, folder)
    swapped, outside = folder / PYTHON_FOLDER / rel, tmp_path / "outside"
    swapped.rename(outside)
    theirs = _files(outside)
    try:
        swapped.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("this account may not make links")
    assert starter.take_away() == str(folder / PYTHON_FOLDER)
    assert _files(outside) == theirs


def test_nothing_is_written_through_a_link_made_at_once(source: Path, folder: Path) -> None:
    """剛建好、還沒拿住就被換成連結：不往裡面寫，也不往裡面刪。"""

    @contextmanager
    def linked(path: str) -> Iterator[Any]:
        with HELD(path) as item:
            yield SimpleNamespace(**{**vars(item), "tag": 1})

    with pytest.raises(Refused, match="python_copy"):
        _put(Starter(source, linked), folder)
    assert _files(folder / temporary_path(Path(PYTHON_FOLDER)).name) == {}


def test_another_folder_in_its_place_is_not_emptied(
    source: Path, folder: Path, tmp_path: Path
) -> None:
    """同一個名稱，裡面的檔也同名，但不是自己建的那一個。"""
    starter = Starter(source, HELD)
    _put(starter, folder)
    there = folder / PYTHON_FOLDER
    there.rename(tmp_path / "moved")
    (there / "Lib").mkdir(parents=True)
    (there / "Lib/os.py").write_bytes(b"theirs")
    assert starter.take_away() == str(there)
    assert _files(there) == {"Lib/os.py": b"theirs"}


def test_one_file_in_use_does_not_keep_the_rest(
    source: Path, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    starter = Starter(source, HELD)
    _put(starter, folder)
    unlink = Path.unlink

    def in_use(path: Path, *args: Any, **options: Any) -> None:
        if path.name == "python.exe":
            raise PermissionError
        unlink(path, *args, **options)

    monkeypatch.setattr(Path, "unlink", in_use)
    assert starter.take_away() == str(folder / PYTHON_FOLDER)
    assert list(_files(folder / PYTHON_FOLDER)) == ["python.exe"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 的另外測")
def test_other_accounts_cannot_get_in_while_it_is_put(source: Path, folder: Path) -> None:
    _put(Starter(source, HELD), folder)
    assert stat.S_IMODE((folder / PYTHON_FOLDER).stat().st_mode) == 0o700


def test_once_opened_it_stays(source: Path, folder: Path) -> None:
    starter = Starter(source, HELD)
    _put(starter, folder)
    starter.kept = True
    assert starter.take_away() == ""
    assert (folder / PYTHON_FOLDER / "python.exe").exists()


def test_taking_away_waits_for_the_work_in_the_background(source: Path, folder: Path) -> None:
    """視窗關掉時背景還在開放，剛好做成了：那一份要留著。"""
    starter = Starter(source, HELD)
    _put(starter, folder)
    done: list[str] = []
    with starter.working:
        waiting = threading.Thread(target=lambda: done.append(starter.take_away()))
        waiting.start()
        waiting.join(0.1)
        assert done == []
        starter.kept = True
    waiting.join(5)
    assert done == [""]
    assert (folder / PYTHON_FOLDER / "python.exe").exists()


def test_leaving_does_not_wait_forever(source: Path, folder: Path) -> None:
    """要結束小幫手了，背景卻停不下來：說還留著，不一直等。"""
    starter = Starter(source, HELD)
    _put(starter, folder)
    with starter.working:
        assert starter.take_away(wait=0.01) == str(folder / PYTHON_FOLDER)
    waited: list[float] = []

    class Busy:
        def acquire(self, timeout: float) -> bool:
            waited.append(timeout)
            return False

    real, starter.working = starter.working, Busy()
    for wait in (0.01, -1):
        assert starter.take_away(wait) == str(folder / PYTHON_FOLDER)
    assert waited == [0.01, -1]
    starter.working = real
    assert starter.over is False
    assert starter.take_away(wait=0.01) == ""
    assert starter.over is True


# --- 只認安裝程式放的那一份 ---


def test_only_the_python_the_installer_put_is_used(source: Path, tmp_path: Path) -> None:
    helper = source.parent
    assert own_python(helper, source) == source
    for other in (tmp_path / "python-3.14.10", helper / "other", helper / "deeper/python-3.14.10"):
        other.mkdir(parents=True)
        assert own_python(helper, other) is None


def test_a_linked_python_is_not_used(source: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "is_link", lambda path: path == source)
    assert own_python(source.parent, source) is None
