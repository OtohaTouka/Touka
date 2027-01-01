"""他的記憶頁（ADR-0403）：只有這個靈魂的人類主人打得開、改得了；別的都是同一個拒絕.

端點、身分閘、還原的檢查都是真的（沙盒）；名冊與靈魂清單是編的。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import httpx
import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.main import app
from src.models.identity import AgentIdentity
from src.models.soul_notes import SoulNotes
from src.services.identity_router import get_verified_identity
from src.utils import async_db
from src.utils.agent_spellings import owns

from tests.support.session_scope import ADMIN, DEBUG, HUMAN, A, C
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

pytestmark = pytest.mark.usefixtures("scope_db")

PAGE = "/v1/ui/soul-notes"
AWAY, BACK = {"action": "put_away"}, {"action": "bring_back"}
OLD_SPELLING = f"ToukaSoul{A.agent_id}"


def person(*souls: str, role: str = "normal") -> AgentIdentity:
    """一個人類帳號，名冊上寫著這幾個靈魂."""
    return AgentIdentity.for_role("scope-human", role, is_human=True, owned_agents=[*souls])


def said(code: ErrorCode) -> dict[str, object]:
    """這種錯誤固定回的整份內容：多一個字都不行，不然看得出差別."""
    return {"detail": ToukaException(code).detail}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Callable[..., httpx.AsyncClient]:
    def as_(who: AgentIdentity | None) -> httpx.AsyncClient:
        monkeypatch.setitem(app.dependency_overrides, get_verified_identity, lambda: who)
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    return as_


async def first_note(web: httpx.AsyncClient, soul: str = A.agent_id) -> str:
    seen = await web.get(f"{PAGE}/{soul}")
    assert seen.status_code == 200, seen.text
    return SoulNotes.model_validate(seen.json()).notes[0].id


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
    client: Callable[..., httpx.AsyncClient], who: AgentIdentity | None, soul: str
) -> None:
    async with client(HUMAN) as web:
        note = await first_note(web)
    async with client(who) as web:
        answers = [
            await web.get(f"{PAGE}/{soul}"),
            await web.post(f"{PAGE}/{soul}/{note}", json=AWAY),
            await web.post(f"{PAGE}/{soul}/fact_none", json=AWAY),  # 有沒有這一件也看不出來
            await web.post(f"{PAGE}/{soul}/{note}", json={"action": "?"}),
        ]
    assert {one.status_code for one in answers} == {403}
    assert [one.json() for one in answers] == [said(ErrorCode.AUTH_PERMISSION_DENIED)] * 4


@pytest.mark.parametrize("prefix", ["", "/v1"])
async def test_his_owner_opens_it_and_nothing_is_cached(
    client: Callable[..., httpx.AsyncClient], prefix: str
) -> None:
    page = f"{prefix}/ui/soul-notes/{A.agent_id}"
    async with client(HUMAN) as web:
        seen = await web.get(page)
        note = SoulNotes.model_validate(seen.json()).notes[0].id
        answers = [seen, *[await web.post(f"{page}/{note}", json=do) for do in (AWAY, BACK)]]
    for one in answers:
        assert one.status_code == 200, one.text
        assert one.headers["Cache-Control"] == "no-store"
        assert SoulNotes.model_validate(one.json()).notes  # 做完回的也是整頁


@pytest.mark.parametrize("written", [A.agent_id, OLD_SPELLING])
@pytest.mark.parametrize("asked", [A.agent_id, OLD_SPELLING])
async def test_the_old_spelling_is_the_same_soul(
    client: Callable[..., httpx.AsyncClient], written: str, asked: str
) -> None:
    """名冊、舊的對話列都可能還是 ``ToukaSoul`` 開頭的寫法；管理員自己是主人時也一樣打得開."""
    for role in ("normal", "admin"):
        async with client(person(written, role=role)) as web:
            assert await first_note(web, asked)


def test_who_owns_what_is_compared_letter_by_letter() -> None:
    assert owns([OLD_SPELLING], A.agent_id)
    assert owns(["別的", A.agent_id], OLD_SPELLING)
    assert not owns([A.agent_id.lower()], A.agent_id)
    assert not owns([], A.agent_id)


async def test_a_note_he_cannot_see_is_simply_not_there(
    client: Callable[..., httpx.AsyncClient],
) -> None:
    async with client(HUMAN) as web:
        answer = await web.post(f"{PAGE}/{A.agent_id}/fact_none", json=AWAY)
    assert answer.status_code == 404
    assert answer.json() == said(ErrorCode.RESOURCE_NOT_FOUND)


async def test_another_site_cannot_press_it_for_him(
    client: Callable[..., httpx.AsyncClient], caplog: pytest.LogCaptureFixture
) -> None:
    async with client(HUMAN) as web:
        target = f"{PAGE}/{A.agent_id}/{await first_note(web)}"
        with caplog.at_level(logging.WARNING):
            blocked = await web.post(target, json=AWAY, headers={"Origin": "https://evil.example"})
    assert blocked.status_code == 403
    assert "AUDIT" not in caplog.text


async def test_only_what_the_page_offers(client: Callable[..., httpx.AsyncClient]) -> None:
    async with client(HUMAN) as web:
        target = f"{PAGE}/{A.agent_id}/{await first_note(web)}"
        for body in ({"action": "delete"}, {}):
            assert (await web.post(target, json=body)).status_code == 422


async def test_nothing_is_read_or_changed_during_a_restore(
    client: Callable[..., httpx.AsyncClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """還原到一半讀到的可能是備份裡的、也可能是空的：不能說成沒有記."""
    async with client(HUMAN) as web:
        target = f"{PAGE}/{A.agent_id}/{await first_note(web)}"
        mark = tmp_path / "restoring"
        mark.write_text("x", encoding="utf-8")
        monkeypatch.setattr(async_db, "get_restore_pending_path", lambda: mark)
        answers = [await web.get(f"{PAGE}/{A.agent_id}"), await web.post(target, json=AWAY)]
    assert [one.status_code for one in answers] == [409, 409]


async def test_the_log_says_who_did_what_but_not_what_it_says(
    client: Callable[..., httpx.AsyncClient], caplog: pytest.LogCaptureFixture
) -> None:
    async with client(HUMAN) as web:
        with caplog.at_level(logging.DEBUG):
            page = SoulNotes.model_validate((await web.get(f"{PAGE}/{A.agent_id}")).json())
            note = page.notes[0]
            await web.post(f"{PAGE}/{A.agent_id}/{note.id}", json=AWAY)
            await web.post(f"{PAGE}/{A.agent_id}/x%0Aforged", json=AWAY)
    [line] = [one.getMessage() for one in caplog.records if "AUDIT" in one.getMessage()]
    for word in (HUMAN.agent_id, A.agent_id, note.id, "put_away"):
        assert word in line
    written = [text for one in page.notes for text in (one.title, *(p.text for p in one.parts))]
    assert written
    assert not [text for text in written if text and text in caplog.text]
    assert not [one for one in caplog.records if "\nforged" in one.getMessage()]
