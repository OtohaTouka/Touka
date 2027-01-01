"""回覆下面那一行小灰字（``own_notes``，ADR-0403）：真的寫進記憶庫才有，只有做了什麼和編號.

全部在沙盒：暫存的事實庫、假的向量庫；不載入嵌入模型、不連外、不碰 ``data/``。
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any, get_args
from unittest.mock import create_autospec

import pytest
from memory_server import factual as fm
from memory_server import tools as memory_side
from memory_server.services.event_recorder import Done, DoneKind, note_done
from memory_server.services.manager import MemoryManager
from memory_server.vector import VectorStore
from src.models.context import PipelineContext
from src.tools import subagent_tools
from src.tools.builtin import memory as gateway
from src.utils.tool_outcome import result_counts_as_success
from src.utils.tool_step_collector import ToolStepCollector
from src.utils.turn_notices import (
    NOTICE_OWN_NOTES,
    REPLACED_NOTICE_KINDS,
    TURN_NOTICE_EVENT,
    own_notes_notice,
)

from tests.support.session_scope import HUMAN, A
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path

RUN = "我現在晨跑都在河濱公園"
MOVED = "我晨跑改到大安森林公園了"
ALLERGY = "我對蝦子過敏"
SECRET_WORDS = ("河濱", "大安", "晨跑", "蝦子", "過敏")
TEXTS = {
    "saved": "記下 1 件",
    "changed": "更動 1 件",
    "away": "收起 1 件",
    "away_always": "收起 1 件一直有效的事",
    "known": "早就記得 1 件",
}

pytestmark = pytest.mark.usefixtures("scope_db", "store")


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> fm.FactualStore:
    """暫存的事實庫，和什麼都找不到、都寫得進去的向量庫."""
    vector = create_autospec(VectorStore, instance=True)
    vector.query_vectors.return_value = []
    vector.save_vector.return_value = True
    vector.archive_vector_by_fact_id.return_value = True
    factual = fm.FactualStore(base_dir=tmp_path / "vault")
    monkeypatch.setattr(MemoryManager, "_factual_store_singleton", factual)
    monkeypatch.setattr(MemoryManager, "_vector_store_singleton", vector)
    monkeypatch.setattr(memory_side, "_global_manager", MemoryManager())
    return factual


class _Reply:
    """一則回覆：收工具送出來的事件，照產品存進節點."""

    def __init__(self, ctx: PipelineContext | None = None) -> None:
        self.ctx = ctx or PipelineContext(human_principal_id=HUMAN.agent_id)
        self.events: list[dict[str, Any]] = []
        self.steps = ToolStepCollector()

    async def emit(self, event: dict[str, Any]) -> None:
        self.events.append(event)
        self.steps.feed(event)

    async def use(self, action: str, **more: Any) -> str:
        """靈魂用一次記憶工具，回給它的字."""
        return await gateway.memory_tools(
            action=action,
            **{"identity": A, "session_id": "chat", "request_id": "r1", "_ctx": self.ctx}
            | {"_emit_event": self.emit, "_call_id": "c1"}
            | more,
        )

    @property
    def line(self) -> list[tuple[Any, Any]]:
        """存進這一則的灰字：做了什麼、哪一段."""
        kept = self.steps.node_fields().get("notices", [])
        assert all(one["kind"] == NOTICE_OWN_NOTES for one in kept)
        assert all(one["params"].keys() == {"soul", "done", "id"} for one in kept)
        assert all(one["params"]["soul"] == A.agent_id for one in kept)
        return [(one["params"]["done"], one["params"]["id"]) for one in kept]


def _id(reply: str) -> str:
    [found] = re.findall(r"\(ID: (fact_\w+)\)", reply)
    return found


async def test_one_for_each_thing_written_without_a_word_of_it() -> None:
    reply = _Reply()
    run = _id(await reply.use("save", content=RUN, title="晨跑的地方"))
    shrimp = _id(await reply.use("save", content=ALLERGY, title="蝦子過敏"))
    moved = _id(await reply.use("update", fact_id=run, kind="changed", content=MOVED))
    await reply.use("forget", fact_id_to_archive=moved)
    await reply.use("forget", fact_id_to_archive=shrimp)
    await reply.use("update", fact_id=moved, kind="bring_back")
    await reply.use("save", content=MOVED)
    assert reply.line == [
        ("saved", run), ("saved", shrimp), ("changed", moved), ("away", moved),
        ("away_always", shrimp), ("changed", moved), ("known", moved),
    ]  # fmt: skip
    assert [event["text"] for event in reply.events] == [TEXTS[done] for done, _ in reply.line]
    sent = json.dumps(reply.events, ensure_ascii=False)
    assert [word for word in SECRET_WORDS if word in sent] == []


@pytest.mark.parametrize("done", get_args(DoneKind))
def test_what_vs_code_prints_for_each_kind(done: Any) -> None:
    """VS Code 不看參數，直接印 ``text``."""
    assert own_notes_notice("Sumi", Done(done, "fact_a")) == {
        "type": TURN_NOTICE_EVENT,
        "kind": NOTICE_OWN_NOTES,
        "params": {"soul": "Sumi", "done": done, "id": "fact_a"},
        "text": TEXTS[done],
    }
    assert NOTICE_OWN_NOTES not in REPLACED_NOTICE_KINDS  # 一件一則，後一件不蓋掉前一件


async def test_nothing_written_is_no_line() -> None:
    before = _Reply()
    run = _id(await before.use("save", content=RUN))
    reply = _Reply()
    await reply.use("query", query="晨跑")
    await reply.use("update", fact_id=run, kind="tidy", title="晨跑")
    await reply.use("save", content="我家 wifi 密碼 abcd1234")
    await reply.use("update", fact_id="fact_nobody", kind="changed", content=MOVED)
    assert reply.events == []
    assert reply.steps.node_fields() == {}  # 存下的那一則沒有多一個欄位


async def test_two_pulses_of_one_heartbeat_each_keep_their_own() -> None:
    """幾個脈衝用的是同一份 ``ctx``：不能把前一個脈衝記的算進來."""
    shared = PipelineContext(human_principal_id=HUMAN.agent_id)
    first, second = _Reply(shared), _Reply(shared)
    run = _id(await first.use("save", content=RUN))
    shrimp = _id(await second.use("save", content=ALLERGY))
    assert (first.line, second.line) == ([("saved", run)], [("saved", shrimp)])


async def test_what_a_sub_agent_wrote_is_not_on_the_main_reply() -> None:
    main, child = _Reply(), _Reply()
    await child.use("save", content=RUN)
    assert len(child.events) == 1

    async def stream() -> AsyncGenerator[str]:
        for event in child.events:
            yield f"data: {json.dumps(event)}\n\n"

    passed_on: list[dict[str, Any]] = []
    await subagent_tools._drain_text(stream(), notices=passed_on)
    assert passed_on == []
    shrimp = _id(await main.use("save", content=ALLERGY))
    assert main.line == [("saved", shrimp)]


async def test_a_line_that_cannot_be_sent_never_fails_the_tool(
    caplog: pytest.LogCaptureFixture, store: fm.FactualStore
) -> None:
    async def broken(_event: dict[str, Any]) -> None:
        raise RuntimeError

    for emit, content in ((broken, RUN), (None, ALLERGY)):  # None：沒有畫面在收
        said = await _Reply().use("save", content=content, _emit_event=emit)
        assert result_counts_as_success("memory_tools", said)
        assert _id(said)
    assert {fact["content"] for fact in store.query_facts(A)} == {RUN, ALLERGY}
    assert "could not be shown" in caplog.text
    assert [word for word in SECRET_WORDS if word in caplog.text] == []


async def test_a_line_that_cannot_be_made_never_fails_the_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gateway, "own_notes_notice", lambda *_a: 1 / 0)
    assert _id(await _Reply().use("save", content=RUN))


async def test_written_then_failed_still_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    """字已經在記憶庫裡：工具說沒做成，他還是看得到那一行."""
    real = gateway.external_memory_tools

    async def fails_afterwards(**more: Any) -> str:
        await real(**more)
        raise RuntimeError

    monkeypatch.setattr(gateway, "external_memory_tools", fails_afterwards)
    reply = _Reply()
    said = await reply.use("save", content=RUN)
    assert not result_counts_as_success("memory_tools", said)
    assert [done for done, _ in reply.line] == ["saved"]


async def test_one_call_that_wrote_two_things_says_both(monkeypatch: pytest.MonkeyPatch) -> None:
    async def writes_two(**_more: Any) -> str:
        note_done("changed", "fact_a")
        note_done("saved", "fact_b")
        return "ok"

    monkeypatch.setattr(gateway, "external_memory_tools", writes_two)
    reply = _Reply()
    await reply.use("save", content=RUN)
    assert reply.line == [("changed", "fact_a"), ("saved", "fact_b")]


async def test_the_soul_reads_the_same_words_with_or_without_a_screen(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def plain(said: str) -> str:
        return re.sub(r"fact_\w+", "fact_x", said)

    seen = await _Reply().use("save", content=RUN)
    unseen = await _Reply().use("save", content=ALLERGY, _emit_event=None)
    assert plain(seen) == plain(unseen)
    assert "could not be shown" not in caplog.text  # 沒有畫面不是出錯
