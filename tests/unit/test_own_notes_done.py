"""靈魂真的寫成了哪幾件（``notes_done``，ADR-0403）：回覆下面那一行小灰字只看這個，不看它怎麼說.

全部在沙盒：暫存的事實庫、假的向量庫；不載入嵌入模型、不連外、不碰 ``data/``。
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any
from unittest.mock import create_autospec

import pytest
from memory_server import factual as fm
from memory_server import tools as memory_side
from memory_server.models.teller import Teller
from memory_server.services.event_recorder import note_done, notes_done
from memory_server.services.manager import MemoryManager
from memory_server.vector import VectorStore
from src.models.context import PipelineContext
from src.tools.builtin import memory as gateway

from tests.support.notes import put_away
from tests.support.session_scope import HUMAN, A
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from pathlib import Path

    from memory_server.services.event_recorder import Done

HIM = Teller(HUMAN.agent_id)
RUN = "他現在晨跑都在河濱公園"
MOVED = "他現在晨跑改到大安森林公園"
ALLERGY = "他對蝦子過敏"


@pytest.fixture
def vector() -> Any:
    """什麼都找不到、都寫得進去的向量庫."""
    fake = create_autospec(VectorStore, instance=True)
    fake.query_vectors.return_value = []
    fake.save_vector.return_value = True
    fake.archive_vector_by_fact_id.return_value = True
    return fake


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, vector: Any) -> fm.FactualStore:
    """暫存的事實庫."""
    factual = fm.FactualStore(base_dir=tmp_path / "vault")
    monkeypatch.setattr(MemoryManager, "_factual_store_singleton", factual)
    monkeypatch.setattr(MemoryManager, "_vector_store_singleton", vector)
    monkeypatch.setattr(memory_side, "_global_manager", MemoryManager())
    return factual


async def _did(action: str, **more: Any) -> list[Done]:
    """叫一次記憶工具，回真的寫成的."""
    with notes_done() as done:
        await memory_side.memory_tools(action=action, identity=A, teller=HIM, **more)
    return done


async def _saved(content: str, **more: Any) -> str:
    [(kind, fact_id)] = await _did("save", content=content, **more)
    assert kind == "saved"
    return fact_id


def _ids(store: fm.FactualStore) -> dict[str, str]:
    """本文 → 那一段的編號."""
    return {fact["content"]: fact["id"] for fact in store.query_facts(A, include_archived=True)}


async def test_a_new_note_and_the_same_sentence_again(store: fm.FactualStore) -> None:
    first = await _saved(RUN)
    assert _ids(store) == {RUN: first}
    assert await _did("save", content=RUN) == [("known", first)]
    assert await _did("update", fact_id=first, kind="changed", content=RUN) == [("known", first)]
    assert await _did("update", fact_id=first, kind="added", content=RUN) == [("known", first)]


@pytest.mark.parametrize(
    ("action", "call"),
    [
        ("update", {"kind": "changed"}),
        ("update", {"kind": "added"}),
        ("manage_dups", {"operation": "supersede"}),
    ],
)
async def test_every_way_of_changing_a_note(
    store: fm.FactualStore, action: str, call: dict[str, str]
) -> None:
    which = {"fact_id" if action == "update" else "target_id": await _saved(RUN)}
    done = await _did(action, **which, **call, content=MOVED)
    assert done == [("changed", _ids(store)[MOVED])]  # 接上的那一段


async def test_every_way_of_putting_a_note_away_and_bringing_it_back(
    store: fm.FactualStore,
) -> None:
    fact_id = await _saved(RUN)
    assert await _did("forget", fact_id_to_archive=fact_id) == [("away", fact_id)]
    assert await _did("update", fact_id=fact_id, kind="bring_back") == [("changed", fact_id)]
    resolved = await _did("manage_dups", operation="resolve", target_id=fact_id)
    assert resolved == [("away", fact_id)]
    # 靈魂自己收過的，這次是他叫的：真的改記了，所以有
    asked = await _did("forget", fact_id_to_archive=fact_id, he_asked=True)
    assert asked == [("away", fact_id)]


@pytest.mark.parametrize(
    ("content", "labels"),
    [
        ("晚餐都不要放香菜", {"lasting": "always"}),
        (ALLERGY, {}),  # 以前記的沒有這一欄：和眼前那一份同一種猜法
    ],
)
async def test_putting_away_something_that_always_holds_is_told_apart(
    store: fm.FactualStore, content: str, labels: dict[str, str]
) -> None:
    fact_id = await _saved(content, **labels)
    assert await _did("forget", fact_id_to_archive=fact_id) == [("away_always", fact_id)]
    # 叫它收第二次、換成他叫的，一樣看得出來
    asked = await _did("forget", fact_id_to_archive=fact_id, he_asked=True)
    assert asked == [("away_always", fact_id)]


async def test_only_an_old_line_of_it_put_away_is_not_the_standing_note(
    store: fm.FactualStore,
) -> None:
    """過敏那件現在的還算數，只收改掉的舊句子：不能寫成把過敏收掉了."""
    old = await _saved("他對花生過敏", lasting="always")
    await _did("update", fact_id=old, kind="changed", content=ALLERGY)
    assert await _did("forget", fact_id_to_archive=old) == [("away", old)]


async def test_nothing_was_written(store: fm.FactualStore) -> None:
    fact_id = await _saved(RUN)
    assert await _did("update", fact_id=fact_id, kind="tidy", title="晨跑") == []
    assert await _did("update", fact_id=fact_id, kind="bring_back") == []  # 沒有收起來
    put_away(store, A, fact_id)
    assert await _did("forget", fact_id_to_archive=fact_id) == []  # 早就收起來了
    assert await _did("query", query="晨跑") == []
    with notes_done() as done, pytest.raises(fm.SupersedeTargetError):
        await memory_side.memory_tools(
            action="update", identity=A, teller=HIM, fact_id=fact_id, kind="changed", content=MOVED
        )
    assert done == []


@pytest.mark.usefixtures("scope_db", "store")
async def test_a_refused_password_is_not_a_note() -> None:
    with notes_done() as done:
        reply = await gateway.memory_tools(
            action="save", content="我家 wifi 密碼 abcd1234", identity=A, session_id="chat",
            request_id="r1", _ctx=PipelineContext(human_principal_id=HUMAN.agent_id),
        )  # fmt: skip
    assert "looks_like_secret" in reply
    assert done == []


async def test_a_failed_write_is_not_a_note(
    store: fm.FactualStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    fact_id = await _saved(RUN)
    failed = {"status": "error", "message": "disk full"}
    monkeypatch.setattr(store, "save_fact", lambda *_a, **_k: failed)
    monkeypatch.setattr(store, "add_part", lambda *_a, **_k: failed)
    assert await _did("save", content=MOVED) == []
    assert await _did("update", fact_id=fact_id, kind="added", content=MOVED) == []

    def broken(*_args: Any, **_more: Any) -> None:
        raise fm.sqlite3.OperationalError

    for name in ("mark_parts", "confirm_fact"):
        monkeypatch.setattr(store, name, broken)
    with notes_done() as done:
        with pytest.raises(fm.sqlite3.OperationalError):
            await memory_side.memory_tools(
                action="forget", identity=A, teller=HIM, fact_id_to_archive=fact_id
            )
        with pytest.raises(fm.sqlite3.OperationalError):
            await memory_side.memory_tools(
                action="save", identity=A, teller=HIM, content=RUN, origin="he_said"
            )
    assert done == []


async def test_a_broken_index_afterwards_does_not_take_it_back(
    store: fm.FactualStore, vector: Any
) -> None:
    for name in ("query_vectors", "save_vector", "archive_vector_by_fact_id"):
        getattr(vector, name).side_effect = RuntimeError
    fact_id = await _saved(RUN)
    [(kind, newest)] = await _did("update", fact_id=fact_id, kind="changed", content=MOVED)
    assert kind == "changed"
    assert await _did("forget", fact_id_to_archive=newest) == [("away", newest)]
    assert set(_ids(store).values()) == {fact_id, newest}


async def test_written_but_the_reply_could_not_be_made(
    store: fm.FactualStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """存成了、後面才出錯的也要說：不然他以為沒記到."""
    fact_id = await _saved(RUN)
    real, reads = store.query_facts, []

    def once(*args: Any, **more: Any) -> Any:
        reads.append(1)
        if len(reads) > 1:
            raise fm.sqlite3.OperationalError
        return real(*args, **more)

    monkeypatch.setattr(store, "query_facts", once)
    with notes_done() as done, pytest.raises(fm.sqlite3.OperationalError):
        await memory_side.memory_tools(
            action="update", identity=A, teller=HIM, fact_id=fact_id, kind="added", content=MOVED
        )
    assert [one.kind for one in done] == ["changed"]


@pytest.mark.usefixtures("store")
async def test_two_talks_at_the_same_time_each_get_their_own() -> None:
    mine, hers = await asyncio.gather(
        _did("save", content=RUN), _did("save", content=ALLERGY, lasting="always")
    )
    assert [one.kind for one in mine] == [one.kind for one in hers] == ["saved"]
    assert mine != hers


@pytest.mark.usefixtures("store")
async def test_nobody_listening_changes_nothing() -> None:
    with notes_done() as done:
        pass
    reply = await memory_side.memory_tools(action="save", identity=A, teller=HIM, content=RUN)
    assert re.search(r"\(ID: fact_\w+\)", reply)
    note_done("saved", "fact_a")
    assert done == []  # 收的那一段已經結束，之後的不算進去
