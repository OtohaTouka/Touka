"""讀取入口 ``GET /v1/ui/sessions/{session_id}/task-list``（ADR-0343 PR 3）.

- 要登入；別人的對話 403（和 ``get_session`` 同一個 ``_can_access_session``，IDOR）。
- 清單擁有者是對話存檔綁的代理人（``ToukaSoul<名字>`` 正規化），不看任何客戶端標頭
  （``X-Touka-Soul-ID``、``X-Agent-ID`` 對這個入口沒有作用；禁令 16）。
- 對話不存在、群聊、外部派工、沒人認得的代理人標籤、編號不能當清單的鍵、清單檔讀不懂、路上有
  連結：都回 ``board: null``；資料庫讀不到回固定錯誤；鎖逾時與其他系統錯誤回固定 500，不帶細節。
- 回的是完整版：沒有 ``metadata``（外部派工的回呼憑證）、``evidence_digest``。

對話資料庫與 data 根都在沙盒（``scope_db``、``zone_data_root``）；沒有模型呼叫。
"""

from __future__ import annotations

import inspect
import json
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from memory_server.models.mission import MissionState, Task, TaskStatus
from memory_server.services import mission_lock
from memory_server.services.mission_manager import MissionManager, mission_board_path
from memory_server.utils.no_follow import LinkRefusedError
from src.core.exceptions import ErrorCode, ToukaException
from src.main import app
from src.models.identity import AgentIdentity
from src.models.task_list import TaskListResponse
from src.routers import ui_sessions
from src.routers.proxy import _require_authenticated
from src.services.agent_service import agent_service
from src.services.identity_router import get_verified_identity
from src.utils import async_db
from src.utils.async_db import SessionBinding, SessionPersistenceError

from tests.support.session_scope import ADMIN, HUMAN, A, B, passport, seed
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from pathlib import Path

URL = "/v1/ui/sessions/{}/task-list"
STRANGER = AgentIdentity.for_role("stranger-human", "normal", is_human=True, owned_agents=[])
B_ONLY = AgentIdentity.for_role("b-human", "normal", is_human=True, owned_agents=[B.agent_id])


@pytest.fixture
def boards(zone_data_root: Path, scope_db: Any) -> None:
    """清單檔與對話資料庫都在沙盒."""
    _ = (zone_data_root, scope_db)


async def _board(owner: AgentIdentity, conversation: str, goal: str = "g") -> None:
    manager = MissionManager()
    await manager.initialize_mission(
        owner, goal, [{"id": "t1", "description": "one"}], conversation=conversation
    )
    mission = await manager.get_current_mission(owner, conversation=conversation)
    assert mission is not None
    mission.metadata["dispatch_callbacks"] = {"t1": "CALLBACK-SECRET"}
    mission.tasks[0].evidence_digest = "DIGEST-SECRET"
    await manager.save_mission(owner, mission, conversation=conversation)


async def _read(session_id: str, identity: AgentIdentity) -> TaskListResponse:
    return await ui_sessions.get_session_task_list(session_id, identity)


async def _rebind(session_id: str, agent_id: str) -> None:
    async with async_db.get_async_db() as db:
        await db.execute(
            "UPDATE user_sessions SET agent_id = ? WHERE id = ?", (agent_id, session_id)
        )
        await db.commit()


def _plant(owner_id: str, conversation: str, goal: str) -> None:
    """直接寫一份第 2 版的清單檔（不經 MissionManager，擁有者可以是任何標籤）."""
    path = mission_board_path(owner_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    state = MissionState(
        mission_id=f"m-{owner_id}", goal=goal, agent_id=owner_id,
        tasks=[Task(id="t1", description="d", status=TaskStatus.TODO)],
    )
    book = {"format": 2, "boards": {conversation: state.model_dump(mode="json")}}
    path.write_text(json.dumps(book), encoding="utf-8")


def _get(session_id: str, identity: AgentIdentity, **headers: str) -> Any:
    app.dependency_overrides[_require_authenticated] = lambda: identity
    try:
        return TestClient(app, raise_server_exceptions=False).get(
            URL.format(session_id), headers=headers
        )
    finally:
        app.dependency_overrides.clear()


# --------------------------------------------------------------------------- #
# 1. 誰讀得到
# --------------------------------------------------------------------------- #


async def test_the_owner_reads_the_full_board_of_this_conversation(boards: None) -> None:
    await seed("chat", A)
    await seed("other", A)
    await _board(A, "chat", goal="this one")
    await _board(A, "other", goal="not this one")
    response = await _read("chat", HUMAN)
    assert response.board is not None and response.board.goal == "this one"
    text = response.model_dump_json()
    assert "CALLBACK-SECRET" not in text and "DIGEST-SECRET" not in text


@pytest.mark.parametrize("reader", [STRANGER, B_ONLY])
async def test_someone_elses_conversation_is_403(boards: None, reader: AgentIdentity) -> None:
    await seed("chat", A)
    await _board(A, "chat")
    with pytest.raises(ToukaException) as exc:
        await _read("chat", reader)
    assert exc.value.code == ErrorCode.AUTH_PERMISSION_DENIED


async def test_an_admin_reads_any_conversation(boards: None) -> None:
    await seed("chat", A)
    await _board(A, "chat")
    assert (await _read("chat", ADMIN)).board is not None


async def test_an_agent_reads_only_its_own_conversation(boards: None) -> None:
    await seed("chat", A)
    await _board(A, "chat")
    assert (await _read("chat", A)).board is not None
    with pytest.raises(ToukaException):
        await _read("chat", B)


async def test_a_missing_conversation_is_null(boards: None) -> None:
    assert (await _read("missing", STRANGER)).board is None


async def test_a_conversation_without_a_board_is_null(boards: None) -> None:
    await seed("chat", A)
    assert (await _read("chat", HUMAN)).board is None


# --------------------------------------------------------------------------- #
# 2. 讀哪一張：存檔綁的代理人，不看標頭
# --------------------------------------------------------------------------- #


async def test_a_toukasoul_prefixed_binding_is_normalized(boards: None) -> None:
    await seed("chat", A)
    await _rebind("chat", f"ToukaSoul{A.agent_id}")
    await _board(A, "chat", goal="normalized")
    response = await _read("chat", HUMAN)
    assert response.board is not None and response.board.goal == "normalized"


@pytest.mark.parametrize("bound", ["ToukaGroup", "toukagroup"])
async def test_a_group_conversation_is_null_even_with_a_group_board(
    boards: None, bound: str
) -> None:
    """群聊：綁定的擁有者底下真的有這段對話的清單，照樣回 null（檢查拿掉就讀得到）."""
    await seed("chat", A)
    _plant(bound, "chat", goal="group board")
    await _rebind("chat", bound)
    assert (await _read("chat", ADMIN)).board is None


async def test_a_dispatch_conversation_is_null_even_with_the_dispatch_board(boards: None) -> None:
    """外部派工的清單一律寫在 ``""``；綁 DispatchAgent 的對話照樣回 null，不顯示那張."""
    dispatch = AgentIdentity.for_role(agent_id="DispatchAgent", role="Base")
    await MissionManager().initialize_mission(
        dispatch, "external", [{"id": "t1", "description": "one"}], conversation=""
    )
    assert await MissionManager().get_current_mission(dispatch, conversation="chat") is not None
    await seed("chat", A)
    await _rebind("chat", "DispatchAgent")
    assert (await _read("chat", ADMIN)).board is None


async def test_an_unknown_bound_label_is_null_and_takes_no_lock(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """存檔綁的標籤沒人認得：直接回 null，不進 MissionManager（不然每個標籤都永久多一把鎖）."""
    await seed("chat", A)
    _plant("Nobody", "chat", goal="unknown label")
    await _rebind("chat", "Nobody")
    monkeypatch.setattr(agent_service, "identify_agent", lambda _value: None)
    assert (await _read("chat", ADMIN)).board is None
    assert "Nobody" not in mission_lock._file_locks
    assert "Nobody" not in mission_lock._asyncio_locks


async def test_debugagent_needs_no_registry_entry(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """系統代理人不一定在註冊表：DebugAgent 的對話照樣讀它自己的清單."""
    await seed("chat", A)
    _plant("DebugAgent", "chat", goal="debug board")
    await _rebind("chat", "DebugAgent")
    monkeypatch.setattr(agent_service, "identify_agent", lambda _value: None)
    response = await _read("chat", ADMIN)
    assert response.board is not None and response.board.goal == "debug board"


async def test_a_session_id_that_is_not_a_board_key_is_null(boards: None) -> None:
    long_id = "x" * 129
    await seed(long_id, A)
    assert (await _read(long_id, HUMAN)).board is None


def test_the_endpoint_takes_no_headers() -> None:
    """``X-Touka-Soul-ID`` 等客戶端標頭沒有作用：入口連 Request 都不收."""
    params = set(inspect.signature(ui_sessions.get_session_task_list).parameters)
    assert params == {"session_id", "identity"}


def test_headers_do_not_pick_another_board(
    zone_data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """綁 A 的對話：帶 B 的標頭照樣讀 A 那張；B 那張同一個對話編號的清單讀不到."""
    _ = zone_data_root
    _plant(A.agent_id, "chat", goal="from A")
    _plant(B.agent_id, "chat", goal="from B")
    _bind_to_a(monkeypatch)
    resp = _get("chat", HUMAN, **{"X-Touka-Soul-ID": B.agent_id, "X-Agent-ID": B.agent_id})
    assert resp.status_code == 200, resp.text
    assert resp.json()["board"]["goal"] == "from A"


def _bind_to_a(monkeypatch: pytest.MonkeyPatch) -> None:
    """對話 chat 綁 A、擁有者是 HUMAN（不碰資料庫）；A 是認得的靈魂."""

    async def binding(_session_id: str) -> SessionBinding:
        return SessionBinding(A.agent_id, HUMAN.agent_id)

    monkeypatch.setattr(ui_sessions.session_service, "session_binding", binding)
    monkeypatch.setattr(agent_service, "identify_agent", passport)


@pytest.mark.parametrize(
    "error", [TimeoutError("LOCK-DETAIL missions/x.lock"), OSError("OS-DETAIL temp/locks")]
)
def test_a_system_error_is_a_fixed_500_without_details(
    zone_data_root: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """清單鎖 30 秒逾時、建鎖資料夾失敗：固定的 500，回應本文不帶例外內容（禁令 23）."""
    _ = zone_data_root
    _bind_to_a(monkeypatch)

    async def broken(*_args: Any, **_kwargs: Any) -> None:
        raise error

    monkeypatch.setattr(MissionManager, "get_current_mission", broken)
    resp = _get("chat", HUMAN)
    assert resp.status_code == 500
    assert "DETAIL" not in resp.text and "lock" not in resp.text.lower()


def test_the_endpoint_needs_a_login() -> None:
    app.dependency_overrides[get_verified_identity] = lambda: None
    try:
        resp = TestClient(app, raise_server_exceptions=False).get(URL.format("chat"))
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 403  # require_authenticated：沒有身分一律拒絕（同其他 UI 入口）
    assert resp.json()["detail"]["code"] == ErrorCode.AUTH_PERMISSION_DENIED.value


# --------------------------------------------------------------------------- #
# 3. 讀不到的都回 null，不是 500
# --------------------------------------------------------------------------- #


async def test_an_unreadable_file_is_null(boards: None) -> None:
    await seed("chat", A)
    path = mission_board_path(A.agent_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    assert (await _read("chat", HUMAN)).board is None
    assert path.read_text(encoding="utf-8") == "{not json"  # 只讀，不覆蓋


async def test_a_link_on_the_way_is_null(boards: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """路上有連結（ADR-0293）：當成沒有清單（同舊入口的檢查）."""
    await seed("chat", A)

    async def refused(*_args: Any, **_kwargs: Any) -> None:
        raise LinkRefusedError

    monkeypatch.setattr(MissionManager, "get_current_mission", refused)
    assert (await _read("chat", HUMAN)).board is None


async def test_a_database_error_is_a_fixed_error(
    boards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(_session_id: str) -> None:
        raise SessionPersistenceError

    monkeypatch.setattr(ui_sessions.session_service, "session_binding", broken)
    with pytest.raises(ToukaException) as exc:
        await _read("chat", HUMAN)
    assert exc.value.code == ErrorCode.SESSION_SAVE_FAILED


def test_the_route_is_registered_with_a_response_model() -> None:
    routes = [
        r for r in app.routes
        if getattr(r, "path", "") == "/v1/ui/sessions/{session_id}/task-list"
    ]
    assert routes and all(r.response_model is TaskListResponse for r in routes)
    assert {"GET"} == set().union(*(r.methods for r in routes))


@pytest.mark.parametrize("path", ["/v1/ui/mission", "/ui/mission"])
def test_the_old_board_endpoint_is_gone(path: str) -> None:
    """舊入口（讀整個靈魂的看板、看 ``X-Touka-Soul-ID``）在 PR 4 拿掉：路由不在、打了是 404."""
    assert not [r for r in app.routes if getattr(r, "path", "") == path]
    app.dependency_overrides[_require_authenticated] = lambda: HUMAN
    try:
        resp = TestClient(app, raise_server_exceptions=False).get(path)
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 404
