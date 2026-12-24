"""離開許可的開關與名單（D4a-2，ADR-0374）：預設關、三種讀取結果、只有人類管理員能改.

- 值不是剛好 ``true`` 就是關；讀不到、整份壞掉、這一段寫壞都是「不知道」（``None``），不當成關，
  才不會因為讀檔出錯一次就把許可永久結束。
- 檔案寫錯不擋開機，GET、POST 照樣能用，從頁面修得回來。
- 名單只給人類管理員看；Debugger 與代打的管理員把看到的原樣送回不會清掉名單。
  靈魂身分整個端點都不能用（ADR-0377）。
- 存好之後馬上結束不再成立的許可（誰存的都一樣）；人類管理員送了這一段時，結束失敗要看得到。

沙箱：autonomy.json 指到 tmp_path，不連任何供應商。
"""

from __future__ import annotations

import json
import logging
import sys
from typing import TYPE_CHECKING, Any

import pytest
import src.routers.autonomy as router_mod
import src.services.autonomy as autonomy_mod
from src.models.autonomy import AutonomyConfigModel, AwayPermitConfig
from src.services.autonomy import AutonomyService, autonomy_service
from src.utils.bootstrap import validate_live_configs

from tests.unit.test_autonomy_reviewer_authority_security import (
    PASS_THE_GATE,
    REFUSAL,
    SOULS,
    WHO,
    _Caller,
)
from tests.unit.test_relaxation_switch_security import _EXAMPLE
from tests.unit.test_relaxation_switch_security import client as client
from tests.unit.test_relaxation_switch_security import config_file as config_file

if TYPE_CHECKING:
    from pathlib import Path
    from types import FrameType

    from fastapi.testclient import TestClient

OFF = {"enabled": False, "accounts": {}}
ON = {"enabled": True, "accounts": {"u1": {"max_total_usd": 7.5}, "u2": {"max_total_usd": 20.0}}}
FEWER = {"enabled": True, "accounts": {"u1": {"max_total_usd": 7.5}}}
RAISED = {"enabled": True, "accounts": {"u1": {"max_total_usd": 9.25}}}
HIDDEN = {"enabled": True, "accounts": {}}  # 不是人類管理員看到的
NOT_TRUE = [False, "true", "yes", 0, 1, None, [], {}]
MALFORMED = [
    None,
    True,
    "on",
    [],
    {"enabled": True, "typo": 1},
    {"enabled": True, "accounts": ["u1"]},
    {"enabled": True, "accounts": {"u1": None}},
    {"enabled": True, "accounts": {"u1": {"max": 5}}},
    {"enabled": True, "accounts": {"u1": {"max_total_usd": 0}}},
    {"enabled": True, "accounts": {"u1": {"max_total_usd": -1}}},
    {"enabled": True, "accounts": {"u1": {"max_total_usd": 1000.5}}},
    {"enabled": True, "accounts": {"u1": {"max_total_usd": "lots"}}},
    {"enabled": True, "accounts": {f"u{n}": {} for n in range(201)}},
]


class _Ended:
    """``end_not_allowed`` 的替身：記下叫的時候設定是什麼."""

    def __init__(self) -> None:
        self.seen: list[bool | None] = []
        self.checked = True

    async def end_not_allowed(self) -> bool:
        permit = autonomy_service.away_permit()
        self.seen.append(None if permit is None else permit.enabled)
        return self.checked


@pytest.fixture
def ended(monkeypatch) -> _Ended:
    made = _Ended()
    monkeypatch.setattr(router_mod, "away_permits", made)
    return made


def _write(target: Path, section: Any) -> None:
    payload = {"quota": {"daily_max": 7}, "away_permit": section}
    target.write_text(json.dumps(payload), encoding="utf-8")


def _post(client: TestClient, who: str, **sections: Any) -> Any:
    _Caller.identity = WHO[who]
    return client.post("/v1/autonomy", json={"quota": {"daily_max": 50}, **sections})


def _shown(client: TestClient, who: str = "admin") -> Any:
    _Caller.identity = WHO[who]
    response = client.get("/v1/autonomy")
    assert response.status_code == 200, response.text
    return response.json()["away_permit"]


def _in_effect() -> dict[str, Any] | None:
    permit = autonomy_service.away_permit()
    return None if permit is None else permit.model_dump()


# --- 規則與三種讀取結果 ---------------------------------------------------------------------------


def test_it_is_off_by_default_and_in_the_template() -> None:
    assert AwayPermitConfig().model_dump() == OFF
    example = json.loads(_EXAMPLE.read_text(encoding="utf-8"))
    assert example["away_permit"] == OFF
    assert AutonomyConfigModel.model_validate(example).away_permit.model_dump() == OFF


@pytest.mark.parametrize("value", NOT_TRUE)
def test_a_switch_that_is_not_exactly_true_is_off(value: Any) -> None:
    found = AwayPermitConfig.effective({**ON, "enabled": value})
    assert found is not None
    assert found.model_dump() == {**ON, "enabled": False}


@pytest.mark.parametrize("section", [{}, OFF, ON, {"enabled": True, "accounts": {"u1": {}}}])
def test_a_correct_section_is_what_it_says(config_file, caplog, section: Any) -> None:
    _write(config_file, section)
    with caplog.at_level(logging.WARNING, logger=autonomy_mod.__name__):
        service = AutonomyService()
    assert service.away_permit() == AwayPermitConfig.model_validate(section)
    assert caplog.text == ""


@pytest.mark.parametrize("content", [None, "{}", '{"quota": {"daily_max": 7}}'])
def test_without_the_section_it_is_surely_off(config_file, content: str | None) -> None:
    if content is None:
        config_file.unlink()
    else:
        config_file.write_text(content, encoding="utf-8")
    assert AutonomyService().away_permit() == AwayPermitConfig()


@pytest.mark.parametrize("section", MALFORMED)
def test_a_section_that_makes_no_sense_is_unknown_and_does_not_stop_startup(
    config_file, caplog, section: Any
) -> None:
    _write(config_file, section)
    assert validate_live_configs(config_dir=config_file.parent) == ["autonomy.json"]
    with caplog.at_level(logging.WARNING, logger=autonomy_mod.__name__):
        service = AutonomyService()
    assert service.away_permit() is None
    assert service.config["quota"]["daily_max"] == 7
    assert "away_permit" in caplog.text


@pytest.mark.parametrize("content", ["{broken", "[]", '"text"', '{"away_permit": {"enabled": NaN'])
def test_a_file_that_is_broken_as_a_whole_is_unknown(config_file, content: str) -> None:
    config_file.write_text(content, encoding="utf-8")
    assert AutonomyService().away_permit() is None


@pytest.mark.parametrize("number", ["NaN", "Infinity"])
def test_an_amount_that_is_not_a_number_is_unknown(config_file, number: str) -> None:
    config_file.write_text(
        f'{{"away_permit": {{"accounts": {{"u1": {{"max_total_usd": {number}}}}}}}}}',
        encoding="utf-8",
    )
    assert AutonomyService().away_permit() is None


def _denied(*_args: Any) -> str:
    raise PermissionError


def test_a_file_that_cannot_be_read_is_unknown(config_file, monkeypatch) -> None:
    _write(config_file, ON)
    monkeypatch.setattr(autonomy_mod.resource_manager, "read_file_text", _denied)
    service = AutonomyService()
    assert service.config_health.degraded
    assert service.away_permit() is None


def _each_step_of_a_reload(seen: list[bool | None]) -> None:
    """重新載入跑到每一行時，許可檢查會得到什麼（另一個執行緒正好在那時問）."""

    def _trace(frame: FrameType, event: str, _arg: object) -> Any:
        if frame.f_code is not AutonomyService._load_config.__code__:
            return None
        if event == "line":
            permit = autonomy_service.away_permit()
            seen.append(None if permit is None else permit.enabled)
        return _trace

    before = sys.gettrace()
    sys.settrace(_trace)
    try:
        autonomy_service.reload_all()
    finally:
        sys.settrace(before)


@pytest.mark.parametrize("before", ["on", "unreadable", "broken"])
@pytest.mark.parametrize("after", ["on", "unreadable", "broken"])
def test_a_reload_never_looks_switched_off_on_the_way(
    config_file, monkeypatch, before: str, after: str
) -> None:
    """匯入設定在另一個執行緒重新載入：載入到一半不能看成「確定關」，那會把許可永久結束."""

    content = {"on": lambda *_a: json.dumps({"away_permit": ON}), "unreadable": _denied,
               "broken": lambda *_a: "{broken"}  # fmt: skip
    monkeypatch.setattr(autonomy_mod.resource_manager, "read_file_text", content[before])
    autonomy_service.reload_all()
    monkeypatch.setattr(autonomy_mod.resource_manager, "read_file_text", content[after])
    seen: list[bool | None] = []
    _each_step_of_a_reload(seen)
    assert len(seen) > 5 and False not in seen
    assert _in_effect() == (ON if after == "on" else None)


# --- API ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("section", MALFORMED)
def test_a_broken_section_can_be_repaired_from_the_page(
    client, config_file, ended, section: Any
) -> None:
    """GET、POST 都打得開；別人存別的設定也不會失敗，寫回去的是關."""
    _write(config_file, section)
    autonomy_service.reload_all()
    assert _shown(client) == OFF
    assert _post(client, "admin", away_permit=ON).status_code == 200
    assert _shown(client) == _in_effect() == ON
    _write(config_file, section)
    autonomy_service.reload_all()
    assert _post(client, "debugger").status_code == 200
    assert _in_effect() == OFF


@pytest.mark.parametrize("who", PASS_THE_GATE)
def test_only_a_human_admin_sees_the_list(client, ended, who: str) -> None:
    assert _post(client, "admin", away_permit=ON).status_code == 200
    assert _shown(client, who) == HIDDEN
    assert _shown(client) == ON


@pytest.mark.parametrize("who", SOULS)
def test_a_soul_does_not_even_see_the_switch(client, ended, who: str) -> None:
    assert _post(client, "admin", away_permit=ON).status_code == 200
    _Caller.identity = WHO[who]
    response = client.get("/v1/autonomy")
    assert (response.status_code, response.json()["detail"]["code"]) == (403, REFUSAL[who])


@pytest.mark.parametrize("who", REFUSAL)
@pytest.mark.parametrize(
    "change",
    [
        {"enabled": False},
        OFF,
        ON,  # 猜對了名單也不行：和他看得到的不同就是要改
        {"accounts": {"u1": {"max_total_usd": 7.5}}},
        {"enabled": True, "accounts": {"rv-owner": {}}},
    ],
)
def test_nobody_else_changes_it(client, ended, who: str, change: dict[str, Any]) -> None:
    assert _post(client, "admin", away_permit=ON).status_code == 200
    ended.seen.clear()
    response = _post(client, who, away_permit=change)
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == REFUSAL[who]
    assert _in_effect() == ON
    assert ended.seen == []


@pytest.mark.parametrize("who", REFUSAL)
def test_nobody_else_can_turn_it_on(client, ended, who: str) -> None:
    assert _post(client, who, away_permit={"enabled": True}).status_code == 403
    assert _in_effect() == OFF


@pytest.mark.parametrize("who", PASS_THE_GATE)
@pytest.mark.parametrize("sections", [{}, {"away_permit": {}}, {"away_permit": HIDDEN}])
def test_sending_back_what_was_seen_keeps_the_list(
    client, config_file, ended, who: str, sections: dict[str, Any]
) -> None:
    assert _post(client, "admin", away_permit=ON).status_code == 200
    ended.seen.clear()
    response = _post(client, who, quota={"daily_max": 8}, **sections)
    assert response.status_code == 200, response.text
    assert autonomy_service.config["quota"]["daily_max"] == 8
    assert _in_effect() == ON
    assert json.loads(config_file.read_text(encoding="utf-8"))["away_permit"] == ON
    assert ended.seen == [True]  # 查過，還是開著的


def test_a_human_admin_changes_one_part_and_the_rest_stays(client, ended) -> None:
    assert _post(client, "admin", away_permit=ON).status_code == 200
    assert _post(client, "admin", away_permit={"enabled": False}).status_code == 200
    assert _in_effect() == {**ON, "enabled": False}
    only = {"u1": {"max_total_usd": 3.0}}
    assert _post(client, "admin", away_permit={"accounts": only}).status_code == 200
    assert _in_effect() == {"enabled": False, "accounts": only}  # 名單整份換，拿得掉人
    assert _post(client, "admin").status_code == 200
    assert _in_effect() == {"enabled": False, "accounts": only}


@pytest.mark.parametrize("section", MALFORMED)
def test_a_request_that_makes_no_sense_is_refused(client, ended, section: Any) -> None:
    assert _post(client, "admin", away_permit=section).status_code == 422
    assert _in_effect() == OFF


def test_a_change_leaves_who_and_what_in_the_log(client, ended, caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="src.routers.autonomy"):
        assert _post(client, "admin", away_permit=OFF).status_code == 200
        assert "AUDIT" not in caplog.text  # 沒變就不記
        assert _post(client, "admin", away_permit=ON).status_code == 200
        assert _post(client, "admin", away_permit=FEWER).status_code == 200
        assert _post(client, "admin", away_permit=RAISED).status_code == 200  # 只改金額也記
    lines = [r.getMessage() for r in caplog.records if "AUDIT" in r.getMessage()]
    assert [line.partition(": ")[2].partition(": ")[2] for line in lines] == [
        "(False, 0) -> (True, 2)",
        "(True, 2) -> (True, 1)",
        "(True, 1) -> (True, 1)",
    ]
    assert all(WHO["admin"].agent_id in line for line in lines)
    # Debugger 與代打的管理員也讀得到系統 log（``/logs/recent``），名單只給人類管理員看：
    # 編號與金額不寫
    assert not any(text in caplog.text for text in ("u1", "u2", "7.5", "20.0", "9.25"))


def test_replacing_a_section_nobody_could_read_leaves_a_line(
    client, config_file, ended, caplog
) -> None:
    """手改寫壞的名單，被別人存別的設定時寫回「關」：看不到舊的內容，但要知道是誰、什麼時候."""
    _write(config_file, {"enabled": True, "accounts": {"u1": {"max_total_usd": 5000}}})
    autonomy_service.reload_all()
    with caplog.at_level(logging.WARNING, logger="src.routers.autonomy"):
        assert _post(client, "debugger").status_code == 200
        assert _post(client, "debugger").status_code == 200  # 已經看得懂了：不多寫
    (line,) = [r.getMessage() for r in caplog.records if "changed by" in r.getMessage()]
    assert line.startswith("AUDIT") and WHO["debugger"].agent_id in line
    assert line.endswith("None -> (False, 0)")


# --- 存好之後結束不再成立的許可 -------------------------------------------------------------------


def test_permits_are_checked_after_every_save(client, ended) -> None:
    assert _post(client, "admin", away_permit=ON).status_code == 200
    assert _post(client, "admin", away_permit=ON).status_code == 200  # 沒變也查：上次可能失敗
    assert _post(client, "admin", away_permit=OFF).status_code == 200
    assert ended.seen == [True, True, False]  # 新的設定已經生效才查
    ended.checked = False  # 沒送這一段的人不是來改它的：查不到只記錄
    assert _post(client, "admin").status_code == 200
    assert _post(client, "debugger").status_code == 200
    assert ended.seen == [True, True, False, False, False]


def test_a_broken_section_someone_else_saves_as_off_ends_them_at_once(
    client, config_file, ended
) -> None:
    """別人存別的設定，寫壞的那一段變成「關」：馬上結束，管理員再打開也不復活."""
    _write(config_file, {"enabled": True, "accounts": {"u1": {"max_total_usd": 5000}}})
    autonomy_service.reload_all()
    assert _in_effect() is None
    assert _post(client, "debugger").status_code == 200
    assert _in_effect() == OFF and ended.seen == [False]


def test_a_failure_to_end_them_is_not_hidden(client, ended) -> None:
    assert _post(client, "admin", away_permit=ON).status_code == 200
    ended.checked = False
    failed = _post(client, "admin", away_permit=OFF)
    assert (failed.status_code, failed.json()["detail"]["code"]) == (500, "PERSISTENCE_ERROR")
    assert _in_effect() == OFF  # 關是關了；再存一次會重試
    ended.checked = True
    assert _post(client, "admin", away_permit=OFF).status_code == 200
    assert ended.seen == [True, False, False]


def test_a_save_that_fails_changes_nothing_and_ends_nothing(client, ended, monkeypatch) -> None:
    assert _post(client, "admin", away_permit=ON).status_code == 200
    ended.seen.clear()

    def _disk_full(*_args: Any, **_kwargs: Any) -> None:
        raise OSError

    monkeypatch.setattr(autonomy_mod.resource_manager, "write_json", _disk_full)
    assert _post(client, "admin", away_permit=OFF).status_code == 500
    assert _in_effect() == ON
    assert ended.seen == []
