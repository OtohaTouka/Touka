"""Windows 呼叫的純函式、設定檔與安裝規則（ADR-0312）；真 Windows 的部分用 skipif。"""

from __future__ import annotations

import sys
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING

import install as installer
import pytest
from touka_local import settings as settings_module
from touka_local.errors import Refused
from touka_local.presence import BACKGROUND_FLAG
from touka_local.settings import Settings, load_environment, load_settings, save_settings
from touka_local.winapi import (
    DELETE_FLAGS,
    build_from_buffer,
    drive_kind_name,
    interpret_delete,
    structure_size,
)

if TYPE_CHECKING:
    from collections.abc import Callable

is_windows = sys.platform == "win32"


def test_from_buffer_is_double_null_terminated() -> None:
    assert build_from_buffer("D:\\Open\\a.txt") == "D:\\Open\\a.txt\0\0"


@pytest.mark.parametrize(
    "path",
    [
        "",
        "relative\\a.txt",
        "\\\\?\\D:\\a.txt",
        "\\\\server\\share\\a",
        "D:\\a\0b",
        "D:a.txt",
        "\\rooted",
    ],
)
def test_from_buffer_refuses_unsafe_paths(path: str) -> None:
    with pytest.raises(ValueError, match="path"):
        build_from_buffer(path)


def test_delete_flags() -> None:
    allow_undo = 0x0040
    no_confirmation = 0x0010
    no_error_ui = 0x0400
    want_nuke_warning = 0x4000
    silent = 0x0004
    no_connected_elements = 0x2000  # 不然丟 a.html 會連 a_files 一起丟，清單上卻沒列
    assert (
        allow_undo
        | no_confirmation
        | no_error_ui
        | want_nuke_warning
        | silent
        | no_connected_elements
        == DELETE_FLAGS
    )
    assert DELETE_FLAGS <= 0xFFFF


@pytest.mark.parametrize(
    ("code", "aborted", "outcome"),
    [
        (0, 0, "ok"),
        (0, 1, "aborted"),
        (2, 0, "failed"),
        (2, 1, "failed"),
    ],
)
def test_interpret_delete(code: int, aborted: int, outcome: str) -> None:
    assert interpret_delete(code, aborted) == outcome


@pytest.mark.parametrize(
    ("code", "name"),
    [
        (0, "unknown"),
        (1, "unknown"),
        (2, "removable"),
        (3, "fixed"),
        (4, "remote"),
        (5, "cdrom"),
        (6, "ramdisk"),
        (99, "unknown"),
    ],
)
def test_drive_kind(code: int, name: str) -> None:
    assert drive_kind_name(code) == name


@pytest.mark.skipif(not is_windows, reason="只有 Windows 有這個結構的實際大小")
def test_structure_size_on_windows() -> None:
    assert structure_size() == 56


# --- 設定 ---


def test_settings_round_trip(tmp_path: Path) -> None:
    file = tmp_path / "settings.json"
    save_settings(file, Settings(port=8123, token="t" * 43, touka_folder="D:\\Touka"))
    assert load_settings(file) == Settings(port=8123, token="t" * 43, touka_folder="D:\\Touka")


def test_missing_settings_use_defaults(tmp_path: Path) -> None:
    assert load_settings(tmp_path / "none.json") == Settings(
        port=8000, token=None, touka_folder=None
    )


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[]",
        '{"port": "8000"}',
        '{"port": 0}',
        '{"port": 70000}',
        '{"port": true}',
        '{"token": 1}',
        '{"touka_folder": 1}',
        '{"unknown": 1}',
    ],
)
def test_broken_settings_fall_back_to_nothing(tmp_path: Path, content: str) -> None:
    file = tmp_path / "s.json"
    file.write_text(content, encoding="utf-8")
    assert load_settings(file) == Settings(port=8000, token=None, touka_folder=None)


_ENV = {
    "USERPROFILE": "C:\\Users\\Me",
    "WINDIR": "C:\\Windows",
    "ProgramFiles": "C:\\Program Files",
    "ProgramFiles(x86)": "C:\\Program Files (x86)",
    "ProgramData": "C:\\ProgramData",
    "LOCALAPPDATA": "C:\\Users\\Me\\AppData\\Local",
    "APPDATA": "C:\\Users\\Me\\AppData\\Roaming",
}


def test_environment_from_system_values() -> None:
    env = load_environment(_ENV, "D:\\Touka")
    assert env.user_profile == "C:\\Users\\Me"
    assert env.windows_dir == "C:\\Windows"
    assert env.program_files == ("C:\\Program Files", "C:\\Program Files (x86)")
    assert env.program_data == "C:\\ProgramData"
    assert env.app_data == "C:\\Users\\Me\\AppData\\Roaming"
    assert env.local_app_data == "C:\\Users\\Me\\AppData\\Local"
    assert env.helper_dir == "C:\\Users\\Me\\AppData\\Local\\ToukaLocal"
    assert env.touka_folder == "D:\\Touka"


@pytest.mark.parametrize(
    "missing", ["USERPROFILE", "WINDIR", "ProgramFiles", "ProgramData", "LOCALAPPDATA", "APPDATA"]
)
def test_environment_refuses_when_a_value_is_missing(missing: str) -> None:
    values = {k: v for k, v in _ENV.items() if k != missing}
    with pytest.raises(Refused) as caught:
        load_environment(values, "D:\\Touka")
    assert caught.value.code == "bad_environment"


@pytest.mark.parametrize("touka", [None, "", "relative"])
def test_environment_needs_the_touka_folder(touka: str | None) -> None:
    with pytest.raises(Refused) as caught:
        load_environment(_ENV, touka)
    assert caught.value.code == "bad_environment"


# --- 安裝 ---


SOURCE = "C:\\Users\\Me\\AppData\\Local\\Temp\\touka-clone\\ToukaLocal"
PYTHON = "C:\\Users\\Me\\AppData\\Roaming\\uv\\python\\cpython-3.12\\python.exe"
APPDATA = "C:\\Users\\Me\\AppData\\Local"
TOUKA = "D:\\Touka"


def test_install_plan_paths() -> None:
    plan = installer.plan_install(
        source=SOURCE, local_app_data=APPDATA, python=PYTHON, touka_folder=TOUKA
    )
    assert plan.app_dir == f"{APPDATA}\\ToukaLocal\\app"
    assert plan.pythonw == PYTHON.replace("python.exe", "pythonw.exe")
    assert plan.launcher == f"{APPDATA}\\ToukaLocal\\ToukaLocal.cmd"


def test_launcher_uses_absolute_paths_and_isolated_python() -> None:
    plan = installer.plan_install(
        source=SOURCE, local_app_data=APPDATA, python=PYTHON, touka_folder=TOUKA
    )
    text = installer.launcher_text(plan)
    assert f'"{plan.pythonw}" -I -S "{plan.app_dir}"' in text
    assert text.startswith("@echo off")


@pytest.mark.parametrize(
    ("source", "python"),
    [
        (f"{TOUKA}\\ToukaLocal", PYTHON),
        (f"{TOUKA.lower()}\\ToukaLocal", PYTHON),
        (SOURCE, f"{TOUKA}\\.venv\\Scripts\\python.exe"),
    ],
)
def test_install_refuses_anything_from_the_touka_folder(source: str, python: str) -> None:
    with pytest.raises(installer.InstallRefused):
        installer.plan_install(
            source=source, local_app_data=APPDATA, python=python, touka_folder=TOUKA
        )


@pytest.mark.parametrize("touka", ["relative", "", "\\\\server\\share"])
def test_install_needs_absolute_touka_folder(touka: str) -> None:
    with pytest.raises(installer.InstallRefused):
        installer.plan_install(
            source=SOURCE, local_app_data=APPDATA, python=PYTHON, touka_folder=touka
        )


@pytest.mark.parametrize("appdata", ['C:\\Us"er', "C:\\100%\\x", "C:\\a&b", "C:\\a^b"])
def test_install_refuses_paths_a_launcher_cannot_quote(appdata: str) -> None:
    with pytest.raises(installer.InstallRefused):
        installer.plan_install(
            source=SOURCE, local_app_data=appdata, python=PYTHON, touka_folder=TOUKA
        )


@pytest.mark.parametrize(("isolated", "no_site"), [(0, 1), (1, 0), (0, 0)])
def test_install_needs_isolated_python(isolated: int, no_site: int) -> None:
    with pytest.raises(installer.InstallRefused):
        installer.check_flags(isolated=isolated, no_site=no_site)


def test_install_accepts_isolated_python() -> None:
    installer.check_flags(isolated=1, no_site=1)


def test_update_settings_keeps_pairing(tmp_path: Path) -> None:
    file = tmp_path / "settings.json"
    save_settings(file, Settings(port=8123, token="t" * 43, touka_folder="D:\\Old"))
    installer.update_settings(file, "D:\\Touka")
    assert load_settings(file) == Settings(port=8123, token="t" * 43, touka_folder="D:\\Touka")


def test_update_settings_from_nothing(tmp_path: Path) -> None:
    file = tmp_path / "nested" / "settings.json"
    installer.update_settings(file, "D:\\Touka")
    assert load_settings(file) == Settings(port=8000, token=None, touka_folder="D:\\Touka")


def test_launcher_bytes_follow_the_requested_code_page() -> None:
    plan = installer.plan_install(
        source=SOURCE, local_app_data=APPDATA, python=PYTHON, touka_folder=TOUKA
    )
    assert installer.launcher_bytes(plan, "ascii").decode("ascii") == installer.launcher_text(plan)


def test_launcher_refuses_a_path_the_code_page_cannot_hold() -> None:
    plan = installer.plan_install(
        source=SOURCE,
        local_app_data="C:\\Users\\千夏\\AppData\\Local",
        python=PYTHON,
        touka_folder=TOUKA,
    )
    with pytest.raises(installer.InstallRefused):
        installer.launcher_bytes(plan, "ascii")


def test_touka_folder_must_exist(tmp_path: Path) -> None:
    with pytest.raises(installer.InstallRefused):
        installer.check_touka_folder(tmp_path / "none")
    installer.check_touka_folder(tmp_path)


def test_install_stops_when_the_touka_folder_does_not_exist(monkeypatch) -> None:
    monkeypatch.setattr(installer, "check_flags", lambda **_flags: None)
    environ = {"LOCALAPPDATA": "C:\\Users\\Me\\AppData\\Local"}
    with pytest.raises(installer.InstallRefused):
        installer._plan("Z:\\NoSuchTouka", environ)


def test_finish_message_mentions_a_missing_desktop() -> None:
    assert "桌面" not in installer.finish_message("L.cmd", on_desktop=True)
    message = installer.finish_message("L.cmd", on_desktop=False)
    assert "桌面" in message
    assert "L.cmd" in message


def test_update_settings_keeps_pairing_left_in_a_temporary_file(tmp_path: Path) -> None:
    file = tmp_path / "settings.json"
    save_settings(file, Settings(port=8123, token="t" * 43, touka_folder="D:\\Old"))
    file.rename(file.with_name("settings.json.new"))
    installer.update_settings(file, "D:\\Touka")
    assert load_settings(file) == Settings(port=8123, token="t" * 43, touka_folder="D:\\Touka")


def _held(monkeypatch: pytest.MonkeyPatch, times: int, error: Exception) -> list[float]:
    """設定檔前 ``times`` 次讀不到；回等了幾次。"""
    waits: list[float] = []
    real = Path.read_text

    def read(self: Path, *args: str, **kwargs: str) -> str:
        if self.name.startswith("settings.json") and len(waits) < times:
            raise error
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(installer.time, "sleep", waits.append)
    return waits


@pytest.mark.parametrize(
    ("times", "error"),
    [
        (3, PermissionError(13, "in use")),
        (3, ValueError("half written")),
        (1, FileNotFoundError(2, "between the two names")),
    ],
)
def test_a_settings_file_that_is_busy_for_a_moment_keeps_the_pairing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, times: int, error: Exception
) -> None:
    """防毒掃一下，或小幫手正好在換檔：等一下再讀，不拿空的去蓋。"""
    file = tmp_path / "settings.json"
    save_settings(file, Settings(port=8123, token="t" * 43, touka_folder="D:\\Old"))
    with monkeypatch.context() as patch:
        waits = _held(patch, times, error)
        installer.update_settings(file, "D:\\Touka")
    assert len(waits) == times
    assert load_settings(file) == Settings(port=8123, token="t" * 43, touka_folder="D:\\Touka")


def test_a_settings_file_that_stays_busy_is_not_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "settings.json"
    kept = Settings(port=8123, token="t" * 43, touka_folder="D:\\Old")
    save_settings(file, kept)
    with monkeypatch.context() as patch:
        _held(patch, 10_000, PermissionError(13, "in use"))
        with pytest.raises(installer.InstallRefused, match="配對沒有動"):
            installer.update_settings(file, "D:\\Touka")
        # 還沒開始裝就讀不到：先停下來，不叫人重打一次資料夾
        with pytest.raises(installer.InstallRefused):
            installer.current_touka_folder(file)
    assert load_settings(file) == kept


def test_a_broken_settings_file_is_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一直讀不懂的，小幫手自己也讀不懂：照舊換成新的。"""
    monkeypatch.setattr(installer.time, "sleep", lambda _seconds: None)
    file = tmp_path / "settings.json"
    file.write_text("{", encoding="utf-8")
    installer.update_settings(file, "D:\\Touka")
    assert load_settings(file) == Settings(port=8000, token=None, touka_folder="D:\\Touka")


def test_environment_knows_where_python_is(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module.sys, "executable", "E:\\Py\\pythonw.exe")
    environ = {
        "USERPROFILE": "C:\\Users\\Me",
        "WINDIR": "C:\\Windows",
        "ProgramFiles": "C:\\Program Files",
        "ProgramData": "C:\\ProgramData",
        "APPDATA": "C:\\A",
        "LOCALAPPDATA": "C:\\L",
    }
    monkeypatch.setattr(settings_module.sys, "base_prefix", "E:\\Base")
    assert load_environment(environ, "D:\\Touka").code_paths == (
        "E:\\Py",
        "E:\\Base",
        f"C:\\Users\\Me\\Desktop\\{installer._LAUNCHER_NAME}",
        f"C:\\A\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\\{installer._LAUNCHER_NAME}",
    )


# --- 照 Touka 的模式核准的三個小檔（ADR-0317） ---


def test_install_never_turns_the_switch_on() -> None:
    """鑰匙放在 Touka 的資料夾，照模式核准要使用者在小幫手視窗自己打開（ADR-0317）。"""
    source = Path(installer.__file__).read_text(encoding="utf-8")
    assert settings_module.MODE_FOLLOWING_FILE not in source
    assert not hasattr(installer, "ensure_mode_following")


# --- 一行指令安裝：互動詢問、開機自動啟動、整個換掉 app（ADR-0329） ---

STARTUP = "C:\\Users\\Me\\AppData\\Roaming\\Microsoft\\Windows\\Start Menu\\Programs\\Startup"
APP_DIR = f"{APPDATA}\\ToukaLocal\\app"


def _answers(*replies: str) -> tuple[list[str], Callable[[str], str]]:
    asked: list[str] = []
    queue = list(replies)

    def ask(prompt: str) -> str:
        asked.append(prompt)
        return queue.pop(0)

    return asked, ask


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  D:\\Touka  ", "D:\\Touka"),
        ('"D:\\My Touka"', "D:\\My Touka"),
        ('  "D:\\Touka"  ', "D:\\Touka"),
        ('"D:\\Touka', '"D:\\Touka'),
        ("", ""),
    ],
)
def test_folder_answer_is_cleaned_like_the_settings_page(raw: str, expected: str) -> None:
    assert installer.clean_folder_input(raw) == expected


def test_given_folder_is_used_without_asking() -> None:
    asked, ask = _answers()
    assert installer.resolve_touka_folder('"D:\\Touka"', "D:\\Old", ask) == "D:\\Touka"
    assert asked == []


def test_empty_answer_keeps_the_current_folder() -> None:
    asked, ask = _answers("")
    assert installer.resolve_touka_folder(None, "D:\\Old", ask) == "D:\\Old"
    assert "D:\\Old" in asked[0]


def test_typed_answer_replaces_the_current_folder() -> None:
    _asked, ask = _answers(' "E:\\Touka" ')
    assert installer.resolve_touka_folder(None, "D:\\Old", ask) == "E:\\Touka"


def test_empty_answer_without_a_current_folder_refuses() -> None:
    _asked, ask = _answers("   ")
    with pytest.raises(installer.InstallRefused):
        installer.resolve_touka_folder(None, None, ask)


def test_non_interactive_uses_the_current_folder() -> None:
    assert installer.resolve_touka_folder(None, "D:\\Old", None) == "D:\\Old"


def test_non_interactive_without_any_folder_refuses() -> None:
    with pytest.raises(installer.InstallRefused):
        installer.resolve_touka_folder(None, None, None)


def test_current_folder_comes_from_settings(tmp_path: Path) -> None:
    file = tmp_path / "settings.json"
    assert installer.current_touka_folder(file) is None
    save_settings(file, Settings(port=8000, token=None, touka_folder="D:\\Old"))
    assert installer.current_touka_folder(file) == "D:\\Old"


def test_startup_launcher_location() -> None:
    assert installer.startup_launcher("C:\\Users\\Me\\AppData\\Roaming") == (
        f"{STARTUP}\\{installer._LAUNCHER_NAME}"
    )


def test_installer_and_helper_agree_on_the_startup_launcher() -> None:
    environ = {
        "USERPROFILE": "C:\\Users\\Me",
        "WINDIR": "C:\\Windows",
        "ProgramFiles": "C:\\Program Files",
        "ProgramData": "C:\\ProgramData",
        "APPDATA": "C:\\Users\\Me\\AppData\\Roaming",
        "LOCALAPPDATA": APPDATA,
    }
    code_paths = load_environment(environ, "D:\\Touka").code_paths
    assert installer.startup_launcher(environ["APPDATA"]) in code_paths


def _our_launcher() -> bytes:
    plan = installer.plan_install(
        source=SOURCE, local_app_data=APPDATA, python=PYTHON, touka_folder=TOUKA
    )
    assert plan.app_dir == APP_DIR
    return installer.launcher_bytes(plan, "ascii")


def test_our_launcher_is_recognised() -> None:
    assert installer.is_our_launcher(_our_launcher(), APP_DIR, "ascii")


def test_an_older_python_in_our_launcher_still_counts() -> None:
    old = _our_launcher().replace(b"cpython-3.12", b"cpython-3.11")
    assert installer.is_our_launcher(old, APP_DIR, "ascii")


def _background_launcher() -> bytes:
    plan = installer.plan_install(
        source=SOURCE, local_app_data=APPDATA, python=PYTHON, touka_folder=TOUKA
    )
    return installer.launcher_bytes(plan, "ascii", background=True)


def test_only_the_startup_launcher_runs_in_the_background() -> None:
    plan = installer.plan_install(
        source=SOURCE, local_app_data=APPDATA, python=PYTHON, touka_folder=TOUKA
    )
    assert installer.launcher_text(plan).endswith(f'"{plan.app_dir}"\r\n')
    assert installer.launcher_text(plan, background=True).endswith(
        f'"{plan.app_dir}" --background\r\n'
    )


def test_installer_and_helper_agree_on_the_background_flag() -> None:
    # 安裝程式載入不到 touka_local，旗標各寫一份，這裡釘住
    assert installer._BACKGROUND_FLAG == BACKGROUND_FLAG


def test_both_launcher_forms_count_as_ours() -> None:
    # 0.3.0 以前的開機啟動檔沒有旗標，重裝時要認得、換成新的
    assert installer.is_our_launcher(_background_launcher(), APP_DIR, "ascii")
    assert installer.is_our_launcher(_our_launcher(), APP_DIR, "ascii")


@pytest.mark.parametrize(
    "suffix", [b" --other", b" --background --other", b" --background=1", b" --BACKGROUND"]
)
def test_other_launcher_arguments_are_not_ours(suffix: bytes) -> None:
    data = _our_launcher().replace(b'app"\r\n', b'app"' + suffix + b"\r\n")
    assert data != _our_launcher()
    assert not installer.is_our_launcher(data, APP_DIR, "ascii")


def test_an_old_startup_launcher_is_replaced_by_the_background_one(tmp_path: Path) -> None:
    target = tmp_path / installer._LAUNCHER_NAME
    target.write_bytes(_our_launcher())
    new = _background_launcher()
    installer.apply_autostart(target, want=True, data=new, app_dir=APP_DIR, encoding="ascii")
    assert target.read_bytes() == new


def test_turning_autostart_off_removes_the_background_launcher(tmp_path: Path) -> None:
    target = tmp_path / installer._LAUNCHER_NAME
    target.write_bytes(_background_launcher())
    installer.apply_autostart(target, want=False, data=b"", app_dir=APP_DIR, encoding="ascii")
    assert not target.exists()


_OUR_APP = b'"C:\\Users\\Me\\AppData\\Local\\ToukaLocal\\app"'


@pytest.mark.parametrize(
    "data",
    [
        b'@echo off\r\nstart "" "C:\\Py\\pythonw.exe" -I -S "C:\\Other\\app"\r\n',
        b'@echo off\r\nstart "" "C:\\Py\\pythonw.exe" -I -S ' + _OUR_APP + b"\r\ndel x\r\n",
        b'@echo off\r\nstart "" "C:\\Py\\python.exe" -I -S ' + _OUR_APP + b"\r\n",
        b'@echo off\r\nstart "" "C:\\Py\\pythonw.exe" -I -S ' + _OUR_APP + b"\n",
        b"echo hello\r\n",
        b"\xff\xfe\x00",
    ],
)
def test_other_files_are_not_ours(data: bytes) -> None:
    assert not installer.is_our_launcher(data, APP_DIR, "ascii")


def test_app_dir_is_matched_literally() -> None:
    # 「.」要照字面比，不能當成任意字元
    dotted = f"{APPDATA}\\ToukaLocal\\ap."
    assert not installer.is_our_launcher(_our_launcher(), dotted, "ascii")


@pytest.mark.parametrize(("flag", "currently_on"), [(True, False), (False, True)])
def test_flag_decides_autostart_without_asking(flag: bool, currently_on: bool) -> None:
    asked, ask = _answers()
    assert installer.decide_autostart(flag, currently_on=currently_on, ask=ask) is flag
    assert asked == []


@pytest.mark.parametrize("currently_on", [True, False])
def test_non_interactive_keeps_autostart_as_it_is(currently_on: bool) -> None:
    assert installer.decide_autostart(None, currently_on=currently_on, ask=None) is currently_on


@pytest.mark.parametrize("currently_on", [True, False])
def test_pressing_enter_keeps_autostart_as_it_is(currently_on: bool) -> None:
    asked, ask = _answers("")
    assert installer.decide_autostart(None, currently_on=currently_on, ask=ask) is currently_on
    assert ("(Y/n)" if currently_on else "(y/N)") in asked[0]


@pytest.mark.parametrize(
    ("reply", "expected"), [("y", True), ("Y", True), ("n", False), ("N", False)]
)
def test_answer_decides_autostart(reply: str, expected: bool) -> None:
    _asked, ask = _answers(reply)
    assert installer.decide_autostart(None, currently_on=not expected, ask=ask) is expected


def test_autostart_writes_our_launcher_and_creates_the_folder(tmp_path: Path) -> None:
    target = tmp_path / "Startup" / installer._LAUNCHER_NAME
    data = _our_launcher()
    installer.apply_autostart(target, want=True, data=data, app_dir=APP_DIR, encoding="ascii")
    assert target.read_bytes() == data


def test_autostart_never_overwrites_someone_elses_file(tmp_path: Path) -> None:
    target = tmp_path / installer._LAUNCHER_NAME
    target.write_bytes(b"echo mine\r\n")
    note = installer.apply_autostart(
        target, want=True, data=_our_launcher(), app_dir=APP_DIR, encoding="ascii"
    )
    assert target.read_bytes() == b"echo mine\r\n"
    assert note


def test_turning_autostart_off_removes_only_our_launcher(tmp_path: Path) -> None:
    ours = tmp_path / "ours" / installer._LAUNCHER_NAME
    ours.parent.mkdir()
    ours.write_bytes(_our_launcher())
    installer.apply_autostart(ours, want=False, data=b"", app_dir=APP_DIR, encoding="ascii")
    assert not ours.exists()
    theirs = tmp_path / "theirs" / installer._LAUNCHER_NAME
    theirs.parent.mkdir()
    theirs.write_bytes(b"echo mine\r\n")
    installer.apply_autostart(theirs, want=False, data=b"", app_dir=APP_DIR, encoding="ascii")
    assert theirs.read_bytes() == b"echo mine\r\n"


def test_autostart_is_on_only_when_our_launcher_is_there(tmp_path: Path) -> None:
    target = tmp_path / installer._LAUNCHER_NAME
    assert not installer.has_our_launcher(target, APP_DIR, "ascii")
    target.write_bytes(b"echo mine\r\n")
    assert not installer.has_our_launcher(target, APP_DIR, "ascii")
    target.write_bytes(_our_launcher())
    assert installer.has_our_launcher(target, APP_DIR, "ascii")


# --- run() 的接線：先問完、檢查完才複製；開機啟動的預設來自現有的啟動檔 ---


def _fake_plan(tmp_path: Path) -> installer.InstallPlan:
    helper = tmp_path / "helper"
    return installer.InstallPlan(
        helper_dir=str(helper),
        app_dir=str(helper / "app"),
        pythonw="C:\\Py\\pythonw.exe",
        launcher=str(helper / installer._LAUNCHER_NAME),
        touka_folder="D:\\Touka",
    )


def _wire_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, refuse: bool = False
) -> list[str]:
    events: list[str] = []
    plan = _fake_plan(tmp_path)
    monkeypatch.setattr(installer.sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("APPDATA", "C:\\Users\\Me\\AppData\\Roaming")
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "profile"))

    def ask(prompt: str) -> str:
        events.append(f"ask:{prompt[:5]}")
        return ""

    def fake_plan(folder: str, _environ: object) -> installer.InstallPlan:
        events.append(f"plan:{folder}")
        if refuse:
            msg = "找不到這個 Touka 資料夾"
            raise installer.InstallRefused(msg)
        return plan

    def has_ours(path: Path, app_dir: str, _encoding: str = "oem") -> bool:
        # 開機啟動檔是 Windows 路徑字串；CI 的 Linux 不把反斜線當分隔，所以用 PureWindowsPath 取檔名
        events.append(f"has:{PureWindowsPath(str(path)).name}:{app_dir == plan.app_dir}")
        return True

    def install(_helper: Path, app: Path, _package: object) -> None:
        events.append(f"install:{app.name}")

    def autostart(_path: Path, *, want: bool, data: bytes, app_dir: str) -> str:
        events.append(f"autostart:{want}")
        return ""

    monkeypatch.setattr(installer, "_console_ask", lambda: ask)
    monkeypatch.setattr(installer, "_plan", fake_plan)
    monkeypatch.setattr(installer, "has_our_launcher", has_ours)

    def read(_source: Path) -> installer.Package:
        events.append("read")
        return installer.Package("0" * 64, {}, {})

    def clean(_helper: Path) -> str:
        events.append("clean")
        return "舊的刪不掉\n"

    monkeypatch.setattr(installer, "read_package", read)
    monkeypatch.setattr(installer, "clean_up", clean)
    monkeypatch.setattr(installer, "install_version", install)
    monkeypatch.setattr(installer, "opens_new", lambda *_args: "install:app" in events)
    monkeypatch.setattr(installer, "apply_autostart", autostart)
    monkeypatch.setattr(
        installer,
        "launcher_bytes",
        lambda _plan, *, background=False: b"bg\r\n" if background else b"fg\r\n",
    )
    return events


def test_run_refuses_before_copying_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _wire_run(tmp_path, monkeypatch, refuse=True)
    assert installer.run(["--touka-folder", "Z:\\NoSuchTouka"]) == 1
    assert events == ["plan:Z:\\NoSuchTouka"]


def test_run_asks_everything_before_copying(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    events = _wire_run(tmp_path, monkeypatch)
    settings_file = tmp_path / "local" / "ToukaLocal" / "settings.json"
    save_settings(settings_file, Settings(port=8000, token=None, touka_folder="D:\\Touka"))
    assert installer.run([]) == 0
    steps = ["ask", "plan", "has", "ask", "read", "install", "autostart", "clean"]
    assert "舊的刪不掉" in capsys.readouterr().out
    assert [e.split(":")[0] for e in events] == steps
    assert events[2] == f"has:{installer._LAUNCHER_NAME}:True"
    # 開機啟動目前開著，按 Enter 維持原狀
    assert "autostart:True" in events


def test_run_finishes_when_the_desktop_launcher_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    events = _wire_run(tmp_path, monkeypatch)
    # 桌面上同名的是資料夾，寫不進去（真的電腦上常見的是受控資料夾存取擋下）
    (tmp_path / "profile" / "Desktop" / installer._LAUNCHER_NAME).mkdir(parents=True)
    assert installer.run(["--touka-folder", "D:\\Touka", "--no-autostart"]) == 0
    assert "桌面的啟動檔寫不進去" in capsys.readouterr().out
    assert "autostart:False" in events


def test_run_writes_the_background_flag_only_into_the_startup_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _wire_run(tmp_path, monkeypatch)
    written: dict[str, bytes] = {}

    def autostart(_path: Path, *, want: bool, data: bytes, app_dir: str) -> str:
        written["startup"] = data
        return ""

    monkeypatch.setattr(installer, "apply_autostart", autostart)
    desktop = tmp_path / "profile" / "Desktop"
    desktop.mkdir(parents=True)
    assert installer.run(["--touka-folder", "D:\\Touka", "--autostart"]) == 0
    plan = _fake_plan(tmp_path)
    # 小幫手資料夾與桌面的啟動檔：自己打開時顯示主視窗；開機啟動檔：在背景
    assert Path(plan.launcher).read_bytes() == b"fg\r\n"
    assert (desktop / installer._LAUNCHER_NAME).read_bytes() == b"fg\r\n"
    assert written["startup"] == b"bg\r\n"


def test_run_finishes_when_autostart_cannot_be_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _wire_run(tmp_path, monkeypatch)

    def blocked(_path: Path, *, want: bool, data: bytes, app_dir: str) -> str:
        msg = "access denied"
        raise OSError(msg)

    monkeypatch.setattr(installer, "apply_autostart", blocked)
    assert installer.run(["--touka-folder", "D:\\Touka", "--autostart"]) == 0
    assert "開機自動啟動沒有改成功" in capsys.readouterr().out


# --- 協議第 5 版：沿用的配對沒有鑰匙時提醒重新產生配對碼 ---


def _helper_with(tmp_path: Path, *, token: str | None, key_text: str | None, name: str) -> Path:
    save_settings(tmp_path / "settings.json", Settings(port=8000, token=token, touka_folder=None))
    if key_text is not None:
        (tmp_path / name).write_text(key_text, encoding="ascii")
    return tmp_path


def test_the_key_file_name_matches_the_helper() -> None:
    assert installer._KEY_FILE_NAME == settings_module.DECISION_KEY_FILE


@pytest.mark.parametrize(
    ("token", "key_text", "name", "warned"),
    [
        ("t" * 43, None, "decision_key", True),  # 舊配對碼只有權杖
        ("t" * 43, "zz", "decision_key", True),  # 鑰匙檔壞了
        ("t" * 43, "ab" * 32, "decision_key", False),
        ("t" * 43, "ab" * 32, "decision_key.new", False),  # 小幫手換檔到一半
        (None, None, "decision_key", False),  # 還沒配對：不用提醒
    ],
)
def test_a_kept_pairing_without_a_key_is_pointed_out(
    tmp_path: Path, token: str | None, key_text: str | None, name: str, warned: bool
) -> None:
    helper = _helper_with(tmp_path, token=token, key_text=key_text, name=name)
    note = installer.old_pairing_note(helper)
    assert ("重新產生配對碼" in note) is warned
    assert note == "" or note.endswith("\n")


@pytest.mark.parametrize("error", [OSError("read only"), KeyboardInterrupt()])
def test_a_failure_after_the_swap_does_not_say_not_installed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: BaseException,
) -> None:
    _wire_run(tmp_path, monkeypatch)

    def broken(_file: Path, _folder: str) -> None:
        raise error

    monkeypatch.setattr(installer, "update_settings", broken)
    assert installer.run(["--touka-folder", "D:\\Touka", "--no-autostart"]) == 1
    shown = capsys.readouterr().err
    assert "新版已經裝好" in shown
    assert "沒有安裝" not in shown


def test_an_older_version_is_not_answered_with_install_it_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """裝好的那一版已經打不開時也一樣：再貼一次同一行沒有用。"""
    _wire_run(tmp_path, monkeypatch)

    def older(*_args: object) -> None:
        raise installer.OlderVersion("請改用 0.19.0")

    monkeypatch.setattr(installer, "install_version", older)
    monkeypatch.setattr(installer, "opens_new", lambda *_args: None)
    assert installer.run(["--touka-folder", "D:\\Touka", "--no-autostart"]) == 1
    assert capsys.readouterr().err == "沒有安裝：請改用 0.19.0\n"


def test_a_failure_before_the_swap_says_not_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _wire_run(tmp_path, monkeypatch)

    def broken(_source: Path) -> None:
        raise installer.InstallRefused("檔案和清單不符")

    monkeypatch.setattr(installer, "read_package", broken)
    assert installer.run(["--touka-folder", "D:\\Touka", "--no-autostart"]) == 1
    assert capsys.readouterr().err.startswith("沒有安裝：")
