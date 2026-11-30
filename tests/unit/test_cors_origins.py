"""TDD — E#17：CORS 須放行 localhost / 127.0.0.1 / 私網 IP 開的 Touka 網頁。

原本精確字串比對只列 localhost:3000/3001，導致以 127.0.0.1 或區網 IP（手機/第二台裝置連
自架）開 UI 時所有 API 被瀏覽器 CORS 擋死。ADR-0337 收窄：只放行開在 Touka 網頁埠（CHAT_PORT，
沒設就是 3001）的本機與私網網頁，其他埠與 VS Code 擴充的網頁（vscode-webview://）不放行；
完整案例在 test_ui_origin_security.py。
"""
from __future__ import annotations

from unittest.mock import patch

from fastapi.testclient import TestClient
from src.main import app
from src.utils import ui_origin
from src.utils.ui_origin import build_ui_origin_policy


def _allow_origin(origin: str) -> str | None:
    default = build_ui_origin_policy("", None, "")
    with patch.object(ui_origin, "UI_ORIGIN_POLICY", default), TestClient(app) as client:
        resp = client.get("/health", headers={"Origin": origin})
    return resp.headers.get("access-control-allow-origin")


def test_cors_allows_localhost():
    assert _allow_origin("http://localhost:3001") == "http://localhost:3001"


def test_cors_allows_127_0_0_1():
    assert _allow_origin("http://127.0.0.1:3001") == "http://127.0.0.1:3001"


def test_cors_allows_private_lan_ip():
    assert _allow_origin("http://192.168.1.50:3001") == "http://192.168.1.50:3001"


def test_cors_blocks_vscode_webview():
    # ToukaIDE 從擴充本身帶 Bearer 打後端，網頁畫面不打；其他擴充的網頁也就拿不到（ADR-0337）
    assert _allow_origin("vscode-webview://abc123") is None


def test_cors_blocks_other_local_ports():
    assert _allow_origin("http://localhost:5173") is None
    assert _allow_origin("http://127.0.0.1:3000") is None


def test_cors_blocks_foreign_origin():
    assert _allow_origin("http://evil.example.com") is None
