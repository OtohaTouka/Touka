"""往上滑看家對話剪掉的部分：``GET /ui/sessions/{id}/earlier-messages``（ADR-0302 修訂）.

誰看得到、一頁的內容與大小、讀不到時的錯誤、剛好在剪時的先後、不卡住主迴圈。全部沙盒：對話庫與
舊對話庫都在 tmp_path，剪裁與換家跑真的程式。
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import threading
import time
from functools import partial
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from memory_server.models.conversation_search import BRANCHES_SUFFIX, base_message_id
from memory_server.services import legacy_store
from memory_server.services.legacy_store import LegacyStore
from src.models.identity import AgentIdentity
from src.models.sliding_window import SlidingWindowConfig
from src.routers import earlier_messages as route
from src.routers.ui_sessions import router as sessions_router
from src.services import earlier_messages
from src.services import sliding_window_service as sliding
from src.services.identity_router import get_verified_identity
from src.services.sliding_window_service import SlidingWindowService
from src.utils import async_db
from src.utils.interjection_notes import annotate_node, without_notes

from tests.support.home_talk import HOME, HomeTalk, real_legacy_service
from tests.support.session_scope import ADMIN, DEBUG, HUMAN, A, B, C, seed
from tests.support.session_scope import scope_db as scope_db
from tests.support.whole_messages import whole_messages

pytestmark = pytest.mark.asyncio

STRANGER = AgentIdentity.for_role("stranger", "normal", is_human=True)
CO_OWNER = AgentIdentity.for_role(
    "co-owner", "normal", is_human=True, owned_agents=[A.agent_id]
)
OTHER_OWNER = AgentIdentity.for_role(
    "other-human", "normal", is_human=True, owned_agents=[C.agent_id]
)


@pytest.fixture
def legacy(tmp_path, monkeypatch, scope_db):
    directory = tmp_path / "legacy"
    directory.mkdir()
    return real_legacy_service(directory, monkeypatch)


@pytest.fixture
def talk(legacy) -> HomeTalk:
    return HomeTalk(legacy)


async def _publish(talk: HomeTalk, **changes: Any) -> None:
    """把這段對話現在的樣子存進對話庫."""
    values = {"is_home": True, "home_for_agent": A.agent_id, **changes}
    await seed(HOME, tree=talk.tree, **values)


@pytest.fixture
async def trimmed(talk) -> HomeTalk:
    """剪過一次的家：剪掉 n1～n6，留著 n7、n8."""
    talk.say(*(f"n{i}" for i in range(1, 9)))
    assert await talk.trim()
    await _publish(talk)
    return talk


def _client(identity: AgentIdentity | None, router: Any = None) -> AsyncClient:
    app = FastAPI()
    app.include_router(router or route.router, prefix="/v1")
    app.dependency_overrides[get_verified_identity] = lambda: identity
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _get(
    identity: AgentIdentity | None = HUMAN, session_id: str = HOME, **params: Any
) -> Any:
    async with _client(identity) as client:
        return await client.get(f"/v1/ui/sessions/{session_id}/earlier-messages", params=params)


def _ids(response: Any) -> list[str]:
    assert response.status_code == 200, response.text
    return [message["node"]["id"] for message in response.json()["messages"]]


# --- 一頁的內容 ---------------------------------------------------------------------------------


async def test_a_page_goes_from_old_to_new_and_ends_where_the_conversation_starts(trimmed):
    response = await _get(before="n7")
    assert _ids(response) == trimmed.cut == [f"n{i}" for i in range(1, 7)]
    assert response.json()["more"] is False
    assert response.headers.get("cache-control") == "no-store"
    first = response.json()["messages"][0]
    assert set(first) == {"node", "whole"}
    assert first["node"]["content"] == "question n1 from me"


async def test_older_pages_follow_without_a_gap(trimmed):
    seen: list[str] = []
    top, more = "n7", True
    while more:
        response = await _get(before=top, limit=4)
        page = _ids(response)
        assert 0 < len(page) <= 4
        assert not set(page) & set(seen)
        seen, top, more = [*page, *seen], page[0], response.json()["more"]
    assert seen == trimmed.cut
    after_the_end = await _get(before="n1")
    assert after_the_end.json() == {"messages": [], "more": False}


@pytest.mark.parametrize("before", [None, "n7", "never heard of it"])
async def test_a_top_message_that_was_not_trimmed_starts_from_the_newest(trimmed, before):
    """還在對話裡的、畫面還沒存的、沒給的：從剪掉的最新一則開始，寧可重複不可漏."""
    params = {} if before is None else {"before": before}
    assert _ids(await _get(limit=2, **params)) == ["n5", "n6"]


async def test_a_message_comes_back_with_everything_it_carried(talk):
    asked, reply = whole_messages()
    reply["childrenIds"] = []
    talk.tree = {"messages": {"ask": asked, "reply": reply}, "currentId": "reply"}
    talk.line = ["ask", "reply"]
    talk.say("n1", "n2")
    assert await talk.trim()
    await _publish(talk)
    response = await _get(before="n1")
    expected = [
        {key: value for key, value in node.items() if key not in {"parentId", "childrenIds"}}
        for node in (asked, reply)
    ]
    assert [message["node"] for message in response.json()["messages"]] == expected
    assert [message["whole"] for message in response.json()["messages"]] == [True, True]


async def test_what_was_not_taken_and_the_marks_of_the_archive_stay_out_of_the_page(talk):
    """剪的時候沒走的分支另外放；存檔自己用的記號不給瀏覽器."""
    talk.say("n1", "n2", "old3", "old4")
    talk.rewrite("old3", "n3")
    talk.say("n4", "n5", "n6")
    assert await talk.trim()
    assert talk.archived(HOME + BRANCHES_SUFFIX) == {"old3", "old4"}
    kept = talk.store.read_whole(talk.trunk(), 10_000)
    assert {row["metadata"]["archived_cut"] for row in kept} == {"trim"}  # 真的有記號可以拿掉
    await _publish(talk)
    response = await _get(before="n5")
    assert _ids(response) == talk.cut == ["n1", "n2", "n3", "n4"]
    for message in response.json()["messages"]:
        assert set(message["node"]) == {"id", "role", "content", "timestamp"}
        assert message["whole"] is True
    # 沒走的那則不是往上滑看得到的：拿它來問，當成不認得
    assert _ids(await _get(before="old4", limit=2)) == ["n3", "n4"]


async def test_an_interjection_kept_by_a_change_of_home_is_not_shown_twice(talk):
    """換家存的內容已經併過插話與記號；畫面會照欄位自己畫，所以內容要是原本的字."""
    asked, reply = whole_messages()
    empty = {**copy.deepcopy(reply), "id": "empty", "content": "", "parentId": "more"}
    more = {**copy.deepcopy(asked), "id": "more", "parentId": "reply"}
    nodes = {node["id"]: node for node in (asked, reply, more, empty)}
    talk.tree = {"messages": nodes, "currentId": "empty"}
    talk.line = list(nodes)
    texts = [node["content"] for node in nodes.values()]
    talk.say("n1", "n2")
    assert not await talk.trim(saved=False)
    await talk.hand_over()  # 內容不同，所以又存了一版：畫面拿到的是這一版
    assert await talk.trim()
    rows = {row["id"]: row["content"] for row in talk.store.read_whole(talk.trunk(), 10_000_000)}
    merged = {base_message_id(name) for name, text in rows.items() if "UNSEENWAIT" in text}
    assert {"reply", "empty"} <= merged
    await _publish(talk)
    messages = (await _get(before="n1")).json()["messages"]
    assert [message["node"]["content"] for message in messages] == texts
    assert messages[1]["node"]["interjections"] == reply["interjections"]
    assert all(message["whole"] for message in messages)


@pytest.mark.parametrize(
    "content", ["it is a cat", "", "〔本回合中使用者補充（第 1 步）：x〕\n\ny"]
)
@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"generationStopped": True},
        {"generationFailed": True, "deliveryFailed": True, "deliveryPlatform": "discord"},
        {"interjections": [{"text": "wait", "status": "delivered", "step": 1}]},
        {
            "generationStopped": True,
            "interjections": [{"text": "a\n\nb", "status": "delivered", "step": 2}],
        },
    ],
)
async def test_taking_the_notes_out_gives_the_text_back(content, fields):
    node = {"id": "r", "role": "assistant", "content": content, **fields}
    assert without_notes(annotate_node(node)) == node
    assert without_notes(node) == node  # 剪裁存的沒有併過：不動
    asked = {**node, "role": "user"}
    assert without_notes(asked) is asked


async def test_text_kept_by_an_older_version_says_so(talk):
    talk.say(*(f"n{i}" for i in range(1, 7)))
    assert await talk.trim(text_only=True)
    talk.say(*(f"n{i}" for i in range(7, 11)))
    assert await talk.trim()
    await _publish(talk)
    response = await _get(before="n9")
    assert _ids(response) == talk.cut == [f"n{i}" for i in range(1, 9)]
    assert [m["whole"] for m in response.json()["messages"]] == [False] * 4 + [True] * 4


async def test_a_message_changed_in_place_keeps_its_number(talk):
    talk.say(*(f"n{i}" for i in range(1, 7)))
    assert not await talk.trim(saved=False)
    talk.retouch("n2", "another text")
    assert await talk.trim()
    await _publish(talk)
    messages = (await _get()).json()["messages"]
    assert [(m["node"]["id"], m["node"]["content"]) for m in messages][1] == ("n2", "another text")
    assert "version_of" not in messages[1]["node"]
    assert _ids(await _get(before="n2")) == ["n1"]


async def test_a_time_kept_in_seconds_comes_back_in_milliseconds(trimmed):
    """很久以前寫進去的時間可能是秒（ADR-0258）."""
    with contextlib.closing(legacy_store.sqlite3.connect(trimmed.store.db_path)) as conn, conn:
        conn.execute("UPDATE messages SET timestamp = 1700000000 WHERE id = 'n1'")
    messages = (await _get()).json()["messages"]
    assert messages[0]["node"]["timestamp"] == 1_700_000_000_000
    assert messages[2]["node"]["timestamp"] == 1_778_601_600_000


# --- 一頁的大小 ---------------------------------------------------------------------------------


async def test_a_page_has_at_most_thirty_messages(talk):
    talk.say(*(f"n{i}" for i in range(1, 73)))
    assert await talk.trim()
    await _publish(talk)
    response = await _get()
    assert len(_ids(response)) == 30
    assert response.json()["more"] is True
    for limit in (0, 31, -1, "all"):
        refused = await _get(limit=limit)
        assert refused.status_code == 422, limit
        assert "VALIDATION_ERROR" in refused.text


async def test_big_messages_stop_the_page_early_but_never_empty_it(talk):
    """兩則 0.9 MB 放得下、第三則放不下；一則 3 MB 的自己一頁."""
    picture = {"type": "image", "url": "A" * 900_000}
    talk.say(*(f"n{i}" for i in range(1, 9)))
    for name in ("n1", "n3", "n4", "n5", "n6"):
        talk.tree["messages"][name]["attachment"] = dict(picture)
    talk.tree["messages"]["n2"]["attachment"] = {"type": "image", "url": "A" * 3_000_000}
    assert await talk.trim()
    await _publish(talk)
    pages, top = [], "n7"
    while (not pages or pages[-1][1]) and len(pages) < 6:
        response = await _get(before=top)
        pages.append((_ids(response), response.json()["more"]))
        top = pages[-1][0][0]
    assert pages == [(["n5", "n6"], True), (["n3", "n4"], True), (["n2"], True), (["n1"], False)]


# --- 誰看得到 -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "caller",
    [
        None,
        A,
        B,
        DEBUG,
        STRANGER,
        OTHER_OWNER,
        AgentIdentity.for_role(HUMAN.agent_id, "Owner"),
        AgentIdentity(agent_id=HUMAN.agent_id, is_human=False),
    ],
    ids=[
        "nobody", "soul of this home", "another soul", "debugger", "stranger",
        "owner of another soul", "soul with the owner's id", "agent with the owner's id",
    ],
)
async def test_nobody_else_reads_the_trimmed_part(trimmed, caller):
    response = await _get(caller)
    assert response.status_code == 403
    assert "question" not in response.text


@pytest.mark.parametrize("caller", [HUMAN, ADMIN, CO_OWNER], ids=lambda who: who.agent_id)
async def test_whoever_can_open_the_conversation_can_scroll_up(trimmed, caller):
    assert _ids(await _get(caller)) == trimmed.cut


@pytest.mark.parametrize("sid", [HOME, "without a soul", "of another soul", "nobody's", "missing"])
async def test_a_person_gets_the_same_answer_as_opening_it(trimmed, sid):
    """兩個端點的權限不可以各走各的."""
    await seed("without a soul", identity=None)
    await seed("of another soul", identity=C)
    assert await async_db.session_service.upsert_session(
        "nobody's", "t", {"messages": {}}, identity=A
    )
    for person in (HUMAN, ADMIN, CO_OWNER, STRANGER, OTHER_OWNER):
        async with _client(person, sessions_router) as client:
            opened = await client.get(f"/v1/ui/sessions/{sid}")
        scrolled = await _get(person, sid)
        assert scrolled.status_code == opened.status_code, (sid, person.agent_id)


async def test_only_this_conversation_and_this_soul(trimmed, legacy):
    """別段對話存在同一個舊對話庫裡的、別的靈魂存的同名對話，都不會混進來."""
    stray = [{"id": "x1", "role": "user", "content": "not yours"}]
    legacy.archive_payload(A, [{"id": "elsewhere", "messages": stray}], "f.json")
    response = await _get()
    assert _ids(response) == trimmed.cut
    assert "not yours" not in response.text


async def test_the_soul_is_the_one_the_trim_kept_it_for(trimmed, monkeypatch):
    """家用 ``home_for_agent``，舊家用綁的靈魂；舊前綴的寫法是同一個靈魂."""
    asked = []
    service = earlier_messages.get_manager().get_legacy_sync_service()
    real = service.get_store
    monkeypatch.setattr(
        service, "get_store", lambda soul: asked.append(soul.agent_id) or real(soul)
    )
    # 真的 ``get_identity`` 照給的編號組身分，不會去掉舊前綴（``scope_db`` 的會）
    monkeypatch.setattr(
        earlier_messages.identity_service,
        "get_identity",
        lambda name: AgentIdentity.for_role(name, "Owner"),
    )
    old_prefix = AgentIdentity.for_role(f"ToukaSoul{A.agent_id}", "Owner")
    for changes in (
        {"home_for_agent": A.agent_id, "identity": B},
        {"is_home": False, "home_for_agent": None, "identity": A},
        {"is_home": False, "home_for_agent": None, "identity": old_prefix},
        {"is_home": False, "home_for_agent": B.agent_id, "identity": A},
    ):
        session = {
            "id": HOME, "messages": trimmed.tree, "is_home": 1,
            **changes, "agent_id": changes["identity"].agent_id,
        }
        page = await earlier_messages.read_page(session, None, 30)
        assert [m.node["id"] for m in page.messages] == trimmed.cut
    assert asked == [A.agent_id] * 4


@pytest.mark.parametrize("bound", [None, "plain-model"])
async def test_a_conversation_without_a_soul_has_nothing_above(trimmed, bound):
    session = {"id": HOME, "messages": trimmed.tree, "is_home": 0, "agent_id": bound}
    page = await earlier_messages.read_page(session, None, 30)
    assert page.model_dump() == {"messages": [], "more": False}


async def test_a_conversation_that_is_not_kept_is_not_found(trimmed):
    """不存在的，和不存檔的無痕對話：和打開對話一樣是 404."""
    response = await _get(HUMAN, "incognito-1")
    assert response.status_code == 404
    assert "SESSION_NOT_FOUND" in response.text


# --- 讀不到 -------------------------------------------------------------------------------------


async def test_without_an_archive_there_is_nothing_and_no_file_appears(talk):
    talk.say("n1", "n2")
    await _publish(talk)
    response = await _get()
    assert response.json() == {"messages": [], "more": False}
    assert not talk.store._db_exists()


@pytest.fixture
def impatient(monkeypatch):
    """資料庫忙的時候不等 5 秒."""
    real = legacy_store.sqlite3
    monkeypatch.setattr(
        legacy_store,
        "sqlite3",
        SimpleNamespace(
            connect=partial(real.connect, timeout=0.05), Row=real.Row, Connection=real.Connection
        ),
    )
    return real


def _fails(response: Any) -> None:
    """可以再試的錯誤，不是空的一頁."""
    assert response.status_code == 500
    assert "SESSION_SAVE_FAILED" in response.text
    assert "messages" not in response.json()


async def test_a_busy_archive_is_an_error_not_an_empty_page(trimmed, impatient, caplog):
    held = impatient.connect(trimmed.store.db_path)
    try:
        held.execute("BEGIN EXCLUSIVE")
        _fails(await _get())
    finally:
        held.close()
    (logged,) = [record for record in caplog.records if "could not be read" in record.message]
    assert logged.levelname == "ERROR"
    assert logged.exc_info
    assert _ids(await _get()) == trimmed.cut


@pytest.mark.parametrize("damage", [b"", b"this is not a database" * 100])
async def test_a_broken_archive_is_an_error_not_an_empty_page(trimmed, tmp_path, damage):
    (tmp_path / "legacy" / "legacy_history.db").write_bytes(damage)
    _fails(await _get())


async def test_a_message_that_vanished_between_the_two_reads_is_an_error(trimmed, monkeypatch):
    links = LegacyStore.session_links
    monkeypatch.setattr(
        LegacyStore,
        "session_links",
        lambda self, *asked: [*links(self, *asked), ("gone", "n6", "assistant")],
    )
    _fails(await _get())


@pytest.mark.parametrize("table", ["user_sessions", "soul_prelude_segments", "system_settings"])
async def test_an_unreadable_conversation_prelude_or_start_is_an_error(trimmed, table):
    async with async_db.get_async_db() as db:
        await db.execute(f"DROP TABLE {table}")
        await db.commit()
    _fails(await _get())


@pytest.mark.parametrize("when", ["before", "while reading"])
async def test_a_restore_that_is_not_finished_is_an_error(trimmed, tmp_path, monkeypatch, when):
    marker = tmp_path / "restore-mark"
    monkeypatch.setattr(async_db, "get_restore_pending_path", lambda: marker)
    links = LegacyStore.session_links

    def restore_starts(self, *asked):
        marker.touch()
        return links(self, *asked)

    if when == "before":  # 換到一半的檔案不去讀，直接說還在還原
        marker.touch()
        (tmp_path / "legacy" / "legacy_history.db").write_bytes(b"half restored")
    else:
        monkeypatch.setattr(LegacyStore, "session_links", restore_starts)
    response = await _get()
    assert response.status_code == 409
    assert "SYSTEM_RESTORE_IN_PROGRESS" in response.text


# --- 剛好在剪、不卡住 ---------------------------------------------------------------------------


async def _really_trim() -> bool:
    """走真的剪裁：從對話庫讀、存進舊對話庫、再把剪好的存回去."""
    service = SlidingWindowService()
    config = SlidingWindowConfig(enabled=True, target_floor_pct=0, min_keep_pairs=1)
    service.load_config = lambda: config
    return await service._check_and_trim_inner(A, HOME)


async def test_a_trim_in_the_middle_repeats_at_most(trimmed, monkeypatch):
    """讀完對話存檔、還沒讀舊對話庫時剛好剪了一次：畫面上的加上這一頁，一則不少."""
    trimmed.say(*(f"n{i}" for i in range(9, 15)))
    await _publish(trimmed)
    on_screen = list(trimmed.line)
    monkeypatch.setattr(sliding, "get_home_window", lambda _model: 10)
    read = async_db.session_service.read_persistence_snapshot
    order: list[str] = []

    async def then_trim(session_id, identity):
        snapshot = await read(session_id, identity)
        if not order:
            order.append("conversation")
            assert await _really_trim()
        return snapshot

    links = LegacyStore.session_links
    monkeypatch.setattr(
        LegacyStore,
        "session_links",
        lambda self, *asked: order.append("archive") or links(self, *asked),
    )
    monkeypatch.setattr(async_db.session_service, "read_persistence_snapshot", then_trim)
    page = _ids(await _get(before=on_screen[0]))
    assert order == ["conversation", "archive"]
    assert [*page, *on_screen] == [f"n{i}" for i in range(1, 15)]
    # 換上剪好的對話之後再問：剪掉的都在
    assert _ids(await _get(before="n13")) == [f"n{i}" for i in range(1, 13)]


async def test_the_place_a_trim_recorded_decides_the_branch(talk, monkeypatch):
    """兩條都存過、切回較早的那條再剪：照剪裁寫進前情的那一筆接，不是照哪條後來才存."""

    async def note(*rows: tuple[str, str, str]) -> None:
        async with async_db.get_async_db() as db:
            await db.executemany(
                "INSERT INTO soul_prelude_segments (agent_id, kind, source_session, dedupe_key, "
                "content, created_at) VALUES ('any-soul', ?, ?, ?, 'x', 1)",
                rows,
            )
            await db.commit()

    await note(("home_trim", HOME, "n2"))  # 更早剪過一次
    talk.say(*(f"n{i}" for i in range(1, 9)))
    talk.rewrite("n3", "e3")
    talk.say(*(f"e{i}" for i in range(4, 9)))
    await talk.hand_over()
    talk.switch("n3")
    talk.say("n9", "n10")
    await _publish(talk)
    monkeypatch.setattr(sliding, "get_home_window", lambda _model: 10)
    assert await _really_trim()
    walked = [f"n{i}" for i in range(1, 9)]
    assert _ids(await _get()) == walked
    async with async_db.get_async_db() as db:
        # 之後被合併、還原備份後範圍版本變 0：照樣算
        await db.execute("UPDATE soul_prelude_segments SET scope_version = 0, merged_into = 9")
        await db.commit()
    # 別段對話的、別的種類的不算
    await note(("home_trim", "elsewhere", "e8"), ("home_retired", HOME, "e8"))
    assert _ids(await _get()) == walked


async def test_reading_does_not_hold_up_everything_else(trimmed, monkeypatch):
    links = LegacyStore.session_links
    threads: list[Any] = []

    def slow(self, *asked):
        threads.append(threading.current_thread())
        time.sleep(0.4)
        return links(self, *asked)

    monkeypatch.setattr(LegacyStore, "session_links", slow)
    reading = asyncio.create_task(_get())
    turns = 0
    while not reading.done():
        await asyncio.sleep(0.01)
        turns += 1
    assert _ids(reading.result()) == trimmed.cut
    assert threads != [threading.main_thread()]
    assert turns >= 10


@pytest.mark.parametrize("text_only", [False, True], ids=["whole", "text only"])
async def test_ten_thousand_messages_are_still_quick(talk, text_only):
    """一頁要在幾十毫秒內；上限放寬到機器很忙也過得了，擋的是「則數加倍、時間變四倍」."""
    steps = [{"name": "read", "result": "x" * 1_500}] * 4
    messages = [
        {
            "id": f"m{i}", "role": "assistant" if i % 2 else "user", "content": f"text {i} " * 20,
            **({} if text_only else {"steps": steps, "archived_whole": True}),
            **({"parentId": f"m{i - 1}"} if i and not text_only else {}),
        }
        for i in range(10_000)
    ]
    talk.import_messages(messages)
    session = {**talk.session(), "messages": {"messages": {}}}
    took = []
    for before in (None, "m5000", "m31"):
        started = time.perf_counter()
        page = await earlier_messages.read_page(session, before, 30)
        took.append(time.perf_counter() - started)
        assert len(page.messages) == 30
    assert min(took) < 0.5


async def test_nothing_is_written_anywhere(trimmed, tmp_path, monkeypatch):
    """只讀：舊對話庫用唯讀連線開；對話庫、舊對話庫一個位元組都不變."""
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    real, opened = legacy_store.sqlite3, []

    def connect(database, **options):
        opened.append((database.rpartition("?")[2], options))
        return real.connect(database, **options)

    monkeypatch.setattr(legacy_store, "sqlite3", SimpleNamespace(connect=connect, Row=real.Row))
    assert _ids(await _get()) == trimmed.cut
    assert opened == [("mode=ro", {"uri": True})] * 2
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == before
    session = await async_db.session_service.get_session_by_id(HOME)
    assert "question n1" not in json.dumps(session["messages"])
