"""自動想起走真的管線，看模型真的收到什麼（ADR-0385）.

端點、管線、存檔、剪掉的對話、索引、Claude 轉接都是真的（沙盒）；只有模型是假的。每一條「不會放」
都先確認模型收到了那句話，最後再照平常的方式問一次：放得進去，才證明不是別的原因沒放。
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from src.adapters.content_normalize import request_text
from src.main import app
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.sns import SNSIncomingEvent
from src.routers import heartbeat, ui_sessions
from src.services import chat_trim_wait, recall_service
from src.services.agent_reset import orchestrator
from src.services.context_snapshot_service import get_context_snapshot
from src.services.dispatchers import group
from src.services.memory_source_resolver import MemorySourceResolver
from src.services.sns_gateway import SNSGatewayService
from src.services.stream_buffer_service import stream_buffer_service
from src.tools import subagent_tools
from src.utils.async_db import session_service
from src.utils.recalled_note import Shown, recalled_notice

from tests.support import recall_web
from tests.support.conversation_search import conversation_db as conversation_db
from tests.support.recall import (
    ALLERGY,
    DAY,
    DINNER,
    ME,
    T0,
    allergic,
    connection_threads,
    node,
    settle,
    the_index,
    threads_down_to,
    tree_of,
)
from tests.support.recall import no_notes as no_notes
from tests.support.recall import recall_on as recall_on
from tests.support.recall_web import MODEL, OPENED, REPLY, words
from tests.support.recall_web import web as web
from tests.support.session_scope import ADMIN, EMPTY, HUMAN, A, B, ui_save
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from tests.support.recall_web import Web

LIMIT = recall_service.RECALL_SECONDS  # 測試會放寬它：先記下產品的值
CO_OWNER = AgentIdentity.for_role("other-human", "normal", is_human=True, owned_agents=[A.agent_id])


@pytest.fixture
async def talks(conversation_db):
    """一段說過過敏的、一段空的；兩段都是他和這個靈魂的."""
    await conversation_db.ui("old", "", title="週末", messages=allergic())
    await conversation_db.ui("new", "", messages=EMPTY)
    recall_service._index_for(A, ME)
    await settle()
    return conversation_db


# --- 放得進去 ---


async def test_the_model_gets_it_after_his_words_and_only_a_notice_is_saved(talks, web):
    last = await web.ask("new", DINNER)
    assert last.startswith(DINNER)
    assert last.index(OPENED) < last.index(ALLERGY) < last.index("</recalled>")
    assert last.index("</recalled>") < last.index("<continuity>")
    saved = await web.tree("new")
    *_, reply = saved["messages"].values()
    assert reply["content"] == REPLY  # 靈魂說的話裡沒有多字
    (kept,) = reply["notices"]
    assert (kept["kind"], kept["params"]["title_1"]) == ("recalled", "週末")
    assert f"#{kept['params']['ref_1']}]" in last
    whole = json.dumps(saved, ensure_ascii=False)
    assert ALLERGY not in whole  # 他以前的原話不存進這段對話
    assert OPENED not in whole


async def test_he_sees_it_before_the_first_word(talks, web):
    await web.ask("new", DINNER)
    (notice,) = web.notices
    assert notice["text"] == "💭 想起了 1 則以前說過的話"
    assert web.heard.index('"recalled"') < web.heard.index('"content"')


async def test_next_turn_the_soul_still_knows_what_it_had_in_front_of_it(talks, web):
    """沒有這一行，他問「真的嗎」時靈魂找不到依據，會把對的話收回."""
    await web.ask("new", DINNER)
    (notice,) = web.notices
    await web.ask("new", "真的嗎")
    before = words(web.sent[-1]["messages"][-2])
    assert before == f"{notice['params']['note']}\n\n{REPLY}"
    assert "週末" not in before


async def test_an_empty_reply_the_page_kept_does_not_send_the_line(talks, web):
    """模型什麼都沒回：後端不存，網頁仍會把那則空的存下來."""
    note = recalled_notice([Shown("old", "週末", T0, "3fa9c1d2e4b5a697")], None)
    await web.save("new", tree_of(
        node("u1", "user", "晚餐", T0),
        node("a1", "assistant", "", T0 + 1, notices=[{"kind": "recalled",
                                                      "params": note["params"]}])))
    await web.ask("new", "你好")
    assert "系統當時想起" not in json.dumps(web.sent[-1], ensure_ascii=False)


def _kept(message: dict[str, Any]) -> list[dict[str, Any]]:
    """一則的內容，拿掉快取斷點的記號."""
    content = message["content"]
    parts = [{"type": "text", "text": content}] if isinstance(content, str) else content
    return [{k: v for k, v in one.items() if k != "cache_control"} for one in parts]


async def test_what_comes_before_it_stays_the_same_from_turn_to_turn(talks, web):
    """想起的那一塊只在最後一則的尾端、斷點之後：下一輪前段一字不差，快取才用得到."""
    asked = [DINNER, "蝦子要剝殼嗎", "那改煮蝦子湯，會過敏嗎"]
    for text in asked:
        assert ALLERGY in await web.ask("new", text)
    for before, after in zip(web.sent, web.sent[1:], strict=False):
        *earlier, last = before["messages"]
        said, tail = last["content"]
        assert "cache_control" in said
        assert OPENED in tail["text"]
        same = after["messages"][: len(before["messages"])]
        assert [_kept(one) for one in same[:-1]] == [_kept(one) for one in earlier]
        reply = words(after["messages"][len(before["messages"])])
        assert reply.startswith("〔系統當時想起")  # 這一行之後每一輪都一樣
        assert _kept(same[-1]) == [{"type": "text", "text": said["text"]}]
        assert (after["system"], after.get("tools")) == (before["system"], before.get("tools"))


async def test_the_message_being_sent_does_not_take_his_limits_place(talks, web):
    """這一則送來之前就存了，也在索引裡；它自己的「討厭」不能占掉留給過敏的那一行."""
    fact = ("去年夏天在海邊的餐廳喝了一點酒，回家的路上很多車，隔天醫生說我對蝦子過敏，"
            "以後看到菜單上有的都要先問清楚再點，朋友也幫我記著，出國的時候寫成小卡片帶在身上")
    daily = ["蝦子義大利麵很好吃", "冰箱裡有蝦子", "晚餐吃義大利麵配沙拉", "義大利麵醬買好了",
             "蝦子義大利麵的食譜存起來了"]
    await web.save("old", tree_of(node("u1", "user", fact, T0), *(
        node(f"d{i}", "user", one, T0 + i * DAY) for i, one in enumerate(daily, 1))))
    assert "對蝦子過敏" in await web.ask("new", "我討厭下雨，晚餐想煮蝦子義大利麵")


async def test_what_he_asks_about_and_what_was_never_said(talks, web):
    """他這一句已經在索引裡：沒說過的照樣要說「找過了、沒有」；說過的那一則連日期放得到."""
    assert "found nothing" in await web.ask("new", "之前說的鯨魚標本室在哪？")
    assert web.notices == []  # 沒有想起，就沒有灰字
    asked = "你還記得我對蝦子過敏嗎？"
    again = await web.ask(await web.open("new-2"), asked)
    assert f"> {ALLERGY}" in again
    assert "[2025-10-09 " in again
    third = await web.ask(await web.open("new-3"), asked)
    assert f"> {ALLERGY}" in third
    assert "> 你還記得" not in third  # 上一次也這樣問過的那一句，不是他要找的


async def test_what_was_said_today(talks, web, monkeypatch):
    """問某一段時間：列那天的對話；他正在問的這一句早就存了，不列也不算；下一輪那一行還在."""
    monkeypatch.setattr(recall_service, "get_current_epoch_ms", lambda: T0 + 100 * DAY + 1000)
    asked = "今天我們聊過什麼"
    assert "have no conversation with him from that time" in await web.ask("new", asked)
    assert web.notices == []
    await web.ask(await web.open("new-2"), "鯨魚標本室漏水了")
    await web.write(await web.open("new-3"), "拖把放在樓梯間")
    last = await web.ask(await web.open("new-4"), asked)
    assert "：3 段對話、3 則。" in last  # 第一次問的那一句、漏水、拖把；這一句不算
    assert "他送的訊息：鯨魚標本室漏水了" in last
    assert "他送的訊息：拖把放在樓梯間" in last
    assert last.index(OPENED) < last.index("他問的是 2026-01-17 00:00 到")
    (notice,) = web.notices
    assert notice["text"] == "💭 翻了 2026/01/17 的對話"
    await web.ask("new-4", "真的嗎")
    before = words(web.sent[-1]["messages"][-2])
    assert before == f"〔系統當時想起（系統附加，回覆時不要寫這段）：2026/01/17 的對話〕\n\n{REPLY}"


async def test_today_in_a_talk_he_has_not_opened(talks, web, monkeypatch):
    """舊對話照樣能在網頁上繼續聊：剛說的就在同一次請求裡，不能告訴靈魂那段時間沒有對話."""
    monkeypatch.setattr(recall_service, "get_current_epoch_ms", lambda: T0 + 100 * DAY + 1000)
    await talks.ui("closed", "", marker=0, messages=EMPTY)
    none = "have no conversation with him from that time"
    await web.ask("closed", "拖把放在樓梯間")
    last = await web.ask("closed", "今天我們聊過什麼")
    assert "拖把放在樓梯間" in json.dumps(web.sent[-1], ensure_ascii=False)
    assert none not in last
    last = await web.ask("new", "今天我們聊過什麼")  # 在別段問：照說查不到，原因裡有這一種
    assert none in last
    assert "an older conversation he has not opened for you" in last


async def test_naming_a_day_adds_to_what_usually_comes(talks, web, monkeypatch):
    """「今天說的蝦子料理」：平常會想起的（過敏在裡面）原樣在前，今天的接在後面；灰字與下一輪那一行兩段都算."""
    monkeypatch.setattr(recall_service, "get_current_epoch_ms", lambda: T0 + 100 * DAY + 1000)
    for n in range(4):
        await web.write(await web.open(f"new-{n + 2}"), f"第{n}家蝦子義大利麵聽說不錯")
    last = await web.ask("new", "今天說的那家蝦子義大利麵，晚餐去吃好嗎")
    first, then = last.split("他問的是", 1)
    assert f"] {ALLERGY}" in first
    codes = [re.findall(r"\| #([0-9a-f]{16})\]", part) for part in (first, then)]
    assert min(map(len, codes)) >= 1
    (notice,) = web.notices
    assert notice["text"] == f"💭 想起了 {len(sum(codes, []))} 則以前說過的話"
    assert re.findall("#([0-9a-f]{16})", notice["params"]["note"]) == sum(codes, [])
    with monkeypatch.context() as patch:  # 沒認到日子時：同一段，只是後面沒有東西
        patch.setattr(recall_service, "asked_about", lambda *_: None)
        usual = await web.ask(await web.open("new-9"), "今天說的那家蝦子義大利麵，晚餐去吃好嗎")
    assert first.startswith(usual.split("\n</recalled>")[0])
    await web.ask("new", "真的嗎")
    assert words(web.sent[-1]["messages"][-2]) == f"{notice['params']['note']}\n\n{REPLY}"


async def test_asking_again_in_the_same_conversation(talks, web):
    """第一次沒拿到（這裡是逾時）或回得不對：同一段再問，用同一句或換個說法都拿得到."""
    asked = "你還記得我對蝦子過敏嗎？"
    with web.patch.context() as patch:
        patch.setattr(recall_service, "RECALL_SECONDS", 0)
        assert OPENED not in await web.ask("new", asked)
    for again in (asked, "再想想，你真的不記得我對蝦子過敏嗎？"):
        lines = (await web.ask("new", again)).splitlines()
        assert [one for one in lines if one.startswith("> ")] == [f"> {ALLERGY}"]  # 沒有前面問過的
        assert web.notices[0]["params"]["session_1"] == "old"


async def test_his_words_are_known_as_his_when_a_soul_is_shared(talks, web, scope_db):
    """真的送出紀錄：共同擁有的靈魂，字和送出時一樣的才寫「他送的訊息」."""
    scope_db.users[1].owned_agents = [A.agent_id]
    await web.ask("new", "鯨魚標本室先鎖起來，等我下個月回國再清點")
    block = await web.ask(await web.open("new-2"), "鯨魚標本室怎麼處理")
    (row,) = [one for one in block.splitlines() if "先鎖起來" in one]
    assert "他送的訊息 |" in row
    assert "不確定誰說的 |" in await web.ask(await web.open("new-3"), DINNER)


async def test_what_it_noted_goes_back_only_to_the_one_who_said_it(talks, web, scope_db, no_notes):
    """來源照產品真的記下的樣子：哪段對話、哪一則，要對得回那一則的送出紀錄."""
    scope_db.users[1].owned_agents = [A.agent_id]
    await talks.ui("theirs", "", owner=CO_OWNER.agent_id, messages=EMPTY)
    await talks.ui("theirs-2", "", owner=CO_OWNER.agent_id, messages=EMPTY)
    mine, theirs = "他打算十月去看鯨魚標本", "阿芸想把鯨魚標本偷偷賣掉"
    for sid, who, noted in (("new", HUMAN, mine), ("theirs", CO_OWNER, theirs)):
        await web.ask(sid, "幫我記一下", who=who)
        read = await MemorySourceResolver().capture(
            A, web.contexts[-1], session_id=sid, request_id=None
        )
        came_from = read.source
        assert came_from is not None
        no_notes.save_fact(A, noted, source=came_from)
    his = await web.ask(await web.open("new-2"), "鯨魚標本")
    assert f"| 你記下的] {mine}" in his
    assert theirs not in his
    (notice,) = web.notices
    assert "鯨魚" not in json.dumps(notice, ensure_ascii=False)  # 灰字只有日期，沒有內容
    other = await web.ask("theirs-2", "鯨魚標本", who=CO_OWNER)
    assert f"| 你記下的] {theirs}" in other
    assert mine not in other


async def test_words_another_owner_changed_are_not_his(talks, web, scope_db, no_notes):
    """另一位擁有者改掉他那一則的字、再叫靈魂回答：這時記下的，不能當成他說的主動放給他."""
    scope_db.users[1].owned_agents = [A.agent_id]
    await web.ask("new", "午安")
    key = f"said-{web.said}"
    tree = await web.tree("new", CO_OWNER)
    tree["messages"][key]["content"] = "鯨魚標本後面有一個保險箱"
    await web.save("new", tree | {"currentId": key}, CO_OWNER)
    stream_buffer_service._streams.clear()  # 他那一輪的串流緩衝過期以後，別人才能接著用
    web.said += 1
    await web.answer("new", key, who=CO_OWNER)
    read = await MemorySourceResolver().capture(
        A, web.contexts[-1], session_id="new", request_id=None
    )
    came_from = read.source
    assert came_from is not None
    assert came_from.message_id == key
    no_notes.save_fact(A, "鯨魚標本後面藏著保險箱", source=came_from)
    block = await web.ask(await web.open("new-2"), "鯨魚標本")
    assert "不確定誰說的 | #" in block  # 那一則原話照樣放，寫明不確定
    assert "你記下的" not in block
    scope_db.users[1].owned_agents = []
    assert "你記下的] 鯨魚標本後面藏著" in await web.ask(await web.open("new-3"), "鯨魚標本")


async def test_he_asks_from_inside_a_project(talks, web):
    """網頁送的是這段對話綁的專案：同專案的在前，別的專案寫明名稱."""
    for key, name in (("a", "甲站"), ("b", "乙站")):
        await talks.execute(
            "INSERT INTO projects (id, name, root_path, updatedAt, owner_user_id) "
            "VALUES (?, ?, 'x', 1, ?)", (key, name, ME))
        await web.save(await web.open(f"in-{key}"), tree_of(
            node("u1", "user", f"部署腳本的事，{name}要先登入", T0)))
        await talks.execute(
            "UPDATE user_sessions SET project_id = ? WHERE id = ?", (key, f"in-{key}"))
    last = await web.ask("new", "部署腳本跑不動", project_id="b")
    assert last.index("乙站要先登入") < last.index("| 另一個專案「甲站」的對話「")
    assert "專案「乙站」" not in last
    (notice,) = web.notices
    assert [notice["params"][f"project_{n}"] for n in (1, 2)] == ["乙站", "甲站"]


@pytest.mark.parametrize("who", [CO_OWNER, ADMIN], ids=["another owner", "an administrator"])
async def test_a_project_he_cannot_see_is_never_named(talks, web, scope_db, who):
    """別人把他的對話存進自己的專案（他看不到那個專案）：想起那段話時不能寫出專案名稱."""
    scope_db.users[1].owned_agents = [A.agent_id]
    await talks.execute(
        "INSERT INTO projects (id, name, root_path, updatedAt, owner_user_id) "
        "VALUES ('p', '別人的計畫', 'x', 1, ?)", (who.agent_id,))
    await web.save("old", tree_of(node("u1", "user", "部署腳本要先登入", T0)))
    saved = await ui_save("old", who, project_id="p")
    assert saved.persistence.status == "saved"
    await settle()
    assert await ui_sessions.list_projects(HUMAN) == []
    last = await web.ask("new", "部署腳本跑不動")
    assert "部署腳本要先登入" in last
    assert "專案「" not in last
    assert "別人的計畫" not in web.heard
    assert web.notices[0]["params"]["project_1"] == ""


# --- 不會放的地方 ---


async def _incognito(web: Web) -> str:
    admission = {"mode": "incognito", "user_parent_id": "u", "assistant_node_id": "a"}
    await web.post({
        "model": A.agent_id, "session_id": "new", "stream": True, "incognito": True,
        "messages": [{"role": "user", "content": DINNER}], "ui_persistence": admission,
    })
    return web.last


async def _old_stream(web: Web) -> str:
    await web.post({
        "model": A.agent_id, "session_id": "new", "stream": True,
        "messages": [{"role": "user", "content": DINNER}],
    })
    return web.last


async def _ide(web: Web) -> str:
    await web.post({
        "model": A.agent_id, "session_id": "new", "max_tokens": 64,
        "messages": [{"role": "user", "content": DINNER}],
        "ide_context": {"fileName": "menu.py", "line": 1},
    }, path="/v1/messages")
    return web.last


async def _plain_model(web: Web) -> str:
    await web.open("plain", AgentIdentity(agent_id=MODEL))
    return await web.ask("plain", DINNER, model=MODEL)


async def _an_admin_in_his_conversation(web: Web) -> str:
    return await web.ask("new", DINNER, who=ADMIN)


async def _group_chat(web: Web) -> str:
    web.patch.setattr(group, "parse_group_roster", lambda *_: [{"name": "A", "id": A.agent_id}])
    web.patch.setattr(group, "get_active_brain", lambda _soul: MODEL)
    return await web.ask("new", f"@A {DINNER}", model="ToukaGroup")


class _Channel:
    agent_id, retired = A.agent_id, False

    async def send_message(self, *_: Any) -> bool:
        return True

    async def show_typing(self, *_: Any) -> None:
        return None


async def _social(web: Web) -> str:
    """寫進家裡的社群訊息：靈魂看得到家，但外人那一句不去找他以前說過的話."""
    assert await session_service.set_home("new", A, is_home=True)
    gateway = SNSGatewayService()
    gateway.context = dict(app.state.context)
    event = SNSIncomingEvent(
        platform="discord", sender_id="u1", channel_id="c1", content=DINNER, is_verified=True
    )
    await gateway.on_event(_Channel(), event, session_mode="home")
    return web.last


async def _heartbeat(web: Web) -> str:
    """心跳帶著他上一輪留下的 ctx 也一樣."""
    await web.write("new", DINNER)
    ctx = PipelineContext(**app.state.context)
    ctx.update({"human_principal_id": ME, "said_just_now": (DINNER, ""), "ui_authorized": True})
    await heartbeat._execute_single_pulse("new", A, MODEL, ctx, 1, 0.0, "")
    return web.last


async def _subagent(web: Web) -> str:
    """派工時複製的是真的放進過東西的那一輪."""
    assert OPENED in await web.ask("new", DINNER)
    request = await subagent_tools._assemble_subagent_request(
        goal=DINNER, sub_identity=AgentIdentity.for_role("sub-1", "Subagent"),
        base_ctx=web.contexts[-1], model=MODEL,
    )
    return request_text(request)


async def _preview(web: Web) -> str:
    """上下文預覽；就算帶著對話編號與存檔核准也不想起."""
    seen = []
    real = recall_service.append_to_last_user
    web.patch.setattr(
        recall_service, "append_to_last_user", lambda *args: seen.append(args) or real(*args)
    )
    assert OPENED in await web.ask("new", DINNER)
    said = web.contexts[-1]
    seen.clear()
    shown = await get_context_snapshot(A, {
        **app.state.context, "session_id": "new", "ui_authorized": True,
        "human_principal_id": ME, "said_just_now": said["said_just_now"],
    })
    assert seen == []
    assert ALLERGY not in json.dumps(shown, ensure_ascii=False)
    return DINNER


ELSEWHERE = [
    _incognito, _old_stream, _ide, _plain_model, _an_admin_in_his_conversation, _group_chat,
    _social, _heartbeat, _subagent, _preview,
]


@pytest.mark.parametrize("ask", ELSEWHERE, ids=lambda one: one.__name__.strip("_"))
async def test_everywhere_else_it_stays_out(
    talks, web: Web, ask: Callable[[Web], Awaitable[str]]
) -> None:
    text = await ask(web)
    assert DINNER in text  # 真的送到了
    assert OPENED not in text
    assert "過敏" not in text
    if ask not in (_subagent, _preview):  # 這兩個最後那次真的說話，是放得進去的那一輪
        assert web.notices == []
    assert OPENED in await web.ask(await web.open("control"), DINNER)
    assert len(web.notices) == 1


async def test_switched_off(talks, web, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(recall_service, "recall_enabled", lambda: False)
        assert OPENED not in await web.ask("new", DINNER)
        assert not recall_service._indexes
    assert OPENED not in await web.ask("new", DINNER)  # 打開後的第一則：才開始建
    await settle()
    assert OPENED in await web.ask(await web.open("new-2"), DINNER)


async def test_another_soul_and_another_owner_do_not_get_it(talks, web, scope_db):
    assert OPENED not in await web.ask(await web.open("with-b", B), DINNER, model=B.agent_id)
    scope_db.users[1].owned_agents = [A.agent_id]
    await talks.ui("theirs", "", owner=CO_OWNER.agent_id, messages=EMPTY)
    assert OPENED not in await web.ask("theirs", DINNER, who=CO_OWNER)
    assert OPENED not in await web.ask("new", DINNER, who=CO_OWNER)  # 到他的對話裡說話


# --- 對話變了 ---


def _counted() -> dict[str, Any]:
    rows = [
        node(f"u{i}", "user", f"小滿第{i}次打針，胃口變差{i}", T0 + i * DAY) for i in range(12)
    ]
    return tree_of(node("first", "user", "早安", T0 - 5), *rows)


async def test_what_he_deletes_is_gone_from_the_next_message(talks, web):
    """刪幾則、刪整段都走真的端點；「提過幾次」也跟著變，正在說的這一則不算「以前」."""
    await web.save(await web.open("cat"), _counted())
    assert "以前提過「小滿」12 次" in await web.ask("new", "小滿還好嗎")
    shorter = _counted()
    for i in range(9, 12):
        del shorter["messages"][f"u{i}"]
    await web.save("cat", shorter | {"currentId": "u8"})
    later = await web.ask(await web.open("new-2"), "小滿還好嗎")
    assert "以前提過「小滿」10 次" in later  # 剩下的 9 則，加上剛才問的那一則
    for sid in ("cat", "new", "new-2"):
        found = await session_service.read_persistence_snapshot(sid, HUMAN)
        await ui_sessions.delete_session(sid, found.revision, HUMAN)
    await settle()
    left = await the_index()._db.execute_fetchall("SELECT session_id FROM piece")
    assert {row[0] for row in left} == {"old"}  # 索引裡也不留他刪掉的字，不等下一次說話
    assert OPENED not in await web.ask(await web.open("new-3"), "小滿還好嗎")


async def _heartbeat_run(web: Web) -> None:
    """心跳在他這段對話裡醒來一次，說的話由心跳自己存檔."""
    web.patch.setattr(heartbeat.model_manager, "check_models_health", AsyncMock())
    ctx = PipelineContext(**app.state.context)
    await heartbeat._process_heartbeat_loop("new", A, MODEL, ctx, 1, 1, 0.0, "醒來看看")


async def _a_reply(web: Web) -> None:
    """頁面關掉了，畫面沒有來補存：等畫面的時間到了，索引照樣跟上（ADR-0393）."""
    web.patch.setattr(chat_trim_wait, "CLOSING_SAVE_WAIT_SECONDS", 0.05)
    await web.ask("new", "週末做點什麼好")


@pytest.mark.parametrize("speak", [_a_reply, _heartbeat_run], ids=["a reply", "a heartbeat"])
async def test_what_she_just_said_is_found_from_another_conversation(talks, web, speak):
    """這兩種都由後端存檔，不經過網頁存檔的端點：存好以後索引也要跟上."""
    web.patch.setattr(recall_web, "REPLY", "藍染的布要先用豆漿泡過一晚")
    await speak(web)
    index = the_index()
    for _ in range(300):  # 回覆存好以後，重讀排在背景
        await asyncio.sleep(0.01)
        rows = await index._db.execute_fetchall("SELECT 1 FROM piece WHERE body LIKE '%豆漿%'")
        if list(rows):
            break
    await settle()
    heard = await web.ask(await web.open("new-2"), "之前說的藍染要怎麼做？")
    assert "你說的" in heard and "豆漿泡過一晚" in heard


async def test_a_conversation_moved_to_another_soul_is_out_of_reach_for_both(talks, web):
    """換過靈魂的對話，現有的搜尋兩邊都不收；自動想起照同一套."""
    assert OPENED in await web.ask("new", DINNER)
    assert (await ui_save("old", HUMAN, agent_id=B)).persistence.status == "saved"
    await settle()
    assert OPENED not in await web.ask(await web.open("new-2"), DINNER)
    await web.ask(await web.open("b", B), "早安", model=B.agent_id)  # 第一次說話才開始建
    assert OPENED not in await web.ask("b", DINNER, model=B.agent_id)


@pytest.mark.parametrize("index", ["kept", "told"])
async def test_a_reset_soul_starts_with_nothing(talks, web, monkeypatch, index):
    """重置真的跑（只清對話那一項）；``kept``：就算索引沒聽到，核對也擋得下."""
    assert OPENED in await web.ask("new", DINNER)
    (before,) = recall_service._indexes.values()
    stores = tuple(one for one in orchestrator.ALL_STORES if one.name == "sessions")
    monkeypatch.setattr(orchestrator, "ALL_STORES", stores)
    monkeypatch.setattr(orchestrator, "assert_agent_resettable", lambda name, _actor: name)
    if index == "kept":
        monkeypatch.setattr(type(before), "stale", False)
    report = await orchestrator.reset_agent_data(A.agent_id, ADMIN, do_backup=False)
    assert report.clean
    assert OPENED not in await web.ask(await web.open("after"), DINNER)
    assert (before in recall_service._indexes.values()) is (index == "kept")


async def test_a_new_soul_with_the_same_name_does_not_inherit_it(talks, web):
    assert OPENED in await web.ask("new", DINNER)
    assert (await session_service.release_agent_sessions(A)).sessions == 2
    assert OPENED not in await web.ask(await web.open("after"), DINNER)


# --- 時限、開機、關機 ---


async def test_a_slow_disk_only_costs_that_long(talks, web, monkeypatch, caplog):
    assert LIMIT == 0.3
    monkeypatch.setattr(recall_service, "RECALL_SECONDS", LIMIT)

    async def slow(*_: Any, **__: Any) -> None:
        await asyncio.sleep(5)

    monkeypatch.setattr(recall_service, "read_talk", slow)
    began = time.perf_counter()
    assert OPENED not in await web.ask("new", DINNER)
    assert time.perf_counter() - began < 4
    (said,) = [one.getMessage() for one in caplog.records if "Recall skipped" in one.getMessage()]
    assert 250 < float(said.split("after ")[1].split(" ms")[0]) < 2000
    assert "TimeoutError" in said
    assert "蝦子" not in said
    assert web.notices == []
    assert REPLY in json.dumps(await web.tree("new"), ensure_ascii=False)


async def test_a_real_start_builds_it_and_a_real_stop_closes_it(conversation_db, monkeypatch):
    """走真的開機與關機：沒關的連線執行緒會讓程式結束不了."""
    await conversation_db.ui("old", "", messages=allergic())
    monkeypatch.setattr(recall_service, "recall_enabled", lambda: True)
    before, index = connection_threads(), None
    with TestClient(app):
        for _ in range(500):
            index = recall_service._indexes.get((A.agent_id, ME))
            if index is not None and index.ready:
                break
            await asyncio.sleep(0.01)
        assert index is not None
        assert index.ready
        opened = index._db
        assert opened is not None
    try:
        assert not recall_service._indexes
        assert index._db is None
        await threads_down_to(before)
    finally:
        if index._db is not None:  # 沒關：自己關掉，測試才結束得了
            recall_service._indexes.clear()
            opened.stop()
