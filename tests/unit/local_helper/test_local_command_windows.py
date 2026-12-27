"""看得懂的指令，真的 ``cmd`` 跑起來也是那個意思嗎（ADR-0353 PR 5）。

用小幫手啟動的那一行與同一份環境變數，把固定表裡看得懂的每一例跑過，看開的是不是那個程式、收到的參數
是不是表裡寫的。不在籠子裡，只印字，不碰 pytest 的暫存資料夾以外的地方。
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import venv
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

if sys.platform != "win32":
    pytest.skip("Windows cmd only", allow_module_level=True)

from src.utils.local_command import read_local_command
from touka_local.cage_boot import check_command, start_line
from touka_local.cage_launch import Order, environment
from touka_local.cage_launch_api import WindowsLaunchApi

from tests.support.local_commands import PLAIN

NO_WINDOW = 0x08000000
WINDOWS = WindowsLaunchApi().windows_folder()
SHOW = "import json, sys\nprint(json.dumps([sys.executable, *sys.argv[1:], sys.stdin.read()]))\n"
GIVEN = "第一行 & echo x\nexit 1\n"


@pytest.fixture(scope="module")
def place(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """每一例的程式都是一個真的 ``.exe``：venv 的 Python，旁邊放它要的設定檔。"""
    root = tmp_path_factory.mktemp("local-command")
    venv.create(root / "made", with_pip=False)
    folder = root / "work"
    folder.mkdir()
    (folder / "show.py").write_text(SHOW, encoding="utf-8")
    for command in PLAIN:
        words = read_local_command(command, "")
        assert words is not None
        program = folder / words[0]
        program.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(root / "made" / "Scripts" / "python.exe", program)
        shutil.copy(root / "made" / "pyvenv.cfg", program.parent)
    return folder


def _run(place: Path, command: str) -> list[str]:
    """在程式後面插進 ``show.py``：它把收到的印出來。"""
    words = read_local_command(command, GIVEN)
    assert words is not None
    head = command[: command.index(words[0]) + len(words[0])]
    head += command[len(head) :][:1].strip(" ")  # 程式外面的引號
    shown = f"{head} show.py{command[len(head) :]}"
    check_command(shown, GIVEN)
    done = _by_cmd(place, shown)
    assert done.returncode == 0, done.stdout
    return json.loads(done.stdout)


def _by_cmd(place: Path, command: str) -> subprocess.CompletedProcess[bytes]:
    order = Order("cage", str(place), str(place), command, GIVEN, network=False)
    return subprocess.run(
        start_line(f"{WINDOWS}\\System32\\cmd.exe"),
        input=GIVEN.encode(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=NO_WINDOW,
        timeout=120,
        check=False,
        cwd=place,
        env=environment(
            order,
            environ={},
            windows=WINDOWS,
            local_app_data=str(place),
            drives={},
            patch="",
        ),
    )


def test_a_missing_program_may_be_something_else(place: Path) -> None:
    """``a.exe`` 不在、``a.exe.bat`` 在的時候，``cmd`` 會跑後面那個：所以啟動前要看 ``.exe`` 真的在.

    小幫手在 ADR-0353 PR 6b 補這個檢查；在那之前 Touka 不給任何小幫手跑程式的工作。
    """
    (place / "gone").mkdir()
    (place / "gone" / "a.exe.bat").write_bytes(b"@echo the other one\r\n")
    done = _by_cmd(place, r".\gone\a.exe")
    assert (done.returncode, done.stdout.strip()) == (0, b"the other one")


def test_the_program_and_its_arguments_are_what_we_read(place: Path) -> None:
    with ThreadPoolExecutor(6) as pool:
        got = dict(zip(PLAIN, pool.map(lambda one: _run(place, one), PLAIN), strict=True))
    for command, arguments in PLAIN.items():
        words = read_local_command(command, "")
        assert words is not None
        program, *received, given = got[command]
        assert Path(program).samefile(place / words[0]), command
        assert received == arguments == list(words[1:]), command
        assert given == GIVEN, command
