"""開程式用的系統呼叫，在真的 Windows 上只試不留痕跡的（ADR-0353 PR 4c-2）。

讀權限、看自己的權杖、建一個空的 Job、管線。建桌面、改 WinSta0、建籠子程序是 Owner 同意的實測才做。
"""

from __future__ import annotations

import ast
import ctypes
import inspect
import sys
import textwrap
from types import SimpleNamespace

import pytest

if sys.platform != "win32":
    pytest.skip("Windows only", allow_module_level=True)

from touka_local import acl, cage_launch_api, winapi
from touka_local.cage_launch import DEFAULT_DESK, INPUT_DESK, JobLimits
from touka_local.cage_launch_api import WindowsLaunchApi

ME = winapi.current_user_sid()


@pytest.fixture(scope="module")
def api() -> WindowsLaunchApi:
    return WindowsLaunchApi()


def test_my_own_token_is_read(api: WindowsLaunchApi) -> None:
    facts = api.myself()
    assert (facts.package, facts.capabilities) == ("", frozenset())
    assert facts.integrity.startswith("S-1-16-")
    assert 23 in facts.privileges
    assert len(facts.login) == 16
    assert all(sid.startswith("S-1-5-5-") for sid in api.my_logon())
    assert facts.deny_only.isdisjoint(api.my_logon())
    assert api.myself() == facts


def test_the_window_station_is_read_and_would_be_put_back_the_same(api: WindowsLaunchApi) -> None:
    security = api.station_security()
    table = acl.table_in(security)
    assert table is not None
    rows = acl.entries(table)
    mine = acl.allow(ME, 0x20327)
    made = acl.table_in(acl.with_table(security, acl.table([*rows, mine])))
    assert made is not None
    assert acl.entries(made) == [*rows, mine]
    owner, group, _label, _table = acl.parts_of(security)
    assert acl.parts_of(acl.with_table(security, table))[:2] == (owner, group)


def test_the_window_resources_of_this_session_are_counted(
    api: WindowsLaunchApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """至少有我的桌面上那幾百個；離用完還遠，正常用電腦不會碰到上限。"""
    assert 100 < api.screen_objects() < 65_536
    # 問不到時 Windows 回 0，不是出錯：不能當成「沒有用完」
    monkeypatch.setattr(cage_launch_api, "_WHOLE_SESSION", 0x7FFF)
    with pytest.raises(OSError, match="window resources"):
        api.screen_objects()


def test_what_i_can_reach_myself(api: WindowsLaunchApi) -> None:
    """我自己打得開自己的桌面：問法對的話，結果一定不是零；換成空的權限表就是零。"""
    token = api.asking_token(api.kernel32.GetCurrentProcess())
    try:
        default = api.desk_security(DEFAULT_DESK)
        assert default is not None
        assert api.rights(token, default, acl.DESK_RIGHTS) & 0x1FF == 0x1FF
        station = api.station_security()
        assert api.rights(token, station, acl.STATION_MAPPING) & 0x20327 == 0x20327
        table = acl.table_in(station)
        assert table is not None
        others = acl.with_table(station, acl.desktop_default(table))
        assert api.rights(token, others, acl.DESK_RIGHTS) != 0
        nobody = acl.with_table(default, acl.table([]))
        assert api.rights(token, nobody, acl.DESK_RIGHTS) & 0x1FF == 0
        stranger = acl.table([acl.allow("S-1-5-21-1-2-3-1001", 0xF01FF)])
        fresh = acl.descriptor("S-1-5-21-1-2-3-1001", stranger)
        assert api.rights(token, fresh, acl.DESK_RIGHTS) == 0
    finally:
        api.close(token)


def test_the_screen_may_be_out_of_reach(api: WindowsLaunchApi) -> None:
    """鎖定畫面時是 None；其他時候讀得到。兩種都不丟例外。"""
    screen = api.desk_security(INPUT_DESK)
    assert screen is None or acl.table_in(screen) is not None


def test_this_computer(api: WindowsLaunchApi) -> None:
    assert api.memory() > 1024**3
    assert api.windows_folder().casefold().endswith("\\windows")
    assert all(name.startswith("\\Device\\") for name in api.drives().values())
    assert all(sid.startswith("S-1-15-2-") for sid in api.loopback_exempt())


@pytest.mark.parametrize("readable", [True, False])
def test_the_list_windows_hands_out_is_always_given_back(
    api: WindowsLaunchApi, monkeypatch: pytest.MonkeyPatch, readable: bool
) -> None:
    """每 30 秒問一次：有一筆讀不懂也要全部還，不然會一直漏。"""
    rows = (cage_launch_api._SidAndAttributes * 3)()
    rows[0].Sid, rows[2].Sid = 0x1000, 0x2000
    freed = []

    def listing(count: object, listed: object) -> int:
        ctypes.cast(count, ctypes.POINTER(ctypes.c_uint32))[0] = len(rows)  # type: ignore[arg-type]
        ctypes.cast(listed, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(rows)  # type: ignore[arg-type]
        return 0

    def read(place: int) -> str:
        if not readable and place == 0x2000:
            raise OSError(5, "denied")
        return hex(place)

    heap = SimpleNamespace(
        GetProcessHeap=lambda: 1,
        HeapFree=lambda _heap, _flags, place: freed.append(getattr(place, "value", place)),
    )
    library = SimpleNamespace(NetworkIsolationGetAppContainerConfig=listing)
    monkeypatch.setattr(ctypes, "WinDLL", lambda _name: library)
    monkeypatch.setattr(cage_launch_api, "_sid_at", read)
    monkeypatch.setattr(api, "kernel32", heap)
    if readable:
        assert api.loopback_exempt() == {"0x1000", "0x2000"}
    else:
        with pytest.raises(OSError, match="denied"):
            api.loopback_exempt()
    assert freed == [0x1000, 0x2000, ctypes.addressof(rows)]


def test_an_empty_job_keeps_its_limits(api: WindowsLaunchApi) -> None:
    limits = JobLimits(0x2000 | 0x8 | 0x400 | 0x200 | 0x20, 32, 0x4000, 2 * 1024**3, 0xFF)
    job = api.make_job(limits)
    try:
        assert api.job_count(job) == 0
        assert api.job_members(job) == frozenset()
        assert not api.in_job(api.kernel32.GetCurrentProcess(), job)
        api.end_job(job)
    finally:
        api.close(job)


def test_a_pipe_takes_the_whole_input_before_anyone_reads(api: WindowsLaunchApi) -> None:
    read, write = api._pipe(64 * 1024)
    data = b"x" * (16 * 1024 + 100)
    try:
        assert api.read(read, 4096) == b""
        api._write(write, data)
        assert api.read(read, 4096) == data[:4096]
        api.close(write)
        write = 0
        assert api.read(read, 64 * 1024) == data[4096:]
        # 另一端關了、也讀完了
        assert api.read(read, 4096) is None
    finally:
        for handle in (read, write):
            if handle:
                api.close(handle)


def test_errors_stay_quiet_only_while_a_caged_program_is_made(api: WindowsLaunchApi) -> None:
    """建立那一刻的錯誤處理設定會傳給籠子裡的程式：那時不叫錯誤報告，建好就還原。"""
    kernel32 = api.kernel32
    before = kernel32.GetErrorMode()
    with api.errors_stay_quiet():
        assert kernel32.GetErrorMode() & 0x3 == 0x3
    assert kernel32.GetErrorMode() == before
    # 建不成的時候也還原
    with pytest.raises(OSError, match="denied"), api.errors_stay_quiet():
        raise OSError(5, "denied")
    assert kernel32.GetErrorMode() == before


def test_the_caged_program_is_made_while_errors_stay_quiet() -> None:
    """建籠子程式的那一行一定在 ``errors_stay_quiet`` 裡面。"""
    tree = ast.parse(textwrap.dedent(inspect.getsource(WindowsLaunchApi._create)))
    made = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "CreateProcessAsUserW"
    ]
    quiet = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.With)
        and any(
            isinstance(item.context_expr, ast.Call)
            and isinstance(item.context_expr.func, ast.Attribute)
            and item.context_expr.func.attr == "errors_stay_quiet"
            for item in node.items
        )
    ]
    assert len(made) == 1
    assert any(made[0] in list(ast.walk(node)) for node in quiet)
