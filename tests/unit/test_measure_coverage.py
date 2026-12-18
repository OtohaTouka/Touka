# ruff: noqa: S603, S607
"""``scripts/measure_coverage.py``: which product lines the backend tests run (ADR-0360).

The numbers decide whether a duplicate test may go, so the script must never make a gap
look covered: failed runs, files nothing imported and half-changed statements all count.
"""

from __future__ import annotations

import re
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path

import measure_coverage as mc  # scripts/ 由 tests/conftest.py 加進 sys.path
import pytest
from coverage.config import DEFAULT_EXCLUDE
from lint_ratchet import PRODUCT_SOURCE_ROOTS

REPO_ROOT = Path(__file__).resolve().parents[2]


def _file(executed: list[int], missing: list[int]) -> dict:
    return {"executed_lines": executed, "missing_lines": missing}


def _git(repo: Path, *args: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", *identity, *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A tiny repository with one product folder and one test."""
    root = tmp_path / "mini"
    (root / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pkg/core.py").write_text(
        "def used():\n    return 1\n\n\ndef unused():\n    return 2\n", encoding="utf-8"
    )
    (root / "pkg/gone.py").write_text("OLD = 1\n", encoding="utf-8")
    (root / "pkg/notes.md").write_text("a\nb\nc\n", encoding="utf-8")
    _git(root, "init", "-q", "-b", "dev")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")
    return root


# --- 設定 ---


def test_the_measured_folders_are_the_product_folders() -> None:
    config = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    coverage = config["tool"]["coverage"]
    assert tuple(coverage["run"]["source"]) == PRODUCT_SOURCE_ROOTS
    # 很多產品資料夾沒有 __init__.py；少了這個，沒被匯入的檔案會從報告裡消失、比例變好看
    assert coverage["report"]["include_namespace_packages"] is True
    assert set(coverage["run"]) == {"source", "parallel", "core", "relative_files"}
    assert (coverage["run"]["parallel"], coverage["run"]["relative_files"]) == (True, True)
    assert coverage["run"]["core"] == "sysmon"
    assert set(coverage["report"]) == {"include_namespace_packages", "exclude_lines"}
    # 只少「pragma: no cover」那一條；多排除一條，就有程式從報告消失而看不出來
    defaults = [line for line in DEFAULT_EXCLUDE if "pragma" not in line]
    assert coverage["report"]["exclude_lines"] == defaults
    assert len(defaults) == len(DEFAULT_EXCLUDE) - 1


# --- 這次改了哪些行 ---


def test_added_lines_cover_new_modified_deleted_renamed_and_untracked(repo: Path) -> None:
    core = repo / "pkg/core.py"
    core.write_text(core.read_text(encoding="utf-8").replace("return 2", "return 3"), "utf-8")
    (repo / "pkg/gone.py").unlink()
    (repo / "pkg/new file é.py").write_text("A = 1\nB = 2\n", encoding="utf-8")
    (repo / "pkg/notes.md").write_text("changed\n", encoding="utf-8")
    (repo / "tests/test_x.py").write_text("A = 1\n", encoding="utf-8")
    change = mc.changes(repo, "dev", ("pkg",))
    assert change.added == {"pkg/core.py": {6}, "pkg/new file é.py": {1, 2}}
    assert change.removed == 2, "the replaced line and the deleted file"
    assert change.files == 3


def test_a_renamed_file_counts_only_its_changed_lines(repo: Path) -> None:
    _git(repo, "mv", "pkg/core.py", "pkg/moved.py")
    moved = repo / "pkg/moved.py"
    moved.write_text(moved.read_text(encoding="utf-8").replace("return 1", "return 9"), "utf-8")
    assert mc.changes(repo, "dev", ("pkg",)) == ({"pkg/moved.py": {2}}, 1, 2)


def test_added_lines_start_where_the_branch_left_the_base(repo: Path) -> None:
    """Commits that only the base has are not this change."""
    _git(repo, "switch", "-q", "-c", "work")
    (repo / "pkg/mine.py").write_text("M = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "mine")
    _git(repo, "switch", "-q", "dev")
    (repo / "pkg/core.py").write_text("THEIRS = 1\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "theirs")
    _git(repo, "switch", "-q", "work")
    assert mc.changes(repo, "dev", ("pkg",)) == ({"pkg/mine.py": {1}}, 0, 1)


def test_deleting_or_renaming_is_still_a_change(repo: Path) -> None:
    """Removing a check adds no line; it must not read as "nothing changed"."""
    core = repo / "pkg/core.py"
    core.write_text(core.read_text(encoding="utf-8").replace("    return 2\n", ""), "utf-8")
    _git(repo, "mv", "pkg/gone.py", "pkg/gone.txt")  # 不再是程式，也是改動
    assert mc.changes(repo, "dev", ("pkg",)) == ({}, 1, 2)


def test_code_that_looks_like_a_diff_header_is_only_code(repo: Path) -> None:
    """The second change in each file must still belong to that file."""
    core = repo / "pkg/core.py"
    old = core.read_text(encoding="utf-8")
    text = 'TEXT = """\n++ b/pkg/gone.py\n@@ -1 +1,50 @@\n"""\n' + old.replace(
        "return 2\n", "return 3"
    )
    core.write_text(text, encoding="utf-8")  # 結尾沒有換行
    (repo / "pkg/notes.md").write_text("++ b/pkg/gone.py\nb\nC\n", encoding="utf-8")
    assert mc.changes(repo, "dev", ("pkg",)).added == {"pkg/core.py": {1, 2, 3, 4, 10}}


def test_the_users_git_settings_do_not_widen_the_change(repo: Path) -> None:
    _git(repo, "config", "diff.interHunkContext", "9")
    _git(repo, "config", "diff.noprefix", "true")
    core = repo / "pkg/core.py"
    core.write_text(core.read_text(encoding="utf-8").replace("return", "return +"), "utf-8")
    assert mc.changes(repo, "dev", ("pkg",)).added == {"pkg/core.py": {2, 6}}


# --- 改的行有沒有被跑到 ---

LONG_STATEMENTS = textwrap.dedent(
    """\
    value = call(
        1,
    )


    @decorate(
        1,
    )
    def function(
        first,
    ):
        # note
        \'\'\'Doc.\'\'\'
        if (
            first
        ):
            return [
                first,
            ]
        try:
            work()
        except (
            A,
            B,
        ):
            pass
        match first:
            case 1:
                return 1
    """
)


@pytest.mark.parametrize(
    ("line", "statement"),
    [(2, 1), (7, 6), (10, 9), (15, 14), (18, 17), (23, 22), (28, 28), (12, None), (13, None)],
)
def test_a_changed_line_counts_for_its_own_statement(line: int, statement: int | None) -> None:
    """Coverage records a statement at its first line; the changed line may be the third.

    A comment or docstring under ``def`` runs nothing: it must not count for the ``def``,
    which is run by importing the file.
    """
    result = mc.check_changed({"a.py": {line}}, {}, {"a.py": LONG_STATEMENTS}.__getitem__)
    assert [item.missed for item in result] == ([] if statement is None else [(statement,)])


def test_changed_lines_split_into_run_and_not_run() -> None:
    source = "a = 1\nif a:\n    b = (\n        2\n    )\n# note\n"
    result = mc.check_changed(
        {"pkg/x.py": {1, 2, 4, 6}},
        {"pkg/x.py": _file([1, 2], [3])},
        {"pkg/x.py": source}.__getitem__,
    )
    assert result == [mc.Changed("pkg/x.py", covered=2, missed=(3,), measured=True)]


def test_a_changed_file_the_report_does_not_know_counts_as_not_run() -> None:
    source = "a = 1\nb = (\n    2\n)\n"
    result = mc.check_changed({"pkg/new.py": {1, 2, 3, 4}}, {}, {"pkg/new.py": source}.__getitem__)
    assert result == [mc.Changed("pkg/new.py", covered=0, missed=(1, 2), measured=False)]


def test_a_change_with_nothing_to_run_is_left_out() -> None:
    files = {"pkg/x.py": _file([1], [])}
    assert (
        mc.check_changed({"pkg/x.py": {2}}, files, {"pkg/x.py": "a = 1\n# note\n"}.__getitem__)
        == []
    )


@pytest.mark.parametrize(
    ("lines", "text"),
    [((), ""), ((3,), "3"), ((1, 2, 3, 7, 9, 10), "1-3, 7, 9-10")],
)
def test_line_numbers_are_shown_as_ranges(lines: tuple[int, ...], text: str) -> None:
    assert mc.ranges(lines) == text


# --- 彙總 ---


def test_totals_per_area_count_files_nothing_imported() -> None:
    files = {
        "ToukaProxy/src/services/a.py": _file([1, 2, 3], [4]),
        "ToukaProxy/src/services/deep/b.py": _file([], [1, 2, 3, 4]),
        "ToukaProxy/src/main.py": _file([1], []),
        "ToukaLocal/app.py": _file([1], [2]),
    }
    assert mc.totals(files) == {
        "ToukaLocal": (1, 2),
        "ToukaProxy/src": (1, 1),
        "ToukaProxy/src/services": (3, 8),
    }


def test_the_lowest_files_skip_the_tiny_ones() -> None:
    files = {
        "a.py": _file(list(range(1, 51)), list(range(51, 101))),
        "b.py": _file(list(range(1, 11)), list(range(11, 101))),
        "tiny.py": _file([], [1, 2, 3]),
    }
    assert mc.lowest(files, count=5, at_least=50) == [("b.py", 10, 100), ("a.py", 50, 100)]


def test_the_slowest_tests_come_from_every_shard() -> None:
    first = (
        "noise 9.99s call\n3.50s call     tests/a.py::test_one[x y]\n0.20s setup    tests/a.py::t\n"
    )
    second = "12.01s teardown tests/b.py::test_two\n"
    assert mc.slowest([first, second], count=2) == [
        (12.01, "teardown", "tests/b.py::test_two"),
        (3.5, "call", "tests/a.py::test_one[x y]"),
    ]


# --- 真的跑一次 ---


@pytest.fixture
def runnable(repo: Path) -> Path:
    # 用真正的設定，只換掉量哪個資料夾：設定錯了，下面真的跑的測試也會紅
    real = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    section = re.search(r"^\[tool\.coverage\.run\].*?(?=^\[tool\.(?!coverage))", real, re.M | re.S)
    config = re.sub(r"^source = \[.*?^\]", 'source = ["pkg"]', section[0], flags=re.M | re.S)
    (repo / "pyproject.toml").write_text(config, encoding="utf-8")
    (repo / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (repo / "tests/conftest.py").write_text(
        "import sys\nfrom pathlib import Path\n\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[1]))\n"
        f"sys.path.insert(0, {str(REPO_ROOT / 'scripts')!r})\n"
        "import pytest_shard_plugin\n\n"
        "pytest_addoption = pytest_shard_plugin.pytest_addoption\n"
        "pytest_collection_modifyitems = pytest_shard_plugin.pytest_collection_modifyitems\n",
        encoding="utf-8",
    )
    for name in "abcdef":
        (repo / f"tests/test_{name}.py").write_text(
            "from pkg.core import used\n\n\ndef test_it():\n    assert used() == 1\n",
            encoding="utf-8",
        )
    return repo


def test_a_real_run_merges_the_shards(runnable: Path, tmp_path: Path) -> None:
    run = mc.measure(runnable, tmp_path / "work", targets=[], shards=2)
    assert run.exit_codes == [0, 0]
    assert run.files["pkg/core.py"]["executed_lines"] == [1, 2, 5]
    assert run.files["pkg/core.py"]["missing_lines"] == [6]
    assert run.files["pkg/gone.py"]["missing_lines"] == [1], "never imported, still listed"
    assert not list(runnable.glob(".coverage*")), "data files stay out of the repository"


@pytest.mark.parametrize("name", ["test_a", "test_c"])  # 第 2 份、第 1 份各失敗一次
def test_a_failing_test_is_reported_and_fails_the_command(
    runnable: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    (runnable / f"tests/{name}.py").write_text("def test_no():\n    assert 0\n", encoding="utf-8")
    code = mc.main(["--shards", "2", "--changed", "dev"], root=runnable, work=tmp_path / "work")
    output = capsys.readouterr().out
    assert code == 1
    assert f"tests/{name}.py::test_no" in output
    assert "沒全過" in output
    assert "pkg" in output, "the numbers are still printed"


def test_tests_that_die_without_data_are_reported(
    runnable: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (runnable / "tests/conftest.py").write_text("import os\nos._exit(3)\n", encoding="utf-8")
    assert mc.main(["--shards", "2"], root=runnable, work=tmp_path / "work") == 1
    output = capsys.readouterr().out
    assert "第 1 份沒有跑完（結束碼 3）" in output and "第 2 份沒有跑完" in output


def test_tests_that_quit_early_do_not_count_as_passed(
    runnable: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (runnable / "tests/conftest.py").write_text("import os\nos._exit(0)\n", encoding="utf-8")
    assert mc.main(["--shards", "1"], root=runnable, work=tmp_path / "work") == 1
    assert "沒全過" in capsys.readouterr().out


def test_code_marked_no_cover_still_shows_as_not_run(
    runnable: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    core = runnable / "pkg/core.py"
    core.write_text(
        core.read_text(encoding="utf-8").replace(
            "def unused():", "def unused():  # pragma: no cover"
        ),
        encoding="utf-8",
    )
    mc.main(["--changed", "dev", "tests/test_b.py"], root=runnable, work=tmp_path / "work")
    assert "3 / 5" in capsys.readouterr().out, "core.py keeps its 4 lines, gone.py its 1"


def test_changed_lines_are_matched_against_what_really_ran(
    runnable: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (runnable / "pkg/core.py").write_text(
        "def used():\n    return (\n        1\n    )\n\n\n"
        "def unused(value):\n    # new note\n    match value:\n"
        "        case 1:\n            return 2\n",
        encoding="utf-8",
    )
    code = mc.main(["--changed", "dev", "tests/test_b.py"], root=runnable, work=tmp_path / "work")
    output = capsys.readouterr().out
    assert code == 0
    assert "2 / 5" in output, "the return and def ran; match, case and its return did not"
    assert "沒跑到：9-11" in output
    assert "刪掉或換掉" in output


def test_naming_tests_marks_the_numbers_as_a_lower_bound(
    runnable: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (runnable / "pkg/extra.py").write_text("X = 1\n", encoding="utf-8")
    code = mc.main(["--changed", "dev", "tests/test_b.py"], root=runnable, work=tmp_path / "work")
    output = capsys.readouterr().out
    assert code == 0
    assert "下限" in output
    assert "pkg/extra.py" in output and "0 / 1" in output


def test_a_run_that_never_started_says_why(
    runnable: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A mistyped path must not end as a table of small numbers that looks like a result."""
    code = mc.main(["tests/test_missing.py"], root=runnable, work=tmp_path / "work")
    output = capsys.readouterr().out
    assert code == 1
    assert "第 1 份沒有跑完" in output
    assert "file or directory not found: tests/test_missing.py" in output


def test_an_empty_change_and_a_deletion_read_differently(
    runnable: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    command = ["--changed", "dev", "tests/test_b.py"]
    mc.main(command, root=runnable, work=tmp_path / "one")
    assert "沒有改到量測範圍內的程式" in capsys.readouterr().out
    (runnable / "pkg/gone.py").unlink()
    mc.main(command, root=runnable, work=tmp_path / "two")
    output = capsys.readouterr().out
    assert "沒有改到量測範圍內的程式" not in output
    assert "另外刪掉或換掉 1 行舊程式" in output
    assert "碰到 1 個檔" in output


@pytest.mark.parametrize(
    ("arguments", "reason"),
    [(["--changed", "no-such"], "no-such"), (["--shards", "0"], "--shards")],
)
def test_wrong_arguments_stop_before_the_tests_run(
    runnable: Path, capsys: pytest.CaptureFixture[str], arguments: list[str], reason: str
) -> None:
    with pytest.raises(SystemExit) as stopped:
        mc.main(arguments, root=runnable)
    assert stopped.value.code == 2
    assert reason in capsys.readouterr().err


def test_the_command_runs_from_the_repository_root() -> None:
    result = subprocess.run(
        [sys.executable, "scripts/measure_coverage.py", "--help"],
        cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8", check=False, timeout=60,
    )  # fmt: skip
    assert result.returncode == 0, result.stderr
    assert "--changed" in result.stdout
