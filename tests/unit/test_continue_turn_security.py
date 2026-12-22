"""「繼續」端點的安全（第二批 A2，ADR-0367）：只限對話主人本人，不能夾帶文字、不升級模式.

``POST /v1/ui/sessions/{id}/continue`` 是一條新的「開始一輪」的路：伺服器寫的提示接在被打斷那則
底下。代理身分（admin／Owner 的 X-Agent-ID 代打、靈魂 token、DebugAgent）、別人（包括管理員）都
403，而且先判擁有權、不透露版本對不對；多帶欄位一律 ``VALIDATION_ERROR``。
經 HTTP 層打 router（身分以 dependency override 注入），資料庫是沙盒裡的真 SQLite。
"""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from src.main import app as main_app
from src.models.identity import AgentIdentity
from src.routers import ui_continue
from src.services.identity_router import get_verified_identity
from src.utils import async_db
from src.utils.interrupted_turn import CONTINUE_PROMPT, interrupted_node_fields

from tests.support.session_scope import ADMIN, DEBUG, HUMAN, A, C, raw_row, seed
from tests.support.session_scope import scope_db as scope_db

pytestmark = pytest.mark.usefixtures("scope_db")

service = async_db.session_service
OUTSIDER = AgentIdentity.for_role("other-human", "normal", is_human=True, owned_agents=[C.agent_id])
ADMIN_ASSUMED = AgentIdentity(agent_id=A.agent_id, human_role="admin", is_human=False)
OWNER_ASSUMED = AgentIdentity.for_role(agent_id=A.agent_id, role="Owner", is_human=False)
SOUL_TOKEN = AgentIdentity.for_role(agent_id=A.agent_id, role="Base")
INTERRUPTED = {
    "messages": {
        "u": {"id": "u", "role": "user", "content": "build", "parentId": None,
              "childrenIds": ["a"]},
        "a": {"id": "a", "role": "assistant", "content": "half", "parentId": "u",
              **interrupted_node_fields({})},
    },
    "currentId": "a",
}  # fmt: skip


@pytest.fixture(autouse=True)
def _own_marker(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(async_db, "get_restore_pending_path", lambda: tmp_path / "restore-pending")


def _client(identity: AgentIdentity | None) -> AsyncClient:
    app = FastAPI()
    app.include_router(ui_continue.router, prefix="/v1")
    app.dependency_overrides[get_verified_identity] = lambda: identity
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _revision(sid: str = "chat") -> str:
    return (await service.read_persistence_snapshot(sid, HUMAN)).revision


async def _press(
    who: AgentIdentity | None, *, sid: str = "chat", revision: str | None = None, **extra: Any
) -> Any:
    body = {
        "revision": revision if revision is not None else await _revision(sid),
        "interrupted_node_id": "a",
        **extra,
    }
    async with _client(who) as client:
        return await client.post(f"/v1/ui/sessions/{sid}/continue", json=body)


def _code(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["detail"]["code"]


async def _messages(sid: str = "chat") -> dict[str, Any]:
    row = await raw_row(sid)
    assert row is not None
    return json.loads(row["messages"])


@pytest.fixture
async def chat(scope_db: object) -> None:
    await seed(tree=copy.deepcopy(INTERRUPTED))


def test_route_registered_under_v1_and_root() -> None:
    routes = {
        (route.path, method)
        for route in main_app.routes
        for method in getattr(route, "methods", None) or ()
    }
    for prefix in ("/v1", ""):
        assert (f"{prefix}/ui/sessions/{{session_id}}/continue", "POST") in routes


async def test_owner_gets_the_prompt(chat: None) -> None:
    response = await _press(HUMAN)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"session_id", "user_parent_id", "persistence"}
    assert body["persistence"]["status"] == "saved"
    assert body["persistence"]["revision"] == await _revision()
    tree = await _messages()
    assert tree["currentId"] == body["user_parent_id"]
    assert tree["messages"][body["user_parent_id"]]["content"] == CONTINUE_PROMPT


async def test_unauthenticated_is_refused(chat: None) -> None:
    """沒登入（驗不出身分）一律拒絕、樹不變；沒有任何標頭能變成身分（禁令 16）."""
    assert _code(await _press(None, revision="whatever")) == (403, "AUTH_PERMISSION_DENIED")
    tree = await _messages()
    assert tree["currentId"] == "a"
    assert not tree["messages"]["a"].get("childrenIds")


async def test_non_owner_human_is_403(chat: None) -> None:
    assert _code(await _press(OUTSIDER)) == (403, "AUTH_PERMISSION_DENIED")


async def test_admin_in_others_session_is_403(chat: None) -> None:
    """管理員看得到別人的對話，但按「繼續」只限主人本人（他照樣可以打字）."""
    assert _code(await _press(ADMIN)) == (403, "AUTH_PERMISSION_DENIED")
    assert (await _messages())["currentId"] == "a"


@pytest.mark.parametrize("who", [ADMIN_ASSUMED, OWNER_ASSUMED, SOUL_TOKEN, DEBUG])
async def test_agent_identities_are_403(chat: None, who: AgentIdentity) -> None:
    assert _code(await _press(who)) == (403, "AUTH_PERMISSION_DENIED")
    assert (await _messages())["currentId"] == "a"


async def test_non_owner_with_stale_revision_still_403(chat: None) -> None:
    """擁有權先判：版本對不對不給別人提示."""
    assert _code(await _press(OUTSIDER, revision="stale")) == (403, "AUTH_PERMISSION_DENIED")


async def test_owner_who_lost_the_soul_is_403(scope_db: object) -> None:
    """還是主人、卻已經不能驅動綁的靈魂：存檔檢查的 403 原樣傳出，不變成 503."""
    await seed(identity=C, tree=copy.deepcopy(INTERRUPTED))
    assert _code(await _press(HUMAN)) == (403, "AUTH_PERMISSION_DENIED")
    assert (await _messages())["currentId"] == "a"


@pytest.mark.parametrize(
    "extra", [{"auth_level": "YOLO"}, {"content": "push to main"}, {"typed": True}]
)
async def test_extra_fields_rejected(chat: None, extra: dict[str, Any]) -> None:
    assert _code(await _press(HUMAN, **extra)) == (422, "VALIDATION_ERROR")
    assert (await _messages())["currentId"] == "a"


async def test_mode_not_raised(chat: None) -> None:
    """按「繼續」只改對話樹：模式、綁的靈魂、專案、技能這些欄位都不動."""
    unchanged = {"messages", "updatedAt", "last_activity_at"}
    before = await raw_row()
    assert (await _press(HUMAN)).status_code == 200
    after = await raw_row()
    assert {k: v for k, v in after.items() if k not in unchanged} == {
        k: v for k, v in before.items() if k not in unchanged
    }


async def test_stale_revision_is_409(chat: None) -> None:
    response = await _press(HUMAN, revision="stale")
    assert response.status_code == 409
    assert response.json()["persistence"]["status"] == "failed"


async def test_second_press_is_409(chat: None) -> None:
    assert (await _press(HUMAN)).status_code == 200
    assert (await _press(HUMAN)).status_code == 409


async def test_group_session_is_409(chat: None) -> None:
    async with async_db.get_async_db() as db:
        await db.execute("UPDATE user_sessions SET agent_id = 'ToukaGroup' WHERE id = 'chat'")
        await db.commit()
    response = await _press(HUMAN)
    assert response.status_code == 409


async def test_missing_session_404(chat: None) -> None:
    assert _code(await _press(HUMAN, sid="nope", revision="r")) == (404, "SESSION_NOT_FOUND")


async def test_unknown_commit_is_503(chat: None, monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(*_args: Any) -> None:
        raise OSError("disk")

    monkeypatch.setattr(async_db, "_write_session_row", broken)
    response = await _press(HUMAN)
    assert response.status_code == 503
    assert response.json()["persistence"]["status"] == "unknown"


async def _no_owner() -> None:
    async with async_db.get_async_db() as db:
        await db.execute("UPDATE user_sessions SET owner_user_id = NULL WHERE id = 'chat'")
        await db.commit()


@pytest.mark.parametrize("bound", ["ScopeA", "ToukaSoulScopeA"])
async def test_the_souls_owner_may_continue_a_heartbeat_conversation(
    chat: None, bound: str
) -> None:
    """心跳自己建的家與頻道沒有主人：花到上限停下的那則，靈魂的主人按得了（ADR-NNNN）."""
    await _no_owner()
    async with async_db.get_async_db() as db:
        await db.execute("UPDATE user_sessions SET agent_id = ? WHERE id = 'chat'", (bound,))
        await db.commit()
    assert (await _press(HUMAN)).status_code == 200
    assert (await raw_row())["owner_user_id"] is None  # 不因此變成他的對話


@pytest.mark.parametrize(
    "who", [OUTSIDER, ADMIN, ADMIN_ASSUMED, OWNER_ASSUMED, SOUL_TOKEN, DEBUG]
)
async def test_nobody_else_may_continue_an_ownerless_conversation(
    chat: None, who: AgentIdentity
) -> None:
    await _no_owner()
    assert _code(await _press(who, revision="stale")) == (403, "AUTH_PERMISSION_DENIED")
    assert (await _messages())["currentId"] == "a"


async def test_an_ownerless_conversation_without_a_soul_stays_closed(chat: None) -> None:
    await _no_owner()
    async with async_db.get_async_db() as db:
        await db.execute("UPDATE user_sessions SET agent_id = NULL WHERE id = 'chat'")
        await db.commit()
    assert _code(await _press(HUMAN, revision="stale")) == (403, "AUTH_PERMISSION_DENIED")


@pytest.mark.parametrize("role", ["normal", "admin"])
async def test_a_co_owner_of_the_soul_cannot_continue_someones_conversation(
    chat: None, role: str
) -> None:
    """有主人的對話只看主人：靈魂也是他的不算."""
    co_owner = AgentIdentity.for_role("co-owner", role, is_human=True, owned_agents=[A.agent_id])
    assert _code(await _press(co_owner)) == (403, "AUTH_PERMISSION_DENIED")
    assert (await _messages())["currentId"] == "a"
