"""更新維護者的 Docker 後的檢查腳本（ADR-0344）：只讀、花錢的那段一版只跑一次.

不碰 Docker、網路與瀏覽器：指令、網頁與容器的回答都由假的 ``World`` 給。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "after_update_check.py"
LIVE = ROOT / "ToukaChat/e2e-real/live"
_spec = importlib.util.spec_from_file_location("after_update_check_cli", SCRIPT)
assert _spec is not None and _spec.loader is not None
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

SOURCE = b"print('touka')\r\n"
STARTED = "2026-12-30T08:40:48.68767077Z"
HELPER = "2026-12-30 16:41:16,385 - src.services.local_bridge_log - INFO - Local helper "
HEALTHY = json.dumps({"status": "healthy", "permission_config_degraded": False})
ACCOUNT = "tester@example.com"


def _container(
    name: str, *, health: str | None = "healthy", image: str = "sha256:" + "a" * 64
) -> dict:
    state: dict = {"Status": "running", "StartedAt": STARTED}
    if health:
        state["Health"] = {"Status": health}
    return {"Name": f"/{name}", "State": state, "RestartCount": 0, "Image": image}


class World:
    """假的電腦：記下跑過哪些指令，照設定好的內容回答。"""

    def __init__(self, repo: Path) -> None:
        self.repo = repo
        self.ran: list[list[str]] = []
        self.containers = [
            _container("touka-proxy"),
            _container("touka-executor"),
            _container("touka-heartbeat", health=None, image="sha256:" + "b" * 64),
            _container("touka-chat", health=None, image="sha256:" + "c" * 64),
        ]
        self.logs = {"touka-proxy": HELPER + "connected (version 0.19.0)\n"}
        self.dirty = ""
        self.mismatch = ""
        self.pages = {
            (8000, "/health"): (200, HEALTHY),
            (3001, "/login"): (200, "<html>"),
            (8082, "/status"): (200, json.dumps({"status": "running"})),
        }
        self.browser_exit = 0
        self.sends = True
        self.steps = [{"name": "說一句話", "ok": True, "note": "有回覆，US$0.0400"}]

    def run(self, command: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        self.ran.append(command)
        out, code = "", 0
        if command[:2] == ["docker", "inspect"]:
            out = json.dumps(self.containers)
        elif command[:2] == ["docker", "logs"]:
            out = self.logs.get(command[-1], "")
        elif command[:2] == ["docker", "exec"]:
            self.checked = str(options["input"])
            out, code = self.mismatch, int(bool(self.mismatch))
        elif "status" in command:
            out = self.dirty
        elif "ls-files" in command:
            out = "ToukaProxy/src/main.py\0"
        elif "rev-parse" in command:
            out = "abc123def456\n"
        elif "playwright" in command:
            env = options["env"]
            assert isinstance(env, dict)
            self.env = env
            out = Path(env["AFTER_UPDATE_OUT"])
            (out / "steps.json").write_text(json.dumps(self.steps), "utf-8")
            if self.sends:
                (out / "sent").touch(exist_ok=False)
            code = self.browser_exit
        return subprocess.CompletedProcess(command, code, out, "")

    def fetch(self, port: int, path: str) -> tuple[int, str]:
        return self.pages[port, path]

    def browser_runs(self) -> int:
        return sum("playwright" in command for command in self.ran)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    source = tmp_path / "ToukaProxy/src/main.py"
    source.parent.mkdir(parents=True)
    source.write_bytes(SOURCE)
    password = tmp_path / ".toukadev/tester-account/tester.txt"
    password.parent.mkdir(parents=True)
    password.write_text("not-a-real-password", "utf-8")
    made = World(tmp_path)
    monkeypatch.setattr(cli, "run", made.run)
    monkeypatch.setattr(cli, "fetch", made.fetch)
    monkeypatch.setattr(cli, "npx", lambda: "npx")
    return made


def _main(world: World, *more: str) -> int:
    return cli.main(["--repo", str(world.repo), *more])


def _paid(world: World) -> int:
    return _main(world, "--account", ACCOUNT)


def test_everything_fine_runs_the_browser_once_and_never_shows_the_password(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _paid(world) == cli.EXIT_OK
    assert world.browser_runs() == 1
    said = capsys.readouterr().out
    plan = json.loads((LIVE / "after_update.json").read_text("utf-8"))
    # 禁令 61：跑之前先把帳號、內容、上限與寫入範圍印出來
    contents = (plan["soul"], plan["greeting"], plan["photo_question"])
    for shown in (ACCOUNT, *contents, "US$0.3", "不重試", "寫入"):
        assert shown in said
    assert "有回覆，US$0.0400" in said
    assert "not-a-real-password" not in said + repr(world.ran) + repr(world.env)


def test_the_paid_part_runs_only_once_for_the_same_version(world: World) -> None:
    assert _paid(world) == cli.EXIT_OK
    assert _paid(world) == cli.EXIT_PROBLEM
    assert world.browser_runs() == 1
    for backend in world.containers[:2]:  # 又更新了一版
        backend["Image"] = "sha256:" + "d" * 64
    assert _paid(world) == cli.EXIT_OK
    assert world.browser_runs() == 2


def test_a_failed_paid_part_is_not_repeated(world: World) -> None:
    world.browser_exit = 1
    world.steps = [{"name": "傳一張照片", "ok": False, "note": "沒有說對顏色"}]
    assert _paid(world) == cli.EXIT_PROBLEM
    assert _paid(world) == cli.EXIT_PROBLEM
    assert world.browser_runs() == 1


def test_free_only_never_starts_the_browser_and_does_not_use_up_the_one_run(world: World) -> None:
    assert _main(world, "--free-only") == cli.EXIT_OK
    assert world.browser_runs() == 0
    assert _paid(world) == cli.EXIT_OK


def test_the_paid_part_needs_an_account(world: World) -> None:
    with pytest.raises(SystemExit) as stopped:
        _main(world)
    assert stopped.value.code == cli.EXIT_USAGE
    assert world.ran == []


def test_a_missing_password_file_stops_before_using_up_the_run(world: World) -> None:
    (world.repo / ".toukadev/tester-account/tester.txt").unlink()
    assert _paid(world) == cli.EXIT_PROBLEM
    assert world.browser_runs() == 0
    assert not list(world.repo.rglob("after-update"))


def test_stopping_before_anything_was_sent_does_not_use_up_the_run(world: World) -> None:
    world.browser_exit, world.sends = 1, False
    world.steps = [{"name": "登入測試帳號", "ok": False, "note": "測試帳號登入沒有成功"}]
    assert _paid(world) == cli.EXIT_PROBLEM
    world.browser_exit, world.sends = 0, True
    assert _paid(world) == cli.EXIT_OK
    assert world.browser_runs() == 2


def test_the_browser_part_marks_the_run_before_the_first_message() -> None:
    """標記的檔名兩邊要一樣；已經在就建不起來。"""
    live = (LIVE / "after_update.live.ts").read_text("utf-8")
    assert f'path.join(out, "{cli.SENT}"), "", {{ flag: "wx" }}' in live


def _break(world: World, what: str) -> None:
    proxy = world.containers[0]
    if what == "stopped":
        proxy["State"]["Status"] = "exited"
    elif what == "unhealthy":
        proxy["State"]["Health"]["Status"] = "unhealthy"
    elif what == "restarted":
        proxy["RestartCount"] = 2
    elif what == "another image":
        world.containers[1]["Image"] = "sha256:" + "e" * 64
    elif what == "missing":
        world.containers.pop()
    elif what == "code":
        world.mismatch = "ToukaProxy/src/main.py: FAILED\n"
    elif what == "dirty":
        world.dirty = " M ToukaProxy/src/main.py\n"
    elif what == "health":
        degraded = {"status": "healthy", "permission_config_degraded": True}
        world.pages[8000, "/health"] = (200, json.dumps(degraded))
    elif what == "health text":
        world.pages[8000, "/health"] = (200, "<html>")
    elif what == "web":
        world.pages[3001, "/login"] = (500, "")
    elif what == "heartbeat":
        world.pages[8082, "/status"] = (200, json.dumps({"status": "stopped"}))
    elif what == "traceback":
        world.logs["touka-executor"] = "Traceback (most recent call last):\n"
    elif what == "error line":
        world.logs["touka-heartbeat"] = "2026-12-30 16:41:11,267 - x - ERROR - it broke\n"
    elif what == "server error":
        world.logs["touka-proxy"] += 'INFO: 172.19.0.1:43376 - "GET /v1/souls HTTP/1.1" 500 Oops\n'


@pytest.mark.parametrize(
    "what",
    [
        "stopped",
        "unhealthy",
        "restarted",
        "another image",
        "missing",
        "code",
        "dirty",
        "health",
        "health text",
        "web",
        "heartbeat",
        "traceback",
        "error line",
        "server error",
    ],
)
def test_any_free_check_that_fails_stops_before_spending(
    world: World, what: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _break(world, what)
    assert _paid(world) == cli.EXIT_PROBLEM
    assert world.browser_runs() == 0
    assert "不對" in capsys.readouterr().out


def test_the_running_code_is_compared_with_the_bytes_in_the_folder(world: World) -> None:
    assert _main(world, "--free-only") == cli.EXIT_OK
    assert world.checked == f"{hashlib.sha256(SOURCE).hexdigest()}  ToukaProxy/src/main.py\n"


@pytest.mark.parametrize(
    ("log", "said"),
    [
        (HELPER + "connected (version 0.19.0)\n", "0.19.0"),
        (
            HELPER
            + "connected (version 0.19.0)\n"
            + HELPER
            + "disconnected: no contact for 90 s\n",
            "沒有連上",
        ),
        ("", "沒有連上"),
        (
            HELPER + "connected (version 0.19.0)\n" + HELPER + "reports lease p3bWg5 (99 s left)\n",
            "0.19.0",
        ),
    ],
)
def test_the_helper_is_reported_but_never_stops_the_check(
    world: World, log: str, said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """小幫手是維護者自己開的，沒開不算更新壞了。"""
    world.logs["touka-proxy"] = log
    assert _main(world, "--free-only") == cli.EXIT_OK
    assert said in next(line for line in capsys.readouterr().out.splitlines() if "小幫手" in line)


def test_warnings_are_listed_but_do_not_fail(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.logs["touka-proxy"] += "2026-12-30 16:41:11,267 - x - WARNING - old \x1b[31mrole\n"
    assert _main(world, "--free-only") == cli.EXIT_OK
    said = capsys.readouterr().out
    assert "old " in said
    assert "\x1b" not in said  # 紀錄檔的內容不能改到終端機


def test_only_reads_and_only_named_containers(world: World) -> None:
    assert _paid(world) == cli.EXIT_OK
    docker = [command for command in world.ran if command[0] == "docker"]
    assert {command[1] for command in docker} == {"inspect", "logs", "exec"}
    assert [" ".join(command[2:]) for command in docker if command[1] == "exec"] == [
        "-i -w /app touka-proxy sha256sum --check --quiet -"
    ]
    git = {command[3] for command in world.ran if command[0] == "git"}
    assert git == {"status", "ls-files", "rev-parse"}


def test_no_automatic_check_can_start_the_paid_part() -> None:
    """會花錢：不進 CI、守衛、npm 指令，也不會被沙盒的瀏覽器測試撿走（禁令 61）。"""
    names = re.compile(r"after_update_check\.py|e2e-real/live|after_update\.live")
    package = json.loads((ROOT / "ToukaChat/package.json").read_text("utf-8"))
    places = [json.dumps(package["scripts"]), (ROOT / "scripts/guard_all.py").read_text("utf-8")]
    workflows = list((ROOT / ".github/workflows").glob("*.yml"))
    assert workflows
    places += [path.read_text("utf-8") for path in workflows]
    places += [path.read_text("utf-8") for path in (ROOT / "tests/smoke").rglob("*.py")]
    assert not [text[:80] for text in places if names.search(text)]
    default_match = re.compile(r"\.(?:spec|test)\.[cm]?[jt]sx?$")
    assert not [path.name for path in LIVE.iterdir() if default_match.search(path.name)]


def test_the_browser_part_keeps_no_recording_that_could_hold_the_password() -> None:
    config = (LIVE / "playwright.config.ts").read_text("utf-8")
    for setting in ('trace: "off"', 'video: "off"', "retries: 0", "workers: 1"):
        assert setting in config
