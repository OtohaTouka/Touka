"""自動想起（ADR-0385）的測試共用：真的對話庫、真的舊對話庫，他說一句，看送給模型的多了什麼.

索引在背景建，連線的執行緒不會自己結束：用到的測試檔都要放 ``recall_on``，跑完一定關掉。
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
import pytest_asyncio
from memory_server.models.source_ref import SourceKind, SourceRef
from src.services import recall_service
from src.utils.owner_message import content_fingerprint
from src.utils.user_intent import said_just_now

from tests.support.session_scope import HUMAN, A, B

if TYPE_CHECKING:
    from collections.abc import Awaitable

    from src.services.recall_index import RecallIndex

T0, MIN, DAY = 1_760_000_000_000, 60_000, 86_400_000
ME, OTHER = HUMAN.agent_id, "other-human"
DINNER = "晚餐想煮蝦子義大利麵"
ALLERGY = "我對蝦子過敏"
_SENT = (
    "INSERT INTO human_sent_messages (session_id, node_id, author_user_id, content_sha256, "
    "scope_token, seq, sent_at, kind, edit_root_node_id) "
    "VALUES (?, ?, ?, ?, 'x', 1, 1, 'typed', ?)"
)


def sent(sid: str, key: str, author: str, text: str) -> tuple[str, tuple[Any, ...]]:
    """寫一筆送出紀錄：（SQL, 參數）；指紋是送出時那段字的."""
    return _SENT, (sid, key, author, content_fingerprint(text), key)


def node(key: str, role: str, text: str, at: Any, **extra: Any) -> dict[str, Any]:
    """一則訊息."""
    return {"id": key, "role": role, "content": text, "timestamp": at, **extra}


def tree_of(*nodes: dict[str, Any]) -> dict[str, Any]:
    """一條線的對話樹."""
    above, out = None, {}
    for one in nodes:
        out[one["id"]] = {**one, "parentId": above}
        above = one["id"]
    return {"messages": out, "currentId": above}


def allergic(at: Any = T0) -> dict[str, Any]:
    """只說過一句過敏的對話."""
    return tree_of(node("u1", "user", ALLERGY, at))


def source(session_id: str, message_id: str = "u1", said: str = "早安") -> SourceRef:
    """``said``：靈魂記下的那時候，那一則寫的是什麼."""
    return SourceRef(kind=SourceKind.CONVERSATION, session_id=session_id, message_id=message_id,
                     captured_at=1, content_sha256=content_fingerprint(said))


def remember(db, text: str, *sources: SourceRef, at: int = T0, who=A, flags=None):
    """靈魂記下一件事；``at`` 是記下的時間（毫秒），來源可以有好幾個."""
    store = db.manager.get_factual_store()
    record = store._new_record(text, None, None, None, None, flags)
    record["created_at"] = at // 1000
    record["sources"] = [one.model_dump(mode="json") for one in sources] or None
    store._insert_record(who, record)
    return record["id"]


def connection_threads() -> int:
    """還開著幾條資料庫連線的執行緒（不是背景執行緒，剩一條程式就結束不了）."""
    return sum("_connection_worker_thread" in one.name for one in threading.enumerate())


async def threads_down_to(before: int) -> None:
    """關掉的連線，執行緒晚一點點才結束."""
    until = time.perf_counter() + 10
    while time.perf_counter() < until:
        if connection_threads() <= before:
            return
        await asyncio.sleep(0.01)
    pytest.fail("a connection is still open")


@pytest_asyncio.fixture
async def recall_on(monkeypatch):
    """打開功能、時限放寬；跑完每一份索引都關掉，連線的執行緒一條都不剩."""
    before = connection_threads()
    monkeypatch.setattr(recall_service, "recall_enabled", lambda: True)
    monkeypatch.setattr(recall_service, "RECALL_SECONDS", 5)
    yield
    await recall_service.close_all()
    await settle()
    await threads_down_to(before)


@pytest.fixture
def no_notes(conversation_db):
    """兩個靈魂還沒記下任何事：事實庫是整個測試程序共用的一個檔，用前用後都清掉它們的."""
    store = conversation_db.manager.get_factual_store()
    for soul in (A, B):
        store.delete_agent_facts(soul)
    yield store
    for soul in (A, B):
        store.delete_agent_facts(soul)


async def settle() -> None:
    """等背景的建索引、重讀都做完；看時鐘，不數次數：Windows 上睡 0.01 秒常常馬上就醒."""
    until = time.perf_counter() + 30
    while time.perf_counter() < until:
        await asyncio.sleep(0.01)
        if not [t for t in asyncio.all_tasks() if t.get_name().startswith("recall")]:
            return
    pytest.fail("the index is still busy")


def the_index() -> RecallIndex:
    """現在唯一的那一份."""
    (index,) = recall_service._indexes.values()
    return index


async def longest_pause(work: Awaitable[str]) -> tuple[str, float]:
    """做 ``work`` 的時候，別的工作最多停了幾秒：（結果, 秒）."""
    late, stop = [], asyncio.Event()

    async def beat() -> None:
        while not stop.is_set():
            at = time.perf_counter()
            await asyncio.sleep(0.005)
            late.append(time.perf_counter() - at)

    task = asyncio.create_task(beat())
    await asyncio.sleep(0.02)
    result = await work
    stop.set()
    await task
    return result, max(late)


async def say(said: str, **more: Any) -> str:
    """他說一句，回送給模型的最後一則裡多出來的那一塊（沒有是空字串）."""
    return (await say_and_see(said, **more))[0]


async def say_and_see(
    said: str,
    *,
    person: str = ME,
    owner: str | None = ME,
    history: tuple[Any, ...] = (),
    wait: bool = True,
    project: str | None = None,
    sending: str = "",
    here: str | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """他說一句：（送給模型的多了什麼, 給他看的小提示）；沒有是空字串、None.

    ``sending``：這一則已經存在對話裡時，它的編號；``here``：他正在哪一段對話裡說。
    """
    messages = [*history, SimpleNamespace(role="user", content=said)]
    request = SimpleNamespace(system="", messages=messages, project_id=project)
    ctx = {"human_principal_id": person, "said_just_now": said_just_now(messages),
           "source_message_id": sending, "session_id": here}
    if wait:  # 第一次用到才開始建：先等它建完
        recall_service._index_for(A, person)
        await settle()
    await recall_service.bring_up(request, ctx, A, owner)
    return request.messages[-1].content.removeprefix(said), ctx.get("recalled_notice")
