"""小幫手連線的紀錄：連上、斷線、換版本、被拒、租約各記一次，不能被洗版，也不寫對方給的怪字。

全部用假時鐘直接操作通道，看日誌多了哪幾行；不連任何東西。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pytest
from src.models.local_bridge import PROTOCOL_VERSION, LocalLeaseReport
from src.services import local_bridge_log as module
from src.services.local_bridge import ONLINE_WINDOW_SECONDS, LocalBridge
from src.services.local_bridge_log import Refusal

if TYPE_CHECKING:
    from collections.abc import Callable

    Lines = Callable[[], list[str]]

GENERATION = 1
LEASE = "L" * 22
OTHER = "M" * 22
WINDOW = module.REPEAT_WINDOW_SECONDS
MOST = module.CHANGE_LINES_PER_WINDOW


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


@pytest.fixture
def lines(caplog: pytest.LogCaptureFixture) -> Lines:
    """讀走到目前為止的紀錄（讀過就清掉）。"""
    caplog.set_level(logging.DEBUG)

    def read() -> list[str]:
        found = [r.getMessage() for r in caplog.records if r.name == module.logger.name]
        caplog.clear()
        return found

    return read


def _lease(lease_id: str = LEASE, seconds: int = 3600) -> LocalLeaseReport:
    return LocalLeaseReport(id=lease_id, remaining_seconds=seconds)


async def _poll(
    bridge: LocalBridge,
    version: str = "0.8.2",
    *,
    generation: int = GENERATION,
    lease: LocalLeaseReport | None = None,
    refused: LocalLeaseReport | None = None,
) -> None:
    await bridge.poll(generation, version, hold=0, lease=lease, refused_lease=refused)


# --- 連上、斷線、換版本 ---


async def test_connecting_is_logged_once(bridge: LocalBridge, clock: Clock, lines: Lines) -> None:
    await _poll(bridge)
    assert lines() == ["Local helper connected (version 0.8.2)"]
    for _ in range(50):
        clock.now += 5
        await _poll(bridge)
    assert lines() == []


async def test_going_quiet_is_logged_once_when_someone_looks(
    bridge: LocalBridge, clock: Clock, lines: Lines
) -> None:
    await _poll(bridge)
    lines()
    clock.now += 300
    assert bridge.online is False
    assert lines() == ["Local helper disconnected: no contact for 300 s"]
    clock.now += 60
    assert bridge.online is False
    assert bridge.folder_list().state == "offline"
    assert lines() == []
    await _poll(bridge)
    assert lines() == ["Local helper connected again (version 0.8.2) after 360 s without contact"]


async def test_coming_back_unnoticed_is_one_line(
    bridge: LocalBridge, clock: Clock, lines: Lines
) -> None:
    """斷線期間沒有人看：重新連上只寫一行，不會同一刻先補一行斷線。"""
    await _poll(bridge)
    lines()
    clock.now += ONLINE_WINDOW_SECONDS + 1
    await _poll(bridge)
    assert lines() == ["Local helper connected again (version 0.8.2) after 21 s without contact"]


async def test_each_disconnection_is_logged(
    bridge: LocalBridge, clock: Clock, lines: Lines
) -> None:
    for _ in range(2):
        await _poll(bridge)
        lines()
        clock.now += 30
        assert bridge.online is False
        assert lines() == ["Local helper disconnected: no contact for 30 s"]


def test_a_helper_that_never_came_is_not_a_disconnection(bridge: LocalBridge, lines: Lines) -> None:
    assert bridge.online is False
    bridge.invalidate(GENERATION)
    assert bridge.online is False
    assert lines() == []


async def test_a_new_version_while_connected_is_logged(
    bridge: LocalBridge, clock: Clock, lines: Lines
) -> None:
    await _poll(bridge, "0.8.1")
    lines()
    clock.now += 5
    await _poll(bridge, "0.8.2")
    assert lines() == ["Local helper changed version while connected: 0.8.1 -> 0.8.2"]


@pytest.mark.parametrize("version", ["0.8.2\nERROR forged", "0.8.2\n", "０.８.２", "0.8 2", "‮1"])
async def test_an_odd_version_is_not_written(
    bridge: LocalBridge, clock: Clock, lines: Lines, version: str
) -> None:
    """三種會寫版本的行都要擋：第一次連上、重新連上、在線中換版本。"""
    await _poll(bridge, version)
    assert lines() == ["Local helper connected (version (odd version))"]
    clock.now += 60
    await _poll(bridge, version)
    assert lines() == [
        "Local helper connected again (version (odd version)) after 60 s without contact"
    ]
    await _poll(bridge, "0.8.2")
    assert lines() == ["Local helper changed version while connected: (odd version) -> 0.8.2"]
    await _poll(bridge, version)
    assert lines() == ["Local helper changed version while connected: 0.8.2 -> (odd version)"]


async def test_two_odd_versions_are_not_a_change(bridge: LocalBridge, lines: Lines) -> None:
    await _poll(bridge, "0.8 2")
    lines()
    await _poll(bridge, "0.8 3")
    assert lines() == []


async def test_a_poll_from_an_old_pairing_is_not_a_connection(
    bridge: LocalBridge, lines: Lines
) -> None:
    bridge.invalidate(GENERATION + 1)
    await _poll(bridge, lease=_lease())
    assert lines() == []


async def test_connecting_after_a_new_pairing_is_logged(
    bridge: LocalBridge, clock: Clock, lines: Lines
) -> None:
    await _poll(bridge)
    clock.now += 1
    bridge.invalidate(GENERATION + 1)
    lines()
    await _poll(bridge, generation=GENERATION + 1)
    assert lines() == ["Local helper connected (version 0.8.2)"]


# --- 被拒 ---


@pytest.mark.parametrize(
    ("protocol", "older"), [(PROTOCOL_VERSION - 1, "the helper"), (PROTOCOL_VERSION + 1, "Touka")]
)
def test_a_protocol_mismatch_says_who_is_older(
    bridge: LocalBridge, lines: Lines, protocol: int, older: str
) -> None:
    bridge.note_mismatch(protocol)
    assert lines() == [
        f"Local helper refused: it uses protocol {protocol} and Touka uses {PROTOCOL_VERSION}, "
        f"so {older} is older"
    ]


def test_each_protocol_has_its_own_window(bridge: LocalBridge, lines: Lines) -> None:
    for _ in range(3):
        bridge.note_mismatch(1)
        bridge.note_mismatch(2)
    assert len(lines()) == 2


@pytest.mark.parametrize("protocol", [0, -1, 100, 10**4000, PROTOCOL_VERSION])
def test_a_protocol_out_of_range_is_not_logged(
    bridge: LocalBridge, lines: Lines, protocol: int
) -> None:
    bridge.note_mismatch(protocol)
    assert lines() == []


@pytest.mark.parametrize("reason", list(Refusal))
def test_a_repeated_refusal_is_one_line_per_window(
    bridge: LocalBridge, clock: Clock, lines: Lines, reason: Refusal
) -> None:
    start = clock.now
    while clock.now - start < WINDOW:
        bridge.log.refused(reason)
        clock.now += 5
    first = f"Local helper refused: {reason.value}"
    assert lines() == [first]
    bridge.log.refused(reason)
    held = int(WINDOW / 5) - 1
    assert lines() == [f"{first} ({held} more not logged before this)"]


def test_refusals_do_not_hide_each_other(bridge: LocalBridge, lines: Lines) -> None:
    for reason in Refusal:
        bridge.log.refused(reason)
    assert len(lines()) == len(Refusal)


def test_a_new_pairing_starts_the_windows_again(bridge: LocalBridge, lines: Lines) -> None:
    """剛記過「用的是之前的配對」，人重新配對又貼到舊的：馬上要看得到，也不帶之前的次數。"""
    bridge.log.refused(Refusal.OLD_PAIRING)
    bridge.log.refused(Refusal.OLD_PAIRING)
    lines()
    bridge.invalidate(GENERATION + 1)
    bridge.log.refused(Refusal.OLD_PAIRING)
    assert lines() == [f"Local helper refused: {Refusal.OLD_PAIRING.value}"]


# --- 租約 ---


async def test_a_lease_is_logged_when_it_appears_changes_and_goes(
    bridge: LocalBridge, clock: Clock, lines: Lines
) -> None:
    await _poll(bridge)
    lines()
    await _poll(bridge, lease=_lease(seconds=100))
    assert lines() == ["Local helper reports lease LLLLLL (100 s left)"]
    clock.now += 5
    await _poll(bridge, lease=_lease(seconds=95))
    assert lines() == []
    await _poll(bridge, lease=_lease(OTHER, 50))
    assert lines() == ["Local helper reports lease MMMMMM (50 s left)"]
    await _poll(bridge)
    assert lines() == ["Local helper no longer reports lease MMMMMM"]
    await _poll(bridge)
    assert lines() == []


async def test_ending_from_the_settings_page_is_logged_once(
    bridge: LocalBridge, lines: Lines
) -> None:
    await _poll(bridge, lease=_lease())
    lines()
    assert bridge.request_end_lease(OTHER) is False
    assert lines() == []
    assert bridge.request_end_lease(LEASE) is True
    assert bridge.request_end_lease(LEASE) is True
    assert lines() == ["Local helper was asked to end lease LLLLLL from the settings page"]


async def test_a_refused_lease_is_logged_once_and_not_as_gone(
    bridge: LocalBridge, clock: Clock, lines: Lines
) -> None:
    """租約本來有效，後來帳號不能用：只說不算數，不說「不見了」。"""
    await _poll(bridge, lease=_lease())
    lines()
    ending = (
        "Local helper reports lease LLLLLL, which does not count: the paired account "
        "cannot be used or read, or the helper is too old to be told about it"
    )
    await _poll(bridge, refused=_lease())
    assert lines() == [ending]
    clock.now += 1
    await _poll(bridge, refused=_lease())
    await _poll(bridge)
    assert lines() == []
    # 帳號讀得到了，同一個租約又有效；再次不算數要再記
    await _poll(bridge, lease=_lease())
    assert lines() == ["Local helper reports lease LLLLLL (3600 s left)"]
    await _poll(bridge, refused=_lease())
    assert lines() == [ending]


# --- 拿著權杖的程式不能洗版 ---


async def test_flapping_reports_cannot_flood_the_log(
    bridge: LocalBridge, clock: Clock, lines: Lines
) -> None:
    for _ in range(100):
        clock.now += 1
        await _poll(bridge, "0.8.1")
        await _poll(bridge, "0.8.2", lease=_lease())
    found = lines()
    assert sum("changed version" in line for line in found) == MOST
    assert sum("lease" in line for line in found) == MOST
    assert len(found) == 1 + 2 * MOST


async def test_flapping_does_not_hide_a_refused_lease(bridge: LocalBridge, lines: Lines) -> None:
    for _ in range(MOST + 1):
        await _poll(bridge, lease=_lease())
        await _poll(bridge)
    lines()
    await _poll(bridge, refused=_lease())
    assert len(lines()) == 1


async def test_refused_leases_cannot_flood_the_log(bridge: LocalBridge, lines: Lines) -> None:
    for _ in range(50):
        await _poll(bridge, refused=_lease())
        await _poll(bridge, refused=_lease(OTHER))
    assert sum("does not count" in line for line in lines()) == MOST


# --- 等級 ---


async def test_refusals_are_warnings_and_the_rest_is_info(
    bridge: LocalBridge, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    await _poll(bridge, lease=_lease())
    clock.now += 60
    assert bridge.online is False
    bridge.log.refused(Refusal.PAIRING_CHANGED)
    ours = [r for r in caplog.records if r.name == module.logger.name]
    assert len(ours) == 4
    assert {r.levelno for r in ours} == {logging.INFO}
    caplog.clear()
    bridge.note_mismatch(1)
    for reason in set(Refusal) - {Refusal.PAIRING_CHANGED}:
        bridge.log.refused(reason)
    ours = [r for r in caplog.records if r.name == module.logger.name]
    assert len(ours) == len(Refusal)
    assert {r.levelno for r in ours} == {logging.WARNING}
