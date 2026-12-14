"""每天的租約（ADR-0353 PR 3c-1）：開始要證明、變成無效就是終點、結束一定落盤。"""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from touka_local import lease as lease_module
from touka_local.errors import Refused
from touka_local.fsops import durable_write_text, temporary_path
from touka_local.helper_stepup import (
    STEP_UP_BROKEN,
    STEP_UP_NEWER,
    STEP_UP_OK,
    StepUpStatus,
)
from touka_local.lease import (
    EVENT_ENDING_SOON,
    LEASE_FILE,
    REASON_CLOCK,
    REASON_EXPIRED,
    REASON_PAIRING,
    REASON_STEP_UP,
    REASON_STOPPED,
    REASON_TOUKA,
    REASON_TOUKA_STEP_UP,
    SEEN_EVERY_SECONDS,
    EnrollmentUnknown,
    LeaseBook,
    LeaseStatus,
)
from touka_local.protocol import MAX_LEASE_SECONDS, NONCE
from touka_local.view import (
    TRAY_NOTICE_LIMIT,
    lease_event_text,
    lease_status_text,
    step_up_status_text,
)

if TYPE_CHECKING:
    from pathlib import Path

T0 = 1_800_000_000
PROOF = object()


class Clock:
    def __init__(self) -> None:
        self.wall = float(T0)
        self.mono = 1000.0

    def tick(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds


class Context:
    def __init__(self) -> None:
        self.pairing: str | None = "pair-1"
        self.enrolled: str | None = "enrol-1"
        self.unknown = False
        self.allowed = True
        self.proofs = {PROOF}

    def pairing_fingerprint(self) -> str | None:
        return self.pairing

    def enrollment(self) -> str | None:
        if self.unknown:
            raise EnrollmentUnknown
        return self.enrolled

    def may_lease(self) -> bool:
        return self.allowed

    def consume_proof(self, proof: object) -> str | None:
        if proof not in self.proofs:
            return None
        self.proofs.discard(proof)
        return self.enrolled


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def context() -> Context:
    return Context()


def _book(tmp_path: Path, clock: Clock, context: Context) -> LeaseBook:
    book = LeaseBook(
        tmp_path / LEASE_FILE, context, wall=lambda: clock.wall, mono=lambda: clock.mono
    )
    book.load()
    return book


def _stored(tmp_path: Path) -> dict[str, object]:
    return json.loads((tmp_path / LEASE_FILE).read_text(encoding="utf-8"))


def _started(tmp_path: Path, clock: Clock, context: Context) -> LeaseBook:
    book = _book(tmp_path, clock, context)
    book.start_lease(PROOF)
    return book


def _reasons(book: LeaseBook) -> list[str]:
    return [event.kind for event in book.take_events()]


# --- 開始 ---


def test_a_verified_start_writes_the_lease_and_reports_it(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    reported = book.report()
    assert reported is not None
    lease_id, remaining = reported
    assert NONCE.fullmatch(lease_id)
    assert remaining == MAX_LEASE_SECONDS
    stored = _stored(tmp_path)
    assert stored["id"] == lease_id
    assert (stored["start"], stored["end"]) == (T0, T0 + MAX_LEASE_SECONDS)
    assert (stored["pairing"], stored["stepup"]) == ("pair-1", "enrol-1")


def test_no_proof_no_lease(tmp_path, clock, context) -> None:
    book = _book(tmp_path, clock, context)
    with pytest.raises(Refused) as caught:
        book.start_lease(object())
    assert caught.value.code == "lease_proof"
    assert book.report() is None
    assert not (tmp_path / LEASE_FILE).exists()


def test_a_proof_works_once(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    with pytest.raises(Refused):
        book.start_lease(PROOF)


@pytest.mark.parametrize("blocker", ["allowed", "pairing"])
def test_no_lease_while_exposed_unmounted_or_unpaired(tmp_path, clock, context, blocker) -> None:
    if blocker == "allowed":
        context.allowed = False
    else:
        context.pairing = None
    book = _book(tmp_path, clock, context)
    with pytest.raises(Refused) as caught:
        book.start_lease(PROOF)
    assert caught.value.code == "lease_unavailable"
    assert PROOF in context.proofs, "擋下時不吃掉證明"


def test_restarting_gives_a_new_id(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    first = book.report()
    second_proof = object()
    context.proofs.add(second_proof)
    clock.tick(60)
    book.start_lease(second_proof)
    second = book.report()
    assert first is not None
    assert second is not None
    assert second[0] != first[0]
    assert second[1] == MAX_LEASE_SECONDS


def test_a_failed_start_write_leaves_no_lease(tmp_path, clock, context, monkeypatch) -> None:
    book = _book(tmp_path, clock, context)

    def broken(path, text):
        temporary_path(path).write_text(text, encoding="utf-8")
        raise OSError("disk")

    monkeypatch.setattr(lease_module, "durable_write_text", broken)
    with pytest.raises(Refused) as caught:
        book.start_lease(PROOF)
    assert caught.value.code == "lease_write"
    assert book.report() is None
    assert not temporary_path(tmp_path / LEASE_FILE).exists()


# --- 到期與時鐘 ---


def test_it_expires_after_a_day_and_says_so(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    book.take_events()
    clock.tick(MAX_LEASE_SECONDS)
    assert book.report() is None
    assert _stored(tmp_path)["ended"] is True
    assert _reasons(book) == [REASON_EXPIRED]


def test_the_monotonic_clock_caps_it_too(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    clock.mono += MAX_LEASE_SECONDS
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_EXPIRED


def test_remaining_is_the_earlier_of_the_two_clocks(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    clock.mono += 3600
    reported = book.report()
    assert reported is not None
    assert reported[1] == MAX_LEASE_SECONDS - 3600


def test_moving_the_clock_before_the_start_ends_it(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    clock.wall -= 1
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_CLOCK


def test_moving_the_clock_back_a_lot_ends_it(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    clock.tick(3 * 3600)
    book.tick()
    clock.wall -= 2 * 3600
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_CLOCK


def test_a_small_clock_correction_is_fine(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    clock.tick(3600)
    book.tick()
    clock.wall -= 60
    assert book.report() is not None


def test_an_ended_lease_stays_ended_when_the_clock_comes_back(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    clock.wall += MAX_LEASE_SECONDS
    assert book.report() is None
    clock.wall -= MAX_LEASE_SECONDS
    assert book.report() is None
    reopened = _book(tmp_path, clock, context)
    assert reopened.report() is None


def test_seen_is_written_every_ten_minutes(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    clock.tick(SEEN_EVERY_SECONDS - 1)
    book.tick()
    assert _stored(tmp_path)["seen"] == T0
    clock.tick(1)
    book.tick()
    assert _stored(tmp_path)["seen"] == T0 + SEEN_EVERY_SECONDS


def test_a_restart_checks_seen(tmp_path, clock, context) -> None:
    _started(tmp_path, clock, context)
    clock.tick(SEEN_EVERY_SECONDS)
    book = _book(tmp_path, clock, context)
    book.tick()
    clock.wall -= SEEN_EVERY_SECONDS
    reopened = _book(tmp_path, clock, context)
    assert reopened.report() is None
    assert _stored(tmp_path)["reason"] == REASON_CLOCK


def test_ending_soon_is_said_once(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    book.take_events()
    clock.tick(MAX_LEASE_SECONDS - 600)
    book.tick()
    book.tick()
    assert _reasons(book) == [EVENT_ENDING_SOON]


# --- 配對、驗證、暫停 ---


def test_a_new_pairing_ends_it_even_without_writing(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    context.pairing = "pair-2"
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_PAIRING


def test_a_changed_enrollment_ends_it(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    context.enrolled = "enrol-2"
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_STEP_UP


def test_an_unknown_enrollment_only_pauses(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    context.unknown = True
    assert book.report() is None
    assert "ended" not in _stored(tmp_path)
    context.unknown = False
    assert book.report() is not None


def test_exposed_or_unmounted_only_pauses(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    context.allowed = False
    assert book.report() is None
    assert "ended" not in _stored(tmp_path)
    context.allowed = True
    assert book.report() is not None


def test_it_survives_a_restart(tmp_path, clock, context) -> None:
    first = _started(tmp_path, clock, context).report()
    clock.tick(60)
    again = _book(tmp_path, clock, context).report()
    assert first is not None
    assert again is not None
    assert again[0] == first[0]


# --- 結束 ---


def test_touka_ends_the_lease_it_was_told_about(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    reported = book.report()
    assert reported is not None
    book.take_events()
    assert book.end_if(reported[0], REASON_TOUKA) is True
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_TOUKA
    assert _reasons(book) == [REASON_TOUKA]


def test_another_id_does_not_end_it(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    assert book.end_if("x" * 22, REASON_TOUKA_STEP_UP) is False
    assert book.report() is not None


def test_ending_twice_says_it_once(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    reported = book.report()
    assert reported is not None
    book.take_events()
    book.end_if(reported[0], REASON_TOUKA_STEP_UP)
    book.end_if(reported[0], REASON_TOUKA_STEP_UP)
    book.end_now(REASON_STOPPED)
    assert _reasons(book) == [REASON_TOUKA_STEP_UP]


def test_stopping_ends_it(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    book.end_now(REASON_STOPPED)
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_STOPPED


def test_a_failed_end_write_is_retried(tmp_path, clock, context, monkeypatch) -> None:
    book = _started(tmp_path, clock, context)
    real = lease_module.durable_write_text
    failing = [True]

    def flaky(path, text):
        if failing[0]:
            raise OSError("locked")
        real(path, text)

    monkeypatch.setattr(lease_module, "durable_write_text", flaky)
    book.end_now(REASON_STOPPED)
    assert book.report() is None, "記憶體先標成結束"
    assert book.write_problem() == str(tmp_path / LEASE_FILE)
    assert "ended" not in _stored(tmp_path)
    failing[0] = False
    book.tick()
    assert book.write_problem() is None
    assert _stored(tmp_path)["reason"] == REASON_STOPPED


def test_a_stale_open_write_cannot_overwrite_the_end(tmp_path, clock, context, monkeypatch) -> None:
    book = _started(tmp_path, clock, context)
    reported = book.report()
    assert reported is not None
    real = lease_module.durable_write_text
    writing = threading.Event()
    release = threading.Event()

    def slow(path, text):
        if '"ended"' not in text:
            writing.set()
            release.wait(5)
        real(path, text)

    monkeypatch.setattr(lease_module, "durable_write_text", slow)
    clock.tick(SEEN_EVERY_SECONDS)
    seen_writer = threading.Thread(target=book.tick)
    seen_writer.start()
    assert writing.wait(5)
    ender = threading.Thread(target=book.end_if, args=(reported[0], REASON_TOUKA))
    ender.start()
    release.set()
    seen_writer.join(5)
    ender.join(5)
    assert _stored(tmp_path)["ended"] is True
    assert _book(tmp_path, clock, context).report() is None


# --- 讀檔 ---


def test_a_half_written_start_is_not_a_lease(tmp_path, clock, context) -> None:
    file = tmp_path / LEASE_FILE
    record = {
        "v": 1,
        "id": "a" * 22,
        "start": T0,
        "end": T0 + 60,
        "pairing": "pair-1",
        "stepup": "enrol-1",
        "seen": T0,
    }
    temporary_path(file).write_text(json.dumps(record), encoding="utf-8")
    book = _book(tmp_path, clock, context)
    assert book.report() is None
    assert not temporary_path(file).exists()


@pytest.mark.parametrize(
    "change",
    [
        {"start": True},
        {"end": T0 + MAX_LEASE_SECONDS + 1},
        {"id": "short"},
        {"extra": 1},
        {"v": 2},
        {"seen": float("nan")},
    ],
)
def test_odd_files_are_no_lease(tmp_path, clock, context, change) -> None:
    record = {
        "v": 1,
        "id": "a" * 22,
        "start": T0,
        "end": T0 + 60,
        "pairing": "pair-1",
        "stepup": "enrol-1",
        "seen": T0,
    }
    record.update(change)
    durable_write_text(tmp_path / LEASE_FILE, json.dumps(record))
    assert _book(tmp_path, clock, context).report() is None


def test_unreadable_text_is_no_lease(tmp_path, clock, context) -> None:
    (tmp_path / LEASE_FILE).write_bytes(b"\xff\xfe{")
    assert _book(tmp_path, clock, context).report() is None


def test_the_file_is_ascii(tmp_path, clock, context) -> None:
    _started(tmp_path, clock, context)
    assert (tmp_path / LEASE_FILE).read_bytes().isascii()


def test_status_for_the_window(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    status = book.status()
    assert status is not None
    assert (status.end, status.remaining) == (T0 + MAX_LEASE_SECONDS, MAX_LEASE_SECONDS)
    book.end_now(REASON_STOPPED)
    assert book.status() is None


# --- 給人看的字（view.py） ---

ALL_EVENTS = (
    EVENT_ENDING_SOON,
    REASON_EXPIRED,
    REASON_CLOCK,
    REASON_TOUKA,
    REASON_TOUKA_STEP_UP,
    REASON_PAIRING,
    REASON_STEP_UP,
)


@pytest.mark.parametrize("kind", ALL_EVENTS)
def test_every_lease_event_has_a_short_notice(kind: str) -> None:
    text = lease_event_text(kind)
    assert text
    assert len(text) <= TRAY_NOTICE_LIMIT


def test_the_two_touka_endings_say_different_things() -> None:
    assert lease_event_text(REASON_TOUKA) != lease_event_text(REASON_TOUKA_STEP_UP)


def test_a_stop_the_person_pressed_is_not_notified() -> None:
    assert lease_event_text(REASON_STOPPED) is None


def test_the_lease_line_shows_the_end_and_what_is_left() -> None:
    assert lease_status_text(None) == "租約：沒有。"
    status = LeaseStatus(end=T0 + 3600, remaining=2 * 3600 + 5 * 60 + 1, paused=False)
    assert lease_status_text(status) == "租約：還剩 2 小時 6 分"
    paused = LeaseStatus(end=T0, remaining=30, paused=True)
    text = lease_status_text(paused)
    assert text.startswith("租約：還剩 0 小時 1 分")
    assert "先不讓 Touka 用" in text


def test_the_step_up_line_explains_each_state() -> None:
    plain = StepUpStatus(
        state=STEP_UP_OK, registered=False, reset_at=None, locked_seconds=0, clock_suspect=False
    )
    assert "還沒登記" in step_up_status_text(plain, None)
    registered = replace(plain, registered=True)
    assert step_up_status_text(registered, None) == "已登記驗證碼 App。"
    busy = replace(registered, locked_seconds=61, clock_suspect=True)
    text = step_up_status_text(busy, 3 * 3600 + 5)
    assert "2 分鐘後" in text
    assert "往回調過" in text
    assert "3 小時前被重設過" in text
    assert "新版小幫手" in step_up_status_text(replace(plain, state=STEP_UP_NEWER), None)
    assert "讀不懂" in step_up_status_text(replace(plain, state=STEP_UP_BROKEN), None)
