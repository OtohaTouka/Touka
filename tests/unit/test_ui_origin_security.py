"""其他埠的網頁拿不到登入卡（ui-origin，ADR-0337）.

改動前，後端對本機與私網「任意埠」放行帶憑證的跨來源請求，`/auth/refresh` 也不查來源：同一台
電腦其他埠的網頁（開發伺服器、下載來的網頁專案、代理人起的預覽頁）能帶 cookie 續期並讀到登入卡。

現在只信任 Touka 自己的網頁：本機名字或私網 IP、開在 Touka 網頁埠（``CHAT_PORT``，沒設就是
3001），加上明確設定的 ``UI_DEFAULT_URL`` 與 ``ALLOWED_ORIGINS`` 列的網址。瀏覽器放行（CORS）
與來源檢查（csrf_guard）共用 ``src.utils.ui_origin`` 這一份名單；登入、續期、登出、登出所有地方
這四個讀寫續期 cookie 的入口也先查來源（沒帶 Origin 的非瀏覽器呼叫照舊放行）。
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from src.config import MAX_REQUEST_BODY_BYTES, Settings
from src.core.exceptions import ToukaException
from src.main import app
from src.middleware.ui_origin_cors import UiOriginCORSMiddleware
from src.routers.auth import get_auth_service
from src.services.auth_service import AuthService
from src.utils import ui_origin
from src.utils.csrf_guard import require_trusted_origin, verify_origin
from src.utils.ports import parse_port, url_port
from src.utils.ui_origin import (
    DEFAULT_UI_PORT,
    build_ui_origin_policy,
    explicit_ui_default_url,
    is_ui_origin,
    log_ignored_settings,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from src.utils.ui_origin import UiOriginPolicy

EMAIL = "origin@test.io"
LOGIN_WORD = "Password123!"
DEFAULT = build_ui_origin_policy("", None, "")
OTHER_PORT = "http://localhost:5173"


@contextmanager
def policy(value: UiOriginPolicy) -> Iterator[None]:
    """讓 CORS 與來源檢查都改用指定的名單（兩邊在每次請求時才讀模組層的名單）。"""
    with patch.object(ui_origin, "UI_ORIGIN_POLICY", value):
        yield


# --- 名單：沒有任何設定時 --------------------------------------------------------------


@pytest.mark.parametrize("origin", [
    "http://localhost:3001",
    "http://127.0.0.1:3001",
    "http://[::1]:3001",
    "http://10.0.0.5:3001",
    "http://172.16.0.1:3001",
    "http://172.31.255.254:3001",
    "http://192.168.1.50:3001",
    "https://localhost:3001",
])
def test_default_list_trusts_the_ui_port_on_local_and_private_hosts(origin):
    assert DEFAULT_UI_PORT == 3001
    assert is_ui_origin(origin, DEFAULT)


@pytest.mark.parametrize("origin", [
    "http://localhost:3000",
    "http://127.0.0.1:5173",
    "http://localhost:8000",
    "http://192.168.1.50:3000",
    "http://localhost",
    "http://127.0.0.2:3001",
    "http://172.32.0.1:3001",
    "http://11.0.0.1:3001",
    "http://evil.example.com:3001",
    "vscode-webview://abc123",
    "null",
    "",
    None,
    "http://localhost:3001/",
    "http://user@localhost:3001",
    "http://localhost:3001?x=1",
    "ftp://localhost:3001",
    "http://localhost:99999",
    "http://localhost:0",
])
def test_default_list_refuses_other_ports_hosts_and_shapes(origin):
    assert not is_ui_origin(origin, DEFAULT)


def test_chat_port_replaces_the_default_port():
    custom = build_ui_origin_policy("3005", None, "")
    assert is_ui_origin("http://localhost:3005", custom)
    assert is_ui_origin("http://192.168.1.50:3005", custom)
    # 別的開發伺服器在 3000 被占時常自動跳到 3001：設了 CHAT_PORT 就不再信任 3001
    assert not is_ui_origin("http://localhost:3001", custom)


@pytest.mark.parametrize("bad", ["abc", "0", "70000", "true"])
def test_a_broken_chat_port_falls_back_to_3001_and_is_reported(bad):
    built = build_ui_origin_policy(bad, None, "")
    assert built.ports == frozenset({DEFAULT_UI_PORT})
    assert any("CHAT_PORT" in entry for entry in built.dropped)


def test_blank_settings_count_as_unset():
    assert build_ui_origin_policy("  ", "  ", " , ") == DEFAULT
    assert DEFAULT.dropped == ()


# --- 名單：明列的網址 ------------------------------------------------------------------


def test_listed_origins_are_normalized():
    built = build_ui_origin_policy(
        "",
        "https://Touka.Example.com:443/chat",
        "https://Chat.Example.com/, http://touka.lan:80, http://10.0.0.9:4000",
    )
    listed = ("https://touka.example.com", "https://chat.example.com", "http://touka.lan", "http://10.0.0.9:4000")
    for origin in listed:
        assert is_ui_origin(origin, built), origin
    for origin in ("https://chat.example.com:8443", "http://chat.example.com", "http://touka.lan:8080"):
        assert not is_ui_origin(origin, built), origin
    assert built.dropped == ()


def test_broken_listed_origins_are_dropped_and_never_open_everything():
    built = build_ui_origin_policy(
        "",
        None,
        "*, null, ftp://x.example.com, https://x.example.com/path, https://user@x.example.com, "
        "https://x.example.com?q=1, https://*.example.com, https://ok.example.com",
    )
    assert is_ui_origin("https://ok.example.com", built)
    for origin in ("https://anything.example.com", "null", "https://x.example.com", "ftp://x.example.com"):
        assert not is_ui_origin(origin, built), origin
    assert len(built.dropped) == 7
    assert all("ALLOWED_ORIGINS" in entry for entry in built.dropped)


def test_ui_default_url_counts_only_when_it_was_set(monkeypatch):
    monkeypatch.delenv("UI_DEFAULT_URL", raising=False)
    assert explicit_ui_default_url(Settings(_env_file=None)) is None
    explicit = Settings(_env_file=None, UI_DEFAULT_URL="http://touka.lan:4000")
    assert explicit_ui_default_url(explicit) == "http://touka.lan:4000"
    monkeypatch.setenv("UI_DEFAULT_URL", "http://10.0.0.9:4000")
    assert explicit_ui_default_url(Settings(_env_file=None)) == "http://10.0.0.9:4000"
    monkeypatch.setenv("UI_DEFAULT_URL", "")
    assert explicit_ui_default_url(Settings(_env_file=None)) is None


def test_ignored_settings_are_logged_with_how_to_fix(caplog):
    with caplog.at_level(logging.WARNING, logger="src.utils.ui_origin"):
        log_ignored_settings(build_ui_origin_policy("abc", None, "*"))
    text = caplog.text
    assert "CHAT_PORT" in text
    assert "ALLOWED_ORIGINS" in text
    with caplog.at_level(logging.WARNING, logger="src.utils.ui_origin"):
        caplog.clear()
        log_ignored_settings(DEFAULT)
    assert caplog.text == ""


def test_startup_log_names_the_trusted_web_port(caplog):
    # 網頁開在別的埠時預檢在 CORS 就被擋、後端沒有記錄，所以啟動時先記下信任哪個埠
    with caplog.at_level(logging.INFO, logger="src.utils.ui_origin"):
        log_ignored_settings(build_ui_origin_policy("4000", None, ""))
    assert "port 4000" in caplog.text
    assert "CHAT_PORT" in caplog.text


def test_the_module_list_without_settings_is_the_default():
    # conftest 清掉 CHAT_PORT、UI_DEFAULT_URL、ALLOWED_ORIGINS：沒有任何設定時，模組層的名單
    # 只有網頁埠 3001、沒有明列網址（UI_DEFAULT_URL 的預設值不算明確設定）
    assert ui_origin.UI_ORIGIN_POLICY.origins == frozenset()
    assert ui_origin.UI_ORIGIN_POLICY.ports == frozenset({DEFAULT_UI_PORT})
    with TestClient(app) as client:
        allowed = client.get("/health", headers={"Origin": "http://localhost:3001"})
        refused = client.get("/health", headers={"Origin": "http://localhost:3000"})
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:3001"
    assert "access-control-allow-origin" not in refused.headers


# --- 埠的解析（隔離層擋埠也用這兩個） ---------------------------------------------------


@pytest.mark.parametrize(("value", "expected"), [
    ("3001", 3001),
    (" 3001 ", 3001),
    ("+3001", 3001),
    ("3_001", 3001),
    (3001, 3001),
    ("65535", 65535),
    (True, None),
    (False, None),
    ("0", None),
    ("65536", None),
    ("abc", None),
    ("", None),
    (None, None),
])
def test_parse_port(value, expected):
    assert parse_port(value) == expected


@pytest.mark.parametrize(("url", "expected"), [
    ("http://touka-heartbeat:8082/trigger", 8082),
    ("http://localhost", None),  # 不補 scheme 的預設埠：補了隔離層會擋到 80／443
    ("https://localhost", None),
    ("http://localhost:0", None),
    ("http://localhost:99999", None),
    ("http://localhost:abc", None),
    ("", None),
    (None, None),
])
def test_url_port_only_reads_an_explicit_port(url, expected):
    assert url_port(url) == expected


# --- 瀏覽器放行（CORS）：打真的 app -------------------------------------------------------


def test_the_app_uses_only_the_ui_origin_cors_layer():
    layers = [m for m in app.user_middleware if "CORS" in m.cls.__name__]
    assert [m.cls for m in layers] == [UiOriginCORSMiddleware]
    assert tuple(layers[0].kwargs["allow_origins"]) == ()
    assert layers[0].kwargs["allow_origin_regex"] is None


@pytest.mark.parametrize(
    "origin", ["http://localhost:3001", "http://127.0.0.1:3001", "http://192.168.1.50:3001"]
)
def test_cors_answers_the_ui_port(origin):
    with policy(DEFAULT), TestClient(app) as client:
        preflight = client.options(
            "/v1/auth/refresh", headers={"Origin": origin, "Access-Control-Request-Method": "POST"}
        )
        simple = client.get("/health", headers={"Origin": origin})
    assert preflight.status_code == 200
    assert preflight.headers.get("access-control-allow-origin") == origin
    assert preflight.headers.get("access-control-allow-credentials") == "true"
    assert simple.headers.get("access-control-allow-origin") == origin
    assert "X-New-Auth-Token" in simple.headers.get("access-control-expose-headers", "")


@pytest.mark.parametrize(
    ("origin", "readable"), [("http://localhost:3001", True), (OTHER_PORT, False)]
)
def test_the_page_can_read_that_its_request_was_too_large(origin, readable):
    """太大的 413 也帶放行標頭：沒有的話網頁只看得到「連線異常」，不知道要切分（ADR-0264）."""
    with policy(DEFAULT), TestClient(app) as client:
        response = client.post(
            "/v1/ui/sessions",
            content=b"{}",
            headers={"Origin": origin, "Content-Length": str(MAX_REQUEST_BODY_BYTES + 1)},
        )
    assert response.status_code == 413
    allowed = response.headers.get("access-control-allow-origin")
    assert allowed == (origin if readable else None)


@pytest.mark.parametrize(
    "origin", [OTHER_PORT, "http://127.0.0.1:3000", "vscode-webview://abc123", "null"]
)
def test_cors_does_not_answer_other_ports(origin):
    with policy(DEFAULT), TestClient(app) as client:
        preflight = client.options(
            "/v1/auth/refresh", headers={"Origin": origin, "Access-Control-Request-Method": "POST"}
        )
        simple = client.get("/health", headers={"Origin": origin})
    # 沒有 allow-origin，瀏覽器整個回應都讀不到，包括首裝領卡（LDH）放在標頭裡的卡
    # （Starlette 不分來源都會加 expose-headers，那一行單獨存在沒有作用）
    assert "access-control-allow-origin" not in preflight.headers
    assert "access-control-allow-origin" not in simple.headers


def test_cors_never_opens_everything_even_with_a_star_setting():
    with policy(build_ui_origin_policy("", None, "*")), TestClient(app) as client:
        response = client.get("/health", headers={"Origin": "https://evil.example.com"})
    assert "access-control-allow-origin" not in response.headers


def test_cors_answers_listed_origins():
    listed = build_ui_origin_policy("", None, "https://chat.example.com")
    with policy(listed), TestClient(app) as client:
        response = client.get("/health", headers={"Origin": "https://chat.example.com"})
    assert response.headers.get("access-control-allow-origin") == "https://chat.example.com"


# --- 設定頁的來源檢查用同一份名單 --------------------------------------------------------


class _Request:
    def __init__(self, origin: str | None) -> None:
        self.headers = {} if origin is None else {"origin": origin}


def test_origin_checks_use_the_same_list():
    with policy(build_ui_origin_policy("", None, "https://chat.example.com")):
        for origin in ("http://localhost:3001", "http://192.168.1.50:3001", "http://[::1]:3001", "https://chat.example.com"):
            verify_origin(_Request(origin))
            require_trusted_origin(_Request(origin))
        verify_origin(_Request(None))  # 不是瀏覽器：照舊放行
        for origin in ("http://localhost:3000", OTHER_PORT, "null"):
            with pytest.raises(ToukaException):
                verify_origin(_Request(origin))
            with pytest.raises(ToukaException):
                require_trusted_origin(_Request(origin))
        with pytest.raises(ToukaException):
            require_trusted_origin(_Request(None))


# --- 四個讀寫續期 cookie 的入口 ---------------------------------------------------------


@pytest.fixture
def signed_in(tmp_path):
    svc = AuthService(users_file_path=str(tmp_path / "users.json"))
    svc.create_user(EMAIL, LOGIN_WORD)
    card = svc.authenticate_user(EMAIL, LOGIN_WORD)["refresh_token"]
    app.dependency_overrides[get_auth_service] = lambda: svc
    try:
        with policy(DEFAULT), TestClient(app) as client:
            client.cookies.set("refresh_token", card)
            yield client, svc
    finally:
        app.dependency_overrides.clear()


def _snapshot(svc: AuthService) -> tuple[object, ...]:
    user = svc.get_user_by_email(EMAIL)
    assert user is not None
    return tuple(s.model_dump() for s in user.refresh_sessions), user.tokens_revoked_at


COOKIE_ENDPOINTS = [
    f"{prefix}/auth/{name}"
    for prefix in ("", "/v1")
    for name in ("login", "refresh", "logout", "logout/all")
]


def _post(client: TestClient, path: str, origin: str | None):
    body = {"email": EMAIL, "password": LOGIN_WORD} if path.endswith("login") else None
    headers = {} if origin is None else {"Origin": origin}
    return client.post(path, json=body, headers=headers)


@pytest.mark.parametrize("path", COOKIE_ENDPOINTS)
def test_cookie_endpoints_refuse_other_ports_before_touching_anything(signed_in, path):
    client, svc = signed_in
    before = _snapshot(svc)
    response = _post(client, path, OTHER_PORT)
    assert response.status_code == 403
    assert "set-cookie" not in response.headers
    assert "access_token" not in response.text
    assert _snapshot(svc) == before


@pytest.mark.parametrize("path", COOKIE_ENDPOINTS)
@pytest.mark.parametrize("origin", [None, "http://localhost:3001"])
def test_cookie_endpoints_still_work_for_the_ui_and_non_browsers(signed_in, path, origin):
    client, _svc = signed_in
    response = _post(client, path, origin)
    assert response.status_code == 200, response.text


@pytest.mark.parametrize(("path", "limiter"), [
    ("/v1/auth/refresh", "refresh_rate_limiter"),
    ("/v1/auth/login", "login_rate_limiter"),
    ("/v1/auth/login", "login_source_limiter"),
])
def test_other_ports_do_not_use_up_the_rate_limits(signed_in, path, limiter):
    client, _svc = signed_in
    fake = MagicMock()
    with patch(f"src.routers.auth.{limiter}", fake):
        response = _post(client, path, OTHER_PORT)
    assert response.status_code == 403
    fake.is_allowed.assert_not_called()
    fake.record.assert_not_called()
