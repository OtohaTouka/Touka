"""自動想起的開關（ADR-0382）：沒選過照預設（這一版是關），選過的不會被舊分頁或舊匯出檔改掉."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from src.main import app
from src.models.identity import AgentIdentity
from src.routers import system
from src.services import settings_snapshot_service, sliding_window_config
from src.services.resource_manager import resource_manager
from src.services.sliding_window_config import recall_enabled

from tests.support.session_scope import scope_db as scope_db

URL = "/v1/system/sliding_window"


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


def test_off_until_somebody_turns_it_on(config):
    config.unlink(missing_ok=True)
    assert recall_enabled() is False
    config.write_text('{"recall_enabled": true}', encoding="utf-8")
    assert recall_enabled() is True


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
    assert body.pop("recall_enabled") is stored
    if sent == "null":
        body["recall_enabled"] = None
    assert client.post(URL, json=body).status_code == 200
    assert json.loads(config.read_text(encoding="utf-8"))["recall_enabled"] is stored


def test_saving_something_else_is_not_a_choice(config, client):
    config.unlink(missing_ok=True)
    assert client.post(URL, json=client.get(URL).json()).status_code == 200
    assert "recall_enabled" not in json.loads(config.read_text(encoding="utf-8"))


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
