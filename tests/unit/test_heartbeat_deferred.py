"""心跳忙時延後：真的資料庫、串流緩衝、dispatcher 與 ``/awaken``（ADR-0393）.

- 五種忙（網頁串流、請求在等、等畫面存檔、另一次心跳、社群回覆）：一個字都不寫、不跑，那一種
  結束就自己開跑。畫面還沒把富版存好時不開跑，存好後那一則的步驟與卡片都在；失敗的那一則也等。
- 開跑時整套重查：登入過期、停權、換主人、重置、換家、配額用完、對話刪掉。
- 跑到一半有人說話：停下，剩下的接著數；整次只記一筆結束，標記留到做完。
- 重新觸發跑剩下的次數；按停止時在等的全部取消。
- 跑到一半 Touka 關機：列在「上次沒做完的事」。從在等到第一個脈衝，「有沒有工作在跑」都算得到。
- 和存檔點（ADR-0364）、只送有變的存檔（ADR-0387）接在一起：做到一半的留著、剩下的照樣之後跑；
  沒存成的那一則由誰補、在等的心跳什麼時候跑。
全部離線：SQLite 只在測試沙盒，模型是假的。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
from functools import partial
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import BackgroundTasks
from src import main
from src.core.exceptions import ErrorCode, ToukaException
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.session_persistence import PersistedStreamAdmission
from src.routers import heartbeat as hb
from src.routers import ui_sessions
from src.services import after_turn as after_turn_mod
from src.services import chat_trim_wait, destructive_ops, proxy_service, turn_checkpoints
from src.services import dispatcher as dispatcher_mod
from src.services.active_work import active_work_counts
from src.services.after_turn import after_turn
from src.services.autonomy import autonomy_service
from src.services.chat_trim_wait import closing_saves
from src.services.continuity_events import heartbeat_run_key
from src.services.home_handover import conversation_busy
from src.services.reply_in_flight import replying
from src.services.rhythm_service import rhythm_service
from src.services.running_commands import running_commands, soul_scope, user_scope
from src.services.session_split import split_session
from src.services.stream_buffer_service import stream_buffer_service
from src.utils import async_db, user_intent
from src.utils.history_manager import TreeMessageManager
from src.utils.task_utils import cancel_all_background_tasks
from src.utils.time_utils import format_epoch_to_taipei, get_current_epoch

from tests.helpers.bare_request import bare_request
from tests.support.session_scope import HUMAN, TREE, A, attempt, raw_row, seed, ui_save
from tests.support.session_scope import scope_db as scope_db
from tests.unit.test_heartbeat_session_scope_security import (
    awaken,
    pulse_dependencies,
    request,
    text_body,
    web_turn_in_the_home,
)
from tests.unit.test_heartbeat_session_scope_security import heartbeat_gates as heartbeat_gates
from tests.unit.test_turn_checkpoints import terminal_of

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

pytestmark = [
    pytest.mark.asyncio, pytest.mark.usefixtures("scope_db", "heartbeat_gates", "quiet_run"),
]
_real_sleep = asyncio.sleep
_real_trim = dispatcher_mod._maybe_trim_after_chat
ANSWER = "synthetic response"


@pytest.fixture
def quiet_run(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """綁上忙不忙的判斷（正式程式在啟動時綁）；記錄、健康檢查、剪裁與前情維護換成假的."""
    after_turn.bind(partial(conversation_busy, incognito=False))
    monkeypatch.setattr(closing_saves, "_waiting", {})
    monkeypatch.setattr(closing_saves, "_next", {})
    monkeypatch.setattr(autonomy_service, "_interrupted_runs", [])
    autonomy_service.scan_and_clear_interrupted()  # 別的測試留在沙盒裡的標記
    monkeypatch.setattr(hb.model_manager, "check_models_health", AsyncMock())
    monkeypatch.setattr(hb, "asyncio", SimpleNamespace(sleep=AsyncMock()))  # 脈衝之間的 3 秒
    monkeypatch.setattr(dispatcher_mod.sliding_window_service, "check_and_trim", AsyncMock())
    for module in (hb, dispatcher_mod):
        monkeypatch.setattr(module.home_handover, "schedule", Mock())
        monkeypatch.setattr(module.recall_service, "after_change", Mock())
    logs = SimpleNamespace(started=Mock(), finished=Mock(), skipped=Mock())
    monkeypatch.setattr(hb, "record_heartbeat_started", logs.started)
    monkeypatch.setattr(hb, "record_heartbeat_finished", logs.finished)
    monkeypatch.setattr(hb, "record_heartbeat_skipped", logs.skipped)
    yield logs
    after_turn.reload_all()
    stream_buffer_service._streams.pop("chat", None)
    stream_buffer_service._pending.pop("chat", None)


async def until(ready: Any, seconds: float = 5.0) -> None:
    for _ in range(int(seconds / 0.01)):
        if ready():
            return
        await _real_sleep(0.01)
    pytest.fail("nothing happened in time")


async def nothing_happens() -> None:
    for _ in range(15):
        await _real_sleep(0.01)


async def said(sid: str = "chat") -> list[tuple[str, str]]:
    row = await raw_row(sid)
    line = TreeMessageManager.get_linear_path(json.loads(row["messages"]))
    return [(node["role"], node["content"]) for node in line]


async def wakings(sid: str = "chat") -> list[str]:
    return [text for role, text in await said(sid) if role == "user" and "wake" in text]


def reasons(logs: SimpleNamespace) -> list[str]:
    return [call.args[1] for call in logs.skipped.call_args_list]


def finished(logs: SimpleNamespace) -> list[tuple[str, int, int]]:
    calls = [call.kwargs for call in logs.finished.call_args_list]
    return [(c["end"], c["pulses_done"], c["pulses_total"]) for c in calls]


def mark() -> dict[str, Any]:
    return dict(autonomy_service._load_logs(A).get("heartbeat_in_flight") or {})


# ── 五種忙 ───────────────────────────────────────────────────────────


@contextlib.asynccontextmanager
async def web_stream(_patch: Any) -> AsyncIterator[None]:
    fields = {"mode": "persistent", "user_parent_id": "u", "assistant_node_id": "z"}
    entry = await stream_buffer_service.create(
        "chat", identity=HUMAN, admission=PersistedStreamAdmission(**fields, revision="r")
    )
    yield
    await stream_buffer_service.finish("chat", "error", stream_id=entry.stream_id)


@contextlib.asynccontextmanager
async def waiting_request(_patch: Any) -> AsyncIterator[None]:
    with stream_buffer_service.pending_request("chat", HUMAN):
        yield


@contextlib.asynccontextmanager
async def closing_save(_patch: Any) -> AsyncIterator[None]:
    revision = (await async_db.session_service.read_persistence_snapshot("chat", HUMAN)).revision
    waiter = closing_saves.register("chat", revision, "a", HUMAN)
    trim = asyncio.create_task(_real_trim("chat", waiter))
    await _real_sleep(0.05)
    yield
    closing_saves.saved("chat")
    await trim


@contextlib.asynccontextmanager
async def another_heartbeat(patch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    gate, reached = asyncio.Event(), asyncio.Event()

    async def held() -> AsyncIterator[str]:
        reached.set()
        await gate.wait()
        async for frame in text_body():
            yield frame

    pulse_dependencies(patch, held)
    _result, tasks = await awaken(A, session_id="chat")
    running = asyncio.create_task(tasks())
    await reached.wait()
    yield
    gate.set()
    await running


@contextlib.asynccontextmanager
async def social_reply(_patch: Any) -> AsyncIterator[None]:
    with replying("chat"):
        yield


BUSY = [web_stream, waiting_request, closing_save, another_heartbeat, social_reply]


@pytest.mark.parametrize("busy", BUSY, ids=lambda one: one.__name__)
async def test_a_busy_conversation_gets_its_heartbeat_when_that_turn_ends(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace, busy: Any
) -> None:
    await seed()
    pulse_dependencies(monkeypatch, text_body)
    async with busy(monkeypatch):
        before = await raw_row()
        result, tasks = await awaken(A, session_id="chat")
        assert (result["status"], result["session_id"]) == ("deferred", "chat")
        assert tasks.tasks == [] and after_turn.counts() == 1
        await nothing_happens()
        assert await raw_row() == before, "written while somebody else's turn was running"
    await until(lambda: not after_turn.counts())
    await until(lambda: len(quiet_run.finished.call_args_list) == 1 + (busy is another_heartbeat))
    line = await said()
    assert line[-1] == ("assistant", ANSWER) and "wake" in line[-2][1]
    assert len(await wakings()) == 1 + (busy is another_heartbeat)
    assert quiet_run.skipped.call_args_list == []


async def test_the_delayed_prompt_says_when_it_really_runs(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """時間是真正開跑的；多一句原本幾點。那一句不是排程的人寫的，重新觸發取原意時不帶."""
    await seed()
    pulse_dependencies(monkeypatch, text_body)
    now = [get_current_epoch() - 1800.0]
    monkeypatch.setattr(hb, "get_current_epoch", lambda: now[0])
    asked_at = format_epoch_to_taipei(now[0])[0][11:16]
    with stream_buffer_service.pending_request("chat", HUMAN):
        await awaken(A, session_id="chat")
        now[0] += 1800.0
    await until(lambda: quiet_run.finished.called)
    (prompt,) = await wakings()
    head, note, blank, body = prompt.split("\n")
    assert format_epoch_to_taipei(now[0])[0][:16] in head and (blank, body) == ("", "wake")
    assert note == user_intent.HEARTBEAT_INIT_NOTE + (
        f"（原本是 {asked_at}，那時這段對話有一輪在跑，延到現在。）"
    )
    intent = user_intent.retrigger_intent([{"role": "user", "content": prompt}])
    assert intent.messages == ("wake",)


RICH = {"id": "reply", "role": "assistant", "content": "half done", "parentId": "u",
        "childrenIds": [], "steps": [{"id": "c", "tool": "exec"}],
        "turnFiles": {"files": [{"path": "a.py"}]}}


async def screen_saves_the_rich_reply(content: str) -> None:
    tree = json.loads((await raw_row())["messages"])
    tree["messages"]["reply"] = {**tree["messages"]["reply"], **RICH, "content": content}
    assert (await ui_save(messages=tree)).persistence.status == "saved"


@pytest.mark.parametrize("ending", ["done", "failed"])
async def test_the_heartbeat_waits_until_the_screen_saved_the_reply(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace, ending: str
) -> None:
    held, buffer = await web_turn_in_the_home(monkeypatch)
    monkeypatch.setattr(dispatcher_mod, "_maybe_trim_after_chat", _real_trim)
    register = Mock(side_effect=closing_saves.register)
    monkeypatch.setattr(closing_saves, "register", register)
    pulse_dependencies(monkeypatch, text_body)
    assert (await awaken(A, session_id="home"))[0]["status"] == "deferred"
    if ending == "failed":
        held.fail = RuntimeError("synthetic")
    held.gate.set()
    await until(lambda: terminal_of(buffer, "chat") is not None)
    await nothing_happens()
    assert terminal_of(buffer, "chat")["persistence"]["status"] == "saved"
    assert await wakings() == [] and after_turn.counts() == 1
    await screen_saves_the_rich_reply("half done")
    await until(lambda: quiet_run.finished.called)
    stored = json.loads((await raw_row())["messages"])["messages"]
    assert stored["reply"]["steps"] == RICH["steps"]
    assert stored["reply"]["turnFiles"] == RICH["turnFiles"]
    assert (await said())[-1] == ("assistant", ANSWER) and len(await wakings()) == 1
    register.assert_called_once()  # 一輪只登記一次


async def _saved_revision() -> str:
    return (await async_db.session_service.read_persistence_snapshot("chat", HUMAN)).revision


async def test_a_reply_without_text_is_saved_by_the_screen_first(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """伺服器沒存的那一輪由畫面用原本的版本自己存：心跳先寫的話，它就存不進去."""
    held, buffer = await web_turn_in_the_home(monkeypatch, words=())
    held.after = []
    pulse_dependencies(monkeypatch, text_body)
    base = await _saved_revision()
    assert (await awaken(A, session_id="home"))[0]["status"] == "deferred"
    held.gate.set()
    await until(lambda: terminal_of(buffer, "chat") is not None)
    await nothing_happens()
    assert terminal_of(buffer, "chat")["persistence"] == {"status": "skipped", "reason": "no_text"}
    assert await wakings() == [] and after_turn.counts() == 1
    tree = json.loads((await raw_row())["messages"])
    tree["messages"]["reply"] = {**RICH, "content": ""}
    tree["currentId"] = "reply"
    assert (await ui_save(messages=tree, revision=base)).persistence.status == "saved"
    await until(lambda: quiet_run.finished.called)
    assert len(await wakings()) == 1


@pytest.mark.parametrize("ending", ["no text", "failed"])
async def test_an_incognito_reply_never_holds_the_heartbeat(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace, ending: str
) -> None:
    """無痕的畫面不會再存：同一段對話有心跳在等時，它結束也不登記等待."""
    held, buffer = await web_turn_in_the_home(monkeypatch, words=(), incognito=True)
    held.after = []
    if ending == "failed":
        held.fail = RuntimeError("synthetic")
    pulse_dependencies(monkeypatch, text_body)
    register = Mock(side_effect=closing_saves.register)
    monkeypatch.setattr(closing_saves, "register", register)
    with stream_buffer_service.pending_request("chat", HUMAN):  # 別的分頁那一輪：心跳在等它
        await _put_off()
        held.gate.set()
        await until(lambda: terminal_of(buffer, "chat") is not None)
        saved = terminal_of(buffer, "chat")["persistence"]
        assert saved == {"status": "skipped", "reason": "incognito"}
        assert after_turn.counts() == 1
    register.assert_not_called()
    await until(lambda: quiet_run.finished.called)


class _Sent:
    """網頁送出的一則（只有共同入口會看的欄位）."""

    session_id, ui_persistence = "chat", {"mode": "persistent"}


async def _blocked(
    patch: pytest.MonkeyPatch, code: ErrorCode, *, incognito: bool = False
) -> tuple[asyncio.Task[Any], asyncio.Event]:
    """一則停在送模型之前的請求；放行後照 ``code`` 被拒."""
    reached, gate = asyncio.Event(), asyncio.Event()

    async def refuse(*_args: Any) -> None:
        reached.set()
        await gate.wait()
        raise ToukaException(code)

    patch.setattr(proxy_service.pipeline, "execute", refuse)
    ctx = PipelineContext(ui_requester=HUMAN, identity=HUMAN, incognito=incognito)
    sent = asyncio.create_task(attempt(proxy_service.process_proxy_request(_Sent(), ctx)))
    await reached.wait()
    return sent, gate


async def test_a_message_a_hook_blocked_is_taken_out_before_the_heartbeat_reads(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """畫面先存你那一則，被擋下後拿掉再存一次（ADR-0292 決定 14）：在等的心跳看不到它."""
    await seed()
    before = json.loads((await raw_row())["messages"])
    said_it = TreeMessageManager.append_node(before, "user", "blocked words")
    assert (await ui_save(messages=said_it)).persistence.status == "saved"
    base = await _saved_revision()
    dispatch = pulse_dependencies(monkeypatch, text_body)
    sent, gate = await _blocked(monkeypatch, ErrorCode.HOOK_PROMPT_BLOCKED)
    await _put_off()
    gate.set()
    assert (await sent).code is ErrorCode.HOOK_PROMPT_BLOCKED
    await nothing_happens()
    assert await wakings() == [] and after_turn.counts() == 1
    clean = json.loads(json.dumps(TREE))
    assert (await ui_save(messages=clean, revision=base)).persistence.status == "saved"
    await until(lambda: quiet_run.finished.called)
    request_ = dispatch.call_args.kwargs["request"]
    assert "blocked words" not in str([m.content for m in request_.messages])
    assert "blocked words" not in (await raw_row())["messages"] and len(await wakings()) == 1


@pytest.mark.parametrize(
    ("code", "incognito"),
    [(ErrorCode.PROMPT_STOPPED, False), (ErrorCode.HOOK_PROMPT_BLOCKED, True)],
)
async def test_only_a_blocked_message_the_screen_takes_out_holds_the_heartbeat(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace, code: ErrorCode, incognito: bool
) -> None:
    """別的拒絕畫面不會再存；無痕的不存檔，也不能拿別人的對話編號拖住他的心跳."""
    await seed()
    pulse_dependencies(monkeypatch, text_body)
    sent, gate = await _blocked(monkeypatch, code, incognito=incognito)
    with stream_buffer_service.pending_request("chat", HUMAN):
        await _put_off()
        gate.set()
        assert (await sent).code is code
        assert not closing_saves.is_waiting("chat")
    await until(lambda: quiet_run.finished.called)


async def test_a_blocked_message_registers_nothing_when_no_heartbeat_waits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed()
    sent, gate = await _blocked(monkeypatch, ErrorCode.HOOK_PROMPT_BLOCKED)
    gate.set()
    assert (await sent).code is ErrorCode.HOOK_PROMPT_BLOCKED
    assert not closing_saves.is_waiting("chat")


@pytest.mark.parametrize("waiting", [True, False])
async def test_a_failed_turn_waits_for_the_screen_only_when_something_waits(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace, waiting: bool
) -> None:
    """畫面沒來存：等到收尾本來的上限就開跑；沒有心跳在等時不登記."""
    monkeypatch.setattr(chat_trim_wait, "CLOSING_SAVE_WAIT_SECONDS", 0.05)
    held, buffer = await web_turn_in_the_home(monkeypatch)
    register = Mock(side_effect=closing_saves.register)
    monkeypatch.setattr(closing_saves, "register", register)
    pulse_dependencies(monkeypatch, text_body)
    if waiting:
        await awaken(A, session_id="home")
    held.fail = RuntimeError("synthetic")
    held.gate.set()
    await until(lambda: terminal_of(buffer, "chat") is not None)
    if waiting:
        await until(lambda: quiet_run.finished.called)
    assert register.call_count == int(waiting)
    assert len(await wakings()) == int(waiting) and not closing_saves.is_waiting("chat")


async def test_a_split_right_after_the_reply_is_told_to_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """子對話也等畫面存好：剛結束的那一兩秒切分先被回「有一輪在跑」，存好後就可以."""
    await seed()
    async with closing_save(monkeypatch):
        refused = await attempt(split_session(HUMAN, "chat", 0))
        assert refused.code.name == "SESSION_TURN_RUNNING"
    assert getattr(await attempt(split_session(HUMAN, "chat", 0)), "code", None) is None


# ── 開跑時整套重查 ───────────────────────────────────────────────────


async def _put_off(sid: str = "chat", **fields: Any) -> None:
    result, tasks = await awaken(A, session_id=sid, **fields)
    assert result["status"] == "deferred" and tasks.tasks == []


CHANGES = {
    "login_expired": (lambda u, _p: setattr(u, "refresh_token_exp", 1), ["owner_login_expired"]),
    "suspended": (lambda u, _p: setattr(u, "status", "suspended"), ["owner_login_expired"]),
    "new_owner": (lambda _u, _p: running_commands.call_off({soul_scope(A)}), []),
    "reset": (lambda _u, _p: destructive_ops.stop_heartbeats(A), []),
    "not_allowed": (lambda _u, p: p.setattr(hb.permission_service, "can_awaken", lambda _: 0), []),
    "no_quota": (lambda _u, p: p.setattr(hb.autonomy_service, "check_quota", lambda _: 0),
                 ["quota"]),
    "no_model": (lambda _u, p: p.setattr(hb, "get_active_brain", lambda _: None), ["no_brain"]),
}


@pytest.mark.parametrize("case", CHANGES)
async def test_what_changed_while_waiting_is_checked_again(
    monkeypatch: pytest.MonkeyPatch, scope_db: Any, quiet_run: SimpleNamespace, case: str
) -> None:
    await seed()
    dispatch = pulse_dependencies(monkeypatch, text_body)
    change, expected = CHANGES[case]
    with stream_buffer_service.pending_request("chat", HUMAN):
        await _put_off()
        before = await raw_row()
        change(scope_db.users[0], monkeypatch)
    await until(lambda: not after_turn.counts() and not after_turn.is_claimed("chat"))
    await nothing_happens()
    assert await raw_row() == before and dispatch.await_count == 0
    assert reasons(quiet_run) == expected


async def test_a_heartbeat_for_the_home_goes_to_the_new_home(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    await seed("old")
    await seed("new")
    pulse_dependencies(monkeypatch, text_body)
    rhythm_service.interrupt_session("new")  # 新家以前按過停止，不算這一次的
    rhythm_service.clear_interrupt("new")
    assert await async_db.session_service.set_home("old", A, True)
    with stream_buffer_service.pending_request("old", HUMAN):
        await _put_off("home")
        assert await async_db.session_service.set_home("new", A, True)
    await until(lambda: quiet_run.finished.called)
    assert await wakings("old") == [] and len(await wakings("new")) == 1
    assert finished(quiet_run) == [("completed", 1, 1)]
    assert not after_turn.is_claimed("old") and not after_turn.is_claimed("new")


async def test_a_deleted_conversation_is_not_made_again(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """刪除端點會丟掉在等的；就算漏了，開跑時也不照原編號建回來."""
    await seed()
    dispatch = pulse_dependencies(monkeypatch, text_body)
    with stream_buffer_service.pending_request("chat", HUMAN):
        await _put_off()
        async with async_db.get_async_db() as db:
            await db.execute("DELETE FROM user_sessions WHERE id = 'chat'")
            await db.commit()
    await until(lambda: not after_turn.counts() and not after_turn.is_claimed("chat"))
    assert await raw_row() is None and dispatch.await_count == 0


async def test_deleting_a_conversation_drops_what_waits_for_it(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    await seed()
    monkeypatch.setattr(ui_sessions.mission_boards, "forget_conversation_board", AsyncMock())
    with stream_buffer_service.pending_request("chat", HUMAN):
        await _put_off()
        snapshot = await async_db.session_service.read_persistence_snapshot("chat", HUMAN)
        await ui_sessions.delete_session("chat", snapshot.revision, HUMAN)
        assert after_turn.counts() == 0
    assert reasons(quiet_run) == []


async def test_a_person_who_speaks_first_goes_first(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """輪到之後、寫提示之前又有人說話：一個字都不寫，回去等；原本的時間不變."""
    await seed()
    pulse_dependencies(monkeypatch, text_body)
    person = stream_buffer_service.pending_request("chat", HUMAN)
    real = hb._refuse_old_home

    async def speaks_now(*args: Any) -> None:
        await real(*args)
        if not person_in:
            person_in.append(person.__enter__())

    person_in: list[object] = []
    with stream_buffer_service.pending_request("chat", HUMAN):
        await _put_off()
        (first,) = after_turn._waiting["chat"]
        monkeypatch.setattr(hb, "_refuse_old_home", speaks_now)
    await until(lambda: person_in and after_turn.counts() == 1)
    assert await wakings() == [] and after_turn._waiting["chat"][0].asked_at == first.asked_at
    person.__exit__(None, None, None)
    await until(lambda: quiet_run.finished.called)
    assert len(await wakings()) == 1


async def test_two_wakings_at_once_run_one_after_the_other(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    await seed()
    pulse_dependencies(monkeypatch, text_body)
    both = await asyncio.gather(*(awaken(A, session_id="chat") for _ in range(2)))
    assert sorted(result["status"] for result, _tasks in both) == ["accepted", "deferred"]
    for _result, tasks in both:
        await tasks()
    await until(lambda: quiet_run.finished.call_count == 2)
    roles = [role for role, _text in (await said())[-4:]]
    assert roles == ["user", "assistant", "user", "assistant"] and len(await wakings()) == 2
    assert finished(quiet_run) == [("completed", 1, 1)] * 2


async def test_three_schedules_in_the_same_minute_all_run(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """同一段對話同一分鐘有三個不同的排程：一個接一個跑，不會只剩兩個."""
    await seed()
    pulse_dependencies(monkeypatch, text_body)
    names = ("wake mail", "wake report", "wake deploy")
    started = []
    for name in names:
        payload = hb.HeartbeatAwakenRequest(
            token="synthetic-service-token", agent_id=A, session_mode="independent",
            session_id="chat", trigger="schedule", schedule_mode="daily", init_prompt=name,
        )
        tasks = BackgroundTasks()
        result = await hb.awaken_agent(
            payload, request(), tasks, auth_service=hb.get_auth_service(), _svc_token="x"
        )
        started.append((result["status"], tasks))
    assert [status for status, _tasks in started] == ["accepted", "deferred", "deferred"]
    await started[0][1]()
    await until(lambda: quiet_run.finished.call_count == 3)
    assert [text.rsplit("\n", 1)[1] for text in await wakings()] == list(names)
    assert reasons(quiet_run) == []


async def test_nothing_else_runs_between_looking_and_holding(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """看過不忙到佔住之間沒有讓出去：讓出去就會有兩個一起開跑."""
    await seed()
    pulse_dependencies(monkeypatch, text_body)
    look, hold, let_go = hb.home_handover.conversation_busy, after_turn.claim, []

    def looks(*args: Any, **kwargs: Any) -> bool:
        let_go.clear()
        asyncio.get_running_loop().call_soon(let_go.append, True)
        return look(*args, **kwargs)

    def holds(session_id: str) -> Any:
        assert let_go == []
        return hold(session_id)

    monkeypatch.setattr(hb.home_handover, "conversation_busy", looks)
    monkeypatch.setattr(after_turn, "claim", holds)
    result, tasks = await awaken(A, session_id="chat")
    await tasks()
    assert result["status"] == "accepted" and let_go == [True]
    assert finished(quiet_run) == [("completed", 1, 1)]


async def test_a_prompt_that_cannot_be_saved_lets_the_next_one_go(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed()
    failing = AsyncMock(return_value=False)
    monkeypatch.setattr(hb.session_service, "append_message_to_session", failing)
    result, tasks = await awaken(A, session_id="chat")
    assert result.code.name == "SESSION_SAVE_FAILED" and tasks.tasks == []
    assert not after_turn.is_claimed("chat")


@pytest.mark.parametrize("way", ["delayed", "the rest", "at once"])
async def test_there_is_always_work_to_count_until_it_ends(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace, way: str
) -> None:
    """更新 Touka 之前看「有沒有工作在跑」：檢查、看模型健康、換下一段時都不能剛好是零."""
    seen: list[int] = []

    async def takes_a_while() -> None:
        for _ in range(3):
            await _real_sleep(0.01)

    async def watch() -> None:
        while not quiet_run.finished.called:
            seen.append(active_work_counts(restoring=False).total)
            time.sleep(0.0001)  # 讓資料庫的執行緒跑：一直空轉的話，Linux 上 0.01 秒的一步要好幾秒
            await _real_sleep(0)

    monkeypatch.setattr(hb.model_manager, "check_models_health", takes_a_while)
    person = Person(monkeypatch, *([1] if way == "the rest" else []))
    if way == "the rest":
        await _three_pulses()
        watching = asyncio.create_task(watch())
        person.leaves()
    elif way == "at once":
        await seed()
        _result, tasks = await awaken(A, session_id="chat")
        watching = asyncio.create_task(watch())
        await _real_sleep(0.01)
        await tasks()
    else:
        await seed()
        with stream_buffer_service.pending_request("chat", HUMAN):
            await _put_off()
            watching = asyncio.create_task(watch())
            await _real_sleep(0.01)
    await asyncio.wait_for(watching, timeout=60)
    assert 0 not in seen and seen[-1] == 1 and len(seen) > 3
    assert active_work_counts(restoring=False).total == 0


# ── 種類 ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("fields", "kind"),
    [
        ({"trigger": "schedule", "schedule_mode": "interval"}, "schedule"),
        ({"trigger": "schedule", "schedule_mode": "daily"}, "schedule"),
        ({"trigger": "schedule", "schedule_mode": "once"}, "once"),
        ({"trigger": "manual"}, "manual"),
        ({}, "manual"),
    ],
)
async def test_what_kind_of_waking_waits(fields: dict[str, str], kind: str) -> None:
    await seed()
    with stream_buffer_service.pending_request("chat", HUMAN):
        await _put_off(**fields)
        assert [one.kind for one in after_turn._waiting["chat"]] == [kind]
        after_turn.reload_all()


async def test_the_ninth_one_is_skipped_as_busy(quiet_run: SimpleNamespace) -> None:
    await seed()
    once = {"trigger": "schedule", "schedule_mode": "once"}
    with stream_buffer_service.pending_request("chat", HUMAN):
        for _ in range(after_turn_mod.MAX_WAITING):
            await _put_off(**once)
        result, tasks = await awaken(A, session_id="chat", **once)
        assert result["status"] == "skipped" and tasks.tasks == []
        assert reasons(quiet_run) == ["busy"]
        assert quiet_run.skipped.call_args.kwargs == {"session_id": "chat"}
        after_turn.reload_all()


# ── 跑到一半 ─────────────────────────────────────────────────────────


class Person:
    """在指定的脈衝做到一半時說話；``leaves`` 之後那一輪才結束."""

    def __init__(self, patch: pytest.MonkeyPatch, *at: int) -> None:
        self.at, self.pulses, self.talking = set(at), 0, None
        self.dispatch = pulse_dependencies(patch, self.body)
        self.numbers: list[tuple[int, int]] = []

    async def body(self) -> AsyncIterator[str]:
        wake = self.dispatch.call_args.kwargs["context"].get("heartbeat_wake")
        self.numbers.append((wake.pulse, wake.total))
        self.pulses += 1
        if self.pulses in self.at:
            self.talking = stream_buffer_service.pending_request("chat", HUMAN)
            self.talking.__enter__()
        async for frame in text_body():
            yield frame

    def leaves(self) -> None:
        talking, self.talking = self.talking, None
        talking.__exit__(None, None, None)


async def _three_pulses() -> dict[str, Any]:
    await seed()
    result, tasks = await awaken(A, session_id="chat", pulse_count=3)
    assert result["status"] == "accepted"
    await tasks()
    return mark()


async def test_a_run_that_steps_aside_goes_on_counting(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    person = Person(monkeypatch, 1, 2)
    sidebar = Mock()
    monkeypatch.setattr(hb.activity_registry, "record_finished", sidebar)
    left = await _three_pulses()
    ((key, entry),) = left.items()
    assert (entry["done"], entry["total"], entry["session_id"]) == (1, 3, "chat")
    assert key == heartbeat_run_key("chat", entry["started_at"])
    # 在等的兩筆：這個脈衝寫的接回去、剩下的脈衝
    assert quiet_run.finished.call_args_list == [] and after_turn.counts() == 2
    person.leaves()
    await until(lambda: mark().get(key, {}).get("done") == 2 and after_turn.counts() == 2)
    person.leaves()
    await until(lambda: quiet_run.finished.called)
    assert person.numbers == [(1, 3), (2, 3), (3, 3)] and len(await wakings()) == 1
    assert finished(quiet_run) == [("completed", 3, 3)] and quiet_run.started.call_count == 1
    assert quiet_run.finished.call_args.kwargs["turns"] == 3
    assert quiet_run.finished.call_args.args[2] == quiet_run.started.call_args.args[2] == key
    noted = [call.args[1] for call in sidebar.call_args_list]
    assert mark() == {} and noted.count("heartbeat") == 3  # 側欄每一段都記


@pytest.mark.parametrize(
    ("case", "end"),
    [
        ("login_expired", "interrupted"), ("new_owner", "interrupted"), ("no_quota", "quota"),
        ("old_home", "interrupted"),
    ],
)
async def test_the_rest_is_checked_again_too(
    monkeypatch: pytest.MonkeyPatch, scope_db: Any, quiet_run: SimpleNamespace, case: str, end: str
) -> None:
    person = Person(monkeypatch, 1)
    assert await _three_pulses()
    if case == "old_home":
        checked = AsyncMock(return_value=True)
        monkeypatch.setattr(hb.session_service, "check_old_home", checked)
    else:
        CHANGES[case][0](scope_db.users[0], monkeypatch)
    person.leaves()
    await until(lambda: quiet_run.finished.called)
    assert finished(quiet_run) == [(end, 1, 3)] and mark() == {} and person.pulses == 1
    assert not after_turn.is_claimed("chat")


async def test_the_rest_survives_a_restart_as_unfinished(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """等的時候 Touka 重開：列在「上次沒做完的事」，按重新觸發跑剩下的次數."""
    Person(monkeypatch, 1)
    assert await _three_pulses()
    after_turn.reload_all()
    stream_buffer_service._pending.pop("chat", None)
    (entry,) = autonomy_service.scan_and_clear_interrupted()
    assert (entry["done"], entry["total"]) == (1, 3)
    loop = AsyncMock()
    monkeypatch.setattr(hb, "_process_heartbeat_loop", loop)
    assert await _again(loop) == 2


@pytest.mark.parametrize("reset", [False, True])
async def test_a_reset_while_the_rest_waits_leaves_nothing_unfinished(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace, reset: bool
) -> None:
    """你還在說話時重置了靈魂、Touka 接著當掉：重開後不列；沒動手就擋下的重置照列."""
    Person(monkeypatch, 1)
    assert await _three_pulses()
    destructive_ops.hold(A)
    if reset:
        destructive_ops.stop_heartbeats(A)
    destructive_ops.release(A)
    await nothing_happens()
    assert after_turn.has_waiting("chat") is not reset
    left = autonomy_service.scan_and_clear_interrupted()  # Touka 重開
    assert [(one["done"], one["total"]) for one in left] == ([] if reset else [(1, 3)])


@pytest.mark.parametrize("way", ["at once", "delayed", "the rest"])
@pytest.mark.parametrize("reset", [False, True])
async def test_a_shutdown_half_way_leaves_it_as_unfinished(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace, way: str, reset: bool
) -> None:
    """三種開跑方式，做到一半 Touka 關機：重開後都列得出來、剩幾個也對；重置過的不列."""
    stuck = asyncio.Event()

    async def never_ends() -> AsyncIterator[str]:
        stuck.set()
        await asyncio.Event().wait()
        yield ""

    done = 0
    if way == "the rest":
        person = Person(monkeypatch, 1)
        assert await _three_pulses()
        pulse_dependencies(monkeypatch, never_ends)
        person.leaves()
        done = 1
    else:
        await seed()
        pulse_dependencies(monkeypatch, never_ends)
        hold = stream_buffer_service.pending_request("chat", HUMAN)
        if way == "delayed":
            hold.__enter__()
        _result, tasks = await awaken(A, session_id="chat", pulse_count=3)
        if way == "delayed":
            hold.__exit__(None, None, None)
        else:
            running = asyncio.create_task(tasks())
    await stuck.wait()
    if reset:
        destructive_ops.stop_heartbeats(A)
    after_turn.bind(None)  # 關機的順序（main._cleanup_proxy_runtime）
    if way == "at once":  # 掛在請求上：伺服器結束時才被取消
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
    else:  # 剩下的那種多一個：上一個脈衝的補存還在等
        assert await cancel_all_background_tasks() == 1 + done
    left = [(run["done"], run["total"]) for run in autonomy_service.scan_and_clear_interrupted()]
    assert left == ([] if reset else [(done, 3)])
    assert destructive_ops.running_heartbeats(A) == []


# ── 和存檔點、只送有變的存檔接在一起 ───────────────────────────────────


LATE = 0.4  # 測試裡後端等多久才補存；太短時忙的電腦會搶在測試動手之前


def writes(*words: str, after: Any = None) -> Any:
    """一個脈衝寫這幾個字；``after`` 是寫完之後、收尾之前做的事."""

    async def body() -> AsyncIterator[str]:
        for word in words:
            yield f"data: {json.dumps({'choices': [{'delta': {'content': word}}]})}\n\n"
        if after is not None:
            await after()

    return body


async def replies(sid: str = "chat") -> list[str]:
    return [text for role, text in await said(sid) if role == "assistant"]


async def saved_replies(count: int) -> list[str]:
    for _ in range(500):
        if len(found := await replies()) >= count:
            return found
        await _real_sleep(0.01)
    return await replies()


async def test_a_pulse_cut_half_way_is_kept_and_what_is_left_runs_later(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """讓人先說話、接著跑到一半 Touka 重開：寫到一半的留在對話裡，重新觸發跑剩下的，也讀得到它."""
    stuck = asyncio.Event()

    async def never_ends() -> None:
        stuck.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(turn_checkpoints, "_interrupted", {})
    person = Person(monkeypatch, 1)
    assert await _three_pulses()
    pulse_dependencies(monkeypatch, writes("half a note", after=never_ends))
    person.leaves()
    await stuck.wait()
    after_turn.bind(None)
    assert await cancel_all_background_tasks() == 2  # 這次心跳、上一個脈衝的補存
    assert await replies() == ["answer A", ANSWER]

    assert len(await turn_checkpoints.merge_interrupted_turns()) == 1  # 重開
    (entry,) = autonomy_service.scan_and_clear_interrupted()
    assert (entry["done"], entry["total"]) == (1, 3)
    after_turn.bind(partial(conversation_busy, incognito=False))
    dispatch = pulse_dependencies(monkeypatch, text_body)
    tasks = BackgroundTasks()
    again = hb.HeartbeatRetriggerRequest(agent_id=A, session_id="chat")
    await hb.retrigger_heartbeat(again, request(), tasks, HUMAN)
    await tasks()
    assert await replies() == ["answer A", ANSWER, "half a note", ANSWER, ANSWER]
    assert finished(quiet_run) == [("cancelled", 1, 3), ("completed", 2, 2)]
    sent = [m.content for m in dispatch.await_args_list[0].kwargs["request"].messages]
    assert any("half a note" in one for one in sent)


async def test_what_a_pulse_wrote_comes_back_before_the_heartbeat_that_waited(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """脈衝跑的時候有人說話：它寫的先放回去，排在後面的心跳才開跑，也讀得到它."""
    monkeypatch.setattr(turn_checkpoints, "LATE_SAVE_SECONDS", LATE)
    await seed()
    person = stream_buffer_service.pending_request("chat", HUMAN)

    async def speaks() -> None:
        person.__enter__()
        tree = json.loads((await raw_row())["messages"])
        asked = TreeMessageManager.append_node(tree, "user", "are you there")
        assert (await ui_save(messages=asked)).persistence.status == "saved"

    pulse_dependencies(monkeypatch, writes("first note", after=speaks))
    _result, tasks = await awaken(A, session_id="chat")
    await tasks()
    assert finished(quiet_run) == [("completed", 1, 1)] and await replies() == ["answer A"]

    gate = asyncio.Event()
    pulse_dependencies(monkeypatch, writes("second note", after=gate.wait))
    await _put_off()
    person.__exit__(None, None, None)
    await until(lambda: hb.dispatch_request.await_count == 1)
    assert await replies() == ["answer A", "first note"]
    await _real_sleep(3 * LATE)  # 補存也到了：不會再放一次
    assert await replies() == ["answer A", "first note"]
    gate.set()
    assert await saved_replies(3) == ["answer A", "first note", "second note"]
    order = [text.rsplit("\n", 1)[-1] for _role, text in await said()]
    assert order[2:] == ["wake", "first note", "are you there", "wake", "second note"]
    assert finished(quiet_run)[1:] == [("completed", 1, 1)]


async def screen_sends_what_changed(revision: str, **patch: Any) -> Any:
    """畫面的收尾存檔只送有變的那幾則（ADR-0387）."""
    body = ui_sessions.SessionModel(
        id="chat", title="private title", updatedAt=2000, revision=revision, message_patch=patch
    )
    return await attempt(ui_sessions.save_session("chat", body, bare_request(), HUMAN))


async def _finished_turn(
    monkeypatch: pytest.MonkeyPatch, *, server_saved: bool
) -> tuple[Any, str]:
    """你那一輪做完、心跳在等；``server_saved=False`` 是後端當下沒存成的那種."""
    held, buffer = await web_turn_in_the_home(monkeypatch)
    monkeypatch.setattr(dispatcher_mod, "_maybe_trim_after_chat", _real_trim)
    monkeypatch.setattr(turn_checkpoints, "LATE_SAVE_SECONDS", LATE)
    if not server_saved:
        monkeypatch.setattr(dispatcher_mod, "_save_turn", AsyncMock(side_effect=OSError))
    base = await _saved_revision()
    assert (await awaken(A, session_id="home"))[0]["status"] == "deferred"
    held.gate.set()
    await until(lambda: terminal_of(buffer, "chat") is not None)
    assert terminal_of(buffer, "chat")["persistence"]["status"] == (
        "saved" if server_saved else "unknown"
    )
    return buffer, base


@pytest.mark.parametrize("server_saved", [True, False])
async def test_a_save_of_only_what_changed_lets_the_heartbeat_start(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace, server_saved: bool
) -> None:
    """畫面只送有變的：存好才開跑，接不上的那次不算；後端留著的那一份不會再補一則."""
    pulse_dependencies(monkeypatch, text_body)
    _buffer, base = await _finished_turn(monkeypatch, server_saved=server_saved)
    revision = await _saved_revision() if server_saved else base
    refused = await screen_sends_what_changed(revision, put={}, currentId="nowhere")
    assert refused.code is ErrorCode.VALIDATION_ERROR
    await nothing_happens()
    assert await wakings() == [] and after_turn.counts() == 1
    links = {} if server_saved else {"u": {"parentId": None, "childrenIds": ["reply"]}}
    result = await screen_sends_what_changed(
        revision, put={"reply": RICH}, links=links, currentId="reply"
    )
    assert result.persistence.status == "saved"
    await until(lambda: quiet_run.finished.called)
    assert await session_checkpoints() == 0
    await _real_sleep(2 * LATE)
    assert await replies() == ["half done", ANSWER] and len(await wakings()) == 1
    stored = json.loads((await raw_row())["messages"])["messages"]
    assert (stored["reply"]["steps"], stored["reply"]["turnFiles"]) == (
        RICH["steps"], RICH["turnFiles"],
    )  # fmt: skip


async def session_checkpoints() -> int:
    return len(await async_db.session_service.turn_checkpoints())


async def test_a_reply_nobody_saved_is_put_before_the_heartbeat_that_waited(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """後端沒存成、畫面也沒來存：上限一到心跳先跑，後端之後才補，放在它的提示前面."""
    monkeypatch.setattr(chat_trim_wait, "CLOSING_SAVE_WAIT_SECONDS", 0.05)
    pulse_dependencies(monkeypatch, text_body)
    await _finished_turn(monkeypatch, server_saved=False)
    await until(lambda: quiet_run.finished.called)
    assert await saved_replies(2) == ["half done", ANSWER]
    line = await said()
    assert [role for role, _text in line] == ["user", "assistant", "user", "assistant"]
    assert "wake" in line[2][1] and finished(quiet_run) == [("completed", 1, 1)]


# ── 重新觸發 ─────────────────────────────────────────────────────────


async def _again(loop: AsyncMock, **fields: Any) -> int:
    tasks = BackgroundTasks()
    again = hb.HeartbeatRetriggerRequest(agent_id=A, session_id="chat", **fields)
    result = await hb.retrigger_heartbeat(again, request(), tasks, HUMAN)
    assert result["status"] == "accepted" and after_turn.is_claimed("chat")
    await tasks()
    return loop.await_args.args[4]


@pytest.mark.parametrize(
    ("entry", "asked", "pulses"),
    [
        ({"total": 4, "done": 1}, None, 3),
        ({"total": 9, "done": 2}, None, 5),  # 上限照舊
        ({"total": 3}, None, 3),  # 舊版寫的標記沒有做到第幾個
        ({"total": 2, "done": 2}, None, 1),
        ({"total": "x", "done": None}, None, 1),
        (None, None, 1),
        ({"total": 4, "done": 1}, 1, 1),  # 有指定就照指定的
    ],
)
async def test_a_retrigger_runs_what_is_left(
    monkeypatch: pytest.MonkeyPatch, entry: dict[str, Any] | None, asked: int | None, pulses: int
) -> None:
    await seed()
    runs = [{"session_id": "other", "total": 5}] + ([{"session_id": "chat", **entry}]
                                                    if entry else [])
    monkeypatch.setattr(autonomy_service, "_interrupted_runs", runs)
    loop = AsyncMock()
    monkeypatch.setattr(hb, "_process_heartbeat_loop", loop)
    assert await _again(loop, **({} if asked is None else {"pulse_count": asked})) == pulses


async def test_a_retrigger_holds_the_conversation_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """按下去到開跑之間又來一次喚醒：排在後面，不會兩個一起跑；按第二下回 409."""
    await seed()
    again = hb.HeartbeatRetriggerRequest(agent_id=A, session_id="chat")
    tasks = BackgroundTasks()
    await hb.retrigger_heartbeat(again, request(), tasks, HUMAN)
    await _put_off()
    twice = await attempt(hb.retrigger_heartbeat(again, request(), BackgroundTasks(), HUMAN))
    assert twice.code.name == "SESSION_TURN_RUNNING"


class Again(Person):
    """每個脈衝記下審查員會看到的原意，與那一刻的角色（送模型用的、工具層讀的）."""

    def __init__(self, patch: pytest.MonkeyPatch, *at: int) -> None:
        super().__init__(patch, *at)
        self.intents: list[tuple[str, ...]] = []
        self.roles: list[tuple[str | None, str | None]] = []

    async def body(self) -> AsyncIterator[str]:
        sent = self.dispatch.call_args.kwargs
        self.intents.append(sent["context"]["user_intent"].messages)
        self.roles.append((sent["identity"].agent_role, sent["context"]["identity"].agent_role))
        async for frame in super().body():
            yield frame

    @staticmethod
    async def pressed(pulses: int, **state: Any) -> None:
        await seed()
        http, tasks = request(), BackgroundTasks()
        for key, value in state.items():
            setattr(http.state, key, value)
        again = hb.HeartbeatRetriggerRequest(agent_id=A, session_id="chat", pulse_count=pulses)
        await hb.retrigger_heartbeat(again, http, tasks, HUMAN)
        await tasks()


async def test_what_you_said_in_between_counts_for_the_rest_of_a_retrigger(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """原意是你最後說的話：讓你先說的那一句也算，審查員才看得到「先不要做了」."""
    person = Again(monkeypatch, 1)
    await person.pressed(2)
    row = json.loads((await raw_row())["messages"])
    said_it = TreeMessageManager.append_node(row, "user", "stop working on it")
    said_it = TreeMessageManager.append_node(said_it, "assistant", "all right")
    assert (await ui_save(messages=said_it)).persistence.status == "saved"
    person.leaves()
    await until(lambda: quiet_run.finished.called)
    assert person.intents == [("private A",), ("stop working on it",)]
    assert finished(quiet_run) == [("completed", 2, 2)]


async def test_a_schedule_keeps_its_own_intent_for_the_rest(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    person = Again(monkeypatch, 1)
    await _three_pulses()
    row = json.loads((await raw_row())["messages"])
    said_it = TreeMessageManager.append_node(row, "user", "something else")
    assert (await ui_save(messages=said_it)).persistence.status == "saved"
    person.leaves()
    await until(lambda: quiet_run.finished.called)
    assert person.intents == [("wake",)] * 3


@pytest.mark.parametrize("way", ["delayed", "the rest", "the rest of a retrigger"])
async def test_a_role_lowered_while_waiting_counts_from_there(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace, way: str
) -> None:
    """等的時候角色被調低（還能被叫醒）：之後每個脈衝都用新的，工具清單與執行前的檢查才照它."""
    person = Again(monkeypatch, *([] if way == "delayed" else [1, 2]))
    if way == "delayed":
        await seed()
        person.talking = stream_buffer_service.pending_request("chat", HUMAN)
        person.talking.__enter__()
        await _put_off(pulse_count=3)
    elif way == "the rest":
        await _three_pulses()
    else:
        await person.pressed(3)
    lowered = AgentIdentity.for_role(A.agent_id, "Base")
    monkeypatch.setattr(hb.identity_service, "get_identity", lambda _: lowered)
    before = person.pulses
    person.leaves()
    if before:  # 第二次讓人先之後也一樣
        await until(lambda: person.pulses == 2 and after_turn.counts() == 2)
        person.leaves()
    await until(lambda: quiet_run.finished.called)
    assert person.roles == [("Owner", "Owner")] * before + [("Base", "Base")] * (3 - before)
    assert finished(quiet_run) == [("completed", 3, 3)]


async def test_the_rest_stops_when_the_one_who_pressed_signed_out_everywhere(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    person = Again(monkeypatch, 1)
    started = running_commands.mark()
    await person.pressed(2, command_turn_mark=started, human_principal_id="the-presser")
    running_commands.call_off({user_scope("the-presser")})
    person.leaves()
    await until(lambda: quiet_run.finished.called)
    assert finished(quiet_run) == [("interrupted", 1, 2)] and person.pulses == 1


# ── 停止 ─────────────────────────────────────────────────────────────


async def test_a_stop_also_cancels_what_waits(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    _held, buffer = await web_turn_in_the_home(monkeypatch)
    pulse_dependencies(monkeypatch, text_body)
    await _put_off("home")
    stream_id = buffer.active_stream_id("chat")
    await ui_sessions.stop_session_tasks("chat", stream_id, HUMAN)
    await until(lambda: not buffer.is_busy("chat"))
    await nothing_happens()
    assert reasons(quiet_run) == ["stopped"] and await wakings() == []
    assert after_turn.counts() == 0


async def test_a_turn_that_ends_while_the_stop_is_still_working_starts_nothing(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """停止還在收拾這段對話的程式，那一輪就先收尾了：在等的這時已經取消."""
    await seed()
    pulse_dependencies(monkeypatch, text_body)
    person = stream_buffer_service.pending_request("chat", HUMAN)
    person.__enter__()
    await _put_off()
    loop, cleaning, clean = asyncio.get_running_loop(), asyncio.Event(), threading.Event()

    def still_cleaning(*_args: Any) -> int:
        loop.call_soon_threadsafe(cleaning.set)
        clean.wait(5)
        return 0

    monkeypatch.setattr(ui_sessions, "terminate_processes", still_cleaning)
    stopping = asyncio.create_task(ui_sessions.stop_session_tasks("chat", None, HUMAN))
    await cleaning.wait()
    person.__exit__(None, None, None)
    await nothing_happens()
    clean.set()
    await stopping
    assert reasons(quiet_run) == ["stopped"] and await wakings() == []


async def test_stopping_a_request_that_has_not_started_cancels_what_waits(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    await seed()
    pulse_dependencies(monkeypatch, text_body)
    with stream_buffer_service.pending_request("chat", HUMAN):
        await _put_off()
        await ui_sessions.stop_session_tasks("chat", None, HUMAN)
    await nothing_happens()
    assert reasons(quiet_run) == ["stopped"] and await wakings() == []


async def test_somebody_who_cannot_open_the_conversation_cancels_nothing(
    quiet_run: SimpleNamespace,
) -> None:
    await seed()
    stranger = AgentIdentity.for_role("stranger", "normal", is_human=True)
    with stream_buffer_service.pending_request("chat", HUMAN):
        await _put_off()
        with stream_buffer_service.pending_request("chat", stranger, incognito=True):
            await attempt(ui_sessions.stop_session_tasks("chat", None, stranger))
        await attempt(ui_sessions.stop_session_tasks("chat", None, stranger))
        assert after_turn.counts() == 1 and reasons(quiet_run) == []
        after_turn.reload_all()


async def test_a_stop_ends_the_rest_of_a_run(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    person = Person(monkeypatch, 1)
    assert await _three_pulses()
    await ui_sessions.stop_session_tasks("chat", None, HUMAN)
    assert finished(quiet_run) == [("interrupted", 1, 3)] and mark() == {}
    person.leaves()
    await nothing_happens()
    assert person.pulses == 1


async def test_a_stop_while_it_is_getting_ready_still_counts(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """已經輪到、還沒登記為在跑的那一小段按了停止：開跑時認得，不送給模型."""
    await seed()
    dispatch = pulse_dependencies(monkeypatch, text_body)
    result, tasks = await awaken(A, session_id="chat")
    assert result["status"] == "accepted"
    await ui_sessions.stop_session_tasks("chat", None, HUMAN)
    await tasks()
    assert dispatch.await_count == 0 and finished(quiet_run) == [("interrupted", 0, 1)]


@pytest.mark.parametrize("rest", [False, True])
async def test_a_stop_during_the_checks_still_counts(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace, rest: bool
) -> None:
    """輪到之後、還在重查的那一小段按了停止：在等的那筆已經取走，靠輪到那一刻的起點認得."""
    person = Person(monkeypatch, *([1] if rest else []))
    real, stopped = hb._refuse_old_home, []

    async def stop_now(*args: Any) -> None:
        await real(*args)
        if not stopped:
            stopped.append(await ui_sessions.stop_session_tasks("chat", None, HUMAN))

    if rest:
        await _three_pulses()
        monkeypatch.setattr(hb, "_refuse_old_home", stop_now)
        person.leaves()
    else:
        await seed()
        with stream_buffer_service.pending_request("chat", HUMAN):
            await _put_off()
            monkeypatch.setattr(hb, "_refuse_old_home", stop_now)
    await until(lambda: quiet_run.finished.called)
    assert stopped and person.pulses == int(rest)
    assert finished(quiet_run) == [("interrupted", 1, 3) if rest else ("interrupted", 0, 1)]


# ── 啟動 ─────────────────────────────────────────────────────────────


async def test_touka_binds_the_rule_when_it_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    """真的啟動與關機流程：沒綁就永遠不開跑；無痕的也算忙的話，會被它一直擋著."""
    await seed()
    after_turn.bind(None)
    monkeypatch.setattr(main.bot_service, "start_bots", AsyncMock())
    async with main.lifespan(main.app):
        busy = after_turn._busy
        assert busy is not None and not busy(A, "chat")
        with stream_buffer_service.pending_request("chat", HUMAN, incognito=True):
            assert not busy(A, "chat")
        with stream_buffer_service.pending_request("chat", HUMAN):
            assert busy(A, "chat")
    assert after_turn._busy is None
