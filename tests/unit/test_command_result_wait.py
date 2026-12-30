"""get_command_result 的等待與結果存放區（A5）.

- 最多等 600 秒（子代理 60 秒，不能等過自己的總時限）；指令一結束、這一輪被停止或串流不在了、
  派子代理的那一輪結束就回。
- 每個靈魂各自的上限（子代理算在派它的靈魂頭上），另有全系統安全上限；還在跑的不淘汰。
- 被淘汰的和找不到的分得出來，但只告訴開指令的那個代理人。

``_execute_core`` 換成替身；不開行程、不打網路。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from src.models.identity import AgentIdentity
from src.services import parent_turn
from src.services.hooks.stopping import stop_baseline
from src.services.interjection_queue import interjection_queue
from src.services.rhythm_service import rhythm_service
from src.tools import terminal
from src.tools.contracts import UNATTENDED_SUBAGENT_TIMEOUT_SECONDS
from src.utils.presence import (
    PARENT_IDENTITY,
    PARENT_SESSION_ID,
    PARENT_STREAM_ID,
    SUBAGENT_PROJECT_COMMANDS,
    TURN_STREAM_ID,
)

ALICE = AgentIdentity.for_role("Alice", "Owner", capabilities=[])
BOB = AgentIdentity.for_role("Bob", "Owner", capabilities=[])
WORKER = AgentIdentity(agent_id="__subagent_0123abcd__", agent_role="Subagent")
NOT_FOUND = "No pending or finished command found"


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch, zone_data_root):
    gate = asyncio.Event()
    gate.set()

    async def _core(*_args: Any, **_kwargs: Any) -> tuple[int, str, int]:
        await gate.wait()
        return 0, "done\n", 5

    monkeypatch.setattr(terminal, "_execute_core", _core)
    monkeypatch.setattr(terminal, "_classify_command_strategy", lambda *_a, **_k: "ALLOW")
    monkeypatch.setattr(terminal, "session_project_id", AsyncMock(return_value=None))
    monkeypatch.setattr(terminal, "session_project_root", AsyncMock(return_value=None))
    terminal.reset_async_state_for_test()
    yield gate
    terminal.reset_async_state_for_test()


async def _start(identity: AgentIdentity = ALICE, ctx: dict[str, Any] | None = None) -> str:
    base = {"identity": identity, "session_id": "s1", **(ctx or {})}
    handle = await terminal.execute_command(
        "make test", identity, background=True, _ctx=base, session_id="s1"
    )
    return json.loads(handle)["execution_id"]


async def _settled(execution_id: str) -> None:
    record = terminal._ASYNC_RESULTS[execution_id]
    await asyncio.wait({record["_task"]}, timeout=5)


# ── 等待 ─────────────────────────────────────────────────────────────────────────


async def test_returns_as_soon_as_it_ends(_clean: asyncio.Event):
    _clean.clear()
    execution_id = await _start()
    waiting = asyncio.create_task(
        terminal.get_command_result(execution_id, wait_seconds=600, identity=ALICE)
    )
    await asyncio.sleep(0.1)
    assert not waiting.done()
    _clean.set()
    async with asyncio.timeout(2):
        assert "[EXIT_CODE: 0]" in await waiting


async def test_returns_at_once_when_the_turn_is_stopped(_clean: asyncio.Event):
    _clean.clear()
    execution_id = await _start()
    ctx = {"session_id": "s1", **stop_baseline("s1")}
    waiting = asyncio.create_task(
        terminal.get_command_result(execution_id, wait_seconds=600, identity=ALICE, _ctx=ctx)
    )
    await asyncio.sleep(0.1)
    rhythm_service.interrupt_session("s1")
    async with asyncio.timeout(2):
        assert json.loads(await waiting)["status"] == "running"


async def test_returns_when_the_turns_stream_is_gone(
    _clean: asyncio.Event, monkeypatch: pytest.MonkeyPatch
):
    """網頁按停止時取消的是串流，這個工具的工作沒人等：自己看這一輪還在不在."""
    _clean.clear()
    active = {"yes": True}
    monkeypatch.setattr(parent_turn, "turn_active", lambda _s, _t: active["yes"])
    execution_id = await _start()
    ctx = {
        "session_id": "s1", "resumable_stream": True, TURN_STREAM_ID: "st-1",
        "human_principal_id": "u1",
    }  # fmt: skip
    waiting = asyncio.create_task(
        terminal.get_command_result(execution_id, wait_seconds=600, identity=ALICE, _ctx=ctx)
    )
    await asyncio.sleep(0.1)
    assert not waiting.done()
    active["yes"] = False
    async with asyncio.timeout(2):
        assert json.loads(await waiting)["status"] == "running"


@pytest.mark.parametrize("urgent", [False, True])
async def test_returns_when_someone_interjects(_clean: asyncio.Event, urgent: bool):
    """插話要等工具結果回來才交得出去：等待中有人插話（含 Ctrl+Enter）就回，不卡 600 秒."""
    _clean.clear()
    execution_id = await _start()
    ctx = {"session_id": "s1", TURN_STREAM_ID: "st-1"}
    waiting = asyncio.create_task(
        terminal.get_command_result(execution_id, wait_seconds=600, identity=ALICE, _ctx=ctx)
    )
    try:
        interjection_queue.enqueue("s1", "other-stream", "not this turn", urgent=urgent)
        await asyncio.sleep(0.1)
        assert not waiting.done()
        interjection_queue.enqueue("s1", "st-1", "wait, stop that", urgent=urgent)
        async with asyncio.timeout(2):
            assert json.loads(await waiting)["status"] == "running"
    finally:
        interjection_queue.clear("s1")


async def test_returns_when_the_dispatching_turn_ended(_clean: asyncio.Event):
    _clean.clear()
    execution_id = await _start()
    ctx = {SUBAGENT_PROJECT_COMMANDS: True, PARENT_SESSION_ID: "s1", PARENT_STREAM_ID: "gone"}
    async with asyncio.timeout(2):
        result = await terminal.get_command_result(
            execution_id, wait_seconds=600, identity=ALICE, _ctx=ctx
        )
    assert json.loads(result)["status"] == "running"


@pytest.mark.parametrize(("asked", "polls"), [(10_000, 12_000), (100, 2_000), (0, 0)])
async def test_wait_is_capped_at_600(
    _clean: asyncio.Event, monkeypatch: pytest.MonkeyPatch, asked: int, polls: int
):
    _clean.clear()
    execution_id = await _start()
    count = {"n": 0}
    original = asyncio.sleep

    async def _sleep(_seconds: float) -> None:
        count["n"] += 1

    monkeypatch.setattr(asyncio, "sleep", _sleep)
    try:
        await terminal.get_command_result(execution_id, wait_seconds=asked, identity=ALICE)
    finally:
        monkeypatch.setattr(asyncio, "sleep", original)  # 只還原這一個，其他替身留著
    assert count["n"] == polls
    _clean.set()


@pytest.mark.parametrize("flagged", [True, False])
async def test_a_subagents_wait_hands_control_back_well_before_its_deadline(
    _clean: asyncio.Event, monkeypatch: pytest.MonkeyPatch, flagged: bool
):
    """子代理有總時限（沒人在場派的最短），等待中通常也沒有提早回的理由（沒有自己的對話、派它的那
    一輪還在等它）：一次最多等 60 秒，報告才寫得出來；角色是子代理也算."""
    _clean.clear()
    sent = {"subagent_run": True, PARENT_SESSION_ID: "s1", PARENT_IDENTITY: ALICE}
    execution_id = await _start(WORKER, sent)
    count = {"n": 0}
    original = asyncio.sleep

    async def _sleep(_seconds: float) -> None:
        count["n"] += 1

    monkeypatch.setattr(asyncio, "sleep", _sleep)
    try:
        await terminal.get_command_result(
            execution_id, wait_seconds=600, identity=WORKER, _ctx=sent if flagged else {}
        )
    finally:
        monkeypatch.setattr(asyncio, "sleep", original)
    assert count["n"] == 1_200  # 60 秒
    assert count["n"] * terminal._RESULT_POLL_INTERVAL * 5 <= UNATTENDED_SUBAGENT_TIMEOUT_SECONDS
    _clean.set()


def test_get_command_result_schema_says_600():
    schema = terminal.GET_COMMAND_RESULT_SCHEMA["function"]
    assert "600" in schema["description"] and "60 秒" not in schema["description"]
    assert "子代理 60" in schema["description"]
    assert "600" in schema["parameters"]["properties"]["wait_seconds"]["description"]


# ── 存放區 ───────────────────────────────────────────────────────────────────────


async def test_one_souls_results_do_not_push_out_anothers(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(terminal, "_MAX_ASYNC_RESULTS", 2)
    alice_one = await _start()
    await _settled(alice_one)
    bobs = []
    for _ in range(3):
        bobs.append(await _start(BOB))
        await _settled(bobs[-1])
    bobs.append(await _start(BOB))
    assert alice_one in terminal._ASYNC_RESULTS
    assert bobs[0] not in terminal._ASYNC_RESULTS and bobs[-1] in terminal._ASYNC_RESULTS


async def test_subagent_results_count_for_the_dispatching_soul(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(terminal, "_MAX_ASYNC_RESULTS", 2)
    sent = {"subagent_run": True, PARENT_SESSION_ID: "s1", PARENT_IDENTITY: ALICE}
    first = await _start()
    await _settled(first)
    for _ in range(2):
        worker_id = await _start(WORKER, sent)
        await _settled(worker_id)
    assert first not in terminal._ASYNC_RESULTS  # 子代理的身分每次都是新的，也繞不過上限


async def test_the_total_ceiling_still_holds(
    _clean: asyncio.Event, monkeypatch: pytest.MonkeyPatch
):
    """靈魂很多時的保險：全系統超過上限淘汰最舊的已結束紀錄；還在跑的不淘汰."""
    monkeypatch.setattr(terminal, "_MAX_ASYNC_RESULTS_TOTAL", 2)
    souls = [AgentIdentity.for_role(name, "Owner", capabilities=[]) for name in "ACDEF"]
    finished = []
    for soul in souls[:2]:
        finished.append(await _start(soul))
        await _settled(finished[-1])
    _clean.clear()
    running = [await _start(BOB)]
    assert finished[0] not in terminal._ASYNC_RESULTS and finished[1] in terminal._ASYNC_RESULTS
    running += [await _start(soul) for soul in souls[2:]]
    assert finished[1] not in terminal._ASYNC_RESULTS
    assert all(execution_id in terminal._ASYNC_RESULTS for execution_id in running)
    _clean.set()


async def test_kept_results_stay_within_a_size_budget(
    _clean: asyncio.Event, monkeypatch: pytest.MonkeyPatch
):
    """一筆結果最多約 5 MB：合計超過字數預算就淘汰最舊的已結束紀錄（結束時也看）；還在跑的不淘汰."""
    first = await _start()
    await _settled(first)
    size = len(terminal._ASYNC_RESULTS[first]["result"])
    monkeypatch.setattr(terminal, "_MAX_ASYNC_RESULT_CHARS_TOTAL", size * 3 + size // 2)
    others = []
    for soul in (BOB, ALICE):
        others.append(await _start(soul))
        await _settled(others[-1])
    assert first in terminal._ASYNC_RESULTS  # 三筆還在預算裡
    _clean.clear()
    running = await _start(BOB)
    _clean.set()
    await _settled(running)  # 結束時結果才定案，超過預算：淘汰最舊的
    assert first not in terminal._ASYNC_RESULTS
    assert all(execution_id in terminal._ASYNC_RESULTS for execution_id in (*others, running))
    gone = json.loads(await terminal.get_command_result(first, identity=ALICE))
    assert gone["reason"] == "command_result_evicted"


async def test_evicted_is_told_apart_from_unknown(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(terminal, "_MAX_ASYNC_RESULTS", 1)
    first = await _start()
    await _settled(first)
    await _settled(await _start())
    gone = json.loads(await terminal.get_command_result(first, identity=ALICE))
    assert gone["reason"] == "command_result_evicted" and "save_output" in gone["suggestion"]
    unknown = await terminal.get_command_result("nothing1", identity=ALICE)
    assert NOT_FOUND in unknown and "evicted" not in unknown
    by_bob = await terminal.get_command_result(first, identity=BOB)
    assert by_bob == (await terminal.get_command_result(first + "x", identity=BOB)).replace(
        first + "x", first
    )
    assert "evicted" not in by_bob


async def test_finished_records_release_their_output():
    execution_id = await _start()
    await _settled(execution_id)
    record = terminal._ASYNC_RESULTS[execution_id]
    assert record["output"] is None and record["exit_code"] == 0
    assert record["finished_at"] > 0
    assert "[EXIT_CODE: 0]" in await terminal.get_command_result(execution_id, identity=ALICE)
