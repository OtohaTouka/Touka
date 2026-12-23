"""租約與程式回報給 Touka（ADR-0353 PR 7a）：什麼時候送、送什麼。

接上 service 的在 test_local_helper_run_jobs.py，程式清單在 test_local_helper_runs.py。
"""

from __future__ import annotations

from typing import Any

import pytest
from touka_local.lease import LeaseTold
from touka_local.protocol import (
    MAX_REPORTED_ENDED,
    MAX_REPORTED_RUNS,
    RUN_REPORT_FIELDS,
    RUN_REPORT_LEASE_FIELDS,
)
from touka_local.run_report import (
    OLD_TOUKA_SECONDS,
    RUN_REPORT_BUSY_SECONDS,
    RUN_REPORT_SECONDS,
    RunReporter,
    run_news,
)
from touka_local.runs import MAX_RUNNING

LEASE = "L" * 22


def _program(run: str = "r1", **changes: Any) -> dict[str, Any]:
    return {"run": run, "seconds": 5, "stopping": False, "starting": False, **changes}


def _news(
    lease: LeaseTold | None = None,
    blocked: tuple[str, ...] = (),
    waiting: str | None = None,
    running: tuple[dict[str, Any], ...] = (),
    recent: tuple[dict[str, Any], ...] = (),
) -> dict[str, Any]:
    told = LeaseTold("active", LEASE, 600) if lease is None else lease
    return run_news(
        lease=told,
        blocked=list(blocked),
        waiting=waiting,
        running=list(running),
        recent=list(recent),
    )


def test_the_content_has_exactly_the_protocol_fields() -> None:
    news = _news(LeaseTold("paused", LEASE, 600, ("lease_exposed",), ("M" * 22, "touka")))
    assert set(news) | {"protocol", "instance", "revision"} == RUN_REPORT_FIELDS
    assert set(news["lease"]) == RUN_REPORT_LEASE_FIELDS
    assert news["lease"] == {
        "state": "paused",
        "id": LEASE,
        "remaining_seconds": 600,
        "paused": ["lease_exposed"],
        "last_end": {"id": "M" * 22, "reason": "touka"},
    }
    assert _news(LeaseTold("none"))["lease"] == {
        "state": "none",
        "id": None,
        "remaining_seconds": None,
        "paused": [],
        "last_end": None,
    }


def test_every_program_that_may_run_fits_in_a_report() -> None:
    assert MAX_REPORTED_RUNS >= MAX_RUNNING
    assert MAX_REPORTED_ENDED == 10


def test_the_first_one_is_due_and_then_it_waits(clock) -> None:
    reporter, news = RunReporter(clock=clock), _news()
    assert reporter.due("fp", news)
    reporter.answered("fp", news, 200)
    clock.now += RUN_REPORT_SECONDS - 1
    assert not reporter.due("fp", news)
    clock.now += 1
    assert reporter.due("fp", news)


def test_while_a_program_runs_it_is_sent_more_often(clock) -> None:
    reporter, news = RunReporter(clock=clock), _news(running=(_program(),))
    reporter.answered("fp", news, 200)
    clock.now += RUN_REPORT_BUSY_SECONDS - 1
    assert not reporter.due("fp", news)
    clock.now += 1
    assert reporter.due("fp", news)


@pytest.mark.parametrize(
    "changed",
    [
        _news(LeaseTold("active", "M" * 22, 600), running=(_program(),)),
        _news(LeaseTold("paused", LEASE, 600, ("lease_exposed",)), running=(_program(),)),
        _news(LeaseTold("active", LEASE, 600, (), ("M" * 22, "touka")), running=(_program(),)),
        _news(blocked=("run_crowded",), running=(_program(),)),
        _news(waiting="job-1", running=(_program(),)),
        _news(running=(_program(stopping=True),)),
        _news(running=(_program(starting=True),)),
        _news(running=(_program(), _program("r2"))),
        _news(running=()),
        _news(running=(_program(),), recent=(_program("r0"),)),
    ],
    ids=[
        *("lease", "paused", "last_end", "blocked", "waiting", "stopping", "starting"),
        *("another", "gone", "ended"),
    ],
)
def test_a_change_is_due_at_once(clock, changed: dict[str, Any]) -> None:
    reporter = RunReporter(clock=clock)
    reporter.answered("fp", _news(running=(_program(),)), 200)
    assert reporter.due("fp", changed)


def test_seconds_going_by_are_not_a_change(clock) -> None:
    reporter = RunReporter(clock=clock)
    ended = {**_program("r0"), "ended_seconds_ago": 1}
    reporter.answered("fp", _news(running=(_program(),), recent=(ended,)), 200)
    later = _news(
        LeaseTold("active", LEASE, 595),
        running=(_program(seconds=10),),
        recent=({**ended, "ended_seconds_ago": 6},),
    )
    assert not reporter.due("fp", later)


def test_only_a_404_means_an_older_touka(clock) -> None:
    """舊的 Touka 沒有這個入口：10 分鐘再試一次，內容變了也不急。"""
    reporter = RunReporter(clock=clock)
    reporter.answered("fp", _news(), 404)
    clock.now += OLD_TOUKA_SECONDS - 1
    assert not reporter.due("fp", _news(waiting="job-1"))
    clock.now += 1
    assert reporter.due("fp", _news())


@pytest.mark.parametrize("status", [0, 204, 401, 409, 422, 500])
def test_other_failures_are_tried_again_soon(clock, status: int) -> None:
    reporter = RunReporter(clock=clock)
    reporter.answered("fp", _news(), status)
    clock.now += RUN_REPORT_SECONDS - 1
    assert not reporter.due("fp", _news(waiting="job-1"))
    clock.now += 1
    assert reporter.due("fp", _news())


@pytest.mark.parametrize("status", [200, 404, 500])
def test_a_new_connection_or_pairing_reports_at_once(clock, status: int) -> None:
    reporter = RunReporter(clock=clock)
    assert reporter.due("fp", _news())
    reporter.answered("fp", _news(), status)
    assert not reporter.due("fp", _news())
    reporter.connection_lost()
    assert reporter.due("fp", _news())
    reporter.answered("fp", _news(), status)
    # 送到一半換了配對：上一個配對的回答不能讓新的等
    assert reporter.due("fp-2", _news())
    assert reporter.due("fp-2", _news())
