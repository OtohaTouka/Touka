"""背景指令做完會通知（A5）：只告訴開指令的那段對話、只當資料、不走插話.

- 結束時記下結果、結束碼、遮過金鑰的最後一行；不帶指令本身。
- 接在下一個真的回給模型的工具結果後面（畫面事件與存檔的工具紀錄不帶），取一次就沒有了。
- 靈魂自己停的、叫停、重置、那一輪結束不通知；人從畫面停的、整段對話按停止的說「使用者停的」。
- 子代理開的照舊在派它的那一輪結束時收掉；SNS 的那一輪與預覽不記也不取。

行程換成替身（不啟動真的 shell）；data 根換到 ``zone_data_root``；不打網路。
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import src.routers.terminal as terminal_router
from src.models.identity import AgentIdentity
from src.models.policy import PolicyDecision
from src.services import background_commands, command_ownership, destructive_ops
from src.services.command_notices import command_notices, take_block
from src.services.continuity_service import finished_commands_line
from src.services.hooks.stopping import stop_baseline
from src.services.interjection_queue import interjection_queue
from src.services.isolation.project_space import ProjectScope
from src.services.parent_turn import ParentTurnEndedError
from src.services.permission_service import permission_service
from src.services.process_registry import process_registry
from src.services.rhythm_service import rhythm_service
from src.services.running_commands import running_commands, session_scope
from src.services.tool_executor import ToolExecutor
from src.tools import terminal
from src.utils.async_db import session_service
from src.utils.presence import PARENT_IDENTITY, PARENT_SESSION_ID, PARENT_TURN_ENDED

ALICE = AgentIdentity.for_role("Alice", "Owner", capabilities=[])
HANA = AgentIdentity.for_role("Hana", "Owner", capabilities=[])
WORKER = AgentIdentity(agent_id="__subagent_0123abcd__", agent_role="Subagent")
KEY = "sk-" + "a1B2c3D4" * 5
COMMAND = "deploy-the-thing"


class _Proc:
    """照給的內容輸出；``hold`` 時輸出完等到被結束才結束，否則以 ``code`` 結束."""

    def __init__(self, chunks: tuple[bytes, ...] = (), *, hold: bool = False, code: int = 0):
        self.returncode: int | None = None
        self.stdout = self
        self._chunks = list(chunks)
        self._loop = asyncio.get_running_loop()
        self._done = asyncio.Event()
        if not hold:
            self.finish(code)

    async def read(self, _size: int = -1) -> bytes:
        if self._chunks:
            return self._chunks.pop(0)
        await self._done.wait()
        return b""

    async def wait(self) -> int | None:
        await self._done.wait()
        return self.returncode

    def finish(self, code: int) -> None:
        if self.returncode is None:
            self.returncode = code
            self._done.set()


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(running_commands, "_kill", lambda _proc: None)
    terminal.reset_async_state_for_test()
    yield
    terminal.reset_async_state_for_test()


@pytest.fixture
def shell(monkeypatch: pytest.MonkeyPatch, zone_data_root) -> SimpleNamespace:
    """替身的 spawn：``make`` 決定行程、``during`` 在開行程的途中執行."""
    state = SimpleNamespace(make=lambda: _Proc(), during=lambda: None, spawned=[])

    async def _spawn(*_argv: Any, **_kwargs: Any) -> _Proc:
        proc = state.make()
        state.spawned.append(proc)
        state.during()
        return proc

    def _kill(proc: _Proc) -> None:
        proc._loop.call_soon_threadsafe(proc.finish, -9)

    monkeypatch.setattr(terminal, "spawn_exec", _spawn)
    monkeypatch.setattr(terminal, "terminate_process_tree", _kill)
    monkeypatch.setattr(running_commands, "_kill", _kill)
    monkeypatch.setattr(session_service, "get_session_by_id", AsyncMock(return_value=None))
    monkeypatch.setattr(terminal, "session_project_id", AsyncMock(return_value=None))
    monkeypatch.setattr(terminal, "session_project_root", AsyncMock(return_value=None))
    scope = ProjectScope("ok", name=None)
    monkeypatch.setattr(command_ownership, "structural_scope", lambda _root, _anchor: scope)
    return state


async def _start(
    identity: AgentIdentity = ALICE,
    session: str | None = "s1",
    ctx: dict[str, Any] | None = None,
    **over: Any,
) -> str:
    """開一條背景指令，回執行編號."""
    base = {"identity": identity, "human_principal_id": "u1", "session_id": session}
    values = {"auth_level": "Manual", "_hitl_preapproved": True, "session_id": session}
    values.update(over)
    handle = await terminal.execute_command(
        COMMAND, identity, background=True, _ctx={**base, **(ctx or {})}, **values
    )
    return json.loads(handle)["execution_id"]


async def _settled(execution_id: str) -> dict[str, Any]:
    """背景工作收掉、結束的記錄也做完."""
    record = terminal._ASYNC_RESULTS[execution_id]
    await asyncio.wait({record["_task"]}, timeout=5)
    assert record["_task"].done()
    return record


async def _spawned(shell: SimpleNamespace, count: int = 1) -> _Proc:
    async with asyncio.timeout(5):
        while len(shell.spawned) < count:
            await asyncio.sleep(0.01)
    return shell.spawned[count - 1]


# ── 記下什麼 ─────────────────────────────────────────────────────────────────────


async def test_a_finished_background_command_is_noticed_with_keys_hidden(shell: SimpleNamespace):
    shell.make = lambda: _Proc((f"step 1\nusing {KEY}\n".encode(),), code=3)
    execution_id = await _start()
    record = await _settled(execution_id)
    assert (record["outcome"], record["exit_code"]) == ("failed", 3)
    assert record["output"] is None  # 輸出緩衝放掉了，結果照樣拿得到
    block = take_block(ALICE, {}, "s1")
    assert execution_id in block and "failed, exit code 3" in block
    assert "using" in block and "a1B2" not in block
    assert COMMAND not in block


async def test_an_approved_command_is_noticed_with_its_last_line(
    shell: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(terminal, "_is_touka_ui_available", lambda: True)
    monkeypatch.setattr(terminal_router, "request_approval", AsyncMock(return_value=(True, {})))
    monkeypatch.setattr(terminal, "_classify_command_strategy", lambda *_a, **_k: "CONFIRM")
    shell.make = lambda: _Proc((b"approved line\n",))
    execution_id = await _start(_hitl_preapproved=False)
    record = await _settled(execution_id)
    assert record["outcome"] == "succeeded"
    block = take_block(ALICE, {}, "s1")
    assert f"{execution_id}: succeeded, exit code 0" in block and "approved line" in block


async def test_a_rejected_command_is_noticed(
    shell: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(terminal, "_is_touka_ui_available", lambda: True)
    monkeypatch.setattr(terminal_router, "request_approval", AsyncMock(return_value=(False, {})))
    monkeypatch.setattr(terminal, "_classify_command_strategy", lambda *_a, **_k: "CONFIRM")
    execution_id = await _start(_hitl_preapproved=False)
    assert (await _settled(execution_id))["outcome"] == "rejected"
    assert f"{execution_id}: rejected" in take_block(ALICE, {}, "s1")
    assert shell.spawned == []


async def test_only_the_conversation_that_started_it(shell: SimpleNamespace):
    execution_id = await _start()
    await _settled(execution_id)
    assert take_block(ALICE, {}, "s2") == ""
    assert take_block(HANA, {}, "s1") == ""
    assert finished_commands_line(ALICE, "s2", 0.0) is None
    assert execution_id in take_block(ALICE, {}, "s1")


# ── 接在下一個工具結果後面 ────────────────────────────────────────────────────────


@pytest.fixture
def executor(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """一個會成功、也可以改成丟例外的工具；政策放行."""
    allowed = PolicyDecision(effect="ALLOW", reason="test")
    monkeypatch.setattr(permission_service, "evaluate_policy", lambda _ctx: allowed)
    monkeypatch.setattr(
        "src.services.tool_executor.session_project_id", AsyncMock(return_value=None)
    )
    state = SimpleNamespace(fail=False)

    async def read(**_kwargs: Any) -> str:
        if state.fail:
            raise OSError
        return "file text"

    runner = ToolExecutor(None, {"read": read}, {}, enforce_advertised=False)

    async def call(ctx: dict[str, Any], *, for_model: bool = True) -> tuple[str, str]:
        queue: asyncio.Queue = asyncio.Queue()
        text = await runner.execute_to_queue(
            "read",
            {"scope": "project", "path": "a/x.py"},
            "r",
            ctx,
            queue,
            for_model=for_model,
        )
        events = [queue.get_nowait() for _ in range(queue.qsize())]
        return text, json.dumps([event for event in events if event], ensure_ascii=False)

    state.call = call
    return state


async def test_the_next_tool_result_carries_it_once_and_only_for_the_model(
    shell: SimpleNamespace, executor: SimpleNamespace
):
    execution_id = await _start()
    await _settled(execution_id)
    ctx = {"identity": ALICE, "auth_level": "YOLO", "session_id": "s1"}
    text, _events = await executor.call(ctx, for_model=False)  # 除錯頁：不取
    assert "command_notices" not in text
    executor.fail = True
    text, _events = await executor.call(ctx)  # 工具丟例外：不取
    assert "command_notices" not in text
    executor.fail = False
    text, events = await executor.call(ctx)
    assert text.rstrip().endswith("</command_notices>") and execution_id in text
    assert "command_notices" not in events  # 畫面與存檔的工具紀錄不帶
    text, _events = await executor.call(ctx)
    assert "command_notices" not in text


async def test_it_does_not_go_through_interjections(
    shell: SimpleNamespace, executor: SimpleNamespace
):
    """禁令 65：插話是人說的話；通知只接在工具結果與 continuity."""
    ctx = {"identity": ALICE, "auth_level": "YOLO", "session_id": "s1", "turn_stream_id": "st"}
    await _settled(await _start(ctx={"turn_stream_id": "st"}))
    assert interjection_queue.list_items("s1", "st") == []
    text, _events = await executor.call(ctx)
    assert "</command_notices>" in text
    assert interjection_queue.list_items("s1", "st") == []


async def test_snapshot_preview_takes_nothing(shell: SimpleNamespace, executor: SimpleNamespace):
    """預覽的 ctx 沒有對話：不會吃掉通知."""
    execution_id = await _start()
    await _settled(execution_id)
    text, _events = await executor.call({"identity": ALICE, "auth_level": "YOLO"})
    assert "command_notices" not in text
    assert finished_commands_line(ALICE, None, 0.0) is None
    assert execution_id in take_block(ALICE, {}, "s1")


# ── 自己讀過就不說 ────────────────────────────────────────────────────────────────


async def test_reading_the_result_yourself_means_no_notice(shell: SimpleNamespace):
    shell.make = lambda: _Proc(hold=True)
    waiting_id = await _start()
    proc = await _spawned(shell)
    reader = asyncio.create_task(
        terminal.get_command_result(
            waiting_id, wait_seconds=600, identity=ALICE, session_id="s1", _ctx={"session_id": "s1"}
        )
    )
    await asyncio.sleep(0.1)
    proc.finish(0)
    async with asyncio.timeout(5):
        assert "[EXIT_CODE: 0]" in await reader
    await _settled(waiting_id)
    assert take_block(ALICE, {}, "s1") == ""

    shell.make = _Proc
    later_id = await _start()
    await _settled(later_id)
    await terminal.get_command_result(later_id, identity=ALICE, session_id="s1")
    assert take_block(ALICE, {}, "s1") == ""


async def test_a_late_finish_after_reading_it_yourself_is_not_noticed(
    shell: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    """結束的記錄晚於自己讀到結果（例如存檔還在寫）：讀過就不再記."""
    original = terminal._on_finished
    late: list[asyncio.TimerHandle] = []

    def _later(*args: Any) -> None:
        late.append(asyncio.get_running_loop().call_later(0.2, original, *args))

    monkeypatch.setattr(terminal, "_on_finished", _later)
    execution_id = await _start()
    await _settled(execution_id)
    result = await terminal.get_command_result(
        execution_id, identity=ALICE, session_id="s1", _ctx={"session_id": "s1"}
    )
    assert "[EXIT_CODE: 0]" in result and late
    await asyncio.sleep(0.4)
    assert terminal._ASYNC_RESULTS[execution_id]["outcome"] == "succeeded"
    assert take_block(ALICE, {}, "s1") == ""


async def test_reading_it_from_another_conversation_keeps_the_notice(shell: SimpleNamespace):
    execution_id = await _start()
    await _settled(execution_id)
    result = await terminal.get_command_result(
        execution_id, identity=ALICE, session_id="s2", _ctx={"session_id": "s2"}
    )
    assert "[EXIT_CODE: 0]" in result
    assert execution_id in take_block(ALICE, {}, "s1")


# ── 誰停的 ───────────────────────────────────────────────────────────────────────


async def test_stopped_by_the_soul_is_silent_stopped_from_the_screen_is_told(
    shell: SimpleNamespace,
):
    shell.make = lambda: _Proc(hold=True)
    by_soul = await _start()
    await _spawned(shell)
    await terminal.stop_command(by_soul, identity=ALICE)
    assert (await _settled(by_soul))["outcome"] is None
    assert take_block(ALICE, {}, "s1") == ""

    by_person = await _start()
    await _spawned(shell, 2)
    await background_commands.stop_command_in("s1", by_person, lambda _agent: True)
    record = await _settled(by_person)
    assert record["outcome"] == "stopped_by_user"
    assert f"{by_person}: stopped by user" in take_block(ALICE, {}, "s1")
    assert by_person not in terminal.listed_commands()


async def test_the_conversation_stop_button_is_told_as_stopped_not_failed(
    shell: SimpleNamespace,
):
    """整段對話按停止：行程被殺、結束碼是負的；這是使用者停的，不是失敗."""
    shell.make = lambda: _Proc(hold=True)
    execution_id = await _start(ctx=stop_baseline("s1"))
    proc = await _spawned(shell)
    rhythm_service.interrupt_session("s1")
    assert proc in process_registry.pop_session("s1")
    proc.finish(-15)
    record = await _settled(execution_id)
    assert (record["status"], record["outcome"]) == ("done", "stopped_by_user")
    assert f"{execution_id}: stopped by user" in take_block(ALICE, {}, "s1")
    assert execution_id not in terminal.listed_commands()


async def test_a_stop_that_did_not_kill_it_leaves_its_own_failure_a_failure(
    shell: SimpleNamespace,
):
    """只算停止端點真的殺掉的：對話只被中斷（例如刪靈魂被心跳擋下回 409），或行程已經自己結束
    之後才按停止，自己失敗的照樣是失敗，也照樣列著."""
    shell.make = lambda: _Proc(hold=True)
    interrupted_only = await _start(ctx=stop_baseline("s1"))
    proc = await _spawned(shell)
    rhythm_service.interrupt_session("s1")  # 次數加 1，沒有殺任何行程
    proc.finish(1)
    record = await _settled(interrupted_only)
    assert (record["status"], record["outcome"]) == ("done", "failed")
    assert f"{interrupted_only}: failed" in take_block(ALICE, {}, "s1")
    assert interrupted_only in terminal.listed_commands()

    already_over = await _start(session="s2", ctx=stop_baseline("s2"))  # s1 的旗標還在
    proc = await _spawned(shell, 2)
    proc.finish(1)  # 自己結束了、還沒從登記表拿掉的那一下按了停止
    rhythm_service.interrupt_session("s2")
    assert proc in process_registry.pop_session("s2")
    record = await _settled(already_over)
    assert (record["status"], record["outcome"]) == ("done", "failed")
    assert f"{already_over}: failed" in take_block(ALICE, {}, "s2")


async def test_called_off_reset_or_deleted_is_not_noticed(shell: SimpleNamespace):
    shell.make = _Proc
    earlier = await _start()
    await _settled(earlier)
    assert earlier in take_block(ALICE, {}, "s1")  # 先取走，下面每一段各自斷言

    shell.make = lambda: _Proc(hold=True)
    called_off = await _start()
    await _spawned(shell, 2)
    await running_commands.stop({session_scope("s1")})
    assert (await _settled(called_off))["status"] == "stopped"
    assert take_block(ALICE, {}, "s1") == ""

    # 叫停先記下、真的去停之前指令剛好自己跑完（``stop_soon`` 排到下一圈才停）：
    # 紀錄是「成功結束」，只有 ``_outcome`` 開頭看叫停那一道擋得住
    finished_anyway = await _start()
    proc = await _spawned(shell, 3)
    running_commands.call_off({session_scope("s1")})
    proc.finish(0)
    record = await _settled(finished_anyway)
    assert (record["status"], record["exit_code"], record["outcome"]) == ("done", 0, None)
    assert take_block(ALICE, {}, "s1") == ""

    shell.make = _Proc
    earlier = await _start(session="s4")
    await _settled(earlier)  # 之前結束、還沒看的：重置時一起清掉
    shell.make = lambda: _Proc(hold=True)
    reset = await _start(session="s4")
    await _spawned(shell, 5)
    await terminal.stop_agent_commands(ALICE)
    assert (await _settled(reset))["status"] == "stopped"
    assert take_block(ALICE, {}, "s4") == ""

    # 還沒開行程就被擋下（紀錄是 error）：叫停與正在重置
    shell.during = lambda: running_commands.call_off({session_scope("s1")})
    blocked = await _start()
    record = await _settled(blocked)
    assert json.loads(record["result"])["reason"] == "command_called_off"
    shell.during = lambda: destructive_ops.hold(ALICE)
    busy = await _start(session="s3")
    record = await _settled(busy)
    destructive_ops.release(ALICE)
    assert (record["status"], json.loads(record["result"])["reason"]) == ("error", "agent_busy")
    assert take_block(ALICE, {}, "s1") == "" and take_block(ALICE, {}, "s3") == ""


async def test_subagent_commands_are_still_reaped_and_the_parent_gets_no_notice(
    shell: SimpleNamespace,
):
    sent = {"subagent_run": True, PARENT_SESSION_ID: "s1", PARENT_IDENTITY: ALICE}
    finished = await _start(WORKER, None, sent)
    assert (await _settled(finished))["outcome"] == "succeeded"
    shell.make = lambda: _Proc(hold=True)
    reaped = await _start(WORKER, None, sent)
    await _spawned(shell, 2)
    await terminal.stop_agent_commands(WORKER, error=ParentTurnEndedError())
    record = await _settled(reaped)
    assert record["status"] == "stopped"
    assert json.loads(record["result"])["reason"] == PARENT_TURN_ENDED
    assert take_block(WORKER, sent, None) == ""
    assert take_block(ALICE, {}, "s1") == ""


async def test_sns_turn_records_nothing(shell: SimpleNamespace):
    execution_id = await _start(ctx={"sns_source": "discord"})
    record = await _settled(execution_id)
    assert record["outcome"] == "succeeded" and record["_notify"] is None
    assert take_block(ALICE, {}, "s1") == ""
    assert command_notices.take(("alice", "s1")) == ([], 0)


async def test_incognito_turn_records_nothing(shell: SimpleNamespace):
    """無痕的對話編號是請求自己帶的：別人帶同一個編號也拿不到這裡的通知."""
    execution_id = await _start(ctx={"incognito": True})
    record = await _settled(execution_id)
    assert record["outcome"] == "succeeded" and record["_notify"] is None
    assert take_block(ALICE, {}, "s1") == ""
    assert take_block(ALICE, {"incognito": True}, "s1") == ""
    assert command_notices.take(("alice", "s1")) == ([], 0)
