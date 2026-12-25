"""一台裝了 Touka 的主機：``.env``、設定資料夾、時鐘，給 MCP 授權金鑰的測試用（ADR-0206、ADR-0207）.

用真的 ``config``、金鑰、組裝與資料庫。容器的環境變數在建立那一刻從 ``.env`` 抄一份，只重開時沿用
那一份：``new_container()`` 是重建，拿同一個 ``container`` 再 ``boot()`` 是只重開。啟動照
``config`` 載入時的順序，全部在 ``tmp_path``。
"""

from __future__ import annotations

import base64
import secrets
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import aiosqlite
from dotenv import dotenv_values
from pydantic import SecretStr
from src import config
from src.protocols.mcp.oauth import bootstrap as user_bootstrap
from src.protocols.mcp.oauth import models
from src.protocols.mcp.oauth.workload.bootstrap import (
    McpWorkloadOAuthBootstrapConfig,
    build_mcp_workload_oauth_runtime_bundle,
)
from src.protocols.registry import ProtocolRegistry, ProtocolServerConfig

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

KEYS = (
    "TOUKA_MCP_OAUTH_KEY",
    "TOUKA_MCP_OAUTH_RETIRED_KEYS",
    "TOUKA_MCP_OAUTH_ROTATION_PHASE",
    "TOUKA_MCP_OAUTH_KEY_EPOCH",
)
WORKLOAD_KEYS = tuple(name.replace("OAUTH_", "OAUTH_WORKLOAD_", 1) for name in KEYS)
SOURCES = ("TOUKA_MCP_OAUTH_KEY_SOURCE", "TOUKA_MCP_OAUTH_WORKLOAD_KEY_SOURCE")
# 和 .env.example 一樣的初值
TEMPLATE = "".join(
    f"{source}=managed\n{key}=\n{retired}=[]\n{phase}=stable\n{epoch}=1\n"
    for source, (key, retired, phase, epoch) in zip(SOURCES, (KEYS, WORKLOAD_KEYS), strict=True)
)
NO_KEYS = "".join(f"{source}=managed\n" for source in SOURCES)
ISSUER, MCP = "https://issuer.example.test", "https://mcp.example.test/mcp"
CALLBACK = "/mcp/oauth/callback"


def new_key(kid: str) -> str:
    encoded = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")
    return f"v1:{kid}:{encoded}"


def key_in_hand(bundle: Any) -> str:
    return bundle.store._keyring.current.kid


class Home:
    """一份 ``.env``、一個設定資料夾、一個時鐘."""

    def __init__(
        self, root: Path, monkeypatch: pytest.MonkeyPatch, *, env_text: str = TEMPLATE
    ) -> None:
        self._patch = monkeypatch
        self.env_path = root / "compose" / ".env"
        self.env_path.parent.mkdir(parents=True)
        self.env_path.write_text(env_text, encoding="utf-8")
        self.config_dir = root / "config"
        self.config_dir.mkdir()
        self.now = 1_800_000_000.0
        monkeypatch.setenv("TOUKA_ENV_FILE", str(self.env_path))
        monkeypatch.setattr(config, "is_bootstrap_enabled", lambda: True)
        monkeypatch.setattr(user_bootstrap, "get_current_epoch", lambda: self.now)
        # 啟動和存好金鑰時會寫環境變數、config 的常數與 settings，測完都要還原。本來沒有的環境變數
        # 要先設再刪才會記下來：只用 delenv 的話，之後寫進去的會留給別的測試。
        providers = (*config.PROVIDER_KEY_URLS, *config.PROVIDER_KEY_URLS.values())
        for name in (*KEYS, *WORKLOAD_KEYS, *SOURCES, *providers):
            monkeypatch.setenv(name, "")
            monkeypatch.delenv(name)
            if hasattr(config, name):
                monkeypatch.setattr(config, name, getattr(config, name))
        monkeypatch.setattr(config, "settings", config.settings.model_copy())

    def new_container(self, **extra: str) -> dict[str, str]:
        """``extra``＝compose 的 ``environment:``，贏過 ``.env``."""
        values = dotenv_values(self.env_path, interpolate=False)
        return {**{name: value or "" for name, value in values.items()}, **extra}

    def env(self, name: str = KEYS[0]) -> str:
        return dotenv_values(self.env_path, interpolate=False).get(name) or ""

    def env_text(self) -> str:
        return self.env_path.read_text(encoding="utf-8")

    def set_env(self, **values: str) -> None:
        kept = [line for line in self.env_text().splitlines() if line.split("=")[0] not in values]
        lines = [*kept, *(f"{name}={value}" for name, value in values.items())]
        self.env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _start(self, container: dict[str, str]) -> config.Settings:
        for name in (*KEYS, *WORKLOAD_KEYS, *SOURCES):
            self._patch.delenv(name, raising=False)
        for name, value in container.items():
            self._patch.setenv(name, value)
        self._patch.setattr(config, "STARTUP_ENV_KEYS", frozenset(config.get_full_env()))
        config._use_env_file()
        self._patch.setattr(config, "settings", config.Settings())
        config.load_env_file_into_environ()
        return config.settings

    async def boot(self, container: dict[str, str]) -> user_bootstrap.McpOAuthRuntimeBundle:
        """使用者授權，參數照 ``main.py`` 的組裝."""
        settings = self._start(container)
        registry = ProtocolRegistry("__missing_test_registry__.json")
        registry.servers = {
            "server-a": ProtocolServerConfig(
                url=MCP, auth_mode="oauth_user", auth_profile_id="profile-a"
            )
        }
        bundle = await user_bootstrap.build_mcp_oauth_runtime_bundle(
            config=user_bootstrap.McpOAuthBootstrapConfig(
                enabled=True,
                config_dir=self.config_dir,
                key_source=settings.TOUKA_MCP_OAUTH_KEY_SOURCE,
                current_key=settings.TOUKA_MCP_OAUTH_KEY,
                retiring_keys_json=settings.TOUKA_MCP_OAUTH_RETIRED_KEYS,
                callback_base_url="https://proxy.example.test",
                bootstrap_enabled=True,
                rotation_phase=settings.TOUKA_MCP_OAUTH_ROTATION_PHASE,
                key_epoch=settings.TOUKA_MCP_OAUTH_KEY_EPOCH,
            ),
            registry=registry,
            authorization_fence=lambda _slot: True,
            persist_secret=config.persist_generated_secret,
            persist_secrets=config.persist_generated_secrets,
            read_secrets=lambda: config.read_persisted_secret_values(KEYS),
        )
        assert bundle is not None
        return bundle

    async def boot_workload(self, container: dict[str, str], *, source: str = "managed") -> Any:
        """工作授權；``main.py`` 沒有接它的錯誤，丟錯就是整個 Proxy 起不來."""
        settings = self._start(container)
        registry = ProtocolRegistry("__missing_test_registry__.json")
        registry.servers = {
            "calendar": ProtocolServerConfig(
                url=MCP,
                auth_mode="oauth_client_credentials",
                auth_profile_id="calendar-workload",
                workload_authority_kind="direct",
            )
        }
        return await build_mcp_workload_oauth_runtime_bundle(
            config=McpWorkloadOAuthBootstrapConfig(
                direct_enabled=True,
                delegation_enabled=False,
                config_dir=self.config_dir,
                filesystem_kind="local",
                key_source=source,
                current_key=settings.TOUKA_MCP_OAUTH_WORKLOAD_KEY,
                retiring_keys_json=settings.TOUKA_MCP_OAUTH_WORKLOAD_RETIRED_KEYS,
                bootstrap_enabled=True,
            ),
            registry=registry,
            installation_generation_lookup=lambda _name: 1,
            owners=SimpleNamespace(),
            policy=SimpleNamespace(),
            persist_secret=config.persist_generated_secret,
            persist_secrets=config.persist_generated_secrets,
            read_secrets=lambda: config.read_persisted_secret_values(WORKLOAD_KEYS),
            audit_sink=lambda _event: None,
        )

    async def db(self, sql: str, args: tuple[Any, ...] = ()) -> list[Any]:
        async with aiosqlite.connect(self.config_dir / "mcp_oauth.sqlite3") as db:
            rows = await (await db.execute(sql, args)).fetchall()
            await db.commit()
            return list(rows)


def _slot(human: str) -> models.OAuthAuthorizationSlotKey:
    return models.OAuthAuthorizationSlotKey(
        human_principal_id=human,
        execution_agent_id="agent-a",
        delegation_digest=None,
        installation_id="server-a",
        installation_generation=3,
        auth_profile_id="profile-a",
    )


async def connect(bundle: Any, now: float, human: str = "human-a", name: str = "one") -> None:
    """``human`` 連接一個帳號，拿到憑證 ``access-<name>``."""
    store = bundle.store
    state = f"state-{human}-{name}-{now}"
    pending = await store.create_transaction(
        slot=_slot(human),
        operation_id=f"operation-{state}",
        raw_state=state,
        payload=models.OAuthTransactionPayload(
            pkce_verifier=SecretStr(f"verifier-{name}"),
            requested_scopes=frozenset({"tools.read"}),
            issuer=ISSUER,
            resource=MCP,
            redirect_uri=f"https://proxy.example.test{CALLBACK}",
            redirect_route=CALLBACK,
            response_mode="form_post",
            profile_generation=1,
            profile_fingerprint="profile-fingerprint",
            auth_profile_id="profile-a",
            human_principal_id=human,
            execution_agent_id="agent-a",
            installation_id="server-a",
            installation_generation=3,
            authorization_endpoint=f"{ISSUER}/authorize",
            token_endpoint=f"{ISSUER}/token",
            code_challenge_methods_supported=("S256",),
            response_modes_supported=("form_post",),
            authorization_response_iss_parameter_supported=True,
            metadata_security_fingerprint="metadata-fingerprint",
        ),
        now=now,
        expires_at=now + 600,
    )
    await store.consume_transaction(state, now=now + 1, redirect_route=CALLBACK)
    assert await store.commit_authorization(
        transaction_id=pending.transaction_id,
        expected_slot_version=pending.slot_version,
        binding=models.OAuthGrantBinding(
            issuer=ISSUER,
            resource=MCP,
            client_id="client-a",
            granted_scopes=frozenset({"tools.read"}),
            profile_generation=1,
            profile_fingerprint="profile-fingerprint",
            registration_version=1,
            metadata_security_fingerprint="metadata-fingerprint",
        ),
        tokens=models.OAuthTokenSet(
            access_token=SecretStr(f"access-{name}"),
            refresh_token=SecretStr(f"refresh-{name}"),
            token_type="Bearer",
            expires_at=now + 86_400 * 365,
            granted_scopes=frozenset({"tools.read"}),
        ),
        now=now + 2,
    )


async def token_of(bundle: Any, now: float, human: str = "human-a") -> str | None:
    """``human`` 現在用得到的憑證；``None``＝畫面上像沒連過."""
    grant = await bundle.store.get_active_grant(_slot(human), now=now)
    return None if grant is None else grant.tokens.access_token.get_secret_value()
