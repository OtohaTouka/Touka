"""開放資料夾時放一份 Python（ADR-0353 PR 6b）：放什麼、斷在中間、被改過、沒開成時拿掉。"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any

import pytest
from touka_local import starter_python as module
from touka_local.errors import Refused
from touka_local.starter_python import PYTHON_FOLDER, Starter, own_python

if TYPE_CHECKING:
    from pathlib import Path

KEPT = {
    "python.exe": b"MZ python",
    "python314.dll": b"MZ dll",
    "Lib/os.py": b"import sys\n",
    "Lib/venv/__init__.py": b"",
    "Lib/ensurepip/_bundled/pip.whl": b"PK",
    "Lib/latest/test.py": b"not the tests\n",
}
# 走訪與開放在 test_local_helper_cage.py
CAGES: Any = None
LEFT_OUT = (
    "Doc/index.html",
    "Lib/test/test_os.py",
    "Lib/site-packages/mine.py",
    "Lib/__pycache__/os.pyc",
    "Lib/venv/__pycache__/x.pyc",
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
    starter = Starter(source, CAGES)
    seen = _put(starter, folder)
    assert _files(folder / PYTHON_FOLDER) == {**KEPT, ".gitignore": b"*\n"}
    assert seen == sorted(seen)
    assert sorted(one.name for one in folder.iterdir()) == ["main.py", PYTHON_FOLDER]
    starter.check()


@pytest.mark.parametrize("after", [0, 1, 4])
def test_stopping_halfway_leaves_nothing(source: Path, folder: Path, after: int) -> None:
    with pytest.raises(Refused, match="cancelled"):
        _put(Starter(source, CAGES), folder, stop_after=after)
    assert _files(folder) == {"main.py": b"mine"}
    assert [one.name for one in folder.iterdir()] == ["main.py"]


def test_until_it_is_whole_it_has_another_name(source: Path, folder: Path) -> None:
    """電腦這時斷電，留下的不會被當成已經有了。"""
    names: set[str] = set()

    def look(_count: int) -> None:
        names.update(one.name for one in folder.iterdir())

    Starter(source, CAGES).put(str(folder), cancelled=lambda: False, progress=look)
    assert PYTHON_FOLDER not in names
    assert len(names) == 2


def test_a_disk_error_is_said_and_leaves_nothing(
    source: Path, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(_path: Path, _data: bytes) -> None:
        raise OSError

    monkeypatch.setattr(module, "_write_new", full)
    with pytest.raises(Refused, match="python_copy"):
        _put(Starter(source, CAGES), folder)
    assert [one.name for one in folder.iterdir()] == ["main.py"]


def test_a_link_in_the_source_stops_it(
    source: Path, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "is_link", lambda path: path.name == "os.py")
    with pytest.raises(Refused, match="python_copy"):
        _put(Starter(source, CAGES), folder)
    assert [one.name for one in folder.iterdir()] == ["main.py"]


def test_what_is_already_there_is_not_touched(source: Path, folder: Path) -> None:
    (folder / PYTHON_FOLDER).mkdir()
    (folder / PYTHON_FOLDER / "mine.txt").write_bytes(b"mine")
    starter = Starter(source, CAGES)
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
    starter = Starter(source, CAGES)
    _put(starter, folder)
    how(folder / PYTHON_FOLDER)
    with pytest.raises(Refused, match="folder_busy"):
        starter.check()


# --- 沒開成 ---


def test_only_what_it_put_is_taken_away(source: Path, folder: Path) -> None:
    starter = Starter(source, CAGES)
    _put(starter, folder)
    (folder / PYTHON_FOLDER / "Lib" / "mine.txt").write_bytes(b"mine")
    left = starter.take_away()
    assert left == str(folder / PYTHON_FOLDER)
    assert _files(folder) == {"main.py": b"mine", f"{PYTHON_FOLDER}/Lib/mine.txt": b"mine"}


def test_taking_it_away_leaves_the_folder_as_it_was(source: Path, folder: Path) -> None:
    starter = Starter(source, CAGES)
    _put(starter, folder)
    assert starter.take_away() == ""
    assert [one.name for one in folder.iterdir()] == ["main.py"]
    assert starter.take_away() == ""


def test_a_link_put_in_its_place_is_not_followed(
    source: Path, folder: Path, tmp_path: Path
) -> None:
    """裡面的資料夾被換成連結：指到的地方有同名的檔，一個都不能刪。"""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "os.py").write_bytes(b"theirs")
    starter = Starter(source, CAGES)
    _put(starter, folder)
    inside = folder / PYTHON_FOLDER / "Lib"
    inside.rename(tmp_path / "moved")
    try:
        inside.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("this account may not make links")
    assert starter.take_away() == str(folder / PYTHON_FOLDER)
    assert _files(outside) == {"os.py": b"theirs"}


def test_once_opened_it_stays(source: Path, folder: Path) -> None:
    starter = Starter(source, CAGES)
    _put(starter, folder)
    starter.kept = True
    assert starter.take_away() == ""
    assert (folder / PYTHON_FOLDER / "python.exe").exists()


def test_taking_away_waits_for_the_work_in_the_background(source: Path, folder: Path) -> None:
    """視窗關掉時背景還在開放，剛好做成了：那一份要留著。"""
    starter = Starter(source, CAGES)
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


# --- 只認安裝程式放的那一份 ---


def test_only_the_python_the_installer_put_is_used(source: Path, tmp_path: Path) -> None:
    helper = source.parent
    assert own_python(helper, source, "3.14.10") == source
    assert own_python(helper, source, "3.14.11") is None
    other = tmp_path / "Python314"
    other.mkdir()
    assert own_python(helper, other, "3.14.10") is None


def test_a_linked_python_is_not_used(source: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "is_link", lambda path: path == source)
    assert own_python(source.parent, source, "3.14.10") is None
