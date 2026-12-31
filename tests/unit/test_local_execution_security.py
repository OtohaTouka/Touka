"""在使用者電腦上跑程式，從工具呼叫到結果（ADR-0353 PR 6a；禁令 64、66）.

真的執行器、政策、通道與章；小幫手是假的外殼，不啟動任何程式。每一條安全判斷各自不成立時都不跑。
"""

from __future__ import annotations

import asyncio
import importlib
import json
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from src.models.identity import AgentIdentity
from src.models.local_bridge import LocalJobResult, LocalNetworkReport
from src.services import destructive_ops, human_voice
from src.services import local_execution as execution_module
from src.services import tool_executor as executor_module
from src.services.approval_flow import note_human_rejection
from src.services.approval_service import ApprovalResolution, approval_service
from src.services.auto_reviewer import ReviewOutcome
from src.services.hooks.stopping import stop_baseline
from src.services.hooks.tool_hooks import PreToolOutcome
from src.services.interjection_queue import interjection_queue
from src.services.local_bridge import CODE_OFFLINE
from src.services.local_execution import (
    LocalCall,
    StartCheck,
    begin_local_turn,
    prepare_local_call,
)
from src.services.local_folder_souls import folder_key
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
from src.utils.tool_records import MAX_RESULT_CHARS

from tests.support.hook_wiring import (
    SOUL,
    group,
    install_hooks,
    run_tool,
    until,
)
from tests.support.local_turn import (
    FOLDER,
    LEASE,
    MARK,
    PERSON,
    PLAIN,
    SESSION,
    TICK,
    UNCLEAR,
    folder_report,
    local_command,
    local_rig,
    place_of,
    run_report,
)
from tests.support.session_db import empty_session_db as empty_session_db

# 核准那一刻要讀這一輪的專案（C4，ADR-0370）：沙盒預設的資料庫單獨跑時還沒有表，讀不到會作廢卡片
pytestmark = pytest.mark.usefixtures("empty_session_db")

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Iterator
    from pathlib import Path

    from src.models.local_bridge import LocalJob

    from tests.support.local_turn import LocalRig


TOOL_MODULE = importlib.import_module("src.tools.builtin.local_terminal")
DENY_REQUEST = json.dumps(
    {
        "hookSpecificOutput": {
            "hookEventName": "PermissionRequest",
            "decision": {"behavior": "deny", "message": "不行"},
        }
    }
)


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


def _internet(rig: LocalRig, *, on: bool, revision: int = 1) -> None:
    """小幫手回報 ``FOLDER`` 能不能上網（ADR-0383）."""
    entry = {"path": place_of(FOLDER), "network": on}
    rig.bridge.accept_network(
        1,
        LocalNetworkReport(
            protocol=5, instance="I" * 22, revision=revision, folders=[entry], workspace=None
        ),
    )


@pytest.mark.parametrize(("on", "offline"), [(None, False), (True, False), (False, True)])
async def test_the_reviewer_hears_whether_it_can_go_online(
    rig: LocalRig, reviewed: Any, on: bool | None, offline: bool
) -> None:
    """小幫手沒說的當成可以上網：不能讓審查員以為比較安全."""
    if on is not None:
        _internet(rig, on=on)
    await rig.run(mode="Auto")
    (request,) = reviewed["requests"]
    assert request.local.offline is offline
    assert rig.helper.answers == [True]


@pytest.mark.parametrize(("mode", "starts"), [("Auto", False), ("YOLO", True)])
async def test_a_folder_that_went_back_online_is_reviewed_again(
    rig: LocalRig, reviewed: Any, mode: str, starts: bool
) -> None:
    """審查員看的時候不能上網、要開始時又可以了：那個放行不算."""
    _internet(rig, on=False)
    rig.helper.before_confirm = lambda: _internet(rig, on=True, revision=2)
    text = await rig.run(mode=mode)
    assert rig.helper.answers == [starts]
    assert ('"reason": "network_unclear"' in text) is not starts
    assert ("reviewed again" in text) is not starts


@pytest.mark.parametrize(
    ("mode", "on", "verdict", "told"),
    [
        ("Auto", False, "allow", True),
        ("Auto", True, "allow", False),
        ("Auto", None, "allow", False),  # 不確定的當成可以上網審的，沒有前提
        ("Auto", False, "escalate", False),  # 人看著視窗按的
        ("Manual", False, "allow", False),
        ("YOLO", False, "allow", False),
    ],
)
async def test_the_helper_is_told_what_the_review_took_for_granted(
    rig: LocalRig, reviewed: Any, mode: str, on: bool | None, verdict: str, told: bool
) -> None:
    """審查員以為不能上網才放行的：蓋進章裡，小幫手自己也要核對（ADR-0384）."""
    reviewed["verdict"] = verdict
    if on is not None:
        _internet(rig, on=on)
    await rig.run(mode=mode)
    (job,) = rig.helper.named("run")  # 章蓋的是整份內容，``FakeHelper.run`` 驗過了
    assert job.args.get("offline") == ("yes" if told else None)
    assert rig.helper.answers == [True]


@pytest.mark.parametrize("asked", [True, False])
async def test_the_helper_says_the_folder_is_online_again(
    rig: LocalRig, reviewed: Any, asked: bool
) -> None:
    """Touka 還沒聽說、小幫手自己已經打開了上網：靈魂知道要再送一次重審，不算人說了「不」."""
    _internet(rig, on=False)

    async def refuse(job: LocalJob) -> LocalJobResult:
        if asked:
            assert await rig.helper.ask(job)
        return LocalJobResult(status="refused", code="run_network_open")

    rig.helper.on["run"] = refuse
    text = await rig.run(mode="Auto")
    assert '"reason": "network_unclear"' in text
    assert "reviewed again" in text
    known = execution_module.get_local_runs()._runs.values()
    assert [run.finished for run in known] == [True] * asked, "沒有開始的不能留在還在跑的裡面"
    del rig.helper.on["run"]
    await rig.run(mode="Auto")
    assert rig.sent[-1] == ("auto_review", "")


_COULD = "Run run-1 (internet on) "
_COULD_NOT = "Run run-1 (internet off) "


async def _with_the_setting(rig: LocalRig) -> None:
    """換成 0.19.0：有「能不能上網」的設定，沒回報就是不知道."""
    rig.helper.version = "0.19.0"
    while rig.bridge.helper_version != "0.19.0":
        await asyncio.sleep(0.01)


@pytest.mark.parametrize(("on", "said"), [(True, _COULD), (False, _COULD_NOT), (None, None)])
async def test_the_result_says_whether_it_could_go_online(
    rig: LocalRig, on: bool | None, said: str | None
) -> None:
    """名單不進歷史：寫在結果裡，之後改了設定才對得出前後（第 369 項）；不確定的不說."""
    await _with_the_setting(rig)
    if on is not None:
        _internet(rig, on=on)
    text = await rig.run(mode="Manual")
    kept = text[: MAX_RESULT_CHARS - 1]  # 之後幾輪的歷史只留結果的開頭
    assert [one for one in (_COULD, _COULD_NOT) if one in kept] == ([said] if said else [])


@pytest.mark.parametrize("on", [True, False])
@pytest.mark.parametrize(
    ("ended", "told"),
    [({"code": 0xC000013A}, f"code {0xC000013A}."), ({"why": "stopped"}, "the user stopped it")],
)
async def test_later_turns_still_see_it_and_how_it_ended(
    rig: LocalRig, on: bool, ended: dict[str, Any], told: str
) -> None:
    """之後幾輪的歷史只留結果的前 80 字；真的執行編號有 22 個字."""
    _internet(rig, on=on)
    number = "A" * 22

    async def run(job: LocalJob) -> LocalJobResult:
        done = await rig.helper.run(job)
        return LocalJobResult(status="ok", data={**(done.data or {}), "run": number})

    rig.helper.on["run"] = run
    for name, value in ended.items():
        setattr(rig.helper.program, name, value)
    kept = (await rig.run(mode="Manual"))[: MAX_RESULT_CHARS - 1]
    assert f"Run {number} (internet {'on' if on else 'off'}) " in kept
    assert told in kept


async def test_a_helper_without_the_setting_can_always_go_online(rig: LocalRig) -> None:
    """0.19.0 以前的小幫手沒有這個設定，也不回報：裡面的程式一律可以上網."""
    assert rig.bridge.helper_version == "0.18.0"
    assert _COULD in await rig.run(mode="Manual")


async def test_it_is_what_it_was_when_it_started_not_when_it_was_sent(rig: LocalRig) -> None:
    """等人按的時候打開了上網：說的是開始那一刻."""
    _internet(rig, on=False)
    rig.helper.before_confirm = lambda: _internet(rig, on=True, revision=2)
    text = await rig.run(mode="Manual")
    assert _COULD in text
    assert _COULD_NOT not in text


async def test_a_later_look_says_what_it_was_when_it_started(rig: LocalRig) -> None:
    """跑完之後人才打開上網：那一次的結果照舊說不能."""
    _internet(rig, on=False)
    assert _COULD_NOT in await rig.run(mode="Manual")
    _internet(rig, on=True, revision=2)
    text = await rig.call({"action": "result", "run": "run-1"})
    assert _COULD_NOT in text
    assert _COULD not in text


@pytest.mark.parametrize("known", [True, False])
async def test_a_setting_that_changes_while_it_starts_is_not_claimed(
    rig: LocalRig, known: bool
) -> None:
    """小幫手已經改了、回報晚一點才到：兩次看到的不一樣，就不說是哪一種；開始時不知道的也不補."""
    await _with_the_setting(rig)
    if known:
        _internet(rig, on=False)

    def late(job: LocalJob) -> LocalJobResult:
        _internet(rig, on=True, revision=2)
        return rig.helper.output_of(rig.helper.program, job.args["start"])

    rig.helper.on["run_output"] = late
    text = await rig.run(mode="Manual")
    later = await rig.call({"action": "result", "run": "run-1"})
    assert "ended with exit code 0" in text
    assert not any(one in text + later for one in (_COULD, _COULD_NOT))


@pytest.mark.parametrize("failed", ["output", "folder"])
async def test_nothing_is_claimed_when_the_first_look_did_not_work(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch, failed: str
) -> None:
    """第一次看沒看成、或剛好查不到資料夾還能不能用：之後再看，也不把沒核對過的當真."""
    _internet(rig, on=False)
    real, usual = TOOL_MODULE._kept_back, rig.helper.output_of

    async def busy(_run: Any) -> str:
        return "could not check just now"

    def first(job: LocalJob) -> LocalJobResult:
        if failed == "output":
            return LocalJobResult(status="error", code="run_output_unreadable")
        _internet(rig, on=True, revision=2)
        return usual(rig.helper.program, job.args["start"])

    rig.helper.on["run_output"] = first
    if failed == "folder":
        monkeypatch.setattr(TOOL_MODULE, "_kept_back", busy)
    text = await rig.run(mode="Manual")
    monkeypatch.setattr(TOOL_MODULE, "_kept_back", real)
    del rig.helper.on["run_output"]
    later = await rig.call({"action": "result", "run": "run-1"})
    assert "ended with exit code 0" in later
    assert not any(one in text + later for one in (_COULD, _COULD_NOT))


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


@pytest.mark.parametrize("action", ["result", "stop"])
@pytest.mark.parametrize("approve", [True, False])
async def test_a_hook_that_asks_about_looking_or_stopping_asks_on_the_web(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch, action: str, approve: bool
) -> None:
    """看輸出、停止不是指令：hook 要人確認就照一般跳卡，沒有按就不做."""
    rig.helper.program.running = True
    await rig.run()

    async def ask(*_which: Any) -> PreToolOutcome:
        return PreToolOutcome(ask=True, ask_reason="看一下")

    monkeypatch.setattr(executor_module, "run_pre_tool_hooks", ask)
    before = len(rig.helper.jobs)
    text, _events = await run_tool(
        rig.executor, "local_terminal", {"action": action, "run": "run-1"},
        mode="YOLO", approve=approve, extra=rig.ctx,
    )  # fmt: skip
    assert (len(rig.helper.jobs) > before) is approve
    assert ("run-1" in text) is approve
    _no_web_card()


async def test_a_hook_hears_about_a_no(
    rig: LocalRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """人在小幫手按拒絕、沒有人按：和網頁的卡一樣通知 PermissionDenied."""
    hooks = install_hooks(tmp_path, monkeypatch)
    hooks.configure({"PermissionDenied": [group()]})
    for count, code in enumerate(["run_no_answer", "run_rejected", "run_stopped"], start=1):
        rig.helper.on["run"] = _refuse(code)
        rig.ctx["auth_level"] = "Manual"
        answers = stream_buffer_service.answers(SESSION, rig.stream_id)
        assert answers is not None
        answers.unanswered = False
        await rig.run(mode="Manual")
        await until(lambda seen=count: len(hooks.http.calls) == seen)
        assert hooks.http.calls[-1]["reason"] == code
        assert hooks.http.calls[-1]["tool_input"]["command"] == PLAIN
    rig.helper.on["run"] = _refuse("run_settling")
    await rig.run(mode="Manual")
    await asyncio.sleep(0.05)
    assert len(hooks.http.calls) == 3


@pytest.mark.parametrize("denies", [True, False])
async def test_a_late_change_to_asking_goes_through_the_hook_first(
    rig: LocalRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, denies: bool
) -> None:
    """審查員放行之後才改成要人按：一樣先問 PermissionRequest hook，它能拒絕."""
    hooks = install_hooks(tmp_path, monkeypatch)
    hooks.configure({"PermissionRequest": [group()]})
    if denies:
        hooks.http.bodies["PermissionRequest"] = DENY_REQUEST
    rig.helper.program.running = True
    await rig.run()
    assert hooks.http.calls == []
    rig.helper.program.running, rig.helper.program.why = False, "stopped"
    await rig.run()
    assert hooks.http.events() == ["PermissionRequest"]
    assert rig.sent[1:] == ([] if denies else [("helper_prompt", "refused")])


async def test_only_a_plain_yes_from_the_policy_goes_without_asking() -> None:
    call = LocalCall({}, local_command())
    for approved_by in (None, "someone"):
        cleared = call.cleared(None, approved_by, None, allowed=False)
        assert cleared.command is not None
        assert (cleared.command.decided_by, cleared.command.why) == ("helper_prompt", "unsure")


async def test_a_check_that_breaks_runs_nothing(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """使用者檔剛好讀不到：回錯誤、這一步照樣結束，不會一直等."""

    def broken(*_who: Any) -> bool:
        raise OSError

    monkeypatch.setattr(execution_module, "has_another_owner", broken)
    assert "not_checked" in await rig.run()
    assert rig.sent == []


# --- 誰放行的，只說一次 -------------------------------------------------------------

_BY_REVIEWER = "the Auto reviewer approved"
_BY_PERSON = "The user pressed approve"


@pytest.mark.parametrize("code", [0, 3])
async def test_who_allowed_it_is_said_once(rig: LocalRig, reviewed: Any, code: int) -> None:
    rig.helper.program.code = code
    text = await rig.run(mode="Auto")
    assert (text.count(_BY_REVIEWER), text.count(_BY_PERSON)) == (1, 0)
    assert _BY_REVIEWER not in await rig.run()


@pytest.mark.parametrize("code", [0, 3])
async def test_the_helper_may_still_ask_after_the_reviewer(
    rig: LocalRig, reviewed: Any, code: int
) -> None:
    """審查員放行，小幫手的開關關著、人按了核准：不能同時說「沒有人核准」."""

    async def pressed(job: LocalJob) -> LocalJobResult:
        await rig.helper.ask(job)
        return LocalJobResult(status="ok", data={"run": "run-1", "decided_by": "helper_window"})

    rig.helper.on["run"] = pressed
    rig.helper.program.code = code
    text = await rig.run(mode="Auto")
    assert (text.count(_BY_REVIEWER), text.count(_BY_PERSON)) == (0, 1)
    assert "no person approved" not in text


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
    assert "exit code 0" in await rig.run()
    sent, asked = len(rig.sent), len(rig.helper.jobs)
    monkeypatch.setattr(execution_module, "has_another_owner", lambda *_who: True)
    assert "shared_soul" in await rig.run()
    # 之前跑的也看不到輸出、停不到：和換了人一樣
    for action in ("result", "stop"):
        assert "shared_soul" in await rig.call({"action": action, "run": "r" * 22})
    assert (len(rig.sent), len(rig.helper.jobs)) == (sent, asked)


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
        (folder_report(FOLDER, usable=False), "folder_paused"),
        (folder_report("Other"), "folder_not_chosen"),
    ],
    ids=["none", "not executable", "not usable", "not picked"],
)
async def test_the_folder_has_to_be_open_for_programs(
    rig: LocalRig, report: Any, reason: str
) -> None:
    rig.bridge.accept_report(1, report.model_copy(update={"revision": 2}))
    assert reason in await rig.run()
    assert rig.sent == []


async def test_another_name_is_not_found(rig: LocalRig) -> None:
    assert "resource_not_found" in await rig.run(folder="Other")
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
        await asyncio.sleep(TICK)
    ctx: dict[str, Any] = {TURN_MARK_KEY: 0}
    await begin_local_turn(ctx, rig.ctx["ui_requester"], PERSON)
    assert ctx[LOCAL_TURN_KEY] == LocalTurn(PERSON, None, None)
    assert "no_lease" in await rig.run()
    # 之後才開的租約也不算：要他再說一次話
    rig.helper.lease = LEASE
    while rig.bridge.lease_for_run() is None:
        await asyncio.sleep(TICK)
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


@pytest.mark.parametrize("mode", ["Manual", "YOLO"])
async def test_another_owner_while_it_waits(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    def shared() -> None:
        monkeypatch.setattr(execution_module, "has_another_owner", lambda *_who: True)

    rig.helper.before_confirm = shared
    assert "start_over" in await rig.run(mode=mode)
    assert rig.helper.answers == [False]


@pytest.mark.parametrize("mode", ["Manual", "YOLO"])
async def test_nothing_starts_while_the_soul_is_being_reset(rig: LocalRig, mode: str) -> None:
    rig.helper.before_confirm = lambda: destructive_ops.hold(SOUL)
    try:
        assert "turn_over" in await rig.run(mode=mode)
    finally:
        destructive_ops.release(SOUL)
    assert rig.helper.answers == [False]


async def test_another_helper_never_sees_the_command(rig: LocalRig, reviewed: Any) -> None:
    """審查期間換了配對或租約：指令、路徑、對話標題都不送過去."""

    async def swap() -> None:
        rig.helper.lease = "M" * 22
        while rig.bridge.lease_for_run() != "M" * 22:
            await asyncio.sleep(0.001)

    reviewed["during"] = swap
    assert "start_over" in await rig.run(mode="Auto")
    assert rig.helper.named("run") == []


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


@pytest.mark.parametrize(("code", "counted"), [("user_rejected", True), ("not_opened", False)])
async def test_a_refused_file_list_counts_too(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch, code: str, counted: bool
) -> None:
    """同一輪在小幫手的視窗拒絕了搬移、刪除清單：之後的指令也要他按."""
    files = importlib.import_module("src.tools.builtin.local_helper")
    monkeypatch.setattr(files, "get_local_bridge", lambda: rig.bridge)
    monkeypatch.setattr(files, "get_local_pairing_store", execution_module.get_local_pairing_store)
    monkeypatch.setattr(files, "has_another_owner", lambda *_who: False)
    rig.helper.on["propose"] = _refuse(code)
    both = folder_report(FOLDER, "下載").model_copy(update={"revision": 2})
    both.folders[1].executable = False
    rig.bridge.accept_report(1, both)
    await rig.souls.add(PERSON, folder_key(place_of("下載")), "下載", [SOUL.agent_id])
    item = {"op": "delete", "path": "下載/a.txt"}
    text = await files.local_files(action="propose", items=[item], reason="清", _ctx=rig.ctx)
    assert code in text
    await rig.run()
    assert rig.sent == [("helper_prompt", "refused") if counted else ("yolo", "")]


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
        await asyncio.sleep(TICK)
    (job,) = rig.helper.named("run")
    assert rig.helper.named("run_stop")[0].args == {"run": "", "job": job.id}
    del rig.helper.on["run"]
    await rig.run()
    assert rig.sent[-1] == ("helper_prompt", "refused")


async def test_losing_the_helper_while_it_asks_counts_as_a_no(rig: LocalRig) -> None:
    """斷線前他可能已經按了「不」，只是沒送到；還沒被拿走就斷線的也分不出來."""
    rig.helper.on["run"] = lambda _job: LocalJobResult(status="error", code=CODE_OFFLINE)
    await rig.run(mode="Manual")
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
    await asyncio.sleep(0.05)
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


async def test_words_the_soul_has_not_read_hold_it_back(rig: LocalRig) -> None:
    """靈魂寫這個呼叫的時候人插了話，還排在佇列裡：先讀再決定，不是「不」."""
    await _say(rig)
    interjection_queue.enqueue(SESSION, rig.stream_id, "等一下，先別跑")
    try:
        assert "user_spoke" in await rig.run()
        assert rig.sent == []
        interjection_queue.drain(SESSION, rig.stream_id, step=1)
        await rig.run()
        assert rig.sent == [("yolo", "")]
    finally:
        interjection_queue.clear(SESSION)


@pytest.mark.parametrize("when", ["before sending", "before starting"])
async def test_words_that_join_the_queue_late_hold_it_back(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    """插話先記一次、過了 hook 才進佇列：準備時已經數到它，後面兩次檢查還是看得到."""
    await _say(rig)

    def join(*_which: Any) -> None:
        interjection_queue.enqueue(SESSION, rig.stream_id, "等一下")

    if when == "before starting":
        rig.helper.before_confirm = join
    else:
        usual = TOOL_MODULE.ToolCall
        monkeypatch.setattr(TOOL_MODULE, "ToolCall", lambda *a: join() or usual(*a))
    try:
        assert "user_spoke" in await rig.run()
        assert rig.helper.answers == ([False] if when == "before starting" else [])
    finally:
        interjection_queue.clear(SESSION)


async def test_words_while_touka_looks_whether_he_is_there(rig: LocalRig) -> None:
    async def slow(_job: LocalJob) -> LocalJobResult:
        await _say(rig)
        return LocalJobResult(status="ok", data={"away": False})

    rig.helper.on["run_presence"] = slow
    assert "user_spoke" in await rig.run()
    assert rig.sent == []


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


async def test_another_command_nobody_answered_does_not_change_the_reason(rig: LocalRig) -> None:
    """兩個一起跑：這一個是被退回的，不能因為另一個沒人按就說成沒人按."""
    other = asyncio.Event()

    async def answer(_job: LocalJob) -> LocalJobResult:
        if len(rig.helper.named("run")) == 1:
            await other.wait()
            return LocalJobResult(status="refused", code="bad_request")
        return LocalJobResult(status="refused", code="run_no_answer")

    rig.helper.on["run"] = answer
    first = asyncio.create_task(rig.run())
    while not rig.helper.named("run"):
        await asyncio.sleep(TICK)
    await rig.run(mode="Manual")
    other.set()
    assert "nobody_answered" not in await first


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


# --- 「在小幫手等你按」（ADR-0353 PR 7a）：只給畫面看 ---


@pytest.fixture
def flags(rig: LocalRig, monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """畫面收到的旗標，照順序."""
    seen: list[bool] = []
    tool = importlib.import_module("src.tools.builtin.local_terminal")
    monkeypatch.setattr(tool, "_LOOK_AT_WINDOW_SECONDS", 0.01)
    show = tool.tool_waiting_event

    def noted(*, call_id: str, waiting: bool) -> dict[str, Any]:
        seen.append(waiting)
        return show(call_id=call_id, waiting=waiting)

    monkeypatch.setattr(tool, "tool_waiting_event", noted)
    return seen


async def _held_up(rig: LocalRig) -> asyncio.Event:
    """小幫手拿著工作不回，直到放行."""
    let_go = asyncio.Event()
    rig.helper.before_confirm = let_go.wait
    return let_go


@pytest.mark.parametrize("answer", ["yes", "no", "cancelled"])
async def test_the_page_knows_the_window_is_waiting(
    rig: LocalRig, flags: list[bool], answer: str
) -> None:
    let_go = await _held_up(rig)
    if answer == "no":
        rig.helper.on["run"] = lambda _job: _refused_later(let_go)
    asked = asyncio.create_task(rig.run(mode="Manual"))
    await until(lambda: flags == [True])
    if answer == "cancelled":
        asked.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asked
    else:
        let_go.set()
        await asked
    assert flags == [True, False]


async def _refused_later(let_go: asyncio.Event) -> LocalJobResult:
    await let_go.wait()
    return LocalJobResult(status="refused", code="run_rejected")


async def test_a_mode_only_waits_when_the_helper_says_so(rig: LocalRig, flags: list[bool]) -> None:
    """照模式放行、小幫手自己要人按的：要是這一件才算，搬移清單的視窗不算."""
    let_go = await _held_up(rig)
    asked = asyncio.create_task(rig.run())
    await until(lambda: rig.sent)
    rig.bridge.accept_run_report(1, run_report(waiting="another-job"))
    await asyncio.sleep(0.05)
    assert flags == []
    (job,) = rig.helper.named("run")
    rig.bridge.accept_run_report(1, run_report(revision=2, waiting=job.id))
    await until(lambda: flags == [True])
    rig.bridge.accept_run_report(1, run_report(revision=3))
    await until(lambda: flags == [True, False])
    let_go.set()
    assert "exit code 0" in await asked
    assert flags == [True, False]


async def test_cancelled_while_the_screen_is_told_still_stops_it(
    rig: LocalRig, flags: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    """小幫手回了「開始了」、正在收回「等你按」時整輪被收掉：沒有人知道編號，要停掉它."""
    tool = importlib.import_module("src.tools.builtin.local_terminal")

    async def stuck(_self: object, *, on: bool) -> None:
        flags.append(on)
        if not on:
            await asyncio.Event().wait()

    monkeypatch.setattr(tool._Screen, "waiting", stuck)
    let_go = await _held_up(rig)
    asked = asyncio.create_task(rig.run(mode="Manual"))
    await until(lambda: flags == [True])
    let_go.set()
    await until(lambda: flags == [True, False])
    assert rig.helper.named("run_stop") == []
    asked.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asked
    await until(lambda: rig.helper.named("run_stop"))


async def test_a_screen_that_is_gone_does_not_hide_the_answer(
    rig: LocalRig, flags: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = importlib.import_module("src.tools.builtin.local_terminal")

    async def broken(_self: object, *, on: bool) -> None:
        flags.append(on)
        raise RuntimeError("gone")

    monkeypatch.setattr(tool._Screen, "waiting", broken)
    let_go = await _held_up(rig)
    asked = asyncio.create_task(rig.run(mode="Manual"))
    await until(lambda: bool(flags))
    let_go.set()
    assert "pressed approve" in await asked


@pytest.mark.parametrize("action", ["run", "result", "stop"])
async def test_an_older_helper_is_named_as_the_reason(rig: LocalRig, action: str) -> None:
    """看輸出、停止它也看不懂：一件工作都不送，靈魂知道要請人更新."""
    rig.helper.gone = True
    rig.bridge._helper_version = "0.16.0"
    rig.bridge._last_poll = rig.bridge._clock()
    args = {"run": {"folder": FOLDER, "command": PLAIN}}.get(action, {"run": "run-1"})
    asked = len(rig.helper.jobs)
    assert "old_helper" in await rig.call({"action": action, **args})
    assert len(rig.helper.jobs) == asked
