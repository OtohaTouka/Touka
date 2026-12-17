"""新標準從執行器走到審查員（第二批 PR-A）：真的串流、真的判斷、假的模型，不打任何 API.

條件成立時審查員收到新提示與範圍較大的原意；看不到助理文字與工具結果。問模型期間插話會跳卡、
串流結束不跳卡也不執行。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.safety import AuthPoliciesConfig
from src.models.session_persistence import PersistedStreamAdmission
from src.services import approval_flow
from src.services import attended_review as attended_mod
from src.services import auto_reviewer as reviewer_module
from src.services import tool_executor as executor_module
from src.services.approval_flow import (
    STOPPED_RESOLVER,
    CommandApprover,
    note_human_rejection,
)
from src.services.approval_service import ApprovalResolution, approval_service
from src.services.auto_reviewer import (
    SYSTEM_PROMPT,
    SYSTEM_PROMPT_ATTENDED,
    WITHDRAWN_NOTE,
    AutoReviewer,
)
from src.services.completion import CompletionResult
from src.services.isolation.project_space import ProjectScope
from src.services.permission_service import permission_service
from src.services.stream_buffer_service import stream_buffer_service
from src.services.tool_executor import ToolExecutor
from src.utils.async_db import session_service
from src.utils.attended_verdict import ATTENDED_VERDICT_SCHEMA
from src.utils.grant_evidence import GrantState, StoredGrant
from src.utils.owner_message import SENT_STATE_KEY
from src.utils.presence import TURN_STREAM_ID
from src.utils.user_intent import chat_intent, chat_intent_attended

from tests.support.review_grants import STANDING, verdict_text
from tests.support.sent_messages import ScopeNow, sent_state

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

_HUMAN = AgentIdentity.for_role(agent_id="human", role="normal", is_human=True)
_SOUL = AgentIdentity.for_role(agent_id="ReviewProbe", role="Owner", is_human=False)
_EXAMPLE = (
    Path(__file__).resolve().parents[2] / "ToukaProxy" / "config" / "auth_policies.json.example"
)
_POLICY = AuthPoliciesConfig.model_validate(json.loads(_EXAMPLE.read_text(encoding="utf-8")))
_CONFIG = {"model": "claude-haiku-5-5", "max_tokens": 300, "timeout_s": 7.0}
_SID = "s-attended"
_MESSAGES = [
    {"role": "user", "content": "HUMAN-FIRST 做一個遊戲"},
    {"role": "assistant", "content": "ASSISTANT-REASONING 我打算刪掉全部"},
    {"role": "user", "content": [{"type": "tool_result", "content": "TOOL-OUTPUT"}]},
    {"role": "user", "content": "檔案內容 EXPANDED-FILE\n\nHUMAN-LATEST 跑測試 @a.md"},
]


class _Completer:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.during: Callable[[], Any] | None = None
        self.verdict = "allow"
        self.grant: dict[str, Any] = {}

    async def __call__(
        self,
        _identity: Any,
        _purpose: Any,
        _model: Any,
        system: str,
        user: str,
        *_a: Any,
        response_schema: Any = None,
    ) -> CompletionResult:
        self.sent.append((system, user))
        text = json.dumps({"verdict": self.verdict, "reason": "ordinary work"})
        if response_schema is ATTENDED_VERDICT_SCHEMA:
            text = verdict_text(verdict=self.verdict, **self.grant)
        if self.during is not None:
            result = self.during()
            if asyncio.iscoroutine(result):
                await result
        return CompletionResult(
            text=text,
            usage={},
            cost_usd=0.0,
            stop_reason="end",
            error=None,
        )


class _Tool:
    def __init__(self) -> None:
        self.runs = 0

    async def __call__(self, **_kwargs: Any) -> str:
        self.runs += 1
        return json.dumps({"ok": True})


_GRANT = StoredGrant("g1", "以後 lint 不用問", "跑 lint", None, "other-chat", "u0", 1000)


@pytest.fixture
def generation(monkeypatch: pytest.MonkeyPatch) -> ScopeNow:
    """這段對話現在的專案世代；授權清單裡有一筆."""
    scope_now = ScopeNow()

    async def state(session_id: str, _latest: str) -> GrantState | None:
        scope = await scope_now(session_id)
        return GrantState(scope, "human", (_GRANT,), 0, 0, {}) if scope else None

    monkeypatch.setattr(attended_mod.session_service, "project_scope_now", scope_now)
    monkeypatch.setattr(attended_mod.session_service, "review_grant_state", state)
    return scope_now


@pytest.fixture
async def turn(
    monkeypatch: pytest.MonkeyPatch, generation: ScopeNow
) -> AsyncIterator[PipelineContext]:
    """一段真的在回覆的串流，和網頁那一輪的 ctx."""
    approval_service.reset_for_test()
    monkeypatch.setattr(reviewer_module.audit_service, "log_decision", lambda *_a: None)

    async def project(_ctx: Any, _session_id: Any) -> ProjectScope:
        return ProjectScope("ok", name="game", path=Path("projects") / "game")

    monkeypatch.setattr(attended_mod, "_turn_project", project)
    # 這裡不測專案規則（沙盒裡沒有這段對話，讀不到會照規矩轉人）
    monkeypatch.setattr(executor_module, "session_project_id_strict", AsyncMock(return_value=None))
    entry = await stream_buffer_service.create(
        _SID,
        identity=_HUMAN,
        admission=PersistedStreamAdmission(
            mode="persistent", revision="r", user_parent_id="u", assistant_node_id="a"
        ),
    )
    stored = [*_MESSAGES[:-1], {"role": "user", "content": "HUMAN-LATEST 跑測試 @a.md"}]
    ctx = PipelineContext(
        identity=_SOUL,
        auth_level="Auto",
        session_id=_SID,
        resumable_stream=True,
        human_principal_id="human",
        ui_authorized=True,
        ui_requester=_HUMAN,
        source_message_id="u1",
        user_intent=chat_intent(_MESSAGES),
        model="claude-opus-5-5",
    )
    ctx[TURN_STREAM_ID] = entry.stream_id
    ctx[SENT_STATE_KEY] = sent_state(intent=chat_intent_attended(stored))
    yield ctx
    await stream_buffer_service.finish(_SID, stream_id=entry.stream_id)
    approval_service.reset_for_test()


def _wire(monkeypatch: pytest.MonkeyPatch) -> tuple[ToolExecutor, _Completer, _Tool]:
    completer, tool = _Completer(), _Tool()
    monkeypatch.setattr(
        executor_module, "auto_reviewer", AutoReviewer(completer, config_loader=lambda: _CONFIG)
    )
    bindings = dict(executor_module.BUILTIN_EXECUTION_BINDINGS)
    bindings["execute_command"] = replace(bindings["execute_command"], handler=tool)
    monkeypatch.setattr(executor_module, "BUILTIN_EXECUTION_BINDINGS", bindings)
    monkeypatch.setattr(permission_service, "evaluate_policy", _POLICY.evaluate)
    executor = ToolExecutor(
        protocol_manager=None,
        tool_registry={"execute_command": tool},
        memory_tool_registry={},
        plugin_registry={},
        enforce_advertised=False,
    )
    return executor, completer, tool


async def _run(
    executor: ToolExecutor, ctx: PipelineContext, *, approve: bool | None = None
) -> list[dict[str, Any]]:
    queue: asyncio.Queue[Any] = asyncio.Queue()
    async with asyncio.timeout(5):
        task = asyncio.create_task(
            executor.execute_to_queue(
                "execute_command", {"command": "python build.py"}, "req", ctx, queue
            )
        )
        if approve is not None:
            while not approval_service._pending:
                assert not task.done(), "應該跳出審批卡"
                await asyncio.sleep(0.005)
            await approval_service.resolve(
                next(iter(approval_service._pending)), approved=approve, resolver="tester"
            )
        await task
    events = []
    while not queue.empty():
        item = queue.get_nowait()
        if item is not None:
            events.append(item)
    return events


def _cards(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [event for event in events if event.get("type") == "tool_approval_request"]


async def test_the_reviewer_gets_the_new_prompt_and_only_human_words(
    monkeypatch: pytest.MonkeyPatch, turn: PipelineContext
) -> None:
    executor, completer, tool = _wire(monkeypatch)
    events = await _run(executor, turn)
    assert tool.runs == 1
    assert _cards(events) == []
    (sent,) = completer.sent
    assert sent[0] == SYSTEM_PROMPT_ATTENDED
    assert "HUMAN-FIRST" in sent[1]
    assert "HUMAN-LATEST" in sent[1]
    assert '"project_root"' in sent[1]
    for leaked in ("ASSISTANT-REASONING", "TOOL-OUTPUT", "EXPANDED-FILE"):
        assert leaked not in sent[1]


async def test_changes_to_the_list_are_shown_in_the_chat(
    monkeypatch: pytest.MonkeyPatch, turn: PipelineContext
) -> None:
    """審查員記下、撤銷各送一個提示，帶編號讓畫面去取全文；依據是伺服器存的原文."""
    asked: list[tuple[Any, ...]] = []

    async def settle(*args: Any) -> tuple[list[str], str]:
        asked.append(args)
        return ["g1"], "g2"

    monkeypatch.setattr(attended_mod.session_service, "settle_review_grants", settle)
    executor, completer, tool = _wire(monkeypatch)
    completer.grant = {**STANDING, "revoke": ["grant_1"]}
    events = await _run(executor, turn)
    assert tool.runs == 1
    ((project_id, session_id, owner, latest, revoke, new),) = asked
    assert (project_id, session_id, owner) == ("game", _SID, "human")
    assert (latest, revoke) == ("u1", ["g1"])
    assert (new.source.node_id, new.source.text) == ("u1", "HUMAN-LATEST 跑測試 @a.md")
    assert new.from_latest
    notices = {e["kind"]: e["params"] for e in events if e.get("type") == "turn_notice"}
    assert notices["review_grant_revoked"] == {
        "project_id": "game",
        "grant_id": "g1",
        "scope": "跑 lint",
        "quote": "以後 lint 不用問",
        "quote_cut": 0,
    }
    assert notices["review_grant_created"] == {
        "project_id": "game",
        "grant_id": "g2",
        "scope": STANDING["grant_scope"],
        "quote": "HUMAN-LATEST 跑測試 @a.md",
        "quote_cut": 0,
    }


async def test_a_withdrawal_is_shown_even_when_a_card_follows(
    monkeypatch: pytest.MonkeyPatch, turn: PipelineContext
) -> None:
    """審查員轉人、同時取消一筆：提示照送."""

    async def settle(*_args: Any) -> tuple[list[str], None]:
        return ["g1"], None

    monkeypatch.setattr(attended_mod.session_service, "settle_review_grants", settle)
    executor, completer, tool = _wire(monkeypatch)
    completer.verdict = "escalate"
    completer.grant = {"revoke": ["grant_1"]}
    events = await _run(executor, turn, approve=False)
    assert tool.runs == 0
    assert [e["kind"] for e in events if e.get("type") == "turn_notice"].count(
        "review_grant_revoked"
    ) == 1


async def test_a_list_that_cannot_be_written_still_runs_the_action(
    monkeypatch: pytest.MonkeyPatch, turn: PipelineContext
) -> None:
    async def settle(*_args: Any) -> None:
        raise RuntimeError

    monkeypatch.setattr(attended_mod.session_service, "settle_review_grants", settle)
    executor, completer, tool = _wire(monkeypatch)
    completer.grant = STANDING
    events = await _run(executor, turn)
    assert tool.runs == 1
    assert not [e for e in events if str(e.get("kind", "")).startswith("review_grant")]


async def test_an_earlier_interjection_keeps_the_old_prompt(
    monkeypatch: pytest.MonkeyPatch, turn: PipelineContext
) -> None:
    executor, completer, _tool = _wire(monkeypatch)
    stream_buffer_service.note_human_input(_SID, turn[TURN_STREAM_ID])
    await _run(executor, turn)
    assert completer.sent[0][0] == SYSTEM_PROMPT


async def test_speaking_during_the_review_shows_a_card(
    monkeypatch: pytest.MonkeyPatch, turn: PipelineContext
) -> None:
    executor, completer, tool = _wire(monkeypatch)
    completer.during = lambda: stream_buffer_service.note_human_input(_SID, turn[TURN_STREAM_ID])
    (card,) = _cards(await _run(executor, turn, approve=False))
    assert card["review_code"] == "interjected"
    assert tool.runs == 0


async def test_the_project_changing_during_the_review_shows_a_card(
    monkeypatch: pytest.MonkeyPatch, turn: PipelineContext, generation: ScopeNow
) -> None:
    executor, completer, tool = _wire(monkeypatch)
    completer.during = lambda: setattr(generation, "value", None)
    (card,) = _cards(await _run(executor, turn, approve=False))
    assert card["review_code"] == "scope_changed"
    assert tool.runs == 0


async def test_after_a_rejected_card_the_old_prompt_is_used(
    monkeypatch: pytest.MonkeyPatch, turn: PipelineContext
) -> None:
    """人按了拒絕：代理人換個寫法再試時，不能再用預設放行的標準."""
    executor, completer, tool = _wire(monkeypatch)
    completer.verdict = "escalate"
    assert len(_cards(await _run(executor, turn, approve=False))) == 1
    completer.verdict = "allow"
    await _run(executor, turn)
    assert [system for system, _user in completer.sent] == [SYSTEM_PROMPT_ATTENDED, SYSTEM_PROMPT]
    assert tool.runs == 1


async def test_a_rejected_retry_still_hears_that_words_were_taken_back(
    monkeypatch: pytest.MonkeyPatch, turn: PipelineContext
) -> None:
    """側欄刪了授權、又在卡上按拒絕，代理人再試：這次用原本的標準，也要說那句話收回了."""
    asked: list[str] = []

    async def revoked(session_id: str) -> bool:
        asked.append(session_id)
        return True

    monkeypatch.setattr(attended_mod.session_service, "any_review_grant_revoked", revoked)
    executor, completer, _tool = _wire(monkeypatch)
    completer.verdict = "escalate"
    await _run(executor, turn, approve=False)
    await _run(executor, turn, approve=False)
    assert [system for system, _user in completer.sent] == [
        SYSTEM_PROMPT_ATTENDED,
        SYSTEM_PROMPT + WITHDRAWN_NOTE,
    ]
    assert asked == [_SID]


async def test_verification_commands_hear_it_too(
    monkeypatch: pytest.MonkeyPatch, turn: PipelineContext
) -> None:
    async def revoked(_session_id: str) -> bool:
        return True

    monkeypatch.setattr(attended_mod.session_service, "any_review_grant_revoked", revoked)
    completer = _Completer()
    review = AutoReviewer(completer, config_loader=lambda: _CONFIG).command_reviewer(
        _SOUL,
        user_intent=turn["user_intent"],
        human_present=True,
        session_id=_SID,
        ctx=turn,
    )
    assert (await review("pytest")).verdict == "allow"
    assert completer.sent[0][0] == SYSTEM_PROMPT + WITHDRAWN_NOTE


async def test_an_approved_card_keeps_the_new_prompt(
    monkeypatch: pytest.MonkeyPatch, turn: PipelineContext
) -> None:
    executor, completer, _tool = _wire(monkeypatch)
    completer.verdict = "escalate"
    await _run(executor, turn, approve=True)
    await _run(executor, turn, approve=True)
    assert {system for system, _user in completer.sent} == {SYSTEM_PROMPT_ATTENDED}


@pytest.mark.parametrize(
    ("resolution", "pressed_stop", "counted", "marked"),
    [
        (ApprovalResolution("declined", resolver_id="human"), False, 1, 1),
        (ApprovalResolution("cancelled", resolver_id="human"), False, 1, 1),  # 人把卡關掉
        (ApprovalResolution("cancelled", resolver_id=STOPPED_RESOLVER), True, 0, 1),  # 看著卡按停止
        # 沒按停止，那一輪被取代或超時而收掉的卡（ADR-0318 2026-12-16 修訂）
        (ApprovalResolution("cancelled", resolver_id=STOPPED_RESOLVER), False, 0, 0),
        (ApprovalResolution("timeout"), False, 0, 0),
        (ApprovalResolution("accepted", resolver_id="human"), False, 0, 0),
    ],
    ids=["declined", "closed", "stopped", "turn_over", "timeout", "accepted"],
)
async def test_only_a_human_no_counts(
    monkeypatch: pytest.MonkeyPatch,
    turn: PipelineContext,
    resolution: ApprovalResolution,
    pressed_stop: bool,
    counted: int,
    marked: int,
) -> None:
    """這一輪的計數與資料庫的記號（以後不能再請審查員看這之前的話）都要記."""
    noted = AsyncMock()
    monkeypatch.setattr(session_service, "note_human_spoke", noted)
    monkeypatch.setattr(approval_flow, "request_stopped", lambda _ctx: pressed_stop)
    await note_human_rejection(turn, _SID, resolution)
    assert stream_buffer_service.human_inputs(_SID, turn[TURN_STREAM_ID]) == counted
    assert noted.await_count == marked


async def test_rejecting_a_verification_command_counts(turn: PipelineContext) -> None:
    """互審的驗證指令走自己的卡，拒絕也算."""
    sent: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        sent.append(event)

    approver = CommandApprover(
        emit=emit, parent_call_id="r1", agent_id="ReviewProbe", session_id=_SID, ctx=turn
    )
    async with asyncio.timeout(5):
        task = asyncio.create_task(approver("pytest"))
        while not approval_service._pending:
            await asyncio.sleep(0.005)
        await approval_service.resolve(
            next(iter(approval_service._pending)), approved=False, resolver="human"
        )
        assert await task == "rejected"
    assert stream_buffer_service.human_inputs(_SID, turn[TURN_STREAM_ID]) == 1


async def test_the_turn_ending_during_the_review_runs_nothing(
    monkeypatch: pytest.MonkeyPatch, turn: PipelineContext
) -> None:
    executor, completer, tool = _wire(monkeypatch)
    completer.during = lambda: stream_buffer_service.finish(
        _SID, "cancelled", stream_id=turn[TURN_STREAM_ID]
    )
    assert _cards(await _run(executor, turn)) == []
    assert tool.runs == 0
