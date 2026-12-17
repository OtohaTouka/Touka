"""版本資料夾的核對、指標與啟動檔（ADR-0358）。"""

from __future__ import annotations

import ast
import json
import runpy
import subprocess
import sys
import types
from pathlib import Path
from typing import TYPE_CHECKING, Any

import install as installer
import pytest
from touka_local import versions, winapi
from touka_local.fsops import durable_write_text, temporary_path
from touka_local.presence import BACKGROUND_FLAG
from touka_local.versions import Pointer, VersionUnusable

if sys.platform == "win32":
    import _winapi

if TYPE_CHECKING:
    from collections.abc import Callable

    from conftest import VersionMaker

_FLAGS = {name: getattr(sys.flags, name) for name in sys.flags.__match_args__}
LOCAL = Path(__file__).resolve().parents[3] / "ToukaLocal"
LAUNCHER = LOCAL / versions.LAUNCHER_FILE
A, B = "a" * 64, "b" * 64


# --- manifest ---


def _manifest(maker: VersionMaker, **fields: object) -> bytes:
    return json.dumps(maker.manifest(maker.contents("x"), **fields)).encode()


def test_manifest_is_read_back(maker: VersionMaker) -> None:
    manifest = versions.parse_manifest(_manifest(maker, version="0.10.2", security_level=3))
    assert (manifest.version, manifest.security_level) == ("0.10.2", 3)
    assert (manifest.layout, manifest.state_format, manifest.protocol) == (versions.LAYOUT, 1, 5)
    assert set(manifest.files) == set(maker.contents("x"))


def _with_file(name: str) -> dict[str, str]:
    needed = ("__init__.py", "app.py", "fsops.py", "versions.py")
    return {**{f"touka_local/{n}": A for n in needed}, name: A}


@pytest.mark.parametrize("name", ["touka_local/win32_job.py", "touka_local/_x.py"])
def test_manifest_accepts_plain_names(maker: VersionMaker, name: str) -> None:
    assert name in versions.parse_manifest(_manifest(maker, files=_with_file(name))).files


@pytest.mark.parametrize(
    "name",
    [
        "../evil.py",
        "touka_local/../evil.py",
        "touka_local\\evil.py",
        "c:evil.py",
        "/evil.py",
        "evil.py",
        "__main__.py",
        "touka_local/sub/evil.py",
        "touka_local/App.py",
        "touka_local/nul.py",
        "touka_local/com1.py",
        "touka_local/evil.pyd",
        "touka_local/evil.py\n",
        "touka_local/e.vil.py",
        "touka_local/évil.py",
        "touka_local/1.py",
    ],
)
def test_manifest_refuses_other_names(maker: VersionMaker, name: str) -> None:
    with pytest.raises(VersionUnusable):
        versions.parse_manifest(_manifest(maker, files=_with_file(name)))


@pytest.mark.parametrize("missing", ["__init__.py", "app.py", "fsops.py", "versions.py"])
def test_manifest_needs_the_files_a_start_needs(maker: VersionMaker, missing: str) -> None:
    files = _with_file("touka_local/x.py")
    del files[f"touka_local/{missing}"]
    with pytest.raises(VersionUnusable):
        versions.parse_manifest(_manifest(maker, files=files))


@pytest.mark.parametrize(
    "fields",
    [
        {"layout": True},
        {"layout": "2"},
        {"state_format": 0},
        {"security_level": -1},
        {"security_level": 1.0},
        {"protocol": None},
        {"version": "0.9"},
        {"version": "0.9.0\n"},
        {"version": "0.9.0-x"},
        {"version": "٠.٩.٠"},
        {"python": "3.14"},
        {"python_sha256": "AB" * 32},
        {"launcher_sha256": "ab" * 31},
        {"files": []},
        {"files": {"touka_local/app.py": 1}},
        {"extra": 1},
    ],
)
def test_manifest_refuses_other_values(maker: VersionMaker, fields: dict[str, object]) -> None:
    with pytest.raises(VersionUnusable):
        versions.parse_manifest(_manifest(maker, **fields))


def test_manifest_limits_the_number_of_files(maker: VersionMaker) -> None:
    many = {f"touka_local/m{n}.py": A for n in range(versions.MAX_FILES)}
    with pytest.raises(VersionUnusable):
        versions.parse_manifest(_manifest(maker, files={**_with_file("touka_local/x.py"), **many}))


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"[]",
        b"null",
        b"\xff\xfe",
        b"[" * 60_000,
        b'{"layout": 2, "layout": 2}',
    ],
    ids=["empty", "list", "null", "not-utf8", "too-deep", "repeated"],
)
def test_unreadable_data_is_always_the_same_error(data: bytes) -> None:
    with pytest.raises(VersionUnusable):
        versions.parse_manifest(data)
    with pytest.raises(VersionUnusable):
        versions.parse_pointer(data)


def test_a_missing_field_is_refused(maker: VersionMaker) -> None:
    fields = maker.manifest(maker.contents("x"))
    for name in fields:
        short = {key: value for key, value in fields.items() if key != name}
        with pytest.raises(VersionUnusable):
            versions.parse_manifest(json.dumps(short).encode())


def test_a_repeated_key_is_refused(maker: VersionMaker) -> None:
    data = _manifest(maker)
    with pytest.raises(VersionUnusable):
        versions.parse_manifest(b'{"version": "9.9.9", ' + data[1:])


# --- 指標 ---


@pytest.mark.parametrize("pointer", [Pointer(A, None), Pointer(A, B)])
def test_pointer_round_trip(pointer: Pointer) -> None:
    assert versions.parse_pointer(versions.pointer_text(pointer).encode()) == pointer


@pytest.mark.parametrize(
    "payload",
    [
        {"current": A},
        {"previous": A},
        {"current": None, "previous": None},
        {"current": A, "previous": A},
        {"current": A.upper(), "previous": None},
        {"current": f"app-{A}", "previous": None},
        {"current": f"{A}.new", "previous": None},
        {"current": f"{A}\n", "previous": None},
        {"current": A, "previous": ""},
        {"current": A, "previous": None, "x": 1},
        {"current": 1, "previous": None},
    ],
)
def test_other_pointers_are_refused(payload: dict[str, object]) -> None:
    with pytest.raises(VersionUnusable):
        versions.parse_pointer(json.dumps(payload).encode())


def test_pointer_is_read_from_the_folder(maker: VersionMaker) -> None:
    maker.point(A, B)
    assert versions.read_pointer(maker.helper) == Pointer(A, B)


def test_missing_pointer(maker: VersionMaker, monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    monkeypatch.setattr(versions.time, "sleep", waits.append)
    with pytest.raises(VersionUnusable):
        versions.read_pointer(maker.helper)
    # 換檔的空檔：只再試一次
    assert len(waits) == 1


def test_pointer_left_in_the_temporary_file(maker: VersionMaker) -> None:
    file = maker.helper / versions.POINTER_FILE
    durable_write_text(file, versions.pointer_text(Pointer(A, None)))
    file.rename(temporary_path(file))
    assert versions.read_pointer(maker.helper) == Pointer(A, None)
    # 正式檔在就只看正式檔
    maker.point(B)
    assert versions.read_pointer(maker.helper) == Pointer(B, None)


def test_a_broken_pointer_never_falls_back(maker: VersionMaker) -> None:
    file = maker.helper / versions.POINTER_FILE
    file.write_bytes(b"{")
    temporary_path(file).write_text(versions.pointer_text(Pointer(A, None)), encoding="utf-8")
    with pytest.raises(VersionUnusable):
        versions.read_pointer(maker.helper)


def test_a_locked_pointer_never_falls_back(
    maker: VersionMaker, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = maker.helper / versions.POINTER_FILE
    maker.point(B)
    temporary_path(file).write_text(versions.pointer_text(Pointer(A, None)), encoding="utf-8")
    real = versions._read

    def locked(path: Path, limit: int) -> bytes:
        if path == file:
            raise PermissionError("locked")
        return real(path, limit)

    monkeypatch.setattr(versions, "_read", locked)
    monkeypatch.setattr(versions.time, "sleep", lambda _seconds: None)
    with pytest.raises(VersionUnusable):
        versions.read_pointer(maker.helper)


def test_the_pointer_is_tried_again_while_it_is_being_replaced(
    maker: VersionMaker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(versions.time, "sleep", lambda _seconds: maker.point(A))
    assert versions.read_pointer(maker.helper) == Pointer(A, None)


def test_a_huge_pointer_is_refused(maker: VersionMaker) -> None:
    file = maker.helper / versions.POINTER_FILE
    file.write_bytes(b" " * 5000 + versions.pointer_text(Pointer(A, None)).encode())
    with pytest.raises(VersionUnusable):
        versions.read_pointer(maker.helper)


# --- 核對一個版本 ---


def _folder(maker: VersionMaker, digest: str) -> Path:
    return maker.helper / versions.folder_name(digest)


def test_a_complete_version_passes(maker: VersionMaker) -> None:
    digest = maker.add(version="0.9.4")
    assert versions.verify(maker.helper, digest).version == "0.9.4"
    maker.point(digest)
    assert versions.open_current(maker.helper) == _folder(maker, digest)


def _change(name: str, data: bytes) -> Callable[[Path], object]:
    return lambda folder: (folder / name).write_bytes(data)


@pytest.mark.parametrize(
    "spoil",
    [
        _change("touka_local/app.py", b"# changed\n"),
        _change("touka_local/app.py", b""),
        _change("touka_local/extra.py", b""),
        _change("touka_local/app.pyd", b""),
        _change("extra.py", b""),
        _change("manifest.json", b"{}"),
        lambda folder: (folder / "touka_local" / "app.py").unlink(),
        lambda folder: (folder / "manifest.json").unlink(),
        lambda folder: (folder / "touka_local" / "__pycache__").mkdir(),
        lambda folder: folder.rename(folder.with_name("elsewhere")),
    ],
)
def test_any_difference_is_refused(maker: VersionMaker, spoil: Callable[[Path], object]) -> None:
    digest = maker.add()
    spoil(_folder(maker, digest))
    with pytest.raises(VersionUnusable):
        versions.verify(maker.helper, digest)


def test_the_manifest_has_to_match_the_folder_name(maker: VersionMaker) -> None:
    """改了檔又照著改 manifest：名稱對不上就不收。"""
    digest, other = maker.add("a"), maker.add("b")
    old, new = _folder(maker, digest), _folder(maker, other)
    old.rename(maker.helper / "gone")
    new.rename(old)
    with pytest.raises(VersionUnusable):
        versions.verify(maker.helper, digest)


def test_another_layout_is_refused(maker: VersionMaker) -> None:
    digest = maker.add(layout=versions.LAYOUT + 1)
    with pytest.raises(VersionUnusable):
        versions.verify(maker.helper, digest)


@pytest.mark.parametrize("over", [1, 6])
def test_a_huge_file_is_refused(
    maker: VersionMaker, monkeypatch: pytest.MonkeyPatch, over: int
) -> None:
    """剛好多一個位元組也算：那時讀得到整個檔，指紋是對的，後面再加什麼就看不到。"""
    digest = maker.add()
    largest = max(len(data) for data in maker.contents("a").values())
    monkeypatch.setattr(versions, "MAX_FILE_BYTES", largest - over)
    with pytest.raises(VersionUnusable):
        versions.verify(maker.helper, digest)


def _link(link: Path, target: Path) -> None:
    if sys.platform == "win32" and target.is_dir():
        _winapi.CreateJunction(str(target), str(link))
        return
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError:
        pytest.skip("這台電腦不能建符號連結")


@pytest.mark.parametrize("name", ["", "touka_local", "touka_local/app.py", "manifest.json"])
def test_links_are_refused(maker: VersionMaker, tmp_path: Path, name: str) -> None:
    digest = maker.add()
    place = _folder(maker, digest) / name
    moved = tmp_path / "moved"
    place.rename(moved)
    _link(place, moved)
    with pytest.raises(VersionUnusable):
        versions.verify(maker.helper, digest)


def test_a_file_that_cannot_be_read_is_the_same_error(
    maker: VersionMaker, monkeypatch: pytest.MonkeyPatch
) -> None:
    digest = maker.add()

    def denied(_self: Path) -> None:
        raise PermissionError

    monkeypatch.setattr(Path, "iterdir", denied)
    with pytest.raises(VersionUnusable):
        versions.verify(maker.helper, digest)


def test_the_running_folder_names_its_version(maker: VersionMaker) -> None:
    digest = maker.add()
    package = _folder(maker, digest) / "touka_local" / "versions.py"
    assert versions.running_digest(maker.helper, package) == digest
    assert versions.running_digest(maker.helper.parent, package) is None
    assert versions.running_digest(LOCAL, LOCAL / "touka_local" / "versions.py") is None


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        ({}, None),
        ({"version": "0.8.0", "security_level": 9, "protocol": 4}, None),
        ({"state_format": 2}, versions.SWITCH_STATE),
        ({"python": "3.14.11"}, versions.SWITCH_PYTHON),
        ({"python_sha256": A}, versions.SWITCH_PYTHON),
    ],
)
def test_when_another_version_can_take_over(
    maker: VersionMaker, fields: dict[str, object], problem: str | None
) -> None:
    mine = versions.parse_manifest(_manifest(maker))
    other = versions.parse_manifest(_manifest(maker, **fields))
    assert versions.switch_problem(mine, other) == problem
    assert versions.switch_problem(other, mine) == problem


# --- 啟動檔 ---


# 啟動檔旁邊的兩個檔，和版本資料夾裡的是同一份
LAUNCHER_HELPERS = ("versions.py", "fsops.py")


class FakeTk:
    """訊息框的假實作：Linux CI 沒有 tkinter，Windows 也不要真的跳視窗。"""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.shown: list[str] = []
        self.asked: list[str] = []
        # 人怎麼回答；回答之前可以先出事
        self.answer = lambda: False
        box = types.ModuleType("tkinter.messagebox")
        box.askyesno = self._ask  # type: ignore[attr-defined]
        box.showerror = lambda _title, text: self.shown.append(text)  # type: ignore[attr-defined]
        package = types.ModuleType("tkinter")
        package.messagebox = box  # type: ignore[attr-defined]
        package.Tk = lambda: types.SimpleNamespace(withdraw=lambda: None)  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "tkinter", package)
        monkeypatch.setitem(sys.modules, "tkinter.messagebox", box)

    def _ask(self, _title: str, text: str, *, default: str, icon: str) -> bool:
        assert (default, icon) == ("no", "warning")
        self.asked.append(text)
        return self.answer()


class Start:
    """在同一個程序裡跑啟動檔；載入的 ``touka_local`` 是版本資料夾裡假的那份。"""

    def __init__(self, maker: VersionMaker, monkeypatch: pytest.MonkeyPatch) -> None:
        self.helper = maker.helper
        self.tk = FakeTk(monkeypatch)
        self.app = maker.helper / "app"
        self.app.mkdir()
        (self.app / "__main__.py").write_bytes(LAUNCHER.read_bytes())
        for name in LAUNCHER_HELPERS:
            (self.app / name).write_bytes((LOCAL / "touka_local" / name).read_bytes())
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(sys, "dont_write_bytecode", sys.dont_write_bytecode)
        self.flags(monkeypatch, isolated=1, no_site=1)
        for name in [
            n for n in sys.modules if n.split(".")[0] in {"touka_local", "versions", "fsops"}
        ]:
            monkeypatch.delitem(sys.modules, name)
        self.path = [str(self.app), *sys.path]
        monkeypatch.setattr(sys, "path", self.path)

    @staticmethod
    def flags(monkeypatch: pytest.MonkeyPatch, **values: int) -> None:
        # 只換這兩個：runpy 第一次匯入東西時還要讀其他旗標
        monkeypatch.setattr(sys, "flags", types.SimpleNamespace(**{**_FLAGS, **values}))

    def run(self) -> object:
        with pytest.raises(SystemExit) as caught:
            runpy.run_path(str(self.app / "__main__.py"), run_name="__main__")
        for name in [
            n for n in sys.modules if n.split(".")[0] in {"touka_local", "versions", "fsops"}
        ]:
            del sys.modules[name]
        return caught.value.code


@pytest.fixture
def start(maker: VersionMaker, monkeypatch: pytest.MonkeyPatch) -> Start:
    return Start(maker, monkeypatch)


_APP = b"from pathlib import Path\n\ndef main():\n    return Path(__file__).parent.parent.name\n"


def _add_app(maker: VersionMaker, source: bytes = _APP, **fields: object) -> str:
    real = maker.contents
    maker.contents = lambda marker: {**real(marker), "touka_local/app.py": source}  # type: ignore[method-assign]
    try:
        return maker.add(**fields)
    finally:
        maker.contents = real  # type: ignore[method-assign]


def test_the_launcher_opens_the_current_version(start: Start, maker: VersionMaker) -> None:
    old, new = _add_app(maker, version="0.9.0"), _add_app(maker, version="0.9.1")
    maker.point(new, old)
    assert start.run() == versions.folder_name(new)
    assert start.path[0] == str(_folder(maker, new))
    assert str(start.app) not in start.path
    assert start.tk.shown == []
    assert not (_folder(maker, new) / "touka_local" / "__pycache__").exists()


def _says_how_to_reinstall(start: Start) -> None:
    assert len(start.tk.shown) == 1
    assert versions.REINSTALL_HELP in start.tk.shown[0]


@pytest.mark.parametrize("broken", ["pointer", "missing", "file"])
def test_a_broken_version_stops_with_a_message(
    start: Start, maker: VersionMaker, broken: str
) -> None:
    """不自動改開上一版。"""
    old, new = _add_app(maker, version="0.9.0"), _add_app(maker, version="0.9.1")
    maker.point(new, old)
    if broken == "pointer":
        (maker.helper / versions.POINTER_FILE).write_bytes(b"{")
    elif broken == "missing":
        _folder(maker, new).rename(maker.helper / "gone")
    else:
        (_folder(maker, new) / "touka_local" / "app.py").write_bytes(_APP + b"#")
    assert start.run() == 1
    _says_how_to_reinstall(start)
    # 核對沒過之前不換載入的位置
    assert start.path[0] == str(start.app)


@pytest.mark.parametrize("error", ["raise PermissionError('x')", "import no_such_module", "x ="])
def test_a_version_that_fails_to_load_stops_with_a_message(
    start: Start, maker: VersionMaker, error: str
) -> None:
    maker.point(_add_app(maker, error.encode()))
    assert start.run() == 1
    _says_how_to_reinstall(start)


@pytest.mark.parametrize("name", ["versions.py", "fsops.py"])
@pytest.mark.parametrize("content", [None, b"raise OSError\n", b"x = \n"])
def test_a_broken_launcher_folder_stops_with_a_message(
    start: Start, maker: VersionMaker, content: bytes | None, name: str
) -> None:
    maker.point(_add_app(maker))
    if content is None:
        (start.app / name).unlink()
    else:
        (start.app / name).write_bytes(content)
    assert start.run() == 1
    _says_how_to_reinstall(start)


def test_an_error_inside_the_helper_is_said(
    start: Start, maker: VersionMaker, caplog: pytest.LogCaptureFixture
) -> None:
    """``pythonw`` 沒有主控台：不說的話，壞掉的新版就是點了沒反應。"""
    maker.point(_add_app(maker, b"def main():\n    raise RuntimeError('inside')\n"))
    assert start.run() == 1
    _says_how_to_reinstall(start)
    assert "inside" in start.tk.shown[0]
    # 事後看 helper.log 查得到在哪裡壞的
    assert "RuntimeError" in caplog.text


# --- 新版一開就壞：先問人，再換回上一版（ADR-0358 B）---

_CRASH = b"def main():\n    raise RuntimeError('inside')\n"


def _crashing(maker: VersionMaker, source: bytes = _CRASH, **older: object) -> tuple[str, str]:
    """剛更新到 0.10.1 就壞掉，上一版是 0.10.0。回傳（上一版、這一版）的指紋。"""
    old = _add_app(maker, **{"version": "0.10.0", **older})
    new = _add_app(maker, source, version="0.10.1", security_level=2)
    maker.point(new, old)
    return old, new


@pytest.mark.parametrize("source", [_CRASH, b"x =", b"import no_such_module\n"])
def test_a_new_version_that_fails_can_go_back(
    start: Start, maker: VersionMaker, source: bytes
) -> None:
    old, new = _crashing(maker, source, security_level=2)
    start.tk.answer = lambda: True
    assert start.run() == 1
    assert "換回上一版 0.10.0 嗎" in start.tk.asked[0]
    assert versions.read_pointer(maker.helper) == versions.Pointer(old, new)
    assert "已換回 0.10.0" in start.tk.shown[0]
    # 再打開就是上一版
    start.path[0] = str(start.app)
    assert start.run() == versions.folder_name(old)


def test_going_back_needs_a_yes(start: Start, maker: VersionMaker) -> None:
    old, new = _crashing(maker, security_level=2)
    assert start.run() == 1
    assert len(start.tk.asked) == 1
    assert versions.read_pointer(maker.helper) == versions.Pointer(new, old)
    _says_how_to_reinstall(start)
    assert "等下一版" in start.tk.shown[0]


@pytest.mark.parametrize(
    "why", ["less safe", "state", "python", "broken", "this broken", "none", "updated meanwhile"]
)
def test_nothing_is_asked_when_going_back_is_not_safe(
    start: Start, maker: VersionMaker, why: str
) -> None:
    fields = {"state": {"state_format": 2}, "python": {"python": "3.14.9"}}.get(why, {})
    old, new = _crashing(maker, **{"security_level": 1 if why == "less safe" else 2, **fields})
    if why == "broken":
        (_folder(maker, old) / "touka_local" / "app.py").unlink()
    elif why == "this broken":
        (_folder(maker, new) / "touka_local" / "app.py").unlink()
    elif why == "none":
        maker.point(new)
    elif why == "updated meanwhile":
        # 開著的時候按過「更新」、還沒重開就壞掉：壞的不是剛裝好的那一版
        newest = _add_app(maker, version="0.10.2", security_level=2)
        pointer = versions.pointer_text(versions.Pointer(newest, new))
        crash = (
            f"from pathlib import Path\n\ndef main():\n"
            f"    Path({str(maker.helper / versions.POINTER_FILE)!r}).write_text({pointer!r})\n"
            "    raise RuntimeError('inside')\n"
        )
        maker.point(_add_app(maker, crash.encode(), version="0.10.1", security_level=2), old)
    start.tk.answer = lambda: True
    assert start.run() == 1
    assert start.tk.asked == []
    _says_how_to_reinstall(start)


@pytest.mark.parametrize("meanwhile", ["switched", "reinstalled"])
def test_a_second_box_does_not_switch_again(
    start: Start, maker: VersionMaker, meanwhile: str
) -> None:
    """連開兩次會有兩個訊息框；或框開著時重裝過。按「是」都不能換成別的。"""
    old, new = _crashing(maker, security_level=2)
    newest = _add_app(maker, version="0.10.2", security_level=2)
    now = versions.Pointer(old, new) if meanwhile == "switched" else versions.Pointer(newest, new)

    def answer() -> bool:
        maker.point(now.current, now.previous)
        return True

    start.tk.answer = answer
    assert start.run() == 1
    assert versions.read_pointer(maker.helper) == now
    assert "沒有換" in start.tk.shown[0]


def test_a_failed_way_back_still_says_something(
    start: Start, maker: VersionMaker, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new = _crashing(maker, security_level=2)

    def answer() -> bool:
        def locked(*_args: object) -> None:
            raise PermissionError("locked")

        monkeypatch.setattr(sys.modules["fsops"], "durable_replace_text", locked)
        return True

    start.tk.answer = answer
    assert start.run() == 1
    assert versions.read_pointer(maker.helper) == versions.Pointer(new, old)
    _says_how_to_reinstall(start)


@pytest.mark.parametrize("flags", [{"isolated": 0}, {"no_site": 0}])
def test_the_launcher_needs_isolated_python(
    start: Start, maker: VersionMaker, monkeypatch: pytest.MonkeyPatch, flags: dict[str, int]
) -> None:
    maker.point(_add_app(maker))
    Start.flags(monkeypatch, **{"isolated": 1, "no_site": 1, **flags})
    assert "啟動檔" in str(start.run())
    assert start.path[0] == str(start.app)


def test_the_launcher_is_only_for_windows(start: Start, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert start.run() == 1


def test_the_reinstall_help_names_the_official_page() -> None:
    """代理人改得到電腦上 Touka 資料夾裡的 README，所以要說清楚去哪裡複製。"""
    text = versions.REINSTALL_HELP
    for needed in (
        "https://github.com/OtohaTouka/Touka",
        "main 或 dev",
        "不要用這台電腦上 Touka 資料夾裡的那份",
        "不要貼聊天裡給的",
    ):
        assert needed in text
    # versions.py 自己壞掉時啟動檔也要說得出來，所以各存一份
    assert f'"{text}"' in LAUNCHER.read_text(encoding="utf-8").replace('"\n    "', "")


# --- 版面：一鍵更新不會換啟動檔，所以這些要一起想（ADR-0358）---

# 改了任何一個就會紅。更新這裡之前先想兩件事：已經裝好的舊啟動檔還開得了新版嗎？這次是不是
# 在修啟動檔或 versions.py 的安全問題？有一個要處理，就把 versions.LAYOUT 加一
# （加了就只能用一行指令重裝）。
_LAYOUT = {
    "layout": 2,
    "launcher": "25fecd371db4c644017d37cd8bb73b88112bac3662996f1cb9e4924af3929cbb",
    "versions": "9a1a8d8ca8ee37d9e6f36fcde5d2718de2744e1606434395ccd016acab4d29db",
    # 啟動檔換回上一版時寫指標的那幾個函式；整個 fsops.py 常常改，不釘
    "pointer writer": "6ac2af3e5c043cfb8826ea74d5e18636bdbf8ba0c184a61900927301fb2e3a90",
    # 已經有小幫手在跑時再開一次，可能是另一版：靠這兩個名字叫出原本的視窗
    "mutex": "Local\\ToukaLocalHelper",
    "show event": "Local\\ToukaLocalHelperShow",
    # 捷徑也不會換：旗標改了名，已經裝好的開機啟動檔傳的還是舊的
    "shortcut": '@echo off\r\nstart "" "P" -I -S "A" --background\r\n',
}


def _lf_digest(file: Path) -> str:
    return versions.digest_of(file.read_bytes().replace(b"\r\n", b"\n"))


def _pointer_writer() -> str:
    names = ("temporary_path", "previous_path", "durable_write_text", "durable_replace_text")
    found = {n.name: n for n in _top_level("fsops.py") if isinstance(n, ast.FunctionDef)}
    return versions.digest_of("".join(ast.unparse(found[name]) for name in names).encode())


def test_what_an_installed_launcher_relies_on() -> None:
    plan = installer.InstallPlan("H", "A", "P", "L", "T")
    assert installer._BACKGROUND_FLAG == BACKGROUND_FLAG
    assert {
        "layout": versions.LAYOUT,
        "launcher": _lf_digest(LAUNCHER),
        "versions": _lf_digest(LOCAL / "touka_local" / "versions.py"),
        "pointer writer": _pointer_writer(),
        "mutex": winapi._MUTEX_NAME,
        "show event": winapi.SHOW_EVENT_NAME,
        "shortcut": installer.launcher_text(plan, background=True),
    } == _LAYOUT


def test_work_starts_after_the_window_and_stops_with_it() -> None:
    """視窗建不起來時啟動檔會跳訊息；訊息開著的那段時間，不能有人看不到的工作在跑。

    ``app.main`` 要真的 Tk 和單一實例鎖，所以看寫法，Linux 也跑得到。
    """
    main = next(n for n in _top_level("app.py") if getattr(n, "name", "") == "main")
    assert isinstance(main, ast.FunctionDef)
    text = [ast.unparse(node) for node in main.body]
    window = next(i for i, part in enumerate(text) if part.startswith("MainWindow("))
    # 任何執行緒都算，不只接工作的這一條
    work = [i for i, part in enumerate(text) if "Thread(" in part or "service.run" in part]
    assert len(work) == 1
    assert work[0] > window
    assert text[work[0] + 1 :] == [
        "try:\n    root.mainloop()\nfinally:\n    stop.set()",
        "return 0",
    ]


def _top_level(name: str) -> list[ast.stmt]:
    return ast.parse((LOCAL / "touka_local" / name).read_text(encoding="utf-8")).body


def test_every_version_has_the_entry_the_launcher_calls() -> None:
    mains = [n for n in _top_level("app.py") if isinstance(n, ast.FunctionDef) and n.name == "main"]
    assert [ast.unparse(node.args) for node in mains] == [""]


@pytest.mark.parametrize("name", ["versions.py", "fsops.py"])
def test_the_shared_modules_stand_alone(name: str) -> None:
    """啟動檔旁邊的 ``versions.py`` 載入不到 ``touka_local``；安裝程式只該載入這兩個檔。"""
    tree = ast.parse((LOCAL / "touka_local" / name).read_text(encoding="utf-8"))
    imported = {
        (node.module or "") if isinstance(node, ast.ImportFrom) else alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    }
    assert {name.split(".")[0] for name in imported} <= sys.stdlib_module_names


@pytest.mark.skipif(sys.platform != "win32", reason="啟動檔只支援 Windows")
def test_the_launcher_runs_under_the_real_command(maker: VersionMaker, tmp_path: Path) -> None:
    """和 ``ToukaLocal.cmd`` 一樣的命令列，起一個真的子程序。"""
    out = tmp_path / "out.txt"
    source = (
        "import sys\nfrom pathlib import Path\n\ndef main():\n"
        f"    Path({str(out)!r}).write_text('|'.join([__file__, sys.path[0], *sys.argv[1:]]))\n"
        "    return 0\n"
    )
    digest = _add_app(maker, source.encode())
    maker.point(digest)
    app = maker.helper / "app"
    app.mkdir()
    (app / "__main__.py").write_bytes(LAUNCHER.read_bytes())
    for name in LAUNCHER_HELPERS:
        (app / name).write_bytes((LOCAL / "touka_local" / name).read_bytes())
    command = [sys.executable, "-I", "-S", str(app), "--background"]
    done: Any = subprocess.run(command, capture_output=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    folder = _folder(maker, digest)
    assert out.read_text(encoding="utf-8").split("|") == [
        str(folder / "touka_local" / "app.py"),
        str(folder),
        "--background",
    ]
