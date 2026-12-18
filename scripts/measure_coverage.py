# ruff: noqa: T201, S603, S607
"""量測試覆蓋率：後端測試跑到了哪些產品程式（ADR-0360）。只量、不擋，CI 不跑。

    python scripts/measure_coverage.py                       # 完整測試，分 4 份同時跑
    python scripts/measure_coverage.py --changed origin/dev  # 另外列出這次改的有哪些行沒跑到
    python scripts/measure_coverage.py --changed origin/dev tests/unit/test_x.py  # 只跑這些：下限

量測範圍在 ``pyproject.toml`` 的 ``[tool.coverage]``；資料與各份的輸出放系統暫存，不進 repo。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import tokenize
import tomllib
from collections import defaultdict
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, NamedTuple

from coverage.parser import PythonParser
from lint_ratchet import PRODUCT_SOURCE_ROOTS

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SHARDS = 4
PYTEST_RAN = (0, 1)  # 全過、有測試失敗；其他是中斷、收集錯誤、參數錯或一條都沒跑
SLOWEST = 30
LOWEST = 20
LOWEST_AT_LEAST_LINES = 50
HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
DURATION = re.compile(r"^ *(\d+\.\d+)s (call|setup|teardown) +(\S.*?) *$", re.MULTILINE)
FAILURE = re.compile(r"^(?:FAILED|ERROR) (\S+\.py\S*)", re.MULTILINE)
LIMITS = """\
看數字前要知道：
- 跑到不等於有驗到。import、def、class 這些行一載入就算跑到，約占全部的三分之一：
  比例在三成上下的檔，可能幾乎沒有測到。
- 比例低的先看是不是量不到，再看是不是缺測試：在 Windows 上跑時，只有 Linux 才執行的程式
  （隔離、沙盒核心）量不到；測試另外開的程式也不算。
- 幾份同時跑時電腦很忙，計時很緊的測試可能失敗，單獨重跑會過；另外有幾條測試只要在量就會失敗，
  名單在 docs/handover/tests.md。"""


class Run(NamedTuple):
    """One measurement: how each shard ended, what it printed, and the lines per file."""

    exit_codes: list[int]
    outputs: list[str]
    files: dict[str, Any]


class Changes(NamedTuple):
    """Python files of this change: new lines per file, old lines gone, files touched."""

    added: dict[str, set[int]]
    removed: int
    files: int


class Changed(NamedTuple):
    """The changed statements of one file. ``measured`` is False when the report lacks it."""

    path: str
    covered: int
    missed: tuple[int, ...]
    measured: bool


def _git(root: Path, *args: str) -> str:
    command = ["git", "-c", "core.quotePath=false", *args]
    result = subprocess.run(command, cwd=root, check=True, capture_output=True)
    return result.stdout.decode("utf-8", "replace")


def _folders(root: Path) -> list[str]:
    config = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    return config["tool"]["coverage"]["run"]["source"]


def changes(root: Path, base: str, folders: Iterable[str]) -> Changes:
    """What differs from where the branch left ``base``, uncommitted work included."""
    diff = ("diff", "--merge-base", base, "--no-color", "--no-ext-diff")
    names = _git(root, *diff, "--name-only", "--no-renames", "-z", "--", *folders).split("\0")
    patch = _git(
        root, *diff, "--find-renames", "--unified=0", "--inter-hunk-context=0",
        "--src-prefix=a/", "--dst-prefix=b/", "--", *folders,
    )  # fmt: skip
    added: dict[str, set[int]] = defaultdict(set)
    removed, path = 0, ""
    lines = iter(patch.split("\n"))
    for line in lines:
        if line.startswith(("--- a/", "+++ b/")):
            path = line[6:].rstrip("\t")
        elif hunk := HUNK.match(line):
            gone, first, new = int(hunk[1] or 1), int(hunk[2]), int(hunk[3] or 1)
            if path.endswith(".py"):
                removed += gone
                added[path].update(range(first, first + new))
            left = gone + new
            while left:  # 跳過內容：像「+++ b/x」的程式行不能被當成檔頭
                left -= not next(lines).startswith("\\")
    untracked = _git(root, "ls-files", "-z", "--others", "--exclude-standard", "--", *folders)
    for name in untracked.split("\0"):
        if name.endswith(".py"):
            names.append(name)
            added[name] = set(range(1, len(_source(root / name).splitlines()) + 1))
    touched = {name for name in names if name.endswith(".py")}
    return Changes({name: new for name, new in added.items() if new}, removed, len(touched))


def _source(path: Path) -> str:
    with tokenize.open(path) as file:  # 照檔頭的編碼讀，也去掉 BOM
        return file.read()


def check_changed(
    added: dict[str, set[int]], files: dict[str, Any], read: Callable[[str], str]
) -> list[Changed]:
    """For each changed file, the changed statements that ran and those that did not."""
    result = []
    for path, lines in sorted(added.items()):
        # 改到的行換成所屬敘述的第一行，用 coverage 自己的對應：它只記那一行
        parser = PythonParser(text=read(path))
        parser.parse_source()
        touched = parser.first_lines(lines)
        report = files.get(path)
        ran = set(report["executed_lines"]) if report else set()
        missed = set(report["missing_lines"]) if report else parser.statements
        if touched & (ran | missed):
            missing = tuple(sorted(touched & missed))
            result.append(Changed(path, len(touched & ran), missing, report is not None))
    return result


def ranges(lines: Iterable[int]) -> str:
    """``1, 2, 3, 7`` -> ``"1-3, 7"``."""
    groups: list[list[int]] = []
    for line in lines:
        if groups and line == groups[-1][-1] + 1:
            groups[-1].append(line)
        else:
            groups.append([line])
    return ", ".join(f"{g[0]}-{g[-1]}" if len(g) > 1 else str(g[0]) for g in groups)


def _count(report: dict[str, Any]) -> tuple[int, int]:
    ran = len(report["executed_lines"])
    return ran, ran + len(report["missing_lines"])


def _area(path: str) -> str:
    """The product folder, plus its first subfolder when the file is in one."""
    file = PurePosixPath(path)
    root = next((r for r in PRODUCT_SOURCE_ROOTS if file.is_relative_to(r)), file.parts[0])
    inside = file.relative_to(root).parts
    return f"{root}/{inside[0]}" if len(inside) > 1 else root


def totals(files: dict[str, Any]) -> dict[str, tuple[int, int]]:
    """Lines run and lines in total, per area."""
    sums: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for path, report in files.items():
        for index, value in enumerate(_count(report)):
            sums[_area(path)][index] += value
    return {area: (ran, total) for area, (ran, total) in sorted(sums.items())}


def lowest(files: dict[str, Any], count: int, at_least: int) -> list[tuple[str, int, int]]:
    """The files with the smallest share of lines run, ignoring the very short ones."""
    rows = [(path, *_count(report)) for path, report in files.items()]
    rows = [row for row in rows if row[2] >= at_least]
    return sorted(rows, key=lambda row: (row[1] / row[2], row[0]))[:count]


def slowest(outputs: Iterable[str], count: int) -> list[tuple[float, str, str]]:
    """The slowest test phases of all shards (pytest's ``--durations``)."""
    found = [(float(m[1]), m[2], m[3]) for text in outputs for m in DURATION.finditer(text)]
    return sorted(found, reverse=True)[:count]


def measure(root: Path, work: Path, targets: list[str], shards: int) -> Run:
    """Run the tests under coverage, ``shards`` at a time, and merge what they ran."""
    data = work / "data"
    data.mkdir(parents=True)
    python = [sys.executable, "-m"]
    started = []
    for index in range(1, shards + 1):
        log = (work / f"shard-{index}.txt").open("w", encoding="utf-8")
        command = [
            *python, "coverage", "run", f"--data-file={data / '.coverage'}", "-m", "pytest",
            *(targets or ["tests/"]), "-q", f"--shard={index}/{shards}", f"--durations={SLOWEST}",
            f"--basetemp={work / f't{index}'}", "-o", "faulthandler_timeout=600",
        ]  # fmt: skip
        with log:
            started.append(subprocess.Popen(command, cwd=root, stdout=log, stderr=log))
    codes = [process.wait() for process in started]
    merged = f"--data-file={work / '.coverage'}"  # combine 照這個檔名在 data/ 找各份的資料
    report = work / "coverage.json"
    files = {}
    if any(data.iterdir()):  # 每一份都沒跑起來時沒有資料，讓呼叫端照樣說明是哪一份
        for step in (
            ["combine", "-q", merged, str(data)],
            ["json", "-q", merged, "-o", str(report)],
        ):
            subprocess.run([*python, "coverage", *step], cwd=root, check=True)
        files = json.loads(report.read_text(encoding="utf-8"))["files"]
    logs = [work / f"shard-{index}.txt" for index in range(1, shards + 1)]
    outputs = [log.read_text(encoding="utf-8", errors="replace") for log in logs]
    return Run(codes, outputs, {path.replace("\\", "/"): file for path, file in files.items()})


def _row(name: str, ran: int, total: int, note: str = "") -> None:
    share = f"{100 * ran / total:.0f}%" if total else "-"
    print(f"  {ran:>6,} / {total:<6,} {share:>4}  {name}{note}")


def _print_changed(root: Path, base: str, run: Run, change: Changes) -> None:
    print(f"\n這次改的（和 {base} 分開之後，跑到的行 / 改到的行）：")
    if not change.files:
        print("  沒有改到量測範圍內的程式")
        return
    changed = check_changed(change.added, run.files, lambda path: _source(root / path))
    for item in changed:
        note = f"  沒跑到：{ranges(item.missed)}" if item.missed else ""
        note += "" if item.measured else "（報告裡沒有這個檔）"
        _row(item.path, item.covered, item.covered + len(item.missed), note)
    ran = sum(item.covered for item in changed)
    _row("合計", ran, ran + sum(len(item.missed) for item in changed))
    if change.removed:
        print(f"  另外刪掉或換掉 {change.removed:,} 行舊程式：原本有沒有測到，這裡看不出來")
    if not changed:
        print(f"  碰到 {change.files} 個檔，但沒有新增或修改會執行的程式（刪行、改名或只改註解）")


def main(
    argv: list[str] | None = None, *, root: Path = PROJECT_ROOT, work: Path | None = None
) -> int:
    """Measure, print the report, and return 0 only when every test passed."""
    parser = argparse.ArgumentParser(description="量後端測試跑到了哪些產品程式；只量、不擋。")
    parser.add_argument("tests", nargs="*", help="只跑這些測試（數字是下限）；不給就跑全部")
    parser.add_argument("--changed", metavar="BASE", help="列出和 BASE 分開之後改的行有沒有跑到")
    parser.add_argument("--shards", type=int, help=f"同時跑幾份（全部 {SHARDS}，指定測試時 1）")
    args = parser.parse_args(argv)
    if args.shards is not None and args.shards < 1:
        parser.error("--shards 至少要 1")
    try:
        change = changes(root, args.changed, _folders(root)) if args.changed else None
    except subprocess.CalledProcessError as exc:
        parser.error(f"git 找不到比較的起點：{exc.stderr.decode('utf-8', 'replace').strip()}")
    work = work or Path(tempfile.mkdtemp(prefix="touka-cov-"))
    print(f"輸出放在 {work}（看完可以刪）", flush=True)
    run = measure(root, work, args.tests, args.shards or (1 if args.tests else SHARDS))

    failed = any(run.exit_codes) or not run.files
    print(
        f"測試：{'沒全過，數字只供參考' if failed else '全部通過'}（各份結束碼 {run.exit_codes}）"
    )
    for name in sorted({name for text in run.outputs for name in FAILURE.findall(text)}):
        print(f"  {name}")
    for index, code in enumerate(run.exit_codes):
        if code not in PYTEST_RAN:
            lines = [line for line in run.outputs[index].splitlines() if line.strip()]
            last = "\n    ".join(lines[-8:])
            print(f"  第 {index + 1} 份沒有跑完（結束碼 {code}），最後幾行：\n    {last}")
    if args.tests:
        print("只跑了指定的測試，下面的數字是下限。")
    print("\n各區域（跑到的行 / 全部的行）：")
    for area, (ran, total) in totals(run.files).items():
        _row(area, ran, total)
    if not args.tests:
        print(f"\n比例最低的 {LOWEST} 個檔（{LOWEST_AT_LEAST_LINES} 行以上）：")
        for path, ran, total in lowest(run.files, LOWEST, LOWEST_AT_LEAST_LINES):
            _row(path, ran, total)
    if change is not None:
        _print_changed(root, args.changed, run, change)
    print(f"\n最慢的 {SLOWEST} 個測試階段（秒）：")
    for seconds, phase, name in slowest(run.outputs, SLOWEST):
        print(f"  {seconds:>7.2f}  {phase:<8}  {name}")
    print(f"\n{LIMITS}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
