"""任務清單用哪段對話、各呼叫點都傳這段、跟著對話走（ADR-0343）.

- ``board_conversation``：對話要存在、綁的是看板擁有者、呼叫者能驅動它；對不上落到 ``""``
  （不屬於任何對話那張）。查詢出錯另丟例外：工具一律拒絕、不寫任何一張，只讀的路徑當成沒有
  清單（DEV-B 修正）。唯一的放寬是持久模式的網頁回合（換靈魂後的第一輪）。
- 工具、每輪注入、現在時間區塊、互審都用這段對話；無痕不列工具；匯出全部清單。
- 刪對話一起刪清單、換家搬過去、啟動時綁家與清孤兒（資料庫準備好之後）。

SQLite 與 data 根都在測試沙盒（``scope_db``、``zone_data_root``）；沒有模型呼叫。
"""

from __future__ import annotations

import inspect
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from memory_server.models.mission import TaskStatus
from memory_server.services.mission_manager import (
    MissionManager,
    mission_board_path,
)
from src import main as main_module
from src.adapters.schemas import AnthropicMessage, AnthropicRequest
from src.core.exceptions import ErrorCode, ToukaException
from src.main import app
from src.middleware.layers.tool import ToolLayer
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.routers import ui_sessions
from src.routers.proxy import _require_authenticated
from src.services import continuity_service as cs
from src.services import gdpr_export_service as gx
from src.services import mission_boards, mission_conversation
from src.services.mission_conversation import ConversationLookupError, board_conversation
from src.services.review import review_loop
from src.services.tool_errors import INTERNAL_ERROR
from src.tools import mission_tools as mission_tools_module
from src.tools.builtin.offered_schemas import offered_builtin_schemas
from src.tools.mission_tools import mission_tools
from src.utils import async_db
from src.utils.async_db import SessionPersistenceError
from src.utils.permission_grants import NameGrant

from tests.support.session_scope import HUMAN, A, B, seed
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from pathlib import Path

service = async_db.session_service
TASKS = [{"task_id": "t1", "description": "first"}, {"task_id": "t2", "description": "second"}]
CUSTOM = AgentIdentity.for_role("MyModel", "Owner")


def _ctx(identity: AgentIdentity, session_id: str | None, **extra: Any) -> PipelineContext:
    ctx = PipelineContext(identity=identity, session_id=session_id, request_id="req-1")
    ctx["agent_id"] = identity.agent_id
    for key, value in extra.items():
        ctx[key] = value
    return ctx


def _book(owner: str) -> dict:
    return json.loads(mission_board_path(owner).read_text(encoding="utf-8"))


async def _rebind(session_id: str, agent_id: str) -> None:
    async with async_db.get_async_db() as db:
        await db.execute(
            "UPDATE user_sessions SET agent_id = ? WHERE id = ?", (agent_id, session_id)
        )
        await db.commit()


@pytest.fixture
def boards(zone_data_root: Path, scope_db: Any) -> None:
    """清單檔與對話資料庫都在沙盒."""
    _ = (zone_data_root, scope_db)


# --------------------------------------------------------------------------- #
# 1. board_conversation：自己核對對話編號
# --------------------------------------------------------------------------- #


async def test_a_session_bound_to_the_owner_is_used(boards: None) -> None:
    await seed("chat", A)
    assert await board_conversation(_ctx(A, "chat"), A) == "chat"


@pytest.mark.parametrize(
    ("session_id", "owner", "caller"),
    [
        ("missing", A, A),  # 對話不存在
        ("chat", B, B),  # 不是這個靈魂的
        ("chat", A, B),  # 呼叫者不能驅動 A
        ("x" * 129, A, A),  # 編號格式不合
        ("bad\nid", A, A),
        (None, A, A),  # 沒有對話
        ("", A, A),
    ],
)
async def test_anything_that_does_not_match_falls_back_to_no_conversation(
    boards: None, session_id: str | None, owner: AgentIdentity, caller: AgentIdentity
) -> None:
    await seed("chat", A)
    assert await board_conversation(_ctx(caller, session_id), owner) is None


async def test_a_session_bound_to_nobody_is_not_used(boards: None) -> None:
    await seed("chat", A)
    async with async_db.get_async_db() as db:
        await db.execute("UPDATE user_sessions SET agent_id = NULL WHERE id = ?", ("chat",))
        await db.commit()
    assert await board_conversation(_ctx(A, "chat"), A) is None


async def test_a_bad_key_never_reaches_the_database(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    lookup = AsyncMock()
    monkeypatch.setattr(service, "session_binding", lookup)
    assert await board_conversation(_ctx(A, "x" * 129), A) is None
    lookup.assert_not_awaited()


async def test_a_lookup_error_is_not_taken_as_a_match(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed("chat", A)
    ctx = _ctx(A, "chat")
    real = service.session_binding
    monkeypatch.setattr(service, "session_binding", AsyncMock(side_effect=SessionPersistenceError))
    with pytest.raises(ConversationLookupError):
        await board_conversation(ctx, A)
    monkeypatch.setattr(service, "session_binding", real)  # 出錯不記進快取：好了就重查
    assert await board_conversation(ctx, A) == "chat"


async def test_a_lookup_error_writes_nothing_and_answers_an_error(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """查詢出錯不落到 "" 再寫（DEV-B 修正）：每個動作都回結構化錯誤，兩張都原樣."""
    await seed("chat", A)
    manager = MissionManager()
    await manager.initialize_mission(
        A, "in chat", [{"id": "t1", "description": "x"}], conversation="chat"
    )
    await manager.initialize_mission(A, "plain", [{"id": "t1", "description": "y"}])
    before = mission_board_path(A.agent_id).read_bytes()
    monkeypatch.setattr(service, "session_binding", AsyncMock(side_effect=SessionPersistenceError))
    ctx = _ctx(A, "chat")
    for call in (
        {"action": "update_status", "task_id": "t1", "status": "DOING"},
        {"action": "initialize", "goal": "replace", "tasks": TASKS},
        {"action": "request_review", "task_id": "t1"},
        {"action": "finalize", "verdict": "ok"},
        {"action": "get_board"},
    ):
        error = json.loads(await mission_tools(identity=A, _ctx=ctx, **call))
        assert error["error_class"] == INTERNAL_ERROR, call
        assert error["message"] == ConversationLookupError.MESSAGE, call
    assert mission_board_path(A.agent_id).read_bytes() == before


async def test_waiting_for_a_sub_agent_does_not_look_up_the_conversation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    finder = AsyncMock(side_effect=ConversationLookupError)
    monkeypatch.setattr(mission_tools_module, "board_conversation", finder)
    output = await mission_tools("await_dispatch_result", identity=A, _ctx=_ctx(A, "c1"))
    assert output == "Error: 'callback_token' is required for await_dispatch_result."
    finder.assert_not_awaited()


async def test_a_lookup_error_shows_no_board_in_the_read_paths(
    zone_data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只讀的路徑不中斷：每輪注入不拿 "" 那張充數，現在時間區塊寫讀取失敗."""
    _ = zone_data_root
    await MissionManager().initialize_mission(
        A, "GOAL-PLAIN", [{"id": "t1", "description": "x"}]
    )
    finder = AsyncMock(side_effect=ConversationLookupError)
    monkeypatch.setattr("src.middleware.layers.tool.board_conversation", finder)
    monkeypatch.setattr(cs, "board_conversation", finder)
    request = AnthropicRequest(
        model="m", messages=[AnthropicMessage(role="user", content="hi")], system="Base."
    )
    ctx = _ctx(A, None)
    with patch("src.middleware.layers.tool.permission_service", _allow_all()):
        await ToolLayer().process(request, ctx)
    assert "GOAL-PLAIN" not in request.system
    assert "read failed" in await cs._mission_line(A, 0.0, ctx)
    assert finder.await_count == 2


async def test_session_binding_reads_only_the_binding(boards: None) -> None:
    await seed("chat", A)
    binding = await service.session_binding("chat")
    assert binding is not None and binding.agent_id == A.agent_id
    assert await service.session_binding("missing") is None
    assert await service.has_any_session() is True


async def test_session_binding_errors_are_strict(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> Any:
        raise OSError

    monkeypatch.setattr(async_db, "get_async_db", broken)
    with pytest.raises(SessionPersistenceError):
        await service.session_binding("chat")
    with pytest.raises(SessionPersistenceError):
        await service.has_any_session()


async def test_heartbeat_home_channel_and_rerun_use_their_own_conversation(boards: None) -> None:
    """排程叫醒同一個檢查（不靠 SoulLayer 的 session_bound）：家、獨立頻道、從畫面重跑."""
    await seed("home_ScopeA_1a2b3c4d", A)
    channel = await service.open_channel_session("heartbeat", A, title="Pulse")
    await seed("chosen-by-ui", A)
    for session_id in ("home_ScopeA_1a2b3c4d", channel, "chosen-by-ui"):
        ctx = _ctx(A, session_id, heartbeat_run=True)
        assert await board_conversation(ctx, A) == session_id


async def test_a_custom_model_conversation_is_used_too(boards: None) -> None:
    await seed("custom-chat", CUSTOM)
    assert await board_conversation(_ctx(CUSTOM, "custom-chat", is_custom=True), CUSTOM) == (
        "custom-chat"
    )


def _persistent(identity: AgentIdentity, session_id: str, **extra: Any) -> PipelineContext:
    return _ctx(
        identity,
        session_id,
        ui_authorized=True,
        ui_persistent_turn=True,
        is_toukasoul=True,
        **extra,
    )


async def test_the_first_turn_after_switching_souls_uses_this_conversation(boards: None) -> None:
    """對話原本綁 A，這一輪持久模式由 B 執行：用這段對話 B 的那張；下一輪（已改綁 B）同一張."""
    await seed("chat", A)
    ctx = _persistent(B, "chat")
    assert await board_conversation(ctx, B) == "chat"
    output = await mission_tools("initialize", identity=B, goal="switched", tasks=TASKS, _ctx=ctx)
    assert output.startswith("✅"), output
    assert set(_book(B.agent_id)["boards"]) == {"chat"}

    await _rebind("chat", B.agent_id)
    board = await mission_tools("get_board", identity=B, _ctx=_ctx(B, "chat"))
    assert "switched" in board


@pytest.mark.parametrize(
    "ctx_extra",
    [
        {"ui_persistent_turn": False},
        {"ui_authorized": False},
        {"is_toukasoul": False},
        {"subagent_run": True},
        {"agent_id": "ScopeA"},  # 這一輪執行的不是看板擁有者
    ],
)
async def test_the_switch_rule_needs_every_condition(
    boards: None, ctx_extra: dict[str, Any]
) -> None:
    await seed("chat", A)
    ctx = _persistent(B, "chat")
    for key, value in ctx_extra.items():
        ctx[key] = value
    assert await board_conversation(ctx, B) is None


async def test_the_switch_rule_still_needs_the_conversation(boards: None) -> None:
    assert await board_conversation(_persistent(B, "never-saved"), B) is None


async def test_one_lookup_per_request_and_owner(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed("chat", A)
    calls: list[str] = []
    real = service.session_binding

    async def counting(session_id: str) -> Any:
        calls.append(session_id)
        return await real(session_id)

    monkeypatch.setattr(service, "session_binding", counting)
    ctx = _ctx(A, "chat")
    assert await board_conversation(ctx, A) == "chat"
    assert await board_conversation(ctx, A) == "chat"
    assert len(calls) == 1
    # 同一份 ctx 換了請求（排程每個脈衝）也重查
    ctx["request_id"] = "req-2"
    assert await board_conversation(ctx, A) == "chat"
    assert len(calls) == 2
    # 換了擁有者（子代理的 ctx 由父代理衍生）不沿用
    assert await board_conversation(ctx, B) is None
    assert len(calls) == 3


# --------------------------------------------------------------------------- #
# 2. 各呼叫點都傳這段對話
# --------------------------------------------------------------------------- #


async def test_a_new_web_conversation_keeps_its_board_into_the_second_turn(boards: None) -> None:
    await seed("session-1764570000000", A)
    first = _ctx(A, "session-1764570000000")
    assert (
        await mission_tools("initialize", identity=A, goal="web goal", tasks=TASKS, _ctx=first)
    ).startswith("✅")
    second = _ctx(A, "session-1764570000000")
    second["request_id"] = "req-2"
    assert "web goal" in await mission_tools("get_board", identity=A, _ctx=second)
    assert set(_book(A.agent_id)["boards"]) == {"session-1764570000000"}


async def test_every_tool_action_uses_the_conversation(
    zone_data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = zone_data_root
    finder = AsyncMock(return_value="c1")
    monkeypatch.setattr(mission_tools_module, "board_conversation", finder)
    ctx = _ctx(A, "c1")

    assert (
        await mission_tools("initialize", identity=A, goal="g", tasks=TASKS, _ctx=ctx)
    ).startswith("✅")
    finder.assert_awaited_with(ctx, A)
    for task_id in ("t1", "t2"):
        for status in ("DOING", "DONE"):
            output = await mission_tools(
                "update_status", identity=A, task_id=task_id, status=status, _ctx=ctx
            )
            assert output.startswith("✅"), output
    assert "## 📋 Mission: g" in await mission_tools("get_board", identity=A, _ctx=ctx)
    assert "Finalize" in await mission_tools("finalize", identity=A, _ctx=ctx)
    assert (await mission_tools("finalize", identity=A, verdict="ok", _ctx=ctx)).startswith("✅")

    board = _book(A.agent_id)["boards"]
    assert set(board) == {"c1"}
    assert board["c1"]["final_verdict"] == "ok"
    assert [t["status"] for t in board["c1"]["tasks"]] == ["DONE", "DONE"]
    # 另一段對話看不到
    finder.return_value = "c2"
    assert "No active mission" in await mission_tools("get_board", identity=A, _ctx=ctx)


async def test_request_review_reads_and_records_with_one_target_and_conversation(
    zone_data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = zone_data_root
    monkeypatch.setattr(mission_tools_module, "board_conversation", AsyncMock(return_value="c1"))
    monkeypatch.setattr(mission_tools_module, "session_project_root", AsyncMock(return_value=None))
    outcome = review_loop.ReviewOutcome("REVISING", None, "digest", "note")
    runner = AsyncMock(return_value=outcome)
    monkeypatch.setattr(review_loop, "run_review_round", runner)
    ctx = _ctx(A, "c1")
    await mission_tools("initialize", identity=A, goal="g", tasks=TASKS, _ctx=ctx)

    output = await mission_tools("request_review", identity=A, task_id="t1", _ctx=ctx)
    assert "REVISING" in output
    kwargs = runner.await_args.kwargs
    assert kwargs["conversation"] == "c1"
    assert kwargs["target_agent_id"] is None


async def test_the_review_round_reads_and_writes_the_same_board() -> None:
    """互審：讀和寫用同一組「目標＋對話」（帶 DispatchAgent 時兩邊都是同一個目標）."""
    task = SimpleNamespace(id="t1")
    fresh = SimpleNamespace(id="t1", review_locked=False, evidence_digest=None)
    manager = MagicMock()
    manager.get_current_mission = AsyncMock(
        return_value=SimpleNamespace(tasks=[fresh], metadata={})
    )
    manager.record_review = AsyncMock()
    outcome = await review_loop.run_review_round(
        task=task,
        goal="g",
        producer_claims="",
        artifact_root=MagicMock(),
        parent_identity=A,
        mission_id="m",
        manager=manager,
        completer=None,
        critic_model=None,
        producer_model=None,
        review_depth=99,  # 深度超出：只記一筆就結束
        target_agent_id="DispatchAgent",
        conversation="c1",
    )
    assert outcome.review_status == "BLOCKED_FOR_HUMAN"
    get_call = manager.get_current_mission.await_args
    assert get_call.args == (A, "DispatchAgent")
    assert get_call.kwargs == {"conversation": "c1"}
    record = manager.record_review.await_args.kwargs
    assert (record["target_agent_id"], record["conversation"]) == ("DispatchAgent", "c1")


async def test_a_real_review_round_records_on_this_conversations_board(
    zone_data_root: Path,
) -> None:
    _ = zone_data_root
    manager = MissionManager()
    await manager.initialize_mission(
        A, "g", [{"id": "t1", "description": "x"}], conversation="c1"
    )
    outcome = await review_loop.run_review_round(
        task=SimpleNamespace(id="t1"),
        goal="g",
        producer_claims="",
        artifact_root=MagicMock(),
        parent_identity=A,
        mission_id="m",
        manager=manager,
        completer=None,
        critic_model=None,
        producer_model=None,
        review_depth=99,  # 深度超出：只記一筆就結束
        conversation="c1",
    )
    assert outcome.review_status == "BLOCKED_FOR_HUMAN"
    board = _book(A.agent_id)["boards"]
    assert set(board) == {"c1"}
    assert board["c1"]["tasks"][0]["review_status"] == "BLOCKED_FOR_HUMAN"


def _allow_all() -> MagicMock:
    perm = MagicMock()
    perm.get_allowed_tools.return_value = NameGrant.from_lists(["*"])
    perm.is_tool_allowed.side_effect = lambda name, grant: grant.allows(name)
    perm.is_mcp_server_allowed.return_value = True
    perm.evaluate_policy.return_value = MagicMock(effect="ALLOW", reason=None)
    return perm


async def test_each_turn_injects_only_this_conversations_board(
    zone_data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = zone_data_root
    manager = MissionManager()
    await manager.initialize_mission(
        A, "GOAL-HERE", [{"id": "t1", "description": "x"}], conversation="c1"
    )
    await manager.initialize_mission(
        A, "GOAL-ELSEWHERE", [{"id": "t1", "description": "y"}], conversation="c2"
    )
    finder = AsyncMock(return_value="c1")
    monkeypatch.setattr("src.middleware.layers.tool.board_conversation", finder)
    request = AnthropicRequest(
        model="m", messages=[AnthropicMessage(role="user", content="hi")], system="Base."
    )
    ctx = _ctx(A, None)  # 對話由替身決定；不碰資料庫
    with patch("src.middleware.layers.tool.permission_service", _allow_all()):
        await ToolLayer().process(request, ctx)
    assert "GOAL-HERE" in request.system
    assert "GOAL-ELSEWHERE" not in request.system
    finder.assert_awaited_with(ctx, A)


async def test_the_now_block_reads_this_conversations_board(
    zone_data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = zone_data_root
    manager = MissionManager()
    await manager.initialize_mission(
        A, "g", [{"id": "here", "description": "x"}], conversation="c1"
    )
    await manager.update_task(A, "here", TaskStatus.DOING, conversation="c1")
    await manager.initialize_mission(
        A, "g", [{"id": "there", "description": "y"}], conversation="c2"
    )
    await manager.update_task(A, "there", TaskStatus.DOING, conversation="c2")
    finder = AsyncMock(return_value="c1")
    monkeypatch.setattr(cs, "board_conversation", finder)
    ctx = _ctx(A, "c1")
    line = await cs._mission_line(A, 0.0, ctx)
    assert "here" in line and "there" not in line
    finder.assert_awaited_with(ctx, A)
    finder.return_value = None
    assert cs.NO_ACTIVE_MISSION in await cs._mission_line(A, 0.0, ctx)


async def test_inject_continuity_passes_the_request_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    build = AsyncMock(return_value="<continuity></continuity>")
    monkeypatch.setattr(cs, "build_continuity_block", build)
    request = AnthropicRequest(model="m", messages=[AnthropicMessage(role="user", content="hi")])
    ctx = _ctx(A, "c1")
    await cs.inject_continuity(request, ctx, A)
    assert build.await_args.kwargs["mission_ctx"] is ctx


@pytest.mark.parametrize(
    ("flags", "looked_up"), [({"incognito": True}, False), ({"sns": True}, False), ({}, True)]
)
async def test_the_now_block_looks_up_the_conversation_only_to_read_a_board(
    boards: None, monkeypatch: pytest.MonkeyPatch, flags: dict[str, bool], looked_up: bool
) -> None:
    """無痕與 SNS 回合不讀清單，也就不查對話（兩位審查員的 L5）."""
    finder = AsyncMock(return_value=None)
    monkeypatch.setattr(cs, "board_conversation", finder)
    await cs.build_continuity_block(
        soul=A, session_id=None, identity=A, mission_ctx=_ctx(A, None),
        **{"incognito": False, **flags},
    )
    assert finder.await_count == (1 if looked_up else 0)


# --------------------------------------------------------------------------- #
# 3. 無痕不提供任務清單
# --------------------------------------------------------------------------- #


def _names(schemas: list[dict[str, Any]]) -> set[str]:
    return {schema["function"]["name"] for schema in schemas}


@pytest.mark.parametrize(
    ("ctx_incognito", "request_incognito"), [(True, False), (False, True), (True, True)]
)
def test_incognito_lists_no_task_list_tool(ctx_incognito: bool, request_incognito: bool) -> None:
    ctx = PipelineContext(incognito=ctx_incognito)
    request = SimpleNamespace(model="m", incognito=request_incognito, ui_persistence=None)
    names = _names(offered_builtin_schemas(ctx, request))
    assert "mission_tools" not in names
    assert "read" in names


def test_a_normal_conversation_still_lists_the_task_list_tool() -> None:
    request = SimpleNamespace(model="m", incognito=False, ui_persistence=None)
    assert "mission_tools" in _names(offered_builtin_schemas(PipelineContext(), request))


def test_an_incognito_admission_counts_as_incognito() -> None:
    request = SimpleNamespace(
        model="m", incognito=False, ui_persistence=SimpleNamespace(mode="incognito")
    )
    assert "mission_tools" not in _names(offered_builtin_schemas(PipelineContext(), request))


# --------------------------------------------------------------------------- #
# 4. 匯出全部清單、舊讀取入口
# --------------------------------------------------------------------------- #


async def test_the_export_has_every_board_and_skips_an_unreadable_file(
    zone_data_root: Path,
) -> None:
    _ = zone_data_root
    manager = MissionManager()
    await manager.initialize_mission(A, "plain", [], conversation=None)
    await manager.initialize_mission(A, "in chat", [], conversation="c1")
    entries: dict[str, str] = {}
    state: dict[str, Any] = {"skipped": []}
    await gx._add_agent_board(A, entries, state)
    exported = json.loads(entries[f"agents/{A.agent_id}/mission_boards.json"])
    assert {key: board["goal"] for key, board in exported.items()} == {"": "plain", "c1": "in chat"}

    mission_board_path(B.agent_id).write_text("{not json", encoding="utf-8")
    await gx._add_agent_board(B, entries, state)
    assert f"agents/{B.agent_id}/mission_boards.json" not in entries
    assert state["skipped"] == [{"agent": B.agent_id, "reason": "mission_board_unavailable"}]


def test_the_old_board_endpoint_answers_404_for_an_unreadable_file(zone_data_root: Path) -> None:
    alice = AgentIdentity.for_role(agent_id="Alice", role="Owner")
    path = mission_board_path("Alice")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    _ = zone_data_root
    app.dependency_overrides[_require_authenticated] = lambda: alice
    try:
        resp = TestClient(app, raise_server_exceptions=False).get("/v1/ui/mission")
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 404, resp.text


# --------------------------------------------------------------------------- #
# 5. 跟著對話走：刪除、換家
# --------------------------------------------------------------------------- #


async def test_deleting_a_conversation_deletes_its_board(boards: None) -> None:
    await seed("gone", A)
    await seed("kept", A)
    manager = MissionManager()
    await manager.initialize_mission(A, "g", [], conversation="gone")
    await manager.initialize_mission(A, "g", [], conversation="kept")
    current = await service.read_persistence_snapshot("gone", HUMAN)
    result = await ui_sessions.delete_session("gone", current.revision, HUMAN)
    assert result["status"] == "success"
    assert set(_book(A.agent_id)["boards"]) == {"kept"}


async def test_a_board_failure_does_not_stop_the_delete(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed("gone", A)
    monkeypatch.setattr(
        MissionManager, "delete_conversation_board", AsyncMock(side_effect=OSError("disk"))
    )
    current = await service.read_persistence_snapshot("gone", HUMAN)
    result = await ui_sessions.delete_session("gone", current.revision, HUMAN)
    assert result["status"] == "success"
    assert await service.session_binding("gone") is None


async def _set_home(session_id: str) -> dict[str, Any]:
    request = ui_sessions.SetHomeRequest(session_id=session_id, agent_id=A, is_home=True)
    return await ui_sessions.set_home_session(request, identity=HUMAN)


async def test_changing_home_carries_an_open_board(boards: None) -> None:
    await seed("old-home", A)
    await seed("new-home", A)
    assert (await _set_home("old-home"))["status"] == "success"
    await MissionManager().initialize_mission(
        A, "carry", [{"id": "t1", "description": "x"}], conversation="old-home"
    )
    assert (await _set_home("new-home"))["status"] == "success"
    assert set(_book(A.agent_id)["boards"]) == {"new-home"}


async def test_a_finished_board_stays_at_the_old_home(boards: None) -> None:
    await seed("old-home", A)
    await seed("new-home", A)
    await _set_home("old-home")
    manager = MissionManager()
    await manager.initialize_mission(
        A, "done", [{"id": "t1", "description": "x"}], conversation="old-home"
    )
    await manager.update_task(A, "t1", TaskStatus.DOING, conversation="old-home")
    await manager.update_task(A, "t1", TaskStatus.DONE, conversation="old-home")
    await _set_home("new-home")
    assert set(_book(A.agent_id)["boards"]) == {"old-home"}


async def test_a_board_failure_does_not_stop_setting_home(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed("old-home", A)
    await seed("new-home", A)
    await _set_home("old-home")
    monkeypatch.setattr(
        MissionManager, "move_conversation_board", AsyncMock(side_effect=OSError("disk"))
    )
    assert (await _set_home("new-home"))["session_id"] == "new-home"


# --------------------------------------------------------------------------- #
# 6. 啟動：資料庫準備好之後綁家、清孤兒
# --------------------------------------------------------------------------- #


def test_preparing_boards_runs_after_the_database_is_ready() -> None:
    source = inspect.getsource(main_module._lifespan_runtime)
    prepare = source.index("await prepare_conversation_boards()")
    assert source.index("await init_db_async()") < prepare
    assert source.index("await session_service.recover_pending_restore()") < prepare
    assert source.index("await import_legacy_boards()") < prepare


def _only_souls(monkeypatch: pytest.MonkeyPatch, souls: list[str]) -> None:
    monkeypatch.setattr(mission_boards, "_soul_ids", lambda: list(souls))
    for name in ("_custom_names", "_system_ids", "_registry_ids"):
        monkeypatch.setattr(mission_boards, name, list)
    monkeypatch.setattr(mission_boards, "_human_ids", set)


async def _plain_board(identity: AgentIdentity, goal: str = "legacy") -> None:
    await MissionManager().initialize_mission(identity, goal, [{"id": "t1", "description": "x"}])


async def test_old_boards_go_to_the_home_once(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _only_souls(monkeypatch, ["ScopeA", "ScopeB"])
    await seed("home-a", A)
    assert await service.set_home("home-a", A, True)
    await _plain_board(A)
    await _plain_board(B)  # 沒有家：留在 ""
    manager = MissionManager()
    manager.mark_legacy_import_done()

    await mission_boards.prepare_conversation_boards()
    assert set(_book("ScopeA")["boards"]) == {"home-a"}
    assert set(_book("ScopeB")["boards"]) == {""}
    assert manager.home_binding_done()

    await manager.delete_conversation_board(A, "home-a")  # 家那張沒了：再綁的話搬得動
    await _plain_board(A, "api call later")  # 之後 API 建的 "" 不再被搬
    await mission_boards.prepare_conversation_boards()
    assert set(_book("ScopeA")["boards"]) == {""}


async def test_binding_waits_for_the_old_boards_to_move(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _only_souls(monkeypatch, ["ScopeA"])
    await seed("home-a", A)
    assert await service.set_home("home-a", A, True)
    await _plain_board(A)
    await mission_boards.bind_legacy_boards_to_home()
    assert set(_book("ScopeA")["boards"]) == {""}
    assert not MissionManager().home_binding_done()


async def test_an_incomplete_listing_or_a_home_lookup_error_leaves_no_marker(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = MissionManager()
    manager.mark_legacy_import_done()

    def unlistable() -> list[str]:
        raise OSError

    monkeypatch.setattr(mission_boards, "_soul_ids", unlistable)
    await mission_boards.bind_legacy_boards_to_home()
    assert not manager.home_binding_done()

    _only_souls(monkeypatch, ["ScopeA"])
    monkeypatch.setattr(
        service, "read_home_snapshot", AsyncMock(side_effect=SessionPersistenceError)
    )
    await mission_boards.bind_legacy_boards_to_home()
    assert not manager.home_binding_done()


async def test_a_contradictory_home_is_skipped_but_the_marker_is_written(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _only_souls(monkeypatch, ["ScopeA"])
    await _plain_board(A)
    manager = MissionManager()
    manager.mark_legacy_import_done()
    monkeypatch.setattr(
        service,
        "read_home_snapshot",
        AsyncMock(side_effect=ToukaException(ErrorCode.SESSION_SCOPE_MISMATCH)),
    )
    await mission_boards.bind_legacy_boards_to_home()
    assert set(_book("ScopeA")["boards"]) == {""}
    assert manager.home_binding_done()


async def _boards_for(identity: AgentIdentity, keys: list[str]) -> None:
    manager = MissionManager()
    for key in keys:
        await manager.initialize_mission(identity, key or "plain", [], conversation=key)


async def test_orphan_boards_of_listed_agents_are_pruned(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _only_souls(monkeypatch, ["ScopeA"])
    await seed("alive", A)
    await _boards_for(A, ["", "alive", "gone"])
    stranger = AgentIdentity.for_role("Stranger", "Owner")
    await _boards_for(stranger, ["gone"])  # 不在名單：不碰

    await mission_boards.prune_orphan_boards()
    assert set(_book("ScopeA")["boards"]) == {"", "alive"}
    assert set(_book("Stranger")["boards"]) == {"gone"}


async def test_a_board_whose_lookup_fails_is_kept(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只有一段查詢出錯（比例與張數的保險都不會擋）：那一張照樣留著."""
    _only_souls(monkeypatch, ["ScopeA"])
    alive = [f"alive-{n}" for n in range(3)]
    for key in alive:
        await seed(key, A)
    await _boards_for(A, [*alive, "flaky"])
    real = service.session_binding

    async def flaky(session_id: str) -> Any:
        if session_id == "flaky":
            raise SessionPersistenceError
        return await real(session_id)

    monkeypatch.setattr(service, "session_binding", flaky)
    await mission_boards.prune_orphan_boards()
    assert set(_book("ScopeA")["boards"]) == {*alive, "flaky"}


async def test_nothing_is_looked_up_without_any_conversation(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """資料庫一段對話都沒有：不刪，也不逐張查（全都對不上時比例的保險本來也會擋）."""
    _only_souls(monkeypatch, ["ScopeA"])
    await _boards_for(A, ["gone"])
    lookup = AsyncMock(return_value=None)
    monkeypatch.setattr(service, "session_binding", lookup)
    await mission_boards.prune_orphan_boards()
    assert set(_book("ScopeA")["boards"]) == {"gone"}
    lookup.assert_not_awaited()


async def test_too_many_orphans_at_once_are_kept(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _only_souls(monkeypatch, ["ScopeA"])
    await seed("alive", A)
    gone = [f"gone-{n}" for n in range(11)]
    await _boards_for(A, ["alive", *gone])
    await mission_boards.prune_orphan_boards()
    assert set(_book("ScopeA")["boards"]) == {"alive", *gone}


async def test_a_database_with_none_of_its_conversations_prunes_nothing(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """換了資料庫：裡面有別人的對話，這個代理人的 4 張一張都對不上（少於 10 張也不清）."""
    _only_souls(monkeypatch, ["ScopeA"])
    await seed("someone-else", B)
    mine = [f"c-{n}" for n in range(4)]
    await _boards_for(A, ["", *mine])
    await mission_boards.prune_orphan_boards()
    assert set(_book("ScopeA")["boards"]) == {"", *mine}


async def test_an_old_backup_missing_many_recent_conversations_prunes_nothing(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """用了舊備份：30 張裡較新的 11 張對不上（不到一半，但多於 10 張也不清）."""
    _only_souls(monkeypatch, ["ScopeA"])
    older = [f"old-{n}" for n in range(19)]
    for key in older:
        await seed(key, A)
    newer = [f"new-{n}" for n in range(11)]
    await _boards_for(A, [*older, *newer])
    await mission_boards.prune_orphan_boards()
    assert set(_book("ScopeA")["boards"]) == {*older, *newer}


async def test_a_few_orphans_among_many_are_pruned(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """兩個保險的邊界：21 張裡 10 張對不上（不多於 10 張、也不超過一半）就清."""
    _only_souls(monkeypatch, ["ScopeA"])
    alive = [f"alive-{n}" for n in range(11)]
    for key in alive:
        await seed(key, A)
    gone = [f"gone-{n}" for n in range(10)]
    await _boards_for(A, [*alive, *gone])
    await mission_boards.prune_orphan_boards()
    assert set(_book("ScopeA")["boards"]) == set(alive)


async def test_preparing_never_raises(boards: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        mission_boards, "bind_legacy_boards_to_home", AsyncMock(side_effect=RuntimeError)
    )
    monkeypatch.setattr(mission_boards, "prune_orphan_boards", AsyncMock(side_effect=RuntimeError))
    await mission_boards.prepare_conversation_boards()


def test_the_conversation_module_is_the_only_decider() -> None:
    """「用哪段對話」只有 board_conversation 一處決定（工具、注入、現在時間都匯入它）."""
    assert mission_tools_module.board_conversation is mission_conversation.board_conversation
    assert cs.board_conversation is mission_conversation.board_conversation
