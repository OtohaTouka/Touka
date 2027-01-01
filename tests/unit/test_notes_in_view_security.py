"""誰看得到靈魂眼前的筆記（ADR-0402）：只有他自己說過的，在他自己的對話裡.

走真的管線：真的事實庫、真的對話、真的端點，模型是假的；每一種說話方式看它真的收到什麼。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Final
from unittest.mock import AsyncMock

import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.main import app
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.routers import heartbeat
from src.services import memory_teller, notes_in_view, recall_talks, sliding_window_config
from src.services.auth_service import AuthService
from src.services.context_snapshot_service import get_context_snapshot
from src.services.running_commands import RUNS_FOR_KEY
from src.tools import subagent_tools
from src.tools.builtin import memory as gateway
from src.utils.async_db import session_service
from src.utils.session_scope import is_sns_channel

from tests.support import notes_in_view as ways
from tests.support.conversation_search import conversation_db as conversation_db
from tests.support.notes_in_view import ALLERGY, DINNER, everything, locked, note, notes_of
from tests.support.notes_in_view import notes_on as notes_on
from tests.support.recall import no_notes as no_notes
from tests.support.recall import recall_on as recall_on
from tests.support.recall import source
from tests.support.recall_web import MODEL
from tests.support.recall_web import web as web
from tests.support.session_scope import ADMIN, EMPTY, HUMAN, A, B, ui_save
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from memory_server.factual import FactualStore
    from src.models.user import User

    from tests.support.recall_web import Web

HIM: Final = HUMAN.agent_id
HER: Final = AgentIdentity.for_role(
    "other-human", "normal", is_human=True, owned_agents=[A.agent_id]
)
HERS: Final = "她下個月要結婚，先別告訴別人"
DINNER_TREE: Final = {"currentId": "n1", "rootId": "n1", "messages": {"n1": {
    "id": "n1", "role": "user", "content": DINNER, "parentId": None, "childrenIds": [],
}}}


@pytest.fixture
def told(no_notes: FactualStore, notes_on: None) -> FactualStore:
    """靈魂記著他說的一件、她說的一件、以前記的沒寫是誰說的一件."""
    note(no_notes, ALLERGY, lasting="always")
    note(no_notes, HERS, by=HER.agent_id, lasting="always")
    note(no_notes, "沒寫是誰說的那一件", by=None)
    return no_notes


@pytest.fixture
def both_own(scope_db: Any) -> None:
    """這個靈魂有兩位主人."""
    scope_db.users[1].owned_agents = [A.agent_id]


async def _hers(web: Web, sid: str = "hers") -> str:
    saved = await ui_save(sid, HER, messages=EMPTY, agent_id=A)
    assert saved.persistence.status == "saved"
    return sid


# --- 他自己的對話 ---


@pytest.mark.parametrize("way", [ways.page, ways.vscode, ways.api, ways.wakes],
                         ids=lambda one: one.__name__)
async def test_he_sees_what_he_told(
    web: Web, told: FactualStore, way: Callable[[Web], Awaitable[Any]]
) -> None:
    await web.open("talk")
    await way(web)
    seen = notes_of(web.sent[-1]) or ""
    assert ALLERGY in seen
    assert "她" not in everything(web.sent[-1])


async def test_two_owners_each_see_their_own(
    web: Web, told: FactualStore, both_own: None
) -> None:
    """換人說話：同一個靈魂，接連問同一句."""
    for _ in range(2):
        await ways.page(web, await web.open("talk"))
        his = everything(web.sent[-1])
        await web.ask(await _hers(web), DINNER, who=HER)
        hers = everything(web.sent[-1])
        assert ALLERGY in his and HERS not in his
        assert HERS in hers and ALLERGY not in hers
        assert "沒寫是誰說的" not in his + hers


async def test_an_old_note_goes_to_the_one_who_said_it(
    web: Web, told: FactualStore, both_own: None
) -> None:
    """更新以前記的：看叫它記的那一則是誰送的（和 1b 同一條規則）."""
    await web.ask(await web.open("before"), "我想離職")
    told.save_fact(A, "他想離職", source=source("before", "said-1", "我想離職"))
    await ways.page(web, await web.open("talk"))
    assert "他想離職" in (notes_of(web.sent[-1]) or "")
    await web.ask(await _hers(web), DINNER, who=HER)
    assert "他想離職" not in everything(web.sent[-1])


async def test_an_admin_who_does_not_own_it_sees_only_what_he_told(
    web: Web, told: FactualStore
) -> None:
    await ui_save("admins", ADMIN, messages=EMPTY, agent_id=A)
    await web.ask("admins", DINNER, who=ADMIN)
    assert notes_of(web.sent[-1]) is None  # 他什麼都沒說過：不露出別人有沒有
    note(told, "管理員說他喝茶", by=ADMIN.agent_id)
    notes_in_view._copies.clear()
    await web.ask("admins", DINNER, who=ADMIN)
    sent = everything(web.sent[-1])
    assert "管理員說他喝茶" in sent
    assert ALLERGY not in sent and HERS not in sent


# --- 看不到的地方 ---


async def _admin_in_his(web: Web) -> None:
    await web.ask(await web.open("his-other"), DINNER, who=ADMIN)


async def _wakes_for_someone_else(web: Web) -> None:
    await ways.wakes(web, **{RUNS_FOR_KEY: ADMIN.agent_id})


async def _machine(web: Web) -> None:
    """帶著靈魂自己的憑證來的：沒有人登入，分不出是誰."""
    await web.post({
        "model": A.agent_id, "stream": True, "messages": [{"role": "user", "content": DINNER}],
    }, who=A)


CLOSED_TO: Final = [
    _admin_in_his, _wakes_for_someone_else, _machine, ways.group_chat, ways.social_home,
    ways.social_channel,
]


@pytest.mark.parametrize("way", CLOSED_TO, ids=lambda one: one.__name__.strip("_"))
async def test_elsewhere_it_is_told_it_cannot_see_them(
    web: Web, told: FactualStore, way: Callable[[Web], Awaitable[Any]]
) -> None:
    await ways.page(web, await web.open("talk"))  # 他剛在同一段對話說過話，那一份還留著
    assert ALLERGY in (notes_of(web.sent[-1]) or "")
    await way(web)
    assert notes_of(web.sent[-1]) == notes_in_view.CLOSED
    assert ALLERGY not in everything(web.sent[-1])


@pytest.mark.parametrize("way", [ways.group_chat, ways.social_home, ways.social_channel],
                         ids=lambda one: one.__name__)
async def test_outside_it_does_not_even_open_the_store(
    web: Web, told: FactualStore, monkeypatch: pytest.MonkeyPatch,
    way: Callable[[Web], Awaitable[Any]],
) -> None:
    await web.open("talk")
    asked = AsyncMock(side_effect=AssertionError)
    monkeypatch.setattr(notes_in_view, "teller_in_view", asked)
    await way(web)
    assert notes_of(web.sent[-1]) == notes_in_view.CLOSED
    asked.assert_not_awaited()


@pytest.mark.parametrize("ctx", [
    {"sns_source": True}, {"mode": "group"}, {"human_principal_id": None},
], ids=str)
async def test_each_of_these_alone_is_enough(
    scope_db: Any, told: FactualStore, ctx: dict[str, Any]
) -> None:
    """就算哪天多帶了登入的人：外人看得到的地方照樣不放；沒有人登入的也不放."""
    request = SimpleNamespace(system="", messages=[])
    made = PipelineContext(**{"human_principal_id": HIM} | ctx)
    where = {"mode": ctx.get("mode", "chat"), "owner": HIM, "session_id": "talk"}
    await notes_in_view.put_in_view(request, A, made, **where, beside=(), keep=True)
    assert request.system == f"\n\n<own_notes>\n{notes_in_view.CLOSED}\n</own_notes>"
    assert made["notes_copy"] is None


async def test_a_shared_soul_waking_where_nobody_owns_it_stays_closed(
    web: Web, told: FactualStore, both_own: None
) -> None:
    """兩位都打得開同一段：真的叫醒，第一個脈衝的 ctx 還沒有對話編號；誰排的、誰按的都一樣."""
    await session_service.upsert_session("nobody", "t", DINNER_TREE, identity=A, updatedAt=1)
    session = await session_service.get_session_by_id("nobody")
    assert session and session["owner_user_id"] is None
    for person in (HIM, HER.agent_id, None):
        ctx = PipelineContext(**app.state.context)
        ctx[RUNS_FOR_KEY] = person
        assert ctx.get("session_id") is None
        for _ in range(2):
            await heartbeat._execute_single_pulse("nobody", A, MODEL, ctx, 1, 0.0, "")
            assert notes_of(web.sent[-1]) == notes_in_view.CLOSED
            assert not [one for one in (ALLERGY, HERS) if one in everything(web.sent[-1])]
    request = SimpleNamespace(system="", messages=[])  # 他自己在那一段裡說話也一樣
    await notes_in_view.put_in_view(
        request, A, PipelineContext(human_principal_id=HIM), mode="chat", owner=None,
        session_id="nobody", beside=(), keep=True,
    )
    assert notes_in_view.CLOSED in request.system


async def test_a_social_channels_own_talk_stays_closed_whoever_speaks_in_it(
    web: Web, told: FactualStore
) -> None:
    """靈魂在那段對話裡寫的字，外人下一則就會帶給模型：自己醒來、他從網頁說話都不放."""
    await ways.social_channel(web)
    channel = web.contexts[-1]["session_id"]
    assert is_sns_channel(channel)
    ctx = PipelineContext(**app.state.context)
    await heartbeat._execute_single_pulse(channel, A, MODEL, ctx, 1, 0.0, "")
    assert notes_of(web.sent[-1]) == notes_in_view.CLOSED
    request = SimpleNamespace(system="", messages=[])
    await notes_in_view.put_in_view(
        request, A, PipelineContext(human_principal_id=HIM), mode="chat", owner=HIM,
        session_id=channel, beside=(), keep=True,
    )
    assert notes_in_view.CLOSED in request.system


async def test_incognito_and_a_preview_have_nothing(web: Web, told: FactualStore) -> None:
    await web.open("talk")
    await ways.incognito(web)
    assert notes_of(web.sent[-1]) is None
    assert notes_in_view.CLOSED not in everything(web.sent[-1])
    shown = await get_context_snapshot(A, {
        **app.state.context, "session_id": "talk", "ui_authorized": True,
        "human_principal_id": HIM,
    })
    assert "<persona>" in shown["system_text"]
    assert "<own_notes>" not in shown["system_text"]
    assert ALLERGY not in str(shown)
    assert not notes_in_view._copies


async def test_a_subagent_has_nothing_and_keeps_nothing_warm(
    web: Web, told: FactualStore
) -> None:
    """派工時複製的是真的放過筆記的那一輪：它叫模型，不算那段對話的快取還熱著."""
    await ways.page(web, await web.open("talk"))
    parent = web.contexts[-1]
    assert parent["notes_copy"] is not None
    request = await subagent_tools._assemble_subagent_request(
        goal=DINNER, sub_identity=AgentIdentity.for_role("sub-1", "Subagent"),
        base_ctx=parent, model=MODEL,
    )
    assert ALLERGY not in str(request)
    assert "own_notes" not in str(request)
    child = parent.model_copy()
    child["subagent_run"] = True
    parent["notes_copy"].warm_until = 0
    notes_in_view.model_was_called(child, "Anthropic")
    assert parent["notes_copy"].warm_until == 0
    notes_in_view.model_was_called(parent, "Anthropic")
    assert parent["notes_copy"].warm_until > 0
    blank = SimpleNamespace(system="", messages=[])
    await notes_in_view.put_in_view(
        blank, A, child, mode="chat", owner=HIM, session_id="talk", beside=(), keep=True
    )
    assert blank.system == ""
    assert child["notes_copy"] is None


async def test_another_soul_does_not_get_them(web: Web, told: FactualStore) -> None:
    await web.ask(await web.open("with-b", B), DINNER, model=B.agent_id)
    assert ALLERGY not in everything(web.sent[-1])


# --- 分不出是誰、讀到一半 ---


async def test_when_it_cannot_tell_who_it_is_nobodys_copy_is_used(
    web: Web, told: FactualStore, both_own: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    await ways.page(web, await web.open("talk"))
    assert ALLERGY in (notes_of(web.sent[-1]) or "")

    def unreadable(_self: AuthService) -> list[User]:
        raise OSError

    monkeypatch.setattr(AuthService, "get_all_users", unreadable)
    context = PipelineContext(human_principal_id=HIM, session_id="talk")
    request = SimpleNamespace(system="", messages=[])
    await notes_in_view.put_in_view(
        request, A, context, mode="chat", owner=HIM, session_id="talk", beside=(), keep=True
    )
    assert notes_in_view.OPENING_FAILED in request.system


async def test_a_shared_soul_that_cannot_look_up_old_ones_uses_his_own_copy(
    web: Web, told: FactualStore, both_own: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """還原備份中分不出舊筆記是誰的：不照放新的，也不拿別人的；有他自己那一份就照用."""
    await ways.page(web, await web.open("talk"))
    first = notes_of(web.sent[-1])

    def restoring() -> None:
        raise ToukaException(ErrorCode.SYSTEM_RESTORE_IN_PROGRESS)

    note(told, "沒寫是誰說的另一件", by=None)
    monkeypatch.setattr(recall_talks, "refuse_during_restore", restoring)
    for person, seen in ((HIM, first), (HER.agent_id, notes_in_view.OPENING_FAILED)):
        context = PipelineContext(human_principal_id=person, session_id="talk")
        request = SimpleNamespace(system="", messages=[])
        await notes_in_view.put_in_view(
            request, A, context, mode="chat", owner=person, session_id="talk", beside=(),
            keep=True,
        )
        assert seen and seen in request.system


async def test_looking_up_old_ones_does_not_wait_for_the_memory_queue(
    web: Web, told: FactualStore, both_own: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """記憶工作者剛重開時可能排幾十秒：這一步只讀，不排那條隊."""

    async def never(*_a: Any, **_k: Any) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(memory_teller, "run_memory_job", never, raising=False)
    await ways.page(web, await web.open("talk"))
    assert ALLERGY in (notes_of(web.sent[-1]) or "")


# --- 標題、標籤裡的密碼 ---


@pytest.mark.parametrize("fields", [
    {"action": "save", "content": "他的網站", "title": "sk-ant-api03-" + "a1B2" * 12},
    {"action": "update", "fact_id": "f", "kind": "added", "content": "又一件",
     "title": "密碼是 hunter2Xy9"},
    # 拆成標題和本文兩邊，分開看都不像
    {"action": "save", "content": "hunter2Xy9", "title": "網站密碼"},
    {"action": "update", "fact_id": "f", "kind": "tidy", "title": "sk-ant-api03-" + "a1B2" * 12},
    {"action": "update", "fact_id": "f", "kind": "tidy", "tags": ["好的", "密碼是 hunter2Xy9"]},
], ids=lambda one: f"{one['action']}-{one.get('kind', '')}-{'tags' if 'tags' in one else 'title'}")
async def test_a_password_in_a_title_or_a_tag_is_not_kept(
    web: Web, no_notes: FactualStore, monkeypatch: pytest.MonkeyPatch, fields: dict[str, Any]
) -> None:
    await web.open("talk")
    stored = AsyncMock(return_value="stored")
    monkeypatch.setattr(gateway, "external_memory_tools", stored)
    where = {"identity": A, "session_id": "talk", "request_id": "r1",
             "_ctx": PipelineContext(human_principal_id=HIM, session_owner=HIM)}
    assert "looks_like_secret" in await gateway.memory_tools(**fields, **where)
    stored.assert_not_awaited()
    words = {"title": "他的網站"} if "title" in fields else {"tags": ["好的"]}
    assert await gateway.memory_tools(**fields | words, **where) == "stored"


async def test_the_store_is_not_held_up_for_others(told: FactualStore, scope_db: Any) -> None:
    """讀不到只等這麼久；設定關著時連問都不問."""
    context = PipelineContext(human_principal_id=HIM)
    with pytest.MonkeyPatch.context() as patch, locked(told):
        patch.setattr(sliding_window_config, "NOTES_IN_VIEW_BY_DEFAULT", False)
        request = SimpleNamespace(system="", messages=[])
        await asyncio.wait_for(notes_in_view.put_in_view(
            request, A, context, mode="chat", owner=HIM, session_id="talk", beside=(), keep=True
        ), 0.5)
    assert request.system == ""
