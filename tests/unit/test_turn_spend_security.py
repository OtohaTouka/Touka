"""一輪花費上限的主權（ADR-NNNN）：誰能改、值的範圍、請求塞不進假帳、記帳點只有兩個.

沙箱：autonomy.json 指到 tmp_path，不連任何供應商。
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from src.adapters.schemas import AnthropicRequest, OpenAIChatRequest
from src.models.autonomy import AutonomyConfigModel, TurnCapConfig
from src.services.autonomy import autonomy_service
from src.services.turn_spend import TURN_SPEND
from src.utils import bootstrap

from tests.unit.test_autonomy_reviewer_authority_security import _post
from tests.unit.test_autonomy_reviewer_authority_security import client as client

_SRC = Path(__file__).resolve().parents[2] / "ToukaProxy" / "src"
_EXAMPLE = _SRC.parent / "config" / "autonomy.json.example"
RAISED = {"enabled": True, "max_cost_usd": 100}


def _stored() -> dict[str, Any] | None:
    return autonomy_service.config.get("turn_cap")


@pytest.mark.parametrize("change", [RAISED, {"enabled": False}])
@pytest.mark.parametrize(
    "who", ["owner_via_x_agent_id", "soul_itself", "debugger", "admin_assuming_soul"]
)
def test_a_soul_cannot_change_its_own_cap(client: Any, who: str, change: dict[str, Any]) -> None:
    response = _post(client, who, turn_cap=change)
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "AUTH_ADMIN_REQUIRED"
    assert _stored() is None


def test_a_human_admin_can_change_it_and_it_takes_effect(client: Any) -> None:
    assert autonomy_service.turn_cap_usd() == 5.0
    assert _post(client, "admin", turn_cap=RAISED).status_code == 200
    assert _stored() == RAISED and autonomy_service.turn_cap_usd() == 100
    assert _post(client, "admin", turn_cap={"enabled": False}).status_code == 200
    assert autonomy_service.turn_cap_usd() is None
    assert client.get("/v1/autonomy").json()["turn_cap"] == {"enabled": False, "max_cost_usd": 5.0}


def test_leaving_it_out_keeps_the_stored_value(client: Any) -> None:
    """更新前開著的分頁送整份設定時不知道這段：不能悄悄改回預設，也不算變更."""
    _post(client, "admin", turn_cap={"enabled": True, "max_cost_usd": 2.5})
    for who in ("soul_itself", "admin"):
        assert _post(client, who).status_code == 200
        assert _stored() == {"enabled": True, "max_cost_usd": 2.5}
    # 原樣送回也不算變更
    response = _post(client, "soul_itself", turn_cap={"enabled": True, "max_cost_usd": 2.5})
    assert response.status_code == 200


@pytest.mark.parametrize("value", ["0", "-1", "1000.01", '"x"', "null"])
def test_values_that_make_no_sense_are_refused(client: Any, value: str) -> None:
    body = f'{{"quota": {{"daily_max": 50}}, "turn_cap": {{"max_cost_usd": {value}}}}}'
    response = client.post(
        "/v1/autonomy", content=body, headers={"content-type": "application/json"}
    )
    assert response.status_code == 422, response.text
    assert _stored() is None


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_values_that_are_not_numbers_are_refused(value: float) -> None:
    with pytest.raises(ValidationError):
        TurnCapConfig(max_cost_usd=value)


def test_startup_check_rejects_a_zero_cap(tmp_path: Path) -> None:
    """手改成 0 時啟動檢查會中止啟動：要關掉用 ``enabled: false``."""
    config = json.loads(_EXAMPLE.read_text(encoding="utf-8"))
    assert AutonomyConfigModel.model_validate(config).turn_cap == TurnCapConfig()
    target = tmp_path / "autonomy.json"
    for cap in ({"enabled": False}, {"enabled": True, "max_cost_usd": 0.5}):
        target.write_text(json.dumps({**config, "turn_cap": cap}), encoding="utf-8")
        assert bootstrap.validate_live_configs(tmp_path) == ["autonomy.json"]
    config["turn_cap"]["max_cost_usd"] = 0
    target.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(bootstrap.ConfigValidationError):
        bootstrap.validate_live_configs(tmp_path)


@pytest.mark.parametrize("model", [OpenAIChatRequest, AnthropicRequest])
def test_a_request_body_cannot_bring_its_own_ledger(model: Any) -> None:
    body = {"model": "m", "messages": [{"role": "user", "content": "x"}], "max_tokens": 10,
            TURN_SPEND: {"cap_usd": None}}
    request = model.model_validate(body)
    assert TURN_SPEND not in model.model_fields
    # 帶進來的欄位不會變成 ctx：聊天端點逐項寫 ctx，沒有這個鍵
    router = (_SRC / "routers" / "proxy.py").read_text(encoding="utf-8")
    assert "turn_spend" not in router and request.model == "m"


def _calls(name: str) -> set[str]:
    found = set()
    for path in _SRC.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        if name not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Call):
                called = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
                if called == name:
                    found.add(path.relative_to(_SRC).as_posix())
    return found


def test_there_are_only_two_places_that_book() -> None:
    """同一筆記兩次會讓上限提早一半：多一個記帳點就要重新想過."""
    assert _calls("book_usage") == {"handlers/react_core.py", "services/turn_spend.py"}
    assert _calls("book_side_call") == {"services/completion.py"}
    assert _calls("bind_turn_spend") == {
        "services/tool_executor.py", "services/compactor.py"
    }
