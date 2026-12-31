"""在「開放資料夾」視窗順便開的租約（ADR-0398）：什麼時候問、開了沒有、怎麼說。不碰視窗。"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from test_local_helper_cage import COMFY
from test_local_helper_lease import MARK, Clock, Context
from touka_local.errors import Refused
from touka_local.grants import Grant
from touka_local.lease import (
    LEASE_EXPOSED,
    LEASE_FILE,
    LEASE_NO_CONTACT,
    OFFER_WORK_SECONDS,
    REASON_STOPPED,
    REASON_TOUKA,
    AccountUnknown,
    LeaseBook,
)
from touka_local.lease_offer import LeaseOffers
from touka_local.open_request import STATE_NOT_OPENABLE, STATE_OPENABLE
from touka_local.protocol import (
    OFFER_ALREADY,
    OFFER_NOT_STARTED,
    OFFER_OUTCOMES,
    OFFER_PAUSED,
    OFFER_STARTED,
)
from touka_local.touka_folder import FOLDER_OPEN, FOLDER_OWNER, FOLDER_UNCHECKED
from touka_local.view import LEASE_HOW, TRAY_NOTICE_LIMIT, refusal_text
from touka_local.workspace import EXECUTABLE, WorkspaceRequest
from touka_local.workspace_text import workspace_done_text

if TYPE_CHECKING:
    from pathlib import Path

    from touka_local.lease_offer import LeaseOffer

ASKED = WorkspaceRequest(
    COMFY,
    writable=True,
    executable=True,
    network=True,
    python=False,
    souls=(),
    digest="d",
    kind=EXECUTABLE,
    state=STATE_OPENABLE,
    folder=COMFY,
    with_lease=True,
)


class Room:
    """一台電腦上的租約：真的租約檔，假的時鐘、資料夾、環境變數名稱。"""

    def __init__(self, folder: Path) -> None:
        self.clock, self.context = Clock(), Context()
        self.book = LeaseBook(
            folder / LEASE_FILE,
            self.context,
            wall=lambda: self.clock.wall,
            mono=lambda: self.clock.mono,
        )
        self.book.load()
        self.looked = 0
        self.problem: str | Exception | None = None
        self.names: list[str] | None | Exception = ["OPENAI_API_KEY"]
        self.listed = [(f"{COMFY}{n}", True, True) for n in range(7)]
        self.quitting = False
        self.offers = LeaseOffers(
            lease=self.book,
            folders=lambda: self.listed,
            variables=self._variables,
            look_now=self._look,
            quitting=lambda: self.quitting,
        )

    def _look(self) -> str | None:
        self.looked += 1
        if isinstance(self.problem, Exception):
            raise self.problem
        return self.problem

    def _variables(self) -> list[str] | None:
        if isinstance(self.names, Exception):
            raise self.names
        return self.names

    def ask(
        self, request: WorkspaceRequest = ASKED, *, following: bool = True
    ) -> tuple[LeaseOffer | None, str]:
        return self.offers.offer_with_folder(request, self.book.status(), following=following)

    def agreed(self) -> LeaseOffer:
        """視窗畫出來、人按了同意。"""
        offer = self.offers.offer_agreed(self.ask()[0])
        assert offer is not None
        return offer

    def start(self, offer: LeaseOffer | None, **settings: Any) -> tuple[str, str]:
        return self.offers.start_offered(offer, **{"stopped": False, "problem": None, **settings})

    def open_from_tray(self) -> str:
        self.book.start_lease(self.book.prepare())
        current = self.book.current()
        assert current is not None
        return current[0]


@pytest.fixture
def room(tmp_path: Path) -> Room:
    return Room(tmp_path)


def _words(offer: LeaseOffer | None) -> str:
    assert offer is not None
    return "".join(piece.shown for piece in offer.words)


# --- 視窗畫出來的時候 ---


def test_an_offer_is_made_after_looking(room: Room) -> None:
    offer, note = room.ask()
    assert (offer is not None, note, room.looked) == (True, "", 1)
    room.problem = FOLDER_OPEN
    offer, note = room.ask()
    assert offer is None
    assert refusal_text(FOLDER_OPEN) in note
    room.problem = None
    for change in (LEASE_EXPOSED, LEASE_NO_CONTACT):
        room.context.problem = change
        offer, note = room.ask()
        assert offer is None
        assert note == f"這次不能一起開租約：{refusal_text(change)}。按同意只會開放資料夾。"


def test_a_lease_file_that_cannot_be_read_gets_no_offer(
    room: Room, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused() -> None:
        raise Refused("lease_unreadable")

    monkeypatch.setattr(room.book, "prepare", refused)
    offer, note = room.ask()
    assert offer is None
    assert refusal_text("lease_unreadable") in note


@pytest.mark.parametrize("paused", [False, True])
def test_an_open_or_paused_lease_gets_no_offer_and_no_look(room: Room, paused: bool) -> None:
    room.open_from_tray()
    room.context.problem = LEASE_NO_CONTACT if paused else None
    offer, note = room.ask()
    assert (offer, room.looked) == (None, 0)
    assert note == "已經有租約，這次不會另外開，也不會動到它。"


@pytest.mark.parametrize(
    "request_", [replace(ASKED, with_lease=False), replace(ASKED, state=STATE_NOT_OPENABLE)]
)
def test_nobody_asked_for_a_lease(room: Room, request_: WorkspaceRequest) -> None:
    assert room.ask(request_) == (None, "")
    assert room.looked == 0


@pytest.mark.parametrize("following", [True, False])
def test_the_offer_says_what_the_helper_sees(room: Room, following: bool) -> None:
    text = _words(room.ask(following=following)[0])
    for path, _usable, _network in room.listed:
        assert f"・{path}\n" in text
    assert "・OPENAI_API_KEY\n" in text
    assert ("不會再問你" in text) == following
    room.names = None
    assert "讀不到環境變數的名稱" in _words(room.ask()[0])


@pytest.mark.parametrize("what", ["problem", "names"])
def test_trouble_while_making_the_offer_costs_only_the_lease(room: Room, what: str) -> None:
    """資料夾的視窗照樣要畫得出來。"""
    setattr(room, what, OSError("disk"))
    offer, note = room.ask()
    assert offer is None
    assert note == "這次不能一起開租約：小幫手出了問題，細節在紀錄檔。按同意只會開放資料夾。"


def test_trouble_while_looking_is_not_blamed_on_the_folder(room) -> None:
    """開始前那一次看出了沒想到的錯：說的是小幫手，不是剛開好的那個資料夾。"""
    code, said = room.offers.start_offered(room.agreed(), stopped=False, problem="internal")
    assert code == OFFER_NOT_STARTED
    assert said.startswith("租約沒有開始：小幫手出了問題，細節在紀錄檔。")


# --- 資料夾開放好之後 ---


def test_what_was_agreed_to_is_started(room: Room) -> None:
    offer = room.agreed()
    assert room.offers.offer_still_good(offer)
    assert room.start(offer) == (OFFER_STARTED, "7 天的租約也開始了。")
    assert room.book.report() is not None
    assert not room.offers.offer_still_good(offer)


def test_one_that_pauses_right_away_says_why(room: Room, monkeypatch: pytest.MonkeyPatch) -> None:
    offer = room.agreed()
    real = room.book.start_lease

    def paused_after(ticket: Any) -> None:
        real(ticket)
        room.context.problem = LEASE_NO_CONTACT

    monkeypatch.setattr(room.book, "start_lease", paused_after)
    code, said = room.start(offer)
    assert code == OFFER_PAUSED
    assert said == f"7 天的租約開始了，但現在暫停中：{refusal_text(LEASE_NO_CONTACT)}。"


def test_one_that_ends_right_away_is_not_started(
    room: Room, monkeypatch: pytest.MonkeyPatch
) -> None:
    offer = room.agreed()
    real = room.book.start_lease

    def ended_after(ticket: Any) -> None:
        real(ticket)
        room.context.mark = "b" * 64

    monkeypatch.setattr(room.book, "start_lease", ended_after)
    code, said = room.start(offer)
    assert (code, said) == (
        OFFER_NOT_STARTED,
        "7 天的租約開始了，但馬上又結束了，原因看主視窗。",
    )


def test_one_opened_while_waiting_is_left_alone(room: Room) -> None:
    offer = room.agreed()
    lease_id = room.open_from_tray()
    assert not room.offers.offer_still_good(offer)
    assert room.start(offer) == (OFFER_ALREADY, "已經有租約，沒有另外開，也沒有動到它。")
    current = room.book.current()
    assert current is not None
    assert current[0] == lease_id


@pytest.mark.parametrize("how", ["stopped", "quitting", "problem"])
def test_nothing_starts_after_a_stop_or_with_a_problem(room: Room, how: str) -> None:
    offer = room.agreed()
    room.quitting = how == "quitting"
    problem = FOLDER_OPEN if how == "problem" else None
    code, said = room.start(offer, stopped=how == "stopped", problem=problem)
    assert code == OFFER_NOT_STARTED
    if problem is not None:
        assert said == f"租約沒有開始：{refusal_text(problem)}。{LEASE_HOW}"
    else:
        assert said == f"因為按了取消、全部停止或結束，租約沒有開始。{LEASE_HOW}"
    assert room.book.status() is None
    # 沒有開始的票還能用一次：不是因為別的原因才沒開
    room.quitting = False
    assert room.start(offer)[0] == OFFER_STARTED


@pytest.mark.parametrize(
    ("how", "said"),
    [
        ("revoked", "等的時候情況變了（例如按過停止、收回過租約，或配對、帳號變了）"),
        ("account", "等的時候情況變了（例如按過停止、收回過租約，或配對、帳號變了）"),
        ("late", "隔太久了，這次不算"),
        ("unread", refusal_text(LEASE_NO_CONTACT)),
    ],
)
def test_a_ticket_that_is_no_good_any_more(room: Room, how: str, said: str) -> None:
    offer = room.agreed()
    if how == "revoked":
        room.book.end_now(REASON_STOPPED)
    elif how == "account":
        room.context.mark = "c" * 64
    elif how == "late":
        room.clock.tick(OFFER_WORK_SECONDS + 1)
    else:
        room.context.unknown = LEASE_NO_CONTACT
    assert room.start(offer) == (OFFER_NOT_STARTED, f"租約沒有開始：{said}。{LEASE_HOW}")
    assert room.book.status() is None


def test_one_that_was_open_when_asked_and_ended_since(room: Room) -> None:
    """問的時候已經有了，做完時卻沒有了：沒有給人看過租約那一格，就不能自己開。"""
    lease_id = room.open_from_tray()
    offer, _note = room.ask()
    room.book.end_if(lease_id, REASON_TOUKA)
    assert room.offers.offer_agreed(offer) is None
    assert not room.offers.offer_still_good(offer)
    code, said = room.start(offer)
    assert code == OFFER_NOT_STARTED
    assert said.startswith("這次沒有一起開租約：問你的時候開不了，或那時已經有了。")
    assert room.book.status() is None


def test_agreeing_starts_the_longer_time(room: Room) -> None:
    """看視窗的時間和做事的時間分開算；沒有記同意時間的，等不了那麼久。"""
    drawn, _note = room.ask()
    room.clock.tick(200)
    assert not room.offers.offer_still_good(drawn)
    agreed = room.offers.offer_agreed(drawn)
    assert agreed is not None
    assert (agreed.words, room.offers.offer_still_good(agreed)) == (_same_words(drawn), True)


def _same_words(offer: LeaseOffer | None) -> tuple[Any, ...]:
    assert offer is not None
    return offer.words


def test_the_reason_never_says_how_to_start_twice(room: Room) -> None:
    """每一句最多說一次怎麼開，而且放得進系統通知（路徑很長的名稱截成 60 字以內也算）。"""
    said = {room.start(None)[1], room.start(room.agreed(), stopped=True)[1]}
    codes = (FOLDER_OPEN, FOLDER_OWNER, "run_not_stopped", "internal")
    said |= {room.start(room.agreed(), problem=code)[1] for code in codes}
    late = room.agreed()
    room.clock.tick(OFFER_WORK_SECONDS + 1)
    said.add(room.start(late)[1])
    for text in said:
        assert text.count("開始租約") <= 1
    assert {OFFER_STARTED, OFFER_PAUSED, OFFER_ALREADY, OFFER_NOT_STARTED} == set(OFFER_OUTCOMES)


@pytest.mark.parametrize("kind", ["revoked", "stopped", "late", FOLDER_UNCHECKED])
def test_every_result_fits_a_notice(room: Room, kind: str) -> None:
    offer = room.agreed()
    if kind == "revoked":
        room.book.end_now(REASON_STOPPED)
    elif kind == "late":
        room.clock.tick(OFFER_WORK_SECONDS + 1)
    problem = kind if kind == FOLDER_UNCHECKED else None
    _code, said = room.start(offer, stopped=kind == "stopped", problem=problem)
    grant = Grant("名" * 60, COMFY, writable=True, executable=True, network=True)
    assert len(workspace_done_text(grant, "", said)) <= TRAY_NOTICE_LIMIT


def test_what_is_read_twice_is_read_as_unknown(room: Room) -> None:
    """帳號讀不到只是這次開不了，不往外丟。"""
    room.context.unknown = LEASE_NO_CONTACT
    with pytest.raises(AccountUnknown):
        room.context.account()
    assert room.ask()[0] is None
    room.context.unknown = None
    room.context.mark = MARK
    assert room.ask()[0] is not None
