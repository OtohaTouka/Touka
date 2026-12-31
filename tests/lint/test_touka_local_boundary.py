"""本機小幫手的能力邊界（ADR-0312）。

小幫手跑在容器外、直接碰使用者的真實檔案，所以用允許清單限制它能用的模組：
沒有列在這裡的一律不能匯入，也就沒有執行程式、開網路入口的管道。

這是擋開發時不小心加進能力的檢查，不是沙箱；刻意繞過的寫法要靠審查擋。

Tcl 直譯器（``.tk``）一律不准碰，只有一個窄例外（ADR-0338）：``touka_local/tray.py`` 可以直接寫
``self._root.tk.call("tk", "systray"|"sysnotify", ...)``，指令、子指令與選項名稱都要是字面值，
按鈕只能接 ``_checked(self._root.register(self._left|self._right))``：``Tray`` 類別裡沒有裝飾器、
沒被換掉的那兩個方法，執行時再核對指令名稱；核對用的 ``_checked``、``_OWN_COMMAND`` 與 ``re``
在 tray.py 模組層只准定義一次。用 tkinter 其他方法變相繞過，一樣靠審查擋。

從哪裡載入程式也不准改（ADR-0358）：``sys`` 只准用 ``ALLOWED_SYS_ATTRIBUTES``，拿得到載入器的屬性
一律不准。例外只有 ``LOADER_STATEMENTS`` 列的那幾句：安裝程式匯入同一個來源的兩個檔，啟動檔載入
核對過的版本；啟動檔整份內容另外由 ``test_local_helper_versions.py`` 釘住。
``typing.get_type_hints``、``match`` 的類別樣式也拿得到，那是刻意繞過，靠審查擋。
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
# Variable 的 _name 是它對到的 Tcl 變數，改得到就改得到系統匣按下時執行的值
RENAME_ATTRIBUTES = NAME_FIELDS | {"register", "_register", "_name"}
# 遮得住核對的名字：tray.py 裡只准有模組層那一個定義（def _checked、re.compile(字面值)、import re）
PATTERN_NAME = "_OWN_COMMAND"
GUARDED_NAMES = frozenset({COMMAND_CHECK, PATTERN_NAME, "re"})
WINDOWS_ONLY_FILE = "winapi.py"
# 只管籠子：建刪身分、資料夾的權限（ADR-0353 PR 4b）
CAGE_ONLY_FILE = "cage_api.py"
# 只開籠子程式、只找與結束籠子程式（ADR-0353 PR 4c-2）
LAUNCH_ONLY_FILE = "cage_launch_api.py"
SWEEP_ONLY_FILE = "cage_sweep_api.py"
# 只有這幾個檔能匯入的模組；從別的模組身上拿（winapi.ctypes、connection.http）也不行。
# 連出去的路只有兩條：connection.py 連本機的 Touka，updater.py 連 GitHub 官方頁面（ADR-0358）
FILE_ONLY_MODULES = {
    "ctypes": frozenset({WINDOWS_ONLY_FILE, CAGE_ONLY_FILE, LAUNCH_ONLY_FILE, SWEEP_ONLY_FILE}),
    "http": frozenset({"connection.py", "updater.py"}),
    "ssl": frozenset({"updater.py"}),
    "urllib": frozenset({"connection.py"}),
}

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
        "itertools",
        "http",
        "json",
        "logging",
        "math",
        "ntpath",
        "os",
        "pathlib",
        "re",
        "secrets",
        "ssl",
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
NO_ALIAS_MODULES = frozenset({"os", "ctypes", "http", "ssl", "sys", "urllib"})
# 用允許清單：path、modules、meta_path、path_hooks 這些能換掉載入位置的都不在裡面
ALLOWED_SYS_ATTRIBUTES = frozenset(
    {"argv", "base_prefix", "executable", "flags", "platform", "stderr", "stdin", "stdout"}
)
# 標準函式庫的模組帶著這些（dataclasses.inspect.importlib），從哪裡拿到都一樣
LOADER_MODULES = frozenset({"sys", "_sys", "builtins", "importlib", "inspect"})
LOADER_FIELDS = frozenset({"__path__", "__loader__", "__spec__", "load_module", "exec_module"})
LAUNCHER_FILE = ROOT / "__main__.py"
INSTALLER_FILE = ROOT / "install.py"
# 檔案 → 只准這幾句、各剛好一次、不在函式裡
LOADER_STATEMENTS = {
    LAUNCHER_FILE: ("sys.dont_write_bytecode = True", "sys.path[0] = str(folder)"),
    INSTALLER_FILE: (
        "sys.dont_write_bytecode = True",
        "sys.path.append(str(Path(__file__).resolve().parent))",
    ),
}
# 啟動檔旁邊的這兩個檔，和 touka_local 裡的是同一份
LAUNCHER_MODULES = frozenset({"fsops", "versions"})
# 安裝程式只准匯入小幫手的這兩個
INSTALLER_IMPORTS = {"touka_local": {"fsops", "versions"}}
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
        # 函式或類別名稱可以是任意字串
        "NewType",
        "TypedDict",
        "make_dataclass",
        "TypeVar",
        "ParamSpec",
        "TypeAliasType",
        "TypeVarTuple",
        *LOADER_FIELDS,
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
        "TypedDict",
        "make_dataclass",
        "__setattr__",
        "__delattr__",
        "TypeVar",
        "ParamSpec",
        "TypeAliasType",
        "TypeVarTuple",
        "new_class",
        "__new__",
        # 換掉函式的程式碼或預設值，不必重新指定名字
        "__code__",
        "__defaults__",
        "__kwdefaults__",
        "__closure__",
        # Tk 把查不到的屬性轉給 Tcl 直譯器（Tk.__getattr__），不寫 .tk 也碰得到
        "exprstring",
        "exprlong",
        "exprdouble",
        "exprboolean",
        "evalfile",
        "createcommand",
        "createtimerhandler",
        "createfilehandler",
        "interpaddr",
        "loadtk",
        *LOADER_MODULES,
        *LOADER_FIELDS,
        "settrace",
        "_tkinter",
        "Tcl",
        # bind 底下那一層，給字串就是腳本
        "_bind",
        # 改得到 Tcl 變數，就改得到系統匣按下時執行的值（::tk::systray::_current）
        "setvar",
        "globalsetvar",
        "unsetvar",
        "globalunsetvar",
        # 選項資料庫塞得進 postCommand 這類腳本
        "option_add",
        "option_readfile",
        # ttk 把樣式設定拼成 Tcl 腳本；tk_setPalette 會對每個元件 configure 給的選項
        "theme_settings",
        "theme_create",
        "tk_setPalette",
        # 加密連線的驗證照 Python 的預設，是更新唯一的來源證明（ADR-0358）
        "check_hostname",
        "hostname_checks_common_name",
        "load_cert_chain",
        "load_default_certs",
        "load_verify_locations",
        "verify_flags",
        "verify_mode",
        # 會走系統代理、跟隨轉址的連線
        "HTTPSHandler",
        "urlopen",
        "urlretrieve",
    }
)
# Tk 也會把這兩個交給 Tcl（record 轉給直譯器、send 把腳本送給直譯器），只准用在小幫手自己的物件上
OWNED_ATTRIBUTES = {"record": "self._reporter", "send": "self._trash"}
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
    "wm_protocol": 1,
    "bind_all": 1,
    "bind_class": 2,
    "tag_bind": 2,
}
# 名稱以 command 結尾的選項以外，這些給字串也會被當腳本：回呼參數 func、callback，
# 同義選項 vcmd、invcmd，Text.window_create 的 create
SCRIPT_OPTIONS = frozenset({"func", "callback", "vcmd", "invcmd", "create"})
# Tk 接受選項名稱的縮寫：三個字以上、是這些選項開頭的也算（validate、tearoff 本身是別的選項）
COMMAND_OPTIONS = (
    "command",
    "validatecommand",
    "invalidcommand",
    "xscrollcommand",
    "yscrollcommand",
    "postcommand",
    "tearoffcommand",
    "vcmd",
    "invcmd",
)
NOT_COMMAND_OPTIONS = frozenset({"validate", "tearoff"})
# 這幾個選項給字串，是指定元件讀寫哪個 Tcl 變數（text 本身是別的選項）
VARIABLE_OPTIONS = ("textvariable", "variable", "listvariable")
NOT_VARIABLE_OPTIONS = frozenset({"text"})
# 關鍵字、字典鍵、下標的規則套在所有程式，看不出是不是給 tkinter；
# 協議訊息要用 command、create 這類鍵名配字串時，先改這裡並經審查
# Tcl 命名空間裡的名字（::tk::systray::_current 這種）。"::1" 不算，但 :: 後面接英文字母的
# 位址（"::ffff:127.0.0.1"）或說明文字也會被擋，要用時先改這裡並經審查
TCL_NAMESPACED = re.compile(r"::[A-Za-z_]")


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
    if path == LAUNCHER_FILE and name in LAUNCHER_MODULES:
        return []
    if top not in ALLOWED_MODULES:
        return [f"{where} 不在允許清單：{name}"]
    problems: list[str] = []
    if name != top and top != OWN_PACKAGE and name not in ALLOWED_SUBMODULES:
        problems.append(f"{where} 不在允許清單：{name}")
    if path.name not in FILE_ONLY_MODULES.get(top, {path.name}):
        problems.append(f"{where} {top} 只能在 {sorted(FILE_ONLY_MODULES[top])}")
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
        if module == "sys" or alias.name in LOADER_MODULES:
            problems.append(f"{where} 不能從 {module} 匯入 {alias.name}")
        if module == "os" and _is_banned_os_name(alias.name):
            problems.append(f"{where} 不能匯入 os.{alias.name}")
        if alias.name in BANNED_ATTRIBUTES or module == "logging.handlers":
            problems.append(f"{where} 不能匯入 {alias.name}")
        if module.split(".", 1)[0] == OWN_PACKAGE and alias.name in FILE_ONLY_MODULES:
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
    if (
        isinstance(owner, ast.Name)
        and owner.id == "sys"
        and attribute not in ALLOWED_SYS_ATTRIBUTES
    ):
        return [f"{where} 不能使用 sys.{attribute}"]
    if attribute in RENAME_ATTRIBUTES and isinstance(node.ctx, ast.Store | ast.Del):
        return [f"{where} 不能改 .{attribute}"]
    if attribute in BANNED_ATTRIBUTES or PROCESS_STARTERS.fullmatch(attribute):
        return [f"{where} 不能使用 .{attribute}"]
    if attribute in OWNED_ATTRIBUTES and ast.unparse(owner) != OWNED_ATTRIBUTES[attribute]:
        return [f"{where} .{attribute} 只能用在 {OWNED_ATTRIBUTES[attribute]}"]
    if path.name not in FILE_ONLY_MODULES.get(attribute, {path.name}):
        return [f"{where} {attribute} 只能在 {sorted(FILE_ONLY_MODULES[attribute])}"]
    # 這個模組還有把紀錄送到網路上的（HTTPHandler、SocketHandler、SMTPHandler）
    if ast.unparse(owner) == "logging.handlers" and attribute != "RotatingFileHandler":
        return [f"{where} 不能使用 logging.handlers.{attribute}"]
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


def _abbreviates(name: str, options: tuple[str, ...], others: frozenset[str]) -> bool:
    """Tk 接受的縮寫：只看三個字以上，本身是別的選項的不算。"""
    return (
        len(name) >= 3 and name not in others and any(option.startswith(name) for option in options)
    )


def _is_script_option(name: str) -> bool:
    """給字串會被 tkinter 當 Tcl 腳本或 Tcl 變數名稱的參數或選項名稱，含縮寫。"""
    # tkinter 會去掉關鍵字結尾的一個底線（command_ 等於 command）
    name = name.removesuffix("_")
    if name.endswith("command") or name in SCRIPT_OPTIONS:
        return True
    if _abbreviates(name, COMMAND_OPTIONS, NOT_COMMAND_OPTIONS):
        return True
    return _abbreviates(name, VARIABLE_OPTIONS, NOT_VARIABLE_OPTIONS)


def _passes_tcl_script(node: ast.Call) -> bool:
    # command、validatecommand、postcommand 這類選項給字串都會被當腳本
    if any(
        _is_script_option(keyword.arg or "") and _is_text(keyword.value)
        for keyword in node.keywords
    ):
        return True
    function = node.func
    if not isinstance(function, ast.Attribute) or function.attr not in TK_CALLBACK_METHODS:
        return False
    position = TK_CALLBACK_METHODS[function.attr]
    return any(_is_text(argument) for argument in node.args[position : position + 1])


def _sets_a_script_option(node: ast.AST) -> bool:
    """用字典或下標給選項：``{"command": "腳本"}``、``w["command"] = "腳本"``。"""
    if isinstance(node, ast.Dict):
        return any(
            key is not None and _is_text(key) and _is_script_option(key.value) and _is_text(value)
            for key, value in zip(node.keys, node.values, strict=True)
        )
    if isinstance(node, ast.Assign | ast.AugAssign | ast.AnnAssign) and _is_text(node.value):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        return any(
            isinstance(target, ast.Subscript)
            and _is_text(target.slice)
            and _is_script_option(target.slice.value)
            for target in targets
        )
    return False


def _names_a_tcl_namespace(value: object) -> bool:
    return isinstance(value, str) and TCL_NAMESPACED.search(value) is not None


def _names_a_tcl_variable(node: ast.Call) -> bool:
    """``StringVar(name=...)`` 指得到任何 Tcl 變數，包括系統匣按下時讀的那一個。"""
    function = node.func
    callee = function.attr if isinstance(function, ast.Attribute) else ast.unparse(function)
    if not (callee.endswith("Var") or callee == "Variable"):
        return False
    # 第三個位置參數就是 name；用 * 或 ** 傳的看不出來
    return (
        len(node.args) >= 3
        or any(isinstance(argument, ast.Starred) for argument in node.args)
        or any(keyword.arg in {"name", None} for keyword in node.keywords)
    )


def _makes_a_named_class(node: ast.Call) -> bool:
    """``type("名字", 父類別, 內容)``：類別名稱可以是任意字串。"""
    function = node.func
    if not isinstance(function, ast.Name) or function.id != "type":
        return False
    return len(node.args) != 1 or bool(node.keywords) or isinstance(node.args[0], ast.Starred)


def _extends_the_tray(node: ast.ClassDef) -> bool:
    return any(ast.unparse(base).split(".")[-1] == TRAY_CLASS for base in node.bases)


def _call_violations(path: Path, node: ast.Call) -> list[str]:
    where = f"{path.name}:{node.lineno}"
    if _is_overwriting_replace(node):
        return [f"{where} 不能用會覆蓋目的地的 .replace()"]
    if _opens_for_writing(path, node):
        return [f"{where} 只有 {sorted(WRITE_FILES)} 能寫檔"]
    if _passes_tcl_script(node):
        return [f"{where} 不能把字串當 Tcl 腳本或變數名稱傳給 tkinter"]
    if _names_a_tcl_variable(node):
        return [f"{where} 不能指定 Tcl 變數的名字"]
    if _makes_a_named_class(node):
        return [f"{where} 不能用 type() 造類別：名字可以是任意字串"]
    return []


def _other_violations(path: Path, node: ast.AST) -> list[str]:
    where = f"{path.name}:{getattr(node, 'lineno', 0)}"
    if isinstance(node, ast.Constant) and node.value in NAME_FIELDS:
        return [f"{where} 不能用字串指到 {node.value}"]
    if isinstance(node, ast.Constant) and _names_a_tcl_namespace(node.value):
        return [f"{where} 不能寫 Tcl 命名空間裡的名字"]
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name in NAME_FIELDS:
        return [f"{where} 不能定義叫 {node.name} 的方法"]
    if isinstance(node, ast.ClassDef) and _extends_the_tray(node):
        return [f"{where} 不能繼承 {TRAY_CLASS}：子類別換得掉按鈕"]
    if isinstance(node, ast.keyword) and node.arg in NAME_FIELDS:
        return [f"{where} 不能用關鍵字指到 {node.arg}"]
    if _sets_a_script_option(node):
        return [f"{where} 不能把字串當 Tcl 腳本或變數名稱傳給 tkinter"]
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


_NAMED_DEFINITIONS = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.TypeVar,
    ast.ParamSpec,
    ast.TypeVarTuple,
)


def _bindings(tree: ast.AST) -> list[tuple[str, ast.AST]]:
    """讓名字指到東西的每一個地方：指定、刪除、參數、匯入、def、class、global、except、match。"""
    found: list[tuple[str, ast.AST]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store | ast.Del):
            found.append((node.id, node))
        elif isinstance(node, ast.arg):
            found.append((node.arg, node))
        elif isinstance(node, ast.alias):
            found.append((node.asname or node.name.split(".", 1)[0], node))
        elif isinstance(node, _NAMED_DEFINITIONS):
            found.append((node.name, node))
        elif isinstance(node, ast.Global | ast.Nonlocal):
            found += [(name, node) for name in node.names]
        elif isinstance(node, ast.ExceptHandler | ast.MatchAs | ast.MatchStar) and node.name:
            found.append((node.name, node))
        elif isinstance(node, ast.MatchMapping) and node.rest:
            found.append((node.rest, node))
    return found


def _is_compiled_pattern(value: ast.expr | None) -> bool:
    """``re.compile("字面值")``：樣子本身由單元測試釘住。"""
    return (
        isinstance(value, ast.Call)
        and ast.unparse(value.func) == "re.compile"
        and len(value.args) == 1
        and not value.keywords
        and _is_text(value.args[0])
    )


def _guarded_definitions(tree: ast.Module) -> dict[str, int]:
    """模組層合格的那一個定義：沒有裝飾器的 def _checked、re.compile(字面值)、import re。"""
    found: dict[str, int] = {}
    for statement in tree.body:
        if (
            isinstance(statement, ast.FunctionDef)
            and statement.name == COMMAND_CHECK
            and not statement.decorator_list
        ):
            found[COMMAND_CHECK] = id(statement)
        elif isinstance(statement, ast.Assign | ast.AnnAssign) and _is_compiled_pattern(
            statement.value
        ):
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            if len(targets) == 1 and isinstance(targets[0], ast.Name):
                found[targets[0].id] = id(targets[0])
        elif isinstance(statement, ast.Import):
            for alias in statement.names:
                if alias.name == "re" and alias.asname is None:
                    found["re"] = id(alias)
    return found


def _guard_problems(tree: ast.AST) -> list[str]:
    """核對指令名稱用的名字，tray.py 裡只准有模組層那一個定義，別處不能再指到別的東西。"""
    if not isinstance(tree, ast.Module):
        return []
    allowed = _guarded_definitions(tree)
    bindings = _bindings(tree)
    return [
        f"{TRAY_FILE.name} 的 {name} 要在模組層定義一次，之後不能再指定"
        for name in sorted(GUARDED_NAMES)
        if [id(node) for bound, node in bindings if bound == name] != [allowed.get(name)]
    ]


def _tray_tcl_calls(path: Path, tree: ast.AST) -> tuple[frozenset[int], list[str]]:
    """系統匣檔案裡准用的 ``.tk``／``.call`` 節點，以及這些呼叫的違規。"""
    if path != TRAY_FILE:
        return frozenset(), []
    methods = _button_methods(tree)
    allowed: set[int] = set()
    problems = _guard_problems(tree)
    for node in ast.walk(tree):
        if not _is_tcl_call(node):
            continue
        allowed |= {id(node.func), id(node.func.value)}
        problem = _tcl_problem(node, methods)
        if problem is not None:
            problems.append(f"{path.name}:{node.lineno} {problem}")
    return frozenset(allowed), problems


def _imported_names(tree: ast.AST) -> frozenset[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            names |= {alias.asname or alias.name.split(".", 1)[0] for alias in node.names}
    return frozenset(names)


def _root_of(node: ast.expr) -> ast.expr:
    while isinstance(node, ast.Attribute | ast.Subscript):
        node = node.value
    return node


def _patch_violations(path: Path, tree: ast.AST, allowed: frozenset[int]) -> list[str]:
    """改匯入的模組或物件的屬性，例如換掉 ``re.compile``、``tray._checked``。"""
    imported = _imported_names(tree)
    problems: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute) or not isinstance(node.ctx, ast.Store | ast.Del):
            continue
        if id(node) in allowed:
            continue
        root = _root_of(node.value)
        if isinstance(root, ast.Name) and root.id in imported:
            problems.append(f"{path.name}:{node.lineno} 不能改匯入的模組或物件的屬性")
    return problems


def _outside_functions(tree: ast.AST) -> list[ast.AST]:
    found: list[ast.AST] = []
    for child in ast.iter_child_nodes(tree):
        if not isinstance(
            child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda
        ):
            found += [child, *_outside_functions(child)]
    return found


def _loader_statements(path: Path, tree: ast.AST) -> tuple[frozenset[int], list[str]]:
    """``LOADER_STATEMENTS`` 准的那幾句裡的屬性節點；少一句或多一句都算違規。"""
    allowed: set[int] = set()
    problems: list[str] = []
    outside = [node for node in _outside_functions(tree) if isinstance(node, ast.stmt)]
    for text in LOADER_STATEMENTS.get(path, ()):
        matches = [node for node in outside if ast.unparse(node) == text]
        if len(matches) != 1:
            problems.append(f"{path.name} 要剛好有一句 {text}")
        for match in matches[:1]:
            allowed |= {id(node) for node in ast.walk(match) if isinstance(node, ast.Attribute)}
    if path == INSTALLER_FILE:
        own = [
            (node.module, {alias.name for alias in node.names})
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(OWN_PACKAGE)
        ]
        own += [
            (alias.name, set())
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
            if alias.name.startswith(OWN_PACKAGE)
        ]
        if own != list(INSTALLER_IMPORTS.items()):
            problems.append(f"{path.name} 只能匯入小幫手的 {INSTALLER_IMPORTS}")
    return frozenset(allowed), problems


def violations_in(path: Path, source: str) -> list[str]:
    """掃一個檔案，回傳違規清單。"""
    tree = ast.parse(source)
    usage = _usage_of(tree)
    tcl_allowed, problems = _tray_tcl_calls(path, tree)
    loader_allowed, loader_problems = _loader_statements(path, tree)
    problems += loader_problems + _patch_violations(path, tree, loader_allowed)
    for node in ast.walk(tree):
        problems += _import_violations(path, node)
        if isinstance(node, ast.Name):
            problems += _name_violations(path, node, usage)
        elif isinstance(node, ast.Attribute) and id(node) not in tcl_allowed | loader_allowed:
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
        "import ssl",
        "import http.client",
        "from http.client import HTTPSConnection",
        "import urllib.request",
        "from urllib import request",
        "from touka_local import connection\nconnection.http.client.HTTPConnection('x')",
        "from touka_local import updater\nupdater.ssl.SSLContext()",
        "from touka_local.connection import urllib",
        "import logging.handlers\nlogging.handlers.HTTPHandler('x', '/')",
        "from logging.handlers import SocketHandler",
        "context.check_hostname = False",
        "context.verify_mode = 0",
        "context.load_verify_locations('x')",
    ],
)
def test_guard_catches(source: str, tmp_path: Path) -> None:
    assert violations_in(tmp_path / "other.py", source) != []


def test_guard_allows_ctypes_in_the_windows_file(tmp_path: Path) -> None:
    assert violations_in(tmp_path / WINDOWS_ONLY_FILE, "import ctypes") == []


@pytest.mark.parametrize(
    ("file_name", "source", "fine"),
    [
        ("connection.py", "import urllib.request", True),
        ("connection.py", "import http.client", True),
        ("updater.py", "import http.client\nimport ssl", True),
        ("connection.py", "import ssl", False),
        ("updater.py", "import urllib.request", False),
        ("updater.py", "import ssl as s", False),
        ("connection.py", "import urllib.request as r", False),
        ("connection.py", "import urllib.request\nurllib.request.urlopen('x')", False),
        ("connection.py", "from urllib.request import urlopen", False),
        ("connection.py", "import urllib.request\nurllib.request.HTTPSHandler()", False),
        ("connection.py", "import urllib.request\nurllib.request.urlretrieve('x', f)", False),
        ("updater.py", "import http.client\nf(http)", False),
    ],
)
def test_guard_knows_who_may_connect(
    file_name: str, source: str, fine: bool, tmp_path: Path
) -> None:
    assert (violations_in(tmp_path / file_name, source) == []) == fine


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


# tray.py 模組層核對指令名稱的定義（樣子本身由單元測試釘住）
_TRAY_HEADER = 'import re\n_OWN_COMMAND = re.compile("x")\ndef _checked(name):\n    return name\n'


def _tray_source(body: str, extra: str = "") -> str:
    """把一行 Tcl 呼叫包進跟 tray.py 一樣的 Tray 類別，按鈕接的方法用 def 定義。"""
    return (
        _TRAY_HEADER + "class Tray:\n"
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
    source = _tray_source(_GOOD_CREATE) + extra
    assert violations_in(TRAY_FILE, source) != []


def test_guard_catches_a_decorated_button_method() -> None:
    source = _tray_source(_GOOD_CREATE).replace(
        "    def _left(self):", "    @wrap\n    def _left(self):"
    )
    assert violations_in(TRAY_FILE, source) != []


def test_guard_catches_button_methods_from_another_class() -> None:
    source = _TRAY_HEADER + (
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
    "extra",
    [
        # 參數、區域變數、匯入別名、global、except、迴圈變數、第二個定義都遮得住核對
        "def other(_checked=str):\n    pass\n",
        "def other():\n    _checked = str\n",
        "from touka_local.view import connection_text as _checked\n",
        "def other():\n    global _checked\n",
        "try:\n    pass\nexcept Exception as _checked:\n    pass\n",
        "def _checked(name):\n    return name\n",
        '_OWN_COMMAND = re.compile("(?s).*")\n',
        "del _OWN_COMMAND\n",
        "for _OWN_COMMAND in x:\n    pass\n",
        "re = other\n",
        "import re\n",
    ],
)
def test_guard_catches_a_shadowed_command_check(extra: str) -> None:
    assert violations_in(TRAY_FILE, _tray_source(_GOOD_CREATE) + extra) != []


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('re.compile("x")', "re.compile(pattern)"),
        ('re.compile("x")', 'other.compile("x")'),
        ('re.compile("x")', 're.compile("x", flags)'),
        ("def _checked(name):", "@wrap\ndef _checked(name):"),
        ("def _checked(name):\n    return name\n", ""),
        ("import re\n", "import re as re\n"),
    ],
)
def test_guard_catches_a_command_check_of_another_shape(old: str, new: str) -> None:
    source = _tray_source(_GOOD_CREATE)
    assert source.count(old) == 1
    assert violations_in(TRAY_FILE, source.replace(old, new)) != []


def test_guard_allows_an_annotated_pattern() -> None:
    source = _tray_source(_GOOD_CREATE).replace("_OWN_COMMAND =", "_OWN_COMMAND: Final =")
    assert violations_in(TRAY_FILE, source) == []


@pytest.mark.parametrize(
    "source",
    [
        "re.compile = f",
        "from touka_local import tray\ntray._checked = str",
        "from touka_local import tray\ndel tray._OWN_COMMAND",
        "from touka_local import tray\ntray.Tray._left = f",
        "import tkinter\ntkinter.Misc.after = f",
    ],
)
@pytest.mark.parametrize("file_name", ["other.py", "tray.py"])
def test_guard_catches_patching_an_import(source: str, file_name: str) -> None:
    assert violations_in(ROOT / "touka_local" / file_name, _TRAY_HEADER + source) != []


def test_guard_allows_setting_attributes_on_its_own_objects(tmp_path: Path) -> None:
    source = "import logging\nlogger = logging.getLogger(__name__)\nlogger.propagate = False\n"
    assert violations_in(tmp_path / "other.py", source + "self.x = 1\nitem.y = 2\n") == []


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
        # 不寫 __name__ 也造得出名字是任意字串的類別
        'X = type("[exec calc]", (), {})',
        'ns = dict(__name__="[exec calc]")',
        "from dataclasses import make_dataclass\nX = make_dataclass('[exec calc]', [])",
        "import dataclasses\nX = dataclasses.make_dataclass('[exec calc]', [])",
        "from typing import TypedDict\nX = TypedDict('[exec calc]', {})",
        "import typing\nX = typing.TypedDict('[exec calc]', {})",
        "object.__setattr__(f, key, value)",
        "object.__delattr__(f, key)",
        # 名字是任意字串的物件不必能呼叫：Tcl 在呼叫前就先替換
        "from typing import TypeVar\nX = TypeVar('[exec calc]')",
        "import typing\nX = typing.ParamSpec('[exec calc]')",
        "import typing\nX = typing.TypeVarTuple('[exec calc]')",
        "from typing import TypeVarTuple\nX = TypeVarTuple('[exec calc]')",
        "from typing import TypeAliasType\nX = TypeAliasType('[exec calc]', int)",
        "import typing\nX = typing.types.new_class('[exec calc]')",
        "X = type.__new__(type, '[exec calc]', (), {})",
        "class Named:\n    @property\n    def __name__(self):\n        return '[exec calc]'\n",
        "root.register = f",
        "del root._register",
        "class MyTray(Tray):\n    pass\n",
        "class MyTray(tray.Tray):\n    pass\n",
    ],
)
@pytest.mark.parametrize("file_name", ["other.py", "tray.py"])
def test_guard_catches_renaming_a_function(source: str, file_name: str) -> None:
    assert violations_in(ROOT / "touka_local" / file_name, _TRAY_HEADER + source) != []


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
        # Tk 把查不到的屬性轉給 Tcl 直譯器
        "root.exprstring('[exec calc]')",
        "root.exprlong('1')",
        "root.exprdouble('1')",
        "root.exprboolean('1')",
        "root.evalfile(path)",
        "root.record('exec calc')",
        "root.createcommand('x', f)",
        "root.createtimerhandler(1, f)",
        "root.createfilehandler(f, 1, g)",
        "root.interpaddr()",
        "root.loadtk()",
        "root.settrace(f)",
        "root._tkinter",
        "tkinter.Tcl()",
        "root.send('app', 'exec calc')",
        "w._bind(('bind', w._w), '<Map>', 'exec calc', None)",
        "root.option_add('*Menu.postCommand', 'exec calc')",
        "root.option_readfile(path)",
        # 系統匣按下時讀的值存在 Tcl 變數裡
        "root.setvar('::tk::systray::_current', 'x')",
        "root.globalsetvar('x', 'y')",
        "root.unsetvar('x')",
        "root.globalunsetvar('x')",
        "tk.StringVar(master=root, name='::tk::systray::_current', value='x')",
        "tk.StringVar(root, 'x', '::tk::systray::_current')",
        "tk.Variable(root, 'x', 'y')",
        "tk.StringVar(**options)",
        "tk.StringVar(*parts)",
        # 其他把字串交給 Tcl 的寫法
        "w.bind('<Map>', func='exec calc')",
        "root.protocol('WM_DELETE_WINDOW', func='exec calc')",
        "root.wm_protocol('WM_DELETE_WINDOW', 'exec calc')",
        "v.trace_add('write', callback='exec calc')",
        "ttk.Button(frame, {'command': 'exec calc'})",
        "w.configure({'postcommand': 'exec calc'})",
        "w['command'] = 'exec calc'",
        "ttk.Button(frame, comm='exec calc')",
        "w.configure(xscroll='exec calc')",
        "tk.Entry(vcmd='exec calc')",
        "tk.Entry(invcmd='exec calc')",
        "tk.Entry(vcm='exec calc')",
        "tk.Entry(invc='exec calc')",
        "text.window_create('end', create='exec calc')",
        "ttk.Button(f, command_='exec calc')",
        "w['command'] += '; exec calc'",
        "w['command']: str = 'exec calc'",
        "ttk.Style(root).theme_settings('default', settings)",
        "ttk.Style(root).theme_create('x', settings=settings)",
        "root.tk_setPalette('background', 'gray', 'command', 'exec calc')",
        # 元件讀寫的 Tcl 變數：系統匣按下時執行的值就在其中一個裡
        "ttk.Entry(f, textvariable='name')",
        "ttk.Entry(f, textvar='name')",
        "tk.Checkbutton(f, variable='name', onvalue='x')",
        "tk.Listbox(f, listvariable='name')",
        "w['textvariable'] = 'name'",
        "w.configure({'variable': 'name'})",
        "v._name = name",
        "x = '::tk::systray::_current'",
        "x = 'tk::systray::_current'",
        "x = f'{a}::tk::systray::_current'",
        # 換掉函式的程式碼或預設值
        "_checked.__code__ = other.__code__",
        "f.__defaults__ = (1,)",
        "f.__kwdefaults__",
        "f.__closure__",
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


@pytest.mark.parametrize(
    "source",
    [
        "x = type(value) is int",
        "v = tk.StringVar(value='x')",
        "v = tk.BooleanVar(master=root, value=True)",
        "self._reporter.record(1, exposed=False, ok=True)",
        "self._trash.send(path)",
        "ttk.Button(frame, text='x', compound='left', command=handler)",
        "tk.Entry(frame, validate='key', validatecommand=(check, '%P'))",
        "tk.Menu(root, tearoff=0)",
        "w['text'] = 'x'",
        "x = {'state': 'normal', 'command': handler}",
        "ttk.Entry(f, textvariable=self._code)",
        "ttk.Checkbutton(f, variable=self._writable, text='x', command=self._show)",
        "host = '::1'",
        "ttk.Style(root).configure('TButton', padding=4)",
    ],
)
def test_guard_allows_the_tkinter_the_helper_uses(source: str, tmp_path: Path) -> None:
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


_WINDOW_FILES = (
    "app.py",
    "lease_panel.py",
    "rollback_panel.py",
    "run_window.py",
    "scan_window.py",
    "update_panel.py",
    "workspace_window.py",
)


def test_every_dialog_in_the_windows_is_marked() -> None:
    seen, unmarked = 0, []
    windows = [
        window
        for name in _WINDOW_FILES
        for window in _window_classes((ROOT / "touka_local" / name).read_text(encoding="utf-8"))
    ]
    for window in windows:
        more_seen, more_unmarked = _dialogs_in(window)
        seen += more_seen
        unmarked += more_unmarked
    # 結束確認、重新計算確認、選資料夾、開租約、換回上一版；少了表示這個檢查找不到它們
    assert seen >= 5
    assert unmarked == []


def _is_indirect_dialog(node: ast.AST, usage: _Usage) -> bool:
    if isinstance(node, ast.ImportFrom):
        # from tkinter.messagebox import X、from tkinter import messagebox as mb
        if node.module in {f"tkinter.{name}" for name in _DIALOG_MODULES}:
            return True
        return node.module == "tkinter" and any(
            alias.name in _DIALOG_MODULES and alias.asname not in (None, alias.name)
            for alias in node.names
        )
    if isinstance(node, ast.Import):
        # import tkinter.messagebox（as mb）：只准 from tkinter import messagebox
        return any(alias.name.rsplit(".", 1)[-1] in _DIALOG_MODULES for alias in node.names)
    if isinstance(node, ast.Attribute):
        if node.attr in _DIALOG_MODULES:
            return True
        if not isinstance(node.value, ast.Name) or node.value.id not in _DIALOG_MODULES:
            return False
        # ask = messagebox.askokcancel：存起來再叫
        return id(node) not in usage.called
    if isinstance(node, ast.Name) and node.id in _DIALOG_MODULES:
        # m = messagebox、messagebox = 別的東西
        return isinstance(node.ctx, ast.Store | ast.Del) or id(node) not in usage.owners
    return False


def _indirect_dialogs(source: str) -> list[int]:
    """不是 ``messagebox.X(...)``、``filedialog.X(...)`` 這種直接寫法的對話框（行號）。"""
    tree = ast.parse(source)
    usage = _usage_of(tree)
    return [node.lineno for node in ast.walk(tree) if _is_indirect_dialog(node, usage)]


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
        "import tkinter.messagebox as mb\nmb.askokcancel('t', 'x')",
        "from tkinter import messagebox as mb\nmb.askokcancel('t', 'x')",
        "ask = messagebox.askokcancel",
        "m = messagebox",
        "handler(filedialog)",
        "messagebox = other",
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


# --- 讓靈魂能做更多的每一步，只從人按的那條路走得到（ADR-0353 PR 3b、ADR-0384）---

# 名稱 → 唯一准出現的地方（檔案、類別.函式），呼叫、傳出去、匯入都算。兩個入口：主視窗的清單，
# 與 Touka 送來、人在 WorkspaceWindow 按了「同意」。Touka 的工作（service.py）一個都叫不到。
_OPENING_STEPS = {
    # 主視窗的「新建空資料夾」，與人同意之後照 Touka 送來的設定建（ADR-0398）
    "create_exec_folder": {
        ("app.py", "MainWindow._made_exec_folder"),
        ("workspace_window.py", "WorkspaceScanWindow._look"),
    },
    # 只看不寫；畫視窗之前用的是這一個
    "check_new_exec_folder": {
        ("grants.py", "GrantBook.create_exec_folder"),
        ("workspace.py", "_place_for_programs"),
    },
    "reset_exec_records": {("app.py", "MainWindow._reset_exec_records")},
    "forget_exec_record": {("app.py", "MainWindow._forget_exec_record")},
    "set_writable": {("app.py", "MainWindow._toggle")},
    # 檢查過、人看過清單才開放
    "open_executable": {("scan_window.py", "FolderOpener.make")},
    "FolderOpener": {
        ("app.py", "<module>"),
        ("app.py", "MainWindow._approve_workspace"),
        ("app.py", "MainWindow._scan_then"),
        ("workspace_window.py", "<module>"),
        ("workspace_window.py", "WorkspaceScanWindow.__init__"),
    },
    "add_plain": {
        ("app.py", "<module>"),
        ("app.py", "MainWindow._scan_then.apply"),
        ("workspace_window.py", "<module>"),
        ("workspace_window.py", "WorkspaceScanWindow._apply_now"),
    },
    # 照 Touka 送來的設定放寬；workspace.py 那個是「放寬」這一類的名稱
    "widen": {
        ("workspace.py", "<module>"),
        ("workspace_window.py", "WorkspaceScanWindow._apply_now"),
    },
    # 打開上網：名單存好、記號拿掉的順序只有一份
    "_commit_online": {
        ("grants.py", "GrantBook.finish_executable"),
        ("grants.py", "GrantBook.widen"),
    },
    "open_network": {
        ("grants.py", "GrantBook._commit_online"),
        ("grants.py", "GrantBook._settle_marks"),
    },
    # 人按了「同意」→ 核准 → 檢查與套用的視窗
    "_approve_workspace": {("app.py", "MainWindow._sync_approval")},
    "approve_workspace": {("app.py", "MainWindow._approve_workspace")},
    "WorkspaceScanWindow": {
        ("app.py", "<module>"),
        ("app.py", "MainWindow._approve_workspace"),
    },
    "_apply_now": {("workspace_window.py", "WorkspaceScanWindow.__init__")},
}


@pytest.mark.parametrize("name", sorted(_OPENING_STEPS))
def test_each_step_that_opens_a_folder_has_one_place(name: str) -> None:
    places = {
        (path.name, where)
        for path in _sources()
        for where in _uses_of(ast.parse(path.read_text(encoding="utf-8")), name)
    }
    assert places == _OPENING_STEPS[name]


def _function(source: str, name: str) -> ast.FunctionDef:
    (found,) = [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef) and node.name == name
    ]
    return found


def _agree_problems(source: str) -> list[str]:
    """``_approve_workspace`` 只掛在問人視窗的「同意」上，而且核准的是視窗畫的那一份。

    上面的名單只看得到在哪個函式，證明不了有人按過。
    """
    body = _function(source, "_sync_approval")
    calls = [
        node
        for node in ast.walk(body)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "self._approve_workspace"
    ]
    uses = [
        node
        for node in ast.walk(body)
        if isinstance(node, ast.Attribute) and node.attr == "_approve_workspace"
    ]
    windows = [
        node
        for node in ast.walk(body)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "WorkspaceWindow"
    ]
    if not len(calls) == len(uses) == len(windows) == 1:
        return ["count"]
    given = {word.arg: word.value for word in windows[0].keywords}
    agree = given.get("on_approve")
    if not (isinstance(agree, ast.Lambda) and agree.body is calls[0]):
        return ["not the button"]
    # 視窗畫的那一份請求與那一個租約（ADR-0398），一起交出去
    shown = [ast.unparse(value) for value in [*windows[0].args[1:], given["offer"]]]
    handed = [ast.unparse(value) for value in calls[0].args]
    stored = [
        node.id
        for node in ast.walk(body)
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)
    ]
    same = shown == handed and [stored.count(name) for name in handed] == [1, 1]
    return [] if same and not calls[0].keywords else ["another one"]


def _source_of(name: str) -> str:
    return next(path for path in _sources() if path.name == name).read_text(encoding="utf-8")


def test_only_the_agree_button_starts_on_a_workspace() -> None:
    assert _agree_problems(_source_of("app.py")) == []


_AGREE = """
def _sync_approval(self):
    pending = self._gate.current
    if kind == WINDOW_WORKSPACE:
        offer = self._lease_offers.offer_with_folder(pending.plan)
        self._approval = WorkspaceWindow(
            self._root,
            pending,
            offer=offer,
            on_approve=lambda: self._approve_workspace(pending, offer),
            on_reject=lambda: self._service.reject(pending.job_id),
        )
"""


@pytest.mark.parametrize(
    ("old", "new", "problems"),
    [
        ("", "", []),
        ("    if kind", "    self._approve_workspace(pending, offer)\n    if kind", ["count"]),
        ("lambda: self._approve_workspace(pending, offer)", "self._approve_workspace", ["count"]),
        ("lambda: self._approve_workspace", "self._approve_workspace", ["not the button"]),
        ("lambda: self._service.reject(pending.job_id)", "self._approve_workspace", ["count"]),
        ("on_approve", "on_shown", ["not the button"]),
        ("workspace(pending, offer)", "workspace(self._gate.current, offer)", ["another one"]),
        ("    if kind", "    pending = self._gate.current\n    if kind", ["another one"]),
        ("offer=offer", "offer=None", ["another one"]),
        ("workspace(pending, offer)", "workspace(pending, self._make())", ["another one"]),
        ("        self._approval =", "        offer = other\n        self._approval =", ["another one"]),
    ],
)
def test_the_agree_check_catches_a_way_around(old: str, new: str, problems: list[str]) -> None:
    assert _agree_problems(_AGREE.replace(old, new, 1) if old else _AGREE) == problems


def _making_problems(source: str) -> list[str]:
    """``_look`` 的第一件事：要新建的，先看有沒有取消，再建；在任何檢查之前，只建一次。"""
    look = _function(source, "_look")
    first = look.body[0]
    makes = [
        node
        for node in ast.walk(look)
        if isinstance(node, ast.Attribute) and node.attr == "create_exec_folder"
    ]
    if len(makes) != 1:
        return ["count"]
    if not (
        isinstance(first, ast.If)
        and ast.unparse(first.test) == "self._request.builds"
        and not first.orelse
        and any(node is makes[0] for node in ast.walk(first))
    ):
        return ["first"]
    stop = "if progress['cancelled']():\n    raise Refused('cancelled')"
    return [] if ast.unparse(first.body[0]) == stop else ["cancelled"]


def test_a_folder_is_made_first_and_only_if_it_was_not_cancelled() -> None:
    assert _making_problems(_source_of("workspace_window.py")) == []


_MAKING = """
def _look(self, **progress):
    if self._request.builds:
        if progress["cancelled"]():
            raise Refused("cancelled")
        *above, name = parts_of(self._request.folder)
        self._made = self._grants.create_exec_folder(join(*above), name)
    self._once |= self._grants.needs_scan(self._request.folder)
"""


@pytest.mark.parametrize(
    ("old", "new", "problems"),
    [
        ("", "", []),
        ("if self._request.builds:", "if True:", ["first"]),
        ("self._request.builds", "self._request.create", ["first"]),
        ("    if self._request.builds", "    look()\n    if self._request.builds", ["first"]),
        ('        if progress["cancelled"]():\n            raise Refused("cancelled")\n', "",
         ["cancelled"]),
        ('if progress["cancelled"]()', 'if not progress["cancelled"]()', ["cancelled"]),
        ("    self._once", "    self._grants.create_exec_folder(a, b)\n    self._once", ["count"]),
        ("    self._once", "    else:\n        pass\n    self._once", ["first"]),
    ],
)  # fmt: skip
def test_the_making_check_catches_a_way_around(old: str, new: str, problems: list[str]) -> None:
    assert _making_problems(_MAKING.replace(old, new, 1) if old else _MAKING) == problems


def _adds_with_a_scan(path: Path) -> list[str]:
    """``add(..., scan=...)`` 帶走訪結果開放：跳過「曾經可以跑程式」的重新走訪。

    ``add(**settings)`` 看不出帶了沒有，也算。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        path.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add"
        and any(keyword.arg in ("scan", None) for keyword in node.keywords)
    ]


def test_only_one_function_opens_with_a_scan_result() -> None:
    """走訪結果在哪裡都建得出來：只有 ``add_plain`` 能拿它開放（pi 審 3b L6）。"""
    assert [call for path in _sources() for call in _adds_with_a_scan(path)] == ["scan_window.py"]


# 建身分、改權限、進名單各只有一處（ADR-0353 PR 4b）：跳過其中一步就不是完整的開放或收回
_CAGE_STEPS = {
    # 定期檢查（ADR-0353 PR 4e）：能停用的、能記「看過了」的
    "stop_using": {("cage_watch.py", "CageWatch._stop")},
    "accept_baseline": {("cage_watch.py", "CageWatch.accept")},
    "save_baseline": {("cages.py", "CageKeeper._make"), ("grants.py", "GrantBook.accept_baseline")},
    "start_reopening": {("cages.py", "CageKeeper.open_executable")},
    "begin_executable": {("cages.py", "CageKeeper.open_executable")},
    "finish_executable": {("cages.py", "CageKeeper.open_executable.finish")},
    "create_identity": {("cages.py", "CageKeeper._make")},
    "delete_identity": {("cages.py", "CageKeeper._delete_identity")},
    "lock_folder": {
        ("cage_folder.py", "SharedFolder._put_back"),
        ("cages.py", "<module>"),
        ("cages.py", "CageKeeper._make"),
    },
    "tidy_folder": {("cages.py", "<module>"), ("cages.py", "CageKeeper._close")},
    "set_permissions": {
        ("cage_folder.py", "lock_folder.visit"),
        ("cage_folder.py", "_Tidy.close"),
        ("cages.py", "CageKeeper._release"),
    },
    "WindowsCageApi": {
        ("app.py", "<module>"),
        ("app.py", "main"),
        ("cage_api.py", "WindowsItem.__init__"),
    },
}


# 開籠子程式、停止、改 WinSta0 各只有一處（ADR-0353 PR 4c-2）：核對與紀錄都在那條路上
_PROGRAM_STEPS = {
    "make_job": {("cage_launch.py", "Launcher.create")},
    "make_desk": {("cage_launch.py", "Desks.enter")},
    "set_station_security": {
        ("cage_launch.py", "Desks.leave"),
        ("cage_launch.py", "Desks._let_in"),
    },
    "resume_thread": {("runs.py", "Runs._launch")},
    # 指令只進籠子的環境變數；籠子只能讀的資料夾只有補丁那一個
    "start_line": {("cage_launch.py", "<module>"), ("cage_launch.py", "Launcher._program")},
    "SharedFolder": {("app.py", "<module>"), ("app.py", "_make_runs")},
    "end_job": {("runs.py", "Runs._mark")},
    "last_look": {
        ("run_jobs.py", "RunJobs._start"),
        ("runs.py", "Runs._launch"),
        ("runs.py", "Runs._launch_when_clean"),
        ("runs.py", "Runs.start"),
    },
    # 交給 Runs 的只能是核對過的；誰能說「乾淨了」、誰能停一個
    "Approved": {
        ("run_jobs.py", "<module>"),
        ("run_jobs.py", "RunJobs._start"),
        ("runs.py", "_Run"),
        ("runs.py", "Runs.start"),
    },
    "settle": {("runs.py", "Runs._settle")},
    "stop_one": {
        ("run_jobs.py", "RunJobs.handle"),
        ("service.py", "HelperService._cancel"),
        ("service.py", "HelperService.stop_program"),
    },
    # 人按了核准：只有主視窗的「核准」鍵（PR 4d）。Touka 的工作、每一輪的更新都叫不到
    "_approve_run": {("app.py", "MainWindow._sync_approval")},
    "approve_run": {("app.py", "MainWindow._approve_run")},
    "_start_run": {("service.py", "HelperService.approve_run")},
    # 主視窗那一列的「停止」（PR 4d）
    "stop_program": {("app.py", "MainWindow.__init__")},
    "stop_programs": {
        ("service.py", "HelperService.replace_client"),
        ("service.py", "HelperService._abandon_work"),
        ("service.py", "HelperService.request_close"),
        ("app.py", "MainWindow.__init__"),
        ("app.py", "MainWindow._stop_all"),
    },
    "Launcher": {
        ("app.py", "<module>"),
        ("app.py", "_make_runs"),
        ("runs.py", "<module>"),
        ("runs.py", "RunTools"),
    },
    "WindowsLaunchApi": {("app.py", "<module>"), ("app.py", "_make_runs")},
    "WindowsSweepApi": {("app.py", "<module>"), ("app.py", "_make_runs")},
}


@pytest.mark.parametrize("name", sorted(_PROGRAM_STEPS))
def test_each_step_of_a_program_has_one_caller(name: str) -> None:
    places = {
        (path.name, where)
        for path in _sources()
        for where in _uses_of(ast.parse(path.read_text(encoding="utf-8")), name)
    }
    assert places == _PROGRAM_STEPS[name]


def test_the_real_helper_does_not_count_sleep() -> None:
    """沒有接上醒著的時鐘的話，會安靜地退回一般時鐘：睡醒就全部停掉（ADR-0353 PR 4d）。"""
    (app,) = (path for path in _sources() if path.name == "app.py")
    given = {
        getattr(node.func, "id", ""): {k.arg: ast.unparse(k.value) for k in node.keywords}
        for node in ast.walk(ast.parse(app.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") in {"RunUntil", "CageWatch"}
    }
    assert given["RunUntil"]["awake"] == "winapi.awake_seconds"
    # 定期檢查的：問不到時接著走，不換成別的時鐘的數字（ADR-0353 PR 7-0）
    assert given["CageWatch"]["clock"] == "AwakeClock(winapi.awake_seconds, time.monotonic)"


def test_only_one_folder_of_the_helper_is_shared_with_the_cages() -> None:
    """指到小幫手資料夾本身的話，配對的權杖就開放出去，整個資料夾還會被換掉。"""
    (app,) = (path for path in _sources() if path.name == "app.py")
    source = app.read_text(encoding="utf-8")
    calls = [node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Call)]
    shared = [call for call in calls if ast.unparse(call.func) == "SharedFolder"]
    assert [ast.unparse(call.args[1]) for call in shared] == ["helper_dir / 'cage-python'"]
    # 要跑的位置每次都看磁碟
    assert source.count("place=lambda path: place_to_run(cage_api, path),") == 1


@pytest.mark.parametrize("name", sorted(_CAGE_STEPS))
def test_each_step_of_a_cage_has_one_caller(name: str) -> None:
    places = {
        (path.name, where)
        for path in _sources()
        for where in _uses_of(ast.parse(path.read_text(encoding="utf-8")), name)
    }
    assert places == _CAGE_STEPS[name]


# --- 開租約只有兩條路：系統匣 → 確認框 → 開始（ADR-0353 PR 3c-2）；Touka 送來的「開放資料夾」視窗
# 寫著、人按了「同意」 → 資料夾開放好 → 開始（ADR-0398）。第二條的順序另外由
# test_touka_local_agreed_lease.py 證明 ---

# 名稱 → 唯一准出現的地方（檔案、類別.函式）；定義本身不算
_LEASE_STEPS = {
    "_run_tray_steps": {("app.py", "MainWindow._build_tray_menu")},
    # 定義與選單（tray.py 的模組層）、處理的地方與它的匯入
    "STEP_LEASE": {
        ("tray.py", "<module>"),
        ("app.py", "<module>"),
        ("app.py", "MainWindow._run_tray_steps"),
    },
    "ask_to_start": {("app.py", "MainWindow._run_tray_steps")},
    "start_lease": {
        ("lease_panel.py", "LeasePanel.ask_to_start"),
        ("lease_offer.py", "LeaseOffers.start_offered"),
        # 請求裡那一格的名稱
        ("protocol.py", "<module>"),
    },
    "WORKSPACE_START_LEASE": {
        ("protocol.py", "<module>"),
        ("workspace.py", "<module>"),
        ("workspace.py", "verify_workspace"),
    },
    "start_offered": {("workspace_window.py", "WorkspaceScanWindow._opened")},
    "offer_with_folder": {("app.py", "MainWindow._sync_approval")},
    "offer_agreed": {("app.py", "MainWindow._approve_workspace")},
    "mark_agreed": {("lease_offer.py", "LeaseOffers.offer_agreed")},
    "prepare": {
        ("lease.py", "LeaseBook.start_lease"),
        ("lease_panel.py", "LeasePanel.ask_to_start"),
        ("lease_offer.py", "LeaseOffers.offer_with_folder"),
        # 剛好同名：檢查資料夾之前先放東西的那個參數
        ("cages.py", "CageKeeper.scan"),
    },
    "LeaseOffers": {
        ("app.py", "<module>"),
        ("app.py", "MainWindow.__init__"),
        ("workspace_window.py", "<module>"),
        ("workspace_window.py", "WorkspaceScanWindow.__init__"),
    },
}


def _uses_of(tree: ast.AST, name: str) -> list[str]:
    """``name`` 每出現一次，記它所在的位置（類別.函式；模組層是 ``<module>``）。

    呼叫、當成值傳、匯入（含改名）、寫成字串（``getattr``）都算。
    """
    found: list[str] = []

    def used(node: ast.AST) -> bool:
        return (
            (isinstance(node, ast.Attribute) and node.attr == name)
            or (isinstance(node, ast.Name) and node.id == name)
            or (isinstance(node, ast.ImportFrom) and any(a.name == name for a in node.names))
            or (isinstance(node, ast.Constant) and node.value == name)
            # 檔名常常夾在別的字裡（f-string、加了 .new）
            or ("." in name and isinstance(node, ast.Constant) and name in str(node.value))
        )

    def visit(node: ast.AST, owner: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
                visit(child, child.name if owner == "<module>" else f"{owner}.{child.name}")
                continue
            if used(child):
                found.append(owner)
            visit(child, owner)

    visit(tree, "<module>")
    return found


def test_the_code_never_presses_its_own_menu() -> None:
    """``menu.invoke(1)`` 等於替人按了「開始租約」，上面的名單看不出來。"""
    for path in _sources():
        assert _uses_of(ast.parse(path.read_text(encoding="utf-8")), "invoke") == [], path.name


@pytest.mark.parametrize("name", sorted(_LEASE_STEPS))
def test_each_step_to_a_lease_has_one_caller(name: str) -> None:
    """Touka 的工作、開放請求、狀態造成的浮出、主視窗每一輪的更新都叫不到。"""
    places = {
        (path.name, where)
        for path in _sources()
        for where in _uses_of(ast.parse(path.read_text(encoding="utf-8")), name)
    }
    assert places == _LEASE_STEPS[name]


def _confirm_problems(
    source: str, ask: str = "ask_to_start", act: str = "start_lease"
) -> list[str]:
    """``ask`` 一定先問、預設停在取消、沒按確定就回去，才呼叫 ``act``。

    真的按確認框的測試只在 Windows 跑，CI 沒有；這裡看寫法，哪裡都跑得到。
    """
    asks = [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef) and node.name == ask
    ]
    if len(asks) != 1:
        return [ask]
    body = asks[0].body
    text = [ast.unparse(node) for node in body]
    # 一定會走到：在最外層的 with 裡，不在 if 裡；答案只有這一個來源
    boxes = [
        (i, inner.value)
        for i, node in enumerate(body)
        if isinstance(node, ast.With)
        for inner in node.body
        if isinstance(inner, ast.Assign)
        and ast.unparse(inner.targets[0]) == "confirmed"
        and isinstance(inner.value, ast.Call)
        and ast.unparse(inner.value.func) == "messagebox.askokcancel"
    ]
    asked = [i for i, _ in boxes]
    answers = [
        node
        for node in ast.walk(asks[0])
        if isinstance(node, ast.Name)
        and node.id == "confirmed"
        and not isinstance(node.ctx, ast.Load)
    ]
    back = [i for i, part in enumerate(text) if part == "if not confirmed:\n    return"]
    starts = [i for i, part in enumerate(text) if act in part]
    problems = []
    if not (len(asked) == len(back) == len(starts) == 1 and asked < back < starts):
        problems.append("order")
    if len(answers) != 1:
        problems.append("answer")
    # 做的是人在確認框上看到的那一份：只傳一個名字，整個函式只指定過一次
    given = [
        [*call.args, *(word.value for word in call.keywords)]
        for node in body
        for call in ast.walk(node)
        if isinstance(call, ast.Call) and ast.unparse(call.func).endswith(f".{act}")
    ]
    names = [
        values[0].id for values in given if len(values) == 1 and isinstance(values[0], ast.Name)
    ]
    stored = [argument.arg for argument in asks[0].args.args] + [
        node.id
        for node in ast.walk(asks[0])
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)
    ]
    if len(names) != len(given) or any(stored.count(name) != 1 for name in names):
        problems.append("asked again")
    if not any(
        word.arg == "default" and ast.unparse(word.value) == "'cancel'"
        for _, box in boxes
        for word in box.keywords
    ):
        problems.append("default")
    return problems


def test_a_lease_starts_only_after_the_confirm() -> None:
    panel = next(path for path in _sources() if path.name == "lease_panel.py")
    assert _confirm_problems(panel.read_text(encoding="utf-8")) == []


_ASK = """
def ask_to_start(self):
    ticket = self._lease.prepare()
    with self._dialogs.showing():
        confirmed = messagebox.askokcancel(TITLE, text, default="cancel")
    if not confirmed:
        return
    self._lease.start_lease(ticket)
"""


@pytest.mark.parametrize(
    ("old", "new", "problems"),
    [
        ("", "", []),
        ("    if not confirmed:\n        return\n", "", ["order"]),
        ("if not confirmed", "if confirmed", ["order"]),
        ('default="cancel"', 'default="ok"', ["default"]),
        ('default="cancel")', 'default="ok")\n        log(default="cancel")', ["default"]),
        ('default="cancel")', 'default="cancel") or fast', ["order", "default"]),
        ("    if not confirmed:", "    confirmed = True\n    if not confirmed:", ["answer"]),
        (
            "    self._lease.start",
            "    ticket = self._lease.prepare()\n    self._lease.start",
            ["asked again"],
        ),
        ("start_lease(ticket)", "start_lease(self._lease.prepare())", ["asked again"]),
        (
            "    if not confirmed:",
            "        ticket = self._lease.prepare()\n    if not confirmed:",
            ["asked again"],
        ),
        (
            "    with self._dialogs.showing():\n        confirmed",
            "    confirmed = True\n    if warn:\n        confirmed",
            ["order", "answer", "default"],
        ),
        (', default="cancel"', "", ["default"]),
        ("    if not", "    self._lease.start_lease(ticket)\n    if not", ["order"]),
    ],
)
def test_the_confirm_check_notices(old: str, new: str, problems: list[str]) -> None:
    assert _confirm_problems(_ASK.replace(old, new) if old else _ASK) == problems


@pytest.mark.parametrize(
    ("source", "where"),
    [
        ("go = panel.start_lease", ["<module>"]),
        ("def f():\n    p.start_lease(t)", ["f"]),
        (
            "class LeasePanel:\n    def tick(self):\n        self._lease.start_lease(t)",
            ["LeasePanel.tick"],
        ),
        ("class C:\n    go = start_lease", ["C"]),
        ("def f():\n    def g():\n        p.start_lease(t)", ["f.g"]),
        ("from x import start_lease as s", ["<module>"]),
        ("def f():\n    getattr(p, 'start_lease')(t)", ["f"]),
    ],
)
def test_the_caller_check_names_each_place(source: str, where: list[str]) -> None:
    assert _uses_of(ast.parse(source), "start_lease") == where


# --- 換版本只有兩條路：主視窗的按鈕，和新版一開就壞時啟動檔問的那一次（ADR-0358）---

_SWITCH_STEPS = {
    "switch_to": {("rollback_panel.py", "RollbackPanel.ask_to_switch")},
    # 寫指標的函式與檔名：安裝程式、換回上一版、讀的那一處
    "durable_replace_text": {
        ("install.py", "install_version"),
        ("__main__.py", "<module>"),
        ("rollback.py", "<module>"),
        ("rollback.py", "VersionBook._point_to"),
        # 開放名單：收回存到一半失敗，也要讀得到原本的（ADR-0353 PR 4b）
        ("grants.py", "<module>"),
        ("grants.py", "GrantBook._save"),
    },
    "_point_to": {
        ("rollback.py", "VersionBook.switch_to"),
        ("rollback.py", "VersionBook.adopt"),
    },
    "POINTER_FILE": {
        ("__main__.py", "<module>"),
        ("install.py", "install_version"),
        ("rollback.py", "VersionBook._point_to"),
        ("versions.py", "<module>"),
        ("versions.py", "read_pointer"),
    },
    "current.json": {("versions.py", "<module>")},
    # 主視窗真的放了版本列，也真的知道自己是哪一版（不然按鈕永遠不出現）
    "RollbackPanel": {("app.py", "<module>"), ("app.py", "MainWindow.__init__")},
    "running_digest": {("app.py", "main")},
    # 更新（ADR-0358 B）：按鈕 →（換不回來的先問）→ 背景下載並放好 → 視窗的執行緒換指標
    "_ask_one_way": {("update_panel.py", "UpdatePanel.ask_to_update")},
    "agree": {
        ("update_panel.py", "UpdatePanel.ask_to_update"),
        ("update_panel.py", "UpdatePanel._ask_one_way"),
    },
    "bring": {("update_desk.py", "UpdateDesk.agree")},
    "fetch": {("update_desk.py", "bring")},
    "_brought": {("update_desk.py", "UpdateDesk.tick")},
    "adopt": {("update_desk.py", "UpdateDesk._brought")},
    # 版本資料夾只有安裝程式與更新放、只有換上新版之後刪；另一個是給籠子讀的補丁
    "place_files": {
        ("cage_folder.py", "<module>"),
        ("cage_folder.py", "SharedFolder._put_back"),
        ("install.py", "install_version"),
        ("update_desk.py", "<module>"),
        ("update_desk.py", "bring"),
    },
    "write_synced": {("fsops.py", "place_files")},
    "remove_tree": {
        ("fsops.py", "clear"),
        ("fsops.py", "remove_tree"),
        ("rollback.py", "<module>"),
        ("rollback.py", "VersionBook.adopt"),
    },
    "UpdatePanel": {("app.py", "<module>"), ("app.py", "MainWindow.__init__")},
    "_make_update_desk": {("app.py", "main")},
}


@pytest.mark.parametrize("name", sorted(_SWITCH_STEPS))
def test_each_step_to_another_version_has_one_caller(name: str) -> None:
    places = {
        (path.name, where)
        for path in _sources()
        for where in _uses_of(ast.parse(path.read_text(encoding="utf-8")), name)
    }
    assert places == _SWITCH_STEPS[name]


@pytest.mark.parametrize(
    ("module", "known_by"),
    [
        ("rollback", {"app.py", "rollback_panel.py", "update_desk.py", "view.py"}),
        ("rollback_panel", {"app.py"}),
        ("update_choices", {"app.py", "update_desk.py"}),
        ("update_desk", {"app.py", "update_panel.py", "update_text.py"}),
        ("update_panel", {"app.py"}),
        ("update_text", {"update_panel.py"}),
        (
            "updater",
            {"update_choices.py", "update_desk.py", "update_panel.py", "update_text.py"},
        ),
    ],
)
def test_only_the_window_knows_the_switch(module: str, known_by: set[str]) -> None:
    """service、connection、protocol 這些收 Touka 訊息的檔碰不到換版與更新。只為了型別的也算。"""
    importers = set()
    for path in _sources():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                names = {str(node.module), *(f"{node.module}.{a.name}" for a in node.names)}
            elif isinstance(node, ast.Import):
                names = {alias.name for alias in node.names}
            else:
                continue
            if f"{OWN_PACKAGE}.{module}" in names:
                importers.add(path.name)
    assert importers == known_by


def test_no_code_handles_every_record_at_once() -> None:
    """「重設所有紀錄」寫成 ``glob("*.json")`` 的話，會把版本的指標一起刪掉，小幫手就打不開。"""
    for path in _sources():
        assert "*.json" not in path.read_text(encoding="utf-8"), path.name


def test_a_switch_happens_only_after_the_confirm() -> None:
    panel = next(path for path in _sources() if path.name == "rollback_panel.py")
    source = panel.read_text(encoding="utf-8")
    assert _confirm_problems(source, "ask_to_switch", "switch_to") == []


def _update_button_problems(source: str) -> list[str]:
    """換不回來的更新一定走確認框那條路；``ask_to_update`` 直接同意的只有換得回來的。"""
    button = next(
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef) and node.name == "ask_to_update"
    )
    last = ast.unparse(button.body[-1])
    wanted = "if plan.one_way:\n    self._ask_one_way(plan)\nelse:\n    self._desk.agree(plan)"
    others = sum(ast.unparse(node).count("agree") for node in button.body[:-1])
    return ["button"] * (last != wanted or others > 0) + _confirm_problems(
        source, "_ask_one_way", "agree"
    )


def test_an_update_without_a_way_back_is_asked_first() -> None:
    panel = next(path for path in _sources() if path.name == "update_panel.py")
    source = panel.read_text(encoding="utf-8")
    assert _update_button_problems(source) == []
    for old, new, problem in (
        ("if plan.one_way:", "if not plan.one_way:", "button"),
        (
            "        if plan.one_way:",
            "        self._desk.agree(plan)\n        if plan.one_way:",
            "button",
        ),
        ('default="cancel"', 'default="ok"', "default"),
        ("        if not confirmed:\n            return\n", "", "order"),
    ):
        assert source.count(old) == 1, old
        assert problem in _update_button_problems(source.replace(old, new)), old


# --- 更新的連線：驗證照 Python 的預設，只連 GitHub 官方頁面（ADR-0358 B）---

# 整個類別照這樣寫：少一句，或多給一個參數，驗證就可能不見
_TLS_CLASS = """class _Connection(http.client.HTTPSConnection):

    def __init__(self, deadline: Deadline) -> None:
        self._tls = ssl.create_default_context()
        super().__init__(HOST, _PORT, timeout=_CONNECT_SECONDS, context=self._tls)
        self._deadline = deadline

    def connect(self) -> None:
        http.client.HTTPConnection.connect(self)
        secure = self._tls.wrap_socket(self.sock, server_hostname=HOST, \
do_handshake_on_connect=False)
        self.sock = secure
        secure.settimeout(_READ_SECONDS)
        self._deadline.attach(secure)
        if self._deadline.expired:
            raise TimeoutError
        secure.do_handshake()"""
# 檔案 → 模組層的名字與它唯一的值
_WHERE_TO = {
    "updater.py": {
        "HOST": "'raw.githubusercontent.com'",
        "_PORT": "443",
        "_ROOT": "'/OtohaTouka/Touka/'",
        "_FOLDER": "'/ToukaLocal/'",
        "_RELEASES": (
            "{name: f'refs/heads/{name}{_FOLDER}release.json' for name in ('main', 'dev')}"
        ),
        "BRANCHES": "tuple(_RELEASES)",
    },
    "connection.py": {"TOUKA_HOST": "'127.0.0.1'"},
}
# 名字 → 唯一准出現的地方與次數（匯入那一行不算）
_EXACTLY = {
    # 按鈕：同一個函式裡再接一次（計時器、勾選框）也不行
    "ask_to_switch": [("rollback_panel.py", "RollbackPanel.__init__")],
    "ask_to_update": [("update_panel.py", "UpdatePanel.__init__")],
    "choose": [("update_desk.py", "UpdateDesk.choose"), ("update_panel.py", "UpdatePanel._choose")],
    # 主視窗把它交給更新列就放手，收 Touka 狀態的地方拿不到
    "updates": [("app.py", "MainWindow.__init__")] * 2,
    # 每一種連線：改走明文、多連一個主機都要先改這裡
    "HTTPConnection": [
        ("connection.py", "_DeadlineConnection"),
        ("updater.py", "_Connection.connect"),
    ],
    "_DeadlineConnection": [("connection.py", "_DeadlineHandler.http_open")],
    "_opener": [
        ("connection.py", "ToukaClient.__init__"),
        ("connection.py", "ToukaClient._exchange"),
    ],
    "_exchange": [("connection.py", "ToukaClient._post")],
    "_DeadlineRequest": [
        ("connection.py", "ToukaClient._post"),
        ("connection.py", "_DeadlineHandler.http_open"),
    ],
    "ssl": [("updater.py", "_Connection.__init__")],
    "HTTPSConnection": [("updater.py", "_Connection")],
    "_tls": [("updater.py", "_Connection.__init__")] * 2 + [("updater.py", "_Connection.connect")],
    "_Connection": [("updater.py", "Session.__init__")],
    "build_opener": [("connection.py", "make_opener")],
    "make_opener": [("connection.py", "ToukaClient.__init__")],
    # 參數的型別也算
    "Session": [
        ("update_desk.py", "<module>"),
        ("update_desk.py", "survey"),
        ("update_desk.py", "bring"),
        ("update_desk.py", "UpdateDesk.__init__"),
        ("update_desk.py", "UpdateDesk.__init__"),
        ("update_desk.py", "UpdateDesk._start"),
    ],
}


def _source_of(name: str) -> str:
    return (ROOT / "touka_local" / name).read_text(encoding="utf-8")


def _tls_problems(source: str) -> list[str]:
    tree = ast.parse(source)
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "_Connection"]
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef | ast.FunctionDef) and ast.get_docstring(node):
            node.body = node.body[1:]
    if [ast.unparse(node) for node in classes] != [_TLS_CLASS]:
        return ["class"]
    return []


def test_the_update_checks_who_it_talks_to() -> None:
    source = _source_of("updater.py")
    assert _tls_problems(source) == []
    for old, new in (
        ("create_default_context()", "create_default_context(cadata=x)"),
        ("ssl.create_default_context()", "ssl._create_unverified_context()"),
        ("server_hostname=HOST, ", ""),
        ("context=self._tls", "context=None"),
        ("        secure.do_handshake()\n", ""),
        ("        self.sock = secure\n", ""),
    ):
        assert old in source, old
        assert _tls_problems(source.replace(old, new)) == ["class"], old


@pytest.mark.parametrize("file_name", sorted(_WHERE_TO))
def test_the_addresses_are_fixed(file_name: str) -> None:
    source = _source_of(file_name)
    found = {
        node.target.id: ast.unparse(node.value)
        for node in ast.parse(source).body
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value
    }
    wanted = _WHERE_TO[file_name]
    assert {name: found[name] for name in wanted} == wanted
    stored = [
        node.id
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)
    ]
    assert all(stored.count(name) == 1 for name in wanted)


@pytest.mark.parametrize("name", sorted(_EXACTLY))
def test_the_buttons_and_the_connections_have_one_place(name: str) -> None:
    places = [
        (path.name, where)
        for path in _sources()
        if path.name != "winapi.py"
        for where in _uses_of(ast.parse(path.read_text(encoding="utf-8")), name)
    ]
    assert sorted(places) == sorted(_EXACTLY[name])


# --- 從哪裡載入程式（ADR-0358）---


@pytest.mark.parametrize(
    "source",
    [
        "import sys\nsys.path[0] = 'x'",
        "import sys\nsys.path.append('x')",
        "import sys\nsys.path[:] = []",
        "import sys\nsys.meta_path.clear()",
        "import sys\nsys.path_hooks",
        "import sys\nsys.modules",
        "import sys\nsys.dont_write_bytecode = True",
        "import sys\nsys.pycache_prefix = 'x'",
        "import sys as s\ns.path[0] = 'x'",
        "import sys\nm = sys\nm.path[0] = 'x'",
        "from sys import path",
        "from sys import modules as m",
        "from os import sys as s",
        "from threading import _sys as s",
        "from touka_local.settings import sys",
        "from dataclasses import inspect",
        "import os\nos.sys.path",
        "import logging\nlogging.sys.argv",
        "import threading\nthreading._sys.path",
        "import dataclasses\ndataclasses.inspect.importlib.import_module('x')",
        "import dataclasses\ndataclasses.inspect.builtins.print('x')",
        "import touka_local\ntouka_local.__path__.append('x')",
        "__path__.append('x')",
        "import touka_local\ntouka_local.__loader__",
        "import touka_local\ntouka_local.__spec__.loader",
        "loader.load_module()",
        "loader.exec_module(m)",
        "import versions",
        "from versions import open_current",
    ],
)
def test_guard_catches_changes_to_where_code_comes_from(source: str, tmp_path: Path) -> None:
    for path in (tmp_path / "other.py", ROOT / "touka_local" / "app.py", tmp_path / "__main__.py"):
        assert violations_in(path, source) != []


def test_guard_allows_the_sys_the_helper_reads(tmp_path: Path) -> None:
    source = "import sys\n" + "\n".join(f"sys.{name}" for name in sorted(ALLOWED_SYS_ATTRIBUTES))
    assert violations_in(tmp_path / "other.py", source) == []


_EXCEPTION = "sys.dont_write_bytecode = True\n"


@pytest.mark.parametrize("path", sorted(LOADER_STATEMENTS), ids=lambda path: path.name)
@pytest.mark.parametrize(
    ("old", "new"),
    [
        (_EXCEPTION, ""),
        (_EXCEPTION, _EXCEPTION * 2),
        (_EXCEPTION, "def f():\n    sys.dont_write_bytecode = True\n"),
        ("sys.path", "sys.path_hooks"),
        (_EXCEPTION, _EXCEPTION + "sys.path.insert(0, 'x')\n"),
        (_EXCEPTION, _EXCEPTION + "sys.path[0] = 'x'\n"),
    ],
)
def test_the_two_exceptions_are_exact(path: Path, old: str, new: str) -> None:
    source = ast.unparse(ast.parse(path.read_text(encoding="utf-8")))
    # 縮排在 if 或 try 裡，換行後要對齊
    line = next(part for part in source.splitlines() if part.strip() == _EXCEPTION.strip())
    indent = line[: len(line) - len(line.lstrip())]
    changed = source.replace(indent + old, "".join(indent + x for x in new.splitlines(True)), 1)
    if changed == source:
        changed = source.replace(old, new, 1)
    assert changed != source
    assert violations_in(path, source) == []
    assert violations_in(path, changed) != []


def test_the_installer_only_imports_two_helper_files() -> None:
    source = INSTALLER_FILE.read_text(encoding="utf-8")
    line = "from touka_local import fsops, versions\n"
    assert violations_in(INSTALLER_FILE, source) == []
    for other in (
        "from touka_local import fsops, versions, app\n",
        line + "import touka_local.app\n",
        line + "import touka_local.winapi as w\n",
        line + line,
        "",
    ):
        assert violations_in(INSTALLER_FILE, source.replace(line, other)) != []
