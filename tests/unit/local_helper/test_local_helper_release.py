"""發布給一鍵更新的版本（ADR-0358 B）：``ToukaLocal/release.json`` 指的那一份真的可以給人。

規則寫成看一個 repo 的函式，先用小的假 repo 確認每一條都抓得到，再看這個 repo。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from touka_local import versions
from touka_local.paths import is_hidden_character, is_misleading_character
from touka_local.updater import MAX_SUMMARY_CHARS, parse_release

if TYPE_CHECKING:
    from collections.abc import Callable

    from conftest import VersionMaker

ROOT = Path(__file__).resolve().parents[3]
INIT = "touka_local/__init__.py"
# 能替人跑程式，底線還沒齊之前不能發（ADR-0353）。PR 7 做完、經過審查才拿掉
UNFINISHED = re.compile(r"CreateProcess|CreateAppContainerProfile")
README_LINE = re.compile(r"/OtohaTouka/Touka/([0-9a-f]{40})/ToukaLocal/install\.ps1")


class Repo:
    def __init__(self, root: Path) -> None:
        self.root = root

    def git(self, *args: str) -> str | None:
        command = ["git", "-C", str(self.root), *args]
        done = subprocess.run(command, capture_output=True, timeout=60)
        return done.stdout.decode("utf-8") if done.returncode == 0 else None

    def at(self, commit: str, name: str) -> str | None:
        return self.git("show", f"{commit}:ToukaLocal/{name}")

    def now(self, name: str) -> str | None:
        file = self.root / "ToukaLocal" / name
        return file.read_text(encoding="utf-8") if file.is_file() else None

    def base_of(self, branch: str) -> str | None:
        """和那個分支的分岔點；就在那個分支上時是合併之前的它。"""
        head, base = self.git("rev-parse", "HEAD"), self.git("merge-base", "HEAD", branch)
        return self.git("rev-parse", "HEAD^1") if base == head else base


def _flags(init: str | None) -> list[str]:
    return re.findall(r"^RELEASABLE\b.*$", init or "", re.M)


def _flag_problems(read: Callable[[str], str | None], names: list[str], where: str) -> list[str]:
    """``RELEASABLE`` 只指定一次；還沒做完的能力出現時一定是 False。"""
    flags = _flags(read(INIT))
    if flags not in (["RELEASABLE = True"], ["RELEASABLE = False"]):
        return [f"{where}: flag"]
    unfinished = any(UNFINISHED.search(read(name) or "") for name in names)
    return [f"{where}: unfinished"] if unfinished and flags == ["RELEASABLE = True"] else []


def _less_safe(repo: Repo, new: Any, old: Any) -> bool:
    """只讀這兩個號碼：以後清單多了欄位，上一版的照樣比得了；上一版找不到就不比。"""
    mine, before = (json.loads(repo.at(r.commit, "manifest.json") or "{}") for r in (new, old))
    return any(mine[name] < before.get(name, 0) for name in ("security_level", "state_format"))


def _version_problems(repo: Repo, release: Any, branches: tuple[str, ...]) -> list[str]:
    """內容變了，版號就要比兩個分支上的都高，不然小幫手看不到新版。"""
    problems = []
    for branch in branches:
        base = repo.base_of(branch)
        if base is None:
            problems.append(f"no {branch}")
            continue
        before = repo.at(base.strip(), "release.json")
        if before is None:
            continue
        old = parse_release(before.encode())
        newer = versions.release_key(release.version) > versions.release_key(old.version)
        if old.digest != release.digest and not newer:
            problems.append(f"version against {branch}")
        # 變小的話，已經裝上的人都更新不到，畫面只說「少了安全修補」
        if _less_safe(repo, release, old):
            problems.append(f"safety against {branch}")
    return problems


def release_problems(repo: Repo, branches: tuple[str, ...]) -> list[str]:
    release = parse_release((repo.now("release.json") or "").encode())
    commit = release.commit
    problems = []
    if set(README_LINE.findall(repo.now("README.md") or "")) != {commit}:
        problems.append("readme")
    if repo.git("merge-base", "--is-ancestor", commit, "HEAD") is None:
        return [*problems, "not in history"]
    data = (repo.at(commit, "manifest.json") or "").encode()
    if versions.digest_of(data) != release.digest:
        return [*problems, "manifest"]
    manifest = versions.parse_manifest(data)
    if manifest.version != release.version:
        problems.append("version name")
    for name, sha256 in manifest.files.items():
        if hashlib.sha256((repo.at(commit, name) or "").encode()).hexdigest() != sha256:
            problems.append(f"file {name}")
    # 發布的那個 commit 和現在的原始碼都要看：只看現在的，忘了關、紅了再補關，就會全綠卻發了沒關的那個
    problems += _flag_problems(lambda name: repo.at(commit, name), [*manifest.files], "released")
    if _flags(repo.at(commit, INIT)) != ["RELEASABLE = True"]:
        problems.append("released: not releasable")
    names = [
        f"touka_local/{file.name}"
        for file in sorted((repo.root / "ToukaLocal" / "touka_local").glob("*.py"))
    ]
    problems += _flag_problems(repo.now, names, "now")
    problems += _version_problems(repo, release, branches)
    summary = json.loads(repo.now("release.json") or "")["summary"]
    odd = any(is_hidden_character(c) or is_misleading_character(c) for c in summary)
    if odd or not 0 < len(summary) <= MAX_SUMMARY_CHARS:
        problems.append("summary")
    return problems


def test_what_this_repository_publishes() -> None:
    repo = Repo(ROOT)
    on_ci = os.environ.get("CI")  # noqa: ENV_SSOT_VIOLATION - CI 門檻，非產品設定
    if repo.git("rev-parse", "--is-shallow-repository") != "false\n" and not on_ci:
        pytest.skip("淺層 clone 沒有完整歷史；CI 的 contracts job 用 fetch-depth: 0")
    problems = release_problems(repo, ("origin/main", "origin/dev"))
    missing = [problem for problem in problems if problem.startswith("no origin/")]
    if missing and not on_ci:
        problems = [problem for problem in problems if problem not in missing]
    assert problems == [], (
        "發版步驟在 ToukaLocal/README.md「換版本」；說 no origin/… 的話，先把那個分支抓下來"
    )


# --- 規則自己：小的假 repo ---


class Fake:
    """一個只有小幫手的 repo：dev 上發布過 0.10.0，現在在分支 ``work`` 上。"""

    def __init__(self, root: Path, maker: VersionMaker) -> None:
        self.maker = maker
        self.repo = Repo(root)
        (root / "ToukaLocal" / "touka_local").mkdir(parents=True)
        self.run("init", "-b", "dev")
        self.run("config", "user.email", "test@example.com")
        self.run("config", "user.name", "Test")
        self.run("config", "core.autocrlf", "false")
        self.run("config", "commit.gpgsign", "false")
        self.publish("0.10.0")
        self.run("branch", "main")
        self.run("switch", "-c", "work")

    def run(self, *args: str) -> str:
        done = self.repo.git(*args)
        assert done is not None, args
        return done.strip()

    def write(self, name: str, text: str) -> None:
        (self.repo.root / "ToukaLocal" / name).write_bytes(text.encode())

    def commit(self) -> str:
        self.run("add", "ToukaLocal")
        self.run("commit", "--allow-empty", "-m", "x")
        return self.run("rev-parse", "HEAD")

    def source(
        self, version: str, flag: str = "RELEASABLE = True", extra: str = "", **fields: Any
    ) -> str:
        """第 1 個 commit：程式與清單。"""
        files = self.maker.contents(f"{version}{extra}")
        files[f"touka_local/{Path(INIT).name}"] = f"# {version}\n{flag}\n".encode()
        files["touka_local/app.py"] += extra.encode()
        for name, data in files.items():
            self.write(name, data.decode())
        self.write(
            "manifest.json", json.dumps(self.maker.manifest(files, version=version, **fields))
        )
        return self.commit()

    def point(self, commit: str, **changes: Any) -> str:
        """第 2 個 commit：README 與 ``release.json``。"""
        data = (self.repo.at(commit, "manifest.json") or "").encode()
        payload = {
            "commit": commit,
            "manifest_sha256": versions.digest_of(data),
            "version": json.loads(data)["version"],
            "summary": "改了什麼",
            **changes,
        }
        self.write("release.json", json.dumps(payload, ensure_ascii=False))
        self.write("README.md", f"x/OtohaTouka/Touka/{commit}/ToukaLocal/install.ps1'\n")
        return self.commit()

    def publish(self, version: str, **source: Any) -> str:
        return self.point(self.source(version, **source))

    def problems(self) -> list[str]:
        return release_problems(self.repo, ("main", "dev"))


@pytest.fixture
def fake(tmp_path: Path, maker: VersionMaker) -> Fake:
    root = tmp_path / "repo"
    root.mkdir()
    return Fake(root, maker)


def test_a_new_version_passes_also_after_it_is_reworked(fake: Fake) -> None:
    assert fake.problems() == []
    fake.publish("0.10.1")
    assert fake.problems() == []
    # 審查後重做，版號不變
    fake.publish("0.10.1", extra="# reworked\n")
    assert fake.problems() == []
    for branch in ("dev", "main"):
        fake.run("switch", branch)
        fake.run("merge", "--no-ff", "-m", "x", "work")
        assert fake.problems() == []


def test_new_content_needs_a_higher_number(fake: Fake) -> None:
    fake.publish("0.10.0", extra="# other\n")
    assert fake.problems() == ["version against main", "version against dev"]


def test_numbers_are_not_compared_as_text(fake: Fake) -> None:
    fake.publish("0.9.1")
    assert "version against dev" in fake.problems()


def test_a_list_with_other_fields_can_still_be_followed(fake: Fake) -> None:
    """清單的欄位改過之後，上一版的現在讀不懂，正常發布不能因此紅。"""
    fake.run("switch", "dev")
    fake.publish("0.10.1", retired="x")
    fake.run("switch", "-c", "next")
    fake.publish("0.10.2")
    assert fake.problems() == []


def test_a_release_whose_commit_is_gone_can_be_repaired(fake: Fake) -> None:
    """squash 合併又刪了分支，dev 指著找不到的 commit：重新發布的 PR 要過得了。"""
    fake.run("switch", "dev")
    lost = {**json.loads(fake.repo.at("HEAD", "release.json") or ""), "commit": "f" * 40}
    fake.write("release.json", json.dumps(lost))
    fake.commit()
    assert "not in history" in fake.problems()
    fake.run("switch", "-c", "repair")
    fake.publish("0.10.2")
    assert fake.problems() == []


@pytest.mark.parametrize("field", ["security_level", "state_format"])
def test_a_release_that_nobody_would_take_is_noticed(fake: Fake, field: str) -> None:
    """安全版號或紀錄格式變小：已經裝上的人都會停在舊版。"""
    fake.publish("0.10.1", **{field: 3})
    fake.run("switch", "dev")
    fake.run("merge", "--no-ff", "-m", "x", "work")
    fake.run("switch", "-c", "next")
    fake.publish("0.10.2", **{field: 2})
    assert fake.problems() == ["safety against dev"]


def test_a_number_used_by_the_other_branch_is_noticed(fake: Fake) -> None:
    """main 的修補和 dev 各自叫 0.10.1：合回來時要紅。"""
    fake.publish("0.10.1")
    fake.run("switch", "main")
    fake.run("merge", "--no-ff", "-m", "x", "work")
    fake.run("switch", "dev")
    fake.publish("0.10.1", extra="# other\n")
    fake.run("merge", "--no-ff", "-X", "ours", "-m", "x", "main")
    assert fake.problems() == ["version against main"]


def test_an_unfinished_version_is_not_published(fake: Fake) -> None:
    """PR 4：能跑程式了，旗標關著，README 與 release.json 停在上一版。"""
    fake.source("0.11.0", flag="RELEASABLE = False", extra="# CreateProcessW\n")
    assert fake.problems() == []


def test_a_forgotten_flag_is_noticed(fake: Fake) -> None:
    fake.publish("0.11.0", extra="# CreateProcessW\n")
    assert fake.problems() == ["released: unfinished", "now: unfinished"]
    # 紅了之後最自然的修法：只補關旗標。發布的仍是沒關的那個 commit
    fake.source("0.11.0", flag="RELEASABLE = False", extra="# CreateProcessW\n")
    assert fake.problems() == ["released: unfinished"]


@pytest.mark.parametrize("note", ["", "# 審查過才改回 RELEASABLE = True\n"])
def test_publishing_what_is_marked_unfinished_is_noticed(fake: Fake, note: str) -> None:
    fake.publish("0.11.0", flag=f"{note}RELEASABLE = False")
    assert fake.problems() == ["released: not releasable"]


@pytest.mark.parametrize(
    "flag",
    ["", "RELEASABLE = False\nRELEASABLE = True", "RELEASABLE = not True", "RELEASABLE: int = 1"],
)
def test_the_flag_is_written_once_and_plainly(fake: Fake, flag: str) -> None:
    fake.source("0.11.0", flag=flag)
    assert fake.problems() == ["now: flag"]


def test_a_fix_while_the_next_version_is_unfinished(fake: Fake) -> None:
    """PR 4～6 期間的安全修補：從發布過的 commit 開分支修，再合進來。"""
    fake.run("branch", "fix")
    fake.source("0.11.0", flag="RELEASABLE = False", extra="# CreateProcessW\n")
    fake.run("switch", "fix")
    fake.publish("0.10.1")
    fake.run("switch", "work")
    fake.run("merge", "--no-ff", "-X", "ours", "-m", "x", "fix")
    assert fake.problems() == []


def test_the_page_and_the_update_name_the_same_version(fake: Fake) -> None:
    older = fake.run("rev-parse", "HEAD^1")
    fake.publish("0.10.1")
    fake.write("README.md", f"x/OtohaTouka/Touka/{older}/ToukaLocal/install.ps1'\n")
    assert fake.problems() == ["readme"]


def test_only_commits_of_this_history(fake: Fake) -> None:
    fake.run("switch", "-c", "elsewhere")
    other = fake.source("0.10.1")
    fake.run("switch", "work")
    fake.point(other)
    assert fake.problems() == ["not in history"]


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"manifest_sha256": "0" * 64}, "manifest"),
        ({"version": "0.10.2"}, "version name"),
        ({"summary": ""}, "summary"),
        ({"summary": "字" * 121}, "summary"),
        ({"summary": "一行\n兩行"}, "summary"),
        ({"summary": "a\u202eb"}, "summary"),
    ],
)
def test_a_release_that_does_not_say_what_is_there(
    fake: Fake, changes: dict[str, Any], problem: str
) -> None:
    fake.point(fake.source("0.10.1"), **changes)
    assert fake.problems() == [problem]


def test_a_file_that_is_not_in_the_list_is_noticed(fake: Fake) -> None:
    fake.source("0.10.1")
    fake.write("touka_local/app.py", "# changed after the list was made\n")
    fake.point(fake.commit())
    assert fake.problems() == ["file touka_local/app.py"]


def test_a_missing_branch_is_not_silently_fine(fake: Fake) -> None:
    assert release_problems(fake.repo, ("origin/dev",)) == ["no origin/dev"]


# --- 產生 release.json 的工具 ---


def test_the_tool_writes_what_the_helper_reads(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = importlib.util.spec_from_file_location(
        "local_helper_pins", ROOT / "scripts" / "local_helper_pins.py"
    )
    assert spec is not None and spec.loader is not None
    pins = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pins)
    monkeypatch.setattr(pins, "ROOT", fake.repo.root)
    commit = fake.source("0.10.1")
    fake.point(commit)
    fake.write("release.json", pins.release_text(commit, "改了什麼"))
    assert fake.problems() == []
