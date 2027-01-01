"""放在靈魂眼前的兩份短檔：從記憶庫讀出來再組（ADR-0401 的下一段）.

全部在沙盒：暫存的事實庫；不載入嵌入模型、不連外、不碰 ``data/``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from memory_server import factual as fm
from memory_server.models.teller import Teller
from memory_server.services import front
from memory_server.services.front import InView, compose, read_in_view
from src.models.identity import AgentIdentity

from tests.support.notes import put_away

if TYPE_CHECKING:
    from pathlib import Path

SOUL = AgentIdentity.for_role(agent_id="NotesProbe", role="Owner")
HIM = Teller("him")
HER = Teller("her", shared=True)
WHEN = {"now_ms": 1_800_000_000_000, "room": 4_500}


@pytest.fixture
def store(tmp_path: Path) -> fm.FactualStore:
    """暫存的事實庫."""
    return fm.FactualStore(base_dir=tmp_path / "vault")


@pytest.fixture
def composed(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """``compose`` 每次收到什麼；回的照真的."""
    calls: list[dict[str, Any]] = []

    def spy(notes: list[Any], **more: Any) -> InView:
        words = [part["content"] for note in notes for part in note.parts]
        calls.append({"words": words, **more})
        return compose(notes, **more)

    monkeypatch.setattr(front, "compose", spy)
    return calls


def test_it_reads_only_what_this_person_may_see_and_hands_it_over(
    store: fm.FactualStore, composed: list[dict[str, Any]]
) -> None:
    store.save_fact(SOUL, "他說的這一句", told_by="him", title="他的", lasting="always")
    store.save_fact(SOUL, "她說的那一句", told_by="her")

    view = read_in_view(store, SOUL, HER, **WHEN)

    assert isinstance(view, InView)
    assert composed == [{"words": ["她說的那一句"], "shared": True, **WHEN}]


def test_nothing_to_see_is_none_and_something_put_away_is_not(store: fm.FactualStore) -> None:
    assert read_in_view(store, SOUL, HIM, **WHEN) is None
    fact_id = store.save_fact(SOUL, "他說的這一句", told_by="him")["id"]
    assert read_in_view(store, SOUL, HER, **WHEN) is None  # 別位主人的：連有沒有都不露出來
    put_away(store, SOUL, fact_id)
    assert read_in_view(store, SOUL, HIM, **WHEN) is not None  # 收起來的要寫件數


def test_a_store_that_is_not_this_version_is_thrown_not_taken_as_empty(
    store: fm.FactualStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.save_fact(SOUL, "他說的這一句", told_by="him")
    monkeypatch.setattr(fm, "FACTS_SCHEMA_STEPS", fm.FACTS_SCHEMA_STEPS[:3])
    older = fm.FactualStore(base_dir=store.base_dir)
    with pytest.raises(fm.FactsSchemaNotReadyError) as thrown:
        read_in_view(older, SOUL, HIM, **WHEN)
    assert thrown.value.status is fm.FactsSchemaStatus.NEWER


def test_a_store_that_cannot_be_read_is_thrown_and_works_again_once_it_can(
    store: fm.FactualStore,
) -> None:
    store.save_fact(SOUL, "他說的這一句", told_by="him")
    whole = store.db_path.read_bytes()
    store.db_path.write_bytes(b"not a database" * 100)
    with pytest.raises(fm.FactsSchemaNotReadyError):
        read_in_view(store, SOUL, HIM, **WHEN)
    store.db_path.write_bytes(whole)
    assert read_in_view(store, SOUL, HIM, **WHEN) is not None


def test_a_new_empty_store_beside_backups_is_not_taken_as_never_noted(tmp_path: Path) -> None:
    beside = tmp_path / "vault" / fm.FACTS_BACKUP_DIR_NAME
    beside.mkdir(parents=True)
    (beside / "core_memory.v2-to-v3.1700000000.db").write_bytes(b"kept")
    store = fm.FactualStore(base_dir=tmp_path / "vault")
    assert store.new_store_beside_backups is True

    with pytest.raises(fm.FactsSchemaNotReadyError):
        read_in_view(store, SOUL, HIM, **WHEN)
    store.save_fact(SOUL, "她說的那一句", told_by="her")  # 有東西了，只是他看不到
    assert read_in_view(store, SOUL, HIM, **WHEN) is None


def test_the_same_notes_on_the_same_day_read_exactly_the_same(store: fm.FactualStore) -> None:
    store.save_fact(SOUL, "他說的這一句", told_by="him")
    assert read_in_view(store, SOUL, HIM, **WHEN) == read_in_view(store, SOUL, HIM, **WHEN)
