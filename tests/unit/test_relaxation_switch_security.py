"""放寬類的開關（ADR-0370）：每一欄同一條規則，之後加欄位不必改這裡，也不必另外寫程式.

- 值不是剛好 ``true`` 就是關；沒寫的欄位用預設（開）。
- 這一段不是物件、有不認得的鍵，或整份設定讀不到、壞掉：全部關，其他設定照舊。
- 檔案寫錯不能讓啟動健檢中止（不然容器一直重啟），而且從 API 修得回來。
- GET 給生效中的值；只有人類 admin 能改；沒送的鍵（或整段）沿用現值；存別的設定不會打開任何一個。
- 請求裡不認得的鍵照舊 422。

沙箱：autonomy.json 指到 tmp_path，不連任何供應商。每一個測試都對 ``RelaxationsConfig`` 的每一欄跑。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import src.services.autonomy as autonomy_mod
from fastapi.testclient import TestClient
from src.main import app
from src.models.autonomy import AutonomyConfigModel, RelaxationsConfig
from src.services.autonomy import AutonomyConfigHealth, AutonomyService, autonomy_service
from src.services.identity_router import get_verified_identity
from src.utils.bootstrap import ConfigValidationError, validate_live_configs

from tests.unit.test_autonomy_reviewer_authority_security import WHO, _Caller

if TYPE_CHECKING:
    from collections.abc import Iterator

_EXAMPLE = Path(__file__).resolve().parents[2] / "ToukaProxy" / "config" / "autonomy.json.example"
FIELDS = list(RelaxationsConfig.model_fields)
ALL_ON = dict.fromkeys(FIELDS, True)
ALL_OFF = dict.fromkeys(FIELDS, False)
NOT_ADMIN = ["owner_via_x_agent_id", "soul_itself", "debugger", "admin_assuming_soul"]
NOT_TRUE = [False, "true", "false", "yes", 0, 1, None, [], {}]
# 整段讀不懂：不是物件，或多了不認得的鍵（打錯字的「關」、比這一版新的設定檔）
MALFORMED = [None, True, "off", 1, [], ["x"], {"no_such_switch": True}, {**ALL_ON, "typo": False}]


def _with(field: str, value: Any) -> dict[str, Any]:
    return {**ALL_ON, field: value}


def _write(target: Path, section: Any) -> None:
    payload = {"quota": {"daily_max": 7}, "relaxations": section}
    target.write_text(json.dumps(payload), encoding="utf-8")


@pytest.fixture
def config_file(tmp_path, monkeypatch) -> Path:
    target = tmp_path / "autonomy.json"
    target.write_text(json.dumps({"quota": {"daily_max": 50}}), encoding="utf-8")
    monkeypatch.setattr(autonomy_mod, "CONFIG_FILE", target)
    return target


@pytest.fixture
def client(config_file) -> Iterator[TestClient]:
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


def _shown(client: TestClient) -> dict[str, Any]:
    _Caller.identity = WHO["admin"]
    response = client.get("/v1/autonomy")
    assert response.status_code == 200, response.text
    return response.json()["relaxations"]


def _in_effect() -> dict[str, bool]:
    return autonomy_service.relaxations().model_dump()


def _saved(config_file: Path) -> Any:
    return json.loads(config_file.read_text(encoding="utf-8"))["relaxations"]


def _unreadable(monkeypatch: pytest.MonkeyPatch, config: dict[str, Any]) -> None:
    monkeypatch.setattr(
        autonomy_service, "_config_health", AutonomyConfigHealth(degraded=True, reason="x")
    )
    monkeypatch.setattr(autonomy_service, "config", config)


# --- 規則 ---------------------------------------------------------------------------------------


def test_every_switch_is_on_by_default_and_in_the_template():
    assert RelaxationsConfig().model_dump() == ALL_ON
    example = json.loads(_EXAMPLE.read_text(encoding="utf-8"))
    assert example["relaxations"] == ALL_ON
    assert AutonomyConfigModel.model_validate(example).relaxations.model_dump() == ALL_ON
    assert RelaxationsConfig.all_off().model_dump() == ALL_OFF


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("value", NOT_TRUE)
def test_a_value_that_is_not_exactly_true_is_off(field: str, value: Any):
    expected = _with(field, False)
    assert RelaxationsConfig.effective(_with(field, value)).model_dump() == expected
    assert RelaxationsConfig.model_validate(_with(field, value)).model_dump() == expected


@pytest.mark.parametrize("section", MALFORMED)
def test_a_section_that_makes_no_sense_turns_everything_off(section: Any):
    assert RelaxationsConfig.effective(section).model_dump() == ALL_OFF


def test_a_switch_added_later_follows_the_same_rule():
    """之後加一項只要加一個欄位：規則、全關與讀不懂時的處理都自動套用."""

    class Later(RelaxationsConfig):
        one_more: bool = True

    assert Later.effective({}).one_more is True
    assert Later.effective({"one_more": 1}).model_dump() == {**ALL_ON, "one_more": False}
    assert Later.effective({"one_more": True, "typo": False}) == Later.all_off()
    assert Later.all_off().model_dump() == {**ALL_OFF, "one_more": False}


# --- 設定檔 -------------------------------------------------------------------------------------


@pytest.mark.parametrize("section", [*MALFORMED, *(_with(f, v) for f in FIELDS for v in NOT_TRUE)])
def test_a_wrong_hand_edit_never_stops_startup(config_file, caplog, section: Any):
    """啟動健檢通過、服務載得起來；其他設定照檔案，紀錄說得出現在是哪些關著."""
    _write(config_file, section)
    assert validate_live_configs(config_dir=config_file.parent) == ["autonomy.json"]
    with caplog.at_level(logging.WARNING, logger=autonomy_mod.__name__):
        service = AutonomyService()
    assert service.config["quota"]["daily_max"] == 7
    assert service.relaxations() == RelaxationsConfig.effective(section)
    if section in MALFORMED:
        assert service.relaxations() == RelaxationsConfig.all_off()
        assert "relaxations" in caplog.text


@pytest.mark.parametrize("section", [{}, ALL_ON, ALL_OFF])
def test_a_correct_section_loads_without_a_warning(config_file, caplog, section: dict[str, bool]):
    _write(config_file, section)
    with caplog.at_level(logging.WARNING, logger=autonomy_mod.__name__):
        assert AutonomyService().relaxations().model_dump() == {**ALL_ON, **section}
    assert caplog.text == ""


def test_the_other_settings_still_stop_startup_when_wrong(config_file):
    """只有放寬那一段寫錯不擋啟動；其他欄位照舊 fail-fast（ADR-0096）."""
    config_file.write_text(json.dumps({"quota": {"daily_max": "many"}}), encoding="utf-8")
    with pytest.raises(ConfigValidationError, match="autonomy.json"):
        validate_live_configs(config_dir=config_file.parent)


# --- API ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("section", [*MALFORMED, ALL_OFF, {}, {FIELDS[0]: "yes"}])
def test_what_is_shown_is_what_is_in_effect_and_it_can_be_repaired(
    client, config_file, section: Any
):
    _write(config_file, section)
    autonomy_service.reload_all()
    assert _shown(client) == _in_effect() == RelaxationsConfig.effective(section).model_dump()
    assert _post(client, "admin", relaxations=ALL_ON).status_code == 200
    assert _shown(client) == _in_effect() == _saved(config_file) == ALL_ON


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("who", NOT_ADMIN)
def test_only_a_human_admin_changes_a_switch(client, field: str, who: str):
    for current, change in ((ALL_ON, False), (_with(field, False), True)):
        assert _post(client, "admin", relaxations=current).status_code == 200
        response = _post(client, who, relaxations={field: change})
        assert response.status_code == 403, response.text
        assert response.json()["detail"]["code"] == "AUTH_ADMIN_REQUIRED"
        assert _in_effect() == current


@pytest.mark.parametrize("field", FIELDS)
def test_a_human_admin_changes_one_switch_and_the_rest_stay(client, config_file, field: str):
    assert _post(client, "admin", relaxations={field: False}).status_code == 200
    assert _shown(client) == _in_effect() == _saved(config_file) == _with(field, False)
    # 沒送的鍵沿用現值，不是預設值：只送別的鍵不會把關掉的打開
    for other in FIELDS:
        if other != field:
            assert _post(client, "admin", relaxations={other: False}).status_code == 200
            assert _in_effect()[field] is False
    assert _post(client, "admin", relaxations={}).status_code == 200
    assert _in_effect()[field] is False


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("on", [True, False])
def test_a_save_that_fails_changes_nothing(client, config_file, monkeypatch, field: str, on: bool):
    """寫不進去：回報失敗，生效的還是舊的；不能畫面說失敗、放寬卻已經套用."""
    before = _with(field, not on)
    assert _post(client, "admin", relaxations=before).status_code == 200

    def _disk_full(*_args: Any, **_kwargs: Any) -> None:
        raise OSError

    monkeypatch.setattr(autonomy_mod.resource_manager, "write_json", _disk_full)
    assert _post(client, "admin", relaxations={field: on}).status_code == 500
    assert _shown(client) == _in_effect() == _saved(config_file) == before


@pytest.mark.parametrize("field", FIELDS)
def test_a_changed_switch_leaves_who_and_what_in_the_log(client, caplog, field: str):
    with caplog.at_level(logging.WARNING, logger="src.routers.autonomy"):
        assert _post(client, "admin", relaxations=ALL_ON).status_code == 200
        assert "AUDIT" not in caplog.text  # 沒變就不記
        assert _post(client, "admin", relaxations={field: False}).status_code == 200
    (line,) = [r.getMessage() for r in caplog.records if "AUDIT" in r.getMessage()]
    assert WHO["admin"].agent_id in line
    assert line.endswith(f"{ALL_ON} -> {_with(field, False)}")


@pytest.mark.parametrize("value", [v for v in NOT_TRUE if v is not False])
def test_a_request_value_follows_the_same_rule(client, value: Any):
    assert _post(client, "admin", relaxations={FIELDS[0]: value}).status_code == 200
    assert _in_effect() == _with(FIELDS[0], False)


@pytest.mark.parametrize("who", ["owner_via_x_agent_id", "soul_itself", "debugger"])
def test_the_other_settings_need_no_admin_and_keep_the_switches(client, who: str):
    """整份送回生效中的值、舊客戶端沒送這一段，都存得了別的設定，也不會打開關掉的開關."""
    assert _post(client, "admin", relaxations=ALL_OFF).status_code == 200
    for sections in ({"relaxations": ALL_OFF}, {}, {"relaxations": {}}):
        response = _post(client, who, quota={"daily_max": 8}, **sections)
        assert response.status_code == 200, response.text
        assert autonomy_service.config["quota"]["daily_max"] == 8
        assert _in_effect() == ALL_OFF


@pytest.mark.parametrize("section", MALFORMED)
def test_a_request_that_makes_no_sense_is_refused(client, section: Any):
    """不認得的鍵與不是物件的請求說清楚（422），不當成「全部關」存進去."""
    assert _post(client, "admin", relaxations=section).status_code == 422
    assert _in_effect() == ALL_ON


@pytest.mark.parametrize("sections", [{}, {"relaxations": {}}, {"relaxations": ALL_OFF}])
def test_saving_while_the_file_is_unreadable_turns_nothing_on(
    client, config_file, monkeypatch, sections: dict[str, Any]
):
    """讀不到時不知道原本關了沒：一般 Owner 存別的設定，寫回檔案的一定是全部關."""
    _unreadable(monkeypatch, {"quota": {"daily_max": 0}, "relaxations": ALL_ON})
    assert _shown(client) == _in_effect() == ALL_OFF
    assert _post(client, "owner_via_x_agent_id", **sections).status_code == 200
    assert autonomy_service.config_health.degraded is False
    assert _in_effect() == _saved(config_file) == ALL_OFF


def test_turning_a_switch_on_while_unreadable_needs_a_human_admin(client, monkeypatch):
    _unreadable(monkeypatch, {"quota": {"daily_max": 0}})
    on = {"relaxations": {FIELDS[0]: True}}
    assert _post(client, "owner_via_x_agent_id", **on).status_code == 403
    assert _in_effect() == ALL_OFF
    assert _post(client, "admin", **on).status_code == 200
    assert _in_effect() == {**ALL_OFF, FIELDS[0]: True}
