"""存檔端點收只送有變的（ADR-0387）：接在同一份版本的存檔上，其他檢查照舊；真的 SQLite、真的端點."""

from __future__ import annotations

import httpx
import pytest
from src.config import MAX_REQUEST_BODY_BYTES
from src.main import app
from src.models.session_persistence import PersistedStreamAdmission
from src.services import recall_service
from src.services.authorization_gateway import require_authenticated
from src.utils.async_db import session_service

from tests.support.session_scope import HUMAN, TREE, B, ui_save
from tests.support.session_scope import scope_db as scope_db

SID = "chat"
NEXT = {
    "put": {"u2": {"id": "u2", "role": "user", "content": "再來", "parentId": "a",
                   "childrenIds": []}},
    "links": {"a": {"parentId": "u", "childrenIds": ["u2"]}},
    "currentId": "u2",
}


async def stored():
    return await session_service.read_persistence_snapshot(SID, HUMAN)


async def post(**body):
    app.dependency_overrides[require_authenticated] = lambda: HUMAN
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            return await client.post(
                f"/v1/ui/sessions/{SID}",
                json={"id": SID, "title": "t", "updatedAt": 3000, **body},
            )
    finally:
        app.dependency_overrides.pop(require_authenticated, None)


@pytest.fixture
async def saved(scope_db):
    assert (await ui_save(SID, HUMAN, messages=TREE)).persistence.status == "saved"
    return (await stored()).revision


async def test_only_what_changed_is_sent_and_the_whole_tree_is_there(saved, monkeypatch):
    noticed = []
    monkeypatch.setattr(recall_service, "after_change", noticed.append)
    response = await post(revision=saved, message_patch=NEXT, title="新標題")
    assert response.json()["persistence"]["status"] == "saved"
    now = await stored()
    assert now.revision == response.json()["persistence"]["revision"]
    messages = now.session["messages"]["messages"]
    assert list(messages) == ["u", "a", "u2"]
    assert messages["u"] == TREE["messages"]["u"]
    assert messages["a"] == TREE["messages"]["a"] | {"childrenIds": ["u2"]}
    assert (now.session["messages"]["currentId"], now.session["title"]) == ("u2", "新標題")
    assert noticed == [SID]


async def test_a_half_done_reply_and_a_replaced_text_are_kept(saved):
    """沒走完的那一則（ADR-0364）和改過的回覆原本寫的（ADR-0357）：存得進去、讀得回來，之後沒再送也還在."""
    first = (await post(revision=saved, message_patch=NEXT)).json()["persistence"]["revision"]
    base = PersistedStreamAdmission(mode="persistent", revision=first, user_parent_id="u2",
                                    assistant_node_id="a2")
    begun = await session_service.admit_ui_stream(SID, base, HUMAN, None, turn_model="m")
    assert begun.checkpoint
    assert [row.assistant_node_id for row in await session_service.turn_checkpoints()] == ["a2"]
    half = {"id": "a2", "role": "assistant", "content": "做到一半", "parentId": "u2",
            "childrenIds": [], "generationStopped": True,
            "steps": [{"id": "c1", "tool": "exec", "args": {}, "status": "error",
                       "resultUnknown": True}],
            "interjections": [{"id": "i1", "text": "快一點", "urgent": False,
                               "status": "undelivered", "step": None, "created_at": 1}]}
    edited = TREE["messages"]["a"] | {"childrenIds": ["u2"], "content": "改過的",
                                      "replacedContent": "answer A"}
    response = await post(revision=begun.revision, message_patch={
        "put": {"a2": half, "a": edited}, "currentId": "a2",
        "links": {"u2": {"parentId": "a", "childrenIds": ["a2"]}},
    })
    assert response.json()["persistence"]["status"] == "saved"
    assert await session_service.turn_checkpoints() == []  # 存過了：之後不會再補一則一樣的
    more = {"id": "u3", "role": "user", "content": "再來", "parentId": "a2", "childrenIds": []}
    response = await post(revision=response.json()["persistence"]["revision"], message_patch={
        "put": {"u3": more}, "currentId": "u3",
        "links": {"a2": {"parentId": "u2", "childrenIds": ["u3"]}},
    })
    assert response.json()["persistence"]["status"] == "saved"
    messages = (await stored()).session["messages"]["messages"]
    assert messages["a2"] == half | {"childrenIds": ["u3"]}
    assert messages["a"] == edited


async def test_a_long_conversation_takes_a_small_request(scope_db):
    """存檔比一次請求的上限大：整棵送不了，只送有變的照樣存得進去."""
    photo = {"type": "image", "url": "data:image/png;base64," + "A" * (3 * 1024 * 1024)}
    tree = {"messages": {}, "currentId": "n4"}
    for n in range(5):
        tree["messages"][f"n{n}"] = {
            "id": f"n{n}", "role": "user", "content": "", "attachment": photo,
            "parentId": f"n{n - 1}" if n else None,
            "childrenIds": [f"n{n + 1}"] if n < 4 else [],
        }
    assert (await ui_save(SID, HUMAN, messages=tree)).persistence.status == "saved"
    revision = (await stored()).revision
    whole = await post(revision=revision, messages=tree)
    assert whole.status_code == 413
    added = {"id": "a", "role": "assistant", "content": "看到", "parentId": "n4", "childrenIds": []}
    patch = {"put": {"a": added}, "links": {"n4": {"parentId": "n3", "childrenIds": ["a"]}},
             "currentId": "a"}
    response = await post(revision=revision, message_patch=patch)
    assert response.json()["persistence"]["status"] == "saved"
    messages = (await stored()).session["messages"]["messages"]
    assert messages["a"] == added
    assert [messages[f"n{n}"]["attachment"] for n in range(5)] == [photo] * 5
    assert sum(len(photo["url"]) for _ in range(5)) > MAX_REQUEST_BODY_BYTES


async def test_an_older_page_does_not_overwrite_newer_words(saved):
    newer = {**TREE, "messages": {**TREE["messages"], "a": {
        **TREE["messages"]["a"], "content": "別處改過"}}}
    await ui_save(SID, HUMAN, messages=newer)
    response = await post(revision=saved, message_patch=NEXT)
    assert response.json()["persistence"]["status"] == "failed"
    assert (await stored()).session["messages"] == newer


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"messages": TREE, "message_patch": NEXT},
        {"message_patch": NEXT | {"currentId": "secret-gone"}},
        {"message_patch": NEXT | {"more": 1}},
        {"message_patch": {"put": NEXT["put"], "links": {}, "removed": ["a"], "currentId": "u2"}},
    ],
)
async def test_what_does_not_fit_is_a_fixed_422_and_changes_nothing(saved, body):
    response = await post(revision=saved, **body)
    assert response.status_code == 422
    assert "secret-gone" not in response.text
    assert (await stored()).session["messages"] == TREE


async def test_a_deleted_conversation_cannot_be_patched_back(saved):
    """在別處刪掉之後，舊分頁送差異或送整棵都是版本不符，不會救活."""
    assert await session_service.delete_session(SID)
    for body in ({"message_patch": NEXT}, {"messages": TREE}):
        response = await post(revision=saved, **body)
        assert response.status_code == 200
        assert response.json()["persistence"]["status"] == "failed"
        assert (await stored()).session is None


async def test_there_must_be_a_conversation_to_patch(scope_db):
    """版本對得上，但對得上的是「還沒有這段對話」：網頁這時只會送整棵；自己接得起來的也不收."""
    absent = (await stored()).revision
    alone = {"put": {"u": {**TREE["messages"]["u"], "childrenIds": []}}, "currentId": "u"}
    for patch in (NEXT, alone):
        response = await post(revision=absent, message_patch=patch)
        assert response.status_code == 422
        assert (await stored()).session is None


async def test_the_other_checks_still_run_on_a_patch(scope_db):
    """別人的對話照樣 403；版本對得上也一樣."""
    assert (await ui_save(SID, HUMAN, messages=TREE, agent_id=B)).persistence.status == "saved"
    revision = (await stored()).revision
    stranger = HUMAN.for_role("other-human", "normal", is_human=True)
    app.dependency_overrides[require_authenticated] = lambda: stranger
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                f"/v1/ui/sessions/{SID}",
                json={"id": SID, "title": "t", "updatedAt": 1, "revision": revision,
                      "message_patch": NEXT},
            )
    finally:
        app.dependency_overrides.pop(require_authenticated, None)
    assert response.status_code == 403
