"""P5：權限設定啟動 fail-fast 與熱重載 last-known-good 保護。"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from src.core.exceptions import ErrorCode, ToukaException
from src.main import app
from src.models.identity import AgentIdentity
from src.models.permissions import PermissionsConfig
from src.routers import observability, permissions
from src.services import permission_service as permission_module
from src.services.identity_router import get_verified_identity
from src.services.permission_service import (
    DEFAULT_PERMISSIONS_MODEL,
    PermissionService,
)

if TYPE_CHECKING:
    from pathlib import Path


ADMIN = AgentIdentity.for_role(agent_id="admin", role="admin", is_human=True)


def _build_service(config_path: Path) -> PermissionService:
    PermissionService.reset_singleton()
    return PermissionService(
        config_path=str(config_path),
        identity_path=str(config_path.with_name("missing_identity.json")),
        policy_path=str(config_path.with_name("missing_policies.json")),
    )


def _write_permissions(config_path: Path, allowed_tool: str) -> None:
    config_path.write_text(
        json.dumps(
            {
                "roles": {
                    "Owner": {
                        "allowed_tools": [allowed_tool],
                    }
                }
            }
        ),
        encoding="utf-8",
    )


def test_startup_rejects_nonempty_invalid_permissions(tmp_path: Path) -> None:
    config_path = tmp_path / "permissions.json"
    config_path.write_text(
        json.dumps({"roles": {"Owner": {"allowed_tools": "not-a-list"}}}),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError, match=r"roles\.Owner\.allowed_tools"):
        _build_service(config_path)

    PermissionService.reset_singleton()


@pytest.mark.asyncio
async def test_hot_reload_retains_last_good_and_reports_degraded_health(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    config_path = tmp_path / "permissions.json"
    _write_permissions(config_path, "read_file")
    service = _build_service(config_path)
    previous = service.roles_config

    config_path.write_text("{invalid-json", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert service.reload_all() is False

    assert service.roles_config is previous
    assert service.permission_config_health.degraded is True
    assert service.permission_config_health.reason == "permissions_config_reload_failed"
    assert any(
        "AUDIT:" in record.getMessage() and "last-known-good" in record.getMessage()
        for record in caplog.records
    )

    monkeypatch.setattr(observability, "permission_service", service)
    degraded_basic = await observability.health_check()
    assert degraded_basic.status == "degraded"
    assert degraded_basic.permission_config_degraded is True
    assert degraded_basic.permission_config_degraded_reason == "permissions_config_reload_failed"

    degraded = await observability.get_system_health()
    assert degraded.status == "degraded"
    assert degraded.permission_config_degraded is True
    assert degraded.permission_config_degraded_reason == "permissions_config_reload_failed"

    _write_permissions(config_path, "write_file")
    assert service.reload_all() is True
    assert service.roles_config is not previous
    assert service.roles_config.roles["Owner"].allowed_tools == ["write_file"]
    assert service.permission_config_health.degraded is False
    assert service.permission_config_health.reason == ""

    recovered_basic = await observability.health_check()
    assert recovered_basic.status == "healthy"
    assert recovered_basic.permission_config_degraded is False
    assert recovered_basic.permission_config_degraded_reason == ""

    recovered = await observability.get_system_health()
    assert recovered.status == "healthy"
    assert recovered.permission_config_degraded is False
    assert recovered.permission_config_degraded_reason == ""
    PermissionService.reset_singleton()


@pytest.mark.parametrize("contents", [None, "", "{}"])
def test_bootstrap_absent_or_empty_permissions_uses_fallback(
    tmp_path: Path,
    contents: str | None,
) -> None:
    config_path = tmp_path / "permissions.json"
    if contents is not None:
        config_path.write_text(contents, encoding="utf-8")

    service = _build_service(config_path)

    assert service.roles_config is DEFAULT_PERMISSIONS_MODEL
    assert service.permission_config_health.degraded is False
    PermissionService.reset_singleton()


@pytest.fixture
def saved_permissions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """權限頁的存檔端點，接到一份暫存的權限檔；回 (檔案, 服務, 通知過的設定)."""
    config_path = tmp_path / "permissions.json"
    _write_permissions(config_path, "read")
    service = _build_service(config_path)
    told: list[str] = []
    monkeypatch.setattr(permissions, "permission_service", service)
    monkeypatch.setattr(permissions, "notify_config_change", told.append)
    monkeypatch.setattr(permissions.agent_service, "sync_with_permissions", lambda: None)
    yield config_path, service, told
    PermissionService.reset_singleton()


def _wanted(tool: str) -> PermissionsConfig:
    return PermissionsConfig.model_validate({"roles": {"Owner": {"allowed_tools": [tool]}}})


async def test_saving_permissions_writes_the_file_and_takes_effect(
    saved_permissions, monkeypatch: pytest.MonkeyPatch
) -> None:
    """存好就生效並通知；代理人名冊同步失敗只記紀錄，權限已經存好了."""
    config_path, service, told = saved_permissions

    def _boom() -> None:
        raise OSError

    monkeypatch.setattr(permissions.agent_service, "sync_with_permissions", _boom)

    result = await permissions.update_permissions(_wanted("write"), ADMIN)

    assert result["status"] == "success"
    on_disk = json.loads(config_path.read_text(encoding="utf-8"))
    assert on_disk["roles"]["Owner"]["allowed_tools"] == ["write"]
    assert service.roles_config.roles["Owner"].allowed_tools == ["write"]
    assert told == ["permissions"]


async def test_a_failed_permission_save_says_so_and_changes_nothing(
    saved_permissions, monkeypatch: pytest.MonkeyPatch
) -> None:
    """寫不進去：回錯誤、不說「已更新」，檔案與正在用的權限都還是舊的."""
    config_path, service, told = saved_permissions
    before = config_path.read_bytes()

    def _full(*_args: object, **_kwargs: object) -> None:
        raise OSError

    monkeypatch.setattr(permission_module.resource_manager, "write_file_text", _full)

    with pytest.raises(ToukaException) as caught:
        await permissions.update_permissions(_wanted("write"), ADMIN)

    monkeypatch.undo()
    assert caught.value.code == ErrorCode.CONFIG_SAVE_FAILED
    assert config_path.read_bytes() == before
    assert service.roles_config.roles["Owner"].allowed_tools == ["read"]
    assert told == []


@pytest.mark.parametrize("role", ["normal", "admin"])
def test_only_an_admin_can_save_permissions(saved_permissions, role: str) -> None:
    """走完整的端點：一般使用者送合法的內容也改不了."""
    config_path, _service, told = saved_permissions
    before = config_path.read_bytes()
    caller = AgentIdentity.for_role(agent_id="someone", role=role, is_human=True)
    app.dependency_overrides[get_verified_identity] = lambda: caller
    try:
        response = TestClient(app).post(
            "/v1/permissions", json=_wanted("write").model_dump(mode="json")
        )
    finally:
        app.dependency_overrides.pop(get_verified_identity, None)

    allowed = role == "admin"
    assert response.status_code == (200 if allowed else 403)
    assert (config_path.read_bytes() != before) is allowed
    assert told == (["permissions"] if allowed else [])
