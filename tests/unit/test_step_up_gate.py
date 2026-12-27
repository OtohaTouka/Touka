"""本人驗證的驗證閘 ``step_up_gate``（ADR-0352 PR 2a D1～D6、D10、D14）.

小 FastAPI app 掛全 app 的驗證閘，測試端點的等級用 ``monkeypatch.setitem`` 寫進
``ROUTE_LEVELS``（鍵是這個模組裡的函式名）。真的登入卡、沙盒 users.json；登記、驗證時間與票
直接寫進沙盒，只測閘道本身的判斷。端點自己掛 ``get_verified_identity``，壞卡由端點回 401。
"""

import jwt
import pytest
from fastapi import Depends, FastAPI, Request, WebSocket
from fastapi.testclient import TestClient
from src.core.security import AuthSecretManager
from src.models.identity import AgentIdentity
from src.services import step_up_service as step_module
from src.services.auth_service import AuthService
from src.services.authorization_gateway import step_up_gate
from src.services.identity_router import get_verified_identity
from src.services.identity_service import (
    LDH_CARD_SOURCE,
    BearerKind,
    classify_bearer,
    identity_service,
)
from src.utils import step_up_policy as policy
from src.utils import step_up_routes as routes
from src.utils.step_up_routes import StepUpLevel
from src.utils.time_utils import get_current_epoch
from src.utils.ui_origin import UI_ORIGIN_POLICY
from starlette.websockets import WebSocketDisconnect

from tests.helpers.step_up_users import (
    change_user as _mutate_user,
)
from tests.helpers.step_up_users import (
    enroll_totp as _enroll,
)
from tests.helpers.step_up_users import (
    isolated_users,
    mark_verified,
    real_login,
    seed_ticket,
)

TICKET = "gate-ticket-for-tests"
HEADER = policy.STEP_UP_TICKET_HEADER
UI = f"http://localhost:{min(UI_ORIGIN_POLICY.ports)}"
_REPLACING = "users.json is being replaced"

app = FastAPI(dependencies=[Depends(step_up_gate)])
_MOD = __name__


@app.get("/view")
async def view_ep(identity: AgentIdentity = Depends(get_verified_identity)) -> dict:  # noqa: B008
    return {"agent": identity.agent_id}


@app.post("/action")
async def action_ep(identity: AgentIdentity = Depends(get_verified_identity)) -> dict:  # noqa: B008
    return {"agent": identity.agent_id}


@app.post("/fresh")
async def fresh_ep(
    payload: dict, identity: AgentIdentity = Depends(get_verified_identity)  # noqa: B008
) -> dict:
    return {"agent": identity.agent_id, "payload": payload}


@app.delete("/fresh-nobody")
async def fresh_nobody_ep(identity: AgentIdentity = Depends(get_verified_identity)) -> dict:  # noqa: B008
    return {"agent": identity.agent_id}


@app.post("/fresh-raw")
async def fresh_raw_ep(
    request: Request, identity: AgentIdentity = Depends(get_verified_identity)  # noqa: B008
) -> dict:
    return {"agent": identity.agent_id, "payload": await request.json()}


@app.post("/fresh-self")
async def fresh_self_ep(identity: AgentIdentity = Depends(get_verified_identity)) -> dict:  # noqa: B008
    return {"agent": identity.agent_id}


@app.post("/action-self")
async def action_self_ep(identity: AgentIdentity = Depends(get_verified_identity)) -> dict:  # noqa: B008
    return {"agent": identity.agent_id}


@app.post("/none")
async def none_ep(identity: AgentIdentity = Depends(get_verified_identity)) -> dict:  # noqa: B008
    return {"agent": identity.agent_id}


@app.post("/public")
async def public_ep() -> dict:
    return {"ok": True}


@app.post("/unlisted")
async def unlisted_ep(identity: AgentIdentity = Depends(get_verified_identity)) -> dict:  # noqa: B008
    return {"agent": identity.agent_id}


@app.websocket("/ws")
async def ws_ep(websocket: WebSocket) -> None:
    await websocket.accept()
    await websocket.send_json({"ok": True})
    await websocket.close()


_LEVELS = {
    "view_ep": StepUpLevel.VIEW,
    "action_ep": StepUpLevel.ACTION,
    "fresh_ep": StepUpLevel.FRESH,
    "fresh_nobody_ep": StepUpLevel.FRESH,
    "fresh_raw_ep": StepUpLevel.FRESH,
    "fresh_self_ep": StepUpLevel.FRESH,
    "action_self_ep": StepUpLevel.ACTION,
    "none_ep": StepUpLevel.NONE,
    "public_ep": StepUpLevel.PUBLIC,
    "ws_ep": StepUpLevel.PUBLIC,
}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for name, level in _LEVELS.items():
        monkeypatch.setitem(routes.ROUTE_LEVELS, f"{_MOD}.{name}", level)
    monkeypatch.setattr(
        routes, "SELF_ONLY_ROUTES",
        routes.SELF_ONLY_ROUTES | {f"{_MOD}.fresh_self_ep", f"{_MOD}.action_self_ep"},
    )
    with isolated_users():
        step_module.clear_restore_running()
        yield
        step_module.clear_restore_running()


@pytest.fixture
def client():
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


# ── 小工具 ───────────────────────────────────────────────────────────


def _login(email: str, *, role: str = "normal") -> tuple[str, str, str]:
    return real_login(email, role=role)


def _verified(user_id: str, sid: str, ago: int) -> None:
    mark_verified(user_id, sid, ago=ago)


def _seed_ticket(user_id: str, sid: str, digest: str) -> None:
    seed_ticket(user_id, sid, digest, TICKET)


def _ticket_left(user_id: str, sid: str) -> bool:
    user = AuthService().get_user_by_id(user_id)
    return next(s for s in user.refresh_sessions if s.sid == sid).fresh_ticket is not None


def _bearer(token: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", **extra}


def _code(resp) -> str:
    return resp.json()["detail"]["code"]


def _step_up(resp) -> dict:
    assert resp.status_code == 403, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "AUTH_STEP_UP_REQUIRED"
    return detail["step_up"]


def _agent_card(agent_id: str = "SomeSoul", **extra) -> str:
    now = int(get_current_epoch())
    return jwt.encode(
        {"sub": agent_id, "iat": now, "exp": now + 600, **extra},
        AuthSecretManager.get_secret(), algorithm="HS256",
    )


def _enrolled_admin() -> None:
    admin_id, _, _ = _login("boss@test.com", role="admin")
    _enroll(admin_id)


# ── 沒人登記：行為不變 ───────────────────────────────────────────────


@pytest.mark.parametrize("path", ["/view", "/action", "/none", "/fresh-nobody"])
def test_nobody_enrolled_everything_passes(client, path):
    _, _, token = _login("plain@test.com", role="admin")
    send = {"/view": client.get, "/fresh-nobody": client.delete}.get(path, client.post)
    assert send(path, headers=_bearer(token)).status_code == 200


# ── 打開了的人類：照等級 ─────────────────────────────────────────────


def test_view_needs_a_verification_within_24_hours(client):
    user_id, sid, token = _login("on@test.com")
    _enroll(user_id)
    assert _step_up(client.get("/view", headers=_bearer(token)))["level"] == "view"
    _verified(user_id, sid, ago=policy.VIEW_WINDOW_SEC - 60)
    assert client.get("/view", headers=_bearer(token)).status_code == 200
    _verified(user_id, sid, ago=policy.VIEW_WINDOW_SEC + 60)
    assert _step_up(client.get("/view", headers=_bearer(token)))["level"] == "view"


def test_action_needs_a_verification_within_1_hour(client):
    user_id, sid, token = _login("on@test.com")
    _enroll(user_id)
    _verified(user_id, sid, ago=policy.ACTION_WINDOW_SEC + 60)
    assert client.get("/view", headers=_bearer(token)).status_code == 200
    assert _step_up(client.post("/action", headers=_bearer(token)))["level"] == "action"
    _verified(user_id, sid, ago=policy.ACTION_WINDOW_SEC - 60)
    assert client.post("/action", headers=_bearer(token)).status_code == 200


def test_none_passes_without_any_verification(client):
    user_id, _, token = _login("on@test.com")
    _enroll(user_id)
    assert client.post("/none", headers=_bearer(token)).status_code == 200


def test_fresh_needs_a_ticket_bound_to_this_request_once(client):
    user_id, sid, token = _login("on@test.com")
    _enroll(user_id)
    _verified(user_id, sid, ago=10)
    required = _step_up(client.post("/fresh", json={"x": 1}, headers=_bearer(token)))
    assert required["level"] == "fresh"
    _seed_ticket(user_id, sid, required["digest"])
    ok = client.post("/fresh", json={"x": 1}, headers=_bearer(token, **{HEADER: TICKET}))
    assert ok.status_code == 200
    again = client.post("/fresh", json={"x": 1}, headers=_bearer(token, **{HEADER: TICKET}))
    assert _step_up(again)["level"] == "fresh"


@pytest.mark.parametrize("path", ["/fresh-nobody", "/fresh-raw"])
def test_fresh_digest_works_without_a_body_parameter(client, path):
    user_id, sid, token = _login("on@test.com")
    _enroll(user_id)
    send = client.delete if path == "/fresh-nobody" else client.post
    kwargs = {} if path == "/fresh-nobody" else {"json": {"y": 2}}
    digest = _step_up(send(path, headers=_bearer(token), **kwargs))["digest"]
    _seed_ticket(user_id, sid, digest)
    ok = send(path, headers=_bearer(token, **{HEADER: TICKET}), **kwargs)
    assert ok.status_code == 200
    if path == "/fresh-raw":
        assert ok.json()["payload"] == {"y": 2}


@pytest.mark.parametrize(
    "header", ["X-Touka-Soul-ID", "X-Touka-Session-ID", "X-ToukaChat-Session-ID"]
)
def test_fresh_ticket_is_bound_to_each_context_header(client, header):
    """閘道真的把三個標頭接進摘要（PR 2a D5）：換一個值，票就對不上。"""
    user_id, sid, token = _login("on@test.com")
    _enroll(user_id)
    first = client.post("/fresh", json={"x": 1}, headers=_bearer(token, **{header: "soul-a"}))
    _seed_ticket(user_id, sid, _step_up(first)["digest"])
    other = client.post(
        "/fresh", json={"x": 1}, headers=_bearer(token, **{header: "soul-b", HEADER: TICKET})
    )
    assert other.status_code == 403
    same = client.post(
        "/fresh", json={"x": 1}, headers=_bearer(token, **{header: "soul-a", HEADER: TICKET})
    )
    assert same.status_code == 200


def test_fresh_from_a_foreign_origin_is_refused_and_keeps_the_ticket(client):
    user_id, sid, token = _login("on@test.com")
    _enroll(user_id)
    digest = _step_up(client.post("/fresh", json={"x": 1}, headers=_bearer(token)))["digest"]
    _seed_ticket(user_id, sid, digest)
    bad = client.post(
        "/fresh", json={"x": 1},
        headers=_bearer(token, **{HEADER: TICKET, "Origin": "http://evil.example"}),
    )
    assert bad.status_code == 403
    assert _code(bad) == "AUTH_PERMISSION_DENIED"
    assert _ticket_left(user_id, sid)


def test_lowercase_bearer_is_recognised(client):
    user_id, _, token = _login("on@test.com")
    _enroll(user_id)
    resp = client.post("/action", headers={"Authorization": f"bearer {token}"})
    assert _step_up(resp)["level"] == "action"


def test_unlisted_mutation_is_treated_as_action(client):
    user_id, sid, token = _login("on@test.com")
    _enroll(user_id)
    assert _step_up(client.post("/unlisted", headers=_bearer(token)))["level"] == "action"
    _verified(user_id, sid, ago=10)
    assert client.post("/unlisted", headers=_bearer(token)).status_code == 200


def test_admin_impersonation_is_judged_by_the_admins_own_session(client):
    admin_id, sid, token = _login("boss@test.com", role="admin")
    _enroll(admin_id)
    headers = _bearer(token, **{"X-Agent-ID": "SomeSoul"})
    assert _step_up(client.post("/action", headers=headers))["level"] == "action"


# ── D3：壞卡與匿名交給端點回 401；舊卡、代理卡、首裝卡 ─────────────────


@pytest.mark.parametrize("auth", [None, "Bearer not-a-jwt", "Basic abc"])
def test_bad_or_missing_cards_reach_the_endpoint_and_get_401(client, auth):
    user_id, _, _ = _login("on@test.com")
    _enroll(user_id)
    headers = {"Authorization": auth} if auth else {}
    resp = client.delete("/fresh-nobody", headers=headers)
    assert resp.status_code == 401


def test_logged_out_session_card_gets_401_not_403(client):
    user_id, sid, token = _login("on@test.com")
    _enroll(user_id)

    def change(user):
        user.refresh_sessions = [s for s in user.refresh_sessions if s.sid != sid]

    _mutate_user(user_id, change)
    assert client.delete("/fresh-nobody", headers=_bearer(token)).status_code == 401


def test_enrolled_card_without_sid_is_sent_back_to_refresh(client):
    user_id, _, _ = _login("on@test.com")
    _enroll(user_id)
    now = int(get_current_epoch())
    legacy = jwt.encode(
        {"sub": user_id, "type": "access", "iat": now, "exp": now + 600},
        AuthSecretManager.get_secret(), algorithm="HS256",
    )
    resp = client.get("/view", headers=_bearer(legacy))
    assert resp.status_code == 401
    assert _code(resp) == "AUTH_INVALID_TOKEN"


def test_agent_card_passes_view_and_action_but_not_fresh_once_an_admin_enrolled(client):
    card = _agent_card()
    assert client.delete("/fresh-nobody", headers=_bearer(card)).status_code == 200
    plain_id, _, _ = _login("plain@test.com")
    _enroll(plain_id)  # 只有一般使用者打開：和 D6 一樣不觸發（公開註冊的帳號影響不了別人）
    assert client.delete("/fresh-nobody", headers=_bearer(card)).status_code == 200
    user_id, _, _ = _login("on@test.com", role="admin")
    _enroll(user_id)
    assert client.get("/view", headers=_bearer(card)).status_code == 200
    assert client.post("/action", headers=_bearer(card)).status_code == 200
    assert _step_up(client.delete("/fresh-nobody", headers=_bearer(card)))["level"] == "fresh"


def test_deleted_users_access_card_is_refused(client):
    gone_id, _, gone_token = _login("gone@test.com")
    other_id, _, _ = _login("on@test.com", role="admin")
    _enroll(other_id)
    AuthService()._atomic_users_write(
        lambda users: users.__setitem__(slice(None), [u for u in users if u.id != gone_id])
    )
    for method, path in (("GET", "/view"), ("POST", "/action"), ("DELETE", "/fresh-nobody")):
        resp = client.request(method, path, headers=_bearer(gone_token))
        assert (resp.status_code, _code(resp)) == (401, "AUTH_INVALID_TOKEN")


def test_first_install_card_is_refused_once_anyone_enrolled(client):
    user_id, _, _ = _login("temp@test.com", role="admin")

    def change(user):
        user.is_temp_password = True  # 系統還沒認領：首裝卡照理有效

    _mutate_user(user_id, change)
    _enroll(user_id)
    card = _agent_card("DebugAgent", src=LDH_CARD_SOURCE)
    resp = client.get("/view", headers=_bearer(card))
    assert resp.status_code == 401
    assert _code(resp) == "AUTH_INVALID_TOKEN"


def test_unreadable_users_file_fails_closed(client, monkeypatch):
    user_id, sid, token = _login("on@test.com")
    _enroll(user_id)
    _verified(user_id, sid, ago=10)
    calls = {"n": 0}
    real = AuthService.get_all_users

    def flaky(self):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError(_REPLACING)
        return real(self)

    monkeypatch.setattr(AuthService, "get_all_users", flaky)
    resp = client.post("/action", headers=_bearer(token))
    assert calls["n"] >= 1
    assert resp.status_code >= 400


# ── D10：還原中 ──────────────────────────────────────────────────────


def test_running_restore_refuses_enrolled_humans_except_none(client):
    user_id, sid, token = _login("on@test.com")
    _enroll(user_id)
    _verified(user_id, sid, ago=10)
    step_module.mark_restore_running()
    resp = client.get("/view", headers=_bearer(token))
    assert resp.status_code == 409
    assert _code(resp) == "AUTH_STEP_UP_UNAVAILABLE"
    assert client.post("/none", headers=_bearer(token)).status_code == 200


# ── D6：有管理員登記之後，沒打開的帳號受限 ─────────────────────────────


def test_only_a_normal_user_enrolled_does_not_restrict_unenrolled_admins(client):
    user_id, _, _ = _login("on@test.com")
    _enroll(user_id)
    _, _, admin_token = _login("admin@test.com", role="admin")
    assert client.post("/action", headers=_bearer(admin_token)).status_code == 200
    resp = client.post("/fresh", json={"x": 1}, headers=_bearer(admin_token))
    assert resp.status_code == 200


def test_unenrolled_admin_can_only_view_and_protect(client):
    _enrolled_admin()
    _, sid, token = _login("admin2@test.com", role="admin")
    assert client.get("/view", headers=_bearer(token)).status_code == 200
    assert client.post("/none", headers=_bearer(token)).status_code == 200
    for resp in (
        client.post("/action", headers=_bearer(token)),
        client.post("/fresh", json={"x": 1}, headers=_bearer(token)),
    ):
        assert resp.status_code == 403
        assert _code(resp) == "AUTH_STEP_UP_ENROLL_FIRST"
    assert client.post("/action-self", headers=_bearer(token)).status_code == 200
    assert client.post("/fresh-self", headers=_bearer(token)).status_code == 200


def test_unenrolled_normal_user_is_blocked_only_on_fresh(client):
    _enrolled_admin()
    _, _, token = _login("plain@test.com")
    assert client.post("/action", headers=_bearer(token)).status_code == 200
    resp = client.post("/fresh", json={"x": 1}, headers=_bearer(token, **{"X-Agent-ID": "Soul"}))
    assert resp.status_code == 403
    assert _code(resp) == "AUTH_STEP_UP_ENROLL_FIRST"
    assert client.post("/fresh-self", headers=_bearer(token)).status_code == 200


def test_a_suspended_enrolled_admin_does_not_count(client):
    admin_id, _, _ = _login("boss@test.com", role="admin")
    _enroll(admin_id)

    def change(user):
        user.status = "suspended"

    _mutate_user(admin_id, change)
    _, _, token = _login("admin2@test.com", role="admin")
    assert client.post("/action", headers=_bearer(token)).status_code == 200


def test_enrolled_admin_is_judged_by_level_not_by_d6(client):
    admin_id, sid, token = _login("boss@test.com", role="admin")
    _enroll(admin_id)
    _verified(admin_id, sid, ago=10)
    assert client.post("/action", headers=_bearer(token)).status_code == 200


# ── D14：WebSocket 只查來源 ───────────────────────────────────────────


def test_websocket_from_touka_or_without_origin_connects(client):
    for headers in ({}, {"Origin": UI}):
        with client.websocket_connect("/ws", headers=headers) as ws:
            assert ws.receive_json() == {"ok": True}


def test_websocket_from_a_foreign_origin_is_closed_with_policy_violation(client):
    with (
        pytest.raises(WebSocketDisconnect) as exc,
        client.websocket_connect("/ws", headers={"Origin": "http://evil.example"}) as ws,
    ):
        ws.receive_json()
    assert exc.value.code == 1008


# ── D3-1：認卡只有一份 ────────────────────────────────────────────────


def _payload(token: str) -> dict:
    return jwt.decode(token, AuthSecretManager.get_secret(), algorithms=["HS256"])


def test_classify_bearer_matches_verify_token():
    user_id, sid, token = _login("on@test.com")
    gone_id, _, gone_token = _login("gone@test.com")
    susp_id, _, susp_token = _login("susp@test.com")
    _mutate_user(susp_id, lambda u: setattr(u, "status", "suspended"))
    AuthService()._atomic_users_write(
        lambda users: users.__setitem__(slice(None), [u for u in users if u.id != gone_id])
    )
    now = int(get_current_epoch())
    secret = AuthSecretManager.get_secret()
    cases = {
        "human": (token, BearerKind.HUMAN),
        "deleted user": (gone_token, BearerKind.INVALID),
        "suspended": (susp_token, BearerKind.INVALID),
        "agent": (_agent_card(), BearerKind.AGENT),
        "untyped naming a user": (_agent_card(user_id), BearerKind.INVALID),
        "refresh": (_agent_card("SomeSoul", type="refresh"), BearerKind.INVALID),
        "claimed first-install": (
            _agent_card("DebugAgent", src=LDH_CARD_SOURCE), BearerKind.INVALID
        ),
        "no sub": (
            jwt.encode({"iat": now, "exp": now + 60}, secret, algorithm="HS256"),
            BearerKind.INVALID,
        ),
    }
    users = AuthService().get_all_users()
    for name, (card, kind) in cases.items():
        found = classify_bearer(_payload(card), users)
        assert found.kind is kind, name
        accepted = identity_service.verify_token(card) is not None
        assert accepted == (kind is not BearerKind.INVALID), name
    human = classify_bearer(_payload(token), users)
    assert (human.user.id, human.sid) == (user_id, sid)
