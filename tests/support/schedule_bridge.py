"""排程頁走真的橋、真的 ToukaHeartbeat（同一個程序裡）；資料庫、帳號、排程檔都在 ``tmp_path``."""

import asyncio
import json
from pathlib import Path

import httpx
import jwt
import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi.testclient import TestClient
from src.core.security import AuthSecretManager
from src.main import app
from src.models.user import User
from src.routers import heartbeat as router
from src.services import agent_leftovers, auth_service, heartbeat_schedule_bridge
from src.utils import async_db
from src.utils.time_utils import get_current_epoch

from ToukaHeartbeat import awaken
from ToukaHeartbeat.proxy_client import ProxyClient
from ToukaHeartbeat.storage_service import StorageService
from ToukaHeartbeat.token_provider import StorageTokenProvider

SIGNING_KEY = "synthetic-heartbeat-bridge-signing-key"
SERVICE_SECRET = "synthetic-heartbeat-bridge-service"  # noqa: S105
ORIGIN = "http://heartbeat-fixture.invalid:8082"


@pytest.fixture
def bridge_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    users = [
        User(
            id="alice",
            email="alice@example.com",
            role="normal",
            owned_agents=["Alice"],
            hashed_password="unused",
        ),
        User(
            id="bob",
            email="bob@example.com",
            role="normal",
            owned_agents=["Bob"],
            hashed_password="unused",
        ),
        User(id="admin", email="admin@example.com", role="admin", hashed_password="unused"),
    ]
    users_path = tmp_path / "users.json"
    users_path.write_text(
        json.dumps({"users": [user.model_dump() for user in users]}), encoding="utf-8"
    )
    monkeypatch.setattr(auth_service, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(async_db, "get_db_path", lambda: tmp_path / "sessions.db")
    asyncio.run(async_db.init_db_async())
    monkeypatch.setattr(AuthSecretManager, "get_secret", staticmethod(lambda: SIGNING_KEY))
    monkeypatch.setattr(router, "HEARTBEAT_EXTERNAL_URL", ORIGIN)
    monkeypatch.setattr(router, "HEARTBEAT_TOKEN", SERVICE_SECRET)
    lock = asyncio.Lock()  # 有人等過的鎖綁著那個測試的事件迴圈：一個測試一把
    for module in (heartbeat_schedule_bridge, agent_leftovers):
        monkeypatch.setattr(module, "ONE_CHANGE_AT_A_TIME", lock)
    storage = StorageService(tmp_path / "heartbeat.json", env_token=SERVICE_SECRET)
    storage.save_config(
        {
            "heartbeat_token": SERVICE_SECRET,
            "schedules": [
                {"id": "alice-job", "agent_id": "Alice"},
                {"id": "bob-job", "agent_id": "Bob"},
            ],
        }
    )
    monkeypatch.setattr(awaken, "storage", storage)
    provider = StorageTokenProvider(storage)
    monkeypatch.setattr(awaken, "token_provider", provider)
    monkeypatch.setattr(awaken, "proxy_client", ProxyClient(provider))
    monkeypatch.setattr(awaken, "scheduler", AsyncIOScheduler(timezone=awaken.TAIPEI_TZ))
    requests = []
    controls = {}
    real_client = httpx.AsyncClient

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if controls.get("stall"):
                await asyncio.Event().wait()
            if controls.get("timeout"):
                raise httpx.ReadTimeout("owned_timeout", request=request)
            if controls.get("status"):
                return httpx.Response(controls["status"], request=request)
            if "status_reply" in controls and request.url.path == "/status":
                if controls["status_reply"] is None:
                    raise httpx.ConnectError("owned_status_down", request=request)
                return httpx.Response(200, request=request, **controls["status_reply"])
            hook = controls.get("before_mutation")
            if hook and request.method != "GET":
                hook()
            woken = request.url.path == "/v1/heartbeat/awaken"  # 反過來：Heartbeat 叫主程式
            target = controls["proxy"] if woken else awaken.app
            return await httpx.ASGITransport(app=target).handle_async_request(request)

    def client_factory(*args, **kwargs):
        assert kwargs.get("follow_redirects") is False
        assert "proxy" in controls or kwargs.get("timeout") is not None  # Heartbeat 送的時候才給
        return real_client(*args, **kwargs, transport=Transport())

    monkeypatch.setattr(httpx, "AsyncClient", client_factory)
    yield TestClient(app), storage, requests, controls, users_path


def auth(user: str = "alice", kind: str = "access") -> dict[str, str]:
    now = get_current_epoch()
    token = jwt.encode(
        {"sub": user, "type": kind, "iat": now, "exp": now + 3600}, SIGNING_KEY, algorithm="HS256"
    )
    return {"Authorization": f"Bearer {token}"}


def revision(client: TestClient, user: str = "alice") -> str:
    response = client.get("/v1/heartbeat/schedules", headers=auth(user))
    assert response.status_code == 200, response.text
    assert response.headers.get("ETag")
    return response.headers["ETag"]


def share(users_path: Path, soul: str = "Shared") -> None:
    """Alice 和 Bob 都是這個靈魂的主人."""
    contents = json.loads(users_path.read_text(encoding="utf-8"))
    for user in contents["users"][:2]:
        user["owned_agents"] = [*user["owned_agents"], soul]
    users_path.write_text(json.dumps(contents), encoding="utf-8")
