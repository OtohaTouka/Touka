"""/v1/stats 的子代理資料（chat-readability A2 PR B，ADR-0342）。

統計頁每個子代理身分都有一列用量；派出時寫的 ``subagent.json`` 說是誰派的、做什麼
（無痕只有誰派的）。
沒有這份或讀不懂的不列，畫面顯示「舊紀錄」。只有看得到用量的人（admin）看得到。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from src.main import app
from src.models.identity import AgentIdentity
from src.models.subagent_origin import ORIGIN_FILE
from src.services.identity_router import get_verified_identity
from src.services.resource_manager import resource_manager

if TYPE_CHECKING:
    from collections.abc import Iterator

HUMAN_ADMIN = AgentIdentity.for_role("admin-user", "admin", is_human=True)
NORMAL_USER = AgentIdentity.for_role("user-a", "normal", is_human=True, owned_agents=["Alice"])

WITH_GOAL = "__subagent_aaaa0001__"
INCOGNITO = "__subagent_aaaa0002__"
OLD_RECORD = "__subagent_aaaa0003__"
BROKEN = "__subagent_aaaa0004__"
EXTRA_FIELD = "__subagent_aaaa0005__"
SOUL = "Alice"  # 不是子代理：資料夾裡就算有 subagent.json 也不看


def _stats_dir(agent_id: str) -> Path:
    identity = AgentIdentity.for_role(agent_id=agent_id, role="Subagent")
    return Path(resource_manager.get_stats_path(identity))


def _write(agent_id: str, name: str, content: str) -> None:
    folder = _stats_dir(agent_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(content, encoding="utf-8")


@pytest.fixture
def stats_folders(zone_data_root: Path) -> None:
    usage = json.dumps({"openai": {"prompt_tokens": 10, "completion_tokens": 5}})
    for agent in (WITH_GOAL, INCOGNITO, OLD_RECORD, BROKEN, EXTRA_FIELD, SOUL):
        _write(agent, "token_usage.json", usage)
    _write(SOUL, ORIGIN_FILE, json.dumps({"parent_agent_id": "Bob", "started_at": 4}))
    _write(WITH_GOAL, ORIGIN_FILE, json.dumps(
        {"parent_agent_id": "Alice", "label": "docs", "goal": "整理 docs", "started_at": 1}
    ))  # fmt: skip
    _write(INCOGNITO, ORIGIN_FILE, json.dumps(
        {"parent_agent_id": "Alice", "started_at": 2, "incognito": True}
    ))  # fmt: skip
    _write(BROKEN, ORIGIN_FILE, "{not json")
    _write(EXTRA_FIELD, ORIGIN_FILE, json.dumps(
        {"parent_agent_id": "Alice", "started_at": 3, "incognito": True, "goal": "不該有"}
    ))  # fmt: skip


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        try:
            yield test_client
        finally:
            app.dependency_overrides.clear()


def _stats(client: TestClient, identity: AgentIdentity) -> dict[str, Any]:
    app.dependency_overrides[get_verified_identity] = lambda: identity
    resp = client.get("/v1/stats")
    assert resp.status_code == 200
    return resp.json()


def test_each_subagent_says_who_sent_it(client: TestClient, stats_folders: None) -> None:
    body = _stats(client, HUMAN_ADMIN)
    assert {WITH_GOAL, INCOGNITO, OLD_RECORD, SOUL} <= set(body["token_usage"])
    assert body["subagents"] == {
        WITH_GOAL: {
            "parent_agent_id": "Alice", "label": "docs", "goal": "整理 docs",
            "started_at": 1, "incognito": False,
        },
        INCOGNITO: {
            "parent_agent_id": "Alice", "label": None, "goal": None,
            "started_at": 2, "incognito": True,
        },
    }  # fmt: skip


def test_without_usage_access_there_is_nothing(client: TestClient, stats_folders: None) -> None:
    assert _stats(client, NORMAL_USER)["subagents"] == {}
