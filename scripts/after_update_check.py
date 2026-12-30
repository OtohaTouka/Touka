# ruff: noqa: T201, S603, TRY003
"""更新維護者的 Docker 後檢查一次（ADR-0344）.

先做不花錢的：容器、程式是不是資料夾裡那一版、健康檢查、網頁、心跳、紀錄檔、小幫手。
維護者的後端直接用資料夾裡的檔，和它比等於自己比自己；所以比的是另外兩個容器裡、
建置時放進映像的那一份，再看映像與後端是不是在那些檔最後一次改過之後才建置、啟動。
都對了，才用測試帳號開自己的瀏覽器，在真的 Touka 上看排程、說一句話、重新整理、傳一張照片。
那兩則會花錢：內容與上限固定在 ``ToukaChat/e2e-real/live/after_update.json``，
同一版只跑一次、不重試；內容、則數或上限要改，先問維護者。
只由継初、継燈在更新後執行，不進任何自動測試（禁令 61）。

    python scripts/after_update_check.py --repo <資料夾> --account <測試帳號>
    python scripts/after_update_check.py --repo <資料夾> --free-only

除了瀏覽器裡那段對話，只讀不寫；結果與截圖留在那個資料夾的 ``.toukadev`` 暫存裡。
結束碼：0 都對；1 有不對的；2 參數不對。
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import io
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

EXIT_OK: Final = 0
EXIT_PROBLEM: Final = 1
EXIT_USAGE: Final = 2

ROOT: Final = Path(__file__).resolve().parents[1]
CHAT: Final = ROOT / "ToukaChat"
LIVE: Final = "e2e-real/live"
HOST: Final = "127.0.0.1"
PROXY: Final = "touka-proxy"
EXECUTOR: Final = "touka-executor"
HEARTBEAT: Final = "touka-heartbeat"
CHAT_CONTAINER: Final = "touka-chat"
CONTAINERS: Final = (PROXY, EXECUTOR, HEARTBEAT, CHAT_CONTAINER)
SWITCH: Final = "docker compose up -d --force-recreate"
BACKEND_SOURCES: Final = ("ToukaProxy/src", "ToukaMemory/src", "ToukaDispatch")
HEARTBEAT_SOURCES: Final = "ToukaHeartbeat/"
HEARTBEAT_MOUNTED: Final = "ToukaHeartbeat/awaken.py"
LOCKED: Final = "uv.lock"
# 只改這兩個，後端的映像也要重建
BACKEND_IMAGE: Final = (LOCKED, "ToukaProxy/Dockerfile")
WEB_SOURCES: Final = (
    "ToukaChat",
    ":(exclude)ToukaChat/e2e",
    ":(exclude)ToukaChat/e2e-real",
    ":(exclude,glob)ToukaChat/**/__tests__/**",
)
# 有進版控、但 Touka 自己會寫的設定：改過不代表程式改過
WRITTEN_BY_TOUKA: Final = tuple(
    f":(exclude){name}/config" for name in ("ToukaProxy", "ToukaDispatch", "ToukaHeartbeat")
)
REQUEST_SECONDS: Final = 15
MAX_ANSWER_BYTES: Final = 1024 * 1024
COMMAND_SECONDS: Final = 120
BROWSER_SECONDS: Final = 900
HTTP_OK: Final = 200
SHOWN_CHARS: Final = 200
PASSWORD_FILE: Final = (".toukadev", "tester-account", "tester.txt")
RESULTS: Final = (".toukadev", "tmp", "after-update")
# 送出第一則之前由瀏覽器那段建立；在的話這一版就不再送
SENT: Final = "sent"
SHOWN_WARNINGS: Final = 10
_BAD_LOG: Final = re.compile(
    r"Traceback \(most recent call last\)|\b(?:ERROR|CRITICAL)\b|HTTP/1\.\d\" 5\d\d\b"
)
_HELPER: Final = re.compile(
    r"Local helper (?:(connected|changed version)|(disconnected|refused))(.*)"
)
_HELPER_VERSION: Final = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")


class Wrong(Exception):
    """這一項不對；訊息是給人看的。"""


def run(command: Sequence[str], **options: Any) -> subprocess.CompletedProcess[str]:
    """跑一個指令，收下輸出；不經 shell。"""
    settings = {"capture_output": True, "timeout": COMMAND_SECONDS, **options}
    return subprocess.run(command, check=False, encoding="utf-8", errors="replace", **settings)


def fetch(port: int, path: str) -> tuple[int, str]:
    """讀本機的一頁：不走代理、不跟轉址。"""
    connection = http.client.HTTPConnection(HOST, port, timeout=REQUEST_SECONDS)
    try:
        connection.request("GET", path)
        answer = connection.getresponse()
        return answer.status, answer.read(MAX_ANSWER_BYTES).decode("utf-8", "replace")
    finally:
        connection.close()


def npx() -> str | None:
    """Node 的 ``npx``；要在專案指定的 Node 版本底下執行這支腳本。"""
    return shutil.which("npx")


def shown(text: str) -> str:
    """紀錄檔與網頁的內容不可信：看不見的字元換掉、只留一行的長度。"""
    return "".join(char if char.isprintable() else "?" for char in text.strip())[:SHOWN_CHARS]


def _output(command: Sequence[str], **options: Any) -> str:
    done = run(command, **options)
    if done.returncode != 0:
        raise Wrong(f"{' '.join(command[:3])} 沒有成功：{shown(done.stderr or done.stdout)}")
    return done.stdout


class Check:
    """一次檢查：``repo`` 是 Docker 建置用的那個資料夾。"""

    def __init__(self, repo: Path) -> None:
        self.repo = repo
        self.containers: dict[str, dict[str, Any]] = {}

    def _git(self, *words: str) -> str:
        return _output(["git", "-C", str(self.repo), *words])

    def _content(self, name: str) -> str:
        """容器用的映像的內容代號。不用 ``Image``：內容沒變，重建後那個編號也會變."""
        try:
            return self.containers[name]["ImageManifestDescriptor"]["digest"]
        except KeyError:
            raise Wrong(f"這個 Docker 看不出 {name} 用的是哪個映像") from None

    def version(self) -> str:
        """同一版的代號：後端與網頁的內容都一樣就是同一版。"""
        return "-".join(self._content(n).split(":")[-1][:12] for n in (PROXY, CHAT_CONTAINER))

    def running(self) -> str:
        """四個容器都在跑、健康、沒有自己重啟過。"""
        found = json.loads(_output(["docker", "inspect", "--type", "container", *CONTAINERS]))
        self.containers = {item["Name"].lstrip("/"): item for item in found}
        for name in CONTAINERS:
            if name not in self.containers:
                raise Wrong(f"找不到 {name}")
            item, state = self.containers[name], self.containers[name]["State"]
            health = state.get("Health", {}).get("Status", "healthy")
            if health == "starting":
                raise Wrong(f"{name} 還在啟動；等一分鐘再跑一次")
            if state["Status"] != "running" or health != "healthy" or item["RestartCount"]:
                raise Wrong(
                    f"{name}：{state['Status']}、{health}、重啟過 {item['RestartCount']} 次"
                )
        if self._content(PROXY) != self._content(EXECUTOR):
            raise Wrong(f"後端和執行程式的容器不是同一個映像；{SWITCH} {PROXY} {EXECUTOR} 可以換上")
        return "四個容器都在跑，沒有重啟過"

    def _tracked(self, *places: str) -> list[str]:
        return [name for name in self._git("ls-files", "-z", "--", *places).split("\0") if name]

    def _same_inside(self, container: str, files: Sequence[str], prefix: str = "") -> None:
        """容器裡 ``/app`` 底下的這些檔，和資料夾裡的逐檔一樣。"""
        lines = (f"{_sha256(self.repo / name)}  {name.removeprefix(prefix)}\n" for name in files)
        check = ["sha256sum", "--check", "--quiet", "-"]
        done = run(["docker", "exec", "-i", "-w", "/app", container, *check], input="".join(lines))
        if done.returncode != 0:
            raise Wrong(f"{container} 的程式和資料夾不一樣：{shown(done.stdout or done.stderr)}")

    def _nothing_changed_since(self, moment: str, files: Sequence[str], told: str) -> None:
        """這些檔最後一次改過的時間早於 ``moment``；換到別的版本時，git 會重寫有差的檔。"""
        newest = max(files, key=lambda name: (self.repo / name).stat().st_mtime)
        changed = datetime.fromtimestamp((self.repo / newest).stat().st_mtime, UTC)
        if changed > datetime.fromisoformat(moment):
            raise Wrong(f"{told}：{newest} 在那之後改過")

    def _image_is_newer(self, container: str, files: Sequence[str]) -> None:
        """容器用的就是最後建好的映像，而且是在這些檔改過之後建的.

        看貼名字的時間，不看 ``Created``：內容沒變、整份用快取時，``Created`` 還是舊的。
        只查現在的名字：重建後舊的那個可能已經查不到。
        """
        used = self._content(container)
        place = self.containers[container]["ImageManifestDescriptor"]["platform"]
        platform = f"{place['os']}/{place['architecture']}"
        name = self.containers[container]["Config"]["Image"]
        look = ["docker", "image", "inspect", "--platform", platform, name]
        built = json.loads(_output(look))[0]
        if built["Id"] != used:
            # 執行程式的容器用後端的映像，要一起換
            which = f"{PROXY} {EXECUTOR}" if container == PROXY else container
            raise Wrong(f"{container} 的新映像建好了，但容器還是舊的；{SWITCH} {which} 可以換上")
        told = f"{container} 要重新建置（剛退回舊版的話，替映像多貼一個新名字就好）"
        self._nothing_changed_since(built["Metadata"]["LastTagTime"], files, told)

    def code(self) -> str:
        """跑的是資料夾裡那一版：後端、執行程式的容器、心跳與網頁。"""
        changed = self._git(
            "status", "--porcelain", "--untracked-files=no", "--", ".", *WRITTEN_BY_TOUKA
        )
        if changed.strip():
            raise Wrong(f"資料夾裡有改過、沒存進 git 的檔：{shown(changed)}")
        backend = self._tracked(*BACKEND_SOURCES, *WRITTEN_BY_TOUKA)
        beat = self._tracked(HEARTBEAT_SOURCES, *WRITTEN_BY_TOUKA)
        backend_code = [name for name in backend if name.endswith(".py")]
        beat_code = [name for name in beat if name.endswith(".py")]
        self._same_inside(EXECUTOR, backend_code)
        self._same_inside(HEARTBEAT, beat_code, HEARTBEAT_SOURCES)
        self._image_is_newer(PROXY, [*backend, *BACKEND_IMAGE])
        self._image_is_newer(HEARTBEAT, [*beat, LOCKED])
        self._image_is_newer(CHAT_CONTAINER, self._tracked(*WEB_SOURCES))
        # 這兩個容器直接用資料夾裡的檔：改過以後要重新啟動才會用到
        for name, files in ((PROXY, backend), (HEARTBEAT, [HEARTBEAT_MOUNTED])):
            started = self.containers[name]["State"]["StartedAt"]
            self._nothing_changed_since(started, files, f"{name} 要重新啟動")
        head = self._git("rev-parse", "HEAD").strip()[:9]
        return f"和資料夾的 {head} 一樣（{len(backend_code) + len(beat_code)} 個檔）"

    def health(self) -> str:
        """後端自己說正常，權限設定也讀得到。"""
        answer = _json(8000, "/health")
        if (
            answer.get("status") != "healthy"
            or answer.get("permission_config_degraded") is not False
        ):
            raise Wrong(shown(json.dumps(answer, ensure_ascii=False)))
        return "正常"

    def web(self) -> str:
        """網頁打得開。"""
        status, _ = fetch(3001, "/login")
        if status != HTTP_OK:
            raise Wrong(f"HTTP {status}")
        return "打得開"

    def heartbeat(self) -> str:
        """心跳服務在跑。"""
        if (answer := _json(8082, "/status")).get("status") != "running":
            raise Wrong(shown(json.dumps(answer, ensure_ascii=False)))
        return "在跑"

    def _log(self, name: str) -> list[str]:
        """這次更新以來的紀錄；心跳與網頁沒換版時會一直跑著，後端啟動以前的不看。"""
        start = self.containers[EXECUTOR if name == EXECUTOR else PROXY]["State"]["StartedAt"]
        done = run(["docker", "logs", "--since", start, name])
        if done.returncode != 0:
            raise Wrong(f"讀不到 {name} 的紀錄：{shown(done.stderr or done.stdout)}")
        return (done.stdout + done.stderr).splitlines()

    def logs(self) -> str:
        """紀錄檔裡沒有錯誤；警告列出來給人看。"""
        warnings = []
        for name in CONTAINERS:
            lines = self._log(name)
            if bad := next((line for line in lines if _BAD_LOG.search(line)), None):
                raise Wrong(f"{name}：{shown(bad)}")
            warnings += [f"\n      {name}：{shown(line)}" for line in lines if " WARNING " in line]
        return f"沒有錯誤；警告 {len(warnings)} 則" + "".join(warnings[:SHOWN_WARNINGS])

    def helper(self) -> str:
        """小幫手連上了沒有；沒開不算更新壞了。"""
        last = [found for line in self._log(PROXY) if (found := _HELPER.search(line))][-1:]
        if not last or last[0][2]:
            return "沒有連上（要用的話請打開小幫手）"
        versions = _HELPER_VERSION.findall(last[0][3])
        return f"連上了，版本 {versions[-1] if versions else '看不出來'}"

    def free(self) -> Iterator[tuple[str, str, bool]]:
        """不花錢的，照順序；前面的不對，後面的多半也不準，所以遇到就停。"""
        for title, check in (
            ("容器", self.running),
            ("程式", self.code),
            ("健康檢查", self.health),
            ("網頁", self.web),
            ("心跳", self.heartbeat),
            ("紀錄檔", self.logs),
            ("小幫手", self.helper),
        ):
            try:
                yield title, check(), True
            except (Wrong, OSError, subprocess.TimeoutExpired, http.client.HTTPException) as error:
                yield title, str(error), False
                return


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _json(port: int, path: str) -> dict[str, Any]:
    status, text = fetch(port, path)
    try:
        answer = json.loads(text)
    except ValueError:
        answer = None
    if status != HTTP_OK or not isinstance(answer, dict):
        raise Wrong(f"HTTP {status}：{shown(text)}")
    return answer


def show(title: str, note: str, ok: bool) -> None:
    """印一行結果。"""
    print(f"{'  對 ' if ok else '不對'}  {title}：{note}")


def in_the_browser(repo: Path, version: str, account: str) -> bool:
    """會花錢的那兩則：同一版只跑一次，跑壞了也不重來。"""
    plan = json.loads((CHAT / LIVE / "after_update.json").read_text("utf-8"))
    password = repo.joinpath(*PASSWORD_FILE)
    out = repo.joinpath(*RESULTS, version)
    program = npx()
    if not password.is_file() or program is None:
        show("瀏覽器", "找不到測試帳號的密碼檔，或沒有 Node；一則都沒送", ok=False)
        return False
    if (out / SENT).exists():
        show(
            "瀏覽器",
            "這一版的那一次已經用掉（準備送第一則時就算），不再送；"
            "不花錢的可以用 --free-only，要再送請先問維護者",
            ok=False,
        )
        return False
    most, first = plan["max_cost_usd"], plan["max_first_cost_usd"]
    print(
        f"\n用 {account} 開新對話，送兩則給 {plan['soul']}（用這個靈魂設定的模型）：\n"
        f"  1. {plan['greeting']}\n  2. {plan['photo_question']}（附一張紅色的圖）\n"
        f"不重試；合計最多 US${most}，第一則超過 US${first} 就不送第二則。\n"
        f"寫入：{plan['soul']} 的這段對話與記憶、這個帳號的登入紀錄、花費統計與紀錄檔。\n"
        "靈魂回完後 Touka 照平常在背景整理舊對話，那一筆另外算，這裡看不到。\n"
    )
    out.mkdir(parents=True, exist_ok=True)
    steps = out / "steps.json"
    steps.unlink(missing_ok=True)
    # Playwright 的除錯紀錄會寫出打進欄位的字，包括密碼
    outside = dict(os.environ)  # noqa: ENV_SSOT_VIOLATION
    env = {
        **{key: value for key, value in outside.items() if key not in {"DEBUG", "PWDEBUG"}},
        "AFTER_UPDATE_OUT": str(out),
        "AFTER_UPDATE_ACCOUNT": account,
        "AFTER_UPDATE_PASSWORD_FILE": str(password),
    }
    command = [program, "playwright", "test", "--config", f"{LIVE}/playwright.config.ts"]
    try:
        done = run(command, cwd=CHAT, timeout=BROWSER_SECONDS, env=env)
        fine, said = done.returncode == 0, done.stdout + done.stderr
    except subprocess.TimeoutExpired:
        fine, said = False, "太久沒有結束；請看一下那段對話有沒有停"
    found = json.loads(steps.read_text("utf-8")) if steps.is_file() else []
    for step in found:
        show(step["name"], shown(step["note"]), step["ok"])
    if not fine and all(step["ok"] for step in found):
        show("瀏覽器", f"沒有跑完：{shown(said[-SHOWN_CHARS:])}", ok=False)
    print(f"\n截圖在 {out}")
    return fine


def main(argv: Sequence[str] | None = None) -> int:
    """命令列入口。"""
    parser = argparse.ArgumentParser(description="更新維護者的 Docker 後檢查一次（ADR-0344）")
    parser.add_argument("--repo", type=Path, required=True, help="Docker 建置用的那個資料夾")
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--account", help="測試帳號；會送固定的兩則，花一點錢")
    what.add_argument("--free-only", action="store_true", help="只做不花錢的")
    args = parser.parse_args(argv)
    repo = args.repo.resolve()
    check = Check(repo)
    fine = True
    for title, note, ok in check.free():
        show(title, note, ok)
        fine = fine and ok
    if fine and args.account:
        fine = in_the_browser(repo, check.version(), args.account)
    return EXIT_OK if fine else EXIT_PROBLEM


if __name__ == "__main__":
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
