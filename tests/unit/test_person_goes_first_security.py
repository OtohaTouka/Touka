"""你說話，先接你的：真的資料庫、串流緩衝、dispatcher 與 ``/awaken``（ADR-0393）.

- 心跳跑到一半有人說話：在下一個步驟停下，做到的馬上放回他那句話前面，剩下的之後接著跑。
- 停止照舊優先：重查途中、收尾途中按的都算數。
- 回覆時排的下一句：那一輪一結束就在等的心跳先讓它走，最多等到收尾本來的上限。
- 你那句存好了、請求還在路上：接回與剪裁都等它到；只貼圖、只附檔、按重新產生也一樣。
- 你改了更早的訊息：剩下的還知道排程要它做什麼。外人的訊息對同一個脈衝只切斷一次。
全部離線：SQLite 只在測試沙盒，模型是假的。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, Mock

import pytest
from src.models.session_persistence import PersistedStreamAdmission
from src.routers import heartbeat as hb
from src.routers import ui_sessions
from src.services import chat_trim_wait, turn_checkpoints
from src.services import dispatcher as dispatcher_mod
from src.services.after_turn import after_turn
from src.services.chat_trim_wait import closing_saves
from src.services.interjection_queue import interjection_queue
from src.services.parent_turn import CUT_FOR_PERSON, person_waiting
from src.services.reply_in_flight import replying
from src.services.stream_buffer_service import stream_buffer_service
from src.utils import async_db, turn_checkpoints_db
from src.utils.async_db import SessionPersistenceError, SessionSnapshot
from src.utils.history_manager import TreeMessageManager
from src.utils.sse import sse_line
from src.utils.time_utils import get_current_epoch
from src.utils.turn_notices import NOTICE_PERSON_FIRST, turn_notice_event
from src.utils.user_intent import HEARTBEAT_INIT_PREFIX

from tests.support.session_scope import HUMAN, A, B, raw_row, seed, ui_save
from tests.support.session_scope import scope_db as scope_db
from tests.unit.test_heartbeat_deferred import (
    ANSWER,
    Again,
    _put_off,
    _real_trim,
    finished,
    mark,
    nothing_happens,
    reasons,
    said,
    saved_replies,
    screen_saves_the_rich_reply,
    session_checkpoints,
    until,
    wakings,
    writes,
)
from tests.unit.test_heartbeat_deferred import quiet_run as quiet_run
from tests.unit.test_heartbeat_session_scope_security import (
    awaken,
    pulse_dependencies,
    web_turn_in_the_home,
)
from tests.unit.test_heartbeat_session_scope_security import heartbeat_gates as heartbeat_gates
from tests.unit.test_turn_checkpoints import terminal_of

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from types import SimpleNamespace

pytestmark = [
    pytest.mark.asyncio, pytest.mark.usefixtures("scope_db", "heartbeat_gates", "quiet_run"),
]


async def says(text: str) -> None:
    """人在畫面上說一句：先存進對話."""
    tree = json.loads((await raw_row())["messages"])
    asked = TreeMessageManager.append_node(tree, "user", text)
    assert (await ui_save(messages=asked)).persistence.status == "saved"


async def last_lines() -> list[str]:
    """種子那兩則之後的每一則（提示只看最後一行）."""
    return [text.rsplit("\n", 1)[-1] for _role, text in await said()][2:]


class You:
    """你說一句、那一輪還在跑；``done`` 之後才結束."""

    def __init__(self) -> None:
        self.turn = stream_buffer_service.pending_request("chat", HUMAN)

    async def speak(self) -> None:
        self.turn.__enter__()
        await says("are you there")

    def done(self) -> None:
        self.turn.__exit__(None, None, None)


def cut(*words: str, after: Any = None) -> Any:
    """脈衝做到一半停下：迴圈記下那一格、送出小提示（迴圈本身的測試在 ``…_steps_security``）."""

    async def body() -> AsyncIterator[str]:
        context = hb.dispatch_request.call_args.kwargs["context"]
        async for frame in writes(*words, after=after)():
            yield frame
        context[CUT_FOR_PERSON] = True
        yield sse_line(turn_notice_event(NOTICE_PERSON_FIRST, "later"))

    return body


async def beat(pulses: int = 1) -> None:
    _result, tasks = await awaken(A, session_id="chat", pulse_count=pulses)
    await tasks()


# ── 做到的留下，剩下的之後再做 ─────────────────────────────────────────


async def test_what_a_pulse_wrote_goes_before_what_you_said_and_the_rest_runs_later(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """心跳跑到一半你說了話：它寫的不等一分鐘就在你那句前面，剩下的脈衝讀得到它."""
    await seed()
    you = You()
    pulse_dependencies(monkeypatch, writes("first note", after=you.speak))
    await beat(2)
    ((_key, left),) = mark().items()
    assert finished(quiet_run) == [] and (left["done"], left["total"]) == (1, 2)
    assert await last_lines() == ["wake", "are you there"]  # 你那一輪還在跑：不動對話
    dispatch = pulse_dependencies(monkeypatch, writes("second note"))
    you.done()
    await until(lambda: quiet_run.finished.called)
    lines = await last_lines()
    assert lines == ["wake", "first note", "are you there", "second note"]
    assert finished(quiet_run) == [("completed", 2, 2)] and mark() == {}
    sent = [message.content for message in dispatch.await_args.kwargs["request"].messages]
    assert any("first note" in one for one in sent)


async def test_the_last_pulse_is_put_back_at_once_too_and_only_once(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """沒有剩的脈衝也一樣；六十秒的補存剛好同時到，還是只有一則."""
    monkeypatch.setattr(turn_checkpoints, "LATE_SAVE_SECONDS", 0.02)
    await seed()
    you = You()
    pulse_dependencies(monkeypatch, writes("first note", after=you.speak))
    await beat()
    assert finished(quiet_run) == [("completed", 1, 1)] and after_turn.counts() == 1
    you.done()
    await until(lambda: not after_turn.counts())
    await nothing_happens()
    assert await last_lines() == ["wake", "first note", "are you there"]
    assert await session_checkpoints() == 0


async def test_the_minute_is_not_waited_for(monkeypatch: pytest.MonkeyPatch) -> None:
    await seed()
    you = You()
    pulse_dependencies(monkeypatch, writes("first note", after=you.speak))
    await beat()
    you.done()
    await until(lambda: not after_turn.counts())
    assert await last_lines() == ["wake", "first note", "are you there"]


async def test_a_first_write_that_failed_is_written_again_before_it_is_put_back(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """定稿的那次寫入剛好碰上資料庫忙：接回之前再寫一次，不用多等一分鐘."""
    await seed()
    real = turn_checkpoints_db.save_progress
    failed: list[object] = []

    async def busy_once(db: Any, *row: Any) -> None:
        if "settled" in row[-1] and not failed:
            failed.append(row)
            raise OSError
        await real(db, *row)

    monkeypatch.setattr(turn_checkpoints_db, "save_progress", busy_once)
    you = You()
    pulse_dependencies(monkeypatch, writes("first note", after=you.speak))
    await beat()
    you.done()
    await until(lambda: not after_turn.counts())
    assert len(failed) == 1 and await last_lines() == ["wake", "first note", "are you there"]


async def test_a_pulse_that_was_cut_is_not_counted_and_runs_again(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """做到一半的：寫下的留著、不標成停止；那一個脈衝之後再跑一次."""
    await seed()
    you = You()
    pulse_dependencies(monkeypatch, cut("half a note", after=you.speak))
    await beat()
    ((_key, left),) = mark().items()
    assert (left["done"], left["total"]) == (0, 1) and finished(quiet_run) == []
    pulse_dependencies(monkeypatch, writes("whole note"))
    you.done()
    await until(lambda: quiet_run.finished.called)
    assert await last_lines() == ["wake", "half a note", "are you there", "whole note"]
    assert finished(quiet_run) == [("completed", 1, 1)]
    nodes = json.loads((await raw_row())["messages"])["messages"].values()
    (half,) = [node for node in nodes if node["content"] == "half a note"]
    assert [notice["kind"] for notice in half["notices"]] == ["person_first"]
    assert not {"generationStopped", "interrupted", "generationFailed"} & half.keys()


async def test_a_pulse_cut_before_it_did_anything_leaves_nothing(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    await seed()
    you = You()
    pulse_dependencies(monkeypatch, cut(after=you.speak))
    await beat()
    assert await session_checkpoints() == 0
    pulse_dependencies(monkeypatch, writes("whole note"))
    you.done()
    await until(lambda: quiet_run.finished.called)
    assert await last_lines() == ["wake", "are you there", "whole note"]


async def test_a_turn_that_came_and_went_while_a_tool_ran_still_goes_first(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """工具跑很久，你說的那一輪都結束了：不再忙，做到的照樣放在你那句前面."""
    await seed()

    async def came_and_went() -> None:
        await stream_buffer_service.create("chat", identity=HUMAN)
        await says("are you there")
        await stream_buffer_service.finish("chat")

    pulse_dependencies(monkeypatch, writes("first note", after=came_and_went))
    await beat()
    await until(lambda: not after_turn.counts())
    assert await last_lines() == ["wake", "first note", "are you there"]
    assert finished(quiet_run) == [("completed", 1, 1)]


async def test_an_incognito_turn_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    await seed()
    turn = stream_buffer_service.pending_request("chat", HUMAN, incognito=True)

    async def hidden() -> None:
        turn.__enter__()

    pulse_dependencies(monkeypatch, writes("first note", after=hidden))
    await beat()
    turn.__exit__(None, None, None)
    assert await last_lines() == ["wake", "first note"] and after_turn.counts() == 0
    assert finished(quiet_run) == [("completed", 1, 1)]


async def test_a_database_that_is_busy_only_puts_it_off(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """寫不進去：定稿、馬上再試；剩下的脈衝照跑."""
    await seed()
    real = hb.session_service.conditional_save_session
    failed: list[object] = []

    async def busy_once(*args: Any, **kwargs: Any) -> Any:
        if not failed:
            failed.append(args)
            raise SessionPersistenceError
        return await real(*args, **kwargs)

    async def is_busy() -> None:
        monkeypatch.setattr(hb.session_service, "conditional_save_session", busy_once)

    body = writes("a note", after=is_busy)
    pulse_dependencies(monkeypatch, body)
    await beat(2)
    await until(lambda: quiet_run.finished.called)
    assert len(failed) == 1 and finished(quiet_run) == [("completed", 2, 2)]
    lines = await last_lines()
    assert lines[:2] == ["wake", "a note"] and lines[-1] == "a note" and len(lines) == 4


async def test_a_conversation_deleted_meanwhile_ends_the_run(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """對話不在了不是有人說話：照舊以出錯結束，剩下的不空跑."""
    await seed()

    async def deleted() -> None:
        async with async_db.get_async_db() as db:
            await db.execute("DELETE FROM user_sessions WHERE id = 'chat'")
            await db.commit()

    pulse_dependencies(monkeypatch, writes("first note", after=deleted))
    await beat(3)
    assert finished(quiet_run) == [("error", 0, 3)] and after_turn.counts() == 0


@pytest.mark.parametrize("how", ["made again", "the prompt was deleted"])
async def test_another_conversation_or_a_deleted_prompt_ends_the_run_too(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace, how: str
) -> None:
    """同一個編號的對話刪掉又建回來、或你把心跳的提示刪了：不寫進去，剩下的也不跑."""
    await seed()

    async def not_the_same_any_more() -> None:
        if how == "made again":
            revision = (
                await async_db.session_service.read_persistence_snapshot("chat", HUMAN)
            ).revision
            await ui_sessions.delete_session("chat", if_match=revision, identity=HUMAN)
            await seed()
            return
        tree = json.loads((await raw_row())["messages"])
        gone = tree["messages"].pop(tree["currentId"])
        tree["currentId"] = gone["parentId"]
        tree["messages"][gone["parentId"]]["childrenIds"] = []
        assert (await ui_save(messages=tree)).persistence.status == "saved"

    dispatch = pulse_dependencies(monkeypatch, writes("a note", after=not_the_same_any_more))
    await beat(3)
    assert finished(quiet_run) == [("error", 0, 3)] and after_turn.counts() == 0
    assert dispatch.await_count == 1 and await last_lines() == []


@pytest.mark.parametrize("pulses", [2, 3])
async def test_a_deleted_go_on_prompt_ends_the_run_too(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace, pulses: int
) -> None:
    """第二個脈衝接在「請繼續」後面：那則被你刪了，它寫的沒有地方放，不能算做完."""
    await seed()

    async def deletes_its_prompt() -> None:
        tree = json.loads((await raw_row())["messages"])
        gone = tree["messages"].pop(tree["currentId"])
        if "請繼續" in gone["content"]:
            tree["currentId"] = gone["parentId"]
            assert (await ui_save(messages=tree)).persistence.status == "saved"

    dispatch = pulse_dependencies(monkeypatch, writes("a note", after=deletes_its_prompt))
    await beat(pulses)
    assert finished(quiet_run) == [("error", 1, pulses)] and after_turn.counts() == 0
    assert dispatch.await_count == 2 and await last_lines() == ["wake", "a note"]


async def test_what_you_said_and_then_deleted_does_not_run_the_rest(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    await seed()
    you = You()

    async def spoke_and_deleted() -> None:
        await you.speak()
        async with async_db.get_async_db() as db:
            await db.execute("DELETE FROM user_sessions WHERE id = 'chat'")
            await db.commit()

    dispatch = pulse_dependencies(monkeypatch, writes("first note", after=spoke_and_deleted))
    await beat(3)
    you.done()
    await until(lambda: quiet_run.finished.called)
    assert finished(quiet_run) == [("interrupted", 1, 3)] and dispatch.await_count == 1


async def test_a_conversation_that_changed_hands_keeps_what_was_written(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """歸屬變了照舊不寫、不再跑；寫到的先定稿，不會跟著不見."""
    await seed()

    async def another_soul() -> None:
        async with async_db.get_async_db() as db:
            await db.execute("UPDATE user_sessions SET agent_id = ?", (B.agent_id,))
            await db.commit()

    pulse_dependencies(monkeypatch, writes("first note", after=another_soul))
    await beat(2)
    assert finished(quiet_run) == [("error", 0, 2)] and after_turn.counts() == 0
    (row,) = await async_db.session_service.turn_checkpoints()
    assert row.content == "first note" and row.node_fields == {"settled": True}
    assert await last_lines() == ["wake"]


@pytest.mark.parametrize("spoke", [True, False])
async def test_without_a_checkpoint_it_is_saved_the_way_it_was(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace, spoke: bool
) -> None:
    """存檔點沒建成就沒有地方放：直接存；真的撞上你的存檔才是出錯."""
    monkeypatch.setattr(async_db, "_open_turn_checkpoint", AsyncMock(side_effect=OSError))
    await seed()
    you = You()

    async def only_the_request() -> None:
        you.turn.__enter__()

    after = you.speak if spoke else only_the_request
    pulse_dependencies(monkeypatch, writes("first note", after=after))
    await beat()
    you.done()
    assert finished(quiet_run) == [("error", 0, 1) if spoke else ("completed", 1, 1)]
    assert await last_lines() == ["wake", "are you there" if spoke else "first note"]


async def test_a_message_nobody_answered_does_not_change_what_was_asked_for(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """被 hook 擋下、畫面沒回來拿掉的那一句：重新觸發剩下的照原本的原意；有回覆的才算數."""
    person = Again(monkeypatch, 1)
    await person.pressed(2)
    await says("never answered")
    person.leaves()
    await until(lambda: quiet_run.finished.called)
    assert person.intents == [("private A",)] * 2


# ── 你改了更早的訊息：剩下的還知道要做什麼 ──────────────────────────────


def it_ran_yesterday() -> dict[str, Any]:
    """同一個排程昨天跑過一次，之後你和它說過話."""
    return {
        "messages": {
            "p": {"id": "p", "role": "user", "content": f"{HEARTBEAT_INIT_PREFIX}…】\n\nwake",
                  "parentId": None, "timestamp": int((get_current_epoch() - 86400) * 1000)},
            "r": {"id": "r", "role": "assistant", "content": "done yesterday", "parentId": "p"},
            "u": {"id": "u", "role": "user", "content": "private A", "parentId": "r"},
            "a": {"id": "a", "role": "assistant", "content": "answer A", "parentId": "u"},
        },
        "currentId": "a",
    }


async def edits_the_first_message(*, answered: bool = True) -> None:
    """人把更早的那一則改了重送：目前這一版裡沒有心跳的提示."""
    tree = json.loads((await raw_row())["messages"])
    above = tree["messages"]["u"]["parentId"]
    asked = TreeMessageManager.append_node(tree, "user", "edited", parent_id=above, reply_id="u2")
    asked["messages"]["u2"]["parentId"] = above
    if answered:
        asked = TreeMessageManager.append_node(asked, "assistant", "reply to your edit")
    assert (await ui_save(messages=asked)).persistence.status == "saved"


@pytest.mark.parametrize("answered", [True, False])
async def test_the_rest_is_told_again_what_to_do_when_you_changed_an_earlier_message(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace, answered: bool
) -> None:
    """排程的提示留在原本那一版：在現在這一版再寫一次；昨天同一個排程的提示不算數."""
    await seed(tree=it_ran_yesterday())
    you = You()

    async def speak() -> None:
        you.turn.__enter__()
        await edits_the_first_message(answered=answered)

    pulse_dependencies(monkeypatch, cut("half a note", after=speak))
    await beat(2)
    dispatch = pulse_dependencies(monkeypatch, writes("a note"))
    you.done()
    await until(lambda: quiet_run.finished.called)
    first, second = [call.kwargs["request"].messages for call in dispatch.await_args_list]
    assert first[-1].content.startswith(HEARTBEAT_INIT_PREFIX)
    assert first[-1].content.endswith("\n\nwake")
    assert "請繼續" in second[-1].content  # 寫過一次就看得到了
    mine = ["edited", "reply to your edit"] if answered else ["edited"]
    lines = await last_lines()
    assert lines[:-2] == [*mine, "wake", "a note"] and lines[-1] == "a note"
    assert finished(quiet_run) == [("completed", 2, 2)]
    nodes = json.loads((await raw_row())["messages"])["messages"].values()
    (half,) = [node for node in nodes if node["content"] == "half a note"]
    assert half["id"] not in {node["parentId"] for node in nodes}  # 做到的留在原本那一版
    told = [node for node in nodes if node["content"].endswith("\n\nwake")]
    assert len(told) == 3 and not any(node.get("name") for node in told)  # 昨天、原本、再寫的


async def test_the_rest_of_a_retrigger_has_no_prompt_to_write_again(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    person = Again(monkeypatch, 1)
    await person.pressed(2)
    await edits_the_first_message()
    person.leaves()
    await until(lambda: quiet_run.finished.called)
    nodes = json.loads((await raw_row())["messages"])["messages"].values()
    assert not any(HEARTBEAT_INIT_PREFIX in node["content"] for node in nodes)
    assert person.intents == [("private A",), ("edited",)]


# ── 外人的訊息不能一直切斷它 ────────────────────────────────────────────


async def test_an_outsider_can_cut_the_same_pulse_only_once(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """外人連發：被切斷過的那個脈衝重跑時做完，不會把當天的次數用光；下一個脈衝照樣先讓他一次."""
    await seed()
    replies: list[Any] = []

    async def body() -> AsyncIterator[str]:
        context = hb.dispatch_request.call_args.kwargs["context"]
        replies.append(replying("chat"))
        replies[-1].__enter__()
        gives_way = person_waiting(context)
        async for frame in (cut("half a note") if gives_way else writes("whole note"))():
            yield frame

    pulse_dependencies(monkeypatch, body)
    await beat(2)
    for ran in (1, 2, 3):  # 每次都有外人的一則在回；回完了才輪到剩下的
        await until(lambda ran=ran: len(replies) == ran and after_turn.has_waiting("chat"))
        assert finished(quiet_run) == []
        replies[-1].__exit__(None, None, None)
    await until(lambda: quiet_run.finished.called)
    replies[-1].__exit__(None, None, None)
    assert finished(quiet_run) == [("completed", 2, 2)] and len(replies) == 4
    wrote = [text for role, text in (await said())[2:] if role == "assistant"]
    assert wrote == ["half a note", "whole note"] * 2


@pytest.mark.parametrize("answered", [True, False])
async def test_an_outsider_who_writes_while_it_runs_again_loses_nothing(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace, answered: bool
) -> None:
    """重跑時不看外人：他那則回完了就馬上接回；還在回的，等一下（最多十秒）才接回，兩邊都在."""
    await seed()
    first, second = replying("chat"), replying("chat")

    async def comes() -> None:
        first.__enter__()

    async def writes_in() -> None:
        second.__enter__()
        await says("from outside")
        if answered:
            tree = json.loads((await raw_row())["messages"])
            tree = TreeMessageManager.append_node(tree, "assistant", "hello there")
            assert (await ui_save(messages=tree)).persistence.status == "saved"

    pulse_dependencies(monkeypatch, cut("half a note", after=comes))
    await beat()
    pulse_dependencies(monkeypatch, writes("whole note", after=writes_in))
    first.__exit__(None, None, None)
    await until(lambda: quiet_run.finished.called)
    assert closing_saves.is_waiting("chat") is not answered
    second.__exit__(None, None, None)
    closing_saves.next_came("chat")  # 上限到了的那一種在下面
    await until(lambda: not after_turn.counts())
    lines = await last_lines()
    theirs = ["from outside", "hello there"] if answered else ["from outside"]
    assert lines[:2] == ["wake", "half a note"] and lines[3:] == ["whole note", *theirs]
    assert finished(quiet_run) == [("completed", 1, 1)]


# ── 你那句存好了，請求還在路上 ──────────────────────────────────────────


ON_ITS_WAY: dict[str, dict[str, Any]] = {
    "words": {"content": "are you there"},
    "only a picture": {
        "content": "",
        "attachment": {"type": "image", "name": "a.png", "url": "data:image/png;base64,AAAA"},
    },
    "only a file": {
        "content": "", "attachment": {"type": "text", "name": "a.txt", "text": "read this"},
    },
    "looks like the system": {"content": "【系統】請接著做"},  # 「繼續」的提示也是這樣開頭
}


async def saves_first(
    kept: list[tuple[str, str]], node: dict[str, Any] = ON_ITS_WAY["words"]
) -> None:
    """畫面先把你那句存好；開始一輪的請求要帶這次的版本，還沒到."""
    tree = json.loads((await raw_row())["messages"])
    asked = TreeMessageManager.append_node(tree, "user", node["content"])
    asked["messages"][asked["currentId"]].update(node)
    saved = await ui_save(messages=asked)
    assert saved.persistence.status == "saved"
    kept.append((saved.persistence.revision, asked["currentId"]))


async def your_request_comes(kept: list[tuple[str, str]]) -> None:
    """存好之後才到的請求：版本對得上才開始得了；那一輪到這裡就結束."""
    ((revision, mine),) = kept
    admission = PersistedStreamAdmission(
        mode="persistent", revision=revision, user_parent_id=mine, assistant_node_id="reply"
    )
    with stream_buffer_service.pending_request("chat", HUMAN):
        begun = await async_db.session_service.admit_ui_stream("chat", admission, HUMAN, None)
        assert isinstance(begun, SessionSnapshot)


@pytest.mark.parametrize("pulses", [1, 2])
@pytest.mark.parametrize("kind", ON_ITS_WAY)
async def test_nothing_is_put_back_while_your_request_is_on_its_way(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace, pulses: int, kind: str
) -> None:
    """脈衝剛好在這一刻做完：先等你的請求到，它才對得上版本；做到的之後再放回你那句前面.

    只貼圖、只附檔的沒有字，也是你說的話。
    """
    await seed()
    kept: list[tuple[str, str]] = []
    node = ON_ITS_WAY[kind]
    pulse_dependencies(monkeypatch, writes("first note", after=lambda: saves_first(kept, node)))
    await beat(pulses)
    pulse_dependencies(monkeypatch, writes("second note"))
    await nothing_happens()
    assert await last_lines() == ["wake", node["content"]]
    await your_request_comes(kept)
    await until(lambda: quiet_run.finished.called and not after_turn.counts())
    rest = ["second note"] * (pulses - 1)
    assert await last_lines() == ["wake", "first note", node["content"], *rest]
    assert finished(quiet_run) == [("completed", pulses, pulses)]


@pytest.mark.parametrize("pulses", [1, 2])
async def test_regenerating_what_it_wrote_earlier_is_waited_for_too(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace, pulses: int
) -> None:
    """對它先前的回覆按重新產生：最後一則是心跳的提示、不是你打的字，請求一樣在路上."""
    await seed(tree=it_ran_yesterday())
    kept: list[tuple[str, str]] = []

    async def regenerates() -> None:
        tree = json.loads((await raw_row())["messages"])
        saved = await ui_save(messages={**tree, "currentId": "p"})
        assert saved.persistence.status == "saved"
        kept.append((saved.persistence.revision, "p"))

    pulse_dependencies(monkeypatch, writes("first note", after=regenerates))
    await beat(pulses)
    pulse_dependencies(monkeypatch, writes("second note"))
    await nothing_happens()
    await your_request_comes(kept)
    await until(lambda: quiet_run.finished.called and not after_turn.counts())
    line = [text.rsplit("\n", 1)[-1] for _role, text in await said()]
    assert line == ["wake", *["wake", "second note"] * (pulses - 1)]
    assert finished(quiet_run) == [("completed", pulses, pulses)]
    nodes = json.loads((await raw_row())["messages"])["messages"]
    (first,) = [node for node in nodes.values() if node["content"] == "first note"]
    assert nodes[first["parentId"]]["parentId"] == "a"  # 留在原本那一版，排程的提示底下


async def test_a_request_that_came_while_it_was_being_stored_is_not_waited_for_again(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """存的那一刻你的請求剛好到了：你那一輪結束就接回，不再多等."""
    await seed()
    you = You()
    real = hb.session_service.conditional_save_session

    async def you_come_first(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(hb.session_service, "conditional_save_session", real)
        await you.speak()
        return await real(*args, **kwargs)

    async def is_done() -> None:
        monkeypatch.setattr(hb.session_service, "conditional_save_session", you_come_first)

    pulse_dependencies(monkeypatch, writes("first note", after=is_done))
    await beat()
    assert await last_lines() == ["wake", "are you there"] and not closing_saves.is_waiting("chat")
    you.done()
    await until(lambda: not after_turn.counts())
    assert await last_lines() == ["wake", "first note", "are you there"]


async def test_a_conversation_changed_without_a_new_message_waits_for_nobody(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """只是改了標題：沒有請求在路上，做到的馬上接回."""
    await seed()

    async def renamed() -> None:
        tree = json.loads((await raw_row())["messages"])
        assert (await ui_save(messages=tree, title="renamed")).persistence.status == "saved"

    pulse_dependencies(monkeypatch, writes("first note", after=renamed))
    await beat()
    await until(lambda: not after_turn.counts())
    assert await last_lines() == ["wake", "first note"]
    assert finished(quiet_run) == [("completed", 1, 1)] and not closing_saves.is_waiting("chat")


async def test_a_request_that_never_comes_is_waited_for_only_so_long(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_trim_wait, "CLOSING_SAVE_WAIT_SECONDS", 0.05)
    await seed()
    pulse_dependencies(monkeypatch, writes("first note", after=lambda: saves_first([])))
    await beat()
    await until(lambda: not after_turn.counts())
    await nothing_happens()
    assert await last_lines() == ["wake", "first note", "are you there"]


async def test_the_home_is_not_trimmed_while_your_request_is_on_its_way(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """心跳做完本來會剪家對話：剪了也會讓你的請求對不上版本，留給你那一輪收尾時剪."""
    await seed(is_home=True, home_for_agent=A.agent_id)
    given_up: list[bool] = []

    async def trim(_soul: Any, _sid: str, abandon: Any) -> None:
        given_up.append(abandon(None))

    monkeypatch.setattr(hb.sliding_window_service, "check_and_trim", trim)
    for after in (lambda: saves_first([]), None):
        pulse_dependencies(monkeypatch, writes("first note", after=after))
        _result, tasks = await awaken(A, session_id="home", pulse_count=1)
        await tasks()
        closing_saves.next_came("chat")
        await until(lambda: not after_turn.counts() and not closing_saves.is_waiting("chat"))
    assert given_up == [True, False]


# ── 排隊的下一句先走 ──────────────────────────────────────────────────


async def held_turn(patch: pytest.MonkeyPatch, *queued: str) -> tuple[Any, Any, str]:
    """網頁一輪寫到一半：排著 ``queued`` 這幾句，一次心跳在等它收尾；剪裁走真的那一支."""
    held, buffer = await web_turn_in_the_home(patch)
    patch.setattr(dispatcher_mod, "_maybe_trim_after_chat", _real_trim)
    pulse_dependencies(patch, writes(ANSWER))
    stream_id = buffer.active_stream_id("chat")
    for words in queued:
        interjection_queue.enqueue("chat", stream_id, words)
    assert (await awaken(A, session_id="home"))[0]["status"] == "deferred"
    return held, buffer, stream_id


async def test_the_message_you_queued_goes_before_the_heartbeat_that_waits(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """畫面存好回覆不算下一句來了；下一句送到、它的一輪也結束了，心跳才寫提示."""
    held, buffer, _stream = await held_turn(monkeypatch, "second")
    held.gate.set()
    await until(lambda: terminal_of(buffer, "chat") is not None)
    await screen_saves_the_rich_reply("half done")
    await nothing_happens()
    assert await wakings() == [] and after_turn.counts() == 1
    dispatcher_mod.sliding_window_service.check_and_trim.assert_awaited()  # 剪裁照做
    with stream_buffer_service.pending_request("chat", HUMAN, incognito=True):
        await nothing_happens()
        assert closing_saves.is_waiting("chat")  # 無痕的不是那一句
    await says("second")
    with stream_buffer_service.pending_request("chat", HUMAN):
        await nothing_happens()
        assert await wakings() == [] and not closing_saves.is_waiting("chat")
    await until(lambda: quiet_run.finished.called)
    lines = [text.rsplit("\n", 1)[-1] for _role, text in await said()]
    assert lines == ["hi", "half done", "second", "wake", ANSWER]


async def test_a_queued_message_that_never_comes_only_holds_the_heartbeat_for_so_long(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """網頁關掉了：上限一到就開跑，不用再有別的事發生."""
    held, buffer, _stream = await held_turn(monkeypatch, "second")
    held.gate.set()
    await until(lambda: terminal_of(buffer, "chat") is not None)
    await screen_saves_the_rich_reply("half done")
    assert await wakings() == []
    closing_saves._next.clear()
    monkeypatch.setattr(chat_trim_wait, "CLOSING_SAVE_WAIT_SECONDS", 0.05)
    closing_saves.expect_next("chat")
    await nothing_happens()
    await until(lambda: quiet_run.finished.called)
    assert len(await wakings()) == 1 and not closing_saves.is_waiting("chat")


@pytest.mark.parametrize("ending", ["nothing queued", "delivered", "stopped", "failed"])
async def test_only_a_reply_that_ended_well_waits_for_what_was_queued(
    monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """畫面只有正常寫完時才自己送出排隊的那幾句；其他的放回輸入框，心跳不用等."""
    expect = Mock()
    monkeypatch.setattr(closing_saves, "expect_next", expect)
    queued = () if ending == "nothing queued" else ("second",)
    held, buffer, stream_id = await held_turn(monkeypatch, *queued)
    if ending == "delivered":
        (item,) = interjection_queue.drain("chat", stream_id, step=1)
        interjection_queue.mark_delivered("chat", stream_id, [item.id])
    if ending == "failed":
        held.fail = RuntimeError("synthetic")
    if ending == "stopped":
        await buffer.cancel("chat", stream_id=stream_id)
    held.gate.set()
    await until(lambda: terminal_of(buffer, "chat") is not None)
    expect.assert_not_called()
    after_turn.reload_all()
    closing_saves.saved("chat")  # 收尾的剪裁跑完再結束
    await nothing_happens()


# ── 停止照舊優先 ──────────────────────────────────────────────────────


async def test_a_stop_during_the_checks_counts_even_if_you_speak_right_after(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """重查途中按停止、馬上又說話：在等的這次不跑，也不再重新排."""
    await seed()
    dispatch = pulse_dependencies(monkeypatch, writes(ANSWER))
    real, person = hb._refuse_old_home, stream_buffer_service.pending_request("chat", HUMAN)
    stopped: list[object] = []

    async def stops_then_speaks(*args: Any) -> None:
        await real(*args)
        if not stopped:
            stopped.append(await ui_sessions.stop_session_tasks("chat", None, HUMAN))
            person.__enter__()

    with stream_buffer_service.pending_request("chat", HUMAN):
        await _put_off()
        monkeypatch.setattr(hb, "_refuse_old_home", stops_then_speaks)
    await until(lambda: stopped and not after_turn.is_claimed("chat"))
    await nothing_happens()
    person.__exit__(None, None, None)
    await nothing_happens()
    assert dispatch.await_count == 0 and await wakings() == [] and after_turn.counts() == 0
    assert reasons(quiet_run) == ["stopped"]


async def test_a_stop_while_it_steps_aside_drops_the_rest(
    monkeypatch: pytest.MonkeyPatch, quiet_run: SimpleNamespace
) -> None:
    """你說了話、又按停止：正在收尾的這次到此為止，做到的由補存放回."""
    monkeypatch.setattr(turn_checkpoints, "LATE_SAVE_SECONDS", 0.02)
    await seed()
    you = You()

    async def speaks_then_stops() -> None:
        await you.speak()
        await ui_sessions.stop_session_tasks("chat", None, HUMAN)

    dispatch = pulse_dependencies(monkeypatch, cut("half a note", after=speaks_then_stops))
    await beat(3)
    you.done()
    assert finished(quiet_run) == [("interrupted", 0, 3)] and mark() == {}
    assert await saved_replies(2) == ["answer A", "half a note"] and dispatch.await_count == 1
