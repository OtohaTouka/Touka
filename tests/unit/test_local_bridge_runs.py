"""小幫手回報的租約與程式（ADR-0353 PR 7a）：只放記憶體、分得出新舊、過期不顯示、只給人看."""

from __future__ import annotations

import pytest
from src.services.local_bridge import (
    FOLDER_REPORT_MAX_AGE_SECONDS,
    ONLINE_WINDOW_SECONDS,
    LocalBridge,
    shown_run_report,
)

from tests.support.local_turn import ended_row, run_report, run_row

GENERATION = 1


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def bridge(clock: _Clock) -> LocalBridge:
    return LocalBridge(clock=clock)


async def _poll(bridge: LocalBridge, generation: int = GENERATION) -> None:
    await bridge.poll(generation, "0.18.0", hold=0)


def _jobs(bridge: LocalBridge) -> list[str] | None:
    listed = bridge.run_list()
    return None if listed.running is None else [row.job for row in listed.running]


async def test_the_list_says_why_it_is_empty(bridge: LocalBridge, clock: _Clock) -> None:
    assert bridge.run_list().state == "offline"
    await _poll(bridge)
    listed = bridge.run_list()
    assert (listed.state, listed.running, listed.recent) == ("waiting", None, None)
    bridge.accept_run_report(GENERATION, run_report(running=[run_row()], waiting="job-9"))
    listed = bridge.run_list()
    assert (listed.state, listed.waiting, _jobs(bridge)) == ("ok", "job-9", ["job-1"])
    clock.now += ONLINE_WINDOW_SECONDS + 1
    assert (bridge.run_list().state, bridge.run_list().running) == ("offline", None)
    clock.now += FOLDER_REPORT_MAX_AGE_SECONDS
    await _poll(bridge)
    listed = bridge.run_list()
    assert (listed.state, listed.waiting, listed.running, listed.recent) == (
        "stale", None, None, None,
    )  # fmt: skip


async def test_the_seconds_go_on(bridge: LocalBridge, clock: _Clock) -> None:
    """小幫手 15 到 30 秒才送一次：中間的秒數用 Touka 的時鐘補."""
    await _poll(bridge)
    report = run_report(
        running=[run_row(seconds=5)], recent=[ended_row(seconds=7, ended_seconds_ago=60)]
    )
    bridge.accept_run_report(GENERATION, report)
    clock.now += 12.5
    for _ in range(2):  # 讀兩次不會加兩次
        listed = bridge.run_list()
        assert listed.running is not None
        assert listed.recent is not None
        assert listed.running[0].seconds == 17
        assert (listed.recent[0].seconds, listed.recent[0].ended_seconds_ago) == (7, 72)


async def test_older_and_foreign_reports_are_dropped(bridge: LocalBridge) -> None:
    bridge.accept_run_report(GENERATION, run_report(running=[run_row("early")]))
    await _poll(bridge)
    assert bridge.run_list().state == "waiting", "還沒有來過的小幫手不收"
    bridge.accept_run_report(GENERATION, run_report(revision=2, running=[run_row("new")]))
    bridge.accept_run_report(GENERATION, run_report(revision=1, running=[run_row("old")]))
    bridge.accept_run_report(GENERATION + 1, run_report(revision=9, running=[run_row("other")]))
    assert _jobs(bridge) == ["new"]
    # 重開之後次數從頭算，靠啟動編號分辨
    bridge.accept_run_report(
        GENERATION, run_report(instance="J" * 22, revision=1, running=[run_row("again")])
    )
    assert _jobs(bridge) == ["again"]


async def test_one_forged_report_does_not_keep_the_real_ones_out(
    bridge: LocalBridge, clock: _Clock
) -> None:
    """次數寫得很大的一份最多擋到它過時."""
    await _poll(bridge)
    bridge.accept_run_report(GENERATION, run_report(revision=2**40, running=[run_row("forged")]))
    clock.now += FOLDER_REPORT_MAX_AGE_SECONDS + 1
    await _poll(bridge)
    bridge.accept_run_report(GENERATION, run_report(revision=3, running=[run_row("real")]))
    assert _jobs(bridge) == ["real"]


@pytest.mark.parametrize("generation", [GENERATION, GENERATION + 1])
async def test_a_new_pairing_forgets_it(bridge: LocalBridge, generation: int) -> None:
    await _poll(bridge)
    bridge.accept_run_report(GENERATION, run_report(running=[run_row()]))
    bridge.invalidate(generation)
    await _poll(bridge, generation)
    assert bridge.run_list().state == "waiting"
    assert bridge.lease_view().state == "unknown"


async def test_only_a_fresh_report_says_who_is_waiting(bridge: LocalBridge, clock: _Clock) -> None:
    await _poll(bridge)
    assert bridge.waiting_job is None
    bridge.accept_run_report(GENERATION, run_report(waiting="job-9"))
    assert bridge.waiting_job == "job-9"
    clock.now += FOLDER_REPORT_MAX_AGE_SECONDS + 1
    assert bridge.waiting_job is None


def test_commands_are_covered_before_they_are_kept() -> None:
    secret = "sk-" + "a1B2" * 12
    long = "x" * 3_990 + " " + secret  # 切在金鑰中間：後面還有，Touka 才知道要丟掉那一段
    report = run_report(
        running=[
            run_row(command=f"a.exe --key {secret}"),
            run_row("job-2", command=f"echo {long}"[:4_001]),
        ],
        recent=[ended_row(command="a.exe \u202egnp.exe\x9b\tb\nc")],
    )
    shown = shown_run_report(report)
    assert secret[:12] not in shown.model_dump_json()
    assert all(len(row.command) <= 200 for row in shown.running)
    assert shown.recent[0].command == "a.exe  gnp.exe  b c"
    assert shown.model_copy(update={"running": [], "recent": []}) == report.model_copy(
        update={"running": [], "recent": []}
    )
