"""從 Touka 送來一整份工作區設定（ADR-0384，小幫手 0.19.0）：驗章、跳不跳視窗、唯一的位置。

視窗畫什麼在 test_local_helper_workspace_window.py；名單怎麼變寬在 test_local_helper_widen.py。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from test_local_helper_cage import COMFY, World
from test_local_helper_open_request import KEY, OTHER_KEY, _Client, _open_job
from touka_local.approval import APPROVE_DELAY_SECONDS, REJECT_COOLDOWN_SECONDS, ApprovalGate
from touka_local.connection import AuthLost
from touka_local.errors import Refused
from touka_local.grants import Grant
from touka_local.open_request import STATE_CHECKING, STATE_NOT_OPENABLE, OpenRequest
from touka_local.operations import Operations
from touka_local.protocol import (
    OFFER_ALREADY,
    OFFER_NOT_STARTED,
    OFFER_OUTCOMES,
    OFFER_STARTED,
    Decision,
    Job,
    PollResponse,
)
from touka_local.revoke import CHANGE_NO_NETWORK
from touka_local.service import HelperService
from touka_local.signing import args_digest, sign_open_request, sign_run, sign_workspace
from touka_local.view import WINDOW_WORKSPACE, approval_window_kind
from touka_local.workspace import (
    ACCEPTED,
    ADD,
    EXECUTABLE,
    NO_CHANGE,
    WIDEN,
    WORKSPACE_DECISION_SECONDS,
    WorkspaceRequest,
    verify_workspace,
    what_to_do,
)

if TYPE_CHECKING:
    from collections.abc import Callable

NOTES = "D:\\Notes"
PLAIN = {
    "path": NOTES,
    "writable": False,
    "executable": False,
    "network": False,
    "python": False,
    "souls": [],
}
PROGRAMS = {**PLAIN, "path": COMFY, "writable": True, "executable": True}
_NONCES = iter(f"w{n:021d}" for n in range(10**6))


class Client(_Client):
    """記下每一次「能不能上網」的回報；配對可以換。"""

    def __init__(self, pairing: str = "fp") -> None:
        super().__init__()
        self.pairing = pairing
        self.told: list[Any] = []
        # 上一版的 Touka 不收租約那一格（ADR-0398）
        self.old = False

    def pairing_fingerprint(self) -> str:
        return self.pairing

    def report_network(self, payload: dict[str, Any]) -> int:
        self.told.append(payload["workspace"])
        return 422 if self.old and "lease" in (payload["workspace"] or {}) else 200


class Desk:
    """一台電腦上的小幫手：真的名單與籠子，假的磁碟與 Touka。"""

    def __init__(self, world: World, clock: Any, trash: Any) -> None:
        self.world, self.clock = world, clock
        self.client = Client()
        self.gate = ApprovalGate(clock=clock)
        self.spawn: Callable[[Callable[[], None]], None] = lambda work: work()
        self.service = HelperService(
            client=self.client,
            operations=Operations(
                fs=world.fs,
                grants=world.book,
                trash=trash,
                clock=clock,
                journal_dir=world.folder / "j",
            ),
            gate=self.gate,
            grants=world.book,
            clock=clock,
            spawn=lambda work: self.spawn(work),
            decision_key=lambda: KEY,
            folder_problem=lambda: None,
        )

    def send(self, job: Job, *, cancelled: tuple[str, ...] = ()) -> str | None:
        """送一件，回小幫手馬上回的代碼；還沒回是 None。"""
        before = len(self.client.results)
        self.client.responses.append(
            PollResponse(job=job, cancelled=cancelled, host_mount_roots=())
        )
        self.service.poll_once()
        told = self.client.results[before:]
        return told[0][1]["code"] if told else None

    def ask(self, args: dict[str, Any], job_id: str = "w1") -> str | None:
        return self.send(_job(args, job_id=job_id))

    @property
    def request(self) -> WorkspaceRequest:
        pending = self.gate.current
        assert pending is not None
        assert isinstance(pending.plan, WorkspaceRequest)
        return pending.plan

    def approve(self) -> WorkspaceRequest:
        pending = self.gate.current
        assert pending is not None
        self.clock.now += APPROVE_DELAY_SECONDS
        return self.service.approve_workspace(pending.job_id, pending.plan.digest)

    def rest(self) -> None:
        self.clock.now += REJECT_COOLDOWN_SECONDS


@pytest.fixture
def desk(fs, tmp_path, clock, trash) -> Desk:
    fs.add_file(f"{COMFY}\\main.py", b"print()")
    fs.add_dir(NOTES)
    home = tmp_path / "home"
    home.mkdir()
    return Desk(World(fs, home, clock), clock, trash)


def _decision(args: dict[str, Any], *, job_id: str, key: bytes = KEY, **changes: str) -> Decision:
    nonce, digest = changes.get("nonce") or next(_NONCES), args_digest(args)
    fields = {"nonce": nonce, "digest": digest, "shown": digest, "decided_by": "owner_request"}
    signature = sign_workspace(key, job_id=job_id, nonce=nonce, digest=digest)
    return Decision(**{**fields, "signature": signature, **changes})


def _job(args: dict[str, Any], *, job_id: str = "w1", decision: Decision | None = None) -> Job:
    return Job(
        id=job_id,
        action="request_workspace",
        args=args,
        requester="owner",
        decide_within=5.0,
        decision=decision or _decision(args, job_id=job_id),
    )


# --- 驗章 ---


def test_the_stamp_matches_the_vector_touka_uses() -> None:
    """固定測資和 ``test_local_bridge_signing.py`` 那份相同."""
    args = {
        "path": "相片/家 2026", "writable": True, "executable": True, "network": False,
        "python": True, "souls": ["小明"],
    }  # fmt: skip
    digest = args_digest(args)
    assert digest == "d9337be0f373580e0b46fb850bedef578d80f0cec6c803a1ac64ed6cd50b814a"
    stamp = sign_workspace(bytes(range(32)), job_id="job-1", nonce="A" * 22, digest=digest)
    assert stamp == "9a77aa3ae36b5ce87c48f498a92d995f1d9e6bb003702f9edfa979f1ef57df3c"
    # 請小幫手建資料夾的那一種多一格（ADR-0398）
    digest = args_digest({**args, "create": True})
    assert digest == "669870623a535175e8e7aff2fa566016f90f07c7f594b54ed29b646dc38d468a"
    stamp = sign_workspace(bytes(range(32)), job_id="job-1", nonce="A" * 22, digest=digest)
    assert stamp == "40926ff6a59a0fa83f126c28cd29dfccb3e5536d2390198e2f39d77a3d0f13a0"


@pytest.mark.parametrize(
    ("signed", "sent"),
    [
        (PROGRAMS, {**PROGRAMS, "create": True}),
        ({**PROGRAMS, "create": True}, PROGRAMS),
        (PROGRAMS, {**PROGRAMS, "start_lease": True}),
        ({**PROGRAMS, "start_lease": True}, PROGRAMS),
        ({**PROGRAMS, "start_lease": True}, {**PROGRAMS, "create": True}),
    ],
)
def test_what_is_asked_besides_is_part_of_the_stamp(
    desk: Desk, signed: dict[str, Any], sent: dict[str, Any]
) -> None:
    assert desk.send(_job(sent, decision=_decision(signed, job_id="w1"))) == "bad_signature"
    assert desk.gate.current is None


@pytest.mark.parametrize("field", sorted(PROGRAMS))
def test_changing_any_setting_breaks_the_stamp(desk: Desk, field: str) -> None:
    changed = {
        **PROGRAMS,
        field: ["小明"] if field == "souls" else "D:\\Else" if field == "path" else True,
    }
    if changed == PROGRAMS:
        changed[field] = False
    job = _job(changed, decision=_decision(PROGRAMS, job_id="w1"))
    assert desk.send(job) == "bad_signature"
    assert desk.gate.current is None


@pytest.mark.parametrize(
    "decision",
    [
        _decision(PLAIN, job_id="w1", key=OTHER_KEY),
        _decision(PLAIN, job_id="other"),
        _decision(PLAIN, job_id="w1", decided_by="yolo"),
        _decision(PLAIN, job_id="w1", shown="0" * 64),
        Decision("", "", "", "", ""),
    ],
)
def test_a_stamp_for_something_else_is_refused(desk: Desk, decision: Decision) -> None:
    assert desk.send(_job(PLAIN, decision=decision)) == "bad_signature"
    assert desk.gate.current is None


def test_stamps_of_other_requests_do_not_work_here(desk: Desk) -> None:
    nonce, digest = next(_NONCES), args_digest(PLAIN)
    for signature in (
        sign_open_request(KEY, job_id="w1", nonce=nonce, path=NOTES),
        sign_run(KEY, job_id="w1", nonce=nonce, digest=digest, decided_by="owner_request"),
    ):
        decision = Decision(nonce, digest, digest, "owner_request", signature)
        assert desk.send(_job(PLAIN, decision=decision)) == "bad_signature"
    assert desk.send(replace(_job(PLAIN), decision=None)) == "bad_signature"


def test_a_number_works_once_whatever_it_was_for(desk: Desk) -> None:
    used = _open_job(NOTES)
    assert used.decision is not None
    desk.send(used)
    desk.service.reject("o1")
    desk.rest()
    again = _decision(PLAIN, job_id="w1", nonce=used.decision.nonce)
    assert desk.send(_job(PLAIN, decision=again)) == "bad_signature"


@pytest.mark.parametrize(
    "changes",
    [
        {"extra": 1},
        {"path": 7},
        {"path": ""},
        {"path": "D:\\" + "a" * 1022},
        {"path": "D:\\\ud800"},
        {"path": "D:\\a\n小幫手：可以放心按同意"},
        {"path": "D:\\a\x85b"},
        {"writable": "yes"},
        {"python": 1},
        {"souls": "小明"},
        {"souls": [7]},
        {"souls": [""]},
        {"souls": ["a\nb"]},
        {"souls": ["a" * 201]},
        {"souls": [str(n) for n in range(501)]},
        # 有才送，而且只能是 true；「已經有了」由小幫手自己看，Touka 說了不算（ADR-0398）
        {"create": False},
        {"create": 1},
        {"create": "yes"},
        {"create": None},
        {"there": True},
        {"create": True, "there": True},
        {"start_lease": False},
        {"start_lease": 1},
        {"start_lease": None},
        # 視窗與紀錄用的名字，不是送來的欄位
        {"with_lease": True},
    ],
)
def test_anything_out_of_shape_is_refused(desk: Desk, changes: dict[str, Any]) -> None:
    assert desk.ask({**PLAIN, **changes}) == "bad_signature"
    assert desk.gate.current is None


def test_a_missing_setting_is_refused(desk: Desk) -> None:
    assert desk.ask({key: PLAIN[key] for key in PLAIN if key != "souls"}) == "bad_signature"


@pytest.mark.parametrize(
    "changes",
    [
        {"executable": True},
        {"network": True},
        {"python": True},
        {"writable": True, "network": True},
        {"writable": True, "python": True},
        {"create": True},
        {"create": True, "writable": True},
        {"start_lease": True},
        {"start_lease": True, "writable": True},
    ],
)
def test_settings_that_do_not_go_together_are_refused(desk: Desk, changes: dict[str, Any]) -> None:
    assert desk.ask({**PLAIN, **changes}) == "bad_request"
    assert desk.gate.current is None


@pytest.mark.parametrize("asked", [False, True])
def test_a_lease_with_the_folder_is_read(asked: bool) -> None:
    args = {**PROGRAMS, "start_lease": True} if asked else PROGRAMS
    request = verify_workspace(_job(args), KEY)
    assert (request.with_lease, request.executable) == (asked, True)
    assert request.digest == args_digest(args)


# --- 和名單比 ---

_READ = Grant("Notes", NOTES, writable=False)
_WRITE = Grant("Notes", NOTES, writable=True)
_OFF = Grant("Notes", NOTES, writable=True, executable=True)
_ON = replace(_OFF, network=True)


@pytest.mark.parametrize(
    ("grant", "usable", "wanted", "expected"),
    [
        (None, False, "", ADD),
        (None, False, "w", ADD),
        (None, False, "wx", EXECUTABLE),
        (_READ, True, "", NO_CHANGE),
        (_READ, True, "w", WIDEN),
        (_READ, True, "wxn", EXECUTABLE),
        (_WRITE, True, "", NO_CHANGE),
        (_WRITE, True, "w", NO_CHANGE),
        (_WRITE, True, "wxp", EXECUTABLE),
        (_OFF, True, "w", "exec_remove_only"),
        (_OFF, False, "", "exec_remove_only"),
        (_OFF, True, "wx", NO_CHANGE),
        (_OFF, True, "wxn", WIDEN),
        (_OFF, True, "wxp", "python_only_new"),
        (_OFF, True, "wxnp", "python_only_new"),
        (_ON, True, "wx", NO_CHANGE),
        (_ON, True, "wxn", NO_CHANGE),
        (_OFF, False, "wx", EXECUTABLE),
        (_OFF, False, "wxn", EXECUTABLE),
        (_ON, False, "wxp", EXECUTABLE),
    ],
)
def test_the_helper_decides_what_changes(
    grant: Grant | None, usable: bool, wanted: str, expected: str
) -> None:
    letters = {"writable": "w", "executable": "x", "network": "n", "python": "p"}
    request = WorkspaceRequest(
        NOTES, **{name: letter in wanted for name, letter in letters.items()}, souls=(), digest=""
    )
    try:
        assert what_to_do(request, grant, usable=usable) == expected
    except Refused as exc:
        assert exc.code == expected


@pytest.mark.parametrize("path", ["d:\\notes", "D:\\Notes\\", "D:/Notes"])
def test_another_way_to_write_it_is_the_same_folder(desk: Desk, path: str) -> None:
    desk.world.book.add(NOTES, writable=False)
    assert desk.ask({**PLAIN, "path": path}) == NO_CHANGE
    desk.ask({**PLAIN, "path": path, "writable": True}, "w2")
    assert (desk.request.kind, desk.request.openable) == (WIDEN, True)


@pytest.mark.parametrize("wanted", [{"writable": True}, {"writable": True, "executable": True}])
def test_the_folder_on_the_list_is_the_one_in_the_window(
    desk: Desk, wanted: dict[str, bool]
) -> None:
    """名單把 ß 和 ss 當成同一個，磁碟不是：視窗寫的、開放的都是名單上的那一個。"""
    listed = "D:\\strasse"
    desk.world.fs.add_dir(listed)
    desk.world.book.add(listed, writable=False)
    desk.ask({**PLAIN, "path": "D:\\straße", **wanted})
    assert (desk.request.openable, desk.request.folder) == (True, listed)
    assert desk.request.seen.grant is not None


def test_nothing_wider_is_answered_without_a_window(desk: Desk) -> None:
    desk.world.book.add(NOTES, writable=True)
    for number in range(4):
        assert desk.ask({**PLAIN, "souls": ["小明"]}, f"w{number}") == NO_CHANGE
    assert (desk.gate.current, desk.service.open_paused_until) == (None, None)
    assert desk.world.book.grants()[0].writable


def test_turning_programs_off_has_to_be_a_removal(desk: Desk) -> None:
    desk.world.open()
    assert desk.ask({**PLAIN, "path": COMFY, "writable": True}) == "exec_remove_only"
    assert desk.ask({**PROGRAMS, "python": True}, "w2") == "python_only_new"
    assert desk.gate.current is None


@pytest.mark.parametrize(
    "changes", [{}, {"network": True}, {"python": True}, {"network": True, "python": True}]
)
def test_a_lease_for_a_folder_already_open_asks_nobody(
    desk: Desk, changes: dict[str, Any]
) -> None:
    """本來就開著的不跳整份的視窗，也就不能順便開租約：說清楚，不能當作沒看到（ADR-0398）。"""
    desk.world.open()
    desk.world.book.shrink("ComfyUI", COMFY, CHANGE_NO_NETWORK)
    assert desk.ask({**PROGRAMS, **changes, "start_lease": True}) == "lease_not_with_this"
    assert desk.gate.current is None


def test_a_lease_goes_with_every_folder_that_starts_running_programs(desk: Desk) -> None:
    """新的、一般開放改成可以跑程式的、停用後重新開放的。"""
    with_lease = {**PROGRAMS, "start_lease": True}
    desk.ask(with_lease)
    assert (desk.request.with_lease, desk.request.kind) == (True, EXECUTABLE)
    desk.service.reject("w1")
    desk.rest()
    desk.world.book.add(NOTES, writable=False)
    desk.ask({**with_lease, "path": NOTES}, "w2")
    assert (desk.request.with_lease, desk.request.turns) == (True, True)
    desk.service.reject("w2")
    desk.rest()
    desk.world.open()
    assert desk.world.book.stop_using(desk.world.book.watched()[0])
    desk.world.settle()
    desk.ask(with_lease, "w3")
    assert (desk.request.with_lease, desk.request.reopens) == (True, True)


# --- 視窗 ---


@pytest.mark.parametrize(
    ("args", "kind", "folder"), [(PLAIN, ADD, NOTES), (PROGRAMS, EXECUTABLE, COMFY)]
)
def test_the_window_opens_and_touka_is_told_nothing_yet(
    desk: Desk, args: dict[str, Any], kind: str, folder: str
) -> None:
    assert desk.ask({**args, "souls": ["小明"]}) is None
    request = desk.request
    assert (request.kind, request.folder, request.openable) == (kind, folder, True)
    assert (request.souls, request.once) == (("小明",), False)
    assert approval_window_kind(request) == WINDOW_WORKSPACE
    assert desk.gate.current.requester == "owner"


def test_the_window_is_held_before_the_place_is_looked_at(desk: Desk) -> None:
    waiting: list[Callable[[], None]] = []
    desk.spawn = waiting.append
    desk.client.responses.append(PollResponse(job=_job(PLAIN), cancelled=(), host_mount_roots=()))
    desk.service.poll_once()
    waiting.pop(0)()
    assert desk.request.state == STATE_CHECKING
    assert approval_window_kind(desk.request) is None
    waiting.pop(0)()
    assert desk.request.openable


@pytest.mark.parametrize("path", ["C:\\Windows", "D:\\Missing", "nonsense", f"{NOTES}\\.ssh"])
@pytest.mark.parametrize("programs", [False, True])
def test_why_a_place_cannot_be_opened_stays_in_the_window(
    desk: Desk, path: str, programs: bool
) -> None:
    assert desk.ask({**(PROGRAMS if programs else PLAIN), "path": path}) is None
    request = desk.request
    assert (request.state, request.openable) == (STATE_NOT_OPENABLE, False)
    assert request.reason
    with pytest.raises(Refused):
        desk.approve()
    desk.service.reject("w1")
    (_job_id, payload) = desk.client.results[-1]
    assert (payload["code"], payload["data"]) == ("not_opened", None)


def test_the_window_knows_an_open_folder_that_cannot_be_used_now(desk: Desk) -> None:
    """開放之後裡面有了 .git：名單上還在，靈魂用不到。"""
    desk.world.book.add(NOTES, writable=False)
    desk.ask({**PROGRAMS, "path": NOTES})
    assert (desk.request.turns, desk.request.paused) == (True, False)
    desk.service.reject("w1")
    desk.rest()
    desk.world.fs.add_dir(f"{NOTES}\\.git")
    desk.ask({**PROGRAMS, "path": NOTES}, "w2")
    assert (desk.request.turns, desk.request.paused) == (True, True)
    desk.service.reject("w2")
    desk.rest()
    desk.ask({**PLAIN, "path": NOTES, "writable": True}, "w3")
    assert (desk.request.openable, desk.request.paused) == (False, True)


def test_a_new_or_stopped_folder_is_not_on_hold(desk: Desk) -> None:
    desk.ask(PROGRAMS)
    assert not desk.request.paused
    desk.service.reject("w1")
    desk.rest()
    desk.world.open()
    assert desk.world.book.stop_using(desk.world.book.watched()[0])
    desk.world.settle()
    desk.ask(PROGRAMS, "w2")
    assert (desk.request.reopens, desk.request.paused) == (True, False)


def test_the_window_names_the_open_folder_in_the_way(desk: Desk) -> None:
    desk.world.fs.add_dir(f"{NOTES}\\inside")
    desk.world.book.add(NOTES, writable=False)
    desk.ask({**PLAIN, "path": f"{NOTES}\\inside"})
    assert (desk.request.reason, desk.request.near) == ("overlap", ("Notes",))


def test_a_place_that_once_ran_programs_says_so(desk: Desk) -> None:
    desk.world.open()
    desk.world.book.remove("ComfyUI")
    desk.world.settle()
    desk.ask({**PLAIN, "path": COMFY})
    assert (desk.request.openable, desk.request.once) == (True, True)


def test_opening_it_again_says_that_the_internet_was_turned_off(desk: Desk) -> None:
    desk.world.open()
    desk.world.book.shrink("ComfyUI", COMFY, CHANGE_NO_NETWORK)
    assert desk.world.book.stop_using(desk.world.book.watched()[0])
    desk.world.settle()
    desk.ask({**PROGRAMS, "network": True})
    assert (desk.request.kind, desk.request.was_closed, desk.request.once) == (
        EXECUTABLE,
        True,
        True,
    )


def test_turning_the_internet_on_needs_no_looking_through(desk: Desk) -> None:
    desk.world.fs.add_dir(f"{COMFY}\\.git")
    desk.world.open()
    desk.world.book.shrink("ComfyUI", COMFY, CHANGE_NO_NETWORK)
    desk.ask({**PROGRAMS, "network": True})
    request = desk.request
    assert (request.kind, request.openable, request.walks) == (WIDEN, True, False)


def test_when_the_look_cannot_start_the_window_still_opens(desk: Desk) -> None:
    started: list[Callable[[], None]] = []

    def spawn(work: Callable[[], None]) -> None:
        if started:
            raise RuntimeError
        started.append(work)
        work()

    desk.spawn = spawn
    desk.ask(PLAIN)
    assert (desk.request.state, desk.request.reason) == (STATE_NOT_OPENABLE, "internal")


# --- 請小幫手建資料夾（ADR-0398）---

NEW = "D:\\AI\\New"
MAKE = {**PROGRAMS, "path": NEW, "create": True}


@pytest.mark.parametrize("stopped", [False, True])
def test_a_place_on_the_list_is_not_made_again(desk: Desk, stopped: bool) -> None:
    desk.world.open()
    if stopped:
        assert desk.world.book.stop_using(desk.world.book.watched()[0])
        desk.world.settle()
    before = dict(desk.world.fs.nodes)
    assert desk.ask({**MAKE, "path": COMFY}) == "bad_request"
    assert (desk.gate.current, dict(desk.world.fs.nodes)) == (None, before)


@pytest.mark.parametrize("how", ["shown", "reject", "late", "agreed"])
def test_nothing_is_made_until_the_window_starts_on_it(desk: Desk, how: str) -> None:
    before = dict(desk.world.fs.nodes)
    assert desk.ask(MAKE) is None
    request = desk.request
    assert (request.openable, request.folder, request.kind) == (True, NEW, EXECUTABLE)
    assert (request.builds, request.there, request.once) == (True, False, False)
    if how == "reject":
        desk.service.reject("w1")
    elif how == "late":
        desk.clock.now += WORKSPACE_DECISION_SECONDS
        desk.service.tick()
    elif how == "agreed":
        assert desk.approve().builds
    assert dict(desk.world.fs.nodes) == before


def test_a_folder_that_is_there_is_not_new(desk: Desk) -> None:
    desk.world.fs.add_file(f"{NEW}\\mine.txt", b"x")
    desk.ask(MAKE)
    request = desk.request
    assert (request.openable, request.folder) == (True, NEW)
    assert (request.create, request.there, request.builds) == (True, True, False)


@pytest.mark.parametrize(("what", "code"), [("file", "not_a_folder"), ("link", "link")])
def test_a_file_or_link_with_that_name_cannot_be_opened(desk: Desk, what: str, code: str) -> None:
    if what == "file":
        desk.world.fs.add_file(NEW)
    else:
        desk.world.fs.add_dir(NEW, reparse=True)
    desk.ask(MAKE)
    assert (desk.request.openable, desk.request.reason) == (False, code)


def test_a_taken_name_in_a_bad_place_is_still_refused(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """先知道「已經有了」，不能就跳過位置規則。"""
    desk.world.fs.add_dir(NEW)

    def nowhere(_path: str, _also: object = ()) -> None:
        raise Refused("exec_location")

    monkeypatch.setattr(desk.world.book, "_exec_locations", nowhere)
    desk.ask(MAKE)
    assert (desk.request.openable, desk.request.reason) == (False, "exec_location")


def test_only_an_existing_folder_counts_as_there(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """別的原因不能建的，不能當成「已經有了」就照現有的資料夾開放。"""
    desk.world.fs.add_dir(NEW)

    def refused(_path: str) -> str:
        raise Refused("not_found")

    monkeypatch.setattr(desk.world.book, "check_new_exec_folder", refused)
    desk.ask(MAKE)
    request = desk.request
    assert (request.openable, request.reason, request.there) == (False, "not_found", False)


def test_a_place_that_ran_programs_and_is_gone_asks_twice(desk: Desk) -> None:
    """資料夾不在了，紀錄還在：新建的也要多按一次。"""
    desk.world.records.remember(NEW)
    desk.ask(MAKE)
    assert (desk.request.builds, desk.request.once) == (True, True)


@pytest.mark.parametrize("how", ["reject", "late", "agree"])
def test_touka_cannot_tell_whether_it_was_there(desk: Desk, how: str) -> None:
    sent = []
    # 剛連上時本來就會回報一次，和這份設定無關
    assert _told(desk) is None
    for number, there in enumerate((False, True)):
        if there:
            desk.world.fs.add_dir(NEW)
        before = len(desk.client.results)
        desk.ask(MAKE, f"w{number}")
        assert desk.request.there == there
        if how == "reject":
            desk.service.reject(f"w{number}")
        elif how == "late":
            desk.clock.now += WORKSPACE_DECISION_SECONDS
            desk.service.tick()
        else:
            desk.approve()
            assert _told(desk)["working"]
            desk.service.opening_over(opened=False)
        seen = _told(desk)
        desk.rest()
        told = [payload for _job_id, payload in desk.client.results[before:]]
        sent.append((told, seen["working"] if isinstance(seen, dict) else seen))
    assert sent[0] == sent[1]
    assert sent[0][0]


# --- 人的決定 ---


def test_agreeing_tells_touka_only_that(desk: Desk) -> None:
    desk.ask(PROGRAMS)
    assert desk.approve().kind == EXECUTABLE
    ((_job_id, payload),) = desk.client.results
    assert (payload["status"], payload["code"], payload["data"]) == ("ok", ACCEPTED, None)
    desk.service.opening_over(opened=False)
    assert len(desk.client.results) == 1


@pytest.mark.parametrize("how", ["reject", "late"])
def test_not_agreeing_is_told_like_an_open_request(desk: Desk, how: str) -> None:
    desk.ask(PLAIN)
    if how == "reject":
        desk.service.reject("w1")
    else:
        desk.clock.now += WORKSPACE_DECISION_SECONDS - 0.1
        desk.service.tick()
        assert desk.gate.current is not None
        desk.clock.now += 0.1
        desk.service.tick()
    code = "not_opened" if how == "reject" else "no_decision"
    assert desk.client.results[-1][1]["code"] == code


def test_touka_cannot_take_it_back(desk: Desk) -> None:
    desk.send(_job(PLAIN), cancelled=("w1",))
    desk.client.responses.append(PollResponse(job=None, cancelled=("w1",), host_mount_roots=()))
    desk.service.poll_once()
    assert desk.request.openable


@pytest.mark.parametrize("how", ["reject", "late", "failed", "lost pairing", "new pairing"])
def test_three_that_came_to_nothing_pause_the_requests(desk: Desk, how: str) -> None:
    for number in range(3):
        assert desk.service.open_paused_until is None
        desk.ask(PLAIN, f"w{number}")
        if how == "reject":
            desk.service.reject(f"w{number}")
        elif how == "late":
            desk.clock.now += WORKSPACE_DECISION_SECONDS
            desk.service.tick()
        elif how == "failed":
            desk.approve()
            desk.service.opening_over(opened=False)
        elif how == "lost pairing":
            desk.client.responses.append(AuthLost())
            desk.service.poll_once()
        else:
            desk.client = Client(f"fp{number}")
            desk.service.replace_client(desk.client)
        assert desk.gate.current is None
        desk.rest()
    assert desk.service.open_paused_until is not None
    assert desk.ask(PLAIN, "w9") == "open_paused"


def test_only_really_opening_it_starts_the_count_over(desk: Desk) -> None:
    for number in range(2):
        desk.ask(PLAIN, f"w{number}")
        desk.service.reject(f"w{number}")
        desk.rest()
    desk.ask(PLAIN, "w3")
    desk.approve()
    desk.service.opening_over(opened=True)
    for number in range(4, 6):
        desk.ask(PLAIN, f"w{number}")
        desk.service.reject(f"w{number}")
        desk.rest()
    assert desk.service.open_paused_until is None


# --- 唯一的位置 ---


def test_while_it_is_worked_on_no_other_folder_is_asked_about(desk: Desk) -> None:
    desk.ask(PROGRAMS)
    desk.approve()
    assert desk.ask(PLAIN, "w2") == "approval_busy"
    assert desk.send(_open_job(NOTES)) == "approval_busy"
    assert not desk.service.claim_opening()
    # 搬移、刪除的清單照常：走訪可能要幾分鐘
    desk.gate.offer("p1", OpenRequest(NOTES, "x"), 10.0)
    desk.gate.reject("p1")
    desk.rest()
    desk.service.opening_over(opened=False)
    assert desk.ask(PLAIN, "w3") is None


def test_the_main_window_and_touka_do_not_open_folders_at_once(desk: Desk) -> None:
    assert desk.service.claim_opening()
    assert not desk.service.claim_opening()
    assert desk.ask(PLAIN) == "approval_busy"
    # 原本就可以同時的照舊
    assert desk.send(_open_job(NOTES)) is None
    desk.service.reject("o1")
    desk.rest()
    desk.service.release_opening()
    assert desk.ask(PLAIN, "w2") is None
    assert not desk.service.claim_opening()
    desk.service.reject("w2")
    assert desk.service.claim_opening()


def test_an_approval_that_comes_second_waits(desk: Desk) -> None:
    """主視窗剛好先開始了：視窗留著，等一下再按。"""
    desk.ask(PLAIN)
    desk.service._opening_for = ""
    with pytest.raises(Refused) as caught:
        desk.approve()
    assert caught.value.code == "approval_busy"
    assert desk.request.openable
    desk.service.release_opening()
    assert desk.approve().kind == ADD


def test_the_place_is_taken_in_the_same_breath_as_the_window_closes(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """放掉視窗到記下「正在處理」之間，別的請求插不進來。"""
    desk.ask(PLAIN)
    held: list[bool] = []
    approve = desk.gate.approve

    def approving(*args: Any) -> Any:
        held.append(desk.service._lock.locked())
        return approve(*args)

    monkeypatch.setattr(desk.gate, "approve", approving)
    desk.approve()
    assert held == [True]


# --- 回報 ---


def _told(desk: Desk) -> Any:
    """下一次輪詢送出去的；這次沒有送是 ``"nothing"``。"""
    before = len(desk.client.told)
    desk.client.responses.append(PollResponse(job=None, cancelled=(), host_mount_roots=()))
    desk.service.poll_once()
    return desk.client.told[-1] if len(desk.client.told) > before else "nothing"


def test_touka_is_told_right_away_what_became_of_it(desk: Desk) -> None:
    assert _told(desk) is None
    desk.ask(PROGRAMS)
    assert _told(desk) == "nothing"
    desk.approve()
    assert _told(desk) == {"job": "w1", "working": True}
    assert _told(desk) == "nothing"
    desk.service.opening_over(opened=False)
    assert _told(desk) == {"job": "w1", "working": False}
    # 主視窗自己開放的，不是在做 Touka 送來的那一份
    assert desk.service.claim_opening()
    assert _told(desk) == "nothing"


# --- 順便開的租約怎麼樣了（ADR-0398）---

LEASED = {**PROGRAMS, "start_lease": True}


@pytest.mark.parametrize("asked", [True, False])
def test_touka_hears_about_the_lease_only_when_it_asked(desk: Desk, asked: bool) -> None:
    """沒有要求的不多這一格：主視窗自己有租約也不說，上一版的 Touka 才收得下。"""
    desk.ask(LEASED if asked else PROGRAMS)
    desk.approve()
    assert _told(desk) == {"job": "w1", "working": True}
    desk.service.lease_came_to(OFFER_STARTED)
    desk.service.opening_over(opened=True)
    told = {"job": "w1", "working": False}
    assert _told(desk) == (told | {"lease": OFFER_STARTED} if asked else told)
    assert _told(desk) == "nothing"


def test_touka_does_not_hear_done_before_the_lease_is_known(desk: Desk) -> None:
    desk.ask(LEASED)
    desk.approve()
    _told(desk)
    desk.service.lease_came_to(OFFER_STARTED)
    # 還沒放掉位置：說的還是「在做」，也不先說租約
    assert _told(desk) == "nothing"
    assert desk.client.told[-1] == {"job": "w1", "working": True}


def test_an_opening_that_failed_did_not_start_a_lease(desk: Desk) -> None:
    desk.ask(LEASED)
    desk.approve()
    desk.service.opening_over(opened=False)
    assert _told(desk) == {"job": "w1", "working": False, "lease": OFFER_NOT_STARTED}


def test_a_lease_nobody_could_tell_about_is_left_out(desk: Desk) -> None:
    """開租約時出了沒想到的錯：不知道就不說，Touka 會說不確定。"""
    desk.ask(LEASED)
    desk.approve()
    desk.service.opening_over(opened=True)
    assert _told(desk) == {"job": "w1", "working": False}


@pytest.mark.parametrize("again", [LEASED, PROGRAMS])
def test_the_next_request_does_not_inherit_the_lease(desk: Desk, again: dict[str, Any]) -> None:
    desk.ask(LEASED)
    desk.approve()
    desk.service.lease_came_to(OFFER_STARTED)
    desk.service.opening_over(opened=True)
    desk.rest()
    desk.ask(again, "w2")
    desk.approve()
    desk.service.opening_over(opened=True)
    assert _told(desk) == {"job": "w2", "working": False}


@pytest.mark.parametrize("code", OFFER_OUTCOMES)
def test_an_older_touka_still_hears_about_the_internet(desk: Desk, code: str) -> None:
    """等的時候 Touka 換回上一版：不收租約那一格，拿掉它馬上再送，不能連能不能上網都收不到。"""
    desk.ask(LEASED)
    desk.approve()
    desk.client.old = True
    desk.service.lease_came_to(code)
    desk.service.opening_over(opened=True)
    before = len(desk.client.told)
    assert _told(desk) == {"job": "w1", "working": False}
    assert desk.client.told[before:] == [
        {"job": "w1", "working": False, "lease": code},
        {"job": "w1", "working": False},
    ]
    # 收下了就不再送
    assert _told(desk) == "nothing"


def test_a_refused_report_without_a_lease_is_sent_once(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[Any] = []

    def refused(payload: dict[str, Any]) -> int:
        sent.append(payload["workspace"])
        return 422

    monkeypatch.setattr(desk.client, "report_network", refused)
    desk.ask(PROGRAMS)
    desk.approve()
    sent.clear()
    desk.service.opening_over(opened=True)
    _told(desk)
    assert len(sent) <= 1


def test_only_the_outcome_reaches_the_connection(desk: Desk) -> None:
    """主視窗自己開放的，不會讓上一份設定的租約變成別的說法。"""
    desk.ask(LEASED)
    desk.approve()
    desk.service.lease_came_to(OFFER_ALREADY)
    desk.service.opening_over(opened=True)
    assert desk.service.claim_opening()
    desk.service.release_opening()
    assert _told(desk)["lease"] == OFFER_ALREADY


def test_the_progress_is_read_before_the_list(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """讀完名單才剛好做完：這一次要說還在做。

    反過來的話，Touka 會拿舊名單下「沒有做」的結論，而且只定一次（ADR-0384 決定 13）。
    """
    desk.ask(PROGRAMS)
    desk.approve()
    snapshot = desk.world.book.snapshot

    def done_right_after() -> Any:
        found = snapshot()
        if desk.service._opening_for is not None:
            desk.service.opening_over(opened=True)
        return found

    monkeypatch.setattr(desk.world.book, "snapshot", done_right_after)
    assert _told(desk) == {"job": "w1", "working": True}
    assert _told(desk) == {"job": "w1", "working": False}


def test_what_the_old_pairing_sent_does_not_open_a_window(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """收到之後、視窗打開之前換了配對：不問人，也不告訴新的。"""
    seen, new = desk.world.book.seen, Client("another")

    def replaced(path: str) -> Any:
        desk.service.replace_client(new)
        return seen(path)

    monkeypatch.setattr(desk.world.book, "seen", replaced)
    desk.ask(PLAIN)
    assert (desk.gate.current, new.results) == (None, [])


def test_the_window_closes_in_the_same_breath_as_the_pairing_changes(desk: Desk) -> None:
    """不然中間還能替舊的配對再開一個。"""
    desk.ask(PLAIN)
    service, lock, let_go = desk.service, desk.service._lock, []

    class Watched:
        def __enter__(self) -> None:
            lock.acquire()

        def __exit__(self, *_error: object) -> None:
            let_go.append((desk.gate.current is None, service.pairing_fingerprint()))
            lock.release()

    service._lock = Watched()  # type: ignore[assignment]
    service.replace_client(Client("another"))
    assert (True, "another") in let_go
    assert (True, "fp") not in let_go


def test_only_another_port_keeps_the_window(desk: Desk) -> None:
    """權杖和鑰匙都沒變：還是同一個 Touka 問的。"""
    desk.ask(PLAIN)
    desk.service.replace_client(Client("fp"))
    assert desk.request.path == NOTES
    assert desk.service.open_paused_until is None


def test_another_pairing_is_not_told(desk: Desk) -> None:
    desk.ask(PROGRAMS)
    desk.approve()
    desk.client = Client("other")
    desk.service.replace_client(desk.client)
    assert _told(desk) is None
    assert desk.service._opening_for == "w1"
