"""跑程式的工作（ADR-0353 PR 4c-1）：收得到、照順序核對，這一版最後一律拒絕。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pytest
from touka_local.approval import ApprovalGate
from touka_local.grants import Environment, GrantBook
from touka_local.operations import Operations
from touka_local.protocol import (
    ACTIONS,
    RUN_ACTIONS,
    ProtocolError,
    parse_poll_response,
)
from touka_local.service import HelperService
from touka_local.signing import run_digest, sign_decision, sign_run

if TYPE_CHECKING:
    from pathlib import Path

    from touka_local.protocol import PollResponse

KEY = bytes(range(32))
ARGS = {
    "command": "python main.py",
    "folder": "ComfyUI",
    "path": "D:\\ComfyUI",
    "subfolder": "",
    "lease": "L" * 22,
    "account": "a" * 64,
    "soul": "soul",
    "conversation": "c-1",
    "reasons": "",
}


def _reply(action: str, args: dict[str, Any], decision: object = None) -> dict[str, Any]:
    """Touka 回 poll 的原始內容，經真的解析。"""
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

    def pairing_fingerprint(self) -> str:
        return "fp-1"

    def poll(self, *, lease: tuple[str, int] | None) -> PollResponse:
        return self.replies.pop(0)

    def confirm(self, job_id: str) -> bool:
        self.confirmed.append(job_id)
        return True

    def result(self, job_id: str, payload: dict[str, Any]) -> bool:
        self.results.append((job_id, payload))
        return True

    def report_folders(self, _payload: dict[str, Any]) -> bool:
        return True


class _Helper:
    """真的 service 接假的連線。"""

    def __init__(self, fs, trash, clock, tmp_path: Path) -> None:
        self.client = _Client()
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
        self.grants = GrantBook(tmp_path / "g.json", fs=fs, env=env, drive_type=lambda _a: "fixed")
        self.service = HelperService(
            client=self.client,
            operations=Operations(
                fs=fs, grants=self.grants, trash=trash, clock=clock, journal_dir=tmp_path / "j"
            ),
            gate=ApprovalGate(clock=clock),
            grants=self.grants,
            clock=clock,
            spawn=lambda work: work(),
            folder_problem=lambda: None,
            decision_key=lambda: self.pairing_key,
            following=lambda: self.following,
        )

    def refusal(self, reply: dict[str, Any]) -> str:
        """這件工作為什麼被拒。每一種都要有寫給靈魂看的說明，不能是通用的那一句。"""
        payload = self.answer(reply)
        assert payload["status"] == "refused"
        assert payload["message"] != "The local helper refused this request."
        return payload["code"]

    def answer(self, reply: dict[str, Any]) -> dict[str, Any]:
        """送一件工作進去，拿它回報的結果。"""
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
    assert helper.refusal(_run()) == "not_supported"
    assert helper.client.confirmed == []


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
    assert helper.refusal(_run(subfolder="custom_nodes/my node")) == "not_supported"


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
    assert helper.refusal(_run(by)) == "not_supported"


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
