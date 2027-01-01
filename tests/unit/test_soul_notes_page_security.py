"""他的記憶頁（ADR-0403）：只有這個靈魂的人類主人打得開、改得了；每位主人只看得到自己說的.

端點、身分閘、事實庫、還原的檢查都是真的（沙盒）；名冊與靈魂清單是編的。
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import jwt
import pytest
from memory_server.factual import PartKind
from src.core.exceptions import ErrorCode, ToukaException
from src.core.security import AuthSecretManager
from src.models.identity import AgentIdentity
from src.models.step_up import TotpCredential
from src.models.user import RefreshSession
from src.services import soul_notes_page
from src.utils import async_db
from src.utils.agent_spellings import owns
from src.utils.step_up_policy import seal_secret
from src.utils.time_utils import get_current_epoch

from tests.support.notes import change_note
from tests.support.notes_in_view import note
from tests.support.recall import sent
from tests.support.session_scope import ADMIN, DEBUG, HUMAN, A, C
from tests.support.session_scope import scope_db as scope_db
from tests.support.soul_notes import (
    AWAY,
    BACK,
    HER,
    HERS,
    HIM,
    MOVED,
    PAGE,
    RUN,
    page_of,
    press,
)
from tests.support.soul_notes import client as client
from tests.support.soul_notes import store as store
from tests.support.soul_notes import vector as vector

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import httpx
    from memory_server.factual import FactualStore

    Client = Callable[..., httpx.AsyncClient]

OLD_SPELLING = f"ToukaSoul{A.agent_id}"


def person(*souls: str, role: str = "normal") -> AgentIdentity:
    """一個人類帳號，名冊上寫著這幾個靈魂."""
    return AgentIdentity.for_role(HIM, role, is_human=True, owned_agents=[*souls])


def said(code: ErrorCode) -> dict[str, object]:
    """這種錯誤固定回的整份內容：多一個字都不行，不然看得出差別."""
    return {"detail": ToukaException(code).detail}


@pytest.fixture(autouse=True)
def his(scope_db: Any, store: FactualStore) -> str:
    """靈魂記著他說的一件；回編號."""
    return note(store, RUN, title="晨跑")


@pytest.fixture(params=[A.agent_id, OLD_SPELLING], ids=["正式的寫法", "舊寫法"])
def hers(scope_db: Any, store: FactualStore, request: pytest.FixtureRequest) -> str:
    """她也是這個靈魂的主人，說過一件事；回編號.

    名冊上有一位還是舊寫法時，不能當成沒有別的主人。
    """
    scope_db.users[1].owned_agents = [request.param]
    return note(store, HERS, by=HER.agent_id, title="婚禮", lasting="always")


def rows(store: FactualStore) -> list[dict[str, Any]]:
    return store.query_facts(A, include_archived=True)


# --- 誰打得開 ---

PROXIED = ADMIN.model_copy(
    update={"agent_id": A.agent_id, "is_human": False, "owned_agents": [A.agent_id]}
)


@pytest.mark.parametrize(
    ("who", "soul"),
    [
        pytest.param(HUMAN, C.agent_id, id="別人的靈魂"),
        pytest.param(ADMIN, A.agent_id, id="不是主人的管理員"),
        pytest.param(PROXIED, A.agent_id, id="管理員代打"),
        pytest.param(A, A.agent_id, id="靈魂自己，也是主人代打的樣子"),
        pytest.param(DEBUG, A.agent_id, id="DebugAgent"),
        pytest.param(None, A.agent_id, id="沒登入"),
        pytest.param(HUMAN, "Nobody", id="沒有的靈魂"),
        pytest.param(person("Gone"), "Gone", id="名冊上有、已經刪掉的靈魂"),
        pytest.param(person("DebugAgent", role="admin"), "DebugAgent", id="不是靈魂"),
        pytest.param(HUMAN, A.agent_id.lower(), id="只差大小寫"),
    ],
)
async def test_everyone_else_gets_the_same_refusal(
    client: Client, store: FactualStore, his: str, who: AgentIdentity | None, soul: str
) -> None:
    before = rows(store)
    async with client(who) as web:
        answers = [
            await web.get(f"{PAGE}/{soul}"),
            await web.post(f"{PAGE}/{soul}/{his}", json=AWAY),
            await web.post(f"{PAGE}/{soul}/fact_none", json=AWAY),  # 有沒有這一件也看不出來
            await web.post(f"{PAGE}/{soul}/{his}", json={"action": "?"}),
        ]
    assert {one.status_code for one in answers} == {403}
    assert [one.json() for one in answers] == [said(ErrorCode.AUTH_PERMISSION_DENIED)] * 4
    assert rows(store) == before


@pytest.mark.parametrize("prefix", ["", "/v1"])
async def test_his_owner_opens_it_and_nothing_is_cached(
    client: Client, his: str, prefix: str
) -> None:
    page = f"{prefix}/ui/soul-notes/{A.agent_id}"
    async with client(HUMAN) as web:
        answers = [
            await web.get(page),
            *[await web.post(f"{page}/{his}", json=do) for do in (AWAY, BACK)],
        ]
    for one in answers:
        assert one.status_code == 200, one.text
        assert one.headers["Cache-Control"] == "no-store"
        assert [each["id"] for each in one.json()["notes"]] == [his]  # 做完回的也是整頁


@pytest.mark.parametrize("written", [A.agent_id, OLD_SPELLING])
@pytest.mark.parametrize("asked", [A.agent_id, OLD_SPELLING])
async def test_the_old_spelling_is_the_same_soul(
    client: Client, his: str, written: str, asked: str
) -> None:
    """名冊、舊的對話列都可能還是 ``ToukaSoul`` 開頭的寫法；管理員自己是主人時也一樣打得開."""
    for role in ("normal", "admin"):
        async with client(person(written, role=role)) as web:
            assert [one.id for one in (await page_of(web, asked)).notes] == [his]


def test_who_owns_what_is_compared_letter_by_letter() -> None:
    assert owns([OLD_SPELLING], A.agent_id)
    assert owns(["別的", A.agent_id], OLD_SPELLING)
    assert not owns([A.agent_id.lower()], A.agent_id)
    assert not owns([], A.agent_id)


# --- 兩位主人 ---


async def test_two_owners_each_see_only_their_own(client: Client, his: str, hers: str) -> None:
    """件數、標題、內容、眼前那一段，都看不出另一位說過什麼."""
    for who, own, theirs in ((HUMAN, his, (HERS, "婚禮", hers)), (HER, hers, (RUN, "晨跑", his))):
        async with client(who) as web:
            answer = await web.get(f"{PAGE}/{A.agent_id}")
            page = await page_of(web)
        assert [one.id for one in page.notes] == [own]
        assert not [word for word in theirs if word in answer.text]


async def test_what_the_other_one_noted_cannot_be_told_from_nothing(
    client: Client, store: FactualStore, hers: str
) -> None:
    """她的編號、換掉的那一句、不存在的：回的一字不差，什麼都沒動."""
    newer = change_note(store, A, hers, "她延到年底結婚", told_by=HER.agent_id)
    before = rows(store)
    async with client(HUMAN) as web:
        answers = [
            await web.post(f"{PAGE}/{A.agent_id}/{one}", json=do)
            for one in (hers, newer, "fact_none")
            for do in (AWAY, BACK)
        ]
    assert {one.status_code for one in answers} == {404}
    assert [one.json() for one in answers] == [said(ErrorCode.RESOURCE_NOT_FOUND)] * 6
    assert len({tuple(sorted(one.headers.items())) for one in answers}) == 1
    assert rows(store) == before


async def test_a_note_they_told_together_shows_each_only_their_half(
    client: Client, store: FactualStore, his: str, hers: str
) -> None:
    """同一件事一人說了一半：看不到前面那一句，也不能寫「補充」，那等於說前面還有."""
    half = store.add_part(
        A, hers, "他也會去婚禮", kind=PartKind.ADDED, thread=hers, told_by=HIM, origin="he_said"
    )["id"]
    async with client(HUMAN) as web:
        answer = await web.get(f"{PAGE}/{A.agent_id}")
        [mine, _] = (await page_of(web)).notes
        assert (mine.id, mine.ids) == (half, [half])
        assert [(one.id, one.joined) for one in mine.parts] == [(half, None)]
        assert HERS not in answer.text
        await press(web, half, AWAY)
    async with client(HER) as web:  # 他收的是他那一半
        [kept] = (await page_of(web)).notes
    assert (kept.ids, kept.away) == ([hers], False)


@pytest.mark.parametrize("spelling", [A.agent_id, OLD_SPELLING], ids=["正式的寫法", "舊寫法"])
async def test_notes_nobody_is_named_for_are_his_only_while_he_is_the_only_owner(
    client: Client, scope_db: Any, store: FactualStore, spelling: str
) -> None:
    """更新以前記的沒寫是誰說的：多了一位主人、又看不出是誰的，兩位都不列."""
    old = note(store, "他想換工作", by=None)
    async with client(HUMAN) as web:
        assert old in [one.id for one in (await page_of(web)).notes]
        scope_db.users[1].owned_agents = [spelling]
        assert old not in [one.id for one in (await page_of(web)).notes]
    async with client(HER) as web:
        assert (await page_of(web)).notes == []


async def test_an_old_note_goes_to_the_one_who_said_it(
    client: Client, hers: str, his: str, store: FactualStore
) -> None:
    """沒寫是誰說的，可是記它的那一則看得出是他送的：他看得到、收得起來，她看不到."""
    text = "他想換工作"
    tree = {"id": "u1", "role": "user", "content": text, "parentId": None}
    await async_db.session_service.upsert_session(
        "talk", "T", {"messages": {"u1": tree}, "currentId": "u1"},
        identity=A, owner_user_id=HIM, updatedAt=1000,
    )
    async with async_db.get_async_db() as db:
        await db.execute(*sent("talk", "u1", HIM, text))
        await db.commit()
    old = note(store, text, by=None, talk="talk")
    async with client(HUMAN) as web:
        assert {one.id for one in (await page_of(web)).notes} == {his, old}
        put = {one.id: one.away for one in (await press(web, old, AWAY)).notes}
    assert put == {his: False, old: True}
    async with client(HER) as web:
        assert [one.id for one in (await page_of(web)).notes] == [hers]


async def test_when_it_is_unclear_whose_they_are_nothing_is_shown(
    client: Client, store: FactualStore, his: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """和放在靈魂眼前的是同一個規則：那邊分不出來，這裡也不給."""
    monkeypatch.setattr(soul_notes_page, "teller_in_view", AsyncMock(return_value=None))
    before = rows(store)
    async with client(HUMAN) as web:
        answers = [
            await web.get(f"{PAGE}/{A.agent_id}"),
            await web.post(f"{PAGE}/{A.agent_id}/{his}", json=AWAY),
        ]
    assert [one.json() for one in answers] == [said(ErrorCode.AUTH_PERMISSION_DENIED)] * 2
    assert rows(store) == before


# --- 別的守門 ---


async def test_another_site_cannot_press_it_for_him(
    client: Client, store: FactualStore, his: str, caplog: pytest.LogCaptureFixture
) -> None:
    before = rows(store)
    async with client(HUMAN) as web:
        with caplog.at_level(logging.WARNING):
            blocked = await web.post(
                f"{PAGE}/{A.agent_id}/{his}", json=AWAY, headers={"Origin": "https://evil.example"}
            )
    assert blocked.status_code == 403
    assert "AUDIT" not in caplog.text
    assert rows(store) == before


async def test_pressing_asks_for_the_same_check_as_reading(
    client: Client, scope_db: Any, store: FactualStore, his: str
) -> None:
    """做完回的是整頁：打開了本人驗證的帳號，還沒驗證時看不到，也按不了."""
    now, secret, before = int(get_current_epoch()), AuthSecretManager.get_secret(), rows(store)
    sealed = seal_secret(secret, HIM, "S" * 32)
    scope_db.users[0].step_up.totp = TotpCredential(secret_sealed=sealed, created_at=now)
    claims = {"sub": HIM, "sid": "here", "type": "access", "iat": now, "exp": now + 600}
    scope_db.users[0].refresh_sessions = [
        RefreshSession(sid="here", jti="j", exp=now + 600, created_at=now, last_used_at=now)
    ]
    card = jwt.encode(claims, secret, algorithm="HS256")
    async with client(HUMAN) as web:
        web.headers["Authorization"] = f"Bearer {card}"
        answers = [
            await web.get(f"{PAGE}/{A.agent_id}"),
            *[await web.post(f"{PAGE}/{A.agent_id}/{his}", json=do) for do in (BACK, AWAY)],
        ]
    for one in answers:
        assert one.status_code == 403
        assert one.json()["detail"]["code"] == "AUTH_STEP_UP_REQUIRED"
        assert RUN not in one.text
    assert rows(store) == before


async def test_only_what_the_page_offers(client: Client, his: str) -> None:
    async with client(HUMAN) as web:
        for body in ({"action": "delete"}, {}):
            assert (await web.post(f"{PAGE}/{A.agent_id}/{his}", json=body)).status_code == 422


async def test_nothing_is_read_or_changed_during_a_restore(
    client: Client, store: FactualStore, his: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """還原到一半讀到的可能是備份裡的、也可能是空的：不能說成沒有記."""
    before = rows(store)
    mark = tmp_path / "restoring"
    mark.write_text("x", encoding="utf-8")
    monkeypatch.setattr(async_db, "get_restore_pending_path", lambda: mark)
    async with client(HUMAN) as web:
        answers = [
            await web.get(f"{PAGE}/{A.agent_id}"),
            *[await web.post(f"{PAGE}/{A.agent_id}/{his}", json=do) for do in (AWAY, BACK)],
        ]
    assert [one.status_code for one in answers] == [409] * 3
    assert rows(store) == before


async def test_the_log_says_who_did_what_but_not_what_it_says(
    client: Client, store: FactualStore, his: str, caplog: pytest.LogCaptureFixture
) -> None:
    newer = change_note(store, A, his, MOVED, told_by=HIM, title="晨跑的地方")
    async with client(HUMAN) as web:
        with caplog.at_level(logging.DEBUG):
            await page_of(web)
            await press(web, newer, AWAY)
            await web.post(f"{PAGE}/{A.agent_id}/x%0Aforged", json=AWAY)
    [line] = [one.getMessage() for one in caplog.records if "AUDIT" in one.getMessage()]
    for word in (HIM, A.agent_id, newer, "put_away"):
        assert word in line
    assert not [text for text in (RUN, MOVED, "晨跑") if text in caplog.text]
    assert not [one for one in caplog.records if "\nforged" in one.getMessage()]


async def test_a_mistake_inside_does_not_say_what_was_noted(
    client: Client, store: FactualStore, his: str, caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """例外的訊息裡可能有筆記的字：不進日誌，也不進回應."""

    def broken(*_args: Any, **_more: Any) -> None:
        raise ValueError(RUN)

    monkeypatch.setattr(store, "query_facts", broken)
    async with client(HUMAN) as web:
        with caplog.at_level(logging.DEBUG):
            answers = [
                await web.get(f"{PAGE}/{A.agent_id}"),
                await web.post(f"{PAGE}/{A.agent_id}/{his}", json=AWAY),
            ]
    assert [one.json() for one in answers] == [said(ErrorCode.PERSISTENCE_ERROR)] * 2
    assert RUN not in caplog.text


async def test_a_mistake_after_he_closed_the_page_does_not_say_it_either(
    his: str, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """頁面關掉之後才失敗的，由記憶工作者記日誌：也只有哪一種，沒有筆記的字."""
    started, closed = threading.Event(), threading.Event()

    def broken(*_args: Any, **_more: Any) -> None:
        started.set()
        closed.wait(30)
        raise ValueError(RUN)

    monkeypatch.setattr(soul_notes_page, "forget_note", broken)
    with caplog.at_level(logging.DEBUG):
        pressing = asyncio.create_task(soul_notes_page.act(A, HUMAN, his, "put_away"))
        try:
            assert await asyncio.to_thread(started.wait, 30)
        finally:
            pressing.cancel()
            closed.set()
        with pytest.raises(asyncio.CancelledError):
            await pressing
    assert "[MemoryWorker]" in caplog.text
    assert "ValueError" in caplog.text
    assert RUN not in caplog.text
