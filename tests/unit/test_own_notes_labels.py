"""靈魂記一件事時多寫的兩樣：短標題、會不會過去（ADR-0401 的下一段）.

全部在沙盒：暫存的事實庫、假的向量庫；不載入嵌入模型、不連外、不碰 ``data/``。
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any
from unittest.mock import create_autospec

import pytest
from memory_server import factual as fm
from memory_server import tools as memory_gateway
from memory_server.models.teller import Teller
from memory_server.services.manager import MemoryManager
from memory_server.vector import VectorStore
from src.models.identity import AgentIdentity

if TYPE_CHECKING:
    from pathlib import Path

SOUL = AgentIdentity.for_role(agent_id="NotesProbe", role="Owner")
HIM = Teller("him")


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> fm.FactualStore:
    """暫存的事實庫，配一個什麼都找不到的向量庫."""
    factual = fm.FactualStore(base_dir=tmp_path / "vault")
    vector = create_autospec(VectorStore, instance=True)
    vector.query_vectors.return_value = []
    vector.save_vector.return_value = True
    vector.archive_vector_by_fact_id.return_value = True
    monkeypatch.setattr(MemoryManager, "_factual_store_singleton", factual)
    monkeypatch.setattr(MemoryManager, "_vector_store_singleton", vector)
    monkeypatch.setattr(memory_gateway, "_global_manager", MemoryManager())
    return factual


async def _memory(action: str, **more: Any) -> str:
    return await memory_gateway.memory_tools(action=action, identity=SOUL, teller=HIM, **more)


async def _saved(**more: Any) -> str:
    reply = await _memory("save", **more)
    match = re.search(r"ID:\s*([^)]+)", reply)
    assert match is not None, reply
    return match[1]


def _labels(store: fm.FactualStore) -> dict[str, tuple[str | None, str | None]]:
    """每一段的本文 → （標題, 會不會過去）."""
    facts = store.query_facts(SOUL, include_archived=True)
    return {fact["content"]: (fact["title"], fact["lasting"]) for fact in facts}


async def test_the_title_and_how_long_it_lasts_are_kept_as_written(store: fm.FactualStore) -> None:
    long = "他對蝦子過敏，吃了嘴唇會腫，上次外食有先問過店家才點"  # 太長只在眼前切，存的不切
    await _saved(content="吃蝦子嘴唇會腫。", title=long, lasting="always")
    await _saved(content="沒寫標題的也照存。")
    assert _labels(store) == {
        "吃蝦子嘴唇會腫。": (long, "always"),
        "沒寫標題的也照存。": (None, None),
    }


async def test_a_change_and_an_addition_keep_their_own_title(store: fm.FactualStore) -> None:
    first = await _saved(content="他對花生過敏。", title="花生過敏", lasting="always")
    await _memory(
        "update", fact_id=first, kind="changed", content="說錯了，是蝦子。", title="蝦子過敏",
        lasting="always",
    )  # fmt: skip
    newest = next(fact["id"] for fact in store.query_facts(SOUL))
    await _memory("update", fact_id=newest, kind="added", content="有先問過店家。")
    labels = _labels(store)
    assert labels["他對花生過敏。"] == ("花生過敏", "always")  # 舊的那段一字不動
    assert labels["說錯了，是蝦子。"] == ("蝦子過敏", "always")
    assert labels["有先問過店家。"][0] is None  # 標題只存這次給的


async def test_the_same_sentence_again_does_not_change_its_labels(store: fm.FactualStore) -> None:
    await _saved(content="早上一定喝黑咖啡。")
    again = await _memory("save", content="早上一定喝黑咖啡。", title="黑咖啡", lasting="always")
    assert "標籤和重要性照舊" in again
    assert _labels(store) == {"早上一定喝黑咖啡。": (None, None)}


async def test_the_two_labels_are_in_the_export(store: fm.FactualStore) -> None:
    await _saved(content="吃蝦子嘴唇會腫。", title="蝦子過敏", lasting="always")
    [fact] = json.loads(await memory_gateway.export_facts(SOUL, person="him"))["facts"]
    assert (fact["title"], fact["lasting"]) == ("蝦子過敏", "always")
