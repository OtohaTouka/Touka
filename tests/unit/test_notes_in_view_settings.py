"""「把靈魂記下的事放在它眼前」的開關與字數（ADR-0402）：沒選過照預設（關），選過的不會被改掉."""

from __future__ import annotations

import json

import pytest
from src.services import settings_snapshot_service, sliding_window_config
from src.services.resource_manager import resource_manager
from src.services.sliding_window_config import notes_in_view

from tests.support.session_scope import scope_db as scope_db
from tests.unit.test_recall_settings import URL
from tests.unit.test_recall_settings import client as client
from tests.unit.test_recall_settings import config as config

ON = {"notes_in_view_enabled": True, "notes_in_view_chars": 3_000}
OFF = {"notes_in_view_enabled": False, "notes_in_view_chars": 3_000}


def _stored(config):
    return json.loads(config.read_text(encoding="utf-8"))


def test_off_until_somebody_turns_it_on(config):
    config.unlink(missing_ok=True)
    assert sliding_window_config.NOTES_IN_VIEW_BY_DEFAULT is False
    assert notes_in_view() == 0
    resource_manager.write_json(config, {"notes_in_view_enabled": True})
    assert notes_in_view() == 4_500


@pytest.mark.parametrize("default", [False, True])
@pytest.mark.parametrize(("text", "room"), [
    (None, "default"), ("{}", "default"), ('{"enabled": false}', "default"),
    ('{"notes_in_view_enabled": null, "notes_in_view_chars": null}', "default"),
    ('{"notes_in_view_enabled": false}', 0), ('{"notes_in_view_enabled": true}', 4_500),
    (json.dumps(ON), 3_000), (json.dumps(OFF), 0),
    ('{"notes_in', 0), ("[]", 0), ("", 0), ('{"notes_in_view_enabled": "maybe"}', 0),
    ('{"notes_in_view_enabled": true, "notes_in_view_chars": 1999}', 0),
])
def test_reading_it(config, monkeypatch, default, text, room):
    """讀不懂時當成關，不把他關掉的又打開."""
    monkeypatch.setattr(sliding_window_config, "NOTES_IN_VIEW_BY_DEFAULT", default)
    if text is None:
        config.unlink(missing_ok=True)
    else:
        config.write_text(text, encoding="utf-8")
    assert notes_in_view() == ((4_500 if default else 0) if room == "default" else room)


@pytest.mark.parametrize(("chars", "status"), [
    (1_999, 422), (2_000, 200), (10_000, 200), (10_001, 422),
])
def test_the_number_has_limits(config, client, chars, status):
    resource_manager.write_json(config, ON)
    assert client.post(URL, json={"notes_in_view_chars": chars}).status_code == status
    assert _stored(config)["notes_in_view_chars"] == (chars if status == 200 else 3_000)


@pytest.mark.parametrize("choice", [ON, OFF])
@pytest.mark.parametrize("sent", ["left out", "null"])
def test_a_page_opened_before_keeps_his_choice(config, client, choice, sent):
    resource_manager.write_json(config, {"enabled": False, "recall_enabled": False} | choice)
    body = client.get(URL).json()
    assert {key: body.pop(key) for key in choice} == choice
    if sent == "null":
        body |= dict.fromkeys(choice)
    assert client.post(URL, json=body).status_code == 200
    assert _stored(config) | choice == _stored(config)
    assert _stored(config)["recall_enabled"] is False


def test_saving_something_else_is_not_a_choice(config, client):
    config.unlink(missing_ok=True)
    body = client.get(URL).json()
    for key in (*ON, "recall_enabled", "recall_unavailable"):
        del body[key]
    assert client.post(URL, json=body).status_code == 200
    assert not {*ON} & {*_stored(config)}


@pytest.mark.parametrize(("text", "on", "chars"), [
    (None, False, 4_500), ("{}", False, 4_500), (json.dumps(ON), True, 3_000),
    (json.dumps(OFF), False, 3_000), ('{"notes_in', False, 4_500),
])
def test_the_page_is_told_what_it_really_does_now(config, client, text, on, chars):
    if text is None:
        config.unlink(missing_ok=True)
    else:
        config.write_text(text, encoding="utf-8")
    saved = client.post(URL, json={"keep_rounds": 30})
    for body in (client.get(URL).json(), saved.json()["config"]):
        assert (body["notes_in_view_enabled"], body["notes_in_view_chars"]) == (on, chars)


def test_saving_over_a_broken_file_leaves_it_off(config, client, monkeypatch):
    monkeypatch.setattr(sliding_window_config, "NOTES_IN_VIEW_BY_DEFAULT", True)
    config.write_text('{"notes_in', encoding="utf-8")
    assert client.post(URL, json={"enabled": False}).status_code == 200
    assert notes_in_view() == 0


def test_the_export_carries_it_and_an_old_one_keeps_his_choice(config, client):
    assert client.post(URL, json=ON).status_code == 200
    snapshot = settings_snapshot_service.build_snapshot()
    data = snapshot["sections"]["sliding_window"]["data"]
    assert {key: data[key] for key in ON} == ON
    assert client.post(URL, json=OFF | {"recall_enabled": True}).status_code == 200

    def brought_in(**data):
        snapshot["sections"]["sliding_window"]["data"] = data
        snapshot["manifest"].pop("sha256", None)
        result = settings_snapshot_service.apply_snapshot(
            snapshot, mode="replace", sections=["sliding_window"]
        )
        assert result["applied"] == ["sliding_window"]
        return _stored(config)

    assert brought_in(enabled=True) == {"enabled": True, "recall_enabled": True} | OFF
    assert brought_in(**ON) == {"recall_enabled": True} | ON
    assert brought_in(notes_in_view_enabled=None) == {"recall_enabled": True} | ON
    config.write_text("not json", encoding="utf-8")
    assert brought_in(enabled=True) == {
        "enabled": True, "recall_enabled": False, "notes_in_view_enabled": False
    }


def test_an_old_export_does_not_choose_for_him(config):
    config.unlink(missing_ok=True)
    data = {"sliding_window": {"data": {"enabled": True}, "in_use": True}}
    snapshot = settings_snapshot_service.build_snapshot() | {"sections": data}
    snapshot["manifest"].pop("sha256", None)
    settings_snapshot_service.apply_snapshot(snapshot)
    assert _stored(config) == {"enabled": True}
