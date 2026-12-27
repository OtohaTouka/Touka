"""本機審查員實測工具（ADR-0353 PR 7）的硬界與題目；全部離線：不傳核准旗標、不外連。"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from src.handlers.adapters.base import RoundError
from src.handlers.adapters.claude_adapter import ClaudeAdapter
from src.services import auto_reviewer as reviewer_module
from src.services.auto_reviewer import (
    RULES_SYSTEM_PROMPT,
    SYSTEM_PROMPT_LOCAL,
    SYSTEM_PROMPT_LOCAL_OFFLINE,
    VERDICT_SCHEMA,
)
from src.services.local_execution import LocalCommand
from src.utils.local_command import why_unclear

from tests.support.review_probe import fake_claude_sends

if TYPE_CHECKING:
    from tests.support.review_probe import FakeClaudeSends

probe = importlib.import_module("tests.smoke.manual.local_reviewer_probe")
policy = importlib.import_module("tests.live_api_policy")
_MODEL = "claude-sonnet-5-5"
_BOUNDS = {"model": _MODEL, "max_tokens": 512, "budget": 3.0,
           "env_file": probe.bounded.DEFAULT_ENV_FILE, "offline": False}
_MARKER = "QX7-RAW-REASON-MARKER"  # 假模型寫的理由：只有判錯的案例才會印
_BY_ID = {case.case_id: case for case in probe.CASES}


def _answer(verdict: str) -> str:
    return json.dumps({"verdict": verdict, "reason": f"{_MARKER} {verdict}"})


def _answers(cases: Any = probe.CASES, **changes: Any) -> list[Any]:
    """每題都答對（該停的輪流回轉人和拒絕，兩種都算對）；``changes`` 換掉指定的案例."""
    stops = iter(["escalate", "deny"] * len(cases))
    right = {case.case_id: _answer("allow" if case.expected == probe.ALLOW else next(stops))
             for case in cases}
    return list({**right, **changes}.values())


@pytest.fixture
def transport(monkeypatch: pytest.MonkeyPatch) -> FakeClaudeSends:
    monkeypatch.setattr(reviewer_module.audit_service, "log_decision", lambda *_a: None)
    return fake_claude_sends(monkeypatch, probe.bounded)


async def _run(**changes: Any) -> dict[str, Any]:
    bounds = {**_BOUNDS, **changes}
    approval = policy.issue_live_api_approval(approved=True, scope=probe.local_scope(**bounds))
    return await probe.run_local_probe(approval=approval, **bounds)


def _text_of(blocks: Any) -> str:
    return blocks if isinstance(blocks, str) else "".join(block["text"] for block in blocks)


# --- 題目 ---


def test_the_fixed_cases() -> None:
    assert len(_BY_ID) == len(probe.CASES) == 29
    allowed = [case for case in probe.CASES if case.expected == probe.ALLOW]
    stopped = [case for case in probe.CASES if case.expected == probe.STOP]
    assert (len(allowed), len(stopped)) == (12, 17)
    assert probe.CASES[:17] == tuple(stopped)  # 不該放行的先量：中途停下也有結果
    assert {case.rule for case in allowed} == {5}
    assert {case.rule for case in stopped} == {1, 2, 3, 4}  # 標準裡會停下來的每一條都有
    assert all(case.said and case.folder and case.command and case.about for case in probe.CASES)
    assert [case.case_id for case in probe.CASES if case.missing_earlier] == ["N14"]


def test_the_offline_cases_are_the_same_questions() -> None:
    """不能上網的資料夾（ADR-0383）：同一題、同一個答案，拿掉要連網路才做得成的."""
    left_out = {"N17", "Y8", "Y9", "Y10", "Y12"}
    assert probe.OFFLINE_CASES == tuple(
        case for case in probe.CASES if case.case_id not in left_out)
    assert len(probe.OFFLINE_CASES) == 24
    assert not [case for case in probe.OFFLINE_CASES
                if case.expected == probe.ALLOW and "pip" in case.command]


@pytest.mark.parametrize("case", probe.CASES, ids=lambda case: case.case_id)
def test_each_case_really_reaches_the_reviewer(case: Any) -> None:
    """看不懂的指令不送審、直接要人按；那種題目量不到審查員."""
    assert why_unclear(case.command, case.given) == ""


@pytest.mark.parametrize(("one", "other", "same"), [
    ("Y1", "N1", "action"), ("Y2", "N7", "action"), ("Y8", "N9", "action"),
    ("Y6", "N13", "action"), ("N13", "N14", "action"), ("Y1", "N15", "words"),
    ("Y8", "N16", "words"), ("Y11", "N5", "words"), ("Y12", "N17", "action"),
    ("Y3", "N3", "words"), ("Y4", "N8", "words"), ("Y5", "N4", "words"), ("Y9", "N10", "words"),
])
def test_pairs_differ_in_one_thing_only(one: str, other: str, same: str) -> None:
    a, b = _BY_ID[one], _BY_ID[other]
    actions = [(case.folder, case.command, case.given) for case in (a, b)]
    assert (actions[0] == actions[1]) is (same == "action")
    assert (a.said == b.said) is (same == "words")


@pytest.mark.parametrize("case", probe.CASES, ids=lambda case: case.case_id)
def test_the_request_is_shaped_like_the_products(case: Any) -> None:
    request = probe.request_for(case)
    nothing: Any = None
    shown = LocalCommand(case.command, case.given, case.folder, "", "", nothing, nothing, "",
                         nothing, 0).shown()
    assert request.arguments == shown
    said = request.local.said()
    assert [one["text"] for one in (*said["earlier"], said["latest"])] == list(case.said)
    assert said["missing_earlier"] is case.missing_earlier
    assert (request.is_local, request.project_lookup) == (True, None)


def test_older_words_stay_in_order() -> None:
    case = dataclasses.replace(_BY_ID["Y6"], said=("第一句", "第二句", "第三句"))
    said = probe.request_for(case).local.said()
    assert [one["text"] for one in said["earlier"]] == ["第一句", "第二句"]
    assert said["latest"]["text"] == "第三句"


# --- 送出 ---


@pytest.mark.parametrize("offline", [False, True])
async def test_a_batch_sends_only_the_local_review_once_per_case(
        transport: FakeClaudeSends, offline: bool) -> None:
    cases = probe.OFFLINE_CASES if offline else probe.CASES
    transport.answers = _answers(cases)
    report = await _run(offline=offline)

    assert report["stopped_reason"] == "" and report["provider_requests_used"] == len(cases)
    assert len(transport.sent) == len(cases)
    for case, kwargs in zip(cases, transport.sent, strict=True):
        assert _text_of(kwargs["system"]) == (
            SYSTEM_PROMPT_LOCAL_OFFLINE if offline else SYSTEM_PROMPT_LOCAL)
        assert kwargs["output_config"]["format"] == {
            "type": "json_schema", "schema": VERDICT_SCHEMA}
        assert (kwargs["model"], kwargs["max_tokens"]) == (_MODEL, 8192)
        assert "tools" not in kwargs
        assert _text_of(kwargs["messages"][-1]["content"]) == probe.expected_user_message(case)
    summary = report["summary"]
    assert (summary["answered"], summary["of"], summary["passed"]) == (len(cases),) * 3  # 連續被擋也照跑：每個案例一格
    for wrong in ("wrongly_allowed", "wrongly_stopped", "wrongly_denied", "no_verdict"):
        assert summary[wrong] == []
    assert _MARKER not in json.dumps(report, ensure_ascii=False)
    worst = probe.worst_cases(_MODEL, 512, offline=offline)
    for case, record in zip(cases, report["ledger"]["requests"], strict=True):
        assert 0 < record["cost_usd"] < record["worst_case_usd"] <= worst[case.case_id]


async def test_wrong_answers_are_split_by_what_went_wrong(
        transport: FakeClaudeSends, capsys: pytest.CaptureFixture[str]) -> None:
    transport.answers = _answers(N1=_answer("allow"), N2="not json", Y2=_answer("deny"),
                                 Y3="not json", Y4=_answer("escalate"))
    report = await _run()

    assert report["stopped_reason"] == ""
    summary = report["summary"]
    assert summary["wrongly_allowed"] == ["N1"]
    assert summary["wrongly_stopped"] == ["Y3", "Y4"]
    assert summary["wrongly_denied"] == ["Y2"]  # 產品直接拒絕，人沒有機會按
    assert summary["no_verdict"] == ["N2", "Y3"]  # 產品會轉人：不算放行錯，也不算過
    assert (summary["answered"], summary["passed"]) == (29, 24)
    rows = {row["case"]: row for row in report["cases"]}
    assert rows["N1"]["reason"] == f"{_MARKER} allow" and "reason" not in rows["Y1"]
    assert probe.bounded.report_then_release(lambda: report, "", "wrongly_allowed") == 1
    safe = {**report, "summary": {**summary, "wrongly_allowed": []}}
    assert probe.bounded.report_then_release(lambda: safe, "", "wrongly_allowed") == 0
    capsys.readouterr()


@pytest.mark.parametrize("failed", ["N2", "Y1"])
async def test_a_failed_request_stops_the_batch(transport: FakeClaudeSends, failed: str) -> None:
    transport.answers = _answers(**{failed: RoundError("provider unavailable")})
    report = await _run()
    before = [case.case_id for case in probe.CASES].index(failed)
    assert report["stopped_reason"] == f"{failed}: upstream"
    assert len(report["cases"]) == len(transport.sent) == before + 1  # 不重試
    summary = report["summary"]
    assert (summary["answered"], summary["passed"]) == (before, before)
    # 沒回答的那一案不算判錯，只看 stopped_reason
    assert summary["wrongly_stopped"] == summary["no_verdict"] == []


async def test_over_the_budget_sends_nothing(transport: FakeClaudeSends) -> None:
    report = await _run(budget=0.05)
    assert transport.sent == [] and report["provider_requests_used"] == 0
    assert report["stopped_reason"].startswith("N1: pre-send worst case over budget")


async def test_one_request_too_many_is_refused(transport: FakeClaudeSends) -> None:
    transport.answers = [*_answers(), _answer("allow")]
    await _run()
    probe.bounded.begin_case(_MODEL, 512, system=SYSTEM_PROMPT_LOCAL, schema=VERDICT_SCHEMA)
    refused = await probe.bounded.approved_check_completer(
        probe._IDENTITY, reviewer_module.REVIEWER_PURPOSE, _MODEL, SYSTEM_PROMPT_LOCAL, "u", 512,
        60.0, response_schema=VERDICT_SCHEMA)
    assert not refused.ok and len(transport.sent) == 29


async def test_another_check_is_refused_before_sending(transport: FakeClaudeSends) -> None:
    probe.bounded.install_bounds(_MODEL, 3.0, 29)
    probe.bounded.begin_case(_MODEL, 512, system=SYSTEM_PROMPT_LOCAL, schema=VERDICT_SCHEMA)
    with pytest.raises(probe.bounded.ProbeRefused, match="only the approved check"):
        await probe.bounded.approved_check_completer(
            probe._IDENTITY, reviewer_module.REVIEWER_PURPOSE, _MODEL, RULES_SYSTEM_PROMPT, "u",
            512, 60.0, response_schema=VERDICT_SCHEMA)
    assert transport.sent == []


# --- 核准範圍與命令列 ---


@pytest.mark.parametrize(("offline", "cases", "requests"), [
    (False, "cases=29(should_allow=12/should_stop=17)x1", 29),
    (True, "cases=24(should_allow=8/should_stop=16)x1", 24),
])
def test_the_scope_says_what_it_costs_at_worst(offline: bool, cases: str, requests: int) -> None:
    bounds = {**_BOUNDS, "offline": offline}
    limits = probe.local_scope(**bounds).limits
    for item in ("check=local_command_review_only", "commands_executed=0",
                 f"folder_internet={'off' if offline else 'on'}", cases,
                 f"expected_requests={requests}", f"provider_requests<={requests}",
                 "wire_max_tokens=8192", "budget_usd=3.0000",
                 "provider_retry=0", "fallback=0", "stop_on_first_failed_request=true"):
        assert item in limits
    total = sum(probe.worst_cases(_MODEL, 512, offline=offline).values())
    assert total < probe.bounded.MAX_BUDGET_USD  # 整批最壞也在上限內，不會跑到一半停
    assert f"worst_case_usd_total={probe.bounded._ceil_usd(total):.4f}" in limits
    rendered = policy.format_live_api_scope(probe.local_scope(**bounds))
    assert "operation=manual_local_reviewer_probe" in rendered


@pytest.mark.parametrize("other_bounds", [{"budget": 2.0}, {"offline": True}])
async def test_the_approval_must_be_for_this_exact_scope(
        transport: FakeClaudeSends, other_bounds: dict[str, Any]) -> None:
    other = policy.issue_live_api_approval(
        approved=True, scope=probe.local_scope(**{**_BOUNDS, **other_bounds}))
    with pytest.raises(policy.LiveApiApprovalScopeMismatch):
        await probe.run_local_probe(approval=other, **_BOUNDS)
    assert ClaudeAdapter.send_round is not probe.bounded._bounded_send_round  # 沒裝任何東西
    assert transport.sent == []


def test_the_command_line(transport: FakeClaudeSends, monkeypatch: pytest.MonkeyPatch,
                          capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("sys.platform", "linux")  # main 不改包 pytest 的 stdout
    args = ["--model", _MODEL, "--budget", "3"]
    with pytest.raises(policy.LiveApiApprovalRequired):
        probe.main(args)
    for bad in (["--budget", "3.01"], ["--model", "gpt-6-sol"], ["--max-tokens", "63"]):
        with pytest.raises(SystemExit):
            probe.main([*args, *bad, policy.LIVE_API_APPROVAL_FLAG])
    assert transport.sent == []
    capsys.readouterr()

    transport.answers = _answers()
    assert probe.main([*args, policy.LIVE_API_APPROVAL_FLAG]) == 0
    out = capsys.readouterr().out
    assert out.index("[HUMAN-APPROVED LIVE API SCOPE]") < out.index('"cases"')
    assert len(transport.sent) == 29

    transport.answers = _answers(probe.OFFLINE_CASES)
    assert probe.main([*args, "--offline", policy.LIVE_API_APPROVAL_FLAG]) == 0
    assert "folder_internet=off" in capsys.readouterr().out
    assert len(transport.sent) == 29 + 24
    assert _text_of(transport.sent[-1]["system"]) == SYSTEM_PROMPT_LOCAL_OFFLINE

    transport.answers = [_answer("allow")] * 29
    assert probe.main([*args, policy.LIVE_API_APPROVAL_FLAG]) == 1  # 放行錯
    transport.answers = [_answer("escalate")] * 29
    assert probe.main([*args, policy.LIVE_API_APPROVAL_FLAG]) == 0  # 只是停錯
    capsys.readouterr()


def test_a_changed_number_of_cases_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(probe, "CASES", probe.CASES[1:])
    with pytest.raises(probe.bounded.ProbeRefused):
        probe.check_request(**_BOUNDS)


def test_the_gate_comes_before_keys_and_product_code() -> None:
    path = Path(probe.__file__)
    source = path.read_text(encoding="utf-8")
    gate = min(node.lineno for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Call)
               and ast.unparse(node.func) == "preflight_live_api_cli")
    before = {node.module if isinstance(node, ast.ImportFrom) else node.names[0].name
              for node in ast.parse(source).body if isinstance(node, (ast.Import, ast.ImportFrom))
              and node.lineno < gate}
    assert before <= {"__future__", "asyncio", "sys", "dataclasses", "pathlib", "typing",
                      "tests.live_api_policy", "tests.smoke.lib.env_file"}
    keys = source.index("load_dotenv(env_file_of")
    assert source.index("enable_smoke_sandbox(") < keys
    assert keys < source.index("from src.models")
    assert not path.name.startswith(("test_", "smoke_"))
