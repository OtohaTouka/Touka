"""自動想起的開關（ADR-0385）：沒選過照預設（開），選過的不會被舊分頁或舊匯出檔改掉."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from src.main import app
from src.models.identity import AgentIdentity
from src.routers import system
from src.services import recall_index, settings_snapshot_service, sliding_window_config
from src.services.resource_manager import resource_manager
from src.services.sliding_window_config import recall_enabled
from src.utils import config_utils

from tests.support.session_scope import scope_db as scope_db
from tests.support.zone_roots import point_zone_roots

URL = "/v1/system/sliding_window"
# 測試時一律當成關（``conftest.py``）：先記下產品的值
SHIPPED = sliding_window_config.RECALL_BY_DEFAULT


@pytest.fixture(autouse=True)
def shipped(monkeypatch):
    """這個檔用產品真正的預設."""
    monkeypatch.setattr(sliding_window_config, "RECALL_BY_DEFAULT", SHIPPED)


@pytest.fixture
def config(tmp_path, monkeypatch):
    # 沙盒的設定資料夾和 data/config 是同一個，實際安裝不是：分開才看得出讀寫了哪一份
    monkeypatch.setattr(config_utils, "CONFIG_DIR", tmp_path)
    path = sliding_window_config.config_path()
    assert path == Path(resource_manager.get_base_path()) / "config" / "sliding_window.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    before = path.read_bytes() if path.exists() else None
    yield path
    if before is None:
        path.unlink(missing_ok=True)
    else:
        path.write_bytes(before)


@pytest.fixture
def client(scope_db):
    admin = AgentIdentity.for_role("scope-admin", "admin", is_human=True)
    app.dependency_overrides[system._require_admin] = lambda: admin
    app.dependency_overrides[system._require_authenticated] = lambda: admin
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def test_on_until_somebody_turns_it_off(config):
    config.unlink(missing_ok=True)
    assert recall_enabled() is True
    config.write_text('{"recall_enabled": false}', encoding="utf-8")
    assert recall_enabled() is False


@pytest.mark.parametrize("default", [False, True])
@pytest.mark.parametrize(("text", "expected"), [
    (None, "default"), ("{}", "default"), ('{"enabled": false}', "default"),
    ('{"recall_enabled": null}', "default"),
    ('{"recall_enabled": false}', False), ('{"recall_enabled": true}', True),
    ('{"recall_en', False), ("[]", False), ("", False), ('{"recall_enabled": "maybe"}', False),
    ('{"recall_enabled": true, "keep_rounds": 0}', False),
])
def test_reading_the_switch(config, monkeypatch, default, text, expected):
    monkeypatch.setattr(sliding_window_config, "RECALL_BY_DEFAULT", default)
    if text is None:
        config.unlink(missing_ok=True)
    else:
        config.write_text(text, encoding="utf-8")
    assert recall_enabled() is (default if expected == "default" else expected)


@pytest.mark.parametrize("stored", [True, False])
@pytest.mark.parametrize("sent", ["left out", "null"])
def test_a_page_opened_before_keeps_his_choice(config, client, stored, sent):
    resource_manager.write_json(config, {"enabled": False, "recall_enabled": stored})
    body = client.get(URL).json()
    assert body.pop("recall_unavailable") is False
    assert body.pop("recall_enabled") is stored
    if sent == "null":
        body["recall_enabled"] = None
    assert client.post(URL, json=body).status_code == 200
    assert json.loads(config.read_text(encoding="utf-8"))["recall_enabled"] is stored


def test_saving_something_else_is_not_a_choice(config, client):
    """設定頁沒動過這個開關時不送它：存別的不算選過，之後預設怎麼變都照新的預設."""
    config.unlink(missing_ok=True)
    body = client.get(URL).json()
    for key in ("recall_enabled", "recall_unavailable"):
        del body[key]
    assert client.post(URL, json=body).status_code == 200
    assert "recall_enabled" not in json.loads(config.read_text(encoding="utf-8"))


@pytest.mark.parametrize(("text", "on"), [
    (None, True), ("{}", True), ('{"recall_enabled": false}', False), ('{"recall_en', False),
])
def test_the_page_is_told_what_it_really_does_now(config, client, text, on):
    """沒選過的也回真正的狀態；存檔回的那一份也一樣，畫面不會存完就不知道是開還是關."""
    if text is None:
        config.unlink(missing_ok=True)
    else:
        config.write_text(text, encoding="utf-8")
    assert client.get(URL).json()["recall_enabled"] is on
    saved = client.post(URL, json={"keep_rounds": 30}).json()["config"]
    assert (saved["keep_rounds"], saved["recall_enabled"]) == (30, on)
    assert saved["recall_unavailable"] is False


def test_the_page_is_told_when_it_cannot_work_here(config, client, monkeypatch):
    """能不能用和開關是兩件事：不能用時開關照樣能按；這個答案不存進設定檔."""
    config.unlink(missing_ok=True)
    with monkeypatch.context() as patch:
        patch.setattr(recall_index, "_SCHEMA", ("CREATE VIRTUAL TABLE x USING fts99(a)",))
        body = client.get(URL).json()
        assert (body["recall_enabled"], body["recall_unavailable"]) == (True, True)
        assert client.post(URL, json=body | {"recall_enabled": False}).status_code == 200
    assert client.get(URL).json()["recall_unavailable"] is False
    stored = json.loads(config.read_text(encoding="utf-8"))
    assert stored["recall_enabled"] is False
    assert "recall_unavailable" not in stored


def test_saving_over_a_broken_file_leaves_it_off(config, client, monkeypatch):
    """壞檔時當成關；存了別的設定，也不能因此變成「沒選過」、之後照預設打開."""
    monkeypatch.setattr(sliding_window_config, "RECALL_BY_DEFAULT", True)
    config.write_text('{"recall_en', encoding="utf-8")
    assert client.post(URL, json={"enabled": False}).status_code == 200
    assert recall_enabled() is False


def test_the_export_carries_what_is_really_used(config, client):
    """匯出的是設定頁存的那一份；匯入寫回同一份，馬上生效."""
    assert client.post(URL, json={"enabled": True, "recall_enabled": False}).status_code == 200
    snapshot = settings_snapshot_service.build_snapshot()
    assert snapshot["sections"]["sliding_window"]["data"]["recall_enabled"] is False
    assert client.post(URL, json={"enabled": False, "recall_enabled": True}).status_code == 200
    result = settings_snapshot_service.apply_snapshot(snapshot, sections=["sliding_window"])
    assert (result["applied"], result["warnings"]) == (["sliding_window"], [])
    stored = json.loads(config.read_text(encoding="utf-8"))
    assert (stored["enabled"], recall_enabled()) == (True, False)
    # 檔裡沒寫的欄位，留著現在那一份的
    snapshot["sections"]["sliding_window"]["data"] = {"enabled": False}
    snapshot["manifest"].pop("sha256")
    settings_snapshot_service.apply_snapshot(snapshot, sections=["sliding_window"])
    assert json.loads(config.read_text(encoding="utf-8")) == stored | {"enabled": False}
    # 單看檔裡的值可以，和現在的合起來不行：也不寫
    config.write_text(json.dumps(stored | {"target_floor_pct": 80}), encoding="utf-8")
    snapshot["sections"]["sliding_window"]["data"] = {"trigger_pct": 70}
    result = settings_snapshot_service.apply_snapshot(snapshot, sections=["sliding_window"])
    assert result["applied"] == [] and result["warnings"]


def test_the_place_is_the_same_when_the_data_folder_is_relative(tmp_path, monkeypatch):
    """data 根沒設定時是相對路徑：匯出匯入會接在設定資料夾後面，要先變成完整的."""
    monkeypatch.chdir(tmp_path)
    point_zone_roots(monkeypatch, Path("data"), tmp_path / "state")
    expected = tmp_path / "data" / "config" / "sliding_window.json"
    assert sliding_window_config.config_path() == expected


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("mode", ["merge", "replace"])
@pytest.mark.parametrize("change", [{"trigger_pct": 500}, {"trigger_pct": 40}])
def test_values_it_cannot_read_are_not_imported(config, client, change, mode, dry_run):
    """寫進去就整份讀不懂的（超出範圍、合起來不成立）：不匯入，並說出來."""
    assert client.post(URL, json={"enabled": True, "recall_enabled": True}).status_code == 200
    snapshot = settings_snapshot_service.build_snapshot()
    snapshot["sections"]["sliding_window"]["data"] |= change
    snapshot["manifest"].pop("sha256")
    before = config.read_bytes()
    result = settings_snapshot_service.apply_snapshot(
        snapshot, mode=mode, sections=["sliding_window"], dry_run=dry_run
    )
    assert result["applied"] == [] and config.read_bytes() == before
    assert "sliding_window.json" in "".join(result["warnings"])


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("mode", ["merge", "replace"])
def test_an_export_from_before_does_not_bring_unused_defaults(config, client, mode, dry_run):
    """0.1.8 以前匯出的那一區是沒有人用的預設值：不匯入，並說出來."""
    assert client.post(URL, json={"enabled": True, "recall_enabled": False}).status_code == 200
    snapshot = settings_snapshot_service.build_snapshot()
    del snapshot["sections"]["sliding_window"]["in_use"]  # 以前的檔沒有這一欄
    snapshot["manifest"].pop("sha256")
    before = config.read_bytes()
    result = settings_snapshot_service.apply_snapshot(
        snapshot, mode=mode, sections=["sliding_window"], dry_run=dry_run
    )
    assert result["applied"] == [] and config.read_bytes() == before
    assert "滑動視窗" in "".join(result["warnings"])


@pytest.mark.parametrize(
    ("now", "both"), [('{"recall_enabled": false}', {}), *(
        (one, {"notes_in_view_enabled": False})  # 讀不懂時，眼前的筆記也當成關（ADR-0402）
        for one in ("not json", "[]", '{"recall_enabled": "maybe"}')
    )]
)
def test_an_old_export_keeps_his_choice(config, now, both):
    """檔裡沒有這一欄時留著他選的；現在的檔讀不懂時當成關，不把他關掉的又打開."""
    snapshot = settings_snapshot_service.build_snapshot()

    def replaced_with(data):
        config.write_text(now, encoding="utf-8")
        snapshot["sections"] = {"sliding_window": {"data": data, "in_use": True}}
        snapshot["manifest"].pop("sha256", None)
        result = settings_snapshot_service.apply_snapshot(snapshot, mode="replace")
        assert result["applied"] == ["sliding_window"]
        return json.loads(config.read_text(encoding="utf-8"))

    assert replaced_with({"enabled": True}) == {"enabled": True, "recall_enabled": False} | both
    assert replaced_with({"recall_enabled": None}) == {"recall_enabled": False} | both
    assert replaced_with({"recall_enabled": True}) == {"recall_enabled": True} | both


def test_an_old_export_does_not_choose_for_him(config):
    """從沒選過的，匯入之後也還是沒選過."""
    config.unlink(missing_ok=True)
    data = {"sliding_window": {"data": {"enabled": True}, "in_use": True}}
    snapshot = settings_snapshot_service.build_snapshot() | {"sections": data}
    snapshot["manifest"].pop("sha256", None)
    settings_snapshot_service.apply_snapshot(snapshot)
    assert json.loads(config.read_text(encoding="utf-8")) == {"enabled": True}
