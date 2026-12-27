"""「系統當時想起」的小提示怎麼送、怎麼留（ADR-0385）：真的串流緩衝、真的存檔（沙盒），模型是假的.

在第一個字之前送出；停止、出錯、重開接回的那一則都還在；只有它的回覆仍算什麼都沒說，不存。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from src.services import dispatcher, turn_checkpoints
from src.utils.recalled_note import Shown, recall_note, recalled_notice

from tests.support.session_db import empty_session_db as empty_session_db
from tests.unit import test_turn_checkpoints as turns
from tests.unit.test_turn_checkpoints import SID, Held, text
from tests.unit.test_turn_checkpoints import chat as chat

if TYPE_CHECKING:
    from src.services.stream_buffer_service import StreamBufferService

NOTICE = recalled_notice([Shown("old", "週末", 1_760_000_000_000, "3fa9c1d2e4b5a697")], None)


@pytest.fixture(autouse=True)
def recalled(monkeypatch: pytest.MonkeyPatch) -> None:
    """像真的管線那樣：生成器開好時，``ctx`` 裡已經有這一輪的小提示."""
    real = dispatcher.dispatch_request

    async def dispatch(model: str, req: Any, who: Any, rid: str, t0: float, ctx: Any) -> Any:
        ctx["recalled_notice"] = NOTICE
        return await real(model, req, who, rid, t0, ctx)

    monkeypatch.setattr(dispatcher, "dispatch_request", dispatch)


def _events(buffer: StreamBufferService) -> list[dict[str, Any]]:
    """畫面收到的小提示與文字，照先後（開場、在場與終態不算）."""
    found = [
        json.loads(line.removeprefix("data: "))
        for chunk in buffer._streams[SID].chunks
        for line in chunk.splitlines() if line.startswith("data: {")
    ]
    return [one for one in found if one.get("type") == "turn_notice" or "choices" in one]


async def _reply(node: str = "assistant") -> dict[str, Any]:
    return (await turns.tree())["messages"][node]


async def test_it_is_sent_before_the_first_word_and_saved_with_the_reply(chat, monkeypatch):
    held = Held([text("好啊")])
    await turns.start(chat, monkeypatch, held)
    first, second = _events(chat)[:2]
    assert first == NOTICE
    assert "好啊" in json.dumps(second, ensure_ascii=False)
    held.gate.set()
    await turns.settled(chat)
    assert recall_note(await _reply()) == NOTICE["params"]["note"]


async def test_a_reply_that_says_nothing_is_still_not_saved(chat, monkeypatch):
    held = Held([], after=[])
    await turns.start(chat, monkeypatch, held)
    held.gate.set()
    await turns.settled(chat)
    assert _events(chat)[0] == NOTICE
    assert turns.terminal_of(chat)["persistence"] == {"status": "skipped", "reason": "no_text"}
    assert "assistant" not in (await turns.tree())["messages"]


async def test_a_reply_that_only_used_a_tool_is_saved_with_it(chat, monkeypatch):
    held = Held([turns.tool_start("c1"), turns.tool_result("c1")], after=[])
    await turns.start(chat, monkeypatch, held)
    held.gate.set()
    await turns.settled(chat)
    assert recall_note(await _reply())


async def test_a_failed_reply_keeps_it(chat, monkeypatch):
    held = Held([text("一半")], after=[], fail=RuntimeError("boom"))
    await turns.start(chat, monkeypatch, held)
    held.gate.set()
    await turns.settled(chat)
    reply = await _reply()
    assert reply["generationFailed"] is True
    assert recall_note(reply)


async def test_a_reply_cut_off_by_a_restart_keeps_it(chat, monkeypatch):
    await turns.start(chat, monkeypatch, Held([text("一半")]))
    await turns.shut_down()
    turns.restart(monkeypatch)
    assert len(await turn_checkpoints.merge_interrupted_turns()) == 1
    reply = await _reply()
    assert reply["interrupted"] is True
    assert recall_note(reply)


async def test_after_a_stop_the_page_still_has_it(chat, monkeypatch):
    """按停止的那一則由畫面存；重新整理接回串流也還拿得到."""
    stream_id = await turns.start(chat, monkeypatch, Held([text("一半")]))
    await chat.cancel(SID, stream_id=stream_id)
    await turns.eventually_no_rows()
    assert _events(chat)[0] == NOTICE


async def test_a_notice_that_cannot_be_sent_never_stops_the_reply(chat, monkeypatch, caplog):
    monkeypatch.setattr(dispatcher, "sse_line", lambda _event: 1 / 0)
    held = Held([text("好啊")])
    await turns.start(chat, monkeypatch, held)
    held.gate.set()
    await turns.settled(chat)
    assert (await _reply())["content"] == "好啊 done"
    assert "could not be sent" in caplog.text
