"""更新維護者的 Docker 後的檢查腳本（ADR-0344）：只讀、花錢的那段一版只跑一次.

不碰 Docker、網路與瀏覽器：指令、網頁與容器的回答都由假的 ``World`` 給。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "after_update_check.py"
LIVE = ROOT / "ToukaChat/e2e-real/live"
_spec = importlib.util.spec_from_file_location("after_update_check_cli", SCRIPT)
assert _spec is not None and _spec.loader is not None
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

FILES = ("ToukaProxy/src/main.py", "ToukaHeartbeat/models.py", "ToukaChat/src/page.tsx")
OTHERS = ("uv.lock", "ToukaProxy/Dockerfile", "ToukaHeartbeat/awaken.py")
SOURCE = b"print('touka')\r\n"
CHECKED_OUT = datetime(2026, 12, 30, 8, 39, 57, tzinfo=UTC)
STARTED = "2026-12-30T08:40:48.68767077Z"
BUILT = "2026-12-30T08:40:28.220208853Z"
HELPER = "2026-12-30 16:41:16,385 - src.services.local_bridge_log - INFO - Local helper "
HEALTHY = json.dumps({"status": "healthy", "permission_config_degraded": False})
ACCOUNT = "tester@example.com"


def _container(
    name: str, *, health: str | None = "healthy", image: str = "sha256:" + "a" * 64
) -> dict:
    state: dict = {"Status": "running", "StartedAt": STARTED}
    if health:
        state["Health"] = {"Status": health}
    return {
        "Name": f"/{name}",
        "State": state,
        "RestartCount": 0,
        # 每次重建都會變，拿它來比會一直說不對
        "Image": f"sha256:index-of-{name}",
        "ImageManifestDescriptor": {
            "digest": image,
            "platform": {"os": "linux", "architecture": "amd64"},
        },
        "Config": {"Image": f"{name}:local"},
    }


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
        self.logs_exit = 0
        self.dirty = ""
        self.mismatch: dict[str, str] = {}
        self.checked: dict[str, str] = {}
        self.built: dict[str, str] = {}
        self.newest: dict[str, str] = {}
        self.pages = {
            (8000, "/health"): (200, HEALTHY),
            (3001, "/login"): (200, "<html>"),
            (8082, "/status"): (200, json.dumps({"status": "running"})),
        }
        self.browser_exit = 0
        self.sends = True
        self.browser_said = ""
        self.steps = [{"name": "說一句話", "ok": True, "note": "有回覆，US$0.0400"}]

    def run(self, command: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        self.ran.append(command)
        out, code = "", 0
        if command[:2] == ["docker", "inspect"]:
            out = json.dumps(self.containers)
        elif command[:3] == ["docker", "image", "inspect"]:
            assert command[3:5] == ["--platform", "linux/amd64"]
            assert len(command) == 6  # 只查名字：重建後用舊的編號會查不到
            name = command[5].removesuffix(":local")
            used = next(c for c in self.containers if c["Name"] == f"/{name}")
            image = {
                "Id": self.newest.get(name, used["ImageManifestDescriptor"]["digest"]),
                "Created": "2026-12-01T00:00:00Z",  # 整份用快取時是舊的，不能拿來比
                "Metadata": {"LastTagTime": self.built.get(name, BUILT)},
            }
            out = json.dumps([image])
        elif command[:2] == ["docker", "logs"]:
            out, code = self.logs.get(command[-1], ""), self.logs_exit
        elif command[:2] == ["docker", "exec"]:
            name = command[command.index("/app") + 1]
            self.checked[name] = str(options["input"])
            out = self.mismatch.get(name, "")
            code = int(bool(out))
        elif "status" in command:
            out = self.dirty
        elif "ls-files" in command:
            first = command[command.index("--") + 1]
            out = next(name for name in FILES if name.startswith(first)) + "\0"
        elif "rev-parse" in command:
            out = "abc123def456\n"
        elif "playwright" in command:
            env = options["env"]
            assert isinstance(env, dict)
            self.env = env
            folder = Path(env["AFTER_UPDATE_OUT"])
            (folder / "steps.json").write_text(json.dumps(self.steps), "utf-8")
            if self.sends:
                (folder / "sent").touch(exist_ok=False)
            code = self.browser_exit
        error = self.browser_said if "playwright" in command else ""
        return subprocess.CompletedProcess(command, code, out, error)

    def fetch(self, port: int, path: str) -> tuple[int, str]:
        return self.pages[port, path]

    def browser_runs(self) -> int:
        return sum("playwright" in command for command in self.ran)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    for name in (*FILES, *OTHERS):
        source = tmp_path / name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(SOURCE)
        os.utime(source, (CHECKED_OUT.timestamp(), CHECKED_OUT.timestamp()))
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
    for container in world.containers:  # 重建過但內容沒變：還是同一版
        container["Image"] = "sha256:rebuilt"
    assert _paid(world) == cli.EXIT_PROBLEM
    assert world.browser_runs() == 1
    for backend in (0, 1):  # 又更新了一版
        _use(world, backend, "d")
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


def test_a_browser_that_never_ends_is_reported(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    normal = world.run

    def stuck(command: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        if "playwright" in command:
            raise subprocess.TimeoutExpired(command, 900)
        return normal(command, **options)

    monkeypatch.setattr(cli, "run", stuck)
    assert _paid(world) == cli.EXIT_PROBLEM
    assert "太久" in capsys.readouterr().out


def test_why_the_browser_could_not_start_is_shown(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.browser_exit, world.steps, world.browser_said = 1, [], "npm error engine Unsupported"
    assert _paid(world) == cli.EXIT_PROBLEM
    assert "engine Unsupported" in capsys.readouterr().out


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


def _set_page(world: World, port: int, path: str, answer: object) -> None:
    world.pages[port, path] = (200, answer if isinstance(answer, str) else json.dumps(answer))


def _use(world: World, which: int, mark: str) -> None:
    """這個容器換成另一個內容的映像。"""
    world.containers[which]["ImageManifestDescriptor"]["digest"] = "sha256:" + mark * 64


BREAKS: dict[str, Callable[[World], object]] = {
    "stopped": lambda w: w.containers[0]["State"].update(Status="exited"),
    "unhealthy": lambda w: w.containers[0]["State"]["Health"].update(Status="unhealthy"),
    "starting": lambda w: w.containers[0]["State"]["Health"].update(Status="starting"),
    "restarted": lambda w: w.containers[0].update(RestartCount=2),
    "another image": lambda w: _use(w, 1, "e"),
    "unknown image": lambda w: w.containers[3].pop("ImageManifestDescriptor"),
    "missing": lambda w: w.containers.pop(),
    # 後端直接用資料夾裡的檔：比內容永遠一樣，要看它是不是在那之後才啟動
    "backend not restarted": lambda w: w.containers[0]["State"].update(
        StartedAt="2026-12-30T08:39:00Z"
    ),
    "changed after everything": lambda w: os.utime(w.repo / "ToukaProxy/src/main.py"),
    "old executor": lambda w: w.mismatch.update({"touka-executor": "main.py: FAILED\n"}),
    "old heartbeat": lambda w: w.mismatch.update({"touka-heartbeat": "models.py: FAILED\n"}),
    "web not rebuilt": lambda w: w.built.update({"touka-chat": "2026-12-30T08:39:00Z"}),
    "backend not rebuilt": lambda w: w.built.update({"touka-proxy": "2026-12-30T08:39:00Z"}),
    "heartbeat not rebuilt": lambda w: w.built.update({"touka-heartbeat": "2026-12-30T08:39:00Z"}),
    # 只有依賴更新：程式碼一樣，但映像裡是舊套件
    "packages changed": lambda w: os.utime(w.repo / "uv.lock"),
    "base image changed": lambda w: os.utime(w.repo / "ToukaProxy/Dockerfile"),
    "heartbeat not restarted": lambda w: os.utime(w.repo / "ToukaHeartbeat/awaken.py"),
    "built but not switched": lambda w: w.newest.update({"touka-chat": "sha256:" + "f" * 64}),
    "dirty": lambda w: setattr(w, "dirty", " M ToukaProxy/src/main.py\n"),
    "health": lambda w: _set_page(
        w, 8000, "/health", {"status": "healthy", "permission_config_degraded": True}
    ),
    "health text": lambda w: _set_page(w, 8000, "/health", "<html>"),
    "web": lambda w: w.pages.update({(3001, "/login"): (500, "")}),
    "heartbeat": lambda w: _set_page(w, 8082, "/status", {"status": "stopped"}),
    "no logs": lambda w: setattr(w, "logs_exit", 1),
    "traceback": lambda w: w.logs.update(
        {"touka-executor": "Traceback (most recent call last):\n"}
    ),
    "error line": lambda w: w.logs.update({"touka-proxy": "2026-12-30 - x - ERROR - it broke\n"}),
    "server error": lambda w: w.logs.update(
        {"touka-heartbeat": 'INFO:     172.19.0.1:4 - "GET /status HTTP/1.1" 500 Oops\n'}
    ),
}


@pytest.mark.parametrize("what", sorted(BREAKS))
def test_any_free_check_that_fails_stops_before_spending(
    world: World, what: str, capsys: pytest.CaptureFixture[str]
) -> None:
    BREAKS[what](world)
    assert _paid(world) == cli.EXIT_PROBLEM
    assert world.browser_runs() == 0
    assert "不對" in capsys.readouterr().out


def test_a_container_that_is_still_starting_says_to_wait(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    BREAKS["starting"](world)
    assert _main(world, "--free-only") == cli.EXIT_PROBLEM
    assert "等一分鐘" in capsys.readouterr().out


def test_the_backend_and_the_program_container_are_switched_together(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.newest["touka-proxy"] = "sha256:" + "f" * 64
    assert _main(world, "--free-only") == cli.EXIT_PROBLEM
    assert "--force-recreate touka-proxy touka-executor" in capsys.readouterr().out


def test_debug_logs_of_the_browser_tool_are_never_on(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``DEBUG=pw:api`` 會把打進欄位的字（密碼）寫到輸出。"""
    monkeypatch.setenv("DEBUG", "pw:api")
    monkeypatch.setenv("PWDEBUG", "1")
    monkeypatch.setenv("KEPT_FOR_THE_BROWSER", "yes")
    assert _paid(world) == cli.EXIT_OK
    assert "DEBUG" not in world.env
    assert "PWDEBUG" not in world.env
    assert world.env["KEPT_FOR_THE_BROWSER"] == "yes"


def test_the_code_is_compared_where_the_folder_is_not_mounted(world: World) -> None:
    """後端的容器掛著資料夾，拿它比等於自己比自己；要比的是另外兩個容器裡烤進映像的那一份。"""
    assert _main(world, "--free-only") == cli.EXIT_OK
    mark = hashlib.sha256(SOURCE).hexdigest()
    assert world.checked == {
        "touka-executor": f"{mark}  ToukaProxy/src/main.py\n",
        "touka-heartbeat": f"{mark}  models.py\n",
    }


def test_settings_that_touka_writes_itself_do_not_count_as_changed_code(world: World) -> None:
    """``ToukaProxy/config`` 也在版控裡，使用者在畫面上改權限就會寫到。"""
    assert _main(world, "--free-only") == cli.EXIT_OK
    looked = next(command for command in world.ran if "status" in command)
    places = looked[looked.index("--") + 1 :]
    assert places[0] == "."
    assert set(places[1:]) == {
        f":(exclude){name}/config" for name in ("ToukaProxy", "ToukaDispatch", "ToukaHeartbeat")
    }


def test_a_change_only_in_the_web_tests_needs_no_new_web(world: World) -> None:
    assert _main(world, "--free-only") == cli.EXIT_OK
    looked = next(command for command in world.ran if "ToukaChat" in command)
    assert {":(exclude)ToukaChat/e2e-real", ":(exclude,glob)ToukaChat/**/__tests__/**"} <= set(
        looked
    )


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
    assert {command[1] for command in docker} == {"inspect", "image", "logs", "exec"}
    assert [" ".join(command[2:]) for command in docker if command[1] == "exec"] == [
        f"-i -w /app {name} sha256sum --check --quiet -"
        for name in ("touka-executor", "touka-heartbeat")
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
    for setting in (
        'trace: "off"',
        'video: "off"',
        "retries: 0",
        "workers: 1",
        'process.env.PLAYWRIGHT_NO_COPY_PROMPT = "1"',
    ):
        assert setting in config
