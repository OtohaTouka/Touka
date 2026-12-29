"""聊天端點只收這一則、歷史從存檔組（ADR-0386）：模型真的收到什麼；端點、管線、轉接都是真的."""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from memory_server.models.conversation_search import conversation_ref
from src.adapters.schemas import AnthropicRequest, OpenAIChatRequest
from src.routers import proxy
from src.utils.async_db import session_service
from src.utils.web_history import MAX_IMAGES

from tests.support.conversation_search import conversation_db as conversation_db
from tests.support.recall import no_notes as no_notes
from tests.support.recall import recall_on as recall_on
from tests.support.recall_web import web as web
from tests.support.session_scope import HUMAN, A
from tests.support.session_scope import scope_db as scope_db

PHOTO = {"type": "image", "url": "data:image/png;base64,iVBORw0KGgo=", "name": "a.png"}
STEPS = [{"id": "c", "tool": "read", "args": {"path": "a.md"}, "status": "success", "result": "甲"}]


@pytest.fixture
async def talk(conversation_db, web):
    """聊過一輪的對話：附過圖、靈魂用過工具."""
    await web.open("chat")
    tree = {
        "messages": {
            "u": {"id": "u", "role": "user", "content": "看圖", "parentId": None,
                  "childrenIds": ["a"], "attachment": PHOTO},
            "a": {"id": "a", "role": "assistant", "content": "看到了", "parentId": "u",
                  "childrenIds": [], "steps": STEPS},
        },
        "currentId": "a",
    }
    await web.save("chat", tree)
    return web


async def test_the_model_gets_the_same_request_either_way(talk):
    key = await talk.write("chat", "再說一次")
    snapshot = await session_service.read_persistence_snapshot("chat", HUMAN)
    await talk.answer("chat", key, whole=True)
    whole = talk.sent[-1]
    # 放回同一個基底再問一次，這次只送這一則
    await talk.save("chat", snapshot.session["messages"])
    await talk.answer("chat", key)
    stored = talk.sent[-1]
    assert stored["system"] == whole["system"]
    assert stored["messages"][:2] == whole["messages"][:2]
    assert [part["type"] for part in stored["messages"][0]["content"]] == ["text", "image"]
    assert "〔工具紀錄" in str(stored["messages"][1]["content"])
    said, again = (one["messages"][2]["content"][0] for one in (whole, stored))
    assert again == said  # 後面那段 <continuity> 有現在的時間，不比


def body(sid, key, revision, messages, **more):
    return {
        "model": A.agent_id, "session_id": sid, "stream": True, "messages": messages,
        "ui_persistence": {
            "mode": "persistent", "revision": revision, "user_parent_id": key,
            "assistant_node_id": "reply", "stored_history": True,
        } | more,
    }


@pytest.mark.parametrize(
    "messages",
    [
        [],
        [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}],
        [{"role": "assistant", "content": "a"}],
        [{"role": "user", "content": [{"type": "text", "text": "a"}]}],
    ],
)
async def test_only_one_message_of_his_is_accepted(talk, messages):
    key = await talk.write("chat", "嗨")
    revision = (await session_service.read_persistence_snapshot("chat", HUMAN)).revision
    response = await talk.post(body("chat", key, revision, messages))
    assert response.status_code == 422
    assert not talk.sent


@pytest.mark.parametrize("change", ["revision", "node", "reply"])
async def test_a_changed_archive_is_a_conflict_not_a_shorter_history(talk, change):
    key = await talk.write("chat", "嗨")
    revision = (await session_service.read_persistence_snapshot("chat", HUMAN)).revision
    said = [{"role": "user", "content": "嗨"}]
    sent = {
        "revision": body("chat", key, "older", said),
        "node": body("chat", "a", revision, said),
        "reply": body("chat", key, revision, said, assistant_node_id="u"),
    }[change]
    response = await talk.post(sent)
    assert response.status_code == 409
    assert not talk.sent


async def test_the_native_endpoint_puts_the_system_messages_in_their_own_field(talk, monkeypatch):
    systems = []
    start = proxy.start_web_records
    monkeypatch.setattr(
        proxy, "start_web_records",
        lambda ctx, request, *rest: (systems.append(request.system), start(ctx, request, *rest)),
    )
    await talk.open("native")
    rule = {"role": "system", "childrenIds": []}
    tree = {"messages": {
        "s": rule | {"id": "s", "content": "舊規則", "parentId": None, "childrenIds": ["s2"]},
        "s2": rule | {"id": "s2", "content": "後來的規則", "parentId": "s"},
    }, "currentId": "s2"}
    await talk.save("native", tree)
    key = await talk.write("native", "嗨")
    revision = (await session_service.read_persistence_snapshot("native", HUMAN)).revision
    request = body("native", key, revision, [{"role": "user", "content": "嗨"}])
    response = await talk.post(request, path="/v1/messages")
    assert response.status_code == 200, response.text
    assert [one["role"] for one in talk.sent[-1]["messages"]] == ["user"]
    assert systems == ["舊規則"]  # 只有一欄可以放：和網頁一樣拿第一則


async def filled(request_type, model, tree):
    """只看組好放回請求的樣子（真的那一步，不進管線）."""
    ui = {"mode": "persistent", "revision": "r", "user_parent_id": "u2",
          "assistant_node_id": "reply", "stored_history": True}
    request = request_type(model=model, session_id="s", stream=True, ui_persistence=ui,
                           messages=[{"role": "user", "content": "嗨"}])
    await proxy._fill_stored_history(request, {"messages": tree}, request.ui_persistence)
    return request


TALK = {
    "messages": {
        "s": {"id": "s", "role": "system", "content": "舊規則", "parentId": None},
        "u": {"id": "u", "role": "user", "content": "看檔", "parentId": "s"},
        "a": {"id": "a", "role": "assistant", "content": "看了", "parentId": "u", "steps": STEPS},
        "u2": {"id": "u2", "role": "user", "content": "嗨", "parentId": "a"},
    },
    "currentId": "u2",
}


async def test_a_group_chat_history_has_no_tool_records():
    group = await filled(OpenAIChatRequest, "toukagroup", TALK)
    assert [one.content for one in group.messages] == ["舊規則", "看檔", "看了", "嗨"]
    alone = await filled(OpenAIChatRequest, A.agent_id, TALK)
    assert "〔工具紀錄" in alone.messages[2].content


async def test_the_native_request_has_no_system_role_in_its_messages():
    native = await filled(AnthropicRequest, A.agent_id, TALK)
    assert (native.system, [one.role for one in native.messages]) == (
        "舊規則", ["user", "assistant", "user"])


async def test_a_photo_that_is_left_out_is_named_by_its_own_number():
    """換掉的那句話帶的編號要真的指得到這段對話的那一則（ADR-0277 照片修訂）."""
    keys = [*(f"p{index}" for index in range(MAX_IMAGES)), "u2"]
    nodes = {
        key: {"id": key, "role": "user", "content": f"第 {key} 張", "parentId": up,
              "attachment": PHOTO}
        for key, up in zip(keys, [None, *keys], strict=False)
    }
    said = await filled(OpenAIChatRequest, A.agent_id, {"messages": nodes, "currentId": "u2"})
    first = said.messages[0].content
    assert f'message_ref="{conversation_ref("s", "p0", "user", "第 p0 張")}"' in first


@pytest.mark.parametrize("current", [None, "a"])
async def test_nothing_is_put_together_when_his_message_is_not_the_last(current):
    with pytest.raises(HTTPException) as refused:
        await filled(OpenAIChatRequest, A.agent_id, TALK | {"currentId": current})
    assert refused.value.status_code == 409


async def test_words_in_the_request_win_over_the_saved_ones(conversation_db, web):
    """他打 ``@檔案`` 時，送出的字比存下的多；存檔不變."""
    await web.open("chat")
    key = await web.write("chat", "看 @a.md")
    revision = (await session_service.read_persistence_snapshot("chat", HUMAN)).revision
    said = "看 @a.md\n\n[Attached file: a.md]\n內容\n[End of file: a.md]\n"
    await web.post(body("chat", key, revision, [{"role": "user", "content": said}]))
    assert said in web.last
    saved = (await web.tree("chat"))["messages"][key]["content"]
    assert saved == "看 @a.md"
