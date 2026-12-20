"""審查本機指令時看得到哪些人話（ADR-0353 PR 5；禁令 64 ③）：真的沙盒資料庫、真的開始一輪.

只給伺服器核對過、本人親自送出的話。從這一輪那則往前，碰到第一個看不到的就停：少給一句限制，看起來就像
沒說過。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.services import local_review
from src.services.local_review import LocalReview, local_review_for
from src.utils import async_db
from src.utils.mcp_request_identity import GROUP_MEMBER_FLAG
from src.utils.owner_message import SENT_STATE_KEY, OwnMessage
from src.utils.presence import TURN_STREAM_ID
from src.utils.user_intent import ATTENDED_MAX_MESSAGES, INTENT_MAX_CHARS, SYSTEM_NUDGE_PREFIX

from tests.support.sent_messages import sent_state
from tests.support.session_scope import ADMIN, EMPTY, HUMAN, seed
from tests.support.session_scope import scope_db as scope_db
from tests.unit.test_sent_messages_security import (
    _own_marker,  # noqa: F401
    _project,
    _say,
    _sql,
    _start,
    _store,
    _tree,
    _with,
)

if TYPE_CHECKING:
    from pathlib import Path

    from src.utils.owner_message import SentState

service = async_db.session_service
real_db = pytest.mark.usefixtures("scope_db")


def _texts(state: SentState | None) -> list[str] | None:
    assert state is not None
    return None if state.unbroken is None else [one.text for one in state.unbroken]


async def _talk(*texts: str, project: str | None = None) -> SentState | None:
    """一段新的對話，一則接一則送出；回最後一則的狀態."""
    await seed(tree=EMPTY, project_id=project)
    state, parent = None, None
    for number, text in enumerate(texts, 1):
        state = await _say(text, f"u{number}", parent)
        parent = f"u{number}-a"
    return state


# --- 哪些話給 --------------------------------------------------------------------


@real_db
async def test_everything_he_said_in_full_view() -> None:
    state = await _talk("做一個遊戲", "不要動 saves", "繼續")
    assert _texts(state) == ["不要動 saves", "做一個遊戲"]  # 新的在前；沒有綁專案也可以
    assert state is not None
    assert state.missing_earlier is False
    assert state.unbroken is not None
    assert state.unbroken[0].seq < state.seq


@real_db
async def test_a_message_too_long_to_see_hides_everything_before_it() -> None:
    state = await _talk("做一個遊戲", "不要動 saves" + "。" * INTENT_MAX_CHARS, "加音效", "繼續")
    assert _texts(state) == ["加音效"]
    assert state is not None
    assert state.missing_earlier is True


@real_db
async def test_changed_text_hides_everything_before_it() -> None:
    await _talk("做一個遊戲", "不要動 saves", "加音效")
    tree = await _tree()
    tree["messages"]["u2"]["content"] = "隨便"
    await _store(tree, ADMIN)
    state = await _say("繼續", "u4", "u3-a")
    assert _texts(state) == ["加音效"]
    assert state is not None
    assert state.missing_earlier is True


@real_db
async def test_a_message_without_a_record_hides_everything_before_it() -> None:
    await _talk("做一個遊戲")
    tree = await _tree()
    _with(tree, "x", "u1-a", "user", "沒有紀錄的")
    _with(tree, "x-a", "x", "assistant", "好")
    await _store(tree, ADMIN)
    state = await _say("繼續", "u2", "x-a")
    assert _texts(state) == []
    assert state is not None
    assert state.missing_earlier is True


@real_db
async def test_a_removed_message_hides_everything_before_it() -> None:
    await _talk("做一個遊戲", "不要動 saves")
    state = await _say("繼續", "u3", "u1-a")  # 接在更早的地方：第二則不在這條線上
    assert _texts(state) == []
    assert state is not None
    assert state.missing_earlier is True


@real_db
async def test_a_message_that_is_not_in_this_line_is_marked() -> None:
    """每一則都給了，還是要說有一句看不到：它可能是一句限制."""
    await _talk("不要動 saves")
    await _say("做一個遊戲", "u2")  # 另起一條線
    state = await _say("繼續", "u3", "u2-a")
    assert _texts(state) == ["做一個遊戲"]
    assert state is not None
    assert state.missing_earlier is True


@real_db
async def test_words_during_a_turn_hide_everything_before_them() -> None:
    await _talk("做一個遊戲")
    await service.note_human_spoke("chat")
    state = await _say("繼續", "u2", "u1-a")
    assert _texts(state) == []
    assert state is not None
    assert state.missing_earlier is True
    # 之後說的又看得到了：一次插話不會讓整段對話都不能用
    state = await _say("加音效", "u3", "u2-a")
    assert _texts(state) == ["繼續"]
    assert state is not None
    assert state.missing_earlier is True


@real_db
async def test_an_interjection_in_a_reply_hides_everything_before_it() -> None:
    await _talk("做一個遊戲", "加音效")
    tree = await _tree()
    tree["messages"]["u1-a"]["interjections"] = [{"content": "不要動 saves"}]
    await _store(tree)
    state = await _say("繼續", "u3", "u2-a")
    assert _texts(state) == ["加音效"]
    assert state is not None
    assert state.missing_earlier is True


@real_db
async def test_words_after_this_message_mean_it_cannot_be_used() -> None:
    """插過話再按重新產生：這一輪沿用舊的那則，插話在舊的回覆裡，看不到."""
    await _talk("做一個遊戲")
    await service.note_human_spoke("chat")
    tree = await _tree()
    tree["currentId"] = "u1"
    state = await _start(await _store(tree), "u1")
    assert state is not None
    assert state.written_now is False
    assert (state.unbroken, state.missing_earlier) == (None, True)


@real_db
async def test_words_in_another_project_hide_everything_before_them() -> None:
    await _project()
    await _talk("做一個遊戲", "加音效")
    await _sql("UPDATE user_sessions SET project_id = 'game' WHERE id = 'chat'")
    state = await _say("繼續", "u3", "u2-a")
    assert _texts(state) == []
    assert state is not None
    assert state.missing_earlier is True


@real_db
async def test_the_same_project_with_another_folder_is_another_project() -> None:
    await _project()
    await _talk("做一個遊戲", project="game")
    await _project("/projects/other")
    state = await _say("繼續", "u2", "u1-a")
    assert _texts(state) == []
    assert state is not None
    assert state.missing_earlier is True


@real_db
async def test_an_interjection_is_marked_even_without_an_earlier_message() -> None:
    await seed(tree=EMPTY)
    tree = await _tree()
    _with(tree, "a", None, "assistant", "好")
    tree["messages"]["a"]["interjections"] = [{"content": "不要動 saves"}]
    await _store(tree)
    state = await _say("做一個遊戲", "u1", "a")
    assert _texts(state) == []
    assert state is not None
    assert state.missing_earlier is True


@real_db
async def test_not_more_than_the_reviewer_gets_to_see() -> None:
    state = await _talk(*(f"第 {number} 句" for number in range(ATTENDED_MAX_MESSAGES + 1)))
    said = _texts(state)
    assert said is not None
    assert len(said) == ATTENDED_MAX_MESSAGES - 1  # 加上這一輪那則
    assert said[-1] == "第 1 句"
    assert state is not None
    assert state.missing_earlier is True


@real_db
async def test_not_more_characters_than_the_reviewer_gets_to_see() -> None:
    state = await _talk(*(str(number) * INTENT_MAX_CHARS for number in range(1, 10)))
    said = _texts(state)
    assert said is not None
    assert [one[0] for one in said] == ["8", "7", "6", "5", "4", "3", "2"]  # 連這一輪剛好 8,000
    assert state is not None
    assert state.missing_earlier is True


@real_db
async def test_a_note_of_the_system_does_not_hide_anything_but_is_marked() -> None:
    await _talk("做一個遊戲")
    tree = await _tree()
    _with(tree, "n", "u1-a", "user", f"{SYSTEM_NUDGE_PREFIX}繼續")
    _with(tree, "n-a", "n", "assistant", "好")
    await _store(tree, ADMIN)
    state = await _say("加音效", "u2", "n-a")
    assert _texts(state) == ["做一個遊戲"]
    assert state is not None
    assert state.missing_earlier is True


@real_db
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("attachment", {"type": "text", "name": "a.md", "text": "例外"}),
        ("content", "照這張圖做 @a.md"),  # 檔名也可能不是他取的（ADR-0363 PR 6）
    ],
)
async def test_an_unseen_attachment_is_marked(field: str, value: object) -> None:
    await seed(tree=EMPTY)
    tree = await _tree()
    _with(tree, "u1", None, "user", "照這張圖做")
    tree["messages"]["u1"][field] = value
    assert await _start(await _store(tree), "u1", typed=True) is not None
    tree = await _tree()
    _with(tree, "u1-a", "u1", "assistant", "好")
    await _store(tree)
    state = await _say("繼續", "u2", "u1-a")
    assert state is not None
    assert state.unbroken is not None
    said = value if field == "content" else "照這張圖做"
    assert [(one.text, one.has_attachment) for one in state.unbroken] == [(said, True)]


# --- 這一輪能不能用 ---------------------------------------------------------------

_EARLIER = (OwnMessage("u0", "u0", 5, None, None, "做一個遊戲", has_attachment=True),)
_SOUL = AgentIdentity.for_role(agent_id="Soul", role="Owner", is_human=False)


class _World:
    """這一輪的串流與送出紀錄，可以中途換掉."""

    def __init__(self) -> None:
        self.said: int | None = 0
        self.stands: bool | Exception = True
        self.asked: list[Any] = []

    def human_inputs(self, *which: Any) -> int | None:
        self.asked.append(which)
        return self.said

    async def still_sent(self, *which: Any) -> bool:
        self.asked.append(which)
        if isinstance(self.stands, Exception):
            raise self.stands
        return self.stands


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> _World:
    made = _World()
    monkeypatch.setattr(local_review.stream_buffer_service, "human_inputs", made.human_inputs)
    monkeypatch.setattr(local_review.session_service, "still_sent", made.still_sent)
    return made


def _said(**changes: Any) -> SentState:
    fields = {"project_id": None, "scope_token": None, "unbroken": _EARLIER}
    return sent_state(HUMAN.agent_id, **{**fields, "missing_earlier": False, **changes})


def _ctx(**changes: Any) -> PipelineContext:
    values: dict[str, Any] = {
        "session_id": "s1",
        "resumable_stream": True,
        TURN_STREAM_ID: "stream-1",
        "human_principal_id": HUMAN.agent_id,
        "ui_authorized": True,
        "ui_requester": HUMAN,
        "source_message_id": "u1",
        SENT_STATE_KEY: _said(),
        **changes,
    }
    return PipelineContext(**values)


def test_a_state_that_says_nothing_about_it_is_not_used() -> None:
    state = sent_state()
    assert (state.unbroken, state.missing_earlier) == (None, True)


async def test_what_the_reviewer_is_given(world: _World) -> None:
    found = await local_review_for(_ctx(), "s1")
    assert isinstance(found, LocalReview)
    assert found.said() == {
        "latest": {"text": "跑測試", "unseen_attachment": False},
        "earlier": [{"text": "做一個遊戲", "unseen_attachment": True}],
        "missing_earlier": False,
    }
    assert found.human_inputs() == 0
    assert await found.still_owned() is True
    latest = OwnMessage("u1", "u1", 7, None, None, "跑測試")
    assert ("s1", HUMAN.agent_id, latest) in world.asked
    assert ("s1", "stream-1") in world.asked
    world.said = 1
    assert found.human_inputs() == 1  # 每次都重新問
    for gone in (False, RuntimeError("locked")):
        world.stands = gone
        assert await found.still_owned() is False


async def test_older_messages_come_first(world: _World) -> None:
    words = tuple(replace(_EARLIER[0], node_id=f"u{n}", text=f"{n}") for n in (3, 2, 1))
    found = await local_review_for(
        _ctx(**{SENT_STATE_KEY: _said(unbroken=words, missing_earlier=True)}), "s1"
    )
    assert found is not None
    said = found.said()
    assert [one["text"] for one in said["earlier"]] == ["1", "2", "3"]
    assert said["missing_earlier"] is True


@pytest.mark.parametrize(
    "changes",
    [
        {"resumable_stream": False},
        {"heartbeat_run": True},
        {"subagent_run": True},
        {"ui_authorized": False},
        {"ui_requester": _SOUL},
        {"source_message_id": None},
        {"incognito": True},
        {GROUP_MEMBER_FLAG: True},
        {SENT_STATE_KEY: None},
        {SENT_STATE_KEY: _said(author_user_id="someone")},
        {SENT_STATE_KEY: _said(content_matches=False)},
        {SENT_STATE_KEY: _said(written_now=False, is_latest=False)},
        {SENT_STATE_KEY: _said(intent=None)},
        {SENT_STATE_KEY: _said(unbroken=None)},
    ],
    ids=repr,
)
async def test_any_missing_condition_means_no_words(world: _World, changes: dict[str, Any]) -> None:
    assert await local_review_for(_ctx(**changes), "s1") is None


async def test_no_conversation_or_a_turn_that_moved_on(world: _World) -> None:
    assert await local_review_for(_ctx(), None) is None
    for said in (1, None):
        world.said = said
        assert await local_review_for(_ctx(), "s1") is None


@pytest.mark.parametrize("gone", [False, RuntimeError("locked")])
async def test_no_record_means_no_words(world: _World, gone: bool | Exception) -> None:
    world.stands = gone
    assert await local_review_for(_ctx(), "s1") is None


@real_db
async def test_the_real_record_without_a_project(tmp_path: Path) -> None:
    """沒有綁專案的對話也對得上；還原還沒收尾、對話刪了就不算."""
    state = await _talk("做一個遊戲")
    assert state is not None
    assert state.project_id is None
    mine = OwnMessage("u1", "u1", state.seq, None, None, "做一個遊戲")
    assert await service.still_sent("chat", HUMAN.agent_id, mine)
    assert not await service.still_sent("chat", "someone", mine)
    assert not await service.still_sent("chat", HUMAN.agent_id, replace(mine, project_id="game"))
    pending = tmp_path / "restore-pending"
    pending.write_text("", encoding="utf-8")
    assert not await service.still_sent("chat", HUMAN.agent_id, mine)
    pending.unlink()
    await _sql("DELETE FROM user_sessions WHERE id = 'chat'")
    assert not await service.still_sent("chat", HUMAN.agent_id, mine)
