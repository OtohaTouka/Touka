"""MCP 授權的整條路：真端點、真執行階段、真資料庫，授權伺服器是記憶體裡的假站（ADR-0206、ADR-0207）.

``UserSide``＝使用者授權；``WorkloadSide`` 再加上工作授權，用 ``main.py`` 的組裝，設定檔與資料庫都在
``tmp_path``。登入的人由 ``be()`` 換；MCP 的使用權限一律放行（不是這裡要測的）。
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import aiosqlite
import httpx
import httpx2
from fastapi import FastAPI
from src.models.identity import AgentIdentity
from src.protocols.manager import ProtocolManager
from src.protocols.mcp.canonical import McpRequestContext
from src.protocols.mcp.oauth.keyring import OAuthKey, OAuthKeyRing
from src.protocols.mcp.oauth.outbound import OAuthHttpClient, OAuthMetadataDiscovery
from src.protocols.mcp.oauth.profile import OAuthProfile, OAuthProfileRepository
from src.protocols.mcp.oauth.protocol import OAuthCallbackPolicy
from src.protocols.mcp.oauth.registration import OAuthClientRegistrationService
from src.protocols.mcp.oauth.runtime import McpOAuthRuntimeService
from src.protocols.mcp.oauth.service import ConnectorAuthService
from src.protocols.mcp.oauth.store import OAuthSqliteStore
from src.protocols.mcp.oauth.workload.adapters import CurrentOwnerAuthority
from src.protocols.mcp.oauth.workload.bootstrap import (
    McpWorkloadOAuthBootstrapConfig,
    build_mcp_workload_oauth_runtime_bundle,
)
from src.protocols.registry import ProtocolRegistry, ProtocolServerConfig
from src.routers.mcp_oauth import router as oauth_router
from src.routers.mcp_oauth_workload import router as workload_router
from src.services.identity_router import get_verified_identity
from src.utils.time_utils import get_current_epoch

from tests.support.mcp_oauth_home import CALLBACK, ISSUER, MCP, new_key

if TYPE_CHECKING:
    from pathlib import Path

    import pytest
    from fastapi import Request

CLIENT_PASSWORD = "issued-" + "password"
ADMIN = AgentIdentity(agent_id="admin-1", human_role="admin", is_human=True)
PROFILE = "/admin/mcp/oauth/profiles/profile-a"
ACCOUNT = "/mcp/servers/server-a/oauth"
WORKLOAD = "/admin/mcp/oauth/workload"
WORKLOAD_KEY = "TOUKA_MCP_OAUTH_WORKLOAD_KEY"
_JSON = {"content-type": "application/json"}


def soul(name: str) -> AgentIdentity:
    return AgentIdentity.for_role(name, "Owner")


def user(user_id: str, *owned: str, active: bool = True) -> SimpleNamespace:
    return SimpleNamespace(id=user_id, is_active=active, owned_agents=list(owned), role="user")


def user_profile(*, registers: bool = False, generation: int = 1) -> OAuthProfile:
    how = (
        {
            "token_endpoint_auth_method": "client_secret_post",
            "dcr_enabled": True,
            "dcr_trusted_issuers": (ISSUER,),
        }
        if registers
        else {"client_id": "client-a"}
    )
    return OAuthProfile(
        profile_id="profile-a",
        generation=generation,
        enabled=True,
        callback_binding="form_post",
        trusted_public_origin="https://chat.example.test",
        trusted_issuers=(ISSUER,),
        scope_rules=({"operation": "tools/call", "selector": "search", "scopes": ["tools.read"]},),
        **how,
    )


def workload_profile(generation: int, **changes: Any) -> dict[str, Any]:
    return {
        "profile_id": "direct-a",
        "enabled": True,
        "expected_issuer": ISSUER,
        "expected_resource": MCP,
        "expected_transport_url": MCP,
        "token_endpoint_auth_method": "client_secret_basic",
        "requested_scopes": ["tools.read"],
        "workload_principal_id": "heartbeat:Alice",
        "owner_user_id": "owner-1",
        "execution_agent_id": "Alice",
        "tool_scopes": {"search": ["tools.read"]},
        "allow_private_network": False,
        "generation": generation,
        "credential_id": "credential-a",
        **changes,
    }


class AuthorizationServer:
    """假的授權伺服器：記下收到的請求；``registers`` 時發密碼，並要求作廢時帶密碼."""

    def __init__(self, *, registers: bool, renews: bool) -> None:
        self.requests: list[httpx2.Request] = []
        self.registers, self.renews = registers, renews
        self.down = self.silent = False  # silent＝連得上，作廢的請求卻一直不回答
        self._issued = 0

    def forms(self, path: str) -> list[dict[str, list[str]]]:
        return [parse_qs(r.content.decode()) for r in self.requests if r.url.path == path]

    async def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.silent and request.url.path == "/revoke":
            await asyncio.Event().wait()
        status, body = self._answer(request)
        return httpx2.Response(status, headers=_JSON, json=body)

    def _answer(self, request: httpx2.Request) -> tuple[int, dict[str, Any]]:
        path = request.url.path
        if "oauth-protected-resource" in path:
            return 200, {"resource": MCP, "authorization_servers": [ISSUER]}
        if "oauth-authorization-server" in path:
            register = {"registration_endpoint": f"{ISSUER}/register"} if self.registers else {}
            return 200, {
                "issuer": ISSUER,
                "authorization_endpoint": f"{ISSUER}/authorize",
                "token_endpoint": f"{ISSUER}/token",
                "revocation_endpoint": f"{ISSUER}/revoke",
                "code_challenge_methods_supported": ["S256"],
                "response_modes_supported": ["form_post"],
                "authorization_response_iss_parameter_supported": True,
                **register,
            }
        if path == "/register":
            issued = {"client_id": "registered-client", "client_secret": CLIENT_PASSWORD}
            return 201, {**json.loads(request.content), **issued, "client_secret_expires_at": 0}
        if path == "/revoke":
            sent = parse_qs(request.content.decode()).get("client_secret")
            if self.down:
                return 503, {"error": "temporarily_unavailable"}
            if self.registers and sent != [CLIENT_PASSWORD]:
                return 401, {"error": "invalid_client"}
            return 200, {}
        if self.down:
            return 503, {"error": "temporarily_unavailable"}
        self._issued += 1
        renew = {"refresh_token": f"refresh-{self._issued}"} if self.renews else {}
        return 200, {
            "access_token": f"access-{self._issued}",
            "token_type": "Bearer",
            "expires_in": 3600,
            "scope": "tools.read",
            **renew,
        }


class UserSide:
    """使用者授權；``await UserSide(...).start(monkeypatch)``."""

    def __init__(self, root: Path, *, registers: bool = False, renews: bool = True) -> None:
        self.root = root
        self.now = get_current_epoch()
        self.server = AuthorizationServer(registers=registers, renews=renews)
        self.who = SimpleNamespace(human="human-a", identity=soul("soul-a"))

    async def start(self, monkeypatch: pytest.MonkeyPatch) -> Any:
        def clock() -> float:
            return self.now

        async def no_sleep(_seconds: float) -> None:
            return None

        outbound = OAuthHttpClient(
            client=httpx2.AsyncClient(
                transport=httpx2.MockTransport(self.server), follow_redirects=False, trust_env=False
            ),
            epoch_clock=clock,
        )
        self.store = OAuthSqliteStore(
            self.root / "mcp_oauth.sqlite3", OAuthKeyRing(current=OAuthKey.parse(new_key("test")))
        )
        await self.store.prepare_schema()
        profiles = OAuthProfileRepository(self.root / "mcp_oauth_profiles.json")
        await profiles.put(user_profile(registers=self.server.registers))
        self.registry = ProtocolRegistry("__missing_test_registry__.json")
        self.registry.servers = {
            "server-a": ProtocolServerConfig(
                url=MCP, auth_mode="oauth_user", auth_profile_id="profile-a"
            )
        }
        self.runtime = McpOAuthRuntimeService(
            registry=self.registry,
            profiles=profiles,
            store=self.store,
            connector=ConnectorAuthService(
                repository=self.store, outbound=outbound, epoch_clock=clock, sleeper=no_sleep
            ),
            metadata_provider=OAuthMetadataDiscovery(outbound),
            client_registration=OAuthClientRegistrationService(
                repository=self.store, outbound=outbound, epoch_clock=clock
            ),
            callback_policies=(
                OAuthCallbackPolicy(
                    route=CALLBACK,
                    redirect_uri=f"https://proxy.example.test{CALLBACK}",
                    response_mode="form_post",
                ),
            ),
            primary_callback_route=CALLBACK,
            feature_enabled=True,
            authorization_fence=lambda _slot: True,
            epoch_clock=clock,
        )
        self.manager = ProtocolManager(self.registry, oauth_auth_service=self.runtime)
        self.app = FastAPI()

        @self.app.middleware("http")
        async def signed_in(request: Request, call_next: Any) -> Any:
            request.state.human_principal_id = self.who.human
            return await call_next(request)

        self.app.include_router(oauth_router)
        self.app.include_router(workload_router)
        self.app.dependency_overrides[get_verified_identity] = lambda: self.who.identity
        self.app.state.context = {
            "mcp_oauth_runtime": self.runtime,
            "protocol_manager": self.manager,
        }
        for name in ("mcp_oauth", "mcp_oauth_workload"):
            monkeypatch.setattr(f"src.routers.{name}.verify_origin", lambda _request: None)
        monkeypatch.setattr(
            "src.routers.mcp_oauth.permission_service.is_mcp_server_allowed", lambda *_args: True
        )
        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app, raise_app_exceptions=False),
            base_url="http://touka.test",
        )
        return self

    def be(self, human: str, identity: AgentIdentity) -> None:
        self.who.human, self.who.identity = human, identity

    async def press_connect(self) -> dict[str, Any]:
        response = await self.http.post(f"{ACCOUNT}/start", json={})
        assert response.status_code == 200, response.text
        return response.json()

    async def come_back(self, started: dict[str, Any]) -> int:
        """在授權網站按了同意，瀏覽器帶著結果回來."""
        state = parse_qs(urlsplit(started["authorization_url"]).query)["state"][0]
        answer = {"state": state, "code": "code", "iss": ISSUER}
        return (await self.http.post(CALLBACK, data=answer)).status_code

    async def connect(self, human: str = "human-a", soul_name: str = "soul-a") -> None:
        self.be(human, soul(soul_name))
        assert await self.come_back(await self.press_connect()) == 200

    async def disconnect(self) -> int:
        return (await self.http.delete(ACCOUNT)).status_code

    async def bearer(self) -> str:
        """靈魂要呼叫工具時拿到的憑證."""
        credential = await self.runtime.get_bearer_credential(
            server_name="server-a",
            request_context=McpRequestContext(
                request_id="request",
                identity=self.who.identity,
                human_principal_id=self.who.human,
                installation_id="server-a",
                auth_level="Manual",
                origin="foreground",
            ),
            installation_generation=1,
        )
        return credential.authorization_header.get_secret_value()

    async def grants(self) -> list[str]:
        async with aiosqlite.connect(self.root / "mcp_oauth.sqlite3") as db:
            rows = await db.execute("SELECT status FROM oauth_grants ORDER BY created_at")
            return [row[0] for row in await rows.fetchall()]


class WorkloadSide(UserSide):
    """再加工作授權：``owner-1`` 有 Alice、``owner-2`` 有 Bob，只有一個委託編號."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.users = [user("owner-1", "Alice"), user("owner-2", "Bob")]
        self.env: dict[str, str] = {}
        self.delegations_file = root / "mcp_oauth_workload_delegations.json"

    async def start(self, monkeypatch: pytest.MonkeyPatch) -> Any:
        await super().start(monkeypatch)
        self.registry.servers["target"] = ProtocolServerConfig(
            url=MCP,
            auth_mode="oauth_client_credentials",
            auth_profile_id="profile-a",
            workload_authority_kind="owner_delegation",
            workload_delegation_id="delegation-1",
            workload_source_installation_id="server-a",
        )
        self.manager = ProtocolManager(self.registry, oauth_auth_service=self.runtime)
        self.target_generation = self.manager.get_installation_generation("target")
        await self._build()
        return self

    def _save_env(self, values: dict[str, str]) -> bool:
        self.env.update(values)
        return True

    async def _build(self) -> None:
        self.workload = await build_mcp_workload_oauth_runtime_bundle(
            config=McpWorkloadOAuthBootstrapConfig(
                direct_enabled=False,
                delegation_enabled=True,
                config_dir=self.root,
                filesystem_kind="local",
                key_source="managed",
                current_key=self.env.get(WORKLOAD_KEY, ""),
                retiring_keys_json="[]",
                bootstrap_enabled=True,
            ),
            registry=self.registry,
            installation_generation_lookup=self.manager.get_installation_generation,
            owners=CurrentOwnerAuthority(
                auth_service=SimpleNamespace(get_all_users=lambda: self.users)
            ),
            policy=SimpleNamespace(),
            persist_secret=lambda name, value: self._save_env({name: value}),
            persist_secrets=self._save_env,
            read_secrets=lambda: dict(self.env),
            audit_sink=lambda _event: None,
            p8a_runtime=self.runtime,
            p8a_store=self.store,
            close_handles=self.manager.close_workload_authority_handles,
            close_all_handles=self.manager.close_all_workload_handles,
        )
        self.control, self.rotation = self.workload.control, self.workload.rotation
        self.runtime._delegation_disconnect_fence = None  # 新的程序本來是空的
        self.runtime.set_delegation_disconnect_fence(self.control.delegation_disconnect_guard)
        self.manager.set_workload_oauth_service(self.workload.runtime)
        self.app.state.context = {
            "mcp_oauth_runtime": self.runtime,
            "protocol_manager": self.manager,
            "mcp_workload_oauth_control": self.control,
            "mcp_workload_oauth_rotation": self.rotation,
        }

    async def restart(self) -> None:
        await self.workload.topology.aclose()
        await self._build()

    def give_up_quickly(self) -> None:
        """等工作停下的上限：測試不真的等."""
        self.control._revoke_timeout = 0.05
        self.rotation._drain_timeout = 0.05

    async def delegate(self, human: str, agent: str, days: float = 1.0) -> httpx.Response:
        self.be(human, soul(agent))
        return await self.http.put(
            self.delegation(agent),
            json={
                "installation_id": "target",
                "installation_generation": self.target_generation,
                "raw_tool_name": "search",
                "required_scopes": ["tools.read"],
                "expires_at": self.control._clock() + days * 86_400,
            },
        )

    @staticmethod
    def delegation(agent: str) -> str:
        return f"/mcp/agents/{agent}/oauth/delegations/delegation-1"

    async def listed(self, human: str, agent: str) -> int:
        self.be(human, soul(agent))
        response = await self.http.get(f"/mcp/agents/{agent}/oauth/delegations")
        assert response.status_code == 200, response.text
        return len(response.json())

    async def withdraw(self, human: str, agent: str) -> httpx.Response:
        self.be(human, soul(agent))
        return await self.http.delete(self.delegation(agent))

    async def admin(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        self.be("admin-1", ADMIN)
        return await self.http.request(method, f"{WORKLOAD}{path}", **kwargs)

    async def ready(self) -> bool:
        """工作授權是不是開著；卡住時是 ``False``."""
        return await self.workload.store.runtime_authority_ready()

    async def send_in_flight(self) -> Any:
        """一個正在送出、還沒停下來的工作；``permits.release()`` 之後才算停."""
        now = get_current_epoch()
        sending = {
            "task_id": "sending-task",
            "ticket_id": "ticket",
            "egress_kind": "mcp_bearer",
            "method": "tools/call",
            "payload_digest": f"sha256:{'a' * 64}",
            "target_binding_digest": f"sha256:{'b' * 64}",
        }
        permits = self.workload.permits
        permit = await permits.issue(
            authority_key="profile:other:1",
            attempt_number=1,
            issued_at=now - 1,
            expires_at=now + 60,
            **sending,
        )
        await permits.begin_send(permit, now=now, **sending)
        return permit
