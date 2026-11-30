"""本機小幫手的能力邊界（ADR-0312）。

小幫手跑在容器外、直接碰使用者的真實檔案，所以用允許清單限制它能用的模組：
沒有列在這裡的一律不能匯入，也就沒有執行程式、開網路入口的管道。

這是擋開發時不小心加進能力的檢查，不是沙箱；刻意繞過的寫法要靠審查擋。

Tcl 直譯器（``.tk``）一律不准碰，只有一個窄例外（ADR-0338）：``touka_local/tray.py`` 可以直接寫
``self._root.tk.call("tk", "systray"|"sysnotify", ...)``，指令、子指令與選項名稱都要是字面值，
按鈕只能接 ``_checked(self._root.register(self._left|self._right))``：``Tray`` 類別裡沒有裝飾器、
沒被換掉的那兩個方法，執行時再核對指令名稱。用 tkinter 其他方法變相繞過，一樣靠審查擋。
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2] / "ToukaLocal"
# 只有這一個檔能叫系統匣與通知（ADR-0338）；比完整路徑，子資料夾裡同名的檔不算
TRAY_FILE = ROOT / "touka_local" / "tray.py"
TCL_OWNER = "self._root"
SYSTRAY_ACTIONS = frozenset({"create", "configure", "destroy"})
SYSTRAY_OPTIONS = frozenset({"-image", "-text", "-button1", "-button3"})
# systray.tcl 用 uplevel #0 執行這兩個值：給字串就是執行腳本
SYSTRAY_SCRIPTS = frozenset({"-button1", "-button3"})
TRAY_CLASS = "Tray"
BUTTON_METHODS = frozenset({"_left", "_right"})
# tray.py 裡核對指令名稱的函式：名稱不是「數字＋_left／_right」就不交給 Tk
COMMAND_CHECK = "_checked"
# tkinter 用函式的 __name__ 組 Tcl 指令名稱：改得了名字、換得掉 register，就能把腳本塞進按鈕
NAME_FIELDS = frozenset({"__name__", "__qualname__"})
RENAME_ATTRIBUTES = NAME_FIELDS | {"register", "_register"}
WINDOWS_ONLY_FILE = "winapi.py"
WINDOWS_ONLY_MODULES = frozenset({"ctypes"})

ALLOWED_MODULES = frozenset(
    {
        "__future__",
        "argparse",
        "base64",
        "collections",
        "contextlib",
        "ctypes",
        "dataclasses",
        "hashlib",
        "hmac",
        "http",
        "json",
        "logging",
        "math",
        "ntpath",
        "os",
        "pathlib",
        "re",
        "secrets",
        "stat",
        "sys",
        "threading",
        "time",
        "tkinter",
        "touka_local",
        "typing",
        "unicodedata",
        "urllib",
    }
)
ALLOWED_SUBMODULES = frozenset(
    {
        "collections.abc",
        "ctypes.wintypes",
        "http.client",
        "logging.handlers",
        "tkinter.filedialog",
        # 只用來換字型與量字高（螢幕縮放），不會執行任何東西
        "tkinter.font",
        "tkinter.messagebox",
        "tkinter.ttk",
        "urllib.error",
        "urllib.request",
    }
)
PACKAGES_WITH_SUBMODULES = frozenset(name.split(".", 1)[0] for name in ALLOWED_SUBMODULES)
OWN_PACKAGE = "touka_local"
NO_ALIAS_MODULES = frozenset({"os", "ctypes"})
BANNED_OS_ATTRIBUTES = frozenset({"system", "popen", "startfile", "replace", "open"})
BANNED_OS_PREFIXES = ("exec", "spawn")
BANNED_NAMES = frozenset(
    {
        "eval",
        "exec",
        "__import__",
        "importlib",
        "getattr",
        "setattr",
        "delattr",
        "vars",
        "globals",
        "locals",
        "compile",
        "__builtins__",
        # 函式名稱可以是任意字串
        "NewType",
    }
)
# 任何物件上都不行，換個變數名就看不出來了。.tk 能拿到 Tcl 直譯器
# tkinter.font.Font 把 Tcl 直譯器存成 _call、_tk，名字剛好避開 call、tk
BANNED_ATTRIBUTES = frozenset(
    {
        "eval",
        "call",
        "tk",
        "_call",
        "_tk",
        "system",
        "popen",
        "startfile",
        "os",
        "modules",
        "__dict__",
        "socket",
        # 用字串拿屬性或回頭找模組，名單就看不到了
        "__getattribute__",
        "__globals__",
        "__class__",
        "__subclasses__",
        "__bases__",
        "__mro__",
        "NewType",
    }
)
# 啟動程式的那些函式（sys.executable 這種名字不算）
PROCESS_STARTERS = re.compile(r"(exec|spawn)[lv]p?e?")
# 只有這兩個檔案能寫檔
WRITE_FILES = frozenset({"fsops.py", "install.py"})
WRITE_ATTRIBUTES = frozenset({"write_text", "write_bytes"})
WRITE_MODE_LETTERS = frozenset("wax+")
# 這幾個方法在這個位置的引數傳字串時，tkinter 會把它當 Tcl 腳本
TK_CALLBACK_METHODS = {
    "bind": 1,
    "after": 1,
    "protocol": 1,
    "bind_all": 1,
    "bind_class": 2,
    "tag_bind": 2,
}


def _sources() -> list[Path]:
    return sorted(path for path in ROOT.rglob("*.py") if "__pycache__" not in path.parts)


def _is_banned_os_name(name: str) -> bool:
    return name in BANNED_OS_ATTRIBUTES or name.startswith(BANNED_OS_PREFIXES)


def _imported_modules(node: ast.Import | ast.ImportFrom) -> list[str]:
    """這個匯入實際載入的模組。``from 套件 import 子模組`` 算到子模組。"""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    module = node.module or ""
    if module in PACKAGES_WITH_SUBMODULES:
        return [f"{module}.{alias.name}" for alias in node.names]
    return [module]


def _check_module(path: Path, line: int, name: str) -> list[str]:
    top = name.split(".", 1)[0]
    where = f"{path.name}:{line}"
    if top not in ALLOWED_MODULES:
        return [f"{where} 不在允許清單：{name}"]
    problems: list[str] = []
    if name != top and top != OWN_PACKAGE and name not in ALLOWED_SUBMODULES:
        problems.append(f"{where} 不在允許清單：{name}")
    if top in WINDOWS_ONLY_MODULES and path.name != WINDOWS_ONLY_FILE:
        problems.append(f"{where} {top} 只能在 {WINDOWS_ONLY_FILE}")
    return problems


def _alias_violations(path: Path, node: ast.Import | ast.ImportFrom) -> list[str]:
    where = f"{path.name}:{node.lineno}"
    problems: list[str] = []
    for alias in node.names:
        if alias.name == "*":
            problems.append(f"{where} 不能用星號匯入")
        if isinstance(node, ast.Import):
            if alias.asname and alias.name.split(".", 1)[0] in NO_ALIAS_MODULES:
                problems.append(f"{where} 不能幫 {alias.name} 取別名")
            continue
        module = node.module or ""
        if module == "os" and _is_banned_os_name(alias.name):
            problems.append(f"{where} 不能匯入 os.{alias.name}")
        if module.split(".", 1)[0] == OWN_PACKAGE and alias.name in WINDOWS_ONLY_MODULES:
            problems.append(f"{where} 不能經由小幫手的模組拿到 {alias.name}")
    return problems


def _import_violations(path: Path, node: ast.AST) -> list[str]:
    if not isinstance(node, ast.Import | ast.ImportFrom):
        return []
    if isinstance(node, ast.ImportFrom) and node.level:
        return [f"{path.name}:{node.lineno} 相對匯入"]
    problems = _alias_violations(path, node)
    for name in _imported_modules(node):
        problems += _check_module(path, node.lineno, name)
    return problems


@dataclass(frozen=True)
class _Usage:
    """哪些節點是被直接呼叫的、哪些是屬性的擁有者。"""

    called: frozenset[int]
    owners: frozenset[int]


def _usage_of(tree: ast.AST) -> _Usage:
    nodes = list(ast.walk(tree))
    return _Usage(
        called=frozenset(id(node.func) for node in nodes if isinstance(node, ast.Call)),
        owners=frozenset(id(node.value) for node in nodes if isinstance(node, ast.Attribute)),
    )


def _is_text(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _name_violations(path: Path, node: ast.Name, usage: _Usage) -> list[str]:
    where = f"{path.name}:{node.lineno}"
    if node.id in BANNED_NAMES:
        return [f"{where} 不能使用 {node.id}"]
    if node.id in NAME_FIELDS and isinstance(node.ctx, ast.Store | ast.Del):
        return [f"{where} 不能改 {node.id}"]
    if node.id == "open" and path.name not in WRITE_FILES:
        return [f"{where} 不能用 open 寫檔"]
    if node.id in NO_ALIAS_MODULES and id(node) not in usage.owners:
        return [f"{where} 不能把 {node.id} 模組傳來傳去"]
    return []


def _attribute_violations(path: Path, node: ast.Attribute, usage: _Usage) -> list[str]:
    where = f"{path.name}:{node.lineno}"
    attribute = node.attr
    owner = node.value
    if isinstance(owner, ast.Name) and owner.id == "os" and _is_banned_os_name(attribute):
        return [f"{where} 不能使用 os.{attribute}"]
    if attribute in RENAME_ATTRIBUTES and isinstance(node.ctx, ast.Store | ast.Del):
        return [f"{where} 不能改 .{attribute}"]
    if attribute in BANNED_ATTRIBUTES or PROCESS_STARTERS.fullmatch(attribute):
        return [f"{where} 不能使用 .{attribute}"]
    if attribute == "ctypes" and path.name != WINDOWS_ONLY_FILE:
        return [f"{where} ctypes 只能在 {WINDOWS_ONLY_FILE}"]
    if attribute in WRITE_ATTRIBUTES and path.name not in WRITE_FILES:
        return [f"{where} 只有 {sorted(WRITE_FILES)} 能寫檔"]
    if attribute == "replace" and id(node) not in usage.called:
        return [f"{where} 不能把 .replace 存起來用"]
    return []


def _is_overwriting_replace(node: ast.Call) -> bool:
    """``Path.replace`` 會覆蓋目的地；``str.replace`` 至少要兩個引數，也不會掛在 Path 上。"""
    function = node.func
    if not isinstance(function, ast.Attribute) or function.attr != "replace":
        return False
    owner = function.value
    on_path_class = (isinstance(owner, ast.Name) and owner.id == "Path") or (
        isinstance(owner, ast.Attribute) and owner.attr == "Path"
    )
    return on_path_class or len(node.args) + len(node.keywords) == 1


def _opens_for_writing(path: Path, node: ast.Call) -> bool:
    function = node.func
    if path.name in WRITE_FILES or not isinstance(function, ast.Attribute):
        return False
    if function.attr != "open":
        return False
    mode = next((k.value for k in node.keywords if k.arg == "mode"), None)
    if node.args:
        mode = node.args[0]
    return mode is not None and _is_text(mode) and bool(WRITE_MODE_LETTERS & set(mode.value))


def _passes_tcl_script(node: ast.Call) -> bool:
    # command、validatecommand、postcommand 這類選項給字串都會被當腳本
    if any(
        (keyword.arg or "").endswith("command") and _is_text(keyword.value)
        for keyword in node.keywords
    ):
        return True
    function = node.func
    if not isinstance(function, ast.Attribute) or function.attr not in TK_CALLBACK_METHODS:
        return False
    position = TK_CALLBACK_METHODS[function.attr]
    return any(_is_text(argument) for argument in node.args[position : position + 1])


def _extends_the_tray(node: ast.ClassDef) -> bool:
    return any(ast.unparse(base).split(".")[-1] == TRAY_CLASS for base in node.bases)


def _call_violations(path: Path, node: ast.Call) -> list[str]:
    where = f"{path.name}:{node.lineno}"
    if _is_overwriting_replace(node):
        return [f"{where} 不能用會覆蓋目的地的 .replace()"]
    if _opens_for_writing(path, node):
        return [f"{where} 只有 {sorted(WRITE_FILES)} 能寫檔"]
    if _passes_tcl_script(node):
        return [f"{where} 不能把字串當 Tcl 腳本傳給 tkinter"]
    return []


def _other_violations(path: Path, node: ast.AST) -> list[str]:
    where = f"{path.name}:{getattr(node, 'lineno', 0)}"
    if isinstance(node, ast.Constant) and node.value in NAME_FIELDS:
        return [f"{where} 不能用字串指到 {node.value}"]
    if isinstance(node, ast.ClassDef) and _extends_the_tray(node):
        return [f"{where} 不能繼承 {TRAY_CLASS}：子類別換得掉按鈕"]
    return []


def _is_tcl_call(node: ast.AST) -> bool:
    """``self._root.tk.call(...)``，直接呼叫、沒存起來。"""
    if not isinstance(node, ast.Call):
        return False
    function = node.func
    return (
        isinstance(function, ast.Attribute)
        and function.attr == "call"
        and isinstance(function.value, ast.Attribute)
        and function.value.attr == "tk"
        and ast.unparse(function.value.value) == TCL_OWNER
    )


def _rebound_names(tree: ast.AST) -> set[str]:
    """檔內任何地方被重新指定或刪掉的名字（屬性或變數）。"""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store | ast.Del):
            names.add(node.attr)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store | ast.Del):
            names.add(node.id)
    return names


def _button_methods(tree: ast.AST) -> frozenset[str]:
    """``Tray`` 裡只定義一次、沒有裝飾器、之後沒被換掉的 ``_left``／``_right``。"""
    defs = [
        item
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef) and node.name == TRAY_CLASS
        for item in node.body
        if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef) and item.name in BUTTON_METHODS
    ]
    names = [item.name for item in defs]
    good = {
        item.name
        for item in defs
        if isinstance(item, ast.FunctionDef)
        and not item.decorator_list
        and names.count(item.name) == 1
    }
    return frozenset(good - _rebound_names(tree))


def _is_registered_method(value: ast.expr, methods: frozenset[str]) -> bool:
    """``_checked(self._root.register(self._left))``：執行時再核對一次名稱。"""
    if not isinstance(value, ast.Call) or value.keywords or len(value.args) != 1:
        return False
    if not isinstance(value.func, ast.Name) or value.func.id != COMMAND_CHECK:
        return False
    register = value.args[0]
    if not isinstance(register, ast.Call) or register.keywords or len(register.args) != 1:
        return False
    method = register.args[0]
    return (
        ast.unparse(register.func) == f"{TCL_OWNER}.register"
        and isinstance(method, ast.Attribute)
        and isinstance(method.value, ast.Name)
        and method.value.id == "self"
        and method.attr in methods
    )


def _systray_problem(action: str, options: list[ast.expr], methods: frozenset[str]) -> str | None:
    if action == "destroy":
        return "systray destroy 不收選項" if options else None
    if len(options) % 2:
        return "systray 的選項和值要成對"
    for option, value in zip(options[::2], options[1::2], strict=True):
        if not _is_text(option) or option.value not in SYSTRAY_OPTIONS:
            return f"systray 只准 {sorted(SYSTRAY_OPTIONS)}"
        if option.value in SYSTRAY_SCRIPTS and not _is_registered_method(value, methods):
            return f"按鈕只能接 {COMMAND_CHECK}({TCL_OWNER}.register(self._left|self._right))"
    return None


def _tcl_problem(node: ast.Call, methods: frozenset[str]) -> str | None:
    if node.keywords or any(isinstance(argument, ast.Starred) for argument in node.args):
        return "Tcl 呼叫不能用 * 或 ** 傳參數"
    words = [argument.value if _is_text(argument) else None for argument in node.args[:3]]
    if words[:1] != ["tk"] or len(words) < 2:
        return "Tcl 呼叫的第一個參數要是字面的 tk"
    if words[1] == "sysnotify":
        return None if len(node.args) == 4 else "sysnotify 只收標題與內容"
    if words[1] != "systray" or len(words) < 3 or words[2] not in SYSTRAY_ACTIONS:
        return f"只准 tk sysnotify 與 tk systray {sorted(SYSTRAY_ACTIONS)}"
    return _systray_problem(str(words[2]), node.args[3:], methods)


def _tray_tcl_calls(path: Path, tree: ast.AST) -> tuple[frozenset[int], list[str]]:
    """系統匣檔案裡准用的 ``.tk``／``.call`` 節點，以及這些呼叫的違規。"""
    if path != TRAY_FILE:
        return frozenset(), []
    methods = _button_methods(tree)
    allowed: set[int] = set()
    problems: list[str] = []
    for node in ast.walk(tree):
        if not _is_tcl_call(node):
            continue
        allowed |= {id(node.func), id(node.func.value)}
        problem = _tcl_problem(node, methods)
        if problem is not None:
            problems.append(f"{path.name}:{node.lineno} {problem}")
    return frozenset(allowed), problems


def violations_in(path: Path, source: str) -> list[str]:
    """掃一個檔案，回傳違規清單。"""
    tree = ast.parse(source)
    usage = _usage_of(tree)
    tcl_allowed, problems = _tray_tcl_calls(path, tree)
    for node in ast.walk(tree):
        problems += _import_violations(path, node)
        if isinstance(node, ast.Name):
            problems += _name_violations(path, node, usage)
        elif isinstance(node, ast.Attribute) and id(node) not in tcl_allowed:
            problems += _attribute_violations(path, node, usage)
        elif isinstance(node, ast.Call):
            problems += _call_violations(path, node)
        problems += _other_violations(path, node)
    return problems


def test_helper_sources_exist() -> None:
    assert (ROOT / "touka_local" / "winapi.py").is_file()
    assert len(_sources()) >= 10


def test_helper_stays_inside_its_boundary() -> None:
    problems: list[str] = []
    for path in _sources():
        problems += violations_in(path, path.read_text(encoding="utf-8"))
    assert problems == []


def test_helper_does_not_import_touka_itself() -> None:
    for path in _sources():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".", 1)[0] != "src", path.name


@pytest.mark.parametrize(
    "source",
    [
        "import subprocess",
        "import socket",
        "import http.server",
        "from http import server",
        "import multiprocessing",
        "import webbrowser",
        "import shutil",
        "import importlib",
        "import ctypes",
        "from ctypes import windll",
        "import msvcrt",
        "import os\nos.system('x')",
        "import os\nos.popen('x')",
        "import os\nos.startfile('x')",
        "import os\nos.execv('x', [])",
        "import os\nos.spawnl(0, 'x')",
        "import os\nos.replace('a', 'b')",
        "import logging.config",
        "import tkinter.tix",
        "import ctypes.util",
        "from tkinter import Tcl",
        "from logging import config",
        "from os import *",
        "from json import *",
        "import os as o",
        "import ctypes as c",
        "foo.eval('x')",
        "foo.bar.call('x')",
        "from pathlib import Path\nPath('a').replace('b')",
        "x.replace(target='b')",
        "from touka_local.winapi import ctypes",
        "from touka_local import winapi\nwinapi.ctypes.WinDLL('kernel32')",
        "import os\no = os\no.system('x')",
        "import os\nhandler(os)",
        "foo.execv('x', [])",
        "foo.spawnl(0, 'x')",
        "import pathlib\npathlib.os.system('x')",
        "import sys\nsys.modules['os'].system('x')",
        "import os\nvars(os)['system']('x')",
        "x.__dict__",
        "import logging.handlers\nlogging.handlers.socket.socket()",
        "root.tk.evalfile('x')",
        "w.bind('<Map>', 'exec x')",
        "ttk.Button(command='exec x')",
        "root.after(1, 'exec x')",
        "from pathlib import Path\nPath.replace(a, 'b')",
        "f = p.replace\nf('b')",
        "p.write_text('x')",
        "p.write_bytes(b'x')",
        "open('x', 'w')",
        "p.open('w')",
        "p.open(mode='w')",
        "import pathlib\npathlib.Path.replace(a, 'b')",
        "import os\nos.open('x', 1)",
        "from os import system",
        "from os import replace",
        "from os import execv",
        "eval('1')",
        "exec('1')",
        "__import__('os')",
        "getattr(x, 'y')",
        "root.tk.eval('exec x')",
        "root.tk.call('exec', 'x')",
        "from . import x",
    ],
)
def test_guard_catches(source: str, tmp_path: Path) -> None:
    assert violations_in(tmp_path / "other.py", source) != []


def test_guard_allows_ctypes_in_the_windows_file(tmp_path: Path) -> None:
    assert violations_in(tmp_path / WINDOWS_ONLY_FILE, "import ctypes") == []


def test_guard_allows_ordinary_code(tmp_path: Path) -> None:
    source = "import os\nimport json\nx = os.environ\ny = 'a'.replace('a', 'b')\n"
    assert violations_in(tmp_path / "other.py", source) == []


@pytest.mark.parametrize(
    "source",
    [
        "import tkinter as tk",
        "from tkinter import filedialog, messagebox, ttk",
        "import logging.handlers",
        "from collections.abc import Callable",
        "from dataclasses import replace\nx = replace(a, b=1)",
        "import urllib.request",
        "w.bind('<Map>', handler)",
        "w.bind('<Map>', handler, '+')",
        "p.open(mode='r')",
        "ttk.Button(command=handler)",
        "root.after(1, handler)",
        "p.open()",
        "p.open('rb')",
        "opener.open(request, timeout=1)",
        "import sys\nx = sys.executable",
    ],
)
def test_guard_allows_what_the_helper_needs(source: str, tmp_path: Path) -> None:
    assert violations_in(tmp_path / "other.py", source) == []


def test_guard_allows_wintypes_in_the_windows_file(tmp_path: Path) -> None:
    assert violations_in(tmp_path / WINDOWS_ONLY_FILE, "from ctypes import wintypes") == []


@pytest.mark.parametrize(
    "source",
    ["p.write_text('x')", "p.write_bytes(b'x')", "open('x', 'w')", "p.open('xb')"],
)
@pytest.mark.parametrize("file_name", ["fsops.py", "install.py"])
def test_guard_allows_writes_in_the_files_that_write(
    source: str, file_name: str, tmp_path: Path
) -> None:
    assert violations_in(tmp_path / file_name, source) == []


def test_guard_allows_ctypes_attribute_in_the_windows_file(tmp_path: Path) -> None:
    assert violations_in(tmp_path / WINDOWS_ONLY_FILE, "import ctypes\nx = ctypes.WinDLL") == []


# --- 系統匣的窄例外（ADR-0338）---


def _tray_source(body: str, extra: str = "") -> str:
    """把一行 Tcl 呼叫包進跟 tray.py 一樣的 Tray 類別，按鈕接的方法用 def 定義。"""
    return (
        "class Tray:\n"
        "    def act(self):\n"
        f"        {body}\n"
        f"{extra}"
        "    def _left(self):\n"
        "        pass\n"
        "    def _right(self):\n"
        "        pass\n"
    )


_LEFT = "_checked(self._root.register(self._left))"
_RIGHT = "_checked(self._root.register(self._right))"
_GOOD_CREATE = (
    'self._root.tk.call("tk", "systray", "create", "-image", image, "-text", text, '
    f'"-button1", {_LEFT}, "-button3", {_RIGHT})'
)


def _create_with_left(value: str) -> str:
    return f'self._root.tk.call("tk", "systray", "create", "-button1", {value})'


@pytest.mark.parametrize(
    "body",
    [
        _GOOD_CREATE,
        'self._root.tk.call("tk", "systray", "configure", "-image", image, "-text", text)',
        'self._root.tk.call("tk", "systray", "destroy")',
        'self._root.tk.call("tk", "sysnotify", title, message)',
    ],
)
def test_guard_allows_the_tray_calls(body: str) -> None:
    assert violations_in(TRAY_FILE, _tray_source(body)) == []


@pytest.mark.parametrize(
    "body",
    [
        'self._root.tk.call("exec", "calc")',
        'self._root.tk.call("tk", "exec", "calc")',
        'self._root.tk.call("tk", name, "create")',
        'self._root.tk.call("tk", "systray", action)',
        'self._root.tk.call("tk", "systray", "eval", "x")',
        _create_with_left('"exec calc"'),
        _create_with_left("script"),
        _create_with_left("self._root.register(self._left)"),
        _create_with_left("_checked(other.register(self._left))"),
        _create_with_left("_checked(self._root.register(lambda: 1))"),
        _create_with_left("_checked(self._root.register(left))"),
        _create_with_left("_checked(self._root.register(self.act))"),
        _create_with_left("_checked(self._root.register(self._x))"),
        _create_with_left("_checked(self._root.register())"),
        _create_with_left("other_check(self._root.register(self._left))"),
        'self._root.tk.call("tk", "systray", "create", "-command", x)',
        'self._root.tk.call("tk", "systray", "create", option, x)',
        'self._root.tk.call("tk", "systray", "create", "-image")',
        'self._root.tk.call("tk", "systray", "destroy", "-image", x)',
        'self._root.tk.call("tk", "sysnotify", title)',
        'self._root.tk.call("tk", "sysnotify", title, message, extra)',
        'self._root.tk.call("tk", "sysnotify", *parts)',
        "self._root.tk.call(*args)",
        'self._root.tk.call("tk", "systray", "create", **options)',
        'self._root.tk.call(f"tk", "sysnotify", title, message)',
        'other.tk.call("tk", "sysnotify", title, message)',
        'self.root.tk.call("tk", "sysnotify", title, message)',
        "t = self._root.tk",
        "f = self._root.tk.call",
        'self._root.tk.eval("exec calc")',
        'self._root.tk.createcommand("x", f)',
        "self._root.register = lambda f: 'exec calc'",
    ],
)
def test_guard_catches_tray_calls_that_could_run_tcl(body: str) -> None:
    assert violations_in(TRAY_FILE, _tray_source(body)) != []


@pytest.mark.parametrize(
    "extra",
    [
        # 之後被換掉：tkinter 用函式的 __name__ 組 Tcl 指令名稱，換成別的物件就可能塞進腳本
        "    def reset(self):\n        self._left = thing\n",
        # 類別本體裡重新指定
        "    _left = thing\n",
        # 同名的第二個定義，最後一個才算數
        "    @wrap\n    def _left(self):\n        pass\n",
    ],
)
def test_guard_catches_a_button_method_that_is_replaced(extra: str) -> None:
    source = _tray_source(_GOOD_CREATE) + extra.replace("    ", "    ", 1)
    assert violations_in(TRAY_FILE, source) != []


def test_guard_catches_a_decorated_button_method() -> None:
    source = _tray_source(_GOOD_CREATE).replace(
        "    def _left(self):", "    @wrap\n    def _left(self):"
    )
    assert violations_in(TRAY_FILE, source) != []


def test_guard_catches_button_methods_from_another_class() -> None:
    source = (
        "class Other:\n"
        "    def _left(self):\n"
        "        pass\n"
        "class Tray:\n"
        "    def act(self):\n"
        f"        {_create_with_left(_LEFT)}\n"
    )
    assert violations_in(TRAY_FILE, source) != []


@pytest.mark.parametrize(
    "path",
    [
        ROOT / "touka_local" / "app.py",
        ROOT / "touka_local" / "sub" / "tray.py",
        ROOT / "tray.py",
        Path("elsewhere") / "touka_local" / "tray.py",
    ],
)
def test_guard_allows_tcl_calls_only_in_the_tray_file(path: Path) -> None:
    source = _tray_source('self._root.tk.call("tk", "sysnotify", title, message)')
    assert violations_in(path, source) != []


@pytest.mark.parametrize(
    "source",
    [
        'f.__name__ = "x;exec calc"',
        'f.__qualname__ = "x"',
        "del f.__name__",
        'setattr(f, "__name__", "x")',
        # 不寫出 "__name__" 這個字串也一樣擋
        "setattr(f, key, value)",
        'delattr(f, "x")',
        'class Named:\n    __name__ = "[exec calc]"\n',
        'class Named:\n    __qualname__ = "x"\n',
        'X = type("X", (), {"__name__": "[exec calc]"})',
        "from typing import NewType\nf = NewType('[exec calc]', int)",
        "import typing\nf = typing.NewType('[exec calc]', int)",
        "root.register = f",
        "del root._register",
        "class MyTray(Tray):\n    pass\n",
        "class MyTray(tray.Tray):\n    pass\n",
    ],
)
@pytest.mark.parametrize("file_name", ["other.py", "tray.py"])
def test_guard_catches_renaming_a_function(source: str, file_name: str) -> None:
    assert violations_in(ROOT / "touka_local" / file_name, source) != []


def test_guard_allows_reading_a_name(tmp_path: Path) -> None:
    source = (
        "import logging\nlogger = logging.getLogger(__name__)\nx = f.__name__\n"
        "if __name__ == '__main__':\n    pass\n"
    )
    assert violations_in(tmp_path / "other.py", source) == []


@pytest.mark.parametrize(
    "source",
    [
        "import os\nos.__getattribute__('system')('calc')",
        "root.__getattribute__('tk')",
        "f.__globals__",
        "x.__class__",
        "x.__subclasses__()",
        "x.__bases__",
        "x.__mro__",
        "__builtins__",
        "w.configure(validatecommand='exec calc')",
        "w.configure(postcommand='exec calc')",
        "ttk.Entry(xscrollcommand='exec calc')",
        "w.bind_all('<Key>', 'exec calc')",
        "w.bind_class('Entry', '<Key>', 'exec calc')",
        "c.tag_bind('t', '<Key>', 'exec calc')",
    ],
)
def test_guard_catches_other_ways_to_reach_tcl_or_modules(source: str, tmp_path: Path) -> None:
    assert violations_in(tmp_path / "other.py", source) != []


@pytest.mark.parametrize(
    "source",
    [
        "w.configure(yscrollcommand=bar.set)",
        "w.bind_all('<Key>', handler)",
        "c.tag_bind('t', '<Key>', handler)",
        "w.bind_class('Entry', '<Key>', handler)",
    ],
)
def test_guard_allows_callbacks_that_are_functions(source: str, tmp_path: Path) -> None:
    assert violations_in(tmp_path / "other.py", source) == []


# --- 原生對話框開著時要標記（ADR-0338）：系統匣的回呼在對話框開著時照樣會跑 ---

_DIALOG_MODULES = frozenset({"messagebox", "filedialog"})


def _marks_a_dialog(node: ast.AST) -> bool:
    if not isinstance(node, ast.With):
        return False
    return any(ast.unparse(item.context_expr) == "self._dialogs.showing()" for item in node.items)


def _is_dialog(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id in _DIALOG_MODULES
    )


def _dialogs_in(tree: ast.AST, *, marked: bool = False) -> tuple[int, list[int]]:
    """回傳（看到幾個對話框、沒標記的行號）。"""
    seen, unmarked = 0, []
    for child in ast.iter_child_nodes(tree):
        if _is_dialog(child):
            seen += 1
            if not marked:
                unmarked.append(child.lineno)
        more_seen, more_unmarked = _dialogs_in(child, marked=marked or _marks_a_dialog(child))
        seen += more_seen
        unmarked += more_unmarked
    return seen, unmarked


def _window_classes(source: str) -> list[ast.ClassDef]:
    """app.py 裡的視窗類別；main() 在系統匣建好之前跳的對話框不算。"""
    return [node for node in ast.parse(source).body if isinstance(node, ast.ClassDef)]


def test_every_dialog_in_the_windows_is_marked() -> None:
    seen, unmarked = 0, []
    for window in _window_classes((ROOT / "touka_local" / "app.py").read_text(encoding="utf-8")):
        more_seen, more_unmarked = _dialogs_in(window)
        seen += more_seen
        unmarked += more_unmarked
    # 結束確認、重新計算確認、選資料夾三個；少了表示這個檢查找不到它們
    assert seen >= 3
    assert unmarked == []


def _indirect_dialogs(source: str) -> list[int]:
    """不是 ``messagebox.X(...)``、``filedialog.X(...)`` 這種直接寫法的對話框（行號）。"""
    lines: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module in {
            f"tkinter.{name}" for name in _DIALOG_MODULES
        }:
            lines.append(node.lineno)
        if isinstance(node, ast.Attribute) and node.attr in _DIALOG_MODULES:
            lines.append(node.lineno)
    return lines


def test_dialogs_are_only_used_through_their_modules() -> None:
    # 只認得 messagebox.X(...)、filedialog.X(...)：換個寫法，上面的檢查就看不到
    problems = [
        f"{path.name}:{line}"
        for path in _sources()
        for line in _indirect_dialogs(path.read_text(encoding="utf-8"))
    ]
    assert problems == []


@pytest.mark.parametrize(
    "source",
    [
        "from tkinter.messagebox import askokcancel",
        "from tkinter.filedialog import askdirectory",
        "tk.messagebox.askokcancel('t', 'x')",
        "tkinter.filedialog.askdirectory()",
    ],
)
def test_the_indirect_dialog_check_catches_other_spellings(source: str) -> None:
    assert _indirect_dialogs(source) == [1]


def test_the_indirect_dialog_check_allows_the_direct_spelling() -> None:
    assert (
        _indirect_dialogs("from tkinter import messagebox\nmessagebox.askokcancel('t', 'x')") == []
    )


def test_the_dialog_check_catches_an_unmarked_dialog() -> None:
    source = (
        "class MainWindow:\n"
        "    def a(self):\n"
        "        with self._dialogs.showing():\n"
        "            messagebox.askokcancel('t', 'x')\n"
        "class OtherWindow:\n"
        "    def b(self):\n"
        "        filedialog.askdirectory()\n"
    )
    counts = [_dialogs_in(window) for window in _window_classes(source)]
    assert counts == [(1, []), (1, [7])]
