"""Heartbeat admission, scheduled execution and pulse persistence boundaries."""

from __future__ import annotations

import contextlib
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import BackgroundTasks, FastAPI
from httpx import ASGITransport, AsyncClient
from src.adapters.schemas import OpenAIChatRequest
from src.core.exceptions import ToukaException
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.session_persistence import IncognitoStreamAdmission, PersistedStreamAdmission
from src.routers import heartbeat as hb
from src.routers.auth import get_auth_service
from src.services import dispatcher as dispatcher_mod
from src.services.after_turn import after_turn
from src.services.chat_trim_wait import closing_saves
from src.services.running_commands import RUNS_FOR_KEY, TURN_MARK_KEY, running_commands
from src.services.sns_gateway import SNSGatewayService
from src.services.stream_buffer_service import StreamBufferService
from src.utils import async_db
from src.utils.history_manager import TreeMessageManager
from starlette.requests import Request
from starlette.responses import StreamingResponse

from tests.support.session_scope import HUMAN, A, B, assert_scope_denied, attempt, raw_row, seed
from tests.support.session_scope import scope_db as scope_db
from tests.unit.test_turn_checkpoints import Held, settled, terminal_of, text, use

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("scope_db", "heartbeat_gates")]


@pytest.fixture
def heartbeat_gates(monkeypatch, scope_db):
    monkeypatch.setattr(
        hb, "get_auth_service", lambda: SimpleNamespace(get_all_users=lambda: scope_db.users)
    )
    monkeypatch.setattr(hb.permission_service, "can_awaken", lambda _: True)
    monkeypatch.setattr(hb, "get_active_brain", lambda _: "synthetic-model")
    monkeypatch.setattr(hb, "_pulse_model_name", lambda *_: "synthetic-model")
    monkeypatch.setattr(hb.autonomy_service, "clear_interrupted_run", Mock())


def request():
    return Request(
        {
            "type": "http",
            "client": ("127.0.0.1", 1234),
            "headers": [],
            "app": SimpleNamespace(state=SimpleNamespace(context={})),
        }
    )


async def awaken(identity, **fields):
    tasks = BackgroundTasks()
    payload = hb.HeartbeatAwakenRequest(
        token="synthetic-service-token",
        agent_id=identity,
        session_mode="independent",
        init_prompt="wake",
        **fields,
    )
    result = await attempt(
        hb.awaken_agent(
            payload,
            request(),
            tasks,
            auth_service=hb.get_auth_service(),
            _svc_token="synthetic-service-token",
        )
    )
    return result, tasks


@pytest.mark.parametrize("kind", ["chat", "home", "contradictory-home"])
async def test_awaken_rejects_foreign_session_before_append_or_background(kind):
    await seed(is_home=kind != "chat", home_for_agent=A.agent_id if kind != "chat" else None)
    if kind == "contradictory-home":
        async with async_db.get_async_db() as db:
            await db.execute("UPDATE user_sessions SET agent_id = ?", (B.agent_id,))
            await db.commit()
    before = await raw_row()
    result, tasks = await awaken(B, session_id="chat")
    assert tasks.tasks == [], "foreign conversation was admitted to background execution"
    assert await raw_row() == before
    assert_scope_denied(result)


@pytest.mark.parametrize(
    "fields", [{}, {"session_id": ""}, {"session_id": "pulse_channel_default"}]
)
async def test_default_heartbeat_channel_is_stable_and_per_soul(fields):
    await seed()
    async with async_db.get_async_db() as db:
        await db.execute("UPDATE user_sessions SET id = ?", ("pulse_channel_default",))
        await db.commit()
    old = await raw_row("pulse_channel_default")
    first, _ = await awaken(A, **fields)
    second, _ = await awaken(B, **fields)
    again, _ = await awaken(A, **fields)
    assert first["session_id"] != second["session_id"], "two souls share the default channel"
    assert first["session_id"] == again["session_id"]
    assert first["session_id"].startswith("touka.hb.v1.")
    assert (await raw_row(first["session_id"]))["agent_id"] == A.agent_id
    assert (await raw_row(second["session_id"]))["agent_id"] == B.agent_id
    assert await raw_row("pulse_channel_default") == old


def _background_ctx(tasks):
    (task,) = tasks.tasks
    values = [*task.args, *task.kwargs.values()]
    return next(value for value in values if isinstance(value, PipelineContext))


async def test_both_background_entries_mark_the_turn_before_reading_the_owner(
    monkeypatch, scope_db
):
    """讀主人、讀對話的途中才換主人或登出：這一趟開的指令也要算被叫停（ADR-0363）."""
    await seed(identity=A)
    users = scope_db.users

    def _read():
        running_commands.call_off({"user:somebody"})
        return users

    monkeypatch.setattr(hb, "get_auth_service", lambda: SimpleNamespace(get_all_users=_read))
    before = running_commands.mark()
    _result, tasks = await awaken(A)
    assert running_commands.mark() > before
    ctx = _background_ctx(tasks)
    assert (ctx.get(TURN_MARK_KEY), ctx.get(RUNS_FOR_KEY)) == (before, None)

    tasks, checked = BackgroundTasks(), request()
    setattr(checked.state, TURN_MARK_KEY, before)  # 驗登入卡之前記下的（進端點之前）
    checked.state.human_principal_id = "u7"  # 帶 X-Agent-ID 代打時，身分是靈魂，這個才是人
    again = hb.HeartbeatRetriggerRequest(agent_id=A, session_id="chat")
    await hb.retrigger_heartbeat(again, checked, tasks, HUMAN)
    ctx = _background_ctx(tasks)
    assert (ctx.get(TURN_MARK_KEY), ctx.get(RUNS_FOR_KEY)) == (before, "u7")
    assert ctx.get("human_principal_id") is None  # 不能因此變成有人在場


async def test_schedule_foreign_session_is_rejected_when_it_executes():
    await seed()
    schedule = hb.HeartbeatSchedule.model_validate(
        {
            "id": "scheduled",
            "agent_id": B.agent_id,
            "mode": "interval",
            "interval_minutes": 30,
            "session_mode": "independent",
            "session_id": "chat",
        }
    )
    before = await raw_row()
    result, tasks = await awaken(
        B, session_id=schedule.session_id, model_override=schedule.model_override
    )
    assert tasks.tasks == []
    assert await raw_row() == before
    assert_scope_denied(result)


async def test_awaken_cannot_reserve_arbitrary_internal_channel():
    sid = "touka.hb.v1.not-the-computed-channel"
    result, tasks = await awaken(B, session_id=sid)
    assert tasks.tasks == []
    assert await raw_row(sid) is None
    assert_scope_denied(result)


async def test_awaken_rejects_foreign_row_at_computed_default_channel():
    digest = hashlib.sha256(
        json.dumps(["heartbeat", A.agent_id], ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    sid = f"touka.hb.v1.{digest}"
    await seed(identity=B)
    async with async_db.get_async_db() as db:
        await db.execute("UPDATE user_sessions SET id = ?", (sid,))
        await db.commit()
    before = await raw_row(sid)
    result, tasks = await awaken(A, session_id="")
    assert tasks.tasks == []
    assert await raw_row(sid) == before
    assert_scope_denied(result)


@pytest.mark.parametrize("kind", ["foreign", "retired", "contradictory-home"])
async def test_retrigger_does_not_admit_unsafe_session_or_clear_interrupt(kind):
    await seed(identity=B if kind == "foreign" else A)
    sid = "sns_test_channel" if kind == "retired" else "chat"
    async with async_db.get_async_db() as db:
        await db.execute("UPDATE user_sessions SET id = ?", (sid,))
        if kind == "contradictory-home":
            await db.execute(
                "UPDATE user_sessions SET is_home = 1, home_for_agent = ?", (B.agent_id,)
            )
        await db.commit()
    before = await raw_row(sid)
    tasks = BackgroundTasks()
    result = await attempt(
        hb.retrigger_heartbeat(
            hb.HeartbeatRetriggerRequest(agent_id=A, session_id=sid), request(), tasks, HUMAN
        )
    )
    assert tasks.tasks == []
    hb.autonomy_service.clear_interrupted_run.assert_not_called()
    assert await raw_row(sid) == before
    if kind == "foreign":
        assert isinstance(result, ToukaException)
    else:
        assert_scope_denied(result)


def pulse_dependencies(monkeypatch, body):
    monkeypatch.setattr(hb.soul_service, "apply_soul_to_request", Mock())
    monkeypatch.setattr(hb.soul_service, "get_soul_data", lambda _: ("", {}))
    monkeypatch.setattr(hb.soul_service, "is_toukasoul", lambda _: True)
    monkeypatch.setattr(hb.rhythm_service, "get_effective_rounds", lambda *_a, **_k: 1)
    monkeypatch.setattr(hb.autonomy_service, "consume_quota", Mock())
    monkeypatch.setattr(hb._HEARTBEAT_TOOL_LAYER, "process", AsyncMock())
    monkeypatch.setattr(hb, "inject_continuity", AsyncMock())
    dispatch = AsyncMock(side_effect=lambda **_: StreamingResponse(body()))
    monkeypatch.setattr(hb, "dispatch_request", dispatch)
    return dispatch


async def text_body():
    yield 'data: {"choices":[{"delta":{"content":"synthetic response"}}]}\n\n'


async def test_pulse_checks_scope_before_history_reaches_model(monkeypatch):
    await seed()
    before = await raw_row()
    dispatch = pulse_dependencies(monkeypatch, text_body)
    await attempt(hb._execute_single_pulse("chat", B, None, PipelineContext(), 1, 0.0, ""))
    dispatch.assert_not_awaited()
    hb._HEARTBEAT_TOOL_LAYER.process.assert_not_awaited()
    assert await raw_row() == before


async def test_pulse_revalidates_at_its_stream_write(monkeypatch):
    """整個脈衝存一則（ADR-0323 拿掉切段）：唯一一次寫入照樣重驗歸屬。"""
    await seed()
    replaced = {}

    async def body():
        async with async_db.get_async_db() as db:
            await db.execute("UPDATE user_sessions SET agent_id = ?", (B.agent_id,))
            await db.commit()
        replaced.update(await raw_row())
        text = "foreign output"
        yield f"data: {json.dumps({'choices': [{'delta': {'content': text}}]})}\n\n"

    pulse_dependencies(monkeypatch, body)
    result = await attempt(hb._execute_single_pulse("chat", A, None, PipelineContext(), 1, 0.0, ""))
    assert await raw_row() == replaced, "pulse wrote after the binding changed"
    assert_scope_denied(result)


async def test_background_scope_failure_does_not_append_error_or_trim(monkeypatch):
    await seed(identity=B)
    before = await raw_row()
    pulse_dependencies(monkeypatch, text_body)
    for name in ("mark_heartbeat_in_flight", "clear_heartbeat_in_flight"):
        monkeypatch.setattr(hb.autonomy_service, name, Mock())
    monkeypatch.setattr(hb.autonomy_service, "check_quota", lambda _: True)
    monkeypatch.setattr(hb.autonomy_service, "is_over_budget", lambda _: False)
    monkeypatch.setattr(hb.model_manager, "check_models_health", AsyncMock())
    monkeypatch.setattr(hb.rhythm_service, "clear_interrupt", Mock())
    monkeypatch.setattr(hb.rhythm_service, "is_interrupted", lambda _: False)
    monkeypatch.setattr(hb, "record_heartbeat_started", Mock())
    monkeypatch.setattr(hb, "record_heartbeat_finished", Mock())
    trim = AsyncMock()
    monkeypatch.setattr(hb.sliding_window_service, "check_and_trim", trim)
    await hb._process_heartbeat_loop("chat", A, None, PipelineContext(), 1, 1, 0.0, "", True)
    assert await raw_row() == before
    trim.assert_not_awaited()


async def test_new_home_id_collision_never_overwrites_existing_content(monkeypatch):
    monkeypatch.setattr(hb.uuid, "uuid4", lambda: "fixed-id")
    sid = f"home_{A.agent_id}_fixed-id"
    await seed(sid=sid)
    before = await raw_row(sid)
    tasks = BackgroundTasks()
    result = await attempt(hb.awaken_agent(
        hb.HeartbeatAwakenRequest(token="synthetic", agent_id=A, session_mode="home"),
        request(), tasks, auth_service=hb.get_auth_service(), _svc_token="synthetic",
    ))
    assert await raw_row(sid) == before
    assert tasks.tasks == []
    assert isinstance(result, ToukaException)


async def test_awaken_http_scope_failure_is_fixed_403():
    await seed()
    before = await raw_row()
    app = FastAPI()
    app.include_router(hb.router, prefix="/v1")
    app.state.context = {}
    app.dependency_overrides[get_auth_service] = hb.get_auth_service
    app.dependency_overrides[hb.verify_heartbeat_token] = lambda: "synthetic"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/v1/heartbeat/awaken", json={
            "token": "synthetic", "agent_id": B.agent_id,
            "session_id": "chat", "session_mode": "independent",
        })
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "SESSION_SCOPE_MISMATCH"
    assert "private" not in response.text and A.agent_id not in response.text
    assert await raw_row() == before


# --- 舊家（3d PR 2a，ADR-0306） ---


async def _move_home():
    """A 是舊家、B 是還沒開始用的新家."""
    await seed("A")
    await seed("B")
    assert await async_db.session_service.set_home("A", A, True)
    await async_db.session_service.check_old_home("A", mark_started=True, requester=None)
    assert await async_db.session_service.set_home("B", A, True)


async def _started(sid):
    async with async_db.get_async_db() as db:
        cursor = await db.execute(
            "SELECT new_started FROM soul_home_transitions WHERE new_session = ?", (sid,)
        )
        return [row[0] for row in await cursor.fetchall()]


async def test_awaken_refuses_an_old_home_before_append_or_background():
    await _move_home()
    before = await raw_row("A")
    result, tasks = await awaken(A, session_id="A")
    assert tasks.tasks == []
    assert await raw_row("A") == before
    assert isinstance(result, ToukaException)
    assert result.code.name == "SESSION_OLD_HOME_READ_ONLY"


async def test_retrigger_refuses_an_old_home_and_keeps_the_interrupt():
    await _move_home()
    tasks = BackgroundTasks()
    result = await attempt(
        hb.retrigger_heartbeat(
            hb.HeartbeatRetriggerRequest(agent_id=A, session_id="A"), request(), tasks, HUMAN
        )
    )
    assert tasks.tasks == []
    hb.autonomy_service.clear_interrupted_run.assert_not_called()
    assert isinstance(result, ToukaException)
    assert result.code.name == "SESSION_OLD_HOME_READ_ONLY"


async def test_home_heartbeat_marks_the_new_home_started():
    await _move_home()
    result, _tasks = await awaken(A, session_id="home")
    assert result["session_id"] == "B"
    assert await _started("B") == [1]


async def test_home_heartbeat_without_a_home_creates_one_through_the_records():
    await seed("A")
    assert await async_db.session_service.set_home("A", A, True)
    await async_db.session_service.check_old_home("A", mark_started=True, requester=None)
    assert await async_db.session_service.set_home("A", A, False)
    result, _tasks = await awaken(A, session_id="home")
    created = result["session_id"]
    assert created.startswith(f"home_{A.agent_id}_")
    assert await _started(created) == [1]
    assert await async_db.session_service.is_old_home("A")


async def test_home_heartbeat_for_a_soul_that_never_had_a_home_tracks_the_first_one():
    """從沒設過家的靈魂由心跳建第一個家：記一筆只記新家（第 0 筆）並記開始用，換走後是舊家."""
    await seed("X")
    result, _tasks = await awaken(A, session_id="home")
    created = result["session_id"]
    assert await _started(created) == [1]
    assert await async_db.session_service.set_home("X", A, True)
    assert await async_db.session_service.is_old_home(created)


async def test_home_heartbeat_refuses_a_home_replaced_after_it_was_read(monkeypatch):
    """讀到家之後才被換家：那段已經是舊家，心跳不在裡面開新的一輪（審查 J9）."""
    await _move_home()
    stale = SimpleNamespace(session={"id": "A"})
    monkeypatch.setattr(
        async_db.session_service, "read_home_snapshot", AsyncMock(return_value=stale)
    )
    before = await raw_row("A")
    result, tasks = await awaken(A, session_id="home")
    assert tasks.tasks == []
    assert await raw_row("A") == before
    assert isinstance(result, ToukaException)
    assert result.code.name == "SESSION_OLD_HOME_READ_ONLY"


async def test_awaken_on_an_unused_new_home_marks_it_started():
    """指定新家的編號一樣算開始用（審查 J10）."""
    await _move_home()
    result, _tasks = await awaken(A, session_id="B")
    assert result["session_id"] == "B"
    assert await _started("B") == [1]


async def test_retrigger_on_an_unused_new_home_marks_it_started():
    await _move_home()
    tasks = BackgroundTasks()
    result = await hb.retrigger_heartbeat(
        hb.HeartbeatRetriggerRequest(agent_id=A, session_id="B"), request(), tasks, HUMAN
    )
    assert result["status"] == "accepted"
    assert await _started("B") == [1]


async def test_the_default_heartbeat_channel_is_checked_too():
    """防線：頻道若有舊家紀錄（現在離開頻道家不建紀錄，這裡直接寫一筆），預設頻道那一支也不
    在裡面開新的一輪（審查 J7、第 2 輪 K7）."""
    channel = await async_db.session_service.open_channel_session("heartbeat", A, title="Pulse")
    async with async_db.get_async_db() as db:
        await db.execute(
            "INSERT INTO soul_home_transitions "
            "(agent_id, old_session, new_session, created_at, updated_at) "
            "VALUES (?, ?, NULL, 1, 1)",
            (A.agent_id, channel),
        )
        await db.commit()
    before = await raw_row(channel)
    result, tasks = await awaken(A)
    assert tasks.tasks == []
    assert await raw_row(channel) == before
    assert isinstance(result, ToukaException)
    assert result.code.name == "SESSION_OLD_HOME_READ_ONLY"


async def web_turn_in_the_home(monkeypatch, *, words=("half",), incognito=False):
    """主人在靈魂的家開一輪網頁回覆，停在做到一半；回（放行用的 Held, 緩衝）."""
    user_only = {
        "messages": {"u": {"id": "u", "role": "user", "content": "hi", "parentId": None}},
        "currentId": "u",
    }
    await seed(tree=user_only, is_home=True, home_for_agent=A.agent_id)
    monkeypatch.setattr(dispatcher_mod, "record_working_brain", Mock())
    monkeypatch.setattr(dispatcher_mod, "_maybe_trim_after_chat", AsyncMock())
    held = Held([text(word) for word in words])
    use(monkeypatch, held.gen)
    revision = (await async_db.session_service.read_persistence_snapshot("chat", HUMAN)).revision
    ctx = PipelineContext(session_id="chat", identity=A, agent_id=A.agent_id, is_toukasoul=True)
    ctx.update({
        "resumable_stream": True, "ui_requester": HUMAN, "ui_authorized": True,
        "human_principal_id": HUMAN.agent_id, "incognito": incognito,
    })
    nodes = {"user_parent_id": "u", "assistant_node_id": "reply"}
    kept = {"mode": "persistent", "revision": revision}
    reply = OpenAIChatRequest(
        model="synthetic-model", messages=[{"role": "user", "content": "hi"}], stream=True,
        session_id="chat", incognito=incognito,
        ui_persistence=nodes | ({"mode": "incognito"} if incognito else kept),
    )
    await dispatcher_mod.dispatch_request("synthetic-model", reply, A, "r", 0.0, ctx)
    await held.reached.wait()
    return held, hb.stream_buffer_service


async def test_a_running_reply_is_saved_after_a_heartbeat_wanted_the_same_home(monkeypatch):
    """真的緩衝、dispatcher 與 ``/awaken``：忙時一個字都不寫，那一輪照樣存得進去（ADR-0372）."""
    held, buffer = await web_turn_in_the_home(monkeypatch)
    skipped = Mock()
    monkeypatch.setattr(hb, "record_heartbeat_skipped", skipped)
    try:
        before = await raw_row()
        result, tasks = await awaken(A, session_id="chat")
        assert result["status"] == "deferred" and tasks.tasks == []
        skipped.assert_not_called()
        assert await raw_row() == before
        after_turn.reload_all()  # 那一輪之後自己開跑的在 test_heartbeat_deferred
        held.gate.set()
        await settled(buffer, "chat")
        assert terminal_of(buffer, "chat")["persistence"]["status"] == "saved"
    finally:
        buffer._streams.pop("chat", None)
    stored = json.loads((await raw_row())["messages"])
    assert stored["currentId"] == "reply" and set(stored["messages"]) == {"u", "reply"}
    closing_saves._waiting.clear()  # 畫面也存好了（剪裁是假的，沒有人替它放掉）
    result, tasks = await awaken(A, session_id="chat")  # 做完之後照常
    assert result["status"] == "accepted" and len(tasks.tasks) == 1


@pytest.mark.parametrize("case", ["starts", "busy", "no_model", "ordinary"])
async def test_the_unfinished_entry_goes_when_its_rerun_really_starts(monkeypatch, case):
    """回了 202 之後才忙起來（或沒有模型）：一個脈衝都沒跑，「上次沒做完」那筆留著可以再按."""
    await seed()
    monkeypatch.delattr(hb.autonomy_service, "clear_interrupted_run")  # 用真的那一個
    runs = [{"session_id": "chat", "agent": "ScopeA"}, {"session_id": None, "agent": "ScopeB"}]
    monkeypatch.setattr(hb.autonomy_service, "_interrupted_runs", list(runs))
    seen = []

    async def body():
        # 送給模型之前就拿掉了：跑很久時畫面不會叫人再按一次
        seen.append(hb.autonomy_service.get_interrupted_runs())
        yield 'data: {"choices":[{"delta":{"content":"synthetic response"}}]}\n\n'

    pulse_dependencies(monkeypatch, body)
    monkeypatch.setattr(hb.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(hb, "record_heartbeat_skipped", Mock())
    buffer = StreamBufferService()
    monkeypatch.setattr(hb.home_handover, "stream_buffer_service", buffer)
    if case == "ordinary":  # 一般的心跳不是重跑那一筆
        _result, tasks = await awaken(A, session_id="chat")
    else:
        tasks = BackgroundTasks()
        result = await hb.retrigger_heartbeat(
            hb.HeartbeatRetriggerRequest(agent_id=A, session_id="chat", pulse_count=2),
            request(), tasks, HUMAN,
        )
        assert result["status"] == "accepted"
    assert hb.autonomy_service.get_interrupted_runs() == runs
    if case == "no_model":
        monkeypatch.setattr(hb, "_pulse_model_name", lambda *_: None)
    waiting = buffer.pending_request("chat", HUMAN) if case == "busy" else contextlib.nullcontext()
    with waiting:
        await tasks()
        after_turn.discard("chat", "stopped")  # 剩下的在等；不留給別的測試
    left = runs[1:] if case == "starts" else runs
    assert hb.autonomy_service.get_interrupted_runs() == left
    assert seen == [left] * {"starts": 2, "ordinary": 1}.get(case, 0)


@pytest.mark.parametrize("stage", ["streaming", "waiting"])
@pytest.mark.parametrize("incognito", [True, False])
async def test_somebodys_incognito_turn_does_not_hold_a_heartbeat(monkeypatch, stage, incognito):
    """無痕不存檔，沒有會被移走的基底：填心跳頻道編號的無痕請求不能讓別人的靈魂一直等."""
    await seed()
    dispatch = pulse_dependencies(monkeypatch, text_body)
    monkeypatch.setattr(hb, "record_heartbeat_skipped", Mock())
    stranger = AgentIdentity.for_role("stranger", "normal", is_human=True)
    buffer = StreamBufferService()
    monkeypatch.setattr(hb.home_handover, "stream_buffer_service", buffer)
    fields = {"mode": "incognito", "user_parent_id": "x", "assistant_node_id": "y"}
    if stage == "streaming":
        await buffer.create("chat", identity=stranger, admission=(
            IncognitoStreamAdmission(**fields) if incognito
            else PersistedStreamAdmission(**{**fields, "mode": "persistent"}, revision="r")
        ))
        waiting = contextlib.nullcontext()
    else:
        waiting = buffer.pending_request("chat", stranger, incognito=incognito)
    rerun = BackgroundTasks()
    with waiting:
        result, tasks = await awaken(A, session_id="chat")
        await tasks()
        again = await attempt(hb.retrigger_heartbeat(
            hb.HeartbeatRetriggerRequest(agent_id=A, session_id="chat"), request(), rerun, HUMAN
        ))
    if incognito:
        assert result["status"] == "accepted" and dispatch.await_count == 1
        assert "synthetic response" in (await raw_row())["messages"]
        assert again["status"] == "accepted" and len(rerun.tasks) == 1
    else:
        assert result["status"] == "deferred" and dispatch.await_count == 0
        assert again.code.name == "SESSION_TURN_RUNNING" and rerun.tasks == []


async def test_a_running_reply_is_saved_after_an_outsider_wrote_into_the_same_home(monkeypatch):
    """SNS 在家模式用靈魂的身分寫進家：歸屬與範圍都不變，那一輪插在外人的訊息之前（ADR-0372）."""
    held, buffer = await web_turn_in_the_home(monkeypatch)
    try:
        await SNSGatewayService._save_user_message("chat", "from outside", A)
        await SNSGatewayService._save_reply("chat", "to outside", A, {})
        outside = json.loads((await raw_row())["messages"])
        held.gate.set()
        await settled(buffer, "chat")
        assert terminal_of(buffer, "chat")["persistence"]["status"] == "failed"
    finally:
        buffer._streams.pop("chat", None)
    row = await raw_row()
    stored = json.loads(row["messages"])
    line = TreeMessageManager.get_linear_path(stored)
    assert [node["content"] for node in line] == ["hi", "half done", "from outside", "to outside"]
    assert stored["currentId"] == outside["currentId"] and row["is_home"] == 1
    assert (row["agent_id"], row["owner_user_id"]) == (A.agent_id, HUMAN.agent_id)
