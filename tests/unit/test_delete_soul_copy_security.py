"""刪對話時，靈魂那裡的第二份（ADR-0390）：先問有沒有，主人選了才連它一起刪.

經 HTTP 打 router；對話資料庫、每個靈魂的舊對話庫都是沙盒裡真的 SQLite，切分與換家跑真的程式，
只有摘要員是假的。最重要的兩件事：沒選「連靈魂那份也刪」就一則都不少；沒刪成時對話還在。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
import threading
import time
from functools import partial
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from memory_server.services import legacy_store
from memory_server.services.legacy_store import LegacyStore
from src.models.identity import AgentIdentity
from src.models.session_persistence import SessionChanges
from src.models.sliding_window import SlidingWindowConfig
from src.models.user import User
from src.routers import heartbeat as hb
from src.routers import ui_sessions
from src.services import home_handover, session_split, soul_copies, soul_prelude_merge
from src.services.after_turn import after_turn
from src.services.agent_service import agent_service
from src.services.autonomy import autonomy_service
from src.services.identity_router import get_verified_identity
from src.services.resource_manager import resource_manager
from src.services.soul_prelude_service import prelude_agent, retired_note
from src.services.stream_buffer_service import stream_buffer_service
from src.utils import async_db, soul_prelude_db
from src.utils.soul_prelude_db import (
    PreludeSegment,
    insert_segment,
    list_agent_segments,
    list_live_segments,
    merge_segments,
    was_invalidated,
)
from src.utils.turn_checkpoints_db import all_checkpoints

from tests.support.conversation_search import conversation_db as conversation_db
from tests.support.conversation_search import search
from tests.support.links import make_dir_link
from tests.support.recall import sent
from tests.support.session_scope import ADMIN, HUMAN, A, B, C, passport, raw_row, seed
from tests.support.session_scope import scope_db as scope_db
from tests.unit.test_heartbeat_session_scope_security import awaken, pulse_dependencies, text_body
from tests.unit.test_heartbeat_session_scope_security import heartbeat_gates as heartbeat_gates

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator
    from pathlib import Path

    from tests.support.conversation_search import ConversationDB

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("conversation_db", "souls")]

service = async_db.session_service
sqlite3 = legacy_store.sqlite3  # 只讀寫 tmp_path 的舊對話庫（同 test_legacy_archive）
MODEL = AgentIdentity(agent_id="plain-model")
CO_OWNER = AgentIdentity.for_role("other-human", "normal", is_human=True, owned_agents=[A.agent_id])
DEBUGGER = AgentIdentity.for_role("DebugAgent", "Debugger")
NOTHING = {
    "kind": "none", "messages": 0, "may_delete": False, "merged": False,
    "others_wrote": False, "import_file": False,
}  # fmt: skip
UNKNOWN = {**NOTHING, "kind": "unknown"}
LEFT_BEHIND = {**NOTHING, "kind": "left_behind"}
SPLIT = {**NOTHING, "kind": "split", "may_delete": True}
NEVER_HOME = ("home_retired", "home_trim", "legacy_summary")


@pytest.fixture
def souls(
    conversation_db: ConversationDB, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """三個靈魂的資料夾；一般模型沒有資料夾、也沒有登記過（照真的程式認）."""
    for soul in (A, B, C):
        (tmp_path / "soul" / soul.agent_id).mkdir(parents=True)
    real = type(agent_service).identify_agent.__get__(agent_service)
    known = {soul.agent_id for soul in (A, B, C)}
    monkeypatch.setattr(
        agent_service,
        "identify_agent",
        lambda name: passport(name) if name.removeprefix("ToukaSoul") in known else real(name),
    )
    return tmp_path / "soul"


@pytest.fixture(autouse=True)
def _one_round_and_a_fake_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    async def summary(*_args: Any, **_kwargs: Any) -> str:
        return "what the old home was about"

    monkeypatch.setattr(session_split, "KEEP_ROUNDS", 1)
    monkeypatch.setattr(home_handover, "summarize_dialogue", summary)
    # 記在模組裡、照紀錄編號算的失敗次數：別的測試留下的不能算到這裡
    monkeypatch.setattr(home_handover, "_retired_failures", {})
    monkeypatch.setattr(home_handover, "_retried_failed", set())


async def _call(method: str, path: str, who: AgentIdentity, **more: Any) -> tuple[int, Any]:
    app = FastAPI()
    app.include_router(ui_sessions.router, prefix="/v1")
    app.dependency_overrides[get_verified_identity] = lambda: who
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.request(method, f"/v1/ui/sessions/{path}", **more)
    body = response.json()
    return response.status_code, body if response.status_code == 200 else body["detail"]["code"]


async def ask(sid: str = "chat", who: AgentIdentity = HUMAN) -> Any:
    """按「刪除對話」時網頁問的那一次：（狀態, 內容）裡的內容."""
    status, body = await _call("GET", f"{sid}/soul-copy", who)
    assert status == 200, body
    return body


async def delete(
    sid: str = "chat", *, too: bool | None = None, who: AgentIdentity = HUMAN
) -> tuple[int, Any]:
    """真的刪；``too`` 沒給就是舊頁面送的那種."""
    revision = (await service.read_persistence_snapshot(sid, who)).revision
    params = {} if too is None else {"with_soul_copy": json.dumps(too)}
    status, body = await _call("DELETE", sid, who, params=params, headers={"If-Match": revision})
    return status, body["status"] if status == 200 else body


DELETED = (200, "success")


def rows(data: Path, soul: AgentIdentity = A) -> list[tuple[str, str]]:
    """舊對話庫裡的每一列：（所屬對話, 編號）；沒有檔就是空的."""
    path = data / "legacy" / soul.agent_id / "legacy_history.db"
    if not path.exists():
        return []
    with contextlib.closing(sqlite3.connect(path)) as conn:
        return conn.execute("SELECT session_id, id FROM messages ORDER BY rowid").fetchall()


def titles(data: Path, soul: AgentIdentity = A) -> list[str]:
    path = data / "legacy" / soul.agent_id / "legacy_history.db"
    with contextlib.closing(sqlite3.connect(path)) as conn:
        return [row[0] for row in conn.execute("SELECT id FROM sessions ORDER BY id")]


def renamed(monkeypatch: pytest.MonkeyPatch, souls: Path, name: str = A.agent_id) -> None:
    """資料夾改了名的靈魂：舊名字只剩登記簿上的一筆."""
    (souls / name).rename(souls / "NewName")
    known, gone = agent_service.identify_agent, {**passport(name), "is_toukasoul": False}
    monkeypatch.setattr(
        agent_service, "identify_agent", lambda one: gone if one == name else known(one)
    )


def store_of(data: Path, soul: AgentIdentity = A) -> LegacyStore:
    folder = data / "legacy" / soul.agent_id
    folder.mkdir(parents=True, exist_ok=True)
    return LegacyStore(str(folder / "legacy_history.db"))


def keep(data: Path, *ids: str, sid: str = "chat", soul: AgentIdentity = A) -> None:
    """這個舊對話庫裡放幾則."""
    store_of(data, soul).archive(
        soul,
        [{"id": sid, "filename": "f", "title": "T", "created_at": 1, "updated_at": 1}],
        [{"id": key, "session_id": sid, "role": "user", "content": key} for key in ids],
    )


def branched(rounds: int) -> dict[str, Any]:
    """``rounds`` 輪；第一輪的回覆另外有一個沒走的版本."""
    nodes: dict[str, Any] = {}
    last = None
    for index in range(rounds):
        for role in ("user", "assistant"):
            key = f"{role[0]}{index}"
            nodes[key] = {"id": key, "role": role, "content": f"said {key}", "parentId": last}
            last = key
    nodes["other"] = {"id": "other", "role": "assistant", "content": "not taken", "parentId": "u0"}
    return {"messages": nodes, "currentId": last}


async def split_chat(sid: str = "chat", rounds: int = 3, who: AgentIdentity = HUMAN) -> None:
    """一段切分過的對話：前幾輪在靈魂的舊對話庫，留最後一輪."""
    await seed(sid, A, branched(rounds))
    assert (await session_split.split_session(who, sid, 0)).status == "split"


async def old_home(sid: str = "chat") -> None:
    """真的當過家、交接也做完了的對話."""
    await seed(sid, A, branched(2))
    assert await service.set_home(sid, A, True)
    await service.check_old_home(sid, mark_started=True, requester=None)
    assert await service.set_home(sid, A, False)
    await home_handover.maintain(A)
    assert not await service.old_home_blocks_delete(sid)


async def summary_row(kind: str, sid: str = "chat", key: str = "k", soul: AgentIdentity = A) -> int:
    """直接寫一段前情，回它的編號."""
    written = PreludeSegment(prelude_agent(soul), kind, sid, key, f"about {kind}", 1)
    assert await insert_segment(written)
    return max(one["id"] for one in await list_agent_segments(soul))


async def merge(*ids: int, soul: AgentIdentity = A, text: str = "mixed") -> int:
    """把這幾段併成一段，回它的編號."""
    agent = prelude_agent(soul)
    assert await merge_segments(agent, ids, PreludeSegment(agent, "merged", "", text, text, 2))
    return max(one["id"] for one in await list_agent_segments(soul))


async def carried(soul: AgentIdentity = A) -> list[tuple[str, str]]:
    """每一輪都會帶著的前情：（從哪段來, 內容）."""
    return [(one.source_session, one.content) for one in await list_live_segments(soul.agent_id)]


# ── 有沒有第二份 ───────────────────────────────────────────────────────────────


async def test_an_ordinary_talk_has_no_second_copy(tmp_path: Path) -> None:
    await seed()
    assert await ask() == NOTHING
    assert not (tmp_path / "legacy").exists()  # 只問，不建檔
    assert await delete() == DELETED
    assert not (tmp_path / "legacy").exists()


async def test_a_talk_that_is_not_there_has_none() -> None:
    assert await ask("never-saved") == NOTHING


async def test_someone_elses_copy_is_not_this_one(tmp_path: Path) -> None:
    await seed()
    keep(tmp_path, "x", sid="another")
    keep(tmp_path, "y", sid="chat2")
    assert await ask() == NOTHING


async def test_a_split_talk_says_about_how_many(tmp_path: Path) -> None:
    await split_chat(rounds=4)
    in_main = [key for sid, key in rows(tmp_path) if sid == "chat"]
    assert ("chat~branches", "other") in rows(tmp_path)
    assert await ask() == {**SPLIT, "messages": len(in_main)}


async def test_another_version_of_a_message_is_not_another_message(tmp_path: Path) -> None:
    await seed()
    keep(tmp_path, "m1", "m2")
    changed = {"id": "m1", "session_id": "chat", "role": "user", "content": "edited later"}
    about = {"id": "chat", "filename": "f", "title": "T", "created_at": 1, "updated_at": 1}
    store_of(tmp_path).archive(A, [about], [changed])
    assert len(rows(tmp_path)) == 3
    assert (await ask())["messages"] == 2


async def test_only_versions_not_taken_were_moved(tmp_path: Path) -> None:
    """只有一輪、放不下時只搬沒走的版本：不能說搬了 0 則."""
    await seed()
    keep(tmp_path, "b1", "b2", "b3", sid="chat~branches")
    assert await ask() == {**SPLIT, "messages": 3}


async def test_an_old_home_says_so(tmp_path: Path) -> None:
    await old_home()
    assert {key for _sid, key in rows(tmp_path)} == {"u0", "a0", "u1", "a1", "other"}
    assert ("chat", "what the old home was about") in await carried()
    found = await ask()
    assert (found["kind"], found["may_delete"], found["merged"]) == ("home", True, False)


@pytest.mark.parametrize("kind", NEVER_HOME)
async def test_a_summary_alone_is_a_second_copy(kind: str) -> None:
    await seed()
    await summary_row(kind)
    assert (await ask())["kind"] == "home"


async def test_an_old_home_without_a_summary_does_not_claim_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """前情摘要寫不出來時只留一行註記：不能說它每次說話都帶著摘要."""

    async def nothing(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(home_handover, "summarize_dialogue", nothing)
    monkeypatch.setattr(home_handover, "has_dialogue", lambda _nodes: False)
    await old_home()
    assert ("chat", retired_note()) in await carried()
    assert await ask() == {**SPLIT, "messages": len(rows(tmp_path))}
    assert await delete(too=True) == DELETED
    assert ("chat", retired_note()) not in await carried()


async def test_a_report_to_the_home_alone_is_not_one() -> None:
    """子對話回報本來就跟著對話失效（ADR-0307），不用問."""
    await seed()
    await summary_row("child_report")
    await summary_row("home_retired", sid="another")
    assert await ask() == NOTHING


@pytest.mark.parametrize("kind", [*NEVER_HOME, "child_report"])
async def test_it_says_when_part_of_the_summary_was_merged(tmp_path: Path, kind: str) -> None:
    await seed()
    keep(tmp_path, "m1")
    mine = await summary_row(kind)
    assert (await ask())["merged"] is False
    await merge(mine, await summary_row(kind, sid="another"))
    assert (await ask())["merged"] is True


async def test_it_says_when_someone_else_wrote_in_it(
    conversation_db: ConversationDB, tmp_path: Path
) -> None:
    await seed()
    keep(tmp_path, "m1")
    await conversation_db.execute(*sent("chat", "m1", HUMAN.agent_id, "mine"))
    assert (await ask())["others_wrote"] is False
    await conversation_db.execute(*sent("chat", "m2", "other-human", "theirs"))
    assert (await ask())["others_wrote"] is True


async def test_a_social_channel_always_has_other_people(tmp_path: Path) -> None:
    sid = await service.open_channel_session("sns", A, "discord", "42", title="Discord")
    keep(tmp_path, "m1", sid=sid)
    assert (await ask(sid, ADMIN))["others_wrote"] is True


async def test_a_retired_social_channel_too(
    conversation_db: ConversationDB, tmp_path: Path
) -> None:
    await conversation_db.ui("sns_discord_42", "old")
    keep(tmp_path, "m1", sid="sns_discord_42")
    assert (await ask("sns_discord_42", ADMIN))["others_wrote"] is True


@pytest.mark.parametrize(("role", "others"), [("user", True), ("assistant", False)])
async def test_a_home_that_answered_people_outside_says_so(
    tmp_path: Path, role: str, others: bool
) -> None:
    """社群的訊息可以直接寫進家：沒有送出紀錄，開頭有記號."""
    await seed()
    keep(tmp_path, "m1")
    from_outside = {"id": "m2", "session_id": "chat~branches", "role": role,
                    "content": "【SNS 外部訊息】\nbob: hello"}  # fmt: skip
    about = {"id": "chat~branches", "filename": "f", "title": "T", "created_at": 1, "updated_at": 1}
    store_of(tmp_path).archive(A, [about], [from_outside])
    assert (await ask())["others_wrote"] is others


async def test_it_says_when_the_file_it_came_from_is_still_there(
    conversation_db: ConversationDB, tmp_path: Path
) -> None:
    await seed()
    conversation_db.legacy("imported", sid="chat")  # 來源檔名是 archive.json
    assert (await ask())["import_file"] is False
    (tmp_path / "legacy" / A.agent_id / "archive.json").write_text("[]", encoding="utf-8")
    assert (await ask())["import_file"] is True


# ── 選了哪一個就做哪一個 ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("too", [None, False])
async def test_deleting_only_mine_leaves_every_bit_of_the_souls(
    tmp_path: Path, too: bool | None
) -> None:
    await old_home()
    await split_chat("other-chat")
    before, summaries = rows(tmp_path), await list_agent_segments(A)
    assert before
    for sid in ("chat", "other-chat"):
        assert await delete(sid, too=too) == DELETED
        assert await raw_row(sid) is None
    assert rows(tmp_path) == before
    assert await list_agent_segments(A) == summaries
    assert "said u0" in await search(query="said u0")


async def test_deleting_the_souls_too_leaves_nothing_to_find(tmp_path: Path) -> None:
    await split_chat()
    await split_chat("kept")
    others = [row for row in rows(tmp_path) if row[0].startswith("kept")]
    assert "said u0" in await search(query="said u0")
    assert len(rows(tmp_path)) > len(others)
    assert await delete(too=True) == DELETED
    assert await raw_row() is None
    assert rows(tmp_path) == others
    assert titles(tmp_path) == ["kept", "kept~branches"]
    assert "chat" not in {sid for sid, _key in rows(tmp_path)}


async def test_talks_with_a_similar_name_lose_nothing(tmp_path: Path) -> None:
    await split_chat()
    near = ["chat2", "chat-2", "CHAT", "cha", "chat~branches2", "chat%", "c_at"]
    for sid in near:
        keep(tmp_path, f"{sid}-m", sid=sid)
        keep(tmp_path, f"{sid}-b", sid=f"{sid}~branches")
        await summary_row("home_trim", sid=sid)
    before = await carried()
    assert await delete(too=True) == DELETED
    assert len(rows(tmp_path)) == 2 * len(near)
    assert len(titles(tmp_path)) == 2 * len(near)
    assert await carried() == before


async def test_the_branches_of_a_talk_are_not_a_talk(tmp_path: Path) -> None:
    """有人存一段叫「別段編號~branches」的對話：那是別段沒走的分支，不能經這裡看到或刪掉."""
    await split_chat()
    before = rows(tmp_path)
    assert ("chat~branches", "other") in before
    await seed("chat~branches", MODEL)
    keep(tmp_path, "x", sid="chat~branches", soul=MODEL)
    assert await ask("chat~branches") == NOTHING
    assert await delete("chat~branches", too=True) == DELETED
    assert rows(tmp_path) == before
    assert rows(tmp_path, MODEL) == [("chat~branches", "x")]


async def test_deleting_an_old_home_stops_the_summary_it_carried(tmp_path: Path) -> None:
    await old_home()
    await summary_row("home_retired", sid="before")
    assert await delete(too=True) == DELETED
    assert rows(tmp_path) == []
    left = await carried()
    assert ("before", "about home_retired") in left
    assert "what the old home was about" not in json.dumps(left)
    # 個人資料匯出連失效的也列：內容要清掉
    assert "what the old home was about" not in json.dumps(await list_agent_segments(A))


@pytest.mark.parametrize("kind", NEVER_HOME)
async def test_a_summary_that_was_dropped_cannot_be_carried_over_again(kind: str) -> None:
    await seed()
    await summary_row(kind, key="same")
    assert await delete(too=True) == DELETED
    assert await carried() == []
    assert await was_invalidated(prelude_agent(A), kind, "chat", "same")


@pytest.mark.parametrize("kind", [*NEVER_HOME, "child_report"])
async def test_what_was_merged_only_from_it_goes_too(kind: str) -> None:
    """併過的那一段，來源全部是這段對話：拆不拆得出來都是它的，不能留著每一輪照帶."""
    await seed()
    await summary_row("home_trim", key="first")
    whole = await merge(
        await summary_row(kind, key="a"),
        await summary_row("home_trim", key="b"),
        await summary_row("handover", key="moved"),  # 換家標記只有編號與時間
        text="SECRET of chat",
    )
    await merge(whole, await summary_row("home_retired", key="c"), text="SECRET of chat again")
    assert (await ask())["merged"] is False
    assert await delete(too=True) == DELETED
    assert await carried() == []
    assert {one["kind"] for one in await list_agent_segments(A) if one["content"]} == {"handover"}


async def test_what_was_merged_with_others_stays_and_it_says_so() -> None:
    await seed()
    inner = await merge(
        await summary_row("home_trim", key="a"), await summary_row("home_trim", sid="b"), text="in"
    )
    await merge(inner, await summary_row("home_trim", key="c"), text="mixed deep down")
    assert (await ask())["merged"] is True
    assert await delete(too=True) == DELETED
    assert await carried() == [("", "mixed deep down")]


async def test_merged_talks_that_were_all_deleted_do_not_stay() -> None:
    """兩段以前的家併在一起：先刪的那段刪完還看得到，第二段也刪掉就都沒了."""
    for sid in ("chat", "older"):
        await seed(sid)
    await merge(await summary_row("home_trim"), await summary_row("home_trim", sid="older"))
    assert await delete("older", too=True) == DELETED
    assert await carried() == [("", "mixed")]
    assert (await ask())["merged"] is False
    assert await delete(too=True) == DELETED
    assert await carried() == []


async def test_a_real_merge_of_one_long_lived_home_goes(monkeypatch: pytest.MonkeyPatch) -> None:
    """真的合併程式併出來的（只有摘要員是假的）."""

    async def summary(*_args: Any, **_kwargs: Any) -> str:
        return "SECRET of chat, merged"

    monkeypatch.setattr(soul_prelude_merge, "summarize_entries", summary)
    monkeypatch.setattr(soul_prelude_merge, "_RETRY_AFTER", {})
    await seed()
    agent = prelude_agent(A)
    for index in range(8):
        text = f"part {index}: " + "words about the trip " * 40
        part = PreludeSegment(agent, "home_trim", "chat", f"{index}", text, index)
        assert await insert_segment(part)
    assert await soul_prelude_merge.merge_if_needed(A, SlidingWindowConfig(prelude_max_tokens=800))
    assert "SECRET of chat, merged" in [text for _sid, text in await carried()]
    assert (await ask())["merged"] is False
    assert await delete(too=True) == DELETED
    assert await carried() == []


async def test_a_merge_that_was_under_way_does_not_bring_it_back() -> None:
    await seed()
    mine, other = await summary_row("home_trim"), await summary_row("home_trim", sid="another")
    assert await delete(too=True) == DELETED
    agent = prelude_agent(A)
    late = PreludeSegment(agent, "merged", "", "m", "mixed", 2)
    assert not await merge_segments(agent, [mine, other], late)
    assert await carried() == [("another", "about home_trim")]


async def test_a_talk_that_changed_souls_is_dropped_from_every_one(tmp_path: Path) -> None:
    await seed()
    keep(tmp_path, "m1", soul=A)
    keep(tmp_path, "m2", "m3", soul=B)
    assert (await ask())["messages"] == 3
    assert await delete(too=True) == DELETED
    assert (rows(tmp_path, A), rows(tmp_path, B)) == ([], [])


async def test_nothing_there_is_the_same_as_an_ordinary_delete(tmp_path: Path) -> None:
    await seed()
    assert await delete(too=True) == DELETED
    assert not (tmp_path / "legacy").exists()


async def test_a_channel_made_again_starts_from_nothing(
    tmp_path: Path, heartbeat_gates: Any
) -> None:
    """頻道的編號固定：靈魂那份先刪掉，重建的就從頭算，新搬走的往上滑看得到（ADR-0385）."""
    sid = (await awaken(A))[0]["session_id"]
    for index in range(4):
        await service.append_message_to_session(sid, "user", f"q{index}", identity=A)
        await service.append_message_to_session(sid, "assistant", f"r{index}", identity=A)
    assert (await session_split.split_session(HUMAN, sid, 0)).status == "split"
    alone = AgentIdentity.for_role(HUMAN.agent_id, "normal", is_human=True, owned_agents=["ScopeA"])
    assert await delete(sid, too=True, who=alone) == DELETED
    assert rows(tmp_path) == []
    assert (await awaken(A))[0]["session_id"] == sid
    async with async_db.get_async_db() as db:
        assert await async_db.archive_start(db, sid) == 0


async def saved_checkpoints() -> list[Any]:
    async with async_db.get_async_db() as db:
        return await all_checkpoints(db)


@pytest.mark.parametrize("too", [None, True])
async def test_a_heartbeat_half_way_through_does_not_bring_it_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, heartbeat_gates: Any, too: bool | None
) -> None:
    """心跳第二個脈衝寫到一半時刪掉對話：剩下的不跑，寫的那段、靈魂那份、回報都不會再出現（ADR-0393）."""
    await split_chat()
    kept = rows(tmp_path)
    assert kept
    pulses: list[int] = []

    async def body() -> AsyncIterator[str]:
        async for frame in text_body():
            yield frame
        pulses.append(len(pulses) + 1)
        if len(pulses) == 2:
            assert await delete(too=too) == DELETED

    pulse_dependencies(monkeypatch, body)
    monkeypatch.setattr(hb, "asyncio", SimpleNamespace(sleep=AsyncMock()))  # 脈衝之間的 3 秒
    result, tasks = await awaken(A, session_id="chat", pulse_count=3)
    assert result["status"] == "accepted"
    await tasks()
    await home_handover.maintain(A)
    assert pulses == [1, 2] and await raw_row() is None
    assert rows(tmp_path) == ([] if too else kept)
    assert await carried() == [] and await saved_checkpoints() == []


@pytest.mark.parametrize("too", [None, True])
async def test_a_heartbeat_that_waits_goes_with_the_talk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, heartbeat_gates: Any, too: bool | None
) -> None:
    """在等的那一次跟著對話一起丟掉：那一輪結束時不會開跑、也不把對話建回來（ADR-0393）."""
    await split_chat()
    dispatch = pulse_dependencies(monkeypatch, text_body)
    after_turn.bind(partial(home_handover.conversation_busy, incognito=False))
    with stream_buffer_service.pending_request("chat", HUMAN):
        result, tasks = await awaken(A, session_id="chat")
        await tasks()
        assert result["status"] == "deferred" and after_turn.counts() == 1
        assert await delete(too=too) == DELETED
        assert after_turn.counts() == 0
    await asyncio.sleep(0.05)
    after_turn.reload_all()
    assert dispatch.await_count == 0 and await raw_row() is None
    assert (rows(tmp_path) == []) is bool(too)


@pytest.mark.parametrize("too", [None, True])
async def test_what_was_left_unfinished_goes_with_the_talk(
    monkeypatch: pytest.MonkeyPatch, too: bool | None
) -> None:
    """「上次沒做完的事」不再列刪掉的那段；沒刪成、別段的都留著."""
    await split_chat()
    left = [{"session_id": sid, "agent": A.agent_id, "total": 3} for sid in ("chat", "other")]
    monkeypatch.setattr(autonomy_service, "_interrupted_runs", list(left))
    params = {} if too is None else {"with_soul_copy": "true"}
    stale = await _call("DELETE", "chat", HUMAN, params=params, headers={"If-Match": "old"})
    assert stale == (500, "SESSION_SAVE_FAILED")
    assert autonomy_service.get_interrupted_runs() == left
    assert await delete(too=too) == DELETED
    assert autonomy_service.get_interrupted_runs() == left[1:]


# ── 一般模型的那份：沒有靈魂會查，直接一起刪 ────────────────────────────────────────


@pytest.mark.parametrize("too", [None, True])
async def test_a_plain_models_copy_goes_without_asking(tmp_path: Path, too: bool | None) -> None:
    await seed("chat", MODEL)
    keep(tmp_path, "m1", "m2", soul=MODEL)
    keep(tmp_path, "m3", sid="another", soul=MODEL)
    assert await ask() == NOTHING
    assert await delete(too=too) == DELETED
    assert rows(tmp_path, MODEL) == [("another", "m3")]


@pytest.mark.parametrize("too", [None, True])
async def test_only_the_model_it_uses_now(tmp_path: Path, too: bool | None) -> None:
    """不是現在這個模型的，認不出是模型還是自己複製的備份：不動，和以前一樣."""
    await seed()
    keep(tmp_path, "m1", soul=MODEL)
    keep(tmp_path, "m2", soul=A)
    assert await ask() == {**SPLIT, "messages": 1}
    assert await delete(too=too) == DELETED
    assert rows(tmp_path, MODEL) == [("chat", "m1")]


@pytest.mark.parametrize("name", ["ScopeA - backup", "ScopeA.bak", "備份 2026-12", "ToukaSoulGone"])
@pytest.mark.parametrize("too", [None, True])
async def test_a_backup_made_by_hand_is_never_touched(
    tmp_path: Path, name: str, too: bool | None
) -> None:
    await split_chat()
    shutil.copytree(tmp_path / "legacy" / A.agent_id, tmp_path / "legacy" / name)
    aside = AgentIdentity(agent_id=name)
    before, found = rows(tmp_path, aside), await ask()
    assert before
    assert found["messages"] == len({key for sid, key in before if sid == "chat"})
    assert await delete(too=too) == DELETED
    assert rows(tmp_path, aside) == before
    assert bool(rows(tmp_path)) is not bool(too)


async def test_a_broken_backup_made_by_hand_does_not_matter(tmp_path: Path) -> None:
    await split_chat()
    aside = tmp_path / "legacy" / "ScopeA - backup"
    aside.mkdir()
    (aside / "legacy_history.db").write_bytes(b"not a database" * 90)
    assert (await ask())["kind"] == "split"
    assert await delete(too=True) == DELETED


@pytest.mark.parametrize("registered", [True, False])
async def test_a_soul_whose_folder_was_renamed_is_asked_about(
    tmp_path: Path, souls: Path, monkeypatch: pytest.MonkeyPatch, registered: bool
) -> None:
    """靈魂資料夾改了名、搬開了：登記過的、或有人擁有的名字不是模型，不能默默刪掉."""
    await split_chat()
    before = rows(tmp_path)
    renamed(monkeypatch, souls)
    if not registered:
        monkeypatch.setattr(agent_service, "identify_agent", lambda _name: None)
    assert (await ask())["kind"] == "split"
    assert await delete() == DELETED
    assert rows(tmp_path) == before


async def test_a_soul_whose_folder_is_a_link_is_a_soul(
    tmp_path: Path, souls: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """靈魂資料夾放在別處、這裡是連結（也沒登記、沒人擁有）：連結在就算，不能當成模型的."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    make_dir_link(souls / MODEL.agent_id, elsewhere)
    monkeypatch.setattr(agent_service, "identify_agent", lambda _name: None)
    await seed("chat", MODEL)
    keep(tmp_path, "m1", soul=MODEL)
    assert (await ask())["kind"] == "split"
    assert await delete() == DELETED
    assert rows(tmp_path, MODEL) == [("chat", "m1")]


async def test_a_custom_model_is_a_model_even_though_someone_owns_it(
    tmp_path: Path, scope_db: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    scope_db.users[0].owned_agents.append(MODEL.agent_id)
    known = agent_service.identify_agent
    custom = {**passport(MODEL.agent_id), "is_custom": True}
    monkeypatch.setattr(
        agent_service, "identify_agent", lambda one: custom if one == MODEL.agent_id else known(one)
    )
    await seed("chat", MODEL)
    keep(tmp_path, "m1", soul=MODEL)
    assert await ask() == NOTHING
    assert await delete() == DELETED
    assert rows(tmp_path, MODEL) == []


async def test_deleting_only_mine_opens_no_souls_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """別的庫壞了、被占用，不能拖慢只刪這邊的."""
    await split_chat()
    keep(tmp_path, "m1", soul=B)
    opened, real = [], LegacyStore.session_links

    def watched(store: LegacyStore, *args: Any) -> Any:
        opened.append(store.db_path)
        return real(store, *args)

    monkeypatch.setattr(LegacyStore, "session_links", watched)
    assert await delete() == DELETED
    assert opened == []


async def test_a_models_copy_that_cannot_be_dropped_does_not_stop_the_delete(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed("chat", MODEL)
    keep(tmp_path, "m1", soul=MODEL)
    monkeypatch.setattr(legacy_store, "_DROP_MESSAGES", "DELETE FROM missing")
    with caplog.at_level(logging.INFO):
        assert await delete() == DELETED
    assert await raw_row() is None
    assert "Conversation chat: plain-model still has" in caplog.text


async def test_a_delete_that_is_refused_leaves_the_models_copy(tmp_path: Path) -> None:
    await seed("chat", MODEL)
    keep(tmp_path, "m1", soul=MODEL)
    refused = await _call("DELETE", "chat", HUMAN, headers={"If-Match": "old"})
    assert refused == (500, "SESSION_SAVE_FAILED")
    assert rows(tmp_path, MODEL) == [("chat", "m1")]


@pytest.mark.parametrize("name", [A.agent_id, "ToukaSoulScopeA", "Broken", "DebugAgent"])
async def test_a_soul_that_is_not_recognised_is_never_taken_for_a_model(
    tmp_path: Path, souls: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """設定檔壞掉時暫時認不出靈魂；資料夾還在就要問，不能默默刪掉."""
    (souls / "Broken").mkdir()
    monkeypatch.setattr(
        agent_service, "identify_agent", lambda value: {**passport(value), "is_toukasoul": False}
    )
    held = AgentIdentity(agent_id=name)
    await seed("chat", MODEL)
    keep(tmp_path, "m1", soul=held)
    assert (await ask())["kind"] == "split"
    assert await delete() == DELETED
    assert rows(tmp_path, held) == [("chat", "m1")]


async def test_when_the_soul_folder_is_not_there_nothing_is_guessed(
    tmp_path: Path, souls: Path
) -> None:
    await seed()
    keep(tmp_path, "m1")
    souls.rename(tmp_path / "elsewhere")
    assert await ask() == UNKNOWN
    assert await delete() == DELETED
    assert rows(tmp_path) == [("chat", "m1")]


# ── 誰能選 ─────────────────────────────────────────────────────────────────────


async def _refused_but_may_delete_the_talk(data: Path, who: AgentIdentity) -> None:
    before = rows(data)
    assert (await ask(who=who))["may_delete"] is False
    assert await delete(too=True, who=who) == (403, "AUTH_PERMISSION_DENIED")
    assert await raw_row() is not None
    assert rows(data) == before
    assert await delete(who=who) == DELETED  # 對話本身照舊刪得掉
    assert rows(data) == before


@pytest.mark.parametrize("who", [ADMIN, CO_OWNER, A])
async def test_only_the_person_whose_talk_it_is_may_drop_it(
    tmp_path: Path, who: AgentIdentity
) -> None:
    await split_chat()
    await _refused_but_may_delete_the_talk(tmp_path, who)


@pytest.mark.parametrize("shared", [False, True])
async def test_a_talk_without_an_owner_belongs_to_the_only_owner_of_the_soul(
    tmp_path: Path, scope_db: SimpleNamespace, conversation_db: ConversationDB, shared: bool
) -> None:
    await conversation_db.ui("chat", "old", owner=None)
    keep(tmp_path, "m1")
    if shared:
        scope_db.users.append(
            User(id="third", email="third@example.com", hashed_password="unused",
                 owned_agents=[A.agent_id], refresh_token_exp=9999999999)
        )  # fmt: skip
        await _refused_but_may_delete_the_talk(tmp_path, HUMAN)
        return
    assert (await ask())["may_delete"] is True
    assert await delete(too=True) == DELETED
    assert rows(tmp_path) == []


async def test_a_talk_without_an_owner_is_not_the_souls_to_drop(
    tmp_path: Path, conversation_db: ConversationDB
) -> None:
    await conversation_db.ui("chat", "old", owner=None)
    keep(tmp_path, "m1")
    await _refused_but_may_delete_the_talk(tmp_path, A)


async def test_every_soul_that_keeps_it_has_to_be_his_alone(
    tmp_path: Path, conversation_db: ConversationDB
) -> None:
    """沒記主人的對話：換過靈魂，其中一個（C）是別人的."""
    await conversation_db.ui("chat", "old", owner=None)
    keep(tmp_path, "m1", soul=A)
    keep(tmp_path, "m2", soul=C)
    assert (await ask())["may_delete"] is False
    assert await delete(too=True) == (403, "AUTH_PERMISSION_DENIED")
    assert (len(rows(tmp_path, A)), len(rows(tmp_path, C))) == (1, 1)


async def test_the_soul_that_keeps_it_has_to_be_his_as_well(tmp_path: Path) -> None:
    """對話是他的，但留著一份的靈魂（C）是別人的：不能替那個靈魂刪."""
    await split_chat()
    keep(tmp_path, "theirs", soul=C)
    await _refused_but_may_delete_the_talk(tmp_path, HUMAN)
    assert rows(tmp_path, C) == [("chat", "theirs")]


async def test_a_soul_that_only_carries_a_report_has_to_be_his_too(tmp_path: Path) -> None:
    """別人的靈魂（C）沒有舊對話，只有由這個編號的子對話回報併成的一段：那段也不能替它清掉."""
    await split_chat()
    await merge(
        await summary_row("child_report", key="a", soul=C),
        await summary_row("child_report", key="b", soul=C),
        soul=C, text="what C was told",
    )  # fmt: skip
    await _refused_but_may_delete_the_talk(tmp_path, HUMAN)
    assert await carried(C) == [("", "what C was told")]


async def test_what_someone_elses_soul_no_longer_carries_is_not_cleared_either(
    tmp_path: Path, conversation_db: ConversationDB
) -> None:
    """還原備份之後前情都失效、不再帶著，但那個靈魂的主人匯出資料時還看得到：不是他的就不動."""
    await split_chat()
    await merge(
        await summary_row("child_report", key="a", soul=C),
        await summary_row("child_report", key="b", soul=C),
        soul=C, text="what C was told",
    )  # fmt: skip
    await summary_row("child_report", key="mine", soul=B)
    await conversation_db.execute("UPDATE soul_prelude_segments SET scope_version = 0")
    before = await list_agent_segments(C)
    assert (await ask())["may_delete"] is True
    assert await delete(too=True) == DELETED
    assert await list_agent_segments(C) == before
    assert [one["content"] for one in await list_agent_segments(B)] == [""]
    assert rows(tmp_path) == []


async def test_using_the_same_id_again_does_not_reach_someone_elses_soul(tmp_path: Path) -> None:
    """主人只刪了自己這邊的；別人用同一個編號存一段自己的，刪不到靈魂 A 留著的那份."""
    await split_chat()
    assert await delete() == DELETED
    before = rows(tmp_path)
    assert before
    other = AgentIdentity.for_role("other-human", "normal", is_human=True, owned_agents=["ScopeC"])
    assert await service.upsert_session(
        "chat", "T", branched(1), identity=C, owner_user_id=other.agent_id, updatedAt=1
    )
    await _refused_but_may_delete_the_talk(tmp_path, other)
    assert rows(tmp_path) == before


async def test_a_summary_alone_in_a_shared_soul_is_not_his_alone(
    scope_db: SimpleNamespace, conversation_db: ConversationDB
) -> None:
    await conversation_db.ui("chat", "old", owner=None)
    await summary_row("home_trim")
    assert (await ask())["may_delete"] is True
    scope_db.users[1].owned_agents.append(A.agent_id)
    assert (await ask())["may_delete"] is False
    assert await delete(too=True) == (403, "AUTH_PERMISSION_DENIED")
    assert await carried() == [("chat", "about home_trim")]


@pytest.mark.parametrize("who", [A, DEBUGGER])
async def test_only_a_person_may_drop_what_nobody_owns(
    tmp_path: Path,
    scope_db: SimpleNamespace,
    conversation_db: ConversationDB,
    monkeypatch: pytest.MonkeyPatch,
    who: AgentIdentity,
) -> None:
    """沒記主人的對話、沒人擁有的靈魂：靈魂自己、診斷身分看得到也刪得掉對話，不能替人決定."""
    real = type(resource_manager).is_owner.__get__(resource_manager)
    monkeypatch.setattr(resource_manager, "is_owner", real)  # 真的會放行診斷身分
    for user in scope_db.users:
        user.owned_agents.clear()
    await conversation_db.ui("chat", "old", owner=None)
    keep(tmp_path, "m1")
    await _refused_but_may_delete_the_talk(tmp_path, who)


async def test_a_stranger_learns_nothing(tmp_path: Path) -> None:
    await split_chat()
    stranger = AgentIdentity.for_role("nobody", "normal", is_human=True)
    assert await _call("GET", "chat/soul-copy", stranger) == (403, "AUTH_PERMISSION_DENIED")
    assert await delete(too=True, who=stranger) == (403, "AUTH_PERMISSION_DENIED")
    assert await raw_row() is not None


# ── 對話已經在別處先刪掉了 ─────────────────────────────────────────────────────────


async def _delete_what_is_gone(who: AgentIdentity = HUMAN, **params: str) -> tuple[int, Any]:
    status, body = await _call("DELETE", "chat", who, params=params, headers={"If-Match": "old"})
    return status, body["status"] if status == 200 else body


async def test_a_talk_deleted_elsewhere_does_not_claim_the_souls_went_too(tmp_path: Path) -> None:
    """視窗開著時別的分頁先刪了對話：靈魂那份還在就不能說刪好了."""
    await split_chat()
    assert (await ask())["may_delete"] is True
    assert await delete() == DELETED
    before = rows(tmp_path)
    assert before
    assert await ask() == LEFT_BEHIND
    assert await _delete_what_is_gone(with_soul_copy="true") == (404, "SESSION_NOT_FOUND")
    assert rows(tmp_path) == before
    assert await _delete_what_is_gone() == DELETED  # 沒選的照舊


async def test_pressing_again_after_both_are_gone_is_fine() -> None:
    """刪好了但回覆沒送到：再按一次說刪好了."""
    await split_chat()
    assert await delete(too=True) == DELETED
    assert await ask() == NOTHING
    assert await _delete_what_is_gone(with_soul_copy="true") == DELETED


async def test_when_it_cannot_tell_what_is_left_it_does_not_say_deleted(
    tmp_path: Path, souls: Path
) -> None:
    await split_chat()
    assert await delete() == DELETED
    souls.rename(tmp_path / "elsewhere")
    assert await ask() == UNKNOWN
    assert await _delete_what_is_gone(with_soul_copy="true") == (404, "SESSION_NOT_FOUND")


async def test_what_is_left_is_only_told_to_the_souls_owner(tmp_path: Path) -> None:
    await split_chat()
    assert await delete() == DELETED
    stranger = AgentIdentity.for_role("nobody", "normal", is_human=True)
    for who in (stranger, A):
        assert await ask(who=who) == NOTHING
        assert await _delete_what_is_gone(who, with_soul_copy="true") == DELETED
    assert (await ask(who=CO_OWNER)) == LEFT_BEHIND


# ── 沒刪成：對話還在，靈魂那份也沒動 ────────────────────────────────────────────────


async def _untouched(data: Path, expected: tuple[int, str], **how: Any) -> None:
    before, held, summaries = await raw_row(), rows(data), await list_agent_segments(A)
    assert before is not None
    assert held
    assert await delete(**{"too": True, **how}) == expected
    assert await raw_row() == before
    assert rows(data) == held
    assert await list_agent_segments(A) == summaries


async def test_while_it_is_being_tidied_nothing_is_deleted(tmp_path: Path) -> None:
    await split_chat()
    async with async_db.trim_lock("chat"), asyncio.timeout(20):  # 排隊等的話會一直等下去
        await _untouched(tmp_path, (409, "SESSION_TURN_RUNNING"))
    assert await delete(too=True) == DELETED


async def test_deleting_only_mine_does_not_wait_for_the_tidying(tmp_path: Path) -> None:
    """和以前一樣."""
    await split_chat()
    async with async_db.trim_lock("chat"):
        assert await delete() == DELETED


async def test_nothing_is_moved_in_while_it_is_being_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await split_chat()
    held, real = [], LegacyStore.drop_session

    def watched(store: LegacyStore, session_id: str) -> Iterator[int]:
        held.append(async_db.trim_lock("chat").locked())
        yield from real(store, session_id)

    monkeypatch.setattr(LegacyStore, "drop_session", watched)
    assert await delete(too=True) == DELETED
    assert held == [True]
    assert not async_db.trim_lock("chat").locked()


async def test_an_archive_in_use_keeps_both(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await split_chat()
    path = tmp_path / "legacy" / A.agent_id / "legacy_history.db"
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: real(*a, **{**k, "timeout": 0.1}))
    with contextlib.closing(real(path, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        before = rows(tmp_path)
        assert await delete(too=True) == (500, "SESSION_SAVE_FAILED")
        other.execute("ROLLBACK")
    assert await raw_row() is not None
    assert rows(tmp_path) == before
    assert await delete(too=True) == DELETED  # 再按一次就好
    assert rows(tmp_path) == []


async def test_an_archive_that_cannot_be_read_is_not_a_missing_one(tmp_path: Path) -> None:
    await seed()
    store_of(tmp_path, B)
    (tmp_path / "legacy" / B.agent_id / "legacy_history.db").write_bytes(b"not a database" * 90)
    keep(tmp_path, "m1")
    assert await ask() == UNKNOWN
    await _untouched(tmp_path, (500, "SESSION_SAVE_FAILED"))
    assert await delete() == DELETED
    assert rows(tmp_path) == [("chat", "m1")]


async def test_an_archive_on_a_disk_that_is_gone_is_not_a_missing_one(tmp_path: Path) -> None:
    await seed()
    keep(tmp_path, "m1")
    away = tmp_path / "away"
    away.mkdir()
    make_dir_link(tmp_path / "legacy" / B.agent_id, away)
    away.rmdir()
    assert await ask() == UNKNOWN
    await _untouched(tmp_path, (500, "SESSION_SAVE_FAILED"))


async def test_while_a_backup_is_being_restored_nothing_is_said_or_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await split_chat()

    def restoring() -> None:
        raise RuntimeError

    monkeypatch.setattr(soul_copies, "refuse_during_restore", restoring)
    assert await ask() == UNKNOWN
    await _untouched(tmp_path, (500, "SESSION_SAVE_FAILED"))


async def test_a_page_that_is_behind_deletes_nothing(tmp_path: Path) -> None:
    """對話在別處改過：版本不符，靈魂那份也不能先刪掉."""
    await split_chat()
    before = rows(tmp_path)
    stale = (await service.read_persistence_snapshot("chat", HUMAN)).revision
    changed = await service.conditional_save_session(
        "chat", stale, SessionChanges(title="changed elsewhere"), HUMAN
    )
    assert changed.status == "saved"
    params, headers = {"with_soul_copy": "true"}, {"If-Match": stale}
    refused = await _call("DELETE", "chat", HUMAN, params=params, headers=headers)
    assert refused == (500, "SESSION_SAVE_FAILED")
    assert await raw_row() is not None
    assert rows(tmp_path) == before


async def test_a_home_is_not_deleted_and_neither_is_its_copy(tmp_path: Path) -> None:
    await split_chat()
    assert await service.set_home("chat", A, True)
    assert await _call("GET", "chat/soul-copy", HUMAN) == (403, "AUTH_PERMISSION_DENIED")
    await _untouched(tmp_path, (403, "AUTH_PERMISSION_DENIED"))


async def test_an_old_home_waits_until_everything_was_handed_over(tmp_path: Path) -> None:
    await split_chat()
    assert await service.set_home("chat", A, True)
    await service.check_old_home("chat", mark_started=True, requester=None)
    assert await service.set_home("chat", A, False)
    waiting = (409, "SESSION_OLD_HOME_NOT_DELETABLE")
    assert await _call("GET", "chat/soul-copy", HUMAN) == waiting
    await _untouched(tmp_path, waiting)


async def test_made_home_at_the_last_moment_the_talk_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """靈魂那份刪完、刪對話之前變成家（設家要拿同一把鎖，這裡直接改）：再查一次，對話不刪."""
    await split_chat()
    real, loop = LegacyStore.drop_session, asyncio.get_running_loop()

    async def made_home() -> None:
        async with async_db.get_async_db() as db:
            await db.execute("UPDATE user_sessions SET is_home = 1 WHERE id = 'chat'")
            await db.commit()

    def meanwhile(store: LegacyStore, session_id: str) -> Iterator[int]:
        yield from real(store, session_id)
        asyncio.run_coroutine_threadsafe(made_home(), loop).result(timeout=20)

    monkeypatch.setattr(LegacyStore, "drop_session", meanwhile)
    assert await delete(too=True) == (500, "SESSION_SAVE_FAILED")
    row = await raw_row()
    assert row is not None
    assert row["is_home"] == 1


async def test_summaries_and_the_talk_go_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """前情失效寫不進去：對話也要留著，再按一次才接得上."""
    await old_home()
    monkeypatch.setattr(soul_prelude_db, "_FORGET", "UPDATE missing SET a = ?")
    assert await delete(too=True) == (500, "SESSION_SAVE_FAILED")
    assert await raw_row() is not None
    assert ("chat", "what the old home was about") in await carried()
    monkeypatch.undo()


# ── 大的分批刪，讀的人不用等 ───────────────────────────────────────────────────────


async def test_a_long_one_goes_in_batches_others_can_read_between(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keep(tmp_path, *(f"m{index}" for index in range(430)))
    keep(tmp_path, *(f"b{index}" for index in range(20)), sid="chat~branches")
    keep(tmp_path, "x", sid="another")
    left: list[int] = []

    def pause(seconds: float) -> None:
        assert 0 < seconds < 0.1
        left.append(len(rows(tmp_path)))  # 另一條連線看到的：這一批已經放開了

    monkeypatch.setattr(legacy_store, "sleep", pause)
    assert [*store_of(tmp_path).drop_session("chat")] == [200, 200, 50]
    assert left == [251, 51]
    assert rows(tmp_path) == [("another", "x")]
    assert titles(tmp_path) == ["another"]


async def test_dropping_from_an_archive_that_is_not_there_makes_no_file(tmp_path: Path) -> None:
    store = LegacyStore(str(tmp_path / "legacy_history.db"))
    assert [*store.drop_session("chat")] == []
    assert not (tmp_path / "legacy_history.db").exists()


async def test_the_title_goes_with_the_last_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """訊息刪完、標題還沒刪就中斷的話，之後看不出這裡有過這段：要在同一個交易裡."""
    await split_chat()
    before = rows(tmp_path)
    with monkeypatch.context() as patched:
        patched.setattr(legacy_store, "_DROP_SESSIONS", "DELETE FROM missing WHERE id = ?")
        assert await delete(too=True) == (500, "SESSION_SAVE_FAILED")
    assert rows(tmp_path) == before
    assert await delete(too=True) == DELETED
    assert (rows(tmp_path), titles(tmp_path)) == ([], [])


async def test_no_title_is_left_when_it_stops_right_after_the_last_full_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """剛好一整批：訊息這批就刪完了，標題要一起走，不能等下一批（停在這裡就看不出還有）."""
    await seed()
    keep(tmp_path, *(f"m{index}" for index in range(legacy_store.DROP_BATCH)))
    keep(tmp_path, "z1", sid="another")

    def stop(_seconds: float) -> None:
        raise RuntimeError

    monkeypatch.setattr(legacy_store, "sleep", stop)
    assert await delete(too=True) == (500, "SESSION_SAVE_FAILED")
    assert (rows(tmp_path), titles(tmp_path)) == ([("another", "z1")], ["another"])


async def test_an_empty_archive_file_has_nothing_in_it(tmp_path: Path) -> None:
    await split_chat()
    (tmp_path / "legacy" / B.agent_id).mkdir()
    (tmp_path / "legacy" / B.agent_id / "legacy_history.db").touch()
    assert (await ask())["kind"] == "split"
    assert await delete(too=True) == DELETED


# ── 刪了什麼要查得到，但不寫內容 ─────────────────────────────────────────────────────


async def test_what_was_deleted_is_written_down_without_the_words(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    await old_home()
    keep(tmp_path, "m2", soul=B)
    kept = len(rows(tmp_path))
    with caplog.at_level(logging.INFO):
        assert await delete(too=True) == DELETED
    line = next(text for text in caplog.messages if "Conversation chat" in text)
    assert "scope-human" in line
    assert f"'ScopeA': {kept}, 'ScopeB': 1" in line
    assert "1 summaries" in line
    for secret in ("said u0", "private title", "what the old home was about"):
        assert secret not in caplog.text


async def test_a_plain_models_copy_is_written_down_too(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    await seed("chat", MODEL)
    keep(tmp_path, "m1", "m2", soul=MODEL)
    with caplog.at_level(logging.INFO):
        assert await delete() == DELETED
    line = next(text for text in caplog.messages if "Conversation chat" in text)
    assert "scope-human" in line
    assert "'plain-model': 2" in line


async def test_stopping_half_way_says_how_much_went(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed()
    keep(tmp_path, *(f"m{index}" for index in range(450)))

    words = "said something private"

    def broken(_seconds: float) -> None:
        raise RuntimeError(words)

    monkeypatch.setattr(legacy_store, "sleep", broken)
    with caplog.at_level(logging.INFO):
        assert await delete(too=True) == (500, "SESSION_SAVE_FAILED")
    assert len(rows(tmp_path)) == 250
    assert titles(tmp_path) == ["chat"]  # 還有訊息，標題就還在
    assert await raw_row() is not None
    line = next(text for text in caplog.messages if "Conversation chat" in text)
    assert "scope-human" in line
    assert "NOT deleted; messages removed {'ScopeA': 200}, 0 summaries" in line
    assert "RuntimeError" in caplog.text
    assert "private" not in caplog.text


async def test_a_request_that_was_cancelled_leaves_a_line_too(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed()
    keep(tmp_path, *(f"m{index}" for index in range(450)))
    first_batch, go_on = threading.Event(), threading.Event()

    def pause(_seconds: float) -> None:
        first_batch.set()
        assert go_on.wait(10)

    monkeypatch.setattr(legacy_store, "sleep", pause)
    stored = await service.read_persistence_snapshot("chat", HUMAN)
    task = asyncio.create_task(
        soul_copies.delete_both(await raw_row(), stored.revision, HUMAN)
    )
    try:
        assert await asyncio.to_thread(first_batch.wait, 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        go_on.set()
    line = next(text for text in caplog.messages if "Conversation chat" in text)
    assert "scope-human" in line
    assert "not confirmed; messages removed {'ScopeA': 200}" in line


async def test_an_archive_that_cannot_be_read_is_named(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """修好才能一起刪：要看得出是哪一個."""
    await seed()
    store_of(tmp_path, B)
    (tmp_path / "legacy" / B.agent_id / "legacy_history.db").write_bytes(b"not a database" * 90)
    assert await ask() == UNKNOWN
    assert "old conversations of ScopeB" in caplog.text
    caplog.clear()
    assert await delete(too=True) == (500, "SESSION_SAVE_FAILED")
    assert "Conversation chat" in caplog.text


async def test_the_server_is_not_held_up_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """刪的時候在別的執行緒：別的請求照走."""
    await split_chat()
    real = LegacyStore.drop_session

    def slow(store: LegacyStore, session_id: str) -> Iterator[int]:
        time.sleep(0.5)
        yield from real(store, session_id)

    monkeypatch.setattr(LegacyStore, "drop_session", slow)
    ticks, task = 0, asyncio.create_task(delete(too=True))
    while not task.done():
        await asyncio.sleep(0.01)
        ticks += 1
    assert task.result() == DELETED
    assert ticks > 10


async def test_the_archives_are_listed_with_whose_they_are(tmp_path: Path) -> None:
    keep(tmp_path, "m1", soul=A)
    away = tmp_path / "away"
    away.mkdir()
    make_dir_link(tmp_path / "legacy" / "Linked", away)
    LegacyStore(str(away / "legacy_history.db"))._init_db()
    found = dict(resource_manager.legacy_archive_files())
    assert sorted(found) == ["Linked", A.agent_id]
    assert found["Linked"].parent == away.resolve()
