"""瀏覽器在執行器裡的檢查（``tests/docker/browser_check.py``）：判得出好壞，沒過時留得下線索.

真的瀏覽器只有 CI 的 ``container`` 工作跑得到，而且沒過要再等一輪才看得到，所以這裡用假的執行器與
假的 Playwright 先確認：每一種證據壞掉都算沒過、卡住時照樣印出走到哪一步與瀏覽器的訊息、
``browser_probe.py`` 照順序做完每一步。``refused_calls.c`` 在有 gcc 的 Linux 上真的編譯、追蹤一條
會被拒絕的指令。
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import re
import shutil
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from src.services.execution_broker import run_sync

from tests.docker import browser_check, executor_run
from tests.docker.executor_run import Outcome

DOCKER = Path(browser_check.__file__).parent
PAGE = (DOCKER / "browser_page.html").read_text(encoding="utf-8")
PROBE = (DOCKER / "browser_probe.py").read_text(encoding="utf-8")
PEAK = {"mb": 300, "processes": 9, "threads": 120, "container_threads": 130}
VERSIONS = {
    "playwright": "1.2.3", "chromium": "Chromium 156.0.8078.159 built on Debian",
    "node": "v1.2.3", "driver_node": "v1.2.3",
    "node_file": "/image/node", "driver_node_file": "/image/node", "missing_libraries": "",
}
WEBGL = {
    "inside": [51, 102, 204, 255], "outside": [0, 0, 0, 255], "error": 0, "renderer": "SwiftShader",
}


def _png(size: tuple[int, int], body: str) -> bytes:
    return b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + struct.pack(">II", *size) + body.encode()


class Executor:
    """假的執行器：照指令交回結果，並寫下真的那支程式會留下的檔."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.versions = dict(VERSIONS)
        self.steps = {
            "driver": {}, "launched": {"version": "156.0"}, "first_picture": {},
            "title": {"title": browser_check.TITLE},
            "clicked": {"before": "before", "after": "after"}, "webgl": WEBGL, "closed": {},
        }
        self.files = {
            "blank.png": _png((320, 240), "blank"),
            "page.png": _png((320, 240), "page" * browser_check.CLUE_WIDTH),
            **{f"word-{number}.png": _png((48, 48), str(number)) for number in range(3)},
        }
        self.colour = "  200  30  60\n"
        self.code: int | None = 0
        self.stuck_line = ""
        self.peak: dict[str, int] | None = PEAK
        self.vmstat = root / "vmstat"
        self.killed, self.killed_before = 0, 7  # 核心累計的數字：更早的也算在裡面
        self._count_kills()
        self.limits: list[tuple[float, int]] = []
        self.networks: list[bool] = []  # 每一條指令有沒有網路
        self.scripts: list[str] = []
        self.bare = 0  # 沒有隔離的跑了幾次

    def project(self, name: str) -> Path:
        return self.root / name

    def _count_kills(self) -> None:
        text = f"nr_free_pages 5\noom_kill {self.killed_before}\nswap_ra 0\n"
        self.vmstat.write_text(text, encoding="utf-8")

    async def run_project(
        self, session, name, argv, *, timeout, max_seconds, no_network
    ) -> Outcome:
        assert session is self
        self.limits.append((timeout, max_seconds))
        self.networks.append(not no_network)
        place, script = re.fullmatch(r"cd (\S+) \|\| exit 1\n(.*)", argv[2], re.DOTALL).groups()
        self.scripts.append(script)
        folder = self.project(name) / place
        output, code = self._answer(folder, script)
        return Outcome(code, output, None, 1.5)

    def _answer(self, folder: Path, script: str) -> tuple[str, int | None]:
        if script == browser_check._VERSIONS:
            return "".join(f"{name}={value}\n" for name, value in self.versions.items()), 0
        if "ffmpeg" in script:
            return self.colour, 0
        if "refused_calls" in script:
            lines = ["chrome openat(/sys/x1) = Permission denied", "node socket(1, 2) = no 77"]
            lines += [] if self.networks[-1] else ["chrome connect(unix /bus) = not permitted"]
            (folder / "refused.txt").write_text("\n".join(lines), encoding="utf-8")
            return "", 0
        if "browser_probe.py" in script:
            assert (folder / "page.html").read_text(encoding="utf-8") == PAGE
            assert (folder / "browser_probe.py").read_text(encoding="utf-8") == PROBE
            lines = [
                json.dumps({"step": name, "at": 0.5, "peak": PEAK, **detail})
                for name, detail in self.steps.items()
            ]
            (folder / "progress.jsonl").write_text(
                "\n".join([*lines, self.stuck_line]), encoding="utf-8"
            )
            (folder / "browser.log").write_text("[pid=7][err] why it stopped", encoding="utf-8")
            if self.peak is not None:
                (folder / "peak.json").write_text(json.dumps(self.peak), encoding="utf-8")
            self.killed_before += self.killed
            self._count_kills()
            for name, content in self.files.items():
                (folder / name).write_bytes(content)
            return "", self.code
        return "answered\n", 0


@pytest.fixture
def executor(tmp_path, monkeypatch) -> Executor:
    fake = Executor(tmp_path)

    async def bare(folder: Path, script: str) -> str:
        fake.bare += 1
        if "refused_calls" in script:
            line = "node socket(1, 2) = no 78"  # 只有編號不同：當成同一件
            (folder / "refused.txt").write_text(line, encoding="utf-8")
        elif "browser_probe.py" in script:
            (folder / "progress.jsonl").write_text('{"step": "bare step"}\n', encoding="utf-8")
            (folder / "browser.log").write_text("bare browser", encoding="utf-8")
        return "image_mb=3000\n" if script == browser_check._SIZES else "bare\n"

    monkeypatch.setattr(browser_check, "run_project", fake.run_project)
    monkeypatch.setattr(browser_check, "_bare", bare)
    monkeypatch.setattr(browser_check, "VMSTAT", fake.vmstat)
    return fake


def _check(executor: Executor, capsys) -> tuple[bool, dict[str, dict], dict[str, str]]:
    ok = asyncio.run(browser_check.check_browser(executor))
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    clues: dict[str, str] = {}
    for line in lines:
        if "clue" in line:
            clues[line["clue"]] = clues.get(line["clue"], "") + line["line"] + "\n"
    return ok, {line["check"]: line for line in lines if "check" in line}, clues


def test_good_evidence_passes_and_prints_the_numbers(executor, capsys):
    ok, checks, clues = _check(executor, capsys)
    assert ok and clues == {}
    assert list(checks) == ["browser_versions", "browser_opens", "browser_page", "browser_webgl"]
    assert all(check["ok"] for check in checks.values())
    assert checks["browser_versions"]["sizes"] == {"image_mb": "3000"}
    for name in ("browser_opens", "browser_page", "browser_webgl"):
        assert (checks[name]["peak"], checks[name]["memory_kills"]) == (PEAK, 0), name
        assert checks[name]["first_picture_at"] == 0.5, name
    assert checks["browser_webgl"]["drawn"]["renderer"] == "SwiftShader"


def test_the_executor_ends_a_browser_before_this_side_gives_up(executor, capsys):
    """先由執行器收掉：這邊先放棄的話，指令印出來的都拿不到."""
    _check(executor, capsys)
    assert {seconds for _, seconds in executor.limits} == {browser_check.QUESTION_SECONDS, 120}
    assert all(timeout > seconds for timeout, seconds in executor.limits)
    assert browser_check.TRACE_SECONDS < browser_check.BROWSER_SECONDS == 120


def _set(attribute, key, value):
    def change(executor: Executor) -> None:
        getattr(executor, attribute)[key] = value

    return change


def _drop(attribute, key):
    return lambda executor: getattr(executor, attribute).pop(key)


@pytest.mark.parametrize(
    ("red", "damage"),
    [
        ("browser_versions", _set("versions", "driver_node", "v1.2.4")),
        ("browser_versions", _set("versions", "driver_node_file", "/playwright/node")),
        ("browser_versions", _set("versions", "chromium", "error while loading libraries")),
        ("browser_versions", _set("versions", "playwright", "")),
        ("browser_versions", _set("versions", "missing_libraries", "libnss3.so => not found")),
        ("browser_versions", _drop("versions", "missing_libraries")),
        ("browser_opens", _set("steps", "title", {"title": "about:blank"})),
        ("browser_opens", _set("files", "blank.png", b"")),
        ("browser_opens", _drop("steps", "closed")),
        ("browser_opens", lambda executor: setattr(executor, "code", 1)),
        ("browser_page", _set("steps", "clicked", {"before": "before", "after": "before"})),
        ("browser_page", _drop("steps", "clicked")),
        ("browser_page", _set("files", "page.png", _png((320, 200), "page"))),
        ("browser_page", _set("files", "page.png", _png((320, 240), "blank"))),
        ("browser_page", _set("files", "word-1.png", _png((48, 48), "0"))),
        ("browser_page", _drop("files", "word-2.png")),
        ("browser_page", lambda executor: setattr(executor, "colour", " 255 255 255\n")),
        ("browser_page", lambda executor: setattr(executor, "colour", "page.png: No such file")),
        ("browser_webgl", _set("steps", "webgl", {"problem": "no webgl context"})),
        ("browser_webgl", _set("steps", "webgl", {**WEBGL, "inside": [0, 0, 0, 255]})),
        ("browser_webgl", _set("steps", "webgl", {**WEBGL, "outside": WEBGL["inside"]})),
        ("browser_webgl", _drop("steps", "webgl")),
    ],
)
def test_any_damaged_evidence_is_red(executor, capsys, red, damage):
    damage(executor)
    ok, checks, clues = _check(executor, capsys)
    assert not ok
    assert [name for name, check in checks.items() if not check["ok"]] == [red]
    if red != "browser_versions":  # 那一項自己的輸出就是線索
        action = red.removeprefix("browser_")
        action = "open" if action == "opens" else action
        assert "why it stopped" in clues[f"{action}: what the browser said"]
        assert all("answered" in clues[title] for title in browser_check._QUESTIONS)
        assert "bare step" in clues[f"{action} without isolation: how far it got"]
        assert "bare browser" in clues[f"{action} without isolation: what the browser said"]
        for name in filter(executor.files.get, executor.files):  # 空的檔沒有東西可以印
            assert base64.b64decode(clues[f"{action}: {name} in base64"]) == executor.files[name]


# ── 完全沒有網路時，同樣三件事 ─────────────────────────────────────────────────────

THREE = {"open": "browser_opens", "page": "browser_page", "webgl": "browser_webgl"}


def _without_network(executor: Executor, capsys, action: str) -> tuple[bool, dict, dict[str, str]]:
    work = {
        "open": browser_check._opens, "page": browser_check._page, "webgl": browser_check._webgl,
    }[action]
    ok = asyncio.run(work(executor, no_network=True))
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    clues: dict[str, str] = {}
    for line in lines:
        if "clue" in line:
            clues[line["clue"]] = clues.get(line["clue"], "") + line["line"] + "\n"
    return ok, {line["check"]: line for line in lines if "check" in line}, clues


@pytest.mark.parametrize("action", THREE)
def test_the_same_things_are_asked_without_network(executor, capsys, action):
    ok, checks, clues = _without_network(executor, capsys, action)
    assert ok and clues == {} and list(checks) == [f"{THREE[action]}_without_network"]
    assert executor.networks[0] is False and f"{action} >" in executor.scripts[0]
    _check(executor, capsys)
    assert all(executor.networks[2 if action == "page" else 1:])  # 平常那幾項照舊有網路


@pytest.mark.parametrize("action", THREE)
def test_what_only_fails_without_network_is_compared_with_the_network(executor, capsys, action):
    """要說得出是哪個呼叫：和「一樣在隔離裡、有網路」比，不是和沒有隔離比."""
    del executor.steps["closed"]
    ok, checks, clues = _without_network(executor, capsys, action)
    assert not ok and not checks[f"{THREE[action]}_without_network"]["ok"]
    assert executor.bare == 0 and True in executor.networks and False in executor.networks
    asked = dict(zip(executor.scripts, executor.networks, strict=True))  # 環境也在沒有網路時問
    assert {asked[script] for script in browser_check._QUESTIONS.values()} == {False}
    assert "why it stopped" in clues[f"{action} without network: what the browser said"]
    assert "why it stopped" in clues[f"{action} with network: what the browser said"]
    assert clues[f"{action}: refused only without network"].split() == [
        "chrome", "connect(unix", "/bus)", "=", "not", "permitted",
    ]
    assert "/sys/x1" in clues[f"{action}: refused with network too"]
    if action == "open":
        assert "answered" in clues["--dump-dom with network"]


def test_files_for_an_action_are_there_every_time(executor, capsys):
    """再做一次（少一層的地方、追蹤下）時，那件事要的檔照樣在."""
    seen: list[str] = []
    answer = executor._answer

    def looking(folder: Path, script: str):
        if "browser_probe.py" in script or "refused_calls" in script:
            seen.append((folder / "send.json").read_text(encoding="utf-8"))
        return answer(folder, script)

    executor._answer = looking

    async def work() -> Path:
        run = await browser_check._drive(
            executor, "open", no_network=True, files={"send.json": "given"}, place="its-own",
        )
        await browser_check._explain(executor, run, {})
        return run.folder

    assert asyncio.run(work()).name == "its-own"
    assert seen == ["given"] * 4
    capsys.readouterr()


def test_giving_up_first_leaves_the_limit_to_the_executor(executor, capsys):
    async def work() -> None:
        await browser_check._drive(executor, "open", give_up=15)
        await browser_check._drive(executor, "open", seconds=15)

    asyncio.run(work())
    capsys.readouterr()
    assert executor.limits == [(15, 120), (15 + browser_check.GIVE_UP_AFTER, 15)]


def test_a_stuck_browser_leaves_its_clues(executor, capsys):
    """逾時時指令的輸出是空的：線索全部來自寫在專案資料夾裡的檔，最後一行只寫一半也讀得到前面."""
    executor.steps = {"driver": {}}
    executor.files = {}
    executor.code = None
    executor.stuck_line = '{"step": "laun'
    executor.peak = {**PEAK, "mb": 1900}  # 最後一步之後才長大的
    ok, checks, clues = _check(executor, capsys)
    assert not ok
    assert list(checks) == ["browser_versions", "browser_opens"]  # 開不起來就不試後面兩項
    assert checks["browser_opens"]["last_step"] == "driver"
    assert checks["browser_opens"]["exit"] is None
    assert checks["browser_opens"]["peak"]["mb"] == 1900
    assert '"driver"' in clues["open: how far it got"]
    asked = browser_check._QUESTIONS.keys() | browser_check._OPENING_QUESTIONS.keys()
    assert clues.keys() >= asked | {"--dump-dom without isolation"}
    assert "/sys/x1" in clues["open: refused only in isolation"]
    assert "socket" not in clues["open: refused only in isolation"]
    assert "socket" in clues["open: refused without isolation too"]


def test_a_kill_for_lack_of_memory_is_told_apart(executor, capsys):
    """記憶體不夠被核心殺掉，和逾時、自己當掉都是信號 9：靠核心的計數分得出來."""
    executor.code, executor.killed = 137, 2
    _, checks, _ = _check(executor, capsys)
    assert checks["browser_opens"]["memory_kills"] == 2
    executor.vmstat = executor.root / "elsewhere"  # 讀不到就說不知道，不說 0
    browser_check.VMSTAT.unlink()
    executor.peak = None  # 連程式都沒跑起來
    _, checks, _ = _check(executor, capsys)
    opened = checks["browser_opens"]
    assert (opened["memory_kills"], opened["peak"]) == (None, None)


def test_other_ways_to_draw_are_tried_when_3d_fails(executor, capsys):
    executor.steps["webgl"] = {"problem": "no webgl context"}
    _, _, clues = _check(executor, capsys)
    for flags in browser_check.OTHER_WAYS_TO_DRAW:
        assert "no webgl context" in clues[f"webgl with {' '.join(flags)}"]
        assert any(" ".join(("webgl", *flags)) in script for script in executor.scripts)


def test_another_way_to_draw_that_breaks_says_why(executor, capsys):
    """畫的那一步沒走到時，它自己的錯與收尾的錯都要看得到."""
    del executor.steps["webgl"]
    executor.steps |= {"error": {"error": "no gpu"}, "driver_error": {"error": "driver gone"}}
    _, _, clues = _check(executor, capsys)
    answers = [text for title, text in clues.items() if title.startswith("webgl with --")]
    assert len(answers) == len(browser_check.OTHER_WAYS_TO_DRAW)
    assert all("no gpu" in answer and "driver gone" in answer for answer in answers)


# ── 印出來的線索 ────────────────────────────────────────────────────────────────


def _clue(capsys, text: str) -> list[dict]:
    browser_check._clue("one", text)
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def test_a_long_clue_keeps_both_ends_and_says_how_much_is_missing(capsys):
    """瀏覽器重複當掉時，第一句常常才是原因：只留最後面會被後來的堆疊擠掉."""
    first, last = browser_check.FIRST_LINES, browser_check.LAST_LINES
    lines = [f"line {number}" for number in range(first + last + 25)]
    printed = [entry["line"] for entry in _clue(capsys, "\n".join(lines))]
    assert printed == [*lines[:first], "(25 lines left out)", *lines[-last:]]
    printed = [entry["line"] for entry in _clue(capsys, "\n".join(lines[25:]))]
    assert printed == lines[25:]  # 剛好裝得下就一行不少


def test_the_refused_calls_are_never_cut():
    source = (DOCKER / "refused_calls.c").read_text(encoding="utf-8")
    most = int(re.search(r"#define LINES (\d+)", source)[1])
    room = browser_check.FIRST_LINES + browser_check.LAST_LINES
    assert most < room  # 寫滿時會多一行「還有」


def test_a_long_line_is_folded_not_cut(capsys):
    line = "".join(str(number % 10) for number in range(2 * browser_check.CLUE_WIDTH + 5))
    entries = _clue(capsys, f"before\n{line}\n\nafter")
    assert [entry.get("continued", False) for entry in entries] == [
        False, False, True, True, False, False,
    ]
    assert "".join(entry["line"] for entry in entries[1:4]) == line
    assert [entries[place]["line"] for place in (0, 4, 5)] == ["before", "", "after"]
    assert [entry["line"] for entry in _clue(capsys, " \n")] == ["(nothing)"]


# ── 在執行器裡跑一條指令（``executor_run.py``）─────────────────────────────────────


@pytest.mark.parametrize(
    ("which", "no_network"), [("run_project", False), ("run_project", True), ("run_agent", False)]
)
def test_the_limits_reach_the_executor(monkeypatch, which, no_network):
    """傳漏了不會有錯，只會悄悄變回 60 秒或變回有網路：由這邊先放棄，指令印出來的都拿不到."""
    seen: dict[str, object] = {}

    class Runner:
        def plan(self, request):
            seen["request"] = request
            return SimpleNamespace(
                argv=("relay",), cwd=None, env={}, pass_fds=(), status=None, release=lambda: None
            )

        def failure(self, status: bytes) -> None:
            assert status == b""

    class Broker:
        async def acquire(self, grant, source):
            seen["dedicated"] = source.dedicated
            return SimpleNamespace(profile="profile", runner=Runner())

    async def spawn(*argv, **_: object):
        async def communicate() -> tuple[bytes, None]:
            return b"said", None

        return SimpleNamespace(communicate=communicate, returncode=0)

    async def wait_for(waiting, timeout):
        seen["timeout"] = timeout
        return await waiting

    monkeypatch.setattr(executor_run, "spawn_exec", spawn)
    fake = SimpleNamespace(wait_for=wait_for, subprocess=asyncio.subprocess)
    monkeypatch.setattr(executor_run, "asyncio", fake)
    session = SimpleNamespace(broker=Broker(), grant="grant")
    limits = {"timeout": 135.0, "max_seconds": 120}
    if which == "run_project":
        run = executor_run.run_project(
            session, "browser", ("true",), path="/elsewhere", no_network=no_network, **limits
        )
    else:
        run = executor_run.run_agent(session, ("true",), **limits)
    outcome = asyncio.run(run)
    assert (outcome.code, outcome.output) == (0, "said")
    request = seen["request"]
    assert (seen["timeout"], request.max_seconds, request.argv) == (135.0, 120, ("true",))
    assert seen["dedicated"] is (which == "run_project")
    assert request.no_network is no_network
    path = "/elsewhere" if which == "run_project" else executor_run.AGENT_PATH
    assert request.env == {"PATH": path}


@pytest.mark.skipif(sys.platform != "linux", reason="the container is Linux")
def test_the_run_without_isolation_answers_and_gives_up(tmp_path, monkeypatch):
    """對照的那一次也要拿得到輸出，家目錄是那個資料夾；停不下來的到時間就殺掉."""
    said = asyncio.run(browser_check._bare(tmp_path, 'echo "$HOME"; pwd; echo wrong >&2'))
    assert said.split() == [str(tmp_path), str(tmp_path), "wrong"]
    monkeypatch.setattr(browser_check, "BROWSER_SECONDS", 1)
    assert "no answer" in asyncio.run(browser_check._bare(tmp_path, "sleep 25; echo late"))


@pytest.mark.skipif(sys.platform != "linux", reason="the container is Linux")
def test_the_question_about_writing_names_each_place(tmp_path):
    """寫不進去的說原因，後面的照樣問；試寫的檔不留下."""
    script = browser_check._QUESTIONS["where it can write"]
    script = script.replace("for one in", f"for one in {tmp_path}/missing", 1)
    said = asyncio.run(browser_check._bare(tmp_path, script))
    assert said.count(f"can write: {tmp_path}\n") == 2  # 家目錄與暫存
    assert "can write: .\n" in said and "cannot touch" in said and " / " in said
    assert list(tmp_path.iterdir()) == []


def test_the_page_says_what_the_check_expects():
    assert f"<title>{browser_check.TITLE}</title>" in PAGE
    assert f"rgb({', '.join(map(str, browser_check.PATCH))})" in PAGE
    colour = re.search(r"FragColor = vec4\((.+?)\)", PAGE)[1].split(",")
    assert [round(255 * float(one)) for one in colour] == browser_check.TRIANGLE
    assert "problem: `no webgl context: ${why}`" in PAGE  # 瀏覽器自己說的理由


# ── 開瀏覽器的那支程式 ──────────────────────────────────────────────────────────


class FakePage:
    def __init__(self) -> None:
        self.said, self.word = "before", ""

    def set_default_timeout(self, timeout: int) -> None:
        assert timeout <= 30_000

    def goto(self, url: str) -> None:
        assert url == "about:blank"

    def set_content(self, html: str) -> None:
        self.html = html

    def title(self) -> str:
        return re.search(r"<title>(.*)</title>", self.html)[1]

    def inner_text(self, selector: str) -> str:
        assert selector == "#said"
        return self.said

    def click(self, selector: str) -> None:
        assert selector == "button"
        self.said = "after"

    def evaluate(self, script: str, value: str | None = None) -> dict | None:
        if script == "triangle()":
            return WEBGL
        self.word = value
        return None

    def locator(self, selector: str) -> FakePage:
        assert selector == "#word"
        return self

    def screenshot(self, *, path: str) -> None:
        Path(path).write_text(self.word, encoding="utf-8")


class FakeChromium:
    """Playwright 的入口與瀏覽器：只記下怎麼開的."""

    version = "156.0"

    def __init__(self) -> None:
        self.error, self.launched = "", {}
        self.starting, self.leaving = "", ""  # driver 開不起來、收尾時出的錯
        self.known_when_leaving: list[str] = []
        self.chromium = self
        self.closed = False

    def __enter__(self) -> FakeChromium:
        if self.starting:
            raise RuntimeError(self.starting)
        return self

    def __exit__(self, *_: object) -> None:
        self.known_when_leaving = list(browser_check._steps(Path()))
        if self.leaving:
            raise RuntimeError(self.leaving)

    def launch(self, **options: object) -> FakeChromium:
        self.launched = options
        if self.error:
            raise RuntimeError(self.error)
        return self

    def new_page(self, *, viewport: dict) -> FakePage:
        assert (viewport["width"], viewport["height"]) == browser_check.PICTURE
        return FakePage()

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def probe(tmp_path, monkeypatch):
    """載入 ``browser_probe.py``，Playwright 換成假的；目前的資料夾是那次的資料夾."""
    fake = FakeChromium()
    monkeypatch.setitem(sys.modules, "playwright", SimpleNamespace())
    module = SimpleNamespace(sync_playwright=lambda: fake)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", module)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "page.html").write_text(PAGE, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("probe_under_test", DOCKER / "browser_probe.py")
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    monkeypatch.setattr(loaded, "TREE", SimpleNamespace(start=lambda: None, peak=PEAK))
    loaded.fake = fake
    return loaded


@pytest.mark.parametrize(
    ("action", "extra"),
    [("open", []), ("page", ["clicked", "page_picture", "words"]), ("webgl", ["webgl"])],
)
def test_the_probe_writes_down_every_step(probe, tmp_path, action, extra):
    assert probe.main(action, ["--some-flag"]) == 0
    steps = browser_check._steps(tmp_path)
    assert list(steps) == ["driver", "launched", "first_picture", "title", *extra, "closed"]
    assert steps["title"]["title"] == browser_check.TITLE
    assert all(step["peak"] == PEAK for step in steps.values())
    assert probe.fake.closed
    assert probe.fake.launched == {
        "executable_path": browser_check.CHROMIUM, "timeout": 30_000, "args": ["--some-flag"],
    }
    if action == "page":
        assert (steps["clicked"]["before"], steps["clicked"]["after"]) == ("before", "after")
        words = {path.read_text(encoding="utf-8") for path in tmp_path.glob("word-*.png")}
        assert words == set(probe.WORDS) and len(words) == 3
    if action == "webgl":
        assert {name: steps["webgl"][name] for name in WEBGL} == WEBGL


def test_the_probe_writes_down_both_ends_of_an_error(probe, tmp_path):
    """Playwright 的錯誤很長：開頭說哪裡錯，結尾是瀏覽器最後的訊息."""
    probe.fake.error = "launch failed" + "." * (2 * probe.ERROR_ENDS) + "last words"
    assert probe.main("open", []) == 1
    steps = browser_check._steps(tmp_path)
    assert list(steps) == ["driver", "error"]
    assert steps["error"]["type"] == "RuntimeError"
    assert steps["error"]["error"].startswith("launch failed")
    assert steps["error"]["ending"].endswith("last words")
    assert steps["error"]["left_out"] == len("launch failed" + "last words")


def test_the_reason_is_written_before_playwright_shuts_down(probe, tmp_path):
    """收尾要等 driver 結束：可能卡到被殺掉，也可能自己又出錯，原本的原因都要還在."""
    probe.fake.error, probe.fake.leaving = "the real reason", "driver connection closed"
    assert probe.main("open", []) == 1
    assert probe.fake.known_when_leaving == ["driver", "error"]
    steps = browser_check._steps(tmp_path)
    assert list(steps) == ["driver", "error", "driver_error"]
    assert steps["error"]["error"] == "the real reason"
    assert steps["driver_error"]["error"] == "driver connection closed"


@pytest.mark.parametrize(
    ("damage", "last"),
    [("starting", []), ("leaving", ["driver", "launched", "first_picture", "title", "closed"])],
)
def test_a_driver_that_does_not_start_or_stop_is_an_error(probe, tmp_path, damage, last):
    setattr(probe.fake, damage, "no driver")
    assert probe.main("open", []) == 1
    steps = browser_check._steps(tmp_path)
    assert list(steps) == [*last, "driver_error"]
    assert steps["driver_error"]["error"] == "no driver"


def test_the_clock_starts_with_the_process(probe, tmp_path, monkeypatch):
    """匯入 Playwright 也要時間：從匯入完才算，「第一張圖在第幾秒」會太好看."""
    monkeypatch.setattr(probe, "PROC", tmp_path)
    assert probe.seconds_alive() is None  # 量不到就不印一個太好看的數字
    (tmp_path / "self").mkdir()
    fields = ["S", *("1" for _ in range(18)), "49250", "7", "7"]  # 第 22 欄：開機後幾個單位
    text = f"10 (odd) name) {' '.join(fields)}"
    (tmp_path / "self" / "stat").write_text(text, encoding="utf-8")
    monkeypatch.setattr(probe.os, "sysconf", {"SC_CLK_TCK": 100}.get, raising=False)
    monkeypatch.setattr(probe.time, "CLOCK_BOOTTIME", 7, raising=False)
    monkeypatch.setattr(probe.time, "clock_gettime", {7: 500.0}.get, raising=False)
    assert probe.seconds_alive() == 7.5
    probe.note("first_picture")
    assert browser_check._steps(Path())["first_picture"]["at"] == 7.5


@pytest.mark.skipif(sys.platform != "linux", reason="the container is Linux")
def test_the_clock_reads_the_real_process(tmp_path):
    """真的開一個行程：睡過的時間算在內."""
    (tmp_path / "playwright").mkdir()
    (tmp_path / "playwright" / "__init__.py").write_text("", encoding="utf-8")
    slow = "import time\ntime.sleep(0.5)\nsync_playwright = None\n"
    (tmp_path / "playwright" / "sync_api.py").write_text(slow, encoding="utf-8")
    shutil.copyfile(DOCKER / "browser_probe.py", tmp_path / "browser_probe.py")
    code = "import browser_probe; print(browser_probe.seconds_alive())"
    done = run_sync(
        [sys.executable, "-B", "-c", code], cwd=tmp_path, capture_output=True, text=True, check=True
    )
    assert 0.5 <= float(done.stdout) < 60


def test_the_probe_counts_its_whole_tree(probe, tmp_path, monkeypatch):
    """自己、孫行程都算，別人的不算；共用的記憶體照 Pss 均分，讀不到才用 VmRSS；記下最大值."""
    monkeypatch.setattr(probe, "PROC", tmp_path / "proc")
    monkeypatch.setattr(probe.os, "getpid", lambda: 10)

    def process(pid: int, parent: int, rss: int, pss: int | None) -> None:
        folder = tmp_path / "proc" / str(pid)
        folder.mkdir(parents=True)
        status = f"Name:\tx\nPPid:\t{parent}\nVmRSS:\t{rss * 1024} kB\nThreads:\t4\n"
        (folder / "status").write_text(status, encoding="utf-8")
        if pss is not None:
            (folder / "smaps_rollup").write_text(f"Rss: 1 kB\nPss: {pss * 1024} kB\n", "utf-8")

    process(9, 11, 50, 20)  # 編號比父行程小也要找到
    process(10, 1, 50, 30)
    process(11, 10, 40, None)
    process(12, 1, 999, 999)
    (tmp_path / "proc" / "13").mkdir()  # 剛好結束的行程
    tree = probe.Tree()
    tree.sample()
    peak = {"mb": 90, "processes": 3, "threads": 12, "container_threads": 16}
    assert tree.peak == peak
    shutil.rmtree(tmp_path / "proc" / "11")
    tree.sample()
    assert tree.peak == peak
    process(14, 10, 50, 50)
    tree.sample()  # 不等下一步就寫下：被殺掉時才看得到後來長到多大
    assert json.loads(Path("peak.json").read_text("utf-8")) == {**peak, "mb": 100}


# ── 被拒絕的呼叫 ────────────────────────────────────────────────────────────────

GCC = shutil.which("gcc")


@pytest.mark.skipif(sys.platform != "linux" or GCC is None, reason="needs gcc on Linux")
class TestRefusedCalls:
    @pytest.fixture(scope="class")
    def tracer(self, tmp_path_factory) -> Path:
        folder = tmp_path_factory.mktemp("tracer")
        source = DOCKER / "refused_calls.c"
        argv = [GCC, "-O1", "-w", "-o", "refused_calls", str(source)]
        built = run_sync(argv, cwd=folder, capture_output=True, text=True, check=False)
        assert built.returncode == 0, built.stderr
        return folder / "refused_calls"

    def _trace(
        self, tracer: Path, folder: Path, seconds: int, script: str
    ) -> tuple[int, list[str]]:
        argv = [str(tracer), str(seconds), "refused.txt", "/bin/sh", "-c", script]
        done = run_sync(argv, cwd=folder, capture_output=True, text=True, timeout=30, check=False)
        report = folder / "refused.txt"
        assert report.is_file(), done.stderr
        return done.returncode, report.read_text(encoding="utf-8").splitlines()

    def test_says_who_was_refused_what_and_ends_like_the_command(self, tracer, tmp_path):
        (tmp_path / "not-a-program").write_text("x", encoding="utf-8")  # 沒有執行權限：root 也被拒
        script = "(./not-a-program); (./not-a-program); exit 7"
        code, lines = self._trace(tracer, tmp_path, 20, script)
        assert code == 7, lines
        [line] = [line for line in lines if "not-a-program" in line]  # 同樣的只寫一次
        assert line == "sh execve(./not-a-program) = Permission denied"

    def test_a_refused_move_between_folders_is_written_down(self, tracer, tmp_path):
        """Landlock 不准搬到別的資料夾時回 EXDEV；這裡用跨檔案系統的硬連結換到同一個錯誤."""
        _, lines = self._trace(tracer, tmp_path, 20, "ln /proc/version copy; true")
        assert any(
            line.startswith("ln link") and line.endswith("Invalid cross-device link")
            for line in lines
        ), lines

    def test_a_crash_is_written_down(self, tracer, tmp_path):
        code, lines = self._trace(tracer, tmp_path, 20, "kill -ABRT $$")
        assert code == 128 + 6
        assert any(line.startswith("sh signal 6") for line in lines), lines

    def test_it_ends_when_the_time_is_up(self, tracer, tmp_path):
        code, _ = self._trace(tracer, tmp_path, 1, "sleep 25; true")
        assert code == -14  # SIGALRM
