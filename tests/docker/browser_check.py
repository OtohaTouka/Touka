"""無畫面的瀏覽器在執行器裡開不開得起來：開網頁、點按鈕、截圖、中文、3D，都在隔離裡真的跑一次.

由 ``executor_check.py`` 呼叫。做事的是 ``browser_probe.py``：連同 ``browser_page.html`` 複製進專案
底下每次一個的資料夾，用映像的 Playwright 開 Debian 的 Chromium。每一步與瀏覽器自己的訊息都寫成檔，
時間到被殺掉也讀得到。執行器不連外網，這些網頁也不用網路。

沒過時要一次就看得出原因（真的執行器只有 CI 有，試一次要等十幾分鐘），所以接著印：走到哪一步、
瀏覽器的訊息、上限與哪裡寫得進去、缺哪個程式庫、有沒有字型、直接叫它做最簡單的事的結果、同一支
程式沒有隔離時的結果，以及 ``refused_calls.c`` 追蹤到的「哪個行程的哪個呼叫、對誰，被拒絕了」（也有
沒有隔離時的對照）。同樣三件事「完全沒有網路」時也要做得到，由 ``no_network_check.py`` 呼叫；那時
比的是「一樣在隔離裡、有網路」的那一次。線索每行一個 JSON（``clue`` 與內容），省略或折行都看得出來。
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shlex
import shutil
import signal
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from src.services.execution_broker import spawn_exec

from tests.docker.executor_run import AGENT_PATH, _png_size, emit, run_project

if TYPE_CHECKING:
    from tests.docker.executor_run import Outcome, Session

HERE = Path(__file__).parent
BROWSER_PROJECT = "browser"
CHROMIUM_FOLDER = "/usr/lib/chromium"
CHROMIUM = f"{CHROMIUM_FOLDER}/chromium-headless-shell"
BROWSER_SECONDS = 120  # 到時由執行器收掉，已經寫下的都留著
GIVE_UP_AFTER = 15  # 本機再多等這麼久：先放棄的話，指令印出來的就拿不到了
TRACE_SECONDS = BROWSER_SECONDS - 10
QUESTION_SECONDS = 60
# 一段線索留開頭與結尾各幾行：合起來比 refused_calls.c 最多寫的還多，那一段不會被省略
FIRST_LINES, LAST_LINES = 120, 300
CLUE_WIDTH = 8000
VMSTAT = Path("/proc/vmstat")

# 以下對到 browser_page.html
TITLE = "Touka 開得起來"
PICTURE = (320, 240)
PATCH, PATCH_AT = [200, 30, 60], (50, 40)
TRIANGLE, BACKGROUND = [51, 102, 204, 255], [0, 0, 0, 255]

# 3D 畫不出來時再試的幾組：決定要補程式庫還是換一種畫法
OTHER_WAYS_TO_DRAW = (
    ("--use-angle=swiftshader", "--enable-unsafe-swiftshader"),
    ("--use-gl=angle", "--use-angle=gl-egl"),
    ("--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--in-process-gpu"),
)

_VERSIONS = f"""
python={shlex.quote(sys.executable)}
driver=$("$python" -I -c 'import playwright as p; print(p.__path__[0])')/driver
echo "playwright=$("$python" -I -c \
'import importlib.metadata as m; print(m.version("playwright"))')"
echo "chromium=$(timeout -k 5 30 {CHROMIUM} --version 2>&1 | tail -n 1)"
echo "node=$(node --version)"
echo "driver_node=$("$driver/node" --version)"
echo "node_file=$(readlink -f "$(command -v node)")"
echo "driver_node_file=$(readlink -f "$driver/node")"
echo "missing_libraries=$(ldd {CHROMIUM} 2>&1 | grep 'not found' | tr -s '[:space:]' ' ')"
"""
# 套件的紀錄在 /var，隔離裡讀不到，所以在檢查用的容器裡問；大小只印出來，不算過或沒過
_SIZES = f"""
python={shlex.quote(sys.executable)}
size() {{ echo "$1=$(du -sxm "$2" 2>/dev/null | cut -f1)"; }}
size image_mb /
size chromium_mb {CHROMIUM_FOLDER}
size playwright_mb "$("$python" -I -c 'import playwright as p; print(p.__path__[0])')"
dpkg-query -W -f '${{Package}}=${{Version}}\\n' chromium-headless-shell chromium-common
"""
_DUMP = f"timeout -k 5 30 {CHROMIUM} --no-sandbox --disable-dev-shm-usage --enable-logging=stderr"
# 哪一項沒過都問
_QUESTIONS = {
    "surroundings": (
        "id; uname -r; cat /proc/self/limits;"
        " grep -E '^(Seccomp|NoNewPrivs|CapEff)' /proc/self/status;"
        " env | grep -E '^(HOME|TMPDIR|XDG_|LANG|PATH)';"
        f" ls -la \"$HOME\" \"$TMPDIR\" {CHROMIUM_FOLDER}"
    ),
    "where it can write": (
        'for one in . "$HOME" "$TMPDIR" /tmp /dev/shm; do'
        ' touch "$one/can-write" && echo "can write: $one" && rm "$one/can-write";'
        ' df -h "$one"; done; cat /proc/mounts'
    ),
    "missing libraries": (
        f"for one in {CHROMIUM} {CHROMIUM_FOLDER}/*.so*; do"
        " echo \"$one\"; ldd \"$one\" 2>&1 | grep -E 'not found|error'; done"
    ),
    "fonts": "fc-match sans-serif; fc-match 'sans:lang=zh-tw'; fc-list | wc -l",
}
# 開不起來時再問的：不經過 Playwright，直接叫瀏覽器做事
_OPENING_QUESTIONS = {
    "--version": f"timeout -k 5 20 {CHROMIUM} --version; echo \"exit $?\"",
    "--dump-dom": f"{_DUMP} --dump-dom about:blank; echo \"exit $?\"",
    "--dump-dom, no zygote, no gpu": (
        f"{_DUMP} --no-zygote --disable-gpu --dump-dom about:blank; echo \"exit $?\""
    ),
}


# 沒過時和少一層的地方比：在哪裡做、拿哪裡來比、「只有這裡」與「那裡」怎麼說
_COMPARED = {
    False: ("isolated", "bare", "in isolation", "without isolation"),
    True: ("no network", "isolated", "without network", "with network"),
}


@dataclass(frozen=True)
class Run:
    """瀏覽器做了一件事：那次的資料夾、結果，與 ``browser_probe.py`` 記下的每一步.

    ``memory_kills``：這段時間核心因為記憶體不夠殺掉幾個行程；讀不到就是 None。
    ``files``：那件事另外要的檔，再做一次時照樣放。
    """

    action: str
    folder: Path
    outcome: Outcome
    steps: dict[str, dict]
    memory_kills: int | None
    no_network: bool = False
    files: dict[str, str] = field(default_factory=dict)

    @property
    def title(self) -> str:
        return f"{self.action} without network" if self.no_network else self.action

    @property
    def finished(self) -> bool:
        return self.outcome.code == 0 and "closed" in self.steps

    def numbers(self) -> dict[str, object]:
        """只印不判斷：整條指令幾秒、第一張圖在行程開始後第幾秒、行程樹最多用掉多少."""
        return {
            "seconds": round(self.outcome.seconds, 1), "exit": self.outcome.code,
            "failure": self.outcome.failure, "last_step": next(reversed(self.steps), None),
            "first_picture_at": self.steps.get("first_picture", {}).get("at"),
            "peak": json.loads(_read(self.folder / "peak.json") or "null"),
            "memory_kills": self.memory_kills,
        }


def _clue(title: str, text: str) -> None:
    """一段線索，每行一個 JSON：太長的折成幾行（後面的標 ``continued``），太多行就省略中間."""
    entries: list[dict[str, object]] = []
    for line in text.strip().splitlines() or ["(nothing)"]:
        entries.append({"clue": title, "line": line[:CLUE_WIDTH]})
        entries += [
            {"clue": title, "line": line[start:start + CLUE_WIDTH], "continued": True}
            for start in range(CLUE_WIDTH, len(line), CLUE_WIDTH)
        ]
    left_out = len(entries) - FIRST_LINES - LAST_LINES
    if left_out > 0:
        entries[FIRST_LINES:-LAST_LINES] = [
            {"clue": title, "line": f"({left_out} lines left out)"}
        ]
    for entry in entries:
        sys.stdout.write(json.dumps(entry, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _read(path: Path) -> str:
    return path.read_text("utf-8", "replace") if path.is_file() else ""


def _values(text: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def _steps(folder: Path) -> dict[str, dict]:
    """記下的每一步；被殺掉時最後一行可能只寫了一半，那一行不算."""
    steps = {}
    for line in _read(folder / "progress.jsonl").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        steps[entry.pop("step")] = entry
    return steps


def _folder(session: Session, place: str, files: dict[str, str] | None = None) -> Path:
    """專案底下一個新的資料夾，放好要跑的程式、網頁與 ``files``（檔名 → 內容）."""
    folder = session.project(BROWSER_PROJECT) / place
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    shutil.copyfile(HERE / "browser_probe.py", folder / "browser_probe.py")
    shutil.copyfile(HERE / "browser_page.html", folder / "page.html")
    for name, text in (files or {}).items():
        (folder / name).write_text(text, encoding="utf-8")
    return folder


def _probe(action: str, *flags: str) -> str:
    """``DEBUG=pw:browser``：Playwright 把瀏覽器的命令列與它自己的訊息印到 stderr."""
    command = ("env", "DEBUG=pw:browser", sys.executable, "-I", "browser_probe.py", action, *flags)
    return shlex.join(command)


async def _isolated(
    session: Session, folder: Path, script: str, *, seconds: int = BROWSER_SECONDS,
    no_network: bool = False, give_up: float | None = None,
) -> Outcome:
    """在執行器的隔離裡，從那個資料夾跑一段 shell；``give_up`` 才由這邊先放棄（殺掉 relay）."""
    argv = ("sh", "-c", f"cd {folder.name} || exit 1\n{script}")
    return await run_project(
        session, BROWSER_PROJECT, argv, timeout=give_up or seconds + GIVE_UP_AFTER,
        max_seconds=seconds, no_network=no_network,
    )


async def _bare(folder: Path, script: str) -> str:
    """同一段 shell 在檢查用的容器裡跑：同一個映像、同一種資料夾.

    差在沒有隔離，也沒有執行器的記憶體與行程數上限。
    """
    proc = await spawn_exec(
        "sh", "-c", script, cwd=folder, new_process_group=True,
        env={"PATH": AGENT_PATH, "HOME": str(folder), "TMPDIR": str(folder)},
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), BROWSER_SECONDS)
    except TimeoutError:
        os.killpg(proc.pid, signal.SIGKILL)
        await proc.wait()
        return f"(no answer in {BROWSER_SECONDS} seconds)"
    return out.decode("utf-8", "replace")


def _memory_kills() -> int | None:
    """整台機器到現在為止，因為記憶體不夠被核心殺掉的行程數（容器裡也讀得到）."""
    found = re.search(r"^oom_kill (\d+)$", _read(VMSTAT), re.MULTILINE)
    return int(found[1]) if found else None


async def _drive(
    session: Session, action: str, *flags: str, no_network: bool = False,
    files: dict[str, str] | None = None, seconds: int = BROWSER_SECONDS,
    give_up: float | None = None, place: str | None = None,
) -> Run:
    """叫瀏覽器做一件事；``place`` 是資料夾的名字，同一件事做好幾次又都要留著時才給."""
    folder = _folder(session, place or f"{action}{'-no-network' * no_network}", files)
    script = f"exec {_probe(action, *flags)} > browser.log 2>&1"
    before = _memory_kills()
    outcome = await _isolated(
        session, folder, script, seconds=seconds, no_network=no_network, give_up=give_up
    )
    after = _memory_kills()
    killed = None if before is None or after is None else after - before
    return Run(action, folder, outcome, _steps(folder), killed, no_network, files or {})


def _named(check: str, no_network: bool) -> str:
    return f"{check}_without_network" if no_network else check


async def check_browser(session: Session) -> bool:
    """第一張圖都開不出來時，後面兩項不用再試：答案一樣，線索已經印了."""
    versions = await _versions(session)
    if not await _opens(session):
        return False
    page = await _page(session)
    drawn = await _webgl(session)
    return versions and page and drawn


async def _versions(session: Session) -> bool:
    """瀏覽器與 Playwright 印得出版本；Playwright 用的 Node 就是映像那一份."""
    folder = _folder(session, "versions")
    outcome = await _isolated(session, folder, _VERSIONS, seconds=QUESTION_SECONDS)
    found = _values(outcome.output)
    ok = re.search(r"\b\d+(\.\d+){3}\b", found.get("chromium", "")) is not None
    ok = ok and re.fullmatch(r"\d+(\.\d+)+", found.get("playwright", "")) is not None
    ok = ok and found.get("node", "").startswith("v") and found["node"] == found.get("driver_node")
    ok = ok and found.get("node_file", "") == found.get("driver_node_file")
    ok = ok and found.get("missing_libraries") == ""
    sizes = _values(await _bare(folder, _SIZES))
    return emit("browser_versions", ok, **found, sizes=sizes, output=outcome.output[-1500:])


async def _opens(session: Session, *, no_network: bool = False) -> bool:
    run = await _drive(session, "open", no_network=no_network)
    ok = run.finished and run.steps["title"].get("title") == TITLE
    ok = ok and _png_size(run.folder / "blank.png") == PICTURE
    version = run.steps.get("launched", {}).get("version")
    emit(_named("browser_opens", no_network), ok, version=version, **run.numbers())
    if not ok:
        await _explain(session, run, _QUESTIONS | _OPENING_QUESTIONS)
        _, elsewhere, _, there = _COMPARED[no_network]
        folder = _folder(session, "dump-dom")
        said = await _at(session, elsewhere, folder, _OPENING_QUESTIONS["--dump-dom"])
        _clue(f"--dump-dom {there}", said)
    return ok


async def _page(session: Session, *, no_network: bool = False) -> bool:
    """按了按鈕字會變；截圖的尺寸與色塊的顏色都對；兩個中文字與空白畫出來都不一樣."""
    run = await _drive(session, "page", no_network=no_network)
    clicked = run.steps.get("clicked", {})
    pictures = {name: run.folder / f"{name}.png" for name in ("blank", "page")}
    words = [run.folder / f"word-{number}.png" for number in range(3)]
    different = {path.read_bytes() for path in words if path.is_file()}
    colour = await _colour(session, run.folder)
    ok = run.finished and (clicked.get("before"), clicked.get("after")) == ("before", "after")
    ok = ok and {name: _png_size(path) for name, path in pictures.items()} == dict.fromkeys(
        pictures, PICTURE
    )
    ok = ok and pictures["blank"].read_bytes() != pictures["page"].read_bytes()
    ok = ok and colour == PATCH and len(different) == len(words)
    emit(
        _named("browser_page", no_network), ok, clicked=clicked.get("after"), colour=colour,
        different_words=len(different), **run.numbers(),
    )
    if not ok:
        await _explain(session, run, _QUESTIONS)
    return ok


async def _colour(session: Session, folder: Path) -> list[int] | str:
    """截圖裡色塊那一點的顏色（映像沒有讀圖的 Python 套件，用 ffmpeg 切出那一點）."""
    x, y = PATCH_AT
    script = (
        f"ffmpeg -nostdin -v error -i page.png -vf format=rgb24,crop=1:1:{x}:{y}"
        " -f rawvideo -pix_fmt rgb24 - | od -An -tu1"
    )
    output = (await _isolated(session, folder, script, seconds=QUESTION_SECONDS)).output
    parts = output.split()
    return [int(one) for one in parts] if all(one.isdigit() for one in parts) else output[-500:]


def _drew(run: Run) -> bool:
    """讀回的兩點：三角形裡面是指定的顏色（各畫法四捨五入不同，容許差 2），外面是背景."""
    seen = run.steps.get("webgl", {})
    return run.finished and all(
        len(seen.get(name) or []) == len(want)
        and all(abs(one - other) <= 2 for one, other in zip(seen[name], want, strict=True))
        for name, want in (("inside", TRIANGLE), ("outside", BACKGROUND))
    )


async def _webgl(session: Session, *, no_network: bool = False) -> bool:
    run = await _drive(session, "webgl", no_network=no_network)
    ok = _drew(run)
    emit(_named("browser_webgl", no_network), ok, drawn=run.steps.get("webgl"), **run.numbers())
    if not ok:
        await _explain(session, run, _QUESTIONS)
        for flags in OTHER_WAYS_TO_DRAW:
            again = await _drive(session, "webgl", *flags, no_network=no_network)
            told = ("webgl", "error", "driver_error")
            answer = {name: again.steps[name] for name in told if name in again.steps}
            answer = {"ok": _drew(again), **again.numbers(), **answer}
            _clue(f"{run.title} with {' '.join(flags)}", json.dumps(answer, ensure_ascii=False))
    return ok


# ── 沒過時的線索 ────────────────────────────────────────────────────────────────


async def _explain(session: Session, run: Run, questions: dict[str, str]) -> None:
    """先印已經寫下的，再問環境，再和少一層的地方比；追蹤最慢，放最後."""
    _show(run)
    for title, script in questions.items():
        answer = await _isolated(
            session, run.folder, script, seconds=QUESTION_SECONDS, no_network=run.no_network
        )
        _clue(title, f"{answer.output}\n(exit {answer.code}, failure {answer.failure})")
    await _elsewhere(session, run)
    await _trace(session, run)


async def _at(session: Session, where: str, folder: Path, script: str) -> str:
    """同一段 shell 在 ``_COMPARED`` 說的那個地方跑，回傳它印的."""
    if where == "bare":
        return await _bare(folder, script)
    no_network = where == "no network"
    return (await _isolated(session, folder, script, no_network=no_network)).output


async def _elsewhere(session: Session, run: Run) -> None:
    """同一件事在少一層的地方做一次：也做不到，就不是這一層的問題."""
    _, elsewhere, _, there = _COMPARED[run.no_network]
    folder = _folder(session, f"{run.action}-elsewhere", run.files)
    script = f'{_probe(run.action)} > browser.log 2>&1; echo "exit $?"'
    said = await _at(session, elsewhere, folder, script)
    title = f"{run.action} {there}"
    _clue(f"{title}: how far it got", _read(folder / "progress.jsonl") + said)
    _clue(f"{title}: what the browser said", _read(folder / "browser.log"))


def _show(run: Run) -> None:
    _clue(f"{run.title}: how far it got", _read(run.folder / "progress.jsonl"))
    _clue(f"{run.title}: what the browser said", _read(run.folder / "browser.log"))
    _clue(f"{run.title}: what the command said", run.outcome.output)
    for picture in sorted(run.folder.glob("*.png")):  # 都很小：整張印，折成幾行的接起來就能解
        code = base64.b64encode(picture.read_bytes()).decode()
        _clue(f"{run.title}: {picture.name} in base64", code)


def _shape(line: str) -> str:
    """行程編號與隨機的檔名換成 ``#``，兩次執行才比得起來."""
    return re.sub(r"[0-9a-fA-F]{6,}|\d+", "#", line)


async def _trace(session: Session, run: Run) -> None:
    """同一件事在追蹤下各做一次：只有這裡被拒絕的呼叫，和少一層的地方一樣被拒絕的分開印."""
    action = run.action
    here, elsewhere, only_here, there = _COMPARED[run.no_network]
    build = "gcc -O1 -w -o refused_calls refused_calls.c || exit 1"
    script = (
        f"{build}\nexec ./refused_calls {TRACE_SECONDS} refused.txt {_probe(action)}"
        " > browser.log 2>&1"
    )
    refused = {}
    for where in (here, elsewhere):
        folder = _folder(session, f"{action}-traced-{where.replace(' ', '-')}", run.files)
        shutil.copyfile(HERE / "refused_calls.c", folder / "refused_calls.c")
        said = await _at(session, where, folder, script)
        refused[where] = _read(folder / "refused.txt").splitlines()
        reached = list(_steps(folder))
        ending = _read(folder / "browser.log").splitlines()[-10:]
        _clue(f"{action}, traced, {where}", "\n".join([f"steps: {reached}", said, *ending]))
    usual = {_shape(line) for line in refused[elsewhere]}
    only = [line for line in refused[here] if _shape(line) not in usual]
    _clue(f"{action}: refused only {only_here}", "\n".join(only))
    _clue(f"{action}: refused {there} too", "\n".join(refused[elsewhere]))
