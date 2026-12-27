"""把「自動想起」的考卷（``tests/support/recall_exam.py``）接到真的索引與挑選規則（ADR-0385）.

改了規則、常數、字表或索引的切法都要過；兩卷只看必過的標準。保留卷沒過只會說是哪一條標準，不可以
去看它的題目，也不可以照它調規則。
"""

from __future__ import annotations

import asyncio

import pytest
from src.services import recall_index
from src.services.earlier_messages import Trims
from src.services.recall_index import RecallIndex
from src.services.recall_talks import HIM, SOUL, Line, Moved, Talk
from src.utils import recall_select

from tests.support.recall_exam import HELD_OUT, PRACTICE, Picked, read_paper, unmet
from tests.support.session_scope import A


class _Product:
    """一組以前的訊息建一份索引；同一組只建一次."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.lines: tuple[Line, ...] = ()
        self.built: dict[int, tuple[object, RecallIndex]] = {}  # 訊息留著，編號才不會重用

    async def read_talk(self, _viewer, session_id, **_known):
        return Talk(session_id, "", self.lines, Moved(0, Trims(0, []), frozenset(), {}))

    async def sessions(self, _viewer):
        return ["s"]

    async def viewer_of(self, _soul, person):
        return person

    async def _index(self, messages):
        if id(messages) not in self.built:
            self.lines = tuple(
                Line(one.id, HIM if one.said_by == "person" else SOUL, one.text, at, "",
                     moved=False, recalled=False)
                for at, one in enumerate(messages, 1)
            )
            index = RecallIndex(A, "person", 0)
            self.built[id(messages)] = messages, index
            await index.build()
        return self.built[id(messages)][1]

    async def _recall(self, said, messages):
        index = await self._index(messages)
        # 考卷把附件寫成「〔附件」；產品裡附件在這之前就拿掉了（``said_just_now``）
        ask = recall_select.plan(said.text.split("〔附件")[0], said.before)
        if ask is None:
            return Picked()
        found, _ = await index.look(ask, lambda _text: False)
        ids = tuple(hit.piece.key[1] for hit in found.hits)
        times = {}
        if found.often:
            times = {found.often: sum(row[1] for row in await index.often(found.often))}
        return Picked(*(((), ids) if ask.asking else (ids, ())), times)

    def recall(self, said, messages):
        return self.loop.run_until_complete(self._recall(said, messages))

    def close(self) -> None:
        for _, index in self.built.values():
            self.loop.run_until_complete(index.close())
        self.loop.close()


@pytest.fixture
def product(monkeypatch):
    exam = _Product()
    monkeypatch.setattr(recall_index, "read_talk", exam.read_talk)
    monkeypatch.setattr(recall_index, "recallable_sessions", exam.sessions)
    monkeypatch.setattr(recall_index, "viewer_of", exam.viewer_of)
    yield exam
    exam.close()


@pytest.mark.parametrize("paper", [PRACTICE, HELD_OUT], ids=["practice", "held out"])
def test_every_mark_is_met(product, paper):
    assert unmet(product.recall, read_paper(paper)) == []
