"""這一輪進行中，人有沒有又說話（第二批 PR-A；禁令 64 ③、65）.

審查員的新標準只在「這一輪從頭到現在人都沒有再開口」時用。計數放在串流本身：插話（含被 hook
擋下、太長、佇列滿的）、回答 AI 的提問、別的分頁送新訊息都加一；串流不在進行中時查不到（None），
呼叫端一律當成「不是 0」。這些話不在對話的訊息裡，所以還在資料庫記一筆「這時開過口」：以後不能再
請審查員看這之前的話（ADR-0357 PR-B2b）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from src.core.exceptions import ErrorCode, ToukaException
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.session_persistence import IncognitoStreamAdmission, PersistedStreamAdmission
from src.routers import ask_user as ask_user_mod
from src.routers import ui_interjections as interjection_mod
from src.routers import ui_sessions as ui_mod
from src.services import human_voice
from src.services.ask_user_store import AskUserStore
from src.services.identity_router import get_verified_identity
from src.services.interjection_queue import InMemoryInterjectionQueue
from src.services.stream_buffer_service import StreamBufferService
from src.tools.builtin import interaction
from src.utils.async_db import SessionSnapshot, session_service
from src.utils.presence import TURN_STREAM_ID

if TYPE_CHECKING:
    from src.services.stream_buffer_service import StreamEntry

_OWNER = AgentIdentity.for_role(agent_id="human-owner", role="normal", is_human=True)
_STRANGER = AgentIdentity.for_role(agent_id="stranger", role="normal", is_human=True)
_SID = "sess-1"


@pytest.fixture
def buffer(monkeypatch: pytest.MonkeyPatch) -> StreamBufferService:
    queue = InMemoryInterjectionQueue()
    service = StreamBufferService(interjections=queue)
    monkeypatch.setattr(interjection_mod, "interjection_queue", queue)
    for module in (ui_mod, interjection_mod, human_voice):
        monkeypatch.setattr(module, "stream_buffer_service", service)
    monkeypatch.setattr(session_service, "is_old_home", AsyncMock(return_value=False))
    return service


@pytest.fixture(autouse=True)
def noted(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """資料庫的「這時開過口」記號；存檔的那種串流另外驗對話的主人，這裡給一段他自己的."""
    note = AsyncMock()
    monkeypatch.setattr(session_service, "note_human_spoke", note)
    stored = SessionSnapshot({"agent_id": "soul", "owner_user_id": _OWNER.agent_id}, "r")
    monkeypatch.setattr(
        session_service, "read_persistence_snapshot", AsyncMock(return_value=stored)
    )
    monkeypatch.setattr(ui_mod, "_can_access_session", lambda *_a: True)
    return note


async def _stream(buffer: StreamBufferService) -> StreamEntry:
    admission = IncognitoStreamAdmission(
        mode="incognito", user_parent_id="u", assistant_node_id="a"
    )
    return await buffer.create(_SID, identity=_OWNER, admission=admission)


async def _saved_stream(buffer: StreamBufferService) -> StreamEntry:
    admission = PersistedStreamAdmission(
        mode="persistent", revision="r", user_parent_id="u", assistant_node_id="a"
    )
    return await buffer.create(_SID, identity=_OWNER, admission=admission)


def _client(identity: AgentIdentity) -> AsyncClient:
    app = FastAPI()
    app.include_router(interjection_mod.router, prefix="/v1")
    app.include_router(ask_user_mod.router, prefix="/v1")
    app.dependency_overrides[get_verified_identity] = lambda: identity
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _interject(stream_id: str, text: str = "等一下", identity: AgentIdentity = _OWNER) -> int:
    async with _client(identity) as client:
        response = await client.post(
            f"/v1/ui/sessions/{_SID}/interjections",
            params={"stream_id": stream_id},
            json={"text": text},
        )
    return response.status_code


# --- 讀取函式 ------------------------------------------------------------------


async def test_a_new_stream_starts_at_zero(buffer: StreamBufferService) -> None:
    entry = await _stream(buffer)
    assert buffer.human_inputs(_SID, entry.stream_id) == 0


async def test_not_running_is_none_not_zero(buffer: StreamBufferService) -> None:
    assert buffer.human_inputs(_SID, "沒有") is None
    assert buffer.human_inputs(None, None) is None
    entry = await _stream(buffer)
    assert buffer.human_inputs(_SID, "別的串流") is None
    assert buffer.human_inputs(_SID, None) is None
    await buffer.finish(_SID, stream_id=entry.stream_id)
    assert buffer.human_inputs(_SID, entry.stream_id) is None


async def test_a_replaced_stream_is_none_and_the_new_one_is_zero(
    buffer: StreamBufferService,
) -> None:
    old = await _stream(buffer)
    buffer.note_human_input(_SID, old.stream_id)
    new = await _stream(buffer)
    assert buffer.human_inputs(_SID, old.stream_id) is None
    buffer.note_human_input(_SID, old.stream_id)  # 舊串流晚到的：不加到新的上
    assert buffer.human_inputs(_SID, new.stream_id) == 0


# --- 插話 ----------------------------------------------------------------------


async def test_one_interjection_counts_once(buffer: StreamBufferService) -> None:
    entry = await _stream(buffer)
    assert await _interject(entry.stream_id) == 201
    assert buffer.human_inputs(_SID, entry.stream_id) == 1


async def test_counted_before_the_hook_finishes(
    buffer: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hook 可能跑很久：人已經開口了，這段期間的審查不能還用新標準."""
    entry = await _stream(buffer)
    seen: list[int | None] = []

    async def slow_hook(*_args: Any, **_kwargs: Any) -> bool:
        seen.append(buffer.human_inputs(_SID, entry.stream_id))
        return True

    monkeypatch.setattr(interjection_mod, "check_interjection", slow_hook)
    assert await _interject(entry.stream_id) == 201
    assert seen == [1]
    assert buffer.human_inputs(_SID, entry.stream_id) == 1


@pytest.mark.parametrize("text", ["x" * 5000, "   "], ids=["too_long", "blank"])
async def test_refused_text_still_counts(buffer: StreamBufferService, text: str) -> None:
    entry = await _stream(buffer)
    assert await _interject(entry.stream_id, text) >= 400
    assert buffer.human_inputs(_SID, entry.stream_id) == 1


async def test_hook_refusal_still_counts(
    buffer: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = await _stream(buffer)
    blocked = ToukaException(ErrorCode.HOOK_PROMPT_BLOCKED, reason="不行")
    monkeypatch.setattr(interjection_mod, "check_interjection", AsyncMock(side_effect=blocked))
    assert await _interject(entry.stream_id) >= 400
    assert buffer.human_inputs(_SID, entry.stream_id) == 1


async def test_a_full_queue_still_counts(buffer: StreamBufferService) -> None:
    entry = await _stream(buffer)
    codes = [await _interject(entry.stream_id) for _ in range(11)]
    assert codes[-1] >= 400
    assert buffer.human_inputs(_SID, entry.stream_id) == 11


async def test_listing_and_retracting_do_not_count(buffer: StreamBufferService) -> None:
    entry = await _stream(buffer)
    async with _client(_OWNER) as client:
        params = {"stream_id": entry.stream_id}
        base = f"/v1/ui/sessions/{_SID}/interjections"
        created = await client.post(base, params=params, json={"text": "等一下"})
        assert (await client.get(base, params=params)).status_code == 200
        removed = await client.delete(f"{base}/{created.json()['id']}", params=params)
        assert removed.status_code == 200
    assert buffer.human_inputs(_SID, entry.stream_id) == 1


async def test_other_people_and_other_streams_do_not_count(buffer: StreamBufferService) -> None:
    entry = await _stream(buffer)
    assert await _interject(entry.stream_id, identity=_STRANGER) >= 400
    assert await _interject("別的串流") >= 400
    assert buffer.human_inputs(_SID, entry.stream_id) == 0


# --- 別的分頁送新訊息 ------------------------------------------------------------


async def test_a_new_message_counts_on_the_running_stream(buffer: StreamBufferService) -> None:
    entry = await _stream(buffer)
    with buffer.pending_request(_SID, _OWNER):
        assert buffer.human_inputs(_SID, entry.stream_id) == 1
    with buffer.pending_request("別段對話", _OWNER):
        assert buffer.human_inputs(_SID, entry.stream_id) == 1


# --- 回答 AI 的提問 --------------------------------------------------------------


async def _ask(
    buffer: StreamBufferService,
    monkeypatch: pytest.MonkeyPatch,
    stream_id: str | None,
    answers: list[list[str]],
    *,
    before_answer: Any = None,
) -> None:
    store = AskUserStore()
    for module in (interaction, ask_user_mod):
        monkeypatch.setattr(module, "get_ask_user_store", lambda: store)
    tokens: asyncio.Queue[str] = asyncio.Queue()

    async def emit(event: dict[str, Any]) -> None:
        await tokens.put(event["id"])

    ctx = PipelineContext(session_id=_SID)
    ctx[TURN_STREAM_ID] = stream_id
    asking = asyncio.create_task(
        interaction.ask_user([{"question": "要刪嗎？"}], _emit_event=emit, _ctx=ctx)
    )
    token = await asyncio.wait_for(tokens.get(), 5)
    if before_answer is not None:
        await before_answer()
    async with _client(_OWNER) as client:
        response = await client.post(f"/v1/ask_user/answer/{token}", json={"answers": answers})
    assert response.json()["status"] == "delivered"
    await asyncio.wait_for(asking, 5)


@pytest.mark.parametrize("answer", ["好", "不要，改成只刪 build"], ids=["option", "free_text"])
async def test_an_answer_counts(
    buffer: StreamBufferService, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    entry = await _stream(buffer)
    await _ask(buffer, monkeypatch, entry.stream_id, [[answer]])
    assert buffer.human_inputs(_SID, entry.stream_id) == 1


@pytest.mark.parametrize("answers", [[], [[]], [["  "]]])
async def test_a_blank_answer_does_not_count(
    buffer: StreamBufferService, monkeypatch: pytest.MonkeyPatch, answers: list[list[str]]
) -> None:
    entry = await _stream(buffer)
    await _ask(buffer, monkeypatch, entry.stream_id, answers)
    assert buffer.human_inputs(_SID, entry.stream_id) == 0


async def test_a_late_answer_does_not_count_on_the_next_stream(
    buffer: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = await _stream(buffer)
    newer: list[StreamEntry] = []

    async def replace_stream() -> None:
        newer.append(await _stream(buffer))

    await _ask(buffer, monkeypatch, entry.stream_id, [["好"]], before_answer=replace_stream)
    assert buffer.human_inputs(_SID, newer[0].stream_id) == 0


async def test_an_unknown_token_changes_nothing(
    buffer: StreamBufferService, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = await _stream(buffer)
    monkeypatch.setattr(ask_user_mod, "get_ask_user_store", AskUserStore)
    async with _client(_OWNER) as client:
        response = await client.post("/v1/ask_user/answer/nope", json={"answers": [["好"]]})
    assert response.json()["status"] == "unknown_token"
    assert buffer.human_inputs(_SID, entry.stream_id) == 0


# --- 資料庫的記號 ----------------------------------------------------------------


async def test_every_way_of_speaking_is_noted(
    buffer: StreamBufferService, noted: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """被 hook 擋下、太長的也算：人已經開口了."""
    entry = await _saved_stream(buffer)
    assert await _interject(entry.stream_id) == 201
    assert await _interject(entry.stream_id, "x" * 5000) >= 400
    await _ask(buffer, monkeypatch, entry.stream_id, [["不要"]])
    assert [call.args for call in noted.await_args_list] == [(_SID, None)] * 3
    await _ask(buffer, monkeypatch, entry.stream_id, [[" "]])  # 空白的回答不算
    assert await _interject(entry.stream_id, identity=_STRANGER) >= 400
    assert noted.await_count == 3


async def test_an_incognito_turn_writes_nothing(
    buffer: StreamBufferService, noted: AsyncMock
) -> None:
    entry = await _stream(buffer)
    assert await _interject(entry.stream_id) == 201
    noted.assert_not_awaited()


async def test_counted_before_the_database_answers(
    buffer: StreamBufferService, noted: AsyncMock
) -> None:
    """寫資料庫會讓出執行權：這一輪的計數要先記好；寫不進去也不擋人說話."""
    entry = await _saved_stream(buffer)
    seen: list[int | None] = []

    async def broken(_session_id: str, _speaker_id: str | None) -> None:
        seen.append(buffer.human_inputs(_SID, entry.stream_id))
        raise TimeoutError

    noted.side_effect = broken
    assert await _interject(entry.stream_id) == 201
    assert seen == [1]


def test_speaking_always_goes_through_one_place() -> None:
    """直接加計數的只有 ``human_voice`` 與串流自己（送新訊息：那句在對話裡看得到）."""
    source = Path(human_voice.__file__).resolve().parents[1]
    callers = {
        path.name
        for path in source.rglob("*.py")
        if "note_human_input(" in path.read_text(encoding="utf-8")
    }
    assert callers == {"human_voice.py", "stream_buffer_service.py"}
