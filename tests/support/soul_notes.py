"""靈魂記下的事、他的記憶頁（ADR-0403）的測試共用：暫存的事實庫、假的向量庫、打真的端點."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final
from unittest.mock import create_autospec

import httpx
import pytest
from memory_server import tools as memory_side
from memory_server.factual import FactualStore
from memory_server.services.manager import MemoryManager
from memory_server.vector import VectorStore
from src.main import app
from src.models.identity import AgentIdentity
from src.models.soul_notes import SoulNotes
from src.services.identity_router import get_verified_identity

from tests.support.session_scope import HUMAN, A

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

PAGE: Final = "/v1/ui/soul-notes"
AWAY: Final = {"action": "put_away"}
BACK: Final = {"action": "bring_back"}
RUN: Final = "他現在晨跑都在河濱公園"
MOVED: Final = "他現在晨跑改到大安森林公園"
HERS: Final = "她下個月要結婚，先別告訴別人"
HIM: Final = HUMAN.agent_id
HER: Final = AgentIdentity.for_role(
    "other-human", "normal", is_human=True, owned_agents=[A.agent_id]
)


@pytest.fixture
def vector() -> Any:
    """什麼都找不到、都寫得進去的向量庫."""
    fake = create_autospec(VectorStore, instance=True)
    fake.query_vectors.return_value = []
    fake.save_vector.return_value = True
    fake.archive_vector_by_fact_id.return_value = True
    return fake


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, vector: Any) -> FactualStore:
    """暫存的事實庫."""
    factual = FactualStore(base_dir=tmp_path / "vault")
    monkeypatch.setattr(MemoryManager, "_factual_store_singleton", factual)
    monkeypatch.setattr(MemoryManager, "_vector_store_singleton", vector)
    monkeypatch.setattr(memory_side, "_global_manager", MemoryManager())
    return factual


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Callable[..., httpx.AsyncClient]:
    """用這個身分打真的端點；``None`` 是沒登入."""

    def as_(who: AgentIdentity | None) -> httpx.AsyncClient:
        monkeypatch.setitem(app.dependency_overrides, get_verified_identity, lambda: who)
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    return as_


async def page_of(web: httpx.AsyncClient, soul: str = A.agent_id) -> SoulNotes:
    """打開他的記憶頁."""
    seen = await web.get(f"{PAGE}/{soul}")
    assert seen.status_code == 200, seen.text
    return SoulNotes.model_validate(seen.json())


async def press(web: httpx.AsyncClient, fact_id: str, do: dict[str, str]) -> SoulNotes:
    """按「收起來」或「放回」；回新的整頁."""
    answer = await web.post(f"{PAGE}/{A.agent_id}/{fact_id}", json=do)
    assert answer.status_code == 200, answer.text
    return SoulNotes.model_validate(answer.json())
