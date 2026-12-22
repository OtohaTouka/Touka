"""登出與停權加嚴（session-revoke PR A，ADR-0334 修訂）與只登出這裡、登出所有地方（PR B，ADR-0336）.

ADR-0334「之後另排」的三項：
- 停權或解除停權時撤銷這個帳號所有的續期卡並設水位：解除停權後，之前被偷的卡與登入卡都不會復活；
- 判定重用（卡被偷）時也設水位：攻擊者手上的登入卡立刻失效，殘留的升級前舊卡只回無效、不再反覆撤銷；
- 登出只在卡是「現存的一處」（過得了水位、sid 還在，或對得上的舊卡）時才動手。

PR B：``/auth/logout`` 只拿掉那一處、``/auth/logout/all`` 撤銷全部；access token 帶 sid，
那一處不在了就立刻失效。上半部 PR A 的登出測試直接呼叫 ``everywhere=True``（登出所有地方）。

時間：業務時鐘用 patch ``get_current_epoch`` 控制（auth_service 與 user_service 兩處一起），
起點 ``BASE`` 每題重取（``_clock_per_test``）。
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING
from unittest.mock import patch

import jwt
import pytest
from fastapi.testclient import TestClient
from src.config import AUTH_REFRESH_GRACE_PERIOD_SEC
from src.core.exceptions import ErrorCode, ToukaException
from src.core.security import AuthSecretManager
from src.main import app
from src.routers.auth import get_auth_service
from src.services.auth_service import MAX_REFRESH_SESSIONS, AuthService, access_token_is_stale
from src.services.permission_service import permission_service
from src.services.user_service import UserService
from src.utils.time_utils import get_current_epoch

if TYPE_CHECKING:
    from src.models.user import User

EMAIL = "revoke@test.io"
PASSWORD = "Password123!"
DAY = 24 * 3600
# 業務時鐘的起點；每題由 _clock_per_test 重取，不在模組載入時固定
BASE = 0
# 起點放在真的時鐘之前：發出的卡在 PyJWT（用真的時鐘驗 exp 與 iat，iat 在未來就拒收）
# 看來已經生效，登入卡（1 小時）也還有 59 分鐘才到期
CLOCK_LEAD_SEC = 60


@pytest.fixture(autouse=True)
def _clock_per_test() -> None:
    """每題重取業務時鐘的起點.

    以前在模組載入時取一次：全套 pytest 要跑一個多小時，輪到這個檔時，用那個起點發的
    登入卡（1 小時）可能已經過期，``/v1/auth/me`` 用真的時鐘驗就回 401。
    """
    global BASE
    BASE = int(get_current_epoch()) - CLOCK_LEAD_SEC


@contextmanager
def at(offset: int):
    """把業務時鐘固定在 BASE + offset 秒（登入、續期、管理員改帳號都看這個時鐘）。"""
    now = BASE + offset
    with patch("src.services.auth_service.get_current_epoch", return_value=now), \
         patch("src.services.user_service.get_current_epoch", return_value=now):
        yield


def _service(tmp_path) -> AuthService:
    svc = AuthService(users_file_path=str(tmp_path / "users.json"))
    svc.create_user(EMAIL, PASSWORD)
    return svc


def _tokens(svc: AuthService, offset: int = 0, replaces: str | None = None) -> dict[str, str]:
    with at(offset):
        return svc.authenticate_user(EMAIL, PASSWORD, replaces_refresh_token=replaces)


def _login(svc: AuthService, offset: int = 0) -> str:
    return _tokens(svc, offset)["refresh_token"]


def _refresh(svc: AuthService, token: str, offset: int) -> str:
    with at(offset):
        return svc.refresh_access_token(token)["refresh_token"]


def _error(svc: AuthService, token: str, offset: int) -> ErrorCode:
    with at(offset), pytest.raises(ToukaException) as exc:
        svc.refresh_access_token(token)
    return exc.value.code


def _user(svc: AuthService) -> User:
    user = svc.get_user_by_email(EMAIL)
    assert user is not None
    return user


def _claims(token: str) -> dict:
    return jwt.decode(token, options={"verify_signature": False})


def _signed(claims: dict) -> str:
    return jwt.encode(claims, AuthSecretManager.get_secret(), algorithm="HS256")


def _set(svc: AuthService, **fields) -> None:
    """直接改檔裡的欄位（模擬升級前就存在的狀態）。"""
    users = svc._read_users()
    for key, value in fields.items():
        setattr(users[0], key, value)
    svc._write_users(users)


def _admin_update(svc: AuthService, offset: int, data: dict) -> None:
    with at(offset):
        UserService(svc).admin_update_user(_user(svc).id, data)


def _logout(svc: AuthService, token: str | None, offset: int) -> bool:
    with at(offset):
        return svc.logout_with_refresh_token(token, everywhere=True)


def _legacy_card(svc: AuthService, jti: str, iat: int | None = None) -> str:
    issued = BASE if iat is None else iat  # 預設值不能寫 BASE：那會在定義時就固定
    claims = {"sub": _user(svc).id, "type": "refresh", "iat": issued, "exp": BASE + 30 * DAY}
    return _signed({**claims, "jti": jti})


def _no_iat_card(svc: AuthService, jti: str) -> str:
    """沒有 sid、刻意不帶 iat 的續期卡（簽章正確、還沒到期）。"""
    return _signed({"sub": _user(svc).id, "type": "refresh", "exp": BASE + 30 * DAY, "jti": jti})


# --- 停權與解除停權 ---------------------------------------------------------------


def test_suspension_revokes_every_session_and_sets_the_watermark(tmp_path):
    svc = _service(tmp_path)
    a = _login(svc, 0)
    _login(svc, 1)
    _admin_update(svc, 10, {"status": "suspended"})
    user = _user(svc)
    assert user.refresh_sessions == []
    assert user.tokens_revoked_at == BASE + 10
    _admin_update(svc, 20, {"status": "active"})
    assert _error(svc, a, 30) == ErrorCode.AUTH_INVALID_TOKEN


def test_old_access_token_stays_dead_after_unsuspension(tmp_path):
    svc = _service(tmp_path)
    access = _tokens(svc, 0)["access_token"]
    _admin_update(svc, 10, {"status": "suspended"})
    _admin_update(svc, 20, {"status": "active"})
    assert access_token_is_stale(_claims(access), _user(svc)) is True


def test_unsuspension_revokes_sessions_left_from_before_the_upgrade(tmp_path):
    """升級前就停權的帳號，session 還在；解除停權時一樣撤銷，被偷的卡不會復活。"""
    svc = _service(tmp_path)
    a = _login(svc, 0)
    _set(svc, status="suspended")
    assert _user(svc).refresh_sessions != []
    _admin_update(svc, 20, {"status": "active"})
    user = _user(svc)
    assert user.refresh_sessions == []
    assert user.tokens_revoked_at == BASE + 20
    assert _error(svc, a, 30) == ErrorCode.AUTH_INVALID_TOKEN


@pytest.mark.parametrize(
    "data", [{"display_name": "New name"}, {"status": "active"}, {"bio": "hi"}]
)
def test_saving_without_a_status_change_does_not_revoke(tmp_path, data):
    svc = _service(tmp_path)
    a = _login(svc, 0)
    _admin_update(svc, 10, data)
    user = _user(svc)
    assert len(user.refresh_sessions) == 1
    assert user.tokens_revoked_at is None
    assert _refresh(svc, a, 20)


def test_login_racing_a_suspension_leaves_no_session(tmp_path):
    """登入在鎖外驗密碼與停權；驗完、寫入前被停權時，這次登入作廢、不留 session。"""
    svc = _service(tmp_path)
    original_verify = svc.verify_password

    def verify_then_suspend(plain: str, hashed: str) -> bool:
        ok = original_verify(plain, hashed)
        _set(svc, status="suspended")  # 管理員在這一刻停權（鎖外的檢查已經看過「啟用」）
        return ok

    with patch.object(svc, "verify_password", side_effect=verify_then_suspend), at(0), \
         pytest.raises(ToukaException) as exc:
        svc.authenticate_user(EMAIL, PASSWORD)
    assert exc.value.code == ErrorCode.AUTH_INVALID_CREDENTIALS
    assert _user(svc).refresh_sessions == []


def test_login_is_refused_when_the_watermark_is_ahead_of_the_clock(tmp_path, caplog):
    """時鐘曾經快過頭時寫下的水位：登入作廢，不發一出生就失效的卡、不留永遠用不了的 session。"""
    svc = _service(tmp_path)
    _set(svc, tokens_revoked_at=BASE + 5)
    with at(0), pytest.raises(ToukaException) as exc:
        svc.authenticate_user(EMAIL, PASSWORD)
    assert exc.value.code == ErrorCode.AUTH_INVALID_CREDENTIALS
    assert _user(svc).refresh_sessions == []
    assert "watermark is ahead of the clock" in caplog.text
    assert _login(svc, 5)  # 時間追上水位（同秒放行）就能登入


# --- 判定重用時設水位 -------------------------------------------------------------


def test_reuse_sets_the_watermark_so_the_thiefs_access_token_dies(tmp_path):
    svc = _service(tmp_path)
    tokens = _tokens(svc, 0)
    _refresh(svc, tokens["refresh_token"], 2)
    reuse_at = 2 + AUTH_REFRESH_GRACE_PERIOD_SEC + 1
    assert _error(svc, tokens["refresh_token"], reuse_at) == ErrorCode.AUTH_REFRESH_TOKEN_REUSE
    user = _user(svc)
    assert user.tokens_revoked_at == BASE + reuse_at
    assert access_token_is_stale(_claims(tokens["access_token"]), user) is True


def test_leftover_legacy_card_after_reuse_is_invalid_and_does_not_revoke_again(tmp_path):
    """轉換過的帳號：別張沒有 sid 的舊卡第一次被判重用。

    重新登入後再拿來，只回無效，新登入不受影響。
    """
    svc = _service(tmp_path)
    _set(svc, refresh_token_jti="legacy-a", refresh_token_exp=BASE + 30 * DAY)
    _refresh(svc, _legacy_card(svc, "legacy-a"), 1)  # 轉換
    other = _legacy_card(svc, "legacy-b")
    assert _error(svc, other, 100) == ErrorCode.AUTH_REFRESH_TOKEN_REUSE
    fresh = _login(svc, 101)
    assert _error(svc, other, 102) == ErrorCode.AUTH_INVALID_TOKEN
    assert len(_user(svc).refresh_sessions) == 1
    assert _refresh(svc, fresh, 103)


def test_login_in_the_same_second_as_the_reuse_still_works(tmp_path):
    svc = _service(tmp_path)
    a = _login(svc, 0)
    _refresh(svc, a, 2)
    reuse_at = 2 + AUTH_REFRESH_GRACE_PERIOD_SEC + 1
    _error(svc, a, reuse_at)
    fresh = _tokens(svc, reuse_at)
    assert access_token_is_stale(_claims(fresh["access_token"]), _user(svc)) is False
    assert _refresh(svc, fresh["refresh_token"], reuse_at + 1)


def test_revoking_never_lowers_an_existing_watermark(tmp_path):
    """已有較晚的水位（例如時鐘往回跳）時，撤銷全部不把水位往回拉。

    重用的路徑在水位閘之後才走到（較晚的水位會先把卡擋成無效），所以用停權這條直接撤銷的路徑驗。
    """
    svc = _service(tmp_path)
    _login(svc, 0)
    _set(svc, tokens_revoked_at=BASE + 500)
    _admin_update(svc, 10, {"status": "suspended"})
    assert _user(svc).tokens_revoked_at == BASE + 500


# --- 沒有 iat 的卡遇到水位（P3：fail-closed） --------------------------------------


def test_card_without_iat_still_converts_when_no_watermark_is_set(tmp_path):
    """對照組：水位沒設時，對得上舊欄位的無 iat 舊卡照常轉換、續期（升級相容）。"""
    svc = _service(tmp_path)
    _set(svc, refresh_token_jti="old-1", refresh_token_exp=BASE + 30 * DAY)
    assert _refresh(svc, _no_iat_card(svc, "old-1"), 10)
    assert len(_user(svc).refresh_sessions) == 1


def test_card_without_iat_is_refused_once_a_watermark_is_set(tmp_path):
    """水位已設時，沒有 iat 的卡說不出自己簽在水位之後：續期只回無效、登出也不算數。"""
    svc = _service(tmp_path)
    legacy_jti = "old-1"
    _set(svc, refresh_token_jti=legacy_jti, refresh_token_exp=BASE + 30 * DAY,
         tokens_revoked_at=BASE + 5)
    card = _no_iat_card(svc, legacy_jti)
    assert _error(svc, card, 10) == ErrorCode.AUTH_INVALID_TOKEN
    assert _user(svc).refresh_sessions == []
    assert _logout(svc, card, 11) is False
    assert _user(svc).refresh_token_jti == legacy_jti


def test_card_without_iat_after_password_change_does_not_revoke_everything(tmp_path):
    """轉換過、改過密碼的帳號：拿沒有 iat 的卡來續期只回無效，不會被當成重用把人登出所有地方。"""
    svc = _service(tmp_path)
    _set(svc, legacy_converted_at=BASE)
    with at(5):
        UserService(svc).change_own_password(_user(svc).id, PASSWORD, "NewPassword456!")
    with at(10):
        svc.authenticate_user(EMAIL, "NewPassword456!")
    assert len(_user(svc).refresh_sessions) == 1
    card = _no_iat_card(svc, "stolen-old")
    assert _error(svc, card, 20) == ErrorCode.AUTH_INVALID_TOKEN
    assert len(_user(svc).refresh_sessions) == 1


# --- 登出要驗卡 -------------------------------------------------------------------


def test_logout_with_a_live_card_revokes_everything(tmp_path):
    svc = _service(tmp_path)
    a = _login(svc, 0)
    b = _login(svc, 1)
    assert _logout(svc, a, 10) is True
    user = _user(svc)
    assert user.refresh_sessions == []
    assert user.tokens_revoked_at == BASE + 10
    assert _error(svc, b, 11) == ErrorCode.AUTH_INVALID_TOKEN


def test_logout_with_a_card_whose_session_is_gone_does_nothing(tmp_path):
    """那一處重新登入後，手上留下的舊卡不能再把你登出。"""
    svc = _service(tmp_path)
    old = _login(svc, 0)
    _tokens(svc, 1, replaces=old)  # 同一個瀏覽器重新登入，換掉原本那筆
    other = _login(svc, 2)
    assert _logout(svc, old, 10) is False
    user = _user(svc)
    assert len(user.refresh_sessions) == 2
    assert user.tokens_revoked_at is None
    assert _refresh(svc, other, 11)


def test_logout_with_a_card_from_before_the_watermark_does_nothing(tmp_path):
    svc = _service(tmp_path)
    a = _login(svc, 0)
    _set(svc, tokens_revoked_at=BASE + 5)  # 卡（iat == BASE）在水位之前
    assert _logout(svc, a, 10) is False
    assert len(_user(svc).refresh_sessions) == 1


def test_logout_with_a_sid_that_is_not_a_string_does_nothing(tmp_path):
    svc = _service(tmp_path)
    a = _login(svc, 0)
    forged = _signed({**_claims(a), "sid": 123})
    assert _logout(svc, forged, 10) is False
    assert len(_user(svc).refresh_sessions) == 1


def test_logout_with_this_devices_older_copy_still_counts(tmp_path):
    """同一處被換掉的舊副本，sid 還在：可以登出（和拿去續期被判重用的結果相同，接受的限制）。"""
    svc = _service(tmp_path)
    a = _login(svc, 0)
    _refresh(svc, a, 2)
    assert _logout(svc, a, 100) is True
    assert _user(svc).refresh_sessions == []


@pytest.mark.parametrize("bad", [None, "", "not-a-jwt"])
def test_logout_without_a_readable_card_does_nothing(tmp_path, bad):
    svc = _service(tmp_path)
    _login(svc, 0)
    assert _logout(svc, bad, 10) is False
    assert len(_user(svc).refresh_sessions) == 1


def test_logout_with_an_expired_or_non_refresh_card_does_nothing(tmp_path):
    svc = _service(tmp_path)
    a = _login(svc, 0)
    claims = _claims(a)
    expired = _signed({**claims, "exp": BASE - 10})
    access_type = _signed({**claims, "type": "access"})
    assert _logout(svc, expired, 10) is False
    assert _logout(svc, access_type, 10) is False
    assert len(_user(svc).refresh_sessions) == 1


def test_logout_with_another_users_card_shape_does_nothing(tmp_path):
    svc = _service(tmp_path)
    a = _login(svc, 0)
    stranger = _signed({**_claims(a), "sub": "no-such-user"})
    assert _logout(svc, stranger, 10) is False
    assert len(_user(svc).refresh_sessions) == 1


def test_logout_with_an_unconverted_legacy_card_counts(tmp_path):
    svc = _service(tmp_path)
    _set(svc, refresh_token_jti="legacy-a", refresh_token_exp=BASE + 30 * DAY)
    assert _logout(svc, _legacy_card(svc, "legacy-a"), 10) is True
    user = _user(svc)
    assert user.refresh_token_jti is None
    assert user.tokens_revoked_at == BASE + 10


def test_logout_with_a_legacy_card_after_a_password_change_does_nothing(tmp_path):
    """改密碼只清 refresh_token_exp、不清 jti：那張舊卡不能再拿來登出。"""
    svc = _service(tmp_path)
    _set(svc, refresh_token_jti="legacy-a", refresh_token_exp=None)
    _login(svc, 1)
    assert _logout(svc, _legacy_card(svc, "legacy-a"), 10) is False
    assert len(_user(svc).refresh_sessions) == 1


def test_logout_with_a_different_legacy_card_does_nothing(tmp_path):
    svc = _service(tmp_path)
    _set(svc, refresh_token_jti="legacy-a", refresh_token_exp=BASE + 30 * DAY)
    assert _logout(svc, _legacy_card(svc, "legacy-other"), 10) is False
    untouched = "legacy-a"
    assert _user(svc).refresh_token_jti == untouched


def test_logout_with_a_converted_legacy_card_counts(tmp_path):
    svc = _service(tmp_path)
    _set(svc, refresh_token_jti="legacy-a", refresh_token_exp=BASE + 30 * DAY)
    legacy = _legacy_card(svc, "legacy-a")
    _refresh(svc, legacy, 1)  # 轉換成 session（legacy_jti == "legacy-a"）
    assert _logout(svc, legacy, 10) is True
    assert _user(svc).refresh_sessions == []


def test_logout_with_another_legacy_card_after_conversion_does_nothing(tmp_path):
    """帳號轉換之後，另一張沒有 sid 的舊卡對不上任何 legacy_jti，舊欄位也已清掉：不算現存的一處。"""
    svc = _service(tmp_path)
    _set(svc, refresh_token_jti="legacy-a", refresh_token_exp=BASE + 30 * DAY)
    _refresh(svc, _legacy_card(svc, "legacy-a"), 1)  # 轉換
    assert _logout(svc, _legacy_card(svc, "legacy-b"), 10) is False
    assert len(_user(svc).refresh_sessions) == 1
    assert _user(svc).tokens_revoked_at is None


def test_suspended_account_can_still_log_out(tmp_path):
    """升級前就停權、session 還在的帳號：登出照樣撤銷（停權不擋登出）。"""
    svc = _service(tmp_path)
    a = _login(svc, 0)
    _set(svc, status="suspended")
    assert _logout(svc, a, 10) is True
    assert _user(svc).refresh_sessions == []


# --- 登出端點 -----------------------------------------------------------------------


@pytest.fixture
def client_for(tmp_path):
    svc = _service(tmp_path)
    app.dependency_overrides[get_auth_service] = lambda: svc
    try:
        with TestClient(app) as client:
            yield client, svc
    finally:
        app.dependency_overrides.clear()


def test_logout_endpoint_reports_revoked_and_clears_the_cookie(client_for):
    client, svc = client_for
    card = _login(svc, 0)
    client.cookies.set("refresh_token", card)
    response = client.post("/v1/auth/logout")
    assert response.status_code == 200
    assert response.json() == {"message": "Logged out", "revoked": True}
    assert "refresh_token=" in response.headers.get("set-cookie", "")
    assert _user(svc).refresh_sessions == []


def test_logout_endpoint_with_a_dead_card_still_clears_the_cookie(client_for):
    client, svc = client_for
    old = _login(svc, 0)
    _tokens(svc, 1, replaces=old)
    client.cookies.set("refresh_token", old)
    response = client.post("/v1/auth/logout")
    assert response.status_code == 200
    assert response.json() == {"message": "Logged out", "revoked": False}
    assert "refresh_token=" in response.headers.get("set-cookie", "")
    assert len(_user(svc).refresh_sessions) == 1


def test_logout_endpoint_without_a_cookie_reports_not_revoked(client_for):
    client, _svc = client_for
    response = client.post("/v1/auth/logout")
    assert response.status_code == 200
    assert response.json() == {"message": "Logged out", "revoked": False}


def test_logout_response_is_a_declared_model():
    schema = app.openapi()["paths"]["/v1/auth/logout"]["post"]["responses"]["200"]
    ref = schema["content"]["application/json"]["schema"]["$ref"]
    assert ref.endswith("/LogoutResult")


# --- 只登出這一處、登出所有地方（session-revoke PR B，ADR-0336） ----------------------


def _logout_here(svc: AuthService, token: str | None, offset: int) -> bool:
    with at(offset):
        return svc.logout_with_refresh_token(token, everywhere=False)


def _stale(svc: AuthService, access: str) -> bool:
    return access_token_is_stale(_claims(access), _user(svc))


def test_access_token_carries_the_same_sid_as_the_refresh_token(tmp_path):
    svc = _service(tmp_path)
    tokens = _tokens(svc, 0)
    assert _claims(tokens["access_token"])["sid"] == _claims(tokens["refresh_token"])["sid"]
    rotated = _refresh_pair(svc, tokens["refresh_token"], 100)
    assert _claims(rotated["access_token"])["sid"] == _claims(tokens["refresh_token"])["sid"]


def _refresh_pair(svc: AuthService, token: str, offset: int) -> dict[str, str]:
    with at(offset):
        return svc.refresh_access_token(token)


def test_logout_here_removes_only_this_session_and_its_access_token(tmp_path):
    svc = _service(tmp_path)
    a = _tokens(svc, 0)
    b = _tokens(svc, 1)
    assert _logout_here(svc, a["refresh_token"], 10) is True
    user = _user(svc)
    assert [s.sid for s in user.refresh_sessions] == [_claims(b["refresh_token"])["sid"]]
    assert user.tokens_revoked_at is None  # 不設全域水位
    assert _stale(svc, a["access_token"]) is True  # 這處的登入卡立刻失效
    assert _stale(svc, b["access_token"]) is False  # 別處不受影響
    assert _error(svc, a["refresh_token"], 11) == ErrorCode.AUTH_INVALID_TOKEN
    assert _refresh(svc, b["refresh_token"], 12)


def test_logout_here_with_a_dead_card_does_nothing(tmp_path):
    svc = _service(tmp_path)
    old = _login(svc, 0)
    _tokens(svc, 1, replaces=old)
    other = _login(svc, 2)
    assert _logout_here(svc, old, 10) is False
    assert len(_user(svc).refresh_sessions) == 2
    assert _refresh(svc, other, 11)


def test_logout_here_with_an_unconverted_legacy_card_clears_only_the_legacy_fields(tmp_path):
    svc = _service(tmp_path)
    _set(svc, refresh_token_jti="legacy-a", refresh_token_exp=BASE + 30 * DAY)
    other = _login(svc, 1)
    assert _logout_here(svc, _legacy_card(svc, "legacy-a"), 10) is True
    user = _user(svc)
    assert user.refresh_token_jti is None
    assert user.refresh_token_exp is None
    assert len(user.refresh_sessions) == 1
    assert user.tokens_revoked_at is None
    assert _refresh(svc, other, 11)


def test_logout_here_with_a_converted_legacy_card_removes_that_session(tmp_path):
    svc = _service(tmp_path)
    _set(svc, refresh_token_jti="legacy-a", refresh_token_exp=BASE + 30 * DAY)
    legacy = _legacy_card(svc, "legacy-a")
    _refresh(svc, legacy, 1)  # 轉換成 session（legacy_jti == "legacy-a"）
    other = _login(svc, 2)
    assert _logout_here(svc, legacy, 10) is True
    user = _user(svc)
    assert len(user.refresh_sessions) == 1
    assert all(s.legacy_jti is None for s in user.refresh_sessions)
    assert _refresh(svc, other, 11)


def test_access_token_with_an_unknown_or_non_string_sid_is_stale(tmp_path):
    svc = _service(tmp_path)
    access = _tokens(svc, 0)["access_token"]
    claims = _claims(access)
    user = _user(svc)
    assert access_token_is_stale({**claims, "sid": "not-a-session"}, user) is True
    assert access_token_is_stale({**claims, "sid": 123}, user) is True
    assert access_token_is_stale({**claims, "sid": None}, user) is True


def test_an_evicted_place_loses_its_access_token_at_once(tmp_path):
    """第 11 處登入擠掉最久沒用的那處：那處手上的登入卡立刻失效。

    ADR-0334 決定 2 原本讓它最多再活 1 小時。
    """
    svc = _service(tmp_path)
    first = _tokens(svc, 0)
    for offset in range(1, MAX_REFRESH_SESSIONS):
        _tokens(svc, offset)
    assert _stale(svc, first["access_token"]) is False
    newest = _tokens(svc, MAX_REFRESH_SESSIONS)
    assert _stale(svc, first["access_token"]) is True
    assert _stale(svc, newest["access_token"]) is False


def test_access_token_without_a_sid_still_only_checks_the_watermark(tmp_path):
    """升級前發的 access token 沒有 sid（最多 1 小時）：照舊只看水位，升級不會把人登出。"""
    svc = _service(tmp_path)
    claims = {k: v for k, v in _claims(_tokens(svc, 0)["access_token"]).items() if k != "sid"}
    assert access_token_is_stale(claims, _user(svc)) is False
    _set(svc, tokens_revoked_at=BASE + 5)
    assert access_token_is_stale(claims, _user(svc)) is True


def test_logout_here_endpoint_keeps_the_other_browser(client_for):
    client, svc = client_for
    a = _tokens(svc, 0)
    b = _tokens(svc, 1)
    client.cookies.set("refresh_token", a["refresh_token"])
    response = client.post("/v1/auth/logout")
    assert response.status_code == 200
    assert response.json() == {"message": "Logged out", "revoked": True}
    assert "refresh_token=" in response.headers.get("set-cookie", "")
    client.cookies.clear()
    gone = client.get("/v1/auth/me", headers={"Authorization": f"Bearer {a['access_token']}"})
    still = client.get("/v1/auth/me", headers={"Authorization": f"Bearer {b['access_token']}"})
    assert gone.status_code == 401
    assert still.status_code == 200
    assert len(_user(svc).refresh_sessions) == 1


def test_logout_all_endpoint_logs_out_every_browser(client_for):
    client, svc = client_for
    a = _tokens(svc, 0)
    b = _tokens(svc, 1)
    client.cookies.set("refresh_token", a["refresh_token"])
    response = client.post("/v1/auth/logout/all")
    assert response.status_code == 200
    assert response.json() == {"message": "Logged out", "revoked": True}
    assert "refresh_token=" in response.headers.get("set-cookie", "")
    client.cookies.clear()
    other = client.get("/v1/auth/me", headers={"Authorization": f"Bearer {b['access_token']}"})
    assert other.status_code == 401
    user = _user(svc)
    assert user.refresh_sessions == []
    assert user.tokens_revoked_at is not None


def test_logout_all_endpoint_with_a_dead_card_does_nothing(client_for):
    client, svc = client_for
    old = _login(svc, 0)
    _tokens(svc, 1, replaces=old)
    client.cookies.set("refresh_token", old)
    response = client.post("/v1/auth/logout/all")
    assert response.status_code == 200
    assert response.json() == {"message": "Logged out", "revoked": False}
    assert len(_user(svc).refresh_sessions) == 1
    assert _user(svc).tokens_revoked_at is None


def test_both_logouts_have_v1_parity_and_a_declared_model():
    paths = app.openapi()["paths"]
    for path in ("/v1/auth/logout", "/auth/logout", "/v1/auth/logout/all", "/auth/logout/all"):
        schema = paths[path]["post"]["responses"]["200"]["content"]["application/json"]["schema"]
        assert schema["$ref"].endswith("/LogoutResult")


# --- 心跳：停權中的擁有者 -----------------------------------------------------------


@pytest.fixture
def heartbeat_client(tmp_path):
    svc = AuthService(users_file_path=str(tmp_path / "users.json"))
    svc.create_user("hb@test.io", PASSWORD)
    users = svc._read_users()
    users[0].owned_agents = ["RevokeAgent"]
    svc._write_users(users)
    app.dependency_overrides[get_auth_service] = lambda: svc
    try:
        with TestClient(app) as client:
            yield client, svc
    finally:
        app.dependency_overrides.clear()


def _awaken(client: TestClient):
    token = _signed({"type": "service", "sub": "heartbeat"})
    with patch.object(permission_service, "can_awaken", return_value=True), \
         patch("src.routers.heartbeat.get_active_brain", return_value="claude-x"):
        return client.post(
            "/v1/heartbeat/awaken",
            json={"token": "dummy", "agent_id": "RevokeAgent"},
            headers={"X-Heartbeat-Token": token},
        )


def test_heartbeat_denied_for_a_suspended_owner_with_a_live_session(heartbeat_client, caplog):
    client, svc = heartbeat_client
    svc.authenticate_user("hb@test.io", PASSWORD)
    users = svc._read_users()
    users[0].status = "suspended"  # 升級前就停權：session 還在
    svc._write_users(users)
    assert svc.get_user_by_email("hb@test.io").latest_refresh_exp()
    assert _awaken(client).status_code == 403
    # 日誌寫停權，不寫成卡過期（拒絕原因仍記 owner_login_expired）
    assert "is suspended" in caplog.text
    assert "refresh token expired" not in caplog.text


def test_heartbeat_still_passes_for_an_active_owner(heartbeat_client):
    client, svc = heartbeat_client
    svc.authenticate_user("hb@test.io", PASSWORD)
    assert _awaken(client).status_code not in (401, 403)
