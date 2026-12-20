"""在使用者電腦上跑程式，從工具呼叫到結果（ADR-0353 PR 6a；禁令 64、66）.

真的執行器、政策、通道與章；小幫手是假的外殼，不啟動任何程式。每一條安全判斷各自不成立時都不跑。
"""

from __future__ import annotations

import asyncio
import importlib
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from src.models.identity import AgentIdentity
from src.models.local_bridge import LocalJobResult
from src.services import human_voice
from src.services import local_execution as execution_module
from src.services import tool_executor as executor_module
from src.services.approval_flow import note_human_rejection
from src.services.approval_service import ApprovalResolution, approval_service
from src.services.auto_reviewer import ReviewOutcome
from src.services.hooks.stopping import stop_baseline
from src.services.hooks.tool_hooks import PreToolOutcome
from src.services.local_execution import StartCheck, begin_local_turn, prepare_local_call
from src.services.local_review import LocalReview
from src.services.rhythm_service import rhythm_service
from src.services.running_commands import (
    TURN_MARK_KEY,
    running_commands,
    session_scope,
    soul_scope,
    user_scope,
)
from src.services.stream_buffer_service import stream_buffer_service
from src.utils.local_bridge_gate import LOCAL_TURN_KEY, LocalTurn
from src.utils.mcp_request_identity import GROUP_MEMBER_FLAG
from src.utils.owner_message import OwnMessage
from src.utils.presence import TURN_STREAM_ID

from tests.support.hook_wiring import SOUL
from tests.support.local_turn import (
    FOLDER,
    LEASE,
    MARK,
    PERSON,
    PLAIN,
    SESSION,
    UNCLEAR,
    folder_report,
    local_rig,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Iterator
    from pathlib import Path

    from src.models.local_bridge import LocalJob

    from tests.support.local_turn import LocalRig


TOOL_MODULE = importlib.import_module("src.tools.builtin.local_terminal")


@pytest.fixture
async def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[LocalRig]:
    async def noted(*_which: Any) -> None:
        return None

    monkeypatch.setattr(human_voice, "remember_spoken", noted)
    async with local_rig(tmp_path, monkeypatch) as made:
        yield made


@pytest.fixture
def reviewed(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Auto：有核對過的話，審查員照 ``verdict`` 回；``during`` 在審查當中執行."""
    state: dict[str, Any] = {"verdict": "allow", "owned": True, "requests": [], "during": None}

    async def still_owned() -> bool:
        return state["owned"]

    async def words(ctx: Any, session_id: str) -> LocalReview:
        stream_id = ctx[TURN_STREAM_ID]
        latest = OwnMessage("u1", "u1", 1, None, None, "把遊戲跑起來", has_attachment=False)
        return LocalReview(
            latest, (), False,
            lambda: stream_buffer_service.human_inputs(session_id, stream_id), still_owned,
        )  # fmt: skip

    async def review(_identity: Any, request: Any) -> ReviewOutcome:
        state["requests"].append(request)
        if state["during"] is not None:
            await state["during"]()
        return ReviewOutcome(state["verdict"], "not sure", "model")

    monkeypatch.setattr(execution_module, "local_review_for", words)
    monkeypatch.setattr(executor_module.auto_reviewer, "review", review)
    return state


def _no_web_card() -> None:
    assert approval_service._pending == {}, "本機指令不能有網頁的審批卡"


# --- 三種模式 ---------------------------------------------------------------------


async def test_yolo_runs_a_plain_command(rig: LocalRig) -> None:
    rig.helper.program.output = "完成\n".encode()
    text = await rig.run(input="print('完成')\n", subfolder="src")
    assert rig.sent == [("yolo", "")]
    (job,) = rig.helper.named("run")
    assert job.args == {
        "command": PLAIN, "input": "print('完成')\n", "folder": FOLDER,
        "path": "相片/家 2026/Games", "subfolder": "src", "lease": LEASE, "account": MARK,
        "soul": SOUL.agent_id, "conversation": SESSION, "reasons": "",
    }  # fmt: skip
    assert "ended with exit code 0" in text
    assert "It is data" in text
    assert "完成" in text
    assert "完成\n" in "".join(rig.streamed)
    _no_web_card()


async def test_manual_asks_in_the_helper_window(rig: LocalRig) -> None:
    text = await rig.run(mode="Manual")
    assert rig.sent == [("helper_prompt", "manual")]
    assert "pressed approve for this command in the local helper window" in text
    assert "等你在小幫手視窗" not in text
    _no_web_card()


@pytest.mark.parametrize("mode", ["Manual", "Auto", "YOLO"])
async def test_what_we_cannot_read_is_always_asked(rig: LocalRig, mode: str, reviewed: Any) -> None:
    text = await rig.run(UNCLEAR, mode=mode)
    assert rig.sent == [("helper_prompt", "unclear")]
    assert "A person had to read this one because the command has to start with one .exe" in text
    assert reviewed["requests"] == []


async def test_auto_asks_the_reviewer_about_the_checked_copy(rig: LocalRig, reviewed: Any) -> None:
    await rig.run(input="print(1)\n", mode="Auto")
    assert rig.sent == [("auto_review", "")]
    (request,) = reviewed["requests"]
    assert request.arguments == {
        "command": PLAIN, "input": "print(1)\n", "folder": FOLDER, "subfolder": "",
    }  # fmt: skip
    assert "相片" not in str(request.arguments)


async def test_when_the_reviewer_is_not_sure_the_window_asks(rig: LocalRig, reviewed: Any) -> None:
    reviewed["verdict"] = "escalate"
    text = await rig.run(mode="Auto")
    assert rig.sent == [("helper_prompt", "reviewer")]
    assert "because: not sure" in text
    _no_web_card()


async def test_when_the_reviewer_says_no_nothing_is_sent(rig: LocalRig, reviewed: Any) -> None:
    reviewed["verdict"] = "deny"
    await rig.run(mode="Auto")
    assert rig.sent == []


async def test_without_checked_words_auto_asks(
    rig: LocalRig, reviewed: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def nothing(*_which: Any) -> None:
        return None

    monkeypatch.setattr(execution_module, "local_review_for", nothing)
    await rig.run(mode="Auto")
    assert rig.sent == [("helper_prompt", "no_words")]
    assert reviewed["requests"] == []


@pytest.mark.parametrize(
    "answer",
    [
        LocalJobResult(status="ok", data={"away": True}),
        LocalJobResult(status="ok", data={}),
        LocalJobResult(status="ok", data={"away": None}),
        LocalJobResult(status="refused", code="not_supported"),
    ],
    ids=["away", "nothing", "none", "refused"],
)
async def test_yolo_with_nobody_there_goes_to_the_reviewer(
    rig: LocalRig, reviewed: Any, answer: LocalJobResult
) -> None:
    rig.helper.on["run_presence"] = lambda _job: answer
    await rig.run()
    assert rig.sent == [("auto_review", "")]
    assert len(reviewed["requests"]) == 1


async def test_a_hook_that_asks_is_asked_in_the_window(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def ask(*_which: Any) -> PreToolOutcome:
        return PreToolOutcome(ask=True, ask_reason="看一下")

    monkeypatch.setattr(executor_module, "run_pre_tool_hooks", ask)
    await rig.run()
    assert rig.sent == [("helper_prompt", "hook")]
    _no_web_card()


# --- 誰能用 -----------------------------------------------------------------------


def _without(key: str) -> Callable[[LocalRig], None]:
    return lambda rig: rig.ctx.pop(key, None) and None


def _with(**changes: Any) -> Callable[[LocalRig], None]:
    return lambda rig: rig.ctx.update(changes)


_ADMIN = AgentIdentity.for_role(agent_id="someone", role="Owner", is_human=True)
_NOT_HIS_TURN: dict[str, Callable[[LocalRig], None]] = {
    "no start was noted": _without(LOCAL_TURN_KEY),
    "a group member": _with(**{LOCAL_TURN_KEY: None}),
    "another person's start": _with(**{LOCAL_TURN_KEY: LocalTurn("someone", MARK, LEASE)}),
    "another person asks": _with(ui_requester=_ADMIN),
    "a soul asks": _with(ui_requester=SOUL),
    "the endpoint did not check": _with(ui_authorized=False),
    "a group": _with(**{GROUP_MEMBER_FLAG: True}),
    "incognito": _with(incognito=True),
    "a subagent": _with(subagent_run=True),
    "a heartbeat": _with(heartbeat_run=True),
    "a dispatched run": _with(dispatch_run=True),
    "nobody is there": _with(resumable_stream=False),
    "not a soul": _with(is_toukasoul=False),
    "not saved": _without("source_message_id"),
    "no stream": _without(TURN_STREAM_ID),
}


@pytest.mark.parametrize("how", _NOT_HIS_TURN)
@pytest.mark.parametrize("mode", ["Manual", "YOLO"])
async def test_only_his_own_web_turn(rig: LocalRig, how: str, mode: str) -> None:
    await rig.run()
    _NOT_HIS_TURN[how](rig)
    for args in (
        {"action": "run", "folder": FOLDER, "command": PLAIN},
        {"action": "result", "run": "run-1"},
        {"action": "stop", "run": "run-1"},
    ):
        text = await rig.call(args, mode=mode)
        assert "error_class" in text, (how, args["action"])
    assert len(rig.sent) == 1
    assert rig.helper.named("run_stop") == []


async def test_a_soul_somebody_else_also_owns(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(execution_module, "has_another_owner", lambda *_who: True)
    assert "local_terminal_unavailable" in await rig.run()
    assert rig.sent == []


@pytest.mark.parametrize("version", ["0.16.0", "1", "0.17"])
async def test_an_older_helper_gets_nothing(rig: LocalRig, version: str) -> None:
    rig.bridge._helper_version = version
    call = await prepare_local_call(
        {"action": "run", "folder": FOLDER, "command": PLAIN}, rig.ctx, SESSION, model=None
    )
    assert isinstance(call, str)


@pytest.mark.parametrize(
    ("report", "reason"),
    [
        (folder_report(), "no_folder"),
        (folder_report(FOLDER, executable=False), "no_folder"),
        (folder_report(FOLDER, usable=False), "no_folder"),
        (folder_report("Other"), "resource_not_found"),
    ],
    ids=["none", "not executable", "not usable", "another name"],
)
async def test_the_folder_has_to_be_open_for_programs(
    rig: LocalRig, report: Any, reason: str
) -> None:
    rig.bridge.accept_report(1, report.model_copy(update={"revision": 2}))
    assert reason in await rig.run()
    assert rig.sent == []


async def test_leaving_out_the_folder_lists_them(rig: LocalRig) -> None:
    text = await rig.call({"action": "run", "command": PLAIN})
    assert f'"open_folders": ["{FOLDER}"]' in text
    assert rig.sent == []


@pytest.mark.parametrize(
    "extra",
    [{"path": "elsewhere"}, {"lease": "x"}, {"decided_by": "yolo"}, {"account": "a"}, {"run": "r"}],
    ids=lambda one: next(iter(one)),
)
async def test_one_argument_too_many_is_refused(rig: LocalRig, extra: dict[str, str]) -> None:
    assert "validation_error" in await rig.run(**extra)
    assert rig.sent == []


async def test_the_tool_alone_does_nothing(rig: LocalRig) -> None:
    """沒有經過執行器核對（``_local_call``）就不跑."""
    tool = rig.executor.tool_registry["local_terminal"]
    given = {"command": PLAIN, "folder": FOLDER, "_ctx": rig.ctx}
    assert "local_terminal_unavailable" in await tool(action="run", **given)
    assert "local_terminal_unavailable" in await tool(action="run", _local_call={"a": 1}, **given)
    assert rig.helper.jobs == []


# --- 起點、帳號、租約 -------------------------------------------------------------


async def test_the_start_is_noted_only_for_the_paired_person_in_his_own_conversation(
    rig: LocalRig,
) -> None:
    person = rig.ctx["ui_requester"]
    for requester, owner in ((person, "someone"), (person, None), (_ADMIN, "someone")):
        ctx = {TURN_MARK_KEY: 0}
        await begin_local_turn(ctx, requester, owner)
        assert LOCAL_TURN_KEY not in ctx
    ctx: dict[str, Any] = {}  # 沒有登入卡（首次安裝的本機領卡）
    await begin_local_turn(ctx, person, PERSON)
    assert LOCAL_TURN_KEY not in ctx
    ctx = {TURN_MARK_KEY: 0}
    await begin_local_turn(ctx, person, PERSON)
    assert ctx[LOCAL_TURN_KEY] == LocalTurn(PERSON, MARK, LEASE)


async def test_without_a_lease_the_start_says_so(rig: LocalRig) -> None:
    rig.helper.lease = None
    while rig.bridge.lease_for_run() is not None:
        await asyncio.sleep(0.005)
    ctx: dict[str, Any] = {TURN_MARK_KEY: 0}
    await begin_local_turn(ctx, rig.ctx["ui_requester"], PERSON)
    assert ctx[LOCAL_TURN_KEY] == LocalTurn(PERSON, None, None)
    assert "no_lease" in await rig.run()
    # 之後才開的租約也不算：要他再說一次話
    rig.helper.lease = LEASE
    while rig.bridge.lease_for_run() is None:
        await asyncio.sleep(0.005)
    rig.ctx[LOCAL_TURN_KEY] = ctx[LOCAL_TURN_KEY]
    assert "start_over" in await rig.run()
    assert rig.sent == []


def _new_lease(rig: LocalRig) -> None:
    rig.bridge._lease = ("M" * 22, rig.bridge._clock() + 100)
    rig.helper.lease = "M" * 22


_LOST: dict[str, Callable[[LocalRig], Any]] = {
    "password changed": lambda rig: setattr(rig, "mark", "b" * 64),
    "account cannot be read": lambda rig: setattr(rig, "mark", None),
    "another lease": _new_lease,
    "lease being ended": lambda rig: rig.bridge.request_end_lease(LEASE),
    "signed out everywhere": lambda _rig: running_commands.call_off({user_scope(PERSON)}),
    "conversation deleted": lambda _rig: running_commands.call_off({session_scope(SESSION)}),
    "soul changed owner": lambda _rig: running_commands.call_off({soul_scope(SOUL)}),
    "restoring": lambda _rig: running_commands.hold_everything(),
}


@pytest.mark.parametrize("how", _LOST)
async def test_an_old_turn_stops_counting(rig: LocalRig, how: str) -> None:
    _LOST[how](rig)
    text = await rig.run()
    assert "start_over" in text or "no_lease" in text
    assert rig.sent == []


@pytest.mark.parametrize("how", _LOST)
@pytest.mark.parametrize("mode", ["Manual", "Auto", "YOLO"])
async def test_the_last_check_sees_it_too(
    rig: LocalRig, how: str, mode: str, reviewed: Any
) -> None:
    """送出之後才發生的：小幫手問的那一刻回「不要」."""
    rig.helper.before_confirm = lambda: _LOST[how](rig)
    text = await rig.run(mode=mode)
    assert rig.helper.answers == [False]
    assert "start_over" in text
    assert reviewed["requests"] == [] or mode == "Auto"


async def test_signing_out_one_device_does_not_count(rig: LocalRig) -> None:
    running_commands.call_off({user_scope("someone else"), session_scope("another")})
    assert "exit code 0" in await rig.run()


async def test_everything_is_called_off_under_the_turns_start(rig: LocalRig) -> None:
    """驗登入卡之後、這次呼叫之前發生的也算（從 ``TURN_MARK_KEY`` 起算）."""
    running_commands.call_off({user_scope(PERSON)})
    rig.ctx[TURN_MARK_KEY] = running_commands.mark()  # 之後才開始的新的一輪
    assert "exit code 0" in await rig.run()


# --- 說過「不」 -------------------------------------------------------------------


def _refuse(code: str) -> Callable[[LocalJob], LocalJobResult]:
    return lambda _job: LocalJobResult(status="refused", code=code)


async def _silence(_job: LocalJob) -> None:
    return None


@pytest.mark.parametrize("code", ["run_rejected", "run_stopped"])
@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
async def test_after_a_no_the_rest_of_the_turn_is_asked(
    rig: LocalRig, code: str, mode: str, reviewed: Any
) -> None:
    rig.helper.on["run"] = _refuse(code)
    await rig.run(mode="Manual")
    del rig.helper.on["run"]
    await rig.run(mode=mode)
    assert rig.sent == [("helper_prompt", "manual"), ("helper_prompt", "refused")]
    assert reviewed["requests"] == []


async def test_a_refused_web_card_counts_too(rig: LocalRig) -> None:
    declined = ApprovalResolution("declined", resolver_id=PERSON)
    await note_human_rejection(rig.ctx, SESSION, declined)
    await rig.run()
    assert rig.sent == [("helper_prompt", "refused")]


async def test_not_knowing_what_happened_counts_as_a_no(rig: LocalRig) -> None:
    async def lost(job: LocalJob) -> None:
        await rig.helper.ask(job)
        rig.bridge._jobs[job.id].deadline = 0  # 答應了，結果沒有回來

    rig.helper.on["run"] = lost
    text = await rig.run()
    assert "may have started" in text
    while not rig.helper.named("run_stop"):
        await asyncio.sleep(0.005)
    (job,) = rig.helper.named("run")
    assert rig.helper.named("run_stop")[0].args == {"run": "", "job": job.id}
    del rig.helper.on["run"]
    await rig.run()
    assert rig.sent[-1] == ("helper_prompt", "refused")


@pytest.mark.parametrize(
    ("answer", "stopped"),
    [
        (LocalJobResult(status="error", code="something_new"), 1),
        (LocalJobResult(status="error"), 1),
        (LocalJobResult(status="ok", data={}), 1),
        (LocalJobResult(status="ok", data={"run": 5}), 1),
        (LocalJobResult(status="refused", code="run_failed"), 0),
        (LocalJobResult(status="refused", code="run_late"), 0),
    ],
    ids=repr,
)
async def test_after_a_yes_only_a_clear_refusal_means_it_did_not_start(
    rig: LocalRig, answer: LocalJobResult, stopped: int
) -> None:
    async def answered(job: LocalJob) -> LocalJobResult:
        await rig.helper.ask(job)
        return answer

    rig.helper.on["run"] = answered
    text = await rig.run()
    assert ("may have started" in text) is bool(stopped)
    assert len(rig.helper.named("run_stop")) == stopped
    answers = stream_buffer_service.answers(SESSION, rig.stream_id)
    assert answers is not None and answers.refused is bool(stopped)


async def test_a_helper_that_is_full_is_not_a_no(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("src.services.local_bridge.MAX_PENDING_JOBS", 0)
    await rig.run(mode="Manual")
    assert rig.sent == []
    answers = stream_buffer_service.answers(SESSION, rig.stream_id)
    assert answers is not None and answers.refused is False


async def test_a_no_belongs_to_its_own_turn(rig: LocalRig) -> None:
    """舊的那一輪晚一步才處理完的「不」，不能記到新的那一輪；反過來也問不到新的."""
    await human_voice.human_refused(SESSION, rig.stream_id)
    entry = await stream_buffer_service.create(SESSION, identity=rig.ctx["ui_requester"])
    assert stream_buffer_service.answers(SESSION, rig.stream_id) is None
    await human_voice.human_refused(SESSION, rig.stream_id)
    fresh = stream_buffer_service.answers(SESSION, entry.stream_id)
    assert fresh is not None and fresh.refused is False


@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
async def test_a_program_the_person_stopped_counts(
    rig: LocalRig, mode: str, reviewed: Any
) -> None:
    """靈魂沒有看過結果也一樣：派工前先問還沒結束的那幾個."""
    rig.helper.program.running = True
    text = await rig.run()
    assert "still running" in text
    rig.helper.program.running, rig.helper.program.why = False, "stopped"
    await rig.run(mode=mode)
    assert rig.sent[-1] == ("helper_prompt", "refused")


async def test_a_program_the_soul_stopped_does_not_count(rig: LocalRig) -> None:
    rig.helper.program.running = True
    await rig.run()
    assert "confirmed" in await rig.call({"action": "stop", "run": "run-1"})
    await rig.run()
    assert rig.sent == [("yolo", ""), ("yolo", "")]


async def test_a_program_that_ended_by_itself_does_not_count(rig: LocalRig) -> None:
    rig.helper.program.running = True
    await rig.run()
    rig.helper.program.running, rig.helper.program.why = False, "ended"
    await rig.run()
    assert rig.sent == [("yolo", ""), ("yolo", "")]


async def test_when_touka_cannot_find_out_it_asks(rig: LocalRig) -> None:
    rig.helper.program.running = True
    await rig.run()
    rig.helper.on["run_output"] = _refuse("helper_busy")
    await rig.run()
    assert rig.sent[-1] == ("helper_prompt", "unsure")


async def _say(rig: LocalRig) -> None:
    await human_voice.human_spoke(SESSION, rig.stream_id)


async def test_a_no_while_the_reviewer_reads(rig: LocalRig, reviewed: Any) -> None:
    async def refuse() -> None:
        await human_voice.human_refused(SESSION, rig.stream_id)

    reviewed["during"] = refuse
    await rig.run(mode="Auto")
    assert rig.sent == [("helper_prompt", "refused")]


async def test_words_while_the_reviewer_reads(rig: LocalRig, reviewed: Any) -> None:
    reviewed["during"] = lambda: _say(rig)
    await rig.run(mode="Auto")
    assert rig.sent == [("helper_prompt", "spoke")]


@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
async def test_words_on_the_way_hold_it_back(rig: LocalRig, mode: str, reviewed: Any) -> None:
    rig.helper.before_confirm = lambda: _say(rig)
    text = await rig.run(mode=mode)
    assert rig.helper.answers == [False]
    assert "user_spoke" in text


async def test_words_in_yolo_are_not_a_no(rig: LocalRig) -> None:
    await _say(rig)
    await rig.run()
    assert rig.sent == [("yolo", "")]
    assert rig.helper.answers == [True]


async def test_words_do_not_hold_back_what_the_person_pressed(rig: LocalRig) -> None:
    rig.helper.before_confirm = lambda: _say(rig)
    await rig.run(mode="Manual")
    assert rig.helper.answers == [True]


@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
async def test_a_no_on_the_way_holds_it_back(rig: LocalRig, mode: str, reviewed: Any) -> None:
    rig.helper.before_confirm = lambda: human_voice.human_refused(SESSION, rig.stream_id)
    text = await rig.run(mode=mode)
    assert rig.helper.answers == [False]
    assert '"reason": "refused"' in text


async def test_the_record_of_his_words_has_to_be_there_still(rig: LocalRig, reviewed: Any) -> None:
    rig.helper.before_confirm = lambda: reviewed.update(owned=False)
    await rig.run(mode="Auto")
    assert rig.helper.answers == [False]


async def test_the_account_is_read_last(rig: LocalRig, reviewed: Any) -> None:
    """等資料庫的時候改了密碼：比的是之後讀的那一次."""
    call = await prepare_local_call(
        {"action": "run", "folder": FOLDER, "command": PLAIN},
        rig.ctx | {"auth_level": "Auto"}, SESSION, model=None,
    )  # fmt: skip
    assert not isinstance(call, str) and call.command is not None
    command = replace(call.command, decided_by="auto_review")

    async def slow() -> bool:
        rig.mark = "b" * 64
        return True

    assert command.review is not None
    command = replace(command, review=replace(command.review, still_owned=slow))
    check = StartCheck(command, rig.ctx)
    final = await check()
    assert final is not None and final("job-1") is False
    assert check.run is None


# --- 沒人按 -----------------------------------------------------------------------


async def test_when_nobody_answers_the_window_is_not_asked_again(rig: LocalRig) -> None:
    rig.helper.on["run"] = _refuse("run_no_answer")
    await rig.run(mode="Manual")
    del rig.helper.on["run"]
    assert "nobody_answered" in await rig.run(mode="Manual")
    assert "nobody_answered" in await rig.run(UNCLEAR)
    assert len(rig.sent) == 1
    # 照模式放行的還能跑，但小幫手來不及改成跳視窗
    await rig.run()
    assert rig.sent[-1] == ("yolo", "")
    assert rig.helper.named("run")[-1].decide_within == 30
    rig.helper.on["run"] = _refuse("bad_request")
    assert "nobody_answered" in await rig.run()


async def test_nobody_answering_is_not_a_no(rig: LocalRig) -> None:
    rig.helper.on["run"] = _refuse("run_no_answer")
    await rig.run(mode="Manual")
    answers = stream_buffer_service.answers(SESSION, rig.stream_id)
    assert answers is not None
    assert (answers.refused, answers.unanswered) == (False, True)


# --- 「連續被擋」 -----------------------------------------------------------------


class _Cell:
    def __init__(self) -> None:
        self.approved = 0

    def human_approved(self) -> None:
        self.approved += 1


@pytest.mark.parametrize(
    ("command", "mode", "verdict", "counted"),
    [
        (PLAIN, "Auto", "escalate", 1),
        (PLAIN, "Auto", "allow", 0),
        (PLAIN, "Manual", "allow", 0),
        (UNCLEAR, "Auto", "allow", 0),
        (PLAIN, "YOLO", "allow", 0),
    ],
)
async def test_only_what_the_reviewer_passed_on_resets_the_count(
    rig: LocalRig, reviewed: Any, monkeypatch: pytest.MonkeyPatch,
    command: str, mode: str, verdict: str, counted: int,
) -> None:  # fmt: skip
    cell = _Cell()
    monkeypatch.setattr(TOOL_MODULE, "attended_cell", lambda *_which: cell)
    reviewed["verdict"] = verdict
    await rig.run(command, mode=mode)
    assert cell.approved == counted


# --- 停止 -------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _rhythm() -> Iterator[None]:
    yield
    rhythm_service.reload_all()


async def test_stopping_before_it_is_sent(rig: LocalRig, reviewed: Any) -> None:
    async def stop() -> None:
        rhythm_service.interrupt_session(SESSION)

    reviewed["during"] = stop
    rig.ctx |= stop_baseline(SESSION)
    await rig.run(mode="Auto")
    assert rig.sent == []


@pytest.mark.parametrize("mode", ["Manual", "YOLO"])
async def test_stopping_before_it_starts(rig: LocalRig, mode: str) -> None:
    rig.ctx |= stop_baseline(SESSION)
    rig.helper.before_confirm = lambda: rhythm_service.interrupt_session(SESSION)
    text = await rig.run(mode=mode)
    assert rig.helper.answers == [False]
    assert "turn_over" in text


@pytest.mark.parametrize("mode", ["Manual", "YOLO"])
async def test_a_turn_that_is_gone_starts_nothing(rig: LocalRig, mode: str) -> None:
    rig.helper.before_confirm = lambda: stream_buffer_service._streams.pop(SESSION)
    text = await rig.run(mode=mode)
    assert rig.helper.answers == [False]
    assert "turn_over" in text
