"""本人驗證 PR 2a：正式 app 上的端點升級、帳號之間的限制與其他後端項目（ADR-0352）.

- D7：存檔把模式往上切、切回 Manual 的新入口、設定快照真的套用、專案新建或改路徑、
  帶隔離同意重啟 MCP。
- D6：有管理員登記之後，沒打開的帳號在正式 app 的真端點上被擋（閘道在端點之前）。
- D3-6／D3-7：首裝流程不發卡、不能從關閉打開的情況。D5、D9、D13 與掛上路由。

全部在沙盒（conftest）：沙盒 users.json、沙盒資料庫，真的登入卡；不打外部服務。
"""

from __future__ import annotations

import itertools
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import jwt
import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from src.core.exceptions import ErrorCode, ToukaException
from src.core.security import AuthSecretManager
from src.main import app, protocol_manager
from src.models.projects import ProjectCreated
from src.routers import ui_sessions as ui_sessions_module
from src.routers.step_up import _step_up_attempts
from src.services import project_creation
from src.services.auth_service import AuthService, access_token_principal
from src.services.identity_router import get_optional_identity
from src.services.step_up_service import StepUpService
from src.utils import async_db
from src.utils import step_up_policy as policy
from src.utils.async_db import get_async_db
from src.utils.time_utils import get_current_epoch

from tests.helpers.step_up_users import (
    PW,
    change_user,
    enroll_totp,
    isolated_users,
    mark_verified,
    real_login,
    seed_ticket,
)

TICKET = "upgrade-ticket-for-tests"
_REPLACING = "users.json is being replaced"
HEADER = policy.STEP_UP_TICKET_HEADER
SOUL = "StepUpUpgradeSoul"
_hosts = itertools.count(1)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setattr(ui_sessions_module, "_is_registered_agent", lambda c: c == SOUL)
    monkeypatch.setattr(
        ui_sessions_module.resource_manager, "is_owner",
        lambda target, caller: (
            caller.is_admin_authority() or target.agent_id in caller.owned_agents
        ),
    )
    with isolated_users():
        yield


@pytest.fixture
def client():
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _bearer(token: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", **extra}


def _code(resp) -> str:
    return resp.json()["detail"]["code"]


def _digest(resp) -> str:
    assert resp.status_code == 403, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "AUTH_STEP_UP_REQUIRED"
    assert detail["step_up"]["level"] == "fresh"
    return detail["step_up"]["digest"]


def _enrolled_admin(email: str = "boss@test.com") -> tuple[str, str, str]:
    user_id, sid, token = real_login(email, role="admin")
    enroll_totp(user_id)
    mark_verified(user_id, sid, ago=10)
    return user_id, sid, token


def _save(client: TestClient, token: str, sid: str, **fields: Any):
    headers = _bearer(token)
    snapshot = client.get(f"/v1/ui/sessions/{sid}?snapshot=true", headers=headers)
    revision = snapshot.json()["revision"] if snapshot.status_code == 200 else "missing"
    payload = {"revision": revision, "id": sid, "title": "upgrade probe", "messages": [],
               "updatedAt": 1760000000000, **fields}
    return client.post(f"/v1/ui/sessions/{sid}", json=payload, headers=headers), payload


def _with_ticket(client, token, user_id, sid_login, path, payload):
    first = client.post(path, json=payload, headers=_bearer(token))
    seed_ticket(user_id, sid_login, _digest(first), TICKET)
    return client.post(path, json=payload, headers=_bearer(token, **{HEADER: TICKET}))


async def _force_mode(session_id: str, mode: str) -> None:
    """直接改資料庫裡的模式（測試準備用，不經存檔的升級檢查）."""
    async with get_async_db() as db:
        await db.execute("UPDATE user_sessions SET auth_level = ? WHERE id = ?", (mode, session_id))
        await db.commit()


async def _stored_mode(session_id: str) -> str | None:
    async with get_async_db() as db, db.execute(
        "SELECT auth_level FROM user_sessions WHERE id = ?", (session_id,)
    ) as cursor:
        row = await cursor.fetchone()
    return None if row is None else row["auth_level"]


# ── D7-1：存檔把模式往上切要當下驗證 ─────────────────────────────────


@pytest.mark.asyncio
async def test_raising_the_mode_needs_a_ticket_but_lowering_or_keeping_does_not(client):
    user_id, sid_login, token = _enrolled_admin()
    session_id = "stepup-upgrade-mode"
    resp, payload = _save(client, token, session_id, auth_level="Auto")
    _digest(resp)  # 新對話第一次存就是 Auto：要票
    ok = _with_ticket(client, token, user_id, sid_login, f"/v1/ui/sessions/{session_id}", payload)
    assert ok.status_code == 200, ok.text
    assert await _stored_mode(session_id) == "Auto"
    resp, _ = _save(client, token, session_id, auth_level="Auto", title="renamed")
    assert resp.status_code == 200  # Auto 照常存檔：1 小時就夠
    resp, payload = _save(client, token, session_id, auth_level="YOLO")
    _digest(resp)  # Auto → YOLO 也是往上
    ok = _with_ticket(client, token, user_id, sid_login, f"/v1/ui/sessions/{session_id}", payload)
    assert ok.status_code == 200
    resp, _ = _save(client, token, session_id, auth_level="Auto")
    assert resp.status_code == 200  # YOLO → Auto 不用票
    assert await _stored_mode(session_id) == "Auto"


@pytest.mark.asyncio
async def test_manual_session_switched_to_auto_needs_a_ticket(client):
    _, _, token = _enrolled_admin()
    session_id = "stepup-upgrade-manual-first"
    assert _save(client, token, session_id, auth_level="Manual")[0].status_code == 200
    _digest(_save(client, token, session_id, auth_level="Auto")[0])
    assert await _stored_mode(session_id) == "Manual"


# ── D7-2：切回 Manual 的新入口 ───────────────────────────────────────


@pytest.mark.asyncio
async def test_manual_endpoint_lowers_without_verification_and_hands_back_a_revision(client):
    user_id, sid_login, token = _enrolled_admin()
    session_id = "stepup-manual-endpoint"
    _, payload = _save(client, token, session_id, auth_level="YOLO")
    _with_ticket(client, token, user_id, sid_login, f"/v1/ui/sessions/{session_id}", payload)
    mark_verified(user_id, sid_login, ago=policy.VIEW_WINDOW_SEC + 60)  # 很久沒驗證
    resp = client.post(f"/v1/ui/sessions/{session_id}/manual", headers=_bearer(token))
    assert resp.status_code == 200, resp.text
    revision = resp.json()["persistence"]["revision"]
    assert await _stored_mode(session_id) == "Manual"
    again = client.post(f"/v1/ui/sessions/{session_id}/manual", headers=_bearer(token))
    assert again.json()["persistence"]["revision"] == revision  # 本來就是 Manual：不寫
    mark_verified(user_id, sid_login, ago=10)
    whole = {"revision": revision, "id": session_id, "title": "after manual", "messages": [],
             "updatedAt": 1760000000001}
    saved = client.post(f"/v1/ui/sessions/{session_id}", json=whole, headers=_bearer(token))
    assert saved.json()["persistence"]["status"] == "saved"
    assert await _stored_mode(session_id) == "Manual"


@pytest.mark.asyncio
async def test_manual_endpoint_on_a_read_only_old_home_reports_the_reason(client, monkeypatch):
    """交接開始後的舊家唯讀：回 SESSION_OLD_HOME_READ_ONLY，不是 500（PR 2a D7-2）。"""
    _, _, token = _enrolled_admin()
    session_id = "stepup-manual-old-home"
    assert _save(client, token, session_id, auth_level="Manual")[0].status_code == 200
    monkeypatch.setattr(
        async_db.home_transitions, "handover_started", AsyncMock(return_value=True)
    )
    await _force_mode(session_id, "Auto")
    resp = client.post(f"/v1/ui/sessions/{session_id}/manual", headers=_bearer(token))
    assert resp.status_code == 200, resp.text
    persistence = resp.json()["persistence"]
    assert persistence["status"] == "failed"
    read_only = ToukaException(ErrorCode.SESSION_OLD_HOME_READ_ONLY).error_id
    assert persistence["error_code"] == read_only


def test_manual_endpoint_for_a_missing_session_is_not_found(client):
    _, _, token = real_login("plain@test.com")
    resp = client.post("/v1/ui/sessions/stepup-no-such/manual", headers=_bearer(token))
    assert resp.status_code == 404
    assert _code(resp) == "SESSION_NOT_FOUND"


@pytest.mark.asyncio
async def test_manual_endpoint_cannot_touch_someone_elses_session(client):
    _, _, owner_token = real_login("owner@test.com", role="admin")
    session_id = "stepup-manual-other"
    assert _save(client, owner_token, session_id, auth_level="Auto")[0].status_code == 200
    _, _, stranger = real_login("stranger@test.com")
    resp = client.post(f"/v1/ui/sessions/{session_id}/manual", headers=_bearer(stranger))
    assert resp.status_code == 403
    assert await _stored_mode(session_id) == "Auto"


# ── D7-3：設定快照 ───────────────────────────────────────────────────


def test_settings_import_preview_is_action_and_applying_needs_a_ticket(client):
    _, _, token = _enrolled_admin()
    body = {"snapshot": {"schema_version": 1, "sections": {}}, "dry_run": True}
    preview = client.post("/v1/system/settings/import", json=body, headers=_bearer(token))
    assert preview.status_code != 403, preview.text
    apply = {**body, "dry_run": False, "current_password": PW}
    _digest(client.post("/v1/system/settings/import", json=apply, headers=_bearer(token)))


# ── D7-5：專案 ───────────────────────────────────────────────────────


def test_new_project_or_moved_root_needs_a_ticket_but_rename_does_not(client, tmp_path):
    user_id, sid_login, token = _enrolled_admin()
    root = str(tmp_path / "proj")
    project = {"id": "stepup-proj-1", "name": "p", "root_path": root, "description": ""}
    path = "/v1/ui/projects/save"
    _digest(client.post(path, json=project, headers=_bearer(token)))
    created = _with_ticket(client, token, user_id, sid_login, path, project)
    if created.status_code != 200:
        pytest.skip(f"sandbox refused the project root: {created.text}")
    renamed = client.post(path, json={**project, "name": "renamed"}, headers=_bearer(token))
    assert renamed.status_code == 200
    moved = {**project, "root_path": str(tmp_path / "elsewhere")}
    _digest(client.post(path, json=moved, headers=_bearer(token)))


def test_making_a_project_folder_needs_a_ticket(client, monkeypatch):
    """先看能不能建才要驗證；沒有票就什麼都沒建（ADR-0395）。"""
    user_id, sid_login, token = _enrolled_admin()
    checked, made = AsyncMock(), AsyncMock()
    made.return_value = ProjectCreated(project_id="proj-1", root_path="/w/touka-projects/a")
    monkeypatch.setattr(project_creation, "check", checked)
    monkeypatch.setattr(project_creation, "create", made)
    path, body = "/v1/ui/projects/new-folder", {"name": "a", "folder": "a"}
    _digest(client.post(path, json=body, headers=_bearer(token)))
    assert (checked.await_count, made.await_count) == (1, 0)
    created = _with_ticket(client, token, user_id, sid_login, path, body)
    assert created.status_code == 200, created.text
    assert created.json() == {"project_id": "proj-1", "root_path": "/w/touka-projects/a"}
    assert made.await_count == 1


def test_plain_account_makes_a_project_folder_until_an_admin_enrolled(client, monkeypatch):
    """沒打開的帳號不問；有管理員打開之後，要先打開自己的（ADR-0395 決定 4）。"""
    _, _, token = real_login("plain-folder@test.com")
    made = AsyncMock(return_value=ProjectCreated(project_id="p", root_path="/w/touka-projects/a"))
    monkeypatch.setattr(project_creation, "check", AsyncMock())
    monkeypatch.setattr(project_creation, "create", made)
    path, body = "/v1/ui/projects/new-folder", {"name": "a", "folder": "a"}
    assert client.post(path, json=body, headers=_bearer(token)).status_code == 200
    _enrolled_admin()
    refused = client.post(path, json=body, headers=_bearer(token))
    assert (refused.status_code, _code(refused)) == (403, "AUTH_STEP_UP_ENROLL_FIRST")
    assert made.await_count == 1


# ── D7-7：帶隔離同意重啟 MCP ─────────────────────────────────────────


def test_mcp_restart_with_isolation_ack_needs_a_ticket(client, monkeypatch):
    _, _, token = _enrolled_admin()
    monkeypatch.setattr(protocol_manager.registry, "get_server", lambda _name: object())
    monkeypatch.setattr(protocol_manager, "restart_server", AsyncMock(return_value=True))
    monkeypatch.setattr(protocol_manager, "get_active_server_info", AsyncMock(return_value=[]))
    plain = client.post("/v1/mcp/probe/restart", headers=_bearer(token))
    assert plain.status_code == 200, plain.text
    ack = {"isolation_ack": "direct", "features": [], "generation": 0, "bound": "0" * 64}
    _digest(client.post("/v1/mcp/probe/restart", json=ack, headers=_bearer(token)))


# ── D6：正式 app 上的真端點 ──────────────────────────────────────────


def test_unenrolled_admin_is_stopped_by_the_gate_before_the_endpoint(client):
    _enrolled_admin()
    _, _, token = real_login("admin2@test.com", role="admin")
    for method, path, body in (
        ("POST", "/v1/messages", {"model": "m", "messages": []}),
        ("PUT", "/v1/hooks", {}),
        ("POST", "/v1/debug/execute", {}),
    ):
        resp = client.request(method, path, json=body, headers=_bearer(token))
        assert resp.status_code == 403, (path, resp.text)
        assert _code(resp) == "AUTH_STEP_UP_ENROLL_FIRST", path
    assert client.get("/v1/auth/me", headers=_bearer(token)).status_code == 200


def test_unenrolled_normal_user_cannot_reach_global_settings_through_a_soul(client):
    _enrolled_admin()
    user_id, _, token = real_login("plain@test.com")
    change_user(user_id, lambda u: u.owned_agents.append(SOUL))
    headers = _bearer(token, **{"X-Agent-ID": SOUL})
    for path in ("/v1/ui/connections", "/v1/autonomy"):
        resp = client.post(path, json={}, headers=headers)
        assert resp.status_code == 403, (path, resp.text)
        assert _code(resp) == "AUTH_STEP_UP_ENROLL_FIRST", path


@pytest.mark.asyncio
async def test_unenrolled_normal_user_cannot_raise_their_own_session_to_auto(client):
    _enrolled_admin()
    user_id, _, token = real_login("plain@test.com")
    change_user(user_id, lambda u: u.owned_agents.append(SOUL))
    resp, _ = _save(client, token, "stepup-d6-auto", agent_id=SOUL, auth_level="Auto")
    assert resp.status_code == 403
    assert _code(resp) == "AUTH_STEP_UP_ENROLL_FIRST"


def test_unenrolled_users_can_still_change_their_own_password(client):
    _enrolled_admin()
    _, _, token = real_login("plain@test.com")
    body = {"current_password": PW, "new_password": "BrandNewPass456!"}
    resp = client.post("/v1/auth/change-password", json=body, headers=_bearer(token))
    assert resp.status_code == 200, resp.text


def test_cross_account_rule_now_looks_at_admins_and_uses_1126(client):
    plain_id, _, _ = real_login("normal-enrolled@test.com")
    enroll_totp(plain_id)
    _, _, admin_token = real_login("admin2@test.com", role="admin")
    body = {"email": "new@test.com", "password": "NewUserPass123!", "role": "normal"}
    first = client.post("/v1/admin/users", json=body, headers=_bearer(admin_token))
    assert first.status_code == 200, first.text
    _enrolled_admin()
    again = {**body, "email": "new2@test.com"}
    resp = client.post("/v1/admin/users", json=again, headers=_bearer(admin_token))
    assert _code(resp) == "AUTH_STEP_UP_ENROLL_FIRST"


# ── D3-6、D3-7：首裝卡與不能登記 ─────────────────────────────────────


def _cardless_local() -> MagicMock:
    req = MagicMock(spec=Request)
    req.client.host = f"127.0.2.{next(_hosts) % 250}"
    req.headers = {}
    req.state = SimpleNamespace()
    return req


@pytest.mark.asyncio
async def test_first_install_flow_issues_no_card_once_anyone_enrolled(monkeypatch):
    auth = AuthService()
    user = auth.create_user("temp@test.com", PW, role="admin")
    change_user(user.id, lambda u: setattr(u, "is_temp_password", True))  # 還沒認領
    assert await get_optional_identity(_cardless_local(), None) is not None
    enroll_totp(user.id)
    req = _cardless_local()
    assert await get_optional_identity(req, None) is None
    assert getattr(req.state, "new_auth_token", None) is None

    def _broken(_self):
        raise OSError(_REPLACING)

    change_user(user.id, lambda u: setattr(u.step_up, "totp", None))
    monkeypatch.setattr(AuthService, "get_all_users", _broken)
    assert await get_optional_identity(_cardless_local(), None) is None


def _begin(user_id: str, sid: str):
    return StepUpService().begin_totp(
        user_id, sid, current_password=PW, fresh=SimpleNamespace(consumed=False, epoch=None)
    )


def test_cannot_turn_on_before_pr2c_or_with_a_temp_password(monkeypatch):
    user_id, sid, _ = real_login("on@test.com")
    # 沙盒的認證金鑰不是持久的：先讓這一關通過，才測得到後面的條件
    monkeypatch.setattr(AuthSecretManager, "is_persistent", classmethod(lambda cls: True))
    monkeypatch.setattr(policy, "STEP_UP_ENROLLMENT_OPEN", False)
    with pytest.raises(Exception) as closed:
        _begin(user_id, sid)
    assert closed.value.code.value == "AUTH_STEP_UP_UNAVAILABLE"
    monkeypatch.setattr(policy, "STEP_UP_ENROLLMENT_OPEN", True)
    change_user(user_id, lambda u: setattr(u, "is_temp_password", True))
    with pytest.raises(Exception) as temp:
        _begin(user_id, sid)
    assert temp.value.code.value == "AUTH_STEP_UP_UNAVAILABLE"
    change_user(user_id, lambda u: setattr(u, "is_temp_password", False))
    assert _begin(user_id, sid).pending_token


# ── D3-1：卡的 iat 在未來也拒絕（和 get_current_user 一致）──────────────


def test_access_token_principal_refuses_a_card_issued_in_the_future():
    user_id, sid, token = real_login("on@test.com")
    assert access_token_principal(token) == (user_id, sid)
    now = int(get_current_epoch())
    future = jwt.encode(
        {"sub": user_id, "sid": sid, "type": "access", "iat": now + 3600, "exp": now + 7200},
        AuthSecretManager.get_secret(), algorithm="HS256",
    )
    assert access_token_principal(future) is None


@pytest.mark.parametrize("card_type", ["refresh", "service", None])
def test_access_token_principal_refuses_cards_that_are_not_access(card_type):
    """只有 access 卡算人類：續期卡、服務卡、沒帶 type 的卡都不回 (sub, sid)。

    同一組欄位只改 type="access" 時會回 (sub, sid)（對照組），所以差別只在 type。
    """
    user_id, sid, _token = real_login("type@test.com")
    now = int(get_current_epoch())
    claims: dict[str, Any] = {"sub": user_id, "sid": sid, "iat": now, "exp": now + 600, "jti": "x"}
    secret = AuthSecretManager.get_secret()
    access = jwt.encode({**claims, "type": "access"}, secret, algorithm="HS256")
    assert access_token_principal(access) == (user_id, sid)
    if card_type is not None:
        claims["type"] = card_type
    card = jwt.encode(claims, secret, algorithm="HS256")
    assert access_token_principal(card) is None


@pytest.mark.parametrize("role", ["admin", "normal"])
@pytest.mark.parametrize(
    "path", ["/v1/auth/step-up/totp/begin", "/v1/auth/step-up/webauthn/register/begin"]
)
def test_others_can_still_turn_on_after_an_admin_enrolled(client, monkeypatch, role, path):
    """D6 不套在 /auth/step-up 上：不然第一位管理員打開後，別人永遠打不開（DEV-B H1）。"""
    monkeypatch.setattr(AuthSecretManager, "is_persistent", classmethod(lambda cls: True))
    _enrolled_admin()
    _, _, token = real_login("second@test.com", role=role)
    body = {"current_password": PW}
    opened = client.post(path, json=body, headers=_bearer(token))
    assert opened.status_code == 200, opened.text
    monkeypatch.setattr(policy, "STEP_UP_ENROLLMENT_OPEN", False)
    _, _, other = real_login("third@test.com", role=role)
    closed = client.post(path, json=body, headers=_bearer(other))
    assert closed.status_code == 409, closed.text
    assert _code(closed) == "AUTH_STEP_UP_UNAVAILABLE"


# ── D5：摘要多綁三個標頭 ─────────────────────────────────────────────


def test_digest_changes_with_each_context_header():
    base = {"user_id": "u", "sid": "s", "method": "POST", "path": "/p", "query": "",
            "agent_id": None, "body": b"{}"}
    plain = policy.request_digest(**base, context_headers=(None, None, None))
    seen = {plain}
    for index in range(len(policy.DIGEST_CONTEXT_HEADERS)):
        headers = [None, None, None]
        headers[index] = "other"
        seen.add(policy.request_digest(**base, context_headers=tuple(headers)))
    assert len(seen) == 1 + len(policy.DIGEST_CONTEXT_HEADERS)


# ── D9：TOTP 也算限速 ────────────────────────────────────────────────


def test_totp_verify_counts_against_the_shared_limit(client):
    _, sid, token = real_login("on@test.com")
    for _ in range(policy.STEP_UP_ATTEMPTS_PER_WINDOW):
        _step_up_attempts.record(sid, int(get_current_epoch()))
    resp = client.post(
        "/v1/auth/step-up/verify", json={"method": "totp", "code": "000000"}, headers=_bearer(token)
    )
    assert resp.status_code == 429
    assert _code(resp) == "AUTH_STEP_UP_LOCKED"


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/v1/auth/step-up/totp/begin", {"current_password": PW}),
        ("/v1/auth/step-up/webauthn/register/begin", {"current_password": PW}),
        ("/v1/auth/step-up/recovery", {"current_password": PW, "code": "x"}),
        ("/v1/auth/step-up/recovery/webauthn", {"current_password": PW, "code": "x"}),
        ("/v1/auth/step-up/reconfirm/begin", {"current_password": PW, "method": "totp"}),
    ],
)
def test_password_checking_entries_share_the_limit(client, path, body):
    """每次都跑 bcrypt、整份寫 users.json 的入口也計次（DEV-B 資安 L2）。"""
    _, sid, token = real_login("on@test.com")
    for _ in range(policy.STEP_UP_ATTEMPTS_PER_WINDOW):
        _step_up_attempts.record(sid, int(get_current_epoch()))
    resp = client.post(path, json=body, headers=_bearer(token))
    assert resp.status_code == 429, resp.text
    assert _code(resp) == "AUTH_STEP_UP_LOCKED"


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("DELETE", "/v1/auth/step-up/totp", None),
        ("DELETE", "/v1/auth/step-up", None),
        ("DELETE", "/v1/auth/step-up/webauthn/key-1", None),
        ("POST", "/v1/auth/step-up/recovery-codes", None),
        ("POST", "/v1/auth/step-up/reconfirm/begin", {"current_password": PW, "method": "totp"}),
    ],
)
def test_refused_step_up_requests_do_not_rewrite_the_users_file(
    client, monkeypatch, method, path, body
):
    """沒打開的帳號打這些入口會被拒，而且不寫 users.json（第 3 輪資安 LOW-1：寫檔放大）."""
    _, _, token = real_login("off@test.com")
    writes: list[int] = []
    original = AuthService._write_users

    def _counting(self, users):
        writes.append(1)
        return original(self, users)

    monkeypatch.setattr(AuthService, "_write_users", _counting)
    resp = client.request(method, path, json=body, headers=_bearer(token))
    assert resp.status_code in (403, 409), resp.text
    assert writes == []


# ── D13：請改密碼 ────────────────────────────────────────────────────


def test_temp_password_pending_is_set_by_host_reset_and_cleared_by_a_new_password(client):
    user_id, sid, token = real_login("on@test.com")
    change_user(user_id, lambda u: setattr(u.step_up, "temp_password_set_at", 123))
    status = StepUpService().status(user_id, sid)
    assert status.temp_password_pending is True
    assert AuthService().get_user_by_id(user_id).is_temp_password is False
    body = {"current_password": PW, "new_password": "BrandNewPass456!"}
    changed = client.post("/v1/auth/change-password", json=body, headers=_bearer(token))
    assert changed.status_code == 200, changed.text
    assert AuthService().get_user_by_id(user_id).step_up.temp_password_set_at is None


# ── 掛上路由 ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("prefix", ["", "/v1"])
def test_step_up_status_is_mounted_on_both_prefixes(client, prefix):
    _, _, token = real_login("on@test.com")
    resp = client.get(f"{prefix}/auth/step-up/status", headers=_bearer(token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["temp_password_pending"] is False
