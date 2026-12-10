"""當下驗證的依賴 ``require_fresh_verification``（ADR-0352）。

小 FastAPI app（ToukaException 是 HTTPException，預設處理器的回應和正式 app 相同），
真的登入卡、沙盒 users.json；登記與票直接寫進沙盒，只測依賴本身的判斷。
"""

import jwt
import pytest
from fastapi import Depends, FastAPI, File, UploadFile
from fastapi.testclient import TestClient
from src.core.security import AuthSecretManager
from src.models.identity import AgentIdentity
from src.models.step_up import FreshTicket, TotpCredential, WebAuthnCredential
from src.services import step_up_service as step_module
from src.services.auth_service import AuthService
from src.services.authorization_gateway import require_fresh_verification
from src.services.identity_router import get_verified_identity
from src.services.step_up_service import FreshVerification
from src.utils import step_up_policy as policy
from src.utils.time_utils import get_current_epoch

from tests.helpers.step_up_users import isolated_users

PW = "FreshGatePass123!"
TICKET = "ticket-value-for-tests"
HEADER = policy.STEP_UP_TICKET_HEADER

app = FastAPI()


@app.post("/act")
async def act(
    payload: dict,
    fresh: FreshVerification = Depends(require_fresh_verification),  # noqa: B008
) -> dict:
    return {"consumed": fresh.consumed, "payload": payload}


@app.post("/act-epoch")
async def act_epoch(
    fresh: FreshVerification = Depends(require_fresh_verification),  # noqa: B008
) -> dict:
    return {"consumed": fresh.consumed, "epoch": fresh.epoch}


@app.post("/upload")
async def upload(
    file: UploadFile = File(...),  # noqa: B008
    fresh: FreshVerification = Depends(require_fresh_verification),  # noqa: B008
) -> dict:
    return {"consumed": fresh.consumed, "name": file.filename}


@pytest.fixture(autouse=True)
def _clean():
    with isolated_users():
        step_module.clear_restore_running()
        yield
        step_module.clear_restore_running()
    app.dependency_overrides.clear()


@pytest.fixture
def client():
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _login(email: str, *, role: str = "normal") -> tuple[str, str, str]:
    auth = AuthService()
    auth.create_user(email, PW, role=role)
    tokens = auth.authenticate_user(email, PW)
    secret = AuthSecretManager.get_secret()
    payload = jwt.decode(tokens["access_token"], secret, algorithms=["HS256"])
    return payload["sub"], payload["sid"], tokens["access_token"]


def _enroll(user_id: str) -> None:
    now = int(get_current_epoch())

    def _mutate(users):
        user = next(u for u in users if u.id == user_id)
        user.step_up.totp = TotpCredential(
            secret_sealed=policy.seal_secret(AuthSecretManager.get_secret(), user_id, "S" * 32),
            created_at=now,
        )

    AuthService()._atomic_users_write(_mutate)


def _seed_ticket(
    user_id: str, sid: str, digest: str, *, issued_at: int | None = None, epoch: int = 0
) -> None:
    issued = int(get_current_epoch()) if issued_at is None else issued_at

    def _mutate(users):
        user = next(u for u in users if u.id == user_id)
        session = next(s for s in user.refresh_sessions if s.sid == sid)
        session.fresh_ticket = FreshTicket(
            ticket_hash=policy.token_hash(TICKET), digest=digest, issued_at=issued, epoch=epoch
        )

    AuthService()._atomic_users_write(_mutate)


def _bearer(token: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", **extra}


def _required_digest(resp) -> str:
    assert resp.status_code == 403
    detail = resp.json()["detail"]
    assert detail["code"] == "AUTH_STEP_UP_REQUIRED"
    assert detail["step_up"]["level"] == "fresh"
    return detail["step_up"]["digest"]


def test_account_without_step_up_passes_untouched(client):
    _, _, token = _login("off@test.com")
    resp = client.post("/act", json={"x": 1}, headers=_bearer(token))
    assert resp.status_code == 200
    assert resp.json() == {"consumed": False, "payload": {"x": 1}}


def test_enrolled_account_without_ticket_gets_403_with_server_digest(client):
    user_id, _, token = _login("on@test.com")
    _enroll(user_id)
    digest = _required_digest(client.post("/act", json={"x": 1}, headers=_bearer(token)))
    assert len(digest) == 64


def test_ticket_passes_once_and_replay_is_refused(client):
    user_id, sid, token = _login("on@test.com")
    _enroll(user_id)
    digest = _required_digest(client.post("/act", json={"x": 1}, headers=_bearer(token)))
    _seed_ticket(user_id, sid, digest)
    ok = client.post("/act", json={"x": 1}, headers=_bearer(token, **{HEADER: TICKET}))
    assert ok.status_code == 200 and ok.json()["consumed"] is True
    again = client.post("/act", json={"x": 1}, headers=_bearer(token, **{HEADER: TICKET}))
    assert again.status_code == 403


def test_ticket_for_another_body_query_or_path_is_refused(client):
    user_id, sid, token = _login("on@test.com")
    _enroll(user_id)
    digest = _required_digest(client.post("/act", json={"x": 1}, headers=_bearer(token)))
    for kwargs in (
        {"url": "/act", "json": {"x": 2}},
        {"url": "/act?y=1", "json": {"x": 1}},
    ):
        _seed_ticket(user_id, sid, digest)
        resp = client.post(kwargs.pop("url"), headers=_bearer(token, **{HEADER: TICKET}), **kwargs)
        assert resp.status_code == 403


def test_a_wrong_ticket_does_not_write_the_users_file(client, monkeypatch):
    """票對不上（亂填、已用過、別的請求的）就不進寫入：不能每次請求都重寫 users.json（D9）."""
    user_id, sid, token = _login("on@test.com")
    _enroll(user_id)
    digest = _required_digest(client.post("/act", json={"x": 1}, headers=_bearer(token)))
    _seed_ticket(user_id, sid, digest)
    writes: list[int] = []
    original = AuthService._write_users

    def _counting(self, users):
        writes.append(1)
        return original(self, users)

    monkeypatch.setattr(AuthService, "_write_users", _counting)
    for headers in (
        _bearer(token, **{HEADER: "bogus"}),
        _bearer(token, **{HEADER: TICKET}),  # 下面的內容不同：摘要對不上
    ):
        assert client.post("/act", json={"x": 2}, headers=headers).status_code == 403
    assert writes == []
    ok = client.post("/act", json={"x": 1}, headers=_bearer(token, **{HEADER: TICKET}))
    assert ok.status_code == 200 and writes == [1]  # 對得上才作廢（寫一次）


def test_expired_or_future_ticket_is_refused(client):
    user_id, sid, token = _login("on@test.com")
    _enroll(user_id)
    digest = _required_digest(client.post("/act", json={"x": 1}, headers=_bearer(token)))
    now = int(get_current_epoch())
    for issued in (now - policy.FRESH_TICKET_TTL_SEC - 5, now + 60):
        _seed_ticket(user_id, sid, digest, issued_at=issued)
        resp = client.post("/act", json={"x": 1}, headers=_bearer(token, **{HEADER: TICKET}))
        assert resp.status_code == 403


def test_ticket_from_another_session_is_refused(client):
    user_id, sid, token = _login("on@test.com")
    _enroll(user_id)
    other = AuthService().authenticate_user("on@test.com", PW)["access_token"]
    digest = _required_digest(client.post("/act", json={"x": 1}, headers=_bearer(other)))
    _seed_ticket(user_id, sid, digest)
    resp = client.post("/act", json={"x": 1}, headers=_bearer(other, **{HEADER: TICKET}))
    assert resp.status_code == 403


def test_admin_impersonation_uses_the_admins_own_session(client):
    user_id, sid, token = _login("admin@test.com", role="admin")
    _enroll(user_id)
    app.dependency_overrides[get_verified_identity] = lambda: AgentIdentity(
        agent_id="SoulX", human_role="admin", is_human=False
    )
    headers = _bearer(token, **{"X-Agent-ID": "SoulX"})
    digest = _required_digest(client.post("/act", json={"x": 1}, headers=headers))
    _seed_ticket(user_id, sid, digest)
    ok = client.post("/act", json={"x": 1}, headers={**headers, HEADER: TICKET})
    assert ok.status_code == 200 and ok.json()["consumed"] is True


def test_digest_includes_the_x_agent_id(client):
    user_id, sid, token = _login("admin@test.com", role="admin")
    _enroll(user_id)
    app.dependency_overrides[get_verified_identity] = lambda: AgentIdentity(
        agent_id="SoulX", human_role="admin", is_human=False
    )
    digest = _required_digest(
        client.post("/act", json={"x": 1}, headers=_bearer(token, **{"X-Agent-ID": "SoulX"}))
    )
    _seed_ticket(user_id, sid, digest)
    resp = client.post(
        "/act", json={"x": 1}, headers=_bearer(token, **{"X-Agent-ID": "SoulY", HEADER: TICKET})
    )
    assert resp.status_code == 403


def test_agent_card_passes_only_while_no_admin_is_enrolled(client):
    app.dependency_overrides[get_verified_identity] = lambda: AgentIdentity(
        agent_id="DebugAgent", is_human=False
    )
    assert client.post("/act", json={"x": 1}).status_code == 200
    plain_id, _, _ = _login("plain@test.com")
    _enroll(plain_id)  # 只有一般使用者打開不觸發（PR 2a，和 D6 同一個條件）
    assert client.post("/act", json={"x": 1}).status_code == 200
    user_id, _, _ = _login("on@test.com", role="admin")
    _enroll(user_id)
    resp = client.post("/act", json={"x": 1})
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "AUTH_STEP_UP_REQUIRED"


def test_token_without_sid_is_sent_back_to_refresh(client):
    user_id, _, _ = _login("on@test.com")
    _enroll(user_id)
    now = int(get_current_epoch())
    legacy = jwt.encode(
        {"sub": user_id, "type": "access", "iat": now, "exp": now + 600},
        AuthSecretManager.get_secret(), algorithm="HS256",
    )
    resp = client.post("/act", json={"x": 1}, headers=_bearer(legacy))
    assert resp.status_code == 401
    assert resp.json()["detail"]["code"] == "AUTH_INVALID_TOKEN"


def test_form_requests_are_refused_for_enrolled_accounts(client):
    user_id, _, token = _login("on@test.com")
    _enroll(user_id)
    resp = client.post("/upload", files={"file": ("a.txt", b"hi")}, headers=_bearer(token))
    assert resp.json()["detail"]["code"] == "VALIDATION_ERROR"


def test_corrupt_users_file_fails_closed(client):
    app.dependency_overrides[get_verified_identity] = lambda: AgentIdentity(
        agent_id="DebugAgent", is_human=False
    )
    AuthService().users_file_path.write_text("{not json", encoding="utf-8")
    try:
        resp = client.post("/act", json={"x": 1})
        assert resp.status_code >= 400
        assert resp.json()["detail"]["code"] == "PERSISTENCE_ERROR"
    finally:
        AuthService().users_file_path.write_text('{"users": []}', encoding="utf-8")


def test_running_restore_refuses_fresh_actions_once_anyone_is_enrolled(client):
    user_id, sid, token = _login("on@test.com")
    _enroll(user_id)
    digest = _required_digest(client.post("/act", json={"x": 1}, headers=_bearer(token)))
    _seed_ticket(user_id, sid, digest)
    step_module.mark_restore_running()
    resp = client.post("/act", json={"x": 1}, headers=_bearer(token, **{HEADER: TICKET}))
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "AUTH_STEP_UP_UNAVAILABLE"


@pytest.mark.parametrize("waiting", [False, True])
def test_passkey_only_or_waiting_only_accounts_still_need_a_ticket(client, waiting):
    """只有通行密鑰、或只剩還原後待確認的方式，仍算已登記（PR 1b）。"""
    user_id, _, token = _login("key@test.com")

    def _mutate(users):
        user = next(u for u in users if u.id == user_id)
        user.step_up.webauthn = [
            WebAuthnCredential(
                credential_id="AAAA", public_key="BBBB", sign_count=0, created_at=1,
                name="key", needs_reconfirm=waiting,
            )
        ]

    AuthService()._atomic_users_write(_mutate)
    _required_digest(client.post("/act", json={"x": 1}, headers=_bearer(token)))


def test_the_gate_hands_on_the_epoch_of_the_used_ticket(client):
    """端點拿票的方式版本和現在的比，方式組合改過就要重驗（PR 1b）。"""
    user_id, sid, token = _login("on@test.com")
    _enroll(user_id)
    digest = _required_digest(client.post("/act-epoch", headers=_bearer(token)))
    _seed_ticket(user_id, sid, digest, epoch=7)
    ok = client.post("/act-epoch", headers=_bearer(token, **{HEADER: TICKET}))
    assert ok.json() == {"consumed": True, "epoch": 7}
