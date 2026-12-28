"""安裝程式怎麼放版本資料夾、換指標與啟動檔，以及每一步中斷之後剩下什麼（ADR-0358）。"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if sys.platform == "win32":
    import _winapi

import install as installer
import pytest
from touka_local import fsops, versions
from touka_local.versions import Pointer, VersionUnusable

if TYPE_CHECKING:
    from collections.abc import Callable

    from conftest import VersionMaker

LAUNCHER = b"# launcher\n"


class Machine:
    """一台假電腦：小幫手資料夾，加上可以隨意造的安裝來源。"""

    def __init__(self, maker: VersionMaker, tmp_path: Path) -> None:
        self.maker = maker
        self.helper = maker.helper
        self.app = maker.helper / "app"
        self.tmp = tmp_path

    def source(self, marker: str, *, launcher: bytes = LAUNCHER, **fields: object) -> Path:
        folder = self.tmp / f"src-{marker}"
        files = self.maker.contents(marker)
        manifest = self.maker.manifest(
            files, launcher_sha256=versions.digest_of(launcher), **fields
        )
        for name, data in {
            **files,
            versions.LAUNCHER_FILE: launcher,
            versions.MANIFEST_FILE: json.dumps(manifest).encode(),
        }.items():
            target = folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        return folder

    def package(self, marker: str, **fields: Any) -> installer.Package:
        return installer.read_package(self.source(marker, **fields))

    def install(self, marker: str, **fields: Any) -> str:
        package = self.package(marker, **fields)
        installer.install_version(self.helper, self.app, package)
        installer.clean_up(self.helper)
        return package.digest

    def opens(self) -> str:
        """啟動檔現在會開哪一版；打不開就丟 ``VersionUnusable``。"""
        assert (self.app / versions.LAUNCHER_FILE).is_file()
        assert (self.app / "versions.py").is_file()
        return versions.open_current(self.helper).name.removeprefix("app-")

    def folders(self) -> set[str]:
        return {entry.name for entry in self.helper.iterdir() if entry.is_dir()}

    def old_layout(self) -> None:
        (self.app / "touka_local").mkdir(parents=True)
        (self.app / "__main__.py").write_bytes(b"# 0.8.3\n")


@pytest.fixture
def machine(maker: VersionMaker, tmp_path: Path) -> Machine:
    return Machine(maker, tmp_path)


# --- 來源 ---


def test_the_package_holds_the_version_and_the_launcher(machine: Machine) -> None:
    package = machine.package("a", version="0.9.4")
    manifest = versions.parse_manifest(package.files[versions.MANIFEST_FILE])
    assert manifest.version == "0.9.4"
    assert set(package.files) == {versions.MANIFEST_FILE, *machine.maker.contents("a")}
    assert package.launcher == {
        versions.LAUNCHER_FILE: LAUNCHER,
        "versions.py": b"# a versions.py\n",
        "fsops.py": b"# a fsops.py\n",
    }


def test_windows_line_endings_are_put_back(machine: Machine) -> None:
    """從 Windows 的 clone 安裝時檔案可能是 CRLF，指紋照 LF 算。"""
    source = machine.source("a")
    expected = installer.read_package(source)
    for file in [p for p in source.rglob("*") if p.is_file()]:
        file.write_bytes(file.read_bytes().replace(b"\n", b"\r\n"))
    assert installer.read_package(source) == expected


@pytest.mark.parametrize(
    "name", ["touka_local/app.py", versions.LAUNCHER_FILE, versions.MANIFEST_FILE]
)
@pytest.mark.parametrize("missing", [True, False])
def test_a_source_that_differs_is_refused(machine: Machine, name: str, missing: bool) -> None:
    source = machine.source("a")
    if missing:
        (source / name).unlink()
    else:
        (source / name).write_bytes(b"{}")
    with pytest.raises(installer.InstallRefused):
        installer.read_package(source)


@pytest.mark.parametrize(
    "name", ["__pycache__/versions.cpython-314.pyc", "app.pyc", "versions.cp314-win_amd64.pyd"]
)
def test_compiled_files_next_to_the_source_stop_the_install(machine: Machine, name: str) -> None:
    """``git status`` 看不到它們，匯入時卻會先用它們。"""
    source = machine.source("a")
    installer.check_source(source)
    target = source / "touka_local" / name
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(b"x")
    with pytest.raises(installer.InstallRefused):
        installer.check_source(source)


def test_the_source_is_checked_before_anything_is_imported() -> None:
    text = Path(installer.__file__).read_text(encoding="utf-8")
    order = [
        "    check_flags(isolated=",
        "    check_source(",
        "sys.dont_write_bytecode = True",
        "sys.path.append(",
        "from touka_local import",
    ]
    places = [text.index(part, text.index('if __name__ == "__main__":')) for part in order]
    assert places == sorted(places)


# --- 裝好之後 ---


def test_installing_over_the_old_layout(machine: Machine) -> None:
    machine.old_layout()
    digest = machine.install("a")
    assert machine.opens() == digest
    assert versions.read_pointer(machine.helper) == Pointer(digest, None)
    assert {p.name for p in machine.app.iterdir()} == {
        versions.LAUNCHER_FILE,
        "versions.py",
        "fsops.py",
    }
    assert machine.folders() == {"app", versions.folder_name(digest)}


def test_the_version_before_is_kept(machine: Machine) -> None:
    first, second, third = machine.install("a"), machine.install("b"), machine.install("c")
    assert machine.opens() == third
    assert versions.read_pointer(machine.helper) == Pointer(third, second)
    assert machine.folders() == {"app", *map(versions.folder_name, (second, third))}
    assert first != second


def test_installing_the_same_version_again_changes_nothing(machine: Machine) -> None:
    first, second = machine.install("a"), machine.install("b")
    marker = machine.helper / versions.folder_name(second) / "touka_local" / "app.py"
    before = marker.stat().st_mtime_ns
    assert machine.install("b") == second
    assert versions.read_pointer(machine.helper) == Pointer(second, first)
    # 核對過就留用：名稱就是內容的指紋
    assert marker.stat().st_mtime_ns == before


def test_going_back_by_installing_the_version_before(machine: Machine) -> None:
    first, second = machine.install("a"), machine.install("b")
    machine.install("a")
    assert versions.read_pointer(machine.helper) == Pointer(first, second)


@pytest.mark.parametrize("damaged", [False, True])
def test_an_older_version_that_cannot_read_the_records_is_refused(
    machine: Machine, damaged: bool
) -> None:
    """舊版會把整份開放名單當成讀不懂。需要重裝時多半已經壞了，所以壞掉的也要比得出來。"""
    digest = machine.install("b", state_format=2, version="0.9.2")
    if damaged:
        (machine.helper / versions.folder_name(digest) / "touka_local" / "app.py").unlink()
    before = _states(machine)
    with pytest.raises(installer.OlderVersion) as refused:
        machine.install("a", state_format=1, version="0.9.1")
    assert _states(machine) == before
    pointer = machine.helper / versions.POINTER_FILE
    for needed in ("0.9.1", "0.9.2", "要全部重新設定", str(pointer)):
        assert needed in str(refused.value)
    # 真的要裝舊的：照訊息說的做就裝得了
    pointer.unlink()
    assert machine.install("a", state_format=1, version="0.9.1") == machine.opens()


def test_an_installed_version_that_is_busy_is_looked_at_again(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """防毒占住清單時不能當成比不出來：那樣就照裝了。"""
    machine.install("b", state_format=2)
    before = _states(machine)
    package = machine.package("a", state_format=1)
    waits: list[float] = []
    real = Path.read_bytes
    busy = [2]

    def read(self: Path) -> bytes:
        if self.name == versions.MANIFEST_FILE and len(waits) < busy[0]:
            raise PermissionError(13, "in use")
        return real(self)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", read)
        patch.setattr(installer.time, "sleep", waits.append)
        with pytest.raises(installer.OlderVersion):
            installer.install_version(machine.helper, machine.app, package)
        assert len(waits) == 2
        busy[0] = 10_000
        with pytest.raises(installer.InstallRefused, match="看不出能不能裝") as refused:
            installer.install_version(machine.helper, machine.app, package)
        assert str(machine.helper / versions.POINTER_FILE) in str(refused.value)
    assert _states(machine) == before


def test_the_same_version_is_put_back_without_comparing(machine: Machine) -> None:
    """清單一直讀不到時（這裡是變成資料夾），重裝同一版要修得好。"""
    digest = machine.install("a")
    manifest = machine.helper / versions.folder_name(digest) / versions.MANIFEST_FILE
    manifest.unlink()
    manifest.mkdir()
    assert machine.install("a") == machine.opens()


def test_a_version_with_a_newer_format_is_installed(machine: Machine) -> None:
    machine.install("a", state_format=1)
    assert machine.install("b", state_format=2) == machine.opens()


@pytest.mark.parametrize("broken", [None, b"{}"])
def test_an_installed_version_that_cannot_be_read_does_not_stop_a_reinstall(
    machine: Machine, broken: bytes | None
) -> None:
    digest = machine.install("b", state_format=2)
    manifest = machine.helper / versions.folder_name(digest) / versions.MANIFEST_FILE
    if broken is None:
        manifest.unlink()
    else:
        manifest.write_bytes(broken)
    assert machine.install("a", state_format=1) == machine.opens()


def test_a_damaged_folder_is_replaced(machine: Machine) -> None:
    digest = machine.install("a")
    (machine.helper / versions.folder_name(digest) / "extra.py").write_bytes(b"x")
    with pytest.raises(VersionUnusable):
        machine.opens()
    machine.install("a")
    assert machine.opens() == digest
    assert machine.folders() == {"app", versions.folder_name(digest)}


def test_the_records_are_left_alone(machine: Machine) -> None:
    """鑰匙、開關、開放名單、租約：安裝程式不碰，也不會幫人打開任何東西。"""
    names = ["decision_key", "mode_following.json", "mode_reset.json", "grants.json", "lease.json"]
    for name in [*names, "exec/exec_revoked.json", "journal/1.json"]:
        file = machine.helper / name
        file.parent.mkdir(exist_ok=True)
        file.write_text(name, encoding="utf-8")
    records = _states(machine)
    machine.install("a")
    machine.install("b")
    after = _states(machine)
    assert {name: after[name] for name in records} == records


def test_an_unreadable_pointer_leaves_no_version_before(machine: Machine) -> None:
    machine.install("a")
    (machine.helper / versions.POINTER_FILE).write_bytes(b"{")
    digest = machine.install("b")
    assert versions.read_pointer(machine.helper) == Pointer(digest, None)


# --- 中斷 ---


class Stop(BaseException):
    """像 Ctrl+C：不是 ``OSError``。"""


def _interrupt_rename(
    monkeypatch: pytest.MonkeyPatch, name: str, error: BaseException, *, after: bool = False
) -> None:
    """把 ``name`` 改名時丟出 ``error``；``after`` 是改完名才丟。只丟一次。"""
    real = Path.rename
    left = [error]

    def rename(self: Path, target: Path) -> Path:
        if self.name == name and left:
            problem = left.pop()
            if after:
                real(self, target)
            raise problem
        return real(self, target)

    monkeypatch.setattr(Path, "rename", rename)


def _states(machine: Machine) -> dict[str, bytes]:
    return {
        p.relative_to(machine.helper).as_posix(): p.read_bytes()
        for p in machine.helper.rglob("*")
        if p.is_file() and ".new" not in p.as_posix()
    }


_ERRORS = [OSError("locked"), Stop()]


@pytest.mark.parametrize("error", _ERRORS, ids=["locked", "ctrl-c"])
@pytest.mark.parametrize("place", ["app", "app.new", "current.json", "current.json.new"])
@pytest.mark.parametrize("before", ["old layout", "another version"])
def test_a_stop_before_the_launcher_is_in_place_changes_nothing(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, before: str, place: str, error: BaseException
) -> None:
    if before == "old layout":
        if place == "current.json":
            pytest.skip("還沒有指標，沒有這一步")
        machine.old_layout()
    else:
        machine.install("a")
    states = _states(machine)
    package = machine.package("b", launcher=b"# new launcher\n")
    _interrupt_rename(monkeypatch, place, error)
    with pytest.raises(type(error)):
        installer.install_version(machine.helper, machine.app, package)
    monkeypatch.undo()
    assert not installer.is_installed(machine.helper, machine.app, package)
    kept = {k: v for k, v in _states(machine).items() if not k.startswith(f"app-{package.digest}")}
    assert kept == states
    if before == "another version":
        assert machine.opens() != package.digest
    # 再裝一次就好
    machine.install("b", launcher=b"# new launcher\n")
    assert machine.opens() == package.digest


@pytest.mark.parametrize("error", _ERRORS, ids=["locked", "ctrl-c"])
@pytest.mark.parametrize("before", ["old layout", "another version"])
def test_a_stop_after_the_launcher_is_in_place_restores_nothing(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, before: str, error: BaseException
) -> None:
    """新的啟動檔已經就位：還原指標反而會打不開。"""
    if before == "old layout":
        machine.old_layout()
    else:
        machine.install("a")
    package = machine.package("b", launcher=b"# new launcher\n")
    _interrupt_rename(monkeypatch, "app.new", error, after=True)
    with pytest.raises(type(error)):
        installer.install_version(machine.helper, machine.app, package)
    monkeypatch.undo()
    assert installer.is_installed(machine.helper, machine.app, package)
    assert machine.opens() == package.digest


@pytest.mark.parametrize("error", _ERRORS, ids=["locked", "ctrl-c"])
def test_a_damaged_folder_stays_when_it_cannot_be_replaced(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    digest = machine.install("a")
    name = versions.folder_name(digest)
    (machine.helper / name / "extra.py").write_bytes(b"x")
    _interrupt_rename(monkeypatch, f"{name}.new", error)
    with pytest.raises(type(error)):
        machine.install("a")
    assert (machine.helper / name / "extra.py").read_bytes() == b"x"


def test_a_full_disk_changes_nothing(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    machine.install("a")
    states = _states(machine)
    real, written = fsops.write_synced, []

    def full(file: Path, data: bytes) -> None:
        written.append(file)
        if len(written) == 3:
            raise OSError("disk full")
        real(file, data)

    monkeypatch.setattr(fsops, "write_synced", full)
    with pytest.raises(OSError, match="disk full"):
        machine.install("b")
    assert _states(machine) == states


def test_the_only_copy_is_put_back_before_anything_is_removed(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """上次斷電在兩次改名之間：``app`` 只剩 ``app.old``，這次又裝失敗，它也還在。"""
    machine.old_layout()
    states = _states(machine)
    machine.app.rename(machine.helper / "app.old")

    def full(file: Path, _data: bytes) -> None:
        raise OSError("disk full")

    package = machine.package("a")
    monkeypatch.setattr(fsops, "write_synced", full)
    with pytest.raises(OSError, match="disk full"):
        fsops.place_files(machine.app, package.launcher)
    assert _states(machine) == states


def test_a_pointer_that_cannot_be_read_stops_before_anything(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """當成沒有指標的話，上一版會被清掉，失敗時還會刪掉好的指標。"""
    machine.install("a")
    states = _states(machine)
    package = machine.package("b")

    def locked(_file: Path) -> str:
        raise PermissionError("locked")

    monkeypatch.setattr(fsops, "read_durable_text", locked)
    with pytest.raises(PermissionError):
        installer.install_version(machine.helper, machine.app, package)
    monkeypatch.undo()
    assert _states(machine) == states


def test_a_version_is_checked_again_after_it_is_placed(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """防毒可能一放好就拿走一個檔：還沒換指標就停。"""
    digest, package = machine.install("a"), machine.package("b")
    real = fsops.place_files

    def quarantine(folder: Path, files: Any) -> None:
        real(folder, files)
        (folder / "touka_local" / "app.py").unlink(missing_ok=True)

    monkeypatch.setattr(fsops, "place_files", quarantine)
    with pytest.raises(VersionUnusable):
        installer.install_version(machine.helper, machine.app, package)
    assert machine.opens() == digest


# --- 失敗時說的話：照下次打開會怎樣 ---


def _said(machine: Machine, package: installer.Package, capsys: pytest.CaptureFixture[str]) -> str:
    assert installer._report_failure("x", (machine.helper, machine.app, package)) == 1
    return capsys.readouterr().err


def test_the_words_follow_what_opens_next(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    first, second = machine.package("a"), machine.package("b")
    broken = "沒有裝好，小幫手現在可能打不開"
    # 第一次安裝就失敗
    assert _said(machine, first, capsys).startswith(broken)
    machine.old_layout()
    assert _said(machine, first, capsys).startswith("沒有安裝")
    machine.install("a")
    assert _said(machine, second, capsys).startswith("沒有安裝")
    assert _said(machine, first, capsys).startswith("新版已經裝好")
    # 目前這版壞了，重裝又失敗
    (machine.helper / versions.folder_name(first.digest) / "touka_local" / "app.py").unlink()
    assert _said(machine, first, capsys).startswith(broken)
    # 指標放不回去：下次開的是新的那版
    machine.install("b")
    (machine.app / versions.LAUNCHER_FILE).write_bytes(b"# an older launcher\n")
    assert _said(machine, second, capsys).startswith("新版已經裝好")
    (machine.app / versions.LAUNCHER_FILE).unlink()
    assert _said(machine, second, capsys).startswith(broken)


def test_files_are_flushed_to_the_disk(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """斷電後不能是「指標換好了、檔案是空的」。"""
    synced: list[int] = []
    monkeypatch.setattr(fsops.os, "fsync", synced.append)
    fsops.write_synced(tmp_path / "x", b"data")
    assert (tmp_path / "x").read_bytes() == b"data"
    assert len(synced) == 1


# --- 清理 ---


def test_cleaning_removes_only_old_versions(machine: Machine) -> None:
    first, second = machine.install("a"), machine.install("b")
    stray, hexes = machine.maker.add("stray"), "0" * 64
    ours = [f"app-{hexes}.new", f"app-{hexes}.old", "app.old", "app.new"]
    theirs = [
        "app-x",
        "app-notes",
        f"app-{hexes}.keep",
        f"app-{hexes}0",
        f"xapp-{hexes}",
        "python-3.14.10",
        "journal",
        "exec",
    ]
    for name in (*ours, *theirs):
        (machine.helper / name).mkdir()
        (machine.helper / name / "f").write_bytes(b"x")
    assert installer.clean_up(machine.helper) == ""
    kept = {"app", versions.folder_name(first), versions.folder_name(second), *theirs}
    assert machine.folders() == kept
    assert versions.folder_name(stray) not in machine.folders()


def test_cleaning_without_a_pointer_removes_nothing(machine: Machine) -> None:
    machine.install("a")
    before = machine.folders()
    (machine.helper / versions.POINTER_FILE).write_bytes(b"{")
    installer.clean_up(machine.helper)
    assert machine.folders() == before


def _link(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        _winapi.CreateJunction(str(target), str(link))
        return
    link.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize("inside", [False, True])
def test_cleaning_does_not_follow_links(machine: Machine, tmp_path: Path, inside: bool) -> None:
    machine.install("a")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    stale = machine.helper / f"app-{'0' * 64}"
    if inside:
        stale.mkdir()
        _link(stale / "linked", outside)
    else:
        _link(stale, outside)
    assert installer.clean_up(machine.helper) == ""
    assert not stale.exists()
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_cleaning_removes_a_link_whose_target_is_gone(machine: Machine, tmp_path: Path) -> None:
    machine.install("a")
    gone = tmp_path / "gone"
    gone.mkdir()
    stale = machine.helper / f"app-{'0' * 64}"
    stale.mkdir()
    _link(stale / "linked", gone)
    gone.rmdir()
    assert installer.clean_up(machine.helper) == ""
    assert not stale.exists()


def test_a_folder_that_cannot_be_removed_is_reported(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine.install("a")
    stale = machine.helper / f"app-{'0' * 64}"
    stale.mkdir()

    def stubborn(_folder: Path) -> None:
        raise OSError("in use")

    monkeypatch.setattr(fsops, "remove_tree", stubborn)
    assert stale.name in installer.clean_up(machine.helper)


# --- 換內容、失敗時保證舊內容還在（fsops）---


def _fail_renames(monkeypatch: pytest.MonkeyPatch, fails: Callable[[Path, int], bool]) -> None:
    real, count = Path.rename, [0]

    def rename(self: Path, target: Path) -> Path:
        count[0] += 1
        if fails(self, count[0]):
            raise OSError("scanner")
        return real(self, target)

    monkeypatch.setattr(Path, "rename", rename)


def test_both_renames_failing_once_keeps_the_old_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """防毒同時開著兩個檔：就位與放回去都失敗，再試一次要放得回去。"""
    file = tmp_path / "x.json"
    file.write_text("old", encoding="utf-8")
    _fail_renames(monkeypatch, lambda _path, count: count in {2, 3})
    with pytest.raises(OSError, match="scanner"):
        fsops.durable_replace_text(file, "new")
    assert file.read_text(encoding="utf-8") == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["x.json"]


def test_the_only_copy_is_never_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "x.json"
    file.write_text("old", encoding="utf-8")
    _fail_renames(monkeypatch, lambda _path, count: count >= 2)
    with pytest.raises(OSError, match="scanner"):
        fsops.durable_replace_text(file, "new")
    # 一直放不回去：暫存檔是完整的新內容，留著才讀得到
    assert fsops.read_durable_text(file) == "new"


def test_a_copy_left_by_a_crash_is_never_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """上次當機只留下暫存檔，這次第一步就收不回來：那是唯一的一份。"""
    file = tmp_path / "x.json"
    fsops.temporary_path(file).write_text("old", encoding="utf-8")
    _fail_renames(monkeypatch, lambda _path, _count: True)
    with pytest.raises(OSError, match="scanner"):
        fsops.durable_replace_text(file, "new")
    assert fsops.read_durable_text(file) == "old"


def test_a_failed_first_write_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "x.json"
    _fail_renames(monkeypatch, lambda _path, _count: True)
    with pytest.raises(OSError, match="scanner"):
        fsops.durable_replace_text(file, "new")
    assert list(tmp_path.iterdir()) == []


# --- 真的跑一次 install.py ---


@pytest.mark.skipif(sys.platform != "win32", reason="安裝程式只支援 Windows")
def test_the_real_installer_from_a_clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """照 README「進階」的命令列，所有位置都指到暫存資料夾。"""
    clone = tmp_path / "clone" / "ToukaLocal"
    local = Path(installer.__file__).parent
    shutil.copytree(local, clone, ignore=shutil.ignore_patterns("__pycache__"))
    places = {
        "LOCALAPPDATA": tmp_path / "local",
        "APPDATA": tmp_path / "roaming",
        "USERPROFILE": tmp_path / "me",
    }
    touka = tmp_path / "Touka"
    for folder in (*places.values(), touka, tmp_path / "me" / "Desktop"):
        folder.mkdir()
    for name, folder in places.items():
        monkeypatch.setenv(name, str(folder))

    def run(*flags: str) -> subprocess.CompletedProcess[bytes]:
        options = ["--touka-folder", str(touka), "--autostart"]
        command = [sys.executable, *flags, str(clone / "install.py"), *options]
        return subprocess.run(command, capture_output=True, timeout=120, check=False)

    assert run("-I").returncode == 1
    helper = tmp_path / "local" / "ToukaLocal"
    assert not helper.exists()
    done = run("-I", "-S")
    assert done.returncode == 0, done.stderr
    current = versions.open_current(helper)
    assert (current / "touka_local" / "app.py").read_bytes() == (
        (local / "touka_local" / "app.py").read_bytes().replace(b"\r\n", b"\n")
    )
    assert (tmp_path / "me" / "Desktop" / "ToukaLocal.cmd").is_file()
    assert not list(clone.rglob("__pycache__"))
    # 藏了編譯過的檔就停下，什麼都不動
    (clone / "touka_local" / "__pycache__").mkdir()
    before = {p: p.stat().st_mtime_ns for p in helper.rglob("*")}
    assert run("-I", "-S").returncode == 1
    assert {p: p.stat().st_mtime_ns for p in helper.rglob("*")} == before
