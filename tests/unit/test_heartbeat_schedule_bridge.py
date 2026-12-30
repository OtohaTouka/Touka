"""Synthetic human JWT -> Proxy bridge -> real HB service auth and transactions."""

import asyncio
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import jwt
import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi.testclient import TestClient
from src.core.exceptions import ToukaException
from src.core.security import AuthSecretManager
from src.main import app
from src.models.user import User
from src.routers import heartbeat as router
from src.services import auth_service
from src.services import heartbeat_schedule_bridge as bridge_module
from src.utils import ui_origin
from src.utils.time_utils import get_current_epoch

from ToukaHeartbeat import awaken
from ToukaHeartbeat.proxy_client import ProxyClient
from ToukaHeartbeat.storage_service import StorageService
from ToukaHeartbeat.token_provider import StorageTokenProvider

SIGNING_KEY = "synthetic-heartbeat-bridge-signing-key"
SERVICE_SECRET = "synthetic-heartbeat-bridge-service"  # noqa: S105
ORIGIN = "http://heartbeat-fixture.invalid:8082"
REPO_ROOT = Path(__file__).resolve().parents[2]
_COMPOSE_DEFAULT = re.compile(r"HEARTBEAT_EXTERNAL_URL=\$\{HEARTBEAT_INTERNAL_URL:-([^}]+)\}")
_ROOT_EXAMPLE_VALUE = re.compile(r"^HEARTBEAT_INTERNAL_URL=(\S+)$", re.MULTILINE)
_PROXY_EXAMPLE_COMMENT = re.compile(r"^# HEARTBEAT_EXTERNAL_URL=(\S+)$", re.MULTILINE)
# Every place that ships a value for the Proxy's Heartbeat address.
_SHIPPED_ADDRESSES = (
    ("docker-compose.yml", _COMPOSE_DEFAULT),
    ("docker-compose.ghcr.yml", _COMPOSE_DEFAULT),
    (".env.example", _ROOT_EXAMPLE_VALUE),
    ("ToukaProxy/.env.example", _PROXY_EXAMPLE_COMMENT),
)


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
    monkeypatch.setattr(AuthSecretManager, "get_secret", staticmethod(lambda: SIGNING_KEY))
    monkeypatch.setattr(router, "HEARTBEAT_EXTERNAL_URL", ORIGIN)
    monkeypatch.setattr(router, "HEARTBEAT_TOKEN", SERVICE_SECRET)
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
            return await httpx.ASGITransport(app=awaken.app).handle_async_request(request)

    def client_factory(*args, **kwargs):
        assert kwargs.get("follow_redirects") is False
        assert kwargs.get("timeout") is not None
        return real_client(*args, **kwargs, transport=Transport())

    monkeypatch.setattr(httpx, "AsyncClient", client_factory)
    yield TestClient(app), storage, requests, controls, users_path


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
async def test_outbound_has_overall_deadline_and_is_not_retried(
    bridge_app, monkeypatch, method
) -> None:
    _client, _storage, requests, controls, _users_path = bridge_app
    controls["stall"] = True
    monkeypatch.setattr(bridge_module, "_OUTBOUND_TIMEOUT_SECONDS", 0.001, raising=False)
    bridge = bridge_module.HeartbeatScheduleBridge(ORIGIN, SERVICE_SECRET, lambda _agent: True)
    with pytest.raises(ToukaException) as error:
        await asyncio.wait_for(bridge._request(method), timeout=0.2)
    expected = "HEARTBEAT_UPSTREAM_FAILED" if method == "GET" else "HEARTBEAT_OUTCOME_UNKNOWN"
    assert error.value.code.value == expected
    assert len(requests) == 1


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


def test_the_web_page_can_read_the_revision_and_send_it_back(bridge_app, monkeypatch) -> None:
    """The page is on another port, so the browser hides every header we do not expose."""
    default_policy = ui_origin.build_ui_origin_policy("", None, "")
    monkeypatch.setattr(ui_origin, "UI_ORIGIN_POLICY", default_policy)
    client = bridge_app[0]
    page = {"Origin": "http://localhost:3001"}
    listed = client.get("/v1/heartbeat/schedules", headers={**auth(), **page})
    assert listed.status_code == 200, listed.text
    assert listed.headers["ETag"]
    assert listed.headers["access-control-allow-origin"] == page["Origin"]
    assert "ETag" in listed.headers["access-control-expose-headers"].split(", ")
    ask = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "if-match"}
    preflight = client.options("/v1/heartbeat/schedules", headers={**page, **ask})
    assert preflight.status_code == 200, preflight.text
    assert "if-match" in preflight.headers["access-control-allow-headers"].lower()


@pytest.mark.parametrize(
    ("user", "expected"),
    [("alice", {"alice-job"}), ("bob", {"bob-job"}), ("admin", {"alice-job", "bob-job"})],
)
def test_human_list_uses_fresh_ownership_and_only_forwards_service_secret(
    bridge_app, user, expected
) -> None:
    client, storage, requests, _controls, _users_path = bridge_app
    before = storage.config_file.read_bytes()
    response = client.get("/v1/heartbeat/schedules", headers={**auth(user), "X-Agent-ID": "admin"})
    assert response.status_code == 200, response.text
    assert {row["id"] for row in response.json()} == expected
    assert response.headers["ETag"]
    assert all(row["active"] is True and row["mode"] == "interval" for row in response.json())
    assert storage.config_file.read_bytes() == before
    original_revision = bridge_module.schedules_revision(json.loads(before)["schedules"])
    assert response.headers["ETag"] == original_revision
    assert SERVICE_SECRET not in response.text
    assert requests and all(
        request.headers["Authorization"] == f"Bearer {SERVICE_SECRET}" for request in requests
    )
    assert all(str(request.url) == ORIGIN + "/v1/schedules" for request in requests)


@pytest.mark.parametrize("kind", ["service", "refresh"])
def test_nonhuman_tokens_are_rejected_before_outbound(bridge_app, kind) -> None:
    client, _storage, requests, _controls, _users_path = bridge_app
    response = client.get("/v1/heartbeat/schedules", headers=auth("alice", kind))
    assert response.status_code == 401
    assert requests == []


def test_invalid_human_schedule_never_echoes_input_or_validation_context(bridge_app) -> None:
    client, _storage, requests, _controls, _users_path = bridge_app
    sentinel = "synthetic-private-schedule-input"
    response = client.post(
        "/v1/heartbeat/schedules",
        headers=auth(),
        json={
            "agent_id": "Alice",
            "interval_minutes": sentinel,
            "init_prompt": sentinel,
        },
    )
    assert response.status_code == 422
    assert sentinel not in response.text
    assert "HEARTBEAT_SCHEDULE_INVALID" in response.text
    assert "input" not in response.json()["detail"]
    assert "ctx" not in response.json()["detail"]
    assert requests == []


def test_suspended_user_is_rejected_using_fresh_user_data(bridge_app) -> None:
    client, _storage, requests, _controls, users_path = bridge_app
    headers = auth()
    contents = json.loads(users_path.read_text(encoding="utf-8"))
    contents["users"][0]["status"] = "suspended"
    users_path.write_text(json.dumps(contents), encoding="utf-8")
    assert client.get("/v1/heartbeat/schedules", headers=headers).status_code == 401
    assert requests == []


@pytest.mark.parametrize("target", ["bob-job", "missing-job"])
def test_delete_invisible_and_missing_schedule_are_indistinguishable(bridge_app, target) -> None:
    client, storage, requests, _controls, _users_path = bridge_app
    etag = revision(client)
    old = storage.config_file.read_bytes()
    response = client.delete(
        f"/v1/heartbeat/schedules/{target}", headers={**auth(), "If-Match": etag}
    )
    assert response.status_code == 404
    assert storage.config_file.read_bytes() == old
    assert all(request.method == "GET" for request in requests)


@pytest.mark.parametrize(
    ("identifier", "target_agent", "status"), [("bob-job", "Alice", 404), ("alice-job", "Bob", 403)]
)
def test_upsert_checks_both_old_and_new_agent_ownership(
    bridge_app, identifier, target_agent, status
) -> None:
    client, storage, _requests, _controls, _users_path = bridge_app
    etag = revision(client)
    old = storage.config_file.read_bytes()
    response = client.post(
        "/v1/heartbeat/schedules",
        headers={**auth(), "If-Match": etag},
        json={"id": identifier, "agent_id": target_agent},
    )
    assert response.status_code == status
    assert storage.config_file.read_bytes() == old


def test_admin_can_reassign_existing_schedule(bridge_app) -> None:
    client, storage, requests, _controls, _users_path = bridge_app
    etag = revision(client, "admin")
    response = client.post(
        "/v1/heartbeat/schedules",
        headers={**auth("admin"), "If-Match": etag},
        json={"id": "alice-job", "agent_id": "Bob"},
    )
    assert response.status_code == 200, response.text
    assert storage.load_config()["schedules"][0]["agent_id"] == "Bob"
    assert requests[-1].headers["If-Match"] == etag


def test_missing_revision_is_rejected_before_any_outbound(bridge_app) -> None:
    client, _storage, requests, _controls, _users_path = bridge_app
    response = client.post("/v1/heartbeat/schedules", headers=auth(), json={"agent_id": "Alice"})
    assert response.status_code == 428
    assert requests == []


def test_revision_race_cannot_overwrite_concurrent_other_owner_creation(bridge_app) -> None:
    client, storage, _requests, controls, _users_path = bridge_app
    etag = revision(client)

    def concurrent_create():
        config = storage.load_config()
        config["schedules"].append({"id": "new-id", "agent_id": "Bob"})
        storage.save_config(config)

    controls["before_mutation"] = concurrent_create
    response = client.post(
        "/v1/heartbeat/schedules",
        headers={**auth(), "If-Match": etag},
        json={"id": "new-id", "agent_id": "Alice"},
    )
    assert response.status_code == 409
    assert storage.load_config()["schedules"][-1] == {"id": "new-id", "agent_id": "Bob"}


def test_empty_shared_secret_does_not_issue_outbound(
    bridge_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _storage, requests, _controls, _users_path = bridge_app
    monkeypatch.setattr(router, "HEARTBEAT_TOKEN", " ")
    assert client.get("/v1/heartbeat/schedules", headers=auth()).status_code == 503
    assert requests == []


def test_upstream_auth_failure_does_not_expire_human_login(bridge_app) -> None:
    client, _storage, _requests, controls, _users_path = bridge_app
    controls["status"] = 401
    assert client.get("/v1/heartbeat/schedules", headers=auth()).status_code == 502


def test_mutation_timeout_reports_unknown_and_is_never_resent(bridge_app) -> None:
    client, _storage, requests, controls, _users_path = bridge_app
    etag = revision(client)

    def timeout_after_validation():
        raise httpx.ReadTimeout("owned_mutation_timeout")

    controls["before_mutation"] = timeout_after_validation
    response = client.delete(
        "/v1/heartbeat/schedules/alice-job", headers={**auth(), "If-Match": etag}
    )
    assert response.status_code == 503
    assert "HEARTBEAT_OUTCOME_UNKNOWN" in response.text
    assert len([request for request in requests if request.method == "DELETE"]) == 1


@pytest.mark.parametrize(
    "origin",
    [
        "http://user@heartbeat-fixture.invalid",
        "http://heartbeat-fixture.invalid?x=1",
        "http://heartbeat-fixture.invalid#fragment",
        # Only the Heartbeat root or its /trigger address: a service secret must not
        # reach another service mounted under some other path on the same host.
        "http://heartbeat-fixture.invalid/touka-hb/trigger",
        "http://heartbeat-fixture.invalid/v1/heartbeat/awaken",
        "http://heartbeat-fixture.invalid/trigger/",
        "http://heartbeat-fixture.invalid/Trigger",
        "http://heartbeat-fixture.invalid/trigger;x",
        # Compared as written: a later decode or normalise step must not let these in.
        "http://heartbeat-fixture.invalid/%74rigger",
        "http://heartbeat-fixture.invalid//trigger",
    ],
)
def test_bridge_rejects_ambiguous_fixed_origin_before_outbound(
    bridge_app, monkeypatch: pytest.MonkeyPatch, origin
) -> None:
    client, _storage, requests, _controls, _users_path = bridge_app
    monkeypatch.setattr(router, "HEARTBEAT_EXTERNAL_URL", origin)
    assert client.get("/v1/heartbeat/schedules", headers=auth()).status_code == 502
    assert requests == []


@pytest.mark.parametrize("path", ["", "/", "/trigger"])
def test_bridge_uses_the_host_of_the_heartbeat_root_or_trigger_address(
    bridge_app, monkeypatch: pytest.MonkeyPatch, path
) -> None:
    client, _storage, requests, _controls, _users_path = bridge_app
    monkeypatch.setattr(router, "HEARTBEAT_EXTERNAL_URL", ORIGIN + path)
    response = client.get("/v1/heartbeat/schedules", headers=auth())
    assert response.status_code == 200, response.text
    assert [str(request.url) for request in requests] == [ORIGIN + "/v1/schedules"]


def test_bridge_keeps_an_ipv6_heartbeat_host(bridge_app, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _storage, requests, _controls, _users_path = bridge_app
    monkeypatch.setattr(router, "HEARTBEAT_EXTERNAL_URL", "http://[::1]:8082/trigger")
    response = client.get("/v1/heartbeat/schedules", headers=auth())
    assert response.status_code == 200, response.text
    assert [str(request.url) for request in requests] == ["http://[::1]:8082/v1/schedules"]


def test_every_file_that_ships_the_heartbeat_address_is_checked() -> None:
    """A new deployment file that sets the address must join _SHIPPED_ADDRESSES."""
    candidates = [
        *REPO_ROOT.glob("docker-compose*.yml"),
        *REPO_ROOT.glob("*/docker-compose*.yml"),
        *REPO_ROOT.glob(".env.example"),
        *REPO_ROOT.glob("*/.env.example"),
    ]
    setting = re.compile(r"HEARTBEAT_(?:EXTERNAL|INTERNAL)_URL=")
    found = {
        path.relative_to(REPO_ROOT).as_posix()
        for path in candidates
        if setting.search(path.read_text(encoding="utf-8"))
    }
    assert found == {relative_path for relative_path, _pattern in _SHIPPED_ADDRESSES}


@pytest.mark.parametrize(
    ("relative_path", "pattern"),
    _SHIPPED_ADDRESSES,
    ids=[relative_path for relative_path, _pattern in _SHIPPED_ADDRESSES],
)
def test_bridge_accepts_the_shipped_heartbeat_address(
    bridge_app, monkeypatch: pytest.MonkeyPatch, relative_path, pattern
) -> None:
    """Deployment files are fed in as written, not copied by hand (ADR-0230)."""
    client, _storage, requests, _controls, _users_path = bridge_app
    values = pattern.findall((REPO_ROOT / relative_path).read_text(encoding="utf-8"))
    assert len(values) == 1, relative_path
    shipped = urlsplit(values[0])
    monkeypatch.setattr(router, "HEARTBEAT_EXTERNAL_URL", values[0])
    response = client.get("/v1/heartbeat/schedules", headers=auth())
    assert response.status_code == 200, response.text
    assert [str(request.url) for request in requests] == [
        f"{shipped.scheme}://{shipped.netloc}/v1/schedules"
    ]


# --------------------------------------------------------------------------- #
# 兩個服務版本不一致：Heartbeat 沒說它懂星期幾，就不收開著的每週幾排程
# --------------------------------------------------------------------------- #

WEEKLY = {"mode": "daily", "daily_times": ["09:00"], "weekdays": [0, 2, 4]}


def save_schedule(client: TestClient, **fields) -> httpx.Response:
    etag = revision(client)
    return client.post(
        "/v1/heartbeat/schedules",
        headers={**auth(), "If-Match": etag},
        json={"id": "alice-job", "agent_id": "Alice", **fields},
    )


def test_a_heartbeat_that_knows_weekdays_gets_them(bridge_app) -> None:
    client, storage, requests, _controls, _users_path = bridge_app
    response = save_schedule(client, **WEEKLY)
    assert response.status_code == 200, response.text
    assert response.json()["weekdays"] == [0, 2, 4]
    assert storage.load_config()["schedules"][0]["weekdays"] == [0, 2, 4]
    asked = [request for request in requests if request.url.path == "/status"]
    assert [str(request.url) for request in asked] == [ORIGIN + "/status"]


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        ({"json": {"status": "running"}}, "HEARTBEAT_WEEKDAYS_UNSUPPORTED"),
        ({"json": {"knows_weekdays": False}}, "HEARTBEAT_WEEKDAYS_UNSUPPORTED"),
        ({"json": {"knows_weekdays": "true"}}, "HEARTBEAT_WEEKDAYS_UNSUPPORTED"),
        ({"json": ["knows_weekdays"]}, "HEARTBEAT_WEEKDAYS_UNSUPPORTED"),
        ({"text": "not json"}, "HEARTBEAT_WEEKDAYS_UNSUPPORTED"),
        (None, "HEARTBEAT_UPSTREAM_FAILED"),
    ],
)
def test_weekdays_are_not_sent_to_a_heartbeat_that_would_run_every_day(
    bridge_app, reply, code
) -> None:
    client, storage, requests, controls, _users_path = bridge_app
    controls["status_reply"] = reply
    old = storage.config_file.read_bytes()
    response = save_schedule(client, **WEEKLY)
    assert response.json()["detail"]["code"] == code
    assert response.status_code == (409 if code.endswith("UNSUPPORTED") else 502)
    assert storage.config_file.read_bytes() == old
    assert all(request.method == "GET" for request in requests)


def test_an_older_heartbeat_can_still_be_told_to_stop_but_not_to_start(bridge_app) -> None:
    """退回舊版之後星期幾沒有作用：停得掉，但開不起來。只送開關時要看原本那筆。"""
    client, storage, requests, controls, _users_path = bridge_app
    assert save_schedule(client, **WEEKLY).status_code == 200
    controls["status_reply"] = {"json": {"status": "running"}}
    requests.clear()
    assert save_schedule(client, active=False).status_code == 200
    assert not [request for request in requests if request.url.path == "/status"]
    started = save_schedule(client, active=True)
    assert started.json()["detail"]["code"] == "HEARTBEAT_WEEKDAYS_UNSUPPORTED"
    assert storage.load_config()["schedules"][0]["active"] is False


@pytest.mark.parametrize(
    "fields",
    [
        {"interval_minutes": 5},
        {"mode": "daily", "daily_times": ["09:00"]},
        {"mode": "daily", "daily_times": ["09:00"], "weekdays": []},
        {"mode": "interval", "weekdays": [1]},  # 這一欄只在每日才有作用
        {**WEEKLY, "active": False},
    ],
)
def test_other_schedules_do_not_ask_and_work_with_an_older_heartbeat(bridge_app, fields) -> None:
    client, _storage, requests, controls, _users_path = bridge_app
    controls["status_reply"] = {"json": {"status": "running"}}
    assert save_schedule(client, **fields).status_code == 200
    assert not [request for request in requests if request.url.path == "/status"]


def test_a_passed_time_says_why_it_was_not_saved(bridge_app) -> None:
    client, storage, _requests, _controls, _users_path = bridge_app
    old = storage.config_file.read_bytes()
    response = save_schedule(client, mode="once", once_datetime=1)
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "HEARTBEAT_ONCE_IN_PAST"
    assert response.json()["detail"]["phase"] == "plan"
    assert storage.config_file.read_bytes() == old
