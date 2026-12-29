"""給人看靈魂拿出來的是哪一張：``GET /ui/sessions/{id}/photos/{message_ref}``（ADR-0277 照片修訂）.

要是真人、打得開正在看的這段對話、也打得開照片所在的那一段。全部沙盒。
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from src.models.identity import AgentIdentity
from src.routers import earlier_messages as route
from src.services.identity_router import get_verified_identity
from src.services.resource_manager import resource_manager
from src.utils import async_db

from tests.support.conversation_search import conversation_db as conversation_db
from tests.support.session_scope import HUMAN, A
from tests.support.session_scope import scope_db as scope_db
from tests.unit.test_old_photos import CAT, GIF, PNG, _archive, _delete, _node, _photo, _ref, _tree

pytestmark = pytest.mark.asyncio
STRANGER = AgentIdentity.for_role("stranger", "normal", is_human=True)
CO_OWNER = AgentIdentity.for_role(
    "co-owner", "normal", is_human=True, owned_agents=[A.agent_id]
)
USED_TO_OWN_IT = AgentIdentity.for_role("ex-owner", "normal", is_human=True, owned_agents=[])
ONLY_WORDS = _node("u2", "u1", "沒有圖")
GONE = _node("u9", None, "後半")


async def _get(identity: AgentIdentity | None, ref: str, session: str = "chat") -> Any:
    app = FastAPI()
    app.include_router(route.router, prefix="/v1")
    app.dependency_overrides[get_verified_identity] = lambda: identity
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.get(f"/v1/ui/sessions/{session}/photos/{ref}")


async def test_the_owner_sees_which_photo_it_was(conversation_db) -> None:
    await conversation_db.ui("chat", "", messages=_tree(CAT))
    await conversation_db.ui("other", "", messages=_tree(_node("u1", None, "別段")))
    for person in (HUMAN, CO_OWNER):
        seen = await _get(person, _ref(CAT), "other")  # 照片在另一段，從正在看的那段打開
        assert (seen.status_code, seen.content) == (200, PNG)
        assert seen.headers["content-type"] == "image/png"
        assert seen.headers["cache-control"] == "no-store"
        assert seen.headers["x-content-type-options"] == "nosniff"


async def test_nobody_else_and_nothing_there(conversation_db) -> None:
    moving = _node("u3", "u2", "動圖", attachment=_photo(GIF, "image/gif", "a.gif"))
    await conversation_db.ui("chat", "", messages=_tree(CAT, ONLY_WORDS, moving))
    for nobody in (STRANGER, A, None):  # 靈魂用它自己的工具
        assert (await _get(nobody, _ref(CAT))).status_code == 403
    assert (await _get(HUMAN, "nothing")).status_code == 404
    assert (await _get(HUMAN, _ref(ONLY_WORDS))).status_code == 404
    assert (await _get(HUMAN, _ref(moving))).status_code == 404
    assert (await _get(HUMAN, _ref(CAT), "no-such-talk")).status_code == 404


async def test_not_through_an_old_conversation_of_someone_who_left(conversation_db) -> None:
    """靈魂換了主人：以前的主人打得開自己那段，拿不到新主人那段裡的照片."""
    old = _tree(_node("x", None, "以前"))
    await conversation_db.ui("his-old", "", messages=old, owner="ex-owner")
    await conversation_db.ui("chat", "", messages=_tree(CAT))
    assert (await _get(USED_TO_OWN_IT, _ref(CAT), "his-old")).status_code == 404


async def test_still_there_after_it_moved_to_the_old_talks_until_he_deletes_it(
    conversation_db,
) -> None:
    await conversation_db.ui("chat", "", messages=_tree(GONE))
    await conversation_db.ui("other", "", messages=_tree(_node("u1", None, "別段")))
    _archive(conversation_db, CAT, archived_whole=True, archived_cut="trim")
    assert (await _get(HUMAN, _ref(CAT), "other")).content == PNG
    await _delete("chat")
    assert (await _get(HUMAN, _ref(CAT), "other")).status_code == 404


async def test_a_conversation_whose_soul_was_deleted(conversation_db) -> None:
    await conversation_db.ui("chat", "", messages=_tree(CAT))
    await conversation_db.execute("UPDATE user_sessions SET agent_id = NULL WHERE id = 'chat'")
    assert (await _get(HUMAN, _ref(CAT))).status_code == 404


async def test_a_plain_model_has_no_old_photos(conversation_db) -> None:
    await conversation_db.ui("chat", "", messages=_tree(CAT))
    await conversation_db.execute(
        "UPDATE user_sessions SET agent_id = 'claude-opus-5-5' WHERE id = 'chat'"
    )
    assert (await _get(HUMAN, _ref(CAT))).status_code == 404


async def test_a_restore_in_progress_is_not_reported_as_missing(conversation_db) -> None:
    await conversation_db.ui("chat", "", messages=_tree(CAT))
    async_db.session_service.mark_restore_pending()
    try:
        assert (await _get(HUMAN, _ref(CAT))).status_code == 409
    finally:
        resource_manager.remove_file(async_db.get_restore_pending_path())
