"""實際驗證環境的不變條件（ADR-0295）：不用 secrets、不關網路防護、不被自動測試撿走.

這些條件壞掉時測試照樣會綠（只是開始連外或花額度），所以在這裡靜態釘住。
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.unit.test_installation_entrypoints import BASH

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/e2e-real.yml"
BACKEND = ROOT / "tests/e2e/serve_real_backend.py"
FAKE_MCP = ROOT / "tests/e2e/fake_mcp_server.py"
E2E_LIB = ROOT / "ToukaChat/e2e-real/lib"
NODE_SERVERS = ("fake_model.ts", "hook_sink.ts")
# 產品的 HTTP 客戶端閒置 5 秒就丟連線；測試用的伺服器要撐得比它久很多，
# 才不會兩邊同時到期（ADR-0295 決定 15）
MIN_KEEP_ALIVE_S = 60
PINNED_ACTION = re.compile(r"[^@]+@[0-9a-f]{40}")
CREDENTIAL_USE = re.compile(r"\bsecrets\b|github\.token|GITHUB_TOKEN")
READ_ONLY = {"contents": "read"}
PRODUCT_PACKAGES = {"src", "memory_server", "toukaheartbeat", "toukadispatch"}
CLOSE_FIX_CALL = "proactor_close_fix.install"
SERVE_CALL = "uvicorn_server.run"
# 例行跑（ADR-0295 決定 17、18）
E2E_SPECS = ROOT / "ToukaChat/e2e-real"
OUTPUT_DIR = "${{ runner.temp }}/e2e-real-output"
# 分份（ADR-0295 決定 19）：份數寫在 matrix、指令與這裡，三處一起改
SHARDS = 2
E2E_COMMAND = f'npm run test:e2e:real -- --shard="$SHARD/{SHARDS}"'
ARTIFACT_NAME = "e2e-real-output-${{ matrix.shard }}"
CUTS_ON_PURPOSE = "mcp-recovery.spec.ts"
SPLITS_A_FILE = re.compile(r"""["'`]parallel["'`]|\.parallel\b""")
PR_ONLY_CANCEL = "${{ github.event_name == 'pull_request' }}"
RUN_GROUP = (
    "e2e-real-${{ github.event_name == 'pull_request' && "
    "format('pr-{0}', github.event.pull_request.number) || format('run-{0}', github.run_id) }}"
)
DAILY_REF = "${{ github.event_name == 'schedule' && 'dev' || '' }}"
CACHE_UNLESS_DAILY = "${{ github.event_name != 'schedule' }}"
TESTED_COMMIT = 'echo "::notice title=Tested commit::$(git rev-parse HEAD)"'
DROP_CHECK_IF = "${{ !cancelled() && steps.e2e.outcome != 'skipped' }}"
DROP_WARNING = "::warning title=Unexpected MCP drop::"
INTENTIONAL_DROP_CALL = re.compile(r"\b(?:breakMcpViaHealthCheck|armMcpAbort)\(")
ARM_CALL = re.compile(r"\barmMcpAbort\(")
SHELL_VARIABLE = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)")
TEST_SKIPS = re.compile(r"\btest\.(?:skip|fixme|only)\b|\.(?:skip|fixme)\(")
ABORT_SWITCH_PATH = "/control/abort-next"


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _steps(workflow: dict) -> list[dict]:
    return [step for job in workflow["jobs"].values() for step in job["steps"]]


def _step(steps: list[dict], key: str, value: str) -> dict:
    found = [step for step in steps if str(step.get(key, "")).startswith(value)]
    assert len(found) == 1, (key, value)
    return found[0]


def _lost_log_line() -> str:
    """constants.ts 的 MCP_LOST_LOG_LINE 展開後的字（產品寫進 backend.log 的斷線行）."""
    constants = (E2E_LIB / "constants.ts").read_text(encoding="utf-8")
    server = re.search(r'export const MCP_SERVER = "([^"]+)";', constants)
    template = re.search(r"export const MCP_LOST_LOG_LINE = `([^`]+)`;", constants)
    assert server and template
    return template.group(1).replace("${MCP_SERVER}", server.group(1))


def _imported_packages(node: ast.AST) -> set[str]:
    if isinstance(node, ast.Import):
        return {alias.name.split(".")[0] for alias in node.names}
    if isinstance(node, ast.ImportFrom):
        return {(node.module or "").split(".")[0]}
    if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
        callee = node.func
        name = callee.attr if isinstance(callee, ast.Attribute) else getattr(callee, "id", "")
        if name in {"import_module", "__import__"}:
            return {str(node.args[0].value).split(".")[0]}
    return set()


def _runs_the_sandbox(value: ast.expr) -> bool:
    """只認直接呼叫，或外面只包呼叫（如 Path(...)）；lambda、條件式裡的不一定會執行."""
    if not isinstance(value, ast.Call):
        return False
    if isinstance(value.func, ast.Name) and value.func.id == "enable_smoke_sandbox":
        return True
    return any(_runs_the_sandbox(argument) for argument in value.args)


def _sandbox_runs_before_product_imports(source: str) -> bool:
    """沙盒呼叫要是最上層敘述（不在函式或條件裡），而且排在所有產品匯入之前."""
    tree = ast.parse(source)
    sandbox_lines = [
        statement.lineno
        for statement in tree.body
        if isinstance(statement, ast.Expr | ast.Assign) and _runs_the_sandbox(statement.value)
    ]
    product_lines = [
        node.lineno for node in ast.walk(tree) if _imported_packages(node) & PRODUCT_PACKAGES
    ]
    return len(sandbox_lines) == 1 and bool(product_lines) and sandbox_lines[0] < min(product_lines)


def test_workflow_has_no_secrets_and_read_only_permissions() -> None:
    assert not CREDENTIAL_USE.search(WORKFLOW.read_text(encoding="utf-8"))
    workflow = _workflow()
    assert workflow["permissions"] == READ_ONLY
    for name, job in workflow["jobs"].items():
        assert job.get("permissions", READ_ONLY) == READ_ONLY, name


def test_workflow_runs_on_prs_after_merging_into_dev_daily_and_by_hand() -> None:
    triggers = _workflow()[True]  # PyYAML 把 on 讀成 True
    assert set(triggers) == {"pull_request", "push", "schedule", "workflow_dispatch"}
    assert set(triggers["pull_request"]["branches"]) == {"dev", "main"}
    # 進 main 一律經 PR；push 只篩 dev，不加 tags、paths 等條件
    assert triggers["push"] == {"branches": ["dev"]}
    assert len(triggers["schedule"]) == 1 and set(triggers["schedule"][0]) == {"cron"}


def test_only_pr_runs_cancel_each_other() -> None:
    # 同一組不取消時 GitHub 只留一個等候中，所以 dev、排程、手動要每次各自一組
    concurrency = _workflow()["concurrency"]
    assert concurrency == {"group": RUN_GROUP, "cancel-in-progress": PR_ONLY_CANCEL}


def test_the_daily_run_tests_dev_and_shows_which_commit() -> None:
    steps = _steps(_workflow())
    checkout = _step(steps, "uses", "actions/checkout@")
    assert checkout["with"]["ref"] == DAILY_REF
    # 排程在 main 的範圍跑、測的卻是 dev：不讀不寫快取
    assert _step(steps, "uses", "astral-sh/setup-uv@")["with"]["enable-cache"] == CACHE_UNLESS_DAILY
    tested = _step(steps, "name", "Tested commit")
    assert tested["run"].strip() == TESTED_COMMIT
    assert steps.index(checkout) < steps.index(tested)


def test_every_part_of_the_split_suite_runs() -> None:
    workflow = _workflow()
    # 整組鍵釘住：env、if、continue-on-error、include／exclude 都可能讓某一份少跑或紅了沒人知道
    assert set(workflow) == {"name", True, "permissions", "concurrency", "jobs"}  # True 是 on
    assert list(workflow["jobs"]) == ["e2e-real"]
    job = workflow["jobs"]["e2e-real"]
    assert set(job) == {"runs-on", "timeout-minutes", "strategy", "defaults", "steps"}
    shards = list(range(1, SHARDS + 1))
    assert job["strategy"] == {"fail-fast": False, "matrix": {"shard": shards}}
    assert _step(job["steps"], "id", "e2e") == {
        "id": "e2e",
        "run": E2E_COMMAND,
        "env": {"E2E_REAL_OUTPUT_DIR": OUTPUT_DIR, "SHARD": "${{ matrix.shard }}"},
    }
    # 同名的產物後傳的會失敗
    assert _step(job["steps"], "uses", "actions/upload-artifact@")["with"]["name"] == ARTIFACT_NAME


def test_the_shard_option_reaches_playwright_which_keeps_files_whole() -> None:
    # npm 把 -- 後面的參數接在整串指令最後面
    scripts = json.loads((ROOT / "ToukaChat/package.json").read_text(encoding="utf-8"))["scripts"]
    last_command = scripts["test:e2e:real"].split("&&")[-1].split()
    assert last_command == ["playwright", "test", "--config=playwright.real.config.ts"]
    # 同一個檔的測試有先後；故意斷線的那支拆開，斷線檢查也會放過真的斷線
    config = (ROOT / "ToukaChat/playwright.real.config.ts").read_text(encoding="utf-8")
    # 專案那一層也能設，而且蓋過最上層；spec 裡的 parallel 模式同樣會拆開
    assert "\n  fullyParallel: false,\n" in config and config.count("fullyParallel") == 1
    for path in E2E_SPECS.rglob("*.ts"):
        assert not SPLITS_A_FILE.search(path.read_text(encoding="utf-8")), path.name


def test_unexpected_mcp_drops_are_reported() -> None:
    steps = _steps(_workflow())
    run_e2e = _step(steps, "id", "e2e")
    report = _step(steps, "name", "Report unexpected MCP drops")
    upload = _step(steps, "uses", "actions/upload-artifact@")
    assert steps.index(run_e2e) < steps.index(report) < steps.index(upload)
    assert report["if"] == DROP_CHECK_IF
    assert report["env"]["E2E_OUTCOME"] == "${{ steps.e2e.outcome }}"
    assert run_e2e["env"]["E2E_REAL_OUTPUT_DIR"] == OUTPUT_DIR
    assert report["env"]["E2E_REAL_OUTPUT_DIR"] == OUTPUT_DIR
    assert upload["with"]["path"] == OUTPUT_DIR
    script = report["run"]
    assert 'log="$E2E_REAL_OUTPUT_DIR/backend.log"' in script
    assert f'grep -F -c "{_lost_log_line()}" "$log" || true' in script
    assert "extra=$((drops - intentional))" in script
    assert 'if [ "$extra" -gt 0 ]; then' in script
    warnings = [line for line in script.splitlines() if DROP_WARNING in line]
    assert len(warnings) == 1 and SHELL_VARIABLE.findall(warnings[0]) == ["extra"]
    assert "$(" not in warnings[0] and "`" not in warnings[0]


@pytest.mark.parametrize(
    ("drops", "reconnected_in", "unexpected"),
    [
        pytest.param(2, [CUTS_ON_PURPOSE] * 2, 0, id="only-the-intentional-ones"),
        pytest.param(3, [CUTS_ON_PURPOSE] * 3, 1, id="a-real-one-next-to-the-intentional-ones"),
        pytest.param(0, [], 0, id="part-without-that-spec"),
        pytest.param(1, [], 1, id="real-one-nobody-reconnected"),
        pytest.param(2, ["session-attention.spec.ts"] * 2, 2, id="real-ones-in-the-other-part"),
    ],
)
def test_drop_check_allows_intentional_drops_only_where_they_happen(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    drops: int,
    reconnected_in: list[str],
    unexpected: int,
) -> None:
    if BASH is None:  # 不用 PATH 上的第一個：從 PowerShell 跑會拿到 WSL 的
        pytest.skip("這條測試要 bash")
    report = _step(_steps(_workflow()), "name", "Report unexpected MCP drops")
    log = f"WARNING src.protocols.manager: {_lost_log_line()}：ReadError\n" * drops
    (tmp_path / "backend.log").write_text(f"Started\n{log}", encoding="utf-8")
    if reconnected_in:  # lib/mcp.ts 重連時才寫，每次一行 JSON.stringify 的結果
        lines = [
            json.dumps({"kind": "reconnect", "file": file}, separators=(",", ":")) + "\n"
            for file in reconnected_in
        ]
        (tmp_path / "mcp-reconnects.log").write_text("".join(lines), encoding="utf-8")
    script = tmp_path / "report.sh"
    script.write_text(report["run"], encoding="utf-8", newline="\n")
    monkeypatch.setenv("E2E_REAL_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("INTENTIONAL_MCP_DROPS", report["env"]["INTENTIONAL_MCP_DROPS"])
    monkeypatch.setenv("E2E_OUTCOME", "success")
    done = subprocess.run(  # noqa: S603 - resolved bash, fixed argv, no shell
        [BASH, "-e", str(script)], capture_output=True, check=True, encoding="utf-8"
    )
    warnings = [line for line in done.stdout.splitlines() if line.startswith("::warning")]
    counts = [line.removeprefix(DROP_WARNING).split()[0] for line in warnings]
    assert counts == ([str(unexpected)] if unexpected else [])


def test_intentional_drops_match_the_specs_that_cut_the_connection() -> None:
    # 數的是程式裡的呼叫次數，不是實際執行次數：寫進迴圈或共用 helper 就會數錯
    report = _step(_steps(_workflow()), "name", "Report unexpected MCP drops")
    calls: dict[str, int] = {}
    for path in E2E_SPECS.rglob("*.ts"):
        if path == E2E_LIB / "mcp.ts":
            continue
        source = path.read_text(encoding="utf-8")
        assert ABORT_SWITCH_PATH not in source, path.name  # 開關只經 lib/mcp.ts 打
        if count := len(INTENTIONAL_DROP_CALL.findall(source)):
            calls[path.name] = count
    assert calls == {CUTS_ON_PURPOSE: int(report["env"]["INTENTIONAL_MCP_DROPS"])}
    # lib/mcp.ts 裡只有定義與 breakMcpViaHealthCheck 那一次；多包一層 helper 就數不到
    assert len(ARM_CALL.findall((E2E_LIB / "mcp.ts").read_text(encoding="utf-8"))) == 2
    # 故意斷線的測試被跳過時，斷線行變少，會把真的斷線抵掉
    assert not TEST_SKIPS.search((E2E_SPECS / CUTS_ON_PURPOSE).read_text(encoding="utf-8"))


def test_no_run_step_interpolates_expressions() -> None:
    for step in _steps(_workflow()):
        assert "${{" not in step.get("run", ""), step.get("name", step.get("uses"))


def test_workflow_pins_actions_and_does_not_keep_the_checkout_credential() -> None:
    uses = [step for step in _steps(_workflow()) if "uses" in step]
    assert uses
    for step in uses:
        assert PINNED_ACTION.fullmatch(step["uses"]), step["uses"]
        if step["uses"].startswith("actions/checkout@"):
            assert step["with"]["persist-credentials"] is False


def test_backend_enables_the_sandbox_before_any_product_import() -> None:
    assert _sandbox_runs_before_product_imports(BACKEND.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "import src.main\nenable_smoke_sandbox()\n",
            id="import-statement-first",
        ),
        pytest.param(
            "from memory_server import x\nroot = enable_smoke_sandbox()\n",
            id="from-import-first",
        ),
        pytest.param(
            "import toukaheartbeat\nenable_smoke_sandbox()\n",
            id="heartbeat-first",
        ),
        pytest.param(
            "import toukadispatch\nenable_smoke_sandbox()\n",
            id="dispatch-first",
        ),
        pytest.param(
            "if False:\n    enable_smoke_sandbox()\nimport src.main\n",
            id="sandbox-under-condition",
        ),
        pytest.param(
            "def setup():\n    enable_smoke_sandbox()\nimport src.main\n",
            id="sandbox-in-uncalled-function",
        ),
        pytest.param(
            "enable_smoke_sandbox()\n",
            id="no-product-import-means-the-check-saw-nothing",
        ),
        pytest.param(
            "try:\n    import src.main\nexcept ImportError:\n    pass\nenable_smoke_sandbox()\n",
            id="import-nested-first",
        ),
        pytest.param(
            "run = lambda: enable_smoke_sandbox()\nimport src.main\n",
            id="sandbox-in-lambda",
        ),
        pytest.param(
            "done = False and enable_smoke_sandbox()\nimport src.main\n",
            id="sandbox-short-circuited",
        ),
        pytest.param(
            "done = enable_smoke_sandbox() if False else None\nimport src.main\n",
            id="sandbox-in-conditional-expression",
        ),
        pytest.param(
            "importlib.import_module('src.main')\nenable_smoke_sandbox()\nimport uvicorn\n",
            id="import-module-first",
        ),
        pytest.param(
            "__import__('memory_server')\nenable_smoke_sandbox()\nimport uvicorn\n",
            id="dunder-import-first",
        ),
    ],
)
def test_sandbox_order_check_rejects(source: str) -> None:
    assert not _sandbox_runs_before_product_imports(source)


def test_sandbox_order_check_accepts_the_wrapped_call() -> None:
    source = "root = Path(enable_smoke_sandbox('x'))\nimport uvicorn\nfrom src.main import app\n"
    assert _sandbox_runs_before_product_imports(source)


def _close_fix_installed_before_serving(source: str) -> bool:
    """修正要在最上層、開始服務之前裝好；包在條件或函式裡不一定會執行."""
    calls: dict[str, list[int]] = {CLOSE_FIX_CALL: [], SERVE_CALL: []}
    for statement in ast.parse(source).body:
        if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
            callee = ast.unparse(statement.value.func)
            if callee in calls:
                calls[callee].append(statement.lineno)
    fixes, serves = calls[CLOSE_FIX_CALL], calls[SERVE_CALL]
    return len(fixes) == 1 and len(serves) == 1 and fixes[0] < serves[0]


def test_backend_installs_the_windows_close_fix_before_serving() -> None:
    assert _close_fix_installed_before_serving(BACKEND.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("uvicorn_server.run()\n", id="never-installed"),
        pytest.param(
            "uvicorn_server.run()\nproactor_close_fix.install()\n",
            id="installed-after-serving",
        ),
        pytest.param(
            "if False:\n    proactor_close_fix.install()\nuvicorn_server.run()\n",
            id="under-a-condition",
        ),
        pytest.param(
            "def setup():\n    proactor_close_fix.install()\nuvicorn_server.run()\n",
            id="in-an-uncalled-function",
        ),
        pytest.param("proactor_close_fix.install()\n", id="never-serves"),
    ],
)
def test_close_fix_order_check_rejects(source: str) -> None:
    assert not _close_fix_installed_before_serving(source)


def test_backend_keeps_the_network_guard_on() -> None:
    assert "allow_external_network" not in BACKEND.read_text(encoding="utf-8")


def test_backend_is_not_picked_up_by_automated_runners() -> None:
    # pytest 只收 test_*.py；run_all_smoke_tests 只收 smoke_*.py
    assert not BACKEND.name.startswith(("test_", "smoke_"))


def _number(node: ast.expr) -> float | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
        return float(node.value)
    return None


def _module_number(tree: ast.Module, name: str) -> float | None:
    for statement in tree.body:
        if not isinstance(statement, ast.Assign):
            continue
        if any(isinstance(target, ast.Name) and target.id == name for target in statement.targets):
            return _number(statement.value)
    return None


def _is_config_call(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "Config"
    )


def _uvicorn_keep_alive_s(source: str) -> float | None:
    """`uvicorn.Config(..., timeout_keep_alive=...)` 的值；可以是數字或模組層級常數."""
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not _is_config_call(node):
            continue
        for keyword in node.keywords:
            if keyword.arg != "timeout_keep_alive":
                continue
            if isinstance(keyword.value, ast.Name):
                return _module_number(tree, keyword.value.id)
            return _number(keyword.value)
    return None


def _node_keep_alive_ms(source: str, constants: str) -> float | None:
    """`server.keepAliveTimeout = ...` 的值（毫秒）；可以是數字或 constants.ts 匯出的常數."""
    match = re.search(r"\.keepAliveTimeout\s*=\s*([A-Za-z_][A-Za-z0-9_]*|[0-9_]+)\s*;", source)
    if not match:
        return None
    token = match.group(1)
    if not token[0].isdigit():
        constant = re.search(rf"export const {token}\s*=\s*([0-9_]+)\s*;", constants)
        if not constant:
            return None
        token = constant.group(1)
    return float(token.replace("_", ""))


def test_fake_mcp_server_outlives_the_client_idle_timeout() -> None:
    seconds = _uvicorn_keep_alive_s(FAKE_MCP.read_text(encoding="utf-8"))
    assert seconds is not None and seconds >= MIN_KEEP_ALIVE_S


def test_backend_keeps_idle_connections_for_the_whole_run() -> None:
    # Playwright 的請求連線整趟共用、自己不會先丟，所以要撐過整個 job，不是只比 5 秒久
    job_minutes = _workflow()["jobs"]["e2e-real"]["timeout-minutes"]
    seconds = _uvicorn_keep_alive_s(BACKEND.read_text(encoding="utf-8"))
    assert seconds is not None and seconds >= job_minutes * 60


@pytest.mark.parametrize("name", NODE_SERVERS)
def test_node_fake_servers_outlive_the_client_idle_timeout(name: str) -> None:
    constants = (E2E_LIB / "constants.ts").read_text(encoding="utf-8")
    milliseconds = _node_keep_alive_ms((E2E_LIB / name).read_text(encoding="utf-8"), constants)
    assert milliseconds is not None and milliseconds >= MIN_KEEP_ALIVE_S * 1000


@pytest.mark.parametrize(
    "source",
    [
        "import uvicorn\nuvicorn.Config(app, port=1)\n",
        "import uvicorn\nuvicorn.Config(app, timeout_keep_alive=5)\n",
        "import uvicorn\nKEEP = 5\nuvicorn.Config(app, timeout_keep_alive=KEEP)\n",
    ],
)
def test_keep_alive_check_rejects_short_or_missing(source: str) -> None:
    seconds = _uvicorn_keep_alive_s(source)
    assert seconds is None or seconds < MIN_KEEP_ALIVE_S


@pytest.mark.parametrize(
    ("source", "constants"),
    [
        ("const server = http.createServer(handler);\n", ""),
        ("server.keepAliveTimeout = 5_000;\n", ""),
        ("server.keepAliveTimeout = IDLE;\n", "export const IDLE = 5000;\n"),
        ("server.keepAliveTimeout = MISSING;\n", "export const IDLE = 3_600_000;\n"),
    ],
)
def test_node_keep_alive_check_rejects_short_or_missing(source: str, constants: str) -> None:
    milliseconds = _node_keep_alive_ms(source, constants)
    assert milliseconds is None or milliseconds < MIN_KEEP_ALIVE_S * 1000
