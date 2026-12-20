"""建籠子與設資料夾權限的系統呼叫（ADR-0353 PR 4b）。

``winapi.py`` 以外唯一能用 ctypes 的檔案；能叫哪些函式是另一份白名單
（``tests/lint/test_touka_local_win32_allowlist.py``）。規則在 ``cage_folder.py``。
"""

from __future__ import annotations

import ctypes
import os
from contextlib import contextmanager
from ctypes import wintypes
from typing import TYPE_CHECKING, Any, Final

from touka_local.cage_folder import CHANGE, CHECK, HOLD, LOOK, READ
from touka_local.errors import InUse

if TYPE_CHECKING:
    from collections.abc import Iterator

READ_CONTROL: Final = 0x00020000
WRITE_DAC: Final = 0x00040000
FILE_READ_ATTRIBUTES: Final = 0x0080
# 檔案是讀內容，資料夾是列內容
FILE_READ_DATA: Final = 0x0001
SHARE_READ: Final = 1
SHARE_WRITE: Final = 2
SHARE_DELETE: Final = 4
_SHARE_ALL: Final = SHARE_READ | SHARE_WRITE | SHARE_DELETE
# 打開的是連結本身，不是它指到的東西
_ITSELF: Final = 0x00200000
# 一段一段讀的把手：少了這個選項或這個權利，讀的時候會錯誤 87（2026-12-20 實測）
_READ_IN_ORDER: Final = 0x00000020
SYNCHRONIZE: Final = 0x00100000
_LOOK: Final = READ_CONTROL | FILE_READ_ATTRIBUTES
# 打開方式 →（要求的權限、准別人同時做什麼、選項）。沒有一種要求寫內容
OPEN_MODES: Final = {
    # 只看編號與權限：不碰內容，別人拿著這個資料夾不放也不會讓它停在那裡等（主視窗會叫）
    LOOK: (_LOOK, _SHARE_ALL, _ITSELF),
    # 拿著根目錄：整段期間它和上層都改不了名
    HOLD: (_LOOK | FILE_READ_DATA, SHARE_READ | SHARE_WRITE, _ITSELF),
    # 核對：不准別人同時開著寫，有人先開著就會失敗
    CHECK: (_LOOK | FILE_READ_DATA, SHARE_READ | SHARE_DELETE, _ITSELF),
    CHANGE: (_LOOK | WRITE_DAC, _SHARE_ALL, _ITSELF),
    # 讀內容（定期檢查，ADR-0353 PR 4e）：籠子裡的程式還在跑，不擋它
    READ: (
        FILE_READ_ATTRIBUTES | FILE_READ_DATA | SYNCHRONIZE,
        _SHARE_ALL,
        _ITSELF | _READ_IN_ORDER,
    ),
}
_CASE_INSENSITIVE: Final = 0x40
_OWNER: Final = 0x00000001
_OWNER_AND_DACL: Final = _OWNER | 0x00000004
DACL_SECURITY_INFORMATION: Final = 0x00000004
_FILE_ATTRIBUTE_DIRECTORY: Final = 0x0010
_FILE_ATTRIBUTE_REPARSE_POINT: Final = 0x0400
_FILE_ATTRIBUTE_TAG_INFO: Final = 9
_SDDL_REVISION: Final = 1
# 代替轉不成文字的權限表：和哪一張都不相同，也看不出給了誰
_UNREADABLE_TABLE: Final = "D:(?)"
_ERROR_SHARING_VIOLATION: Final = 32
# 正在刪、但還有人開著：換成一般的錯誤碼會變成「拒絕存取」，和真的沒權限分不出來
_DELETE_PENDING: Final = 0xC0000056
# 檔案時間從 1601 年起算，一格 100 奈秒
_FILETIME_AT_1970: Final = 116_444_736_000_000_000
_LONG_PREFIX: Final = "\\\\?\\"
_NT_PREFIX: Final = "\\??\\"
_MAX_NAME_BYTES: Final = 0xFFFE
_ERROR_NAME_TOO_LONG: Final = 206
_MAX_PATH_CHARS: Final = 32_768
_HRESULT_MASK: Final = 0xFFFFFFFF
# 沒有這個身分：檔案、路徑、元素找不到
_IDENTITY_ABSENT: Final = frozenset({0x80070002, 0x80070003, 0x80070490})


class _FileInformation(ctypes.Structure):
    _fields_ = (
        ("dwFileAttributes", wintypes.DWORD),
        ("ftCreationTime", wintypes.FILETIME),
        ("ftLastAccessTime", wintypes.FILETIME),
        ("ftLastWriteTime", wintypes.FILETIME),
        ("dwVolumeSerialNumber", wintypes.DWORD),
        ("nFileSizeHigh", wintypes.DWORD),
        ("nFileSizeLow", wintypes.DWORD),
        ("nNumberOfLinks", wintypes.DWORD),
        ("nFileIndexHigh", wintypes.DWORD),
        ("nFileIndexLow", wintypes.DWORD),
    )


class _TagInformation(ctypes.Structure):
    _fields_ = (("dwFileAttributes", wintypes.DWORD), ("dwReparseTag", wintypes.DWORD))


class _UnicodeString(ctypes.Structure):
    _fields_ = (
        ("Length", wintypes.USHORT),
        ("MaximumLength", wintypes.USHORT),
        ("Buffer", wintypes.LPWSTR),
    )


class _ObjectAttributes(ctypes.Structure):
    _fields_ = (
        ("Length", wintypes.ULONG),
        ("RootDirectory", wintypes.HANDLE),
        ("ObjectName", ctypes.POINTER(_UnicodeString)),
        ("Attributes", wintypes.ULONG),
        ("SecurityDescriptor", ctypes.c_void_p),
        ("SecurityQualityOfService", ctypes.c_void_p),
    )


def check(ok: object, what: str) -> None:
    """系統呼叫回報失敗就丟 ``OSError``，帶它的錯誤碼。"""
    if not ok:
        raise OSError(ctypes.get_last_error(), what)


def declare(function: Any, result: Any, *arguments: Any) -> None:
    """宣告一個系統呼叫的型別。"""
    function.argtypes, function.restype = arguments, result


class WindowsCageApi:
    """``cage_folder.CageApi`` 的實作。"""

    def __init__(self) -> None:
        """載入程式庫、宣告每個函式的型別。"""
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        text, flag, handle, number = (
            wintypes.LPCWSTR,
            wintypes.BOOL,
            wintypes.HANDLE,
            wintypes.DWORD,
        )
        block, out = ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
        ntdll = ctypes.WinDLL("ntdll")
        declare(ntdll.NtOpenFile, ctypes.c_long, block, number, block, block, number, number)
        declare(ntdll.RtlNtStatusToDosError, number, ctypes.c_long)
        declare(kernel32.CloseHandle, flag, handle)
        declare(kernel32.LocalFree, block, block)
        declare(kernel32.ReadFile, flag, handle, block, number, block, block)
        declare(kernel32.GetFileInformationByHandle, flag, handle, block)
        declare(kernel32.GetFileInformationByHandleEx, flag, handle, ctypes.c_int, block, number)
        declare(kernel32.GetFinalPathNameByHandleW, number, handle, wintypes.LPWSTR, number, number)
        declare(advapi32.GetKernelObjectSecurity, flag, handle, number, block, number, block)
        declare(advapi32.SetKernelObjectSecurity, flag, handle, number, block)
        from_text = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
        declare(from_text, flag, text, number, out, block)
        to_text = advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW
        declare(to_text, flag, block, number, number, out, block)
        declare(advapi32.ConvertSidToStringSidW, flag, block, out)
        declare(advapi32.FreeSid, block, block)
        self.ntdll: Any = ntdll
        self.kernel32: Any = kernel32
        self.advapi32: Any = advapi32

    # --- 身分 ---

    def create_identity(self, name: str) -> str:
        """建 AppContainer 身分，回傳識別碼；已經有同名的就失敗，不沿用。"""
        userenv, advapi32 = ctypes.WinDLL("userenv"), self.advapi32
        sid, text = ctypes.c_void_p(), ctypes.c_void_p()
        place, words = ctypes.POINTER(ctypes.c_void_p), wintypes.LPCWSTR
        create = userenv.CreateAppContainerProfile
        declare(create, ctypes.c_long, words, words, words, ctypes.c_void_p, wintypes.DWORD, place)
        code = create(name, name, "Touka local helper", None, 0, ctypes.byref(sid))
        if code != 0:
            raise OSError(code & _HRESULT_MASK, name)
        try:
            check(advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)), name)
            return self._take_text(text)
        finally:
            advapi32.FreeSid(sid)

    def delete_identity(self, name: str) -> None:
        """刪身分，連同 Windows 替它建的資料夾與登錄；本來就沒有也算好了。"""
        userenv = ctypes.WinDLL("userenv")
        declare(userenv.DeleteAppContainerProfile, ctypes.c_long, wintypes.LPCWSTR)
        code = userenv.DeleteAppContainerProfile(name) & _HRESULT_MASK
        if code != 0 and code not in _IDENTITY_ABSENT:
            raise OSError(code, name)

    # --- 一項 ---

    @contextmanager
    def open_item(self, path: str, how: str) -> Iterator[WindowsItem]:
        """打開一項，不跟隨連結；別人占著丟 ``InUse``。

        不用 ``CreateFileW``：它一定會多要一個「等候」的權利。籠子建東西時可以不把使用者寫進權限表，
        擁有者這時只剩看權限與改權限，多要的那一個就會讓它打不開、整理不到。
        """
        kernel32, ntdll = self.kernel32, self.ntdll
        access, share, options = OPEN_MODES[how]
        size = len((_NT_PREFIX + path).encode("utf-16-le", "surrogatepass"))
        if size > _MAX_NAME_BYTES:
            raise ctypes.WinError(_ERROR_NAME_TOO_LONG)
        name = _UnicodeString(size, size, _NT_PREFIX + path)
        wanted = _ObjectAttributes(
            ctypes.sizeof(_ObjectAttributes), None, ctypes.pointer(name), _CASE_INSENSITIVE
        )
        handle, outcome = wintypes.HANDLE(), (ctypes.c_void_p * 2)()
        status = ntdll.NtOpenFile(
            ctypes.byref(handle), access, ctypes.byref(wanted), outcome, share, options
        )
        if status & _HRESULT_MASK == _DELETE_PENDING:
            raise FileNotFoundError(path)
        if status < 0:
            code = ntdll.RtlNtStatusToDosError(status)
            raise InUse(code, path) if code == _ERROR_SHARING_VIOLATION else ctypes.WinError(code)
        try:
            yield WindowsItem(self, handle.value or 0)
        finally:
            kernel32.CloseHandle(handle)

    def children(self, path: str) -> list[str]:
        """資料夾裡的名稱。加了前綴，超長的路徑、結尾是點的名稱都照原樣。"""
        with os.scandir(_LONG_PREFIX + path) as found:
            # 只留名稱：每一項都帶著完整路徑的話，籠子做得出讓記憶體撐爆的資料夾
            return [child.name for child in found]

    # --- 權限的文字 ---

    def canonical(self, text: str) -> str:
        """轉成二進位再轉回來，就是讀出來時會看到的寫法。"""
        descriptor = self.descriptor(text)
        try:
            return self.text_of(descriptor)
        finally:
            self.free(descriptor)

    def descriptor(self, text: str) -> ctypes.c_void_p:
        """SDDL 轉成二進位；用完要 ``free``。"""
        advapi32, out = self.advapi32, ctypes.c_void_p()
        convert = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
        check(convert(text, _SDDL_REVISION, ctypes.byref(out), None), "sddl")
        return out

    def text_of(self, descriptor: Any, what: int = _OWNER_AND_DACL) -> str:
        """二進位轉成 SDDL：擁有者與權限表。"""
        advapi32, out = self.advapi32, ctypes.c_void_p()
        convert = advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW
        check(convert(descriptor, _SDDL_REVISION, what, ctypes.byref(out), None), "sddl")
        return self._take_text(out)

    def free(self, block: ctypes.c_void_p) -> None:
        """放掉系統給的記憶體。"""
        kernel32 = self.kernel32
        kernel32.LocalFree(block)

    def _take_text(self, block: ctypes.c_void_p) -> str:
        try:
            return ctypes.wstring_at(block.value or 0)
        finally:
            self.free(block)


class WindowsItem:
    """``cage_folder.Item`` 的實作：都從把手讀，不再用路徑。"""

    def __init__(self, api: WindowsCageApi, handle: int) -> None:
        """讀種類、編號與最終路徑。"""
        self._api = api
        self._handle = handle
        kernel32, found, tag = api.kernel32, self._information(), _TagInformation()
        self.is_dir = bool(found.dwFileAttributes & _FILE_ATTRIBUTE_DIRECTORY)
        self.volume = int(found.dwVolumeSerialNumber)
        self.file = int(found.nFileIndexHigh) << 32 | int(found.nFileIndexLow)
        self.size = int(found.nFileSizeHigh) << 32 | int(found.nFileSizeLow)
        written = found.ftLastWriteTime
        ticks = int(written.dwHighDateTime) << 32 | int(written.dwLowDateTime)
        self.mtime_ns = (ticks - _FILETIME_AT_1970) * 100
        if found.dwFileAttributes & _FILE_ATTRIBUTE_REPARSE_POINT:
            read_tag = kernel32.GetFileInformationByHandleEx
            size = ctypes.sizeof(tag)
            check(read_tag(handle, _FILE_ATTRIBUTE_TAG_INFO, ctypes.byref(tag), size), "tag")
        self.tag = int(tag.dwReparseTag)
        buffer = ctypes.create_unicode_buffer(_MAX_PATH_CHARS)
        length = kernel32.GetFinalPathNameByHandleW(handle, buffer, _MAX_PATH_CHARS, 0)
        check(0 < length < _MAX_PATH_CHARS, "final path")
        self.final = buffer.value.removeprefix(_LONG_PREFIX)

    def _information(self) -> _FileInformation:
        kernel32, found = self._api.kernel32, _FileInformation()
        done = kernel32.GetFileInformationByHandle(self._handle, ctypes.byref(found))
        check(done, "information")
        return found

    def read(self, count: int) -> bytes:
        """接著讀下一段。"""
        kernel32, buffer = self._api.kernel32, ctypes.create_string_buffer(count)
        got = wintypes.DWORD()
        check(kernel32.ReadFile(self._handle, buffer, count, ctypes.byref(got), None), "read")
        return buffer.raw[: got.value]

    def links(self) -> int:
        """現在的硬連結數。"""
        return int(self._information().nNumberOfLinks)

    def permissions(self) -> str:
        """擁有者與權限表。"""
        advapi32, needed = self._api.advapi32, wintypes.DWORD()
        # 權限表最大 64 KiB，加上前面的固定欄位與擁有者
        for size in (4096, 66_000):
            buffer = ctypes.create_string_buffer(size)
            if advapi32.GetKernelObjectSecurity(
                self._handle, _OWNER_AND_DACL, buffer, size, ctypes.byref(needed)
            ):
                try:
                    return self._api.text_of(buffer)
                except OSError:
                    # 籠子放得進 Windows 收、卻轉不成文字的項目：擁有者照樣讀得到，才整理得了
                    return self._api.text_of(buffer, _OWNER) + _UNREADABLE_TABLE
        raise OSError(ctypes.get_last_error(), "permissions")

    def set_permissions(self, text: str) -> None:
        """換掉權限表。只動這一項、只動權限表：擁有者與完整性標籤不變，也不往下傳。"""
        advapi32 = self._api.advapi32
        # AR：要求留下「自動沿用」的標記，不然讀回來會少 AI，之後新建的檔也不一樣
        descriptor = self._api.descriptor(text.replace("AI(", "ARAI(", 1))
        try:
            done = advapi32.SetKernelObjectSecurity(
                self._handle, DACL_SECURITY_INFORMATION, descriptor
            )
            check(done, "set permissions")
        finally:
            self._api.free(descriptor)
