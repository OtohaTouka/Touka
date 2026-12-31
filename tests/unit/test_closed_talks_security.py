"""讓舊對話重新想得起來（ADR-0277）：只有主人自己打開的才查得到、想得起來；來源照舊不可信.

對話庫、舊對話庫、索引、端點都是真的（沙盒）。
"""

from __future__ import annotations

import asyncio
from functools import partial

import httpx
import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.main import app
from src.models.identity import AgentIdentity
from src.models.session_persistence import SessionChanges
from src.services import closed_talks, recall_service, recall_talks
from src.services.agent_service import agent_service
from src.services.auth_service import AuthService
from src.services.identity_router import get_verified_identity
from src.services.recall_index import RecallIndex
from src.services.resource_manager import resource_manager
from src.utils import async_db
from src.utils.async_db import session_service

from tests.support.conversation_search import conversation_db as conversation_db
from tests.support.conversation_search import denied, search, success
from tests.support.recall import (
    ALLERGY,
    DINNER,
    ME,
    OTHER,
    T0,
    allergic,
    node,
    remember,
    say,
    sent,
    settle,
    source,
    tree_of,
)
from tests.support.recall import no_notes as no_notes
from tests.support.recall import recall_on as recall_on
from tests.support.recall_web import OPENED
from tests.support.recall_web import web as web
from tests.support.session_scope import (
    ADMIN,
    DEBUG,
    EMPTY,
    HUMAN,
    A,
    B,
    C,
    raw_row,
    ui_save,
)
from tests.support.session_scope import scope_db as scope_db

pytestmark = pytest.mark.usefixtures("recall_on")


async def ready(who=HUMAN) -> list[str]:
    return sorted(dict((await closed_talks.closed_talks(who)).ready))


async def opened(*ids: str, who=HUMAN) -> int:
    done = await closed_talks.open_talks(who, frozenset(ids))
    await settle()
    return done


async def marker(sid: str):
    return (await raw_row(sid))["session_scope_version"]


# --- 打開之後 ---


@pytest.mark.parametrize("bound", [A.agent_id, f"ToukaSoul{A.agent_id}"])  # 正式的、舊寫法
async def test_opening_brings_an_old_talk_back(conversation_db, bound):
    soul = AgentIdentity(agent_id=bound)
    await conversation_db.ui("old", "", marker=0, messages=allergic(), identity=soul)
    assert "過敏" not in await say(DINNER)
    success(await search(query="過敏"), 0)
    assert await ready() == ["old"]

    assert await opened("old") == 1
    assert "我對蝦子過敏" in await say(DINNER, wait=False)  # 已經有的那份索引馬上跟上
    success(await search(query="過敏"), 1)
    assert await ready() == []
    assert await opened("old") == 0  # 再按一次沒有事


@pytest.mark.usefixtures("no_notes")
async def test_what_the_soul_noted_there_comes_back_with_it(conversation_db, scope_db):
    """靈魂在那段記下的事（ADR-0385 決定 5-1）跟著打開；共同擁有時，確定是他送的才放."""
    talk = tree_of(node("u1", "user", "早安", T0), node("u2", "user", "嗨", T0 + 1))
    await conversation_db.ui("old", "", marker=0, messages=talk)
    await conversation_db.execute(*sent("old", "u1", ME, "早安"))
    his = "他對蝦子過敏，吃了會喘不過氣"
    unknown = "蝦子要去腸泥"
    remember(conversation_db, his, source("old"))
    remember(conversation_db, unknown, source("old", "u2", "嗨"))
    assert await say(DINNER) == ""
    await opened("old")
    shown = await say(DINNER)
    assert his in shown
    assert unknown in shown
    scope_db.users[1].owned_agents = [A.agent_id]
    shown = await say(DINNER)
    assert his in shown
    assert unknown not in shown


async def test_what_he_says_afterwards_counts_too(conversation_db):
    await conversation_db.ui("old", "", marker=0, messages=tree_of(node("u", "user", "早安", T0)))
    await opened("old")
    await say(DINNER)
    saved = await ui_save("old", HUMAN, messages=allergic())
    assert saved.persistence.status == "saved"
    await settle()
    assert "過敏" in await say(DINNER, wait=False)


async def test_a_reply_there_may_not_be_this_souls(conversation_db):
    for sid, trusted, tip in (("old", 0, "先煎蒜片"), ("new", 1, "最後擠檸檬")):
        reply = node("a", "assistant", f"蝦子義大利麵要{tip}", T0)
        talk = tree_of(node("u", "user", "早安", T0), reply)
        await conversation_db.ui(sid, "", marker=trusted, messages=talk)
    await opened("old")
    shown = await say(DINNER)
    who = {row.split("要")[-1]: row.split(" | ")[2] for row in shown.splitlines() if "要" in row}
    assert who == {"先煎蒜片": "那時的回覆", "最後擠檸檬": "你說的"}


async def test_opening_does_not_make_the_origin_trusted(conversation_db):
    await conversation_db.ui("old", "", marker=0, messages=allergic())
    await opened("old")
    assert await marker("old") == 2  # 換家回報、存檔點只認 1
    kept = await session_service.read_persistence_snapshot("old", HUMAN)
    saved = await ui_save("old", HUMAN, messages=EMPTY, title="清空")
    assert saved.persistence.status == "saved"
    assert await marker("old") == 2
    assert kept.revision != saved.persistence.revision


async def test_an_open_tab_can_still_save(conversation_db):
    await conversation_db.ui("old", "", marker=0, messages=allergic())
    before = await session_service.read_persistence_snapshot("old", HUMAN)
    await opened("old")
    result = await session_service.save_ui_session(
        "old", before.revision, SessionChanges(title="照存"), HUMAN, A
    )
    assert result.status == "saved"
    assert await marker("old") == 2


async def test_losing_the_trusted_mark_still_changes_the_saved_version(conversation_db):
    """只有「主人打開」不算改過；受管建立的降回 0，手上的版本照舊失效."""
    await conversation_db.ui("new", "私事", marker=1)
    before = await session_service.read_persistence_snapshot("new", HUMAN)
    await conversation_db.execute("UPDATE user_sessions SET session_scope_version = 0")
    after = await session_service.read_persistence_snapshot("new", HUMAN)
    assert after.revision != before.revision


async def test_only_the_index_of_him_and_that_soul_reads_it(conversation_db, monkeypatch):
    """同一個人的別的靈魂也不陪著讀：不然靈魂一多，打開很多段要等好幾倍."""
    await conversation_db.ui("old", "", marker=0, messages=allergic())
    await conversation_db.ui("b's", "鯨魚", marker=0, identity=B)
    his, others, his_b = (
        recall_service._index_for(soul, person)
        for soul, person in ((A, HUMAN.agent_id), (A, OTHER), (B, HUMAN.agent_id))
    )
    await settle()
    read, refresh = [], RecallIndex.refresh

    async def watched(index, session_id, *args):
        read.append((index, session_id))
        await refresh(index, session_id, *args)

    monkeypatch.setattr(RecallIndex, "refresh", watched)
    assert await opened("old") == 1
    assert read == [(his, "old")]
    assert await his.often("過敏")
    assert not await others.often("過敏")
    await conversation_db.execute("UPDATE user_sessions SET session_scope_version = 0")
    read.clear()
    assert await opened("old", "b's") == 2
    assert len(read) == 2
    assert {*read} == {(his, "old"), (his_b, "b's")}
    assert await his_b.often("鯨魚")


async def test_the_index_is_not_complete_until_the_last_one_is_read(conversation_db):
    """讀完一段、下一段還沒開始的那一下也算還沒讀完：不然會跟他說「找過了，沒有」."""
    words = ("鯨魚", "企鵝", "海豹")
    for number, word in enumerate(words):
        await conversation_db.ui(f"old{number}", word, marker=0)
    index = recall_service._index_for(A, HUMAN.agent_id)
    await settle()
    assert index.complete
    assert await closed_talks.open_talks(HUMAN, {"old0", "old1", "old2"}) == 3
    seen = []
    while [t for t in asyncio.all_tasks() if t.get_name().startswith("recall")]:
        await asyncio.sleep(0)
        seen.append(index.complete)
    assert len(seen) > 1
    assert not any(seen[:-1])
    assert index.complete
    assert [len(await index.often(word)) for word in words] == [1, 1, 1]  # 每一段都讀了


async def test_with_recall_off_no_copy_of_his_words_is_kept(conversation_db, monkeypatch):
    await conversation_db.ui("old", "", marker=0, messages=allergic())
    await say(DINNER)
    monkeypatch.setattr(recall_service, "recall_enabled", lambda: False)
    assert await opened("old") == 1
    assert recall_service._indexes == {}
    success(await search(query="過敏"), 1)


# --- 哪些列得出來 ---


async def test_only_his_own_talks_with_his_souls(conversation_db):
    db = conversation_db
    await db.ui("mine", "私事", marker=0)
    await db.ui("no owner", "升級前的", marker=0, owner=None)
    await db.ui("others", "別人的", marker=0, owner="other-human")
    await db.ui("not my soul", "別人的靈魂", marker=0, identity=C)
    await db.ui("fine", "本來就想得起來", marker=1)
    await db.ui("empty", "", marker=0, messages=EMPTY)
    await db.ui("sns_abc", "外面的人", marker=0)
    await db.ui("touka.sns.v1.abc", "外面的人", marker=0)
    await db.ui("pulse_channel_default", "共用頻道", marker=0)
    await db.execute(
        "INSERT INTO user_sessions (id, title, messages, updatedAt, agent_id, owner_user_id, "
        "session_scope_version) SELECT 'model', title, messages, 1, 'claude-sonnet-4-6', "
        "owner_user_id, 0 FROM user_sessions WHERE id = 'mine'"
    )
    await db.execute(
        "INSERT INTO user_sessions (id, title, messages, updatedAt, agent_id, owner_user_id, "
        "session_scope_version, former_agent_id) SELECT 'released', title, messages, 1, NULL, "
        "owner_user_id, 0, 'ScopeA' FROM user_sessions WHERE id = 'mine'"
    )
    found = await closed_talks.closed_talks(HUMAN)
    assert (sorted(dict(found.ready)), found.left_out) == (["mine", "no owner"], 0)
    # 挑得到編號也打不開：伺服器自己再看一次
    everything = [row["id"] for row in await session_service.get_all_sessions()]
    assert await opened(*everything) == 2
    assert [sid for sid in everything if await marker(sid) == 2] == ["mine", "no owner"]


async def test_an_admin_sees_only_what_he_said(conversation_db):
    await conversation_db.ui("his", "私事", marker=0)
    await conversation_db.ui("admins", "管理員聊的", marker=0, owner=ADMIN.agent_id)
    await conversation_db.ui("no owner", "升級前的", marker=0, owner=None)
    model = AgentIdentity(agent_id="claude-sonnet-4-6")  # 不是靈魂；管理員用得了每一個代理人
    await conversation_db.ui("model", "一般模型", marker=0, identity=model, owner=ADMIN.agent_id)
    found = await closed_talks.closed_talks(ADMIN)
    # 這個靈魂是別人的：不知道誰聊的不給他，只說有一段
    assert ([*dict(found.ready)], found.left_out) == (["admins"], 1)
    assert await opened("his", "no owner", who=ADMIN) == 0


async def test_unknown_owner_on_a_shared_soul_stays_closed(conversation_db, scope_db):
    await conversation_db.ui("no owner", "可能是別人說的", marker=0, owner=None)
    await conversation_db.ui("mine", "私事", marker=0)
    scope_db.users[1].owned_agents.append(A.agent_id)
    assert await closed_talks.closed_talks(HUMAN) == ([("mine", A.agent_id)], 1)
    assert await opened("no owner") == 0


async def test_a_talk_missing_from_his_list_is_only_counted(conversation_db, scope_db, monkeypatch):
    """沒有主人、又綁著舊寫法（ToukaSoul 開頭）的：他的對話清單沒有它，畫面列不出名稱."""
    real = partial(type(resource_manager).is_owner, resource_manager)
    monkeypatch.setattr(resource_manager, "is_owner", real)
    monkeypatch.setattr(
        AuthService, "get_user_by_id", lambda _, who: next(u for u in scope_db.users if u.id == who)
    )
    legacy = AgentIdentity(agent_id=f"ToukaSoul{A.agent_id}")
    for sid, soul, owner in (
        ("listed", A, None), ("not listed", legacy, None), ("his", legacy, HUMAN.agent_id),
    ):
        await conversation_db.ui(sid, "升級前的", marker=0, identity=soul, owner=owner)
    found = await closed_talks.closed_talks(HUMAN)
    assert (sorted(dict(found.ready)), found.left_out) == (["his", "listed"], 1)
    assert (await closed_talks.closed_talks(ADMIN)).left_out == 2  # 有，但不知道是誰聊的


async def test_a_soul_is_looked_up_once(conversation_db, monkeypatch):
    """認一次靈魂要讀資料夾和設定（約 3 毫秒）：不能跟著對話的數目長."""
    for number in range(5):
        await conversation_db.ui(f"old{number}", "私事", marker=0)
    asked, identify = [], agent_service.identify_agent
    monkeypatch.setattr(
        agent_service, "identify_agent", lambda name: asked.append(name) or identify(name)
    )
    assert len(await ready()) == 5
    assert asked == [A.agent_id]


BROKEN_LINE = {"messages": {"u": {"id": "u", "role": "user", "content": "x", "parentId": "gone"}},
               "currentId": "u"}


@pytest.mark.parametrize("bad", [[{"role": "user", "content": "舊格式"}], BROKEN_LINE, {}])
async def test_an_unreadable_talk_would_break_every_search(conversation_db, bad):
    await conversation_db.ui("bad", "", marker=0, messages=bad)
    await conversation_db.ui("mine", "鯨魚", marker=0)
    assert (await closed_talks.closed_talks(HUMAN)).left_out == 1
    assert await opened("bad", "mine") == 1
    success(await search(query="鯨魚"), 1)
    await conversation_db.execute("UPDATE user_sessions SET session_scope_version = 2")
    success(await search(query="鯨魚"), 1)  # 存檔裡沒有這個字的，不用解開
    denied(await search(), "internal_error")  # 對照：放進去就全部查不了
    await conversation_db.execute("UPDATE user_sessions SET messages = NULL WHERE id = 'bad'")
    denied(await search(), "internal_error")  # 沒有存檔的不能當成沒有這一段
    success(await search(query="鯨魚"), 1)  # 給了詞的和其他壞掉的一樣：裡面沒有這個字


async def test_a_talk_with_a_wrong_home_mark_would_break_every_search(conversation_db):
    await conversation_db.ui("bad", "鯨魚", marker=0, home=B.agent_id)
    await conversation_db.ui("mine", "鯨魚", marker=0)
    assert (await closed_talks.closed_talks(HUMAN)).left_out == 1
    assert await opened("bad", "mine") == 1
    success(await search(query="鯨魚"), 1)
    await conversation_db.execute("UPDATE user_sessions SET session_scope_version = 2")
    denied(await search(query="鯨魚"))


async def test_a_home_marked_with_the_old_spelling_can_be_opened(conversation_db):
    await conversation_db.ui("home", "鯨魚", marker=0, home=f"ToukaSoul{A.agent_id}", is_home=True)
    assert await opened("home") == 1
    success(await search(query="鯨魚"), 1)


# --- 什麼時候要再按一次 ---


async def test_changing_souls_closes_it_and_changing_back_does_not_reopen(conversation_db):
    await conversation_db.ui("old", "", marker=0, messages=allergic())
    await opened("old")
    for soul in (B, A):
        saved = await ui_save("old", HUMAN, agent_id=soul)
        assert saved.persistence.status == "saved"
        assert await marker("old") == 0
        await settle()
        assert "過敏" not in await say(DINNER)
    assert await ready() == ["old"]


async def test_restore_and_same_name_rebuild_close_it(conversation_db):
    db = conversation_db
    for number, close in enumerate((
        lambda: session_service.invalidate_agent_sessions(A),
        session_service.invalidate_restored_sessions,
    )):
        await db.ui(f"old{number}", "", marker=0, messages=allergic())
        await opened(f"old{number}")
        assert await marker(f"old{number}") == 2
        await close()
        assert await marker(f"old{number}") == 0
    await opened("old0")
    await session_service.release_agent_sessions(A)
    assert (await marker("old0"), (await raw_row("old0"))["agent_id"]) == (0, None)
    assert await ready() == []  # 解除綁定的不屬於哪個靈魂


# --- 和別的事同時發生 ---


async def test_a_talk_moved_after_the_list_is_not_opened(conversation_db, monkeypatch):
    await conversation_db.ui("old", "", marker=0, messages=allergic())
    listed = await closed_talks.closed_talks(HUMAN)
    await ui_save("old", HUMAN, agent_id=B)

    async def stale(_human):
        return listed

    monkeypatch.setattr(closed_talks, "closed_talks", stale)
    assert await opened("old") == 0
    assert await marker("old") == 0
    await ui_save("old", HUMAN, agent_id=A)
    await conversation_db.execute("UPDATE user_sessions SET session_scope_version = 1")
    assert await opened("old") == 0  # 同一個編號刪掉重開的：來源可信，不能反而降級
    assert await marker("old") == 1


async def test_a_person_with_only_opened_talks_gets_an_index_at_start(conversation_db):
    await conversation_db.ui("old", "", marker=0, messages=allergic())
    assert await recall_talks.recent_pairs(8) == []
    await opened("old")
    ((soul, person),) = await recall_talks.recent_pairs(8)
    assert (soul.agent_id, person) == (A.agent_id, HUMAN.agent_id)


async def test_nothing_happens_during_a_restore(conversation_db, tmp_path, monkeypatch):
    await conversation_db.ui("old", "", marker=0, messages=allergic())
    mark = tmp_path / "restoring"
    monkeypatch.setattr(async_db, "get_restore_pending_path", lambda: mark)
    mark.write_text("x", encoding="utf-8")
    for work in (closed_talks.closed_talks(HUMAN), closed_talks.open_talks(HUMAN, {"old"})):
        with pytest.raises(ToukaException) as caught:
            await work
        assert caught.value.code is ErrorCode.SYSTEM_RESTORE_IN_PROGRESS
    assert await marker("old") == 0


async def test_a_restore_that_starts_after_the_list_opens_nothing(
    conversation_db, tmp_path, monkeypatch
):
    """不然會跟他說打開了，還原收尾又全部變回想不起來."""
    await conversation_db.ui("old", "", marker=0, messages=allergic())
    listed, mark = await closed_talks.closed_talks(HUMAN), tmp_path / "restoring"
    monkeypatch.setattr(async_db, "get_restore_pending_path", lambda: mark)

    async def then_a_restore(_human):
        mark.write_text("x", encoding="utf-8")
        return listed

    monkeypatch.setattr(closed_talks, "closed_talks", then_a_restore)
    with pytest.raises(ToukaException) as caught:
        await closed_talks.open_talks(HUMAN, {"old"})
    assert caught.value.code is ErrorCode.SYSTEM_RESTORE_IN_PROGRESS
    assert await marker("old") == 0


# --- 端點 ---


@pytest.fixture
def client(monkeypatch):
    def as_(who) -> httpx.AsyncClient:
        monkeypatch.setitem(app.dependency_overrides, get_verified_identity, lambda: who)
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    return as_


async def test_the_endpoints(conversation_db, client):
    await conversation_db.ui("old", "", marker=0, messages=allergic())
    await conversation_db.ui("bad", "", marker=0, messages={})
    async with client(HUMAN) as web:
        assert (await web.get("/v1/ui/closed-talks")).json() == {
            "session_ids": ["old"], "left_out": 1,
        }
        away = {"Origin": "https://evil.example"}
        body = {"session_ids": ["old"]}
        assert (await web.post("/v1/ui/closed-talks/open", json=body, headers=away)).is_error
        assert await marker("old") == 0
        assert (await web.post("/v1/ui/closed-talks/open", json={"session_ids": []})).is_error
        done = await web.post("/v1/ui/closed-talks/open", json=body)
        assert done.json() == {"opened": 1}
    await settle()
    assert ALLERGY in await say(DINNER)


PROXIED = ADMIN.model_copy(update={"is_human": False})  # 管理員用 X-Agent-ID 代打


@pytest.mark.parametrize("who", [None, A, DEBUG, PROXIED])
async def test_nobody_opens_it_for_him(conversation_db, client, who):
    await conversation_db.ui("old", "", marker=0, messages=allergic())
    async with client(who) as web:
        assert (await web.get("/v1/ui/closed-talks")).status_code in (401, 403)
        done = await web.post("/v1/ui/closed-talks/open", json={"session_ids": ["old"]})
        assert done.status_code in (401, 403)
    assert await marker("old") == 0


async def test_the_talk_from_august_in_a_real_turn(conversation_db, web, client):
    """驗收情境 15：設定頁按過那一次之後，真的聊天端點、真的管線裡想得起來."""
    await conversation_db.ui("august", "", marker=0, messages=allergic())
    await web.open("today")
    assert OPENED not in await web.ask("today", "晚餐想煮點海鮮")
    async with client(HUMAN) as page:
        listed = (await page.get("/v1/ui/closed-talks")).json()["session_ids"]
        assert listed == ["august"]
        assert (await page.post("/v1/ui/closed-talks/open", json={"session_ids": listed})).json()
    await settle()
    assert ALLERGY in await web.ask("today", DINNER)
