"""靈魂寫的指令：哪些收、在籠子裡怎麼開始（ADR-0353 PR 4c-1、4c-2）。

看不見的字元會讓人或審查員看到的和真的執行的不一樣，所以一律不收，不是挑出來標記。哪些算看不見
和檔名用同一個判斷（``paths.is_hidden_character``）。規則只有這一份：指令整串放在環境變數，籠子裡
的 ``cmd`` 照原樣跑，不轉碼、不跳脫、不寫成檔案。
"""

from __future__ import annotations

from typing import Final

from touka_local.errors import Refused
from touka_local.paths import is_hidden_character

MAX_COMMAND_BYTES: Final = 16 * 1024
# UTF-16 的單位。cmd 約 8,130 以上就跑不了，8,300 起什麼都不跑還回 0（2026-12-19 量過）
MAX_COMMAND_CHARS: Final = 7_000
# 沒有點的點字：不在「看不見」的表裡，看起來就是一個空白
_EMPTY_BRAILLE: Final = "\u2800"
# 換成值之後會被當成指令的；``|<>"`` 不能當檔名
_NAME_SYMBOLS: Final = frozenset("&^()%")


def check_command(text: str, given: str) -> None:
    """一行、長度、字元；``given`` 是輸入內容，可以多行。單獨的代理字元寫不成 UTF-8，也不收。"""
    # cmd 只跑第一行，後面的不見了也不報錯
    if "\n" in text or "\r" in text:
        raise Refused("run_command_lines")
    try:
        size = len((text + given).encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise Refused("run_command_text") from exc
    chars = len(text.encode("utf-16-le")) // 2
    if not text.strip() or chars > MAX_COMMAND_CHARS or size > MAX_COMMAND_BYTES:
        raise Refused("run_command_size")
    for character in text + given.replace("\r\n", "\n"):
        hidden = character not in "\t\n" and is_hidden_character(character)
        if hidden or character == _EMPTY_BRAILLE:
            raise Refused("run_command_text")


def check_names(command: str, place: str) -> None:
    """``echo %CD%`` 會先換成要跑的位置再解讀：路徑裡有符號就不收 ``%``。"""
    if "%" in command and _NAME_SYMBOLS & set(place):
        raise Refused("run_command_names")


# 現在的位置不是要跑的那個：指令沒有跑。靈魂的程式自己也回得出這個數字
NOT_THE_PLACE: Final = 190
# 1. 核對位置；2. 輸出改成 UTF-8，它印的那句交給 findstr 吃掉（籠子打不開 nul）；3. 另開一個 cmd 跑
# 指令：改編碼的那個 cmd 自己還會用舊的編碼印字。外層用 ``!名稱!``：整行的結構看完才換成值，值裡的
# 符號不會變成指令。內層關掉它，``/s`` 加最外層的引號就是「照原樣跑」
_STEPS: Final = (
    f'(if /i not "!CD!"=="!TOUKA_PLACE!" '
    f"(echo touka: this is not the folder to run in&exit {NOT_THE_PLACE}))",
    "chcp.com 65001|findstr.exe /c:touka",
    '"!ComSpec!" /d /s /e:on /v:off /c "!TOUKA_COMMAND!"',
)


def start_line(shell: str) -> str:
    """啟動的那一行。固定的：裡面沒有指令，也沒有資料夾的名稱。"""
    return f'"{shell}" /d /s /e:on /v:on /c "{"&".join(_STEPS)}"'


# 籠子裡的 Python 有兩件事做不了，pip、venv 都會因此失敗（12/09 第 0 步）：
# 權限 0o700 的資料夾連自己都進不去；查不了檔案在哪個磁碟代號，realpath 會出錯。
# 問別的說法要用 ctypes：一開始、還沒換掉任何東西時就載入完。它自己載入到一半也會問 Python
# 在哪裡（3.14.10），等程式要用才載入，會拿到只有一半的它，或和別的執行緒互等。
# venv 與 pip 開子程式時會拿掉或換掉 PYTHONPATH，補丁就不見了：開的時候補回去。pip 也用
# sitecustomize.py 隔離它的建置程式，所以做完自己的，接著做下一個。
# 順便建好暫存與模型快取的資料夾：指令清掉了也會回來，少了暫存 pip 就不能用
PYTHON_PATCH: Final = r"""
import _winapi, ntpath, os, sys
try:
    import ctypes
    from ctypes import wintypes as w
except ImportError:
    ctypes = None
_mkdir, _final = os.mkdir, ntpath._getfinalpathname
def mkdir(path, mode=0o777, *, dir_fd=None):
    return _mkdir(path, 0o777 if mode == 0o700 else mode, dir_fd=dir_fd)
def final(path):
    if isinstance(path, bytes):
        return os.fsencode(final(os.fsdecode(path)))
    try:
        return _final(path)
    except PermissionError:
        if ctypes is None:
            raise
        k = ctypes.WinDLL('kernel32', use_last_error=True)
        k.CreateFileW.restype = ctypes.c_void_p
        p, n = ctypes.c_void_p, w.DWORD
        k.CreateFileW.argtypes = [w.LPCWSTR, n, n, p, n, n, p]
        k.GetFinalPathNameByHandleW.argtypes = [ctypes.c_void_p, w.LPWSTR, w.DWORD, w.DWORD]
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        h = k.CreateFileW(os.fspath(path), 0x80, 7, None, 3, 0x02000000, None)
        if h in (None, ctypes.c_void_p(-1).value):
            raise
        try:
            b = ctypes.create_unicode_buffer(32768)
            if not k.GetFinalPathNameByHandleW(h, b, 32768, 2):
                raise
        finally:
            k.CloseHandle(h)
        for pair in os.environ.get('TOUKA_DRIVES', '').split(';'):
            device, _, letter = pair.partition('=')
            if letter and (b.value + '\\').lower().startswith(device.lower() + '\\'):
                return '\\\\?\\' + letter + b.value[len(device):]
        raise
_here, _start = ntpath.dirname(__file__), _winapi.CreateProcess
def start(*given):
    env = dict(os.environ if given[6] is None else given[6])
    name = next((one for one in env if one.upper() == 'PYTHONPATH'), 'PYTHONPATH')
    rest = env.get(name) or ''
    if _here in rest.split(';'):
        return _start(*given)
    env[name] = _here + ';' + rest if rest else _here
    return _start(*given[:6], env, *given[7:])
os.mkdir, ntpath._getfinalpathname, _winapi.CreateProcess = mkdir, final, start
try:
    for _name in 'TEMP', 'TOUKA_CACHE':
        os.makedirs(os.environ[_name], exist_ok=True)
    with open(ntpath.join(os.environ['TOUKA_CACHE'], '.gitignore'), 'x') as _file:
        _file.write('*')
except (KeyError, OSError):
    pass
for _next in (ntpath.join(_one, 'sitecustomize.py') for _one in sys.path if _one != _here):
    if ntpath.isfile(_next):
        with open(_next, 'rb') as _file:
            _code = compile(_file.read(), _next, 'exec')
        exec(_code, {'__name__': 'sitecustomize', '__file__': _next})
        break
"""
