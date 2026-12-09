"""帳號之間的規則（ADR-0352）：登記了本人驗證的使用者，只有同樣登記了的人類能改。

另外：有任何人登記了，還原、換認證金鑰、寫 .env 的管理員自己也要登記。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from src.core.exceptions import ToukaException
from src.core.security import AuthSecretManager
from src.main import app
from src.models.identity import AgentIdentity
from src.models.step_up import TotpCredential
from src.routers.admin import require_admin
from src.routers.config import _require_config_role
from src.services.auth_service import AuthService
from src.services.user_service import UserService
from src.utils import step_up_policy as policy
from src.utils.time_utils import get_current_epoch

from tests.helpers.step_up_users import isolated_users

PW = "CrossAccountPass123!"
DENIED = "AUTH_PERMISSION_DENIED"


@pytest.fixture(autouse=True)
def _clean():
    with isolated_users():
        yield
    app.dependency_overrides.clear()


def _user(email: str, *, role: str = "normal", enrolled: bool = False):
    auth = AuthService()
    user = auth.create_user(email, PW, role=role)
    if enrolled:
        now = int(get_current_epoch())

        def _mutate(users):
            target = next(u for u in users if u.id == user.id)
            target.step_up.totp = TotpCredential(
                secret_sealed=policy.seal_secret(AuthSecretManager.get_secret(), user.id, "S" * 32),
                created_at=now,
            )

        auth._atomic_users_write(_mutate)
    token = auth.authenticate_user(email, PW)["access_token"]
    return user, {"Authorization": f"Bearer {token}"}


def _as_admin(admin_user, gate=require_admin):
    app.dependency_overrides[gate] = lambda: AgentIdentity.for_role(
        agent_id=admin_user.id, role="admin", is_human=True
    )


@pytest.fixture
def client():
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


# ── 服務層（同一次原子寫入裡判斷） ───────────────────────────────────


def test_unenrolled_admin_cannot_update_or_delete_an_enrolled_user():
    admin, _ = _user("admin@test.com", role="admin")
    target, _ = _user("t@test.com", enrolled=True)
    svc = UserService()
    for call in (
        lambda: svc.admin_update_user(target.id, {"status": "suspended"}, actor_id=admin.id),
        lambda: svc.delete_user(target.id, actor_id=admin.id),
    ):
        with pytest.raises(ToukaException) as exc:
            call()
        assert exc.value.code.value == DENIED
    assert AuthService().get_user_by_id(target.id).status == "active"


def test_enrolled_admin_can_manage_an_enrolled_user():
    admin, _ = _user("admin@test.com", role="admin", enrolled=True)
    target, _ = _user("t@test.com", enrolled=True)
    updated = UserService().admin_update_user(target.id, {"bio": "x"}, actor_id=admin.id)
    assert updated.bio == "x"
    UserService().delete_user(target.id, actor_id=admin.id)
    assert AuthService().get_user_by_id(target.id) is None


def test_unknown_or_missing_actor_is_refused_for_enrolled_targets():
    target, _ = _user("t@test.com", enrolled=True)
    for actor in (None, "no-such-user"):
        with pytest.raises(ToukaException):
            UserService().admin_update_user(target.id, {"bio": "x"}, actor_id=actor)


def test_targets_without_step_up_are_managed_as_before():
    target, _ = _user("t@test.com")
    assert UserService().admin_update_user(target.id, {"bio": "x"}, actor_id=None).bio == "x"


# ── 端點 ─────────────────────────────────────────────────────────────


def test_admin_endpoints_resolve_the_acting_human_from_the_bearer(client):
    admin, admin_headers = _user("admin@test.com", role="admin")
    target, _ = _user("t@test.com", enrolled=True)
    _as_admin(admin)
    resp = client.patch(f"/admin/users/{target.id}", json={"bio": "x"}, headers=admin_headers)
    assert resp.status_code == 403 and resp.json()["detail"]["code"] == DENIED
    resp = client.delete(f"/admin/users/{target.id}", headers=admin_headers)
    assert resp.status_code == 403 and resp.json()["detail"]["code"] == DENIED


def test_admin_impersonating_a_soul_is_still_judged_as_themselves(client):
    admin, admin_headers = _user("admin@test.com", role="admin", enrolled=True)
    target, _ = _user("t@test.com", enrolled=True)
    app.dependency_overrides[require_admin] = lambda: AgentIdentity(
        agent_id="SoulX", human_role="admin", is_human=False
    )
    resp = client.patch(f"/admin/users/{target.id}", json={"bio": "ok"}, headers=admin_headers)
    assert resp.status_code == 200 and resp.json()["bio"] == "ok"


def test_restore_needs_an_enrolled_admin_once_anyone_is_enrolled(client):
    _, admin_headers = _user("admin@test.com", role="admin")
    _user("t@test.com", enrolled=True)
    resp = client.post(
        "/system/restore/run",
        json={"filename": "x.zip", "current_password": PW},
        headers=admin_headers,
    )
    assert resp.status_code == 403 and resp.json()["detail"]["code"] == DENIED


def test_changing_the_auth_secret_needs_an_enrolled_admin(client):
    admin, admin_headers = _user("admin@test.com", role="admin")
    _user("t@test.com", enrolled=True)
    _as_admin(admin)
    resp = client.post("/admin/setup/apply", json={"auth_secret": "z" * 64}, headers=admin_headers)
    assert resp.status_code == 403 and resp.json()["detail"]["code"] == DENIED


def test_writing_the_env_file_needs_an_enrolled_admin(client):
    admin, admin_headers = _user("admin@test.com", role="admin")
    _user("t@test.com", enrolled=True)
    _as_admin(admin, gate=_require_config_role)
    resp = client.post("/config/env", json={"settings": {"SOME_KEY": "v"}}, headers=admin_headers)
    assert resp.status_code == 403 and resp.json()["detail"]["code"] == DENIED
