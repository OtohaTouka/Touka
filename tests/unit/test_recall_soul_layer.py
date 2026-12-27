"""自動想起走真的 SoulLayer（ADR-0383）：接在哪裡、哪些情形不做.

這幾條不能拿掉：靈魂的系統提示是用 dict 插進請求的，讀訊息時少認一種樣子，只有走真的這一層才看
得出來。
"""

from __future__ import annotations

import pytest
from src.models.identity import AgentIdentity
from src.services import recall_service
from src.utils.async_db import session_service
from src.utils.user_intent import said_just_now

from tests.support.recall import ALLERGY, DINNER, ME, settle
from tests.support.recall import recall_on as recall_on
from tests.unit.test_soul_layer_home_dedupe import (
    SUB_EARLIER,
    SUB_REPLY,
    _ctx,
    _openai,
    _persistent,
    _run,
    _soul,
    _tree,
)
from tests.unit.test_soul_layer_home_dedupe import _soul_layer_stubs as _soul_layer_stubs
from tests.unit.test_soul_layer_home_dedupe import sessions as sessions

pytestmark = pytest.mark.usefixtures("recall_on")


async def _ask(sessions, **more):
    await session_service.upsert_session(
        "old", "週末", _tree(ALLERGY, "記住了"), identity=_soul()
    )
    recall_service._index_for(_soul(), ME)
    await settle()
    ui = more.pop("ui", _persistent())
    sid = more.pop("sid", sessions["sub"])
    request = _openai(sid, SUB_EARLIER, SUB_REPLY, DINNER, ui=ui)
    ctx = _ctx(sid, ui_authorized=more.pop("ui_authorized", True))
    ctx["human_principal_id"] = ME
    ctx["said_just_now"] = said_just_now(request.messages)
    ctx.update(more)
    return (await _run(request, ctx)).messages


async def test_it_goes_after_his_words_and_before_the_time(sessions):
    messages = await _ask(sessions)
    assert any(isinstance(message, dict) for message in messages)
    text = messages[-1].content
    assert text.startswith(DINNER)
    assert ALLERGY in text
    assert text.index(DINNER) < text.index("<recalled>") < text.index("<continuity>")


@pytest.mark.parametrize("more", [
    {"incognito": True}, {"preview": True}, {"subagent_run": True}, {"ui": None},
    {"ui_authorized": False}, {"human_principal_id": None}, {"said_just_now": None},
])
async def test_places_where_it_stays_out(sessions, more):
    assert "<recalled>" not in (await _ask(sessions, **more))[-1].content


async def test_a_conversation_of_another_soul_stays_out(sessions):
    """請求指名這個靈魂，對話卻綁在別的靈魂：舊話不能出現在那裡."""
    another = AgentIdentity.for_role("RecallAnotherSoul", role="Owner", is_human=False)
    assert await session_service.upsert_session(
        "theirs", "別的靈魂的", _tree(SUB_EARLIER, SUB_REPLY, DINNER), identity=another
    )
    assert "<recalled>" not in (await _ask(sessions, sid="theirs"))[-1].content
    assert "<recalled>" in (await _ask(sessions))[-1].content


async def test_switched_off(sessions, monkeypatch):
    monkeypatch.setattr(recall_service, "recall_enabled", lambda: False)
    assert "<recalled>" not in (await _ask(sessions))[-1].content
