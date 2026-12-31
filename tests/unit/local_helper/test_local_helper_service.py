"""小幫手主流程（ADR-0312）：工作分派、按核准才 confirm、confirm 成功才動手、取消、逾時。"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

import pytest
from touka_local import service as service_module
from touka_local.approval import APPROVE_DELAY_SECONDS, REJECT_COOLDOWN_SECONDS, ApprovalGate
from touka_local.connection import (
    AuthLost,
    ConnectionLost,
    HelloRefused,
    LeaseNotAccepted,
    NotTouka,
    ProtocolMismatch,
    ToukaOlder,
)
from touka_local.errors import Refused
from touka_local.grants import Environment, GrantBook
from touka_local.lease import (
    LEASE_ACCOUNT_UNREAD,
    LEASE_EXPOSED,
    LEASE_NO_CONTACT,
    LEASE_TOUKA_OLD,
    REASON_ACCOUNT,
    REASON_PAIRING,
    REASON_TOUKA,
    AccountUnknown,
    LeaseTold,
)
from touka_local.operations import Operations
from touka_local.protocol import (
    ACCOUNT_BLOCKED,
    ACCOUNT_UNKNOWN,
    EndLease,
    Job,
    PollResponse,
    ProtocolError,
)
from touka_local.run_until import HOLD_SECONDS
from touka_local.service import (
    CONTACT_LIMIT_SECONDS,
    MAX_JOB_THREADS,
    MIN_POLL_INTERVAL_SECONDS,
    REMEMBERED_CANCELS,
    RETRY_SECONDS,
    HelperService,
    connect_lease,
)
from touka_local.touka_folder import FOLDER_OPEN
from touka_local.view import lease_status_text, refusal_text

if TYPE_CHECKING:
    from pathlib import Path

    from touka_local.lease import LeaseBook


@dataclass
class _Client:
    responses: list[object] = field(default_factory=list)
    confirm_answer: bool = True
    deliver_answer: bool = True
    confirmed: list[str] = field(default_factory=list)
    results: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    events: list[str] = field(default_factory=list)
    leases: list[tuple[str, int] | None] = field(default_factory=list)
    fingerprint: str = "fp-1"

    def pairing_fingerprint(self) -> str:
        return self.fingerprint

    def poll(self, *, lease: tuple[str, int] | None) -> PollResponse:
        self.leases.append(lease)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response  # type: ignore[return-value]

    def confirm(self, job_id: str) -> bool:
        self.confirmed.append(job_id)
        self.events.append("confirm")
        return self.confirm_answer

    def result(self, job_id: str, payload: dict[str, Any]) -> bool:
        self.results.append((job_id, payload))
        return self.deliver_answer

    def report_network(self, _payload: dict[str, Any]) -> int:
        return 200

    def report_runs(self, _payload: dict[str, Any]) -> int:
        return 200

    def report_folders(self, _payload: dict[str, Any]) -> bool:
        return True


def _job(action: str, args: dict[str, Any], job_id: str = "j1") -> Job:
    return Job(id=job_id, action=action, args=args, requester="soul", decide_within=540.0)


def _response(
    job: Job | None = None, cancelled: tuple[str, ...] = (), mounts: tuple[str, ...] = ()
) -> PollResponse:
    return PollResponse(job=job, cancelled=cancelled, host_mount_roots=mounts)


class _CannotTell(_Client):
    """回報結果時連線出錯。"""

    def result(self, job_id: str, payload: dict[str, Any]) -> bool:
        super().result(job_id, payload)
        raise ProtocolError


@pytest.fixture
def client() -> _Client:
    return _Client()


@pytest.fixture
def book(fs, tmp_path: Path) -> GrantBook:
    env = Environment(
        user_profile="C:\\Users\\Me",
        windows_dir="C:\\Windows",
        program_files=("C:\\Program Files",),
        program_data="C:\\ProgramData",
        app_data="C:\\Users\\Me\\AppData\\Roaming",
        local_app_data="C:\\Users\\Me\\AppData\\Local",
        helper_dir="C:\\Users\\Me\\AppData\\Local\\ToukaLocal",
        code_paths=("C:\\Python",),
        touka_folder="D:\\Touka",
    )
    fs.add_dir("D:\\Open")
    book = GrantBook(tmp_path / "g.json", fs=fs, env=env, drive_type=lambda _a: "fixed")
    book.add("D:\\Open", writable=True)
    return book


@pytest.fixture
def gate(clock) -> ApprovalGate:
    return ApprovalGate(clock=clock)


@pytest.fixture
def service(
    client: _Client, fs, book: GrantBook, trash, clock, gate: ApprovalGate, tmp_path: Path
) -> HelperService:
    operations = Operations(
        fs=fs, grants=book, trash=trash, clock=clock, journal_dir=tmp_path / "j"
    )
    return HelperService(
        client=client,
        operations=operations,
        gate=gate,
        grants=book,
        clock=clock,
        spawn=lambda work: work(),
        folder_problem=lambda: None,
    )


def _run(service: HelperService, client: _Client, response: object) -> None:
    client.responses.append(response)
    service.poll_once()


def _propose(
    service: HelperService, client: _Client, items: list[dict[str, str]], job_id: str = "j1"
) -> None:
    _run(service, client, _response(_job("propose", {"items": items, "reason": "整理"}, job_id)))


def _approve(service: HelperService, gate: ApprovalGate, clock, job_id: str = "j1") -> None:
    pending = gate.current
    assert pending is not None
    clock.now += APPROVE_DELAY_SECONDS
    service.approve(job_id, pending.plan.digest)


def test_read_job_returns_data(service, client, fs) -> None:
    fs.add_file("D:\\Open\\a.txt", b"hi")
    _run(service, client, _response(_job("read", {"path": "Open/a.txt"})))
    job_id, payload = client.results[0]
    assert job_id == "j1"
    assert payload["status"] == "ok"
    assert payload["data"]["text"] == "hi"
    assert service.state == "online"


def test_create_job(service, client, fs) -> None:
    _run(service, client, _response(_job("create_file", {"path": "Open/a.txt", "content": "x"})))
    assert client.results[0][1]["status"] == "ok"
    assert fs.exists("D:\\Open\\a.txt")


def test_refused_job_reports_code_without_absolute_paths(service, client) -> None:
    _run(service, client, _response(_job("read", {"path": "Open/none.txt"})))
    payload = client.results[0][1]
    assert payload["status"] == "refused"
    assert payload["code"] == "not_found"
    assert "Open/none.txt" in payload["message"]
    assert "D:\\" not in payload["message"]


def test_os_error_is_reported_without_the_path(service, client, fs, monkeypatch) -> None:
    fs.add_file("D:\\Open\\a.txt")

    def boom(_path: str, _limit: int) -> bytes:
        raise PermissionError(13, "denied", "D:\\Open\\a.txt")

    monkeypatch.setattr(fs, "read", boom)
    _run(service, client, _response(_job("read", {"path": "Open/a.txt"})))
    payload = client.results[0][1]
    assert payload["status"] == "error"
    assert payload["code"] == "io_error"
    assert "D:\\" not in payload["message"]


def test_a_result_that_cannot_be_sent_is_not_called_a_failure(service, client, fs) -> None:
    """已經做了，只是送不出去：不能再告訴 Touka「出錯了」，靈魂會再做一次（PR 4d）。"""
    lost = _CannotTell()
    service.replace_client(lost)
    _run(service, lost, _response(_job("create_folder", {"path": "Open/New"})))
    assert fs.exists("D:\\Open\\New")
    assert [payload["status"] for _job_id, payload in lost.results] == ["ok"]


def test_unexpected_error_is_reported_and_loop_survives(service, client, monkeypatch) -> None:
    def boom(_args: dict[str, Any]) -> dict[str, Any]:
        raise KeyError("D:\\secret")

    monkeypatch.setattr(service._operations, "list", boom)
    _run(service, client, _response(_job("list", {})))
    payload = client.results[0][1]
    assert (payload["status"], payload["code"]) == ("error", "internal")
    assert "secret" not in (payload["message"] or "")


def test_mount_roots_reach_the_grant_book(service, client, book: GrantBook) -> None:
    _run(service, client, _response(mounts=("D:/Open",)))
    assert book.paused_names() == ["Open"]


def test_propose_waits_for_a_person(service, client, gate, fs, trash) -> None:
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])
    assert gate.current is not None
    assert client.results == []
    assert client.confirmed == []
    assert trash.sent == []


def test_refused_propose_never_reaches_the_person(service, client, gate) -> None:
    _propose(service, client, [{"op": "delete", "path": "Open/none.txt"}])
    assert gate.current is None
    assert client.results[0][1]["code"] == "not_found"


def test_second_propose_is_refused(service, client, gate, fs) -> None:
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}], "j1")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}], "j2")
    assert gate.current.job_id == "j1"
    assert client.results == [("j2", client.results[0][1])]
    assert client.results[0][1]["code"] == "approval_busy"


def test_approve_confirms_before_touching_anything(service, client, gate, fs, trash, clock) -> None:
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])
    original_send = trash.send

    def send(path: str) -> str:
        client.events.append("trash")
        return original_send(path)

    trash.send = send
    _approve(service, gate, clock)
    assert client.events == ["confirm", "trash"]
    job_id, payload = client.results[0]
    assert job_id == "j1"
    assert payload["status"] == "ok"
    assert payload["data"]["items"] == [{"path": "Open/a.txt", "status": "done"}]
    assert service.last_report == payload["data"]


def test_failed_confirm_touches_nothing(service, client, gate, fs, trash, clock) -> None:
    client.confirm_answer = False
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])
    _approve(service, gate, clock)
    assert trash.sent == []
    assert client.results == []
    assert fs.exists("D:\\Open\\a.txt")
    assert service.notice == "not_confirmed"


def test_reject_reports_and_touches_nothing(service, client, gate, fs, trash) -> None:
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])
    service.reject("j1")
    assert client.confirmed == []
    assert trash.sent == []
    payload = client.results[0][1]
    assert (payload["status"], payload["code"]) == ("refused", "user_rejected")
    assert "Nothing was changed" in payload["message"]


def test_tick_rejects_after_the_limit(service, client, gate, fs, trash, clock) -> None:
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])
    service.tick()
    assert client.results == []
    clock.now += 540
    service.tick()
    assert gate.current is None
    assert client.results[0][1]["code"] == "no_decision"
    assert client.confirmed == []
    assert trash.sent == []


def test_cancel_closes_the_window(service, client, gate, fs, clock) -> None:
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])
    _run(service, client, _response(cancelled=("j1",)))
    assert gate.current is None
    assert client.results == []
    assert client.confirmed == []


def test_cancel_while_running_finishes_current_item_only(
    service, client, gate, fs, trash, clock
) -> None:
    for name in "abc":
        fs.add_file(f"D:\\Open\\{name}.txt")
    _propose(service, client, [{"op": "delete", "path": f"Open/{n}.txt"} for n in "abc"])
    original_send = trash.send

    def send(path: str) -> str:
        outcome = original_send(path)
        client.responses.append(_response(cancelled=("j1",)))
        service.poll_once()
        return outcome

    trash.send = send
    _approve(service, gate, clock)
    assert [i["status"] for i in client.results[0][1]["data"]["items"]] == [
        "done",
        "not_done",
        "not_done",
    ]


def test_stop_button_during_run(service, client, gate, fs, trash, clock) -> None:
    for name in "ab":
        fs.add_file(f"D:\\Open\\{name}.txt")
    _propose(service, client, [{"op": "delete", "path": f"Open/{n}.txt"} for n in "ab"])
    original_send = trash.send

    def send(path: str) -> str:
        outcome = original_send(path)
        service.stop_running()
        return outcome

    trash.send = send
    _approve(service, gate, clock)
    assert [i["status"] for i in client.results[0][1]["data"]["items"]] == ["done", "not_done"]


def test_result_not_delivered_is_visible(service, client, gate, fs, clock) -> None:
    client.deliver_answer = False
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])
    _approve(service, gate, clock)
    assert service.notice == "result_not_delivered"


def test_no_new_window_or_undo_while_running(service, client, gate, fs, trash, clock) -> None:
    fs.add_file("D:\\Open\\a.txt")
    fs.add_file("D:\\Open\\b.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])
    original_send = trash.send
    seen: dict[str, Any] = {}

    def send(path: str) -> str:
        client.responses.append(
            _response(
                _job(
                    "propose",
                    {"items": [{"op": "delete", "path": "Open/b.txt"}], "reason": "x"},
                    "j2",
                )
            )
        )
        service.poll_once()
        with pytest.raises(Refused) as caught:
            service.undo("0" * 32)
        seen["undo"] = caught.value.code
        return original_send(path)

    trash.send = send
    _approve(service, gate, clock)
    assert seen["undo"] == "busy"
    assert client.results[0] == ("j2", client.results[0][1])
    assert client.results[0][1]["code"] == "approval_busy"


@pytest.mark.parametrize(
    ("error", "state"),
    [
        (AuthLost(), "unpaired"),
        (ProtocolMismatch(), "upgrade_needed"),
        (ProtocolError(), "upgrade_needed"),
        (ConnectionLost(), "offline"),
        (NotTouka(), "not_touka"),
        (ToukaOlder(), "touka_older"),
        (HelloRefused("unpaired"), "unpaired"),
        (HelloRefused("needs_new_pairing"), "needs_new_pairing"),
        (HelloRefused("pairing_changed"), "pairing_changed"),
    ],
)
def test_poll_failures_set_state(service, client, error: Exception, state: str) -> None:
    _run(service, client, error)
    assert service.state == state


@pytest.mark.parametrize(
    "error",
    [
        NotTouka(),
        ToukaOlder(),
        HelloRefused("unpaired"),
        HelloRefused("needs_new_pairing"),
        HelloRefused("pairing_changed"),
        ConnectionLost(),
    ],
)
def test_unverified_answers_only_change_what_is_shown(
    service, client, gate, fs, monkeypatch, error
) -> None:
    """打招呼沒核對過的回答，冒充 Touka 的程式也說得出來：不關核准視窗、不放棄工作。"""
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])
    pending = gate.current
    assert pending is not None
    stops: list[bool] = []
    monkeypatch.setattr(service, "stop_running", lambda: stops.append(True))
    _run(service, client, error)
    assert gate.current is pending
    assert stops == []


def test_a_refused_token_stops_running_work(service, client, monkeypatch) -> None:
    """對照組：權杖被拒（401）才停下執行中的批次。"""
    stops: list[bool] = []
    monkeypatch.setattr(service, "stop_running", lambda: stops.append(True))
    _run(service, client, AuthLost())
    assert stops == [True]


def test_without_a_lease_book_the_poll_reports_none(service, client) -> None:
    client.responses.append(_response())
    service.poll_once()
    assert client.leases == [None]


def test_an_end_without_a_lease_book_changes_nothing(service, client) -> None:
    client.responses.append(replace(_response(), end_lease=EndLease(lease_id="L" * 22)))
    service.poll_once()
    assert service.state == "online"


# --- 租約（ADR-0353 PR 3c-1） ---

LEASE_ID = "L" * 22


class _Lease:
    """假的租約：記下 service 怎麼用它。"""

    def __init__(self, order: list[str]) -> None:
        self.reported: tuple[str, int] | None = (LEASE_ID, 3600)
        # 開著的編號；暫停時照樣開著，只是不回報
        self.open_id: str | None = LEASE_ID
        self.ended: list[tuple[str, str]] = []
        self.pairing_changes = 0
        self._order = order

    def report(self) -> tuple[str, int] | None:
        return self.reported

    def tell(self, _pairing: str) -> LeaseTold:
        return LeaseTold("none")

    def recheck(self) -> None:
        self._order.append("recheck")

    def end_if(self, reported_id: str, reason: str) -> bool:
        self._order.append("end")
        matched = self.open_id == reported_id
        if matched:
            self.ended.append((reported_id, reason))
            self.open_id = self.reported = None
        return matched

    def current(self) -> tuple[str, str] | None:
        return None if self.open_id is None else (self.open_id, MARK)

    def end_for_pairing_change(self) -> None:
        self.pairing_changes += 1
        self.reported = None


@pytest.fixture
def order() -> list[str]:
    return []


@pytest.fixture
def lease(order: list[str]) -> _Lease:
    return _Lease(order)


@pytest.fixture
def leased(
    client: _Client, fs, book: GrantBook, trash, clock, gate: ApprovalGate, tmp_path: Path, lease
) -> HelperService:
    operations = Operations(
        fs=fs, grants=book, trash=trash, clock=clock, journal_dir=tmp_path / "j"
    )
    service = HelperService(
        client=client,
        operations=operations,
        gate=gate,
        grants=book,
        clock=clock,
        spawn=lambda work: work(),
        folder_problem=lambda: None,
    )
    service.use_lease(lease)
    return service


def test_the_poll_reports_the_lease(leased, client) -> None:
    _run(leased, client, _response())
    assert client.leases == [(LEASE_ID, 3600)]


def test_touka_ends_the_reported_lease(leased, client, lease) -> None:
    _run(leased, client, replace(_response(), end_lease=EndLease(lease_id=LEASE_ID)))
    assert lease.ended == [(LEASE_ID, REASON_TOUKA)]


def test_a_null_end_ends_the_lease_reported_this_time(leased, client, lease) -> None:
    """現在的 Touka 不送 null，3b 那一版還會：拒收會變成「版本對不上」、叫人重裝。"""
    _run(leased, client, replace(_response(), end_lease=EndLease(lease_id=None)))
    assert lease.ended == [(LEASE_ID, REASON_TOUKA)]


def test_a_null_end_without_a_reported_lease_ends_nothing(leased, client, lease) -> None:
    lease.reported = None
    _run(leased, client, replace(_response(), end_lease=EndLease(lease_id=None)))
    assert lease.ended == []


def test_touka_ends_a_paused_lease_too(leased, client, lease) -> None:
    """暫停中、剛重開的小幫手這次沒回報，按編號要結束的照樣結束（對抗式 DEV-B MEDIUM-2）。"""
    lease.reported = None
    _run(leased, client, replace(_response(), end_lease=EndLease(lease_id=LEASE_ID)))
    assert lease.ended == [(LEASE_ID, REASON_TOUKA)]


def test_another_lease_id_ends_nothing(leased, client, lease) -> None:
    _run(leased, client, replace(_response(), end_lease=EndLease(lease_id="M" * 22)))
    assert lease.ended == []
    assert lease.reported == (LEASE_ID, 3600)


def test_the_lease_ends_before_a_job_starts(leased, client, order, monkeypatch) -> None:
    monkeypatch.setattr(leased, "_start_job", lambda _job: order.append("job"))
    response = replace(_response(_job("read", {"path": "Open/a.txt"})), end_lease=EndLease(None))
    _run(leased, client, response)
    assert order == ["recheck", "end", "job"]


# --- 帳號標記（ADR-0353 PR 3c-2） ---

MARK = "a" * 64


def _marked(mark: str = MARK, **changes: Any) -> PollResponse:
    return replace(_response(), account=mark, **changes)


@pytest.fixture
def opened(service, client, clock, tmp_path: Path) -> LeaseBook:
    """真的租約接真的 service（主視窗也是經 ``connect_lease``），連上過一次，開好租約。"""
    book = connect_lease(service, tmp_path / "lease.json", wall=lambda: 1.8e9, mono=clock)
    with pytest.raises(Refused) as caught:
        book.prepare()
    assert caught.value.code == LEASE_NO_CONTACT
    _run(service, client, _marked())
    book.start_lease(book.prepare())
    return book


def test_the_next_poll_reports_the_real_lease(opened, service, client) -> None:
    _run(service, client, _marked())
    assert client.leases[-1] == opened.report()
    assert client.leases[-1] is not None


def test_a_changed_mark_ends_the_real_lease(opened, service, client) -> None:
    _run(service, client, _marked("b" * 64))
    assert opened.status() is None
    assert [event.kind for event in opened.take_events()] == [REASON_ACCOUNT]


def test_a_new_pairing_ends_the_real_lease(opened, service) -> None:
    other = _Client()
    other.fingerprint = "another"
    service.replace_client(other)
    assert opened.status() is None


def test_the_real_lease_watches_the_pairing_itself(opened, client) -> None:
    """不只靠換配對時的通知：指紋不同就結束。"""
    client.fingerprint = "another"
    assert opened.status() is None
    assert [event.kind for event in opened.take_events()] == [REASON_PAIRING]


def test_the_real_lease_comes_back_after_a_restart(opened, service, clock, tmp_path: Path) -> None:
    again = connect_lease(service, tmp_path / "lease.json", wall=lambda: 1.8e9, mono=clock)
    assert again.report() == opened.report()
    assert again.report() is not None


def test_an_exposed_helper_pauses_the_real_lease(opened, service, book, monkeypatch) -> None:
    monkeypatch.setattr(book, "helper_is_exposed", lambda: True)
    assert opened.status().paused == (LEASE_EXPOSED,)
    assert opened.report() is None


def test_unknown_mounts_pause_the_real_lease(opened, book, monkeypatch) -> None:
    monkeypatch.setattr(book, "mounts_known", lambda: False)
    assert opened.status().paused == (LEASE_NO_CONTACT,)


# --- 可以跑到什麼時候：「Touka 的消息」那一格（ADR-0353 PR 4c-1） ---


def _may_run(service: HelperService) -> bool:
    return service.until.contact.look().allowed


def test_a_fresh_mark_lets_programs_run_for_ten_minutes(service, client, clock) -> None:
    assert not _may_run(service)
    _run(service, client, _marked())
    clock.now += CONTACT_LIMIT_SECONDS - 1
    assert _may_run(service)
    clock.now += 1
    assert not _may_run(service), "沒有人再來問，時間到了照樣停"


@pytest.mark.parametrize("account", [None, ACCOUNT_UNKNOWN, ACCOUNT_BLOCKED])
def test_a_reply_without_a_usable_mark_stops_programs(service, client, account) -> None:
    _run(service, client, _marked())
    _run(service, client, replace(_response(), account=account))
    assert not _may_run(service)
    _run(service, client, _marked())
    assert _may_run(service)
    assert service.until.contact.look().stops == 1


@pytest.mark.parametrize("account", [None, ACCOUNT_BLOCKED])
def test_an_old_touka_or_a_blocked_account_stops_what_is_running(service, client, account) -> None:
    _run(service, client, _marked())
    _run(service, client, replace(_response(), account=account))
    assert not service.until.contact.look().going


def test_what_is_running_waits_two_minutes_for_the_account(service, client, clock) -> None:
    """Touka 剛重開、正在還原備份：說暫時讀不到帳號。"""
    _run(service, client, _marked())
    before = service.until.contact.look()
    for _ in range(3):
        _run(service, client, replace(_response(), account=ACCOUNT_UNKNOWN))
        assert service.until.contact.look().going
        clock.now += HOLD_SECONDS / 3
    assert not service.until.contact.look().going
    _run(service, client, _marked())
    assert service.until.contact.look().cuts == before.cuts + 1


@pytest.mark.parametrize("how", ["old", "turned away", "exposed"])
def test_something_worse_after_an_unread_account_stops_at_once(
    service, client, book, monkeypatch, how: str
) -> None:
    _run(service, client, _marked())
    _run(service, client, replace(_response(), account=ACCOUNT_UNKNOWN))
    if how == "old":
        _run(service, client, _response())
    elif how == "turned away":
        _run(service, client, LeaseNotAccepted())
    else:
        monkeypatch.setattr(book, "helper_is_exposed", lambda: True)
        _run(service, client, replace(_response(), account=ACCOUNT_UNKNOWN))
    assert not service.until.contact.look().going


@pytest.mark.parametrize("account", [None, ACCOUNT_UNKNOWN, ACCOUNT_BLOCKED])
def test_an_unusable_mark_stops_programs_first(
    service, client, opened, monkeypatch, account
) -> None:
    """處理回覆的途中要等寫檔，也可能先出錯：停要在那之前。"""
    _run(service, client, _marked())
    seen: list[bool] = []
    monkeypatch.setattr(opened, "recheck", lambda: seen.append(_may_run(service)))
    _run(service, client, replace(_response(), account=account))
    assert seen == [False]


@pytest.mark.parametrize("error", [AuthLost(), LeaseNotAccepted()])
def test_being_turned_away_stops_programs_at_once(service, client, error) -> None:
    _run(service, client, _marked())
    _run(service, client, error)
    assert not _may_run(service)


@pytest.mark.parametrize(
    "error", [ConnectionLost(), NotTouka(), HelloRefused("unpaired"), ToukaOlder()]
)
def test_what_anyone_on_this_computer_can_fake_does_not(service, client, clock, error) -> None:
    """連不上、或還沒確認對方是誰：照 10 分鐘規則，不讓佔住埠的程式一下子就停掉全部。"""
    _run(service, client, _marked())
    _run(service, client, error)
    assert _may_run(service)
    clock.now += CONTACT_LIMIT_SECONDS
    assert not _may_run(service)


def test_an_exposed_helper_stays_stopped_at_every_poll(service, client, book, monkeypatch) -> None:
    """標記照常收到，也不能在中間放行一下。"""
    _run(service, client, _marked())
    monkeypatch.setattr(book, "helper_is_exposed", lambda: True)
    allowed: list[float] = []
    _run(service, client, _marked())
    monkeypatch.setattr(service.until.contact, "allow_for", allowed.append)
    _run(service, client, _marked())
    assert allowed == []
    assert not _may_run(service)


def test_a_new_pairing_stops_programs_and_a_new_port_does_not(opened, service, client) -> None:
    _run(service, client, _marked())
    same = _Client()
    service.replace_client(same)
    assert _may_run(service)
    other = _Client()
    other.fingerprint = "another"
    service.replace_client(other)
    assert not _may_run(service)


def test_the_last_reply_of_the_old_pairing_does_not_let_programs_run(
    opened, service, client, monkeypatch
) -> None:
    """換配對換到一半，另一個執行緒剛收完舊配對的回覆。"""
    _run(service, client, _marked())
    contact, old = service.until.contact, service.pairing_fingerprint()
    really_stop = contact.stop

    def stop_then_a_late_reply() -> None:
        really_stop()
        if service.pairing_fingerprint() == old:
            contact.allow_for(600)

    monkeypatch.setattr(contact, "stop", stop_then_a_late_reply)
    other = _Client()
    other.fingerprint = "another"
    service.replace_client(other)
    assert not _may_run(service)


def test_a_pairing_that_changes_while_a_reply_is_handled_does_not_count(
    opened, service, client, monkeypatch
) -> None:
    """回覆收到一半換了配對：舊配對的標記不能放行新的。"""
    other = _Client()
    other.fingerprint = "another"
    monkeypatch.setattr(opened, "recheck", lambda: service.replace_client(other))
    _run(service, client, _marked())
    assert not _may_run(service)


def test_new_mount_roots_reach_the_folder_check_before_anything_is_allowed(
    service, client, book, monkeypatch
) -> None:
    """同一個回覆換了掛載位置：Touka 資料夾那一格先跟著變，才輪到放行。"""
    order: list[object] = []
    monkeypatch.setattr(
        service, "_folder_problem", lambda: order.append(book.mount_roots()) or None
    )
    monkeypatch.setattr(service.until.contact, "allow_for", lambda _s: order.append("allow"))
    _run(service, client, _marked(host_mount_roots=("E:\\new",)))
    assert order == [("E:\\new",), "allow"]


def test_every_reason_for_a_pause_is_shown(opened, service, client, monkeypatch) -> None:
    """兩件事同時發生時兩個都要看得到，不讓一個蓋掉另一個。"""
    monkeypatch.setattr(service, "_folder_problem", lambda: FOLDER_OPEN)
    _run(service, client, _marked(ACCOUNT_UNKNOWN))
    status = opened.status()
    assert status.paused == (FOLDER_OPEN, LEASE_ACCOUNT_UNREAD)
    text = lease_status_text(status)
    assert refusal_text(FOLDER_OPEN) in text
    assert refusal_text(LEASE_ACCOUNT_UNREAD) in text


def test_an_open_touka_folder_pauses_the_real_lease(opened, service, monkeypatch) -> None:
    before = opened.report()
    monkeypatch.setattr(service, "_folder_problem", lambda: FOLDER_OPEN)
    assert opened.status().paused == (FOLDER_OPEN,)
    assert opened.report() is None
    # 收緊之後自動恢復，是同一張租約
    monkeypatch.setattr(service, "_folder_problem", lambda: None)
    assert opened.report() == before


def test_touka_ends_the_real_lease_while_it_is_paused(opened, service, client) -> None:
    lease_id, _seconds = opened.report()
    _run(service, client, _marked("unknown", end_lease=EndLease(lease_id=lease_id)))
    assert opened.status() is None
    assert [event.kind for event in opened.take_events()] == [REASON_TOUKA]


def _account(service: HelperService) -> str | None:
    """帳號標記；暫時不知道時回原因代碼。"""
    try:
        return service.account()
    except AccountUnknown as exc:
        return exc.code


def _saying(account: str | None) -> PollResponse:
    return replace(_response(), account=account)


def test_before_the_first_reply_the_account_is_unknown(leased) -> None:
    assert _account(leased) == LEASE_NO_CONTACT


def test_the_mark_is_kept_and_checked_before_anything_else(
    leased, client, order, monkeypatch
) -> None:
    """同一個回覆帶著變了的標記與一件工作：先讓租約重看一次，再處理工作。"""
    seen: list[str | None] = []
    monkeypatch.setattr(leased, "_start_job", lambda _job: seen.append(_account(leased)))
    _run(leased, client, replace(_response(_job("read", {"path": "Open/a.txt"})), account=MARK))
    assert order == ["recheck"]
    assert seen == [MARK]


def test_a_blocked_account_is_none(leased, client) -> None:
    _run(leased, client, _saying("blocked"))
    assert leased.account() is None


@pytest.mark.parametrize(
    ("account", "why"), [("unknown", LEASE_ACCOUNT_UNREAD), (None, LEASE_TOUKA_OLD)]
)
def test_a_reply_without_a_mark_forgets_the_old_one(leased, client, account, why) -> None:
    _run(leased, client, _saying(MARK))
    _run(leased, client, _saying(account))
    assert _account(leased) == why


def test_the_mark_runs_out_after_ten_minutes(leased, client, clock) -> None:
    """偷到登入的人先解除配對，小幫手就收不到收回的通知：超過 10 分鐘要暫停（對抗式 DEV-A）。"""
    assert CONTACT_LIMIT_SECONDS == 600
    _run(leased, client, _saying(MARK))
    clock.now += CONTACT_LIMIT_SECONDS
    assert _account(leased) == MARK
    clock.now += 1
    assert _account(leased) == LEASE_NO_CONTACT
    _run(leased, client, _saying(MARK))
    assert _account(leased) == MARK


@pytest.mark.parametrize(
    "failure",
    [
        ConnectionLost(),
        AuthLost(),
        HelloRefused("unpaired"),
        HelloRefused("pairing_changed"),
        NotTouka(),
        ToukaOlder(),
        ProtocolMismatch(),
        ProtocolError(),
        RuntimeError(),
    ],
)
def test_no_failed_poll_winds_the_ten_minutes_back(leased, client, clock, failure) -> None:
    _run(leased, client, _saying(MARK))
    clock.now += CONTACT_LIMIT_SECONDS - 1
    _run(leased, client, failure)
    clock.now += 2
    assert _account(leased) == LEASE_NO_CONTACT


def test_a_lease_touka_does_not_take_is_not_reported_again(leased, client, lease, clock) -> None:
    """退回舊的 Touka 映像：它不收 7 天的租約（422）。標記清掉，下一次就不帶租約、恢復連線。"""
    _run(leased, client, _saying(MARK))
    _run(leased, client, LeaseNotAccepted())
    assert leased.state == "offline"
    assert _account(leased) == LEASE_TOUKA_OLD


def test_a_late_reply_from_the_old_pairing_is_ignored(
    leased, client, order, book, monkeypatch
) -> None:
    """等回覆的時候換了配對：舊回覆裡的標記、掛載位置與工作都不處理（對抗式 DEV-A）。"""
    started: list[Job] = []
    monkeypatch.setattr(leased, "_start_job", started.append)
    late = replace(
        _response(_job("read", {"path": "Open/a.txt"}), mounts=("D:/Open",)), account=MARK
    )

    def swapped(*, lease: tuple[str, int] | None) -> PollResponse:
        leased.replace_client(_Client(fingerprint="fp-2"))
        return late

    monkeypatch.setattr(client, "poll", swapped)
    leased.poll_once()
    assert started == []
    assert order == []
    assert not book.mounts_known()
    assert _account(leased) == LEASE_NO_CONTACT
    assert leased.state == "starting"


def test_changing_only_the_port_keeps_the_reply(leased, client, monkeypatch) -> None:
    def moved(*, lease: tuple[str, int] | None) -> PollResponse:
        leased.replace_client(_Client(fingerprint=client.fingerprint))
        return _saying(MARK)

    monkeypatch.setattr(client, "poll", moved)
    leased.poll_once()
    assert _account(leased) == MARK


def test_a_new_pairing_forgets_the_mark(leased, client) -> None:
    _run(leased, client, _saying(MARK))
    leased.replace_client(_Client(fingerprint="fp-2"))
    assert _account(leased) == LEASE_NO_CONTACT


def test_the_pairing_fingerprint_comes_from_the_client(leased, client) -> None:
    assert leased.pairing_fingerprint() == client.fingerprint
    leased.replace_client(None)
    assert leased.pairing_fingerprint() is None


def test_a_new_token_or_key_ends_the_lease(leased, lease) -> None:
    leased.replace_client(_Client(fingerprint="fp-2"))
    assert lease.pairing_changes == 1


def test_unpairing_ends_the_lease(leased, lease) -> None:
    leased.replace_client(None)
    assert lease.pairing_changes == 1


def test_only_changing_the_port_keeps_the_lease(leased, lease, client) -> None:
    leased.replace_client(_Client(fingerprint=client.fingerprint))
    assert lease.pairing_changes == 0


def test_pairing_for_the_first_time_keeps_the_lease(leased, lease) -> None:
    leased.replace_client(None)
    lease.pairing_changes = 0
    leased.replace_client(_Client())
    assert lease.pairing_changes == 0


# --- 沒有工作時，兩次 poll 之間至少隔 1 秒（ADR-0353 PR 3c-1） ---


class _Stop(threading.Event):
    """記下 run 等了多久；等夠次數就停。"""

    def __init__(self, waits: int) -> None:
        super().__init__()
        self.waited: list[float] = []
        self._waits = waits

    def wait(self, timeout: float | None = None) -> bool:
        self.waited.append(0.0 if timeout is None else timeout)
        if len(self.waited) >= self._waits:
            self.set()
        return self.is_set()


def test_an_empty_reply_waits_a_second(service, client) -> None:
    client.responses.append(_response())
    stop = _Stop(1)
    service.run(stop)
    assert stop.waited == [MIN_POLL_INTERVAL_SECONDS]


def test_only_cancels_or_an_end_still_waits(service, client) -> None:
    client.responses.append(_response(cancelled=("x1",)))
    client.responses.append(replace(_response(), end_lease=EndLease(None)))
    stop = _Stop(2)
    service.run(stop)
    assert stop.waited == [MIN_POLL_INTERVAL_SECONDS] * 2


def test_a_reply_with_a_job_polls_again_right_away(service, client, monkeypatch) -> None:
    monkeypatch.setattr(service, "_start_job", lambda _job: None)
    client.responses.append(_response(_job("read", {"path": "Open/a.txt"})))
    client.responses.append(_response())
    stop = _Stop(1)
    service.run(stop)
    assert len(client.leases) == 2
    assert stop.waited == [MIN_POLL_INTERVAL_SECONDS]


def test_a_slow_poll_does_not_wait_again(service, client, clock) -> None:
    stop = _Stop(1)

    def slow(*, lease: tuple[str, int] | None) -> PollResponse:
        clock.now += 2.0
        client.leases.append(lease)
        if len(client.leases) >= 3:
            stop.set()
        return _response()

    client.poll = slow  # type: ignore[method-assign]
    service.run(stop)
    assert stop.waited == []
    assert len(client.leases) == 3


def test_a_failed_poll_waits_the_retry_time(service, client) -> None:
    client.responses.append(ConnectionLost())
    stop = _Stop(1)
    service.run(stop)
    assert stop.waited == [RETRY_SECONDS]


def test_a_pairing_without_a_key_asks_for_a_new_one(service) -> None:
    service.replace_client(None, needs_new_pairing=True)
    assert service.state == "needs_new_pairing"
    assert service.poll_once() is False


def test_replacing_the_client_resets_state(service, client) -> None:
    _run(service, client, AuthLost())
    replacement = _Client(responses=[_response()])
    service.replace_client(replacement)
    assert service.state == "starting"
    service.poll_once()
    assert service.state == "online"


def test_without_a_client_nothing_polls(service) -> None:
    service.replace_client(None)
    assert service.state == "unpaired"
    assert service.poll_once() is False


# --- 出錯時要照實說 ---


def test_a_list_that_failed_is_not_called_finished(
    service, client, gate, fs, clock, monkeypatch
) -> None:
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])

    def boom(_plan: Any, _limits: Any, **_kwargs: Any) -> dict[str, Any]:
        raise OSError(28, "disk full")

    monkeypatch.setattr(service._operations, "apply", boom)
    _approve(service, gate, clock)
    assert service.notice == "apply_failed"
    assert service.last_report is None
    assert client.results[0][1]["code"] == "io_error"
    assert service.running is False


def test_an_unexpected_failure_is_reported_and_clears_the_batch(
    service, client, gate, fs, clock, monkeypatch
) -> None:
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])

    def boom(_plan: Any, _limits: Any, **_kwargs: Any) -> dict[str, Any]:
        raise KeyError("D:\\secret")

    monkeypatch.setattr(service._operations, "apply", boom)
    _approve(service, gate, clock)
    payload = client.results[0][1]
    assert (payload["status"], payload["code"]) == ("error", "internal")
    assert "secret" not in payload["message"]
    assert service.notice == "apply_failed"
    assert service.running is False


def test_a_confirm_that_blows_up_touches_nothing(
    service, client, gate, fs, trash, clock, monkeypatch
) -> None:
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])

    def boom(_job_id: str) -> bool:
        raise RuntimeError("boom")

    monkeypatch.setattr(client, "confirm", boom)
    _approve(service, gate, clock)
    assert trash.sent == []
    assert service.notice == "apply_failed"
    assert service.running is False


def test_an_old_report_is_cleared_when_a_new_list_starts(service, client, gate, fs, clock) -> None:
    fs.add_file("D:\\Open\\a.txt")
    fs.add_file("D:\\Open\\b.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])
    _approve(service, gate, clock)
    assert service.last_report is not None
    client.confirm_answer = False
    _propose(service, client, [{"op": "delete", "path": "Open/b.txt"}], "j2")
    _approve(service, gate, clock, "j2")
    assert service.last_report is None


def test_polling_survives_an_unexpected_error(service, client) -> None:
    _run(service, client, RuntimeError("boom"))
    assert service.state == "offline"
    _run(service, client, _response())
    assert service.state == "online"


def test_losing_the_pairing_closes_the_window(service, client, gate, fs) -> None:
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])
    _run(service, client, AuthLost())
    assert gate.current is None
    assert service.state == "unpaired"


def test_losing_the_pairing_stops_a_running_batch(service, client, gate, fs, trash, clock) -> None:
    for name in "ab":
        fs.add_file(f"D:\\Open\\{name}.txt")
    _propose(service, client, [{"op": "delete", "path": f"Open/{n}.txt"} for n in "ab"])
    original_send = trash.send

    def send(path: str) -> str:
        outcome = original_send(path)
        _run(service, client, AuthLost())
        return outcome

    trash.send = send
    _approve(service, gate, clock)
    assert [i["status"] for i in client.results[0][1]["data"]["items"]] == ["done", "not_done"]


def test_job_threads_are_capped(client, fs, book, trash, clock, gate, tmp_path) -> None:
    started: list[Any] = []
    operations = Operations(
        fs=fs, grants=book, trash=trash, clock=clock, journal_dir=tmp_path / "capped"
    )
    service = HelperService(
        client=client,
        operations=operations,
        gate=gate,
        grants=book,
        clock=clock,
        spawn=started.append,
        folder_problem=lambda: None,
    )
    for number in range(MAX_JOB_THREADS):
        _run(service, client, _response(_job("list", {}, f"j{number}")))
    assert len(started) == MAX_JOB_THREADS
    _run(service, client, _response(_job("list", {}, "extra")))
    assert len(started) == MAX_JOB_THREADS
    assert client.results[-1][0] == "extra"
    assert client.results[-1][1]["code"] == "helper_busy"
    started.pop(0)()
    _run(service, client, _response(_job("list", {}, "next")))
    assert len(started) == MAX_JOB_THREADS


# --- 關視窗 ---


def test_closing_is_refused_while_a_list_is_waiting(service, client, gate, fs) -> None:
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])
    assert service.request_close() == "blocked"
    assert gate.current is not None


def test_closing_during_a_batch_stops_it_first(service, client, gate, fs, trash, clock) -> None:
    for name in "ab":
        fs.add_file(f"D:\\Open\\{name}.txt")
    _propose(service, client, [{"op": "delete", "path": f"Open/{n}.txt"} for n in "ab"])
    original_send = trash.send
    answers: list[str] = []

    def send(path: str) -> str:
        outcome = original_send(path)
        answers.append(service.request_close())
        return outcome

    trash.send = send
    _approve(service, gate, clock)
    assert answers == ["wait"]
    assert [i["status"] for i in client.results[0][1]["data"]["items"]] == ["done", "not_done"]


def test_closing_when_idle_is_immediate(service) -> None:
    assert service.request_close() == "now"


def test_close_blocked_only_while_a_list_is_waiting(service, client, gate, fs) -> None:
    assert service.close_blocked() is False
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])
    assert service.close_blocked() is True


def test_asking_whether_close_is_blocked_does_not_stop_a_batch(
    service, client, gate, fs, trash, clock
) -> None:
    for name in "ab":
        fs.add_file(f"D:\\Open\\{name}.txt")
    _propose(service, client, [{"op": "delete", "path": f"Open/{n}.txt"} for n in "ab"])
    original_send = trash.send
    answers: list[bool] = []

    def send(path: str) -> str:
        outcome = original_send(path)
        answers.append(service.close_blocked())
        return outcome

    trash.send = send
    _approve(service, gate, clock)
    assert answers == [False, False]
    assert [i["status"] for i in client.results[0][1]["data"]["items"]] == ["done", "done"]


# --- 沒有全部做完，不能說做完了 ---


def test_a_fully_done_list_is_finished(service, client, gate, fs, clock) -> None:
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])
    _approve(service, gate, clock)
    assert service.notice == "finished"


def test_a_stopped_list_is_not_called_finished(service, client, gate, fs, trash, clock) -> None:
    for name in "ab":
        fs.add_file(f"D:\\Open\\{name}.txt")
    _propose(service, client, [{"op": "delete", "path": f"Open/{n}.txt"} for n in "ab"])
    original_send = trash.send

    def send(path: str) -> str:
        outcome = original_send(path)
        service.stop_running()
        return outcome

    trash.send = send
    _approve(service, gate, clock)
    assert service.notice == "partly_done"


def test_a_list_with_an_incomplete_record_is_not_called_finished(
    service, client, gate, fs, clock, monkeypatch
) -> None:
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])

    def incomplete(_plan: Any, _limits: Any, **_kwargs: Any) -> dict[str, Any]:
        return {
            "batch": "b",
            "items": [{"path": "Open/a.txt", "status": "done"}],
            "journal_incomplete": True,
        }

    monkeypatch.setattr(service._operations, "apply", incomplete)
    _approve(service, gate, clock)
    assert service.notice == "partly_done"


# --- 開不了執行緒 ---


def _service_with(spawn: Any, client, fs, book, trash, clock, gate, tmp_path) -> HelperService:
    operations = Operations(
        fs=fs, grants=book, trash=trash, clock=clock, journal_dir=tmp_path / "threads"
    )
    return HelperService(
        client=client,
        operations=operations,
        gate=gate,
        grants=book,
        clock=clock,
        spawn=spawn,
        folder_problem=lambda: None,
    )


def test_a_job_slot_comes_back_when_a_thread_cannot_start(
    client, fs, book, trash, clock, gate, tmp_path
) -> None:
    def no_threads(_work: Any) -> None:
        raise RuntimeError

    service = _service_with(no_threads, client, fs, book, trash, clock, gate, tmp_path)
    for number in range(MAX_JOB_THREADS + 1):
        _run(service, client, _response(_job("list", {}, f"j{number}")))
    assert client.results == []


def test_a_batch_that_cannot_start_does_not_jam_the_helper(
    client, fs, book, trash, clock, gate, tmp_path
) -> None:
    started: list[bool] = []

    def spawn(work: Any) -> None:
        if started:
            raise RuntimeError
        started.append(True)
        work()

    service = _service_with(spawn, client, fs, book, trash, clock, gate, tmp_path)
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])
    pending = gate.current
    assert pending is not None
    clock.now += APPROVE_DELAY_SECONDS
    with pytest.raises(Refused) as caught:
        service.approve("j1", pending.plan.digest)
    assert caught.value.code == "busy"
    assert service.running is False


def test_cooldown_message_does_not_say_the_user_rejected(service, client, gate, fs, clock) -> None:
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}], "j1")
    _run(service, client, _response(cancelled=("j1",)))
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}], "j2")
    assert client.results[-1][1]["code"] == "approval_cooldown"
    assert "rejected" not in client.results[-1][1]["message"]


EXPOSED_MOUNTS = ("C:\\Users\\Me",)


def _propose_args() -> dict[str, Any]:
    return {"items": [{"op": "delete", "path": "Open/a.txt"}], "reason": "r"}


def test_a_job_cancelled_before_it_starts_never_reaches_the_person(
    service: HelperService, client: _Client, fs, gate: ApprovalGate
) -> None:
    fs.add_file("D:\\Open\\a.txt")
    client.responses = [_response(cancelled=("j1",)), _response(_job("propose", _propose_args()))]
    service.poll_once()
    service.poll_once()
    assert gate.current is None


def test_a_job_cancelled_while_it_is_prepared_never_reaches_the_person(
    service: HelperService, client: _Client, fs, gate: ApprovalGate, monkeypatch
) -> None:
    fs.add_file("D:\\Open\\a.txt")
    operations = service._operations
    real = operations.plan

    def plan_then_cancel(args: dict[str, Any]) -> Any:
        result = real(args)
        service._cancel("j1")
        return result

    monkeypatch.setattr(operations, "plan", plan_then_cancel)
    client.responses = [_response(_job("propose", _propose_args()))]
    service.poll_once()
    assert gate.current is None


def test_only_recent_cancels_are_remembered(
    service: HelperService, client: _Client, fs, gate: ApprovalGate
) -> None:
    fs.add_file("D:\\Open\\a.txt")
    old = tuple(f"old{n}" for n in range(REMEMBERED_CANCELS))
    client.responses = [
        _response(cancelled=("j1", *old)),
        _response(_job("propose", _propose_args())),
    ]
    service.poll_once()
    service.poll_once()
    assert gate.current is not None


def test_helper_stops_serving_when_its_own_files_are_reachable(
    service: HelperService, client: _Client, fs, gate: ApprovalGate
) -> None:
    fs.add_file("D:\\Open\\a.txt")
    client.responses = [_response(_job("list", {"path": "Open"}), mounts=EXPOSED_MOUNTS)]
    assert service.poll_once() is True
    assert service.state == "exposed"
    assert client.results[0][1]["status"] == "refused"
    assert client.results[0][1]["code"] == "helper_exposed"


def test_exposed_helper_drops_what_is_waiting(
    service: HelperService, client: _Client, fs, gate: ApprovalGate
) -> None:
    fs.add_file("D:\\Open\\a.txt")
    client.responses = [
        _response(_job("propose", _propose_args())),
        _response(mounts=EXPOSED_MOUNTS),
    ]
    service.poll_once()
    assert gate.current is not None
    service.poll_once()
    assert gate.current is None


def _taken_away(service: HelperService, client: _Client, clock, how: str, job_id: str) -> None:
    """Touka 讓等人按的清單自己關掉，然後馬上又好了。"""
    causes = {
        "taken back": _response(cancelled=(job_id,)),
        "401": AuthLost(),
        "seen": _response(mounts=EXPOSED_MOUNTS),
    }
    _run(service, client, causes[how])
    _run(service, client, _response())
    clock.now += REJECT_COOLDOWN_SECONDS


DELETE_ONE = _propose_args()["items"]


@pytest.mark.parametrize("how", ["taken back", "401", "seen"])
def test_touka_cannot_keep_a_list_window_flashing(
    service: HelperService, client: _Client, gate: ApprovalGate, fs, clock, how: str
) -> None:
    """送了又撤不計次的話，置頂的視窗每 5 秒跳一次，也一直佔住關卡（ADR-0353 PR 4d 發現）。"""
    fs.add_file("D:\\Open\\a.txt")
    for job_id in ("j1", "j2", "j3"):
        _propose(service, client, DELETE_ONE, job_id)
        assert gate.current is not None
        _taken_away(service, client, clock, how, job_id)
    _propose(service, client, DELETE_ONE, "j4")
    assert gate.current is None
    assert client.results == [("j4", client.results[0][1])]
    assert client.results[0][1]["code"] == "asks_paused"
    service.resume_requests()
    _propose(service, client, DELETE_ONE, "j5")
    assert gate.current is not None


@pytest.mark.parametrize("how", ["reject", "nobody"])
def test_lists_a_person_had_time_for_are_not_counted(
    service: HelperService, client: _Client, gate: ApprovalGate, fs, clock, how: str
) -> None:
    """拒絕之後靈魂照著改、再送一份是平常的事。"""
    fs.add_file("D:\\Open\\a.txt")
    for job_id in ("j1", "j2", "j3", "j4"):
        _propose(service, client, DELETE_ONE, job_id)
        assert gate.current is not None
        if how == "reject":
            service.reject(job_id)
        else:
            clock.now += 540
            service.tick()
        clock.now += REJECT_COOLDOWN_SECONDS
    assert service.asks_paused_until is None


def test_approving_a_list_starts_the_count_again(
    service: HelperService, client: _Client, gate: ApprovalGate, fs, clock
) -> None:
    for round_ in ("a", "b"):
        fs.add_file("D:\\Open\\a.txt")
        for n in range(2):
            _propose(service, client, DELETE_ONE, f"{round_}{n}")
            _taken_away(service, client, clock, "taken back", f"{round_}{n}")
        _propose(service, client, DELETE_ONE, round_)
        _approve(service, gate, clock, round_)
    assert [payload["status"] for _job_id, payload in client.results] == ["ok", "ok"]


def test_a_list_window_is_not_opened_for_a_moment(
    service: HelperService, client: _Client, gate: ApprovalGate, fs
) -> None:
    """時間到不算次數，所以只給幾秒的不跳。"""
    fs.add_file("D:\\Open\\a.txt")
    job = replace(_job("propose", _propose_args()), decide_within=59.0)
    _run(service, client, _response(job))
    assert gate.current is None
    assert client.results[0][1]["code"] == "bad_request"


def test_another_pairing_does_not_get_what_an_old_job_read(
    service: HelperService, client: _Client, fs, monkeypatch
) -> None:
    """讀到一半換了配對：內容不能送給新的 Touka（ADR-0353 PR 4d 發現）。"""
    other, real = _Client(fingerprint="fp-2"), service._operations.read
    fs.add_file("D:\\Open\\a.txt", b"hi")

    def read_then_change(args: dict[str, Any]) -> Any:
        service.replace_client(other)
        return real(args)

    monkeypatch.setattr(service._operations, "read", read_then_change)
    _run(service, client, _response(_job("read", {"path": "Open/a.txt"})))
    assert (client.results, other.results) == ([], [])


@pytest.mark.parametrize("how", ["reject", "nobody", "approve"])
def test_another_pairing_hears_nothing_about_an_old_list(
    service: HelperService, client: _Client, gate: ApprovalGate, fs, trash, clock, how: str
) -> None:
    """視窗留著讓人決定，但不問、也不告訴新的 Touka；沒有人可以問，所以按了核准也不動手。"""
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, DELETE_ONE)
    other = _Client(fingerprint="fp-2")
    service.replace_client(other)
    if how == "reject":
        service.reject("j1")
    elif how == "approve":
        _approve(service, gate, clock)
    else:
        clock.now += 540
        service.tick()
    assert gate.current is None
    assert (other.confirmed, other.results, trash.sent) == ([], [], [])


def test_another_pairing_does_not_get_a_list_that_was_under_way(
    service: HelperService, client: _Client, gate: ApprovalGate, fs, trash, clock, monkeypatch
) -> None:
    """舊的 Touka 說好、動手途中換了配對：做完不告訴新的，只在這邊說沒送到。"""
    other, real = _Client(fingerprint="fp-2"), service._operations.apply

    def change_then_apply(*args: Any, **kwargs: Any) -> Any:
        service.replace_client(other)
        return real(*args, **kwargs)

    monkeypatch.setattr(service._operations, "apply", change_then_apply)
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, DELETE_ONE)
    _approve(service, gate, clock)
    assert (client.confirmed, len(trash.sent)) == (["j1"], 1)
    assert (client.results, other.results) == ([], [])
    assert service.notice == service_module.NOTICE_NOT_DELIVERED


def test_another_port_of_the_same_pairing_still_gets_the_answer(
    service: HelperService, client: _Client, gate: ApprovalGate, fs, clock
) -> None:
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, DELETE_ONE)
    moved = _Client(fingerprint=client.fingerprint)
    service.replace_client(moved)
    _approve(service, gate, clock)
    assert [payload["status"] for _job_id, payload in moved.results] == ["ok"]


def test_who_sent_a_job_is_forgotten_once_answered(
    service: HelperService, client: _Client, gate: ApprovalGate, fs, monkeypatch
) -> None:
    """回過的忘掉；沒有回的（撤回）只留最近的幾件，不會一直長。"""
    monkeypatch.setattr(service_module, "REMEMBERED_JOBS", 3)
    _run(service, client, _response(_job("list", {"path": "Open"})))
    assert service._senders == {}
    for n in range(5):
        service._remember_sender(f"j{n}", "fp-1")
    assert list(service._senders) == ["j2", "j3", "j4"]


def test_helper_serves_again_once_the_mount_is_gone(
    service: HelperService, client: _Client
) -> None:
    client.responses = [_response(mounts=EXPOSED_MOUNTS), _response()]
    service.poll_once()
    assert service.state == "exposed"
    service.poll_once()
    assert service.state == "online"


def test_a_failed_list_is_reported_as_failed_even_if_the_result_is_lost(
    service, client, gate, fs, clock, monkeypatch
) -> None:
    fs.add_file("D:\\Open\\a.txt")
    _propose(service, client, [{"op": "delete", "path": "Open/a.txt"}])
    client.deliver_answer = False

    def boom(_plan: Any, _limits: Any, **_kwargs: Any) -> dict[str, Any]:
        raise OSError(28, "disk full")

    monkeypatch.setattr(service._operations, "apply", boom)
    _approve(service, gate, clock)
    assert service.notice == "apply_failed"


def test_a_picture_too_large_does_not_ask_the_soul_to_shrink_it() -> None:
    """只能看的資料夾裡靈魂存不了檔：先說請使用者做，能跑程式的才自己來（ADR-0399）。"""
    said = service_module._MODEL_MESSAGES["read_too_large"]
    assert said.index("ask the user for a smaller copy") < said.index("or make one with a program")
    assert "if that folder can run programs" in said
