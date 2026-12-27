"""交給小幫手的工作在等的時候，靈魂被拿掉了那個資料夾（ADR-0376）."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from src.models.local_bridge import LocalJobResult
from src.services.local_bridge import (
    CODE_FOLDER_TAKEN,
    CODE_FOLDER_UNCLEAR,
    UNCLEAR_SECONDS,
    LocalBridge,
)
from src.services.local_bridge_results import failure_text
from src.utils.local_bridge_gate import MayUse

TICK = 0.02


class _Allowed:
    """還能不能用；``now`` 改成 ``NO`` 就是被拿掉了，``UNKNOWN`` 是資料庫剛好忙."""

    def __init__(self) -> None:
        self.now = MayUse.YES

    def __call__(self) -> MayUse:
        return self.now


@pytest.fixture
async def bridge() -> LocalBridge:
    made = LocalBridge(check_interval=TICK)
    await made.poll(1, "0.18.0", hold=0)
    return made


async def _sent(bridge: LocalBridge, action: str, guard: Any) -> tuple[Any, str]:
    """交出去，而且小幫手已經拿走."""
    waiting = asyncio.create_task(bridge.submit(action, {}, "Mio", guard=guard))
    while True:
        got = await bridge.poll(1, "0.18.0", hold=TICK)
        assert got is not None
        if got.job is not None:
            return waiting, got.job.id


async def test_an_approved_list_is_refused_when_the_folder_was_taken_away(
    bridge: LocalBridge,
) -> None:
    allowed = _Allowed()
    waiting, job = await _sent(bridge, "propose", allowed)
    allowed.now = MayUse.NO
    assert not bridge.confirm(job, 1)
    result = await asyncio.wait_for(waiting, 1)
    assert (result.status, result.code) == ("error", CODE_FOLDER_TAKEN)


async def test_an_approved_list_goes_on_when_nothing_changed(bridge: LocalBridge) -> None:
    waiting, job = await _sent(bridge, "propose", _Allowed())
    assert bridge.confirm(job, 1)
    assert bridge.deliver(job, 1, LocalJobResult(status="ok", data={}))
    assert (await asyncio.wait_for(waiting, 1)).status == "ok"


@pytest.mark.parametrize("action", ["propose", "read", "list", "preview"])
async def test_waiting_work_is_called_back(bridge: LocalBridge, action: str) -> None:
    allowed = _Allowed()
    waiting, job = await _sent(bridge, action, allowed)
    other, kept = await _sent(bridge, action, _Allowed())
    allowed.now = MayUse.NO
    bridge.withdraw_refused()
    assert (await asyncio.wait_for(waiting, 1)).code == CODE_FOLDER_TAKEN
    # 小幫手下次來就收起視窗；已經讀到的內容也不收
    got = await bridge.poll(1, "0.18.0", hold=0)
    assert got is not None
    assert got.cancelled == [job]
    assert not bridge.deliver(job, 1, LocalJobResult(status="ok", data={"text": "secret"}))
    assert not other.done()
    assert action != "propose" or bridge.confirm(kept, 1)
    assert bridge.deliver(kept, 1, LocalJobResult(status="ok", data={}))
    await asyncio.wait_for(other, 1)


async def test_work_that_may_have_been_done_is_not_called_back(bridge: LocalBridge) -> None:
    # 已經核准在做的、交出去就會做的：說「沒有做」會是假的
    allowed = _Allowed()
    listing, job = await _sent(bridge, "propose", allowed)
    assert bridge.confirm(job, 1)
    making, made = await _sent(bridge, "create_file", allowed)
    allowed.now = MayUse.NO
    bridge.withdraw_refused()
    for waiting, one in ((listing, job), (making, made)):
        assert not waiting.done()
        assert bridge.deliver(one, 1, LocalJobResult(status="ok", data={}))
        await asyncio.wait_for(waiting, 1)


@pytest.mark.parametrize("action", ["read", "list", "preview"])
async def test_what_comes_back_after_it_was_taken_away_is_not_given(
    bridge: LocalBridge, action: str
) -> None:
    """名單改了、還沒叫收回的那一刻，小幫手剛好回了."""
    allowed = _Allowed()
    waiting, job = await _sent(bridge, action, allowed)
    allowed.now = MayUse.NO
    assert bridge.deliver(job, 1, LocalJobResult(status="ok", data={"text": "secret"}))
    result = await asyncio.wait_for(waiting, 1)
    assert (result.status, result.code, result.data) == ("error", CODE_FOLDER_TAKEN, None)


async def test_what_was_done_or_refused_is_told_even_after_it_was_taken_away(
    bridge: LocalBridge,
) -> None:
    """做了就說做了；人說的「不」也不能換成別的原因."""
    allowed = _Allowed()
    listing, job = await _sent(bridge, "propose", allowed)
    assert bridge.confirm(job, 1)
    making, made = await _sent(bridge, "create_file", allowed)
    asked, no = await _sent(bridge, "propose", allowed)
    allowed.now = MayUse.NO
    assert bridge.deliver(job, 1, LocalJobResult(status="ok", data={"n": 1}))
    assert bridge.deliver(made, 1, LocalJobResult(status="ok", data={"n": 2}))
    assert bridge.deliver(no, 1, LocalJobResult(status="error", code="rejected"))
    got = [await asyncio.wait_for(one, 1) for one in (listing, making, asked)]
    assert [(one.status, one.code, one.data) for one in got] == [
        ("ok", None, {"n": 1}),
        ("ok", None, {"n": 2}),
        ("error", "rejected", None),
    ]


async def test_work_still_in_the_queue_is_never_sent(bridge: LocalBridge) -> None:
    allowed = _Allowed()
    waiting = asyncio.create_task(bridge.submit("create_file", {}, "Mio", guard=allowed))
    await asyncio.sleep(0)
    allowed.now = MayUse.NO
    bridge.withdraw_refused()
    assert (await asyncio.wait_for(waiting, 1)).code == CODE_FOLDER_TAKEN
    got = await bridge.poll(1, "0.18.0", hold=0)
    assert got is not None
    assert got.job is None
    assert got.cancelled == []


async def test_work_for_a_folder_already_taken_away_is_answered_at_once(
    bridge: LocalBridge,
) -> None:
    """不用等小幫手下次來拿."""
    allowed = _Allowed()
    allowed.now = MayUse.NO
    result = await asyncio.wait_for(bridge.submit("read", {}, "Mio", guard=allowed), 0.5)
    assert result.code == CODE_FOLDER_TAKEN


async def test_work_is_looked_at_again_when_it_leaves_the_queue(bridge: LocalBridge) -> None:
    """名單先改、還沒叫收回的那一刻，小幫手剛好來拿：不交出去，也不耽誤下一件."""
    allowed = _Allowed()
    waiting = asyncio.create_task(bridge.submit("create_file", {}, "Mio", guard=allowed))
    following = asyncio.create_task(bridge.submit("read", {}, "Mio", guard=_Allowed()))
    await asyncio.sleep(0)
    allowed.now = MayUse.NO
    got = await bridge.poll(1, "0.18.0", hold=0)
    assert got is not None
    assert got.job is not None
    assert (got.job.action, got.cancelled) == ("read", [])
    assert (await asyncio.wait_for(waiting, 1)).code == CODE_FOLDER_TAKEN
    following.cancel()


async def test_work_that_cannot_be_checked_waits_its_turn_but_not_for_ever(
    bridge: LocalBridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    """資料庫忙一下就輪得到；一直查不到就回稍後再試，不讓人等到整件工作過期."""
    allowed = _Allowed()
    waiting = asyncio.create_task(bridge.submit("read", {}, "Mio", guard=allowed))
    await asyncio.sleep(0)
    allowed.now = MayUse.UNKNOWN
    began = bridge._clock()
    for later, done in ((0, False), (UNCLEAR_SECONDS - 1, False), (UNCLEAR_SECONDS + 1, True)):
        monkeypatch.setattr(bridge, "_clock", lambda later=later: began + later)
        got = await bridge.poll(1, "0.18.0", hold=0)
        assert got is not None
        assert got.job is None
        await asyncio.sleep(TICK * 2)
        assert waiting.done() is done
    assert (await waiting).code == CODE_FOLDER_UNCLEAR


async def test_work_that_could_not_be_checked_keeps_its_place(bridge: LocalBridge) -> None:
    """查不到的先讓後面的走；查得到之後，照原本的先後送."""
    unclear = [_Allowed(), _Allowed()]
    waiting = [
        asyncio.create_task(bridge.submit(action, {}, "Mio", guard=guard))
        for action, guard in (("read", unclear[0]), ("list", unclear[1]), ("preview", _Allowed()))
    ]
    await asyncio.sleep(0)
    for one in unclear:
        one.now = MayUse.UNKNOWN
    sent = []
    for answer in (MayUse.UNKNOWN, MayUse.YES, MayUse.YES):
        for one in unclear:
            one.now = answer
        got = await bridge.poll(1, "0.18.0", hold=0)
        assert got is not None
        assert got.job is not None
        sent.append(got.job.action)
    assert sent == ["preview", "read", "list"]
    for one in waiting:
        one.cancel()


async def test_work_without_a_guard_is_left_alone(bridge: LocalBridge) -> None:
    waiting, job = await _sent(bridge, "request_open", None)
    bridge.withdraw_refused()
    await asyncio.sleep(0)
    assert not waiting.done()
    assert bridge.deliver(job, 1, LocalJobResult(status="refused", code="not_opened"))
    await asyncio.wait_for(waiting, 1)


def test_the_soul_is_told_what_happened() -> None:
    text = failure_text(LocalJobResult(status="error", code=CODE_FOLDER_TAKEN))
    assert "nothing was" in text
    assert "folder" in text
