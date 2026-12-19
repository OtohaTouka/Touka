"""P8-B API gates, prefix parity, and write-only secret schema。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.mcp_oauth_workload import WorkloadCredentialStatus
from src.protocols.mcp.oauth.rotation import (
    OAuthKeyRotationError,
    OAuthKeyRotationUnavailableError,
)
from src.protocols.mcp.oauth.workload.control import (
    WorkloadControlDenied,
    WorkloadControlRecoveryRequired,
)
from src.protocols.mcp.oauth.workload.delegation import (
    WorkloadDelegationConflictError,
    WorkloadDelegationDocumentError,
)
from src.protocols.mcp.oauth.workload.profile import (
    WorkloadProfileConflictError,
    WorkloadProfileDocumentError,
)
from src.protocols.mcp.oauth.workload.store import (
    WorkloadAuthorityConflictError,
    WorkloadCredentialConflictError,
    WorkloadStoreCorruptionError,
)
from src.routers.mcp_oauth_workload import (
    get_mcp_workload_oauth_control,
    get_mcp_workload_oauth_rotation,
    router,
)
from src.services.identity_router import get_verified_identity

ADMIN = AgentIdentity(
    agent_id="human-admin",
    human_role="admin",
    is_human=True,
)
OWNER = AgentIdentity(
    agent_id="Alice",
    agent_role="Owner",
    is_human=False,
)


@dataclass
class _Control:
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def list_profiles(self) -> list[Any]:
        return []

    async def set_credential(self, **kwargs: Any) -> WorkloadCredentialStatus:
        self.calls.append(("set_credential", kwargs))
        return WorkloadCredentialStatus(
            profile_id=kwargs["profile_id"],
            credential_id="credential-a",
            generation=2,
            status="active",
        )

    async def list_delegations(self, **kwargs: Any) -> list[Any]:
        self.calls.append(("list_delegations", kwargs))
        if kwargs["owner_user_id"] != "owner-1":
            raise WorkloadControlDenied()
        return []

    async def refresh_metadata(self, **kwargs: Any) -> Any:
        self.calls.append(("refresh_metadata", kwargs))
        return {
            "profile_id": kwargs["profile_id"],
            "profile_generation": 3,
            "verified_at": 150.0,
            "status": "active",
        }

    async def put_delegation(self, **kwargs: Any) -> Any:
        self.calls.append(("put_delegation", kwargs))
        return {
            "delegation_id": kwargs["delegation_id"],
            "owner_user_id": kwargs["owner_user_id"],
            "source_slot": {
                "human_principal_id": kwargs["owner_user_id"],
                "execution_agent_id": kwargs["execution_agent_id"],
                "installation_id": kwargs["installation_id"],
                "installation_generation": kwargs["installation_generation"],
                "auth_profile_id": "profile-a",
            },
            "source_profile_generation": 3,
            "source_grant_id": "grant-a",
            "source_grant_version": 2,
            "execution_agent_id": kwargs["execution_agent_id"],
            "installation_id": kwargs["installation_id"],
            "installation_generation": kwargs["installation_generation"],
            "raw_tool_name": kwargs["raw_tool_name"],
            "required_scopes": kwargs["required_scopes"],
            "generation": 1,
            "status": "active",
            "issued_at": 100.0,
            "expires_at": kwargs["expires_at"],
        }

    async def retry_recovery(self, **kwargs: Any) -> list[Any]:
        self.calls.append(("retry_recovery", kwargs))
        return []

    async def reconcile_transition(self, **kwargs: Any) -> Any:
        self.calls.append(("reconcile_transition", kwargs))
        return {"status": "completed", "generation": 1}


@dataclass
class _Rotation:
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def maintain(self, **kwargs: Any) -> Any:
        self.calls.append(("maintain", kwargs))
        return None


@pytest.fixture
def api() -> tuple[TestClient, _Control, FastAPI]:
    control = _Control()
    rotation = _Rotation()
    app = FastAPI()
    app.include_router(router)
    app.include_router(router, prefix="/v1")

    @app.middleware("http")
    async def bind_human(request: Any, call_next: Any) -> Any:
        request.state.human_principal_id = request.headers.get("X-Human")
        request.state.request_id = "request-api"
        return await call_next(request)

    app.state.context = {
        "mcp_workload_oauth_control": control,
        "mcp_workload_oauth_rotation": rotation,
    }
    app.dependency_overrides[get_verified_identity] = lambda: ADMIN
    app.dependency_overrides[get_mcp_workload_oauth_control] = lambda: control
    app.dependency_overrides[get_mcp_workload_oauth_rotation] = lambda: rotation
    with TestClient(app) as client:
        yield client, control, app


def test_credential_secret_is_write_only_and_never_in_response_schema(
    api: tuple[TestClient, _Control, FastAPI],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, control, _app = api
    monkeypatch.setattr(
        "src.routers.mcp_oauth_workload.verify_origin",
        lambda _request: None,
    )

    response = client.put(
        "/v1/admin/mcp/oauth/workload/profiles/profile-a/credential",
        json={"client_id": "client-canary", "client_secret": "secret-canary"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "profile_id": "profile-a",
        "credential_id": "credential-a",
        "generation": 2,
        "status": "active",
    }
    assert "canary" not in response.text
    supplied = control.calls[-1][1]
    assert supplied["client_secret"].get_secret_value() == "secret-canary"
    schema = client.get("/openapi.json").json()["components"]["schemas"]
    request_fields = schema["WorkloadCredentialSetRequest"]["properties"]
    response_fields = schema["WorkloadCredentialStatus"]["properties"]
    assert request_fields["client_id"]["writeOnly"] is True
    assert request_fields["client_secret"]["writeOnly"] is True
    assert "client_id" not in response_fields
    assert "client_secret" not in response_fields


def test_admin_role_does_not_impersonate_owner_delegation(
    api: tuple[TestClient, _Control, FastAPI],
) -> None:
    client, control, app = api

    denied = client.get(
        "/mcp/agents/Alice/oauth/delegations",
        headers={"X-Human": "human-admin"},
    )
    app.dependency_overrides[get_verified_identity] = lambda: OWNER
    allowed = client.get(
        "/v1/mcp/agents/Alice/oauth/delegations",
        headers={"X-Human": "owner-1"},
    )

    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "AUTH_PERMISSION_DENIED"
    assert allowed.status_code == 200
    assert control.calls[-1] == (
        "list_delegations",
        {"owner_user_id": "owner-1", "execution_agent_id": "Alice"},
    )


def test_workload_routes_have_root_and_v1_parity(
    api: tuple[TestClient, _Control, FastAPI],
) -> None:
    client, _control, _app = api

    assert client.get("/admin/mcp/oauth/workload/profiles").status_code == 200
    assert client.get("/v1/admin/mcp/oauth/workload/profiles").status_code == 200


def test_metadata_refresh_returns_only_minimal_status_projection(
    api: tuple[TestClient, _Control, FastAPI],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _control, _app = api
    monkeypatch.setattr(
        "src.routers.mcp_oauth_workload.verify_origin",
        lambda _request: None,
    )

    response = client.post(
        "/v1/admin/mcp/oauth/workload/profiles/profile-a/metadata/refresh"
    )

    assert response.status_code == 200
    assert response.json() == {
        "profile_id": "profile-a",
        "profile_generation": 3,
        "verified_at": 150.0,
        "status": "active",
    }
    assert "token" not in response.text
    assert "cidr" not in response.text
    properties = client.get("/openapi.json").json()["components"]["schemas"][
        "WorkloadMetadataStatus"
    ]["properties"]
    assert set(properties) == {
        "profile_id",
        "profile_generation",
        "verified_at",
        "status",
    }


def test_recovery_retry_is_explicit_and_origin_guarded(
    api: tuple[TestClient, _Control, FastAPI],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, control, app = api
    monkeypatch.setattr(
        "src.routers.mcp_oauth_workload.verify_origin",
        lambda _request: None,
    )

    response = client.post("/v1/admin/mcp/oauth/workload/recovery/retry")

    assert response.status_code == 200
    assert response.json() == []
    rotation = app.state.context["mcp_workload_oauth_rotation"]
    assert rotation.calls[0][0] == "maintain"
    assert control.calls[-1][0] == "retry_recovery"


def test_owner_delegation_source_grant_is_server_derived(
    api: tuple[TestClient, _Control, FastAPI],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, control, app = api
    app.dependency_overrides[get_verified_identity] = lambda: OWNER
    monkeypatch.setattr(
        "src.routers.mcp_oauth_workload.verify_origin",
        lambda _request: None,
    )

    response = client.put(
        "/v1/mcp/agents/Alice/oauth/delegations/delegation-a",
        headers={"X-Human": "owner-1"},
        json={
            "installation_id": "calendar",
            "installation_generation": 4,
            "raw_tool_name": "calendar.read",
            "required_scopes": ["calendar.read"],
            "expires_at": 200.0,
        },
    )

    assert response.status_code == 200
    supplied = control.calls[-1][1]
    assert "auth_profile_id" not in supplied
    assert "source_profile_generation" not in supplied
    assert "source_grant_id" not in supplied
    assert "source_grant_version" not in supplied
    fields = client.get("/openapi.json").json()["components"]["schemas"][
        "WorkloadDelegationPutRequest"
    ]["properties"]
    assert "auth_profile_id" not in fields
    assert "source_profile_generation" not in fields
    assert "source_grant_id" not in fields
    assert "source_grant_version" not in fields


def test_owner_delegation_response_hides_internal_source_authority(
    api: tuple[TestClient, _Control, FastAPI],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _control, app = api
    app.dependency_overrides[get_verified_identity] = lambda: OWNER
    monkeypatch.setattr(
        "src.routers.mcp_oauth_workload.verify_origin",
        lambda _request: None,
    )

    response = client.put(
        "/v1/mcp/agents/Alice/oauth/delegations/delegation-a",
        headers={"X-Human": "owner-1"},
        json={
            "installation_id": "calendar",
            "installation_generation": 4,
            "raw_tool_name": "calendar.read",
            "required_scopes": ["calendar.read"],
            "expires_at": 200.0,
        },
    )

    assert response.status_code == 200
    assert set(response.json()).isdisjoint(
        {
            "owner_user_id",
            "source_slot",
            "source_profile_generation",
            "source_grant_id",
            "source_grant_version",
        }
    )


def test_transition_reconcile_is_explicit_typed_admin_action(
    api: tuple[TestClient, _Control, FastAPI],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, control, _app = api
    monkeypatch.setattr(
        "src.routers.mcp_oauth_workload.verify_origin",
        lambda _request: None,
    )

    response = client.post(
        "/v1/admin/mcp/oauth/workload/recovery/transitions/operation-1/reconcile",
        json={"resolution": "confirm_absent"},
    )

    assert response.status_code == 200
    assert response.json() == {"status": "completed", "generation": 1}
    assert control.calls[-1] == (
        "reconcile_transition",
        {
            "operation_id": "operation-1",
            "resolution": "confirm_absent",
            "actor_id": "human-admin",
            "request_id": "request-api",
        },
    )


# ── 每個端點同一套規則 ────────────────────────────────────────────────────────

_CANARY = "upstream said: secret-canary at 10.0.0.9"
_ROOT = "/v1/admin/mcp/oauth/workload"
_PROFILE = f"{_ROOT}/profiles/profile-a"
_MINE = "/v1/mcp/agents/Alice/oauth/delegations"
_PROFILE_BODY = {
    "profile_id": "profile-a",
    "expected_issuer": "https://issuer.example.test",
    "expected_resource": "https://mcp.example.test",
    "expected_transport_url": "https://mcp.example.test/mcp",
    "token_endpoint_auth_method": "client_secret_basic",
    "requested_scopes": ["calendar.read"],
    "workload_principal_id": "heartbeat:Alice",
    "owner_user_id": "owner-1",
    "execution_agent_id": "Alice",
    "tool_scopes": {"calendar.read": ["calendar.read"]},
    "generation": 1,
    "credential_id": "calendar-secret",
}
_DELEGATION_BODY = {
    "installation_id": "calendar", "installation_generation": 4, "raw_tool_name": "calendar.read",
    "required_scopes": ["calendar.read"], "expires_at": 200.0,
}  # fmt: skip
# 服務的方法 → (動作, 網址, 內容)
_WRITES: dict[str, tuple[str, str, Any]] = {
    "put_profile": ("PUT", _PROFILE, _PROFILE_BODY),
    "delete_profile": ("DELETE", f"{_PROFILE}?expected_generation=7", None),
    "set_credential": ("PUT", f"{_PROFILE}/credential", {"client_id": "a", "client_secret": "b"}),
    "revoke_credential": ("POST", f"{_PROFILE}/credential/revoke", None),
    "refresh_metadata": ("POST", f"{_PROFILE}/metadata/refresh", None),
    "retry_recovery": ("POST", f"{_ROOT}/recovery/retry", None),
    "reconcile_transition": (
        "POST", f"{_ROOT}/recovery/transitions/op-1/reconcile", {"resolution": "confirm_absent"}
    ),
    "start": ("POST", f"{_ROOT}/keys/rotation", None),
    "put_delegation": ("PUT", f"{_MINE}/delegation-1", _DELEGATION_BODY),
    "delete_delegation": ("DELETE", f"{_MINE}/delegation-1", None),
}  # fmt: skip
_READS: dict[str, tuple[str, str, Any]] = {
    "get_credential_status": ("GET", f"{_PROFILE}/credential", None),
    "list_delegations": ("GET", _MINE, None),
}
# 只看整體狀況的，沒有錯誤要轉換，但一樣只給真人管理員
_OVERVIEWS: dict[str, tuple[str, str, Any]] = {
    "list_profiles": ("GET", f"{_ROOT}/profiles", None),
    "recovery_status": ("GET", f"{_ROOT}/recovery", None),
    "status": ("GET", f"{_ROOT}/keys/rotation", None),
}
_FOR_OWNERS = {"put_delegation", "delete_delegation", "list_delegations"}


def _call(client: TestClient, call: tuple[str, str, Any], who: str | None = "owner-1") -> Any:
    method, url, body = call
    return client.request(method, url, json=body, headers={"X-Human": who} if who else {})


@pytest.fixture
def no_origin_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.routers.mcp_oauth_workload.verify_origin", lambda _request: None)


def _watch(control: _Control, app: FastAPI, monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
    """服務與金鑰輪替的每個方法都換成 ``answer``（收到方法名稱與參數）."""
    rotation = app.state.context["mcp_workload_oauth_rotation"]
    for name in (*_WRITES, *_READS, *_OVERVIEWS):

        async def _method(*_args: Any, _name: str = name, **kwargs: Any) -> Any:
            return answer(_name, kwargs)

        owner = rotation if name in {"start", "status"} else control
        monkeypatch.setattr(owner, name, _method, raising=False)


def test_the_tables_above_have_every_endpoint() -> None:
    """多一個端點，就要加進上面的表，下面的規則才會一起驗到它."""
    methods = [method for route in router.routes for method in route.methods if method != "HEAD"]
    assert len([method for method in methods if method != "GET"]) == len(_WRITES)
    assert len(methods) == len(_WRITES) + len(_READS) + len(_OVERVIEWS)


@pytest.mark.usefixtures("no_origin_check")
@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (WorkloadControlDenied, 403, "AUTH_PERMISSION_DENIED"),
        (WorkloadControlRecoveryRequired, 409, "MCP_OAUTH_STALE_AUTHORIZATION"),
        (OAuthKeyRotationUnavailableError, 409, "MCP_OAUTH_KEY_ROTATION_UNAVAILABLE"),
        (OAuthKeyRotationError, 409, "MCP_OAUTH_KEY_ROTATION_CONFLICT"),
        (WorkloadAuthorityConflictError, 422, "VALIDATION_ERROR"),
        (WorkloadCredentialConflictError, 422, "VALIDATION_ERROR"),
        (WorkloadDelegationConflictError, 422, "VALIDATION_ERROR"),
        (WorkloadDelegationDocumentError, 422, "VALIDATION_ERROR"),
        (WorkloadProfileConflictError, 422, "VALIDATION_ERROR"),
        (WorkloadProfileDocumentError, 422, "VALIDATION_ERROR"),
        (WorkloadStoreCorruptionError, 422, "VALIDATION_ERROR"),
    ],
)
def test_failures_have_a_fixed_code_and_never_show_the_inside(
    api: tuple[TestClient, _Control, FastAPI],
    monkeypatch: pytest.MonkeyPatch,
    error: type[Exception],
    status: int,
    code: str,
) -> None:
    """代碼固定，內部訊息不外流."""
    client, control, app = api

    def _fail(_name: str, _kwargs: dict[str, Any]) -> None:
        raise error(_CANARY)

    _watch(control, app, monkeypatch, _fail)
    for name, call in {**_WRITES, **_READS}.items():
        response = _call(client, call)
        assert (response.status_code, response.json()["detail"]["code"]) == (status, code), name
        assert "canary" not in response.text


def test_a_request_from_another_site_changes_nothing(
    api: tuple[TestClient, _Control, FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, control, app = api
    reached: list[str] = []
    _watch(control, app, monkeypatch, lambda name, _kwargs: reached.append(name))

    def _foreign(_request: Any) -> None:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)

    monkeypatch.setattr("src.routers.mcp_oauth_workload.verify_origin", _foreign)
    for name, call in _WRITES.items():
        assert _call(client, call).status_code == 403, name
    assert reached == []


@pytest.mark.usefixtures("no_origin_check")
@pytest.mark.parametrize(
    "who",
    [
        OWNER,
        None,
        AgentIdentity(agent_id="Alice", agent_role="Owner", human_role="admin", is_human=False),
    ],
    ids=["soul", "nobody", "admin-acting-as-soul"],
)
def test_only_a_human_admin_reaches_the_workload_settings(
    api: tuple[TestClient, _Control, FastAPI],
    monkeypatch: pytest.MonkeyPatch,
    who: AgentIdentity | None,
) -> None:
    client, control, app = api
    reached: list[str] = []
    _watch(control, app, monkeypatch, lambda name, _kwargs: reached.append(name))
    app.dependency_overrides[get_verified_identity] = lambda: who
    for name, call in {**_WRITES, **_READS, **_OVERVIEWS}.items():
        if name not in _FOR_OWNERS:
            assert _call(client, call).status_code in {401, 403}, name
    assert reached == []


@pytest.mark.usefixtures("no_origin_check")
def test_a_delegation_call_acts_only_for_the_person_who_is_signed_in(
    api: tuple[TestClient, _Control, FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    """主人是誰只看登入的人：不知道是誰就拒絕，網址裡寫別人也沒用."""
    client, control, app = api
    seen: list[dict[str, Any]] = []

    def _record(_name: str, kwargs: dict[str, Any]) -> None:
        seen.append(kwargs)
        raise WorkloadControlDenied

    _watch(control, app, monkeypatch, _record)
    for name in _FOR_OWNERS:
        method, url, body = {**_WRITES, **_READS}[name]
        assert _call(client, (method, url, body), who=None).status_code == 403
        assert seen == [], name
        _call(client, (method, f"{url}?owner_user_id=owner-2", body))
        assert seen.pop()["owner_user_id"] == "owner-1"


@pytest.mark.usefixtures("no_origin_check")
def test_deleting_a_profile_names_the_version_the_admin_saw(
    api: tuple[TestClient, _Control, FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, control, app = api
    seen: list[dict[str, Any]] = []

    def _record(_name: str, kwargs: dict[str, Any]) -> dict[str, Any]:
        seen.append(kwargs)
        return {"status": "completed", "generation": 7}

    _watch(control, app, monkeypatch, _record)
    assert _call(client, _WRITES["delete_profile"]).status_code == 200
    assert (seen[0]["profile_id"], seen[0]["expected_generation"]) == ("profile-a", 7)
