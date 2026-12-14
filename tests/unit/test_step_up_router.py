"""本人驗證的端點 ``/auth/step-up/*``（ADR-0352）。

1a 不把這個 router 掛進正式 app（PR 2 才掛），所以這裡用測試 app 掛它。登入卡用真的時鐘，
本人驗證服務的時鐘往前推，好讓下一組 TOTP 碼可以用。
"""

from __future__ import annotations

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from src.core.security import AuthSecretManager
from src.main import CORE_ROUTERS
from src.main import app as real_app
from src.routers import step_up as step_up_router
from src.services import step_up_core
from src.services import step_up_service as step_module
from src.services.auth_service import AuthService
from src.utils import step_up_policy as policy
from src.utils.time_utils import get_current_epoch
from src.utils.totp import totp_code
from src.utils.ui_origin import UI_ORIGIN_POLICY

from tests.helpers.soft_authenticator import SoftAuthenticator, challenge_of
from tests.helpers.step_up_users import isolated_users

PW = "RouterStepPass123!"
HEADER = policy.STEP_UP_TICKET_HEADER
BAD_ORIGIN = {"Origin": "https://evil.example"}

app = FastAPI()
app.include_router(step_up_router.router)


class Clock:
    def __init__(self) -> None:
        self.now = int(get_current_epoch())

    def __call__(self) -> float:
        return float(self.now)

    def code(self, secret: str) -> str:
        """推到下一個時間步，回傳那一步的碼。"""
        self.now += policy.TOTP_PERIOD_SEC
        return totp_code(secret, self.now // policy.TOTP_PERIOD_SEC)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    # 別的測試模擬還原成功時行程不會真的重啟，「還原中」的旗標會留著
    with isolated_users():
        monkeypatch.setattr(AuthSecretManager, "is_persistent", classmethod(lambda cls: True))
        step_module.clear_restore_running()
        yield
        step_module.clear_restore_running()


@pytest.fixture
def clock(monkeypatch) -> Clock:
    c = Clock()
    monkeypatch.setattr(step_up_core, "get_current_epoch", c)
    return c


@pytest.fixture
def client():
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _login(email: str = "owner@test.com") -> dict[str, str]:
    auth = AuthService()
    auth.create_user(email, PW)
    token = auth.authenticate_user(email, PW)["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _enroll(client, clock, headers) -> tuple[str, list[str]]:
    start = client.post("/auth/step-up/totp/begin", json={"current_password": PW}, headers=headers)
    assert start.status_code == 200
    body = start.json()
    done = client.post(
        "/auth/step-up/totp/confirm",
        json={"pending_token": body["pending_token"], "code": clock.code(body["secret_base32"])},
        headers=headers,
    )
    assert done.status_code == 200
    return body["secret_base32"], done.json()["recovery_codes"]


def _fresh(client, clock, secret, headers, method, url, **kwargs):
    """先打一次拿摘要，驗證換票，再帶票重送。"""
    first = client.request(method, url, headers=headers, **kwargs)
    assert first.status_code == 403
    digest = first.json()["detail"]["step_up"]["digest"]
    verified = client.post(
        "/auth/step-up/verify", json={"code": clock.code(secret), "digest": digest}, headers=headers
    )
    assert verified.status_code == 200
    return client.request(
        method, url, headers={**headers, HEADER: verified.json()["ticket"]}, **kwargs
    )


def test_router_is_mounted_in_the_real_app_since_pr2a():
    assert step_up_router.router in CORE_ROUTERS
    paths = {getattr(r, "path", "") for r in real_app.routes}
    assert {"/auth/step-up/status", "/v1/auth/step-up/status"} <= paths


MUTATING = [
    ("POST", "/auth/step-up/totp/begin", {"current_password": PW}),
    ("POST", "/auth/step-up/totp/confirm", {"pending_token": "x", "code": "123456"}),
    ("POST", "/auth/step-up/verify", {"code": "123456"}),
    ("POST", "/auth/step-up/recovery", {"current_password": PW, "code": "x"}),
    ("POST", "/auth/step-up/recovery-codes", None),
    ("DELETE", "/auth/step-up/totp", None),
    ("POST", "/auth/step-up/webauthn/register/begin", {"current_password": PW}),
    (
        "POST", "/auth/step-up/webauthn/register/confirm",
        {"pending_token": "x", "credential": {}, "name": "x"},
    ),
    ("POST", "/auth/step-up/webauthn/options", None),
    ("POST", "/auth/step-up/recovery/webauthn", {"current_password": PW, "code": "x"}),
    ("POST", "/auth/step-up/recovery/webauthn/retry", {"pending_token": "x"}),
    ("POST", "/auth/step-up/reconfirm/begin", {"current_password": PW, "method": "totp"}),
    ("POST", "/auth/step-up/reconfirm/confirm", {"reconfirm_token": "x", "code": "123456"}),
    ("DELETE", "/auth/step-up/webauthn/AAAA", None),
    ("DELETE", "/auth/step-up", None),
]


@pytest.mark.parametrize(("method", "url", "body"), MUTATING)
def test_every_endpoint_needs_a_signed_in_session(client, clock, method, url, body):
    assert client.request(method, url, json=body).status_code == 401


@pytest.mark.parametrize(("method", "url", "body"), MUTATING)
def test_mutating_endpoints_check_the_origin(client, clock, method, url, body):
    headers = _login()
    resp = client.request(method, url, headers={**headers, **BAD_ORIGIN}, json=body)
    assert resp.status_code == 403 and resp.json()["detail"]["code"] == "AUTH_PERMISSION_DENIED"


def test_a_wrong_origin_does_not_use_up_the_ticket(client, clock):
    """來源檢查在當下驗證之前：被擋下的請求不會把票作廢。"""
    headers = _login()
    secret, _ = _enroll(client, clock, headers)
    url = "/auth/step-up/recovery-codes"
    digest = client.post(url, headers=headers).json()["detail"]["step_up"]["digest"]
    ticket = client.post(
        "/auth/step-up/verify", json={"code": clock.code(secret), "digest": digest}, headers=headers
    ).json()["ticket"]
    blocked = client.post(url, headers={**headers, **BAD_ORIGIN, HEADER: ticket})
    assert blocked.status_code == 403
    assert blocked.json()["detail"]["code"] == "AUTH_PERMISSION_DENIED"
    assert client.post(url, headers={**headers, HEADER: ticket}).status_code == 200


def test_enrollment_flow_and_no_store(client, clock):
    headers = _login()
    start = client.post("/auth/step-up/totp/begin", json={"current_password": PW}, headers=headers)
    assert start.status_code == 200
    assert start.headers["cache-control"] == "no-store"
    body = start.json()
    assert set(body) == {"secret_base32", "otpauth_uri", "pending_token", "expires_in"}
    done = client.post(
        "/auth/step-up/totp/confirm",
        json={"pending_token": body["pending_token"], "code": clock.code(body["secret_base32"])},
        headers=headers,
    )
    assert done.status_code == 200
    assert done.headers["cache-control"] == "no-store"
    assert len(done.json()["recovery_codes"]) == policy.RECOVERY_CODE_COUNT
    status = client.get("/auth/step-up/status", headers=headers).json()
    assert status["enrolled"] is True and status["totp"] is True
    assert status["recovery_codes_left"] == policy.RECOVERY_CODE_COUNT
    assert "secret" not in str(status).lower()


def test_begin_with_wrong_password_is_refused(client, clock):
    headers = _login()
    resp = client.post(
        "/auth/step-up/totp/begin", json={"current_password": "wrong-pass"}, headers=headers
    )
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "AUTH_REAUTH_FAILED"


def test_verify_issues_a_ticket_and_fresh_actions_need_it(client, clock):
    headers = _login()
    secret, codes = _enroll(client, clock, headers)
    resp = _fresh(client, clock, secret, headers, "POST", "/auth/step-up/recovery-codes")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    new_codes = resp.json()["recovery_codes"]
    assert len(new_codes) == policy.RECOVERY_CODE_COUNT and set(new_codes).isdisjoint(codes)


def test_replacing_the_phone_goes_through_a_fresh_ticket(client, clock):
    headers = _login()
    secret, _ = _enroll(client, clock, headers)
    resp = _fresh(
        client, clock, secret, headers, "POST", "/auth/step-up/totp/begin", json={}
    )
    assert resp.status_code == 200
    assert resp.json()["secret_base32"] != secret


def test_disable_with_a_fresh_ticket_turns_it_off(client, clock):
    headers = _login()
    secret, _ = _enroll(client, clock, headers)
    resp = _fresh(client, clock, secret, headers, "DELETE", "/auth/step-up/totp")
    assert resp.status_code == 200
    status = client.get("/auth/step-up/status", headers=headers).json()
    assert status["enrolled"] is False and status["recovery_codes_left"] == 0


def test_recovery_flow_through_the_endpoints(client, clock):
    headers = _login()
    _, codes = _enroll(client, clock, headers)
    bad = client.post(
        "/auth/step-up/recovery", json={"current_password": "wrong-pass", "code": codes[0]},
        headers=headers,
    )
    assert bad.status_code == 403 and bad.json()["detail"]["code"] == "AUTH_STEP_UP_FAILED"
    start = client.post(
        "/auth/step-up/recovery", json={"current_password": PW, "code": codes[0]}, headers=headers
    )
    assert start.status_code == 200
    assert start.headers["cache-control"] == "no-store"
    body = start.json()
    done = client.post(
        "/auth/step-up/totp/confirm",
        json={"pending_token": body["pending_token"], "code": clock.code(body["secret_base32"])},
        headers=headers,
    )
    assert done.status_code == 200
    assert len(done.json()["recovery_codes"]) == policy.RECOVERY_CODE_COUNT


def test_token_without_sid_is_refused(client, clock):
    auth = AuthService()
    user = auth.create_user("legacy@test.com", PW)
    auth.authenticate_user("legacy@test.com", PW)
    now = int(get_current_epoch())
    legacy = jwt.encode(
        {"sub": user.id, "type": "access", "iat": now, "exp": now + 600},
        AuthSecretManager.get_secret(), algorithm="HS256",
    )
    resp = client.get("/auth/step-up/status", headers={"Authorization": f"Bearer {legacy}"})
    assert resp.status_code == 401


def test_extra_fields_are_rejected(client, clock):
    headers = _login()
    resp = client.post(
        "/auth/step-up/totp/begin", json={"current_password": PW, "role": "admin"}, headers=headers
    )
    assert resp.status_code == 422


# ── 通行密鑰（PR 1b） ───────────────────────────────────────────────

ORIGIN = policy.webauthn_origins(UI_ORIGIN_POLICY)[0]
TOO_BIG = "y" * policy.WEBAUTHN_CREDENTIAL_JSON_MAX_BYTES


def _enroll_key(client, headers) -> SoftAuthenticator:
    start = client.post(
        "/auth/step-up/webauthn/register/begin", json={"current_password": PW}, headers=headers
    )
    assert start.status_code == 200 and start.headers["cache-control"] == "no-store"
    body = start.json()
    key = SoftAuthenticator()
    done = client.post(
        "/auth/step-up/webauthn/register/confirm",
        json={
            "pending_token": body["pending_token"], "name": "laptop",
            "credential": key.register(challenge_of(body["options"]), origin=ORIGIN),
        },
        headers=headers,
    )
    assert done.status_code == 200 and done.headers["cache-control"] == "no-store"
    assert len(done.json()["recovery_codes"]) == policy.RECOVERY_CODE_COUNT
    return key


def _key_ticket(client, key, headers, digest):
    options = client.post("/auth/step-up/webauthn/options", headers=headers).json()["options"]
    verified = client.post(
        "/auth/step-up/verify",
        json={
            "method": "webauthn", "digest": digest,
            "credential": key.assertion(challenge_of(options), origin=ORIGIN),
        },
        headers=headers,
    )
    assert verified.status_code == 200
    return verified.json()["ticket"]


def test_passkey_flow_through_the_endpoints(client, clock):
    headers = _login()
    key = _enroll_key(client, headers)
    status = client.get("/auth/step-up/status", headers=headers).json()
    assert status["usable"] is True and status["webauthn_origins"]
    assert [m["type"] for m in status["methods"]] == ["webauthn"]
    url = "/auth/step-up/recovery-codes"
    digest = client.post(url, headers=headers).json()["detail"]["step_up"]["digest"]
    ticket = _key_ticket(client, key, headers, digest)
    assert client.post(url, headers={**headers, HEADER: ticket}).status_code == 200


def test_removing_the_only_key_and_turning_off_go_through_a_ticket(client, clock):
    headers = _login()
    key = _enroll_key(client, headers)
    url = f"/auth/step-up/webauthn/{key.id}"
    digest = client.delete(url, headers=headers).json()["detail"]["step_up"]["digest"]
    ticket = _key_ticket(client, key, headers, digest)
    resp = client.delete(url, headers={**headers, HEADER: ticket})
    assert resp.status_code == 200 and resp.json()["enrolled"] is False
    secret, _ = _enroll(client, clock, headers)
    resp = _fresh(client, clock, secret, headers, "DELETE", "/auth/step-up")
    assert resp.status_code == 200 and resp.json()["enrolled"] is False


@pytest.mark.parametrize(
    "body",
    [
        {"method": "webauthn", "code": "123456"},
        {"method": "totp"},
        {"method": "totp", "code": "123456", "credential": {}},
        {"method": "webauthn", "credential": {"x": TOO_BIG}},
    ],
)
def test_verify_needs_exactly_the_matching_proof(client, clock, body):
    headers = _login()
    assert client.post("/auth/step-up/verify", json=body, headers=headers).status_code == 422


def test_passkey_attempts_are_limited_per_session(client, clock):
    headers = _login()
    _enroll_key(client, headers)  # 登記的開始與確認各算一次（PR 2a：開始也要跑 bcrypt）
    for _ in range(policy.STEP_UP_ATTEMPTS_PER_WINDOW - 2):
        assert client.post("/auth/step-up/webauthn/options", headers=headers).status_code == 200
    limited = client.post("/auth/step-up/webauthn/options", headers=headers)
    assert limited.status_code == 429
    assert limited.json()["detail"]["code"] == "AUTH_STEP_UP_LOCKED"
    other = AuthService().authenticate_user("owner@test.com", PW)["access_token"]
    other_headers = {"Authorization": f"Bearer {other}"}
    assert client.post("/auth/step-up/webauthn/options", headers=other_headers).status_code == 200


@pytest.mark.parametrize(
    ("url", "body"),
    [
        ("/auth/step-up/webauthn/register/confirm",
         {"pending_token": "x" * 43, "credential": {"id": "x"}, "name": "k"}),
        ("/auth/step-up/recovery/webauthn/retry", {"pending_token": "x" * 43}),
        ("/auth/step-up/reconfirm/confirm", {"reconfirm_token": "x" * 43, "code": "123456"}),
    ],
)
def test_confirm_retry_and_reconfirm_share_the_passkey_limit(client, clock, url, body):
    # 每次都整份讀寫 users.json、做核對：用掉一組恢復碼的人不能拿來一直打（1b 審查）
    headers = _login()
    for _ in range(policy.STEP_UP_ATTEMPTS_PER_WINDOW):
        assert client.post(url, json=body, headers=headers).status_code != 429
    limited = client.post(url, json=body, headers=headers)
    assert limited.status_code == 429
    assert limited.json()["detail"]["code"] == "AUTH_STEP_UP_LOCKED"


def test_passkey_recovery_and_retry_through_the_endpoints(client, clock):
    headers = _login()
    _, codes = _enroll(client, clock, headers)
    start = client.post(
        "/auth/step-up/recovery/webauthn", json={"current_password": PW, "code": codes[0]},
        headers=headers,
    )
    assert start.status_code == 200 and start.headers["cache-control"] == "no-store"
    token = start.json()["pending_token"]
    retry = client.post(
        "/auth/step-up/recovery/webauthn/retry", json={"pending_token": token}, headers=headers
    )
    assert retry.status_code == 200
    assert retry.json()["options"]["challenge"] != start.json()["options"]["challenge"]


def test_reconfirm_begin_needs_a_ticket(client, clock):
    headers = _login()
    _enroll(client, clock, headers)
    resp = client.post(
        "/auth/step-up/reconfirm/begin", json={"current_password": PW, "method": "totp"},
        headers=headers,
    )
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "AUTH_STEP_UP_REQUIRED"
