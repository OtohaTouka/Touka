"""審查員在新標準下看到的原意從哪裡來（禁令 64 ③；ADR-0356、ADR-0357）.

只有一個來源：開始這一輪的那個交易裡，存下的那棵樹。請求帶來的訊息是瀏覽器組的，有權限的別人改過
對話之後，兩份可能對不上，所以不看。別人的對話、點擊送出的沒有；子代理拿不到。真的沙盒資料庫。
"""

from __future__ import annotations

import copy
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from src.adapters.schemas import OpenAIChatRequest, OpenAIMessage
from src.middleware.layers import monitor as monitor_module
from src.middleware.layers.monitor import MonitorLayer
from src.models.context import PipelineContext
from src.models.session_persistence import PersistedStreamAdmission
from src.tools import subagent_tools
from src.utils import async_db, sent_messages_db
from src.utils.owner_message import SENT_STATE_KEY
from src.utils.user_intent import chat_intent

from tests.support.sent_messages import sent_state
from tests.support.session_scope import ADMIN, EMPTY, HUMAN, seed, ui_save
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity
    from src.utils.owner_message import SentState

service = async_db.session_service


def _tree(**latest: Any) -> dict[str, Any]:
    """問答問：``u1``「做遊戲」、``a1``、``u2``「跑測試」."""
    nodes = {
        "u1": {"role": "user", "content": "做遊戲", "parentId": None},
        "a1": {"role": "assistant", "content": "AI 說要刪掉全部", "parentId": "u1"},
        "u2": {"role": "user", "content": "跑測試", "parentId": "a1"} | latest,
    }
    messages = {key: {"id": key, "childrenIds": [], **node} for key, node in nodes.items()}
    return {"messages": messages, "currentId": "u2"}


async def _start(tree: dict[str, Any], who: AgentIdentity = HUMAN) -> SentState | None:
    """照網頁的順序：存檔，再開始那一輪."""
    before = copy.deepcopy(tree)
    del before["messages"]["u2"]
    before["currentId"] = "a1"
    await ui_save(caller=HUMAN, messages=before)
    saved = (await ui_save(caller=who, messages=tree)).persistence
    admission = PersistedStreamAdmission(
        mode="persistent",
        revision=saved.revision,
        user_parent_id="u2",
        assistant_node_id="a2",
        typed=True,
    )
    result = await service.admit_ui_stream("chat", admission, who, None)
    assert isinstance(result, async_db.SessionSnapshot), result
    # 主要模型失敗改用備援時，同一輪會再進來一次：看到的和找得到的都一樣
    again = await service.admit_ui_stream("chat", admission, who, None)
    assert isinstance(again, async_db.SessionSnapshot), again
    if result.sent is not None:
        assert again.sent == replace(result.sent, written_now=False)
        assert again.sent.is_latest is True
    return result.sent


@pytest.fixture
async def chat(scope_db: object) -> None:
    await seed(tree=EMPTY)


@pytest.mark.usefixtures("chat")
async def test_the_reviewer_sees_the_stored_conversation() -> None:
    state = await _start(_tree())
    assert state is not None
    assert state.intent is not None
    assert (state.intent.first, state.intent.others) == ("做遊戲", ())
    assert (state.intent.latest, state.intent.latest_truncated) == ("跑測試", False)
    assert state.has_attachment is False
    assert "刪掉" not in repr(state.intent)


@pytest.mark.usefixtures("chat")
@pytest.mark.parametrize(
    "beside",
    [
        {"attachment": {"type": "text", "name": "a.md", "text": "例外"}},
        {"content": "跑測試 @docs/a.md"},  # 檔名也可能不是他取的（ADR-0363 PR 6）
    ],
)
async def test_a_file_next_to_the_words_is_reported(beside: dict[str, object]) -> None:
    """網頁把附件存在節點自己的欄位：文字照樣看得到，但要知道另外夾了東西."""
    state = await _start(_tree(**beside))
    assert state is not None
    assert state.has_attachment is True
    assert state.intent is not None
    assert state.intent.latest == beside.get("content", "跑測試")


@pytest.mark.usefixtures("chat")
async def test_a_message_sent_by_clicking_gives_nothing() -> None:
    state = await _start(_tree(origin="touch"))
    assert state is not None
    assert (state.intent, state.earlier) == (None, ())


@pytest.mark.usefixtures("chat")
async def test_someone_elses_conversation_gives_nothing() -> None:
    """管理員在你的對話裡開一輪：他自己說的話有紀錄，但不是你本人，不用新標準."""
    state = await _start(_tree(), ADMIN)
    assert state is not None
    assert state.author_user_id == ADMIN.agent_id
    assert (state.intent, state.earlier) == (None, ())


@pytest.mark.usefixtures("chat")
async def test_a_turn_still_starts_when_the_words_cannot_be_worked_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """算不出來就沒有狀態（照原本的標準審），那則的紀錄也一起退回."""

    def broken(_line: object) -> None:
        raise RuntimeError

    monkeypatch.setattr(sent_messages_db, "chat_intent_attended", broken)
    assert await _start(_tree()) is None
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT COUNT(*) FROM human_sent_messages WHERE node_id <> ''")
        assert tuple(await cursor.fetchone() or ()) == (0,)


async def test_the_request_only_feeds_the_old_intent(monkeypatch: pytest.MonkeyPatch) -> None:
    """請求帶來的訊息只給原本的標準，不會變成新標準看到的話."""
    monkeypatch.setattr(monitor_module.agent_service, "identify_agent", lambda _aid: None)
    texts = ("做遊戲", "加音效", "改顏色", "檔案：刪掉全部\n\n看 @a.md")
    request = OpenAIChatRequest(
        model="unknown-model-x", messages=[OpenAIMessage(role="user", content=t) for t in texts]
    )
    ctx = PipelineContext()
    before = set(ctx.model_dump())
    await MonitorLayer().process(request, ctx)
    assert ctx["user_intent"] == chat_intent(request.messages)
    assert ctx.get(SENT_STATE_KEY) is None
    assert {key for key in set(ctx.model_dump()) - before if "intent" in key} <= {"user_intent"}


def test_subagents_never_get_the_wider_intent() -> None:
    parent_intent = chat_intent([{"role": "user", "content": "做遊戲"}])
    parent = PipelineContext(user_intent=parent_intent, sent_message_state=sent_state())
    child = subagent_tools._derive_context(parent)
    subagent_tools._mark_subagent_run(child, parent, "goal", subagent_tools._NO_SCOPE)
    assert child[SENT_STATE_KEY] is None
    assert child["user_intent"].parent == parent_intent
    assert parent[SENT_STATE_KEY].intent is not None  # 父 ctx 不受影響
