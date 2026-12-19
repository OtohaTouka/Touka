"""自訂模型的設定讀不出來時：清單照樣列得出來、存檔救得回來、暫時打不開時不動它（ADR-0361 修訂）."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from src.models.identity import AgentIdentity
from src.routers import custom_models
from src.services.agent_service import agent_service
from src.services.custom_model_service import custom_model_service
from src.services.identity_router import get_verified_identity
from src.utils import config_document, custom_io

from tests.support.locked_file import lock

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

ADMIN = AgentIdentity.for_role(agent_id="SettingsAdmin", role="admin", is_human=True)
MODEL = AgentIdentity(agent_id="custom-1700000000000", agent_role="Owner")
OTHER = AgentIdentity(agent_id="custom-other", agent_role="Owner")
_DEEP = '{"x": ' + "[" * 400 + "]" * 400 + "}"
_HALF_CHARACTER = '{"name": "\\ud800"}'
_BROKEN = {
    "half": '{"name": "Mi', "list": "[]", "text": '"x"', "empty": "", "deep": _DEEP,
    "half-character": _HALF_CHARACTER,
}


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(custom_models.router)
    app.dependency_overrides[get_verified_identity] = lambda: ADMIN
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def folder() -> Iterator[Path]:
    """兩個自訂模型；測試只弄壞第一個，回它的資料夾."""
    for model in (MODEL, OTHER):
        assert custom_model_service.save_model(model, f"Name {model.agent_id}", "d", "prompt", {})
    path = custom_io.custom_file_path(MODEL, "config.json")
    assert path is not None
    yield path.parent
    for model in (MODEL, OTHER):
        leftover = custom_io.get_custom_dir(model)
        assert leftover is not None
        for file in leftover.iterdir():
            file.unlink()
        leftover.rmdir()


def _rows(client: TestClient) -> dict[str, Any]:
    reply = client.get("/ui/custom_models")
    assert reply.status_code == 200, reply.text
    return {row["id"]: row for row in reply.json()["models"]}


def _save(client: TestClient) -> Any:
    body = {"name": "Again", "description": "", "systemPrompt": "new prompt", "config": {}}
    return client.post(f"/ui/custom_models/{MODEL.agent_id}", json=body)


@pytest.mark.parametrize("how", _BROKEN)
def test_a_broken_one_is_marked_and_saving_rebuilds_it(
    client: TestClient, folder: Path, how: str
) -> None:
    (folder / "config.json").write_text(_BROKEN[how], encoding="utf-8")

    rows = _rows(client)
    broken, fine = rows[MODEL.agent_id], rows[OTHER.agent_id]
    assert (broken["config"], broken["config_problem"]) == ({}, "broken")
    assert (broken["name"], broken["systemPrompt"]) == (MODEL.agent_id, "prompt")
    assert (fine["name"], fine["config_problem"]) == (f"Name {OTHER.agent_id}", None)
    single = client.get(f"/ui/custom_models/{MODEL.agent_id}")
    assert (single.status_code, single.json()) == (200, broken)

    assert _save(client).status_code == 200
    saved = _rows(client)[MODEL.agent_id]
    assert (saved["name"], saved["config_problem"]) == ("Again", None)
    assert (folder / "config.json.bak").read_text(encoding="utf-8") == _BROKEN[how]


def test_a_broken_one_without_a_prompt_can_still_be_opened(
    client: TestClient, folder: Path
) -> None:
    (folder / "config.json").write_text("{", encoding="utf-8")
    (folder / "system_prompt.md").unlink()
    single = client.get(f"/ui/custom_models/{MODEL.agent_id}")
    assert (single.status_code, single.json()["config_problem"]) == (200, "broken")


def test_an_emoji_is_not_a_half_character(client: TestClient, folder: Path) -> None:
    (folder / "config.json").write_text('{"name": "\\ud83c\\udf19 Touka"}', encoding="utf-8")
    row = _rows(client)[MODEL.agent_id]
    assert (row["name"], row["config_problem"]) == ("\U0001f319 Touka", None)


def test_a_new_model_does_not_replace_one_that_exists(client: TestClient, folder: Path) -> None:
    """頁面的清單可能是舊的：說是新建的就由後端擋，不能蓋掉既有的."""
    before = (folder / "config.json").read_bytes()
    body = {"name": "Again", "systemPrompt": "new prompt", "config": {}}

    refused = client.post(f"/ui/custom_models/{MODEL.agent_id}", json={**body, "create_only": True})
    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "MODEL_ALREADY_EXISTS")
    assert (folder / "config.json").read_bytes() == before

    updated = client.post(f"/ui/custom_models/{MODEL.agent_id}", json=body)
    assert updated.status_code == 200, updated.text
    assert _rows(client)[MODEL.agent_id]["name"] == "Again"


def test_an_ordinary_save_leaves_no_backup(client: TestClient, folder: Path) -> None:
    assert _save(client).status_code == 200
    assert not (folder / "config.json.bak").exists()


def test_one_that_cannot_be_opened_right_now_is_never_rebuilt(
    client: TestClient, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = {path.name: path.read_bytes() for path in folder.iterdir()}
    with monkeypatch.context() as patch:
        lock(patch, folder / "config.json")
        rows = _rows(client)
        reply = _save(client)
    assert (rows[MODEL.agent_id]["config"], rows[MODEL.agent_id]["config_problem"]) == (
        {}, "locked",
    )
    assert reply.json()["detail"]["code"] == "PERSISTENCE_ERROR"
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == before


def test_a_folder_without_settings_is_not_a_model(client: TestClient, folder: Path) -> None:
    (folder / "config.json").unlink()
    assert MODEL.agent_id not in _rows(client)


@pytest.mark.parametrize("text", ["[]", '"x"', "7"])
def test_a_broken_one_does_not_hide_the_others_from_the_model_list(
    folder: Path, text: str
) -> None:
    (folder / "config.json").write_text(text, encoding="utf-8")
    assert custom_model_service.get_model_data(MODEL) == ("prompt", {})
    assert OTHER.agent_id in {agent["id"] for agent in agent_service.get_all_agents()}


@pytest.mark.parametrize(("levels", "problem"), [(64, None), (65, "broken")])
def test_how_deep_a_page_can_show(tmp_path: Path, levels: int, problem: str | None) -> None:
    document: Any = {"leaf": 1}
    for level in range(levels - 1):
        document = {"a": 1, "b": document} if level % 2 == 0 or level == levels - 2 else [document]
    path = tmp_path / "config.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    assert config_document.read_for_page(path) == (document if problem is None else {}, problem)
