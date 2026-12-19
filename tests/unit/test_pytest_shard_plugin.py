# ruff: noqa: S603
"""``--shard i/n`` splits the suite across CI machines without losing a test (ADR-0360).

Each machine decides alone, so a file's shard may depend on nothing but its own path.
Anything positional breaks quietly: one machine that collects one file less would shift
every file behind it, and all shards could still be green while some files never ran.
"""

from __future__ import annotations

import os
import subprocess
import sys
from argparse import ArgumentTypeError
from pathlib import Path

import pytest
import pytest_shard_plugin as shard_plugin  # scripts/ 由 tests/conftest.py 加進 sys.path
from src.services.evolution_security import EvolutionPathGuard

import tests.conftest as session_conftest

REPO_ROOT = Path(__file__).resolve().parents[2]
PATHS = [f"tests/unit/test_{name}.py" for name in "abcdefghijklmnopqrstuvwxyz"]
BAD_SHARDS = ("", "1", "0/4", "5/4", "1/0", "-1/4", "a/b", "1/4/2", " 1/4", "01/4", "１/４")
FILES = [*(f"test_{name}.py" for name in "abcdef"), "sub/test_g.py", "sub/test_h.py"]


def _run(project: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = EvolutionPathGuard.get_clean_env()
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    env["PYTHONPATH"] = str(REPO_ROOT / "scripts") + os.pathsep + env.get("PYTHONPATH", "")
    env.pop("PYTEST_ADDOPTS", None)
    command = [sys.executable, "-m", "pytest", "-p", "pytest_shard_plugin", "-v", *args]
    return subprocess.run(
        command,
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=120,
    )


def _passed(output: str) -> list[str]:
    return [line.split()[0] for line in output.splitlines() if " PASSED" in line]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Eight test files, two of them in a subfolder, with parametrized cases."""
    root = tmp_path / "mini"
    (root / "sub").mkdir(parents=True)
    (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    body = (
        "import pytest\n\n"
        '@pytest.mark.parametrize("value", ["a", "b::c", "d/e"])\n'
        "def test_case(value):\n    assert value\n\n"
        "def test_plain():\n    assert True\n"
    )
    for path in FILES:
        (root / path).write_text(body, encoding="utf-8")
    return root


@pytest.mark.parametrize("count", range(1, 7))
def test_every_path_belongs_to_exactly_one_shard(count: int) -> None:
    shards = [shard_plugin.shard_of(path, count) for path in PATHS]
    assert set(shards) <= set(range(1, count + 1))
    assert shards == [shard_plugin.shard_of(path, count) for path in PATHS]


def test_the_split_is_the_same_on_every_machine_and_python_start() -> None:
    """Pinned values: ``hash()`` would differ per process and lose files between machines."""
    assert [shard_plugin.shard_of(path, 4) for path in PATHS[:8]] == [
        1, 3, 4, 3, 4, 2, 1, 3,
    ]  # fmt: skip


@pytest.mark.parametrize("text", BAD_SHARDS)
def test_a_wrong_shard_is_rejected(text: str) -> None:
    with pytest.raises(ArgumentTypeError):
        shard_plugin.parse_shard(text)


def test_a_valid_shard_is_parsed() -> None:
    assert shard_plugin.parse_shard("1/1") == (1, 1)
    assert shard_plugin.parse_shard("4/4") == (4, 4)
    assert shard_plugin.parse_shard("10/12") == (10, 12)


def test_the_shards_together_run_every_test_once(project: Path) -> None:
    everything = _passed(_run(project).stdout)
    assert len(everything) == 32
    shards = [_run(project, "--shard", f"{index}/2") for index in (1, 2)]
    assert [shard.returncode for shard in shards] == [0, 0], shards
    ran = [_passed(shard.stdout) for shard in shards]
    assert all(ran), "both shards have work in this project"
    assert sorted(ran[0] + ran[1]) == sorted(everything)
    files = [{test.split("::", 1)[0] for test in tests} for tests in ran]
    assert not files[0] & files[1], "a file is never split"


def test_losing_one_file_does_not_move_the_others(project: Path) -> None:
    """The hole a positional split has: machine 2 misses a file and others go unrun."""
    before = _passed(_run(project, "--shard", "2/2").stdout)
    (project / "test_a.py").unlink()
    after = _passed(_run(project, "--shard", "2/2").stdout)
    assert after == [test for test in before if not test.startswith("test_a.py")]


def test_every_shard_fails_when_any_file_cannot_be_collected(project: Path) -> None:
    (project / "test_c.py").write_text("import not_a_module_at_all\n", encoding="utf-8")
    assert [_run(project, "--shard", f"{i}/2").returncode for i in (1, 2)] == [2, 2]


def test_a_failing_test_fails_its_shard(project: Path) -> None:
    (project / "test_b.py").write_text("def test_no():\n    assert False\n", encoding="utf-8")
    codes = {i: _run(project, "--shard", f"{i}/2").returncode for i in (1, 2)}
    mine = shard_plugin.shard_of("test_b.py", 2)
    assert codes == {mine: 1, 3 - mine: 0}


def test_an_empty_shard_is_an_error_not_a_pass(project: Path) -> None:
    mine = shard_plugin.shard_of("test_a.py", 2)
    result = _run(project, "--shard", f"{3 - mine}/2", "test_a.py")
    assert result.returncode == pytest.ExitCode.USAGE_ERROR, result.stdout + result.stderr
    assert "no test file" in result.stderr


def test_a_wrong_shard_stops_pytest_before_it_runs(project: Path) -> None:
    result = _run(project, "--shard", "3/2")
    assert result.returncode == pytest.ExitCode.USAGE_ERROR
    assert not _passed(result.stdout)


def test_the_run_says_how_many_files_it_took(project: Path) -> None:
    taken = {shard: _run(project, "--shard", shard).stdout for shard in ("1/2", "2/2")}
    for shard, output in taken.items():
        count = len({test.split("::", 1)[0] for test in _passed(output)})
        assert f"shard {shard}: {count} of 8 test files" in output


def test_the_suite_loads_the_option() -> None:
    for hook in ("pytest_addoption", "pytest_collection_modifyitems"):
        assert getattr(session_conftest, hook) is getattr(shard_plugin, hook)
