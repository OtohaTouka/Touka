"""「可以跑到什麼時候」（ADR-0353 PR 4c-1、4d）：三個來源各寫一格，任何一格停著就不能跑。

新的照舊嚴格；正在跑的寬一點：讀不到一下、電腦睡著，不會馬上被停（PR 4d）。
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

import pytest
from touka_local.errors import Refused
from touka_local.lease import (
    LEASE_FILE,
    REASON_PAIRING,
    REASON_STOPPED,
    REASON_TOUKA,
    SEEN_EVERY_SECONDS,
    LeaseBook,
    LeaseSources,
)
from touka_local.protocol import MAX_LEASE_SECONDS
from touka_local.run_until import HOLD_SECONDS, RunCell, RunUntil, RunWindow
from touka_local.touka_folder import (
    ANSWER_LASTS_SECONDS,
    FOLDER_OPEN,
    FOLDER_UNREADABLE,
    FolderWatch,
    Verdict,
)

if TYPE_CHECKING:
    from pathlib import Path

MARK = "a" * 64


class Clocks:
    """三種時鐘，可以只動其中一種。睡著時只有 ``awake`` 不走；讀不到是 None。"""

    def __init__(self) -> None:
        self.mono, self.wall = 1000.0, 1.8e9
        self.awake: float | None = 50.0

    def after(self, seconds: float) -> None:
        self.asleep(seconds)
        if self.awake is not None:
            self.awake += seconds

    def asleep(self, seconds: float) -> None:
        self.mono += seconds
        self.wall += seconds


@pytest.fixture
def clocks() -> Clocks:
    return Clocks()


@pytest.fixture
def until(clocks: Clocks) -> RunUntil:
    return RunUntil(
        mono=lambda: clocks.mono, wall=lambda: clocks.wall, awake=lambda: clocks.awake
    )


def _all_fine(until: RunUntil, seconds: float = 600) -> None:
    for cell in (until.lease, until.contact, until.folder):
        cell.allow_for(seconds)


# --- 一格 ---


def test_nothing_may_run_at_first(until: RunUntil) -> None:
    assert not until.look().allowed
    assert until.look().stops == 0


@pytest.mark.parametrize("missing", ["lease", "contact", "folder"])
def test_one_silent_source_is_enough_to_stop(until: RunUntil, missing: str) -> None:
    for name in {"lease", "contact", "folder"} - {missing}:
        getattr(until, name).allow_for(600)
    assert not until.look().allowed
    getattr(until, missing).allow_for(600)
    assert until.look().allowed


def test_it_ends_by_itself_at_the_earliest_of_the_three(until: RunUntil, clocks: Clocks) -> None:
    _all_fine(until)
    until.contact.allow_for(60)
    clocks.after(59.9)
    assert until.look().allowed
    clocks.after(0.1)
    assert not until.look().allowed


@pytest.mark.parametrize("which", ["mono", "wall"])
def test_both_clocks_have_to_agree(until: RunUntil, clocks: Clocks, which: str) -> None:
    """睡著時有一種時鐘可能不走；往回調牆上時鐘也不會變長。"""
    _all_fine(until)
    setattr(clocks, which, getattr(clocks, which) + 600)
    assert not until.look().allowed


def test_another_source_does_not_undo_a_stop(until: RunUntil) -> None:
    _all_fine(until)
    until.folder.stop()
    for _ in range(3):
        until.lease.allow_for(600)
        until.contact.allow_for(600)
        assert not until.look().allowed


def test_a_short_stop_can_still_be_seen_afterwards(until: RunUntil) -> None:
    _all_fine(until)
    before = until.look()
    until.contact.stop()
    until.contact.allow_for(600)
    after = until.look()
    assert after.allowed
    assert after != before


def test_staying_stopped_or_open_is_not_another_stop(until: RunUntil) -> None:
    _all_fine(until)
    until.contact.stop()
    stops = until.look().stops
    until.contact.stop()
    until.contact.allow_for(600)
    until.contact.allow_for(600)
    assert until.look().stops == stops


@pytest.mark.parametrize("which", ["mono", "wall"])
def test_running_out_before_being_renewed_counts_as_a_stop(
    until: RunUntil, clocks: Clocks, which: str
) -> None:
    """電腦睡了 11 分鐘：醒來馬上連上 Touka、又續了 10 分鐘，也看得出中間停過。"""
    _all_fine(until)
    before = until.look().stops
    setattr(clocks, which, getattr(clocks, which) + 660)
    until.contact.allow_for(600)
    assert until.look().stops == before + 1


def test_a_stop_in_the_middle_of_a_renewal_is_not_lost(clocks: Clocks) -> None:
    """同一格有兩個執行緒在寫：續到一半時來了停止，停止不能被蓋回「可以」（DEV-B）。"""
    waiting: list[threading.Thread] = []

    def mono() -> float:
        if waiting:
            stopper = waiting.pop()
            stopper.start()
            # 有鎖時停止在外面等；沒有鎖時這段時間就停完了，接著被續的那一次蓋掉
            stopper.join(0.5)
        return clocks.mono

    cell = RunCell(mono, lambda: clocks.wall)
    cell.allow_for(600)
    stopper = threading.Thread(target=cell.stop)
    waiting.append(stopper)
    cell.allow_for(600)
    stopper.join(5)
    assert cell.look() == RunWindow(allowed=False, stops=1, going=False, cuts=1)


def test_stops_from_several_sources_are_all_counted(until: RunUntil) -> None:
    """每一格各記各的：一起加同一個數字會少算，正好漏掉一次很短的暫停。"""
    ready = threading.Barrier(6)

    def blink(cell: RunCell) -> None:
        ready.wait(10)
        for _ in range(500):
            cell.allow_for(600)
            cell.stop()

    cells = [until.lease, until.contact, until.folder]
    workers = [threading.Thread(target=blink, args=(cell,)) for cell in cells * 2]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
    stops = sum(cell.look().stops for cell in cells)
    assert until.look().stops == stops
    # 同一格有兩個執行緒在寫：每次停的那一刻，另一個可能剛停過，所以只有上下限
    assert 1500 <= stops <= 3000


def test_a_stop_wakes_whoever_stops_the_programs(until: RunUntil) -> None:
    """不用等下一秒。沒有東西停下來就不叫。"""
    _all_fine(until)
    assert not until.changed.is_set()
    for cell in (until.lease, until.contact, until.folder):
        cell.stop()
        assert until.changed.is_set()
        until.changed.clear()
        cell.stop()
        assert not until.changed.is_set()
    until.cages.refresh(lambda: ["a"])
    assert not until.changed.is_set()
    until.cages.withdraw(["a"])
    assert until.changed.is_set()


# --- 哪些籠子可以跑 ---


def test_a_cage_keeps_its_number_until_it_stops(until: RunUntil) -> None:
    cages = until.cages
    assert cages.number("a") is None
    cages.refresh(lambda: ["a", "b"])
    first = cages.number("a")
    assert first is not None
    assert first != cages.number("b")
    cages.refresh(lambda: ["a", "b", "c"])
    assert cages.number("a") == first
    cages.refresh(lambda: ["b"])
    assert cages.number("a") is None
    cages.refresh(lambda: ["a", "b"])
    assert cages.number("a") not in {None, first}


def test_one_being_taken_back_gets_no_new_number(until: RunUntil) -> None:
    """名單還沒改好：每次輪詢都會重算，不能又把它加回來。"""
    cages = until.cages
    cages.refresh(lambda: ["a", "b"])
    cages.withdraw(["a"])
    cages.refresh(lambda: ["a", "b"])
    assert cages.number("a") is None
    assert cages.number("b") is not None
    # 沒收回成：還在名單上，換一個號碼
    cages.refresh(lambda: ["a", "b"], ["a"])
    assert cages.number("a") is not None


# --- 租約那一格 ---


class Lease:
    def __init__(self, tmp_path: Path, clocks: Clocks, until: RunUntil) -> None:
        self.pairing: str | None = "pair-1"
        self.mark: str | None = MARK
        self.until = until
        self.book = self._open(tmp_path, clocks)

    def _open(self, tmp_path: Path, clocks: Clocks) -> LeaseBook:
        book = LeaseBook(
            tmp_path / LEASE_FILE,
            LeaseSources(
                pairing=lambda: self.pairing, account_of=lambda: self.mark, problem=lambda: None
            ),
            wall=lambda: clocks.wall,
            mono=lambda: clocks.mono,
            until=self.until.lease,
        )
        book.load()
        return book

    def start(self) -> None:
        self.book.start_lease(self.book.prepare())

    @property
    def allowed(self) -> bool:
        return self.until.lease.look().allowed


@pytest.fixture
def lease(tmp_path: Path, clocks: Clocks, until: RunUntil) -> Lease:
    return Lease(tmp_path, clocks, until)


def test_only_an_open_lease_lets_programs_run(lease: Lease) -> None:
    assert not lease.allowed
    assert lease.book.current() is None
    lease.start()
    assert lease.allowed
    reported = lease.book.report()
    assert reported is not None
    assert lease.book.current() == (reported[0], MARK)


def test_the_lease_cell_ends_when_the_lease_does(lease: Lease, clocks: Clocks) -> None:
    """租約那一邊沒有人再來看，時間到了照樣不能跑。"""
    lease.start()
    clocks.after(7 * 24 * 3600 - 1)
    assert lease.allowed
    clocks.after(1)
    assert not lease.allowed


@pytest.mark.parametrize("how", ["stopped", "touka", "pairing", "account"])
def test_ending_the_lease_stops_it_at_once(lease: Lease, how: str) -> None:
    lease.start()
    current = lease.book.current()
    assert current is not None
    if how == "stopped":
        lease.book.end_now(REASON_STOPPED)
    elif how == "touka":
        assert lease.book.end_if(current[0], REASON_TOUKA)
    elif how == "pairing":
        lease.book.end_for_pairing_change()
    else:
        lease.mark = "b" * 64
        lease.book.recheck()
    assert not lease.allowed
    assert lease.book.current() is None


def test_it_stops_before_the_file_is_written(lease: Lease, monkeypatch) -> None:
    """寫租約檔可能很慢或卡住：停程式不等它。"""
    lease.start()
    seen: list[bool] = []
    monkeypatch.setattr(
        "touka_local.lease.durable_write_text", lambda _file, _text: seen.append(lease.allowed)
    )
    lease.book.end_now(REASON_STOPPED)
    assert seen == [False]


@pytest.mark.parametrize("how", ["stopped", "pairing"])
def test_it_does_not_wait_for_someone_else_writing(
    lease: Lease, clocks: Clocks, monkeypatch, how: str
) -> None:
    """磁碟很慢、別的執行緒正寫到一半時按停止：一樣馬上停（DEV-B）。"""
    lease.start()
    writing, go_on, stopped = threading.Event(), threading.Event(), threading.Event()

    def slow(_file: object, _text: str) -> None:
        writing.set()
        assert go_on.wait(10)

    monkeypatch.setattr("touka_local.lease.durable_write_text", slow)
    cell = lease.until.lease
    really_stop = cell.stop
    monkeypatch.setattr(cell, "stop", lambda: (really_stop(), stopped.set()))
    # 每隔一陣子記一次「看過的時間」，租約還開著
    clocks.after(SEEN_EVERY_SECONDS)
    writer = threading.Thread(target=lease.book.tick)
    stop = lease.book.end_for_pairing_change if how == "pairing" else lease.book.end_now
    stopper = threading.Thread(target=stop, args=() if how == "pairing" else (REASON_STOPPED,))
    writer.start()
    assert writing.wait(10)
    assert lease.allowed
    stopper.start()
    try:
        assert stopped.wait(5), "停止在等別人寫檔"
        assert not lease.allowed
        assert lease.book.current() is None
    finally:
        go_on.set()
        writer.join(10)
        stopper.join(10)


def test_the_window_and_the_poll_do_not_wait_for_a_write(
    lease: Lease, clocks: Clocks, monkeypatch
) -> None:
    """寫租約檔卡住：主視窗每一輪與輪詢照樣動，人才按得到停止；下一輪再寫（PR 4c-2）。"""
    lease.start()
    writing, go_on, done = threading.Event(), threading.Event(), threading.Event()
    texts: list[str] = []

    def slow(_file: object, text: str) -> None:
        texts.append(text)
        writing.set()
        assert go_on.wait(20)

    monkeypatch.setattr("touka_local.lease.durable_write_text", slow)
    clocks.after(SEEN_EVERY_SECONDS)
    writer = threading.Thread(target=lease.book.tick)
    writer.start()
    assert writing.wait(10)

    def rounds() -> None:
        lease.book.tick()
        assert lease.book.status() is not None
        assert lease.book.report() is not None
        done.set()

    other = threading.Thread(target=rounds, daemon=True)
    other.start()
    try:
        assert done.wait(10), "主視窗在等別人寫檔"
    finally:
        go_on.set()
        writer.join(10)
    clocks.after(SEEN_EVERY_SECONDS)
    lease.book.tick()
    assert len(texts) == 2


def test_a_new_lease_is_a_stop_for_the_old_one(lease: Lease) -> None:
    """「重新算 7 天」會換編號；拿舊編號跑的程式看得出換過。"""
    lease.start()
    first, before = lease.book.current(), lease.until.lease.look()
    lease.start()
    after = lease.until.lease.look()
    assert lease.book.current() != first
    assert after.allowed
    assert after.stops == before.stops + 1


def test_a_lease_that_could_not_be_written_never_lets_anything_run(
    lease: Lease, monkeypatch
) -> None:
    def broken(_file: Path, _text: str) -> None:
        assert not lease.allowed
        raise OSError

    monkeypatch.setattr("touka_local.lease.durable_write_text", broken)
    with pytest.raises(Refused):
        lease.start()
    assert not lease.allowed


def test_a_lease_read_back_after_a_restart_counts_again(
    lease: Lease, tmp_path: Path, clocks: Clocks
) -> None:
    lease.start()
    clocks.after(3600)
    again = RunUntil(mono=lambda: clocks.mono, wall=lambda: clocks.wall)
    other = Lease(tmp_path, clocks, again)
    assert other.allowed
    clocks.after(7 * 24 * 3600 - 3600)
    assert not other.allowed


@pytest.mark.parametrize("fast", ["mono", "wall"])
def test_the_lease_cell_ends_by_the_clock_that_gets_there_first(
    lease: Lease, clocks: Clocks, fast: str
) -> None:
    """兩種時鐘走得不一樣時（睡眠、校時），照先到的那一個，中間重寫過也一樣。"""
    lease.start()
    half = MAX_LEASE_SECONDS / 2
    clocks.after(SEEN_EVERY_SECONDS)
    setattr(clocks, fast, getattr(clocks, fast) + half)
    # 記下「看過的時間」時會重算這一格
    lease.book.tick()
    assert lease.allowed
    clocks.after(half)
    assert not lease.allowed


def test_an_unreadable_lease_file_lets_nothing_run(lease: Lease, monkeypatch) -> None:
    lease.start()

    def unreadable(_file: Path) -> str:
        raise PermissionError

    monkeypatch.setattr("touka_local.lease.read_official_text", unreadable)
    lease.book.load()
    assert not lease.allowed
    assert lease.book.current() is None


def test_the_reason_it_ended_is_not_mixed_up(lease: Lease) -> None:
    lease.start()
    lease.pairing = "pair-2"
    lease.book.recheck()
    assert [event.kind for event in lease.book.take_events()] == [REASON_PAIRING]
    assert not lease.allowed


# --- 正在跑的寬一點（PR 4d） ---


def _going_on(until: RunUntil, before: RunWindow) -> bool:
    """``before`` 那時開始的，現在還能不能跑下去（和 ``Runs`` 比的一樣）。"""
    now = until.look()
    return now.going and now.cuts == before.cuts


@pytest.mark.parametrize("name", ["contact", "folder"])
def test_a_hold_turns_new_ones_away_and_lets_the_others_go_on(
    until: RunUntil, clocks: Clocks, name: str
) -> None:
    _all_fine(until)
    before = until.look()
    getattr(until, name).hold()
    assert not until.look().allowed
    clocks.after(HOLD_SECONDS - 1)
    assert _going_on(until, before)
    clocks.after(1)
    assert not _going_on(until, before)


def test_holding_again_and_again_does_not_last_longer(until: RunUntil, clocks: Clocks) -> None:
    _all_fine(until)
    before = until.look()
    for _ in range(4):
        until.contact.hold()
        clocks.after(HOLD_SECONDS / 4)
    assert not _going_on(until, before)


def test_a_hold_never_gives_more_than_there_was(until: RunUntil, clocks: Clocks) -> None:
    _all_fine(until)
    until.contact.allow_for(10)
    before = until.look()
    until.contact.hold()
    clocks.after(10)
    assert not _going_on(until, before)


def test_what_was_stopped_is_not_opened_by_a_hold(until: RunUntil) -> None:
    until.contact.hold()
    assert until.contact.look() == RunWindow(allowed=False, stops=0, going=False, cuts=0)


def test_after_a_hold_the_old_ones_go_on_and_the_waiting_ones_do_not(
    until: RunUntil, clocks: Clocks
) -> None:
    """還沒恢復執行的照舊嚴格：很短的暫停也看得出來。"""
    _all_fine(until)
    before = until.look()
    until.contact.hold()
    clocks.after(HOLD_SECONDS - 1)
    until.contact.allow_for(600)
    assert _going_on(until, before)
    after = until.look()
    assert after.allowed
    assert after.stops == before.stops + 1


def test_coming_back_too_late_is_a_real_stop(until: RunUntil, clocks: Clocks) -> None:
    _all_fine(until)
    before = until.look()
    until.contact.hold()
    clocks.after(HOLD_SECONDS)
    until.contact.allow_for(600)
    assert until.look().allowed
    assert not _going_on(until, before)


def test_a_stop_after_a_hold_stops_at_once(until: RunUntil) -> None:
    """先說讀不到帳號、再變成 Touka 太舊：新的早就不收了，正在跑的也要馬上停。"""
    _all_fine(until)
    before = until.look()
    until.contact.hold()
    until.changed.clear()
    until.contact.stop()
    assert until.changed.is_set()
    assert not until.look().going
    until.contact.allow_for(600)
    assert not _going_on(until, before)


def test_sleeping_does_not_use_up_the_time_of_what_is_running(
    until: RunUntil, clocks: Clocks
) -> None:
    _all_fine(until, 600)
    until.lease.allow_for(7 * 86_400)
    before = until.look()
    clocks.after(100)
    clocks.asleep(8 * 3600)
    assert not until.look().allowed, "新的：睡著的時間照樣算"
    assert _going_on(until, before)
    clocks.after(499)
    assert _going_on(until, before)
    clocks.after(1)
    assert not _going_on(until, before), "沒有消息時，醒著的時間一共 10 分鐘"


def test_touka_coming_back_after_a_sleep_lets_it_go_on(until: RunUntil, clocks: Clocks) -> None:
    _all_fine(until)
    until.lease.allow_for(7 * 86_400)
    before = until.look()
    clocks.asleep(8 * 3600)
    until.contact.allow_for(600)
    until.folder.allow_for(600)
    assert _going_on(until, before)
    assert until.look().allowed


@pytest.mark.parametrize("which", ["mono", "wall"])
def test_a_lease_that_ended_during_a_sleep_stops_at_once(
    until: RunUntil, clocks: Clocks, which: str
) -> None:
    """租約不看醒著的時鐘：哪一種先到都算到期，睡著時也一樣。"""
    _all_fine(until)
    before = until.look()
    setattr(clocks, which, getattr(clocks, which) + 600)
    assert not _going_on(until, before)


def test_without_a_clock_to_read_nothing_goes_on(until: RunUntil, clocks: Clocks) -> None:
    _all_fine(until)
    before = until.look()
    clocks.awake = None
    assert not _going_on(until, before)


@pytest.mark.parametrize("how", ["allow", "hold"])
def test_a_deadline_written_without_a_clock_is_a_stop(
    until: RunUntil, clocks: Clocks, how: str
) -> None:
    """寫期限的那一刻讀不到：不能寫成永遠不過期。"""
    _all_fine(until)
    before = until.look()
    clocks.awake = None
    if how == "allow":
        until.contact.allow_for(600)
    else:
        until.contact.hold()
    clocks.awake = 60.0
    assert not until.look().allowed
    assert not _going_on(until, before)


# --- Touka 資料夾那一格 ---


class Folder:
    def __init__(self, clocks: Clocks, until: RunUntil) -> None:
        self.mounts: tuple[str, ...] | None = ("work-1",)
        self.verdict = Verdict(None)
        self.cell = until.folder
        self.watch = FolderWatch(
            look=lambda _mounts: self.verdict,
            mounts=lambda: self.mounts,
            clock=lambda: clocks.mono,
            spawn=lambda work: work(),
            until=until.folder,
        )


@pytest.fixture
def folder(clocks: Clocks, until: RunUntil) -> Folder:
    return Folder(clocks, until)


def test_the_folder_has_to_be_looked_at_first(folder: Folder) -> None:
    assert folder.watch.problem() is not None
    assert not folder.cell.look().allowed
    folder.watch.look_now()
    folder.watch.problem()
    assert folder.cell.look().allowed


@pytest.mark.parametrize("code", [FOLDER_OPEN, FOLDER_UNREADABLE])
def test_a_folder_others_can_change_stops_everything(folder: Folder, code: str) -> None:
    folder.watch.look_now()
    assert folder.watch.problem() is None
    folder.verdict = Verdict(code)
    folder.watch.look_now()
    folder.watch.look_now()
    # 看到的那一刻就不收新的，不等下一個人來問
    assert not folder.cell.look().allowed
    assert folder.watch.problem() == code


@pytest.mark.parametrize("how", ["open", "mounts"])
def test_what_is_running_gets_two_minutes_when_the_folder_is_not_fine(
    folder: Folder, clocks: Clocks, how: str
) -> None:
    folder.watch.look_now()
    before = folder.cell.look()
    if how == "open":
        folder.verdict = Verdict(FOLDER_OPEN)
        folder.watch.look_now()
    else:
        folder.mounts = ("work-2",)
    for _ in range(3):
        # 主視窗每一輪都會問，問幾次都一樣
        folder.watch.problem()
        assert folder.cell.look().going
        clocks.after(HOLD_SECONDS / 3)
    assert not folder.cell.look().going
    assert folder.cell.look().cuts == before.cuts


def test_moving_the_mounts_stops_until_it_is_looked_at_again(folder: Folder) -> None:
    folder.watch.look_now()
    folder.watch.problem()
    folder.mounts = ("work-2",)
    folder.watch.problem()
    assert not folder.cell.look().allowed
    folder.watch.look_now()
    folder.watch.problem()
    assert folder.cell.look().allowed


def test_asking_again_does_not_make_an_old_answer_last_longer(
    folder: Folder, clocks: Clocks
) -> None:
    """主視窗每一輪都會問；期限從看的那一刻算，不是從問的那一刻。"""
    folder.watch.look_now()
    clocks.after(ANSWER_LASTS_SECONDS / 2)
    assert folder.watch.problem() is None
    clocks.after(ANSWER_LASTS_SECONDS / 2 + 1)
    assert not folder.cell.look().allowed


def test_an_old_answer_runs_out_by_itself(folder: Folder, clocks: Clocks) -> None:
    """背景一直沒有重看、也沒有人來問：時間到了照樣停。"""
    folder.watch.look_now()
    folder.watch.problem()
    clocks.after(ANSWER_LASTS_SECONDS - 1)
    assert folder.cell.look().allowed
    clocks.after(1)
    assert not folder.cell.look().allowed
