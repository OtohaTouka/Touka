"""C 段放寬的開關（ADR-0371）：預設開、讀設定降級時一律關、只有人類 admin 能改、沒帶就沿用.

沙箱：autonomy.json 指到 tmp_path，不連任何供應商。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import src.services.autonomy as autonomy_mod
from fastapi.testclient import TestClient
from src.main import app
from src.models.autonomy import AutonomyConfigModel, RelaxationsConfig
from src.services.autonomy import AutonomyConfigHealth, autonomy_service
from src.services.identity_router import get_verified_identity
from src.utils.bootstrap import validate_live_configs

from tests.unit.test_autonomy_reviewer_authority_security import WHO, _Caller

if TYPE_CHECKING:
    from collections.abc import Iterator

_EXAMPLE = Path(__file__).resolve().parents[2] / "ToukaProxy" / "config" / "autonomy.json.example"


def test_defaults_are_on():
    assert RelaxationsConfig().readonly_commands is True
    assert AutonomyConfigModel().relaxations.readonly_commands is True
    example = json.loads(_EXAMPLE.read_text(encoding="utf-8"))
    assert example["relaxations"] == {"readonly_commands": True}


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ({}, True),
        ({"relaxations": {}}, True),
        ({"relaxations": {"readonly_commands": True}}, True),
        ({"relaxations": {"readonly_commands": False}}, False),
        ({"relaxations": {"readonly_commands": "yes"}}, False),
        ({"relaxations": {"readonly_commands": 1}}, False),
        ({"relaxations": {"readonly_commands": None}}, False),
        ({"relaxations": ["readonly_commands"]}, False),
        ({"relaxations": True}, False),
        ({"relaxations": None}, False),
    ],
)
def test_switch_reads_the_raw_value(monkeypatch, config: dict[str, Any], expected: bool):
    monkeypatch.setattr(autonomy_service, "config", config)
    assert autonomy_service.readonly_commands_enabled() is expected


def test_degraded_config_turns_it_off(monkeypatch):
    monkeypatch.setattr(autonomy_service, "config", {"relaxations": {"readonly_commands": True}})
    monkeypatch.setattr(
        autonomy_service, "_config_health", AutonomyConfigHealth(degraded=True, reason="x")
    )
    assert autonomy_service.readonly_commands_enabled() is False


@pytest.fixture
def client(tmp_path, monkeypatch) -> Iterator[TestClient]:
    config_file = tmp_path / "autonomy.json"
    config_file.write_text(json.dumps({"quota": {"daily_max": 50}}), encoding="utf-8")
    monkeypatch.setattr(autonomy_mod, "CONFIG_FILE", config_file)
    autonomy_service.reload_all()
    _Caller.identity = WHO["admin"]
    app.dependency_overrides[get_verified_identity] = lambda: _Caller.identity
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.pop(get_verified_identity, None)
    autonomy_service.reload_all()


def _post(client: TestClient, who: str, **sections: Any):
    _Caller.identity = WHO[who]
    return client.post("/v1/autonomy", json={"quota": {"daily_max": 50}, **sections})


def _off() -> dict[str, Any]:
    return {"relaxations": {"readonly_commands": False}}


@pytest.mark.parametrize("who", ["owner_via_x_agent_id", "soul_itself", "debugger"])
def test_only_a_human_admin_changes_the_switch(client, who: str):
    response = _post(client, who, **_off())
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "AUTH_ADMIN_REQUIRED"
    assert autonomy_service.readonly_commands_enabled() is True


def test_a_human_admin_turns_it_off(client):
    assert _post(client, "admin", **_off()).status_code == 200
    assert autonomy_service.config["relaxations"] == {"readonly_commands": False}
    assert autonomy_service.readonly_commands_enabled() is False


@pytest.mark.parametrize("sections", [{}, {"relaxations": {"readonly_commands": False}}])
def test_saving_while_degraded_never_turns_the_switch_on(client, monkeypatch, sections):
    """設定檔讀不到時不知道原本關了沒：一般 Owner 存別的設定，寫回檔案的一定是關。"""
    monkeypatch.setattr(
        autonomy_service, "_config_health", AutonomyConfigHealth(degraded=True, reason="x")
    )
    monkeypatch.setattr(autonomy_service, "config", {"quota": {"daily_max": 0}})
    shown = client.get("/v1/autonomy").json()
    assert shown["relaxations"] == {"readonly_commands": False}
    assert _post(client, "owner_via_x_agent_id", **sections).status_code == 200
    assert autonomy_service.config_health.degraded is False
    assert autonomy_service.config["relaxations"] == {"readonly_commands": False}
    assert autonomy_service.readonly_commands_enabled() is False


def test_turning_it_on_while_degraded_needs_a_human_admin(client, monkeypatch):
    on = {"relaxations": {"readonly_commands": True}}
    monkeypatch.setattr(
        autonomy_service, "_config_health", AutonomyConfigHealth(degraded=True, reason="x")
    )
    assert _post(client, "owner_via_x_agent_id", **on).status_code == 403
    assert autonomy_service.readonly_commands_enabled() is False
    assert _post(client, "admin", **on).status_code == 200
    assert autonomy_service.readonly_commands_enabled() is True


_WRONG_VALUES = [
    {"readonly_commands": "false"},
    {"readonly_commands": "true"},
    {"readonly_commands": 0},
    {"readonly_commands": 1},
    {"readonly_commands": None},
    ["readonly_commands"],
    True,
    None,
]


@pytest.mark.parametrize("value", _WRONG_VALUES)
def test_a_wrong_hand_edit_does_not_stop_startup(tmp_path, value: Any):
    """手改寫錯型別只當作關：不能讓啟動健檢中止、容器一直重啟。"""
    target = tmp_path / "autonomy.json"
    target.write_text(json.dumps({"relaxations": value}), encoding="utf-8")
    assert validate_live_configs(config_dir=tmp_path) == ["autonomy.json"]
    config = AutonomyConfigModel.model_validate({"relaxations": value})
    assert config.relaxations.readonly_commands is False


@pytest.mark.parametrize("value", _WRONG_VALUES)
def test_a_wrong_hand_edit_can_be_fixed_from_the_api(client, monkeypatch, value: Any):
    monkeypatch.setattr(autonomy_service, "config", {"relaxations": value})
    response = client.get("/v1/autonomy")
    assert response.status_code == 200
    assert response.json()["relaxations"] == {"readonly_commands": False}
    on = {"relaxations": {"readonly_commands": True}}
    assert _post(client, "admin", **on).status_code == 200
    assert autonomy_service.readonly_commands_enabled() is True


def test_an_owner_sending_back_the_same_value_is_fine(client):
    on = {"relaxations": {"readonly_commands": True}}
    assert _post(client, "owner_via_x_agent_id", **on).status_code == 200


def test_a_request_without_the_field_keeps_the_current_value(client):
    assert _post(client, "admin", **_off()).status_code == 200
    # 舊的客戶端或少送欄位：不能靠預設值把關掉的開關重新打開，一般 Owner 也存得了別的設定
    assert _post(client, "owner_via_x_agent_id").status_code == 200
    assert autonomy_service.readonly_commands_enabled() is False
    assert autonomy_service.config["relaxations"] == {"readonly_commands": False}
