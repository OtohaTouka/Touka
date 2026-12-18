"""開頭那段在真的 PowerShell 5.1 上跑（ADR-0353 PR 4c-2）：不建籠子、不連網，只寫暫存資料夾。"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if sys.platform != "win32":
    pytest.skip("Windows PowerShell only", allow_module_level=True)

from touka_local.cage_boot import MAX_COMMAND_BYTES, NOT_RECEIVED, boot_script, framed
from touka_local.cage_launch_api import WindowsLaunchApi

if TYPE_CHECKING:
    from collections.abc import Iterator

NO_WINDOW = 0x08000000
WINDOWS = WindowsLaunchApi().windows_folder()


def _environment(**more: object) -> dict[str, str]:
    """和籠子一樣，整份自己組，不帶測試那邊的。"""
    system = f"{WINDOWS}\\System32"
    path = f"{system};{system}\\WindowsPowerShell\\v1.0"
    given = {"SystemRoot": WINDOWS, "PATH": path, "PATHEXT": ".COM;.EXE;.BAT;.CMD", **more}
    return {name: str(value) for name, value in given.items()}


def _run(folder: Path, given: bytes, work: Path | None = None, place: str = "") -> tuple[int, str]:
    """像小幫手那樣開：指令放標準輸入，輸出與錯誤同一條。``work`` 是開放的資料夾。"""
    home, cache = folder / "home", folder / "cache"
    work = work or folder / "work"
    (work / place).mkdir(parents=True, exist_ok=True)
    shell = Path(WINDOWS, "System32/WindowsPowerShell/v1.0/powershell.exe")
    line = f'"{shell}" -NoLogo -NoProfile -NonInteractive -Command "{boot_script()}"'
    done = subprocess.run(
        line,
        input=given,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=NO_WINDOW,
        timeout=120,
        check=False,
        env=_environment(
            TEMP=folder,
            TOUKA_HOME=home,
            TOUKA_CACHE=cache,
            TOUKA_FOLDER=work,
            TOUKA_PLACE=work / place,
            PYTHONIOENCODING="utf-8",
        ),
    )
    return done.returncode, done.stdout.decode("utf-8").replace("\r\n", "\n")


def _all(folder: Path, given: dict[str, bytes]) -> dict[str, tuple[int, str]]:
    """同時跑，每一個自己的資料夾。"""
    with ThreadPoolExecutor(6) as pool:
        done = {name: pool.submit(_run, folder / name, data) for name, data in given.items()}
        return {name: future.result() for name, future in done.items()}


def test_the_command_arrives_byte_for_byte(tmp_path: Path) -> None:
    """換行、彎引號、中文、最長的指令，都和小幫手查過的一樣。"""
    show = "[BitConverter]::ToString([Text.Encoding]::UTF8.GetBytes({}))"
    texts = {
        "chinese": "中文「引號」“curly” 'x' \"y\" `t $",
        "lines": "a\r\nb\n\tc",
    }
    asked = {name: framed(show.format("@'\n" + text + "\n'@")) for name, text in texts.items()}
    long = "'" + "a" * (MAX_COMMAND_BYTES - 9) + "'.Length"
    got = _all(tmp_path, asked | {"long": framed(long)})
    for name, text in texts.items():
        code, out = got[name]
        assert code == 0
        assert bytes.fromhex(out.strip().replace("-", "")) == text.encode()
    assert got["long"] == (0, f"{MAX_COMMAND_BYTES - 9}\n")


def test_nothing_runs_when_the_command_is_not_the_same(tmp_path: Path) -> None:
    body = b"New-Item ran -ItemType File"
    digest = hashlib.sha256(body).hexdigest().encode()
    head = b"TOUKA1 %d %s\n" % (len(body), digest)
    bad = b"'\xc0\xaf'"
    given = {
        "more": head + body + b"y",
        "less": head + body[:-1],
        "hash": b"TOUKA1 %d %s\n" % (len(body), b"0" * 64) + body,
        "capitals": b"TOUKA1 %d %s\n" % (len(body), digest.upper()) + body,
        "carriage return": head[:-1] + b"\r\n" + body,
        "leading zero": b"TOUKA1 0%d %s\n" % (len(body), digest) + body,
        "no head": body,
        "nothing": b"",
        "not utf-8": b"TOUKA1 %d %s\n" % (len(bad), hashlib.sha256(bad).hexdigest().encode()) + bad,
    }
    got = _all(tmp_path, given)
    assert got == dict.fromkeys(given, (NOT_RECEIVED, ""))
    assert not list(tmp_path.glob("*/work/*"))


def test_what_comes_back(tmp_path: Path) -> None:
    """結束碼是最後一個外部程式的；指令自己出錯是 1，錯誤訊息是文字；看不到開頭那段的變數。"""
    got = _all(
        tmp_path,
        {
            "fine": framed("Write-Output 'ok'"),
            "native": framed("cmd /c exit 3"),
            "exit": framed("exit 7"),
            "throw": framed("throw 'boom'"),
            "broken": framed("if("),
            "both": framed("cmd /c 'echo one 1>&2'; Write-Error 'two'; 'three'"),
            "input": framed("'[' + [Console]::In.ReadToEnd() + ']'"),
            "names": framed('"[$s][$n][$h][$d]$ErrorActionPreference"'),
        },
    )
    assert {name: code for name, (code, _out) in got.items()} == {
        "fine": 0,
        "native": 3,
        "exit": 7,
        "throw": 1,
        "broken": 1,
        "both": 0,
        "input": 0,
        "names": 0,
    }
    assert got["fine"][1] == "ok\n"
    assert "boom" in got["throw"][1]
    assert "CLIXML" not in "".join(out for _code, out in got.values())
    assert [got["both"][1].find(word) >= 0 for word in ("one", "two", "three")] == [True] * 3
    assert got["input"][1] == "[]\n"
    assert got["names"][1] == "[][][][]Continue\n"


def test_where_it_runs_and_what_it_leaves(tmp_path: Path) -> None:
    """在指定的位置跑（.NET 的相對路徑也是）；補丁與快取的資料夾放好，再跑一次不會壞。"""
    asked = framed("(Get-Location).Path; [IO.Path]::GetFullPath('x')")
    for _ in range(2):
        code, out = _run(tmp_path, asked)
        assert code == 0
        assert out.splitlines() == [str(tmp_path / "work"), str(tmp_path / "work" / "x")]
    left = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file())
    assert left == ["cache/.gitignore", "home/python/sitecustomize.py"]
    assert (tmp_path / "cache/.gitignore").read_text(encoding="utf-8") == "*"


# 每一項做完回 True；``$b`` 是相對（``.\\``）或完整路徑
_EVERYDAY = """
$f=$env:TOUKA_FOLDER; $ErrorActionPreference='Stop'
function T($name,$do){ try{ if((& $do) -ne $true){ "$b $name wrong" } }catch{ "$b $name $_" } }
foreach($b in '.\\',"$f\\"){
 T 'mkdir' { mkdir "${b}d\\e" >$null; Test-Path "${b}d\\e" }
 T 'write' { 'x' > "${b}s.txt"; 'y' | Add-Content "${b}s.txt"; (gc "${b}s.txt").Count -eq 2 }
 T 'copy' { cp "${b}s.txt" "${b}d"; cp "${b}d" "${b}d2" -Recurse; Test-Path "${b}d2\\s.txt" }
 T 'move' { mv "${b}s.txt" "${b}t.txt"; mv "${b}d2" "${b}d3"; Test-Path "${b}d3" }
 T 'rename' { rni "${b}t.txt" u.txt; rni "${b}d3" d4; Test-Path "${b}u.txt" }
 T 'list' { (ls $b -Recurse).Count -eq 7 }
 T 'item' { (gi "${b}d").FullName -eq "$f\\d" }
 T 'resolve' { (rvpa "${b}u.txt").Path -eq "$f\\u.txt" }
 T 'remove' { rm "${b}*.txt"; "${b}d4" | rm -Recurse; ls $b | rm -Recurse; -not (ls $b) }
 T 'cd' { mkdir "${b}d" >$null; cd "${b}d"; $at="$PWD"; cmd /c cd > in.txt
  $same=(gc in.txt) -eq $at; cd ..; $same -and $at -eq "$f\\d" -and "$PWD" -eq $f }
 T 'pushd' { pushd "${b}d"; $at=$PWD.Path; popd; $at -eq "$f\\d" -and $PWD.Path -eq $f }
 T 'top' { cd ..; $up="$PWD"; cd ($f.ToUpper() -replace '\\\\','/'); rm d -Recurse; $up -eq $f }
 T 'elsewhere' { cd env:; $at="$PWD"; cd $f; $at -eq 'Env:\\' -and (Get-Location).Path -eq $f }
}
'done'
"""


@pytest.fixture
def out_of_sight(tmp_path: Path) -> Iterator[Path]:
    """上面兩層都讀不到屬性、也不能列，像籠子裡看到的；裡面的照常。名稱有 PowerShell 會誤會的字。"""
    levels = tmp_path / "up", tmp_path / "up" / "mid"
    work = levels[1] / "AI's ’n $x; (y)"
    work.mkdir(parents=True)

    def icacls(folder: Path, *change: str) -> None:
        tool = Path(WINDOWS, "System32/icacls.exe")
        subprocess.run([tool, folder, *change], capture_output=True, timeout=60, check=True)

    for folder in reversed(levels):
        icacls(folder, "/deny", "*S-1-1-0:(RD,RA,REA)")
    yield work
    for folder in levels:
        icacls(folder, "/remove:d", "*S-1-1-0")


def test_everyday_commands_work_when_nothing_above_can_be_read(
    tmp_path: Path, out_of_sight: Path
) -> None:
    """PowerShell 的 cd、rm、mv 會往上讀每一層，籠子讀不到（2026-12-18 實測）。"""
    with pytest.raises(PermissionError):
        out_of_sight.parent.stat()
    assert _run(tmp_path, framed(_EVERYDAY), out_of_sight) == (0, "done\n")


def test_it_can_start_below_the_folder(tmp_path: Path, out_of_sight: Path) -> None:
    asked = framed("$PWD.Path; cmd /c cd; cd ..; cd ..; $PWD.Path")
    code, out = _run(tmp_path, asked, out_of_sight, "a/b c")
    assert code == 0
    there = str(out_of_sight / "a" / "b c")
    assert out.splitlines()[0] == there
    assert out.splitlines()[-1] == str(out_of_sight)


def test_the_python_patch_works_in_a_real_python(tmp_path: Path) -> None:
    """補丁裝上之後，一般的 Python 照常；權限 0o700 的資料夾變成一般的。"""
    code, _out = _run(tmp_path, framed("'x'"))
    assert code == 0
    check = (
        "import os, sys; os.mkdir(sys.argv[1], 0o700); open(sys.argv[1] + '/f', 'w').close();"
        "print(os.mkdir.__module__, os.path.realpath(sys.argv[1], strict=True))"
    )
    made = tmp_path / "private"
    done = subprocess.run(
        [sys.executable, "-c", check, str(made)],
        env=_environment(PYTHONPATH=tmp_path / "home" / "python"),
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert done.stdout.split(" ", 1) == ["sitecustomize", f"{os.path.realpath(made)}\n"]
