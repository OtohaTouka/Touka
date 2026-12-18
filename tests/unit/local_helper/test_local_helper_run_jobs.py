"""跑程式的工作（ADR-0353 PR 4c-1）：收得到、照順序核對，這一版最後一律拒絕。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pytest
from touka_local import run_jobs
from touka_local.approval import ApprovalGate
from touka_local.cage_folder import new_cage_name
from touka_local.cages import Cage
from touka_local.exec_records import ExecRecords
from touka_local.executable_scan import ScanResult
from touka_local.grants import Environment, GrantBook
from touka_local.lease import REASON_STOPPED
from touka_local.operations import Operations
from touka_local.protocol import (
    ACTIONS,
    RUN_ACTIONS,
    ProtocolError,
    parse_poll_response,
)
from touka_local.run_until import RunUntil
from touka_local.service import (
    CLOSE_BLOCKED,
    CLOSE_NOW,
    CONTACT_LIMIT_SECONDS,
    HelperService,
    connect_lease,
)
from touka_local.signing import run_digest, sign_decision, sign_run
from touka_local.touka_folder import FOLDER_OPEN, FOLDER_UNREADABLE, FolderWatch, Verdict

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from touka_local.protocol import PollResponse
    from touka_local.run_until import RunWindow

KEY = bytes(range(32))
MARK = "a" * 64
ARGS = {
    "command": "python main.py",
    "folder": "ComfyUI",
    "path": "D:\\ComfyUI",
    "subfolder": "",
    "lease": "L" * 22,
    "account": MARK,
    "soul": "soul",
    "conversation": "c-1",
    "reasons": "",
}


def _reply(action: str, args: dict[str, Any], decision: object = None) -> dict[str, Any]:
    """Touka 回 poll 的原始內容，經真的解析。帳號標記每次都帶。"""
    return {
        "job": {
            "id": "job-1",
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
    by: str = "auto_review", nonce: str = "n" * 22, key: bytes = KEY, **changes: str
) -> dict[str, Any]:
    """Touka 蓋好章的 ``run``。``changes`` 改 ``args``，章跟著重蓋。"""
    args = {**ARGS, **changes}
    digest = run_digest(args)
    stamp = sign_run(key, job_id="job-1", nonce=nonce, digest=digest, decided_by=by)
    decision = {"nonce": nonce, "digest": digest, "decided_by": by, "signature": stamp}
    return _reply("run", args, decision)


@dataclass
class _Client:
    results: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    replies: list[PollResponse] = field(default_factory=list)
    confirmed: list[str] = field(default_factory=list)
    # 向 Touka 確認 ``run``：問過哪些、怎麼回
    asked: list[tuple[str, str]] = field(default_factory=list)
    touka_says: Callable[[], bool] = lambda: True

    def pairing_fingerprint(self) -> str:
        return "fp-1"

    def poll(self, *, lease: tuple[str, int] | None) -> PollResponse:
        return self.replies.pop(0)

    def confirm(self, job_id: str) -> bool:
        self.confirmed.append(job_id)
        return True

    def confirm_run(self, job_id: str, nonce: str) -> bool:
        self.asked.append((job_id, nonce))
        return self.touka_says()

    def result(self, job_id: str, payload: dict[str, Any]) -> bool:
        self.results.append((job_id, payload))
        return True

    def report_folders(self, _payload: dict[str, Any]) -> bool:
        return True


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
        self.grants = GrantBook(
            tmp_path / "g.json",
            fs=fs,
            env=env,
            drive_type=lambda _a: "fixed",
            clock=clock,
            exec_locations=lambda _path, _also: None,
            exec_records=records,
            cage_ready=lambda _cage: self.cage_ready,
        )
        self.grants.set_mount_roots(self.mounts)
        for path in (ARGS["path"], "D:\\Photos"):
            fs.add_dir(path)
        self.grants.add("D:\\Photos", writable=True)
        # 開放成可以跑程式：名單這一半做的事（籠子那一半在 test_local_helper_cage.py）
        scan = ScanResult(ARGS["path"], clock.now, 1, (), (), (), ())
        cage = Cage(new_cage_name(), ARGS["path"], 1, 1)
        self.grants.begin_executable(cage, scan, None)
        records.save_baseline(scan)
        self.grants.finish_executable(cage.name, None)
        until = RunUntil(mono=clock, wall=self._wall)
        # 主視窗每一輪都會續；這裡沒有主視窗
        until.window.allow_for(1e9)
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
            spawn=lambda work: work(),
            folder_problem=self.watch.problem,
            folder_now=self.watch.look_for_a_job,
            decision_key=lambda: self.pairing_key,
            following=lambda: self.following,
            until=until,
        )
        self.lease = connect_lease(
            self.service, tmp_path / "lease.json", wall=self._wall, mono=clock
        )
        # 連上過一次、看過 Touka 資料夾，人開了租約
        self.poll()
        self.watch.tick()
        self.start_lease()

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
        """這件工作為什麼被拒。每一種都要有寫給靈魂看的說明，不能是通用的那一句。"""
        payload = self.answer(reply)
        assert payload["status"] == "refused"
        assert payload["message"] != "The local helper refused this request."
        return payload["code"]

    def answer(self, reply: dict[str, Any]) -> dict[str, Any]:
        """送一件工作進去，拿它回報的結果。"""
        reply = {**reply, "host_mount_roots": list(self.mounts)}
        self.client.replies.append(parse_poll_response(reply))
        self.service.poll_once()
        (job_id, payload) = self.client.results.pop()
        assert job_id == "job-1"
        return payload


@pytest.fixture
def helper(fs, trash, clock, tmp_path: Path) -> _Helper:
    return _Helper(fs, trash, clock, tmp_path)


def test_the_run_actions_are_kept_apart_from_the_shared_list() -> None:
    assert RUN_ACTIONS == ("run", "run_output", "run_stop")
    assert not set(RUN_ACTIONS) & set(ACTIONS)


@pytest.mark.parametrize("action", ["run_output", "run_stop"])
def test_asking_about_a_program_is_not_supported_yet(helper: _Helper, action: str) -> None:
    payload = helper.answer(_reply(action, {"run": "r1"}))
    assert (payload["status"], payload["code"]) == ("refused", "not_supported")


@pytest.mark.parametrize("action", ["run_output", "run_stop"])
def test_only_run_itself_may_carry_a_decision(helper: _Helper, action: str) -> None:
    payload = helper.answer(_reply(action, {"run": "r1"}, {"nonce": "x"}))
    assert payload["code"] == "bad_request"


def test_other_unknown_actions_are_still_turned_away() -> None:
    with pytest.raises(ProtocolError):
        parse_poll_response(_reply("run_anything", {}))


# --- run：格式、指令、模式、章 ---


def test_a_good_job_goes_all_the_way_and_is_still_refused(helper: _Helper) -> None:
    """這一版還不會跑任何程式；也不走搬移檔案用的那個沒有章的確認。"""
    assert helper.refusal(helper.run()) == "not_supported"
    assert helper.client.confirmed == []
    assert helper.client.asked == [("job-1", f"{1:022}")]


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
    assert helper.refusal(helper.run(subfolder="custom_nodes/my node")) == "not_supported"


def test_the_command_is_checked_first(helper: _Helper) -> None:
    helper.following = False
    assert helper.refusal(_run(command="echo \u202e1")) == "run_command_text"
    assert helper.refusal(_run(command="")) == "run_command_size"


def test_without_the_switch_every_command_needs_the_window(helper: _Helper) -> None:
    """「照 Touka 的模式核准」沒勾：要人在小幫手的視窗按，PR 4d 才有那個視窗。"""
    helper.following = False
    assert helper.refusal(_run()) == "run_needs_window"


@pytest.mark.parametrize("by", ["auto_review", "yolo"])
def test_the_two_modes_are_taken(helper: _Helper, by: str) -> None:
    assert helper.refusal(helper.run(by)) == "not_supported"


def test_what_a_person_has_to_press_waits_for_the_window(helper: _Helper) -> None:
    assert helper.refusal(_run("helper_prompt")) == "run_needs_window"
    assert helper.refusal(_run("helper_prompt", reasons="first_use,long_text")) == (
        "run_needs_window"
    )
    # 有要人按的原因，卻說是照模式決定的：照樣要人按
    assert helper.refusal(_run("yolo", reasons="first_use")) == "run_needs_window"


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
    assert helper.refusal(helper.run()) == "not_supported"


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
    assert helper.refusal(helper.run()) == "not_supported"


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
    assert helper.refusal(helper.run(folder="COMFYUI", path="d:\\comfyui")) == "not_supported"


def test_an_ordinary_open_folder_does_not_run_programs(helper: _Helper) -> None:
    reply = helper.run(folder="Photos", path="D:\\Photos")
    assert helper.refusal(reply) == "run_not_executable"


def test_a_folder_taken_back_is_gone(helper: _Helper) -> None:
    helper.grants.remove("ComfyUI")
    assert helper.refusal(helper.run()) == "not_open"


def test_a_cage_that_no_longer_fits_the_folder_stops_it(helper: _Helper) -> None:
    helper.cage_ready = False
    assert helper.refusal(helper.run()) == "run_folder_paused"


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
    assert helper.refusal(helper.run()) == "not_supported"


def test_nothing_new_starts_while_the_helper_is_closing(helper: _Helper, fs) -> None:
    assert helper.service.request_close() == CLOSE_NOW
    assert helper.refusal(helper.run()) == "helper_closing"
    # 關到一半來了一份要人決定的清單：不關了，程式照收
    fs.add_file("D:\\Photos\\a.txt")
    items = {"items": [{"op": "delete", "path": "Photos/a.txt"}], "reason": "整理"}
    helper.poll(job=_reply("propose", items)["job"])
    assert helper.service.request_close() == CLOSE_BLOCKED
    assert helper.refusal(helper.run()) == "not_supported"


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
    helper.following = True
    codes.append(helper.refusal(helper.run(key=bytes(32), **wrong)))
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
        "run_needs_window",
        "bad_signature",
        "run_other_lease",
        "not_open",
        "run_folder_paused",
        "run_touka_folder",
        "helper_closing",
        "run_not_confirmed",
        "not_supported",
    ]


# --- run：一次性號碼、向 Touka 確認 ---


@pytest.mark.parametrize("answer", [True, False])
def test_a_number_is_spent_once_touka_has_been_asked(helper: _Helper, answer: bool) -> None:
    helper.client.touka_says = lambda: answer
    reply = helper.run()
    assert helper.refusal(reply) == ("not_supported" if answer else "run_not_confirmed")
    assert helper.refusal(reply) == "run_repeated"
    assert len(helper.client.asked) == 1


def test_a_number_refused_before_asking_can_be_used_again(helper: _Helper) -> None:
    reply = helper.run()
    helper.folder_verdict = Verdict(FOLDER_UNREADABLE)
    assert helper.refusal(reply) == "run_touka_folder"
    helper.folder_verdict = Verdict(None)
    assert helper.refusal(reply) == "not_supported"


def test_the_same_number_twice_at_the_same_time_only_counts_once(helper: _Helper) -> None:
    """第一件還在核對，第二件就進來：號碼是當場佔住的，不是最後才記。"""
    reply = helper.run()
    codes: list[str] = []

    def again() -> None:
        helper.looking = lambda: None
        codes.append(helper.refusal(reply))

    helper.looking = again
    codes.append(helper.refusal(reply))
    assert codes == ["run_repeated", "not_supported"]
    assert len(helper.client.asked) == 1


def test_only_so_many_spent_numbers_are_remembered(helper: _Helper, monkeypatch) -> None:
    """記憶體有上限；忘掉的舊號碼再送，Touka 也不會再說要。"""
    monkeypatch.setattr(run_jobs, "REMEMBERED_NUMBERS", 2)
    replies = [helper.run() for _ in range(3)]
    for reply in replies:
        assert helper.refusal(reply) == "not_supported"
    assert helper.refusal(replies[2]) == "run_repeated"
    assert helper.refusal(replies[1]) == "run_repeated"
    assert helper.refusal(replies[0]) == "not_supported"


def test_a_number_being_checked_is_never_forgotten(helper: _Helper, monkeypatch) -> None:
    """上限只算用過的：還在等 Touka 回答的號碼不會被擠掉，同一張章進不來第二次。"""
    monkeypatch.setattr(run_jobs, "REMEMBERED_NUMBERS", 1)
    first = helper.run()
    codes: list[str] = []

    def meanwhile() -> bool:
        helper.client.touka_says = lambda: True
        codes.extend(helper.refusal(helper.run()) for _ in range(3))
        codes.append(helper.refusal(first))
        return True

    helper.client.touka_says = meanwhile
    assert helper.refusal(first) == "not_supported"
    assert codes == ["not_supported"] * 3 + ["run_repeated"]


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
