"""寫進 .env 的值不能夾帶換行或 NUL（2026-12-09，ADR-0352 PR 1a 審查）。

.env 一行一個設定：值裡的換行會多出一行別的設定，例如經 ``/admin/setup/apply`` 的
``dispatch_token`` 夾帶 ``TOUKA_AUTH_SECRET=...``，下次重啟就換成攻擊者選的認證金鑰。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from src.main import app
from src.models.identity import AgentIdentity
from src.routers.config import _require_config_role
from src.routers.setup import get_setup_service, require_admin
from src.services import setup_service
from src.services.setup_service import SetupService
from src.utils.env_line import breaks_env_line

from tests.helpers.step_up_users import isolated_users

BREAKS = ["\n", "\r", "\0"]
ORIGINAL = "DISPATCH_TOKEN=keep-me\n"
FIELDS = ["dispatch_token", "auth_secret", "data_path", "workspace_root", "embedding_model"]


@pytest.fixture(autouse=True)
def _clean():
    with isolated_users():
        yield
    app.dependency_overrides.clear()


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    # 容器模式不檢查路徑存在，才測得到路徑欄位本身的換行
    monkeypatch.setattr(setup_service, "_is_running_in_docker", lambda: True)
    path = tmp_path / ".env"
    path.write_text(ORIGINAL, encoding="utf-8")
    return path


def _admin(gate):
    app.dependency_overrides[gate] = lambda: AgentIdentity.for_role(
        agent_id="DebugAgent", role="admin", is_human=True
    )


@pytest.mark.parametrize("ch", BREAKS)
def test_line_breaks_are_detected(ch):
    assert breaks_env_line(f"a{ch}b")
    assert not breaks_env_line("plain-value with spaces=and equals")


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("ch", BREAKS)
def test_setup_service_refuses_line_breaks_and_writes_nothing(env_file, field, ch):
    values = {"dispatch_token": "fine-token-value"}
    values[field] = f"value{ch}TOUKA_AUTH_SECRET={'f' * 64}"
    with pytest.raises(ValueError, match=field):
        SetupService(env_file_path=str(env_file)).apply(**values)
    assert env_file.read_text(encoding="utf-8") == ORIGINAL


def test_setup_endpoint_refuses_an_injected_setting(env_file):
    _admin(require_admin)
    app.dependency_overrides[get_setup_service] = lambda: SetupService(
        env_file_path=str(env_file)
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.post(
            "/admin/setup/apply",
            json={"dispatch_token": f"tok-123\nTOUKA_AUTH_SECRET={'f' * 64}"},
        )
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "VALIDATION_ERROR"
    assert env_file.read_text(encoding="utf-8") == ORIGINAL


@pytest.mark.parametrize(
    "settings",
    [
        {"SOME_KEY": f"v\nTOUKA_AUTH_SECRET={'f' * 64}"},
        {"SOME_KEY": "v\rX=1"},
        {"SOME_KEY": "v\0"},
        {"SOME\nTOUKA_AUTH_SECRET": "v"},
    ],
)
def test_config_env_refuses_line_breaks_in_keys_and_values(settings):
    _admin(_require_config_role)
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.post("/config/env", json={"settings": settings})
    assert resp.status_code == 422
