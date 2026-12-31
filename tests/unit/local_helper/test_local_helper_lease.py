"""租約（ADR-0353 PR 3c-1、3c-2）：開始要比對跳框前的狀況、變成無效就是終點、結束一定落盤。"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest
from touka_local import SECURITY_LEVEL, fsops
from touka_local import lease as lease_module
from touka_local.errors import Refused
from touka_local.fsops import (
    discard_leftovers,
    durable_write_text,
    remove_official,
    temporary_path,
)
from touka_local.lease import (
    CLOCK_TOLERANCE_SECONDS,
    ENDING_SOON_SECONDS,
    EVENT_ENDING_SOON,
    LEASE_ACCOUNT_BLOCKED,
    LEASE_ACCOUNT_UNREAD,
    LEASE_EXPOSED,
    LEASE_FILE,
    LEASE_NO_CONTACT,
    LEASE_TOUKA_OLD,
    LEASE_UNPAIRED,
    LEASE_UNREADABLE,
    OFFER_READ_SECONDS,
    OFFER_WORK_SECONDS,
    REASON_ACCOUNT,
    REASON_CLOCK,
    REASON_EXPIRED,
    REASON_PAIRING,
    REASON_STOPPED,
    REASON_TOUKA,
    SEEN_EVERY_SECONDS,
    START_TICKET_SECONDS,
    AccountUnknown,
    LeaseBook,
    LeaseStatus,
    LeaseTold,
)
from touka_local.protocol import MAX_LEASE_SECONDS, NONCE
from touka_local.view import (
    LEASE_REVOKE_PENDING_NOTICE,
    TRAY_LEASE_LABEL,
    TRAY_NOTICE_LIMIT,
    lease_event_text,
    lease_revoke_pending_text,
    lease_status_text,
    programs_text,
    refusal_text,
)

T0 = 1_800_000_000
DAY = 24 * 3600
MARK = "a" * 64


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
        self.mark: str | None = MARK
        self.unknown: str | None = None
        self.problem: str | None = None

    def pairing_fingerprint(self) -> str | None:
        return self.pairing

    def account(self) -> str | None:
        if self.unknown is not None:
            raise AccountUnknown(self.unknown)
        return self.mark

    def helper_problem(self) -> str | None:
        return self.problem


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
    _start(book)
    return book


def _start(book: LeaseBook) -> None:
    """人按「開始租約」、在確認框按確定。"""
    book.start_lease(book.prepare())


def _refused_to_prepare(book: LeaseBook) -> str:
    with pytest.raises(Refused) as caught:
        book.prepare()
    return caught.value.code


def _reasons(book: LeaseBook) -> list[str]:
    return [event.kind for event in book.take_events()]


# --- 開始 ---


def test_a_start_writes_the_lease_and_reports_it(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    reported = book.report()
    assert reported is not None
    lease_id, remaining = reported
    assert NONCE.fullmatch(lease_id)
    assert remaining == MAX_LEASE_SECONDS
    stored = _stored(tmp_path)
    assert stored["id"] == lease_id
    assert (stored["start"], stored["end"]) == (T0, T0 + MAX_LEASE_SECONDS)
    assert (stored["pairing"], stored["account"]) == ("pair-1", MARK)


def test_a_lease_is_seven_days(tmp_path, clock, context) -> None:
    assert MAX_LEASE_SECONDS == 7 * DAY


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"pairing": None}, LEASE_UNPAIRED),
        ({"problem": LEASE_EXPOSED}, LEASE_EXPOSED),
        ({"problem": LEASE_NO_CONTACT}, LEASE_NO_CONTACT),
        ({"unknown": LEASE_NO_CONTACT}, LEASE_NO_CONTACT),
        ({"unknown": LEASE_TOUKA_OLD}, LEASE_TOUKA_OLD),
        ({"unknown": LEASE_ACCOUNT_UNREAD}, LEASE_ACCOUNT_UNREAD),
        ({"mark": None}, LEASE_ACCOUNT_BLOCKED),
    ],
)
def test_each_reason_not_to_start_has_its_own_words(tmp_path, clock, context, change, code) -> None:
    """跳框前就說得出原因；框開著時才變成這樣，按確定也開不了。"""
    book = _book(tmp_path, clock, context)
    ticket = book.prepare()
    for name, value in change.items():
        setattr(context, name, value)
    assert _refused_to_prepare(book) == code
    with pytest.raises(Refused) as caught:
        book.start_lease(ticket)
    assert caught.value.code == code
    assert not (tmp_path / LEASE_FILE).exists()
    assert refusal_text(code) != refusal_text("nothing-like-this")


def test_the_reasons_do_not_share_words() -> None:
    codes = (
        LEASE_UNPAIRED,
        LEASE_EXPOSED,
        LEASE_NO_CONTACT,
        LEASE_TOUKA_OLD,
        LEASE_ACCOUNT_UNREAD,
        LEASE_ACCOUNT_BLOCKED,
        LEASE_UNREADABLE,
        "lease_changed",
        "lease_late",
        "lease_write",
    )
    assert len({refusal_text(code) for code in codes}) == len(codes)


def _refused_to_start(book: LeaseBook, ticket) -> str:
    with pytest.raises(Refused) as caught:
        book.start_lease(ticket)
    return caught.value.code


def test_a_confirm_left_open_too_long_does_nothing(tmp_path, clock, context) -> None:
    book = _book(tmp_path, clock, context)
    ticket = book.prepare()
    clock.tick(START_TICKET_SECONDS + 1)
    assert _refused_to_start(book, ticket) == "lease_late"
    ticket = book.prepare()
    clock.tick(START_TICKET_SECONDS)
    book.start_lease(ticket)
    assert book.report() is not None


def test_stopping_while_the_confirm_is_open_wins(tmp_path, clock, context) -> None:
    """框開著時按了「全部停止」：再按確定也不開，沒有租約時按的也算（DEV-A）。"""
    book = _book(tmp_path, clock, context)
    ticket = book.prepare()
    book.end_now(REASON_STOPPED)
    assert _refused_to_start(book, ticket) == "lease_changed"
    assert book.status() is None


def test_a_new_account_mark_while_the_confirm_is_open_wins(tmp_path, clock, context) -> None:
    """框開著時改過密碼：標記換成另一個有效值也算變了，該停下來看一眼（DEV-A）。"""
    book = _book(tmp_path, clock, context)
    ticket = book.prepare()
    context.mark = "b" * 64
    assert _refused_to_start(book, ticket) == "lease_changed"


def test_a_new_pairing_while_the_confirm_is_open_wins(tmp_path, clock, context) -> None:
    book = _book(tmp_path, clock, context)
    ticket = book.prepare()
    context.pairing = "pair-2"
    assert _refused_to_start(book, ticket) == "lease_changed"


def test_touka_ending_the_lease_while_the_confirm_is_open_wins(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    reported = book.report()
    assert reported is not None
    ticket = book.prepare()
    book.end_if(reported[0], REASON_TOUKA)
    assert _refused_to_start(book, ticket) == "lease_changed"
    assert book.status() is None


def test_a_stop_between_the_last_check_and_the_start_wins(
    tmp_path, clock, context, monkeypatch
) -> None:
    """最後一次檢查之後、寫進記憶體之前按了停止：在同一段鎖裡再比一次。"""
    book = _book(tmp_path, clock, context)
    ticket = book.prepare()
    real = book.prepare

    def stopped_right_after():
        fresh = real()
        book.end_now(REASON_STOPPED)
        return fresh

    monkeypatch.setattr(book, "prepare", stopped_right_after)
    assert _refused_to_start(book, ticket) == "lease_changed"
    assert book.status() is None


@pytest.mark.parametrize("what", ["mark", "pairing"])
def test_a_change_right_after_the_last_check_ends_the_new_lease(
    tmp_path, clock, context, monkeypatch, what
) -> None:
    """寫進租約的是跳框前記下的，不是寫檔當下的：最後一刻改了密碼或換配對，新租約馬上結束。"""
    book = _book(tmp_path, clock, context)
    ticket = book.prepare()
    real = book.prepare

    def changed_right_after():
        fresh = real()
        setattr(context, what, "b" * 64)
        return fresh

    monkeypatch.setattr(book, "prepare", changed_right_after)
    book.start_lease(ticket)
    assert book.report() is None
    assert book.status() is None


# --- 在 Touka 送來的視窗上順便開的（ADR-0398）---


def _opened_and_ended(book: LeaseBook, clock: Clock, context: Context, how: str) -> None:
    """等的時候有人從系統匣開了一個，後來又結束了。收回過就是不要，不能自己又冒出一個。"""
    _start(book)
    if how == "touka":
        reported = book.report()
        assert reported is not None
        assert book.end_if(reported[0], REASON_TOUKA)
    elif how == "expired":
        clock.wall += MAX_LEASE_SECONDS + 1
    else:
        kept = getattr(context, how)
        setattr(context, how, "b" * 64)
        assert book.status() is None
        setattr(context, how, kept)
    assert book.status() is None


@pytest.mark.parametrize("how", ["touka", "expired", "mark", "pairing"])
@pytest.mark.parametrize("agreed", [True, False])
def test_any_ending_while_it_waits_wins(tmp_path, clock, context, how, agreed) -> None:
    book = _book(tmp_path, clock, context)
    ticket = book.prepare()
    ticket = book.mark_agreed(ticket) if agreed else ticket
    _opened_and_ended(book, clock, context, how)
    assert _refused_to_start(book, ticket) == "lease_changed"
    assert book.status() is None


def test_an_ending_between_the_last_check_and_the_start_wins(
    tmp_path, clock, context, monkeypatch
) -> None:
    """最後一次檢查之後才開了又結束：在同一段鎖裡再比一次。"""
    book = _book(tmp_path, clock, context)
    ticket = book.mark_agreed(book.prepare())
    real = book.prepare

    def opened_and_ended_right_after():
        fresh = real()
        monkeypatch.setattr(book, "prepare", real)
        _opened_and_ended(book, clock, context, "touka")
        return fresh

    monkeypatch.setattr(book, "prepare", opened_and_ended_right_after)
    assert _refused_to_start(book, ticket) == "lease_changed"
    assert book.status() is None


def test_an_agreed_ticket_lasts_ten_minutes(tmp_path, clock, context) -> None:
    """同意之後要建資料夾、放 Python、檢查，等得比系統匣的框久；太久了就不算。"""
    book = _book(tmp_path, clock, context)
    late = book.mark_agreed(book.prepare())
    clock.tick(OFFER_WORK_SECONDS + 1)
    assert not book.still_good(late)
    assert _refused_to_start(book, late) == "lease_late"
    ticket = book.mark_agreed(book.prepare())
    clock.tick(OFFER_WORK_SECONDS)
    assert book.still_good(ticket)
    book.start_lease(ticket)
    assert book.report() is not None


def test_an_offer_left_unread_is_late(tmp_path, clock, context) -> None:
    book = _book(tmp_path, clock, context)
    ticket = book.prepare()
    clock.tick(OFFER_READ_SECONDS + 1)
    late = book.mark_agreed(ticket)
    assert not book.still_good(late)
    assert _refused_to_start(book, late) == "lease_late"


def test_agreeing_keeps_the_time_it_was_drawn(tmp_path, clock, context) -> None:
    book = _book(tmp_path, clock, context)
    ticket = book.prepare()
    clock.tick(OFFER_READ_SECONDS)
    agreed = book.mark_agreed(ticket)
    assert (agreed.at, agreed.agreed) == (ticket.at, ticket.at + OFFER_READ_SECONDS)
    clock.tick(OFFER_WORK_SECONDS)
    book.start_lease(agreed)
    assert book.report() is not None


def test_a_ticket_nobody_agreed_to_keeps_two_minutes(tmp_path, clock, context) -> None:
    """沒有經過同意的票（系統匣那條）照舊兩分鐘，不能拿較長的時間。"""
    book = _book(tmp_path, clock, context)
    ticket = book.prepare()
    clock.tick(START_TICKET_SECONDS + 1)
    assert not book.still_good(ticket)
    assert _refused_to_start(book, ticket) == "lease_late"


def test_an_agreed_ticket_never_replaces_a_lease(tmp_path, clock, context) -> None:
    """換掉會停掉所有正在跑的程式：順便開的絕不換。"""
    book = _started(tmp_path, clock, context)
    before = book.report()
    ticket = book.mark_agreed(book.prepare())
    assert _refused_to_start(book, ticket) == "lease_changed"
    assert book.report() == before


def test_replacing_from_the_tray_still_works(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    before = book.report()
    book.start_lease(book.prepare())
    after = book.report()
    assert before is not None
    assert after is not None
    assert after[0] != before[0]


@pytest.mark.parametrize("how", ["late", "open", "ended", "stopped"])
def test_a_ticket_that_went_bad_stays_bad(tmp_path, clock, context, how) -> None:
    """說過「不會開」就不會再變回「會」，而且真的開不了：視窗上的字靠它。"""
    book = _book(tmp_path, clock, context)
    ticket = book.mark_agreed(book.prepare())
    assert book.still_good(ticket)
    if how == "late":
        clock.tick(OFFER_WORK_SECONDS + 1)
    elif how == "stopped":
        book.end_now(REASON_STOPPED)
    else:
        _start(book)
        assert not book.still_good(ticket)
        if how == "ended":
            reported = book.report()
            assert reported is not None
            book.end_if(reported[0], REASON_TOUKA)
    for _ in range(2):
        assert not book.still_good(ticket)
        clock.tick(1)
        book.tick()
    assert _refused_to_start(book, ticket) in ("lease_late", "lease_changed")


def test_a_ticket_starts_only_one_lease(tmp_path, clock, context) -> None:
    book = _book(tmp_path, clock, context)
    ticket = book.prepare()
    book.start_lease(ticket)
    assert _refused_to_start(book, ticket) == "lease_changed"


def test_restarting_gives_a_new_id(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    first = book.report()
    clock.tick(60)
    _start(book)
    second = book.report()
    assert first is not None
    assert second is not None
    assert second[0] != first[0]
    assert second[1] == MAX_LEASE_SECONDS


def test_a_failed_start_write_leaves_no_lease(tmp_path, clock, context, monkeypatch) -> None:
    book = _book(tmp_path, clock, context)

    def broken(path, text):
        temporary_path(path).write_text(text, encoding="utf-8")
        raise OSError

    monkeypatch.setattr(lease_module, "durable_write_text", broken)
    with pytest.raises(Refused) as caught:
        _start(book)
    assert caught.value.code == "lease_write"
    assert book.report() is None
    assert not temporary_path(tmp_path / LEASE_FILE).exists()


def _scanned_after_writing(monkeypatch, file: Path) -> list[bool]:
    """防毒或索引程式剛寫完就開著暫存檔：改名和刪除都會失敗，直到清單裡的值改成 False。"""
    temporary = temporary_path(file)
    held = [False]
    sync, rename, unlink = os.fsync, Path.rename, Path.unlink

    def synced(handle: int) -> None:
        sync(handle)
        held[0] = True

    def guarded(real):
        def call(self: Path, *args: object, **options: object):
            if held[0] and self == temporary:
                raise PermissionError
            return real(self, *args, **options)

        return call

    monkeypatch.setattr(fsops.os, "fsync", synced)
    monkeypatch.setattr(Path, "rename", guarded(rename))
    monkeypatch.setattr(Path, "unlink", guarded(unlink))
    return held


def test_a_lease_that_never_started_cannot_come_back(tmp_path, clock, context, monkeypatch) -> None:
    """存不進去的那一筆留在暫存檔裡，下一次寫檔會把它改名成正式檔（對抗式 DEV-B MEDIUM-1）。"""
    file = tmp_path / LEASE_FILE
    book = _book(tmp_path, clock, context)
    held = _scanned_after_writing(monkeypatch, file)
    assert _refused_to_start(book, book.prepare()) == "lease_write"
    assert book.unreadable(), "殘留刪不掉：不知道，不是沒有"
    assert book.write_problem() == str(temporary_path(file)), "請人刪的是真的卡住的那個檔"
    held[0] = False
    assert _refused_to_prepare(book) == LEASE_UNREADABLE
    book.tick()
    assert not book.unreadable()
    assert not temporary_path(file).exists()
    assert _refused_to_start(book, book.prepare()) == "lease_write"
    held[0] = False
    book.end_now(REASON_STOPPED)
    assert book.write_problem() is None
    assert not file.exists()
    assert not temporary_path(file).exists()
    assert _book(tmp_path, clock, context).report() is None


def test_a_refused_start_does_not_leave_the_file_of_an_earlier_one(
    tmp_path, clock, context, monkeypatch
) -> None:
    """正式檔裡已經有一筆沒開成的：重讀時直接結束，不會自己開起來。"""
    file = tmp_path / LEASE_FILE
    book = _book(tmp_path, clock, context)
    with monkeypatch.context() as scanning:
        _scanned_after_writing(scanning, file)
        assert _refused_to_start(book, book.prepare()) == "lease_write"
    temporary_path(file).rename(file)
    blocked = _never_removable(monkeypatch)
    book.tick()
    assert blocked, "先試著刪"
    assert book.report() is None
    assert book.status() is None
    assert _book(tmp_path, clock, context).report() is None


def test_a_failed_restart_keeps_the_old_lease(tmp_path, clock, context, monkeypatch) -> None:
    book = _started(tmp_path, clock, context)
    first = book.report()
    held = _scanned_after_writing(monkeypatch, tmp_path / LEASE_FILE)
    assert _refused_to_start(book, book.prepare()) == "lease_write"
    held[0] = False
    assert book.report() == first
    assert _book(tmp_path, clock, context).report() == first


def test_a_failed_restart_writes_the_old_lease_again(tmp_path, clock, context, monkeypatch) -> None:
    """新的存不進去、舊的也放不回去：舊租約還開著，檔案下一輪補回來，重開不會無聲不見。"""
    book = _started(tmp_path, clock, context)
    first = book.report()

    def lost(path: Path, _text: str) -> None:
        path.unlink()
        raise OSError

    with monkeypatch.context() as breaking:
        breaking.setattr(lease_module, "durable_write_text", lost)
        assert _refused_to_start(book, book.prepare()) == "lease_write"
    book.tick()
    assert book.report() == first
    assert _book(tmp_path, clock, context).report() == first


# --- 到期與時鐘 ---


def test_it_expires_after_seven_days_and_says_so(tmp_path, clock, context) -> None:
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
    clock.wall -= CLOCK_TOLERANCE_SECONDS + 1
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_CLOCK


def test_a_time_sync_right_after_the_start_is_fine(tmp_path, clock, context) -> None:
    """剛開租約就被時間同步往回校正幾秒，不算撥時鐘。"""
    book = _started(tmp_path, clock, context)
    clock.wall -= 2
    assert book.report() is not None


def test_a_time_sync_and_a_restart_still_leave_at_most_seven_days(tmp_path, clock, context) -> None:
    """剛開租約就往回校正幾秒、小幫手又重開：剩下的最多 7 天，之後照單調時鐘走（Gemini 審查）。"""
    _started(tmp_path, clock, context)
    clock.wall -= 5
    clock.mono = 50.0
    book = _book(tmp_path, clock, context)
    reported = book.report()
    assert reported is not None
    assert reported[1] == MAX_LEASE_SECONDS
    clock.tick(10)
    status = book.status()
    assert status is not None
    assert status.remaining == MAX_LEASE_SECONDS - 10


def test_a_restart_after_a_small_correction_counts_from_the_time_seen(
    tmp_path, clock, context
) -> None:
    """記下 seen 之後往回校正一百秒再重開：剩下的從 seen 算，不多給（Gemini 修正的小審查）。"""
    book = _started(tmp_path, clock, context)
    clock.tick(3 * 3600)
    book.tick()
    assert _stored(tmp_path)["seen"] == T0 + 3 * 3600
    clock.wall -= 100
    clock.mono = 50.0
    reported = _book(tmp_path, clock, context).report()
    assert reported is not None
    assert reported[1] == MAX_LEASE_SECONDS - 3 * 3600


def test_moving_the_clock_back_a_lot_ends_it(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    clock.tick(3 * 3600)
    book.tick()
    clock.wall -= 2 * 3600
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_CLOCK


def test_moving_the_clock_back_between_seen_writes_ends_it(tmp_path, clock, context) -> None:
    """seen 每 10 分鐘才記一次；行程內看過的最晚時間也算（一般 DEV-B LOW-3）。"""
    book = _started(tmp_path, clock, context)
    clock.tick(5 * 60)
    assert book.report() is not None
    clock.wall -= 3 * 60
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_CLOCK


def test_a_failed_restart_keeps_the_latest_time_seen(tmp_path, clock, context, monkeypatch) -> None:
    """重新開始寫不進去、退回舊租約：舊租約看過的最晚時間照舊算（Gemini 審查）。"""
    book = _started(tmp_path, clock, context)
    clock.tick(5 * 60)
    assert book.report() is not None
    book.take_events()
    _failing_writes(monkeypatch)
    with pytest.raises(Refused):
        _start(book)
    clock.wall -= 3 * 60
    assert book.report() is None
    assert _reasons(book) == [REASON_CLOCK]


def test_a_new_lease_after_a_clock_end_starts_fresh(tmp_path, clock, context) -> None:
    """時鐘被撥回結束之後，從現在開的新租約不會因為之前看過的時間馬上結束。"""
    book = _started(tmp_path, clock, context)
    clock.tick(3600)
    assert book.report() is not None
    clock.wall -= 1800
    assert book.report() is None
    _start(book)
    assert book.report() is not None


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
    clock.tick(MAX_LEASE_SECONDS - ENDING_SOON_SECONDS - 1)
    book.tick()
    assert _reasons(book) == []
    clock.tick(1)
    book.tick()
    book.tick()
    assert _reasons(book) == [EVENT_ENDING_SOON]
    assert ENDING_SOON_SECONDS == DAY


# --- 配對、帳號、暫停 ---


def test_a_new_pairing_ends_it_even_without_writing(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    context.pairing = "pair-2"
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_PAIRING


@pytest.mark.parametrize("now", ["b" * 64, None])
def test_a_changed_or_blocked_account_ends_it(tmp_path, clock, context, now) -> None:
    book = _started(tmp_path, clock, context)
    book.take_events()
    context.mark = now
    book.recheck()
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_ACCOUNT
    assert _reasons(book) == [REASON_ACCOUNT]
    context.mark = MARK
    assert book.report() is None, "結束是終點"


def test_a_changed_account_ends_it_even_while_exposed(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    context.problem = LEASE_EXPOSED
    context.mark = "b" * 64
    book.recheck()
    assert _stored(tmp_path)["reason"] == REASON_ACCOUNT


@pytest.mark.parametrize("why", [LEASE_NO_CONTACT, LEASE_TOUKA_OLD, LEASE_ACCOUNT_UNREAD])
def test_an_unknown_account_only_pauses(tmp_path, clock, context, why) -> None:
    """暫時不知道不能結束：7 天裡讀不到一次，就得回電腦前重開（継初）。"""
    book = _started(tmp_path, clock, context)
    context.unknown = why
    assert book.report() is None
    status = book.status()
    assert status is not None
    assert status.paused == (why,)
    assert "ended" not in _stored(tmp_path)
    context.unknown = None
    assert book.report() is not None


def test_a_changed_account_after_an_unknown_one_still_ends_it(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    context.unknown = LEASE_NO_CONTACT
    assert book.report() is None
    context.unknown = None
    context.mark = "b" * 64
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_ACCOUNT


@pytest.mark.parametrize("why", [LEASE_EXPOSED, LEASE_NO_CONTACT])
def test_exposed_or_unmounted_only_pauses(tmp_path, clock, context, why) -> None:
    book = _started(tmp_path, clock, context)
    context.problem = why
    assert book.report() is None
    assert "ended" not in _stored(tmp_path)
    context.problem = None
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
    assert book.end_if("x" * 22, REASON_TOUKA) is False
    assert book.report() is not None


def test_ending_twice_says_it_once(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    reported = book.report()
    assert reported is not None
    book.take_events()
    book.end_if(reported[0], REASON_TOUKA)
    book.end_if(reported[0], REASON_TOUKA)
    book.end_now(REASON_STOPPED)
    assert _reasons(book) == [REASON_TOUKA]


def test_stopping_ends_it(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    book.end_now(REASON_STOPPED)
    assert book.report() is None
    assert _stored(tmp_path)["reason"] == REASON_STOPPED


def test_stopping_without_a_lease_still_clears_the_file(tmp_path, clock, context) -> None:
    """記憶體說沒有，檔案裡卻有一筆：按了停止就不能在重開後出現。"""
    book = _book(tmp_path, clock, context)
    durable_write_text(tmp_path / LEASE_FILE, json.dumps(_record()))
    book.end_now(REASON_STOPPED)
    assert not (tmp_path / LEASE_FILE).exists()
    assert _book(tmp_path, clock, context).report() is None


def test_stopping_without_a_lease_says_when_the_file_is_stuck(
    tmp_path, clock, context, monkeypatch
) -> None:
    book = _book(tmp_path, clock, context)
    durable_write_text(tmp_path / LEASE_FILE, json.dumps(_record()))
    _never_removable(monkeypatch)
    book.end_now(REASON_STOPPED)
    assert book.write_problem() == str(tmp_path / LEASE_FILE)
    book.tick()
    assert book.status() is None
    assert _stored(tmp_path)["ended"] is True


def test_a_leftover_that_cannot_be_removed_is_unknown(
    tmp_path, clock, context, monkeypatch
) -> None:
    """只剩寫到一半的暫存檔又刪不掉：下一次寫檔會把它改名成正式檔，所以先不准開。"""
    temporary_path(tmp_path / LEASE_FILE).write_text(json.dumps(_record()), encoding="utf-8")

    def locked(_path) -> None:
        raise PermissionError

    monkeypatch.setattr(lease_module, "discard_leftovers", locked)
    book = _book(tmp_path, clock, context)
    assert book.unreadable()
    assert _refused_to_prepare(book) == LEASE_UNREADABLE
    monkeypatch.setattr(lease_module, "discard_leftovers", discard_leftovers)
    book.tick()
    assert not book.unreadable()
    assert not temporary_path(tmp_path / LEASE_FILE).exists()
    _start(book)
    assert book.report() is not None


def _failing_writes(monkeypatch) -> list[bool]:
    real = lease_module.durable_write_text
    failing = [True]

    def flaky(path, text):
        if failing[0]:
            raise OSError
        real(path, text)

    monkeypatch.setattr(lease_module, "durable_write_text", flaky)
    return failing


@pytest.mark.parametrize("reason", [REASON_STOPPED, REASON_TOUKA, REASON_CLOCK])
def test_an_end_that_cannot_be_written_removes_the_file(
    tmp_path, clock, context, monkeypatch, reason
) -> None:
    """寫不進結束紀錄時刪掉正式檔：之後重開也不會復活（對抗式 DEV-B MEDIUM-2）。"""
    book = _started(tmp_path, clock, context)
    _failing_writes(monkeypatch)
    book.end_now(reason)
    assert book.write_problem() is None
    assert not (tmp_path / LEASE_FILE).exists()
    assert _book(tmp_path, clock, context).report() is None


def test_a_failed_end_write_is_retried(tmp_path, clock, context, monkeypatch) -> None:
    """寫不進去、正式檔也刪不掉（被鎖住）：常駐顯示路徑、每個 tick 重試。"""
    book = _started(tmp_path, clock, context)
    failing = _failing_writes(monkeypatch)

    def locked(path):
        if failing[0]:
            raise PermissionError("locked")

    monkeypatch.setattr(lease_module, "remove_official", locked)
    book.end_now(REASON_STOPPED)
    assert book.report() is None, "記憶體先標成結束"
    assert book.write_problem() == str(tmp_path / LEASE_FILE)
    assert "ended" not in _stored(tmp_path)
    failing[0] = False
    book.tick()
    assert book.write_problem() is None
    assert _stored(tmp_path)["reason"] == REASON_STOPPED


def _unreadable(monkeypatch) -> list[bool]:
    real = lease_module.read_official_text
    blocked = [True]

    def read(path):
        if blocked[0]:
            raise PermissionError
        return real(path)

    monkeypatch.setattr(lease_module, "read_official_text", read)
    return blocked


def test_an_unreadable_file_is_unknown_and_retried(tmp_path, clock, context, monkeypatch) -> None:
    """讀不到（不是不存在）：不回報、不准開、顯示路徑；讀得到後照檔案內容（對抗式 MEDIUM-1）。"""
    _started(tmp_path, clock, context)
    blocked = _unreadable(monkeypatch)
    book = _book(tmp_path, clock, context)
    assert book.report() is None
    assert book.write_problem() == str(tmp_path / LEASE_FILE)
    assert _refused_to_prepare(book) == LEASE_UNREADABLE
    blocked[0] = False
    book.tick()
    assert book.report() is not None
    assert book.write_problem() is None


def test_revoking_an_unreadable_lease_removes_the_file(
    tmp_path, clock, context, monkeypatch
) -> None:
    _started(tmp_path, clock, context)
    blocked = _unreadable(monkeypatch)
    book = _book(tmp_path, clock, context)
    book.end_now(REASON_STOPPED)
    assert not (tmp_path / LEASE_FILE).exists()
    assert book.write_problem() is None
    blocked[0] = False
    assert _book(tmp_path, clock, context).report() is None


def _never_removable(monkeypatch) -> list[bool]:
    tries: list[bool] = []

    def locked(_path) -> None:
        tries.append(True)
        raise PermissionError

    monkeypatch.setattr(lease_module, "remove_official", locked)
    return tries


def test_a_revoke_while_the_file_is_locked_is_kept(tmp_path, clock, context, monkeypatch) -> None:
    """讀不到也刪不掉時按收回：記住，讀得到時把開著的那筆結束（對抗式第 2 輪 MEDIUM）。"""
    _started(tmp_path, clock, context)
    blocked = _unreadable(monkeypatch)
    tries = _never_removable(monkeypatch)
    book = _book(tmp_path, clock, context)
    book.end_now(REASON_STOPPED)
    assert book.unreadable()
    assert book.write_problem() == str(tmp_path / LEASE_FILE)
    book.tick()
    assert len(tries) == 2, "讀不到的期間每個 tick 再試著刪"
    blocked[0] = False
    book.tick()
    assert book.report() is None
    assert book.status() is None
    assert _stored(tmp_path)["reason"] == REASON_STOPPED
    assert [event.kind for event in book.take_events()] == [REASON_STOPPED]
    assert _book(tmp_path, clock, context).report() is None


def test_a_revoke_is_done_once_the_file_can_be_removed(
    tmp_path, clock, context, monkeypatch
) -> None:
    _started(tmp_path, clock, context)
    blocked = _unreadable(monkeypatch)
    tries = _never_removable(monkeypatch)
    book = _book(tmp_path, clock, context)
    book.end_now(REASON_STOPPED)
    monkeypatch.setattr(lease_module, "remove_official", remove_official)
    book.tick()
    assert not (tmp_path / LEASE_FILE).exists()
    blocked[0] = False
    book.tick()
    assert tries == [True]
    assert not (tmp_path / LEASE_FILE).exists()
    assert not book.unreadable()
    assert _book(tmp_path, clock, context).report() is None


def test_a_locked_file_that_turns_out_ended_needs_nothing_more(
    tmp_path, clock, context, monkeypatch
) -> None:
    book = _started(tmp_path, clock, context)
    book.end_now(REASON_STOPPED)
    blocked = _unreadable(monkeypatch)
    _never_removable(monkeypatch)
    reopened = _book(tmp_path, clock, context)
    reopened.end_now(REASON_STOPPED)
    blocked[0] = False
    reopened.tick()
    assert not reopened.unreadable()
    assert reopened.report() is None
    assert reopened.take_events() == []


@pytest.mark.parametrize("field", ["start", "end", "seen"])
def test_absurd_times_are_not_a_lease(tmp_path, clock, context, field) -> None:
    _started(tmp_path, clock, context)
    stored = _stored(tmp_path)
    stored[field] = 10**400
    (tmp_path / LEASE_FILE).write_text(json.dumps(stored), encoding="utf-8")
    assert _book(tmp_path, clock, context).report() is None


def test_a_start_whose_write_was_rolled_back_elsewhere_fails(
    tmp_path, clock, context, monkeypatch
) -> None:
    """別的執行緒替這筆寫檔失敗、退回了：start_lease 不能說開始了（對抗式 DEV-B LOW-5）。"""
    book = _book(tmp_path, clock, context)
    real_flush = book._flush

    def other_thread_rolled_back(**_how: bool) -> bool:
        with book._state_lock:
            memory = book._memory
        book._write_failed_for(memory)
        return real_flush()

    monkeypatch.setattr(book, "_flush", other_thread_rolled_back)
    with pytest.raises(Refused, match="lease_write"):
        _start(book)
    assert book.report() is None


def test_a_failed_restart_keeps_the_lease_that_was_open(
    tmp_path, clock, context, monkeypatch
) -> None:
    """已經開著 A 時重新開始，寫不進去就退回 A，不是退成沒有（一般 DEV-B MEDIUM-3）。"""
    book = _started(tmp_path, clock, context)
    first = book.report()
    assert first is not None
    _failing_writes(monkeypatch)
    with pytest.raises(Refused, match="lease_write"):
        _start(book)
    again = book.report()
    assert again is not None
    assert again[0] == first[0]
    assert _stored(tmp_path)["id"] == first[0]


def test_touka_cannot_end_a_restart_by_the_old_number(
    tmp_path, clock, context, monkeypatch
) -> None:
    """重新開始寫到一半時，poll 執行緒照舊編號要求結束，不能收掉新的租約（一般 DEV-B MEDIUM-3）。"""
    book = _started(tmp_path, clock, context)
    old = book.report()
    assert old is not None
    real = lease_module.durable_write_text
    writing = threading.Event()
    release = threading.Event()

    def slow(path, text):
        writing.set()
        assert release.wait(5)
        real(path, text)

    monkeypatch.setattr(lease_module, "durable_write_text", slow)
    starter = threading.Thread(target=book.start_lease, args=(book.prepare(),))
    starter.start()
    assert writing.wait(5)
    # 寫檔鎖在 starter 手上（PENDING 中）：這時比對編號；之後的寫檔交給 starter 那一次
    book._flush = lambda: True  # type: ignore[method-assign]
    answers = [book.end_if(old[0], REASON_TOUKA)]
    del book._flush
    release.set()
    starter.join(5)
    assert answers == [False]
    now = book.report()
    assert now is not None
    assert now[0] != old[0]
    assert _stored(tmp_path)["id"] == now[0]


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


def _record(**changes: object) -> dict[str, object]:
    record: dict[str, object] = {
        "v": 4,
        "id": "a" * 22,
        "start": T0,
        "end": T0 + 60,
        "pairing": "pair-1",
        "account": MARK,
        "seen": T0,
        "security": SECURITY_LEVEL,
    }
    return record | changes


def test_a_written_lease_is_read_back(tmp_path, clock, context) -> None:
    """下面那些「不是租約」的對照：這一份是。"""
    durable_write_text(tmp_path / LEASE_FILE, json.dumps(_record()))
    assert _book(tmp_path, clock, context).report() == ("a" * 22, 60)


def test_a_half_written_start_is_not_a_lease(tmp_path, clock, context) -> None:
    file = tmp_path / LEASE_FILE
    temporary_path(file).write_text(json.dumps(_record()), encoding="utf-8")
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
        {"v": 3},
        {"v": 5},
        {"security": SECURITY_LEVEL + 1},
        {"security": SECURITY_LEVEL - 1},
        {"security": True},
        {"security": None},
        {"account": "short"},
        {"account": "A" * 64},
        {"seen": float("nan")},
    ],
)
def test_odd_files_are_no_lease_and_are_removed(tmp_path, clock, context, change) -> None:
    """看不懂的檔留著的話，換回看得懂的版本時，收回過的租約會復活（DEV-A）。"""
    file = tmp_path / LEASE_FILE
    durable_write_text(file, json.dumps(_record(**change)))
    book = _book(tmp_path, clock, context)
    assert book.report() is None
    assert book.write_problem() is None
    assert not file.exists()


def _old_formats() -> list[dict[str, object]]:
    second = _record(v=2)
    del second["security"]
    first = {**second, "v": 1, "stepup": "enrol-1"}
    del first["account"]
    # 0.8.3 之後、PR 4 之前開的：那時確認框寫的和現在不一樣（ADR-0353 PR 4c-1）
    return [first, second, _record(v=3)]


@pytest.mark.parametrize("old", _old_formats(), ids=["0.8.2", "0.8.3", "0.9.0"])
def test_the_old_format_is_no_lease_and_is_removed(tmp_path, clock, context, old) -> None:
    """當作沒有租約，新的照常寫得進去。"""
    file = tmp_path / LEASE_FILE
    durable_write_text(file, json.dumps(old))
    book = _book(tmp_path, clock, context)
    assert book.status() is None
    assert not file.exists()
    _start(book)
    assert _stored(tmp_path)["v"] == 4


def test_a_lease_stays_with_its_security_level(tmp_path, clock, context, monkeypatch) -> None:
    """在等級 1 開、更新到等級 2、再換回等級 1：不能又拿到同一個租約（ADR-0358）。"""
    level = lease_module.SECURITY_LEVEL
    opened = _started(tmp_path, clock, context).report()
    assert opened is not None
    # 同一個等級：重開、沒有安全修補的更新，租約照用
    assert _book(tmp_path, clock, context).report() == opened
    monkeypatch.setattr(lease_module, "SECURITY_LEVEL", level + 1)
    assert _book(tmp_path, clock, context).report() is None
    monkeypatch.setattr(lease_module, "SECURITY_LEVEL", level)
    assert _book(tmp_path, clock, context).report() is None
    assert not (tmp_path / LEASE_FILE).exists()


def test_a_lease_started_on_the_newer_level_does_not_go_back(
    tmp_path, clock, context, monkeypatch
) -> None:
    level = lease_module.SECURITY_LEVEL
    monkeypatch.setattr(lease_module, "SECURITY_LEVEL", level + 1)
    assert _started(tmp_path, clock, context).report() is not None
    monkeypatch.setattr(lease_module, "SECURITY_LEVEL", level)
    assert _book(tmp_path, clock, context).report() is None


def test_an_ended_record_is_left_alone(tmp_path, clock, context, monkeypatch) -> None:
    _started(tmp_path, clock, context).end_now(REASON_STOPPED)
    tries = _never_removable(monkeypatch)
    book = _book(tmp_path, clock, context)
    assert book.status() is None
    assert book.write_problem() is None
    assert tries == []


def test_an_odd_file_that_cannot_be_removed_is_said_and_retried(
    tmp_path, clock, context, monkeypatch
) -> None:
    file = tmp_path / LEASE_FILE
    durable_write_text(file, json.dumps(_record(v=5)))
    _never_removable(monkeypatch)
    book = _book(tmp_path, clock, context)
    assert book.report() is None
    assert book.write_problem() == str(file)
    assert _refused_to_prepare(book) == LEASE_UNREADABLE
    monkeypatch.setattr(lease_module, "remove_official", remove_official)
    book.tick()
    assert book.write_problem() is None
    assert not file.exists()


def test_unreadable_text_is_no_lease(tmp_path, clock, context) -> None:
    (tmp_path / LEASE_FILE).write_bytes(b"\xff\xfe{")
    assert _book(tmp_path, clock, context).report() is None
    assert not (tmp_path / LEASE_FILE).exists()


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
    REASON_PAIRING,
    REASON_ACCOUNT,
)


@pytest.mark.parametrize("kind", ALL_EVENTS)
def test_every_lease_event_has_a_short_notice(kind: str) -> None:
    text = lease_event_text(kind)
    assert text
    assert len(text) <= TRAY_NOTICE_LIMIT


def test_the_pending_revoke_notice_is_short() -> None:
    assert len(LEASE_REVOKE_PENDING_NOTICE) <= TRAY_NOTICE_LIMIT


def test_the_pending_revoke_text_names_the_actual_problem() -> None:
    """讀不到與存不進去是兩件事，說法分開（DEV-B 第 3 輪）。"""
    unreadable = lease_revoke_pending_text("p", unreadable=True)
    not_saved = lease_revoke_pending_text("p", unreadable=False)
    assert "讀不到" in unreadable
    assert "讀不到" not in not_saved
    assert "存不進去" in not_saved


def test_a_kept_revoke_is_never_reported(tmp_path, clock, context, monkeypatch) -> None:
    """讀得到時開著的那筆在同一段鎖裡結束：load 之後的狀態從來不是開著（DEV-B 第 3 輪）。"""
    _started(tmp_path, clock, context)
    blocked = _unreadable(monkeypatch)
    _never_removable(monkeypatch)
    book = _book(tmp_path, clock, context)
    book.end_now(REASON_STOPPED)
    seen: list[str] = []
    real_set = book._set_loaded

    def watched(record, *, revoked=None):
        real_set(record, revoked=revoked)
        seen.append(book._memory.state)

    monkeypatch.setattr(book, "_set_loaded", watched)
    blocked[0] = False
    book.tick()
    assert seen == ["ended"]


def test_the_account_ending_says_what_to_do_if_it_was_not_you() -> None:
    text = lease_event_text(REASON_ACCOUNT)
    assert text is not None
    assert "不是你做的話，先改密碼" in text
    assert "還原過備份的話，先登出所有地方" in text


def test_a_stop_the_person_pressed_is_not_notified() -> None:
    assert lease_event_text(REASON_STOPPED) is None


@pytest.mark.parametrize(
    ("remaining", "text"),
    [
        (7 * DAY, "租約：還剩 7 天"),
        (6 * DAY + 5 * 3600 + 1, "租約：還剩 6 天 6 小時"),
        (DAY, "租約：還剩 1 天"),
        (DAY - 1, "租約：還剩 1 天"),
        (DAY - 60, "租約：還剩 23 小時 59 分"),
        (2 * 3600 + 5 * 60 + 1, "租約：還剩 2 小時 6 分"),
        (3600, "租約：還剩 1 小時"),
        (3599, "租約：還剩 1 小時"),
        (59 * 60, "租約：還剩 59 分"),
        (30, "租約：還剩 1 分"),
    ],
)
def test_the_lease_line_shows_what_is_left(remaining: int, text: str) -> None:
    status = LeaseStatus(end=T0, remaining=remaining, paused=())
    assert lease_status_text(status) == text


def test_the_lease_line_without_a_lease_or_while_paused() -> None:
    text = lease_status_text(None)
    assert text.startswith("租約：沒有。")
    assert f"「{TRAY_LEASE_LABEL}」" in text, "說得出在哪裡開"
    paused = LeaseStatus(end=T0, remaining=DAY, paused=(LEASE_NO_CONTACT,))
    text = lease_status_text(paused)
    assert text.startswith("租約：還剩 1 天。暫停中：")
    assert refusal_text(LEASE_NO_CONTACT) in text


def test_what_is_left_is_said() -> None:
    assert programs_text([]) == ""
    left = programs_text([("ComfyUI", ("evil.exe（7）", "壞" * 200 + "（8）"))])
    assert left.startswith("ComfyUI 裡的程式還沒停乾淨「evil.exe（7）」「壞壞")
    # 名稱是籠子取的：塞不滿主視窗，編號還看得到
    assert "壞（8）」。先不跑新的" in left
    assert len(left) < 160
    assert "還沒停乾淨。先不跑" in programs_text([("AI", ())])


# --- 告訴 Touka 的（ADR-0353 PR 7a） ---


def test_an_open_lease_is_told_with_what_is_left(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    clock.tick(100)
    current = book.current()
    assert current is not None
    assert book.tell("pair-1") == LeaseTold("active", current[0], MAX_LEASE_SECONDS - 100)


def test_a_paused_lease_is_told_with_every_reason(tmp_path, clock, context) -> None:
    """poll 照舊不回報暫停中的（舊的 Touka 才看得懂），只有這裡說得出來。"""
    book = _started(tmp_path, clock, context)
    context.problem, context.unknown = LEASE_EXPOSED, LEASE_ACCOUNT_UNREAD
    current = book.current()
    assert current is not None
    told = book.tell("pair-1")
    assert (told.state, told.id) == ("paused", current[0])
    assert told.remaining == MAX_LEASE_SECONDS
    assert told.paused == (LEASE_EXPOSED, LEASE_ACCOUNT_UNREAD)
    assert book.report() is None


def test_without_a_lease_there_is_nothing_to_tell(tmp_path, clock, context) -> None:
    assert _book(tmp_path, clock, context).tell("pair-1") == LeaseTold("none")


def _expire(_book: LeaseBook, clock: Clock, _context: Context) -> None:
    clock.tick(MAX_LEASE_SECONDS)


def _turn_back(_book: LeaseBook, clock: Clock, _context: Context) -> None:
    clock.wall -= CLOCK_TOLERANCE_SECONDS + 1


def _other_account(_book: LeaseBook, _clock: Clock, context: Context) -> None:
    context.mark = "b" * 64


@pytest.mark.parametrize(
    ("end", "reason"),
    [
        (lambda book, _clock, _context: book.end_now(REASON_STOPPED), REASON_STOPPED),
        (lambda book, _clock, _context: book.end_if(book.current()[0], REASON_TOUKA), REASON_TOUKA),
        (_expire, REASON_EXPIRED),
        (_turn_back, REASON_CLOCK),
        (_other_account, REASON_ACCOUNT),
    ],
    ids=["stopped", "touka", "expired", "clock", "account"],
)
def test_how_the_last_one_ended_is_told(tmp_path, clock, context, end, reason: str) -> None:
    """結束是這一刻才發現的也說得出來；結束之後再按一次收回、開了新的，都還說得出來。"""
    book = _started(tmp_path, clock, context)
    lease = book.current()[0]
    end(book, clock, context)
    assert book.tell("pair-1") == LeaseTold("none", last_end=(lease, reason))
    book.end_now(REASON_STOPPED)
    assert book.tell("pair-1").last_end == (lease, reason)
    _start(book)
    told = book.tell("pair-1")
    assert (told.state, told.last_end) == ("active", (lease, reason))
    assert told.id != lease
    # 重開之後就不知道了
    assert _book(tmp_path, clock, context).tell("pair-1").last_end is None


def test_an_end_that_is_not_on_disk_yet_is_told_as_such(
    tmp_path, clock, context, monkeypatch
) -> None:
    book = _started(tmp_path, clock, context)
    lease = book.current()[0]
    failing = _failing_writes(monkeypatch)
    _never_removable(monkeypatch)
    book.end_now(REASON_STOPPED)
    assert book.tell("pair-1") == LeaseTold("unsaved", last_end=(lease, REASON_STOPPED))
    # 新的配對不知道上一個人的租約
    assert book.tell("pair-2") == LeaseTold("none")
    failing[0] = False
    assert book.tell("pair-1").state == "none"


def test_a_lease_file_that_cannot_be_read_is_told_as_such(
    tmp_path, clock, context, monkeypatch
) -> None:
    _started(tmp_path, clock, context)
    _unreadable(monkeypatch)
    assert _book(tmp_path, clock, context).tell("pair-1") == LeaseTold("unreadable")


def test_replacing_a_lease_is_never_told_as_none(tmp_path, clock, context, monkeypatch) -> None:
    """換新租約、檔案還沒寫好的那一瞬間：說成沒有的話，Touka 會多記一次結束再開始（ADR-0397）。"""
    book = _started(tmp_path, clock, context)
    before = book.tell("pair-1")
    heard = []
    real = lease_module.durable_write_text

    def written(file: Path, text: str) -> None:
        heard.append(book.tell("pair-1"))
        real(file, text)

    monkeypatch.setattr(lease_module, "durable_write_text", written)
    _start(book)
    assert heard == [before]
    after = book.tell("pair-1")
    assert after.state == "active"
    assert after.id != before.id


def test_a_new_lease_written_while_we_answer_is_not_told_as_none(
    tmp_path, clock, context, monkeypatch
) -> None:
    """問的時候還沒寫好，答之前寫好了：說的是新的這一個，不能說成沒有。"""
    book = _started(tmp_path, clock, context)
    real = lease_module.durable_write_text
    heard = []

    def settle(**_how: object) -> None:
        book._memory = lease_module._written(book._memory)

    def written(file: Path, text: str) -> None:
        with monkeypatch.context() as patch:
            patch.setattr(book, "_flush", settle)
            heard.append(book.tell("pair-1"))
        real(file, text)

    monkeypatch.setattr(lease_module, "durable_write_text", written)
    _start(book)
    assert [told.state for told in heard] == ["active"]


def test_a_first_lease_is_not_told_before_it_is_written(
    tmp_path, clock, context, monkeypatch
) -> None:
    book = _book(tmp_path, clock, context)
    heard = []
    real = lease_module.durable_write_text

    def written(file: Path, text: str) -> None:
        heard.append(book.tell("pair-1"))
        real(file, text)

    monkeypatch.setattr(lease_module, "durable_write_text", written)
    _start(book)
    assert heard == [LeaseTold("none")]


def test_another_pairing_hears_nothing_about_the_lease(tmp_path, clock, context) -> None:
    book = _started(tmp_path, clock, context)
    assert book.tell("pair-2") == LeaseTold("none")
    book.end_for_pairing_change()
    assert book.tell("pair-2") == LeaseTold("none")
    assert book.tell("pair-1").last_end is not None


def test_telling_does_not_wait_for_someone_writing(tmp_path, clock, context) -> None:
    """磁碟卡住時輪詢照常：結束紀錄等別人寫。"""
    book = _started(tmp_path, clock, context)
    with book._write_lock:
        clock.tick(MAX_LEASE_SECONDS)
        assert book.tell("pair-1").state == "unsaved"
    assert book.tell("pair-1").state == "none"
