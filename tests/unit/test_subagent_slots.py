"""子代理的名額（ADR-0391）：一段對話同時最多 8 個、全系統 16 個，超過的排隊.

這裡只測名額本身：誰先輪到、怎麼放掉、排隊中怎麼停。三條派工路都占名額、時限不算排隊的時間在
``test_subagent_queueing.py``。時間用假時鐘，不真的等。
"""

from __future__ import annotations

import asyncio
from collections import Counter
from typing import Any

import pytest
from src.services import subagent_slots as slots_module
from src.services.subagent_slots import (
    MAX_SUBAGENTS_IN_SYSTEM,
    MAX_SUBAGENTS_PER_CONVERSATION,
    NotStartedInTimeError,
    StoppedInQueueError,
    SubagentSlots,
)

GUARD_S = 10.0


class BrokenChildError(Exception):
    """做到一半自己丟例外的子代理."""


class Crowd:
    """一群子代理搶名額：記下誰在跑、同時最多幾個；``leave`` 讓指定的那個做完."""

    def __init__(self) -> None:
        self.slots = SubagentSlots()
        self.order: list[str] = []
        self.running: Counter[str] = Counter()
        self.most = 0
        self.most_in_one = 0
        self.gates: dict[str, asyncio.Event] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.breaks: set[str] = set()

    async def _member(self, name: str, key: tuple[str, ...], options: dict[str, Any]) -> None:
        async with self.slots.hold(key, **{"stopped": lambda: False, **options}):
            self.order.append(name)
            self.running[key[-1]] += 1
            self.most = max(self.most, self.running.total())
            self.most_in_one = max(self.most_in_one, *self.running.values())
            try:
                await self.gates[name].wait()
                if name in self.breaks:
                    raise BrokenChildError
            finally:
                self.running[key[-1]] -= 1

    def join(self, name: str, conversation: str = "a", **options: Any) -> asyncio.Task[None]:
        self.gates[name] = asyncio.Event()
        task = asyncio.create_task(self._member(name, ("session", conversation), options))
        self.tasks[name] = task
        return task

    def join_many(self, count: int, conversation: str) -> None:
        for number in range(count):
            self.join(f"{conversation}{number}", conversation)

    async def leave(self, name: str) -> None:
        self.gates[name].set()
        await self.tasks[name]
        await settle()

    async def everyone_leaves(self) -> None:
        for gate in self.gates.values():
            gate.set()
        async with asyncio.timeout(GUARD_S):
            await asyncio.gather(*self.tasks.values(), return_exceptions=True)


async def settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


@pytest.fixture(autouse=True)
def _quick_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(slots_module, "STOP_CHECK_SECONDS", 0.02)


def test_the_numbers_the_owner_approved() -> None:
    assert (MAX_SUBAGENTS_PER_CONVERSATION, MAX_SUBAGENTS_IN_SYSTEM) == (8, 16)
    assert slots_module.UNATTENDED_QUEUE_SECONDS == 600.0


async def test_the_ninth_of_one_conversation_waits_and_does_not_block_another() -> None:
    crowd = Crowd()
    crowd.join_many(9, "a")
    await settle()
    assert crowd.order == [f"a{n}" for n in range(8)]
    crowd.join("b0", "b")
    await settle()
    assert crowd.order[-1] == "b0"  # 排在後面的別段對話先開始：滿的那段不擋它
    await crowd.leave("a3")
    assert crowd.order[-1] == "a8"
    await crowd.everyone_leaves()
    assert crowd.most_in_one == MAX_SUBAGENTS_PER_CONVERSATION


async def test_the_seventeenth_in_the_whole_system_waits() -> None:
    crowd = Crowd()
    for conversation in ("a", "b"):
        crowd.join_many(8, conversation)
    crowd.join("c0", "c")
    await settle()
    assert len(crowd.order) == MAX_SUBAGENTS_IN_SYSTEM and "c0" not in crowd.order
    await crowd.leave("b5")
    assert crowd.order[-1] == "c0"
    await crowd.everyone_leaves()
    assert crowd.most == MAX_SUBAGENTS_IN_SYSTEM


async def test_a_free_slot_goes_to_the_conversation_running_the_fewest() -> None:
    """兩段對話各排一串時，第三段後到的先輪到；一樣多時先來先給."""
    crowd = Crowd()
    crowd.join_many(12, "a")
    crowd.join_many(12, "b")
    await settle()
    crowd.join("c0", "c")
    crowd.join("c1", "c")
    await settle()
    await crowd.leave("a0")
    assert crowd.order[-1] == "c0"
    await crowd.leave("a1")
    assert crowd.order[-1] == "c1"  # a 剩 6、b 8、c 1
    await crowd.leave("c0")
    await crowd.leave("c1")
    assert crowd.order[-2:] == ["a8", "a9"]  # a 比 b 少，a 先
    await crowd.everyone_leaves()
    assert crowd.most == MAX_SUBAGENTS_IN_SYSTEM
    assert crowd.most_in_one == MAX_SUBAGENTS_PER_CONVERSATION


async def test_with_a_free_slot_nothing_waits_even_for_a_moment() -> None:
    """有空位時從放票到開始是同一段同步程式：畫面不會閃一下「排隊中」."""
    slots = SubagentSlots()
    entered = slots.hold(("session", "a"), stopped=lambda: False).__aenter__()
    with pytest.raises(StopIteration):
        entered.send(None)  # 第一次往下推就進到裡面，中間沒有讓出事件迴圈


async def test_a_newcomer_cannot_take_the_slot_that_was_just_handed_over() -> None:
    """放名額的同一刻有新的進來：位子已經給了排隊的，新的照排，也不會多出一個."""
    crowd = Crowd()
    crowd.join_many(9, "a")
    await settle()
    crowd.gates["a0"].set()

    def join_when_done(_task: asyncio.Task[None]) -> None:
        crowd.join("late", "a")

    crowd.tasks["a0"].add_done_callback(join_when_done)
    await settle()
    assert crowd.order[-1] == "a8" and "late" not in crowd.order
    assert crowd.running["a"] == 8
    await crowd.leave("a1")
    assert crowd.order[-1] == "late"
    await crowd.everyone_leaves()
    assert crowd.most_in_one == 8


async def _full(crowd: Crowd, **queued: Any) -> asyncio.Task[None]:
    """占滿一段對話，再排兩個：``x`` 用指定的選項，``next`` 在它後面."""
    crowd.join_many(8, "a")
    await settle()
    waiting = crowd.join("x", "a", **queued)
    crowd.join("next", "a")
    await settle()
    assert "x" not in crowd.order
    return waiting


async def test_stopping_one_in_the_queue_takes_it_out() -> None:
    crowd = Crowd()
    stop = asyncio.Event()
    waiting = await _full(crowd, stopped=stop.is_set)
    stop.set()
    async with asyncio.timeout(GUARD_S):
        with pytest.raises(StoppedInQueueError):
            await waiting
    await crowd.leave("a0")
    assert crowd.order[-1] == "next" and "x" not in crowd.order
    await crowd.everyone_leaves()


async def test_a_stop_is_seen_even_when_its_turn_comes_first() -> None:
    """輪到的同時也被停了：不開始，位子給下一個."""
    crowd = Crowd()
    stop = asyncio.Event()
    waiting = await _full(crowd, stopped=stop.is_set)
    stop.set()
    crowd.gates["a0"].set()
    async with asyncio.timeout(GUARD_S):
        with pytest.raises(StoppedInQueueError):
            await waiting
    await settle()
    assert crowd.order[-1] == "next" and "x" not in crowd.order
    await crowd.everyone_leaves()


async def test_waiting_has_an_end_only_when_one_is_given(monkeypatch: pytest.MonkeyPatch) -> None:
    now = {"ms": 1_000.0}
    monkeypatch.setattr(slots_module, "get_monotonic_ms", lambda: now["ms"])
    crowd = Crowd()
    waiting = await _full(crowd, wait_at_most=600.0)
    now["ms"] += 599_000
    await asyncio.sleep(0.05)
    assert not waiting.done()
    now["ms"] += 2_000
    async with asyncio.timeout(GUARD_S):
        with pytest.raises(NotStartedInTimeError) as caught:
            await waiting
    assert not isinstance(caught.value, TimeoutError)  # 不能被當成跑滿時限
    now["ms"] += 24 * 3600 * 1000
    await asyncio.sleep(0.05)
    assert not crowd.tasks["next"].done()  # 沒給期限的排到輪到為止
    await crowd.leave("a0")
    assert crowd.order[-1] == "next"
    await crowd.everyone_leaves()


@pytest.mark.parametrize("ending", ["done", "error", "cancelled", "cancelled_in_queue"])
async def test_every_way_out_gives_the_slot_back(ending: str) -> None:
    crowd = Crowd()
    waiting = await _full(crowd)
    if ending == "done":
        await crowd.leave("a0")
    elif ending == "error":
        crowd.breaks.add("a0")
        crowd.gates["a0"].set()
        with pytest.raises(BrokenChildError):
            await crowd.tasks["a0"]
    elif ending == "cancelled":
        crowd.tasks["a0"].cancel()
    else:
        waiting.cancel()
        await settle()
        crowd.tasks["a0"].cancel()
    await settle()
    assert crowd.order[-1] == ("next" if ending == "cancelled_in_queue" else "x")
    assert crowd.running["a"] == 8
    await crowd.everyone_leaves()
    assert not crowd.slots._tickets


async def test_a_ticket_that_was_admitted_but_never_woke_up_is_returned() -> None:
    """放名額那一刻就把下一張標成在跑；它醒來之前被取消，位子不能漏掉."""
    slots = SubagentSlots()
    key = ("session", "a")
    holders = [slots.hold(key, stopped=lambda: False) for _ in range(8)]
    for holder in holders:
        await holder.__aenter__()

    async def queued() -> None:
        async with slots.hold(key, stopped=lambda: False):
            await asyncio.Event().wait()

    first, second = asyncio.create_task(queued()), asyncio.create_task(queued())
    await settle()
    await holders[0].__aexit__(None, None, None)
    first.cancel()  # 還沒讓出事件迴圈：它已經是在跑的，但沒醒過
    await settle()
    assert [ticket.running for ticket in slots._tickets] == [True] * 8
    second.cancel()
    for holder in holders[1:]:
        await holder.__aexit__(None, None, None)
    await settle()
    assert not slots._tickets


async def test_a_newcomer_with_fewer_running_does_not_make_it_seventeen() -> None:
    """同上，但新來的那段對話在跑的比較少：被叫到、還沒醒的那個也算在跑."""
    crowd = Crowd()
    crowd.join_many(8, "a")
    crowd.join_many(7, "b")
    crowd.join("c0", "c")
    crowd.join("c1", "c")
    await settle()
    crowd.gates["a0"].set()
    crowd.join("d0", "d")  # 它那段對話在跑的比較少，而 c1 還沒醒
    await settle()
    assert crowd.order[-1] == "c1" and "d0" not in crowd.order
    await crowd.everyone_leaves()
    assert crowd.most == MAX_SUBAGENTS_IN_SYSTEM


async def test_a_random_crowd_never_goes_over_the_limits_and_never_gets_stuck() -> None:
    """五段對話亂排、亂離開、亂取消：任何時刻都不超過 8／16，最後全部輪到或被取消."""
    crowd = Crowd()
    for number in range(60):
        crowd.join(f"m{number}", "abcde"[number * 7 % 5])
    for number in range(60):
        await settle()
        name = f"m{(number * 13) % 60}"
        if number % 4 == 0:
            crowd.tasks[name].cancel()
        else:
            crowd.gates[name].set()
    await crowd.everyone_leaves()
    assert crowd.most == MAX_SUBAGENTS_IN_SYSTEM
    assert crowd.most_in_one <= MAX_SUBAGENTS_PER_CONVERSATION
    assert not crowd.slots._tickets
    assert len(crowd.order) >= 45
