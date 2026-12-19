"""在籠子裡開程式用的系統呼叫（ADR-0353 PR 4c-2）。

只有這個檔能建桌面、改 WinSta0、建程序與 Job。順序、核對與判斷都在 ``cage_launch.py``；能叫哪些
函式是另一份白名單（``tests/lint/test_touka_local_win32_allowlist.py``）。把手都是整數，誰拿到誰關。
"""

from __future__ import annotations

import ctypes
from contextlib import contextmanager
from ctypes import wintypes
from typing import TYPE_CHECKING, Any, Final

from touka_local.acl import sid_bytes, sid_text
from touka_local.cage_api import check, declare
from touka_local.cage_launch import (
    DEFAULT_DESK,
    INPUT_DESK,
    JobLimits,
    Started,
    TokenFacts,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from touka_local.cage_launch import Program

_TOKEN_ASSIGN: Final = 0x0001
_TOKEN_DUPLICATE: Final = 0x0002
_TOKEN_QUERY: Final = 0x0008
_TOKEN_ADJUST_DEFAULT: Final = 0x0080
_TOKEN_GROUPS: Final = 2
_TOKEN_PRIVILEGES: Final = 3
_TOKEN_STATISTICS: Final = 10
_TOKEN_SESSION: Final = 12
_TOKEN_ELEVATION: Final = 20
_TOKEN_INTEGRITY: Final = 25
_TOKEN_LOGON_SID: Final = 28
_TOKEN_CAPABILITIES: Final = 30
_TOKEN_CONTAINER: Final = 31
_DISABLE_MAX_PRIVILEGE: Final = 0x1
_GROUP_ENABLED: Final = 0x4
_GROUP_DENY_ONLY: Final = 0x10
_IDENTIFICATION: Final = 1
_IMPERSONATION_TOKEN: Final = 2

_READ_CONTROL: Final = 0x00020000
_WRITE_DAC: Final = 0x00040000
_GENERIC_ALL: Final = 0x10000000
_MAXIMUM_ALLOWED: Final = 0x02000000
# 擁有者、群組、權限表、完整性標籤：標籤不一起讀，算出來的會比實際的寬
_WHOLE_DESCRIPTOR: Final = 0x1 | 0x2 | 0x4 | 0x10
_DACL: Final = 0x4
_ERROR_ACCESS_DENIED: Final = 5
# 只裝得下命令列程式的視窗；預設的互動桌面是 20 MB，每一個都會占掉這次登入共用的空間
_DESK_HEAP_KB: Final = 3072
# 不是某一個程序，是這次登入的全部
_WHOLE_SESSION: Final = -2

_JOB_ACCOUNTING: Final = 1
_JOB_PROCESSES: Final = 3
_JOB_UI: Final = 4
_JOB_LIMITS: Final = 9
_MAX_JOB_PROCESSES: Final = 4096

_STARTF_USESTDHANDLES: Final = 0x100
_HANDLE_INHERIT: Final = 1
_SUSPENDED: Final = 0x00000004
_UNICODE_ENVIRONMENT: Final = 0x00000400
_EXTENDED_STARTUP: Final = 0x00080000
_NO_WINDOW: Final = 0x08000000
_ATTRIBUTE_HANDLES: Final = 0x00020002
_ATTRIBUTE_CAPABILITIES: Final = 0x00020009
_ATTRIBUTE_JOBS: Final = 0x0002000D
_ATTRIBUTE_PACKAGES_POLICY: Final = 0x0002000F
# 「所有應用程式套件」不算在內：權限表給它的，這個籠子拿不到（LPAC）
_OPT_OUT: Final = 1
# 不跳「程式沒有回應」與找不到磁碟的視窗：建立那一刻的設定會傳給籠子裡的程式，
# 預期它當掉時不叫 Windows 的錯誤報告（傳得到量過了，真的當掉時還沒試；.NET 自己送的那一種也是）
_QUIET_ERRORS: Final = 0x0001 | 0x0002
_STILL_ACTIVE: Final = 259
_MAX_PATH_CHARS: Final = 1024


class _SidAndAttributes(ctypes.Structure):
    _fields_ = (("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD))


class _SecurityCapabilities(ctypes.Structure):
    _fields_ = (
        ("AppContainerSid", ctypes.c_void_p),
        ("Capabilities", ctypes.c_void_p),
        ("CapabilityCount", wintypes.DWORD),
        ("Reserved", wintypes.DWORD),
    )


class _SecurityAttributes(ctypes.Structure):
    _fields_ = (
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", ctypes.c_void_p),
        ("bInheritHandle", wintypes.BOOL),
    )


class _StartupInfo(ctypes.Structure):
    _fields_ = (
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwPlaces", wintypes.DWORD * 7),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
        ("lpAttributeList", ctypes.c_void_p),
    )


class _ProcessInformation(ctypes.Structure):
    _fields_ = (
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    )


class _JobLimits(ctypes.Structure):
    _fields_ = (
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
        ("IoInfo", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    )


class _JobCounts(ctypes.Structure):
    _fields_ = (
        ("Times", ctypes.c_int64 * 4),
        ("TotalPageFaultCount", wintypes.DWORD),
        ("TotalProcesses", wintypes.DWORD),
        ("ActiveProcesses", wintypes.DWORD),
        ("TotalTerminatedProcesses", wintypes.DWORD),
    )


class _JobProcesses(ctypes.Structure):
    _fields_ = (
        ("NumberOfAssignedProcesses", wintypes.DWORD),
        ("NumberOfProcessIdsInList", wintypes.DWORD),
        ("ProcessIdList", ctypes.c_size_t * _MAX_JOB_PROCESSES),
    )


class _MemoryStatus(ctypes.Structure):
    _fields_ = (
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullOthers", ctypes.c_uint64 * 6),
    )


def _libraries() -> tuple[Any, Any, Any]:
    """載入程式庫、宣告每個函式的型別。"""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    flag, handle, number, text = wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD, wintypes.LPCWSTR
    block, size = ctypes.c_void_p, ctypes.c_size_t
    for function, result, *arguments in (
        (kernel32.CloseHandle, flag, handle),
        (kernel32.GetErrorMode, wintypes.UINT),
        (kernel32.SetErrorMode, wintypes.UINT, wintypes.UINT),
        (kernel32.GetCurrentProcess, handle),
        (kernel32.GlobalMemoryStatusEx, flag, block),
        (kernel32.GetSystemWindowsDirectoryW, number, wintypes.LPWSTR, number),
        (kernel32.QueryDosDeviceW, number, text, wintypes.LPWSTR, number),
        (kernel32.CreateJobObjectW, handle, block, text),
        (kernel32.SetInformationJobObject, flag, handle, ctypes.c_int, block, number),
        (kernel32.QueryInformationJobObject, flag, handle, ctypes.c_int, block, number, block),
        (kernel32.TerminateJobObject, flag, handle, number),
        (kernel32.IsProcessInJob, flag, handle, handle, block),
        (kernel32.CreatePipe, flag, block, block, block, number),
        (kernel32.SetHandleInformation, flag, handle, number, number),
        (kernel32.WriteFile, flag, handle, ctypes.c_char_p, number, block, block),
        (kernel32.ReadFile, flag, handle, block, number, block, block),
        (kernel32.PeekNamedPipe, flag, handle, block, number, block, block, block),
        (kernel32.InitializeProcThreadAttributeList, flag, block, number, number, block),
        (
            kernel32.UpdateProcThreadAttribute,
            flag,
            *(block, number, size, block, size, block, block),
        ),
        (kernel32.DeleteProcThreadAttributeList, None, block),
        (kernel32.ResumeThread, number, handle),
        (kernel32.GetExitCodeProcess, flag, handle, block),
        (kernel32.GetProcessHeap, handle),
        (kernel32.HeapFree, flag, handle, number, block),
        (advapi32.OpenProcessToken, flag, handle, number, block),
        (advapi32.GetTokenInformation, flag, handle, ctypes.c_int, block, number, block),
        (
            advapi32.CreateRestrictedToken,
            flag,
            *(handle, number, number, block, number, block, number, block, block),
        ),
        (
            advapi32.DuplicateTokenEx,
            flag,
            *(handle, number, block, ctypes.c_int, ctypes.c_int, block),
        ),
        (advapi32.AccessCheck, flag, block, handle, number, block, block, block, block, block),
        (
            advapi32.CreateProcessAsUserW,
            flag,
            *(handle, text, wintypes.LPWSTR, block, block, flag, number, block, text, block, block),
        ),
        (
            user32.CreateDesktopExW,
            handle,
            *(text, text, block, number, number, block, wintypes.ULONG, block),
        ),
        (user32.OpenDesktopW, handle, text, number, flag, number),
        (user32.OpenInputDesktop, handle, number, flag, number),
        (user32.CloseDesktop, flag, handle),
        (user32.OpenWindowStationW, handle, text, flag, number),
        (user32.CloseWindowStation, flag, handle),
        (user32.GetUserObjectSecurity, flag, handle, block, block, number, block),
        (user32.SetUserObjectSecurity, flag, handle, block, block),
        (user32.GetGuiResources, number, handle, number),
    ):
        declare(function, result, *arguments)
    return kernel32, advapi32, user32


class WindowsLaunchApi:
    """``cage_launch.LaunchApi`` 的實作。"""

    def __init__(self) -> None:
        """載入程式庫。"""
        kernel32, advapi32, user32 = _libraries()
        self.kernel32: Any = kernel32
        self.advapi32: Any = advapi32
        self.user32: Any = user32

    def close(self, handle: int) -> None:
        """關把手。Job 的最後一個把手關掉，裡面的程式就全部結束。"""
        kernel32 = self.kernel32
        kernel32.CloseHandle(handle)

    # --- 自己與這台電腦 ---

    def myself(self) -> TokenFacts:
        """小幫手自己的權杖。"""
        kernel32 = self.kernel32
        return self.facts(kernel32.GetCurrentProcess())

    def my_logon(self) -> frozenset[str]:
        """這次登入的識別碼。"""
        token = self._token_of(None, _TOKEN_QUERY)
        try:
            return frozenset(sid for sid, _f in self._token_groups(token, _TOKEN_LOGON_SID))
        finally:
            self.close(token)

    def loopback_exempt(self) -> frozenset[str]:
        """哪些籠子可以連回這台電腦自己（Fiddler 之類的工具會加）。"""
        firewall = ctypes.WinDLL("firewallapi")
        count, listed = wintypes.DWORD(), ctypes.c_void_p()
        ask = firewall.NetworkIsolationGetAppContainerConfig
        declare(ask, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p)
        code = ask(ctypes.byref(count), ctypes.byref(listed))
        if code != 0:
            raise OSError(code, "loopback")
        kernel32 = self.kernel32
        heap = kernel32.GetProcessHeap()
        if not listed.value:
            return frozenset()
        rows = ctypes.cast(listed, ctypes.POINTER(_SidAndAttributes * count.value)).contents
        try:
            return frozenset(_sid_at(row.Sid) for row in rows if row.Sid)
        finally:
            for place in (*(row.Sid for row in rows if row.Sid), listed):
                kernel32.HeapFree(heap, 0, place)

    def memory(self) -> int:
        """實體記憶體有多少。"""
        kernel32, found = self.kernel32, _MemoryStatus()
        found.dwLength = ctypes.sizeof(found)
        check(kernel32.GlobalMemoryStatusEx(ctypes.byref(found)), "memory")
        return int(found.ullTotalPhys)

    def windows_folder(self) -> str:
        """Windows 資料夾。問系統，不看環境變數。"""
        kernel32, buffer = self.kernel32, ctypes.create_unicode_buffer(_MAX_PATH_CHARS)
        length = kernel32.GetSystemWindowsDirectoryW(buffer, _MAX_PATH_CHARS)
        check(0 < length < _MAX_PATH_CHARS, "windows folder")
        return buffer.value

    def drives(self) -> dict[str, str]:
        """磁碟代號 → 裝置名稱。籠子裡查不了，要先算好傳進去。"""
        kernel32, buffer = self.kernel32, ctypes.create_unicode_buffer(_MAX_PATH_CHARS)
        found = {}
        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            if kernel32.QueryDosDeviceW(f"{letter}:", buffer, _MAX_PATH_CHARS):
                found[f"{letter}:"] = buffer.value
        return found

    # --- 桌面與 WinSta0 ---

    def make_desk(self, name: str, descriptor: bytes) -> int:
        """建一個看不見的桌面，權限一開始就是 ``descriptor``。"""
        user32, held = self.user32, ctypes.create_string_buffer(descriptor, len(descriptor))
        wanted = _SecurityAttributes(
            ctypes.sizeof(_SecurityAttributes), ctypes.addressof(held), False
        )
        desk = user32.CreateDesktopExW(
            name, None, None, 0, _GENERIC_ALL, ctypes.byref(wanted), _DESK_HEAP_KB, None
        )
        check(desk, "desktop")
        return int(desk)

    def close_desk(self, desk: int) -> None:
        """關桌面；沒有人在用就消失。"""
        user32 = self.user32
        check(user32.CloseDesktop(desk), "desktop")

    def screen_objects(self) -> int:
        """這次登入的全部程式一共用了多少視窗資源（GDI、USER 取多的）。不用打開任何程序。"""
        user32 = self.user32
        ask = user32.GetGuiResources
        found = [int(ask(_WHOLE_SESSION, kind)) for kind in (0, 1)]
        # 全部的程式加起來不會是 0：那是問不到
        check(min(found), "window resources")
        return max(found)

    def desk_security(self, desk: int | str) -> bytes | None:
        """桌面的權限：自己建的（把手）、``Default``，或現在收鍵盤滑鼠的那一個。

        現在的是鎖定畫面或 UAC 時小幫手也打不開，回 None。
        """
        user32 = self.user32
        if isinstance(desk, int):
            return self._security_of(desk)
        if desk == INPUT_DESK:
            opened = user32.OpenInputDesktop(0, False, _READ_CONTROL)
            if not opened and ctypes.get_last_error() == _ERROR_ACCESS_DENIED:
                return None
        else:
            opened = user32.OpenDesktopW(DEFAULT_DESK, 0, False, _READ_CONTROL)
        check(opened, desk)
        try:
            return self._security_of(opened)
        finally:
            user32.CloseDesktop(opened)

    def station_security(self) -> bytes:
        """這次登入的 WinSta0 的權限。"""
        user32 = self.user32
        station = user32.OpenWindowStationW("WinSta0", False, _READ_CONTROL)
        check(station, "WinSta0")
        try:
            return self._security_of(station)
        finally:
            user32.CloseWindowStation(station)

    def set_station_security(self, descriptor: bytes) -> None:
        """換掉 WinSta0 的權限表。只動權限表。"""
        user32 = self.user32
        station = user32.OpenWindowStationW("WinSta0", False, _READ_CONTROL | _WRITE_DAC)
        check(station, "WinSta0")
        try:
            what = wintypes.DWORD(_DACL)
            done = user32.SetUserObjectSecurity(station, ctypes.byref(what), descriptor)
            check(done, "WinSta0")
        finally:
            user32.CloseWindowStation(station)

    def _security_of(self, handle: int) -> bytes:
        user32, what, needed = self.user32, wintypes.DWORD(_WHOLE_DESCRIPTOR), wintypes.DWORD()
        size = 65_536
        buffer = ctypes.create_string_buffer(size)
        done = user32.GetUserObjectSecurity(
            handle, ctypes.byref(what), buffer, size, ctypes.byref(needed)
        )
        check(done, "desktop security")
        return buffer.raw[: needed.value or size]

    # --- Job ---

    def make_job(self, limits: JobLimits) -> int:
        """建一個沒有名稱的 Job，設好限制再讀回來；讀回來不一樣就不用它。"""
        kernel32 = self.kernel32
        job = kernel32.CreateJobObjectW(None, None)
        check(job, "job")
        try:
            wanted = _JobLimits(
                LimitFlags=limits.flags,
                ActiveProcessLimit=limits.processes,
                PriorityClass=limits.priority,
                JobMemoryLimit=limits.memory,
            )
            for kind, value in ((_JOB_LIMITS, wanted), (_JOB_UI, wintypes.DWORD(limits.screen))):
                size = ctypes.sizeof(value)
                done = kernel32.SetInformationJobObject(job, kind, ctypes.byref(value), size)
                check(done, "job limits")
            check(self._job_limits(job) == limits, "job limits")
        except OSError:
            self.close(job)
            raise
        return int(job)

    def _job_limits(self, job: int) -> JobLimits:
        found = self._ask_job(job, _JOB_LIMITS, _JobLimits())
        screen = self._ask_job(job, _JOB_UI, wintypes.DWORD())
        return JobLimits(
            flags=found.LimitFlags,
            processes=found.ActiveProcessLimit,
            priority=found.PriorityClass,
            memory=found.JobMemoryLimit,
            screen=screen.value,
        )

    def _ask_job(self, job: int, kind: int, into: Any) -> Any:
        kernel32, size = self.kernel32, ctypes.sizeof(into)
        done = kernel32.QueryInformationJobObject(job, kind, ctypes.byref(into), size, None)
        check(done, "job")
        return into

    def end_job(self, job: int) -> None:
        """結束 Job 裡現在的每一個程式。"""
        kernel32 = self.kernel32
        check(kernel32.TerminateJobObject(job, 1), "end job")

    def job_count(self, job: int) -> int:
        """Job 裡還有幾個程式（含正在結束的）。"""
        return int(self._ask_job(job, _JOB_ACCOUNTING, _JobCounts()).ActiveProcesses)

    def job_members(self, job: int) -> frozenset[int]:
        """Job 裡的程序編號。"""
        found = self._ask_job(job, _JOB_PROCESSES, _JobProcesses())
        return frozenset(found.ProcessIdList[: found.NumberOfProcessIdsInList])

    # --- 開程式 ---

    def start(self, program: Program, job: int) -> Started:
        """建好、暫停著、已經在 Job 裡、輸入內容已經放進管線。還沒有跑任何一行。"""
        ours: list[int] = []
        theirs: list[int] = []
        try:
            read_in, write_in = self._pipe(program.pipe_bytes)
            theirs.append(read_in)
            ours.append(write_in)
            read_out, write_out = self._pipe(program.pipe_bytes)
            theirs.append(write_out)
            ours.append(read_out)
            for handle in ours:
                kernel32 = self.kernel32
                check(kernel32.SetHandleInformation(handle, _HANDLE_INHERIT, 0), "pipe")
            made = self._create(program, job, read_in, write_out)
            ours += [made.hProcess, made.hThread]
            self._write(write_in, program.given)
            # 關掉這一端，籠子裡才讀得到結尾
            ours.remove(write_in)
            self.close(write_in)
            return Started(made.hProcess, made.hThread, read_out, made.dwProcessId)
        except BaseException:
            for handle in ours:
                self.close(handle)
            raise
        finally:
            for handle in theirs:
                self.close(handle)

    def _pipe(self, size: int) -> tuple[int, int]:
        kernel32, read, write = self.kernel32, wintypes.HANDLE(), wintypes.HANDLE()
        shared = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), None, True)
        done = kernel32.CreatePipe(
            ctypes.byref(read), ctypes.byref(write), ctypes.byref(shared), size
        )
        check(done, "pipe")
        return int(read.value or 0), int(write.value or 0)

    def _write(self, pipe: int, data: bytes) -> None:
        """管線是空的、比要寫的大，所以不會等人讀。"""
        kernel32, done = self.kernel32, wintypes.DWORD()
        check(kernel32.WriteFile(pipe, data, len(data), ctypes.byref(done), None), "pipe")
        check(done.value == len(data), "pipe")

    def _create(self, program: Program, job: int, read_in: int, write_out: int) -> Any:
        kernel32, advapi32 = self.kernel32, self.advapi32
        container = ctypes.create_string_buffer(sid_bytes(program.container))
        kept = [ctypes.create_string_buffer(sid_bytes(sid)) for sid in program.capabilities]
        listed = (_SidAndAttributes * len(kept))(
            *((ctypes.addressof(sid), _GROUP_ENABLED) for sid in kept)
        )
        given = {
            _ATTRIBUTE_CAPABILITIES: _SecurityCapabilities(
                ctypes.addressof(container), ctypes.addressof(listed), len(kept), 0
            ),
            _ATTRIBUTE_PACKAGES_POLICY: wintypes.DWORD(_OPT_OUT),
            _ATTRIBUTE_HANDLES: (wintypes.HANDLE * 2)(read_in, write_out),
            _ATTRIBUTE_JOBS: (wintypes.HANDLE * 1)(job),
        }
        needed = ctypes.c_size_t()
        kernel32.InitializeProcThreadAttributeList(None, len(given), 0, ctypes.byref(needed))
        attributes = ctypes.create_string_buffer(needed.value)
        begun = kernel32.InitializeProcThreadAttributeList(
            attributes, len(given), 0, ctypes.byref(needed)
        )
        check(begun, "attributes")
        token = 0
        try:
            for kind, value in given.items():
                done = kernel32.UpdateProcThreadAttribute(
                    attributes, 0, kind, ctypes.byref(value), ctypes.sizeof(value), None, None
                )
                check(done, "attributes")
            info = _StartupInfo(
                cb=ctypes.sizeof(_StartupInfo),
                lpDesktop=program.desk,
                dwFlags=_STARTF_USESTDHANDLES,
                hStdInput=read_in,
                hStdOutput=write_out,
                hStdError=write_out,
                lpAttributeList=ctypes.addressof(attributes),
            )
            made = _ProcessInformation()
            token = self._lowered_token()
            with self.errors_stay_quiet():
                done = advapi32.CreateProcessAsUserW(
                    token,
                    program.path,
                    ctypes.create_unicode_buffer(program.line),
                    None,
                    None,
                    True,
                    _SUSPENDED | _UNICODE_ENVIRONMENT | _EXTENDED_STARTUP | _NO_WINDOW,
                    ctypes.create_unicode_buffer(program.environment),
                    program.folder,
                    ctypes.byref(info),
                    ctypes.byref(made),
                )
            check(done, "create")
            return made
        finally:
            kernel32.DeleteProcThreadAttributeList(attributes)
            if token:
                self.close(token)

    @contextmanager
    def errors_stay_quiet(self) -> Iterator[None]:
        """這段時間建的程式拿到「不跳錯誤視窗、不叫錯誤報告」；之後還原成原本的。"""
        kernel32 = self.kernel32
        before = kernel32.GetErrorMode()
        kernel32.SetErrorMode(before | _QUIET_ERRORS)
        try:
            yield
        finally:
            kernel32.SetErrorMode(before)

    def _lowered_token(self) -> int:
        """自己的權杖，登入識別碼改成只能拿來拒絕、特權只留略過走訪。"""
        advapi32, made = self.advapi32, wintypes.HANDLE()
        access = _TOKEN_ASSIGN | _TOKEN_DUPLICATE | _TOKEN_QUERY | _TOKEN_ADJUST_DEFAULT
        token = self._token_of(None, access)
        try:
            logon = self._token_groups(token, _TOKEN_LOGON_SID)
            kept = [ctypes.create_string_buffer(sid_bytes(sid)) for sid, _attributes in logon]
            lowered = (_SidAndAttributes * len(kept))(*((ctypes.addressof(sid), 0) for sid in kept))
            done = advapi32.CreateRestrictedToken(
                token,
                _DISABLE_MAX_PRIVILEGE,
                len(kept),
                lowered,
                0,
                None,
                0,
                None,
                ctypes.byref(made),
            )
            check(done, "lowered token")
            return int(made.value or 0)
        finally:
            self.close(token)

    def resume_thread(self, thread: int) -> None:
        """開始跑。"""
        kernel32 = self.kernel32
        check(kernel32.ResumeThread(thread) == 1, "resume")

    def exit_code(self, process: int) -> int | None:
        """結束碼；還在跑是 None。剛好用 259 結束的看起來也像在跑：跑完了沒要看 Job 空了沒。"""
        kernel32, code = self.kernel32, wintypes.DWORD()
        check(kernel32.GetExitCodeProcess(process, ctypes.byref(code)), "exit code")
        return None if code.value == _STILL_ACTIVE else int(code.value)

    def read(self, pipe: int, limit: int) -> bytes | None:
        """現在讀得到的輸出，不等；另一端都關了是 None。"""
        kernel32, waiting = self.kernel32, wintypes.DWORD()
        if not kernel32.PeekNamedPipe(pipe, None, 0, None, ctypes.byref(waiting), None):
            return None
        if not waiting.value:
            return b""
        size, done = min(waiting.value, limit), wintypes.DWORD()
        buffer = ctypes.create_string_buffer(size)
        if not kernel32.ReadFile(pipe, buffer, size, ctypes.byref(done), None):
            return None
        return buffer.raw[: done.value]

    # --- 核對 ---

    def in_job(self, process: int, job: int) -> bool:
        """這個程序在這個 Job 裡。"""
        kernel32, inside = self.kernel32, wintypes.BOOL()
        check(kernel32.IsProcessInJob(process, job, ctypes.byref(inside)), "in job")
        return bool(inside.value)

    def asking_token(self, process: int) -> int:
        """拿來問「碰得到什麼」的權杖複本；用不來做任何事。"""
        advapi32, made = self.advapi32, wintypes.HANDLE()
        token = self._token_of(process, _TOKEN_QUERY | _TOKEN_DUPLICATE)
        try:
            done = advapi32.DuplicateTokenEx(
                token,
                _TOKEN_QUERY,
                None,
                _IDENTIFICATION,
                _IMPERSONATION_TOKEN,
                ctypes.byref(made),
            )
            check(done, "token")
            return int(made.value or 0)
        finally:
            self.close(token)

    def rights(self, token: int, descriptor: bytes, mapping: tuple[int, ...]) -> int:
        """拿這個權杖去開這個東西，最多得到哪些權利。"""
        advapi32 = self.advapi32
        used, size = ctypes.create_string_buffer(256), wintypes.DWORD(256)
        granted, allowed = wintypes.DWORD(), wintypes.BOOL()
        done = advapi32.AccessCheck(
            descriptor,
            token,
            _MAXIMUM_ALLOWED,
            (wintypes.DWORD * 4)(*mapping),
            used,
            ctypes.byref(size),
            ctypes.byref(granted),
            ctypes.byref(allowed),
        )
        check(done, "access check")
        return int(granted.value) if allowed.value else 0

    def facts(self, process: int) -> TokenFacts:
        """程序的權杖裡，要核對的每一項。"""
        token = self._token_of(process, _TOKEN_QUERY)
        try:
            # 前八個位元組是權杖自己的編號，接著才是這次登入的
            login = self._token_bytes(token, _TOKEN_STATISTICS)[8:16]
            return TokenFacts(
                package=self._container(token),
                capabilities=frozenset(
                    sid for sid, _flags in self._token_groups(token, _TOKEN_CAPABILITIES)
                ),
                integrity=self._token_sid(token, _TOKEN_INTEGRITY),
                privileges=self._privileges(token),
                deny_only=frozenset(
                    sid
                    for sid, flags in self._token_groups(token, _TOKEN_GROUPS)
                    if flags & _GROUP_DENY_ONLY and not flags & _GROUP_ENABLED
                ),
                session=self._token_number(token, _TOKEN_SESSION),
                login=login.hex(),
                elevated=bool(self._token_number(token, _TOKEN_ELEVATION)),
            )
        finally:
            self.close(token)

    def _token_of(self, process: int | None, access: int) -> int:
        kernel32, advapi32, token = self.kernel32, self.advapi32, wintypes.HANDLE()
        owner = kernel32.GetCurrentProcess() if process is None else process
        check(advapi32.OpenProcessToken(owner, access, ctypes.byref(token)), "token")
        return int(token.value or 0)

    def _token_buffer(self, token: int, kind: int) -> Any:
        advapi32, needed = self.advapi32, wintypes.DWORD()
        advapi32.GetTokenInformation(token, kind, None, 0, ctypes.byref(needed))
        # 剛好要多大就給多大：有些種類給大了也不收
        size = needed.value
        buffer = ctypes.create_string_buffer(size)
        done = advapi32.GetTokenInformation(token, kind, buffer, size, ctypes.byref(needed))
        check(done, "token")
        return buffer

    def _token_bytes(self, token: int, kind: int) -> bytes:
        return bytes(self._token_buffer(token, kind).raw)

    def _token_number(self, token: int, kind: int) -> int:
        return int.from_bytes(self._token_bytes(token, kind)[:4], "little")

    def _token_sid(self, token: int, kind: int) -> str:
        """第一個欄位是識別碼的那幾種；沒有是空的。"""
        buffer = self._token_buffer(token, kind)
        place = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p)).contents.value
        return _sid_at(place) if place else ""

    def _container(self, token: int) -> str:
        return self._token_sid(token, _TOKEN_CONTAINER)

    def _token_groups(self, token: int, kind: int) -> list[tuple[str, int]]:
        buffer = self._token_buffer(token, kind)
        count = int.from_bytes(buffer.raw[:4], "little")
        start = ctypes.addressof(buffer) + ctypes.sizeof(ctypes.c_void_p)
        rows = (_SidAndAttributes * count).from_address(start)
        return [(_sid_at(row.Sid), int(row.Attributes)) for row in rows]

    def _privileges(self, token: int) -> frozenset[int]:
        """每一項特權的編號（不管現在有沒有打開）。"""
        data = self._token_bytes(token, _TOKEN_PRIVILEGES)
        count = int.from_bytes(data[:4], "little")
        return frozenset(
            int.from_bytes(data[4 + 12 * at : 12 + 12 * at], "little") for at in range(count)
        )


def _sid_at(place: int) -> str:
    """記憶體裡的識別碼。最長 68 個位元組，先讀有幾段才知道多長。"""
    parts = ctypes.string_at(place, 2)[1]
    return sid_text(ctypes.string_at(place, 8 + 4 * parts))
