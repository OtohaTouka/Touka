"""PR checks: what CI enforces and what CONTRIBUTING tells contributors to run.

Pins the CI steps so a later edit cannot quietly drop them, and keeps the
CONTRIBUTING "PR 前必做" list honest about which checks CI runs. The product source
roots match the subprocess ratchet in ``tests/lint/test_security_kernel_ratchet.py``.
Ruff runs with ``--no-cache`` so the check reads the tree and writes nothing.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml
from lint_ratchet import RUFF_CHECK_ARGS  # scripts/ 由 tests/conftest.py 加進 sys.path

from tests.support.zone_tripwire import FULL_RUN_ENV

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/native-tool-contracts.yml"
CONTRIBUTING = ROOT / "CONTRIBUTING.md"
CI_LABEL = "（CI 會跑）"
LOCAL_LABEL = "（維護者合併前補跑）"
PRODUCT_SOURCE_ROOTS = (
    "ToukaProxy/src",
    "ToukaMemory/src",
    "ToukaHeartbeat",
    "ToukaDispatch",
    "ToukaLocal",
)
SYNC = "uv sync --locked --all-packages --python 3.12"
SHARDS = 4
FULL_PYTEST = (
    "uv run --no-sync python -m pytest tests/ -q --shard ${{ matrix.shard }}/" + str(SHARDS)
)
# 少數測試就用到絆線放行清單的每一項，全量必然也用到；加放行項目時把用到它的測試也加進來
ZONE_ALLOWANCE_TESTS = (
    "tests/integration/test_isolation_linux.py"
    "::test_repair_restores_a_locked_agent_folder_with_owner_bits_only",
)
IDE_CI_COMMANDS = (
    "npm run install:controlled",
    "npm test",
    "npm run typecheck",
    "npm run compile",
)


def test_product_sources_have_no_pyflakes_errors() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            *RUFF_CHECK_ARGS,
            "--select",
            "F",
            "--output-format",
            "concise",
            *PRODUCT_SOURCE_ROOTS,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _jobs() -> dict[str, Any]:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]


def _run_steps(job: dict[str, Any]) -> list[tuple[str, str]]:
    """Return (working-directory, command) for each run step of a job."""
    default_dir = job.get("defaults", {}).get("run", {}).get("working-directory", ".")
    return [
        (step.get("working-directory", default_dir), " ".join(step["run"].split()))
        for step in job["steps"]
        if "run" in step
    ]


def _assert_blocking(name: str, job: dict[str, Any]) -> None:
    """A check only counts when it cannot be skipped or ignored."""
    assert "if" not in job and "continue-on-error" not in job, name
    for step in job["steps"]:
        assert "if" not in step and "continue-on-error" not in step, (name, step)


def test_ci_runs_locked_pyflakes_over_every_product_source_root() -> None:
    found = []
    for name, job in _jobs().items():
        runs = [run for _, run in _run_steps(job)]
        for index, run in enumerate(runs):
            argv = run.split()
            if "ruff" in argv and "check" in argv and "F" in argv:
                found.append((name, job, runs, index, argv))
    assert len(found) == 1, "CI must run exactly one `ruff check --select F` step"
    name, job, runs, index, argv = found[0]
    _assert_blocking(name, job)
    assert any(run.startswith("uv sync --locked") for run in runs[:index])
    # The whole command is pinned: the locked ruff, the shared file-selection args,
    # and nothing that could skip files or loosen rules (ADR-0278).
    expected = ["uv", "run", "--no-sync", *RUFF_CHECK_ARGS, "--select", "F", *PRODUCT_SOURCE_ROOTS]
    assert argv == expected


def test_ci_runs_toukaide_checks_serially_on_the_pinned_node() -> None:
    engines = json.loads((ROOT / "ToukaIDE/package.json").read_text(encoding="utf-8"))
    runtime = engines["devEngines"]["runtime"]["version"]
    package_manager = engines["devEngines"]["packageManager"]["version"]
    found = []
    for name, job in _jobs().items():
        ide_runs = [
            run.replace("npm run test", "npm test")
            for directory, run in _run_steps(job)
            if directory == "ToukaIDE"
        ]
        if all(command in ide_runs for command in IDE_CI_COMMANDS):
            found.append((name, job, ide_runs))
    assert len(found) == 1, f"CI must run {IDE_CI_COMMANDS} in ToukaIDE in one job"
    name, job, ide_runs = found[0]
    _assert_blocking(name, job)
    positions = [ide_runs.index(command) for command in IDE_CI_COMMANDS]
    assert positions == sorted(positions), "install, test, typecheck, compile run in order"
    node_versions = [
        step["with"]["node-version"]
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/setup-node@")
    ]
    assert node_versions == [runtime]
    assert any(
        f"npm@{package_manager}" in run and "--ignore-scripts" in run
        for _, run in _run_steps(job)
    )


def test_ci_type_checks_the_frontend_test_files_where_its_packages_are_installed() -> None:
    scripts = json.loads((ROOT / "ToukaChat/package.json").read_text(encoding="utf-8"))["scripts"]
    # The first project is the product only; the plain one also covers every test file.
    assert scripts["guard:typecheck"].split(" && ") == [
        "npx tsc --project tsconfig.guard.json --noEmit",
        "npx tsc --noEmit",
    ]
    include = json.loads((ROOT / "ToukaChat/tsconfig.json").read_text(encoding="utf-8"))
    assert {"**/*.ts", "**/*.tsx"} <= set(include["include"])
    assert include["exclude"] == ["node_modules"]
    found = []
    for name, job in _jobs().items():
        runs = [run for directory, run in _run_steps(job) if directory == "ToukaChat"]
        if "npm run guard:typecheck" in runs:
            found.append((name, job, runs))
    assert len(found) == 1, "CI must run guard:typecheck in ToukaChat in exactly one job"
    name, job, runs = found[0]
    assert name == "frontend", "the branch rules require the job by this name"
    _assert_blocking(name, job)
    assert runs.index("npm ci --ignore-scripts") < runs.index("npm run guard:typecheck")


def _pr_section() -> str:
    text = CONTRIBUTING.read_text(encoding="utf-8")
    return text.split("### PR 前必做", 1)[1].split("\n### ", 1)[0]


def _pr_checklist() -> list[tuple[str, str, list[str]]]:
    """Return (label, header, commands) for each numbered item of CONTRIBUTING's PR checks."""
    block = _pr_section().split("```bash", 1)[1].split("```", 1)[0]
    items: list[tuple[str, str, list[str]]] = []
    for line in block.splitlines():
        stripped = line.strip()
        if re.match(r"# \d+\. ", stripped):
            labels = [label for label in (CI_LABEL, LOCAL_LABEL) if label in stripped]
            assert len(labels) == 1, f"label each item with {CI_LABEL} or {LOCAL_LABEL}: {line}"
            items.append((labels[0], stripped, []))
        elif stripped and not stripped.startswith("#"):
            assert items, f"command before the first numbered item: {line}"
            items[-1][2].append(" ".join(stripped.split("#", 1)[0].split()))
    return items


def _item_running(items: list[tuple[str, str, list[str]]], *needles: str) -> str:
    """Return the label of the single item with a command containing every needle."""
    matches = [
        label
        for label, _, commands in items
        if any(all(needle in command for needle in needles) for command in commands)
    ]
    assert len(matches) == 1, f"expected one PR check running {needles}, found {len(matches)}"
    return matches[0]


def test_contributing_labels_every_pr_check_as_ci_or_local() -> None:
    items = _pr_checklist()
    assert len(items) >= 7
    for _, header, commands in items:
        assert commands, f"item has no command: {header}"
    for stale in ("npx vitest", "npx eslint"):
        assert stale not in _pr_section(), f"{stale} does not match how the project runs it"


def test_contributing_lists_full_ruff_and_eslint_as_ci_ratchets() -> None:
    """ADR-0278: full ruff and ESLint only go down, and CI enforces both."""
    items = _pr_checklist()
    bare_full_ruff = [
        command
        for _, _, commands in items
        for command in commands
        if command.startswith("ruff check") and "--select" not in command
    ]
    assert not bare_full_ruff, "full ruff runs through scripts/lint_ratchet.py"
    assert _item_running(items, "scripts/lint_ratchet.py ruff") == CI_LABEL
    assert _item_running(items, "scripts/lint_ratchet.py pyrefly") == CI_LABEL
    assert _item_running(items, "scripts/lint_ratchet.py vulture") == CI_LABEL
    assert _item_running(items, "scripts/lint_ratchet.py complexity") == CI_LABEL  # ADR-0331
    assert _item_running(items, "scripts/guard_eslint_ratchet.py") == CI_LABEL


def test_contributing_lets_a_green_ci_open_the_pr() -> None:
    assert "CI 綠燈就能開 PR" in _pr_section()


def test_ci_runs_the_eslint_ratchet_after_installing_the_frontend() -> None:
    job = _jobs()["frontend"]
    _assert_blocking("frontend", job)
    steps = _run_steps(job)
    ratchet = (".", "python3 -B scripts/guard_eslint_ratchet.py")
    assert ratchet in steps, "Guard #35 must run in the frontend job from the repo root"
    position = steps.index(ratchet)
    assert steps.index(("ToukaChat", "npm ci --ignore-scripts")) < position
    assert not any("braces" in run for _, run in steps), "ADR-0282 retired the braces backport"


def _actions(job: dict[str, Any]) -> list[str]:
    """The actions a job uses, without their pinned commits (dependency updates move those)."""
    return [step["uses"].split("@")[0] for step in job["steps"] if "uses" in step]


def test_ci_pytest_carries_the_ruff_and_pyrefly_ratchets() -> None:
    """The ratchets run inside the suite, so the suite itself has to run (next test)."""
    assert (ROOT / "tests/lint/test_ruff_ratchet.py").is_file()
    assert (ROOT / "tests/lint/test_pyrefly_ratchet.py").is_file()


def test_ci_runs_the_whole_suite_split_over_machines() -> None:
    """ADR-0360: every shard runs, none is skipped, narrowed or allowed to fail."""
    assert [name for name, job in _jobs().items() if "pytest tests/ " in str(job)] == ["pytest"]
    job = _jobs()["pytest"]
    _assert_blocking("pytest", job)
    # 整組鍵釘住：env、defaults、container、max-parallel、include／exclude 都可能讓它少跑
    assert set(job) == {"runs-on", "timeout-minutes", "strategy", "steps"}
    shards = list(range(1, SHARDS + 1))
    assert job["strategy"] == {"fail-fast": False, "matrix": {"shard": shards}}
    # 每個指令步驟都釘住：前面多一步就能刪測試，或經 GITHUB_ENV 設 PYTEST_ADDOPTS，讓四份一起少跑
    assert [step for step in job["steps"] if "run" in step] == [
        {"run": SYNC},
        {"run": "npm install -g --ignore-scripts --no-audit --no-fund npm@11.19.1"},
        {"run": "npm run install:controlled", "working-directory": "ToukaIDE"},
        {"run": FULL_PYTEST},
    ]
    assert _actions(job) == ["actions/checkout", "astral-sh/setup-uv", "actions/setup-node"]


def test_ci_checks_out_the_commit_under_test() -> None:
    """``ref`` or ``sparse-checkout`` would test other code, or only some of it, and stay green.

    pytest 要完整歷史：一行指令的 commit 要在 CI 核對（ADR-0329），淺層 clone 會讓那幾條安靜地跳過。
    """
    expected = {
        "lint": {"persist-credentials": False},
        "pytest": {"persist-credentials": False, "fetch-depth": 0},
    }
    for name, options in expected.items():
        checkout = _jobs()[name]["steps"][0]
        assert set(checkout) == {"uses", "with"}, name
        assert checkout["with"] == options, name


def test_ci_asks_the_zone_tripwire_to_check_its_allowances() -> None:
    """放行清單每項都要用到（ADR-0293 Z9）：分份後由 lint 的一步跑會用到它們的測試."""
    flagged = [
        (name, step)
        for name, job in _jobs().items()
        for step in job["steps"]
        if FULL_RUN_ENV in str(step)
    ]
    command = "uv run --no-sync python -m pytest {} -q".format(" ".join(ZONE_ALLOWANCE_TESTS))
    assert flagged == [("lint", {"run": command, "env": {FULL_RUN_ENV: "1"}})]
    for test in ZONE_ALLOWANCE_TESTS:
        path, name = test.split("::")
        assert f"\ndef {name}(" in (ROOT / path).read_text(encoding="utf-8"), test


def test_ci_lint_job_runs_the_quick_checks() -> None:
    job = _jobs()["lint"]
    _assert_blocking("lint", job)
    assert set(job) == {"runs-on", "timeout-minutes", "steps"}
    # 整個步驟相等：多一個 shell、env 或 working-directory 就能吞掉失敗或換掉檢查的對象
    *checks, allowances = [step for step in job["steps"] if "run" in step]
    ruff = ["uv", "run", "--no-sync", *RUFF_CHECK_ARGS, "--select", "F", *PRODUCT_SOURCE_ROOTS]
    scripts = ("lint_ssot", "guard_native_tool_contracts", "guard_permissions_registry")
    assert checks == [
        {"run": SYNC},
        {"run": " ".join(ruff)},
        *({"run": f"uv run --no-sync python -B scripts/{script}.py"} for script in scripts),
    ]
    assert FULL_RUN_ENV in allowances["env"]  # 整步由上一條測試釘住
    assert _actions(job) == ["actions/checkout", "astral-sh/setup-uv"]


def test_ci_required_check_needs_every_shard_and_lint_to_succeed() -> None:
    """``contracts`` is the required check on dev and main: it may only judge the other two.

    GitHub reports a skipped job as a success, so the job always runs, and it compares with
    ``success``: looking for ``failure`` would let a cancelled or skipped shard through.
    """
    job = _jobs()["contracts"]
    assert set(job) == {"needs", "if", "runs-on", "timeout-minutes", "steps"}
    assert sorted(job["needs"]) == ["lint", "pytest"]
    assert job["if"] == "${{ always() }}"
    assert len(job["steps"]) == 1
    step = job["steps"][0]
    assert set(step) == {"run", "env"}
    assert step["env"] == {
        "LINT": "${{ needs.lint.result }}",
        "PYTEST": "${{ needs.pytest.result }}",
    }
    assert step["run"].splitlines() == [
        'echo "lint: $LINT, pytest: $PYTEST"',
        '[ "$LINT" = success ] && [ "$PYTEST" = success ]',
    ]


def test_ci_only_cancels_older_runs_of_the_same_pr() -> None:
    """每個 PR 約 12 個 job，免費方案同時最多 20 個；dev 的每次合併都要跑完."""
    concurrency = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["concurrency"]
    pull_request = "github.event_name == 'pull_request'"
    group = "format('pr-{0}', github.event.pull_request.number) || format('run-{0}', github.run_id)"
    assert concurrency == {
        "group": f"ci-${{{{ {pull_request} && {group} }}}}",
        "cancel-in-progress": f"${{{{ {pull_request} }}}}",
    }


def test_ci_sets_nothing_for_every_job() -> None:
    """A workflow-level ``env`` (``PYTEST_ADDOPTS``) or ``defaults`` could narrow every shard."""
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert set(workflow) == {"name", True, "permissions", "concurrency", "jobs"}  # True 是 on


def test_ci_runs_on_every_pull_request_and_after_merging() -> None:
    triggers = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))[True]
    assert triggers == {
        "pull_request": None,
        "push": {"branches": ["main", "dev"]},
        "workflow_dispatch": None,
    }


def test_ci_no_job_takes_another_checks_name() -> None:
    """A job ``name`` replaces its id: a second ``contracts`` would blur the required check."""
    assert [name for name, job in _jobs().items() if "name" in job] == []


def test_ci_runs_the_automated_smoke_suite_in_its_own_job() -> None:
    """The suite broke for seven weeks because nothing ran it (ADR-0214, 2026-12-18)."""
    command = "uv run --no-sync python tests/smoke/run_all_smoke_tests.py"
    found = [
        (name, job, [run for _, run in _run_steps(job)])
        for name, job in _jobs().items()
        if any("tests/smoke/" in run for _, run in _run_steps(job))
    ]
    assert len(found) == 1, "one CI job runs the smoke suite"
    name, job, runs = found[0]
    _assert_blocking(name, job)
    assert name == "smoke"
    assert runs == [SYNC, command]


def test_contributing_ci_labels_match_what_ci_runs() -> None:
    items = _pr_checklist()
    assert _item_running(items, "ruff check --select F", *PRODUCT_SOURCE_ROOTS) == CI_LABEL
    assert _item_running(items, "scripts/lint_ratchet.py ruff") == CI_LABEL
    assert _item_running(items, "scripts/lint_ratchet.py pyrefly") == CI_LABEL
    assert _item_running(items, "scripts/guard_eslint_ratchet.py") == CI_LABEL
    assert _item_running(items, "-m pytest tests/") == CI_LABEL
    assert _item_running(items, "cd ToukaChat", "npm run test") == CI_LABEL
    assert _item_running(items, "cd ToukaIDE", *IDE_CI_COMMANDS) == CI_LABEL
    assert _item_running(items, "cd ToukaIDE", "npm run package") == LOCAL_LABEL
    assert _item_running(items, "scripts/guard_all.py") == LOCAL_LABEL
    frontend = _run_steps(_jobs()["frontend"])
    assert ("ToukaChat", "npm run test") in frontend
