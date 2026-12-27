"""小幫手能叫的 Win32 函式與 DLL 是一份白名單（ADR-0353 PR 3b）.

能用 ctypes 的檔案（ADR-0312）：``winapi.py``；只管籠子資料夾與身分的 ``cage_api.py``（ADR-0353
PR 4b）；只開籠子程式的 ``cage_launch_api.py``、只找與結束它們的 ``cage_sweep_api.py``（PR 4c-2）。
每個檔各有一份名單：改權限、建身分的函式不會因此在 ``winapi.py`` 也能用。新的系統呼叫一定要改
名單，審查看得到。會改資料夾權限或系統設定的，舊版收不回：先想 ``STATE_FORMAT`` 要不要加一
（ADR-0358）。會往下傳的 ``SetSecurityInfo``、``SetNamedSecurityInfo`` 不能加：還沒核對過的連結
會一起被改到。

- DLL 只能用 ``ctypes.WinDLL("<名單上的名字>")`` 取得；``CDLL``、``windll``、``oledll``、
  ``LibraryLoader``、``ctypes.util`` 都不行。
- 函式只能寫成屬性存取；下標（``dll["X"]``、``dll[100]``）、``getattr``、``ctypes._*``、
  函式原型（``WINFUNCTYPE``）都不行。這是擋不小心的寫法，不是擋刻意繞過，審查照樣要看。
- 放 DLL 的變數上只能取名單上的函式（和 ``argtypes``、``restype``、``errcheck``）；
  其他大寫開頭的屬性要嘛是名單上的函式，要嘛是這個檔案自己宣告的結構欄位。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[2] / "ToukaLocal" / "touka_local"

ALLOWED_DLLS = frozenset(
    {"kernel32", "shell32", "user32", "shcore", "ole32", "advapi32", "wtsapi32"}
)
ALLOWED_FUNCTIONS = frozenset(
    {
        # ADR-0312 起
        "GetDriveTypeW",
        "SHFileOperationW",
        "SetProcessDpiAwareness",
        "SetProcessDPIAware",
        "CreateMutexW",
        "CreateEventW",
        "OpenEventW",
        "SetEvent",
        "WaitForSingleObject",
        "CloseHandle",
        "AllowSetForegroundWindow",
        # ADR-0353 PR 3b：只讀
        "SHGetKnownFolderPath",
        "CoTaskMemFree",
        "RegGetValueW",
        "ExpandEnvironmentStringsW",
        "GetNamedSecurityInfoW",
        "GetSecurityDescriptorControl",
        "GetAclInformation",
        "GetAce",
        "LocalFree",
        # ADR-0353 PR 4a：只讀（Touka 資料夾的權限、自己是誰、磁碟記不記得住權限）
        "ConvertSidToStringSidW",
        "GetCurrentProcess",
        "OpenProcessToken",
        "GetTokenInformation",
        "GetVolumeInformationW",
        # ADR-0353 PR 4e：看磁碟代號時空的讀卡機不跳錯誤框，只影響那條執行緒
        "SetThreadErrorMode",
        # ADR-0353 PR 4c-1：只讀（使用者環境變數的名稱，不讀值）
        "RegOpenKeyExW",
        "RegEnumValueW",
        "RegCloseKey",
        # ADR-0353 PR 4d：只讀（醒著的時間，睡眠不算）
        "QueryUnbiasedInterruptTime",
        # ADR-0353 PR 6b：只讀（多久沒碰滑鼠鍵盤、收鍵盤的是哪個桌面、這次登入有沒有鎖）
        "GetLastInputInfo",
        "GetTickCount",
        "OpenInputDesktop",
        "GetUserObjectInformationW",
        "CloseDesktop",
        "WTSQuerySessionInformationW",
        "WTSFreeMemory",
    }
)
CAGE_DLLS = frozenset({"kernel32", "advapi32", "userenv", "ntdll"})
CAGE_FUNCTIONS = frozenset(
    {
        "NtOpenFile",
        "RtlNtStatusToDosError",
        "CloseHandle",
        # ADR-0353 PR 4e：只讀（定期檢查從把手讀內容）
        "ReadFile",
        "GetFileInformationByHandle",
        "GetFileInformationByHandleEx",
        "GetFinalPathNameByHandleW",
        "GetKernelObjectSecurity",
        "SetKernelObjectSecurity",
        "ConvertStringSecurityDescriptorToSecurityDescriptorW",
        "ConvertSecurityDescriptorToStringSecurityDescriptorW",
        "ConvertSidToStringSidW",
        "FreeSid",
        "LocalFree",
        "CreateAppContainerProfile",
        "DeleteAppContainerProfile",
    }
)
LAUNCH_DLLS = frozenset({"kernel32", "advapi32", "user32", "firewallapi"})
LAUNCH_FUNCTIONS = frozenset(
    {
        "CloseHandle",
        "GetCurrentProcess",
        "GlobalMemoryStatusEx",
        "GetSystemWindowsDirectoryW",
        "QueryDosDeviceW",
        # 誰可以連回這台電腦自己：只讀名單
        "NetworkIsolationGetAppContainerConfig",
        "GetProcessHeap",
        "HeapFree",
        # Job
        "CreateJobObjectW",
        "SetInformationJobObject",
        "QueryInformationJobObject",
        "TerminateJobObject",
        "IsProcessInJob",
        # 管線
        "CreatePipe",
        "SetHandleInformation",
        "WriteFile",
        "ReadFile",
        "PeekNamedPipe",
        # 開程式：只有用降級的權杖這一種
        "InitializeProcThreadAttributeList",
        "UpdateProcThreadAttribute",
        "DeleteProcThreadAttributeList",
        "CreateProcessAsUserW",
        "ResumeThread",
        "GetExitCodeProcess",
        # 權杖與「碰得到什麼」
        "OpenProcessToken",
        "GetTokenInformation",
        "CreateRestrictedToken",
        "DuplicateTokenEx",
        "AccessCheck",
        # 桌面與 WinSta0
        "CreateDesktopExW",
        "OpenDesktopW",
        "OpenInputDesktop",
        "CloseDesktop",
        "OpenWindowStationW",
        "CloseWindowStation",
        "GetUserObjectSecurity",
        "SetUserObjectSecurity",
        # 這次登入用掉多少視窗資源：只讀總數
        "GetGuiResources",
        # 只改小幫手自己的錯誤處理設定，建籠子程式的那一刻傳給它（不改系統）
        "GetErrorMode",
        "SetErrorMode",
    }
)
SWEEP_DLLS = frozenset({"kernel32", "advapi32", "ntdll"})
SWEEP_FUNCTIONS = frozenset(
    {
        "CloseHandle",
        "GetCurrentProcessId",
        "ProcessIdToSessionId",
        "OpenProcess",
        "GetProcessTimes",
        "OpenProcessToken",
        "GetTokenInformation",
        "NtQuerySystemInformation",
        "NtOpenDirectoryObject",
        # 只有這個檔能結束 Job 以外的程序
        "TerminateProcess",
    }
)
# 檔案 →（DLL、函式）
ALLOWED = {
    "winapi.py": (ALLOWED_DLLS, ALLOWED_FUNCTIONS),
    "cage_api.py": (CAGE_DLLS, CAGE_FUNCTIONS),
    "cage_launch_api.py": (LAUNCH_DLLS, LAUNCH_FUNCTIONS),
    "cage_sweep_api.py": (SWEEP_DLLS, SWEEP_FUNCTIONS),
}
BANNED_CTYPES_ATTRIBUTES = frozenset(
    {
        "CDLL",
        "cdll",
        "windll",
        "oledll",
        "OleDLL",
        "pydll",
        "PyDLL",
        "LibraryLoader",
        "util",
        "WINFUNCTYPE",
        "CFUNCTYPE",
        "PYFUNCTYPE",
    }
)
_TYPE_MODULES = frozenset({"ctypes", "wintypes"})
# DLL 物件上能用的屬性：名單上的函式，加上設定函式原型的這幾個
_PROTOTYPE_ATTRIBUTES = frozenset({"argtypes", "restype", "errcheck"})
# 用名稱取函式的後門
_BANNED_DUNDERS = frozenset({"__getattr__", "__getattribute__", "__getitem__", "__dict__"})


def _makes_dll(value: ast.expr | None) -> bool:
    return isinstance(value, ast.Call) and _is_windll(value.func)


def _dll_names(tree: ast.AST) -> set[str]:
    """拿來放 DLL 的變數與屬性：指派、加型別的指派、``:=`` 拿到 ``ctypes.WinDLL(...)`` 的，
    用 DLL 名稱命名的（含 ``self.kernel32``），以及從這些換個名字（``k2 = kernel32``）的。
    這是擋不小心的寫法，不是擋刻意繞過。"""
    names = set(ALLOWED_DLLS | CAGE_DLLS | LAUNCH_DLLS | SWEEP_DLLS)
    while True:
        before = len(names)
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and _is_dll(node.value, names):
                names |= {name for t in node.targets if (name := _name_of(t))}
            elif (
                isinstance(node, (ast.AnnAssign, ast.NamedExpr))
                and node.value is not None
                and _is_dll(node.value, names)
                and (name := _name_of(node.target))
            ):
                names.add(name)
        if len(names) == before:
            return names


def _name_of(node: ast.expr) -> str | None:
    """變數的名稱，或屬性的最後一段（``self.kernel32`` 的 ``kernel32``）。"""
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else None


def _is_dll(node: ast.expr, dlls: set[str]) -> bool:
    """這個式子是一個 DLL：放 DLL 的變數或屬性、``ctypes.WinDLL(...)``、
    ``(k := ctypes.WinDLL(...))``。"""
    if isinstance(node, (ast.Name, ast.Attribute)):
        return _name_of(node) in dlls
    if isinstance(node, ast.NamedExpr):
        return _makes_dll(node.value)
    return _makes_dll(node)


def _declared_fields(tree: ast.AST) -> set[str]:
    """``_fields_ = (("名稱", 型別), ...)`` 裡宣告的結構欄位。"""
    fields: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign) or not any(
            isinstance(t, ast.Name) and t.id == "_fields_" for t in node.targets
        ):
            continue
        if isinstance(node.value, (ast.Tuple, ast.List)):
            for item in node.value.elts:
                if isinstance(item, (ast.Tuple, ast.List)) and item.elts:
                    first = item.elts[0]
                    if isinstance(first, ast.Constant) and isinstance(first.value, str):
                        fields.add(first.value)
    return fields


def problems_in(source: str, file: str = "winapi.py") -> list[str]:
    """這段原始碼違反 ``file`` 那份白名單的地方（行號：原因）。"""
    allowed_dlls, allowed = ALLOWED[file]
    tree = ast.parse(source)
    fields = _declared_fields(tree)
    dlls = _dll_names(tree)
    called = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    problems: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and _is_windll(node) and id(node) not in called:
            # ``load = ctypes.WinDLL`` 之後 ``load("msvcrt")`` 就看不出載入了哪個 DLL
            problems.append(f"{node.lineno}: ctypes.WinDLL 只能直接呼叫")
        elif isinstance(node, ast.Attribute):
            owner = node.value
            owner_name = owner.id if isinstance(owner, ast.Name) else None
            if node.attr in _BANNED_DUNDERS:
                problems.append(f"{node.lineno}: {node.attr}")
            elif _is_dll(owner, dlls) and node.attr not in allowed | _PROTOTYPE_ATTRIBUTES:
                problems.append(f"{node.lineno}: DLL.{node.attr}")
            elif owner_name == "ctypes" and (
                node.attr in BANNED_CTYPES_ATTRIBUTES or node.attr.startswith("_")
            ):
                problems.append(f"{node.lineno}: ctypes.{node.attr}")
            elif node.attr in {"WINFUNCTYPE", "CFUNCTYPE", "PYFUNCTYPE"} or (
                node.attr[:1].isupper()
                and owner_name not in _TYPE_MODULES
                and node.attr not in allowed
                and node.attr not in fields
            ):
                problems.append(f"{node.lineno}: {node.attr}")
        elif isinstance(node, ast.Name) and node.id in BANNED_CTYPES_ATTRIBUTES | {"getattr"}:
            problems.append(f"{node.lineno}: {node.id}")
        elif isinstance(node, ast.Subscript) and (
            _is_dll(node.value, dlls)
            or (isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str))
        ):
            problems.append(f"{node.lineno}: subscript")
        elif isinstance(node, ast.Call) and _is_windll(node.func):
            name = node.args[0] if node.args else None
            if not (isinstance(name, ast.Constant) and name.value in allowed_dlls):
                problems.append(f"{node.lineno}: WinDLL({ast.unparse(name) if name else ''})")
        elif isinstance(node, ast.ImportFrom) and node.module == "ctypes":
            for alias in node.names:
                if alias.name in BANNED_CTYPES_ATTRIBUTES or alias.name == "WinDLL":
                    problems.append(f"{node.lineno}: from ctypes import {alias.name}")
    return problems


def _is_windll(func: ast.expr) -> bool:
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "WinDLL"
        and isinstance(func.value, ast.Name)
        and func.value.id == "ctypes"
    )


@pytest.mark.parametrize("file", sorted(ALLOWED))
def test_only_listed_functions_and_dlls_are_used(file: str) -> None:
    assert problems_in((PACKAGE / file).read_text(encoding="utf-8"), file) == []


@pytest.mark.parametrize(
    ("file", "call"),
    [
        ("winapi.py", "kernel32.CreateFileW"),
        ("winapi.py", "advapi32.SetKernelObjectSecurity"),
        ("winapi.py", "ctypes.WinDLL('userenv')"),
        ("cage_api.py", "advapi32.SetSecurityInfo"),
        ("cage_api.py", "advapi32.SetNamedSecurityInfoW"),
        ("cage_api.py", "kernel32.CreateProcessW"),
        ("cage_api.py", "self.ntdll.NtDeleteFile"),
        ("winapi.py", "ctypes.WinDLL('ntdll')"),
        ("cage_api.py", "self.kernel32.WriteFile"),
        ("cage_api.py", "ctypes.WinDLL('user32')"),
        # 不用降級的權杖開程式、把程式叫到使用者的畫面、結束別的程序、切換畫面
        ("cage_launch_api.py", "self.kernel32.CreateProcessW"),
        ("cage_launch_api.py", "self.advapi32.CreateProcessWithTokenW"),
        ("cage_launch_api.py", "self.kernel32.TerminateProcess"),
        ("cage_launch_api.py", "self.kernel32.OpenProcess"),
        ("cage_launch_api.py", "self.user32.SwitchDesktop"),
        ("cage_launch_api.py", "self.user32.SetThreadDesktop"),
        ("cage_sweep_api.py", "self.kernel32.SetKernelObjectSecurity"),
        ("cage_sweep_api.py", "self.kernel32.ReadProcessMemory"),
        ("cage_sweep_api.py", "ctypes.WinDLL('user32')"),
    ],
)
def test_each_file_has_its_own_list(file: str, call: str) -> None:
    assert problems_in(f"x = {call}", file) != []


@pytest.mark.parametrize(
    "source",
    [
        "k = ctypes.WinDLL('kernel32')\nk.CreateProcessW(None)",
        "k = ctypes.WinDLL('ntdll')",
        "k = ctypes.WinDLL(name)",
        "k = ctypes.CDLL('kernel32')",
        "k = ctypes.windll.kernel32",
        "k = ctypes.WinDLL('kernel32')\nf = k['CreateProcessW']",
        "proto = ctypes.WINFUNCTYPE(ctypes.c_int)\nf = proto(('CreateProcessW', k))",
        "from ctypes import CDLL",
        "from ctypes import WinDLL",
        "loader = ctypes.LibraryLoader(ctypes.WinDLL)",
        "import ctypes.util\nctypes.util.find_library('c')",
        "k = ctypes.WinDLL('kernel32')\nf = getattr(k, 'CreateProcessW')",
        "k = ctypes.WinDLL('kernel32')\nf = k._lcreat",
        "k = ctypes.WinDLL('kernel32')\nf = k.lstrcpyW",
        "k = ctypes.WinDLL('kernel32')\nf = k.__getattr__('CreateProcessW')",
        "advapi32, kernel32 = _libraries()\nf = kernel32.lstrcpyW",
        "k = ctypes.WinDLL('kernel32')\nf = k[100]",
        "k = ctypes.WinDLL('kernel32')\nf = k[name]",
        "f = ctypes.WinDLL('kernel32')._lcreat",
        "k: Any = ctypes.WinDLL('kernel32')\nf = k.lstrcpyW",
        "f = (k := ctypes.WinDLL('kernel32')).lstrcpyW",
        "f = ctypes._CFuncPtr(('CreateProcessW', kernel32))",
        # 把載入器或 DLL 換個名字再用（pi 審 3b L1）
        "load = ctypes.WinDLL\nk = load('msvcrt')\nk.system(b'x')",
        "k2 = kernel32\nf = k2.lstrcpyW",
        "k = ctypes.WinDLL('kernel32')\nk2 = k\nf = k2._lcreat",
        # 放在物件上的（4b 審查）
        "self.kernel32 = kernel32\nf = self.kernel32._lcreat",
        "f = self._api.advapi32.lstrcpyW",
        "self.k: Any = ctypes.WinDLL('kernel32')\nf = self.k._lwrite",
    ],
)
def test_the_allowlist_catches_other_spellings(source: str) -> None:
    assert problems_in(source) != []


def test_structure_fields_and_type_names_are_fine() -> None:
    source = (
        "class _S(ctypes.Structure):\n"
        "    _fields_ = (('AceCount', wintypes.DWORD),)\n"
        "info = _S()\n"
        "n = info.AceCount\n"
        "t = wintypes.LPCWSTR\n"
        "k = ctypes.WinDLL('kernel32')\n"
        "k.GetDriveTypeW.restype = wintypes.UINT\n"
    )
    assert problems_in(source) == []
