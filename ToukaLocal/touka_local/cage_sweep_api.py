"""找籠子還活著的程式用的系統呼叫（ADR-0353 PR 4c-2）。

只有這個檔能結束別的程序（Job 以外的）。只查資料與結束，不改任何程序的權限。規則在
``cage_sweep.py``；能叫哪些函式是另一份白名單。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Any, Final

from touka_local.acl import sid_text
from touka_local.cage_api import check, declare
from touka_local.cage_sweep import Seen

_PROCESS_TERMINATE: Final = 0x0001
_QUERY_LIMITED: Final = 0x1000
_TOKEN_QUERY: Final = 0x0008
_TOKEN_CONTAINER: Final = 31
_DIRECTORY_QUERY: Final = 0x0001
_CASE_INSENSITIVE: Final = 0x40
_SYSTEM_PROCESSES: Final = 5
_TOO_SMALL: Final = 0xC0000004
_NAME_NOT_FOUND: Final = 0xC0000034
_STATUS_MASK: Final = 0xFFFFFFFF
_FIRST_BYTES: Final = 1024 * 1024
_MAX_BYTES: Final = 64 * 1024 * 1024


class _UnicodeString(ctypes.Structure):
    _fields_ = (
        ("Length", wintypes.USHORT),
        ("MaximumLength", wintypes.USHORT),
        ("Buffer", ctypes.c_void_p),
    )


class _ObjectAttributes(ctypes.Structure):
    _fields_ = (
        ("Size", wintypes.ULONG),
        ("RootDirectory", wintypes.HANDLE),
        ("ObjectName", ctypes.POINTER(_UnicodeString)),
        ("ObjectFlags", wintypes.ULONG),
        ("SecurityDescriptor", ctypes.c_void_p),
        ("SecurityQualityOfService", ctypes.c_void_p),
    )


class _ProcessRow(ctypes.Structure):
    """``SYSTEM_PROCESS_INFORMATION`` 的開頭；後面是每一條執行緒。"""

    _fields_ = (
        ("NextEntryOffset", wintypes.ULONG),
        ("NumberOfThreads", wintypes.ULONG),
        ("WorkingSet", ctypes.c_int64),
        ("Faults", wintypes.ULONG * 2),
        ("CycleTime", ctypes.c_uint64),
        ("CreateTime", ctypes.c_int64),
        ("UserTime", ctypes.c_int64),
        ("KernelTime", ctypes.c_int64),
        ("ImageName", _UnicodeString),
        ("BasePriority", ctypes.c_long),
        ("UniqueProcessId", ctypes.c_size_t),
    )


class WindowsSweepApi:
    """``cage_sweep.SweepApi`` 的實作。"""

    def __init__(self) -> None:
        """載入程式庫、宣告每個函式的型別。"""
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        ntdll = ctypes.WinDLL("ntdll")
        flag, handle, number, block = (
            wintypes.BOOL,
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.c_void_p,
        )
        declare(kernel32.CloseHandle, flag, handle)
        declare(kernel32.OpenProcess, handle, number, flag, number)
        declare(kernel32.GetProcessTimes, flag, handle, block, block, block, block)
        declare(kernel32.TerminateProcess, flag, handle, number)
        declare(kernel32.GetCurrentProcessId, number)
        declare(kernel32.ProcessIdToSessionId, flag, number, block)
        declare(advapi32.OpenProcessToken, flag, handle, number, block)
        declare(advapi32.GetTokenInformation, flag, handle, ctypes.c_int, block, number, block)
        declare(ntdll.NtQuerySystemInformation, ctypes.c_long, ctypes.c_int, block, number, block)
        declare(ntdll.NtOpenDirectoryObject, ctypes.c_long, block, number, block)
        self.kernel32: Any = kernel32
        self.advapi32: Any = advapi32
        self.ntdll: Any = ntdll

    def processes(self) -> list[Seen]:
        """現在的每一個程序，不用打開它們。"""
        ntdll, size = self.ntdll, _FIRST_BYTES
        while True:
            buffer, needed = ctypes.create_string_buffer(size), wintypes.ULONG()
            status = ntdll.NtQuerySystemInformation(
                _SYSTEM_PROCESSES, buffer, size, ctypes.byref(needed)
            )
            if status & _STATUS_MASK != _TOO_SMALL or size >= _MAX_BYTES:
                break
            size *= 2
        if status < 0:
            raise OSError(status & _STATUS_MASK, "processes")
        found, at = [], ctypes.addressof(buffer)
        while True:
            row = _ProcessRow.from_address(at)
            name = row.ImageName
            text = ctypes.wstring_at(name.Buffer, name.Length // 2) if name.Buffer else ""
            found.append(Seen(int(row.UniqueProcessId), int(row.CreateTime), text))
            if not row.NextEntryOffset:
                return found
            at += row.NextEntryOffset

    def container_of(self, seen: Seen) -> str | None:
        """這個程序是哪個籠子的；不是籠子是空的，看不到（打不開、已經結束）是 None。"""
        kernel32, advapi32 = self.kernel32, self.advapi32
        process = self._open(seen, _QUERY_LIMITED)
        if process is None:
            return None
        token, needed = wintypes.HANDLE(), wintypes.DWORD()
        try:
            if not advapi32.OpenProcessToken(process, _TOKEN_QUERY, ctypes.byref(token)):
                return None
            try:
                buffer = ctypes.create_string_buffer(256)
                asked = advapi32.GetTokenInformation(
                    token, _TOKEN_CONTAINER, buffer, len(buffer), ctypes.byref(needed)
                )
                if not asked:
                    return None
                place = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p)).contents.value
                return sid_text(ctypes.string_at(place, 68)) if place else ""
            finally:
                kernel32.CloseHandle(token)
        finally:
            kernel32.CloseHandle(process)

    def end(self, seen: Seen) -> None:
        """結束這個程序；打不開就留給下一輪看。"""
        kernel32 = self.kernel32
        process = self._open(seen, _PROCESS_TERMINATE | _QUERY_LIMITED)
        if process is not None:
            try:
                kernel32.TerminateProcess(process, 1)
            finally:
                kernel32.CloseHandle(process)

    def _open(self, seen: Seen, access: int) -> int | None:
        """編號可能已經給了別的程序：建立時間要相同。"""
        kernel32 = self.kernel32
        process = kernel32.OpenProcess(access, False, seen.pid)
        if not process:
            return None
        times = (ctypes.c_int64 * 4)()
        places = [ctypes.byref(times, 8 * at) for at in range(4)]
        if kernel32.GetProcessTimes(process, *places) and times[0] == seen.started:
            return int(process)
        kernel32.CloseHandle(process)
        return None

    def trace(self, container: str) -> bool | None:
        """Windows 替這個籠子留的具名物件資料夾還在不在；看不出來是 None。

        只要有一個這個身分的權杖活著就在，程式怎麼鎖住自己都藏不掉；最後一個沒了才消失。
        """
        kernel32, session = self.kernel32, wintypes.DWORD()
        mine = kernel32.ProcessIdToSessionId(kernel32.GetCurrentProcessId(), ctypes.byref(session))
        check(mine, "session")
        # 0 是服務的：由服務代開的程式可能在那裡
        found = {self._there(where, container) for where in (session.value, 0)}
        return True if True in found else None if None in found else False

    def _there(self, session: int, container: str) -> bool | None:
        ntdll, kernel32 = self.ntdll, self.kernel32
        place = f"\\Sessions\\{session}\\AppContainerNamedObjects\\{container}"
        text = ctypes.create_unicode_buffer(place)
        size = 2 * len(place)
        name = _UnicodeString(size, size, ctypes.addressof(text))
        wanted = _ObjectAttributes(
            ctypes.sizeof(_ObjectAttributes), None, ctypes.pointer(name), _CASE_INSENSITIVE
        )
        folder = wintypes.HANDLE()
        status = ntdll.NtOpenDirectoryObject(
            ctypes.byref(folder), _DIRECTORY_QUERY, ctypes.byref(wanted)
        )
        if status >= 0:
            kernel32.CloseHandle(folder)
            return True
        # 只有「沒有這個名稱」才算不在；打不開、上層不見了，都是看不出來
        return False if status & _STATUS_MASK == _NAME_NOT_FOUND else None
