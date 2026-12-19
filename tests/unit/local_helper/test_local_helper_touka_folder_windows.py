"""Touka 資料夾的權限檢查（ADR-0353 PR 4a）：真的權限表與 Windows PowerShell，只動 tmp_path。

CI 只有 Linux，這些在本機跑，結果附在審查資料裡。規則本身在 test_local_helper_touka_folder.py。
"""

from __future__ import annotations

import base64
import subprocess
import sys
import time
from typing import TYPE_CHECKING

import pytest
from touka_local.fsops import RealFs
from touka_local.touka_folder import (
    FOLDER_OPEN,
    FOLDER_UNREADABLE,
    Access,
    FolderCheck,
    tighten_command,
)
from touka_local.winapi import (
    awake_seconds,
    current_user_sid,
    drive_type,
    expand_environment,
    file_access,
    keeps_permissions,
)

if sys.platform == "win32":
    import _winapi

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="只測真 Windows")

_UNKNOWN_SID = "S-1-5-21-1153891273-2588399961-1066847991-3273332747"


def _windows_powershell(command: str) -> subprocess.CompletedProcess[str]:
    """照人貼指令的方式跑：Windows PowerShell 5.1。"""
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=60,
        check=False,
    )


def _open_to(folder: Path, *sids: str) -> None:
    """把資料夾開放給這些識別碼（認不得的 icacls 加不了，所以用 SDDL）。"""
    extra = "".join(f"(A;OICI;0x1301bf;;;{sid})" for sid in sids)
    sddl = f"D:(A;OICI;FA;;;{current_user_sid()})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA){extra}"
    done = _windows_powershell(
        "$s=New-Object Security.AccessControl.DirectorySecurity; "
        f"$s.SetSecurityDescriptorSddlForm('{sddl}','Access'); "
        f"[IO.Directory]::SetAccessControl('{folder}',$s)"
    )
    assert done.returncode == 0, done.stderr


def _folder_check(folder: Path) -> FolderCheck:
    return FolderCheck(
        touka_folder=str(folder),
        fs=RealFs(),
        drive_type=drive_type,
        keeps_permissions=keeps_permissions,
        access=lambda path: Access(*file_access(path)),
        user=current_user_sid(),
        user_profile=expand_environment("%USERPROFILE%"),
        system_folders=(expand_environment("%WINDIR%"),),
    )


def _allowed(path: Path) -> set[tuple[int, str]]:
    return {(kind, sid) for kind, _flags, sid in file_access(str(path))[1] or ()}


def _tighten(folder: Path) -> str:
    profile = expand_environment("%USERPROFILE%")
    return tighten_command(str(folder), current_user_sid(), profile, ()) or "exit 1"


@pytest.fixture
def touka_like(tmp_path: Path) -> Path:
    folder = tmp_path / "我的 Touka (dev)"
    (folder / "data" / "local_bridge").mkdir(parents=True)
    (folder / "data" / "local_bridge" / "pairing.json").write_text("x")
    (folder / ".env").write_text("x")
    (folder / "deep" / "er").mkdir(parents=True)
    (folder / "deep" / "er" / "code.py").write_text("x")
    return folder


def test_the_pasted_command_closes_a_real_folder(touka_like: Path) -> None:
    _open_to(touka_like, "S-1-1-0", _UNKNOWN_SID, "S-1-15-2-1")
    check = _folder_check(touka_like)
    wide = check.look(())
    assert wide.code == FOLDER_OPEN
    assert {"S-1-1-0", _UNKNOWN_SID, "S-1-15-2-1"} <= set(wide.others)
    command = wide.command
    assert command is not None
    owner_before, _ = file_access(str(touka_like))
    for _again in range(2):
        # 收緊過再貼一次也一樣
        done = _windows_powershell(command)
        assert (done.returncode, done.stderr.strip()) == (0, "")
        assert check.look(()).code is None
    assert file_access(str(touka_like))[0] == owner_before
    mine = {(0, current_user_sid()), (0, "S-1-5-18"), (0, "S-1-5-32-544")}
    assert _allowed(touka_like) == mine
    # 裡面原本沿用的也跟著收緊，之後新建的沿用
    (touka_like / "deep" / "new.txt").write_text("x")
    for inside in ("deep/er/code.py", "data/local_bridge/pairing.json", "deep/new.txt"):
        assert _allowed(touka_like / inside) == mine


def test_powershell_reads_the_command_as_three_statements(touka_like: Path) -> None:
    command = _tighten(touka_like)
    encoded = base64.b64encode(command.encode("utf-16-le")).decode()
    counted = _windows_powershell(
        f"$t=[Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('{encoded}'));"
        "$e=$null;$k=$null;"
        "$a=[Management.Automation.Language.Parser]::ParseInput($t,[ref]$k,[ref]$e);"
        "$a.EndBlock.Statements.Count; $e.Count"
    )
    assert counted.stdout.split() == ["3", "0"]


def test_a_folder_that_lists_nobody_or_everybody(touka_like: Path) -> None:
    _windows_powershell(
        "$s=New-Object Security.AccessControl.DirectorySecurity; "
        "$s.SetSecurityDescriptorSddlForm('D:NO_ACCESS_CONTROL','Access'); "
        f"[IO.Directory]::SetAccessControl('{touka_like}',$s)"
    )
    try:
        _owner, entries = file_access(str(touka_like))
        wide = _folder_check(touka_like).look(())
    finally:
        # 裡面的項目這時連自己都碰不到；先救回來再判斷，不然失敗時 pytest 清不掉
        rescue = _tighten(touka_like)
        assert _windows_powershell(rescue).returncode == 0
    assert entries is None or any(sid == "S-1-1-0" for _kind, _flags, sid in entries)
    assert (wide.code, wide.path) == (FOLDER_OPEN, str(touka_like))
    # 一樣的指令也救得回這種資料夾
    assert wide.command == rescue
    assert _folder_check(touka_like).look(()).code is None


def test_a_folder_moved_in_from_the_same_drive_is_closed_by_pasting_again(
    touka_like: Path, tmp_path: Path
) -> None:
    """同一顆磁碟搬進來的帶著原本沿用來的權限；自己另外開放的才要手動移除。"""
    assert _windows_powershell(_tighten(touka_like)).returncode == 0
    wide = tmp_path / "downloads"
    wide.mkdir()
    _open_to(wide, "S-1-1-0")
    (wide / "moved").mkdir()
    (wide / "moved").rename(touka_like / "moved")
    check = _folder_check(touka_like)
    verdict = check.look(())
    assert (verdict.code, verdict.names) == (FOLDER_OPEN, ("moved",))
    assert verdict.command == _tighten(touka_like)
    assert _windows_powershell(verdict.command or "exit 1").returncode == 0
    assert check.look(()).code is None
    _open_to(touka_like / "moved", "S-1-1-0")
    again = check.look(())
    assert (again.code, again.names, again.command) == (FOLDER_OPEN, ("moved",), None)


def test_a_junction_to_the_data_cannot_be_checked(touka_like: Path, tmp_path: Path) -> None:
    _windows_powershell(_tighten(touka_like))
    moved = tmp_path / "moved"
    (touka_like / "data").rename(moved)
    link = touka_like / "data"
    _winapi.CreateJunction(str(moved), str(link))
    try:
        verdict = _folder_check(touka_like).look(())
    finally:
        # 只刪連結：留著的話 pytest 下一次清不掉這個暫存資料夾
        link.unlink()
    assert (verdict.code, verdict.path) == (FOLDER_UNREADABLE, str(link))


def test_reading_permissions_of_something_missing(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        file_access(str(tmp_path / "nope"))
    assert keeps_permissions(str(tmp_path.anchor))
    with pytest.raises(OSError, match="nope"):
        keeps_permissions("nope")


def test_the_time_awake_moves_and_leaves_out_sleep() -> None:
    """正在跑的程式用它算期限（PR 4d）。``monotonic`` 在 Windows 上含睡眠，不會比它少。"""
    before = awake_seconds()
    assert before is not None
    time.sleep(0.1)
    after = awake_seconds()
    assert after is not None
    assert 0.05 < after - before < 60
    assert after <= time.monotonic() + 1
