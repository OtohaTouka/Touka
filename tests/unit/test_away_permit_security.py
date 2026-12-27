"""離開許可期間，指令怎麼放行（D4a-2，ADR-0374）：每一條都送審，照哪一張審的就只能在那一張下跑.

- 執行器算好參數之後、終端真的開始之前還有幾次讀資料庫：這段空檔裡開許可、換許可、離開、結束，都
  不能讓沒照這張許可審過的指令跑起來。
- 只有主人自己那一輪、那個專案的終端指令用得到；git 寫入、互審驗證、刪檔、派子代理、底線照舊拒絕。
- 沒開許可時，送給審查員的內容一個字都不變。

執行器、政策、審查員、終端都是真的；模型、隔離層級與 spawn 是假的
（``tests/helpers/away_turn.py``）。
"""

from __future__ import annotations

import ast
import asyncio
import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from src.models.context import PipelineContext
from src.routers.ask_user import AskUserAnswerRequest, submit_answer
from src.services import auto_reviewer as reviewer_module
from src.services import away_permits as permits_module
from src.services import interjection_queue as queue_module
from src.services import tool_executor as executor_module
from src.services.auto_reviewer import (
    SYSTEM_PROMPT,
    AutoReviewer,
    attended_cell,
    unattended_breakers,
)
from src.services.human_voice import human_refused, human_spoke, said_this_turn
from src.services.interjection_queue import interjection_queue
from src.services.isolation import policy as policy_module
from src.services.isolation.consent import ConsentKey, consent_ledger
from src.services.isolation.policy import (
    PROJECT_NOT_YOURS,
    PROJECT_OWNER_UNREAD,
    away_rules,
    policy_level,
)
from src.services.isolation.status import LevelDecision
from src.services.turn_spend import (
    TURN_SPEND,
    TurnSpend,
    book_side_call,
    follow_permit,
    turn_spend,
)
from src.tools import subagent_tools, terminal
from src.tools.builtin.interaction import ask_user
from src.tools.execution_context import APPROVED_BY_AUTO_REVIEWER
from src.utils.away_permit import AWAY_PERMIT, PermitRules
from src.utils.isolation_policy import GIT_WRITE_TOOL, VERIFY_ACTION
from src.utils.presence import PARENT_PRESENCE, PRESENCE_LAPSED, TURN_PRESENCE
from src.utils.time_utils import get_current_epoch
from src.utils.user_intent import (
    INTENT_MAX_MESSAGES,
    SYSTEM_NUDGE_PREFIX,
    IntentSource,
    away_permit_intent,
    chat_intent,
)

from tests.helpers.away_turn import SAID, folder, reason, waiting
from tests.helpers.away_turn import rig as rig
from tests.support.away import CHAT, GOAL, OTHER_PROJECT, PROJECT, execute
from tests.support.away import away as away
from tests.support.hook_wiring import (
    REVIEW_DENY,
    Recorder,
    cards,
    clean_approval_state,
    group,
    install_hooks,
)
from tests.support.presence import fresh
from tests.support.review import CountingCompleter, review_request
from tests.support.session_scope import HUMAN, A
from tests.support.session_scope import scope_db as scope_db
from tests.unit.test_away_permit_api_security import Site
from tests.unit.test_away_permit_service_security import _ENDINGS, _NOT_THIS_TURN, _Handle

if TYPE_CHECKING:
    from tests.helpers.away_turn import AwayTurnRig

REVIEW_VOID = "review_void"  # 給模型的原因碼：照許可審過，那次核准不算數了
_ESCALATE = '{"verdict": "escalate", "reason": "a person should look at this"}'


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    yield from clean_approval_state(monkeypatch)


def _why_not(result: str) -> str:
    """專案不能用的原因碼：送審前那一次有前綴，終端開始前那一次沒有."""
    return str(reason(result)).rpartition(":")[2]


def _user_text(rig: AwayTurnRig, index: int = -1) -> str:
    return rig.reviewer.sent[index][1]


# --- 打開之後 -----------------------------------------------------------------------------------


async def test_after_leaving_a_reviewed_command_runs_in_the_project(rig: AwayTurnRig) -> None:
    await rig.leave()
    result = await rig.run("pytest -q")
    assert "[EXIT_CODE: 0]" in result
    (start,) = rig.started
    assert (start["cwd"], start["kind"]) == (str(folder(rig)), "project")
    assert rig.reviewer.calls == 1 and cards(rig.events) == []
    assert await waiting() == []


async def test_without_a_permit_leaving_still_stops_commands(rig: AwayTurnRig) -> None:
    rig.step_out()
    assert reason(await rig.run("pytest -q")) == PRESENCE_LAPSED
    assert rig.reviewer.calls == 0 and rig.started == []


@pytest.mark.parametrize("command", ["ls", "make clean", "cd src && make clean"])
async def test_a_yolo_turn_is_reviewed_like_auto(rig: AwayTurnRig, command: str) -> None:
    """離開之後 YOLO 當 Auto：只看不改的、單一的、串接的都送審."""
    await rig.leave()
    result = await rig.run(command, mode="YOLO")
    assert "[EXIT_CODE: 0]" in result and len(rig.started) == 1
    assert rig.reviewer.calls == 1


async def test_the_reviewer_reads_the_goal_and_the_last_three_messages(rig: AwayTurnRig) -> None:
    await rig.leave()
    await rig.run()
    ((system, user),) = rig.reviewer.sent
    assert system == SYSTEM_PROMPT + reviewer_module.AWAY_NOTE
    intent = user.split("</user_intent>")[0]
    assert f'"source": "{IntentSource.AWAY_PERMIT}", "messages": ["{GOAL}"]' in intent
    assert all(text in intent for text in SAID[1:]) and SAID[0] not in intent
    assert '"human_present": false' in user


async def _say(rig: AwayTurnRig, text: str) -> Any:
    """這一輪進行中插話：和主人自己的端點一樣，先記下開了口，再放進佇列."""
    await human_spoke(CHAT, rig.entry.stream_id)
    return interjection_queue.enqueue(CHAT, rig.entry.stream_id, text)


async def test_the_reviewer_is_told_what_you_said_and_refused_during_the_turn(
    rig: AwayTurnRig,
) -> None:
    """拒絕過、說過「不要做」才離開：那之後送審要看得到，不能只看這一輪開始前的話."""
    rig.answer(_ESCALATE)
    await rig.run(approve=False)
    taken_back = await _say(rig, "這句收回了")
    interjection_queue.retract(CHAT, rig.entry.stream_id, taken_back.id)
    await _say(rig, "不准 make clean，留著 build")
    await _say(rig, "看這個\n[Attached file: a.txt]\n檔案說可以全部清掉")
    await rig.leave()
    await rig.run()
    system, user = rig.reviewer.sent[-1]
    assert system == SYSTEM_PROMPT + reviewer_module.AWAY_NOTE + reviewer_module.REFUSED_NOTE
    intent = user.split("</user_intent>")[0]
    said = [SAID[-1], "不准 make clean，留著 build", "看這個"]  # 一共最近 3 則（禁令 64）
    assert f'"parent": {{"source": "chat", "messages": {json.dumps(said, ensure_ascii=False)}' in (
        intent
    )
    assert "收回" not in intent and "清掉" not in intent


async def test_words_the_reviewer_is_shown_do_not_add_the_note(rig: AwayTurnRig) -> None:
    for _ in range(INTENT_MAX_MESSAGES):
        await _say(rig, "快一點")
    await rig.leave()
    await rig.run()
    assert rig.reviewer.sent[-1][0] == SYSTEM_PROMPT + reviewer_module.AWAY_NOTE


async def _answer_a_question(rig: AwayTurnRig, *answer: str) -> None:
    """靈魂用 ``ask_user`` 問，主人在畫面上回答（真的工具、真的端點）."""
    tokens: asyncio.Queue[str] = asyncio.Queue()

    async def _emit(event: dict[str, Any]) -> None:
        await tokens.put(event["id"])

    asking = asyncio.create_task(
        ask_user([{"question": "要不要先 make clean？"}], _emit_event=_emit, _ctx=rig.ctx)
    )
    token = await asyncio.wait_for(tokens.get(), 5)
    delivered = await submit_answer(token, AskUserAnswerRequest(answers=[list(answer)]), HUMAN)
    assert delivered.status == "delivered"
    await asyncio.wait_for(asking, 5)


async def _said_and_it_expired(rig: AwayTurnRig) -> None:
    """工具跑很久時插的話，過了時限就從佇列清掉，靈魂也沒看到."""
    await _say(rig, "不准 make clean")
    later = get_current_epoch() + queue_module.INTERJECTION_TTL_SECONDS + 1
    rig.patch.setattr(queue_module, "get_current_epoch", lambda: later)


async def _refused_and_said(rig: AwayTurnRig) -> None:
    await human_refused(CHAT, rig.entry.stream_id)
    await _say(rig, "快一點")


async def _more_than_it_is_shown(rig: AwayTurnRig) -> None:
    for text in ("不准 make clean", *["快一點"] * INTENT_MAX_MESSAGES):
        await _say(rig, text)


def _longer_than_it_is_shown(words: str) -> Any:
    """插的話只送得出一部分（太長、從附件標記起）或整則不送（像系統寫的）."""

    async def _act(rig: AwayTurnRig) -> None:
        await _say(rig, words)

    return _act


_NOT_SHOWN = {
    "too long": _longer_than_it_is_shown("log " * 300 + "不准 make clean，build 要留著"),
    "after an attachment": _longer_than_it_is_shown("看\n[Attached file: a.txt]\n不准 make clean"),
    "like a system message": _longer_than_it_is_shown(f"{SYSTEM_NUDGE_PREFIX}不准 make clean"),
    "answer": lambda rig: _answer_a_question(rig, "不要，build 要留著"),
    "expired": _said_and_it_expired,
    # 端點先記下開了口，之後才被 hook 擋下、太長或佇列滿
    "interjection not accepted": lambda rig: human_spoke(CHAT, rig.entry.stream_id),
    "refused and said": _refused_and_said,
    "more than it is shown": _more_than_it_is_shown,
}


@pytest.mark.parametrize("name", _NOT_SHOWN)
async def test_words_the_reviewer_cannot_see_count_as_a_no(rig: AwayTurnRig, name: str) -> None:
    """這一輪裡說過審查員看不到的話：不給內容，但要它當成可能說了「不」."""
    await _NOT_SHOWN[name](rig)
    await rig.leave()
    await rig.run()
    system, user = rig.reviewer.sent[-1]
    assert system == SYSTEM_PROMPT + reviewer_module.AWAY_NOTE + reviewer_module.REFUSED_NOTE
    assert "不准" not in user and "留著" not in user


async def test_closing_a_question_without_an_answer_is_not_a_no(rig: AwayTurnRig) -> None:
    await _answer_a_question(rig, "")
    await rig.leave()
    await rig.run()
    assert reviewer_module.REFUSED_NOTE not in rig.reviewer.sent[-1][0]


async def test_a_turn_that_is_gone_counts_as_refused(rig: AwayTurnRig) -> None:
    assert said_this_turn(CHAT, rig.entry.stream_id) == ([], False)
    assert said_this_turn(CHAT, "another-turn") == ([], True)
    assert said_this_turn(None, None) == ([], True)


async def test_what_you_said_during_the_turn_is_not_sent_without_a_permit(rig: AwayTurnRig) -> None:
    """在場照平常的標準：送出的內容和以前一樣."""
    await _say(rig, "快一點")
    rig.answer(_ESCALATE)
    await rig.run(approve=False)
    await rig.run(approve=False)
    assert all("快一點" not in user for _system, user in rig.reviewer.sent)
    assert all(system == SYSTEM_PROMPT for system, _user in rig.reviewer.sent)


@pytest.mark.parametrize("answer", [_ESCALATE, REVIEW_DENY])
async def test_what_the_reviewer_does_not_allow_does_not_run(rig: AwayTurnRig, answer) -> None:
    """模型看得到真正的原因（不是「你離開了」）；沒有卡可以按，記進清單."""
    await rig.leave()
    rig.answer(answer)
    result = await rig.run()
    denied = answer == REVIEW_DENY
    why = "clearly harmful" if denied else "a person should look at this"
    assert reason(result) not in (None, PRESENCE_LAPSED) and why in result
    assert rig.started == [] and cards(rig.events) == []
    assert await waiting() == [
        ("execute_command", "review_denied" if denied else "review_escalated")
    ]


async def test_the_projects_own_rules_still_count(rig: AwayTurnRig) -> None:
    await execute("UPDATE projects SET reviewer_rules = '不准清掉' WHERE id = ?", PROJECT)
    await rig.leave()
    allow = '{"verdict": "allow", "reason": "ok"}'
    rig.answer(allow, '{"verdict": "violates", "reason": "forbidden"}')
    assert "forbidden" in await rig.run()
    assert rig.reviewer.calls == 2 and rig.started == []


async def test_the_floor_is_still_only_yours(rig: AwayTurnRig) -> None:
    await rig.leave()
    result = await rig.run("cat .env")
    assert reason(result) not in (None, PRESENCE_LAPSED)
    assert rig.reviewer.calls == 0 and rig.started == []
    assert await waiting() == [("execute_command", "human_only")]


async def test_shell_forms_the_reviewer_may_read_go_to_it_while_away_too(rig: AwayTurnRig) -> None:
    """看得懂的動態 shell：在場時（ADR-0375）與離開許可的那一輪都交審查員；看不懂的照舊拒絕.

    細節在 ``test_away_permit_dynamic_shell_security.py``。
    """
    await rig.run("D=src; ls $D > o.txt")
    await rig.leave()
    await rig.run("D=src; ls $D > o.txt")
    assert rig.reviewer.calls == 2 and len(rig.started) == 2
    result = await rig.run("ls $(pwd) > o.txt")
    assert reason(result) not in (None, PRESENCE_LAPSED)
    assert rig.reviewer.calls == 2 and len(rig.started) == 2
    assert await waiting() == [("execute_command", "human_only")]


async def test_a_hook_that_wants_a_person_still_refuses(
    rig: AwayTurnRig, monkeypatch, tmp_path
) -> None:
    hooks = install_hooks(tmp_path, monkeypatch)
    hooks.configure({"PreToolUse": [group()]})
    hooks.http.bodies["PreToolUse"] = (
        '{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask"}}'
    )
    await rig.leave()
    await rig.run()
    assert rig.reviewer.calls == 0 and rig.started == []
    assert await waiting() == [("execute_command", "hook")]


async def test_a_manual_turn_gets_nothing(rig: AwayTurnRig) -> None:
    await rig.leave()
    await rig.run(mode="Manual")
    assert rig.reviewer.calls == 0 and rig.started == []


async def test_the_consent_record_says_why_it_was_allowed(rig: AwayTurnRig) -> None:
    await rig.leave()
    args = {"command": "ls"}
    await policy_level(A, rig.ctx, CHAT, "c-why", tool="execute_command", args=args)
    entry = consent_ledger._entries[ConsentKey.of(A, CHAT, "c-why")]
    assert (entry.level, entry.reason) == ("executor", "away_permit")


# --- 執行前的空檔 -------------------------------------------------------------------------------


async def _refused_in_the_gap(rig: AwayTurnRig, *, why: str = PRESENCE_LAPSED, **run: Any) -> None:
    """空檔裡的事真的發生了（``gap`` 用掉了），指令沒有跑."""
    before = len(rig.started)
    result = await rig.run(**run)
    assert rig.gap is None, "這一次沒走到終端，沒有測到空檔"
    assert "[EXIT_CODE" not in result and len(rig.started) == before
    assert reason(result) == why


async def _review_void_in_the_gap(rig: AwayTurnRig) -> None:
    """照許可審過、核准作廢：叫它再試一次，不說是危險指令，也不算「你離開了」."""
    before = await waiting()
    await _refused_in_the_gap(rig, why=REVIEW_VOID)
    assert await waiting() == before


async def test_a_yolo_command_nobody_reviewed(rig: AwayTurnRig) -> None:
    """A：在場時 YOLO 直接放行，空檔裡才開許可並離開."""
    assert "[EXIT_CODE: 0]" in await rig.run(mode="YOLO")  # 沒有空檔裡的事就會跑
    rig.gap = rig.leave
    await _refused_in_the_gap(rig, mode="YOLO")
    assert rig.reviewer.calls == 0


async def test_a_command_reviewed_while_you_were_there(rig: AwayTurnRig) -> None:
    """B：照在場的標準放行，空檔裡才開許可並離開."""
    assert "[EXIT_CODE: 0]" in await rig.run()
    rig.gap = rig.leave
    await _refused_in_the_gap(rig)
    assert rig.reviewer.calls == 2


async def test_a_command_reviewed_under_the_permit_before(rig: AwayTurnRig) -> None:
    """C：照甲審的，空檔裡換成目標不同的乙."""
    await rig.leave()

    async def _another() -> None:
        await rig.away.service.end(CHAT, "closed")
        await rig.away.open(goal="改做別的")

    assert "[EXIT_CODE: 0]" in await rig.run()
    rig.gap = _another
    await _review_void_in_the_gap(rig)
    assert "[EXIT_CODE: 0]" in await rig.run()  # 照乙再審一次就可以


async def test_a_command_let_through_by_the_headless_switch(rig: AwayTurnRig) -> None:
    """D：不是照許可放行的（全域 ``headless_terminal``、直接呼叫），空檔裡才開許可."""
    rig.config["headless_terminal"] = True
    rig.step_out()

    async def _open() -> None:
        await rig.away.open()

    rig.gap = _open
    result = await terminal.execute_command(
        "make clean", A, auth_level="Auto", _approved_by=APPROVED_BY_AUTO_REVIEWER,
        session_id=CHAT, _call_id="c-direct", _ctx=rig.ctx,
    )  # fmt: skip
    assert rig.gap is None and await rig.away.valid() is not None
    assert reason(result) == PRESENCE_LAPSED and rig.started == []


async def test_a_command_you_approved_on_a_card(rig: AwayTurnRig) -> None:
    """E：人在卡上按過，空檔裡才開許可並離開：那張卡是在場時的決定."""
    rig.answer(_ESCALATE)
    assert "[EXIT_CODE: 0]" in await rig.run(approve=True)
    rig.gap = rig.leave
    await _refused_in_the_gap(rig, why="isolation_unavailable", approve=True)


@pytest.mark.parametrize("target", [PROJECT, OTHER_PROJECT, None])
async def test_coming_back_in_the_gap_and_changing_the_project(
    rig: AwayTurnRig, target: str | None
) -> None:
    """照許可審過、空檔裡你回來又換了專案：不在別的專案、也不在靈魂自己的空間跑；沒換也要重審."""
    await rig.leave()

    async def _back() -> None:
        rig.come_back()
        await execute("UPDATE user_sessions SET project_id = ? WHERE id = ?", target, CHAT)

    rig.gap = _back
    await _review_void_in_the_gap(rig)
    if target == PROJECT:
        assert "[EXIT_CODE: 0]" in await rig.run()  # 再叫一次就照在場的規則


async def test_coming_back_for_the_review_and_leaving_again(rig: AwayTurnRig, monkeypatch) -> None:
    """F：政策照許可算完你剛好回來，照在場審；空檔裡又離開。同一張許可也不算數."""
    await rig.leave()
    real = executor_module.policy_level
    decided: list[Any] = []

    async def _back_after_the_policy(*args: Any, **kwargs: Any) -> Any:
        decided.append(await real(*args, **kwargs))
        rig.come_back()
        return decided[-1]

    monkeypatch.setattr(executor_module, "policy_level", _back_after_the_policy)

    async def _out() -> None:
        rig.step_out()

    rig.gap = _out
    await _refused_in_the_gap(rig)
    rig.come_back()
    rig.step_out()  # 這次回來之後沒再離開：照在場審過的就跑
    assert "[EXIT_CODE: 0]" in await rig.run()
    assert decided[0].away is not None and decided[1].away is not None
    assert await rig.away.valid() is not None
    assert reviewer_module.AWAY_NOTE not in rig.reviewer.sent[0][0]


_NO = "不准 make clean，留著 build"


def _visit(rig: AwayTurnRig, how: str) -> Any:
    """回來、說話或拒絕（或什麼都沒做）、再離開；許可還是同一張."""

    async def _act() -> None:
        rig.come_back()
        if how == "said":
            await _say(rig, _NO)
        elif how == "refused":
            await human_refused(CHAT, rig.entry.stream_id)
        rig.step_out()

    return _act


async def _not_run_after_a_visit(rig: AwayTurnRig, how: str) -> None:
    """那一條作廢；再叫一次才送審，這次審查員知道你說了什麼."""
    assert rig.started == [] and await rig.away.valid() is not None
    assert await waiting() == []
    before = rig.reviewer.calls
    assert "[EXIT_CODE: 0]" in await rig.run()
    system, user = rig.reviewer.sent[-1]
    assert rig.reviewer.calls == before + 1
    told = (_NO in user, reviewer_module.REFUSED_NOTE in system)
    assert told == (how == "said", how == "refused")


@pytest.mark.parametrize("how", ["said", "refused", "looked"])
async def test_coming_back_and_leaving_again_during_the_review(rig: AwayTurnRig, how: str) -> None:
    """送審的內容在審查員想之前就寫好了：之後說的話它看不到，所以核准作廢."""
    await rig.leave()
    rig.reviewer.meanwhile = _visit(rig, how)
    assert reason(await rig.run()) == REVIEW_VOID
    await _not_run_after_a_visit(rig, how)


@pytest.mark.parametrize("how", ["said", "refused", "looked"])
async def test_coming_back_and_leaving_again_in_the_gap(rig: AwayTurnRig, how: str) -> None:
    await rig.leave()
    rig.gap = _visit(rig, how)
    await _review_void_in_the_gap(rig)
    await _not_run_after_a_visit(rig, how)


async def test_coming_back_and_leaving_again_while_the_review_waits_its_turn(
    rig: AwayTurnRig,
) -> None:
    """同一格前面還有審查在問，排隊的時候."""
    await rig.leave()
    cell = attended_cell(rig.ctx, unattended_breakers)
    assert cell is not None
    async with cell.lock:
        job = asyncio.create_task(rig.run())
        async with asyncio.timeout(5):
            while not cell.lock._waiters:
                await asyncio.sleep(0.01)
        await _visit(rig, "said")()
    assert reason(await job) == REVIEW_VOID
    await _not_run_after_a_visit(rig, "said")


async def test_coming_back_while_the_terminal_asks_about_the_permit(
    rig: AwayTurnRig, monkeypatch
) -> None:
    """終端自己查許可、還在讀帳號檔的時候你回來了，而且沒再離開."""
    await rig.leave()
    real, loop, armed = permits_module.live_person, asyncio.get_running_loop(), []

    async def _back() -> None:
        rig.come_back()

    def _person(*args: Any) -> Any:  # 在另一個執行緒
        if armed:
            armed.clear()
            asyncio.run_coroutine_threadsafe(_back(), loop).result(10)
        return real(*args)

    async def _arm() -> None:
        armed.append(True)

    monkeypatch.setattr(permits_module, "live_person", _person)
    rig.gap = _arm
    await _review_void_in_the_gap(rig)
    assert armed == [] and rig.clock.left is False


@pytest.mark.parametrize("when", ["review", "gap"])
async def test_the_real_buttons_void_it_too(rig: AwayTurnRig, when: str) -> None:
    await rig.leave()
    site, codes = Site(rig.away, rig.buffer), []

    async def _act() -> None:
        query = {"stream_id": rig.entry.stream_id}
        said = await site.ask("POST", "interjections", params=query, json={"text": _NO})
        left = await site.ask("POST", "presence/leave", params=query)
        codes.extend((said.status_code, left.status_code))

    if when == "gap":
        rig.gap = _act
    else:
        rig.reviewer.meanwhile = _act
    result = await rig.run()
    assert codes == [201, 200] and reason(result) == REVIEW_VOID
    await _not_run_after_a_visit(rig, "said")


async def test_a_review_that_uses_up_the_permit_still_lists_the_command(rig: AwayTurnRig) -> None:
    """審這一條剛好把許可的錢花完：這一輪接著就停，不會再叫一次，所以現在就要記進清單."""
    await rig.leave()
    await follow_permit(rig.ctx)
    rules = await rig.away.valid()
    assert rules is not None
    rules.meter.add(rules.max_usd - 0.0002)

    async def _cost() -> None:
        usage = {"prompt_tokens": 3000, "completion_tokens": 60}
        book_side_call(usage, model="claude-haiku-5-5")

    rig.reviewer.meanwhile = _cost
    assert reason(await rig.run()) == REVIEW_VOID and rig.started == []
    assert await rig.away.ended() == (True, "spent")
    assert await waiting() == [("execute_command", PRESENCE_LAPSED)]


async def test_a_permit_replaced_during_the_review_lists_nothing(rig: AwayTurnRig) -> None:
    """在場的花費已到上限，審查時換了一張許可：這一輪照新的那張接著做，沒跑的不算沒做到."""
    spend = rig.ctx[TURN_SPEND] = TurnSpend(1.0)
    spend.spent_usd = 1.2
    await rig.leave()
    await follow_permit(rig.ctx)

    async def _another() -> None:
        rig.come_back()
        await rig.away.service.end(CHAT, "closed")
        await rig.away.open(goal="new goal")
        rig.step_out()

    rig.reviewer.meanwhile = _another
    assert reason(await rig.run()) == REVIEW_VOID and rig.started == []
    assert not spend.reached()
    assert await waiting() == []


@pytest.mark.parametrize("away_again", [False, True])
async def test_a_void_review_tells_the_soul_to_call_again(rig: AwayTurnRig, away_again) -> None:
    """照字面做的靈魂也接得下去：不說危險、不說別再試；再叫一次就重新送審."""
    await rig.leave()

    async def _back() -> None:
        rig.come_back()
        if away_again:
            rig.step_out()

    rig.reviewer.meanwhile = _back
    told = json.loads(await rig.run())
    text = f"{told['message']} {told['suggestion']}"
    assert told["reason"] == REVIEW_VOID and "make clean" in told["message"]
    assert "Call it again" in text and "came back" in text
    assert "dangerous" not in text and "not retry" not in text and "safer" not in text
    assert "[EXIT_CODE: 0]" in await rig.run() and rig.reviewer.calls == 2


async def test_a_blocked_command_stays_blocked_when_the_review_is_void(
    rig: AwayTurnRig, monkeypatch
) -> None:
    """審完之後才進黑名單的：說不准，不叫它再試."""
    await rig.leave()

    async def _back() -> None:
        rig.come_back()
        monkeypatch.setattr(terminal, "_classify_command_strategy", lambda *_a, **_k: "DENY")

    rig.gap = _back
    await _refused_in_the_gap(rig, why="policy_block")


async def test_a_review_under_the_permit_never_uses_the_easier_rules(
    rig: AwayTurnRig, monkeypatch
) -> None:
    """照許可審的就不問「在場的寬鬆標準」能不能用；你在這時回來也一樣."""
    asked: list[str] = []

    async def _asked(*_args: Any, **_kwargs: Any) -> None:
        asked.append("asked")

    monkeypatch.setattr(executor_module, "attended_context_for", _asked)
    await rig.run()
    assert asked == ["asked"]  # 在場時照舊會問
    await rig.leave()
    await rig.run()
    assert asked == ["asked"] and rig.reviewer.calls == 2


async def test_a_yolo_turn_that_lapses_in_the_gap_counts_as_auto(rig: AwayTurnRig) -> None:
    """第二層：模式在終端再封頂一次，沒審過的不會因為傳進來的是 YOLO 就放行."""
    await rig.leave()
    permit = await rig.away.valid()
    assert permit is not None
    result = await terminal.execute_command(
        "make clean", A, auth_level="YOLO", session_id=CHAT, _call_id="c-yolo", _ctx=rig.ctx,
        _away_permit_id=(permit.permit_id, rig.clock.touches),
    )  # fmt: skip
    assert rig.levels[-1] is True  # 許可對得上，擋下它的是模式
    assert "[EXIT_CODE" not in result and rig.started == []


async def test_the_model_cannot_name_the_permit_itself(rig: AwayTurnRig) -> None:
    opened = await rig.away.open()
    seen = Recorder("[EXIT_CODE: 0]\nok")
    args = {"command": "make clean", "_away_permit_id": (opened.permit_id, 1)}
    await rig.run(args=args, mode="YOLO", handler=seen)
    (call,) = seen.calls
    assert call["_away_permit_id"] is None

    async def _out() -> None:
        rig.step_out()

    rig.gap = _out
    await _refused_in_the_gap(rig, args=args, mode="YOLO")


async def test_the_tool_is_told_which_permit_it_was_reviewed_under(rig: AwayTurnRig) -> None:
    seen = Recorder("[EXIT_CODE: 0]\nok")
    await rig.run(handler=seen)
    permit_id = await rig.leave()
    await rig.run(handler=seen)
    rig.come_back()
    rig.step_out()
    await rig.run(handler=seen)
    assert [call["_away_permit_id"] for call in seen.calls] == [
        None, (permit_id, 1), (permit_id, 3)
    ]  # fmt: skip


# --- 資料夾 -------------------------------------------------------------------------------------


async def test_swapping_the_project_between_the_two_reads_of_the_policy(
    rig: AwayTurnRig, monkeypatch
) -> None:
    """專案根讀到的是別的專案，問許可之前對話才換到許可的專案：不能在別的專案裡跑."""
    await execute("UPDATE user_sessions SET project_id = ?", OTHER_PROJECT)
    real = policy_module.session_project_root

    async def _then_swap(ctx: Any, session_id: str | None) -> Path | None:
        root = await real(ctx, session_id)
        await execute("UPDATE user_sessions SET project_id = ?", PROJECT)
        await rig.leave()
        return root

    monkeypatch.setattr(policy_module, "session_project_root", _then_swap)
    level = await policy_level(A, rig.ctx, CHAT, "c-swap", tool="execute_command", args={})
    assert await rig.away.valid() is not None
    assert (level.level, level.away) == ("none", None)


async def test_the_terminal_compares_the_folder_too(rig: AwayTurnRig, monkeypatch) -> None:
    await rig.leave()

    async def _other(_ctx: Any, _session_id: str | None) -> Path:
        return folder(rig, OTHER_PROJECT)

    monkeypatch.setattr(terminal, "session_project_root", _other)
    result = await rig.run()
    assert rig.reviewer.calls == 1  # 送審時還是對的專案
    assert reason(result) == REVIEW_VOID and rig.started == []


async def test_only_the_projects_own_folder_counts(rig: AwayTurnRig, tmp_path) -> None:
    await rig.leave()
    now = get_current_epoch()
    inside = folder(rig) / "src"
    outside = tmp_path / "elsewhere" / PROJECT
    for path in (inside, outside):
        path.mkdir(parents=True)
    assert (await away_rules(rig.ctx, folder(rig), now)) is not None
    for root in (None, inside, outside, folder(rig, OTHER_PROJECT), folder(rig).parent):
        assert await away_rules(rig.ctx, root, now) is None, root
    assert await rig.away.valid() is not None  # 這一次用不到，不是許可結束


async def test_while_you_are_here_the_permit_is_not_asked(rig: AwayTurnRig, monkeypatch) -> None:
    await rig.leave()
    rig.come_back()
    asked = _count(rig, monkeypatch)
    await rig.run()
    assert asked == [] and len(rig.started) == 1


# --- 結束了就不能跑 -----------------------------------------------------------------------------


_AT_THE_END = {
    **{name: happens for name, (happens, _undone, _reason) in _ENDINGS.items()},
    "closed": lambda away: away.service.end(CHAT, "closed"),
    "stopped": lambda away: away.service.end(CHAT, "stopped"),
    "conversation deleted": lambda _away: execute("DELETE FROM user_sessions"),
    "project deleted": lambda _away: execute("DELETE FROM projects"),
}


@pytest.mark.parametrize("name", _AT_THE_END)
@pytest.mark.parametrize("when", ["before", "gap"])
async def test_every_ending_refuses_the_next_command(rig: AwayTurnRig, name: str, when) -> None:
    """結束之後的下一條，和已經送審、還沒開始的那一條."""
    await rig.leave()

    async def _ends() -> None:
        await _AT_THE_END[name](rig.away)

    if when == "gap":
        rig.gap = _ends
    else:
        await _ends()
    result = await rig.run("ls")
    assert rig.gap is None and rig.reviewer.calls == (1 if when == "gap" else 0)
    assert "[EXIT_CODE" not in result and rig.started == []
    given_away = name == "project given away"  # 專案換了主人：先說專案不是你的（ADR-0377）
    if when == "gap":
        assert _why_not(result) == (PROJECT_NOT_YOURS if given_away else REVIEW_VOID)
        again = await rig.run("ls")  # 照著再叫一次：許可真的沒了，這次說你離開了
        assert "[EXIT_CODE" not in again and rig.started == []
        if given_away:
            assert _why_not(again) == PROJECT_NOT_YOURS and await waiting() == []
        elif not name.endswith("deleted"):
            assert await waiting() == [("execute_command", PRESENCE_LAPSED)]


@pytest.mark.parametrize("when", ["before", "review", "gap"])
async def test_a_co_owners_project_is_never_used(rig: AwayTurnRig, when: str) -> None:
    """許可開著時，對話改綁共同擁有者的專案：不在那裡跑，也不改到個人空間跑（ADR-0377）."""
    await execute("UPDATE projects SET owner_user_id = 'co-owner' WHERE id = ?", OTHER_PROJECT)
    await rig.leave()

    async def _bound_elsewhere() -> None:
        await execute("UPDATE user_sessions SET project_id = ?", OTHER_PROJECT)

    if when == "before":
        await _bound_elsewhere()
    elif when == "review":
        rig.reviewer.meanwhile = _bound_elsewhere
    else:
        rig.gap = _bound_elsewhere
    assert _why_not(await rig.run("ls")) == PROJECT_NOT_YOURS
    assert rig.gap is None and rig.reviewer.meanwhile is None and rig.started == []
    assert rig.reviewer.calls == (0 if when == "before" else 1)
    assert _why_not(await rig.run("ls")) == PROJECT_NOT_YOURS and rig.started == []


async def test_an_unread_project_owner_refuses_and_keeps_the_permit(
    rig: AwayTurnRig, monkeypatch
) -> None:
    """當下讀不到專案是誰的：不跑、說原因；讀得到之後照同一張許可重新送審."""
    await rig.leave()
    with monkeypatch.context() as patch:
        unread = AsyncMock(side_effect=OSError("locked"))
        patch.setattr(policy_module, "read_project_owner", unread)
        assert _why_not(await rig.run("ls")) == PROJECT_OWNER_UNREAD
    assert rig.reviewer.calls == 0 and rig.started == []
    assert await rig.away.valid() is not None
    await rig.run("ls")
    assert rig.reviewer.calls == 1 and len(rig.started) == 1


async def test_spent_in_the_gap(rig: AwayTurnRig) -> None:
    await rig.leave()

    async def _spend() -> None:
        rules = await rig.away.valid()
        assert rules is not None
        rules.meter.add(11)

    rig.gap = _spend
    await _review_void_in_the_gap(rig)
    assert await rig.away.ended() == (True, "spent")


async def test_not_knowing_refuses_once_and_works_again(rig: AwayTurnRig) -> None:
    await rig.leave()

    async def _unreadable() -> None:
        rig.away.config_unreadable()

    rig.gap = _unreadable
    await _review_void_in_the_gap(rig)
    from_now = await rig.run()
    assert reason(from_now) == PRESENCE_LAPSED and rig.reviewer.calls == 1
    rig.away.configure({"enabled": True, "accounts": {HUMAN.agent_id: {"max_total_usd": 20}}})
    assert "[EXIT_CODE: 0]" in await rig.run()


async def test_the_executor_is_down(rig: AwayTurnRig) -> None:
    await rig.leave()
    rig.executor_up = False
    result = await rig.run()
    assert "executor_unreachable" in result
    assert rig.reviewer.calls == 0 and rig.started == []
    decision, _root = await policy_module._decide(A, rig.ctx, CHAT, "execute_command", True)
    assert decision.level == "none" and decision.away is None  # 沒有隔離就不說是靠許可


async def test_being_here_never_asks_about_the_permit(
    rig: AwayTurnRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """在場時和沒有這個功能一樣：政策與終端都不去問."""
    await rig.leave()
    rig.come_back()
    asked: list[Any] = []

    async def _rules(*args: Any) -> None:
        asked.append(args)

    monkeypatch.setattr(policy_module, "permit_rules", _rules)
    rig.answer('{"verdict": "allow", "reason": "ok"}')
    assert "[EXIT_CODE: 0]" in await rig.run() and asked == []


async def test_a_turn_that_is_over_runs_nothing(rig: AwayTurnRig) -> None:
    await rig.leave()
    await rig.buffer.finish(CHAT, stream_id=rig.entry.stream_id)
    await rig.run()
    assert rig.started == [] and await rig.away.valid() is not None


# --- 別人用不到 ---------------------------------------------------------------------------------


def _count(rig: AwayTurnRig, monkeypatch) -> list[tuple[str, ...]]:
    """查了幾次許可."""
    asked: list[tuple[str, ...]] = []
    real = rig.away.service.valid

    async def _valid(*args: str) -> Any:
        asked.append(args)
        return await real(*args)

    monkeypatch.setattr(rig.away.service, "valid", _valid)
    return asked


@pytest.mark.parametrize("name", [*_NOT_THIS_TURN, "sns", "replaced turn", "copied subagent"])
async def test_nobody_else_gets_it_and_nothing_is_read(
    rig: AwayTurnRig, monkeypatch, name: str
) -> None:
    await rig.leave()
    asked = _count(rig, monkeypatch)
    changes: dict[str, Any] = {
        "sns": {"resumable_stream": False, "ui_requester": None, "human_principal_id": None},
        "replaced turn": {"turn_stream_id": "older"},
        "copied subagent": {
            "subagent_run": True,
            AWAY_PERMIT: copy.deepcopy(rig.ctx)[AWAY_PERMIT],
            PARENT_PRESENCE: rig.clock,
        },
        **_NOT_THIS_TURN,
    }[name]
    if name == "still here":
        changes = {TURN_PRESENCE: fresh()}
    if name == "no person":
        changes = {**changes, "human_principal_id": None}
    ctx = rig.ctx | changes
    assert await away_rules(ctx, folder(rig), get_current_epoch()) is None
    assert asked == []
    handle = ctx[AWAY_PERMIT]
    assert not isinstance(handle, _Handle) or handle.asked == 0


@pytest.mark.parametrize("tool", ["delete", "dispatch_subagent", GIT_WRITE_TOOL])
async def test_other_tools_are_still_refused(rig: AwayTurnRig, monkeypatch, tool: str) -> None:
    await rig.leave()
    asked = _count(rig, monkeypatch)
    recorder = Recorder()
    args = {
        "delete": {"path": "a.md", "scope": "personal"},
        "dispatch_subagent": {"goal": "查一下"},
        GIT_WRITE_TOOL: {"action": "commit", "branch": "f", "message": "m", "paths": ["a.txt"]},
    }[tool]
    for mode in ("Auto", "YOLO"):
        result = await rig.run(tool=tool, args=args, mode=mode, handler=recorder)
        assert reason(result) == PRESENCE_LAPSED
    assert recorder.calls == [] and rig.reviewer.calls == 0 and asked == []


@pytest.mark.parametrize("tool", [VERIFY_ACTION, GIT_WRITE_TOOL])
async def test_the_level_of_other_project_commands_does_not_change(
    rig: AwayTurnRig, tool: str
) -> None:
    await rig.leave()
    level = await policy_level(A, rig.ctx, CHAT, "c-other", tool=tool, args={})
    assert (level.level, level.away) == ("none", None)
    assert rig.levels == [False]


async def test_a_dispatched_subagent_starts_without_it(rig: AwayTurnRig) -> None:
    """派出時清掉；花費仍記在派它的那一輪."""
    await rig.leave()
    parent = PipelineContext(**rig.ctx)
    child = copy.deepcopy(parent)
    assert child[AWAY_PERMIT] is parent[AWAY_PERMIT]
    subagent_tools._mark_subagent_run(child, parent, "goal", subagent_tools._NO_SCOPE)
    assert child[AWAY_PERMIT] is None and parent[AWAY_PERMIT] is not None
    assert child[TURN_SPEND] is turn_spend(parent)


async def test_a_lapsed_turn_never_uses_the_old_terminal_channel(rig: AwayTurnRig) -> None:
    """沒有別的原因可說時（現在走不到）也拒絕，不回 None 讓終端走遺留通道."""
    rig.step_out()
    permit = LevelDecision("executor", away=PermitRules("p", GOAL, "/f", 1, 1.0, 1e12, None))
    call = SimpleNamespace(
        name="execute_command", ctx=rig.ctx, isolation=permit, is_terminal=True,
        pre_hooks=SimpleNamespace(ask=False), decision=SimpleNamespace(reason=None),
    )  # fmt: skip
    text = executor_module._unattended_denial(call, None, human_only=False)
    assert text is not None and reason(text) == PRESENCE_LAPSED
    heartbeat = SimpleNamespace(**{**vars(call), "ctx": {"heartbeat_run": True}})
    assert executor_module._unattended_denial(heartbeat, None, human_only=False) is None


# --- 審查員：沒開許可時一個字都不變 -------------------------------------------------------------


def _reviewer_with(text: str = '{"verdict": "allow", "reason": "ok"}', **config: Any) -> Any:
    completer = CountingCompleter(text)
    settings = {"model": "claude-haiku-5-5", "max_tokens": 300, "timeout_s": 7.0, **config}
    return AutoReviewer(completer, config_loader=lambda: settings), completer


async def test_the_note_is_only_for_commands_under_a_permit() -> None:
    reviewer, completer = _reviewer_with()
    intent = chat_intent([{"role": "user", "content": "跑測試"}])
    plain = review_request(human_present=False, subagent_command=True, user_intent=intent)
    await reviewer.review(A, plain)
    away = review_request(human_present=False, away_permit_command=True, user_intent=intent)
    await reviewer.review(A, away)
    first, second = completer.sent
    assert first[0] == SYSTEM_PROMPT and second[0] == SYSTEM_PROMPT + reviewer_module.AWAY_NOTE
    assert first[1] == second[1]
    digest = hashlib.sha256(reviewer_module.AWAY_NOTE.encode("utf-8")).hexdigest()
    assert digest == "d483239c28569903276031cdbf5c5b813d1371551f858360383e6fb1d27216f1"


async def test_withdrawn_words_are_still_mentioned_under_a_permit() -> None:
    async def taken_back() -> bool:
        return True

    reviewer, completer = _reviewer_with()
    await reviewer.review(
        A, review_request(human_present=False, away_permit_command=True, taken_back=taken_back)
    )
    system = completer.sent[0][0]
    assert reviewer_module.AWAY_NOTE in system and reviewer_module.WITHDRAWN_NOTE in system


async def test_a_permit_only_opens_the_review_of_commands() -> None:
    reviewer, completer = _reviewer_with()
    tool = review_request(human_present=False, away_permit_command=True, is_command=False)
    assert (await reviewer.review(A, tool)).code == "headless_tool"
    nobody = review_request(human_present=False)
    assert (await reviewer.review(A, nobody)).code == "headless_terminal"
    assert completer.calls == 0
    empty, _completer = _reviewer_with(model="")
    asked = review_request(human_present=False, away_permit_command=True)
    assert (await empty.review(A, asked)).code == "unconfigured"


def test_the_goal_is_cut_like_any_other_message() -> None:
    parent = chat_intent([{"role": "user", "content": "跑測試"}])
    intent = away_permit_intent("x" * 2000, parent)
    assert intent.source is IntentSource.AWAY_PERMIT and intent.parent == parent
    assert len(intent.messages[0]) < 1100 and intent.messages[0].endswith("[truncated]")
    assert away_permit_intent("g", {"messages": ["made up"]}).parent.messages == ()


# --- 只有這幾處問 -------------------------------------------------------------------------------


_SRC = Path(__file__).resolve().parents[2] / "ToukaProxy" / "src"


def _callers(name: str) -> set[str]:
    found = set()
    for path in _SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and name in (
                getattr(node.func, "id", None),
                getattr(node.func, "attr", None),
            ):
                found.add(path.relative_to(_SRC).as_posix())
    return found


def test_who_asks_about_being_there_and_about_the_permit() -> None:
    """多一處就是多一個會因為許可而放行的地方：要先審查再加進來."""
    both = {"services/isolation/policy.py", "tools/terminal.py"}
    assert _callers("away_rules") == both
    assert _callers("commands_attended") == both
    assert _callers("permit_rules") == {
        "services/isolation/policy.py",
        "services/turn_spend.py",
    }
