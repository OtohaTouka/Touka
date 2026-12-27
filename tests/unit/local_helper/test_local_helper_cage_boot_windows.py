"""固定的那一行在真的 cmd 上跑（ADR-0353 PR 4c-2）：不建籠子、不連網，只寫暫存資料夾。"""

from __future__ import annotations

import os
import random
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

if sys.platform != "win32":
    pytest.skip("Windows cmd only", allow_module_level=True)

from touka_local.cage_boot import (
    MAX_COMMAND_BYTES,
    MAX_COMMAND_CHARS,
    NOT_THE_PLACE,
    PYTHON_PATCH,
    check_command,
    start_line,
)
from touka_local.cage_launch import Order, environment
from touka_local.cage_launch_api import WindowsLaunchApi
from touka_local.errors import Refused

from tests.support.links import make_dir_link

NO_WINDOW = 0x08000000
WINDOWS = WindowsLaunchApi().windows_folder()
SHELL = f"{WINDOWS}\\System32\\cmd.exe"
SOURCE = "utf-8"


class Cage:
    """和籠子裡一樣的環境變數（產品自己組的那一份），只是沒有籠子。"""

    def __init__(self, root: Path, name: str = "work") -> None:
        self.root = root
        self.work = root / name
        self.home = root / "Packages" / "cage" / "AC"
        self.patch = root / "cage-python"
        # 暫存的資料夾 Windows 建好了
        for folder in (self.work, self.home / "Temp", self.patch):
            folder.mkdir(parents=True, exist_ok=True)
        (self.patch / "sitecustomize.py").write_bytes(PYTHON_PATCH.encode())

    def values(self, command: str, place: Path | None = None) -> dict[str, str]:
        order = Order("cage", str(self.work), str(place or self.work), command, "", network=False)
        return environment(
            order,
            environ={},
            windows=WINDOWS,
            local_app_data=str(self.root),
            drives={},
            patch=str(self.patch),
        )

    def run(
        self,
        command: str,
        given: bytes = b"",
        *,
        place: Path | None = None,
        at: Path | None = None,
        line: str = "",
        **more: str,
    ) -> tuple[int, bytes]:
        """``place`` 是說好的位置，``at`` 是真的在哪裡開。"""
        done = subprocess.run(
            line or start_line(SHELL),
            input=given,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=NO_WINDOW,
            timeout=120,
            check=False,
            cwd=at or place or self.work,
            env=self.values(command, place) | more,
        )
        return done.returncode, done.stdout

    def alone(self, command: str, **more: str) -> tuple[int, bytes]:
        """直接交給一個 cmd，沒有固定的步驟。"""
        return self.run(command, line=f'"{SHELL}" /d /s /e:on /v:off /c "{command}"', **more)

    def all(self, commands: list[str]) -> list[tuple[int, bytes]]:
        with ThreadPoolExecutor(6) as pool:
            return list(pool.map(self.run, commands))


@pytest.fixture
def cage(tmp_path: Path) -> Cage:
    return Cage(tmp_path)


# 開頭、結尾、引號、括號、跳脫、變數：固定的步驟不能改變它們的意思
_WRITTEN = (
    *("else echo x", ")echo x", "(echo x", "|echo x", "&echo x", ":x", "@echo x", "rem x & echo y"),
    *(
        "echo a ^",
        "echo ^",
        "^",
        "echo a^^",
        'echo "x',
        'echo x"',
        '"',
        "echo \"a & b\" & echo 'c'",
    ),
    *(
        "if 1==1 (echo x) else echo y",
        "echo :)",
        "echo A & ) & echo B",
        "for %i in (1 2) do @echo %i",
    ),
    *("echo x & exit 3", "exit /b 4", "exit 190", "cmd /c exit 5", "call exit /b 6", "exit -1"),
    *(
        "echo a^&echo b",
        "echo a^&echo b| findstr .",
        "echo !CD! !PY! !",
        "echo %NOPE% 100%",
        "echo %%a",
    ),
    *("  echo lead", "echo trail   ", "echo a\tb", "set /a 3*4", "echo %ERRORLEVEL% %CD%"),
    *("cd nowhere & echo still", "cd nowhere && echo still", "cd .. && cd", "set TOUKA_COMMAND="),
    *(
        "echo one&&echo two||echo three",
        "echo (a) [b] {c} ~ ` @ # $ * + - . / ? < nofile",
        "type nofile",
    ),
    'echo a>"x y.txt"&type "x y.txt"&del "x y.txt"',
)


def test_it_means_the_same_as_to_a_plain_cmd(tmp_path: Path) -> None:
    """只差錯誤訊息的語言：固定的步驟已經把輸出改成 UTF-8。"""

    def both(at: int) -> tuple[tuple[int, bytes], tuple[int, bytes]]:
        one = Cage(tmp_path / str(at))
        return one.run(_WRITTEN[at]), one.alone(_WRITTEN[at])

    with ThreadPoolExecutor(6) as pool:
        got = list(pool.map(both, range(len(_WRITTEN))))
    wrong = {
        command: (ours, plain)
        for command, (ours, plain) in zip(_WRITTEN, got, strict=True)
        if ours[0] != plain[0] or (ours[1] != plain[1] and plain[1].isascii())
    }
    assert wrong == {}


def _odd_commands() -> list[str]:
    """收得下的字隨便排：符號多一點，有的剛好在長度的界線上。"""
    pick = random.Random(4)
    symbols = "&|<>^%!\"'()@=,;`~*?\\/:. \t“”’＂％＆中😀\u00a0\u3000"
    made = []
    for size in (*range(1, 60), 1_000, MAX_COMMAND_CHARS // 2):
        text = "".join(
            pick.choice(symbols) if pick.random() < 0.6 else chr(pick.randrange(0x21, 0xD7FF))
            for _ in range(size)
        )
        kept = "".join(one for one in text if _taken(one))
        made.append(f"x{kept}x")
    return [*made, "&^" * (MAX_COMMAND_CHARS // 2)]


def _taken(character: str) -> bool:
    try:
        check_command(f"x{character}x", "")
    except Refused:
        return False
    return True


def test_the_second_cmd_gets_exactly_what_was_checked(tmp_path: Path) -> None:
    """把第二個 cmd 換成只會印出自己命令列的程式：一字不差，內容沒有人執行。"""
    cage = Cage(tmp_path)
    show = tmp_path / "show"
    show.mkdir()
    (show / "sitecustomize.py").write_text(
        "import ctypes, os\n"
        "line = ctypes.WinDLL('kernel32').GetCommandLineW\n"
        "line.restype = ctypes.c_wchar_p\n"
        "os.write(1, line().encode('utf-8'))\n"
        "os._exit(0)\n",
        encoding=SOURCE,
    )
    python = sys._base_executable  # type: ignore[attr-defined]
    commands = _odd_commands()

    def shown(command: str) -> tuple[int, str]:
        code, out = cage.run(command, ComSpec=python, PYTHONPATH=str(show))
        return code, out.decode("utf-8")

    with ThreadPoolExecutor(6) as pool:
        got = list(pool.map(shown, commands))
    # 名稱後面 cmd 自己多加一個空白
    line = f'"{python}"  /d /s /e:on /v:off /c '
    assert got == [(0, f'{line}"{command}"') for command in commands]


def test_the_longest_command_really_runs(cage: Cage) -> None:
    """超過 cmd 的上限時什麼都不跑、還可能回 0：看的是印出來的，不是結束碼。"""
    text = "x" * (MAX_COMMAND_CHARS - 5)
    assert cage.run(f"echo {text}") == (0, f"{text}\r\n".encode())


def test_in_the_wrong_place_nothing_runs(tmp_path: Path) -> None:
    one = Cage(tmp_path)
    (one.work / "sub").mkdir()
    said = b"touka: this is not the folder to run in\r\n"
    ran = one.work / "sub" / "ran"
    for at, place in ((one.work, "sub"), (one.work / "sub", ".")):
        got = one.run("echo x>ran", place=one.work / place, at=at)
        assert got == (NOT_THE_PLACE, said)
    for missing in ({"TOUKA_PLACE": ""}, {"CD": "x"}):
        assert one.run("echo x>ran", at=one.work, **missing) == (NOT_THE_PLACE, said)
    assert not list(tmp_path.rglob(ran.name))


@pytest.mark.parametrize(
    "name", ["AI's ’n 中文 (y) & 100% ^x !CD! %CD%", "a&echo RAN&b", "x=y;,z !"]
)
def test_names_are_never_read_as_commands(tmp_path: Path, name: str) -> None:
    """位置的名稱可能是前一個程式取的。"""
    one = Cage(tmp_path, name)
    inside = one.work / f"{name} 2"
    inside.mkdir()
    assert one.run("echo fine", place=inside) == (0, b"fine\r\n")
    assert one.run("echo fine", place=inside, at=one.work)[0] == NOT_THE_PLACE
    code, out = one.run("cd", place=inside)
    assert (code, out.decode("utf-8")) == (0, f"{inside}\r\n")


def test_the_output_is_utf_8(cage: Cage) -> None:
    (cage.work / "相片 2026").mkdir()
    texts = ("echo 中文「引號」“curly”", "dir /b", "chcp", "dir /b | findstr 2026")
    got = [out.decode("utf-8").strip() for _code, out in cage.all(list(texts))]
    assert got[0] == "中文「引號」“curly”"
    assert got[1] == got[3] == "相片 2026"
    assert got[2].endswith("65001")


def test_codes_come_back_as_they_are(cage: Cage) -> None:
    codes = (0, 1, 7, 259, 9009)
    got = cage.all([f"cmd /c exit {code}" for code in codes])
    assert got == [(code, b"") for code in codes]


def test_a_program_in_the_folder_does_not_take_a_name_of_windows(cage: Cage) -> None:
    """``cmd`` 預設先跑目前資料夾裡同名的；固定的步驟、管線與 ``for /f`` 裡也不行。"""
    system = Path(WINDOWS, "System32")
    # 換成會印出使用者名稱的程式：跑到它就看得出來
    for name in ("chcp.com", "findstr.exe", "cmd.exe"):
        shutil.copy(system / "whoami.exe", cage.work / name)
    (cage.work / "whoami.bat").write_text("@echo MINE\r\n", encoding=SOURCE)
    commands = (
        "echo fine",
        "whoami",
        "whoami | findstr .",
        "for /f %i in ('whoami') do @echo %i",
        ".\\whoami",
        "cmd /c echo fine",
    )
    got = [out.strip() for _code, out in cage.all(list(commands))]
    assert got[0] == got[5] == b"fine"
    assert got[4] == b"MINE"
    assert got[1] == got[2]
    assert b"\\" in got[1], "系統的 whoami 印出電腦與使用者的名稱"
    assert got[3].split()[0] == got[1].split()[0]


_INPUTS = {
    "nothing": "",
    "no line break at the end": "a\r\nb",
    "one kind of line break": "中\n文\n",
    "the most": "x" * MAX_COMMAND_BYTES,
}


@pytest.mark.parametrize("given", _INPUTS.values(), ids=_INPUTS)
def test_the_input_arrives_byte_for_byte(cage: Cage, given: str) -> None:
    """固定的步驟不會吃掉，也不會等；說明裡教的寫檔方法就是這一個。"""
    ask = "import shutil,sys; shutil.copyfileobj(sys.stdin.buffer, open('a.txt','wb'))"
    assert cage.run(f'"{sys.executable}" -c "{ask}"', given.encode()) == (0, b"")
    assert (cage.work / "a.txt").read_bytes() == given.encode()
    # 不讀也不會卡住
    assert cage.run("echo fine", given.encode()) == (0, b"fine\r\n")


def test_python_can_be_given_as_input(cage: Cage) -> None:
    given = "for one in '中文':\n    print(one)\n"
    code, out = cage.run(f'"{sys.executable}" -', given.encode())
    assert (code, out.decode("utf-8").split()) == (0, ["中", "文"])


def test_quiet_error_handling_reaches_the_program(cage: Cage) -> None:
    """建立那一刻的設定，經過兩層 ``cmd`` 還在。只讀值，不讓程式當掉。"""
    ask = "import ctypes; print(ctypes.WinDLL('kernel32').GetErrorMode() & 3)"
    with WindowsLaunchApi().errors_stay_quiet():
        assert cage.run(f'"{sys.executable}" -c "{ask}"') == (0, b"3\r\n")


# --- Python 的補丁 ---


def _python(cage: Cage, code: str, *args: object, **more: str) -> str:
    done = subprocess.run(
        [sys.executable, "-c", code, *map(str, args)],
        env=cage.values("") | more,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return done.stdout


def test_the_python_patch_works_in_a_real_python(cage: Cage) -> None:
    """補丁裝上之後，一般的 Python 照常；權限 0o700 的資料夾變成一般的。"""
    check = (
        "import os, sys; os.mkdir(sys.argv[1], 0o700); open(sys.argv[1] + '/f', 'w').close();"
        "print(os.mkdir.__module__, os.path.realpath(sys.argv[1], strict=True))"
    )
    made = cage.root / "private"
    assert _python(cage, check, made) == f"sitecustomize {os.path.realpath(made)}\n"


# 籠子裡 Windows 不說檔案在哪個磁碟代號：Python 自己的那一個一律「沒有權限」，
# 補丁才會用到自己的做法。用 ``-S`` 開：補丁要在換掉之後才裝。
# ctypes 載入到一半會問 Python 自己在哪裡：3.14.10 的第一件事就是這個，舊的版本不會，所以補上
_IN_A_CAGE = """
import ntpath, os, sys
def refused(path):
    raise PermissionError(13, 'Permission denied', os.fspath(path), 5)
ntpath._getfinalpathname = refused
class Asks:
    def find_spec(self, name, path=None, target=None):
        if name == '_ctypes' and sys.argv[2] == 'missing':
            raise ImportError(name)
        if name == '_ctypes':
            os.path.realpath(sys.executable)
sys.meta_path.insert(0, Asks())
patch = os.path.join(os.environ['PYTHONPATH'].split(';')[0], 'sitecustomize.py')
with open(patch, 'rb') as file:
    code = compile(file.read(), patch, 'exec')
exec(code, {'__name__': 'sitecustomize', '__file__': patch})
link = sys.argv[1]
"""


def _in_a_cage(cage: Cage, code: str, ctypes: str = "there") -> list[str]:
    """回印出來的每一行。``link`` 是指到 ``target`` 的資料夾連結。"""
    target, link = cage.root / "target", cage.root / "link"
    target.mkdir()
    make_dir_link(link, target)
    drives = WindowsLaunchApi().drives()
    done = subprocess.run(
        [sys.executable, "-S", "-c", _IN_A_CAGE + code, str(link), ctypes],
        env=cage.values("") | {"TOUKA_DRIVES": ";".join(f"{d}={one}" for one, d in drives.items())},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert (done.returncode, done.stderr) == (0, "")
    return done.stdout.splitlines()


_TOGETHER = """
import importlib
from concurrent.futures import ThreadPoolExecutor
with ThreadPoolExecutor(3) as pool:
    names = ['ctypes', 'ctypes.wintypes', 'sysconfig']
    [*pool.map(importlib.import_module, names), *pool.map(os.path.realpath, [link] * 3)]
"""


@pytest.mark.parametrize(
    "first",
    ["import ctypes", "os.path.realpath(link)", _TOGETHER],
    ids=["ctypes", "a place", "threads"],
)
def test_the_patch_finds_where_a_file_really_is(cage: Cage, first: str) -> None:
    """程式先載入 ctypes、先問位置、好幾個執行緒一起，都不會當掉，問到的也對。"""
    ask = """
print(os.path.realpath(link, strict=True))
print(os.fsdecode(os.path.realpath(os.fsencode(link), strict=True)))
"""
    assert _in_a_cage(cage, f"{first}\n{ask}") == [os.path.realpath(cage.root / "target")] * 2


def test_ctypes_is_whole_before_any_program_asks_for_it(cage: Cage) -> None:
    """等程式要用才載入，別的執行緒會等在一半：開始之前就要載入完。"""
    assert _in_a_cage(cage, "print({'ctypes', 'ctypes.wintypes'} <= set(sys.modules))") == ["True"]


def test_without_ctypes_the_patch_says_what_windows_said(cage: Cage) -> None:
    """沒有 ctypes 的 Python：照 Windows 說的「沒有權限」；不嚴格的問法照樣跟著連結走。"""
    ask = """
print(os.path.basename(os.path.realpath(link)))
try:
    os.path.realpath(link, strict=True)
except PermissionError as error:
    print(error.winerror)
"""
    assert _in_a_cage(cage, ask, "missing") == ["target", "5"]


def test_python_makes_the_folders_it_needs(cage: Cage) -> None:
    """暫存與模型快取：指令清掉了也會回來。``.gitignore`` 只放一次。"""
    temp, cache = cage.home / "Temp", cage.work / ".touka-cache"
    for _ in range(2):
        shutil.rmtree(temp)
        _python(cage, "pass")
        assert temp.is_dir()
    assert [(one.name, one.read_bytes()) for one in cache.iterdir()] == [(".gitignore", b"*")]
    (cache / ".gitignore").write_text("mine", encoding=SOURCE)
    _python(cage, "pass")
    assert (cache / ".gitignore").read_text(encoding=SOURCE) == "mine"


@pytest.mark.parametrize("why", ["a file is in the way", "no variables", "empty"])
def test_the_patch_is_there_even_when_the_folders_cannot_be_made(cage: Cage, why: str) -> None:
    """變數沒了或是空的時候，也不能把 ``.gitignore`` 放進目前的資料夾：整個專案會被 git 忽略。"""
    given = cage.values("")
    if why == "a file is in the way":
        (cage.work / ".touka-cache").write_text("x", encoding=SOURCE)
    elif why == "empty":
        given |= {"TOUKA_CACHE": "", "TEMP": ""}
    else:
        del given["TOUKA_CACHE"]
    here = cage.root / "project"
    here.mkdir()
    ask = "import os; print(os.mkdir.__module__)"
    done = subprocess.run(
        [sys.executable, "-c", ask],
        env=given,
        cwd=here,
        capture_output=True,
        timeout=60,
        check=True,
    )
    # 補丁中途出錯的話，Python 會印出來，後面的也沒做
    assert (done.stdout.split(), done.stderr) == ([b"sitecustomize"], b"")
    assert not list(here.iterdir())


@pytest.mark.parametrize(
    "changed",
    ["env=None", "env=gone", "env={**gone, 'PYTHONPATH': ''}", "env={**gone, 'PYTHONPATH': other}"],
)
def test_programs_started_by_python_get_the_patch_too(cage: Cage, changed: str) -> None:
    """``venv`` 與 pip 會拿掉或換掉 ``PYTHONPATH``：少了補丁，它們的子程式進不去自己的暫存資料夾。

    pip 也放一個 ``sitecustomize.py`` 隔離建置程式：我們的做完要接著做它的。
    """
    other = cage.root / "site"
    other.mkdir()
    (other / "sitecustomize.py").write_text("import sys; sys.pips_own = __file__", encoding=SOURCE)
    ask = "import os, sys; print(os.mkdir.__module__, hasattr(sys, 'pips_own'))"
    # 隔一層再開一次：孫程式也要有
    again = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {ask!r}], check=True)"
    start = (
        "import os, subprocess, sys; other = sys.argv[1]; gone = dict(os.environ);"
        "del gone['PYTHONPATH'];"
        f"subprocess.run([sys.executable, '-c', {again!r}], check=True, {changed})"
    )
    assert _python(cage, start, other).split() == ["sitecustomize", str("other" in changed)]


def test_a_search_path_written_another_way_is_kept(cage: Cage) -> None:
    """Windows 的變數名稱不分大小寫：自己寫的 ``PythonPath`` 不能被補丁的蓋掉。"""
    mine = cage.root / "mine"
    ask = "import os, sys; print(os.mkdir.__module__, sys.argv[1] in sys.path)"
    start = (
        "import os, subprocess, sys; gone = dict(os.environ); del gone['PYTHONPATH'];"
        f"subprocess.run([sys.executable, '-c', {ask!r}, sys.argv[1]], check=True,"
        " env={**gone, 'PythonPath': sys.argv[1]})"
    )
    assert _python(cage, start, mine).split() == ["sitecustomize", "True"]
