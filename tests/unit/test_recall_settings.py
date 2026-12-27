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

from tests.support.session_scope import scope_db as scope_db

URL = "/v1/system/sliding_window"
# 測試時一律當成關（``conftest.py``）：先記下產品的值
SHIPPED = sliding_window_config.RECALL_BY_DEFAULT


@pytest.fixture(autouse=True)
def shipped(monkeypatch):
    """這個檔用產品真正的預設."""
    monkeypatch.setattr(sliding_window_config, "RECALL_BY_DEFAULT", SHIPPED)


@pytest.fixture
def config():
    path = Path(resource_manager.get_base_path()) / "config" / system._SW_CONFIG_FILE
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


def test_an_old_export_keeps_his_choice():
    spec = next(
        one for one in settings_snapshot_service.SECTIONS if one.key == "sliding_window"
    )
    assert spec.import_clean_fn is not None
    current = {"enabled": False, "recall_enabled": False}
    assert spec.import_clean_fn({"enabled": True}, current) == {
        "enabled": True, "recall_enabled": False
    }
    assert spec.import_clean_fn({"recall_enabled": None}, current) == {"recall_enabled": False}
    assert spec.import_clean_fn({"recall_enabled": True}, current) == {"recall_enabled": True}
    assert spec.import_clean_fn({"enabled": True}, {}) == {"enabled": True}
