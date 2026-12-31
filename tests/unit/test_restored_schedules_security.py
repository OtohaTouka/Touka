"""還原帶回來的排程，打開排程頁時放回心跳（ADR-0150 補記）：沒有人確認過的一律不跑.

橋、ToukaHeartbeat、資料庫都是真的，在同一個程序裡；檔案都在 ``tmp_path``。
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import logging
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, Mock

import pytest
from src.core.exceptions import ToukaException
from src.models.heartbeat_schedule import HeartbeatSchedule
from src.models.identity import AgentIdentity
from src.services import (
    agent_leftovers,
    heartbeat_schedule_bridge,
    mission_boards,
    restored_schedules,
    schedule_book,
)
from src.services.heartbeat_schedule_bridge import HeartbeatScheduleBridge
from src.services.resource_manager import resource_manager
from src.utils import schedules_db
from src.utils.async_db import get_async_db, guarded_db
from src.utils.time_utils import get_current_epoch_ms

from tests.support.schedule_bridge import ORIGIN, SERVICE_SECRET, auth, bridge_app

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["bridge_app"]

LIST = "/v1/heartbeat/schedules"
SOULS = {"Alice", "Bob", "Shared"}


def row(schedule_id: Any, soul: str = "Alice", **more: Any) -> dict[str, Any]:
    return {"id": schedule_id, "agent_id": soul, "init_prompt": "看信", "active": True, **more}


class Page:
    """排程頁：打開它、看現在心跳有什麼、還有什麼在等."""

    def __init__(self, app: Any) -> None:
        self.client, self.storage, self.requests, self.controls, _users = app

    def open(self, who: str = "alice") -> dict[str, bool]:
        """他看得到的排程，和各要不要確認；標頭的版本要是最新的，不然他接著按什麼都會被退."""
        answer = self.client.get(LIST, headers=auth(who))
        assert answer.status_code == 200, answer.text
        self.revision = answer.headers["ETag"]
        return {one["id"]: one["needs_confirm"] for one in answer.json()}

    def confirm(self, *ids: str, who: str = "alice") -> int:
        headers = {**auth(who), "If-Match": self.revision}
        return self.client.post(f"{LIST}/confirm", json={"ids": ids}, headers=headers).status_code

    def in_heartbeat(self) -> list[str]:
        return [one["id"] for one in self.storage.load_config()["schedules"]]


@pytest.fixture
def page(bridge_app: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Page:
    monkeypatch.setattr(restored_schedules, "place", lambda: tmp_path / "waiting" / "list.json")
    monkeypatch.setattr(
        mission_boards, "is_unclaimed", lambda identity, **_how: identity.agent_id not in SOULS
    )
    monkeypatch.setattr(agent_leftovers, "HEARTBEAT_EXTERNAL_URL", ORIGIN)
    monkeypatch.setattr(agent_leftovers, "HEARTBEAT_TOKEN", SERVICE_SECRET)
    return Page(bridge_app)


def restored(*rows: dict[str, Any]) -> None:
    """還原剛做完：清單在等，而且主程式一個排程都不認得（ADR-0400）."""
    restored_schedules.keep(list(rows))

    async def forget() -> None:
        async with guarded_db() as db:
            await schedules_db.forget_all(db)
            await db.commit()

    asyncio.run(forget())


def left() -> list[str]:
    return [str(one["id"]) for one in restored_schedules.waiting()]


async def _wakes(schedule_id: str, due_at: int) -> bool:
    """心跳到點來叫：這一個跑不跑."""
    storage = heartbeat_schedule_bridge.HeartbeatScheduleBridge(
        ORIGIN, SERVICE_SECRET, lambda _soul: True
    )
    (one,) = [one for one in (await storage.known())[0] if one.id == schedule_id]
    return await schedule_book.admit(schedule_book.content_of(one), due_at) is not None


def runs(schedule_id: str, due_at: int = 1) -> bool:
    return asyncio.run(_wakes(schedule_id, due_at))


# ── 放回去 ──────────────────────────────────────────────────────────────


def test_what_a_restore_brought_back_waits_for_someone_to_confirm(page: Page) -> None:
    restored(row("back", interval_minutes=45))

    assert page.open() == {"alice-job": True, "back": True}
    assert left() == []
    assert not restored_schedules.place().exists()
    assert not runs("back")
    (saved,) = [one for one in page.storage.load_config()["schedules"] if one["id"] == "back"]
    assert (saved["interval_minutes"], saved["init_prompt"], saved["active"]) == (45, "看信", True)

    assert page.confirm("back") == 200  # 這一次打開拿到的版本就能用
    assert runs("back", 2)


@pytest.mark.parametrize("origin", ["legacy", "page"])
def test_a_row_still_in_the_book_does_not_let_it_run(page: Page, origin: str) -> None:
    """本來就認得同一個編號、內容也一樣：還原回來的還是要再確認."""
    restored(row("back"))
    one = HeartbeatSchedule.model_validate(row("back"))
    person = "alice" if origin == "page" else None

    async def known_before() -> None:
        async with guarded_db() as db:
            now = schedule_book.content_of(one)
            how = {"origin": origin, "person_id": person, "state": "on"}
            await schedules_db.save(db, now._replace(**how))
            await db.commit()

    asyncio.run(known_before())

    assert page.open()["back"] is True
    assert not runs("back")


def test_a_database_that_never_copied_the_old_ones_asks_too(page: Page) -> None:
    """第一次打開就有等著的：先記好「更新前就有的」，放回去的不能混進去."""
    restored_schedules.keep([row("back")])

    assert page.open() == {"alice-job": False, "back": True}
    assert not runs("back")
    assert runs("alice-job")


def test_bringing_back_notes_the_old_ones_first_by_itself(page: Page) -> None:
    """不靠呼叫的人先讀過一次：這一步自己就要先記好."""
    restored_schedules.keep([row("back")])

    asyncio.run(HeartbeatScheduleBridge(ORIGIN, SERVICE_SECRET, lambda _soul: True)._bring_back())

    assert page.open() == {"alice-job": False, "back": True}
    assert not runs("back")


def test_an_older_heartbeat_gets_nothing(page: Page, caplog: pytest.LogCaptureFixture) -> None:
    """它叫醒時不說是哪一個排程，主程式擋不住：整份留著，等它更新."""
    restored(row("back"))
    page.controls["status_reply"] = {"json": {"status": "ok"}}
    with caplog.at_level(logging.WARNING):
        assert page.open() == {"alice-job": True}
    assert left() == ["back"]
    assert "Heartbeat is too old" in caplog.text

    page.controls.clear()
    assert page.open() == {"alice-job": True, "back": True}


def test_what_heartbeat_already_has_is_left_alone(page: Page) -> None:
    before = page.storage.load_config()["schedules"][0]
    restored(row("alice-job", interval_minutes=1, init_prompt="舊的"), row("back"))

    page.open()

    assert page.storage.load_config()["schedules"][0] == before
    assert page.in_heartbeat() == ["alice-job", "bob-job", "back"]


def test_anyone_who_opens_the_page_brings_them_all_back_but_sees_only_their_own(
    page: Page,
) -> None:
    restored(row("for-alice"), row("for-bob", "Bob"))

    assert page.open("alice") == {"alice-job": True, "for-alice": True}
    assert left() == []
    assert page.open("bob") == {"bob-job": True, "for-bob": True}


def test_a_break_in_the_middle_does_not_bring_back_what_was_deleted_since(page: Page) -> None:
    restored(row("first"), row("second"), row("third"))
    page.controls["before_mutation"] = lambda: page.controls.update(timeout=True)
    answer = page.client.get(LIST, headers=auth())
    assert answer.status_code != 200  # 心跳斷了，本來就看不到清單
    page.controls.clear()
    assert (page.in_heartbeat()[2:], left()) == (["first"], ["second", "third"])

    config = page.storage.load_config()
    kept = [one for one in config["schedules"] if one["id"] != "first"]
    page.storage.save_config({**config, "schedules": kept})  # 他刪掉了
    assert page.open() == {"alice-job": True, "second": True, "third": True}


def test_the_page_opens_when_only_bringing_back_fails(
    page: Page, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    restored(row("back"))
    real = HeartbeatScheduleBridge._request

    async def no_post(self: Any, method: str, *asked: Any, **how: Any) -> Any:
        if method == "POST":
            raise ToukaException(heartbeat_schedule_bridge.ErrorCode.HEARTBEAT_OUTCOME_UNKNOWN)
        return await real(self, method, *asked, **how)

    monkeypatch.setattr(HeartbeatScheduleBridge, "_request", no_post)
    with caplog.at_level(logging.WARNING):
        assert page.open() == {"alice-job": True}
    assert left() == ["back"]
    assert "HEARTBEAT_OUTCOME_UNKNOWN" in caplog.text


@pytest.mark.parametrize("trouble", [ValueError("Connection closed"), TypeError("a mistake")])
def test_trouble_that_is_not_about_the_schedule_does_not_lose_it(
    page: Page, monkeypatch: pytest.MonkeyPatch, trouble: Exception
) -> None:
    """資料庫一時不行也會丟 ``ValueError``：不能當成格式不對，把好的整份丟掉."""
    restored(row("one"), row("two"))
    with monkeypatch.context() as patched:
        patched.setattr(schedule_book, "put_back", AsyncMock(side_effect=trouble))
        assert page.open() == {"alice-job": True}
    assert left() == ["one", "two"]

    assert page.open() == {"alice-job": True, "one": True, "two": True}


@pytest.mark.parametrize("failure", [PermissionError("in use"), KeyError("never thought of")])
def test_the_page_opens_when_the_list_cannot_be_written(
    page: Page,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: Exception,
) -> None:
    """放回去了，清單卻改不了：頁面照開，下次打開也不會再放一次."""
    restored(row("back"))
    with monkeypatch.context() as patched, caplog.at_level(logging.WARNING):
        patched.setattr(restored_schedules, "keep", Mock(side_effect=failure))
        assert page.open() == {"alice-job": True, "back": True}
    assert type(failure).__name__ in caplog.text
    assert left() == ["back"]

    assert page.open() == {"alice-job": True, "back": True}
    assert left() == []


@pytest.mark.parametrize(
    "bad",
    [
        row("past", mode="once", once_datetime=1000),
        row("odd", interval_minutes="often"),
        row("only heartbeat minds", interval_minutes=5_000_000_000),
        row(["a", "list"]),
        row("nan", note=float("nan")),
        row("half a character", note="\ud800"),
        row("unknown-mode", mode="sometimes"),
        row(""),
        {"agent_id": "Alice"},
        row("nobody", ""),
        row("nobody", "Deleted"),
    ],
    ids=[
        "in the past",
        "number",
        "too far",
        "id is a list",
        "not a number",
        "half a character",
        "mode",
        "no id",
        "no id at all",
        "no soul",
        "soul is gone",
    ],
)
def test_one_that_cannot_come_back_does_not_block_the_rest(
    page: Page, bad: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    restored(row("before"), bad, row("back"))
    with caplog.at_level(logging.WARNING):
        assert page.open() == {"alice-job": True, "before": True, "back": True}
    assert left() == []
    assert "not brought back" in caplog.text
    assert "看信" not in caplog.text


def test_the_old_spelling_of_a_soul_that_is_still_here_comes_back(page: Page) -> None:
    restored(row("back", "ToukaSoulAlice"))

    page.open()

    assert "back" in page.in_heartbeat()


def test_when_it_cannot_tell_whether_the_soul_is_here_it_waits(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    restored(row("back"))

    def cannot_tell(_identity: AgentIdentity, **_how: Any) -> bool:
        raise ToukaException(heartbeat_schedule_bridge.ErrorCode.AGENT_ID_CHECK_FAILED)

    monkeypatch.setattr(mission_boards, "is_unclaimed", cannot_tell)
    assert page.open() == {"alice-job": True}
    assert left() == ["back"]


@pytest.mark.parametrize("content", ["{", "[]", '{"schedules": 3}', '{"schedules": [1, null]}'])
def test_a_damaged_list_does_not_break_the_page(page: Page, content: str) -> None:
    restored()
    resource_manager.write_file_text(restored_schedules.place(), content)

    assert page.open() == {"alice-job": True}
    assert restored_schedules.place().exists()


def test_what_only_we_may_say_is_not_sent(page: Page) -> None:
    """備份被人改過，寫著「已經確認過」：不送給心跳，也不影響要不要確認."""
    restored(row("back", person_id="alice", origin="page", needs_confirm=False, commands=True))

    assert page.open()["back"] is True
    (saved,) = [one for one in page.storage.load_config()["schedules"] if one["id"] == "back"]
    assert not {"person_id", "origin", "needs_confirm", "commands"} & set(saved)


def test_nothing_waiting_costs_nothing(page: Page) -> None:
    page.open()
    page.requests.clear()
    page.open()
    assert [one.method for one in page.requests] == ["GET"]


# ── 和別的改動一起發生 ──────────────────────────────────────────────────


def test_two_people_opening_the_page_do_not_get_in_each_others_way(page: Page) -> None:
    restored(row("one"), row("two", "Bob"), row("three"))

    async def both() -> None:
        await asyncio.gather(
            *(
                HeartbeatScheduleBridge(ORIGIN, SERVICE_SECRET, lambda _soul: True, who).list()
                for who in ("alice", "bob")
            )
        )

    asyncio.run(both())
    assert page.in_heartbeat() == ["alice-job", "bob-job", "one", "two", "three"]
    assert left() == []


@pytest.mark.parametrize("address", [ORIGIN, None], ids=["heartbeat is set", "no address"])
def test_a_deleted_soul_does_not_come_back(
    page: Page, address: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_leftovers, "HEARTBEAT_EXTERNAL_URL", address)
    restored(row("gone"), row("gone-too", "ToukaSoulAlice"), row("stays", "Bob"))

    asyncio.run(agent_leftovers._remove_schedules(AgentIdentity(agent_id="Alice")))

    assert left() == ["stays"]


def test_deleting_a_soul_waits_for_the_page_to_finish(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """放到一半時刪掉靈魂：後面的不會在刪完之後才放進去，也不會被寫回清單."""
    restored(row("one"), row("two"), row("bobs", "Bob"))
    keep, started = restored_schedules.keep, asyncio.Event()

    def slow(rows: list[dict[str, Any]]) -> None:
        keep(rows)
        started.set()

    real = HeartbeatScheduleBridge.known

    async def slower(self: Any) -> Any:
        await asyncio.sleep(0.05)
        return await real(self)

    async def both() -> None:
        monkeypatch.setattr(restored_schedules, "keep", slow)
        monkeypatch.setattr(HeartbeatScheduleBridge, "known", slower)
        opening = asyncio.create_task(
            HeartbeatScheduleBridge(ORIGIN, SERVICE_SECRET, lambda _soul: True, "alice").list()
        )
        await asyncio.wait_for(started.wait(), 10)
        await agent_leftovers._remove_schedules(AgentIdentity(agent_id="Alice"))
        await opening

    asyncio.run(both())
    assert page.in_heartbeat() == ["bob-job", "bobs"]
    assert left() == []


def test_nobody_calls_the_list_while_holding_the_lock() -> None:
    """``list`` 自己會拿這把鎖：握著的時候再呼叫它，會等到永遠."""
    for module in (heartbeat_schedule_bridge, agent_leftovers):
        for block in ast.walk(ast.parse(inspect.getsource(module))):
            if not isinstance(block, ast.AsyncWith) or "ONE_CHANGE_AT_A_TIME" not in ast.unparse(
                block.items[0]
            ):
                continue
            called = {
                one.func.attr
                for one in ast.walk(block)
                if isinstance(one, ast.Call) and isinstance(one.func, ast.Attribute)
            }
            assert "list" not in called


async def _saved() -> list[Any]:
    async with get_async_db() as db:
        return list(await db.execute_fetchall("SELECT * FROM schedule_orders"))


def test_bringing_back_puts_nobodys_name_on_them(page: Page) -> None:
    restored(row("back", mode="once", once_datetime=get_current_epoch_ms() + 3_600_000))
    page.open()
    assert asyncio.run(_saved()) == []
