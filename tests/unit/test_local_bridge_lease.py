"""小幫手回報的租約狀態（協議第 5 版）：只供參考、過時就當沒有、Touka 只能要求結束。

全部用假時鐘，不連任何東西。租約的權威在小幫手；Touka 這邊只記它回報的編號與剩下秒數。
"""

from __future__ import annotations

import asyncio

import pytest
from src.models.local_bridge import LocalEndLease, LocalLeaseReport
from src.services import local_bridge as module
from src.services.local_bridge import LocalBridge

from tests.support.local_turn import lease_seen, run_report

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
    assert bridge.lease_view().state == "unknown"


async def test_a_reported_lease_is_active_with_touka_clock(
    bridge: LocalBridge, clock: Clock
) -> None:
    await _poll(bridge, _lease(seconds=100))
    status = bridge.lease_view()
    assert status.state == "active"
    assert status.lease_id == LEASE_ID
    assert status.remaining_seconds == 100
    clock.now += 15
    await _poll(bridge, _lease(seconds=85))
    assert bridge.lease_view().remaining_seconds == 85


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
    assert bridge.lease_view().state == "unknown"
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


@pytest.mark.parametrize("reports", [True, False])
async def test_ending_stays_in_every_reply_until_another_lease_or_its_end(
    bridge: LocalBridge, clock: Clock, *, reports: bool
) -> None:
    """沒回報不代表放掉了：暫停中、剛重開的小幫手也不回報（對抗式 DEV-B MEDIUM-2）。"""
    await _poll(bridge, _lease(seconds=100))
    assert bridge.request_end_lease(LEASE_ID) is True
    for _ in range(3):
        response = await _poll(bridge, _lease(seconds=100) if reports else None)
        assert response is not None
        assert response.end_lease == LocalEndLease(lease_id=LEASE_ID)
    clock.now += 101
    response = await _poll(bridge, None)
    assert response is not None
    assert response.end_lease is None


async def test_a_lease_that_does_not_count_is_still_ended(bridge: LocalBridge) -> None:
    """按了結束，下一次 poll 剛好讀不到帳號：要求不能跟著不見。"""
    await _poll(bridge, _lease())
    assert bridge.request_end_lease(LEASE_ID) is True
    for refused in (_lease(), None):
        response = await bridge.poll(GENERATION, "1.0", hold=0, refused_lease=refused)
        assert response is not None
        assert response.end_lease == LocalEndLease(lease_id=LEASE_ID)
    response = await bridge.poll(GENERATION, "1.0", hold=0, refused_lease=_lease(OTHER_ID))
    assert response is not None
    assert response.end_lease is None


async def test_a_kept_end_does_not_hurry_the_polls(bridge: LocalBridge) -> None:
    """小幫手已經不回報了：要求照樣帶著，但 poll 照平常等，不會變成每秒一次。"""
    await _poll(bridge, _lease())
    assert bridge.request_end_lease(LEASE_ID) is True
    waiting = asyncio.create_task(bridge.poll(GENERATION, "1.0", hold=0.05, lease=None))
    await asyncio.sleep(0.01)
    assert not waiting.done()
    response = await asyncio.wait_for(waiting, 1)
    assert response is not None
    assert response.end_lease == LocalEndLease(lease_id=LEASE_ID)


async def test_ending_does_not_reach_a_later_lease(bridge: LocalBridge) -> None:
    """舊的「結束」不能誤殺 Owner 之後在電腦前開的新租約。"""
    await _poll(bridge, _lease())
    assert bridge.request_end_lease(LEASE_ID) is True
    response = await _poll(bridge, _lease(OTHER_ID))
    assert response is not None
    assert response.end_lease is None
    assert bridge.lease_view().lease_id == OTHER_ID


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


# --- 小幫手另外回報的樣子（ADR-0353 PR 7a）：只給人看 ---


def _ended(lease_id: str, reason: str = "touka") -> dict[str, str]:
    return {"id": lease_id, "reason": reason}


async def _told(bridge: LocalBridge, state: str, *, lease: bool = False, **changes: object) -> None:
    """一次 poll（``lease`` 是有沒有帶租約），接著一份回報."""
    await _poll(bridge, _lease() if lease else None)
    extra = {key: changes.pop(key) for key in ("blocked", "instance") if key in changes}
    bridge.accept_run_report(GENERATION, run_report(lease=lease_seen(state, **changes), **extra))


async def test_what_the_page_sees_when_nothing_was_asked(bridge: LocalBridge, clock: Clock) -> None:
    assert bridge.lease_view().state == "unknown", "不在線"
    await _poll(bridge, None)
    assert bridge.lease_view().state == "unknown", "沒有回報過"
    await _told(bridge, "none", last_end=_ended(OTHER_ID, "expired"), blocked=["asks_paused"])
    seen = bridge.lease_view()
    assert (seen.state, seen.lease_id, seen.remaining_seconds) == ("none", None, None)
    assert seen.last_end is not None
    assert (seen.last_end.reason, seen.blocked) == ("expired", ["asks_paused"])
    for state in ("unreadable", "unsaved"):
        await _told(bridge, state)
        assert bridge.lease_view().state == state
    await _told(bridge, "active")
    assert bridge.lease_view().state == "unknown", "poll 不算數的租約（例如讀不到帳號）"
    await _told(bridge, "none", lease=True)
    assert bridge.lease_view().state == "active", "poll 有租約就看 poll"
    clock.now += module.FOLDER_REPORT_MAX_AGE_SECONDS + 1
    await _poll(bridge, None)
    assert bridge.lease_view().state == "unknown", "回報太舊"


async def test_a_paused_lease_shows_why_and_how_long(bridge: LocalBridge, clock: Clock) -> None:
    await _told(bridge, "paused", seconds=100)
    clock.now += 10
    seen = bridge.lease_view()
    assert (seen.state, seen.lease_id, seen.remaining_seconds) == ("paused", LEASE_ID, 90)
    assert seen.paused == ["locked"]
    clock.now += 9
    await _poll(bridge, None)
    clock.now += 19
    await _poll(bridge, None)
    clock.now += 19
    await _poll(bridge, None)
    assert bridge.lease_view().remaining_seconds == 43


async def test_a_paused_lease_that_ran_out_is_not_shown_as_open(
    bridge: LocalBridge, clock: Clock
) -> None:
    await _told(bridge, "paused", seconds=10)
    clock.now += 11
    assert bridge.lease_view().state == "unknown"
    assert bridge.request_end_lease(LEASE_ID) is False


async def test_ending_ends_only_when_the_helper_says_so(bridge: LocalBridge) -> None:
    await _poll(bridge, _lease())
    assert bridge.request_end_lease(LEASE_ID) is True
    assert bridge.lease_view().state == "ending"
    await _told(bridge, "paused")
    assert bridge.lease_view().state == "ending"
    # 紀錄還沒寫進去、檔案又讀不到：重開可能又回來，都不能說結束了
    for revision, state in enumerate(("unsaved", "unreadable"), start=2):
        lease = lease_seen(state, last_end=_ended(LEASE_ID))
        bridge.accept_run_report(GENERATION, run_report(revision=revision, lease=lease))
        assert bridge.lease_view().state == state
    bridge.accept_run_report(
        GENERATION, run_report(revision=4, lease=lease_seen("none", last_end=_ended(OTHER_ID)))
    )
    assert bridge.lease_view().state == "none", "結束的是更早的那一個"


async def test_the_next_lease_is_not_hidden_by_the_one_that_ended(bridge: LocalBridge) -> None:
    """結束之後又開了一個、還沒 poll 就暫停：要看得到新的，也結束得了."""
    await _poll(bridge, _lease())
    assert bridge.request_end_lease(LEASE_ID) is True
    await _poll(bridge, None)
    await _told(bridge, "paused", id=OTHER_ID, last_end=_ended(LEASE_ID))
    seen = bridge.lease_view()
    assert (seen.state, seen.lease_id) == ("paused", OTHER_ID)
    assert bridge.request_end_lease(OTHER_ID) is True


async def test_ended_wins_over_the_poll_before_it(bridge: LocalBridge) -> None:
    """小幫手說結束了，Touka 手上還是上一次 poll 的租約：畫面不能跳回「有效」."""
    await _poll(bridge, _lease())
    assert bridge.request_end_lease(LEASE_ID) is True
    bridge.accept_run_report(
        GENERATION, run_report(lease=lease_seen("none", last_end=_ended(LEASE_ID)))
    )
    assert bridge.lease_active() is True
    seen = bridge.lease_view()
    assert (seen.state, seen.lease_id) == ("ended", LEASE_ID)


@pytest.mark.parametrize("state", ["none", "paused", "unreadable", "unsaved", "active"])
async def test_a_report_never_takes_back_an_end(bridge: LocalBridge, state: str) -> None:
    """只有 poll 能說那個租約不在了；回報（含重開之後什麼都不記得的）只給人看."""
    await _poll(bridge, _lease())
    assert bridge.request_end_lease(LEASE_ID) is True
    other = {"id": OTHER_ID} if state in ("active", "paused") else {}
    await _told(bridge, state, instance="R" * 22, **other)
    bridge.lease_view()
    response = await _poll(bridge, None)
    assert response is not None
    assert response.end_lease == LocalEndLease(lease_id=LEASE_ID)


async def test_a_paused_lease_can_be_ended(bridge: LocalBridge, clock: Clock) -> None:
    await _told(bridge, "paused", seconds=100)
    assert bridge.request_end_lease(OTHER_ID) is False
    assert bridge.request_end_lease(LEASE_ID) is True
    assert bridge.lease_for_run() is None
    response = await _poll(bridge, None)
    assert response is not None
    assert response.end_lease == LocalEndLease(lease_id=LEASE_ID)
    clock.now += 101
    response = await _poll(bridge, None)
    assert response is not None
    assert response.end_lease is None


@pytest.mark.parametrize("why", ["old report", "offline"])
async def test_a_paused_lease_nobody_is_sure_about_is_not_ended(
    bridge: LocalBridge, clock: Clock, why: str
) -> None:
    await _told(bridge, "paused")
    if why == "old report":
        clock.now += module.FOLDER_REPORT_MAX_AGE_SECONDS + 1
        await _poll(bridge, None)
    else:
        clock.now += module.ONLINE_WINDOW_SECONDS + 1
    assert bridge.request_end_lease(LEASE_ID) is False


async def test_a_report_never_opens_anything(bridge: LocalBridge) -> None:
    """有權杖的人能假造回報：能不能跑、換了沒有、還剩多久，都只看 poll."""
    await _told(bridge, "active")
    assert (bridge.lease_active(), bridge.lease_for_run()) == (False, None)
    assert (bridge.lease_replaced(OTHER_ID), bridge.lease_seconds_left()) == (False, 0)
    await _poll(bridge, _lease(OTHER_ID, 50))
    bridge.accept_run_report(GENERATION, run_report(revision=9, lease=lease_seen("active")))
    assert (bridge.lease_for_run(), bridge.lease_seconds_left()) == (OTHER_ID, 50)
    assert bridge.lease_replaced(LEASE_ID) is True
