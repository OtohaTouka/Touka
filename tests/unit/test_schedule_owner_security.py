"""排程是誰排的（ADR-0400）：真的排程頁端點、真的 ToukaHeartbeat，資料庫一個測試一個.

- 存檔的人就是排的人；只有停用不換人。確認一次一批，有一筆不行就整批不做。
- 存到一半當掉、Heartbeat 沒回話：不跑，或等內容全部對上才跑；不會用錯的人跑。
- 瀏覽器自稱的「誰排的」不收。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import httpx
import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.main import app
from src.models.heartbeat_schedule import HeartbeatSchedule
from src.routers import heartbeat as router
from src.services import heartbeat_schedule_bridge as bridge_module
from src.services import schedule_book
from src.utils import schedules_db
from src.utils.async_db import get_async_db
from src.utils.step_up_routes import ROUTE_LEVELS, StepUpLevel
from src.utils.time_utils import get_current_epoch_ms

from tests.support.schedule_bridge import (
    ORIGIN,
    SERVICE_SECRET,
    auth,
    bridge_app,
    revision,
    share,
)
from ToukaHeartbeat import awaken

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi.testclient import TestClient

__all__ = ["bridge_app"]

LIST = "/v1/heartbeat/schedules"
PLAN = {"id": "ours", "agent_id": "Shared", "init_prompt": "看信", "interval_minutes": 60}


class Page:
    """排程頁；帳號有 alice、bob（兩人都管得到 Shared）和管理員 admin."""

    def __init__(self, made: tuple[TestClient, Any, list, dict, Path]) -> None:
        self.client, self.storage, self.requests, self.controls, users_path = made
        share(users_path)

    def ask(self, method: str, path: str, who: str, body: Any = None) -> httpx.Response:
        headers = {**auth(who), "If-Match": revision(self.client, who)}
        return self.client.request(method, LIST + path, headers=headers, json=body)

    def save(self, who: str = "alice", **changes: Any) -> httpx.Response:
        return self.ask("POST", "", who, PLAN | changes)

    def confirm(self, who: str, *ids: str) -> httpx.Response:
        return self.ask("POST", "/confirm", who, {"ids": ids})

    def seen(self, who: str = "alice", schedule_id: str = "ours") -> tuple[str | None, bool]:
        """他看到是誰排的、要不要確認."""
        listed = self.client.get(LIST, headers=auth(who)).json()
        (row,) = [row for row in listed if row["id"] == schedule_id]
        return row["made_by"], row["needs_confirm"]

    def stored(self) -> dict[str, dict[str, Any]]:
        return {row["id"]: row for row in self.storage.load_config()["schedules"]}

    def edit_file(self, schedule_id: str, **changes: Any) -> None:
        """在別的地方改了 Heartbeat 的設定檔."""
        rows = self.stored()
        rows[schedule_id] = {**rows.get(schedule_id, {"id": schedule_id}), **changes}
        self.storage.save_config({**self.storage.load_config(), "schedules": [*rows.values()]})

    def runs_as(self, schedule_id: str = "ours") -> str | None:
        """現在到點會用誰的身分跑；不跑是 no."""
        now = schedule_book.content_of(HeartbeatSchedule(**self.stored()[schedule_id]))
        self.due = getattr(self, "due", 0) + 1
        booked = asyncio.run(schedule_book.admit(now, self.due))
        return booked.person_id if booked else "no"


@pytest.fixture
def page(bridge_app) -> Page:
    return Page(bridge_app)


async def _book() -> dict[str, schedules_db.Order]:
    async with get_async_db() as db:
        return await schedules_db.orders(db)


# ── 第一次更新 ──────────────────────────────────────────────────


def test_what_was_there_before_the_update_keeps_running(page: Page) -> None:
    """只抄一次、別人的也抄；之後才出現的要人確認。更新前就有的不說是誰排的."""
    page.edit_file("bob-job", active=False)
    assert page.seen("alice", "alice-job") == ("unknown", False)
    assert page.seen("bob", "bob-job") == ("unknown", False)
    assert page.runs_as("alice-job") is None
    page.edit_file("bob-job", active=True)
    page.edit_file("later", agent_id="Alice")
    assert page.seen("alice", "later") == (None, True)
    assert [page.runs_as(one) for one in ("alice-job", "bob-job", "later")] == [None, "no", "no"]


# ── 存檔 ───────────────────────────────────────────────────────


def test_whoever_saves_is_the_one_it_runs_for(page: Page) -> None:
    """別人排的只說是別人，不給名字."""
    saved = page.save()
    assert saved.status_code == 200, saved.text
    assert page.runs_as() == "alice"
    assert [page.seen(who) for who in ("alice", "bob", "admin")] == [
        ("you", False),
        ("other", False),
        ("other", False),
    ]
    assert "alice" not in page.client.get(LIST, headers=auth("bob")).text


def test_a_new_schedule_gets_its_number_from_touka(page: Page) -> None:
    saved = page.save(id=None)
    assert saved.status_code == 200, saved.text
    assert len(saved.json()["id"]) == 32
    assert page.runs_as(saved.json()["id"]) == "alice"


@pytest.mark.parametrize(
    ("change", "whose"),
    [
        ({"init_prompt": "寫信"}, "bob"),
        ({"interval_minutes": 5}, "bob"),
        ({"security_level": "full"}, "bob"),
        ({}, "bob"),
        ({"active": False}, "alice"),
        ({"active": False, "init_prompt": "寫信"}, "bob"),
    ],
)
def test_the_other_owner_takes_it_over_unless_he_only_stops_it(
    page: Page, change: dict[str, Any], whose: str
) -> None:
    page.save()
    assert page.save("bob", **change).status_code == 200
    book = asyncio.run(_book())["ours"]
    assert (book.person_id, book.content_by) == (whose, whose)
    assert page.runs_as() == ("no" if "active" in change else whose)
    assert not page.seen("bob")[1]


def test_turning_on_what_somebody_else_stopped_makes_it_his(page: Page) -> None:
    page.save()
    page.save("bob", active=False)
    assert page.seen("alice") == ("you", False)
    page.save("bob", active=True)
    assert page.runs_as() == "bob"


def test_what_the_browser_says_about_whose_it_is_is_dropped(page: Page) -> None:
    claimed = {
        "made_by": "other", "needs_confirm": False, "stopped_reason": None, "person_id": "bob",
        "origin": "legacy", "content_by": "bob", "commands": True, "commands_by": "bob",
    }  # fmt: skip
    assert page.save(**claimed).status_code == 200
    assert not set(claimed) & set(page.stored()["ours"])
    book = asyncio.run(_book())["ours"]
    assert (book.person_id, book.origin, book.content_by) == ("alice", "page", "alice")


@pytest.mark.parametrize("which", ["ours", "new"])
def test_the_words_kept_for_later_versions_cannot_be_typed_in(page: Page, which: str) -> None:
    """只改別的欄位、原本就是那樣的也一樣."""
    page.save()
    page.requests.clear()
    refused = page.save(id=which, init_prompt=f"{schedule_book.PLACEHOLDER}alice-job")
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "HEARTBEAT_SCHEDULE_INVALID"
    page.edit_file("ours", init_prompt=f"{schedule_book.PLACEHOLDER}alice-job")
    only_the_time = {"id": "ours", "agent_id": "Shared", "interval_minutes": 5}
    assert page.ask("POST", "", "alice", only_the_time).status_code == 422
    assert {request.method for request in page.requests} == {"GET"}


# ── 存到一半 ────────────────────────────────────────────────────


def _crash() -> None:
    raise RuntimeError


@pytest.mark.parametrize(
    ("where", "whose", "seen"),
    [
        ("before the book", "alice", ("other", False)),
        ("before Heartbeat", "no", (None, True)),
        ("after Heartbeat", "bob", ("you", False)),
    ],
)
def test_a_crash_while_saving_never_runs_it_for_the_wrong_person(
    page: Page, monkeypatch: pytest.MonkeyPatch, where: str, whose: str, seen: tuple
) -> None:
    page.save()
    with monkeypatch.context() as patch, pytest.raises(RuntimeError):
        if where == "before the book":
            patch.setattr(schedule_book, "begin", AsyncMock(side_effect=RuntimeError))
        elif where == "before Heartbeat":
            patch.setitem(page.controls, "before_mutation", _crash)
        else:
            patch.setattr(schedule_book, "settle", AsyncMock(side_effect=RuntimeError))
        page.save("bob", init_prompt="寫信", interval_minutes=5)
    assert page.runs_as() == whose
    assert page.seen("bob") == seen
    assert page.runs_as() == whose


@pytest.mark.parametrize("what", ["stop", "stop and more pulses", "delete"])
def test_a_crash_while_stopping_or_deleting_leaves_it_stopped(page: Page, what: str) -> None:
    """同一次存檔又改別的、又關掉也一樣：他按的是關掉."""
    page.save()
    page.controls["before_mutation"] = _crash
    with pytest.raises(RuntimeError):
        if what == "delete":
            page.ask("DELETE", "/ours", "bob")
        else:
            page.save("bob", active=False, pulse_count=3 if "more" in what else 1)
    page.controls.clear()
    assert page.runs_as() == "no"
    assert page.seen() == (None, True)


def test_a_crash_while_turning_it_on_does_not_vouch_for_it_later(page: Page) -> None:
    """按打開、還沒送到就當掉：Heartbeat 那邊還是停的，之後在別處打開要再問人."""
    page.save()
    page.save(active=False)
    page.controls["before_mutation"] = _crash
    with pytest.raises(RuntimeError):
        page.save(active=True)
    page.controls.clear()
    assert page.seen() == ("you", False)
    page.edit_file("ours", active=True)
    assert page.runs_as() == "no"
    assert page.seen() == (None, True)


def _no_answer() -> None:
    raise httpx.ReadTimeout("owned_timeout")


def test_no_answer_from_heartbeat_is_not_taken_as_not_saved(page: Page) -> None:
    """逾時不知道有沒有存：不回到原本那個人，也不跑."""
    page.save()
    page.controls["before_mutation"] = _no_answer
    lost = page.save("bob", init_prompt="寫信")
    assert lost.json()["detail"]["code"] == "HEARTBEAT_OUTCOME_UNKNOWN"
    assert page.runs_as() == "no"
    assert page.seen() == (None, True)


@pytest.mark.parametrize("what", ["save", "stop", "delete"])
def test_when_heartbeat_says_it_did_not_save_the_old_one_goes_on(page: Page, what: str) -> None:
    """剛好有人在別處改了清單：Heartbeat 拒絕，原本的照舊跑."""
    page.save()
    before = asyncio.run(_book())["ours"]
    page.controls["before_mutation"] = lambda: page.edit_file("alice-job", interval_minutes=7)
    if what == "delete":
        refused = page.ask("DELETE", "/ours", "bob")
    else:
        change = {"active": False} if what == "stop" else {"init_prompt": "寫信"}
        refused = page.save("bob", **change)
    assert refused.status_code == 409
    assert asyncio.run(_book())["ours"] == before
    assert page.runs_as() == "alice"


@pytest.mark.parametrize(
    ("said", "whose"),
    [
        ({"committed": False}, "alice"),
        ({"committed": True, "persisted": "OLD"}, "alice"),
        ({"committed": None, "persisted": "UNKNOWN"}, "no"),
        ({}, "no"),
    ],
)
def test_only_a_certain_answer_brings_the_old_one_back(
    page: Page, said: dict[str, Any], whose: str
) -> None:
    """存了又退回原本的也算確定沒存；說不清楚的不猜."""
    page.save()

    def failed() -> None:
        raise ToukaException(ErrorCode.HEARTBEAT_OUTCOME_UNKNOWN, **said)

    page.controls["before_mutation"] = failed
    assert page.save("bob", init_prompt="寫信").status_code >= 400
    assert page.runs_as() == whose


def test_a_new_one_heartbeat_refuses_leaves_nothing_behind(page: Page) -> None:
    refused = page.save(mode="once", once_datetime=1)
    assert refused.json()["detail"]["code"] == "HEARTBEAT_ONCE_IN_PAST"
    assert "ours" not in asyncio.run(_book())


def test_a_deleted_one_is_forgotten(page: Page) -> None:
    page.save()
    assert page.ask("DELETE", "/ours", "bob").status_code == 200
    assert "ours" not in asyncio.run(_book())


def test_two_people_saving_at_once_do_not_mix(page: Page, monkeypatch: pytest.MonkeyPatch) -> None:
    """一次做一個：後到的看到清單變了，要他重來；排的人是存進去的那一個."""
    page.save()
    now = revision(page.client)
    begin = schedule_book.begin

    async def slow_begin(one: HeartbeatSchedule, person_id: str, *, stop: bool) -> Any:
        before = await begin(one, person_id, stop=stop)
        if person_id == "alice":  # 第一個寫了一半：第二個這時候不能插進來
            await asyncio.sleep(0.3)
        return before

    monkeypatch.setattr(schedule_book, "begin", slow_begin)

    async def both() -> list[Any]:
        def save(who: str) -> Any:
            bridge = bridge_module.HeartbeatScheduleBridge(
                ORIGIN, SERVICE_SECRET, lambda _soul: True, who
            )
            plan = HeartbeatSchedule(**{**PLAN, "init_prompt": f"{who} 的"})
            return bridge.upsert(plan, now)

        return await asyncio.gather(save("alice"), save("bob"), return_exceptions=True)

    results = asyncio.run(both())
    assert [getattr(one, "status_code", 200) for one in results] == [200, 409]
    assert page.stored()["ours"]["init_prompt"] == "alice 的"
    assert page.runs_as() == "alice"


# ── 確認 ───────────────────────────────────────────────────────


@pytest.fixture
def strange(page: Page) -> Page:
    """兩個 Alice 管得到、Touka 不認得的，一個 Bob 的，一個好好的."""
    page.save()
    page.edit_file("strange", agent_id="Alice", init_prompt="看信")
    page.edit_file("ours", init_prompt="在別處改過")
    page.edit_file("of-bob", agent_id="Bob")
    return page


def test_one_confirmation_puts_all_of_them_under_his_name(strange: Page) -> None:
    assert [strange.runs_as(one) for one in ("strange", "ours")] == ["no", "no"]
    done = strange.confirm("alice", "strange", "ours")
    assert (done.status_code, done.json()) == (200, {"status": "confirmed"})
    assert [strange.runs_as(one) for one in ("strange", "ours")] == ["alice", "alice"]
    assert strange.seen("alice", "strange") == ("you", False)
    assert strange.runs_as("of-bob") == "no"


@pytest.mark.parametrize(
    ("ids", "status", "code"),
    [
        (["strange", "of-bob"], 404, "HEARTBEAT_SCHEDULE_NOT_FOUND"),
        (["strange", "nowhere"], 404, "HEARTBEAT_SCHEDULE_NOT_FOUND"),
        (["strange", "alice-job"], 409, "HEARTBEAT_REVISION_CONFLICT"),
        ([], 422, None),
    ],
)
def test_one_that_does_not_belong_there_stops_all_of_them(
    strange: Page, ids: list[str], status: int, code: str | None
) -> None:
    refused = strange.confirm("alice", *ids)
    assert refused.status_code == status
    if code:
        assert refused.json()["detail"]["code"] == code
    assert strange.runs_as("strange") == "no"


def test_confirming_needs_the_list_he_was_looking_at(strange: Page) -> None:
    """看過之後內容又變了：不記，請他重新看."""
    old = revision(strange.client)
    strange.edit_file("strange", init_prompt="剛剛又改了")
    url, body = f"{LIST}/confirm", {"ids": ["strange"]}
    stale = strange.client.post(url, headers={**auth(), "If-Match": old}, json=body)
    assert stale.json()["detail"]["code"] == "HEARTBEAT_REVISION_CONFLICT"
    assert strange.client.post(url, headers=auth(), json=body).status_code == 428
    assert strange.client.post(url, json=body).status_code == 401
    assert strange.runs_as("strange") == "no"


def test_confirming_is_verified_at_that_moment() -> None:
    """按一次驗證一次，不是每一筆."""
    key = "src.routers.heartbeat.confirm_human_heartbeat_schedules"
    assert ROUTE_LEVELS[key] is StepUpLevel.FRESH


def test_one_nobody_can_read_is_not_offered_for_confirmation(strange: Page) -> None:
    """之後的版本留下的：看不到要它做什麼，不能請人確認."""
    strange.edit_file("strange", init_prompt=f"{schedule_book.PLACEHOLDER}strange")
    assert strange.seen("alice", "strange")[1] is False
    assert strange.confirm("alice", "strange").status_code == 409


def test_one_that_will_not_come_again_is_not_asked_about(strange: Page) -> None:
    """時間過了的單次不用確認；還沒到的照問。沒確認過的都不跑."""
    now = get_current_epoch_ms()
    strange.edit_file("strange", mode="once", once_datetime=now - 1000)
    strange.edit_file("ours", mode="once", once_datetime=now + 3_600_000)
    assert [strange.seen("alice", one) for one in ("strange", "ours")] == [
        (None, False),
        (None, True),
    ]
    assert [strange.runs_as(one) for one in ("strange", "ours")] == ["no", "no"]
    assert strange.confirm("alice", "strange").status_code == 409


# ── 兩個服務都是真的 ─────────────────────────────────────────────


def test_the_first_wake_after_the_update_does_not_wait_for_itself(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Heartbeat 叫醒主程式，主程式回頭讀它的清單：不能互相等；抄好之後照舊跑."""
    asked: list[Any] = []

    async def checked(req: Any, *_rest: Any, booked: Any = None, **_kwargs: Any) -> dict[str, Any]:
        asked.append((req.agent_id.agent_id, booked and booked.person_id))
        return {"status": "accepted", "message": "", "session_id": "home"}

    monkeypatch.setattr(router, "_awaken_checked", checked)
    monkeypatch.setitem(page.controls, "proxy", app)
    monkeypatch.setattr(app.state, "context", None, raising=False)

    async def wake() -> int:
        service = awaken.get_schedule_service()
        service.initialize()
        (job,) = [job for job in service.scheduler.get_jobs() if "alice-job" in job.id]
        async with asyncio.timeout(5):
            return await job.func(*job.args, **job.kwargs)

    assert asyncio.run(wake()) == 202
    assert asked == [("Alice", None)]
    assert {one.origin for one in asyncio.run(_book()).values()} == {"legacy"}
