"""小幫手回報的租約狀態（協議第 5 版）：只供參考、過時就當沒有、Touka 只能要求結束。

全部用假時鐘，不連任何東西。租約的權威在小幫手；Touka 這邊只記它回報的編號與剩下秒數。
"""

from __future__ import annotations

import asyncio

import pytest
from src.models.local_bridge import LocalEndLease, LocalLeaseReport
from src.services import local_bridge as module
from src.services.local_bridge import LocalBridge

GENERATION = 1
LEASE_ID = "L" * 22
OTHER_ID = "M" * 22


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def bridge(clock: Clock) -> LocalBridge:
    return LocalBridge(clock=clock, check_interval=0.001)


def _lease(lease_id: str = LEASE_ID, seconds: int = 3600) -> LocalLeaseReport:
    return LocalLeaseReport(id=lease_id, remaining_seconds=seconds)


async def _poll(bridge: LocalBridge, lease: LocalLeaseReport | None, generation: int = GENERATION):
    return await bridge.poll(generation, "1.0", hold=0, lease=lease)


async def test_no_report_means_no_lease(bridge: LocalBridge) -> None:
    assert bridge.lease_active() is False
    await _poll(bridge, None)
    assert bridge.lease_active() is False
    assert bridge.lease_status().state == "none"


async def test_a_reported_lease_is_active_with_touka_clock(
    bridge: LocalBridge, clock: Clock
) -> None:
    await _poll(bridge, _lease(seconds=100))
    status = bridge.lease_status()
    assert status.state == "active"
    assert status.lease_id == LEASE_ID
    assert status.remaining_seconds == 100
    clock.now += 15
    await _poll(bridge, _lease(seconds=85))
    assert bridge.lease_status().remaining_seconds == 85


async def test_a_lease_runs_out_on_touka_clock(bridge: LocalBridge, clock: Clock) -> None:
    """剩下秒數用 Touka 自己的單調時鐘算到期（ADR-0320：WSL2 的時鐘會漂）。"""
    await _poll(bridge, _lease(seconds=10))
    clock.now += 11
    await _poll(bridge, None)
    assert bridge.lease_active() is False


async def test_a_lease_is_stale_once_the_helper_stops_polling(
    bridge: LocalBridge, clock: Clock
) -> None:
    """和「小幫手在線」用同一個判斷：20 秒沒 poll 就當沒有（上層計畫的 30 秒是上限）。"""
    await _poll(bridge, _lease())
    clock.now += module.ONLINE_WINDOW_SECONDS - 1
    assert bridge.lease_active() is True
    clock.now += 2
    assert bridge.lease_active() is False
    assert bridge.lease_status().state == "none"
    # 上層計畫：超過 30 秒沒 poll 就算沒有租約
    assert module.ONLINE_WINDOW_SECONDS <= 30


async def test_a_new_pairing_forgets_the_lease(bridge: LocalBridge) -> None:
    await _poll(bridge, _lease())
    assert bridge.request_end_lease(LEASE_ID) is True
    bridge.invalidate(GENERATION + 1)
    assert bridge.lease_active() is False
    response = await _poll(bridge, _lease(), generation=GENERATION + 1)
    assert response is not None
    assert response.end_lease is None


async def test_ending_asks_in_every_reply_until_the_helper_lets_go(bridge: LocalBridge) -> None:
    await _poll(bridge, _lease())
    assert bridge.request_end_lease(LEASE_ID) is True
    for _ in range(3):
        response = await _poll(bridge, _lease())
        assert response is not None
        assert response.end_lease == LocalEndLease(lease_id=LEASE_ID)
    response = await _poll(bridge, None)
    assert response is not None
    assert response.end_lease is None
    response = await _poll(bridge, None)
    assert response is not None
    assert response.end_lease is None


async def test_ending_does_not_reach_a_later_lease(bridge: LocalBridge) -> None:
    """舊的「結束」不能誤殺 Owner 之後在電腦前開的新租約。"""
    await _poll(bridge, _lease())
    assert bridge.request_end_lease(LEASE_ID) is True
    response = await _poll(bridge, _lease(OTHER_ID))
    assert response is not None
    assert response.end_lease is None
    assert bridge.lease_status().lease_id == OTHER_ID


@pytest.mark.parametrize("reported", [None, OTHER_ID])
async def test_ending_a_lease_that_is_not_there_changes_nothing(
    bridge: LocalBridge, reported: str | None
) -> None:
    await _poll(bridge, None if reported is None else _lease(reported))
    assert bridge.request_end_lease(LEASE_ID) is False
    response = await _poll(bridge, None if reported is None else _lease(reported))
    assert response is not None
    assert response.end_lease is None


async def test_ending_a_stale_lease_changes_nothing(bridge: LocalBridge, clock: Clock) -> None:
    await _poll(bridge, _lease())
    clock.now += module.ONLINE_WINDOW_SECONDS + 1
    assert bridge.request_end_lease(LEASE_ID) is False


async def test_asking_to_end_wakes_the_waiting_poll(bridge: LocalBridge) -> None:
    await _poll(bridge, _lease())
    waiting = asyncio.create_task(bridge.poll(GENERATION, "1.0", hold=5, lease=_lease()))
    await asyncio.sleep(0.01)
    assert not waiting.done()
    assert bridge.request_end_lease(LEASE_ID) is True
    response = await asyncio.wait_for(waiting, 1)
    assert response is not None
    assert response.end_lease == LocalEndLease(lease_id=LEASE_ID)
