"""帳號之間的規則（ADR-0352 決定 9；PR 2a 第 27 點起看管理員）：有管理員登記了本人驗證，
影響別人或所有人的管理動作，執行的人類自己也要登記（拒絕用 1126）。

管理員對使用者的寫入（建立、修改、刪除）、還原、下載備份、換認證金鑰、寫 .env 都算。
沒有人登記時照舊。
"""

from __future__ import annotations

import jwt
import pytest
from fastapi.testclient import TestClient
from src.core.exceptions import ToukaException
from src.core.security import AuthSecretManager
from src.main import app
from src.models.identity import AgentIdentity
from src.models.step_up import TotpCredential, WebAuthnCredential
from src.routers.admin import require_admin
from src.routers.config import _require_config_role
from src.services import embedding_service
from src.services.auth_service import AuthService
from src.services.authorization_gateway import step_up_gate
from src.services.step_up_service import check_global_change
from src.services.user_service import UserService
from src.utils import step_up_policy as policy
from src.utils.time_utils import get_current_epoch

from tests.helpers.step_up_users import isolated_users, seed_ticket

PW = "CrossAccountPass123!"
DENIED = "AUTH_STEP_UP_ENROLL_FIRST"
TICKET = "cross-account-ticket"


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
    return AuthService().get_user_by_id(user.id), {"Authorization": f"Bearer {token}"}


def _as_admin(admin_user, gate=require_admin):
    app.dependency_overrides[gate] = lambda: AgentIdentity.for_role(
        agent_id=admin_user.id, role="admin", is_human=True
    )


def _fresh(client: TestClient, method: str, url: str, user, headers: dict, **kwargs):
    """打開了的人打 ``FRESH`` 路由（PR 2a）：先拿 403 的摘要、留一張對得上的票，再帶票重送."""
    first = client.request(method, url, headers=headers, **kwargs)
    detail = first.json().get("detail") if first.status_code == 403 else None
    if not isinstance(detail, dict) or detail.get("code") != "AUTH_STEP_UP_REQUIRED":
        return first
    token = headers["Authorization"].removeprefix("Bearer ")
    sid = jwt.decode(token, AuthSecretManager.get_secret(), algorithms=["HS256"])["sid"]
    seed_ticket(user.id, sid, detail["step_up"]["digest"], TICKET)
    return client.request(
        method, url, headers={**headers, policy.STEP_UP_TICKET_HEADER: TICKET}, **kwargs
    )


def _code(exc_info) -> str:
    return exc_info.value.code.value


@pytest.fixture(params=["gate", "endpoint_only"])
def client(request):
    """兩道都要擋：驗證閘（第一道）拿掉時，端點裡的 ``check_global_change``（第二道）照樣擋.

    PR 2a DEV-B：閘道先回 1126，原本端點的那一道就沒有測試走得到。
    """
    if request.param == "endpoint_only":
        app.dependency_overrides[step_up_gate] = lambda: None
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


# ── check_global_change ─────────────────────────────────────────────


def test_global_change_passes_while_nobody_is_enrolled():
    plain, _ = _user("p@test.com")
    check_global_change(AuthService().get_all_users(), None)
    check_global_change(AuthService().get_all_users(), plain.id)


def test_global_change_needs_an_enrolled_actor_once_anyone_is_enrolled():
    plain, _ = _user("p@test.com")
    enrolled, _ = _user("e@test.com", role="admin", enrolled=True)
    users = AuthService().get_all_users()
    check_global_change(users, enrolled.id)
    for actor in (plain.id, None, "no-such-user"):
        with pytest.raises(ToukaException) as exc:
            check_global_change(users, actor)
        assert _code(exc) == DENIED


def test_an_enrolled_normal_user_alone_does_not_trigger_the_rule():
    """公開註冊的一般帳號登記不能讓所有沒登記的管理員被擋（PR 2a，第 203 項甲）。"""
    admin, _ = _user("admin@test.com", role="admin")
    _user("e@test.com", enrolled=True)
    check_global_change(AuthService().get_all_users(), admin.id)


def _give_only_a_key(user_id: str, *, waiting: bool) -> None:
    def _mutate(users):
        target = next(u for u in users if u.id == user_id)
        target.step_up.webauthn = [
            WebAuthnCredential(
                credential_id="AAAA", public_key="BBBB", sign_count=0, created_at=1,
                name="key", needs_reconfirm=waiting,
            )
        ]

    AuthService()._atomic_users_write(_mutate)


@pytest.mark.parametrize("waiting", [False, True])
def test_a_passkey_only_or_waiting_only_account_counts_as_enrolled(waiting):
    """只有通行密鑰、或只剩還原後待確認的方式，仍算已登記（不會因為還原而放行，PR 1b）。"""
    plain, _ = _user("p@test.com")
    keyed, _ = _user("k@test.com", role="admin")
    _give_only_a_key(keyed.id, waiting=waiting)
    users = AuthService().get_all_users()
    check_global_change(users, keyed.id)
    with pytest.raises(ToukaException) as exc:
        check_global_change(users, plain.id)
    assert _code(exc) == DENIED


# ── 服務層（同一次原子寫入裡判斷） ───────────────────────────────────


def test_unenrolled_admin_cannot_write_any_user_once_anyone_is_enrolled():
    """不只登記了的目標：建立、升權、改沒登記的人的密碼也不行（否則能做出一個自己登記的管理員）。"""
    admin, _ = _user("admin@test.com", role="admin")
    plain, _ = _user("p@test.com")
    enrolled, _ = _user("e@test.com", role="admin", enrolled=True)
    svc = UserService()
    for call in (
        lambda: svc.create_user("new@test.com", PW, role="admin", actor_id=admin.id),
        lambda: svc.admin_update_user(plain.id, {"role": "admin"}, actor_id=admin.id),
        lambda: svc.admin_update_user(plain.id, {"password": "OtherPass123!"}, actor_id=admin.id),
        lambda: svc.admin_update_user(enrolled.id, {"status": "suspended"}, actor_id=admin.id),
        lambda: svc.delete_user(plain.id, actor_id=admin.id),
        lambda: svc.delete_user(enrolled.id, actor_id=admin.id),
    ):
        with pytest.raises(ToukaException) as exc:
            call()
        assert _code(exc) == DENIED
    after = {u.id: u for u in AuthService().get_all_users()}
    assert len(after) == 3
    assert after[plain.id].role == "normal"
    assert after[plain.id].hashed_password == plain.hashed_password
    assert after[enrolled.id].status == "active"


def test_enrolled_admin_can_manage_users():
    admin, _ = _user("admin@test.com", role="admin", enrolled=True)
    target, _ = _user("t@test.com", enrolled=True)
    svc = UserService()
    created = svc.create_user("new@test.com", PW, actor_id=admin.id)
    assert svc.admin_update_user(target.id, {"bio": "x"}, actor_id=admin.id).bio == "x"
    svc.delete_user(target.id, actor_id=admin.id)
    svc.delete_user(created.id, actor_id=admin.id)
    assert {u.id for u in AuthService().get_all_users()} == {admin.id}


def test_unknown_or_missing_actor_is_refused_once_anyone_is_enrolled():
    plain, _ = _user("p@test.com")
    _user("e@test.com", role="admin", enrolled=True)
    svc = UserService()
    for actor in (None, "no-such-user"):
        for call in (
            lambda a=actor: svc.create_user("new@test.com", PW, actor_id=a),
            lambda a=actor: svc.admin_update_user(plain.id, {"bio": "x"}, actor_id=a),
            lambda a=actor: svc.delete_user(plain.id, actor_id=a),
        ):
            with pytest.raises(ToukaException) as exc:
                call()
            assert _code(exc) == DENIED


def test_users_are_managed_as_before_while_nobody_is_enrolled():
    target, _ = _user("t@test.com")
    svc = UserService()
    created = svc.create_user("new@test.com", PW, actor_id=None)
    assert svc.admin_update_user(target.id, {"bio": "x"}, actor_id=None).bio == "x"
    svc.delete_user(created.id, actor_id=None)
    assert AuthService().get_user_by_id(created.id) is None


# ── 端點 ─────────────────────────────────────────────────────────────


def test_admin_endpoints_resolve_the_acting_human_from_the_bearer(client):
    admin, admin_headers = _user("admin@test.com", role="admin")
    target, _ = _user("t@test.com", role="admin", enrolled=True)
    _as_admin(admin)
    resp = client.post(
        "/admin/users", json={"email": "new@test.com", "password": PW}, headers=admin_headers
    )
    assert resp.status_code == 403 and resp.json()["detail"]["code"] == DENIED
    resp = client.patch(f"/admin/users/{target.id}", json={"bio": "x"}, headers=admin_headers)
    assert resp.status_code == 403 and resp.json()["detail"]["code"] == DENIED
    resp = client.delete(f"/admin/users/{target.id}", headers=admin_headers)
    assert resp.status_code == 403 and resp.json()["detail"]["code"] == DENIED
    assert AuthService().get_user_by_email("new@test.com") is None


def test_enrolled_admin_creates_users_through_the_endpoint(client):
    admin, admin_headers = _user("admin@test.com", role="admin", enrolled=True)
    _as_admin(admin)
    resp = _fresh(
        client, "POST", "/admin/users", admin, admin_headers,
        json={"email": "new@test.com", "password": PW},
    )
    assert resp.status_code == 200 and resp.json()["email"] == "new@test.com"


def test_admin_impersonating_a_soul_is_still_judged_as_themselves(client):
    admin, admin_headers = _user("admin@test.com", role="admin", enrolled=True)
    target, _ = _user("t@test.com", enrolled=True)
    app.dependency_overrides[require_admin] = lambda: AgentIdentity(
        agent_id="SoulX", human_role="admin", is_human=False
    )
    resp = _fresh(
        client, "PATCH", f"/admin/users/{target.id}", admin, admin_headers, json={"bio": "ok"}
    )
    assert resp.status_code == 200 and resp.json()["bio"] == "ok"


def test_restore_needs_an_enrolled_admin_once_anyone_is_enrolled(client):
    _, admin_headers = _user("admin@test.com", role="admin")
    _user("t@test.com", role="admin", enrolled=True)
    resp = client.post(
        "/system/restore/run",
        json={"filename": "x.zip", "current_password": PW},
        headers=admin_headers,
    )
    assert resp.status_code == 403 and resp.json()["detail"]["code"] == DENIED


def test_enrolled_admin_gets_past_the_restore_check(client):
    admin, admin_headers = _user("admin@test.com", role="admin", enrolled=True)
    resp = _fresh(
        client, "POST", "/system/restore/run", admin, admin_headers,
        json={"filename": "x.zip", "current_password": PW},
    )
    assert resp.json()["detail"]["code"] == "SYSTEM_BACKUP_NOT_FOUND"


def test_downloading_a_backup_needs_an_enrolled_admin(client):
    """備份裡有認證金鑰與 users.json：拿到就能偽造登入卡、解開別人的驗證碼 App。"""
    _, admin_headers = _user("admin@test.com", role="admin")
    _user("t@test.com", role="admin", enrolled=True)
    resp = client.post(
        "/system/backups/x.zip/download",
        json={"passphrase": "p" * 16, "current_password": PW},
        headers=admin_headers,
    )
    assert resp.status_code == 403 and resp.json()["detail"]["code"] == DENIED


def test_enrolled_admin_gets_past_the_download_check(client):
    admin, admin_headers = _user("admin@test.com", role="admin", enrolled=True)
    resp = _fresh(
        client, "POST", "/system/backups/x.zip/download", admin, admin_headers,
        json={"passphrase": "p" * 16, "current_password": PW},
    )
    assert resp.json()["detail"]["code"] == "SYSTEM_BACKUP_NOT_FOUND"


@pytest.mark.parametrize(
    "body",
    [{"auth_secret": "z" * 64}, {"dispatch_token": "tok-123"}, {"embedding_model": "m"}],
)
def test_any_setup_write_needs_an_enrolled_admin(client, body):
    """setup 每個欄位都寫進 .env；只看 auth_secret 擋不住夾帶別的設定。"""
    admin, admin_headers = _user("admin@test.com", role="admin")
    _user("t@test.com", role="admin", enrolled=True)
    _as_admin(admin)
    resp = client.post("/admin/setup/apply", json=body, headers=admin_headers)
    assert resp.status_code == 403 and resp.json()["detail"]["code"] == DENIED


def test_switching_the_embedding_model_needs_an_enrolled_admin(client, monkeypatch):
    """換嵌入模型寫 .env、換掉所有人的記憶模型；檢查在碰記憶之前。"""
    called: list[str] = []
    monkeypatch.setattr(
        embedding_service, "switch_model",
        lambda m, **_k: called.append(m) or {"status": "confirmation_required"},
    )
    admin, admin_headers = _user("admin@test.com", role="admin")
    _user("t@test.com", role="admin", enrolled=True)
    _as_admin(admin)
    body = {"model": "intfloat/multilingual-e5-base", "force": True}
    resp = client.post("/admin/setup/embedding/switch", json=body, headers=admin_headers)
    assert resp.status_code == 403 and resp.json()["detail"]["code"] == DENIED
    assert called == []


def test_enrolled_admin_gets_past_the_embedding_switch_check(client, monkeypatch):
    called: list[str] = []
    monkeypatch.setattr(
        embedding_service, "switch_model",
        lambda m, **_k: called.append(m) or {"status": "confirmation_required"},
    )
    admin, admin_headers = _user("admin@test.com", role="admin", enrolled=True)
    _as_admin(admin)
    body = {"model": "intfloat/multilingual-e5-base"}
    resp = _fresh(client, "POST", "/admin/setup/embedding/switch", admin, admin_headers, json=body)
    assert resp.status_code == 200 and called == ["intfloat/multilingual-e5-base"]


def test_writing_the_env_file_needs_an_enrolled_admin(client):
    admin, admin_headers = _user("admin@test.com", role="admin")
    _user("t@test.com", role="admin", enrolled=True)
    _as_admin(admin, gate=_require_config_role)
    body = {"settings": {"TAVILY_API_KEY": "v"}}
    resp = client.post("/config/env", json=body, headers=admin_headers)
    assert resp.status_code == 403 and resp.json()["detail"]["code"] == DENIED
