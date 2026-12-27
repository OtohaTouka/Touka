"""Windows 系統呼叫（ADR-0312）。整個小幫手只有這個檔案可以用 ctypes。"""

from __future__ import annotations

import contextlib
import ctypes
import ntpath
import os
import re
import sys
from ctypes import wintypes
from pathlib import PureWindowsPath
from typing import Any, Final

_DRIVE: Final = re.compile(r"[A-Za-z]:")

# shellscalingapi.h：整個程式用系統縮放比例（Tk 8.6 不處理各螢幕不同的縮放）
PROCESS_SYSTEM_DPI_AWARE: Final = 1

FO_DELETE: Final = 3
FOF_SILENT: Final = 0x0004
FOF_NOCONFIRMATION: Final = 0x0010
FOF_ALLOWUNDO: Final = 0x0040
FOF_NOERRORUI: Final = 0x0400
# 不然丟 a.html 會連 a_files 一起丟，清單上卻沒列
FOF_NO_CONNECTED_ELEMENTS: Final = 0x2000
FOF_WANTNUKEWARNING: Final = 0x4000
DELETE_FLAGS: Final = (
    FOF_ALLOWUNDO
    | FOF_NOCONFIRMATION
    | FOF_NOERRORUI
    | FOF_WANTNUKEWARNING
    | FOF_SILENT
    | FOF_NO_CONNECTED_ELEMENTS
)
EXPECTED_STRUCTURE_SIZE: Final = 56

_DRIVE_KINDS: Final = {2: "removable", 3: "fixed", 4: "remote", 5: "cdrom", 6: "ramdisk"}
_ERROR_ALREADY_EXISTS: Final = 183
SEM_FAILCRITICALERRORS: Final = 0x0001
_MUTEX_NAME: Final = "Local\\ToukaLocalHelper"
# 第二個小幫手用它叫出第一個的主視窗（ADR-0312 修訂，2026-11）；同一個登入工作階段才看得到
SHOW_EVENT_NAME: Final = "Local\\ToukaLocalHelperShow"
EVENT_MODIFY_STATE: Final = 0x0002
WAIT_OBJECT_0: Final = 0
ASFW_ANY: Final = 0xFFFFFFFF


class SHFILEOPSTRUCTW(ctypes.Structure):
    """``shellapi.h`` 的結構，x64 為 56 位元組。"""

    _fields_ = (
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", wintypes.WORD),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", wintypes.LPVOID),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    )


def structure_size() -> int:
    """結構的實際大小。"""
    return ctypes.sizeof(SHFILEOPSTRUCTW)


def build_from_buffer(path: str) -> str:
    """API 要完整路徑、不接受長路徑前綴，結尾要兩個 NUL。"""
    pure = PureWindowsPath(path)
    if not path or "\0" in path or _DRIVE.fullmatch(pure.drive) is None or pure.root != "\\":
        msg = "unsafe path"
        raise ValueError(msg)
    return f"{path}\0\0"


def interpret_delete(code: int, aborted: int) -> str:
    """回傳 0 仍可能被中止，兩個都要看。"""
    if code != 0:
        return "failed"
    return "aborted" if aborted else "ok"


def drive_kind_name(code: int) -> str:
    """``GetDriveTypeW`` 的回傳值換成名稱。"""
    return _DRIVE_KINDS.get(code, "unknown")


# --- 可以跑程式的位置規則要讀的東西（ADR-0353 PR 3b）：只讀，不改任何系統設定 ---

# KnownFolders.h 的 FOLDERID（名稱和 exec_locations.KNOWN_FOLDERS 相同，測試核對）
KNOWN_FOLDER_IDS: Final = {
    "Desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "Documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "Downloads": "374DE290-123F-4565-9164-39C4925E467B",
    "Pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
    "Music": "4BD8D571-6D19-48D3-BE97-422220080E43",
    "Videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
    "OneDrive": "A52BBA46-E9E1-435F-B3D9-28DAA648C0F6",
    "Startup": "B97D20BB-F46A-4C97-BA10-5E3608430854",
    "CommonStartup": "82A5EA35-D9CD-47C5-9629-E15D2F714E6E",
    "Public": "DFDF76A2-C82A-4D63-906A-5644AC457385",
    "PublicDesktop": "C4AA340D-F20F-4863-AFEF-F87EF2E6BA25",
}
# 登記路徑，資料夾不在也回（例如被刪掉的文件資料夾，位置照樣要擋）
KF_FLAG_DONT_VERIFY: Final = 0x4000
# 這台電腦沒有這個已知資料夾（2026-12-09 本機實測不存在的 FOLDERID 回 0x80070002）
_KNOWN_FOLDER_ABSENT: Final = frozenset({0x80070002, 0x80070003})
_HRESULT_MASK: Final = 0xFFFFFFFF
# 預先定義的登錄機碼在 64 位元是符號延伸的值
HKEY_CURRENT_USER: Final = -2147483647
HKEY_LOCAL_MACHINE: Final = -2147483646
_USER_ENVIRONMENT: Final = "Environment"
_MACHINE_ENVIRONMENT: Final = "SYSTEM\\CurrentControlSet\\Control\\Session Manager\\Environment"
RRF_RT_REG_SZ: Final = 0x00000002
RRF_RT_REG_EXPAND_SZ: Final = 0x00000004
RRF_NOEXPAND: Final = 0x10000000
_ERROR_SUCCESS: Final = 0
_ERROR_FILE_NOT_FOUND: Final = 2
_ERROR_MORE_DATA: Final = 234
_ERROR_NO_MORE_ITEMS: Final = 259
_KEY_QUERY_VALUE: Final = 0x0001
# 登錄值的名稱最長 16,383 個字元，加結尾
_MAX_VALUE_NAME_CHARS: Final = 16_384
_MAX_TEXT_CHARS: Final = 32_767


class _GUID(ctypes.Structure):
    _fields_ = (
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    )


def _guid(text: str) -> _GUID:
    first, second, third, fourth, fifth = text.split("-")
    tail = bytes.fromhex(fourth + fifth)
    return _GUID(int(first, 16), int(second, 16), int(third, 16), (ctypes.c_ubyte * 8)(*tail))


def known_folder_path(name: str) -> str | None:
    """已知資料夾登記的路徑；這台電腦沒有回 None，其他錯誤丟 ``OSError``。"""
    shell32 = ctypes.WinDLL("shell32")
    ole32 = ctypes.WinDLL("ole32")
    shell32.SHGetKnownFolderPath.argtypes = (
        ctypes.POINTER(_GUID),
        wintypes.DWORD,
        wintypes.HANDLE,
        ctypes.POINTER(ctypes.c_wchar_p),
    )
    shell32.SHGetKnownFolderPath.restype = ctypes.c_long
    ole32.CoTaskMemFree.argtypes = (ctypes.c_void_p,)
    ole32.CoTaskMemFree.restype = None
    folder = _guid(KNOWN_FOLDER_IDS[name])
    out = ctypes.c_wchar_p()
    result = shell32.SHGetKnownFolderPath(
        ctypes.byref(folder), KF_FLAG_DONT_VERIFY, None, ctypes.byref(out)
    )
    try:
        value = out.value
    finally:
        ole32.CoTaskMemFree(out)
    code = result & _HRESULT_MASK
    if code in _KNOWN_FOLDER_ABSENT:
        return None
    if code != 0 or not value:
        raise OSError(code, name)
    return value


def _registry_text(root: int, key: str, value: str) -> str:
    """登錄裡的文字值（不展開 %VAR%）；值不存在回空字串，其他錯誤丟 ``OSError``。"""
    advapi32 = ctypes.WinDLL("advapi32")
    advapi32.RegGetValueW.argtypes = (
        wintypes.HKEY,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD),
    )
    advapi32.RegGetValueW.restype = wintypes.LONG
    flags = RRF_RT_REG_SZ | RRF_RT_REG_EXPAND_SZ | RRF_NOEXPAND
    size = wintypes.DWORD(0)
    code = advapi32.RegGetValueW(root, key, value, flags, None, None, ctypes.byref(size))
    if code == _ERROR_FILE_NOT_FOUND:
        return ""
    if code not in (_ERROR_SUCCESS, _ERROR_MORE_DATA):
        raise OSError(code, value)
    buffer = ctypes.create_unicode_buffer(size.value // ctypes.sizeof(ctypes.c_wchar) + 1)
    size = wintypes.DWORD(ctypes.sizeof(buffer))
    code = advapi32.RegGetValueW(root, key, value, flags, None, buffer, ctypes.byref(size))
    if code != _ERROR_SUCCESS:
        raise OSError(code, value)
    return buffer.value


def registry_environment(value: str) -> list[str]:
    """使用者與整台電腦的環境變數原文（例如 ``Path``、``PSModulePath``），還沒展開。"""
    return [
        _registry_text(HKEY_CURRENT_USER, _USER_ENVIRONMENT, value),
        _registry_text(HKEY_LOCAL_MACHINE, _MACHINE_ENVIRONMENT, value),
    ]


def environment_names() -> list[str]:
    """使用者與系統環境變數的名稱，重複的只列一次。只問名稱，值從頭到尾不讀。

    籠子對兩邊的讀取權限一樣，所以都要看。讀不到丟 ``OSError``。
    """
    names = [
        *_registry_value_names(HKEY_CURRENT_USER, _USER_ENVIRONMENT),
        *_registry_value_names(HKEY_LOCAL_MACHINE, _MACHINE_ENVIRONMENT),
    ]
    return list(dict.fromkeys(names))


def _registry_value_names(root: int, place: str) -> list[str]:
    advapi32 = ctypes.WinDLL("advapi32")
    advapi32.RegOpenKeyExW.argtypes = (
        wintypes.HKEY,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HKEY),
    )
    advapi32.RegOpenKeyExW.restype = wintypes.LONG
    advapi32.RegEnumValueW.argtypes = (
        wintypes.HKEY,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    )
    advapi32.RegEnumValueW.restype = wintypes.LONG
    advapi32.RegCloseKey.argtypes = (wintypes.HKEY,)
    advapi32.RegCloseKey.restype = wintypes.LONG
    key = wintypes.HKEY()
    code = advapi32.RegOpenKeyExW(root, place, 0, _KEY_QUERY_VALUE, ctypes.byref(key))
    if code == _ERROR_FILE_NOT_FOUND:
        return []
    if code != _ERROR_SUCCESS:
        raise OSError(code, place)
    names: list[str] = []
    buffer = ctypes.create_unicode_buffer(_MAX_VALUE_NAME_CHARS)
    try:
        while True:
            size = wintypes.DWORD(_MAX_VALUE_NAME_CHARS)
            # 後面四個是型別與內容：給 None 就不會讀出來
            code = advapi32.RegEnumValueW(
                key, len(names), buffer, ctypes.byref(size), None, None, None, None
            )
            if code == _ERROR_NO_MORE_ITEMS:
                return names
            if code != _ERROR_SUCCESS:
                raise OSError(code, place)
            names.append(buffer[: size.value])
    finally:
        advapi32.RegCloseKey(key)


def expand_environment(text: str) -> str:
    """展開 ``%VAR%``；變數不存在時 Windows 原樣留下。出錯丟 ``OSError``。"""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.ExpandEnvironmentStringsW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        wintypes.DWORD,
    )
    kernel32.ExpandEnvironmentStringsW.restype = wintypes.DWORD
    buffer = ctypes.create_unicode_buffer(_MAX_TEXT_CHARS)
    needed = kernel32.ExpandEnvironmentStringsW(text, buffer, _MAX_TEXT_CHARS)
    if needed == 0 or needed > _MAX_TEXT_CHARS:
        raise OSError(ctypes.get_last_error(), text)
    return buffer.value


def real_location(path: str) -> str | None:
    """實際位置：解開 junction、符號連結與短檔名。不存在回 None，其他錯誤丟 ``OSError``。

    一定要 ``strict=True``：不加時遇到拒絕存取會悄悄回一半解析的路徑。短檔名這一步就解開了，不用
    ``GetLongPathNameW``：它要列上一層，別的程式拿著上一層不放時會一直等，主視窗也會停住。
    """
    try:
        return ntpath.realpath(path, strict=True)
    except FileNotFoundError:
        return None


# 權限特殊的子項（ADR-0353 PR 3b）：不沿用上層，或自己明確開放給大群組
SE_FILE_OBJECT: Final = 1
DACL_SECURITY_INFORMATION: Final = 0x00000004
SE_DACL_PROTECTED: Final = 0x1000
INHERITED_ACE: Final = 0x10
ACCESS_ALLOWED_ACE_TYPE: Final = 0
_ACL_SIZE_INFORMATION_CLASS: Final = 2
_ACE_SID_OFFSET: Final = 8
# Everyone、Users、Authenticated Users、
# ALL APPLICATION PACKAGES、ALL RESTRICTED APPLICATION PACKAGES
BROAD_GROUP_SIDS: Final = ("S-1-1-0", "S-1-5-32-545", "S-1-5-11", "S-1-15-2-1", "S-1-15-2-2")


OWNER_SECURITY_INFORMATION: Final = 0x00000001
ACCESS_DENIED_ACE_TYPE: Final = 1
TOKEN_QUERY: Final = 0x0008
_TOKEN_USER_CLASS: Final = 1
# 這顆磁碟記得住權限（NTFS 有，FAT、exFAT 沒有）
FILE_PERSISTENT_ACLS: Final = 0x00000008
_DESKTOP_READOBJECTS: Final = 0x0001
_OBJECT_NAME: Final = 2
_THIS_SESSION: Final = 0xFFFFFFFF
_SESSION_INFO_EX: Final = 25


class _AclSizeInformation(ctypes.Structure):
    _fields_ = (
        ("AceCount", wintypes.DWORD),
        ("AclBytesInUse", wintypes.DWORD),
        ("AclBytesFree", wintypes.DWORD),
    )


class _AceHeader(ctypes.Structure):
    _fields_ = (
        ("AceType", ctypes.c_ubyte),
        ("AceFlags", ctypes.c_ubyte),
        ("AceSize", wintypes.WORD),
    )


def _security_libraries() -> tuple[Any, Any]:
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32.GetNamedSecurityInfoW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    )
    advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
    advapi32.GetSecurityDescriptorControl.argtypes = (
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.WORD),
        ctypes.POINTER(wintypes.DWORD),
    )
    advapi32.GetSecurityDescriptorControl.restype = wintypes.BOOL
    advapi32.GetAclInformation.argtypes = (
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
    )
    advapi32.GetAclInformation.restype = wintypes.BOOL
    advapi32.GetAce.argtypes = (ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))
    advapi32.GetAce.restype = wintypes.BOOL
    advapi32.ConvertSidToStringSidW.argtypes = (
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    )
    advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel32.LocalFree.restype = ctypes.c_void_p
    return advapi32, kernel32


def _sid_text(advapi32: Any, kernel32: Any, sid: ctypes.c_void_p, what: str) -> str:
    text = ctypes.c_void_p()
    if not advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)) or not text.value:
        raise OSError(ctypes.get_last_error(), what)
    try:
        return ctypes.wstring_at(text.value)
    finally:
        kernel32.LocalFree(text)


def _security_of(path: str) -> tuple[str, bool, tuple[tuple[int, int, str], ...] | None]:
    """擁有者、權限受不受保護（不沿用上層）、每一條的（種類、旗標、識別碼）。讀不到丟 ``OSError``。

    一般允許與拒絕以外的種類，識別碼不在固定的位置：回空字串。沒有權限表回 None。
    """
    advapi32, kernel32 = _security_libraries()
    owner, dacl, descriptor = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    code = advapi32.GetNamedSecurityInfoW(
        path,
        SE_FILE_OBJECT,
        OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
        ctypes.byref(owner),
        None,
        ctypes.byref(dacl),
        None,
        ctypes.byref(descriptor),
    )
    if code != 0:
        raise OSError(code, path)
    try:
        control, revision = wintypes.WORD(), wintypes.DWORD()
        if not advapi32.GetSecurityDescriptorControl(
            descriptor, ctypes.byref(control), ctypes.byref(revision)
        ):
            raise OSError(ctypes.get_last_error(), path)
        owner_text = _sid_text(advapi32, kernel32, owner, path)
        protected = bool(control.value & SE_DACL_PROTECTED)
        if not dacl.value:
            return owner_text, protected, None
        info = _AclSizeInformation()
        if not advapi32.GetAclInformation(
            dacl, ctypes.byref(info), ctypes.sizeof(info), _ACL_SIZE_INFORMATION_CLASS
        ):
            raise OSError(ctypes.get_last_error(), path)
        entries: list[tuple[int, int, str]] = []
        for index in range(info.AceCount):
            ace = ctypes.c_void_p()
            if not advapi32.GetAce(dacl, index, ctypes.byref(ace)) or not ace.value:
                raise OSError(ctypes.get_last_error(), path)
            header = ctypes.cast(ace, ctypes.POINTER(_AceHeader)).contents
            sid = ""
            if header.AceType in (ACCESS_ALLOWED_ACE_TYPE, ACCESS_DENIED_ACE_TYPE):
                place = ctypes.c_void_p(ace.value + _ACE_SID_OFFSET)
                sid = _sid_text(advapi32, kernel32, place, path)
            entries.append((header.AceType, header.AceFlags, sid))
        return owner_text, protected, tuple(entries)
    finally:
        kernel32.LocalFree(descriptor)


def acl_is_special(path: str) -> bool:
    """權限受保護（不沿用上層），或自己明確開放給大群組。讀不到丟 ``OSError``。

    沒有 DACL（任何人都能做任何事）也算特殊。只讀，不改任何權限。
    """
    _owner, protected, entries = _security_of(path)
    if protected or entries is None:
        return True
    return any(
        kind == ACCESS_ALLOWED_ACE_TYPE and not flags & INHERITED_ACE and sid in BROAD_GROUP_SIDS
        for kind, flags, sid in entries
    )


def file_access(path: str) -> tuple[str, tuple[tuple[int, int, str], ...] | None]:
    """Touka 資料夾的權限檢查用的原始資料（ADR-0353 PR 4a）：擁有者、每一條的種類、旗標與識別碼。

    繼承來的也算。怎樣算太寬在 ``touka_folder.py``。
    """
    owner, _protected, entries = _security_of(path)
    return owner, entries


class _TokenUser(ctypes.Structure):
    _fields_ = (("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD))


def current_user_sid() -> str:
    """執行小幫手的使用者的識別碼。讀不到丟 ``OSError``。"""
    advapi32, kernel32 = _security_libraries()
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    advapi32.OpenProcessToken.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    )
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    )
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(
        kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)
    ):
        raise OSError(ctypes.get_last_error(), "token")
    try:
        # 識別碼最長 68 位元組，接在結構後面
        buffer = ctypes.create_string_buffer(256)
        needed = wintypes.DWORD()
        if not advapi32.GetTokenInformation(
            token, _TOKEN_USER_CLASS, buffer, len(buffer), ctypes.byref(needed)
        ):
            raise OSError(ctypes.get_last_error(), "token user")
        user = ctypes.cast(buffer, ctypes.POINTER(_TokenUser)).contents
        return _sid_text(advapi32, kernel32, ctypes.c_void_p(user.Sid), "token user")
    finally:
        kernel32.CloseHandle(token)


def keeps_permissions(anchor: str) -> bool:
    """這顆磁碟記不記得住權限。讀不到丟 ``OSError``。"""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetVolumeInformationW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPWSTR,
        wintypes.DWORD,
    )
    kernel32.GetVolumeInformationW.restype = wintypes.BOOL
    flags = wintypes.DWORD()
    if not kernel32.GetVolumeInformationW(
        anchor, None, 0, None, None, ctypes.byref(flags), None, 0
    ):
        raise OSError(ctypes.get_last_error(), anchor)
    return bool(flags.value & FILE_PERSISTENT_ACLS)


def awake_seconds() -> float | None:
    """這台電腦醒著多久了，睡眠與休眠不算；問不到是 None（ADR-0353 PR 4d）。

    不往外丟：停止程式那條執行緒每一圈都問，丟出去的話別的停止條件那一圈也不看了。
    """
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except (OSError, MemoryError):
        return None
    kernel32.QueryUnbiasedInterruptTime.argtypes = [ctypes.POINTER(ctypes.c_ulonglong)]
    kernel32.QueryUnbiasedInterruptTime.restype = ctypes.c_int
    # 一格是 100 奈秒
    ticks = ctypes.c_ulonglong()
    if not kernel32.QueryUnbiasedInterruptTime(ctypes.byref(ticks)):
        return None
    return ticks.value / 10_000_000


class _LastInput(ctypes.Structure):
    _fields_ = (("size", wintypes.UINT), ("ticks", wintypes.DWORD))


def idle_seconds() -> float | None:
    """多久沒碰滑鼠和鍵盤；問不到是 None。程式模擬的也算碰過，籠子裡的程式送不了。"""
    user32, kernel32 = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    user32.GetLastInputInfo.argtypes = (ctypes.POINTER(_LastInput),)
    user32.GetLastInputInfo.restype = wintypes.BOOL
    kernel32.GetTickCount.restype = wintypes.DWORD
    last = _LastInput(size=ctypes.sizeof(_LastInput))
    if not user32.GetLastInputInfo(ctypes.byref(last)):
        return None
    # 兩個都是 32 位元的毫秒數，49.7 天繞一圈
    return ((kernel32.GetTickCount() - last.ticks) & 0xFFFFFFFF) / 1000


class _SessionInfo(ctypes.Structure):
    """``WTSINFOEXW`` 開頭到 ``SessionFlags``；後面的用不到。"""

    _fields_ = (
        ("level", wintypes.DWORD),
        ("gap", wintypes.DWORD),
        ("session", wintypes.ULONG),
        ("state", ctypes.c_int),
        ("flags", wintypes.LONG),
    )


def session_state() -> tuple[int, int, int] | None:
    """這次登入的（版本、連線狀態、有沒有鎖），照 Windows 的數字；問不到是 None。"""
    wtsapi32 = ctypes.WinDLL("wtsapi32")
    wtsapi32.WTSQuerySessionInformationW.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.DWORD),
    )
    wtsapi32.WTSQuerySessionInformationW.restype = wintypes.BOOL
    wtsapi32.WTSFreeMemory.argtypes = (ctypes.c_void_p,)
    wtsapi32.WTSFreeMemory.restype = None
    found, size = ctypes.c_void_p(), wintypes.DWORD()
    if not wtsapi32.WTSQuerySessionInformationW(
        None, _THIS_SESSION, _SESSION_INFO_EX, ctypes.byref(found), ctypes.byref(size)
    ):
        return None
    try:
        if size.value < ctypes.sizeof(_SessionInfo):
            return None
        info = ctypes.cast(found, ctypes.POINTER(_SessionInfo)).contents
        return info.level, info.state, info.flags
    finally:
        wtsapi32.WTSFreeMemory(found)


def usual_desk_is_open() -> bool:
    """現在收鍵盤的是平常的桌面；輸入密碼、問系統管理員的那一層打不開，或名稱不同。"""
    user32 = ctypes.WinDLL("user32")
    user32.OpenInputDesktop.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    user32.GetUserObjectInformationW.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    )
    user32.GetUserObjectInformationW.restype = wintypes.BOOL
    user32.CloseDesktop.argtypes = (wintypes.HANDLE,)
    desk = user32.OpenInputDesktop(0, False, _DESKTOP_READOBJECTS)
    if not desk:
        return False
    try:
        name, needed = ctypes.create_unicode_buffer(64), wintypes.DWORD()
        size = ctypes.sizeof(name)
        done = user32.GetUserObjectInformationW(
            desk, _OBJECT_NAME, name, size, ctypes.byref(needed)
        )
        return bool(done) and name.value.casefold() == "default"
    finally:
        user32.CloseDesktop(desk)


def drive_type(anchor: str) -> str:
    """磁碟的種類。"""
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetDriveTypeW.argtypes = (wintypes.LPCWSTR,)
    kernel32.GetDriveTypeW.restype = wintypes.UINT
    return drive_kind_name(kernel32.GetDriveTypeW(anchor))


def drives_without_permissions() -> list[str]:
    """記不住權限的磁碟代號。網路磁碟不看：可能卡住，籠子也沒有那個網路的權利；光碟寫不進去。"""
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.SetThreadErrorMode.argtypes = (wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    kernel32.SetThreadErrorMode.restype = wintypes.BOOL
    # 空的讀卡機不跳 Windows 的錯誤框；只影響這條執行緒
    kernel32.SetThreadErrorMode(SEM_FAILCRITICALERRORS, None)
    found = []
    for drive in os.listdrives():
        with contextlib.suppress(OSError):
            if drive_type(drive) not in ("remote", "cdrom") and not keeps_permissions(drive):
                found.append(drive)
    return found


class RecycleBin:
    """丟到回收桶，一次一項。"""

    def send(self, path: str) -> str:
        """回傳 ``ok``、``aborted`` 或 ``failed``。"""
        if structure_size() != EXPECTED_STRUCTURE_SIZE:
            return "failed"
        try:
            buffer = ctypes.create_unicode_buffer(build_from_buffer(path))
        except ValueError:
            return "failed"
        operation = SHFILEOPSTRUCTW(
            hwnd=None,
            wFunc=FO_DELETE,
            pFrom=ctypes.cast(buffer, wintypes.LPCWSTR),
            pTo=None,
            fFlags=DELETE_FLAGS,
        )
        shell32 = ctypes.WinDLL("shell32")
        shell32.SHFileOperationW.argtypes = (ctypes.POINTER(SHFILEOPSTRUCTW),)
        shell32.SHFileOperationW.restype = ctypes.c_int
        code = shell32.SHFileOperationW(ctypes.byref(operation))
        return interpret_delete(code, operation.fAnyOperationsAborted)


def _load_dpi_libraries() -> tuple[Any | None, Any] | None:
    """縮放用的兩個系統程式庫；不是 Windows 時回 None，舊版 Windows 沒有 shcore。"""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.WinDLL("user32")
    except OSError:
        return None
    try:
        shcore = ctypes.WinDLL("shcore")
    except OSError:
        shcore = None
    return shcore, user32


def enable_dpi_awareness() -> bool:
    """告訴 Windows 小幫手會自己處理縮放，字才不會被當成圖片放大而變糊。

    要在建立任何視窗之前呼叫。做不到也只是字比較糊，不影響服務，所以不丟例外。
    """
    libraries = _load_dpi_libraries()
    if libraries is None:
        return False
    shcore, user32 = libraries
    if shcore is not None:
        try:
            shcore.SetProcessDpiAwareness(PROCESS_SYSTEM_DPI_AWARE)
        except (OSError, AttributeError):
            pass
        else:
            return True
    try:
        user32.SetProcessDPIAware()
    except (OSError, AttributeError):
        return False
    return True


def acquire_single_instance(name: str = _MUTEX_NAME) -> bool:
    """同一個帳號只能開一個小幫手。把 handle 留到行程結束。"""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    handle = kernel32.CreateMutexW(None, False, name)
    return bool(handle) and ctypes.get_last_error() != _ERROR_ALREADY_EXISTS


def _event_kernel32() -> Any:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateEventW.argtypes = (
        wintypes.LPVOID,
        wintypes.BOOL,
        wintypes.BOOL,
        wintypes.LPCWSTR,
    )
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.OpenEventW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    kernel32.OpenEventW.restype = wintypes.HANDLE
    kernel32.SetEvent.argtypes = (wintypes.HANDLE,)
    kernel32.SetEvent.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


def create_show_event(name: str = SHOW_EVENT_NAME) -> int | None:
    """第一個小幫手建立「叫出主視窗」的事件，handle 留到行程結束。

    已經有同名的事件就不是自己的（別的程式先建了），不用它：回 None，主視窗照舊顯示。
    """
    if sys.platform != "win32":
        return None
    kernel32 = _event_kernel32()
    # 自動重設：連續幾次通知只會叫出一次
    handle = kernel32.CreateEventW(None, False, False, name)
    if not handle:
        return None
    if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return int(handle)


def signal_show_event(name: str = SHOW_EVENT_NAME) -> bool:
    """第二個小幫手請第一個叫出主視窗；打不開事件（例如舊版在跑）回 False。"""
    if sys.platform != "win32":
        return False
    kernel32 = _event_kernel32()
    handle = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, name)
    if not handle:
        return False
    try:
        # 打開事件之後才讓出前景，第一個小幫手才能把主視窗帶到最前面
        user32 = ctypes.WinDLL("user32")
        user32.AllowSetForegroundWindow.argtypes = (wintypes.DWORD,)
        user32.AllowSetForegroundWindow.restype = wintypes.BOOL
        user32.AllowSetForegroundWindow(ASFW_ANY)
        return bool(kernel32.SetEvent(handle))
    finally:
        kernel32.CloseHandle(handle)


def consume_show_event(handle: int | None) -> bool:
    """有沒有人請小幫手叫出主視窗；不會等。"""
    if handle is None or sys.platform != "win32":
        return False
    kernel32 = _event_kernel32()
    return kernel32.WaitForSingleObject(handle, 0) == WAIT_OBJECT_0
