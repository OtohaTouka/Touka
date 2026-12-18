"""開頭那段在真的 PowerShell 5.1 上跑（ADR-0353 PR 4c-2）：不建籠子、不連網，只寫暫存資料夾。"""

from __future__ import annotations

import hashlib
import os
import re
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
 T 'read' { (gc "${b}s.txt" -Raw) -eq "x`r`ny`r`n" -and (gc "${b}s.txt" -Tail 1) -eq 'y' -and
  (ls $b -File).Count -eq 1 -and (ls $b -Directory -Name) -contains 'd' }
 T 'encode' { '中' | sc "${b}u8.txt" -Encoding UTF8; $n=(gi "${b}u8.txt").Length
  rm "${b}u8.txt"; $n -eq 8 }
 T 'twice' { 'one' > "${b}o.txt"; 'two' > "${b}o.txt"; $it=gc "${b}o.txt"
  rm "${b}o.txt"; $it -eq 'two' }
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
 T 'top' { $out=try{cd ..; 'walked out'}catch{''}; cd ($f.ToUpper() -replace '\\\\','/')
  rm d -Recurse; $out -eq '' -and "$PWD" -eq $f }
 T 'brackets' { mkdir r1,'r[1]' >$null; 'x' > r1\\k.txt; cp r1\\k.txt (gi -LiteralPath 'r[1]')
  cd -LiteralPath 'r[1]'; mv k.txt m.txt; $moved=Test-Path -LiteralPath "$PWD\\m.txt"
  rm m.txt; cd ..
  $left=Test-Path r1\\k.txt; ls | rm -Recurse; $moved -and $left }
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

    def icacls(folder: Path, *change: str) -> int:
        tool = Path(WINDOWS, "System32/icacls.exe")
        done = subprocess.run([tool, folder, *change], capture_output=True, timeout=60, check=False)
        return done.returncode

    try:
        hidden = [icacls(folder, "/deny", "*S-1-1-0:(RD,RA,REA)") for folder in reversed(levels)]
        assert hidden == [0, 0]
        yield work
    finally:
        # 一層還原不了，另一層照樣還原：不然暫存資料夾刪不掉
        for folder in levels:
            icacls(folder, "/remove:d", "*S-1-1-0")


def test_everyday_commands_work_when_nothing_above_can_be_read(
    tmp_path: Path, out_of_sight: Path
) -> None:
    """PowerShell 的 cd、rm、mv 會往上讀每一層，籠子讀不到（2026-12-18 實測）。"""
    with pytest.raises(PermissionError):
        out_of_sight.parent.stat()
    assert _run(tmp_path, framed(_EVERYDAY), out_of_sight) == (0, "done\n")


# 一定要停下來的：照字面做會動到別的東西。(從哪裡跑, 指令)
_REFUSED = (
    ("", "cd $undef; rm *.txt"),
    ("", "mv sub\\keep.txt $undef"),
    ("", "cd ..; rm sub -Recurse"),
    ("", "cd ..\\sub; rm keep.txt"),
    ("", "cd nowhere; rm *.txt"),
    ("sub", "pushd ..\\..; rm keep.txt"),
    ("", "ls .. | rm -Recurse"),
    ("", "ls $undef | rm -Recurse"),
    ("", "ls ..\\sub | rm -Recurse"),
    ("sub", 'ls "$undef\\sub" | rm -Recurse'),
    ("sub", "ls deep\\..\\..\\..\\data1 | rm"),
    ("", "'..' | ls | rm -Recurse"),
    ("", "'..\\sub' | ls | rm -Recurse"),
    ("", "Convert-Path ..\\sub | rm -Recurse"),
    ("", "cp b.txt ..\\a.txt"),
    ("", "cp b.txt \\a.txt"),
    ("", "'x' | sc ..\\a.txt"),
    ("", "ac ..\\a.txt x"),
    ("", "clc ..\\a.txt"),
    ("", "ni ..\\a.txt -Force"),
    ("", "rm . -Recurse"),
    ("", "rm 'sub ' -Recurse"),
    ("", "rm 'sub.' -Recurse"),
    ("sub", "rm . -Recurse"),
    ("sub", "rm '...' -Recurse"),
    ("sub", "rm ..\\sub -Recurse"),
    ("sub", "rm ..\\s* -Recurse"),
    ("sub", 'rm "$env:TOUKA_FOLDER\\sub" -Recurse'),
    ("sub", "rm ' ' -Recurse"),
    ("sub", "' ' | rm -Recurse"),
    ("sub", "'..\\sub' | rm -Recurse"),
    ("sub", "gi ..\\sub | rm -Recurse"),
    ("sub", "rvpa ..\\sub | rm -Recurse"),
    ("hidden/in", "rm ..\\..\\h* -Recurse -Force"),
    ("sub", "mv ..\\sub ..\\sub9"),
    ("sub", "rni ..\\sub sub9"),
    ("sub/deep", "rm .. -Recurse"),
    ("sub/deep", "rm ..\\..\\s* -Recurse"),
)
# 照做的：動到的剛好是這些
_TOUCHED = (
    ("", "rm a.txt,b.txt", "a.txt b.txt"),
    ("", "rm *.txt -Exclude a.txt", "b.txt"),
    ("", "ls *.txt | rm", "a.txt b.txt"),
    ("", "ls *.txt | % { rm $_.PSPath }", "a.txt b.txt"),
    ("", "ls *.txt | mv -Destination { $_.BaseName + '.md' }", "a.txt a.md b.txt b.md"),
    ("", "mv b.txt sub", "b.txt sub\\b.txt"),
    ("", "mv b.txt sub/c.txt", "b.txt sub\\c.txt"),
    ("", "rm nothing.txt; rm a.txt", "a.txt"),
    ("", "cd sub/deep/..; rm keep.txt", "sub\\keep.txt"),
    ("sub", "cd ..\\data*1; rm one.txt", "data1\\one.txt"),
    ("", "cd (gi sub).PSPath; rm keep.txt", "sub\\keep.txt"),
    ("", "Set-StrictMode -Version Latest; rvpa b.txt | rm", "b.txt"),
    ("sub", "ls ..\\*.txt | rm", "a.txt b.txt"),
    ("", "'data1' | ls | rm", "data1\\one.txt"),
    ("", "Convert-Path b.txt | rm", "b.txt"),
    ("", "'..\\x' | sc a.txt", "a.txt"),
    ("sub", "cp ..\\a.txt ..\\c.txt", "a.txt c.txt"),
    ("", "cd env:; cd -LiteralPath $env:TOUKA_FOLDER; rm a.txt", "a.txt"),
    ("", "rm 'data[1]\\one.txt'", "data1\\one.txt"),
    ("", "rm -LiteralPath 'data[1]\\one.txt'", "data[1]\\one.txt"),
    ("data[1]", "rm * -Recurse -Force", "data[1]\\one.txt"),
    ("data[1]", "'one.txt' | rm", "data[1]\\one.txt"),
    ("data[1]", "mv one.txt two.txt", "data[1]\\one.txt data[1]\\two.txt"),
    ("data[1]", "mv ..\\a.txt .", "a.txt data[1]\\a.txt"),
    ("sub", "rm ..\\a.txt", "a.txt"),
    ("sub", "rm deep -Recurse", "sub\\deep"),
)


def test_nothing_but_what_was_meant_is_touched(tmp_path: Path, out_of_sight: Path) -> None:
    """指到別的地方的寫法會停下來。全部是 ``-WhatIf``：這裡不是籠子，錯了也不能真的刪到東西。"""
    names = "a.txt b.txt sub/keep.txt sub/deep/z.txt data1/one.txt data[1]/one.txt hidden/in/h.txt"
    kept = [out_of_sight / name for name in names.split(" ")]
    for file in kept:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("x", encoding="utf-8")
    tool = Path(WINDOWS, "System32/attrib.exe")
    subprocess.run([tool, "+h", out_of_sight / "hidden"], timeout=60, check=True)
    asked = [(*case, None) for case in _REFUSED] + list(_TOUCHED)

    def touched(at: int) -> tuple[int, list[str]]:
        place, command, _want = asked[at]
        given = framed("$WhatIfPreference=$true; " + command)
        code, out = _run(tmp_path / str(at), given, out_of_sight, place)
        said = "\n".join(line for line in out.splitlines() if line.startswith("What"))
        said = said.replace("touka:\\", f"{out_of_sight}\\")
        assert said.count(":\\") == said.count(str(out_of_sight)), command
        return code, re.findall(re.escape(f"{out_of_sight}\\") + r"([^\s\"”]+)", said)

    with ThreadPoolExecutor(6) as pool:
        got = list(pool.map(touched, range(len(asked))))
    wrong = {
        (place, command): did
        for (place, command, want), did in zip(asked, got, strict=True)
        if did != ((1, []) if want is None else (0, want.split()))
    }
    assert wrong == {}
    assert all(file.exists() for file in kept)


def test_a_path_that_depends_on_the_current_drive_is_an_error(
    tmp_path: Path, out_of_sight: Path
) -> None:
    """``\\x``、``C:x`` 在哪裡要看目前的磁碟：不猜。只問會算成什麼，不拿去刪。"""
    ask = "foreach($p in '\\x','/x','\\','C:x','C:',' ','x '){try{ToukaFull $p 'Path'}catch{'no'}}"
    assert _run(tmp_path, framed(ask), out_of_sight) == (0, "no\n" * 7)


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


@pytest.mark.parametrize(
    "changed",
    ["env=None", "env=gone", "env={**gone, 'PYTHONPATH': ''}", "env={**gone, 'PYTHONPATH': other}"],
)
def test_programs_started_by_python_get_the_patch_too(tmp_path: Path, changed: str) -> None:
    """``venv`` 與 pip 會拿掉或換掉 ``PYTHONPATH``：少了補丁，它們的子程式進不去自己的暫存資料夾。

    pip 也放一個 ``sitecustomize.py`` 隔離建置程式：我們的做完要接著做它的。
    """
    assert _run(tmp_path, framed("'x'"))[0] == 0
    other = tmp_path / "site"
    other.mkdir()
    (other / "sitecustomize.py").write_text("import sys; sys.pips_own = __file__", encoding="utf-8")
    ask = "import os, sys; print(os.mkdir.__module__, hasattr(sys, 'pips_own'))"
    # 隔一層再開一次：孫程式也要有
    again = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {ask!r}], check=True)"
    start = (
        "import os, subprocess, sys; other = sys.argv[1]; gone = dict(os.environ);"
        "del gone['PYTHONPATH'];"
        f"subprocess.run([sys.executable, '-c', {again!r}], check=True, {changed})"
    )
    done = subprocess.run(
        [sys.executable, "-c", start, str(other)],
        env=_environment(PYTHONPATH=tmp_path / "home" / "python"),
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert done.stdout.split() == ["sitecustomize", str("other" in changed)]
