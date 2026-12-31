"""靈魂自己的筆記：同一件事新的舊的一起回來，改、補充、收起來都接在那一條上（ADR-0401）.

全部在沙盒：暫存的事實庫、假的向量庫；不載入嵌入模型、不連外、不碰 ``data/``。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any
from unittest.mock import create_autospec

import pytest
from memory_server import factual as fm
from memory_server import tools as memory_gateway
from memory_server.models.teller import Teller
from memory_server.services.manager import MemoryManager
from memory_server.services.notes import Note, threads
from memory_server.tools.contracts import MEMORY_ACTION_CONTRACTS, MemoryUpdateInput
from memory_server.vector import VectorStore
from pydantic import ValidationError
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
    return await memory_gateway.memory_tools(action=action, identity=SOUL, **more)


def _fact_id(reply: str) -> str:
    match = re.search(r"ID:\s*([^)]+)", reply)  # 和 smoke 一樣只取第一個
    assert match is not None, reply
    return match[1]


# --- 一條怎麼組 -------------------------------------------------------------------------

CHANGED = {"archived": True, "status": "superseded"}
HE_ASKED = {"archived": True, "status": "hidden_by_him"}
SOUL_DID = {"archived": True, "status": "hidden_by_soul"}
FORGOTTEN_BEFORE = {"archived": True, "status": None}  # 還不能放回來的時候忘掉的


def _part(key: str, content: str = "", **more: Any) -> dict[str, Any]:
    return {"id": key, "content": content, "archived": False} | more


# 說明 → （記下的先後, 每一條的各段：最近的那條在前、一條裡舊到新）
THREADS: dict[str, tuple[list[dict[str, Any]], list[str]]] = {
    "改過兩次": (
        [
            _part("a", "2 月會開新專案", **CHANGED, superseded_by="b"),
            _part("b", "可能延期", **CHANGED, superseded_by="c", thread_id="a"),
            _part("c", "延到三月初", thread_id="a"),
        ],
        ["a b c"],
    ),
    "補充的照樣算數，後來名字又改了": (
        [
            _part("a", "新專案叫星海", **CHANGED, superseded_by="c"),
            _part("b", "在 12F 做", thread_id="a"),
            _part("c", "新專案改叫月海", thread_id="a"),
        ],
        ["a b c"],
    ),
    "先另外存了一筆、再接上": (
        [
            _part("a", "外婆住台中", **CHANGED, superseded_by="c"),
            _part("t", "外婆搬去台北了", **CHANGED, superseded_by="c"),
            _part("c", "外婆搬去台北了", thread_id="a"),
        ],
        ["a t c"],
    ),
    "整條被別條接走：跟著接走它的那一條": (
        [
            _part("a", "要和同事去大阪", **CHANGED, superseded_by="c"),
            _part("x", "四月去大阪", **CHANGED, superseded_by="t"),
            _part("t", "大阪取消了", **CHANGED, superseded_by="c", thread_id="x"),
            _part("c", "大阪取消了", thread_id="a"),
            _part("d", "改去京都", thread_id="a"),
        ],
        ["a x t c d"],
    ),
    "升級前改過的，沒有 thread_id": (
        [
            _part("a", "喝美式", **CHANGED, superseded_by="b"),
            _part("b", "改喝拿鐵"),
            _part("c", "喝茶"),
        ],
        ["c", "a b"],
    ),
    "以前忘掉的舊版本，和它更早的": (
        [
            _part("a", "第一版", **CHANGED, superseded_by="b"),
            _part("b", "第二版", **CHANGED, superseded_by=None, thread_id="a"),
            _part("c", "第三版", thread_id="a"),
        ],
        ["c"],
    ),
    "以前忘掉的一筆，和它的舊版本": (
        [
            _part("a", "和小美交往", **CHANGED, superseded_by="b"),
            _part("b", "和小美分手了", **FORGOTTEN_BEFORE, thread_id="a"),
            _part("c", "喝茶"),
        ],
        ["c"],
    ),
    "中間一段收起來：更早的跟著看不到": (
        [
            _part("a", "第一版", **CHANGED, superseded_by="b"),
            _part("b", "第二版", **HE_ASKED, superseded_by="c", thread_id="a"),
            _part("c", "第三版", thread_id="a"),
        ],
        ["b c"],
    ),
    "整條收起來，補充的也一起": (
        [
            _part("a", "和小美交往", **CHANGED, superseded_by="b"),
            _part("b", "和小美分手了", **HE_ASKED, thread_id="a"),
            _part("c", "小美搬走了", **SOUL_DID, thread_id="a"),
        ],
        ["a b c"],
    ),
    "收掉一段舊的之後，整條也收起來": (
        [
            _part("a", "第一版", **CHANGED, superseded_by="b"),
            _part("b", "第二版", **SOUL_DID, superseded_by="c", thread_id="a"),
            _part("c", "第三版", **HE_ASKED, thread_id="a"),
        ],
        ["b c"],
    ),
    "接走它的那一段是別人說的，已經篩掉": (
        [_part("a", "他說的", **CHANGED, superseded_by="hers"), _part("b", "喝茶")],
        ["b"],
    ),
    "更新的版本才有的狀態：不認得就不接": (
        [
            _part("a", "以後才有的", archived=True, status="not_yet_known", superseded_by="b"),
            _part("b", "喝茶"),
        ],
        ["b"],
    ),
    "記憶庫還是舊版，沒有後來加的欄位": (
        [_part("a", "舊", archived=True), _part("b", "新"), _part("c", "另一件")],
        ["c", "b"],
    ),
}


@pytest.mark.parametrize("case", THREADS)
def test_every_part_of_one_thing_comes_back_together(case: str) -> None:
    kept, expected = THREADS[case]
    before = [dict(row) for row in kept]

    notes = threads(kept[::-1])

    assert [" ".join(part["id"] for part in note.parts) for note in notes] == expected
    seen = [part["id"] for note in notes for part in note.parts]
    assert len(seen) == len(set(seen))  # 一段只在一條裡
    assert {row["id"] for row in kept if not row["archived"]} <= set(seen)  # 還算數的一段都不少
    assert kept == before


@pytest.mark.parametrize(
    ("case", "current", "put_away"),
    [
        ("補充的照樣算數，後來名字又改了", ["b", "c"], []),
        ("中間一段收起來：更早的跟著看不到", ["c"], []),  # 放回整條時不會順手放回這一段
        ("整條收起來，補充的也一起", [], ["b", "c"]),
        ("收掉一段舊的之後，整條也收起來", [], ["c"]),
    ],
)
def test_a_note_knows_what_still_counts_and_what_was_put_away(
    case: str, current: list[str], put_away: list[str]
) -> None:
    [note] = threads(THREADS[case][0][::-1])
    assert [part["id"] for part in note.current] == current
    assert [part["id"] for part in note.put_away] == put_away


def test_a_long_thread_is_whole_and_no_rows_are_no_notes() -> None:
    last = 3000
    rows = [
        _part(f"p{at}", **CHANGED, superseded_by=f"p{at + 1}") if at < last else _part(f"p{at}")
        for at in range(last + 1)
    ]
    assert threads(rows[::-1]) == [Note(tuple(rows))]
    assert threads([]) == []


# --- 誰看得到：共用的靈魂，沒記是誰說的 -------------------------------------------------


def test_an_unlabelled_part_is_only_his_when_the_gateway_says_so() -> None:
    shared = Teller("him", shared=True, unlabelled=frozenset({"old", "hers"}))
    assert shared.may_see({"id": "old", "told_by": None})
    assert not shared.may_see({"id": "other", "told_by": None})
    assert not shared.may_see({"id": "hers", "told_by": "her"})  # 有記是誰說的，就照記的
    assert shared.may_see({"id": "his", "told_by": "him"})
    assert Teller("him").unlabelled == frozenset()


# --- 工具那一層 -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "arguments",
    [
        {"kind": "changed", "content": "延到三月初"},
        {"kind": "added", "content": "在 12F", "tags": [], "importance": "4", "emotions": ["期待"]},
        {"kind": "added", "content": "在 12F", "origin": "he_said"},
        {"kind": "bring_back"},
    ],
)
def test_update_takes_the_three_ways(arguments: dict[str, Any]) -> None:
    given = {"action": "update", "fact_id": "fact_a", **arguments}
    assert MemoryUpdateInput.model_validate(given).model_dump(exclude_unset=True) == given


@pytest.mark.parametrize(
    "arguments",
    [
        {"kind": "changed"},
        {"kind": "added"},
        {"kind": "changed", "content": ""},
        {"kind": "tidy", "content": "x"},
        {"kind": "changed", "content": "x", "origin": "unsure"},  # 只由系統填
        {"kind": "changed", "content": "x", "teller": {"person": "her"}},
        {"kind": "changed", "content": "x", "fact_id": ""},
        *(
            {"kind": "bring_back"} | extra
            for extra in (
                {"content": "x"}, {"tags": []}, {"importance": "1"}, {"emotions": []},
                {"origin": "he_said"},
            )
        ),
    ],
)  # fmt: skip
def test_update_refuses_what_does_not_go_together(arguments: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        MemoryUpdateInput.model_validate({"action": "update", "fact_id": "fact_a"} | arguments)


def test_update_is_an_action_with_its_own_contract() -> None:
    assert MEMORY_ACTION_CONTRACTS["update"] is MemoryUpdateInput
    assert "update" in memory_gateway.MEMORY_ACTIONS


@pytest.mark.parametrize("reason", ["not_found", "replaced", "put_away"])
def test_a_part_that_cannot_be_used_says_which_way(reason: str) -> None:
    error = fm.SupersedeTargetError(reason)
    assert error.reason == reason
    assert str(error) == str(fm.SupersedeTargetError())  # 原因只給閘道，不進訊息
    assert fm.SupersedeTargetError().reason == "not_found"


async def test_update_changes_one_part_and_keeps_the_old_words(store: fm.FactualStore) -> None:
    first = _fact_id(await _memory("save", content="2 月會開新專案", teller=HIM))

    reply = await _memory(
        "update", fact_id=first, kind="changed", content="專案延到三月初", origin="he_said",
        teller=HIM,
    )  # fmt: skip

    [note] = threads(store.query_facts(SOUL, include_archived=True))
    assert [part["content"] for part in note.parts] == ["2 月會開新專案", "專案延到三月初"]
    [now] = note.current
    assert (now["id"], now["origin"], now["told_by"]) == (_fact_id(reply), "he_said", "him")


@pytest.mark.parametrize(
    ("action", "arguments"),
    [
        ("query", {"query": "停車位"}),
        ("random", {}),
        ("manage_dups", {"operation": "scan"}),
        ("manage_dups", {"operation": "resolve", "target_id": "{}"}),
        ("forget", {"fact_id_to_archive": "{}"}),
    ],
)
async def test_every_way_in_is_told_whose_turn_it_is(
    store: fm.FactualStore, action: str, arguments: dict[str, Any]
) -> None:
    kept = _fact_id(await _memory("save", content="停車位在 B2", teller=HIM))
    given = {name: kept if value == "{}" else value for name, value in arguments.items()}
    reply = await _memory(action, teller=HIM, **given)
    assert "Error" not in reply and "not found" not in reply
