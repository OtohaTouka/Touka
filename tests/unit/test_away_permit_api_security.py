"""離開許可的三個端點與按停止（D4a-2，ADR-0374）：誰能開、開了立刻離開、停止之後不留下開著的.

經 HTTP 層，身分以 dependency override 注入；串流緩衝、許可服務換新的一份，SQLite 在 tmp_path，
使用者清單是假人，沒有真的行程可以收。那一輪的事實（``AwayTurn``）自己給；最後一段走真的「開始一輪」，
看哪些輪拿得到許可物件。
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import aiosqlite
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from src.adapters.schemas import OpenAIChatRequest
from src.models.away_permit import MAX_GOAL_CHARS, AwayPermitView
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.routers import away_permit as permit_router
from src.routers import proxy as proxy_router
from src.routers import ui_interjections, ui_sessions
from src.services import away_permits as service_module
from src.services.auto_reviewer import MAX_TOTAL_BLOCKS, BreakerScope
from src.services.identity_router import get_verified_identity
from src.utils import async_db, away_permits_db
from src.utils.away_permit import AWAY_PERMIT, AwayTurn, PermitHandle, away_turn
from src.utils.mcp_request_identity import GROUP_MODEL
from src.utils.presence import turn_lapsed
from src.utils.time_utils import get_current_epoch

from tests.support.away import (
    CHAT,
    GOAL,
    LISTED,
    NOW,
    OWNER,
    PROJECT,
    execute,
    install_service,
    permit_rows,
)
from tests.support.away import away as away
from tests.support.session_scope import ADMIN, HUMAN, A, seed
from tests.support.session_scope import scope_db as scope_db
from tests.support.web_turn import install_buffer, web_turn

if TYPE_CHECKING:
    from collections.abc import Callable

    from httpx import Response
    from src.services.stream_buffer_service import StreamBufferService, StreamEntry
    from src.utils.presence import TurnPresence

    from tests.support.away import Away

pytestmark = pytest.mark.asyncio

OTHER = AgentIdentity.for_role("other-human", "normal", is_human=True)
# 不是人類的身分：這段對話的靈魂、和主人同編號的靈魂、管理員用 X-Agent-ID 代打
SOUL_AS_OWNER = AgentIdentity.for_role(OWNER, "Owner", is_human=False)
ADMIN_AS_SOUL = AgentIdentity(agent_id=OWNER, human_role="admin", is_human=False)
BODY: dict[str, Any] = {"goal": GOAL, "max_total_usd": 10}


class Site:
    """三個端點、停止與「我先離開」；``turn`` 開一輪正在回覆的."""

    def __init__(self, away: Away, buffer: StreamBufferService) -> None:
        self.away, self.buffer = away, buffer
        self.entry: StreamEntry | None = None
        self.clock: TurnPresence | None = None
        self.ctx: dict[str, Any] = {}

    async def turn(self, **changes: Any) -> StreamEntry:
        settings = {"session_id": CHAT, "owner": HUMAN, "persistent": True,
                    "away": AwayTurn("Auto", BreakerScope(), A.agent_id), **changes}
        self.entry, self.clock, self.ctx = await web_turn(self.buffer, **settings)
        return self.entry

    async def ask(
        self, method: str, path: str = "away-permit", *, who: AgentIdentity = HUMAN,
        chat: str = CHAT, origin: str | None = None, **kwargs: Any,
    ) -> Response:
        app = FastAPI()
        for router in (permit_router.router, ui_interjections.router, ui_sessions.router):
            app.include_router(router, prefix="/v1")
        app.dependency_overrides[get_verified_identity] = lambda: who
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(
                method, f"/v1/ui/sessions/{chat}/{path}",
                headers={"Origin": origin} if origin else {}, **kwargs,
            )

    async def open(self, stream_id: str | None = None, **kwargs: Any) -> Response:
        body = {**BODY, **kwargs.pop("body", {})}
        if stream_id is None and self.entry is not None:
            stream_id = self.entry.stream_id
        return await self.ask("POST", params={"stream_id": stream_id}, json=body, **kwargs)

    async def stop(self, stream_id: str | None, **kwargs: Any) -> Response:
        params = {} if stream_id is None else {"stream_id": stream_id}
        return await self.ask("POST", "stop", params=params, **kwargs)

    async def still_open(self, chat: str = CHAT) -> list[str]:
        return [
            row["permit_id"] for row in await permit_rows()
            if row["session_id"] == chat and row["ended_at"] is None
        ]


@pytest.fixture
def site(away: Away, monkeypatch: pytest.MonkeyPatch) -> Site:
    install_service(monkeypatch, away.service)
    monkeypatch.setattr(ui_sessions, "process_registry", MagicMock())
    monkeypatch.setattr(ui_sessions, "terminate_processes", lambda *_a: 0)
    return Site(away, install_buffer(monkeypatch))


def why(response: Response) -> tuple[int, str, str | None]:
    detail = response.json()["detail"]
    return response.status_code, detail["code"], detail.get("reason")


# --- 開啟 ----------------------------------------------------------------------------------------


async def test_opening_starts_a_permit_and_leaves_at_once(site: Site) -> None:
    await site.turn()
    response = await site.open(body={"hours": 3, "max_rounds": 60})
    assert response.status_code == 201, response.text
    (row,) = await permit_rows()
    assert (row["goal"], row["max_total_usd"], row["max_rounds"]) == (GOAL, 10, 60)
    assert row["expires_at"] == (NOW + 3 * 3600) * 1000 and row["ended_at"] is None
    assert site.clock.left is True and turn_lapsed(site.ctx, get_current_epoch())
    shown = response.json()
    assert shown == {
        "goal": GOAL, "max_total_usd": 10.0, "max_rounds": 60, "spent_usd": 0.0,
        "opened_at": NOW, "expires_at": NOW + 3 * 3600, "ended_at": None, "ended_reason": None,
        "expires_in_seconds": 10800.0,
    }  # 帳號記號、專案世代、資料夾、許可編號都不給


async def test_the_seconds_left_come_from_the_server(site: Site) -> None:
    """還有多久由伺服器算，畫面不拿自己的時鐘比；結束了是 0，不會是負的."""

    async def left() -> float:
        return (await site.ask("GET")).json()["permit"]["expires_in_seconds"]

    await site.turn()
    opened = (await site.open(body={"hours": 3})).json()
    assert await left() == 10800
    site.away.now += 3600
    assert await left() == 7200
    assert (await site.ask("DELETE")).status_code == 200
    assert await left() == 0
    site.away.now = NOW + 3 * 3600 + 5  # 剛過期、還沒有人把它結束
    assert AwayPermitView.model_validate(opened).expires_in_seconds == 0


async def test_already_away_can_still_open(site: Site) -> None:
    entry = await site.turn()
    left = await site.ask("POST", "presence/leave", params={"stream_id": entry.stream_id})
    assert left.status_code == 200
    assert (await site.open()).status_code == 201


@pytest.mark.parametrize(
    "body",
    [
        {"goal": ""}, {"goal": "x" * (MAX_GOAL_CHARS + 1)}, {"goal": "做完\u200b"},
        {"max_total_usd": 0}, {"max_total_usd": 1001}, {"max_total_usd": "NaN"},
        {"hours": 0}, {"hours": 169}, {"max_rounds": 0}, {"max_rounds": 1001}, {"folder": "f"},
    ],
)
async def test_a_bad_request_opens_nothing(site: Site, body: dict[str, Any]) -> None:
    await site.turn()
    response = await site.open(body=body)
    assert why(response)[1] == "VALIDATION_ERROR", response.text
    assert await permit_rows() == [] and site.clock.left is False


async def test_not_listed_and_over_the_maximum(site: Site) -> None:
    await site.turn()
    over = await site.open(body={"max_total_usd": 21})
    assert why(over)[:2] == (422, "AWAY_PERMIT_OVER_MAXIMUM")
    assert over.json()["detail"]["maximum_usd"] == 20
    site.away.configure({"enabled": True, "accounts": {}})
    assert why(await site.open())[:2] == (403, "AWAY_PERMIT_NOT_ALLOWED")
    site.away.configure({**LISTED, "enabled": False})
    assert why(await site.open())[:2] == (403, "AWAY_PERMIT_NOT_ALLOWED")
    assert await permit_rows() == [] and site.clock.left is False


def _stopped() -> BreakerScope:
    scope = BreakerScope()
    scope.main.total = MAX_TOTAL_BLOCKS
    return scope


@pytest.mark.parametrize(
    ("turn", "reason"),
    [
        (None, "turn_not_supported"),  # 群聊、舊路徑、沒有許可物件的
        (lambda: AwayTurn("Auto", None, A.agent_id), "turn_not_supported"),
        (lambda: AwayTurn("Manual", BreakerScope(), A.agent_id), "turn_started_manual"),
        (lambda: AwayTurn("Auto", _stopped(), A.agent_id), "reviewer_stopped"),
    ],
)
async def test_a_turn_that_could_not_use_it_does_not_open(
    site: Site, turn: Callable[[], AwayTurn] | None, reason: str
) -> None:
    await site.turn(away=None if turn is None else turn())
    refused = (409, "AWAY_PERMIT_NOT_USABLE", reason)
    assert why(await site.open()) == refused
    assert (await site.ask("GET")).json()["blocked_reason"] == reason
    assert await permit_rows() == [] and site.clock.left is False  # 卡片不收、還算在場


@pytest.mark.parametrize(
    ("column", "value", "reason"),
    [("auth_level", "Manual", "needs_auto_mode"), ("project_id", None, "needs_project")],
)
async def test_the_conversation_has_to_be_ready(
    site: Site, column: str, value: str | None, reason: str
) -> None:
    await site.turn()
    statement = {"auth_level": "UPDATE user_sessions SET auth_level = ? WHERE id = ?",
                 "project_id": "UPDATE user_sessions SET project_id = ? WHERE id = ?"}[column]
    await execute(statement, value, CHAT)
    assert why(await site.open()) == (409, "AWAY_PERMIT_NOT_USABLE", reason)
    assert (await site.ask("GET")).json()["blocked_reason"] == reason


@pytest.mark.parametrize("_again", range(2))  # 第二次：上一次搶過的鎖不能留到這裡
async def test_two_at_once_open_one(site: Site, _again: int) -> None:
    await site.turn()
    answers = await asyncio.gather(site.open(), site.open())
    assert sorted(answer.status_code for answer in answers) == [201, 409]
    refused = next(answer for answer in answers if answer.status_code == 409)
    assert why(refused)[2] == "already_open"
    assert len(await site.still_open()) == 1
    assert (await site.ask("GET")).json()["blocked_reason"] == "already_open"


async def test_an_expired_permit_nobody_looked_at_is_replaced(site: Site) -> None:
    await site.turn()
    assert (await site.open(body={"hours": 1})).status_code == 201
    site.away.now += 3600
    assert (await site.open(body={"goal": "第二張"})).status_code == 201
    (row,) = await permit_rows()
    assert (row["goal"], row["ended_at"]) == ("第二張", None)


@pytest.mark.parametrize("who", [OTHER, ADMIN, A, SOUL_AS_OWNER, ADMIN_AS_SOUL])
@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
async def test_only_the_person_whose_conversation_it_is(
    site: Site, who: AgentIdentity, method: str
) -> None:
    entry = await site.turn()
    assert (await site.open()).status_code == 201
    kwargs = {"params": {"stream_id": entry.stream_id}, "json": BODY} if method == "POST" else {}
    response = await site.ask(method, who=who, **kwargs)
    assert response.status_code == 403, response.text
    assert GOAL not in response.text
    assert len(await site.still_open()) == 1


async def test_a_conversation_without_an_owner_is_nobodys(site: Site) -> None:
    await execute("UPDATE user_sessions SET owner_user_id = NULL WHERE id = ?", CHAT)
    for method in ("GET", "DELETE"):
        assert (await site.ask(method)).status_code == 403
        assert (await site.ask(method, chat="never-existed")).status_code == 404


async def test_another_site_cannot_open_or_close(site: Site) -> None:
    await site.turn()
    evil = "https://evil.example"
    assert (await site.open(origin=evil)).status_code == 403
    assert (await site.open()).status_code == 201
    assert (await site.ask("DELETE", origin=evil)).status_code == 403
    assert len(await site.still_open()) == 1


async def test_only_the_turn_that_is_replying_now(site: Site) -> None:
    entry = await site.turn()
    assert why(await site.open("not-this-turn"))[:2] == (404, "STREAM_NOT_FOUND")
    await site.buffer.finish(CHAT, stream_id=entry.stream_id)
    assert why(await site.open())[:2] == (404, "STREAM_NOT_FOUND")
    assert await permit_rows() == []


async def test_incognito_never_opens_even_with_a_real_conversation_id(site: Site) -> None:
    """無痕不查資料庫，對話編號是請求自己帶的；事實物件就算在也不算數."""
    await site.turn(persistent=False)
    assert why(await site.open()) == (409, "AWAY_PERMIT_NOT_USABLE", "turn_not_supported")
    assert site.clock.left is False
    site.buffer._streams.clear()
    await site.turn(persistent=False, owner=OTHER)  # 別人拿這個編號開自己的無痕
    assert (await site.open(who=OTHER)).status_code == 403
    assert await permit_rows() == [] and site.clock.left is False


@pytest.mark.parametrize("ending", ["finish", "cancel", "replaced"])
async def test_a_turn_that_ended_meanwhile_leaves_no_open_permit(
    site: Site, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    entry = await site.turn()
    real = away_permits_db.put

    async def put(db: aiosqlite.Connection, record: Any) -> None:
        await real(db, record)
        if ending == "replaced":
            await site.turn()
        else:
            await getattr(site.buffer, ending)(CHAT, stream_id=entry.stream_id)

    monkeypatch.setattr(away_permits_db, "put", put)
    assert why(await site.open(entry.stream_id))[:2] == (404, "STREAM_NOT_FOUND")
    assert await site.still_open() == []
    assert site.clock.left is False  # 被取代：新的那一輪不因此離開
    assert await site.away.ended() == (True, "stopped")


async def test_a_busy_database_is_an_error_code_not_a_permit(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await site.turn()

    async def busy(*_a: object) -> None:
        raise aiosqlite.OperationalError

    monkeypatch.setattr(away_permits_db, "read_state", busy)
    for response in (await site.open(), await site.ask("GET"), await site.ask("DELETE")):
        assert why(response)[:2] == (500, "PERSISTENCE_ERROR")
    assert site.clock.left is False
    # 「我先離開」不查許可：資料庫忙也照樣離開
    params = {"stream_id": site.entry.stream_id}
    assert (await site.ask("POST", "presence/leave", params=params)).status_code == 200
    assert site.clock.left is True


async def test_an_owner_check_that_cannot_be_read_has_its_code(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await site.turn()

    async def broken(_session_id: str) -> None:
        raise async_db.SessionPersistenceError

    monkeypatch.setattr(async_db.session_service, "session_binding", broken)
    for response in (await site.open(), await site.ask("GET"), await site.ask("DELETE")):
        assert why(response)[:2] == (500, "SESSION_SAVE_FAILED")
    assert await permit_rows() == []


async def test_an_error_after_it_was_written_leaves_nothing_usable(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """寫好之後那一輪沒了、結束又寫不進去：你看到的是失敗，這一張就不能留著用."""
    entry = await site.turn()

    async def busy(*_a: object) -> bool:
        raise aiosqlite.OperationalError

    with monkeypatch.context() as patched:
        patched.setattr(site.buffer, "note_owner_left", lambda *_a: None)
        patched.setattr(away_permits_db, "end", busy)
        assert why(await site.open(entry.stream_id))[:2] == (500, "PERSISTENCE_ERROR")
    assert await site.away.valid() is None
    assert await site.away.ended() == (True, "stopped")


# --- 看與結束 -------------------------------------------------------------------------------------


async def test_what_the_owner_sees_before_and_after(site: Site) -> None:
    empty = await site.ask("GET")  # 開了等於離開正在跑的那一輪：沒有在回覆就不能開
    waiting = {"blocked_reason": "no_active_turn", "maximum_usd": 20.0, "permit": None}
    assert empty.json() == waiting
    assert empty.headers["cache-control"] == "no-store"
    await site.turn()
    assert (await site.ask("GET")).json() == {**waiting, "blocked_reason": None}
    await site.open()
    rules = await site.away.valid()
    rules.meter.add(2.5)
    seen = (await site.ask("GET")).json()
    assert (seen["blocked_reason"], seen["permit"]["spent_usd"]) == ("already_open", 2.5)
    secrets = {"account_mark", "scope_token", "folder", "permit_id"}
    assert not secrets & seen["permit"].keys()
    closed = await site.ask("DELETE")
    assert closed.status_code == 200
    after = (await site.ask("GET")).json()
    assert after["blocked_reason"] is None  # 可以再開
    assert after["permit"]["ended_reason"] == "closed" and after["permit"]["ended_at"] == NOW
    assert (await site.ask("DELETE")).status_code == 200  # 沒有開著的也回成功
    assert await site.away.ended() == (True, "closed")


async def test_who_may_not_use_it_sees_why(site: Site) -> None:
    site.away.configure({"enabled": True, "accounts": {}})
    expected = {"blocked_reason": "not_allowed", "maximum_usd": None, "permit": None}
    assert (await site.ask("GET")).json() == expected
    site.away.config_unreadable()
    assert (await site.ask("GET")).json() == expected


async def test_closing_a_permit_leaves_the_turn_running_under_away_rules(site: Site) -> None:
    entry = await site.turn()
    await site.open()
    await site.ask("DELETE")
    assert site.buffer.is_stream_active(CHAT, entry.stream_id) and site.clock.left is True
    assert await site.away.valid() is None


# --- 按停止 ---------------------------------------------------------------------------------------


async def test_stopping_ends_the_permit(site: Site) -> None:
    entry = await site.turn()
    await site.open()
    assert (await site.stop(entry.stream_id)).status_code == 200
    assert await site.away.ended() == (True, "stopped")


async def test_stopping_with_an_old_stream_id_still_ends_it(site: Site) -> None:
    old = await site.turn()
    await site.turn()
    await site.open()
    assert why(await site.stop(old.stream_id))[:2] == (404, "STREAM_NOT_FOUND")
    assert await site.away.ended() == (True, "stopped")
    assert site.buffer.is_stream_active(CHAT, site.entry.stream_id)  # 別的那一輪不停


async def test_stopping_while_another_tab_starts_a_new_turn_ends_it(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """查權限的時候那一輪被換掉：編號對不上也一樣結束許可."""
    old = await site.turn()
    await site.open()
    service = async_db.session_service
    real = service.read_persistence_snapshot

    async def replaced(*args: Any) -> Any:
        found = await real(*args)
        await site.turn()
        return found

    monkeypatch.setattr(service, "read_persistence_snapshot", replaced)
    assert why(await site.stop(old.stream_id, who=OTHER))[0] == 403
    assert len(await site.still_open()) == 1  # 沒有權限的人不算
    assert why(await site.stop(site.entry.stream_id))[:2] == (404, "STREAM_NOT_FOUND")
    assert await site.away.ended() == (True, "stopped")
    assert site.buffer.is_stream_active(CHAT, site.entry.stream_id)


async def test_stopping_after_the_turn_is_gone_ends_it(site: Site) -> None:
    await site.turn()
    await site.open()
    site.buffer._streams.clear()  # 行程重開之後：只剩資料庫裡的許可
    assert (await site.stop(None)).status_code == 200
    assert await site.away.ended() == (True, "stopped")


async def test_stopping_before_the_stream_starts_ends_it(site: Site) -> None:
    await site.turn()
    await site.open()
    await site.buffer.finish(CHAT, stream_id=site.entry.stream_id)
    with site.buffer.pending_request(CHAT, HUMAN) as pending:
        assert (await site.stop(None)).status_code == 200
        assert pending.stopped is True
    assert await site.away.ended() == (True, "stopped")


async def test_opening_while_a_stop_waits_for_programs_leaves_nothing_open(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """停止在等行程收掉時剛好開了一張：取消那一輪之後再結束一次."""
    entry = await site.turn()
    opened: list[int] = []
    real = site.buffer.cancel

    async def cancel(session_id: str, **kwargs: Any) -> bool:
        opened.append((await site.open()).status_code)
        return await real(session_id, **kwargs)

    monkeypatch.setattr(site.buffer, "cancel", cancel)
    assert (await site.stop(entry.stream_id)).status_code == 200
    assert opened == [201] and await site.still_open() == []


async def test_the_permit_ends_while_the_programs_are_still_being_stopped(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """收行程可能要好幾秒：這段時間裡許可就不能再用了."""
    entry = await site.turn()
    await site.open()
    (meter,) = site.away.service._meters.values()

    def slowly(*_a: object) -> int:  # 在另一個執行緒
        until = time.monotonic() + 5
        while meter.ended is None and time.monotonic() < until:
            time.sleep(0.01)
        return int(meter.ended == "stopped")

    monkeypatch.setattr(ui_sessions, "terminate_processes", slowly)
    assert "terminated 1 " in (await site.stop(entry.stream_id)).json()["message"]


async def test_a_locked_database_does_not_hold_up_the_stop(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """許可的結束要等寫入鎖：收行程與取消那一輪不等它."""
    entry = await site.turn()
    await site.open()
    (meter,) = site.away.service._meters.values()
    killed: list[bool] = []
    monkeypatch.setattr(ui_sessions, "terminate_processes", lambda *_a: killed.append(True) or 0)
    async with aiosqlite.connect(async_db.get_db_path()) as holder:
        await holder.execute("BEGIN IMMEDIATE")
        stopping = asyncio.create_task(site.stop(entry.stream_id))
        async with asyncio.timeout(3):  # SQLite 等鎖是 5 秒
            while entry.status == "active" or meter.ended != "stopped":  # 還沒寫好就不能用了
                await asyncio.sleep(0.01)
        assert killed == [True] and not stopping.done()
        await holder.rollback()
    assert (await stopping).status_code == 200
    assert await site.away.ended() == (True, "stopped")


async def test_a_locked_database_does_not_hold_up_stopping_before_the_stream_starts(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await site.turn()
    await site.open()
    await site.buffer.finish(CHAT, stream_id=site.entry.stream_id)
    killed: list[bool] = []
    monkeypatch.setattr(ui_sessions, "terminate_processes", lambda *_a: killed.append(True) or 0)
    async with aiosqlite.connect(async_db.get_db_path()) as holder:
        await holder.execute("BEGIN IMMEDIATE")
        with site.buffer.pending_request(CHAT, HUMAN):
            stopping = asyncio.create_task(site.stop(None))
            async with asyncio.timeout(3):
                while not killed:
                    await asyncio.sleep(0.01)
            await holder.rollback()
            assert (await stopping).status_code == 200
    assert await site.away.ended() == (True, "stopped")


async def test_stopping_someone_elses_incognito_turn_does_not_touch_the_owner(site: Site) -> None:
    """無痕的對話編號是請求自己帶的：拿別人的編號開一輪無痕再停，結束不了他的許可."""
    await site.turn()
    await site.open()
    site.buffer._streams.clear()
    entry = await site.turn(owner=OTHER, persistent=False, away=None)
    assert (await site.stop(entry.stream_id, who=OTHER)).status_code == 200
    assert why(await site.stop("old", who=OTHER))[:2] == (404, "STREAM_NOT_FOUND")
    assert len(await site.still_open()) == 1


async def test_someone_else_cannot_stop_or_end_it(site: Site) -> None:
    entry = await site.turn()
    await site.open()
    for stream_id in (entry.stream_id, "old", None):
        assert (await site.stop(stream_id, who=OTHER)).status_code == 403
    assert len(await site.still_open()) == 1


async def test_a_failure_to_end_it_does_not_block_the_stop(
    site: Site, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    entry = await site.turn()
    await site.open()

    async def broken(*_a: object, **_k: object) -> None:
        raise aiosqlite.OperationalError

    monkeypatch.setattr(away_permits_db, "end", broken)
    assert (await site.stop(entry.stream_id)).status_code == 200
    assert not site.buffer.is_stream_active(CHAT, entry.stream_id)
    assert "away permit" in caplog.text


async def test_a_stop_without_a_permit_never_waits_for_the_write_lock(site: Site) -> None:
    entry = await site.turn()
    async with aiosqlite.connect(async_db.get_db_path()) as holder:
        await holder.execute("BEGIN IMMEDIATE")
        async with asyncio.timeout(4):  # SQLite 等鎖是 5 秒
            assert (await site.stop(entry.stream_id)).status_code == 200


async def test_another_conversations_permit_is_untouched(site: Site) -> None:
    await seed("second", A, project_id=PROJECT, auth_level="Auto")
    await site.away.open("second")
    entry = await site.turn()
    await site.open()
    await site.stop(entry.stream_id)
    assert await site.still_open("second") and not await site.still_open()


async def test_a_turn_without_the_facts_cannot_open(site: Site) -> None:
    """群聊、無痕、舊路徑沒有許可物件，串流上就沒有事實."""
    entry = await site.buffer.create(CHAT, identity=HUMAN)
    assert entry.away is None
    assert site.buffer.away_turn(CHAT, entry.stream_id) is None
    assert site.buffer.away_turn("never-existed", None) is None
    assert service_module.away_permits is site.away.service


# --- 哪些輪拿得到許可物件（開始一輪時放）-------------------------------------------------


async def _begin(
    who: AgentIdentity = HUMAN, *, model: str = A.agent_id, mode: str = "persistent"
) -> PipelineContext:
    """聊天端點驗完身分之後、進流程之前的那道檢查."""
    fields = {"mode": mode, "user_parent_id": "u", "assistant_node_id": "new"}
    if mode == "persistent":
        snapshot = await async_db.session_service.read_persistence_snapshot(CHAT, who)
        fields["revision"] = snapshot.revision
    request = OpenAIChatRequest(
        model=model, messages=[{"role": "user", "content": "做事"}], stream=True,
        session_id=CHAT, incognito=mode == "incognito", ui_persistence=fields,
    )
    ctx = PipelineContext()
    await proxy_router._authorize_ui_persistence(request, ctx, who)
    return ctx


async def test_the_owners_saved_turn_gets_the_object_even_without_a_permit(site: Site) -> None:
    """沒開許可也放：跑到一半才開的，這一輪才看得到."""
    ctx = await _begin()
    handle = ctx[AWAY_PERMIT]
    assert isinstance(handle, PermitHandle)
    assert (handle.session_id, handle.owner_id) == (CHAT, OWNER)
    ctx.update({"auth_level": "Auto", "identity": A})
    facts = away_turn(ctx)
    assert facts is not None and facts.mode == "Auto"
    assert await permit_rows() == []


@pytest.mark.parametrize("why_not", ["incognito", "group", "admin looking on"])
async def test_other_turns_do_not_get_it(site: Site, why_not: str) -> None:
    turn: dict[str, dict[str, Any]] = {
        "incognito": {"mode": "incognito"},
        "group": {"model": GROUP_MODEL},
        "admin looking on": {"who": ADMIN},
    }
    ctx = await _begin(**turn[why_not])
    assert ctx["ui_authorized"] is True  # 這一輪照樣能開始
    assert ctx.get(AWAY_PERMIT) is None and away_turn(ctx) is None


async def test_nobodys_conversation_does_not_give_it(site: Site) -> None:
    await execute("UPDATE user_sessions SET owner_user_id = NULL")
    ctx = await _begin(ADMIN)
    assert ctx.get(AWAY_PERMIT) is None
