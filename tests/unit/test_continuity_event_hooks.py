"""可信活動事件的掛點：只在事情真的做成之後由系統記一筆。

- SoulLayer：人類送來、已保存、屬於這個靈魂的一輪記 user_turn。
- 心跳迴圈：in-flight 標記寫入後記開始；finally 記結束（脈衝數、輪數、結束原因）。
- mission_tools：建板、狀態轉換、全部完成、驗收成功後才記；非法轉換與結果不明不記；
  跨看板記在動手的靈魂名下並標看板擁有者；無痕、子代理不記。
- 記憶：存、忘、一步取代在事實已提交後才記；被擋或失敗不記；事件迴圈與工作執行緒都寫得進去；
  記憶閘道在無痕裡不記。
- recorder 壞掉時工具回傳逐字不變（禁令 59）。

全部在 tmp 資料庫、tmp 事實庫與自動規格的向量替身；任務看板寫在測試沙盒；不碰 ``data/``。
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, Mock, create_autospec, patch

import pytest
from memory_server import factual as fm
from memory_server import tools as memory_gateway
from memory_server.services.lifecycle import forget_note
from memory_server.services.manager import MemoryManager
from memory_server.services.mission_manager import MissionManager, MissionPersistenceError
from memory_server.vector import VectorStore
from src.adapters.schemas import OpenAIChatRequest, OpenAIMessage
from src.middleware.layers import soul as soul_mod
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.routers import heartbeat as hb
from src.services import after_turn as after_turn_mod
from src.services import continuity_events as ce
from src.services.after_turn import after_turn
from src.services.continuity_service import HeartbeatWake
from src.services.hooks import stopping
from src.services.tool_errors import VALIDATION_ERROR
from src.services.turn_spend import turn_spend
from src.tools.builtin import memory as proxy_memory_gateway
from src.tools.mission_tools import mission_tools
from src.utils import task_utils
from src.utils.async_db import init_db_async, session_service, set_system_setting
from src.utils.continuity_events_db import agent_epoch_key, list_agent_events
from src.utils.history_manager import TreeMessageManager
from src.utils.interrupted_turn import continuable
from src.utils.time_utils import get_current_epoch

from tests.support.notes import change_note

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

HUMAN = AgentIdentity.for_role(agent_id="t23-hook-human", role="admin", is_human=True)
FACT_ID = re.compile(r"ID:\s*([^)]+)")
_real_sleep = asyncio.sleep


def _soul(prefix: str = "T23Hook", *capabilities: str) -> AgentIdentity:
    return AgentIdentity.for_role(
        agent_id=f"{prefix}{uuid.uuid4().hex[:8]}", role="Owner", capabilities=list(capabilities)
    )


@pytest.fixture(autouse=True)
async def _tmp_db_and_recorder(tmp_path: Path) -> AsyncIterator[None]:
    with patch("src.utils.async_db.get_db_path", return_value=tmp_path / "sessions.db"):
        await init_db_async()
        ce.start_recording()
        try:
            yield
        finally:
            ce.stop_recording()


async def drain() -> None:
    loop = asyncio.get_running_loop()
    for _ in range(20):
        await _real_sleep(0.01)
        pending = [
            task for task in list(task_utils._background_tasks)
            if not task.done() and task.get_loop() is loop
        ]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


async def _kinds(identity: AgentIdentity) -> list[str]:
    await drain()
    return [event["kind"] for event in await list_agent_events(identity)]


async def _events(identity: AgentIdentity) -> list[dict[str, Any]]:
    await drain()
    return await list_agent_events(identity)


# --------------------------------------------------------------------------- #
# SoulLayer：user_turn
# --------------------------------------------------------------------------- #


def _stub_soul_layer(monkeypatch: pytest.MonkeyPatch, soul: AgentIdentity) -> None:
    monkeypatch.setattr(soul_mod.soul_service, "get_soul_data", lambda _a: ("SOUL", {}))
    monkeypatch.setattr(soul_mod.soul_service, "apply_soul_to_request", lambda *_a, **_k: None)
    monkeypatch.setattr(soul_mod.soul_service, "inject_home_messages", AsyncMock())
    monkeypatch.setattr(soul_mod.soul_service, "inject_context_summary", AsyncMock())
    monkeypatch.setattr(soul_mod, "get_active_brain", lambda _identity: "claude-sonnet-4-5")
    monkeypatch.setattr(
        soul_mod.agent_service,
        "identify_agent",
        lambda aid: {"agent_id": aid, "role": "Owner", "is_toukasoul": True},
    )
    # SoulLayer 傳沒有角色的身分給 recorder；沙盒裡沒有靈魂目錄，這裡認得這一位
    monkeypatch.setattr(
        ce.soul_service, "is_toukasoul", lambda identity: identity.agent_id == soul.agent_id
    )


async def test_soul_layer_records_the_saved_human_turn_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    soul = _soul()
    _stub_soul_layer(monkeypatch, soul)
    sid = f"t23-{uuid.uuid4().hex[:8]}"
    assert await session_service.upsert_session(
        sid, "t", TreeMessageManager.create_empty_tree(), identity=soul
    )
    request = OpenAIChatRequest(
        model=soul.agent_id,
        messages=[OpenAIMessage(role="user", content="hi")],
        session_id=sid,
    )
    ctx = PipelineContext(
        is_toukasoul=True,
        agent_id=soul.agent_id,
        session_id=sid,
        identity=soul,
        source_message_id="msg-human-1",
        ui_requester=HUMAN,
    )

    await soul_mod.SoulLayer().process(request, ctx)
    await soul_mod.SoulLayer().process(request, ctx)  # 同一則訊息重來一次

    (event,) = await _events(soul)
    assert (event["kind"], event["subject"], event["session_id"]) == (
        "user_turn",
        "msg-human-1",
        sid,
    )


# --------------------------------------------------------------------------- #
# 心跳：開始與結束
# --------------------------------------------------------------------------- #


def _autonomy(*, quota: bool = True, over_budget: bool = False) -> MagicMock:
    service = MagicMock()
    service.check_quota.return_value = quota
    service.is_over_budget.return_value = over_budget
    return service


async def _run_loop(
    monkeypatch: pytest.MonkeyPatch,
    soul: AgentIdentity,
    pulse: Any,
    *,
    autonomy: MagicMock | None = None,
    pulse_count: int = 1,
    interrupted: bool = False,
    stop_counts: list[int] | None = None,
    t0: float = 1_760_000_000.5,
    ctx: PipelineContext | None = None,
) -> str:
    sid = f"t23-hb-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(hb, "_execute_single_pulse", pulse)
    monkeypatch.setattr(hb, "autonomy_service", autonomy or _autonomy())
    monkeypatch.setattr(hb.model_manager, "check_models_health", AsyncMock())
    monkeypatch.setattr(hb, "session_service", MagicMock(append_message_to_session=AsyncMock()))
    rhythm = MagicMock()
    rhythm.is_interrupted.return_value = interrupted
    rhythm.stop_count.return_value = 0
    rhythm.get_effective_rounds.side_effect = lambda _config, slots, *, headless: slots * headless
    if stop_counts is not None:
        rhythm.stop_count.side_effect = stop_counts
    monkeypatch.setattr(hb, "rhythm_service", rhythm)
    monkeypatch.setattr(stopping, "rhythm_service", rhythm)  # 脈衝之間的停止檢查（ADR-0292）
    await hb._process_heartbeat_loop(
        final_session_id=sid,
        identity=soul,
        model_override=None,
        ctx=ctx or PipelineContext(heartbeat_run=True, source_message_id="trigger-node"),
        pulse_count=pulse_count,
        pulse_slots=1,
        t0=t0,
        init_prompt="",
        is_home_mode=False,
    )
    return sid


async def _pulse_ok(*_args: Any, **_kwargs: Any) -> int:
    return 2


async def _pulse_no_model(*_args: Any, **_kwargs: Any) -> None:
    return None


async def _pulse_model_failed(
    _sid: str, _identity: Any, _model: Any, ctx: Any, *_args: Any, **_kwargs: Any
) -> int:
    ctx["model_failed"] = True  # react_core 的 fail_round 做的記號；錯誤文字照存成一則回覆
    return 1


class _SyntheticPulseFailure(RuntimeError):
    """A pulse failure raised by the double below."""


async def _pulse_error(*_args: Any, **_kwargs: Any) -> int:
    raise _SyntheticPulseFailure


@pytest.mark.parametrize(
    ("pulse", "autonomy", "interrupted", "end", "done", "turns"),
    [
        (_pulse_ok, None, False, "completed", 1, 2),
        (_pulse_ok, None, True, "interrupted", 0, 0),
        (_pulse_ok, _autonomy(quota=False), False, "quota", 0, 0),
        (_pulse_ok, _autonomy(over_budget=True), False, "budget", 0, 0),
        (_pulse_no_model, None, False, "no_model", 0, 0),
        (_pulse_model_failed, None, False, "model_error", 1, 1),
        (_pulse_error, None, False, "error", 0, 0),
    ],
)
async def test_heartbeat_run_records_start_and_end(
    monkeypatch: pytest.MonkeyPatch,
    pulse: Any,
    autonomy: MagicMock | None,
    interrupted: bool,
    end: str,
    done: int,
    turns: int,
) -> None:
    soul = _soul()
    sid = await _run_loop(
        monkeypatch, soul, pulse, autonomy=autonomy, interrupted=interrupted
    )
    events = await _events(soul)  # 整個 run 只有這兩筆（沒有 user_turn）；同一毫秒時順序不定
    assert sorted(e["kind"] for e in events) == ["heartbeat_finished", "heartbeat_started"]
    started, finished = sorted(events, key=lambda e: e["kind"] != "heartbeat_started")
    run_key = f"{sid}:1760000000500"
    assert (started["kind"], started["subject"], started["session_id"]) == (
        "heartbeat_started",
        run_key,
        sid,
    )
    assert started["metadata"] == {"pulses_total": 1, "home": False}
    assert (finished["kind"], finished["subject"]) == ("heartbeat_finished", run_key)
    assert finished["metadata"] == {
        "pulses_total": 1,
        "pulses_done": done,
        "turns": turns,
        "end": end,
        # 模型失敗另記種類；替身沒給種類，記 unknown（ADR-0318 PR 3）
        **({"error": "unknown"} if end == "model_error" else {}),
    }


@pytest.mark.parametrize(
    ("kind", "recorded"),
    [("rate_limit", "rate_limit"), ("sk-leaked text", "unknown"), (None, "unknown")],
)
async def test_a_model_error_run_records_only_a_known_error_kind(
    monkeypatch: pytest.MonkeyPatch, kind: str | None, recorded: str
) -> None:
    async def pulse(_sid: str, _identity: Any, _model: Any, ctx: Any, *_a: Any, **_k: Any) -> int:
        ctx["model_failed"] = True
        ctx["model_error_type"] = kind
        return 1

    soul = _soul()
    await _run_loop(monkeypatch, soul, pulse)
    (finished,) = [e for e in await _events(soul) if e["kind"] == "heartbeat_finished"]
    assert (finished["metadata"]["end"], finished["metadata"]["error"]) == ("model_error", recorded)


def _busy(monkeypatch: pytest.MonkeyPatch, *answers: bool) -> None:
    left = list(answers)
    monkeypatch.setattr(
        hb.stream_buffer_service, "is_busy",
        lambda _sid, *, incognito: not incognito and bool(left) and left.pop(0),
    )


async def test_a_busy_conversation_ends_the_run_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """中途忙起來：剩下的在等，還不記結束（同一次只收第一筆）；不跑了才記，記得做了幾個（ADR-0393）."""
    ran: list[Any] = []

    async def pulse(_sid: str, _identity: Any, _model: Any, ctx: Any, *_a: Any, **_k: Any) -> int:
        ran.append(ctx.get("heartbeat_wake").pulse)
        return 1

    monkeypatch.setattr(hb.asyncio, "sleep", AsyncMock())
    _busy(monkeypatch, False, False, True)
    soul = _soul()
    sid = await _run_loop(monkeypatch, soul, pulse, pulse_count=4)
    assert ran == [1, 2] and after_turn.has_waiting(sid)
    assert [e["kind"] for e in await _events(soul)] == ["heartbeat_started"]
    after_turn.discard(sid, "stopped")
    (finished,) = [e for e in await _events(soul) if e["kind"] == "heartbeat_finished"]
    assert (finished["metadata"]["pulses_done"], finished["metadata"]["end"]) == (2, "interrupted")
    assert finished["metadata"]["pulses_total"] == 4


async def test_a_run_that_cannot_even_wait_ends_as_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    pulse = AsyncMock(return_value=1)
    monkeypatch.setattr(after_turn_mod, "MAX_WAITING", 0)
    _busy(monkeypatch, True)
    soul = _soul()
    await _run_loop(monkeypatch, soul, pulse, pulse_count=2)
    pulse.assert_not_awaited()
    (finished,) = [e for e in await _events(soul) if e["kind"] == "heartbeat_finished"]
    assert (finished["metadata"]["pulses_done"], finished["metadata"]["end"]) == (0, "busy")


@pytest.mark.parametrize("busy", [True, False])
async def test_a_failed_run_does_not_write_into_a_busy_conversation(
    monkeypatch: pytest.MonkeyPatch, busy: bool
) -> None:
    """脈衝跑到一半有人開了新的一輪：出錯的那一則寫進去也會移走它的基底."""
    _busy(monkeypatch, False, busy)
    await _run_loop(monkeypatch, _soul(), _pulse_error)
    assert hb.session_service.append_message_to_session.called is (not busy)


async def test_each_pulse_starts_a_new_ledger(monkeypatch: pytest.MonkeyPatch) -> None:
    """脈衝共用 ctx：花費與上限每個脈衝從零算（ADR-0372）."""
    seen: list[Any] = []

    async def pulse(_sid: str, _identity: Any, _model: Any, ctx: Any, *_a: Any, **_k: Any) -> int:
        ledger = turn_spend(ctx)
        seen.append((ledger, ledger.spent_usd))
        ledger.spent_usd = 4.0
        return 1

    monkeypatch.setattr(hb.asyncio, "sleep", AsyncMock())
    await _run_loop(monkeypatch, _soul(), pulse, pulse_count=2)
    assert [spent for _ledger, spent in seen] == [0.0, 0.0] and seen[0][0] is not seen[1][0]


async def test_capped_pulse_ends_the_run_as_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """剩下的脈衝不跑：再寫一則的話，停下的那則底下就有節點、不能按「繼續」."""
    pulses: list[int] = []

    async def pulse(_sid: str, _identity: Any, _model: Any, ctx: Any, *_a: Any, **_k: Any) -> int:
        pulses.append(1)
        ctx["model_failed"], ctx["model_error_type"] = True, "turn_spend_cap"
        return 1

    soul = _soul()
    await _run_loop(monkeypatch, soul, pulse, pulse_count=3)
    (finished,) = [e for e in await _events(soul) if e["kind"] == "heartbeat_finished"]
    assert pulses == [1] and finished["metadata"]["end"] == "budget"
    assert "error" not in finished["metadata"]


@pytest.mark.parametrize("error_type", [None, "overloaded", "turn_spend_cap"])
def test_a_capped_pulse_can_be_continued(error_type: str | None) -> None:
    steps = {"steps": [{"id": "c", "tool": "t", "status": "awaiting_approval"}]}
    ctx = PipelineContext(model_failed=error_type is not None, model_error_type=error_type)
    fields = hb._failed_pulse_fields(ctx, steps)
    if error_type is None:
        assert fields == steps
    elif error_type == "overloaded":
        assert fields == {**steps, "generationFailed": True}
    else:
        assert fields["endedBy"] == "turn_spend_cap" and fields["steps"][0]["notRun"] is True
        tree = {"currentId": "a", "messages": {
            "a": {"id": "a", "role": "assistant", "name": "Soul", "childrenIds": [], **fields}
        }}
        assert continuable(tree, "a")


async def test_each_pulse_starts_without_the_previous_error_kind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """脈衝共用 ctx：上一個脈衝留下的錯誤種類不帶到下一個（ADR-0318 PR 3）。"""
    seen: list[Any] = []

    async def pulse(_sid: str, _identity: Any, _model: Any, ctx: Any, *_a: Any, **_k: Any) -> int:
        seen.append(ctx.get("model_error_type"))
        ctx["model_error_type"] = "rate_limit"  # 重試後成功：失敗記號沒設，只留下種類
        return 1

    await _run_loop(monkeypatch, _soul(), pulse, pulse_count=2)
    assert seen == [None, None]


async def test_each_pulse_knows_its_number_and_who_woke_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """心跳-2、心跳-3（ADR-0322 PR 3）：每個脈衝換上自己的編號，被誰叫醒照入口給的。"""
    seen: list[Any] = []

    async def pulse(_sid: str, _identity: Any, _model: Any, ctx: Any, *_a: Any, **_k: Any) -> int:
        seen.append(ctx.get("heartbeat_wake"))
        return 1

    ctx = PipelineContext(heartbeat_run=True)
    ctx["heartbeat_wake"] = HeartbeatWake(trigger="schedule", schedule_mode="daily")
    await _run_loop(monkeypatch, _soul(), pulse, pulse_count=3, ctx=ctx)
    assert seen == [
        HeartbeatWake(pulse=i, total=3, trigger="schedule", schedule_mode="daily", rounds=1)
        for i in (1, 2, 3)
    ]
    seen.clear()
    await _run_loop(monkeypatch, _soul(), pulse, pulse_count=1)  # 入口沒給：沒有說明
    assert seen == [HeartbeatWake(pulse=1, total=1, rounds=1)]


def _crash(soul: AgentIdentity, started_at: float, **extra: Any) -> dict[str, Any]:
    """當機留下的 in-flight 標記（autonomy 的啟動掃描回傳的一筆）。"""
    return {
        "session_id": "t23-crash", "agent": soul.agent_id, "total": 3,
        "started_at": started_at, **extra,
    }


def _recent() -> float:
    """沙盒資料庫建立時把可信紀錄起點設成當下：當機的那次要在那之後開始。"""
    return round(get_current_epoch(), 3)


async def test_a_crashed_run_is_recorded_once_at_restart() -> None:
    soul, started = _soul(), _recent()
    resolve = {soul.agent_id: soul}.get
    runs = [  # 壞掉的標記用別的對話：真的寫了會多出一筆
        _crash(soul, started),
        {"raw": "broken", "agent": soul.agent_id},
        _crash(soul, started, session_id="t23-bad-total", total="x"),
        _crash(soul, started, session_id="t23-bool-total", total=True),
    ]
    await ce.record_crashed_heartbeats(runs, resolve)
    await ce.record_crashed_heartbeats([_crash(soul, started)], resolve)  # 重複掃描不重複記
    (event,) = await _events(soul)
    started_ms = int(started * 1000)
    assert (event["kind"], event["subject"], event["session_id"]) == (
        "heartbeat_finished",
        f"t23-crash:{started_ms}",
        "t23-crash",
    )
    assert event["metadata"] == {"pulses_total": 3, "end": "crashed", "started_ms": started_ms}


async def test_a_run_that_finished_is_not_turned_into_a_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """結束事件已經寫了、只是標記沒清掉：同一個鍵，保留原本的結束原因。"""
    soul, started = _soul(), _recent()
    sid = await _run_loop(monkeypatch, soul, _pulse_ok, t0=started)
    await ce.record_crashed_heartbeats(
        [_crash(soul, started, session_id=sid)], {soul.agent_id: soul}.get
    )
    ends = [e["metadata"]["end"] for e in await _events(soul) if e["kind"] == "heartbeat_finished"]
    assert ends == ["completed"]


async def test_a_crash_from_before_the_records_start_is_not_recorded() -> None:
    """重置之後的可信紀錄起點以前開始的那次不寫（ADR-0287：不把清掉的建回來）。"""
    soul, started = _soul(), _recent()
    assert await set_system_setting(agent_epoch_key(soul), str(int(started * 1000) + 1000))
    await ce.record_crashed_heartbeats([_crash(soul, started)], {soul.agent_id: soul}.get)
    assert await _events(soul) == []


async def test_refusals_at_the_door_are_recorded_once_per_streak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """心跳在入口被擋：同一原因連續被擋只記第一次；中間跑過一次（或換原因）就再記。"""
    soul = _soul()
    clock = iter(range(1_760_000_000_000, 1_760_000_100_000))
    monkeypatch.setattr(ce, "get_current_epoch_ms", lambda: next(clock))
    for step in ("no_brain", "no_brain", "owner_login_expired", "owner_login_expired", "run",
                 "owner_login_expired"):
        if step == "run":
            ce.record_heartbeat_finished(
                soul, "s1", "s1:1", pulses_total=1, pulses_done=1, turns=1, end="completed"
            )
        else:
            ce.record_heartbeat_skipped(soul, step, session_id="s1")
        await drain()
    assert [(e["kind"], e["metadata"].get("reason")) for e in await _events(soul)] == [
        ("heartbeat_skipped", "no_brain"),
        ("heartbeat_skipped", "owner_login_expired"),
        ("heartbeat_finished", None),
        ("heartbeat_skipped", "owner_login_expired"),
    ]


async def test_a_stop_cleared_by_another_request_still_ends_the_heartbeat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """心跳開始之後被停止、旗標又被同一個對話的下一則請求清掉：停止次數比開始時多，脈衝不跑
    （ADR-0292）。"""
    soul = _soul()
    await _run_loop(monkeypatch, soul, _pulse_ok, interrupted=False, stop_counts=[0, 1])
    (finished,) = [e for e in await _events(soul) if e["kind"] == "heartbeat_finished"]
    assert (finished["metadata"]["end"], finished["metadata"]["pulses_done"]) == ("interrupted", 0)


async def test_every_pulse_gets_the_runs_stop_baseline(monkeypatch: pytest.MonkeyPatch) -> None:
    """每個脈衝的 ctx 都帶這次心跳開始時的停止起點：脈衝裡的工具在等 PreToolUse hook 時被停止、
    旗標又被下一則請求清掉，hook 跑完時仍認得（ADR-0292）。"""
    seen: list[Any] = []

    async def pulse(_sid: str, _identity: Any, _model: Any, ctx: Any, *_args: Any, **_kw: Any):
        seen.append(ctx.get(stopping.STOP_BASELINE_KEY))
        return 2

    await _run_loop(monkeypatch, _soul(), pulse, pulse_count=2, stop_counts=[3] * 10)
    assert seen == [3, 3]


async def test_cancelled_heartbeat_still_records_its_end(monkeypatch: pytest.MonkeyPatch) -> None:
    soul = _soul()
    entered = asyncio.Event()

    async def _hang(*_args: Any, **_kwargs: Any) -> int:
        entered.set()
        await asyncio.Event().wait()
        return 0

    task = asyncio.ensure_future(_run_loop(monkeypatch, soul, _hang))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    ends = {e["kind"]: e["metadata"].get("end") for e in await _events(soul)}
    assert ends == {"heartbeat_started": None, "heartbeat_finished": "cancelled"}


async def test_heartbeat_that_never_started_records_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    soul = _soul()
    autonomy = _autonomy()
    autonomy.mark_heartbeat_in_flight.side_effect = OSError("in-flight marker not written")
    await _run_loop(monkeypatch, soul, _pulse_ok, autonomy=autonomy)
    assert await _kinds(soul) == []


# --------------------------------------------------------------------------- #
# mission_tools
# --------------------------------------------------------------------------- #


async def _mission(identity: AgentIdentity, action: str, **arguments: Any) -> Any:
    arguments.setdefault("_ctx", PipelineContext(session_id="t23-mission"))
    return await mission_tools(action=action, identity=identity, **arguments)


async def _board(identity: AgentIdentity, **arguments: Any) -> None:
    reply = await _mission(
        identity,
        "initialize",
        goal="t23 goal text that must never be recorded",
        tasks=[{"task_id": "T1", "description": "secret description"}],
        **arguments,
    )
    assert reply.startswith("✅ Mission Initialized"), reply


async def test_mission_lifecycle_is_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    soul = _soul()
    await _board(soul)
    for status in ("DOING", "DONE"):
        reply = await _mission(soul, "update_status", task_id="T1", status=status)
        assert reply == f"✅ Task 'T1' updated to {status}."
    for _ in range(2):
        reply = await _mission(soul, "finalize", verdict="looks good")
        assert reply.startswith("✅ Mission finalized")

    events = await _events(soul)
    by_kind = {e["kind"]: e for e in events}  # 同一次呼叫的兩筆可能同一毫秒，順序不定
    assert sorted(by_kind) == sorted(
        ["mission_started", "task_doing", "task_done", "mission_completed", "mission_finalized"]
    )
    assert len(events) == len(by_kind)  # 兩次 finalize 只留一筆
    mission_id = by_kind["mission_started"]["subject"]
    assert by_kind["mission_started"]["metadata"] == {"tasks": 1}
    assert by_kind["task_doing"]["subject"] == f"{mission_id}/T1"
    assert by_kind["task_doing"]["metadata"] == {"mission_id": mission_id, "task_id": "T1"}
    assert by_kind["mission_completed"]["subject"] == mission_id
    assert {e["session_id"] for e in events} == {"t23-mission"}
    dumped = repr(events)
    assert "goal text" not in dumped and "secret description" not in dumped
    assert "looks good" not in dumped


async def test_repeated_transitions_are_all_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    ticks = iter(range(1_760_000_000_000, 1_760_000_001_000))
    monkeypatch.setattr(ce, "get_current_epoch_ms", lambda: next(ticks))  # 每次轉換不同毫秒
    soul = _soul()
    await _board(soul)
    for status in ("DOING", "FAILED", "TODO", "DOING", "FAILED"):
        await _mission(soul, "update_status", task_id="T1", status=status)
    assert await _kinds(soul) == [
        "mission_started",
        "task_doing",
        "task_failed",
        "task_todo",
        "task_doing",
        "task_failed",
    ]


async def test_failed_or_unconfirmed_updates_record_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    soul = _soul()
    await _board(soul)
    invalid = await _mission(soul, "update_status", task_id="T1", status="DONE")
    blocked = await _mission(soul, "update_status", task_id="T1", status="BLOCKED")
    # 規則擋下是結構化的 validation_error（ADR-0343 PR 2）
    assert json.loads(invalid)["error_class"] == VALIDATION_ERROR
    assert json.loads(blocked)["error_class"] == VALIDATION_ERROR
    monkeypatch.setattr(
        MissionManager, "update_task", AsyncMock(side_effect=MissionPersistenceError())
    )
    unknown = await _mission(soul, "update_status", task_id="T1", status="DOING")
    assert "unknown" in unknown
    assert await _kinds(soul) == ["mission_started"]


@pytest.mark.parametrize("flag", ["incognito", "subagent_run", "dispatch_run"])
async def test_mission_events_skip_incognito_and_subagents(flag: str) -> None:
    soul = _soul()
    ctx = PipelineContext(session_id="t23-skip", **{flag: True})
    await _board(soul, _ctx=ctx)
    await _mission(soul, "update_status", task_id="T1", status="DOING", _ctx=ctx)
    assert await _kinds(soul) == []


async def test_cross_board_update_is_recorded_under_the_acting_soul() -> None:
    supervisor = _soul("T23Super", "can_supervise_dispatch")
    dispatch = AgentIdentity.for_role(agent_id="DispatchAgent", role="Base")
    await _board(supervisor, target_agent_id="DispatchAgent")
    await _mission(
        supervisor, "update_status", task_id="T1", status="DOING", target_agent_id="DispatchAgent"
    )

    events = await _events(supervisor)
    assert [e["kind"] for e in events] == ["mission_started", "task_doing"]
    assert all(e["metadata"]["board_owner"] == "DispatchAgent" for e in events)
    assert all(e["event_id"].split(":")[1] == supervisor.agent_id for e in events)
    assert await list_agent_events(dispatch) == []


async def test_mission_reply_is_unchanged_when_the_recorder_breaks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    soul = _soul()
    monkeypatch.setattr(ce, "insert_event", AsyncMock(side_effect=RuntimeError("db down")))
    monkeypatch.setattr(ce, "get_current_epoch_ms", Mock(side_effect=OSError("clock boom")))
    await _board(soul)
    reply = await _mission(soul, "update_status", task_id="T1", status="DOING")
    assert reply == "✅ Task 'T1' updated to DOING."


# --------------------------------------------------------------------------- #
# 記憶
# --------------------------------------------------------------------------- #


@pytest.fixture
def manager(monkeypatch: pytest.MonkeyPatch) -> MemoryManager:
    real = MemoryManager()
    monkeypatch.setattr(memory_gateway, "_global_manager", real)
    return real


@pytest.fixture
def vector(monkeypatch: pytest.MonkeyPatch, manager: MemoryManager) -> Any:
    stub = create_autospec(VectorStore, instance=True)
    stub.query_vectors.return_value = []
    stub.save_vector.return_value = True
    stub.archive_vector_by_fact_id.return_value = True
    stub.agent_point_count.return_value = 0
    stub.indexed_fact_ids.return_value = set()
    monkeypatch.setattr(MemoryManager, "_vector_store_singleton", stub)
    return stub


@pytest.fixture
def store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, manager: MemoryManager
) -> fm.FactualStore:
    factual = fm.FactualStore(base_dir=tmp_path / "vault")
    monkeypatch.setattr(MemoryManager, "_factual_store_singleton", factual)
    return factual


async def _memory(action: str, identity: AgentIdentity, **arguments: Any) -> str:
    return await proxy_memory_gateway.memory_tools(action=action, identity=identity, **arguments)


def _fact(reply: str) -> str:
    match = FACT_ID.search(reply)
    assert match is not None, reply
    return match.group(1).strip()


@pytest.mark.parametrize("vector_ok", [True, False])
async def test_saved_memory_is_recorded_after_commit(
    store: fm.FactualStore, vector: Any, vector_ok: bool
) -> None:
    soul = _soul()
    vector.save_vector.return_value = vector_ok
    fact_id = _fact(await _memory("save", soul, content="I like green tea"))
    events = await _events(soul)
    assert [(e["kind"], e["subject"]) for e in events] == [("memory_saved", fact_id)]
    assert "green tea" not in repr(events)


async def test_repeated_or_failed_saves_record_nothing(
    store: fm.FactualStore, vector: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    soul = _soul()
    await _memory("save", soul, content="only once")
    duplicate = await _memory("save", soul, content="only once")
    assert "已經記過了" in duplicate
    monkeypatch.setattr(store, "save_fact", Mock(return_value={"status": "error", "message": "x"}))
    failed = await _memory("save", soul, content="never stored")
    assert "存儲失敗" in failed
    assert await _kinds(soul) == ["memory_saved"]


async def test_forget_records_only_a_real_archive(store: fm.FactualStore, vector: Any) -> None:
    soul = _soul()
    fact_id = store.save_fact(soul, "to be forgotten")["id"]
    assert "收起來了" in await _memory("forget", soul, fact_id_to_archive=fact_id)
    missing = await _memory("forget", soul, fact_id_to_archive="fact_missing")
    assert json.loads(missing)["error_class"] == "resource_not_found"
    events = await _events(soul)
    assert [(e["kind"], e["subject"]) for e in events] == [("memory_archived", fact_id)]


async def test_forget_records_only_what_changed(store: fm.FactualStore, vector: Any) -> None:
    soul = _soul()
    plain = store.save_fact(soul, "forgotten once")["id"]
    old = store.save_fact(soul, "an old version")["id"]
    change_note(store, soul, old, "the new version")

    await _memory("forget", soul, fact_id_to_archive=plain)
    again = await _memory("forget", soul, fact_id_to_archive=plain)
    only_old = await _memory("forget", soul, fact_id_to_archive=old)

    assert "早就收起來了" in again
    assert "只收這一段" in only_old
    events = await _events(soul)
    assert [(e["kind"], e["subject"]) for e in events] == [
        ("memory_archived", plain),
        ("memory_archived", old),
    ]
    assert vector.archive_vector_by_fact_id.call_count == 1  # 改掉的那段本來就不在索引裡


async def test_supersede_records_one_event_with_the_new_id(
    store: fm.FactualStore, vector: Any
) -> None:
    soul = _soul()
    old = store.save_fact(soul, "I live in Taipei")["id"]
    reply = await _memory(
        "manage_dups", soul, operation="supersede", target_id=old, content="I moved to Tainan"
    )
    new = _fact(reply)
    missing = await _memory(
        "manage_dups", soul, operation="supersede", target_id="fact_missing", content="x y z"
    )
    assert json.loads(missing)["error_class"] == "resource_not_found"
    events = await _events(soul)
    assert [(e["kind"], e["subject"], e["metadata"]) for e in events] == [
        ("memory_superseded", old, {"new_fact_id": new})
    ]


async def test_resolve_in_a_worker_thread_is_recorded(
    store: fm.FactualStore, vector: Any, manager: MemoryManager
) -> None:
    soul = _soul()
    fact_id = store.save_fact(soul, "archived from a thread")["id"]
    reply = await asyncio.to_thread(forget_note, manager, soul, fact_id)
    assert "收起來了" in reply
    assert await _kinds(soul) == ["memory_archived"]


async def test_gateway_records_nothing_in_incognito(store: fm.FactualStore, vector: Any) -> None:
    soul = _soul()
    reply = await _memory("save", soul, content="incognito note", _ctx={"incognito": True})
    assert '"reason": "incognito"' in reply  # 無痕時閘道就擋下（ADR-0401），也不記事件
    assert store.query_facts(soul) == []
    assert await _kinds(soul) == []


async def test_memory_replies_are_unchanged_when_the_recorder_breaks(
    store: fm.FactualStore, vector: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    soul = _soul()
    monkeypatch.setattr(ce, "get_current_epoch_ms", Mock(side_effect=OSError("clock boom")))
    saved = await _memory("save", soul, content="still saved")
    assert saved.startswith("Memory successfully saved (ID: ")
    fact_id = _fact(saved)
    assert (await _memory("forget", soul, fact_id_to_archive=fact_id)).startswith("收起來了")
