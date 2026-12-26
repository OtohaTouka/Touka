"""跑程式的工作（ADR-0353 PR 4c-1、4c-2）：照順序核對，對了才交給 ``Runs``；停止與輸出。"""

from __future__ import annotations

import base64
import threading
import time
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

import pytest
from touka_local import run_jobs
from touka_local.approval import (
    APPROVE_DELAY_SECONDS,
    MAX_DECISION_SECONDS,
    REJECT_COOLDOWN_SECONDS,
    ApprovalGate,
)
from touka_local.cage_folder import new_cage_name
from touka_local.cages import Cage
from touka_local.connection import AuthLost, ConnectionLost, NotTouka
from touka_local.errors import Refused
from touka_local.exec_records import ExecRecords
from touka_local.executable_scan import ScanResult
from touka_local.grants import Environment, GrantBook
from touka_local.lease import REASON_STOPPED
from touka_local.operations import Operations
from touka_local.protocol import (
    ACTIONS,
    PROTOCOL_VERSION,
    RUN_ACTIONS,
    RUN_OFFLINE,
    RUN_REPORT_FIELDS,
    ProtocolError,
    parse_poll_response,
)
from touka_local.revoke import CHANGE_NO_NETWORK
from touka_local.run_jobs import START_SECONDS, RunJobs
from touka_local.run_report import OLD_TOUKA_SECONDS, RUN_REPORT_SECONDS
from touka_local.run_request import (
    MAX_ASKED_CHARS,
    MAX_ASKED_LINES,
    MIN_ASK_SECONDS,
    WHY_SWITCH,
    WHY_TOUKA,
    RunRequest,
)
from touka_local.run_until import HOLD_SECONDS, RunUntil
from touka_local.runs import Approved, Output, Running, Unclean
from touka_local.service import (
    CLOSE_BLOCKED,
    CLOSE_NOW,
    CLOSE_WAIT,
    CONTACT_LIMIT_SECONDS,
    MAX_JOB_THREADS,
    RUN_ASKING,
    RUN_NOT_TOLD,
    RUN_STARTED,
    STATE_ONLINE,
    HelperService,
    connect_lease,
)
from touka_local.signing import args_digest, sign_decision, sign_run
from touka_local.touka_folder import FOLDER_OPEN, FOLDER_UNREADABLE, FolderWatch, Verdict

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from touka_local.protocol import PollResponse
    from touka_local.run_until import RunWindow

KEY = bytes(range(32))
MARK = "a" * 64
ARGS = {
    "command": r".\python.exe main.py",
    "input": "",
    "folder": "ComfyUI",
    "path": "D:\\ComfyUI",
    "subfolder": "",
    "lease": "L" * 22,
    "account": MARK,
    "soul": "soul",
    "conversation": "c-1",
    "reasons": "",
}


def _reply(
    action: str, args: dict[str, Any], decision: object = None, job_id: str = "job-1"
) -> dict[str, Any]:
    """Touka 回 poll 的原始內容，經真的解析。帳號標記每次都帶。"""
    return {
        "job": {
            "id": job_id,
            "action": action,
            "args": args,
            "requester": "soul",
            "decide_within": 540.0,
            "decision": decision,
        },
        "cancelled": [],
        "host_mount_roots": [],
        "end_lease": None,
        "account": MARK,
    }


def _run(
    by: str = "auto_review",
    nonce: str = "n" * 22,
    key: bytes = KEY,
    job_id: str = "job-1",
    **changes: str,
) -> dict[str, Any]:
    """Touka 蓋好章的 ``run``。``changes`` 改 ``args``，章跟著重蓋。"""
    args = {**ARGS, **changes}
    digest = args_digest(args)
    stamp = sign_run(key, job_id=job_id, nonce=nonce, digest=digest, decided_by=by)
    decision = {"nonce": nonce, "digest": digest, "decided_by": by, "signature": stamp}
    return _reply("run", args, decision, job_id)


@dataclass
class _Client:
    results: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    replies: list[PollResponse] = field(default_factory=list)
    confirmed: list[str] = field(default_factory=list)
    # 向 Touka 確認 ``run``：問過哪些、怎麼回
    asked: list[tuple[str, str]] = field(default_factory=list)
    touka_says: Callable[[], bool] = lambda: True
    fingerprint: str = "fp-1"
    # 回報結果時連線出錯
    lost: bool = False
    # 租約與程式的回報（ADR-0353 PR 7a）：收到的，與怎麼回
    told: list[dict[str, Any]] = field(default_factory=list)
    says: Callable[[], int] = lambda: 200
    folders: list[dict[str, Any]] = field(default_factory=list)

    def pairing_fingerprint(self) -> str:
        return self.fingerprint

    def poll(self, *, lease: tuple[str, int] | None) -> PollResponse:
        return self.replies.pop(0)

    def confirm(self, job_id: str) -> bool:
        self.confirmed.append(job_id)
        return True

    def confirm_run(self, job_id: str, nonce: str) -> bool:
        self.asked.append((job_id, nonce))
        return self.touka_says()

    def result(self, job_id: str, payload: dict[str, Any]) -> bool:
        if self.lost:
            raise ProtocolError
        self.results.append((job_id, payload))
        return True

    def report_folders(self, payload: dict[str, Any]) -> bool:
        self.folders.append(payload)
        return True

    def report_network(self, _payload: dict[str, Any]) -> int:
        return 200

    def report_runs(self, payload: dict[str, Any]) -> int:
        self.told.append(payload)
        return self.says()


class _Runs:
    """假的 ``Runs``：記下交給它什麼。真的在 test_local_helper_runs.py。"""

    def __init__(self) -> None:
        self.stops = 0
        self.started: list[Approved] = []
        self.stopped: list[tuple[str, str, str]] = []
        # 之前就因為這個原因要停、還沒停完
        self.stopped_before = ""
        self.full: str | None = None
        # 問過哪些位置能不能跑
        self.places: list[str] = []
        self.left = 0
        # 建立程式的那段時間裡發生的事
        self.during: Callable[[], object] = lambda: None
        # 每個配對各有哪些正在跑、跑完的
        self.programs: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {}

    def check_room(self, place: str) -> None:
        self.places.append(place)
        self.check_new()

    def check_new(self) -> None:
        if self.full is not None:
            raise Refused(self.full)

    def told_to(self, pairing: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        return self.programs.get(pairing, ([], []))

    def start(self, approved: Approved, last_look: Callable[[], None]) -> str:
        self.during()
        last_look()
        self.started.append(approved)
        return "run-1"

    def stop_all(self) -> None:
        self.stops += 1

    def window_alive(self) -> None:
        self.alive = True

    def stop_one(self, *, run: str = "", job: str = "", why: str = "stopped") -> str | None:
        self.stopped.append((run, job, why))
        return (self.stopped_before or why) if run == "run-1" else None

    def count(self) -> int:
        return self.left

    def at_rest(self) -> bool:
        return self.left == 0

    def running(self) -> list[Running]:
        return [Running("run-1", "python main.py", "D:\\ComfyUI", 1, stopping=False)]

    def unclean(self) -> list[Unclean]:
        return [Unclean("gone", ("evil.exe（7）",))]

    def output(self, run: str, start: int, lease: str) -> Output:
        assert run == "run-1"
        return Output(
            f"{lease[:0]}中文".encode()[start:], running=False, code=3, why="ended", cut=True
        )


class _Helper:
    """真的 service 接假的連線。"""

    def __init__(self, fs, trash, clock, tmp_path: Path) -> None:
        self.client = _Client()
        self.clock = clock
        self.mounts = ("E:\\data",)
        self.folder_verdict = Verdict(None)
        self.looking: Callable[[], None] = lambda: None
        self.cage_ready = True
        self.made = 0
        self.pairing_key: bytes | None = KEY
        self.following = True
        self.away = False
        self.no_threads = False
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
        records = ExecRecords(tmp_path / "exec")
        until = RunUntil(mono=clock, wall=self._wall)
        self.runs = _Runs()
        self.grants = GrantBook(
            tmp_path / "g.json",
            fs=fs,
            env=env,
            drive_type=lambda _a: "fixed",
            clock=clock,
            exec_locations=lambda _path, _also: None,
            exec_records=records,
            cage_ready=lambda _cage: self.cage_ready,
            running=until.cages,
        )
        self.grants.set_mount_roots(self.mounts)
        for path in (ARGS["path"], "D:\\Photos"):
            fs.add_dir(path)
        for place in ("", r"\custom", r"\custom_nodes\my node"):
            fs.add_file(ARGS["path"] + place + r"\python.exe", b"x")
        self.grants.add("D:\\Photos", writable=True)
        # 開放成可以跑程式：名單這一半做的事（籠子那一半在 test_local_helper_cage.py）
        scan = ScanResult(ARGS["path"], clock.now, 1, (), (), (), ())
        cage = Cage(new_cage_name(), ARGS["path"], 1, 1)
        self.grants.begin_executable(cage, scan, None)
        records.save_baseline(scan.path, {})
        self.grants.finish_executable(cage.name, None, online=True)
        self.watch = FolderWatch(
            look=self._look,
            mounts=self.grants.mount_roots,
            clock=clock,
            spawn=lambda work: work(),
            until=until.folder,
        )
        self.service = HelperService(
            client=self.client,
            operations=Operations(
                fs=fs, grants=self.grants, trash=trash, clock=clock, journal_dir=tmp_path / "j"
            ),
            gate=ApprovalGate(clock=clock),
            grants=self.grants,
            clock=clock,
            spawn=self._spawn,
            folder_problem=self.watch.problem,
            folder_now=self.watch.look_for_a_job,
            decision_key=lambda: self.pairing_key,
            following=lambda: self.following,
            away=lambda: self.away,
            until=until,
            runs=self.runs,  # type: ignore[arg-type]
        )
        self.lease = connect_lease(
            self.service, tmp_path / "lease.json", wall=self._wall, mono=clock
        )
        # 連上過一次、看過 Touka 資料夾，人開了租約
        self.poll()
        self.watch.tick()
        self.start_lease()

    def _spawn(self, work: Callable[[], None]) -> None:
        if self.no_threads:
            raise RuntimeError
        work()

    @property
    def gate(self) -> ApprovalGate:
        return self.service._gate

    def ask(self, reply: dict[str, Any] | None = None, *, by: str = "helper_prompt") -> RunRequest:
        """送一件要人按的，視窗要跳出來、還沒有回報。過了 1.5 秒，可以按。"""
        payload = self.maybe_answer(self.run(by) if reply is None else reply)
        assert payload is None, payload
        pending = self.gate.current
        assert pending is not None
        assert isinstance(pending.plan, RunRequest)
        self.clock.now += APPROVE_DELAY_SECONDS
        return pending.plan

    def press(self, request: RunRequest) -> None:
        self.service.approve_run(request.job.id, request.digest)

    def told(self) -> list[str]:
        """說給人聽的，照順序。"""
        return [kind for kind, _place in self.service.run_notices]

    def codes(self) -> list[str | None]:
        """回報給 Touka 的，照順序。"""
        return [payload["code"] for _job_id, payload in self.client.results]

    def _look(self, _mounts: object) -> Verdict:
        self.looking()
        return self.folder_verdict

    def _wall(self) -> float:
        return 1.8e9 + self.clock.now

    def start_lease(self) -> None:
        self.lease.start_lease(self.lease.prepare())

    def poll(self, **changes: Any) -> None:
        """一次沒有工作的 poll。"""
        quiet = {**_reply("run", {}), "job": None, "host_mount_roots": list(self.mounts)}
        self.client.replies.append(parse_poll_response({**quiet, **changes}))
        self.service.poll_once()

    def run(self, by: str = "auto_review", **changes: Any) -> dict[str, Any]:
        """拿現在開著的租約的編號組一件 ``run``。"""
        current = self.lease.current()
        assert current is not None
        # 每件工作一個新的一次性號碼，和 Touka 一樣
        self.made += 1
        values = {"nonce": f"{self.made:022}", "lease": current[0], "account": current[1]}
        return _run(by, **{**values, **changes})

    def refusal(self, reply: dict[str, Any]) -> str:
        """這件工作為什麼被拒；沒有被拒是 ``started``。

        每一種都要有寫給靈魂看的說明，不能是通用的那一句。
        """
        payload = self.answer(reply)
        if payload["status"] == "ok":
            assert payload["data"] == {"run": "run-1"}
            return "started"
        assert payload["status"] == "refused"
        assert payload["message"] != "The local helper refused this request."
        return payload["code"]

    def answer(self, reply: dict[str, Any]) -> dict[str, Any]:
        """送一件工作進去，拿它回報的結果。"""
        payload = self.maybe_answer(reply)
        assert payload is not None
        return payload

    def maybe_answer(self, reply: dict[str, Any]) -> dict[str, Any] | None:
        """同上；還沒有回報的是 None。"""
        before = len(self.client.results)
        reply = {**reply, "host_mount_roots": list(self.mounts)}
        self.client.replies.append(parse_poll_response(reply))
        self.service.poll_once()
        if len(self.client.results) == before:
            return None
        (job_id, payload) = self.client.results.pop()
        assert job_id == reply["job"]["id"]
        return payload


@pytest.fixture
def helper(fs, trash, clock, tmp_path: Path) -> _Helper:
    return _Helper(fs, trash, clock, tmp_path)


def test_the_run_actions_are_kept_apart_from_the_shared_list() -> None:
    assert RUN_ACTIONS == ("run", "run_output", "run_stop", "run_presence")
    assert not set(RUN_ACTIONS) & set(ACTIONS)


def test_a_helper_that_cannot_run_programs_says_so(helper: _Helper) -> None:
    helper.service._run_jobs = RunJobs(replace(helper.service._run_jobs._from, runs=None))
    for action in RUN_ACTIONS:
        payload = helper.answer(_reply(action, {"run": "r1"}))
        assert (payload["status"], payload["code"]) == ("refused", "not_supported")


def test_only_run_itself_may_carry_a_decision(helper: _Helper) -> None:
    current = helper.lease.current()
    assert current is not None
    output = {"run": "run-1", "start": 0, "lease": current[0], "account": current[1]}
    for action, args in (
        ("run_output", output),
        ("run_stop", {"run": "run-1", "job": ""}),
        ("run_presence", {}),
    ):
        assert helper.answer(_reply(action, args))["status"] == "ok"
        payload = helper.answer(_reply(action, args, {"nonce": "x"}))
        assert payload["code"] == "bad_request"


def test_other_unknown_actions_are_still_turned_away() -> None:
    with pytest.raises(ProtocolError):
        parse_poll_response(_reply("run_anything", {}))


# --- run：格式、指令、模式、章 ---


def test_a_good_job_starts_with_exactly_what_was_checked(helper: _Helper) -> None:
    """交出去的是名單上的寫法，不是 Touka 送來的；也不走搬移檔案用的那個沒有章的確認。"""
    reply = helper.run(
        path="d:/comfyui/.", folder="comfyui", subfolder="custom_nodes/my node", input="1\n2"
    )
    assert helper.refusal(reply) == "started"
    assert helper.client.confirmed == []
    assert helper.client.asked == [("job-1", f"{1:022}")]
    current = helper.lease.current()
    assert current is not None
    cage = helper.grants.cage_at(ARGS["path"])
    assert cage is not None
    (approved,) = helper.runs.started
    assert approved == Approved(
        job="job-1",
        lease=current[0],
        number=f"{1:022}",
        cage=cage,
        cage_number=helper.service.until.cages.number(cage) or 0,
        window=helper.service.until.look(),
        stops=0,
        folder="D:\\ComfyUI",
        place="D:\\ComfyUI\\custom_nodes\\my node",
        command=r".\python.exe main.py",
        given="1\n2",
        network=True,
        deadline=helper.clock() + START_SECONDS,
        details={
            "job": "job-1",
            "folder": "D:\\ComfyUI",
            "subfolder": "custom_nodes/my node",
            "command": r".\python.exe main.py",
            "input": "1\n2",
            "decided_by": "auto_review",
            "reasons": "",
            "soul": "soul",
            "conversation": "c-1",
        },
        name="ComfyUI",
        pairing="fp-1",
    )


def test_a_folder_that_is_offline_starts_programs_offline(helper: _Helper) -> None:
    helper.grants.shrink("ComfyUI", ARGS["path"], "no_network")
    assert helper.refusal(helper.run()) == "started"
    assert [approved.network for approved in helper.runs.started] == [False]


def test_going_offline_while_touka_is_asked_voids_the_command(helper: _Helper) -> None:
    """帶著的還是關掉之前的號碼：``Runs`` 恢復執行之前比號碼，就不會跑。"""

    def says() -> bool:
        helper.grants.shrink("ComfyUI", ARGS["path"], "no_network")
        return True

    helper.client.touka_says = says
    assert helper.refusal(helper.run()) == "started"
    (approved,) = helper.runs.started
    assert approved.cage_number != helper.service.until.cages.number(approved.cage)


def test_without_a_subfolder_it_runs_in_the_folder_itself(helper: _Helper) -> None:
    assert helper.refusal(helper.run()) == "started"
    assert helper.runs.started[0].place == "D:\\ComfyUI"


@pytest.mark.parametrize("name", sorted(ARGS))
def test_every_field_is_needed_and_has_to_be_text(helper: _Helper, name: str) -> None:
    for value in (None, 1, True, ["x"], {"x": "y"}):
        reply = _run()
        reply["job"]["args"] = {**ARGS, name: value}
        assert helper.refusal(reply) == "bad_request"
    reply = _run()
    del reply["job"]["args"][name]
    assert helper.refusal(reply) == "bad_request"


def test_extra_fields_are_not_taken(helper: _Helper) -> None:
    assert helper.refusal(_run(extra="x")) == "bad_request"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("folder", ""),
        ("folder", "x" * 301),
        ("folder", "a\u202eb"),
        ("path", ""),
        ("path", "D:\\" + "x" * 1024),
        ("path", "D:\\a\0"),
        ("subfolder", "x" * 1025),
        ("lease", "L" * 21),
        ("lease", "!" * 22),
        ("account", "A" * 64),
        ("account", "blocked"),
        ("soul", ""),
        ("soul", "s" * 129),
        ("conversation", ""),
        ("conversation", "c" * 129),
        ("reasons", "Not A Code"),
        ("reasons", "a,,b"),
        ("reasons", "a" * 513),
    ],
)
def test_odd_values_are_turned_away_before_the_stamp(
    helper: _Helper, name: str, value: str
) -> None:
    assert helper.refusal(_run(**{name: value})) == "bad_request"


@pytest.mark.parametrize(
    "subfolder", ["..", "a/../b", "a//b", "/a", "a/", "a:b", "a ", "a.", "nul", "a\\b", "com1.txt"]
)
def test_a_subfolder_has_to_be_plain_names(helper: _Helper, subfolder: str) -> None:
    assert helper.refusal(_run(subfolder=subfolder)) == "bad_path"


def test_a_plain_subfolder_is_fine(helper: _Helper) -> None:
    assert helper.refusal(helper.run(subfolder="custom_nodes/my node")) == "started"


def test_where_it_runs_is_checked_before_touka_is_asked(helper: _Helper) -> None:
    """打錯子資料夾是常事：不浪費一次性號碼。名稱有符號時，也不收會換成名稱的寫法。"""
    assert helper.refusal(helper.run(subfolder="a (1)", command="echo %CD%")) == "run_command_names"
    helper.runs.full = "run_no_subfolder"
    assert helper.refusal(helper.run(subfolder="nowhere")) == "run_no_subfolder"
    assert helper.runs.places == ["D:\\ComfyUI\\nowhere"]
    assert helper.client.asked == []


def test_the_command_is_checked_first(helper: _Helper) -> None:
    helper.following = False
    assert helper.refusal(_run(command="echo \u202e1")) == "run_command_text"
    assert helper.refusal(_run(command="")) == "run_command_size"
    assert helper.refusal(_run(command="echo 1\necho 2")) == "run_command_lines"
    assert helper.refusal(_run(input="\u202e1")) == "run_command_text"


@pytest.mark.parametrize("odd", ["no stamp", "wrong key", "web card", "closed", "lease", "full"])
def test_what_cannot_run_never_opens_the_window(helper: _Helper, odd: str) -> None:
    """沒有對的章不能讓視窗跳出來；本來就不能跑的也不用煩人。"""
    helper.following = False
    reply = helper.run("user_card" if odd == "web card" else "helper_prompt")
    if odd == "no stamp":
        reply["job"]["decision"] = None
    elif odd == "wrong key":
        reply = helper.run("helper_prompt", key=bytes(32))
    elif odd == "closed":
        helper.grants.remove(ARGS["folder"])
    elif odd == "lease":
        helper.lease.end_now("stopped")
    elif odd == "full":
        helper.runs.full = "run_too_many"
    assert helper.refusal(reply) != "started"
    assert helper.gate.current is None


@pytest.mark.parametrize("by", ["auto_review", "yolo"])
def test_the_two_modes_are_taken(helper: _Helper, by: str) -> None:
    assert helper.refusal(helper.run(by)) == "started"


@pytest.mark.parametrize("by", ["user_card", "helper_window", "owner_request", ""])
def test_a_card_pressed_on_the_web_does_not_run_programs(helper: _Helper, by: str) -> None:
    assert helper.refusal(_run(by)) == "bad_signature"


def test_a_stamp_has_to_be_there_and_right(helper: _Helper) -> None:
    assert helper.refusal(_reply("run", dict(ARGS))) == "bad_signature"
    assert helper.refusal(_run(key=bytes(32))) == "bad_signature"
    changed = _run()
    changed["job"]["args"]["command"] = "python other.py"
    assert helper.refusal(changed) == "bad_signature"
    for odd in ({}, [], "x", {**_run()["job"]["decision"], "shown": "a" * 64}):
        broken = _run()
        broken["job"]["decision"] = odd
        assert helper.refusal(broken) == "bad_signature"


def test_the_stamp_for_moving_files_does_not_run_programs(helper: _Helper) -> None:
    reply = _run()
    decision = reply["job"]["decision"]
    decision["signature"] = sign_decision(
        KEY,
        job_id="job-1",
        nonce=decision["nonce"],
        digest=decision["digest"],
        shown=decision["digest"],
        decided_by="auto_review",
    )
    assert helper.refusal(reply) == "bad_signature"


def test_an_old_pairing_without_a_key_has_to_pair_again(helper: _Helper) -> None:
    helper.pairing_key = None
    assert helper.refusal(_run()) == "needs_new_pairing"


def test_moving_files_does_not_take_the_decision_of_a_run(helper: _Helper) -> None:
    """``run`` 的決定沒有顯示文字的指紋；拿去搬檔案就當成沒有決定。"""
    decision = _run()["job"]["decision"]
    reply = _reply("propose", {"items": [], "reason": ""}, decision)
    parsed = parse_poll_response(reply).job
    assert parsed is not None
    assert parsed.decision is not None
    assert parsed.decision.signature == ""


# --- run：租約、能不能跑 ---


def test_without_a_lease_nothing_runs(helper: _Helper) -> None:
    reply = helper.run()
    helper.lease.end_now(REASON_STOPPED)
    assert helper.refusal(reply) == "run_no_lease"


def test_a_job_made_for_the_previous_lease_does_not_run(helper: _Helper) -> None:
    reply = helper.run()
    helper.start_lease()
    assert helper.refusal(reply) == "run_other_lease"
    assert helper.refusal(helper.run()) == "started"


def test_a_job_made_for_another_account_does_not_run(helper: _Helper) -> None:
    assert helper.refusal(helper.run(account="b" * 64)) == "run_other_lease"


def test_a_lease_changed_between_two_looks_is_noticed(helper: _Helper, monkeypatch) -> None:
    """先看能不能跑、再看是哪一個租約：反過來的話，舊租約的工作會用到新租約的時間。"""
    until = helper.service.until
    really_look = until.look

    def look_and_then_a_new_lease() -> RunWindow:
        monkeypatch.setattr(until, "look", really_look)
        seen = really_look()
        helper.start_lease()
        return seen

    reply = helper.run()
    monkeypatch.setattr(until, "look", look_and_then_a_new_lease)
    assert helper.refusal(reply) == "run_other_lease"
    assert helper.client.asked == []


def test_the_account_changing_with_the_job_ends_the_lease_first(helper: _Helper) -> None:
    assert helper.refusal({**helper.run(), "account": "b" * 64}) == "run_no_lease"


@pytest.mark.parametrize("account", ["unknown", None])
def test_a_job_next_to_an_unusable_mark_does_not_run(helper: _Helper, account: object) -> None:
    reply = {**helper.run(), "account": account}
    if account is None:
        del reply["account"]
    assert helper.refusal(reply) == "run_paused"


def test_a_touka_folder_others_can_change_keeps_everything_stopped(helper: _Helper) -> None:
    """租約照常續、Touka 的消息照常來，也不能把資料夾那一格的停蓋掉（4a 的檢查才有用）。"""
    helper.folder_verdict = Verdict(FOLDER_OPEN)
    helper.watch.look_now()
    for _ in range(3):
        helper.poll()
        helper.lease.tick()
        assert helper.refusal(helper.run()) == "run_paused"
    helper.folder_verdict = Verdict(None)
    helper.watch.look_now()
    assert helper.refusal(helper.run()) == "started"


def test_a_job_that_waited_too_long_does_not_run(helper: _Helper, monkeypatch) -> None:
    """工作拿到手、還沒輪到它，Touka 就沒了消息：照 10 分鐘規則，不看那時有沒有人在問。"""
    late: list[Any] = []
    monkeypatch.setattr(helper.service, "_spawn", late.append)
    helper.client.replies.append(
        parse_poll_response({**helper.run(), "host_mount_roots": list(helper.mounts)})
    )
    helper.service.poll_once()
    helper.clock.now += CONTACT_LIMIT_SECONDS
    late.pop()()
    assert helper.client.results.pop()[1]["code"] == "run_paused"


# --- run：資料夾、Touka 資料夾、小幫手在不在關 ---


@pytest.mark.parametrize(
    "changes",
    [
        {"folder": "Other"},
        {"path": "D:\\Other"},
        {"path": "D:\\ComfyUI\\inside"},
        {"folder": "Photos"},
        {"path": "D:\\Photos"},
    ],
)
def test_the_name_and_the_path_have_to_be_the_same_open_folder(
    helper: _Helper, changes: dict[str, str]
) -> None:
    assert helper.refusal(helper.run(**changes)) == "not_open"


def test_upper_and_lower_case_are_the_same_folder(helper: _Helper) -> None:
    assert helper.refusal(helper.run(folder="COMFYUI", path="d:\\comfyui")) == "started"


def test_an_ordinary_open_folder_does_not_run_programs(helper: _Helper) -> None:
    reply = helper.run(folder="Photos", path="D:\\Photos")
    assert helper.refusal(reply) == "run_not_executable"


def test_a_folder_taken_back_is_gone(helper: _Helper) -> None:
    helper.grants.remove("ComfyUI")
    assert helper.refusal(helper.run()) == "not_open"


def test_a_cage_that_no_longer_fits_the_folder_stops_it(helper: _Helper) -> None:
    helper.cage_ready = False
    assert helper.refusal(helper.run()) == "run_folder_paused"


def _offline(helper: _Helper) -> None:
    helper.grants.shrink(ARGS["folder"], ARGS["path"], CHANGE_NO_NETWORK)


def test_one_reviewed_as_offline_does_not_run_online(helper: _Helper) -> None:
    """審查員是在「那個資料夾不能上網」的前提下放行的，現在可以上網就不跑（ADR-0383）。"""
    assert helper.refusal(helper.run(offline=RUN_OFFLINE)) == "run_network_open"
    assert (helper.client.asked, helper.runs.started) == ([], [])
    _offline(helper)
    assert helper.refusal(helper.run(offline=RUN_OFFLINE)) == "started"
    assert helper.refusal(helper.run()) == "started"


def test_the_internet_opened_while_touka_was_asked(helper: _Helper) -> None:
    _offline(helper)

    def opened() -> bool:
        helper.grants.widen(helper.grants.seen(ARGS["path"]))
        return True

    helper.client.touka_says = opened
    assert helper.refusal(helper.run(offline=RUN_OFFLINE)) == "run_network_open"
    assert helper.runs.started == []


@pytest.mark.parametrize("value", ["", "no", "YES", True, None])
def test_offline_is_one_exact_word(helper: _Helper, value: Any) -> None:
    _offline(helper)
    assert helper.refusal(helper.run(offline=value)) == "bad_request"


def test_the_stamp_covers_offline(helper: _Helper) -> None:
    """拿掉它，章就對不上：不能把「不能上網才放行」悄悄變成一般放行。"""
    reply = helper.run(offline=RUN_OFFLINE)
    del reply["job"]["args"]["offline"]
    assert helper.refusal(reply) == "bad_signature"


def test_a_folder_touka_can_reach_from_its_container_is_paused(helper: _Helper) -> None:
    helper.mounts = ("D:\\ComfyUI",)
    helper.poll()
    helper.watch.tick()
    assert helper.refusal(helper.run()) == "run_folder_paused"


def test_the_touka_folder_is_looked_at_again_on_the_spot(helper: _Helper) -> None:
    """上次看是好的、最多 10 分鐘前；剛剛才變寬的也要擋得到。"""
    helper.folder_verdict = Verdict(FOLDER_OPEN)
    assert helper.refusal(helper.run()) == "run_touka_folder"


def test_failed_reads_refuse_the_job_without_pausing_the_lease(helper: _Helper) -> None:
    """同一次短暫的讀取失敗，幾件工作接連碰到也只算各自的：要不要暫停由背景檢查決定。"""
    helper.folder_verdict = Verdict(FOLDER_UNREADABLE)
    for _ in range(3):
        assert helper.refusal(helper.run()) == "run_touka_folder"
    assert helper.lease.report() is not None
    # 也不跳警告：靈魂每送一件就看一次，偶爾一次讀不到不用叫人
    assert helper.watch.verdict.code is None
    helper.folder_verdict = Verdict(None)
    assert helper.refusal(helper.run()) == "started"


def test_nothing_new_starts_while_the_helper_is_closing(helper: _Helper, fs) -> None:
    assert helper.service.request_close() == CLOSE_NOW
    assert helper.refusal(helper.run()) == "helper_closing"
    # 關到一半來了一份要人決定的清單：不關了，程式照收
    fs.add_file("D:\\Photos\\a.txt")
    items = {"items": [{"op": "delete", "path": "Photos/a.txt"}], "reason": "整理"}
    helper.poll(job=_reply("propose", items)["job"])
    assert helper.service.request_close() == CLOSE_BLOCKED
    assert helper.refusal(helper.run()) == "started"


def test_the_first_thing_wrong_is_the_answer(helper: _Helper) -> None:
    """全部都不對，一項一項修好：回的原因照固定的順序。"""
    helper.following = False
    helper.service.request_close()
    helper.client.touka_says = lambda: False
    helper.cage_ready = False
    helper.folder_verdict = Verdict(FOLDER_OPEN)
    wrong = {
        "soul": "",
        "subfolder": "..",
        "command": "",
        "lease": "M" * 22,
        "folder": "Other",
    }
    codes = []
    for fixed in ("", "soul", "subfolder", "command"):
        wrong.pop(fixed, None)
        codes.append(helper.refusal(helper.run(key=bytes(32), **wrong)))
    long = {**wrong, "command": "x" * (MAX_ASKED_CHARS + 1)}
    codes.append(helper.refusal(helper.run(**long)))
    helper.following = True
    for fixed in ("", "lease", "folder"):
        wrong.pop(fixed, None)
        codes.append(helper.refusal(helper.run(**wrong)))
    helper.cage_ready = True
    codes.append(helper.refusal(helper.run()))
    helper.folder_verdict = Verdict(None)
    helper.watch.look_now()
    codes.append(helper.refusal(helper.run()))
    assert helper.client.asked == []
    helper.service._closing = False
    codes.append(helper.refusal(helper.run()))
    helper.client.touka_says = lambda: True
    codes.append(helper.refusal(helper.run()))
    assert codes == [
        "bad_request",
        "bad_path",
        "run_command_size",
        "bad_signature",
        "run_window_size",
        "run_other_lease",
        "not_open",
        "run_folder_paused",
        "run_touka_folder",
        "helper_closing",
        "run_not_confirmed",
        "started",
    ]


# --- run：一次性號碼、向 Touka 確認 ---


@pytest.mark.parametrize("answer", [True, False])
def test_a_number_is_spent_once_touka_has_been_asked(helper: _Helper, answer: bool) -> None:
    helper.client.touka_says = lambda: answer
    reply = helper.run()
    assert helper.refusal(reply) == ("started" if answer else "run_not_confirmed")
    assert helper.refusal(reply) == "run_repeated"
    assert len(helper.client.asked) == 1


def test_a_number_refused_before_asking_can_be_used_again(helper: _Helper) -> None:
    reply = helper.run()
    helper.folder_verdict = Verdict(FOLDER_UNREADABLE)
    assert helper.refusal(reply) == "run_touka_folder"
    helper.folder_verdict = Verdict(None)
    assert helper.refusal(reply) == "started"


def _same_number(helper: _Helper, job_id: str) -> dict[str, Any]:
    """一次性號碼相同、工作編號不同；章各自是對的。"""
    return helper.run(nonce="s" * 22, job_id=job_id)


def test_the_same_number_twice_at_the_same_time_only_counts_once(helper: _Helper) -> None:
    """第一件還在核對，第二件就進來：號碼是當場佔住的，不是最後才記；第一件照跑。"""
    first, second = (_same_number(helper, job_id) for job_id in ("job-1", "job-2"))
    codes: list[str] = []

    def again() -> None:
        helper.looking = lambda: None
        codes.append(helper.refusal(second))

    helper.looking = again
    codes.append(helper.refusal(first))
    assert codes == ["run_repeated", "started"]
    assert len(helper.client.asked) == 1


def test_the_very_same_job_twice_is_only_answered_once(helper: _Helper) -> None:
    """工作編號也相同：第二件回過之後，第一件就沒有人可以問，兩件都不跑。"""
    reply = helper.run()
    codes: list[str] = []

    def again() -> None:
        helper.looking = lambda: None
        codes.append(helper.refusal(reply))

    helper.looking = again
    assert helper.maybe_answer(reply) is None
    assert codes == ["run_repeated"]
    assert (helper.client.asked, helper.runs.started) == ([], [])


def test_only_so_many_spent_numbers_are_remembered(helper: _Helper, monkeypatch) -> None:
    """記憶體有上限；忘掉的舊號碼再送，Touka 也不會再說要。"""
    monkeypatch.setattr(run_jobs, "REMEMBERED_NUMBERS", 2)
    replies = [helper.run() for _ in range(3)]
    for reply in replies:
        assert helper.refusal(reply) == "started"
    assert helper.refusal(replies[2]) == "run_repeated"
    assert helper.refusal(replies[1]) == "run_repeated"
    assert helper.refusal(replies[0]) == "started"


def test_a_number_being_checked_is_never_forgotten(helper: _Helper, monkeypatch) -> None:
    """上限只算用過的：還在等 Touka 回答的號碼不會被擠掉，同一張章進不來第二次。"""
    monkeypatch.setattr(run_jobs, "REMEMBERED_NUMBERS", 1)
    codes: list[str] = []

    def meanwhile() -> bool:
        helper.client.touka_says = lambda: True
        codes.extend(helper.refusal(helper.run(job_id=f"other-{n}")) for n in range(3))
        codes.append(helper.refusal(_same_number(helper, "job-2")))
        return True

    helper.client.touka_says = meanwhile
    assert helper.refusal(_same_number(helper, "job-1")) == "started"
    assert codes == ["started"] * 3 + ["run_repeated"]


@pytest.mark.parametrize("how", ["switch", "stop", "pause", "close"])
def test_the_slow_look_comes_first_after_touka_answers(helper: _Helper, how: str) -> None:
    """最後看的只讀記憶體：讀磁碟的那段時間裡關開關、按停止或按結束，也來得及擋。"""
    codes = {
        "switch": "run_needs_window",
        "stop": "run_no_lease",
        "pause": "run_paused",
        "close": "helper_closing",
    }

    def while_reading() -> None:
        helper.looking = lambda: None
        if how == "switch":
            helper.following = False
        elif how == "stop":
            helper.lease.end_now(REASON_STOPPED)
        elif how == "pause":
            helper.service.until.contact.stop()
        else:
            helper.service.request_close()

    def answer() -> bool:
        helper.looking = while_reading
        return True

    helper.client.touka_says = answer
    assert helper.refusal(helper.run()) == codes[how]


@pytest.mark.parametrize(
    ("how", "code"),
    [
        ("a short pause", "run_paused"),
        ("touka folder", "run_touka_folder"),
        ("a new lease", "run_other_lease"),
        ("lease ended", "run_no_lease"),
        ("switch off", "run_needs_window"),
        ("folder taken back", "not_open"),
        ("cage no longer fits", "run_folder_paused"),
        ("closing", "helper_closing"),
    ],
)
def test_what_changes_while_asking_touka_counts(helper: _Helper, how: str, code: str) -> None:
    """等 Touka 回答可能要半分鐘：人在這段時間做的事都算，很短的暫停也算。"""
    contact = helper.service.until.contact

    def pause() -> None:
        contact.stop()
        contact.allow_for(600)

    def widen() -> None:
        helper.folder_verdict = Verdict(FOLDER_OPEN)
        helper.watch.look_now()

    happens: dict[str, Callable[[], object]] = {
        "a short pause": pause,
        "touka folder": widen,
        "a new lease": helper.start_lease,
        "lease ended": lambda: helper.lease.end_now("stopped"),
        "switch off": lambda: setattr(helper, "following", False),
        "folder taken back": lambda: helper.grants.remove(ARGS["folder"]),
        "cage no longer fits": lambda: setattr(helper, "cage_ready", False),
        "closing": helper.service.request_close,
    }

    def meanwhile() -> bool:
        happens[how]()
        return True

    helper.client.touka_says = meanwhile
    reply = helper.run()
    assert helper.refusal(reply) == code
    assert len(helper.client.asked) == 1


# --- 開始之前最後一次看、上限 ---


@pytest.mark.parametrize("code", ["run_not_stopped", "run_too_many", "run_too_often"])
def test_no_room_is_said_before_touka_is_asked(helper: _Helper, code: str) -> None:
    """還沒問過 Touka：號碼還能用，等有空位再送一次就好。"""
    helper.runs.full = code
    reply = helper.run()
    assert helper.refusal(reply) == code
    assert helper.client.asked == []
    helper.runs.full = None
    assert helper.refusal(reply) == "started"


@pytest.mark.parametrize("when", ["looking at the folder", "asking touka"])
@pytest.mark.parametrize("how", ["stop", "folder"])
def test_the_numbers_are_those_from_before_the_lease_was_looked_at(
    helper: _Helper, how: str, when: str
) -> None:
    """核對到一半按了停止、收回又重新開放：現在看都好，交出去的號碼要看得出中間變過。"""
    cage = helper.grants.cage_at(ARGS["path"])
    assert cage is not None
    cages = helper.service.until.cages
    before = cages.number(cage)
    # 更早按過的那一次不算，但號碼要對
    helper.service.stop_programs()

    def meanwhile() -> bool:
        helper.looking = lambda: None
        if how == "stop":
            helper.service.stop_programs()
        else:
            cages.withdraw([cage])
            cages.refresh(lambda: [cage], [cage])
        return True

    if when == "asking touka":
        helper.client.touka_says = meanwhile
    else:
        helper.looking = meanwhile
    assert helper.refusal(helper.run()) == "started"
    (approved,) = helper.runs.started
    assert approved.stops == 1
    assert approved.cage_number == before
    assert (helper.runs.stops, cages.number(cage)) != (1, before)


def test_a_stop_during_the_very_first_checks_still_counts(helper: _Helper) -> None:
    """號碼在驗章之前就記下：之後哪一步慢，中間按的停止都看得出來（PR 4d）。"""

    def slow_key() -> bytes:
        helper.service.stop_programs()
        return KEY

    sources = replace(helper.service._run_jobs._from, key=slow_key)
    helper.service._run_jobs = RunJobs(sources)
    assert helper.refusal(helper.run()) == "started"
    assert helper.runs.stops == 1
    assert helper.runs.started[0].stops == 0


def test_a_folder_that_was_paused_when_it_was_asked_does_not_run(helper: _Helper) -> None:
    """一開始不能跑、核對到一半又好了：沒有號碼可以比，就不跑。"""
    cage = helper.grants.cage_at(ARGS["path"])
    assert cage is not None
    cages = helper.service.until.cages
    cages.withdraw([cage])
    helper.client.touka_says = lambda: (cages.refresh(lambda: [cage], [cage]), True)[1]
    assert helper.refusal(helper.run()) == "run_folder_paused"
    assert helper.runs.started == []


@pytest.mark.parametrize(
    ("how", "code"),
    [
        (lambda h: setattr(h, "following", False), "run_needs_window"),
        (lambda h: h.service.request_close(), "helper_closing"),
        (lambda h: h.poll(cancelled=["job-1"]), "run_withdrawn"),
    ],
)
def test_the_last_look_is_right_before_it_runs(
    helper: _Helper, how: Callable[[_Helper], object], code: str
) -> None:
    helper.runs.during = lambda: how(helper)
    assert helper.refusal(helper.run()) == code
    assert helper.runs.started == []


def test_a_job_taken_back_before_it_arrived_does_not_run(helper: _Helper) -> None:
    helper.poll(cancelled=["job-1"])
    assert helper.refusal(helper.run()) == "run_withdrawn"


# --- 停止與輸出 ---


def test_a_job_taken_back_stops_its_program(helper: _Helper) -> None:
    helper.poll(cancelled=["job-1", "job-2"])
    assert helper.runs.stopped == [("", "job-1", "withdrawn"), ("", "job-2", "withdrawn")]


def test_taking_back_does_not_wait_for_the_lease_file(helper: _Helper, monkeypatch) -> None:
    seen: list[int] = []
    monkeypatch.setattr(helper.lease, "recheck", lambda: seen.append(len(helper.runs.stopped)))
    helper.poll(cancelled=["job-1"])
    assert seen == [1]


def test_one_program_is_stopped(helper: _Helper) -> None:
    for args, stopped in (({"run": "run-1", "job": ""}, True), ({"run": "", "job": "j"}, False)):
        payload = helper.answer(_reply("run_stop", args))
        assert payload["status"] == "ok"
        assert payload["data"] == {"stopped": stopped, "by_person": False}
    assert helper.runs.stopped == [("run-1", "", "withdrawn"), ("", "j", "withdrawn")]
    for odd in ({}, {"run": "run-1"}, {"run": 1, "job": ""}, {"run": "", "job": "", "all": "x"}):
        assert helper.answer(_reply("run_stop", odd))["code"] == "bad_request"


def test_touka_is_told_when_a_person_was_first(helper: _Helper) -> None:
    """人剛按了停止、程式還沒收完，Touka 也來叫停：是人停的，Touka 要當成他說了「不」。"""
    helper.runs.stopped_before = "stopped"
    payload = helper.answer(_reply("run_stop", {"run": "run-1", "job": ""}))
    assert payload["data"] == {"stopped": True, "by_person": True}


def test_a_stop_gets_in_when_everything_else_is_full(helper: _Helper) -> None:
    for slots, action, args, code in (
        ("_job_slots", "run_stop", {"run": "run-1", "job": ""}, None),
        ("_job_slots", "run_presence", {}, "helper_busy"),
        # 停止自己也有上限，Touka 會再送
        ("_stop_slots", "run_stop", {"run": "run-1", "job": ""}, "helper_busy"),
        # 拿掉資料夾、關掉上網也有自己的：讀大資料夾的占滿了、停止的占滿了都進得來
        ("_job_slots", "revoke", {}, "bad_signature"),
        ("_stop_slots", "revoke", {}, "bad_signature"),
        ("_revoke_slots", "revoke", {}, "helper_busy"),
        ("_revoke_slots", "run_stop", {"run": "run-1", "job": ""}, None),
    ):
        held = getattr(helper.service, slots)
        while held.acquire(blocking=False):
            pass
        assert helper.answer(_reply(action, args))["code"] == code
        held.release(MAX_JOB_THREADS)
    # 用完會還
    for _ in range(MAX_JOB_THREADS + 1):
        assert helper.answer(_reply("run_stop", {"run": "run-1", "job": ""}))["status"] == "ok"


def test_stopping_one_that_is_still_being_checked(helper: _Helper) -> None:
    """還在等 Touka 回答就送停止：現在沒有東西可以停，但它之後也不能開始（資安審查 M2）。"""
    stop = _reply("run_stop", {"run": "", "job": "job-1"}, job_id="job-2")
    answers: list[dict[str, Any]] = []

    def meanwhile() -> bool:
        answers.append(helper.answer(stop))
        return True

    helper.client.touka_says = meanwhile
    assert helper.refusal(helper.run()) == "run_withdrawn"
    assert answers[0]["data"] == {"stopped": False, "by_person": False}
    assert helper.runs.started == []


@pytest.mark.parametrize(("within", "left"), [(1e6, START_SECONDS), (90.0, 30.0)])
def test_the_time_to_start_has_a_limit(helper: _Helper, within: float, left: float) -> None:
    """照模式的，Touka 答應之後 60 秒內要開始；Touka 給得更短就照它的。"""

    def slowly() -> bool:
        helper.clock.now += 60
        helper.service.until.contact.allow_for(600)
        helper.watch.look_now()
        return True

    helper.client.touka_says = slowly
    reply = helper.run()
    reply["job"]["decide_within"] = within
    assert helper.refusal(reply) == "started"
    assert helper.runs.started[0].deadline == helper.clock() + left


def _ask_output(helper: _Helper, **changes: Any) -> dict[str, Any]:
    current = helper.lease.current()
    assert current is not None
    args = {"run": "run-1", "start": 0, "lease": current[0], "account": current[1], **changes}
    return helper.answer(_reply("run_output", args))


def test_output_comes_in_parts(helper: _Helper) -> None:
    whole = "中文".encode()
    assert _ask_output(helper)["data"] == {
        "data": base64.b64encode(whole).decode(),
        "next": 6,
        "running": False,
        "code": 3,
        "why": "ended",
        "cut": True,
    }
    rest = _ask_output(helper, start=4)["data"]
    assert (base64.b64decode(rest["data"]), rest["next"]) == (whole[4:], 6)


@pytest.mark.parametrize(
    "odd", [{"start": -1}, {"start": True}, {"start": "0"}, {"run": 1}, {"x": 1}]
)
def test_odd_questions_about_output_are_turned_away(helper: _Helper, odd: dict[str, Any]) -> None:
    assert _ask_output(helper, **odd)["code"] == "bad_request"


def test_output_is_only_for_the_lease_it_ran_under(helper: _Helper) -> None:
    assert _ask_output(helper, account="b" * 64)["code"] == "run_other_lease"
    assert _ask_output(helper, lease="M" * 22)["code"] == "run_other_lease"


def test_the_window_is_told_where_something_is_not_stopped(helper: _Helper) -> None:
    assert helper.service.not_stopped() == [("gone", ("evil.exe（7）",))]


def test_the_window_stops_the_one_it_shows(helper: _Helper) -> None:
    assert helper.service.running_programs() == helper.runs.running()
    helper.service.stop_program("run-1")
    assert helper.runs.stopped == [("run-1", "", "stopped")]


@pytest.mark.parametrize("how", ["exposed", "pairing"])
def test_losing_touka_stops_the_programs_first(helper: _Helper, monkeypatch, how: str) -> None:
    seen: list[int] = []
    monkeypatch.setattr(helper.service, "stop_running", lambda: seen.append(helper.runs.stops))
    if how == "exposed":
        helper.mounts = ("C:\\Users\\Me",)
        helper.poll()
    else:
        monkeypatch.setattr(
            helper.lease, "end_for_pairing_change", lambda: seen.append(helper.runs.stops)
        )
        helper.service.replace_client(None)
    assert seen == [1]


def test_closing_stops_the_programs_and_waits_a_little(helper: _Helper) -> None:
    """停不掉的只等五秒：小幫手一結束，Job 也會把它們結束。"""
    helper.runs.left = 1
    assert helper.service.request_close() == CLOSE_WAIT
    assert helper.service.request_close() == CLOSE_WAIT
    assert helper.runs.stops == 1
    helper.clock.now += 5
    assert helper.service.request_close() == CLOSE_NOW


def test_touka_can_end_the_lease_while_its_file_is_being_written(helper: _Helper) -> None:
    """磁碟卡在租約檔上：同一個回覆裡的「結束租約」照樣馬上生效（DEV-B M4）。"""
    current = helper.lease.current()
    assert current is not None
    done = threading.Event()

    def poll() -> None:
        helper.poll(end_lease={"lease_id": current[0]})
        done.set()

    with helper.lease._write_lock:
        threading.Thread(target=poll, daemon=True).start()
        for _ in range(1000):
            if helper.lease.current() is None:
                break
            done.wait(0.01)
        assert helper.lease.current() is None
        # 還沒寫進去：這時按「結束小幫手」要先提醒
        assert helper.lease.write_problem() is not None
    assert done.wait(10)
    assert helper.lease.write_problem() is None


# --- 要人在小幫手的視窗按（PR 4d） ---


@pytest.mark.parametrize(
    ("by", "reasons", "following", "why"),
    [
        ("helper_prompt", "", True, WHY_TOUKA),
        ("helper_prompt", "first_use,long_text", False, WHY_TOUKA),
        # 有要人按的原因，卻說是照模式決定的：照樣要人按
        ("yolo", "first_use", True, WHY_TOUKA),
        ("auto_review", "", False, WHY_SWITCH),
        ("yolo", "", False, WHY_SWITCH),
    ],
)
def test_a_person_presses_and_only_then_touka_is_asked(
    helper: _Helper, by: str, reasons: str, following: bool, why: str
) -> None:
    helper.following = following
    request = helper.ask(helper.run(by, reasons=reasons, subfolder="custom", input="1\n"))
    assert request.why == why
    assert request.place == "D:\\ComfyUI\\custom"
    assert (helper.runs.started, helper.client.asked) == ([], [])
    helper.press(request)
    assert helper.client.results == [
        (
            "job-1",
            {
                "status": "ok",
                "code": None,
                "message": None,
                "data": {"run": "run-1", "decided_by": "helper_window"},
            },
        )
    ]
    assert len(helper.client.asked) == 1
    (approved,) = helper.runs.started
    assert (approved.command, approved.given) == (ARGS["command"], "1\n")
    assert approved.details["decided_by"] == "helper_window"
    assert approved.details["reasons"] == reasons
    assert helper.told() == [RUN_ASKING, RUN_STARTED]
    assert helper.gate.current is None


def test_by_the_mode_nothing_is_asked(helper: _Helper) -> None:
    command = r".\python.exe " + "x" * MAX_ASKED_CHARS
    long = {"command": command, "input": "\n" * MAX_ASKED_LINES}
    reply = helper.run("yolo", **long)
    reply["job"]["decide_within"] = MIN_ASK_SECONDS - 1
    assert helper.refusal(reply) == "started"
    assert helper.gate.current is None
    assert helper.runs.started[0].details["decided_by"] == "yolo"


@pytest.mark.parametrize(
    "changes",
    [
        {"command": "x" * MAX_ASKED_CHARS, "input": "y"},
        {"command": "x", "input": "\n" * MAX_ASKED_LINES},
    ],
)
def test_more_than_a_person_can_read_is_turned_away(helper: _Helper, changes: Any) -> None:
    assert helper.refusal(helper.run("helper_prompt", **changes)) == "run_window_size"


def test_a_window_is_not_opened_for_a_moment(helper: _Helper) -> None:
    """等的時間太短：視窗可以一直閃。"""
    reply = helper.run("helper_prompt")
    reply["job"]["decide_within"] = MIN_ASK_SECONDS - 1
    assert helper.refusal(reply) == "bad_request"


def test_the_same_stamp_opens_one_window(helper: _Helper) -> None:
    reply = helper.run("helper_prompt")
    request = helper.ask(reply)
    assert helper.refusal(reply) == "run_repeated"
    helper.service.reject(request.job.id)
    helper.client.results.clear()
    helper.clock.now += REJECT_COOLDOWN_SECONDS
    assert helper.refusal(reply) == "run_repeated"


@pytest.mark.parametrize(
    ("happens", "code"),
    [
        (lambda h: h.service.stop_programs(), "run_stopped"),
        (lambda h: h.service.request_close(), "helper_closing"),
        (lambda h: h.poll(cancelled=["job-1"]), "run_withdrawn"),
    ],
)
def test_what_happens_at_the_last_moment_opens_no_window(
    helper: _Helper, happens: Callable[[_Helper], object], code: str
) -> None:
    """核對都過了、視窗還沒打開的那一刻。"""
    if code == "helper_closing":
        # 結束會順手停掉程式：只看「在關」這一項
        helper.service.stop_programs = lambda: None  # type: ignore[method-assign]
    helper.runs.check_room = lambda _place: happens(helper)  # type: ignore[method-assign]
    assert helper.refusal(helper.run("helper_prompt")) == code
    assert helper.gate.current is None


@pytest.mark.parametrize("how", ["busy", "cooldown"])
def test_a_number_that_got_no_window_can_be_used_again(helper: _Helper, how: str) -> None:
    first = helper.ask()
    if how == "cooldown":
        helper.service.reject(first.job.id)
    reply = helper.run("helper_prompt")
    assert helper.refusal(reply) == f"approval_{how}"
    if how == "busy":
        helper.service.reject(first.job.id)
    helper.client.results.clear()
    helper.clock.now += REJECT_COOLDOWN_SECONDS
    helper.ask(reply)


def test_the_approval_is_for_the_whole_card(helper: _Helper) -> None:
    request = helper.ask()
    for name in ARGS:
        other = replace(request, args={**request.args, name: "other"})
        with pytest.raises(Refused) as caught:
            helper.press(other)
        assert caught.value.code == "changed", name
    assert helper.gate.current is not None
    helper.press(request)
    assert helper.codes() == [None]


def test_each_kind_of_window_has_its_own_button(helper: _Helper, fs) -> None:
    request = helper.ask()
    for press in (
        lambda: helper.service.approve("job-1", request.digest),
        lambda: helper.service.approve_open("job-1", request.digest, writable=True),
    ):
        with pytest.raises(Refused) as caught:
            press()
        assert caught.value.code == "wrong_window"
    helper.service.reject("job-1")
    helper.clock.now += REJECT_COOLDOWN_SECONDS
    fs.add_file("D:\\Photos\\a.txt")
    items = {"items": [{"op": "delete", "path": "Photos/a.txt"}], "reason": "整理"}
    helper.poll(job=_reply("propose", items)["job"])
    pending = helper.gate.current
    assert pending is not None
    helper.clock.now += APPROVE_DELAY_SECONDS
    with pytest.raises(Refused) as caught:
        helper.service.approve_run("job-1", pending.plan.digest)
    assert caught.value.code == "wrong_window"


_AFTER_THE_WINDOW_OPENED = {
    "stop": (lambda h: h.service.stop_programs(), "run_stopped"),
    "lease ended": (lambda h: h.lease.end_now("stopped"), "run_no_lease"),
    "new lease": (lambda h: h.start_lease(), "run_other_lease"),
    "folder": (lambda h: h.grants.remove(ARGS["folder"]), "run_folder_paused"),
    "really stopped": (
        lambda h: (h.service.until.contact.stop(), h.service.until.contact.allow_for(600)),
        "run_paused",
    ),
}


@pytest.mark.parametrize("what", sorted(_AFTER_THE_WINDOW_OPENED))
def test_the_window_goes_away_when_it_can_no_longer_run(helper: _Helper, what: str) -> None:
    happens, code = _AFTER_THE_WINDOW_OPENED[what]
    helper.ask()
    helper.service.tick()
    assert helper.gate.current is not None
    happens(helper)
    helper.service.tick()
    assert helper.gate.current is None
    assert helper.codes() == [code]
    assert helper.told() == [code]
    assert helper.runs.started == []


@pytest.mark.parametrize("what", sorted(_AFTER_THE_WINDOW_OPENED))
def test_pressing_before_the_window_is_gone_does_not_run_it(helper: _Helper, what: str) -> None:
    """主視窗每 0.3 秒才看一次：中間按下去的也不跑，也不去問 Touka。"""
    happens, code = _AFTER_THE_WINDOW_OPENED[what]
    request = helper.ask()
    happens(helper)
    helper.press(request)
    assert helper.codes() == [code]
    assert (helper.runs.started, helper.client.asked) == ([], [])
    assert helper.told() == [RUN_ASKING, code]


@pytest.mark.parametrize("what", sorted(_AFTER_THE_WINDOW_OPENED))
def test_what_happens_while_touka_is_asked_counts_too(helper: _Helper, what: str) -> None:
    happens, _code = _AFTER_THE_WINDOW_OPENED[what]
    request = helper.ask()
    helper.client.touka_says = lambda: (happens(helper), True)[1]
    helper.press(request)
    assert helper.runs.started == []
    assert helper.codes() != [None]


@pytest.mark.parametrize(
    ("happens", "code"),
    [
        (lambda h: setattr(h, "folder_verdict", Verdict(FOLDER_OPEN)), "run_touka_folder"),
        (lambda h: setattr(h, "cage_ready", False), "run_folder_paused"),
        (lambda h: setattr(h.runs, "full", "run_too_many"), "run_too_many"),
        (lambda h: setattr(h.service, "_closing", True), "helper_closing"),
    ],
)
def test_everything_is_looked_at_again_after_the_press(
    helper: _Helper, happens: Callable[[_Helper], object], code: str
) -> None:
    request = helper.ask()
    happens(helper)
    helper.press(request)
    assert helper.codes() == [code]
    assert helper.client.asked == []


def test_a_stop_during_the_look_after_the_press_is_not_missed(helper: _Helper) -> None:
    """交出去的還是收到工作那一刻的號碼，不是按下時重讀的。"""
    request = helper.ask()
    cage = helper.grants.cage_at(ARGS["path"])
    assert cage is not None
    before = helper.service.until.cages.number(cage)
    helper.runs.during = helper.service.stop_programs
    helper.press(request)
    (approved,) = helper.runs.started
    assert (approved.stops, approved.cage_number) == (0, before)
    assert helper.runs.stops == 1


def test_turning_the_switch_off_does_not_undo_what_a_person_pressed(helper: _Helper) -> None:
    request = helper.ask()
    helper.following = False
    helper.press(request)
    assert len(helper.runs.started) == 1


def test_the_time_to_start_counts_from_the_press(helper: _Helper) -> None:
    request = helper.ask()
    helper.clock.now += 500
    helper.service.until.contact.allow_for(600)
    helper.watch.look_now()
    helper.press(request)
    assert helper.runs.started[0].deadline == helper.clock() + START_SECONDS


def test_a_short_silence_keeps_the_window_open(helper: _Helper) -> None:
    """人可能已經看了好幾分鐘：等一下再按就好。一直沒好才收掉。"""
    request = helper.ask()
    helper.service.until.contact.hold()
    helper.service.tick()
    for state in ("online", "offline"):
        helper.service.state = state
        with pytest.raises(Refused) as caught:
            helper.press(request)
        assert caught.value.code == "run_wait"
        helper.service.until.contact.allow_for(600)
    assert helper.gate.current is not None
    helper.service.state = "online"
    helper.press(request)
    assert helper.codes() == [None]


def test_a_silence_that_lasts_closes_the_window_then(helper: _Helper) -> None:
    """期限過了就關，不是等 Touka 好了才突然關。"""
    helper.ask()
    helper.service.until.contact.hold()
    helper.clock.now += HOLD_SECONDS
    helper.service.tick()
    assert helper.gate.current is None
    assert helper.codes() == ["run_paused"]


def test_touka_taking_it_back_closes_the_window(helper: _Helper) -> None:
    helper.ask()
    helper.poll(cancelled=["job-1"])
    assert helper.gate.current is None
    assert helper.client.results == []
    assert helper.told() == ["run_withdrawn"]


def test_stopping_the_job_closes_the_window_and_says_so(helper: _Helper) -> None:
    helper.ask()
    payload = helper.maybe_answer(_reply("run_stop", {"run": "", "job": "job-1"}, job_id="job-2"))
    assert payload is not None
    assert payload["data"] == {"stopped": True, "by_person": False}
    assert helper.codes() == ["run_withdrawn"]
    assert helper.gate.current is None


def test_only_a_run_may_be_answered_later(helper: _Helper) -> None:
    """別的動作回 None 的話，Touka 會一直等。"""
    current = helper.lease.current()
    assert current is not None
    output = {"run": "run-1", "start": 0, "lease": current[0], "account": current[1]}
    for action, args in (("run_output", output), ("run_stop", {"run": "", "job": "j"})):
        assert helper.maybe_answer(_reply(action, args)) is not None


def _say_no(helper: _Helper, how: str) -> None:
    request = helper.ask()
    if how == "reject":
        helper.service.reject(request.job.id)
    elif how == "taken back":
        helper.poll(cancelled=[request.job.id])
        helper.service._cancelled.clear()
    else:
        helper.clock.now += MAX_DECISION_SECONDS
        helper.service.tick()
        helper.service.until.contact.allow_for(600)
        helper.watch.look_now()
    helper.clock.now += REJECT_COOLDOWN_SECONDS


@pytest.mark.parametrize("how", ["reject", "taken back"])
def test_three_times_no_pauses_what_a_person_has_to_press(helper: _Helper, how: str) -> None:
    for _ in range(3):
        assert helper.service.asks_paused_until is None
        _say_no(helper, how)
    assert helper.service.asks_paused_until is not None
    assert helper.service.open_paused_until is None
    assert helper.refusal(helper.run("helper_prompt")) == "asks_paused"
    assert helper.refusal(helper.run("yolo")) == "started", "照模式的照跑"
    helper.service.resume_requests()
    helper.ask()


def _flash(helper: _Helper, how: str) -> None:
    """Touka 自己讓視窗關掉，然後馬上又好了。"""
    helper.ask()
    if how == "401":
        good = helper.client.poll
        helper.client.poll = lambda **_kwargs: _raise(AuthLost())  # type: ignore[method-assign]
        helper.service.poll_once()
        helper.client.poll = good  # type: ignore[method-assign]
    elif how == "seen":
        helper.poll(host_mount_roots=["C:\\Users\\Me\\AppData\\Local"])
    elif how == "no mark":
        quiet = {**_reply("run", {}), "job": None, "host_mount_roots": list(helper.mounts)}
        del quiet["account"]
        helper.client.replies.append(parse_poll_response(quiet))
        helper.service.poll_once()
    else:
        helper.poll(host_mount_roots=["D:\\ComfyUI"])
    helper.service.tick()
    assert helper.gate.current is None
    helper.poll()
    helper.watch.look_now()
    helper.clock.now += REJECT_COOLDOWN_SECONDS


@pytest.mark.parametrize("how", ["401", "seen", "no mark", "mounted"])
def test_touka_cannot_keep_the_window_flashing(helper: _Helper, how: str) -> None:
    """不計次的話，置頂的視窗每 5 秒跳一次，也一直佔住關卡；關掉一定說一聲（DEV-B）。"""
    for times in range(3):
        assert helper.service.asks_paused_until is None
        _flash(helper, how)
        assert len(helper.told()) == times + 1
    assert helper.service.asks_paused_until is not None


@pytest.mark.parametrize("what", ["stop", "lease ended", "new lease"])
def test_what_a_person_did_is_not_counted(helper: _Helper, what: str) -> None:
    happens, _code = _AFTER_THE_WINDOW_OPENED[what]
    for _ in range(3):
        helper.ask()
        happens(helper)
        helper.service.tick()
        if helper.lease.current() is None:
            helper.start_lease()
        helper.clock.now += REJECT_COOLDOWN_SECONDS
    assert helper.service.asks_paused_until is None


def test_nobody_there_is_not_a_no(helper: _Helper) -> None:
    for _ in range(4):
        _say_no(helper, "nobody")
    assert helper.service.asks_paused_until is None
    assert helper.codes() == ["run_no_answer"] * 4
    assert helper.told() == ["run_no_answer"] * 4


def test_the_window_is_open_as_long_as_touka_waits(helper: _Helper) -> None:
    reply = helper.run("helper_prompt")
    reply["job"]["decide_within"] = 100.0
    helper.ask(reply)
    helper.clock.now += 100 - APPROVE_DELAY_SECONDS - 0.1
    helper.service.tick()
    assert helper.gate.current is not None
    helper.clock.now += 0.1
    helper.service.tick()
    assert helper.codes() == ["run_no_answer"]


@pytest.mark.parametrize("how", ["reject", "no answer", "gone"])
def test_the_main_window_never_waits_for_touka(helper: _Helper, how: str) -> None:
    """開不了執行緒也不在主視窗的執行緒上送：會卡住半分鐘，人按不到停止。"""
    request = helper.ask()
    helper.no_threads = True
    if how == "reject":
        helper.service.reject(request.job.id)
    elif how == "gone":
        helper.service.stop_programs()
    else:
        helper.clock.now += MAX_DECISION_SECONDS
    helper.service.tick()
    assert helper.client.results == []
    helper.no_threads = False
    helper.poll()
    assert len(helper.codes()) == 1


def test_an_approval_starts_the_count_again(helper: _Helper) -> None:
    for _ in range(2):
        _say_no(helper, "reject")
    helper.press(helper.ask())
    for _ in range(2):
        _say_no(helper, "reject")
    assert helper.service.asks_paused_until is None
    assert helper.codes() == ["run_rejected"] * 2 + [None] + ["run_rejected"] * 2


def test_trouble_after_the_press_is_told_to_both(helper: _Helper, monkeypatch) -> None:
    for exc, code in ((OSError(5, "x"), "io_error"), (KeyError("x"), "internal")):

        def broken(*_args: object, exc: Exception = exc) -> str:
            raise exc

        monkeypatch.setattr(helper.runs, "start", broken)
        helper.press(helper.ask())
        assert helper.codes()[-1] == code
        assert helper.told()[-1] == code


def test_without_a_thread_it_is_told_later(helper: _Helper) -> None:
    """按核准是在主視窗的執行緒上：不當場送，主視窗會卡住。"""
    request = helper.ask()
    helper.no_threads = True
    helper.press(request)
    assert helper.client.results == []
    assert helper.told()[-1] == "helper_busy"
    helper.no_threads = False
    helper.poll()
    assert helper.codes() == ["helper_busy"]
    helper.poll()
    assert helper.codes() == ["helper_busy"]


def test_started_but_not_told_is_not_called_a_failure(helper: _Helper) -> None:
    request = helper.ask()
    helper.client.lost = True
    helper.press(request)
    assert len(helper.runs.started) == 1
    assert helper.told() == [RUN_ASKING, RUN_STARTED, RUN_NOT_TOLD]


def test_another_pairing_hears_nothing_about_the_old_job(helper: _Helper) -> None:
    request = helper.ask()
    other = _Client(fingerprint="fp-2")

    def change() -> bool:
        helper.service.replace_client(other)  # type: ignore[arg-type]
        return True

    helper.client.touka_says = change
    helper.press(request)
    assert helper.runs.started == []
    assert (other.results, helper.client.results) == ([], [])


def test_another_pairing_is_not_asked_about_an_old_job(helper: _Helper) -> None:
    """換配對時指令先停掉了；剛好走到要問的那一步，也不問新的。"""
    helper.ask()
    other = _Client(fingerprint="fp-2")
    helper.service.replace_client(other)  # type: ignore[arg-type]
    assert not helper.service._confirm_run("job-1", "n" * 22)
    assert other.asked == []


def test_another_pairing_does_not_get_what_had_to_wait(helper: _Helper) -> None:
    request = helper.ask()
    helper.no_threads = True
    helper.press(request)
    helper.no_threads = False
    other = _Client(fingerprint="fp-2")
    helper.service.replace_client(other)  # type: ignore[arg-type]
    helper.client = other
    helper.poll()
    assert other.results == []


def test_changing_the_pairing_leaves_the_others_waiting(helper: _Helper, fs) -> None:
    """只收指令的視窗：搬移清單照舊留著。"""
    fs.add_file("D:\\Photos\\a.txt")
    items = {"items": [{"op": "delete", "path": "Photos/a.txt"}], "reason": "整理"}
    helper.poll(job=_reply("propose", items)["job"])
    helper.service.replace_client(_Client(fingerprint="fp-2"))  # type: ignore[arg-type]
    assert helper.gate.current is not None


@pytest.mark.parametrize("how", ["pairing", "turned away"])
def test_losing_the_pairing_closes_the_window_without_a_word(helper: _Helper, how: str) -> None:
    helper.ask()
    if how == "pairing":
        other = _Client(fingerprint="fp-2")
        helper.service.replace_client(other)  # type: ignore[arg-type]
        assert other.results == []
    else:
        helper.client.poll = lambda **_kwargs: _raise(AuthLost())  # type: ignore[method-assign]
        helper.service.poll_once()
    assert helper.gate.current is None
    assert helper.client.results == []
    assert helper.told() == ["run_cut_off"]


@pytest.mark.parametrize("how", ["pairing", "abandoned"])
def test_a_window_opened_at_that_very_moment_is_closed_too(
    helper: _Helper, monkeypatch, how: str
) -> None:
    """停了、正要收窗時，另一條執行緒剛好打開：還是收得到，舊工作的事不會送給新的 Touka（外部審查）。"""
    other = _Client(fingerprint="fp-2")
    lose = {
        "pairing": lambda: helper.service.replace_client(other),  # type: ignore[arg-type]
        "abandoned": helper.service._abandon_work,
    }[how]
    losing, offer = threading.Thread(target=lose, daemon=True), helper.gate.offer

    def late(*args: Any) -> None:
        losing.start()
        end = time.monotonic() + 10
        while not helper.runs.stops and time.monotonic() < end:
            time.sleep(0.01)
        time.sleep(0.2)
        offer(*args)

    monkeypatch.setattr(helper.gate, "offer", late)
    helper.poll(job=helper.run("helper_prompt")["job"])
    losing.join(10)
    assert helper.gate.current is None
    assert helper.told() == ["run_cut_off"]
    helper.service.tick()
    assert (other.results, helper.client.results) == ([], [])


def _raise(exc: Exception) -> PollResponse:
    raise exc


def test_the_helper_does_not_close_while_a_command_waits(helper: _Helper) -> None:
    request = helper.ask()
    assert helper.service.request_close() == CLOSE_BLOCKED
    helper.service.reject(request.job.id)
    assert helper.service.request_close() == CLOSE_NOW


# --- 告訴 Touka 租約與程式現在怎麼樣（ADR-0353 PR 7a） ---


def test_touka_is_told_how_the_lease_and_the_programs_are(helper: _Helper) -> None:
    current = helper.lease.current()
    assert current is not None
    program = {"run": "run-1", "stopping": False, "starting": False}
    helper.runs.programs["fp-1"] = ([program], [{"run": "run-0"}])
    helper.poll()
    report = helper.client.told[-1]
    assert set(report) == RUN_REPORT_FIELDS
    assert report["protocol"] == PROTOCOL_VERSION
    assert report["instance"] == helper.client.folders[-1]["instance"]
    assert (report["lease"]["state"], report["lease"]["id"]) == ("active", current[0])
    assert (report["running"], report["recent"]) == ([program], [{"run": "run-0"}])
    assert (report["blocked"], report["waiting"]) == ([], None)


def test_it_is_told_again_only_when_something_changes(helper: _Helper) -> None:
    helper.poll()
    before = len(helper.client.told)
    helper.poll()
    assert len(helper.client.told) == before
    helper.lease.end_now(REASON_STOPPED)
    helper.poll()
    assert helper.client.told[-1]["lease"]["state"] == "none"
    assert helper.client.told[-1]["lease"]["last_end"]["reason"] == REASON_STOPPED
    helper.clock.now += RUN_REPORT_SECONDS
    helper.poll()
    assert len(helper.client.told) == before + 2
    numbers = [report["revision"] for report in helper.client.told]
    assert numbers == sorted(set(numbers)), "Touka 靠它丟掉晚到的舊回報"


@pytest.mark.parametrize("how", ["press", "reject", "take back"])
def test_touka_is_told_which_job_waits_for_a_person(helper: _Helper, how: str) -> None:
    request = helper.ask()
    helper.poll()
    assert helper.client.told[-1]["waiting"] == request.job.id
    if how == "press":
        helper.press(request)
    elif how == "reject":
        helper.service.reject(request.job.id)
    helper.poll(cancelled=[request.job.id] if how == "take back" else [])
    helper.poll()
    assert helper.client.told[-1]["waiting"] is None


def test_the_next_pairing_is_told_nothing_of_the_last_one(helper: _Helper, fs) -> None:
    """程式、租約、等人按的搬移清單都是上一個人的（獨立審查）。"""
    fs.add_file("D:\\Photos\\a.txt")
    items = {"items": [{"op": "delete", "path": "Photos/a.txt"}], "reason": "整理"}
    program = {"run": "run-1", "stopping": True, "starting": False}
    helper.runs.programs["fp-1"] = ([program], [{"run": "run-0"}])
    helper.poll(job=_reply("propose", items)["job"])
    helper.poll()
    assert helper.client.told[-1]["waiting"] == "job-1"
    first, second = helper.client, _Client(fingerprint="fp-2")
    helper.service.replace_client(second)  # type: ignore[arg-type]
    helper.client = second
    helper.poll()
    assert helper.gate.current is not None, "視窗還在，只是不告訴新的"
    (report,) = second.told
    nothing = {"state": "none", "id": None, "remaining_seconds": None}
    assert report["lease"] == {**nothing, "paused": [], "last_end": None}
    assert (report["running"], report["recent"], report["waiting"]) == ([], [], None)
    # 同一個人貼回來：自己的看得到
    helper.service.replace_client(first)  # type: ignore[arg-type]
    helper.client = first
    helper.poll()
    assert first.told[-1]["lease"]["last_end"]["reason"] == "pairing"
    assert (len(first.told[-1]["running"]), first.told[-1]["waiting"]) == (1, "job-1")


def test_a_program_belongs_to_the_pairing_that_sent_the_job(helper: _Helper) -> None:
    """向 Touka 確認要等，這時配對換掉的話，不能算成新的那一個的。"""

    def change() -> bool:
        helper.client.fingerprint = "fp-2"
        return True

    helper.client.touka_says = change
    assert helper.maybe_answer(helper.run()) is None, "新的那一個沒問過，不告訴它"
    assert helper.runs.started[0].pairing == "fp-1"


def test_why_nothing_new_may_run_is_told(helper: _Helper) -> None:
    helper.runs.full = "run_too_many"
    helper.folder_verdict = Verdict(FOLDER_OPEN)
    helper.watch.look_now()
    helper.service._closing = True
    for _ in range(3):
        helper.service._count_ask_miss()
    helper.poll()
    report = helper.client.told[-1]
    assert report["blocked"] == [FOLDER_OPEN, "run_too_many", "helper_closing", "asks_paused"]
    assert (report["lease"]["state"], report["lease"]["paused"]) == ("paused", [FOLDER_OPEN])


@pytest.mark.parametrize("failure", [AuthLost(), NotTouka(), ConnectionLost(), ProtocolError()])
@pytest.mark.parametrize("status", [200, 404, 500])
def test_after_a_failed_poll_it_is_told_again(
    helper: _Helper, status: int, failure: Exception
) -> None:
    """Touka 更新之後馬上有；上一版沒有這個入口也不用再等 10 分鐘。"""
    helper.client.says = lambda: status
    helper.clock.now += OLD_TOUKA_SECONDS
    helper.poll()
    before, poll = len(helper.client.told), helper.client.poll
    helper.client.poll = lambda **_kwargs: _raise(failure)  # type: ignore[method-assign]
    assert not helper.service.poll_once()
    helper.client.poll = poll  # type: ignore[method-assign]
    helper.poll()
    assert len(helper.client.told) == before + 1


def test_the_same_pairing_on_another_port_is_told_at_once(helper: _Helper) -> None:
    helper.poll()
    other = _Client()
    helper.service.replace_client(other)  # type: ignore[arg-type]
    helper.client = other
    helper.poll()
    assert len(other.told) == 1


def test_a_report_that_was_on_its_way_does_not_hold_up_the_new_connection(helper: _Helper) -> None:
    """送到一半換了連接埠：舊連線沒送到，新的照樣馬上送（獨立審查）。"""
    first, other = helper.client, _Client()

    def switch() -> int:
        helper.service.replace_client(other)  # type: ignore[arg-type]
        return 0

    before, first.says = len(first.told), switch
    helper.poll()
    helper.client = other
    helper.poll()
    assert (len(first.told), len(other.told)) == (before + 1, 1)


def test_the_old_connection_is_told_only_its_own(helper: _Helper, monkeypatch) -> None:
    """poll 完、還沒回報就換了配對：送出的還是舊的那個連線，只能有它自己的。"""
    program = {"run": "run-9", "stopping": False, "starting": False}
    helper.runs.programs["fp-2"] = ([program], [])
    first, second = helper.client, _Client(fingerprint="fp-2")
    folders = helper.service._report_folders

    def switch(client: Any) -> None:
        folders(client)
        helper.service.replace_client(second)  # type: ignore[arg-type]

    monkeypatch.setattr(helper.service, "_report_folders", switch)
    before = len(first.told)
    helper.poll()
    assert [report["running"] for report in first.told[before:]] == [[]]


@pytest.mark.parametrize("broken", ["touka", "runs"])
def test_a_report_that_goes_wrong_does_not_stop_anything(
    helper: _Helper, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, broken: str
) -> None:
    helper.poll()
    helper.clock.now += RUN_REPORT_SECONDS
    if broken == "touka":
        helper.client.says = lambda: 1 // 0
    else:
        monkeypatch.setattr(helper.runs, "told_to", lambda _pairing: 1 // 0)
    helper.poll()
    assert helper.service.state == STATE_ONLINE
    assert "reporting the programs failed" in caplog.text
    told = len(helper.client.told)
    helper.client.says = lambda: 200
    helper.poll()
    assert len(helper.client.told) == told, "隔一陣子才再試"
    assert helper.refusal(helper.run()) == "started"
