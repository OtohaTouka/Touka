"""畫面列出與停掉背景指令（ADR-0363 PR 2b）：只有看得到這段對話的人，無痕的查不到."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from src.main import app
from src.models.identity import AgentIdentity
from src.models.user import User
from src.services import command_ownership
from src.services.auth_service import AuthService
from src.services.identity_router import get_verified_identity
from src.tools import terminal
from src.utils.async_db import SessionBinding, session_service
from src.utils.command_output_buffer import CommandOutput
from src.utils.presence import PARENT_IDENTITY, PARENT_SESSION_ID

if TYPE_CHECKING:
    from collections.abc import Iterator

USERS = {
    "user-a": User(id="user-a", email="a@test.com", hashed_password="...", owned_agents=["Alice"]),
    "user-b": User(id="user-b", email="b@test.com", hashed_password="...", owned_agents=["Bob"]),
}
ADMIN = AgentIdentity.for_role("admin-user", "admin", is_human=True)
ALICE = AgentIdentity(agent_id="Alice")
SESSIONS = {"s-alice": SessionBinding("Alice", None), "s-bob": SessionBinding("Bob", None)}
KEY = "sk-" + "a1B2c3D4" * 5


def _human(user_id: str) -> AgentIdentity:
    owned = list(USERS[user_id].owned_agents)
    return AgentIdentity.for_role(user_id, "normal", is_human=True, owned_agents=owned)


def _record(shown_in: tuple[str, str] | None, **fields: Any) -> dict[str, Any]:
    output = CommandOutput()
    output.append("built 1\nbuilt 2\n")
    return {
        "status": "running", "agent_id": "Alice", "command": "npm run build", "result": None,
        "output": output, "started_at": 1_800_000_000.5, "_shown_in": shown_in, **fields,
    }  # fmt: skip


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setattr(AuthService, "get_user_by_id", lambda _self, user_id: USERS.get(user_id))
    monkeypatch.setattr(session_service, "session_binding", AsyncMock(side_effect=SESSIONS.get))
    terminal.reset_async_state_for_test()
    terminal._ASYNC_RESULTS.update(
        {
            "run1": _record(("s-alice", "Alice")),
            "wait1": _record(("s-alice", "Alice"), status="approval_pending", output=None),
            "done1": _record(("s-alice", "Alice"), status="done"),
            "bob1": _record(("s-bob", "Bob"), agent_id="Bob"),
            "secret1": _record(None),
        }
    )
    with TestClient(app) as test_client:
        try:
            yield test_client
        finally:
            app.dependency_overrides.clear()
            terminal._ASYNC_RESULTS.clear()


def _as(identity: AgentIdentity | None) -> None:
    app.dependency_overrides[get_verified_identity] = lambda: identity


def _list(client: TestClient, session_id: str) -> Any:
    return client.get(f"/v1/ui/sessions/{session_id}/commands")


def _stop(client: TestClient, session_id: str, execution_id: str) -> Any:
    return client.post(f"/v1/ui/sessions/{session_id}/commands/{execution_id}/stop")


def test_the_owner_sees_what_is_still_running(client: TestClient):
    _as(_human("user-a"))
    body = _list(client, "s-alice").json()
    assert body == {"commands": [
        {"execution_id": "run1", "command": "npm run build", "status": "running",
         "started_at": 1_800_000_000_500, "last_line": "built 2"},
        {"execution_id": "wait1", "command": "npm run build", "status": "approval_pending",
         "started_at": 1_800_000_000_500, "last_line": None},
    ]}  # fmt: skip


def test_keys_are_hidden_in_the_command_and_the_output(client: TestClient):
    output = CommandOutput()
    output.append(f"using {KEY}\n")
    terminal._ASYNC_RESULTS["run1"].update(command=f"deploy --token {KEY}", output=output)
    _as(_human("user-a"))
    assert "a1B2" not in _list(client, "s-alice").text


@pytest.mark.parametrize("who", ["user-b", None])
def test_nobody_else_can_list_or_stop(client: TestClient, who: str | None):
    _as(_human(who) if who else None)
    for answer in (_list(client, "s-alice"), _stop(client, "s-alice", "run1")):
        assert answer.status_code == 403
        assert "build" not in answer.text
    assert terminal._ASYNC_RESULTS["run1"]["status"] == "running"


def test_a_conversation_that_is_not_stored_is_refused(client: TestClient):
    """無痕、還沒存過的查不到是誰的：管理員也一樣拒絕."""
    _as(ADMIN)
    terminal._ASYNC_RESULTS["run1"]["_shown_in"] = ("s-unknown", "Alice")
    for answer in (_list(client, "s-unknown"), _stop(client, "s-unknown", "run1")):
        assert answer.status_code == 403
    assert terminal._ASYNC_RESULTS["run1"]["status"] == "running"


def test_stopping_one_leaves_the_others_and_tells_the_soul_who_did_it(client: TestClient):
    _as(_human("user-a"))
    answer = _stop(client, "s-alice", "run1")
    assert (answer.status_code, answer.content) == (204, b"")  # 不用本人驗證：什麼都不說
    left = _list(client, "s-alice").json()["commands"]
    assert [row["execution_id"] for row in left] == ["wait1"]
    record = terminal._ASYNC_RESULTS["run1"]
    assert record["status"] == "stopped"
    assert "stopped by the user: npm run build" in record["result"]


@pytest.mark.parametrize("execution_id", ["bob1", "secret1", "done1", "nothing"])
def test_only_commands_of_that_conversation_can_be_stopped(client: TestClient, execution_id: str):
    """編號猜對也停不了別段對話的；已經結束的照原樣."""
    _as(_human("user-a"))
    before = {key: record["status"] for key, record in terminal._ASYNC_RESULTS.items()}
    assert _stop(client, "s-alice", execution_id).status_code == 204
    assert {key: r["status"] for key, r in terminal._ASYNC_RESULTS.items()} == before


def test_somebody_elses_command_under_this_conversation_is_not_shown(client: TestClient):
    """對話編號是送請求的人填的：別人的靈魂填了我的編號，不會塞進我的清單，我也停不到."""
    terminal._ASYNC_RESULTS["bob1"]["_shown_in"] = ("s-alice", "Bob")
    _as(_human("user-a"))
    rows = _list(client, "s-alice").json()["commands"]
    assert [row["execution_id"] for row in rows] == ["run1", "wait1"]
    _stop(client, "s-alice", "bob1")
    assert terminal._ASYNC_RESULTS["bob1"]["status"] == "running"


def test_another_conversation_with_the_same_soul_is_kept_apart(client: TestClient):
    """同一個人、同一個靈魂的兩段對話：各列各的，也停不到另一段的."""
    terminal._ASYNC_RESULTS["other1"] = _record(("s-other", "Alice"))
    _as(_human("user-a"))
    rows = _list(client, "s-alice").json()["commands"]
    assert [row["execution_id"] for row in rows] == ["run1", "wait1"]
    assert _stop(client, "s-alice", "other1").status_code == 204
    assert terminal._ASYNC_RESULTS["other1"]["status"] == "running"


def test_activity_says_which_conversations_have_some(client: TestClient):
    expected = {"user-a": ["s-alice"], "user-b": ["s-bob"]}
    for user, sessions in expected.items():
        _as(_human(user))
        assert client.get("/v1/ui/activity").json()["commands"] == sessions
    _as(ADMIN)
    assert client.get("/v1/ui/activity").json()["commands"] == ["s-alice", "s-bob"]


def test_where_a_command_is_shown():
    """無痕的不列；子代理的列在派它的那段對話，看得到那個靈魂的人才列."""
    worker = AgentIdentity(agent_id="__SUBAGENT_1__")
    sent = {PARENT_SESSION_ID: "s-alice", PARENT_IDENTITY: ALICE}
    assert command_ownership.shown_in(ALICE, {}, "s-alice") == ("s-alice", "Alice")
    assert command_ownership.shown_in(worker, sent, "sub-1") == ("s-alice", "Alice")
    assert command_ownership.shown_in(ALICE, {"incognito": True}, "s-alice") is None
    assert command_ownership.shown_in(worker, {**sent, "incognito": True}, "sub-1") is None
    assert command_ownership.shown_in(ALICE, {}, None) is None
