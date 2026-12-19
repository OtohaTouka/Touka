# ruff: noqa: T201, S603, S607
"""每月體檢：看一整個月的變化，和上個月比。只讀不改，不進 CI，不呼叫模型。

怎麼跑在 docs/handover/tests.md。時間以量的那個 commit 為準，不看時鐘，所以能用 ``--commit``
回放以前的月份；只有「多久沒發到 main」看的是現在的 ``origin/main``。拿不到的寫
``unavailable`` 和原因，不寫 0。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import defaultdict
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from statistics import median
from typing import TYPE_CHECKING, Any, NamedTuple

from lint_ratchet import PRODUCT_SOURCE_ROOTS

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

ROOT = Path(__file__).resolve().parents[1]
FORMAT_VERSION = 1
WINDOW_DAYS = 30
MONTH = 28 * 86400  # 離上一份比這近就不比：兩個 30 天重疊，同一段成長會算兩次
TAIPEI = timezone(timedelta(hours=8))
WORKFLOW = ("--workflow", "native-tool-contracts.yml")
RUN_LIMIT = 1000  # gh 一次最多給的筆數；拿滿就是不完整，不能算比例
PRODUCT = tuple(f"{root}/" for root in (*PRODUCT_SOURCE_ROOTS, "ToukaChat/src", "ToukaIDE/src"))
GENERATED = (PRODUCT[-2] + "types/api.ts", PRODUCT[-2] + "lib/error_codes.ts")
GENERATED += ("ToukaHeartbeat/error_codes.py",)
BASELINES = ("ruff", "complexity", "vulture", "pyrefly")

# 門檻：2026-12-19 用過去 30 天的資料回放過；每個月都響的提醒沒有人會看
MAX_DAYS_SINCE_MAIN = 60  # 當時 38 天；超過兩個月，使用者拿到的版本就太舊
MAX_FAILED_RATE = 0.10  # 當時 5.5%
MAX_SHARD_MINUTES = 35  # 當時約 20 分鐘；CI 一份的上限是 60
LARGE_FILE = 1000  # 行
GROWN_LINES = 500  # 當時 5 個。單獨一個月長很快常是新功能，所以連續兩份都有同一個檔才提醒
OLD_TESTS_RISE = 2  # 一次合併要動的舊測試檔，中位數比上次多這麼多
MECHANICAL = 40  # 一次動這麼多舊測試檔的是整批機械修改，不算進中位數
COVERAGE_DROP, FILE_COVERAGE_DROP = 0.5, 5
FILE_MISSED_LINES = 100  # 沒跑到的行比這少的檔，比例跳動沒有意義
MAX_EXCEPTIONS_RISE = 0.05  # 當時一個月多 1.2%
LISTED, TOP = 20, 3

NO_GITHUB = "gh 沒登入，或連不上 GitHub"
NO_MERGES = "這段期間沒有可以算的合併"

Value = dict[str, Any]
Result = tuple[Value, float]  # 第二個是「用掉門檻的幾倍」，到 1 就要提醒，越大越嚴重


class Unavailable(Exception):
    """No data for this section; the text is for people and never holds a path or a secret."""


class Repo(NamedTuple):
    """The commit being measured and the window of days that ends with it."""

    root: Path
    commit: str
    now: int
    start: int

    def git(self, *args: str) -> str:
        """Run git and return what it printed."""
        command = ["git", "-c", "core.quotePath=false", *args]
        done = subprocess.run(command, cwd=self.root, check=True, capture_output=True)
        return done.stdout.decode("utf-8", "replace")

    def gh(self, *args: str) -> Any:
        """Ask GitHub; its error text can name accounts, so it stays out of the report."""
        try:
            done = subprocess.run(["gh", *args], cwd=self.root, check=True, capture_output=True)
            return json.loads(done.stdout)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            raise Unavailable(NO_GITHUB) from exc

    def merges(self) -> Iterator[tuple[str, list[tuple[str, int, int]]]]:
        """Every merge in the window, with the lines it changed compared to dev before it."""
        window = ("--first-parent", "--merges", f"--since={self.start}", self.commit)
        for merge in self.git("rev-list", *window).split():
            yield merge, self.changed_lines(f"{merge}^1", merge)

    def changed_lines(self, old: str, new: str) -> list[tuple[str, int, int]]:
        """``(path, added, deleted)`` per text file; a renamed file has its new name."""
        parts = iter(self.git("diff", "-M", "--numstat", "-z", old, new).split("\0"))
        found = []
        for part in parts:
            added, _, rest = part.partition("\t")
            deleted, _, path = rest.partition("\t")
            if rest and not path:  # 改名：後面接著舊名、新名
                next(parts)
                path = next(parts)
            if added.isdigit():
                found.append((path, int(added), int(deleted)))
        return found


def open_repo(root: Path, revision: str) -> Repo:
    """Resolve ``revision``; the clock is that commit's own time."""
    commit, when = Repo(root, "", 0, 0).git("log", "-1", "--format=%H %ct", revision).split()
    return Repo(root, commit, int(when), int(when) - WINDOW_DAYS * 86400)


def _stamp(epoch: int) -> str:
    return f"{datetime.fromtimestamp(epoch, UTC):%Y-%m-%dT%H:%M:%SZ}"


def _is_test(path: str) -> bool:
    parts = PurePosixPath(path).parts
    code = path.endswith((".py", ".ts", ".tsx"))
    return code and (bool({"tests", "__tests__", "e2e-real"} & set(parts)) or ".test." in path)


def _is_product(path: str) -> bool:
    code = path.startswith(PRODUCT) and path.endswith((".py", ".ts", ".tsx"))
    return code and not _is_test(path) and path not in GENERATED


def release_gap(repo: Repo, _last: Value | None) -> Result:
    """How long the oldest change on dev has been waiting; a hotfix on main does not hide it."""
    main = repo.git("rev-parse", "origin/main").strip()
    span = ("--first-parent", "--timestamp", f"{main}..{repo.commit}")
    waiting = repo.git("rev-list", *span).splitlines()
    days = (repo.now - int(waiting[-1].split()[0])) // 86400 if waiting else 0
    return {"days": days, "merges": len(waiting), "main_commit": main}, days / MAX_DAYS_SINCE_MAIN


def ci_failures(repo: Repo, _last: Value | None) -> Result:
    """Failed runs of the required workflow: pushes to dev, and branches that were merged."""
    span, limit = f"{_stamp(repo.start)}..{_stamp(repo.now)}", ("--limit", str(RUN_LIMIT))
    wanted = (*limit, "--created", span, "--json", "conclusion,event,headBranch")
    runs = repo.gh("run", "list", *WORKFLOW, *wanted)
    pulls = ("--state", "merged", "--base", "dev", "--search", f"merged:{span}")
    merged = repo.gh("pr", "list", *pulls, *limit, "--json", "headRefName")
    if RUN_LIMIT in {len(runs), len(merged)}:
        raise Unavailable("筆數超過一次能拿的上限")
    ours = {("push", "dev"), *(("pull_request", pull["headRefName"]) for pull in merged)}
    ended = [run["conclusion"] for run in runs if (run["event"], run["headBranch"]) in ours]
    cancelled, good = ended.count("cancelled"), ended.count("success")
    failed = sum(how in {"failure", "timed_out", "startup_failure"} for how in ended)
    if not merged or not good + failed:
        raise Unavailable("這段期間沒有跑完的檢查或合併的分支")
    rate = round(failed / (good + failed), 4)
    value = {"runs": good + failed, "failed": failed, "cancelled": cancelled, "rate": rate}
    return value, rate / MAX_FAILED_RATE


def slowest_shard(repo: Repo, _last: Value | None) -> Result:
    """The slowest part of the last green full test run on dev."""
    which = ("--branch", "dev", "--event", "push", "--status", "success", "--limit", "1")
    until = ("--created", f"<={_stamp(repo.now)}")
    runs = repo.gh("run", "list", *WORKFLOW, *which, *until, "--json", "databaseId,headSha")
    took = [
        (datetime.fromisoformat(job["completedAt"]) - datetime.fromisoformat(job["startedAt"]), job)
        for run in runs
        for job in repo.gh("run", "view", str(run["databaseId"]), "--json", "jobs")["jobs"]
        if job["name"].startswith("pytest")
    ]
    if not took:
        raise Unavailable("找不到成功的完整測試")
    longest, job = max(took, key=lambda pair: pair[0])
    minutes = round(longest.total_seconds() / 60, 1)
    value = {"name": job["name"], "minutes": minutes, "commit": runs[0]["headSha"]}
    return value, minutes / MAX_SHARD_MINUTES


def large_files(repo: Repo, last: Value | None) -> Result:
    """Product files over the limit, and those that grew a lot; a warning when it goes on."""
    listing = repo.git("grep", "--no-color", "-c", "", repo.commit, "--", *PRODUCT)
    sizes = (line.split(":", 1)[1].rsplit(":", 1) for line in listing.splitlines())
    large = {path: int(n) for path, n in sizes if _is_product(path) and int(n) > LARGE_FILE}
    past = ("--first-parent", f"--before={repo.start}", repo.commit)
    old = repo.git("rev-list", "-1", *past).strip()
    if not old:
        raise Unavailable("歷史不到三十天")
    delta = {path: plus - minus for path, plus, minus in repo.changed_lines(old, repo.commit)}
    again = {row["path"] for row in last["grown"]} if last else set()
    grown = [
        {"path": path, "lines": large[path], "delta": delta[path]}
        for path in sorted(large, key=lambda path: (path not in again, -delta.get(path, 0)))
        if delta.get(path, 0) >= GROWN_LINES
    ]
    files = [{"path": path, "lines": large[path]} for path in sorted(large, key=large.get)[::-1]]
    still = max((row["delta"] for row in grown if row["path"] in again), default=0)
    return {"over_limit": len(large), "files": files, "grown": grown}, still / GROWN_LINES


def old_tests_touched(repo: Repo, last: Value | None) -> Result:
    """How many test files that already existed one merge has to change."""
    counts = {}
    for merge, _files in repo.merges():
        kept = ("-M", "--name-only", "--diff-filter=MR", "-z", f"{merge}^1", merge)
        counts[merge] = sum(_is_test(path) for path in repo.git("diff", *kept).split("\0"))
    usual = [count for count in counts.values() if count < MECHANICAL]
    if not usual:
        raise Unavailable(NO_MERGES)
    middle = median(usual)
    excluded = [{"commit": m, "files": n} for m, n in counts.items() if n >= MECHANICAL]
    rise = middle - last["median"] if last else 0
    value = {"median": middle, "merges": len(counts), "excluded": excluded}
    return value, rise / OLD_TESTS_RISE


def coverage(repo: Repo, last: Value | None, report: Path | None) -> Result:
    """Share of product lines the backend tests ran; without a new report the last one stays."""
    if report is None:
        if last is None:
            raise Unavailable("沒給覆蓋率報告，也沒有上一份")
        return {**last, "dropped": []}, 0.0
    data = json.loads(report.read_text(encoding="utf-8"))
    when = data["meta"]["timestamp"]
    measured = datetime.fromisoformat(when).timestamp()
    names = {path.replace("\\", "/"): item["summary"] for path, item in data["files"].items()}
    files = {  # 小幫手要真的視窗，多數電腦量不到
        path: item for path, item in names.items()
        if path.startswith(PRODUCT) and not path.startswith("ToukaLocal/")
    }
    ran, total = (sum(f[k] for f in files.values()) for k in ("covered_lines", "num_statements"))
    percent = round(100 * ran / total, 2)
    now = {path: round(item["percent_covered"], 1) for path, item in sorted(files.items())}
    before = {row["path"]: row["percent"] for row in last["files"]} if last else {}
    fell = {
        path: round(now[path] - before.get(path, 0), 1) for path, item in files.items()
        if item["missing_lines"] >= FILE_MISSED_LINES
        and before.get(path, 0) - now[path] >= FILE_COVERAGE_DROP
    }
    worst_first = sorted(fell, key=fell.get)
    value = {
        "percent": percent, "measured_at": when[:10],
        "measured_commit": repo.commit if measured >= repo.now else None,  # 更早量的是別的 commit
        "files": [{"path": path, "percent": share} for path, share in now.items()],
        "dropped": [{"path": p, "percent": now[p], "delta": fell[p]} for p in worst_first],
    }
    overall = last["percent"] - percent if last else 0
    return value, max(overall / COVERAGE_DROP, -min(fell.values(), default=0) / FILE_COVERAGE_DROP)


def exceptions(repo: Repo, last: Value | None) -> Result:
    """Everything the guards let through: inline exemptions and the ratchet baselines."""
    where = (repo.commit, "--", *(f"{root}*.py" for root in PRODUCT))  # 多補測試不算變差
    marks = repo.git("grep", "--no-color", "-h", "-o", "-E", "# noqa: ?[A-Z]", *where)
    counts = {"noqa": len(marks.splitlines())}
    for name in BASELINES:
        kept = json.loads(repo.git("show", f"{repo.commit}:tests/lint/{name}_baseline.json"))
        counts[name] = len(kept) if name == "complexity" else sum(kept.values())
    total = sum(counts.values())
    rise = total / last["total"] - 1 if last else 0
    return {"total": total, **counts}, rise / MAX_EXCEPTIONS_RISE


def most_changed(repo: Repo, _last: Value | None) -> Result:
    """Product files by how many merges touched them; a list, never a warning."""
    touched: dict[str, Value] = defaultdict(lambda: {"merges": 0, "added": 0, "deleted": 0})
    for _merge, files in repo.merges():
        for path, added, deleted in files:
            if _is_product(path):
                row = touched[path]
                row.update(merges=row["merges"] + 1, added=row["added"] + added)
                row["deleted"] += deleted
    if not touched:
        raise Unavailable(NO_MERGES)
    rows = [{"path": path, **row} for path, row in sorted(touched.items())]
    rows.sort(key=lambda row: (-row["merges"], -row["added"] - row["deleted"]))
    return {"files": rows[:LISTED]}, 0.0


SAYS: dict[str, tuple[str, Callable[[Value], str]]] = {
    "release_gap": ("dev 多久沒發到 main", lambda v: f"{v['days']} 天、{v['merges']} 個改動"),
    "ci_failures": ("檢查失敗的比例（重跑後的結果）", lambda v:
        f"{v['runs']} 次失敗 {v['failed']} 次（{v['rate']:.1%}）"),
    "slowest_shard": ("完整測試最慢的一份", lambda v: f"{v['minutes']} 分鐘"),
    "large_files": (f"超過 {LARGE_FILE:,} 行的產品檔", lambda v:
        f"{v['over_limit']} 個，其中 {len(v['grown'])} 個一個月長了 {GROWN_LINES} 行以上" + "".join(
        f"；`{row['path']}` 多了 {row['delta']} 行" for row in v["grown"][:TOP])),
    "old_tests_touched": ("改一次要動幾個舊測試檔", lambda v: f"一般 {v['median']:g} 個"),
    "coverage": ("測試跑到的比例（不含小幫手）", lambda v:
        f"{v['percent']}%（{v['measured_at']} 量）" + "".join(
        f"；`{row['path']}` 掉了 {-row['delta']}" for row in v["dropped"][:TOP])),
    "exceptions": ("守衛的例外總數", lambda v: f"{v['total']} 個"),
    "most_changed": ("改最多次的產品檔", lambda v: "、".join(
        f"`{row['path']}` {row['merges']} 次" for row in v["files"][:TOP])),
}


def snapshot(repo: Repo, previous: Value | None, report: Path | None) -> Value:
    """Measure every section; one without data does not stop the others."""
    checks = (release_gap, ci_failures, slowest_shard, large_files, old_tests_touched, coverage)
    sections, weights = {}, {}
    for check in (*checks, exceptions, most_changed):
        name = check.__name__
        last = previous["sections"].get(name, {}).get("value") if previous else None
        row: Value = {"status": "unavailable", "reason": None, "value": None, "previous": last}
        try:
            args = (repo, last, report) if check is coverage else (repo, last)
            row["value"], weights[name] = check(*args)
            row["status"] = "watch" if weights[name] >= 1 else "ok"
        except Unavailable as exc:
            row["reason"] = str(exc)
        except subprocess.CalledProcessError:
            row["reason"] = "git 找不到需要的 commit 或檔案，先 git fetch"
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            row["reason"] = "資料少了欄位，或格式看不懂"
        sections[name] = row
    watch = sorted((n for n in weights if weights[n] >= 1), key=weights.get, reverse=True)
    return {
        "format_version": FORMAT_VERSION, "commit": repo.commit, "window_days": WINDOW_DAYS,
        "as_of": datetime.fromtimestamp(repo.now, TAIPEI).isoformat(),
        "sections": sections, "top": watch[:TOP],
    }


def summary(result: Value) -> str:
    """The same numbers for people."""
    lines = [
        f"# 每月體檢 {result['as_of'][:10]}", "",
        f"量的是 `{result['commit'][:10]}` 和它之前的 {result['window_days']} 天。", "",
        "| 看什麼 | 這次 | 上次 | 要看 |", "|---|---|---|---|",
    ]
    for name, row in result["sections"].items():
        label, says = SAYS[name]
        now = says(row["value"]) if row["value"] else f"拿不到：{row['reason']}"
        last = says(row["previous"]) if row["previous"] else "—"
        lines.append(f"| {label} | {now} | {last} | {'✔' if row['status'] == 'watch' else ''} |")
    first = "、".join(SAYS[name][0] for name in result["top"])
    return "\n".join([*lines, "", f"先看：{first}。" if first else "沒有超過門檻的項目。", ""])


def _load(path: Path, newest: int) -> Value | None:
    try:
        data = json.loads(path.read_text("utf-8"))
        old = datetime.fromisoformat(data["as_of"]).timestamp() <= newest
        return data if data["format_version"] == FORMAT_VERSION and summary(data) and old else None
    except (AttributeError, KeyError, TypeError, ValueError):  # 寫不出摘要就是少了欄位
        return None


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    """Write ``<date>.json`` and ``<date>.md`` into ``--out``."""
    parser = argparse.ArgumentParser(description="每月體檢：看一整個月的變化")
    parser.add_argument("--out", type=Path, required=True, help="結果放哪個資料夾")
    parser.add_argument("--previous", type=Path, help="上一份的 .json")
    parser.add_argument("--coverage", type=Path, help="在同一個 commit 量的 coverage.json")
    parser.add_argument("--commit", default="origin/dev", help="量哪個 commit")
    options = parser.parse_args(argv)
    repo = open_repo(root, options.commit)
    previous = _load(options.previous, repo.now - MONTH) if options.previous else None
    if options.previous and previous is None:
        print("上一份離這次不到四週、讀不懂或格式不同，這次不比較。")
    if repo.git("rev-parse", "--is-shallow-repository").strip() == "true":
        parser.error("這個 repo 的歷史不完整，先 git fetch --unshallow")
    result = snapshot(repo, previous, options.coverage)
    options.out.mkdir(parents=True, exist_ok=True)
    target, text = options.out / result["as_of"][:10], summary(result)
    target.with_suffix(".json").write_text(json.dumps(result, ensure_ascii=False), "utf-8")
    target.with_suffix(".md").write_text(text, "utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
