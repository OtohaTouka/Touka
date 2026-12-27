"""「在場」降級（ADR-0366）不影響的、與互審的接線.

降級只換權限點：這一輪結束了沒（``own_turn_over``）、等著的提問、已跳出的 MCP 表單都照舊；
降級後新的 MCP 表單不綁出口、直接 decline。互審（``request_review``）每條驗證指令重算在場與模式，
這裡走真的 ``mission_tools`` 釘住接線。全部沙盒：串流緩衝是行程內的，MCP 是假的，看板在測試自己
的 data 根，審查員與指令政策換成記錄器。
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from mcp import types
from memory_server.models.mission import TaskStatus
from memory_server.services.mission_manager import MissionManager
from src.models.identity import AgentIdentity
from src.models.policy import PolicyDecision
from src.protocols.mcp.canonical import McpCompleteOutcome
from src.protocols.mcp.interaction import InProcessMcpInteractionBroker, _current_sink
from src.protocols.mcp.sdk_adapter import UNKNOWN_PROTOCOL_VERSION
from src.routers import ask_user as ask_user_router
from src.services.approval_service import approval_service
from src.services.ask_user_store import _reset_ask_user_store
from src.services.auto_reviewer import ReviewOutcome
from src.services.isolation.status import LevelDecision
from src.services.parent_turn import own_turn_over
from src.services.permission_service import permission_service
from src.services.review import evidence, review_loop
from src.services.review.budget import _reset_review_ledger
from src.services.stream_buffer_service import stream_buffer_service
from src.services.tool_executor import ToolExecutor
from src.tools import mission_tools as mt
from src.tools.builtin.interaction import ask_user
from src.utils.presence import TURN_PRESENCE, TURN_STREAM_ID, turn_lapsed
from src.utils.time_utils import get_current_epoch

from tests.support.hook_wiring import SOUL, WAIT_S, cards, executor_with, run_tool
from tests.support.presence import fresh, lapse
from tests.support.session_db import empty_session_db as empty_session_db

pytestmark = pytest.mark.usefixtures("empty_session_db")

_OWNER = AgentIdentity.for_role(agent_id="owner-1", role="Owner", is_human=True)
_SESSION = "s-lapse-unaffected"
_HOUR_AGO = 3600


@pytest.fixture(autouse=True)
def _clean():
    approval_service.reset_for_test()
    _reset_ask_user_store()
    _reset_review_ledger()
    yield
    approval_service.reset_for_test()
    _reset_ask_user_store()
    _reset_review_ledger()
    stream_buffer_service._streams.pop(_SESSION, None)


async def _turn(clock: Any) -> dict[str, Any]:
    """有人在場的聊天那一輪：真的在跑的回覆串流掛著 ``clock``。"""
    entry = await stream_buffer_service.create(_SESSION, identity=_OWNER, presence=clock)
    return {
        "resumable_stream": True,
        TURN_PRESENCE: clock,
        "session_id": _SESSION,
        TURN_STREAM_ID: entry.stream_id,
        "ui_requester": _OWNER,
        "human_principal_id": _OWNER.agent_id,
    }


# --- 這一輪結束了沒 -----------------------------------------------------------------------------


async def test_a_lapsed_turn_is_over_when_its_stream_ends_and_not_before():
    ctx = await _turn(fresh(idle=_HOUR_AGO))
    assert own_turn_over(ctx) is False  # 降級不等於結束
    await stream_buffer_service.finish(_SESSION, stream_id=ctx[TURN_STREAM_ID])
    assert own_turn_over(ctx) is True  # 結束了照樣認得（看的是有人在場的那一輪，不看降級）


# --- 等著的提問 ---------------------------------------------------------------------------------


async def test_a_waiting_question_is_not_withdrawn_and_its_answer_brings_the_turn_back(
    monkeypatch,
):
    monkeypatch.setattr(ask_user_router, "human_spoke", AsyncMock())
    clock = fresh()
    ctx = await _turn(clock)
    asked: dict[str, str] = {}
    shown = asyncio.Event()

    async def _emit(event: dict[str, Any]) -> None:
        asked["token"] = event["id"]
        shown.set()

    question = {"question": "要部署到哪裡？", "options": ["正式環境", "測試環境"]}
    waiting = asyncio.create_task(
        ask_user(questions=[question], _emit_event=_emit, _ctx=ctx, _timeout=WAIT_S)
    )
    await asyncio.wait_for(shown.wait(), WAIT_S)
    lapse(clock)
    assert turn_lapsed(ctx, get_current_epoch())
    await asyncio.sleep(0.05)
    assert not waiting.done()  # 降級不收回提問
    request = ask_user_router.AskUserAnswerRequest(answers=[["測試環境"]])
    answer = await ask_user_router.submit_answer(asked["token"], request, _identity=_OWNER)
    assert answer.status == "delivered"
    assert json.loads(await asyncio.wait_for(waiting, WAIT_S))[0]["answer"] == ["測試環境"]
    assert not turn_lapsed(ctx, get_current_epoch())  # 回答就恢復


@pytest.mark.parametrize("mode", ["Manual", "Auto", "YOLO"])
async def test_a_question_can_still_be_asked_after_the_hour(monkeypatch, mode):
    """降級後還能發問（經執行器、照正式的政策）：Manual 也不用按卡，你一回答就恢復。"""
    monkeypatch.setattr(ask_user_router, "human_spoke", AsyncMock())
    ctx = {**await _turn(fresh(idle=_HOUR_AGO)), "identity": SOUL, "auth_level": mode}
    executor = executor_with(monkeypatch, {"ask_user": ask_user})
    queue: asyncio.Queue = asyncio.Queue()
    args = {"questions": [{"question": "要部署到哪裡？", "options": ["正式環境", "測試環境"]}]}
    asking = asyncio.create_task(executor.execute_to_queue("ask_user", args, "req-q", ctx, queue))
    events: list[dict[str, Any]] = []
    async with asyncio.timeout(WAIT_S):
        while not events or events[-1].get("type") != "ask_user_request":
            events.append(await queue.get() or {})
            assert not asking.done(), asking.result()
        request = ask_user_router.AskUserAnswerRequest(answers=[["測試環境"]])
        await ask_user_router.submit_answer(events[-1]["id"], request, _identity=_OWNER)
        assert "測試環境" in await asking
    assert cards(events) == []
    assert not turn_lapsed(ctx, get_current_epoch())


# --- MCP 表單 -----------------------------------------------------------------------------------


def _form() -> types.ElicitRequest:
    return types.ElicitRequest(
        params=types.ElicitRequestFormParams(
            message="Choose a value",
            requestedSchema={"type": "object", "properties": {"answer": {"type": "string"}}},
        )
    )


class _FormMcp:
    """假的 MCP：工具執行中跳一張表單（經真的 broker）；``on_form`` 在表單登記之後執行。"""

    def __init__(self) -> None:
        self.registry = SimpleNamespace(
            get_server=lambda _name: SimpleNamespace(vault_jail_arg=None)
        )
        self.sinks: list[Any] = []
        self.answers: list[str] = []

    def resolve_tool(self, name: str) -> tuple[str, str]:
        return "srv", name

    async def call_tool_on_server(self, _sid, _tool, _args, *, request_context):
        self.sinks.append(_current_sink.get())
        broker = InProcessMcpInteractionBroker(approval_service)
        binding = SimpleNamespace(request_context=request_context)
        self.answers.append((await broker.respond("q", _form(), binding)).action)
        return McpCompleteOutcome(
            source_protocol_version=UNKNOWN_PROTOCOL_VERSION,
            content=[{"type": "text", "text": "ok"}],
        )


@pytest.fixture
def form_executor(monkeypatch) -> tuple[ToolExecutor, _FormMcp]:
    monkeypatch.setattr(
        permission_service, "evaluate_policy", lambda _c: PolicyDecision(effect="ALLOW", reason="t")
    )
    monkeypatch.setattr(permission_service, "is_mcp_tool_allowed", lambda *_a: True)
    mcp = _FormMcp()
    return ToolExecutor(mcp, {}, {}, enforce_advertised=False), mcp


async def test_after_the_hour_an_mcp_form_is_not_bound_and_is_declined(form_executor):
    executor, mcp = form_executor
    await run_tool(executor, "probe_tool", {}, extra={TURN_PRESENCE: fresh(idle=_HOUR_AGO)})
    assert mcp.sinks == [None]
    assert mcp.answers == ["decline"]
    assert approval_service.pending_count() == 0


async def test_an_mcp_form_already_shown_is_not_withdrawn(form_executor):
    """已知限制：降級前已跳出的表單不收回，之後按了照樣算."""
    executor, mcp = form_executor
    clock = fresh()
    calling = asyncio.create_task(
        run_tool(executor, "probe_tool", {}, extra={TURN_PRESENCE: clock})
    )
    async with asyncio.timeout(WAIT_S):
        while not approval_service._pending:
            await asyncio.sleep(0.005)
    (form_id,) = approval_service._pending
    lapse(clock)
    await asyncio.sleep(0.05)
    assert approval_service._pending[form_id].decision is None
    await approval_service.resolve(
        form_id, decision="accepted", response_payload={"answer": "x"}, resolver="tester"
    )
    await asyncio.wait_for(calling, WAIT_S)
    assert mcp.sinks[0] is not None and mcp.answers == ["accept"]


# --- 互審：request_review 的接線 ----------------------------------------------------------------


@pytest.fixture
def board(zone_data_root) -> AgentIdentity:
    """測試自己的 data 根（ADR-0293）裡的一個看板身分。"""
    return AgentIdentity.for_role(agent_id="PresenceReview", role="Owner")


async def _board_with(identity: AgentIdentity, cmd: str) -> None:
    manager = MissionManager()
    await manager.initialize_mission(
        identity=identity,
        goal="驗證",
        initial_tasks=[
            {"id": "t1", "description": "跑", "review_required": True, "verification_cmd": cmd}
        ],
    )
    await manager.update_task(identity=identity, task_id="t1", status=TaskStatus.DOING)


async def _emit(_event: dict[str, Any]) -> None:
    return None


async def _request_review(identity: AgentIdentity, ctx: dict[str, Any]) -> str:
    return str(
        await mt.mission_tools(
            action="request_review",
            task_id="t1",
            identity=identity,
            auth_level="YOLO",
            _ctx=ctx,
            _interactive=True,
            _emit_event=_emit,
            _call_id="call-r1",
        )
    )


async def test_request_review_hands_the_review_a_live_presence_and_mode(monkeypatch, board):
    """``still_attended``、``mode`` 與審查員每次重算：降級後審查員拿到沒人在場、YOLO 變 Auto."""
    await _board_with(board, "pytest -q")
    clock = fresh()
    seen: dict[str, Any] = {"present": []}

    async def _review(_identity: Any, request: Any) -> ReviewOutcome:
        seen["present"].append(request.human_present)
        return ReviewOutcome("escalate", "not sure", "model")

    async def _round(**kwargs: Any) -> Any:
        seen["before"] = (kwargs["still_attended"](), kwargs["mode"]())
        await kwargs["reviewer"]("pytest -q")
        lapse(clock)
        seen["after"] = (kwargs["still_attended"](), kwargs["mode"]())
        await kwargs["reviewer"]("pytest -q")
        return SimpleNamespace(
            human_gate=False, review_status="APPROVED", note="", evidence_digest="d"
        )

    monkeypatch.setattr(mt.auto_reviewer, "review", _review)
    monkeypatch.setattr(review_loop, "run_review_round", _round)
    await _request_review(board, {"resumable_stream": True, TURN_PRESENCE: clock})
    assert seen["before"] == (True, "YOLO")
    assert seen["after"] == (False, "Auto")
    assert seen["present"] == [True, False]


@pytest.mark.parametrize(
    ("idle", "expected"), [(0, ("executor", "YOLO")), (_HOUR_AGO, ("none", "Auto"))]
)
async def test_request_review_checks_each_command_with_the_presence_and_mode_of_now(
    monkeypatch, board, idle, expected
):
    """真的 ``run_review_round``：驗證指令的政策閘看當下的在場與模式（降級後 YOLO 不直接放行）."""
    await _board_with(board, "pytest -q")
    seen: list[tuple[str, str]] = []

    async def _decision(_identity, _root, *, attended):
        return LevelDecision("executor" if attended else "none")

    def _classify(_cmd, _identity, level, *, isolation):
        seen.append((isolation, level))
        return "DENY"  # 不跑任何東西

    monkeypatch.setattr(evidence, "command_decision", _decision)
    monkeypatch.setattr(evidence.permission_service, "classify_command", _classify)
    await _request_review(board, {"resumable_stream": True, TURN_PRESENCE: fresh(idle=idle)})
    assert seen == [expected]
