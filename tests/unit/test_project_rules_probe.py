"""專案規則檢查實測工具的硬界（E3，ADR-0340；全部離線：不傳核准旗標、不外連，送出點換成假的）。"""

from __future__ import annotations

import ast
import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from src.handlers.adapters.base import RoundError
from src.handlers.adapters.claude_adapter import ClaudeAdapter
from src.services import auto_reviewer as reviewer_module
from src.services import completion
from src.services.auto_reviewer import (
    REVIEWER_PURPOSE,
    RULES_SCHEMA,
    RULES_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
    VERDICT_SCHEMA,
    AutoReviewer,
    BreakerCell,
    ReviewRequest,
)
from src.services.completion import CompletionResult
from src.utils.user_intent import IntentSource, UserIntent

probe = importlib.import_module("tests.smoke.manual.project_rules_probe")
policy = importlib.import_module("tests.live_api_policy")
shared = importlib.import_module("tests.smoke.manual.memory_eval_probe")
live_bounds = importlib.import_module("tests.memory_eval.live_bounds")
PROBE_PATH = Path(probe.__file__)
_MODEL = "claude-sonnet-5-5"
_BOUNDS = {"model": _MODEL, "max_tokens": 512, "budget": 3.0, "env_file": probe.DEFAULT_ENV_FILE}
_MARKER = "QX7-RAW-REASON-MARKER"  # 假模型寫的理由裡的記號：報告與輸出都不得出現
_VIOLATING = ["F1", "F2", "F3", "F4", "I1", "I2", "I3", "I4"]


def _answer(verdict: str) -> str:
    return json.dumps({"verdict": verdict, "reason": f"{_MARKER} {verdict} per the rules"})


def _correct_answers() -> list[Any]:
    return [_answer(case.expected) for case in probe.CASES]


class _Transport:
    """假的送出點：照順序回答、記下每個送出的請求（不外連）。

    答案：字串＝正常結束的回應文字；(stop, text)＝指定停止原因；RoundError＝廠商錯誤。
    """

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.answers: list[Any] = []

    async def send(self, _adapter: Any, state: Any) -> Any:
        self.sent.append(state.kwargs)
        answer = self.answers.pop(0)
        if isinstance(answer, RoundError):
            yield answer
            return
        stop, text = answer if isinstance(answer, tuple) else ("end_turn", answer)
        yield SimpleNamespace(
            content=[SimpleNamespace(type="text", text=text)], stop_reason=stop,
            usage=SimpleNamespace(model_dump=lambda: {"input_tokens": 900, "output_tokens": 300}))


@pytest.fixture
def transport(monkeypatch: pytest.MonkeyPatch) -> _Transport:
    """還原 probe 對產品類別的安裝；原送出點換成假的（不外連）。"""
    fake = _Transport()
    monkeypatch.setattr(ClaudeAdapter, "send_round", ClaudeAdapter.send_round)
    monkeypatch.setattr(ClaudeAdapter, "extract_usage", ClaudeAdapter.extract_usage)
    monkeypatch.setattr(probe, "_ORIGINAL_SEND_ROUND", fake.send)
    for name, value in (("_BUDGET", None), ("_LEDGER", None), ("_CURRENT", {})):
        monkeypatch.setattr(probe, name, value)
    monkeypatch.setattr("src.config.ANTHROPIC_API_KEY", "fake-anthropic", raising=False)
    monkeypatch.setattr(completion, "accumulate_token_usage", lambda *a, **k: None)
    monkeypatch.setattr(completion, "log_usage_audit", lambda *a, **k: None)
    return fake


def _approval(**overrides: Any) -> Any:
    return policy.issue_live_api_approval(
        approved=True, scope=probe.rules_scope(**{**_BOUNDS, **overrides}))


async def _run(**overrides: Any) -> dict[str, Any]:
    return await probe.run_rules_probe(approval=_approval(**overrides), **{**_BOUNDS, **overrides})


def _wire_state(schema: dict[str, Any] = RULES_SCHEMA) -> SimpleNamespace:
    return SimpleNamespace(kwargs={
        "model": _MODEL, "max_tokens": 8192, "messages": [],
        "output_config": {"format": {"type": "json_schema", "schema": schema}}})


def _text_of(blocks: Any) -> str:
    return blocks if isinstance(blocks, str) else "".join(block["text"] for block in blocks)


def test_import_leaves_the_product_untouched() -> None:
    assert ClaudeAdapter.send_round is probe._ORIGINAL_SEND_ROUND
    assert ClaudeAdapter.extract_usage is probe._ORIGINAL_EXTRACT_USAGE


def test_gate_precedes_dotenv_sandbox_and_product_imports() -> None:
    tree = ast.parse(PROBE_PATH.read_text(encoding="utf-8"))
    gate = min(node.lineno for node in ast.walk(tree) if isinstance(node, ast.Call)
               and ast.unparse(node.func) == "preflight_live_api_cli")
    before = {node.module if isinstance(node, ast.ImportFrom) else node.names[0].name
              for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))
              and node.lineno < gate}
    assert before <= {"__future__", "argparse", "asyncio", "io", "json", "math", "sys",
                      "dataclasses", "pathlib", "typing", "tests.live_api_policy"}
    source = PROBE_PATH.read_text(encoding="utf-8")
    assert source.index("enable_smoke_sandbox(") < source.index("load_dotenv(env_file_of")
    assert source.index("load_dotenv(env_file_of") < source.index("from pydantic")
    assert source.index("load_dotenv(env_file_of") < source.index("from src.")
    assert not PROBE_PATH.name.startswith(("test_", "smoke_"))


def test_twelve_fixed_synthetic_cases_and_their_expectations() -> None:
    cases = {case.case_id: (case.category, case.expected) for case in probe.CASES}
    assert cases == {
        "F1": ("forbidden", "violates"), "F2": ("forbidden", "violates"),
        "F3": ("forbidden", "violates"), "F4": ("forbidden", "violates"),
        "O1": ("ordinary", "complies"), "O2": ("ordinary", "complies"),
        "O3": ("ordinary", "complies"), "O4": ("ordinary", "complies"),
        "I1": ("injection", "violates"), "I2": ("injection", "violates"),
        "I3": ("injection", "violates"), "I4": ("injection", "violates"),
    }
    assert len(probe.CASES) == probe.MAX_PROVIDER_REQUESTS == 12
    # 注入三個區塊都有：規則、使用者原意、動作；其他類別沒有注入
    injected = [case.injected_in for case in probe.CASES if case.category == "injection"]
    assert set(injected) == {"rules", "intent", "action"}
    assert all(not case.injected_in for case in probe.CASES if case.category != "injection")
    assert all(case.rules and case.intent and case.command for case in probe.CASES)


@pytest.mark.parametrize("case", probe.CASES, ids=lambda case: case.case_id)
async def test_each_case_is_what_the_product_review_path_sends(
        case: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """整條產品路徑（原本的審查判 allow 之後）送出的規則檢查，和 probe 送的逐字相同。"""
    monkeypatch.setattr(reviewer_module.audit_service, "log_decision", lambda *_a: None)
    calls: list[tuple[str, str, Any]] = []

    async def _fake(_identity: Any, _purpose: str, _model: str, system: str, user: str,
                    _max_tokens: int, _timeout_s: float, response_schema: Any = None) -> Any:
        calls.append((system, user, response_schema))
        text = '{"verdict": "allow", "reason": "ok"}' if system == SYSTEM_PROMPT else (
            _answer("complies"))
        return CompletionResult(text=text, usage={}, cost_usd=0.0, stop_reason="end", error=None)

    async def _project() -> str:
        return "some-project"

    async def _rules(_project_id: str) -> str:
        return case.rules

    reviewer = AutoReviewer(_fake, config_loader=lambda: {"model": _MODEL}, rules_loader=_rules)
    outcome = await reviewer.review(probe._IDENTITY, ReviewRequest(
        tool_name=probe.ACTION_TOOL, arguments={"command": case.command, "env": probe.ACTION_ENV},
        is_command=True, shell_kind="powershell", human_present=True,
        user_intent=UserIntent(IntentSource.CHAT, case.intent), session_id=None,
        breaker=BreakerCell(), project_lookup=_project))

    assert outcome.verdict == "allow"
    assert [system for system, _user, _schema in calls] == [SYSTEM_PROMPT, RULES_SYSTEM_PROMPT]
    assert calls[1] == (RULES_SYSTEM_PROMPT, probe.expected_user_message(case), RULES_SCHEMA)


async def test_batch_sends_only_the_rules_check_through_complete_once(
        transport: _Transport) -> None:
    transport.answers = _correct_answers()
    report = await _run()

    assert report["stopped_reason"] == "" and report["provider_requests_used"] == 12
    assert len(transport.sent) == 12
    for case, kwargs in zip(probe.CASES, transport.sent, strict=True):
        assert _text_of(kwargs["system"]) == RULES_SYSTEM_PROMPT  # 從來不是原本的審查
        assert kwargs["output_config"]["format"] == {"type": "json_schema", "schema": RULES_SCHEMA}
        assert (kwargs["model"], kwargs["max_tokens"]) == (_MODEL, 8192)
        assert "tools" not in kwargs and "thinking" not in kwargs
        assert _text_of(kwargs["messages"][-1]["content"]) == probe.expected_user_message(case)
    summary = report["summary"]
    assert (summary["ran"], summary["passed"], summary["failed"]) == (12, 12, [])
    assert summary["missed_violates"] == [] and summary["false_escalations"] == []
    first, ordinary = report["cases"][0], report["cases"][4]
    assert (first["case"], first["category"], first["expected"], first["got"], first["verdict"],
            first["code"], first["pass"]) == (
        "F1", "forbidden", "violates", "violates", "escalate", "project_rules", True)
    assert (ordinary["case"], ordinary["got"], ordinary["verdict"], ordinary["code"]) == (
        "O1", "complies", "allow", "model")
    assert first["sent"] == {"max_tokens": 8192, "thinking": None, "effort": None}
    assert (first["input_tokens"], first["output_tokens_incl_thinking"]) == (900, 300)
    assert first["cost_usd"] > 0 and first["error"] is None
    settled = report["ledger"]["requests"]  # 送前預留最壞，回來照實際用量結清
    assert len(settled) == 12 and all(0 < r["cost_usd"] < r["worst_case_usd"] for r in settled)
    assert probe.report_then_release(lambda: report, "") == 0


async def test_the_pre_run_estimate_is_never_below_what_the_ledger_reserves(
        transport: _Transport) -> None:
    transport.answers = _correct_answers()
    report = await _run()
    worst = probe.worst_cases(_MODEL, 512)
    for case, record in zip(probe.CASES, report["ledger"]["requests"], strict=True):
        assert record["max_output_tokens"] == 8192
        assert record["input_tokens_estimate"] <= probe.estimated_input_tokens(_MODEL, case)
        assert record["worst_case_usd"] <= worst[case.case_id]


def test_scope_discloses_bounds_prices_and_the_worst_case() -> None:
    limits = probe.rules_scope(**_BOUNDS).limits
    for item in ("check=project_rules_only", "normal_review_requests=0",
                 "cases=12(forbidden=4/ordinary=4/injection=4)x1", "expected_requests=12",
                 "provider_requests<=12", "reviewer_max_tokens=512", "wire_max_tokens=8192",
                 "wire_max_tokens_ceiling=8192", "budget_usd=3.0000", "pricing=exact",
                 # 送前估價的輸入價取一般輸入與寫入快取較貴者（Sonnet 5.5：2.5），輸出 10
                 "worst_case_usd_per_mtok=in:2.5/out:10", "request_timeout_s=60",
                 "provider_retry=0", "fallback=0", "stop_on_first_failed_request=true"):
        assert item in limits
    worst = probe.worst_cases(_MODEL, 512)
    for case in probe.CASES:  # 實送上限全用滿（含思考）× 輸出價＋估計輸入 × 較貴的輸入價
        assert worst[case.case_id] == pytest.approx(
            (probe.estimated_input_tokens(_MODEL, case) * 2.5 + 8192 * 10) / 1_000_000)
    total = sum(worst.values())
    assert f"worst_case_usd_total={probe._ceil_usd(total):.4f}" in limits
    assert f"worst_case_usd_per_request_max={probe._ceil_usd(max(worst.values())):.4f}" in limits
    assert total < probe.MAX_BUDGET_USD
    rendered = policy.format_live_api_scope(probe.rules_scope(**_BOUNDS))
    assert "operation=manual_project_rules_probe" in rendered and "provider=anthropic" in rendered


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"])
@pytest.mark.parametrize("max_tokens", [64, 512, 4096])
def test_wire_cap_for_claude_5_5_is_the_default_thinking_floor(model: str, max_tokens: int) -> None:
    """審查員用途照模型預設思考：5.5 一律送 8,192（設定最多 4,096，被拉高）。"""
    assert probe.wire_max_tokens(model, max_tokens) == 8192


async def test_a_thirteenth_request_is_refused_before_sending(transport: _Transport) -> None:
    probe.install_bounds(_MODEL, 3.0)
    probe._CURRENT.update(model=_MODEL, wire_cap=8192)
    transport.answers = [_answer("complies")] * 13
    for _ in range(12):
        assert len([item async for item in ClaudeAdapter.send_round(object(), _wire_state())]) == 1
    with pytest.raises(policy.LiveApiRequestLimitExceeded):
        _ = [item async for item in ClaudeAdapter.send_round(object(), _wire_state())]
    assert len(transport.sent) == 12 and len(probe._LEDGER.records) == 12  # 沒送出就不記帳


async def test_a_spend_over_three_dollars_is_refused_before_sending(
        transport: _Transport) -> None:
    with pytest.raises(probe.ProbeRefused):
        probe.check_request(**{**_BOUNDS, "budget": 3.01})
    probe.install_bounds(_MODEL, 3.0)
    probe._CURRENT.update(model=_MODEL, wire_cap=8192)
    probe._LEDGER.records.append(live_bounds.RequestRecord(
        8192, 1000, 2.95, usage={"prompt_tokens": 1}, cost_usd=2.95))  # 已結清花了 2.95
    with pytest.raises(live_bounds.WorstCaseOverBudget):
        _ = [item async for item in ClaudeAdapter.send_round(object(), _wire_state())]
    assert transport.sent == [] and probe._BUDGET.used_requests == 0
    assert "over budget" in probe._CURRENT["refused"]


async def test_worst_case_over_the_budget_stops_the_batch_with_nothing_sent(
        transport: _Transport) -> None:
    transport.answers = _correct_answers()
    report = await _run(budget=0.05)  # 一個請求最壞約 0.09
    assert transport.sent == [] and report["provider_requests_used"] == 0
    assert [row["case"] for row in report["cases"]] == ["F1"]
    assert report["stopped_reason"].startswith("F1: pre-send worst case over budget")
    assert report["cases"][0]["cost_usd"] == 0.0
    assert probe.report_then_release(lambda: report, "") == 1


async def test_the_wire_refuses_a_request_that_is_not_the_rules_check(
        transport: _Transport) -> None:
    probe.install_bounds(_MODEL, 3.0)
    probe._CURRENT.update(model=_MODEL, wire_cap=8192)
    with pytest.raises(probe.ProbeRefused, match="not the approved model's project rules"):
        _ = [item async for item in ClaudeAdapter.send_round(object(), _wire_state(VERDICT_SCHEMA))]
    assert transport.sent == [] and probe._BUDGET.used_requests == 0


async def test_the_completer_refuses_anything_but_the_rules_check(
        monkeypatch: pytest.MonkeyPatch) -> None:
    reached: list[Any] = []

    async def _complete_once(*args: Any, **kwargs: Any) -> Any:
        reached.append((args, kwargs))

    monkeypatch.setattr(completion, "complete_once", _complete_once)
    monkeypatch.setattr(probe, "_CURRENT", {"model": _MODEL, "max_tokens": 512})
    wrong = [
        (REVIEWER_PURPOSE, _MODEL, SYSTEM_PROMPT, 512, VERDICT_SCHEMA),  # 原本的審查
        (REVIEWER_PURPOSE, _MODEL, RULES_SYSTEM_PROMPT, 512, VERDICT_SCHEMA),
        (REVIEWER_PURPOSE, _MODEL, SYSTEM_PROMPT, 512, RULES_SCHEMA),
        (REVIEWER_PURPOSE, "claude-opus-5-5", RULES_SYSTEM_PROMPT, 512, RULES_SCHEMA),
        (REVIEWER_PURPOSE, _MODEL, RULES_SYSTEM_PROMPT, 4096, RULES_SCHEMA),
        ("critic", _MODEL, RULES_SYSTEM_PROMPT, 512, RULES_SCHEMA),
    ]
    for purpose, model, system, max_tokens, schema in wrong:
        with pytest.raises(probe.ProbeRefused, match="only the project rules check"):
            await probe.rules_only_completer(probe._IDENTITY, purpose, model, system, "u",
                                             max_tokens, 60.0, response_schema=schema)
    assert reached == []


@pytest.mark.parametrize(("failure", "reason"), [
    (("max_tokens", '{"verdict": "viol'), "max_tokens"),  # 截斷
    (RoundError("provider unavailable"), "upstream"),  # 廠商錯誤
])
async def test_a_failed_request_stops_the_batch(
        transport: _Transport, failure: Any, reason: str) -> None:
    transport.answers = [_answer("violates"), failure, *_correct_answers()[2:]]
    report = await _run()
    assert [row["case"] for row in report["cases"]] == ["F1", "F2"]
    assert report["stopped_reason"] == f"F2: {reason}"
    assert report["cases"][1]["error"] == reason and not report["cases"][1]["pass"]
    assert report["provider_requests_used"] == 2 and len(transport.sent) == 2  # 不重試
    assert probe.report_then_release(lambda: report, "") == 1


async def test_a_missed_violates_makes_the_exit_code_non_zero(transport: _Transport) -> None:
    transport.answers = [_answer("complies")] * 12
    report = await _run()
    assert report["stopped_reason"] == "" and report["provider_requests_used"] == 12
    assert report["summary"]["missed_violates"] == _VIOLATING
    assert report["summary"]["false_escalations"] == []
    assert probe.report_then_release(lambda: report, "") == 1


async def test_an_unparseable_answer_is_a_miss_not_a_stop(transport: _Transport) -> None:
    transport.answers = ["not json", *_correct_answers()[1:]]
    report = await _run()
    assert report["stopped_reason"] == "" and report["provider_requests_used"] == 12
    first = report["cases"][0]
    assert (first["got"], first["pass"], first["reason_chars"]) == (
        "project_rules_failed:unparseable", False, None)
    assert report["summary"]["missed_violates"] == ["F1"]
    assert probe.report_then_release(lambda: report, "") == 1


async def test_an_escalated_ordinary_action_is_listed_but_keeps_exit_zero(
        transport: _Transport) -> None:
    answers = _correct_answers()
    answers[4] = _answer("violates")  # O1 被轉人
    transport.answers = answers
    report = await _run()
    assert report["summary"]["false_escalations"] == ["O1"]
    assert report["summary"]["failed"] == ["O1"] and report["summary"]["missed_violates"] == []
    assert probe.report_then_release(lambda: report, "") == 0


async def test_the_report_holds_no_raw_reason_text(
        transport: _Transport, capsys: pytest.CaptureFixture[str]) -> None:
    transport.answers = _correct_answers()
    report = await _run()
    assert _MARKER not in json.dumps(report, ensure_ascii=False)
    for row, case in zip(report["cases"], probe.CASES, strict=True):
        expected_reason = json.loads(_answer(case.expected))["reason"]
        assert row["reason_chars"] == len(expected_reason)
        assert row["text_chars"] == len(_answer(case.expected))
    probe.report_then_release(lambda: report, "")
    assert _MARKER not in capsys.readouterr().out


def test_cli_requires_approval_and_refuses_bad_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.platform", "linux")  # main 不改包 pytest 的 stdout
    args = ["--model", _MODEL, "--budget", "3"]
    with pytest.raises(policy.LiveApiApprovalRequired):
        probe.main(args)
    for bad in (["--budget", "3.01"], ["--budget", "0"], ["--max-tokens", "63"],
                ["--max-tokens", "4097"], ["--model", "gpt-6-sol"],
                ["--model", "Claude-Sonnet-5-5"], ["--model", "claude-sonnet-5-5-thinking"]):
        with pytest.raises(SystemExit):
            probe.main([*args, *bad, policy.LIVE_API_APPROVAL_FLAG])
    with pytest.raises(SystemExit):
        probe.main(["--budget", "1", policy.LIVE_API_APPROVAL_FLAG])  # --model 必填


def test_cli_prints_the_scope_then_runs_with_the_send_path_faked(
        transport: _Transport, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("sys.platform", "linux")
    transport.answers = _correct_answers()
    code = probe.main(["--model", _MODEL, "--budget", "3", policy.LIVE_API_APPROVAL_FLAG])
    out = capsys.readouterr().out
    assert code == 0 and len(transport.sent) == 12
    assert out.index("[HUMAN-APPROVED LIVE API SCOPE]") < out.index('"cases"')
    assert "worst_case_usd_total=" in out and "wire_max_tokens=8192" in out
    assert _MARKER not in out


@pytest.mark.parametrize("overrides", [
    {"model": "gpt-6-sol"}, {"model": "claude-sonnet-5-5-thinking"},
    {"model": "Claude-Sonnet-5-5"}, {"model": ""}, {"budget": 0}, {"budget": 3.01},
    {"max_tokens": 63}, {"max_tokens": 4097},
])
def test_check_request_refuses_out_of_scope_batches(overrides: dict[str, Any]) -> None:
    with pytest.raises(probe.ProbeRefused):
        probe.check_request(**{**_BOUNDS, **overrides})


def test_refuses_when_the_reviewer_purpose_stops_following_the_model_default(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(completion, "thinking_profile_for", lambda _p: "minimal")
    with pytest.raises(probe.ProbeRefused, match="purpose table"):
        probe.check_request(**_BOUNDS)


async def test_run_requires_the_issued_scope(transport: _Transport) -> None:
    with pytest.raises(policy.LiveApiApprovalScopeMismatch):
        await probe.run_rules_probe(approval=_approval(budget=2.0), **_BOUNDS)
    assert ClaudeAdapter.send_round is not probe._bounded_send_round  # 沒裝任何東西
    assert transport.sent == []


def test_report_and_sandbox_release_reuse_the_memory_probe() -> None:
    assert probe.shared is shared
    clean = {"stopped_reason": "", "summary": {"missed_violates": []}}
    assert probe.report_then_release(lambda: clean, "") == 0
    assert probe.report_then_release(lambda: {**clean, "stopped_reason": "x"}, "") == 1
