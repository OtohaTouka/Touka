"""ADR-0107 — user self-service data clearing + project ownership (TDD).

Covers:
  - SessionService.get_project_owner / clear_projects_owned_by (service, init_db)
  - _can_access_project / _can_modify_project explicit-owner path (mocked)
  - POST /auth/clear-my-data endpoint: auth required, password gate, happy path
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from src.main import app
from src.models.identity import AgentIdentity
from src.routers.auth import get_current_user
from src.routers.ui_sessions import _can_access_project, _can_modify_project
from src.services import avatar_service
from src.services.auth_service import AuthService
from src.services.identity_router import get_verified_identity
from src.services.user_service import UserService
from src.utils import environment_changes_db, project_folders_db, schedules_db
from src.utils.async_db import SessionService, get_async_db, init_db_async

_MSGS = {"messages": {}, "currentId": None}


def _clear():
    app.dependency_overrides.clear()


# ── service: project ownership + clear ─────────────────────────────────────

async def test_clear_projects_owned_by_deletes_settings_keeps_conversation(tmp_path):
    db_path = tmp_path / "test.db"
    with patch("src.utils.async_db.get_db_path", return_value=db_path):
        await init_db_async()
        async with get_async_db() as db:
            await db.execute(
                "INSERT INTO projects (id,name,root_path,description,owner_user_id,updatedAt) "
                "VALUES (?,?,?,?,?,?)",
                ("p1", "P1", "/root1", None, "U1", 1),
            )
            await db.execute(
                "INSERT INTO projects (id,name,root_path,description,owner_user_id,updatedAt) "
                "VALUES (?,?,?,?,?,?)",
                ("p2", "P2", "/root2", None, "U2", 1),
            )
            await db.commit()
        # a conversation in p1 (agent-keyed)
        await SessionService.upsert_session(
            "s1", "t1", _MSGS, identity=AgentIdentity(agent_id="A"), project_id="p1"
        )

        cleared = await SessionService.clear_projects_owned_by("U1")
        assert cleared == 1
        # U1's project row gone; U2's untouched
        assert await SessionService.get_project_owner("p1") is None
        assert await SessionService.get_project_owner("p2") == "U2"
        # the conversation survives but is un-linked from the deleted project
        async with get_async_db() as db, db.execute(
            "SELECT project_id FROM user_sessions WHERE id=?", ("s1",)
        ) as cur:
            row = await cur.fetchone()
        assert row is not None  # conversation kept
        assert row["project_id"] is None  # un-linked


async def test_clear_projects_owned_by_none_for_unowned(tmp_path):
    db_path = tmp_path / "test.db"
    with patch("src.utils.async_db.get_db_path", return_value=db_path):
        await init_db_async()
        assert await SessionService.clear_projects_owned_by("nobody") == 0
        assert await SessionService.get_project_owner("missing") is None


# ── access predicates: explicit-owner path ─────────────────────────────────

async def test_owner_access_and_modify_path(monkeypatch):
    async def fake_owner(pid):
        return "U1" if pid == "owned" else None

    async def fake_agents(_pid):
        return []

    monkeypatch.setattr("src.routers.ui_sessions.session_service.get_project_owner", fake_owner)
    monkeypatch.setattr(
        "src.routers.ui_sessions.session_service.get_project_agent_ids", fake_agents
    )
    owner = AgentIdentity.for_role(agent_id="U1", role="normal", is_human=True)
    other = AgentIdentity.for_role(agent_id="U2", role="normal", is_human=True)

    assert await _can_access_project(owner, "owned") is True
    assert await _can_access_project(other, "owned") is False
    assert await _can_modify_project(owner, "owned") is True
    assert await _can_modify_project(other, "owned") is False  # owned ≠ empty-ownerless


# ── endpoint: auth + password gate + happy path ────────────────────────────

def test_clear_my_data_requires_auth():
    c = TestClient(app, raise_server_exceptions=False)
    resp = c.post("/auth/clear-my-data", json={"current_password": "x"})
    assert resp.status_code in (401, 403), f"got {resp.status_code}"


def test_clear_my_data_wrong_password():
    user = AuthService().create_user("clr_wrong@touka.io", "correct_pw_123", role="normal")
    app.dependency_overrides[get_current_user] = lambda: user
    c = TestClient(app, raise_server_exceptions=False)
    resp = c.post("/auth/clear-my-data", json={"current_password": "WRONG"})
    _clear()
    assert resp.status_code == 403, f"got {resp.status_code}"  # 401 會被前端續期重送
    assert resp.json()["detail"]["code"] == "AUTH_REAUTH_FAILED"


async def _remember_a_change(*people: str) -> None:
    async with get_async_db() as db:
        for person in people:
            await db.execute(
                "INSERT INTO environment_changes (kind, person, before, value, by, since_ms) "
                "VALUES ('lease', ?, 'none', 'on', 'user', 1)", (person,))
            await db.execute(
                "INSERT INTO environment_seen (kind, scope, items, at_ms) "
                "VALUES ('lease', ?, '{}', 1)", (person,))
        await db.commit()


async def _whose_changes(*people: str) -> dict[str, list[str]]:
    async with get_async_db() as db:
        changed = await db.execute_fetchall("SELECT person FROM environment_changes")
        seen = await db.execute_fetchall("SELECT scope FROM environment_seen")
        for person in people:  # 測試共用同一個資料庫檔
            await db.execute("DELETE FROM environment_changes WHERE person = ?", (person,))
            await db.execute("DELETE FROM environment_seen WHERE scope = ?", (person,))
        await db.commit()
    return {
        "environment_changes": [row[0] for row in changed if row[0] in people],
        "environment_seen": [row[0] for row in seen if row[0] in people],
    }


def test_clear_my_data_happy_path(monkeypatch, tmp_path):
    monkeypatch.setattr(avatar_service, "avatars_dir", lambda: tmp_path / "avatars")
    user = AuthService().create_user("clr_happy@touka.io", "correct_pw_123", role="normal")
    UserService().update_user_profile(user.id, {"display_name": "Name", "bio": "Bio"})
    app.dependency_overrides[get_current_user] = lambda: user
    clear_runs = AsyncMock(wraps=schedules_db.clear_runs)
    monkeypatch.setattr(schedules_db, "clear_runs", clear_runs)
    with TestClient(app) as c:  # lifespan initializes the async DB
        c.portal.call(_remember_a_change, user.id, "somebody else")
        resp = c.post("/auth/clear-my-data", json={"current_password": "correct_pw_123"})
        left = c.portal.call(_whose_changes, user.id, "somebody else")
    _clear()
    assert resp.status_code == 200, f"got {resp.status_code}: {resp.text[:200]}"
    body = resp.json()
    assert body["status"] == "cleared"
    assert body["cleared"]["profile"] is True
    assert body["cleared"]["setting_changes"] is True
    assert body["cleared"]["schedule_runs"] is True  # 排程本身留著（ADR-0400）
    assert body["retained"]["schedules"] is True
    assert clear_runs.await_args.args[1] == user.id
    assert left == {"environment_changes": ["somebody else"], "environment_seen": ["somebody else"]}
    # profile fields cleared in the user store
    updated = AuthService().get_user_by_id(user.id)
    assert updated.display_name == ""
    assert updated.bio == ""


def test_clear_my_data_stops_when_the_projects_cannot_be_read(monkeypatch, tmp_path):
    """讀不到專案在哪裡：什麼都不清，本人可以再試（刪帳號才照樣刪，ADR-0378）."""
    monkeypatch.setattr(avatar_service, "avatars_dir", lambda: tmp_path / "avatars")
    user = AuthService().create_user("clr_unread@touka.io", "correct_pw_123", role="normal")
    UserService().update_user_profile(user.id, {"display_name": "Name", "bio": "Bio"})
    app.dependency_overrides[get_current_user] = lambda: user
    with TestClient(app, raise_server_exceptions=False) as c:
        monkeypatch.setattr(project_folders_db, "listed_rows", AsyncMock(side_effect=OSError))
        resp = c.post("/auth/clear-my-data", json={"current_password": "correct_pw_123"})
    _clear()
    assert resp.status_code == 500
    assert AuthService().get_user_by_id(user.id).display_name == "Name"


def test_clear_my_data_avatar_failure_does_not_block_profile_clear(monkeypatch, tmp_path):
    """A locked/failing avatar file delete must NOT 500 or leave the profile half-cleared."""
    monkeypatch.setattr(avatar_service, "avatars_dir", lambda: tmp_path / "avatars")

    def _raise(*_a, **_k):
        raise OSError  # simulate a locked/unremovable avatar file

    monkeypatch.setattr("src.routers.auth.delete_avatar", _raise)
    user = AuthService().create_user("clr_avfail@touka.io", "correct_pw_123", role="normal")
    UserService().update_user_profile(user.id, {"display_name": "X", "bio": "Y"})
    app.dependency_overrides[get_current_user] = lambda: user
    with TestClient(app) as c:
        resp = c.post("/auth/clear-my-data", json={"current_password": "correct_pw_123"})
    _clear()
    assert resp.status_code == 200, f"got {resp.status_code}: {resp.text[:200]}"
    updated = AuthService().get_user_by_id(user.id)
    assert updated.display_name == ""  # profile cleared despite avatar delete failure
    assert updated.avatar_url is None


def test_clear_my_data_clears_the_rest_when_the_setting_changes_cannot_go(
    monkeypatch, tmp_path, caplog
):
    """設定變動的紀錄清不掉：別的都清好、也留下日誌，但不說清好了；再按一次就會清（ADR-0397）."""
    monkeypatch.setattr(avatar_service, "avatars_dir", lambda: tmp_path / "avatars")
    user = AuthService().create_user("clr_changes@touka.io", "correct_pw_123", role="normal")
    UserService().update_user_profile(user.id, {"display_name": "Name", "bio": "Bio"})
    app.dependency_overrides[get_current_user] = lambda: user
    ask = {"current_password": "correct_pw_123"}
    with TestClient(app, raise_server_exceptions=False) as c:
        c.portal.call(_remember_a_change, user.id)
        with monkeypatch.context() as patch:
            patch.setattr(environment_changes_db, "forget_person", AsyncMock(side_effect=OSError))
            broken = c.post("/auth/clear-my-data", json=ask)
        cleared = AuthService().get_user_by_id(user.id)
        again = c.post("/auth/clear-my-data", json=ask)
        left = c.portal.call(_whose_changes, user.id)
    _clear()
    assert (broken.status_code, again.status_code) == (500, 200)
    assert (cleared.display_name, cleared.bio) == ("", "")
    assert caplog.text.count(f"AUDIT: user {user.id} self-cleared") == 2
    assert left == {"environment_changes": [], "environment_seen": []}


def test_list_projects_strips_owner_user_id(monkeypatch):
    """owner_user_id is an internal authz field — must not leak in the projects list."""
    async def _projects():
        return [{
            "id": "p1", "name": "P1", "root_path": "r", "description": None,
            "owner_user_id": "U-secret", "updatedAt": 1,
        }]

    monkeypatch.setattr("src.routers.ui_sessions.session_service.get_all_projects", _projects)
    app.dependency_overrides[get_verified_identity] = lambda: AgentIdentity.for_role(
        agent_id="Admin", role="admin", is_human=True
    )
    c = TestClient(app, raise_server_exceptions=False)
    resp = c.get("/ui/projects/list")
    _clear()
    assert resp.status_code == 200
    body = resp.json()
    assert body and all("owner_user_id" not in p for p in body)
