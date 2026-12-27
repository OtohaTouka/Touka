"""模型清單有一筆寫壞時只少那一筆，靈魂、群聊與其他模型都還在（ADR-0361 修訂）."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from src.models.identity import AgentIdentity
from src.routers import models as models_router
from src.services.agent_service import agent_service
from src.services.identity_router import get_presented_identity
from src.services.models import model_manager
from src.utils import config_utils

ADMIN = AgentIdentity.for_role(agent_id="ListAdmin", role="admin", is_human=True)
_GOOD = [
    {"id": "ToukaGroup", "name": "Group", "owned_by": "touka"},
    {"id": "ToukaSoulListed", "name": "Listed Soul", "owned_by": "touka"},
    {"id": "claude-listed", "owned_by": "anthropic"},
]
_BAD = {
    "no-id": {"owned_by": "openai"},
    "null": {"id": None},
    "number": {"id": 7},
    "blank": {"id": ""},
    "text": "claude",
    "owner-list": {"id": "claude-bad", "owned_by": ["anthropic"]},
    "owner-object": {"id": "claude-bad", "owned_by": {"name": "anthropic"}},
}


@pytest.fixture
def listed(request: pytest.FixtureRequest) -> None:
    """壞的那一筆排在最前面：後面的都要照常處理."""
    config_utils.save_config_json("models.json", {"models": [_BAD[request.param], *_GOOD]})
    model_manager.load_initial_config()


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(models_router.router)
    app.dependency_overrides[get_presented_identity] = lambda: ADMIN
    return TestClient(app, raise_server_exceptions=False)


def _ids(rows: list[dict[str, Any]]) -> set[str]:
    return {row["id"] for row in rows}


@pytest.mark.parametrize("listed", _BAD, indirect=True)
@pytest.mark.usefixtures("listed")
def test_one_bad_entry_hides_only_itself(client: TestClient) -> None:
    agents = {agent["id"]: agent["name"] for agent in agent_service.get_all_agents()}
    assert (agents["ToukaGroup"], agents["Listed"]) == ("Group", "Listed Soul")

    rows = client.get("/models").json()["data"]
    assert {"ToukaGroup", "Listed", "claude-listed"} <= _ids(rows)
    assert all(isinstance(row["id"], str) and row["id"] for row in rows)

    single = client.get("/models/claude-listed")
    assert (single.status_code, single.json()["owned_by"]) == (200, "anthropic")

    found = client.get("/models/search", params={"q": "LISTED"})
    assert found.status_code == 200, found.text
    assert {"Listed", "claude-listed"} <= _ids(found.json()["models"])
    assert found.json()["count"] == len(found.json()["models"])


@pytest.mark.parametrize("listed", _BAD, indirect=True)
@pytest.mark.usefixtures("listed")
def test_one_bad_entry_does_not_break_the_list_without_a_login() -> None:
    """沒帶登入卡時多一道挑選（ADR-0034 修訂），也不能因為寫壞的那筆整份失敗."""
    app = FastAPI()
    app.include_router(models_router.router)
    rows = TestClient(app, raise_server_exceptions=False).get("/models").json()["data"]
    assert _ids(rows) == {"claude-listed"}


@pytest.mark.parametrize("listed", _BAD, indirect=True)
@pytest.mark.usefixtures("listed")
def test_a_newly_found_model_still_joins_the_list() -> None:
    model_manager._merge_models([{"id": "claude-new", "owned_by": "anthropic"}])
    assert "claude-new" in _ids(model_manager.get_models())


def test_one_model_that_cannot_be_shown_does_not_break_the_search(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """欄位不對的那一筆清單本來就會略過；搜尋也要一樣."""
    rows = [{"id": "claude-odd", "owned_by": "anthropic", "enabled": {"not": "a bool"}}, _GOOD[2]]
    monkeypatch.setattr(type(model_manager), "get_models", lambda _self: rows)
    found = client.get("/models/search", params={"q": "claude"})
    assert found.status_code == 200, found.text
    assert _ids(found.json()["models"]) == {"claude-listed"}
