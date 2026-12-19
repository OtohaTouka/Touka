"""每個裝置一張續期卡（login-refresh PR 2）.

以前每個帳號只記一張續期卡的 jti：在 B 處登入或續期，A 處手上那張就過期，A 重新整理時被當成卡被偷、
兩邊一起登出。改成每個裝置（瀏覽器）一筆 ``RefreshSession``，續期卡帶 ``sid``。重用（卡被偷）、
登出、改密碼、刪帳號照舊撤銷全部；寬限內改發這處目前的卡；升級前沒有 ``sid`` 的舊卡第一次續期時轉換。

時間：登入不 mock（JWT 的 exp 以真實時鐘驗），業務時鐘用 patch ``get_current_epoch`` 控制。
"""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import jwt
import pytest
from fastapi.testclient import TestClient
from src.config import AUTH_REFRESH_GRACE_PERIOD_SEC
from src.core.exceptions import ErrorCode, ToukaException
from src.core.security import AuthSecretManager
from src.main import app
from src.models.identity import AgentIdentity
from src.models.user import RefreshSession, User, latest_refresh_exp
from src.routers.admin import get_user_service
from src.routers.auth import get_auth_service, get_current_user
from src.services.auth_service import MAX_REFRESH_SESSIONS, AuthService
from src.services.gdpr_export_service import _sanitize_user
from src.services.identity_router import get_verified_identity
from src.services.permission_service import permission_service
from src.services.user_service import UserService
from src.utils.time_utils import get_current_epoch

EMAIL = "devices@test.io"
PASSWORD = "Password123!"
BASE = int(get_current_epoch())


@contextmanager
def at(offset: int):
    """把業務時鐘固定在 BASE + offset 秒。"""
    with patch("src.services.auth_service.get_current_epoch", return_value=BASE + offset):
        yield


def _service(tmp_path) -> AuthService:
    svc = AuthService(users_file_path=str(tmp_path / "users.json"))
    svc.create_user(EMAIL, PASSWORD)
    return svc


def _login(svc: AuthService, offset: int = 0) -> str:
    with at(offset):
        return svc.authenticate_user(EMAIL, PASSWORD)["refresh_token"]


def _refresh(svc: AuthService, token: str, offset: int) -> str:
    with at(offset):
        return svc.refresh_access_token(token)["refresh_token"]


def _claims(token: str) -> dict:
    return jwt.decode(token, options={"verify_signature": False})


def _user(svc: AuthService) -> User:
    user = svc.get_user_by_email(EMAIL)
    assert user is not None
    return user


def _error(svc: AuthService, token: str, offset: int) -> ErrorCode:
    with at(offset), pytest.raises(ToukaException) as exc:
        svc.refresh_access_token(token)
    return exc.value.code


def _signed(claims: dict) -> str:
    return jwt.encode(claims, AuthSecretManager.get_secret(), algorithm="HS256")


def _legacy_setup(svc: AuthService, jti: str = "legacy-jti") -> str:
    """升級前的狀態：帳號只有舊欄位，手上是沒有 sid 的舊卡。"""
    users = svc._read_users()
    users[0].refresh_token_jti = jti
    users[0].refresh_token_exp = BASE + 30 * 24 * 3600
    svc._write_users(users)
    return _legacy_token_for(svc, jti)


def _legacy_token_for(svc: AuthService, jti: str) -> str:
    return _signed({"sub": _user(svc).id, "type": "refresh", "iat": BASE, "exp": BASE + 30 * 24 * 3600, "jti": jti})


# --- 登入 -------------------------------------------------------------------


def test_login_creates_a_session_and_the_refresh_token_carries_its_sid(tmp_path):
    svc = _service(tmp_path)
    with at(0):
        tokens = svc.authenticate_user(EMAIL, PASSWORD)
    user = _user(svc)
    assert len(user.refresh_sessions) == 1
    session = user.refresh_sessions[0]
    refresh = _claims(tokens["refresh_token"])
    assert refresh["sid"] == session.sid
    assert refresh["jti"] == session.jti
    assert refresh["exp"] == session.exp
    # session-revoke PR B（ADR-0336）：access token 也帶這處的 sid，這處登出後立刻失效
    assert _claims(tokens["access_token"])["sid"] == session.sid
    # 登入不動舊欄位（升級前的舊卡還要能轉換）
    assert user.refresh_token_jti is None
    assert user.refresh_token_exp is None


def test_login_keeps_legacy_fields_so_the_old_card_still_converts(tmp_path):
    svc = _service(tmp_path)
    old = _legacy_token_for(svc, "legacy-jti")
    _legacy_setup(svc)
    _login(svc, 1)  # 升級後在另一個瀏覽器登入
    assert _user(svc).refresh_token_jti == "legacy-jti"
    new = _refresh(svc, old, 2)
    assert "sid" in _claims(new)
    assert len(_user(svc).refresh_sessions) == 2


def test_max_sessions_is_ten():
    assert MAX_REFRESH_SESSIONS == 10


# --- 場景 4：兩處登入 -----------------------------------------------------------


def test_two_browsers_refresh_independently(tmp_path):
    svc = _service(tmp_path)
    a = _login(svc, 0)
    b = _login(svc, 1)
    a = _refresh(svc, a, 2)
    b = _refresh(svc, b, 3)
    # A 續期之後 B 再續期，反覆幾次都不互踢
    a = _refresh(svc, a, 60)
    b = _refresh(svc, b, 120)
    a = _refresh(svc, a, 180)
    assert len(_user(svc).refresh_sessions) == 2


def test_login_elsewhere_does_not_expire_this_card(tmp_path):
    svc = _service(tmp_path)
    a = _login(svc, 0)
    _login(svc, 100)  # B 登入
    assert "sid" in _claims(_refresh(svc, a, 200))


# --- 場景 5：同一個瀏覽器多個分頁同時續期 -------------------------------------------


def test_grace_returns_the_sessions_current_card(tmp_path):
    svc = _service(tmp_path)
    old = _login(svc, 0)
    first = _refresh(svc, old, 1)
    second = _refresh(svc, old, 5)  # 另一個分頁帶同一張舊卡，在寬限內
    assert _claims(second)["jti"] == _claims(first)["jti"]
    assert _claims(second)["exp"] == _claims(first)["exp"]
    session = _user(svc).refresh_sessions[0]
    assert session.rotated_at == BASE + 1  # 寬限不拉長
    assert session.jti == _claims(first)["jti"]


def test_whichever_grace_response_wins_the_cookie_keeps_working(tmp_path):
    """修 P30：回應先後順序不影響，兩張都是這處目前的卡。"""
    svc = _service(tmp_path)
    old = _login(svc, 0)
    first = _refresh(svc, old, 1)
    second = _refresh(svc, old, 5)
    # 不論哪個回應最後寫進 cookie，拿去續期都成功（同一張卡；另一個分頁晚一點帶來時落在寬限內）
    assert "sid" in _claims(_refresh(svc, first, 60))
    assert "sid" in _claims(_refresh(svc, second, 61))
    assert len(_user(svc).refresh_sessions) == 1


def test_three_tabs_within_grace_all_succeed(tmp_path):
    svc = _service(tmp_path)
    old = _login(svc, 0)
    jtis = {_claims(_refresh(svc, old, t))["jti"] for t in (1, 2, 3)}
    assert len(jtis) == 1
    assert len(_user(svc).refresh_sessions) == 1


# --- 場景 6：卡被偷 ------------------------------------------------------------


def test_reuse_outside_grace_revokes_every_session(tmp_path):
    svc = _service(tmp_path)
    a = _login(svc, 0)
    b = _login(svc, 1)
    _refresh(svc, a, 2)
    assert _error(svc, a, 2 + AUTH_REFRESH_GRACE_PERIOD_SEC + 1) == ErrorCode.AUTH_REFRESH_TOKEN_REUSE
    user = _user(svc)
    assert user.refresh_sessions == []
    assert _error(svc, b, 100) == ErrorCode.AUTH_INVALID_TOKEN


def test_reuse_also_clears_legacy_fields(tmp_path):
    svc = _service(tmp_path)
    _legacy_setup(svc, "other-legacy")
    a = _login(svc, 0)
    _refresh(svc, a, 1)
    _error(svc, a, 100)
    user = _user(svc)
    assert user.refresh_token_jti is None
    assert user.refresh_token_exp is None


# --- 場景 7：登出、改密碼、管理員改密碼、刪帳號 -------------------------------------


def test_logout_revokes_every_session(tmp_path):
    svc = _service(tmp_path)
    a = _login(svc, 0)
    b = _login(svc, 0)
    with at(0):
        assert svc.logout_with_refresh_token(a, everywhere=True) is True
    assert _user(svc).refresh_sessions == []
    # 同一秒登入的卡過得了水位閘（iat == 水位），要靠清空 session 擋下
    assert _error(svc, a, 0) == ErrorCode.AUTH_INVALID_TOKEN
    assert _error(svc, b, 0) == ErrorCode.AUTH_INVALID_TOKEN


def test_own_password_change_clears_sessions(tmp_path):
    svc = _service(tmp_path)
    _login(svc, 0)
    _login(svc, 1)
    UserService(svc).change_own_password(_user(svc).id, PASSWORD, "NewPassword456!")
    assert _user(svc).refresh_sessions == []


def test_admin_password_change_clears_sessions(tmp_path):
    svc = _service(tmp_path)
    _login(svc, 0)
    UserService(svc).admin_update_user(_user(svc).id, {"password": "NewPassword456!"})
    assert _user(svc).refresh_sessions == []


def test_deleted_user_cannot_refresh(tmp_path):
    svc = _service(tmp_path)
    svc.create_user("keeper@test.io", PASSWORD, "admin")
    a = _login(svc, 0)
    UserService(svc).delete_user(_user(svc).id)
    assert _error(svc, a, 1) == ErrorCode.AUTH_INVALID_TOKEN


# --- 場景 8：升級前的卡 ----------------------------------------------------------


def test_legacy_card_converts_to_a_session(tmp_path):
    svc = _service(tmp_path)
    old = _legacy_token_for(svc, "legacy-jti")
    _legacy_setup(svc)
    new = _refresh(svc, old, 1)
    user = _user(svc)
    assert len(user.refresh_sessions) == 1
    session = user.refresh_sessions[0]
    assert _claims(new)["sid"] == session.sid
    assert session.legacy_jti == "legacy-jti"
    assert user.legacy_converted_at == BASE + 1
    assert user.refresh_token_jti is None
    assert user.refresh_token_exp is None


def test_legacy_card_again_within_grace_gets_the_converted_card(tmp_path):
    svc = _service(tmp_path)
    old = _legacy_token_for(svc, "legacy-jti")
    _legacy_setup(svc)
    first = _refresh(svc, old, 1)
    second = _refresh(svc, old, 1 + AUTH_REFRESH_GRACE_PERIOD_SEC)
    assert _claims(second)["jti"] == _claims(first)["jti"]
    assert _claims(second)["sid"] == _claims(first)["sid"]


def test_legacy_card_after_grace_is_reuse(tmp_path):
    svc = _service(tmp_path)
    old = _legacy_token_for(svc, "legacy-jti")
    _legacy_setup(svc)
    _refresh(svc, old, 1)
    assert _error(svc, old, 2 + AUTH_REFRESH_GRACE_PERIOD_SEC) == ErrorCode.AUTH_REFRESH_TOKEN_REUSE
    assert _user(svc).refresh_sessions == []


def test_other_card_without_sid_after_conversion_is_reuse(tmp_path):
    """攻擊者先拿偷到的舊卡轉換、真人後來帶別張沒有 sid 的卡：當成重用、全部作廢。"""
    svc = _service(tmp_path)
    stolen = _legacy_token_for(svc, "legacy-jti")
    _legacy_setup(svc)
    _refresh(svc, stolen, 1)
    other = _legacy_token_for(svc, "older-jti")
    assert _error(svc, other, 2) == ErrorCode.AUTH_REFRESH_TOKEN_REUSE
    assert _user(svc).refresh_sessions == []


def test_legacy_mismatch_before_conversion_clears_sessions_too(tmp_path):
    svc = _service(tmp_path)
    _legacy_setup(svc, "legacy-jti")
    _login(svc, 0)  # 升級後別處登入，已有一筆 session
    rotated_out = _legacy_token_for(svc, "rotated-out-jti")
    assert _error(svc, rotated_out, 1) == ErrorCode.AUTH_REFRESH_TOKEN_REUSE
    user = _user(svc)
    assert user.refresh_sessions == []
    assert user.refresh_token_jti is None


# --- 場景 9：超過 10 處 ---------------------------------------------------------


def test_eleventh_login_evicts_the_least_recently_used_session(tmp_path):
    svc = _service(tmp_path)
    tokens = [_login(svc, i) for i in range(MAX_REFRESH_SESSIONS)]
    tokens[0] = _refresh(svc, tokens[0], 50)  # 第一處最近剛用過
    _login(svc, 60)
    user = _user(svc)
    assert len(user.refresh_sessions) == MAX_REFRESH_SESSIONS
    # 被擠掉的是最久沒用的第二處：只回無效、不算重用，其他處照常
    assert _error(svc, tokens[1], 70) == ErrorCode.AUTH_INVALID_TOKEN
    assert len(_user(svc).refresh_sessions) == MAX_REFRESH_SESSIONS
    assert "sid" in _claims(_refresh(svc, tokens[0], 71))
    assert "sid" in _claims(_refresh(svc, tokens[2], 72))


def test_login_prunes_expired_sessions(tmp_path):
    svc = _service(tmp_path)
    users = svc._read_users()
    users[0].refresh_sessions = [
        RefreshSession(sid="old", jti="j", exp=BASE - 1, created_at=BASE - 100, last_used_at=BASE - 100),
    ]
    svc._write_users(users)
    _login(svc, 0)
    sessions = _user(svc).refresh_sessions
    assert len(sessions) == 1
    assert sessions[0].sid != "old"


# --- 判斷順序與奇怪的卡 ----------------------------------------------------------


def test_sid_that_is_not_a_string_is_invalid(tmp_path):
    svc = _service(tmp_path)
    good = _login(svc, 0)
    claims = _claims(good)
    bad = _signed({**claims, "sid": 123})
    assert _error(svc, bad, 1) == ErrorCode.AUTH_INVALID_TOKEN
    assert len(_user(svc).refresh_sessions) == 1


def test_unknown_sid_is_invalid_not_reuse(tmp_path):
    svc = _service(tmp_path)
    good = _login(svc, 0)
    forged = _signed({**_claims(good), "sid": str(uuid.uuid4())})
    assert _error(svc, forged, 1) == ErrorCode.AUTH_INVALID_TOKEN
    assert len(_user(svc).refresh_sessions) == 1


def test_suspension_is_checked_before_reuse(tmp_path):
    svc = _service(tmp_path)
    a = _login(svc, 0)
    _refresh(svc, a, 1)
    users = svc._read_users()
    users[0].status = "suspended"
    svc._write_users(users)
    assert _error(svc, a, 100) == ErrorCode.AUTH_INVALID_TOKEN
    assert len(_user(svc).refresh_sessions) == 1  # 沒有因為「重用」被清


def test_refresh_updates_last_active_at(tmp_path):
    svc = _service(tmp_path)
    a = _login(svc, 0)
    _refresh(svc, a, 77)
    assert _user(svc).last_active_at == BASE + 77


# --- 最晚到期時間（心跳、UserOut 共用） ---------------------------------------------


def _session(exp: int) -> RefreshSession:
    return RefreshSession(sid=str(uuid.uuid4()), jti="j", exp=exp, created_at=0, last_used_at=0)


@pytest.mark.parametrize(
    ("exps", "legacy", "expected"),
    [
        ([], None, None),
        ([], 0, None),
        ([], 500, 500),
        ([100, 300], None, 300),
        ([100, 300], 200, 300),
        ([100], 900, 900),
    ],
)
def test_latest_refresh_exp(exps, legacy, expected):
    assert latest_refresh_exp([_session(e) for e in exps], legacy) == expected


def test_user_latest_refresh_exp_uses_the_same_function():
    user = User(id="u", email="u@test.io", hashed_password="x", refresh_token_exp=10, refresh_sessions=[_session(20)])
    assert user.latest_refresh_exp() == 20


# --- 場景 10：心跳 -------------------------------------------------------------


@pytest.fixture
def heartbeat_client(tmp_path):
    svc = AuthService(users_file_path=str(tmp_path / "users.json"))
    svc.create_user("hb@test.io", PASSWORD)
    users = svc._read_users()
    users[0].owned_agents = ["SessionAgent"]
    svc._write_users(users)
    app.dependency_overrides[get_auth_service] = lambda: svc
    with TestClient(app) as client:
        yield client, svc
    app.dependency_overrides.clear()


def _awaken(client: TestClient):
    token = _signed({"type": "service", "sub": "heartbeat"})
    with patch.object(permission_service, "can_awaken", return_value=True), \
         patch("src.routers.heartbeat.get_active_brain", return_value="claude-x"):
        return client.post(
            "/v1/heartbeat/awaken",
            json={"token": "dummy", "agent_id": "SessionAgent"},
            headers={"X-Heartbeat-Token": token},
        )


def test_heartbeat_passes_when_owner_has_a_live_session(heartbeat_client):
    client, svc = heartbeat_client
    svc.authenticate_user("hb@test.io", PASSWORD)  # 只有 session，沒有舊欄位
    assert svc.get_user_by_email("hb@test.io").refresh_token_exp is None
    assert _awaken(client).status_code not in (401, 403)


def test_heartbeat_denied_when_every_session_expired(heartbeat_client):
    client, svc = heartbeat_client
    users = svc._read_users()
    users[0].refresh_sessions = [_session(BASE - 1000)]
    svc._write_users(users)
    assert _awaken(client).status_code == 403


# --- API 回應與個資匯出不帶 session ----------------------------------------------


def _user_with_sessions() -> User:
    return User(
        id="u1",
        email="me@test.io",
        hashed_password="x",
        refresh_token_exp=BASE + 10,
        refresh_sessions=[
            RefreshSession(sid="SID-SECRET", jti="JTI-SECRET", previous_jti="PREV-SECRET",
                           exp=BASE + 500, created_at=BASE, last_used_at=BASE, legacy_jti="LEGACY-SECRET"),
            _session(BASE + 100),
        ],
    )


SESSION_SECRETS = ("refresh_sessions", "SID-SECRET", "JTI-SECRET", "PREV-SECRET", "LEGACY-SECRET", "legacy_converted_at")


def test_me_reports_the_latest_expiry_and_no_session_details():
    user = _user_with_sessions()
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        with TestClient(app) as client:
            response = client.get("/v1/auth/me")
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200
    assert response.json()["refresh_token_exp"] == BASE + 500
    for marker in SESSION_SECRETS:
        assert marker not in response.text


def test_admin_users_report_the_latest_expiry_and_no_session_details():
    admin = AgentIdentity.for_role(agent_id="admin-id", role="admin", is_human=True, capabilities=[])
    service = MagicMock()
    service.get_users.return_value = [_user_with_sessions()]
    app.dependency_overrides[get_verified_identity] = lambda: admin
    app.dependency_overrides[get_user_service] = lambda: service
    try:
        with TestClient(app) as client:
            response = client.get("/v1/admin/users")
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200
    assert response.json()[0]["refresh_token_exp"] == BASE + 500
    for marker in SESSION_SECRETS:
        assert marker not in response.text


def test_gdpr_export_has_no_session_details():
    exported = repr(_sanitize_user(_user_with_sessions()))
    for marker in SESSION_SECRETS:
        assert marker not in exported


# --- 對抗式複審後補的 -----------------------------------------------------------


def test_no_second_rotation_within_grace_so_late_requests_are_not_reuse(tmp_path):
    """分頁 1 換卡後 30 秒內，分頁 3 帶新卡、分頁 2 帶舊卡晚到：都拿到同一張，不算重用。"""
    svc = _service(tmp_path)
    j0 = _login(svc, 0)
    j1 = _refresh(svc, j0, 1)  # 分頁 1：換卡
    from_new = _refresh(svc, j1, 2)  # 分頁 3：帶新卡，30 秒內不再換
    from_old = _refresh(svc, j0, 3)  # 分頁 2：帶舊卡晚到，走寬限
    assert _claims(from_new)["jti"] == _claims(j1)["jti"] == _claims(from_old)["jti"]
    session = _user(svc).refresh_sessions[0]
    assert session.rotated_at == BASE + 1
    # 過了寬限，帶目前這張照常換新
    later = _refresh(svc, from_new, 40)
    assert _claims(later)["jti"] != _claims(j1)["jti"]


def test_late_response_that_restores_the_card_still_refreshes_after_grace(tmp_path):
    """晚到的回應把 cookie 蓋回同一張卡：那張仍是目前的卡，過了寬限照常換新。"""
    svc = _service(tmp_path)
    j0 = _login(svc, 0)
    j1 = _refresh(svc, j0, 1)
    _refresh(svc, j1, 2)
    assert "sid" in _claims(_refresh(svc, j1, 3600))


def test_eleventh_login_in_the_same_second_keeps_the_new_session(tmp_path):
    svc = _service(tmp_path)
    for _ in range(MAX_REFRESH_SESSIONS):
        _login(svc, 0)
    newest = _login(svc, 0)
    assert len(_user(svc).refresh_sessions) == MAX_REFRESH_SESSIONS
    assert "sid" in _claims(_refresh(svc, newest, 1))


def test_new_session_is_kept_even_if_the_clock_went_back(tmp_path):
    svc = _service(tmp_path)
    users = svc._read_users()
    users[0].refresh_sessions = [
        RefreshSession(sid=f"s{i}", jti=f"j{i}", exp=BASE + 10**6, created_at=BASE + 1000, last_used_at=BASE + 1000)
        for i in range(MAX_REFRESH_SESSIONS)
    ]
    svc._write_users(users)
    newest = _login(svc, 0)
    sids = [s.sid for s in _user(svc).refresh_sessions]
    assert _claims(newest)["sid"] in sids
    assert len(sids) == MAX_REFRESH_SESSIONS


def test_login_in_the_same_browser_replaces_its_session(tmp_path):
    """同一個瀏覽器重新登入：原本那筆換成新的，被複製走的舊卡只回無效。"""
    svc = _service(tmp_path)
    first = _login(svc, 0)
    with at(10):
        second = svc.authenticate_user(EMAIL, PASSWORD, replaces_refresh_token=first)["refresh_token"]
    sessions = _user(svc).refresh_sessions
    assert [s.sid for s in sessions] == [_claims(second)["sid"]]
    assert _error(svc, first, 11) == ErrorCode.AUTH_INVALID_TOKEN
    assert "sid" in _claims(_refresh(svc, second, 12))


def test_login_with_another_users_card_leaves_that_user_alone(tmp_path):
    svc = _service(tmp_path)
    svc.create_user("other@test.io", PASSWORD)
    with at(0):
        others = svc.authenticate_user("other@test.io", PASSWORD)["refresh_token"]
    with at(1):
        svc.authenticate_user(EMAIL, PASSWORD, replaces_refresh_token=others)
    other = svc.get_user_by_email("other@test.io")
    assert other is not None
    assert len(other.refresh_sessions) == 1
    assert len(_user(svc).refresh_sessions) == 1


@pytest.mark.parametrize("cookie", ["", "not-a-jwt", None])
def test_login_with_an_unreadable_card_still_adds_a_session(tmp_path, cookie):
    svc = _service(tmp_path)
    _login(svc, 0)
    with at(1):
        svc.authenticate_user(EMAIL, PASSWORD, replaces_refresh_token=cookie)
    assert len(_user(svc).refresh_sessions) == 2


def test_login_endpoint_replaces_the_session_of_the_cookie_it_carries(tmp_path):
    svc = _service(tmp_path)
    first = _login(svc, 0)
    app.dependency_overrides[get_auth_service] = lambda: svc
    try:
        with TestClient(app) as client:
            client.cookies.set("refresh_token", first)
            response = client.post("/v1/auth/login", json={"email": EMAIL, "password": PASSWORD})
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200, response.text
    sessions = _user(svc).refresh_sessions
    assert len(sessions) == 1
    assert sessions[0].sid != _claims(first)["sid"]


def test_legacy_previous_card_within_old_grace_is_invalid_and_changes_nothing(tmp_path):
    """升級那一刻剛好在舊寬限內的上一張舊卡：只回無效，不轉換、不撤銷。"""
    svc = _service(tmp_path)
    users = svc._read_users()
    users[0].refresh_token_jti = "current-legacy"
    users[0].previous_refresh_jti = "previous-legacy"
    users[0].refresh_jti_rotated_at = BASE
    users[0].refresh_token_exp = BASE + 30 * 24 * 3600
    svc._write_users(users)
    previous = _legacy_token_for(svc, "previous-legacy")
    assert _error(svc, previous, 5) == ErrorCode.AUTH_INVALID_TOKEN
    user = _user(svc)
    assert user.refresh_sessions == []
    assert user.refresh_token_jti == "current-legacy"
    assert user.legacy_converted_at is None


def test_users_file_from_before_the_upgrade_reads_converts_and_writes_back(tmp_path):
    """直接寫一份沒有新欄位的 users.json：讀得進來、舊卡能轉換、寫回後有新欄位。"""
    svc = _service(tmp_path)
    path = tmp_path / "users.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    record = data["users"][0]
    for key in ("refresh_sessions", "legacy_converted_at"):
        record.pop(key, None)
    record["refresh_token_jti"] = "legacy-jti"
    record["refresh_token_exp"] = BASE + 30 * 24 * 3600
    path.write_text(json.dumps(data), encoding="utf-8")
    old = _legacy_token_for(svc, "legacy-jti")
    assert "sid" in _claims(_refresh(svc, old, 1))
    written = json.loads(path.read_text(encoding="utf-8"))["users"][0]
    assert len(written["refresh_sessions"]) == 1
    assert written["legacy_converted_at"] == BASE + 1
    assert written["refresh_token_jti"] is None


def test_me_reports_the_legacy_expiry_for_a_user_without_sessions():
    user = User(id="u1", email="me@test.io", hashed_password="x", refresh_token_exp=BASE + 77)
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        with TestClient(app) as client:
            response = client.get("/v1/auth/me")
    finally:
        app.dependency_overrides.clear()
    assert response.json()["refresh_token_exp"] == BASE + 77
