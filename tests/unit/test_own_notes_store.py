"""靈魂自己的筆記：記憶這一邊怎麼存.

全部在沙盒：暫存的事實庫、假的向量庫；不載入嵌入模型、不連外、不碰 ``data/``。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, create_autospec

import pytest
from memory_server import factual as fm
from memory_server import tools as memory_gateway
from memory_server.models.teller import Teller
from memory_server.services.manager import MemoryManager
from memory_server.tools.contracts import MemoryDuplicatesInput, MemorySaveInput
from memory_server.utils import words
from memory_server.vector import VectorStore
from pydantic import ValidationError
from src.models.identity import AgentIdentity
from src.utils import recall_select, recall_when

if TYPE_CHECKING:
    from pathlib import Path

SOUL = AgentIdentity.for_role(agent_id="NotesProbe", role="Owner")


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


# --- 切字：從自動想起搬來，兩邊用同一份 -----------------------------------------------

# （句子, 只留實詞的切法, 單獨一個字的, 相連的併成一段）；答案是搬家前的 recall_select 印出來的
CUTS: list[tuple[str, list[tuple[int, str]], list[str], list[tuple[int, str]]]] = [
    (
        "我對蝦子過敏，上次吃完喉嚨整個腫起來",
        [
            (1, "對蝦"), (2, "蝦子"), (3, "子過"), (4, "過敏"),
            (9, "吃完"), (10, "完喉"), (11, "喉嚨"),
        ],  # fmt: skip
        ["腫"],
        [(0, "我對蝦子過敏"), (7, "上次吃完喉嚨整個腫起來")],
    ),
    (
        "2027年2月會開一個新專案，先幫我記下來。",
        [(5, "2月"), (11, "新專"), (12, "專案")],
        ["開", "先", "記"],
        [(0, "2027"), (5, "2月"), (6, "月會開一個新專案"), (15, "先幫我記下來")],
    ),
    (
        "那隻貓、三隻百合，iPhone15 和 foo_bar",
        [(6, "百合"), (9, "iphone"), (20, "foo_bar")],
        ["貓"],
        [(0, "那隻貓"), (4, "三隻百合"), (9, "iphone15"), (20, "foo_bar")],
    ),
    ("我覺得以後最近都很好", [], [], [(0, "我覺得以後最近都很好")]),
    ("2月的貓", [(0, "2月")], ["貓"], [(0, "2月"), (1, "月的貓")]),
]


@pytest.mark.parametrize(("text", "real", "alone", "joined"), CUTS)
def test_words_are_cut_the_same_as_before_the_move(
    text: str, real: list[tuple[int, str]], alone: list[str], joined: list[tuple[int, str]]
) -> None:
    assert words.grams(text, content=True) == real
    assert words.lone(text) == alone
    segments = words.join(words.grams(text), text.lower())
    assert [(at, segment) for at, segment, _ in segments] == joined


def test_every_way_to_write_a_date_is_cut_the_same_as_before_the_move() -> None:
    text = "四月九號去大阪，4/9 見；2026-04-09 也算"
    dates = [(at, day) for at in (0, 8, 14) for day in ("4月", "4/9")]
    assert words.grams(text, content=True) == [*dates, (5, "大阪")]
    assert words.grams(text)[len(dates) :] == [
        (0, "四月"), (1, "月九"), (2, "九號"), (3, "號去"), (4, "去大"), (5, "大阪"), (25, "也算"),
        (14, "2026"), (19, "04"), (22, "09"),
    ]  # fmt: skip


def test_recall_cuts_words_with_the_shared_rules_not_a_copy() -> None:
    assert recall_select._grams is words.grams
    assert recall_select._join is words.join
    assert recall_when.lone is words.lone
    assert recall_when.NUMBERS is words.NUMBERS


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("2027年2月會開一個新專案，先幫我記下來。", {"新專", "專案"}),  # 單獨的月份不算
        ("四月九號去大阪", {"4/9", "大阪"}),  # 有日子的算
        ("2月的貓", {"貓"}),  # 只剩月份：看單獨一個字的
        ("我覺得以後最近都很好", set()),  # 整句都是到處會說的：沒有，不退回全部
    ],
)
def test_uncommon_words_leave_out_what_everyone_says(text: str, found: set[str]) -> None:
    assert words.uncommon(text) == found


def test_every_word_has_the_single_characters_and_the_common_words_too() -> None:
    assert words.every_word("以後貓睡 iPhone15 旁邊，4/9") == {
        "以後", "後貓", "貓睡", "旁邊", *"以後貓睡旁邊", "iphone15", "iphone", "4月", "4/9",
    }  # fmt: skip


@pytest.mark.parametrize("text", [case[0] for case in CUTS])
def test_a_sentence_always_matches_itself(text: str) -> None:
    """他原句照抄一定對得上：不常見的詞都要在同一句的每個詞裡（「iPhone15」切出的「iphone」也是）."""
    assert words.uncommon(text) <= words.every_word(text)


# --- 是哪一位主人 -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("teller", "told_by", "seen"),
    [
        (Teller("him"), "him", True),
        (Teller("him"), "her", False),
        (Teller("him"), None, True),  # 舊資料：只有他一位主人
        (Teller("him", shared=True), "him", True),
        (Teller("him", shared=True), None, False),  # 有別的主人，沒記是誰說的就不說
        (Teller(), None, True),
        (Teller(), "him", False),
        (Teller(shared=True), None, False),
    ],
)
def test_only_what_this_owner_said_may_be_told_to_them(
    teller: Teller, told_by: str | None, seen: bool
) -> None:
    assert teller.may_see({"told_by": told_by}) is seen


def test_a_store_without_the_new_columns_counts_as_not_noted() -> None:
    assert Teller("him").may_see({"content": "from an older store"})
    assert not Teller("him", shared=True).may_see({"content": "from an older store"})


# --- 工具那一層的新參數 -----------------------------------------------------------------


async def test_save_and_supersede_take_how_it_was_learned_and_who_is_speaking(
    store: fm.FactualStore,
) -> None:
    told: dict[str, Any] = {"identity": SOUL, "origin": "he_said", "teller": Teller("him")}
    await memory_gateway.memory_tools(action="save", content="二月開新專案", **told)
    [first] = store.query_facts(SOUL)

    await memory_gateway.memory_tools(
        action="manage_dups", operation="supersede", target_id=first["id"],
        content="新專案延到三月", **told,
    )  # fmt: skip

    assert [fact["content"] for fact in store.query_facts(SOUL)] == ["新專案延到三月"]


@pytest.mark.parametrize(
    ("model", "arguments"),
    [
        (MemorySaveInput, {"action": "save", "content": "x"}),
        (
            MemoryDuplicatesInput,
            {"action": "manage_dups", "operation": "supersede", "target_id": "f", "content": "x"},
        ),
    ],
)
def test_the_soul_can_say_three_ways_but_not_that_the_system_was_unsure(
    model: type[MemorySaveInput | MemoryDuplicatesInput], arguments: dict[str, Any]
) -> None:
    for origin in ("he_said", "my_thought", "looked_up", None):
        assert model.model_validate(arguments | {"origin": origin}).origin == origin
    with pytest.raises(ValidationError):
        model.model_validate(arguments | {"origin": "unsure"})


def test_only_supersede_takes_how_it_was_learned() -> None:
    with pytest.raises(ValidationError, match="only apply to supersede"):
        MemoryDuplicatesInput.model_validate({"action": "manage_dups", "origin": "he_said"})


async def test_export_leaves_out_what_another_owner_said() -> None:
    facts = [
        {"id": "his", "told_by": "him"},
        {"id": "hers", "told_by": "her"},
        {"id": "not noted", "told_by": None},
        {"id": "older store"},
    ]
    manager = MagicMock()
    manager.get_factual_store.return_value.query_facts.return_value = facts

    his = await memory_gateway.export_facts(SOUL, person="him", manager=manager)
    everything = await memory_gateway.export_facts(SOUL, manager=manager)

    assert json.loads(his) == {
        "agent_id": SOUL.agent_id, "count": 3, "facts": [facts[0], facts[2], facts[3]],
    }  # fmt: skip
    assert "her" not in his  # 別人的帳號編號與件數都不帶出去
    assert json.loads(everything)["count"] == 4
