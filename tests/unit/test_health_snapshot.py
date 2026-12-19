"""``scripts/health_snapshot.py``：每月體檢。

兩種錯最傷：拿不到資料卻像是沒事，以及每個月都響、響到沒人看。真的建一個小 repo 來量，
只有 ``gh`` 的回答是假的。
"""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING

import health_snapshot as hs  # scripts/ 由 tests/conftest.py 加進 sys.path
import pytest

from tests.support.real_git import real_git

if TYPE_CHECKING:
    from pathlib import Path

DAY = 86400
START = 1_800_043_200  # 2027-01-15 20:00 UTC：台北已經是隔天
WINDOW = "2026-12-16T20:00:00Z..2027-01-15T20:00:00Z"
BIG = "ToukaProxy/src/big.py"
OLD_TESTS = [f"tests/unit/test_old_{number}.py" for number in range(45)]


class MiniRepo:
    """dev 與 main；``day`` 是下一個 commit 隔幾天."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root, self.when, self.patch = root, START, monkeypatch
        self.config = root.parent / "git" / "empty.gitconfig"
        self.run = real_git(monkeypatch, root.parent / "git")  # 不受開發機的 git 設定影響
        root.mkdir()
        self.git("init", "-q", "-b", "dev")
        self.write(BIG, 990)
        self.write_text("ToukaProxy/src/a.py", "x = 1  # noqa: E501\n")
        self.write_text("tests/unit/b.py", "x = 1  # noqa: E501\n")
        for name in hs.BASELINES:
            self.write_text(f"tests/lint/{name}_baseline.json", json.dumps({"a": 3, "b": 4}))
        for path in OLD_TESTS:
            self.write(path, 20)
        self.commit(0)
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def git(self, *args: str) -> str:
        for name in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
            self.patch.setenv(name, f"{self.when} +0000")
        return self.run(self.root, *args).stdout.decode()

    def write_text(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def write(self, path: str, lines: int) -> None:
        self.write_text(path, "x = 1\n" * lines)

    def commit(self, day: int) -> str:
        """直接進現在的分支，沒有合併 commit."""
        self.when += day * DAY
        self.git("add", ".")
        self.git("commit", "-q", "--allow-empty", "-m", "work")
        return self.git("rev-parse", "HEAD").strip()

    def merge(self, day: int, files: dict[str, int], rename: tuple[str, str] | None = None) -> str:
        self.git("checkout", "-q", "-b", "work")
        if rename:
            (self.root / rename[1]).parent.mkdir(parents=True, exist_ok=True)
            self.git("mv", *rename)
        for path, lines in files.items():
            self.write(path, lines)
        self.commit(day)
        self.git("checkout", "-q", "dev")
        self.git("merge", "-q", "--no-ff", "-m", "merge", "work")
        self.git("branch", "-q", "-D", "work")
        return self.git("rev-parse", "HEAD").strip()

    def open(self) -> hs.Repo:
        return hs.open_repo(self.root, "dev")


@pytest.fixture
def mini(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MiniRepo:
    return MiniRepo(tmp_path / "mini", monkeypatch)


def _run(how: str, event: str = "push", branch: str = "dev") -> dict[str, str]:
    return {"conclusion": how, "event": event, "headBranch": branch}


def _job(name: str, minutes: int) -> dict[str, str]:
    end = f"2026-12-19T00:{minutes:02}:00Z"
    return {"name": name, "startedAt": "2026-12-19T00:00:00Z", "completedAt": end}


def _github(monkeypatch: pytest.MonkeyPatch, runs: list, pulls: list[str], jobs: list) -> list:
    """假的 ``gh``：回答清單，並記下問了什麼."""
    asked: list[str] = []

    def answer(_repo: hs.Repo, *args: str) -> object:
        asked.append(" ".join(args))
        if args[:2] == ("pr", "list"):
            return [{"headRefName": name} for name in pulls]
        if args[:2] == ("run", "view"):
            return {"jobs": jobs}
        if "success" in args:
            return [{"databaseId": 7, "headSha": "abc"}] if jobs else []
        return runs

    monkeypatch.setattr(hs.Repo, "gh", answer)
    return asked


def _quiet_github(monkeypatch: pytest.MonkeyPatch) -> None:
    _github(monkeypatch, [_run("success")], ["merged"], [_job("pytest (1)", 20)])


def _report(
    path: Path, files: dict[str, tuple[int, int]], when: str = "2027-06-19T00:03:35.6"
) -> Path:
    """coverage.json：每個檔（跑到的行, 總行數）."""
    rows = {
        name: {"summary": {
            "covered_lines": ran, "num_statements": total,
            "missing_lines": total - ran, "percent_covered": 100 * ran / total,
        }} for name, (ran, total) in files.items()
    }  # fmt: skip
    path.write_text(json.dumps({"meta": {"timestamp": when}, "files": rows}), encoding="utf-8")
    return path


# --- 每一區 ---


def test_release_gap_is_how_long_the_oldest_change_has_waited(mini: MiniRepo) -> None:
    assert hs.release_gap(mini.open(), None)[0]["days"] == 0  # 都發出去了
    mini.commit(90)  # 直接推進 dev，沒有合併 commit，也算在等
    assert hs.release_gap(mini.open(), None)[1] == 0
    mini.merge(59, {"a.txt": 1})
    value, weight = hs.release_gap(mini.open(), None)
    assert (value["days"], value["merges"]) == (59, 2)
    assert weight < 1
    mini.merge(1, {"a.txt": 2})
    assert hs.release_gap(mini.open(), None)[1] == 1


@pytest.mark.parametrize("merged_back", [False, True])
def test_a_hotfix_on_main_does_not_hide_the_wait(mini: MiniRepo, merged_back: bool) -> None:
    """嚴重修補直接進 main（禁令 69）：dev 上還沒發的照樣在等."""
    mini.commit(1)
    mini.when += 70 * DAY
    mini.git("checkout", "-q", "--detach", "origin/main")
    mini.git("commit", "-q", "--allow-empty", "-m", "hotfix")
    mini.git("update-ref", "refs/remotes/origin/main", "HEAD")
    mini.git("checkout", "-q", "dev")
    if merged_back:
        mini.git("merge", "-q", "--no-ff", "-m", "back", "origin/main")
    else:
        mini.commit(0)
    value, weight = hs.release_gap(mini.open(), None)
    assert value["days"] == 70
    assert weight > 1


def test_only_our_finished_runs_count(mini: MiniRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    """取消的不算；沒合併的分支失敗是正常的工作過程."""
    runs = [
        *[_run("success")] * 7, _run("failure"), _run("startup_failure"), _run("cancelled"),
        _run("timed_out", "pull_request", "merged"), _run("failure", "pull_request", "abandoned"),
        _run("failure", "push", "main"), _run("failure", "workflow_dispatch", "dev"), _run(""),
    ]  # fmt: skip
    asked = _github(monkeypatch, runs, ["merged"], [])
    value, weight = hs.ci_failures(mini.open(), None)
    assert value == {"runs": 10, "failed": 3, "cancelled": 1, "rate": 0.3}
    assert weight == pytest.approx(3)
    assert asked == [
        "run list --workflow native-tool-contracts.yml --limit 1000"
        f" --created {WINDOW} --json conclusion,event,headBranch",
        f"pr list --state merged --base dev --search merged:{WINDOW} --limit 1000"
        " --json headRefName",
    ]


@pytest.mark.parametrize(
    ("runs", "pulls"),
    [
        ([_run("success")] * hs.RUN_LIMIT, ["merged"]),
        ([_run("success")], ["merged"] * hs.RUN_LIMIT),
        ([_run("success")], []),
        ([_run("cancelled"), _run("")], ["merged"]),
        ([], ["merged"]),
    ],
    ids=["too-many-runs", "too-many-pulls", "no-pulls", "none-finished", "no-runs"],
)
def test_an_incomplete_list_is_not_a_rate(
    mini: MiniRepo, monkeypatch: pytest.MonkeyPatch, runs: list, pulls: list[str]
) -> None:
    _github(monkeypatch, runs, pulls, [])
    with pytest.raises(hs.Unavailable):
        hs.ci_failures(mini.open(), None)


def test_the_slowest_part_of_the_full_run(
    mini: MiniRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = [_job("pytest (1)", 20), _job("pytest (3)", 36), _job("e2e", 50)]
    asked = _github(monkeypatch, [], [], jobs)
    value, weight = hs.slowest_shard(mini.open(), None)
    assert value == {"name": "pytest (3)", "minutes": 36.0, "commit": "abc"}
    assert weight > 1
    assert asked == [
        "run list --workflow native-tool-contracts.yml --branch dev --event push --status success"
        " --limit 1 --created <=2027-01-15T20:00:00Z --json databaseId,headSha",
        "run view 7 --json jobs",
    ]


@pytest.mark.parametrize("jobs", [[], [_job("e2e", 50)]], ids=["no-run", "no-shard"])
def test_no_full_run_is_not_a_fast_one(
    mini: MiniRepo, monkeypatch: pytest.MonkeyPatch, jobs: list
) -> None:
    _github(monkeypatch, [], [], jobs)
    with pytest.raises(hs.Unavailable):
        hs.slowest_shard(mini.open(), None)


def test_large_files_are_hand_written_product_code(mini: MiniRepo) -> None:
    page, made = "ToukaChat/src/page.tsx", "ToukaHeartbeat/error_codes.py"
    assert made in hs.GENERATED
    skipped = [*hs.GENERATED, "tests/unit/test_huge.py", "ToukaChat/src/a.test.ts", "docs/x.py"]
    mini.merge(40, {**dict.fromkeys(skipped, 3000), page: 1500, "ToukaProxy/src/edge.py": 1000})
    mini.merge(1, {BIG: 1200})
    value, _weight = hs.large_files(mini.open(), None)
    assert value["files"] == [{"path": page, "lines": 1500}, {"path": BIG, "lines": 1200}]
    assert value["over_limit"] == 2


def test_a_file_that_keeps_growing_is_a_warning(mini: MiniRepo) -> None:
    """長大從 30 天前的 dev 算起；第一次只列出來，連續兩份都有同一個檔才提醒，而且排最前面."""
    other = "ToukaProxy/src/other.py"
    mini.merge(40, {"ToukaProxy/src/slow.py": 1001})
    mini.merge(28, {BIG: 1490, other: 1900, "ToukaProxy/src/slow.py": 1500})  # 499 行：不列
    mini.merge(5, {"a.txt": 1})
    value, weight = hs.large_files(mini.open(), None)
    grown = [
        {"path": other, "lines": 1900, "delta": 1900}, {"path": BIG, "lines": 1490, "delta": 500}
    ]  # fmt: skip
    assert (value["grown"], weight) == (grown, 0)
    assert hs.large_files(mini.open(), {"grown": [{"path": "gone.py"}]})[1] == 0
    value, weight = hs.large_files(mini.open(), {"grown": [{"path": BIG}]})
    assert (value["grown"], weight) == (grown[::-1], 1)


def test_a_renamed_file_did_not_grow(mini: MiniRepo) -> None:
    mini.merge(40, {BIG: 2000})
    mini.merge(31, {}, rename=(BIG, "ToukaProxy/src/core/big.py"))
    value, _weight = hs.large_files(mini.open(), None)
    assert [row["path"] for row in value["files"]] == ["ToukaProxy/src/core/big.py"]
    assert value["grown"] == []


def test_old_tests_touched_leaves_out_bulk_edits_and_new_files(mini: MiniRepo) -> None:
    mini.merge(40, dict.fromkeys(OLD_TESTS[:9], 5))  # 視窗外
    moved = (OLD_TESTS[44], "tests/unit/test_moved.py")
    mini.merge(1, {OLD_TESTS[0]: 2, "tests/unit/test_new.py": 1, "a.txt": 1}, rename=moved)
    mini.merge(1, dict.fromkeys(OLD_TESTS[:4], 3))
    bulk = mini.merge(1, dict.fromkeys(OLD_TESTS[: hs.MECHANICAL], 4))
    mini.commit(28)
    value, weight = hs.old_tests_touched(mini.open(), None)
    assert (value["median"], value["merges"]) == (3, 3)
    assert value["excluded"] == [{"commit": bulk, "files": hs.MECHANICAL}]
    assert weight == 0
    assert hs.old_tests_touched(mini.open(), {"median": 1})[1] >= 1
    assert hs.old_tests_touched(mini.open(), {"median": 1.5})[1] < 1


def test_exceptions_add_up_every_list(mini: MiniRepo) -> None:
    """只算產品程式的豁免：測試多了不算變差."""
    mini.write_text("ToukaHeartbeat/a.py", "x = 1  # noqa: S603\ny = 2  # noqa: E501, S607\n")
    mini.write_text("tests/unit/c.py", "x = 1  # noqa: S603\n")
    mini.commit(1)
    value, _ = hs.exceptions(mini.open(), None)
    assert value == {
        "total": 26, "noqa": 3, "ruff": 7, "complexity": 2, "vulture": 7, "pyrefly": 7,
    }  # fmt: skip
    assert hs.exceptions(mini.open(), {"total": 24})[1] >= 1
    assert hs.exceptions(mini.open(), {"total": 25})[1] < 1
    assert hs.exceptions(mini.open(), {"total": 99})[1] < 0


def test_most_changed_is_ordered_by_merges_and_never_warns(mini: MiniRepo) -> None:
    mini.merge(1, {"ToukaProxy/src/often.py": 1, "ToukaProxy/src/once.py": 900})
    mini.merge(1, {"ToukaProxy/src/often.py": 3, OLD_TESTS[1]: 9, "a.md": 9})
    value, weight = hs.most_changed(mini.open(), None)
    assert value["files"] == [
        {"path": "ToukaProxy/src/often.py", "merges": 2, "added": 3, "deleted": 0},
        {"path": "ToukaProxy/src/once.py", "merges": 1, "added": 900, "deleted": 0},
    ]
    assert weight == 0
    mini.merge(1, {f"ToukaProxy/src/f{number}.py": 1 for number in range(30)})
    assert len(hs.most_changed(mini.open(), None)[0]["files"]) == hs.LISTED


def test_coverage_of_one_file_that_dropped(mini: MiniRepo, tmp_path: Path) -> None:
    a, small, rest = "ToukaProxy/src/a.py", "ToukaProxy/src/small.py", "ToukaMemory/src/rest.py"
    before = {a: (900, 1000), rest: (90_000, 100_000), small: (90, 100)}
    first, weight = hs.coverage(mini.open(), None, _report(tmp_path / "1.json", before))
    assert (first["percent"], first["measured_at"], weight) == (90, "2027-06-19", 0)
    after = {
        a.replace("/", "\\"): (850, 1000), rest: (90_000, 100_000), small: (1, 100),
        "ToukaLocal/x.py": (0, 9000), (tmp_path / a).as_posix(): (0, 9000),  # 別處的同名檔
    }  # fmt: skip
    value, weight = hs.coverage(mini.open(), first, _report(tmp_path / "2.json", after))
    assert value["dropped"] == [{"path": a, "percent": 85, "delta": -5}]
    assert [row["path"] for row in value["files"]] == sorted(before)
    assert weight == 1


def test_coverage_that_dropped_a_little_everywhere(mini: MiniRepo, tmp_path: Path) -> None:
    """每個檔都只掉一點：沒有哪個檔要點名，但整體掉了 0.5 就要提醒."""
    names = [f"ToukaProxy/src/{n}.py" for n in range(10)]
    last, _ = hs.coverage(
        mini.open(), None, _report(tmp_path / "1.json", dict.fromkeys(names, (900, 1000)))
    )
    report = _report(tmp_path / "2.json", dict.fromkeys(names, (895, 1000)))
    value, weight = hs.coverage(mini.open(), last, report)
    assert (value["dropped"], weight) == ([], 1)


def test_coverage_measured_before_the_commit_is_of_another_one(
    mini: MiniRepo, tmp_path: Path
) -> None:
    repo, files = mini.open(), {"ToukaProxy/src/a.py": (1, 2)}
    later = hs.coverage(repo, None, _report(tmp_path / "1.json", files))[0]
    just_before = datetime.fromtimestamp(repo.now - 60).isoformat()  # 同一天也要分得出來
    earlier = hs.coverage(repo, None, _report(tmp_path / "2.json", files, just_before))[0]
    assert (later["measured_commit"], earlier["measured_commit"]) == (repo.commit, None)


def test_coverage_without_a_new_report_keeps_the_old_number_and_date(
    mini: MiniRepo, tmp_path: Path
) -> None:
    report = _report(tmp_path / "1.json", {"ToukaProxy/src/a.py": (1, 2)})
    old = {**hs.coverage(mini.open(), None, report)[0], "dropped": [{"path": "x"}]}
    value, weight = hs.coverage(mini.open(), old, None)
    assert value == {**old, "dropped": []}  # 上次已經提醒過，不重複響
    assert weight == 0


# --- 整份 ---


def _main(mini: MiniRepo, out: Path, *more: str) -> dict:
    assert hs.main(["--out", str(out), "--commit", "dev", *more], mini.root) == 0
    [written] = out.glob("*.json")
    return json.loads(written.read_text(encoding="utf-8"))


def _text(out: Path) -> str:
    [path] = out.glob("*.md")
    return path.read_text(encoding="utf-8")


def test_the_report_compares_with_the_last_one(
    mini: MiniRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    grow = {f"ToukaProxy/src/g{number}.py": 2000 + number for number in range(3)}
    mini.merge(40, {"a.txt": 1})
    mini.merge(1, {BIG: 1500, **grow})
    runs = [_run("success")] * 9 + [_run("failure")]
    _github(monkeypatch, runs, ["merged"], [_job("pytest (1)", 20)])
    report = _report(tmp_path / "c.json", {"ToukaProxy/src/a.py": (1, 2)})
    first = _main(mini, tmp_path / "1", "--coverage", str(report))
    assert list(first["sections"]) == list(hs.SAYS)
    assert {row["previous"] for row in first["sections"].values()} == {None}
    assert first["top"] == ["ci_failures"]  # 剛好到門檻就提醒
    assert first["as_of"] == "2027-02-26T04:00:00+08:00"
    assert [path.stem for path in (tmp_path / "1").iterdir()] == ["2027-02-26"] * 2
    assert "4 個一個月長了 500 行以上" in _text(tmp_path / "1")
    assert BIG not in _text(tmp_path / "1")  # 只寫出最多的三個

    _github(monkeypatch, runs, ["merged"], [_job("pytest (1)", 42)])
    mini.merge(28, {BIG: 2500})
    [previous] = (tmp_path / "1").glob("*.json")
    second = _main(mini, tmp_path / "2", "--previous", str(previous))
    for name, row in second["sections"].items():
        assert row["previous"] == first["sections"][name]["value"]
    watch = {name for name, row in second["sections"].items() if row["status"] == "watch"}
    assert watch == {"large_files", "slowest_shard", "ci_failures"}
    assert second["top"] == ["large_files", "slowest_shard", "ci_failures"]  # 最嚴重的在前
    text = _text(tmp_path / "2")
    assert "先看：超過 1,000 行的產品檔、完整測試最慢的一份、檢查失敗的比例" in text


def _day_after(stamp: str) -> str:
    return (datetime.fromisoformat(stamp) + timedelta(days=1)).isoformat()


def _last(mini: MiniRepo, folder: Path) -> tuple[Path, dict]:
    """先真的量一次，回 (檔案, 內容)；測試再把內容改成想要的上一份."""
    result = _main(mini, folder)
    [path] = folder.glob("*.json")
    return path, result


def test_only_the_three_worst_are_put_on_top(
    mini: MiniRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _github(monkeypatch, [_run("failure")], ["merged"], [_job("pytest (1)", 36)])
    mini.merge(1, {OLD_TESTS[0]: 1})
    path, last = _last(mini, tmp_path / "1")
    last["sections"]["exceptions"]["value"]["total"] = 10
    path.write_text(json.dumps(last), encoding="utf-8")
    mini.merge(90, {OLD_TESTS[0]: 2})
    result = _main(mini, tmp_path / "2", "--previous", str(path))
    assert [row["status"] for row in result["sections"].values()].count("watch") == 4
    assert result["top"] == ["exceptions", "ci_failures", "release_gap"]


@pytest.mark.parametrize(
    "error",
    [subprocess.CalledProcessError(4, "gh", stderr=b"secret-account"), FileNotFoundError(), None],
    ids=["not-signed-in", "not-installed", "not-json"],
)
def test_nothing_from_github_is_said_so_and_the_rest_still_works(
    mini: MiniRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception | None
) -> None:
    """沒登入時 ``gh`` 的錯誤訊息可能有帳號，不能進報告."""
    mini.merge(40, {"a.txt": 1})
    mini.merge(1, {BIG: 2})
    real = subprocess.run

    def run(command: list[str], **options: object) -> object:
        if command[0] != "gh":
            return real(command, **options)
        if error:
            raise error
        return SimpleNamespace(stdout=b"secret-account")

    monkeypatch.setattr(hs, "subprocess", SimpleNamespace(
        run=run, CalledProcessError=subprocess.CalledProcessError
    ))  # fmt: skip
    result = _main(mini, tmp_path / "out")
    missing = {"ci_failures", "slowest_shard", "coverage"}
    for name, row in result["sections"].items():
        assert (row["status"] == "unavailable") == (name in missing)
        assert (row["value"] is None, bool(row["reason"])) == (name in missing,) * 2
    text = "".join(path.read_text(encoding="utf-8") for path in (tmp_path / "out").iterdir())
    assert "secret-account" not in text
    assert str(mini.root) not in text
    assert hs.NO_GITHUB in text


def test_a_young_repo_without_merges_says_so(
    mini: MiniRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """歷史不到 30 天、沒有合併：是量不了，不是「0 個、沒事」."""
    _quiet_github(monkeypatch)
    mini.commit(3)
    sections = _main(mini, tmp_path / "out")["sections"]
    missing = {name for name, row in sections.items() if row["status"] == "unavailable"}
    assert missing == {"large_files", "old_tests_touched", "most_changed", "coverage"}


def test_without_the_released_branch_only_that_section_is_missing(
    mini: MiniRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mini.merge(40, {"a.txt": 1})
    _quiet_github(monkeypatch)
    mini.git("update-ref", "-d", "refs/remotes/origin/main")
    sections = _main(mini, tmp_path / "out")["sections"]
    assert "git fetch" in sections["release_gap"]["reason"]
    assert sections["large_files"]["status"] == "ok"


def test_a_shallow_clone_is_refused(mini: MiniRepo, tmp_path: Path) -> None:
    """只抓了一部分歷史的 repo，每一區都會少算."""
    mini.commit(1)
    mini.git("clone", "-q", "--depth", "1", mini.root.as_uri(), str(tmp_path / "shallow"))
    with pytest.raises(SystemExit):
        hs.main(["--out", str(tmp_path / "out"), "--commit", "dev"], tmp_path / "shallow")
    assert not (tmp_path / "out").exists()


def test_the_numbers_do_not_depend_on_your_git_settings(mini: MiniRepo) -> None:
    mini.merge(40, {"a.txt": 1})
    moved = (OLD_TESTS[0], "tests/unit/test_moved.py")
    mini.merge(1, {"ToukaProxy/src/new.py": 2000}, rename=moved)
    mini.merge(1, {}, rename=(BIG, "ToukaProxy/src/moved.py"))
    checks = (hs.large_files, hs.old_tests_touched, hs.exceptions, hs.most_changed)
    plain = [check(mini.open(), None) for check in checks]
    mini.config.write_text(
        "[color]\n\tui = always\n\tgrep = always\n[diff]\n\trenames = false\n", encoding="utf-8"
    )
    assert [check(mini.open(), None) for check in checks] == plain


@pytest.mark.parametrize("text", ["{half", "[]", "{}", '{"format_version": 1}', '"text"'])
def test_a_last_report_that_cannot_be_read_is_not_compared(
    mini: MiniRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture, text: str,
) -> None:  # fmt: skip
    mini.merge(40, {"a.txt": 1})
    _quiet_github(monkeypatch)
    path = tmp_path / "last.json"
    path.write_text(text, encoding="utf-8")
    result = _main(mini, tmp_path / "out", "--previous", str(path))
    assert {row["previous"] for row in result["sections"].values()} == {None}
    assert "不比較" in capsys.readouterr().out


def test_only_a_whole_report_in_this_format_is_compared(
    mini: MiniRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """上一份那區拿不到，就當那區沒有上一份；少欄位、格式版本不同、離得太近，整份不比."""
    mini.merge(40, {"a.txt": 1})
    _quiet_github(monkeypatch)
    path, last = _last(mini, tmp_path / "1")
    mini.merge(28, {"a.txt": 2})

    def compared(number: int) -> set[str]:
        path.write_text(json.dumps(last), encoding="utf-8")
        result = _main(mini, tmp_path / str(number), "--previous", str(path))
        assert result["sections"]["exceptions"]["status"] == "ok"
        return {name for name, row in result["sections"].items() if row["previous"]}

    assert compared(2) == set(hs.SAYS) - {"coverage", "most_changed"}
    when, last["as_of"] = last["as_of"], _day_after(last["as_of"])
    assert compared(6) == set()  # 27 天：兩個 30 天重疊，同一段成長會算兩次
    last["as_of"] = when
    last["sections"]["exceptions"]["value"] = None
    assert compared(3) == set(hs.SAYS) - {"coverage", "most_changed", "exceptions"}
    last["format_version"] = 0
    assert compared(4) == set()
    last["format_version"] = hs.FORMAT_VERSION
    del last["sections"]["large_files"]["value"]["over_limit"]
    assert compared(5) == set()


def test_a_coverage_file_that_makes_no_sense_is_said_so(
    mini: MiniRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mini.merge(40, {"a.txt": 1})
    _quiet_github(monkeypatch)
    for number, text in enumerate(("{half", "{}", '{"meta": {"timestamp": "x"}, "files": {}}')):
        path = tmp_path / f"{number}.json"
        path.write_text(text, encoding="utf-8")
        result = _main(mini, tmp_path / f"out{number}", "--coverage", str(path))
        assert result["sections"]["coverage"]["reason"] == "資料少了欄位，或格式看不懂"
        assert result["sections"]["exceptions"]["status"] == "ok"
