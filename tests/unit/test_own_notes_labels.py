"""靈魂記一件事時多寫的兩樣：短標題、會不會過去；改的時候沿用誰的、怎麼補（ADR-0402）.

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
from memory_server.models.source_ref import SourceKind, SourceRef
from memory_server.models.teller import Teller
from memory_server.services.front import read_in_view
from memory_server.services.manager import MemoryManager
from memory_server.utils.legacy_time import taipei_day_start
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


async def _memory(action: str, teller: Teller = HIM, **more: Any) -> str:
    return await memory_gateway.memory_tools(action=action, identity=SOUL, teller=teller, **more)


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


def _rows(store: fm.FactualStore) -> dict[str, dict[str, Any]]:
    """資料庫裡真的內容：本文 → 那一列."""
    conn = fm.sqlite3.connect(store.db_path)
    conn.row_factory = fm.sqlite3.Row
    try:
        return {row["content"]: dict(row) for row in conn.execute("SELECT * FROM facts")}
    finally:
        conn.close()


async def _two_parts() -> tuple[str, str]:
    """同一件事的兩段，標籤都不一樣."""
    old = {"tags": ["舊"], "importance": "1", "emotions": ["舊"], "lasting": "passes"}
    new = {"tags": ["新"], "importance": "5", "emotions": ["新"], "lasting": "always"}
    first = await _saved(content="他不吃蝦子", title="不吃蝦子", **old)
    reply = await _memory(
        "update", fact_id=first, kind="added", content="吃了嘴唇會腫", title="蝦子過敏", **new
    )
    return first, re.findall(r"ID:\s*([^)]+)", reply)[0]


LABELS = ("tags", "importance", "emotions", "lasting")


@pytest.mark.parametrize("kind", ["changed", "added"])
async def test_labels_not_given_come_from_the_newest_part_not_the_one_pointed_at(
    store: fm.FactualStore, kind: str
) -> None:
    first, _ = await _two_parts()
    await _memory("update", fact_id=first, kind=kind, content="煮熟的也不行")
    fact = next(one for one in store.query_facts(SOUL) if one["content"] == "煮熟的也不行")
    assert [fact[name] for name in LABELS] == [["新"], "5", ["新"], "always"]
    assert fact["title"] is None  # 標題只存這次給的


async def test_given_labels_are_used_and_an_empty_list_clears(store: fm.FactualStore) -> None:
    first, _ = await _two_parts()
    await _memory(
        "update", fact_id=first, kind="added", content="煮熟的也不行", title="熟的也不行",
        tags=[], importance="3", emotions=[], lasting="open",
    )  # fmt: skip
    fact = next(one for one in store.query_facts(SOUL) if one["content"] == "煮熟的也不行")
    assert [fact[name] for name in (*LABELS, "title")] == [[], "3", [], "open", "熟的也不行"]


@pytest.mark.parametrize("kind", ["changed", "added"])
async def test_what_was_saved_apart_keeps_its_own_title_when_joined(
    store: fm.FactualStore, kind: str
) -> None:
    """先另外存了、再照回覆說的接上去：那一筆寫過的標題和「一直是這樣」不能不見."""
    first = await _saved(content="他不吃蝦子", title="不吃蝦子", lasting="passes", tags=["舊"])
    words = "他對蝦子過敏，吃了嘴唇會腫"
    await _saved(content=words, title="蝦子過敏", lasting="always", importance="5")
    await _memory("update", fact_id=first, kind=kind, content=words)
    fact = next(one for one in store.query_facts(SOUL) if one["content"] == words)
    assert [fact[name] for name in ("title", "lasting", "importance", "tags")] == [
        "蝦子過敏", "always", "5", ["舊"],
    ]  # fmt: skip


# --- tidy：只改標籤，字不動 --------------------------------------------------------------


async def test_tidy_changes_only_the_labels_of_the_newest_part(store: fm.FactualStore) -> None:
    first, newest = await _two_parts()
    before = _rows(store)
    reply = await _memory("update", fact_id=first, kind="tidy", title="別點蝦子", importance="4")
    assert reply.startswith(f"標籤這些改好了 (ID: {newest})。現在整條是：\n")
    assert "他不吃蝦子" in reply
    assert "重要度 4" in reply

    after = _rows(store)
    changed = after.pop("吃了嘴唇會腫")
    old = before.pop("吃了嘴唇會腫")
    assert after == before
    assert changed | {"updated_at": 0} == old | {
        "title": "別點蝦子", "importance": "4", "updated_at": 0,
    }  # fmt: skip

    await _memory("update", fact_id=newest, kind="tidy", lasting="passes", tags=["吃的", "海鮮"])
    row = _rows(store)["吃了嘴唇會腫"]
    assert (row["title"], row["lasting"], json.loads(row["tags"])) == (
        "別點蝦子", "passes", ["吃的", "海鮮"],
    )  # fmt: skip


async def test_tidy_does_not_touch_what_is_put_away_or_someone_elses(
    store: fm.FactualStore,
) -> None:
    away = await _saved(content="收起來的", title="收起來的標題")
    await _memory("forget", fact_id_to_archive=away)
    first, newest = await _two_parts()
    await _memory("update", fact_id=newest, kind="added", content="也不吃螃蟹")
    await _memory("forget", fact_id_to_archive=newest, he_asked=True)  # 整條
    his = await _saved(content="他的貓叫小花")
    before = _rows(store)
    for fact_id, teller, reason in (
        (away, HIM, "put_away"), (first, HIM, "put_away"), ("fact_none", HIM, "not_found"),
        (his, Teller("her", shared=True), "not_found"),
    ):  # fmt: skip
        with pytest.raises(fm.SupersedeTargetError) as refused:
            await _memory("update", teller, fact_id=fact_id, kind="tidy", title="改掉")
        assert refused.value.reason == reason
    assert _rows(store) == before


def test_labels_are_only_changed_on_this_souls_own_active_part(store: fm.FactualStore) -> None:
    mine = store.save_fact(SOUL, "他的貓叫小花")["id"]
    gone = store.save_fact(SOUL, "以前忘掉的")["id"]
    store.mark_parts(SOUL, [gone], archived=True, status=None)
    other = AgentIdentity.for_role(agent_id="OtherProbe", role="Owner")
    before = _rows(store)
    new = {"title": "貓", "lasting": None, "tags": None, "importance": None}
    for identity, fact_id in ((other, mine), (SOUL, gone), (SOUL, "fact_none")):
        with pytest.raises(fm.SupersedeTargetError):
            store.relabel(identity, fact_id, **new)
    assert _rows(store) == before


async def test_the_duplicate_list_shows_the_importance_as_it_is_now(
    store: fm.FactualStore,
) -> None:
    """向量庫存的是當初的重要性，``tidy`` 不改它."""
    first = await _saved(content="他喜歡抹茶", importance="1")
    other = await _saved(content="他愛喝抹茶", importance="1")
    await _memory("update", fact_id=other, kind="tidy", importance="5")
    old = {"fact_id": other, "content": "他愛喝抹茶", "importance": "1", "_score": 1.0}
    manager = MemoryManager()
    manager.get_vector_store().query_vectors.return_value = [old]
    [pair] = manager.find_duplicates(SOUL, HIM)
    assert (pair["id1"], pair["importance1"]) == (first, "1")
    assert (pair["id2"], pair["importance2"]) == (other, "5")


async def test_a_note_is_found_by_its_title(store: fm.FactualStore) -> None:
    fact_id = await _saved(content="嘴唇會腫，要帶藥。", title="龍蝦過敏")
    await _saved(content="他的貓叫小花")
    for asked in ("龍蝦過敏？（改過）", "龍蝦…"):  # 眼前只看得到標題時，就是照著標題去找
        assert fact_id in await _memory("query", query=asked)
    await _memory("update", fact_id=fact_id, kind="tidy", title="別點海鮮")
    assert fact_id in await _memory("query", query="海鮮")
    assert fact_id not in await _memory("query", query="龍蝦")


async def test_what_the_list_says_about_finding_a_whole_kind_is_true(
    store: fm.FactualStore,
) -> None:
    """「看一類：query 分類名，看全部：query 留空」：沒有標籤的那一類，要留空才列得出來."""
    for n in range(9):
        await _saved(content=f"第{n}件事", tags=["工作"] if n % 2 else [], importance="1")
    view = read_in_view(store, SOUL, HIM, now_ms=4_000_000_000_000, room=4_500)
    assert view is not None
    assert "- 工作：" in view.rest and "- 沒有標籤的：" in view.rest
    work = await _memory("query", query="工作", limit=50)
    assert [f"第{n}件事" in work for n in range(9)] == [bool(n % 2) for n in range(9)]
    whole = await _memory("query", query="", limit=50)
    assert all(f"第{n}件事" in whole for n in range(9))


# --- 從存到放在眼前 ----------------------------------------------------------------------

NIGHT = taipei_day_start("2027-01-21") + 23 * 3_600  # 台北晚上 11 點，還沒到格林威治的隔天
MORNING = {"now_ms": (NIGHT + 9 * 3_600) * 1_000, "room": 4_500}


def _source(at: int) -> SourceRef:
    return SourceRef(
        kind=SourceKind.CONVERSATION, session_id="talk", message_id="m1", captured_at=at,
        content_sha256="0" * 64,
    )  # fmt: skip


async def test_what_he_said_last_night_is_in_front_this_morning(
    store: fm.FactualStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """整條路：真的存、真的讀、真的組；記憶庫存的是秒."""
    monkeypatch.setattr(fm, "get_current_epoch", lambda: NIGHT + 0.5)
    said = {"origin": "he_said", "source_context": _source(NIGHT)}
    words = "他對蝦子過敏，吃了嘴唇會腫。"
    shrimp = await _saved(content=words, title="蝦子過敏", lasting="always", importance="5", **said)
    await _saved(content="叫他阿哲就好。", title="叫阿哲", lasting="manner", **said)
    await _saved(content="明天要早起。", lasting="open", importance="4", **said)
    await _saved(content="他好像很累。", origin="my_thought", source_context=_source(NIGHT))

    view = read_in_view(store, SOUL, HIM, **MORNING)
    assert view is not None
    assert view.manner.endswith("\n- 叫他阿哲就好。\n")
    assert "## 一直是這樣\n- 他對蝦子過敏，吃了嘴唇會腫。\n" in view.rest
    assert "- 明天要早起。（1/21 記，還沒結束）\n" in view.rest
    assert "- 他好像很累。（1/21 記，你想的，沒打分）\n" in view.rest
    assert view.parts[shrimp] == (True, "talk")

    await _memory("forget", fact_id_to_archive=shrimp, he_asked=True)
    after = read_in_view(store, SOUL, HIM, **MORNING)
    assert after is not None
    assert "蝦子" not in after.manner + after.rest
    assert "另外收起來 1 件" in after.manner
    assert shrimp not in after.parts

    await _memory("update", fact_id=shrimp, kind="bring_back")
    assert read_in_view(store, SOUL, HIM, **MORNING) == view  # 放回來，一個字都沒少


async def test_an_allergy_told_in_three_goes_is_still_all_in_front(
    store: fm.FactualStore,
) -> None:
    """說一次、補一次、再補一句無關的：每一句都要看得到，中間那句也是."""
    said = ["我對蝦子過敏，吃了嘴唇會腫", "我對芒果也過敏", "我問過那家餐廳，他們會另外煮"]
    first = await _saved(content=said[0], title="蝦子會腫", lasting="always", origin="he_said")
    for words in said[1:]:
        await _memory("update", fact_id=first, kind="added", content=words, origin="he_said")
    view = read_in_view(store, SOUL, HIM, now_ms=MORNING["now_ms"], room=4_500)
    assert view is not None
    assert f"## 一直是這樣\n- {'；'.join(said)}\n" in view.rest


async def test_the_two_labels_are_in_the_export(store: fm.FactualStore) -> None:
    await _saved(content="吃蝦子嘴唇會腫。", title="蝦子過敏", lasting="always")
    [fact] = json.loads(await memory_gateway.export_facts(SOUL, person="him"))["facts"]
    assert (fact["title"], fact["lasting"]) == ("蝦子過敏", "always")
