"""離開許可的判斷（D4a-2，ADR-0374）：每次即時查、確定不成立才結束、不確定只拒絕這一次.

全部離線：SQLite 只在測試沙盒，不連任何供應商。這一步還沒有人把許可放進任何一輪。
"""

from __future__ import annotations

import ast
import asyncio
import copy
import json
import math
import re
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiosqlite
import pytest
import src.services.autonomy as autonomy_mod
from pydantic import ValidationError
from src.core.exceptions import ErrorCode, ToukaException
from src.models.autonomy import AwayPermitConfig
from src.models.away_permit import AwayPermitOpenRequest
from src.models.identity import AgentIdentity
from src.models.user import User
from src.services import away_permits as module
from src.services.auth_service import AuthService
from src.services.auto_reviewer import MAX_TOTAL_BLOCKS, BreakerScope
from src.services.autonomy import autonomy_service
from src.services.live_account import AccountUnknownError, live_person
from src.services.turn_spend import TurnSpend
from src.utils import async_db, away_permits_db
from src.utils.away_permit import (
    AWAY_PERMIT,
    AwayTurn,
    PermitHandle,
    PermitMeter,
    PermitRules,
    PermitUnknownError,
    away_turn,
    permit_rules,
    turn_may_use_permit,
)
from src.utils.presence import TURN_BREAKER_SCOPE, TURN_PRESENCE, TURN_STREAM_ID, TurnPresence

from tests.support.away import (
    CHAT,
    GOAL,
    LISTED,
    NOW,
    OTHER_PROJECT,
    OWNER,
    PROJECT,
    execute,
    permit_rows,
)
from tests.support.away import away as away
from tests.support.presence import fresh
from tests.support.session_scope import HUMAN, A, B, seed
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from tests.support.away import Away

HOUR = 3600.0
STREAM = "stream-1"


def _refused(caught: pytest.ExceptionInfo[ToukaException]) -> tuple[str, str | None]:
    detail: Any = caught.value.__dict__["detail"]
    return detail["code"], detail.get("reason")


# --- 開啟 -----------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_opened_permit_has_the_goal_the_folder_and_the_limits(away: Away) -> None:
    record = await away.open(hours=2, max_rounds=30)
    assert (record.goal, record.max_total_usd, record.max_rounds) == (GOAL, 10.0, 30)
    assert (record.opened_at, record.expires_at) == (NOW, NOW + 2 * HOUR)
    rules = await away.valid()
    assert rules is not None
    assert (rules.permit_id, rules.goal, rules.max_rounds) == (record.permit_id, GOAL, 30)
    assert (rules.folder, rules.max_usd) == (str(away.spaces.resolve() / PROJECT), 10.0)
    assert (rules.expires_at, rules.left_usd()) == (record.expires_at, 10.0)


@pytest.mark.asyncio
async def test_no_permit_no_rules_and_nobody_else_gets_them(away: Away, monkeypatch) -> None:
    def _not_needed(*_args: object) -> None:
        pytest.fail("the user file was read although there is no permit")

    with monkeypatch.context() as patched:
        patched.setattr(module, "live_person", _not_needed)
        assert await away.valid() is None
        assert await away.valid("never-existed") is None
    await away.open()
    await away.service.end(CHAT, "closed")
    with monkeypatch.context() as patched:
        patched.setattr(module, "live_person", _not_needed)
        assert await away.valid() is None  # 已經結束的也不用再查
    await away.open()
    assert await away.valid(owner="other-human") is None
    assert await away.ended() == (False, None)  # 問的人不對不算結束
    assert await away.valid() is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("section", "allowed"),
    [
        ({"enabled": False, "accounts": LISTED["accounts"]}, False),
        ({"enabled": True}, False),
        ({"enabled": True, "accounts": {"other-human": {}}}, False),
        ({"enabled": 1, "accounts": LISTED["accounts"]}, False),
        ({"enabled": True, "accounts": {OWNER: {}}}, True),
        (None, False),
    ],
)
async def test_only_a_listed_account_can_open_and_only_while_it_is_on(
    away: Away, section: Any, allowed: bool
) -> None:
    away.configure(section)
    if allowed:
        assert (await away.open()).permit_id
        return
    with pytest.raises(ToukaException) as refused:
        await away.open()
    assert _refused(refused) == ("AWAY_PERMIT_NOT_ALLOWED", None)
    assert await permit_rows() == []


@pytest.mark.asyncio
async def test_an_admin_needs_no_listing_but_the_switch(away: Away) -> None:
    away.owner.role = "admin"
    away.configure({"enabled": True, "accounts": {OWNER: {"max_total_usd": 1}}})
    away.owner.owned_agents = []  # 靈魂也不必是他的
    await away.open(max_total_usd=1000)  # 名單上的最大值不限制管理員
    assert (await away.valid()).max_usd == 1000
    away.configure({"enabled": False})
    assert await away.valid() is None
    assert await away.ended() == (True, "not_allowed")


@pytest.mark.asyncio
@pytest.mark.parametrize("trouble", ["users", "config"])
async def test_not_knowing_who_may_open_is_a_plain_no(away: Away, trouble: str) -> None:
    if trouble == "users":
        away.users.clear()
    else:
        away.config_unreadable()
    with pytest.raises(ToukaException) as refused:
        await away.open()
    assert _refused(refused) == ("AWAY_PERMIT_NOT_ALLOWED", None)
    assert await permit_rows() == []


@pytest.mark.asyncio
async def test_a_soul_with_the_owners_id_cannot_open_one(away: Away) -> None:
    with pytest.raises(ToukaException) as refused:
        await away.open(person=AgentIdentity.for_role(OWNER, "Owner"))
    assert _refused(refused) == ("AUTH_PERMISSION_DENIED", None)
    assert await permit_rows() == []


@pytest.mark.asyncio
async def test_more_than_the_accounts_maximum_is_refused(away: Away) -> None:
    with pytest.raises(ToukaException) as refused:
        await away.open(max_total_usd=20.01)
    assert _refused(refused)[0] == "AWAY_PERMIT_OVER_MAXIMUM"
    assert (await away.open(max_total_usd=20)).max_total_usd == 20


def _tripped() -> BreakerScope:
    scope = BreakerScope()
    scope.main.total = MAX_TOTAL_BLOCKS
    return scope


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("turn", "reason"),
    [
        (None, "turn_not_supported"),
        (AwayTurn("Auto", None, A.agent_id), "turn_not_supported"),
        (AwayTurn("Manual", BreakerScope(), A.agent_id), "turn_started_manual"),
        (AwayTurn("Auto", _tripped(), A.agent_id), "reviewer_stopped"),
    ],
)
async def test_a_turn_that_could_not_use_it_does_not_open_one(
    away: Away, turn: AwayTurn | None, reason: str
) -> None:
    with pytest.raises(ToukaException) as refused:
        await away.open(turn=turn)
    assert _refused(refused) == ("AWAY_PERMIT_NOT_USABLE", reason)
    assert await permit_rows() == []


@pytest.mark.asyncio
async def test_a_running_soul_that_is_not_the_conversations_does_not_open_one(away: Away) -> None:
    """靈魂甲還在回覆，對話已經改存成乙：開了會讓甲用、甲做完再留給乙."""
    same, other, nobody = (
        away_turn(_ctx(identity=soul, **{TURN_BREAKER_SCOPE: BreakerScope()}))
        for soul in (A, B, None)
    )
    for turn in (other, nobody):
        with pytest.raises(ToukaException) as refused:
            await away.open(turn=turn)
        assert _refused(refused) == ("AWAY_PERMIT_NOT_USABLE", "turn_not_supported")
        seen = await away.service.status(CHAT, OWNER, turn, replying=True)
        assert seen.blocked_reason == "turn_not_supported"
    assert await permit_rows() == []
    assert (await away.open(turn=same)).agent_id == A.agent_id


@pytest.mark.asyncio
async def test_an_old_conversation_with_the_prefixed_soul_name_can_open_one(away: Away) -> None:
    """舊對話的靈魂存成 ``ToukaSoul<編號>``，存檔時照原樣留著：是同一個靈魂，不是換了."""
    away.owner.role = "normal"
    await execute("UPDATE user_sessions SET agent_id = ?", f"ToukaSoul{A.agent_id}")
    await away.open()
    assert await away.valid() is not None
    away.owner.owned_agents = [B.agent_id]
    assert await away.valid() is None
    assert await away.ended() == (True, "account_changed")


@pytest.mark.asyncio
async def test_a_soul_that_is_no_longer_yours_is_refused_first(away: Away) -> None:
    """對話和專案還是他的、靈魂已經收走：畫面不能說可以開，上一張的紀錄也不能被蓋掉."""
    away.owner.role = "normal"
    first = await away.open()
    await away.service.end(CHAT, "closed")
    away.owner.owned_agents = [B.agent_id]
    turn = AwayTurn("Auto", BreakerScope(), A.agent_id)
    seen = await away.service.status(CHAT, OWNER, turn, replying=True)
    assert seen.blocked_reason == "not_allowed"
    with pytest.raises(ToukaException) as refused:
        await away.open()
    assert _refused(refused) == ("AWAY_PERMIT_NOT_ALLOWED", None)
    (row,) = await permit_rows()
    assert (row["permit_id"], row["ended_reason"]) == (first.permit_id, "closed")
    away.owner.role = "admin"  # 管理員不必擁有靈魂
    seen = await away.service.status(CHAT, OWNER, turn, replying=True)
    assert seen.blocked_reason is None


@pytest.mark.asyncio
async def test_a_breaker_that_only_tripped_in_a_row_does_not_stop_opening(away: Away) -> None:
    scope = BreakerScope()
    scope.main.consecutive = 3  # 開許可算一次人核准，會清掉
    assert (await away.open(turn=AwayTurn("YOLO", scope, A.agent_id))).permit_id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "code", "reason"),
    [
        ("UPDATE user_sessions SET auth_level = 'Manual'", "NOT_USABLE", "needs_auto_mode"),
        ("UPDATE user_sessions SET auth_level = 'SafeAuto'", "NOT_USABLE", "needs_auto_mode"),
        ("UPDATE user_sessions SET project_id = NULL", "NOT_USABLE", "needs_project"),
        ("UPDATE projects SET owner_user_id = 'other-human'", "NOT_USABLE", "needs_project"),
        ("UPDATE projects SET owner_user_id = NULL", "NOT_USABLE", "needs_project"),
        ("UPDATE projects SET root_path = '/old/version'", "NOT_USABLE", "needs_project"),
        # 只有專案的資料夾被改（同一個空間裡的另一個）：不能開成功又馬上結束
        (
            "UPDATE projects SET root_path = "
            "(SELECT p.root_path FROM projects AS p WHERE p.id = 'other-game')",
            "NOT_USABLE",
            "needs_project",
        ),
        ("UPDATE projects SET scope_token = NULL", "NOT_USABLE", "needs_project"),
        ("DELETE FROM projects", "NOT_USABLE", "needs_project"),
        ("UPDATE user_sessions SET owner_user_id = 'other-human'", "AUTH", None),
        ("UPDATE user_sessions SET owner_user_id = NULL", "AUTH", None),
        ("DELETE FROM user_sessions", "GONE", None),
    ],
)
async def test_what_the_conversation_must_be(
    away: Away, change: str, code: str, reason: str | None
) -> None:
    await execute(change)
    with pytest.raises(ToukaException) as refused:
        await away.open()
    names = {
        "NOT_USABLE": "AWAY_PERMIT_NOT_USABLE",
        "AUTH": "AUTH_PERMISSION_DENIED",
        "GONE": "SESSION_NOT_FOUND",
    }
    assert _refused(refused) == (names[code], reason)
    assert await permit_rows() == []


@pytest.mark.asyncio
async def test_a_project_outside_the_dedicated_space_does_not_count(away: Away, tmp_path) -> None:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    await execute("UPDATE projects SET root_path = ?, scope_root = ?", str(outside), str(outside))
    with pytest.raises(ToukaException) as refused:
        await away.open()
    assert _refused(refused) == ("AWAY_PERMIT_NOT_USABLE", "needs_project")
    turn = AwayTurn("Auto", BreakerScope(), A.agent_id)
    shown = await away.service.status(CHAT, OWNER, turn, replying=True)
    assert shown.blocked_reason == "needs_project"  # 畫面也不說可以開


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["folder", "back again", "other project", "mode", "account"])
async def test_a_change_between_the_checks_and_the_write_is_refused(
    away: Away, monkeypatch, change: str
) -> None:
    """資料夾是在交易之前查的：寫入前要和那時相同；帳號與開關寫完再查一次."""
    real = module.structural_scope
    moved = str(away.spaces / OTHER_PROJECT)
    statements = {
        "folder": "UPDATE projects SET root_path = ?1, scope_root = ?1 WHERE id = 'game'",
        "back again": "UPDATE projects SET scope_token = ?1 WHERE id = 'game'",
        "other project": "UPDATE user_sessions SET project_id = 'other-game' WHERE ?1 != ''",
        "mode": "UPDATE user_sessions SET auth_level = 'Manual' WHERE ?1 != ''",
    }

    def _changed_meanwhile(*args: Any) -> Any:
        if change == "account":
            away.owner.status = "suspended"
        else:
            asyncio.run(execute(statements[change], moved))  # 這裡在另一條執行緒
        return real(*args)

    monkeypatch.setattr(module, "structural_scope", _changed_meanwhile)
    with pytest.raises(ToukaException):
        await away.open()
    assert all(row["ended_at"] is not None for row in await permit_rows())
    monkeypatch.setattr(module, "structural_scope", real)
    assert await away.valid() is None


@pytest.mark.asyncio
async def test_a_second_permit_is_refused_until_the_first_is_over(away: Away) -> None:
    first = await away.open(hours=1)
    with pytest.raises(ToukaException) as refused:
        await away.open()
    assert _refused(refused) == ("AWAY_PERMIT_NOT_USABLE", "already_open")
    away.now += HOUR  # 到期了，沒有人查過，也沒有寫結束
    second = await away.open()
    assert second.permit_id != first.permit_id
    assert (await away.valid()).permit_id == second.permit_id


@pytest.mark.asyncio
async def test_two_tabs_at_once_open_only_one(away: Away) -> None:
    results = await asyncio.gather(*(away.open() for _ in range(4)), return_exceptions=True)
    opened = [item for item in results if not isinstance(item, BaseException)]
    assert len(opened) == 1
    assert {_reason_of(item) for item in results if isinstance(item, BaseException)} == {
        "already_open"
    }
    assert (await away.valid()).permit_id == opened[0].permit_id


def _reason_of(exc: BaseException) -> str | None:
    assert isinstance(exc, ToukaException), repr(exc)
    detail: Any = exc.__dict__["detail"]
    return detail.get("reason")


@pytest.mark.parametrize(
    "body",
    [
        {"goal": ""},
        {"goal": "  \n "},
        {"goal": "x" * 1001},
        {"goal": "delete\u200b everything"},
        {"goal": "a\u202eb"},
        {"goal": "a\ufe00b"},
        {"goal": "a\x00b"},
        {"max_total_usd": 0},
        {"max_total_usd": -1},
        {"max_total_usd": 1000.5},
        {"max_total_usd": math.inf},
        {"max_total_usd": math.nan},
        {"hours": 0},
        {"hours": 169},
        {"max_rounds": 0},
        {"max_rounds": 1001},
        {"permit_id": "mine"},
    ],
)
def test_a_request_out_of_range_is_refused_not_cut(body: dict[str, Any]) -> None:
    good = {"goal": GOAL, "max_total_usd": 10}
    request = AwayPermitOpenRequest(**good)
    assert (request.hours, request.max_rounds) == (12, 200)
    assert AwayPermitOpenRequest(**{**good, "goal": "第一行\n第二行"}).goal == "第一行\n第二行"
    with pytest.raises(ValidationError):
        AwayPermitOpenRequest(**{**good, **body})


@pytest.mark.parametrize("missing", ["goal", "max_total_usd"])
def test_the_goal_and_the_amount_are_required(missing: str) -> None:
    body = {"goal": GOAL, "max_total_usd": 10}
    del body[missing]
    with pytest.raises(ValidationError):
        AwayPermitOpenRequest(**body)


# --- 確定不成立：結束，改回來也不復活 -------------------------------------------------------------


def _set(sql: str, *params: str) -> Callable[[Away], Awaitable[object]]:
    return lambda _away: execute(sql, *params)


def _account(**changes: Any) -> Callable[[Away], Awaitable[object]]:
    async def _change(away: Away) -> None:
        for name, value in changes.items():
            setattr(away.owner, name, value)

    return _change


def _config(section: object) -> Callable[[Away], Awaitable[object]]:
    async def _change(away: Away) -> None:
        away.configure(section)

    return _change


async def _deleted(away: Away) -> None:
    away.users[:] = [user for user in away.users if user.id != OWNER]


async def _expired(away: Away) -> None:
    away.now += 12 * HOUR


_ENDINGS: dict[str, tuple[Any, Any, str]] = {
    # 名稱：（發生, 改回來, 原因）
    "other soul": (
        _set("UPDATE user_sessions SET agent_id = 'ScopeB'"),
        _set("UPDATE user_sessions SET agent_id = 'ScopeA'"),
        "conversation_changed",
    ),
    "soul deleted": (
        _set("UPDATE user_sessions SET agent_id = NULL"),
        _set("UPDATE user_sessions SET agent_id = 'ScopeA'"),
        "conversation_changed",
    ),
    "other owner": (
        _set("UPDATE user_sessions SET owner_user_id = 'other-human'"),
        _set("UPDATE user_sessions SET owner_user_id = ?", OWNER),
        "conversation_changed",
    ),
    "manual": (
        _set("UPDATE user_sessions SET auth_level = 'Manual'"),
        _set("UPDATE user_sessions SET auth_level = 'Auto'"),
        "manual_mode",
    ),
    "other project": (
        _set("UPDATE user_sessions SET project_id = ?", OTHER_PROJECT),
        _set("UPDATE user_sessions SET project_id = ?", PROJECT),
        "project_changed",
    ),
    "no project": (
        _set("UPDATE user_sessions SET project_id = NULL"),
        _set("UPDATE user_sessions SET project_id = ?", PROJECT),
        "project_changed",
    ),
    "project given away": (
        _set("UPDATE projects SET owner_user_id = 'other-human'"),
        _set("UPDATE projects SET owner_user_id = ?", OWNER),
        "project_changed",
    ),
    "folder moved": (
        _set("UPDATE projects SET scope_token = 'renewed'"),
        _set("UPDATE projects SET scope_token = 'token-game' WHERE id = 'game'"),
        "project_changed",
    ),
    "folder moved by an older version": (
        _set("UPDATE projects SET root_path = '/elsewhere'"),
        _set("UPDATE projects SET root_path = scope_root"),
        "project_changed",
    ),
    "password changed": (
        _account(password_changed_at=1),
        _account(password_changed_at=None),
        "account_changed",
    ),
    "logged out everywhere": (
        _account(tokens_revoked_at=1),
        _account(tokens_revoked_at=None),
        "account_changed",
    ),
    "suspended": (_account(status="suspended"), _account(status="active"), "account_changed"),
    "soul taken away": (
        _account(owned_agents=["ScopeB"]),
        _account(owned_agents=["ScopeA", "ScopeB"]),
        "account_changed",
    ),
    "account deleted": (_deleted, None, "account_changed"),
    "switched off": (
        _config({**LISTED, "enabled": False}),
        _config(LISTED),
        "not_allowed",
    ),
    "section gone": (_config({}), _config(LISTED), "not_allowed"),
    "taken off the list": (_config({"enabled": True}), _config(LISTED), "not_allowed"),
    "expired": (_expired, None, "expired"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", _ENDINGS)
@pytest.mark.parametrize("restart", [False, True])
async def test_every_ending_is_final(away: Away, name: str, restart: bool) -> None:
    happens, undone, reason = _ENDINGS[name]
    await away.open()
    assert await away.valid() is not None
    await happens(away)
    assert await away.valid() is None
    assert await away.ended() == (True, reason)
    if restart:
        away.restart()
    if undone is not None:
        await undone(away)
        assert await away.valid() is None
        assert await away.ended() == (True, reason)


@pytest.mark.asyncio
async def test_an_admin_who_is_demoted_loses_the_permit_unless_listed(away: Away) -> None:
    away.owner.role = "admin"
    await away.open()
    away.owner.role = "normal"
    assert await away.valid() is not None  # 還在名單上
    away.owner.role = "admin"
    away.configure({"enabled": True})
    assert await away.valid() is not None
    away.owner.role = "normal"
    assert await away.valid() is None
    away.owner.role = "admin"
    assert await away.valid() is None
    assert await away.ended() == (True, "not_allowed")


@pytest.mark.asyncio
async def test_the_last_second_still_counts(away: Away) -> None:
    await away.open(hours=1)
    away.now += HOUR - 1
    assert await away.valid() is not None
    away.now += 1
    assert await away.valid() is None


@pytest.mark.asyncio
async def test_time_that_passes_while_reading_the_account_counts(away: Away, monkeypatch) -> None:
    await away.open(hours=1)
    real = module.live_person

    def _slow(*args: Any) -> Any:
        away.now += HOUR
        return real(*args)

    monkeypatch.setattr(module, "live_person", _slow)
    assert await away.valid() is None
    assert await away.ended() == (True, "expired")


@pytest.mark.asyncio
@pytest.mark.parametrize("both", [False, True])
async def test_ending_by_hand_and_a_late_ending(away: Away, both: bool) -> None:
    old = await away.open()
    await away.service.end(CHAT, "stopped")
    assert await away.valid() is None
    assert await away.ended() == (True, "stopped")
    if both:
        await away.service.end(CHAT, "closed")  # 再按一次不改原因
        assert await away.ended() == (True, "stopped")
    new = await away.open()
    await away.service.end(CHAT, "expired", permit_id=old.permit_id)
    assert (await away.valid()).permit_id == new.permit_id
    await away.service.end("never-existed", "closed")


_MANUAL = "UPDATE away_permits SET ended_at = ?, ended_reason = 'manual_mode'"


class _Slow:
    """第一次讀帳號停在執行緒裡，等 ``go``."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.go, self.inside = threading.Event(), threading.Event()
        real = module.live_person

        def person(*args: Any) -> Any:
            if not self.inside.is_set():
                self.inside.set()
                assert self.go.wait(20)
            return real(*args)

        monkeypatch.setattr(module, "live_person", person)

    async def meanwhile(self, act: Callable[[], Awaitable[object]], away: Away) -> Any:
        """查到一半（等帳號）時做一件事，再讓它查完."""
        late = asyncio.create_task(away.valid())
        assert await asyncio.to_thread(self.inside.wait, 20)
        await act()
        self.go.set()
        return await late


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["closed", "stopped", "manual_mode", "spent"])
async def test_a_check_already_under_way_does_not_hand_out_an_ended_permit(
    away: Away, monkeypatch, how: str
) -> None:
    """等帳號的時候許可結束了、也回了成功：慢的那一次不能照舊的那一列放行."""
    await away.open()
    (await away.valid()).meter.add(3.0)
    held = await away.valid()  # 3 寫進資料庫了

    async def _ends() -> None:
        if how == "manual_mode":
            await execute(_MANUAL, int(NOW * 1000))
            return
        if how == "spent":
            held.meter.add(8.0)
            assert await away.valid() is None
        else:
            await away.service.end(CHAT, how)
        assert await away.ended() == (True, how)

    assert await _Slow(monkeypatch).meanwhile(_ends, away) is None


@pytest.mark.asyncio
async def test_an_ending_that_has_started_already_counts(away: Away, monkeypatch) -> None:
    """結束還沒寫好、最後一次讀到的還是開著：也不放行."""
    await away.open()
    real, held = away_permits_db.end, []

    async def _slow_write(*args: Any) -> bool:
        if not held:
            held.append("asking")
            held[0] = await away.valid()
        return await real(*args)

    monkeypatch.setattr(away_permits_db, "end", _slow_write)
    await away.service.end(CHAT, "closed")
    assert held[0] is None and await away.ended() == (True, "closed")


@pytest.mark.asyncio
async def test_it_expires_while_the_amount_waits_for_the_lock(away: Away, monkeypatch) -> None:
    await away.open(hours=1)
    (await away.valid()).meter.add(1.0)
    real = away_permits_db.save_spent

    async def _waits(*args: Any) -> bool:
        away.now += HOUR
        return await real(*args)

    monkeypatch.setattr(away_permits_db, "save_spent", _waits)
    assert await away.valid() is None
    assert await away.ended() == (True, "expired")


async def _busy(*_args: Any) -> bool:
    raise aiosqlite.OperationalError


@pytest.mark.asyncio
@pytest.mark.parametrize("busy", [None, "end", "read_state"])
async def test_opening_that_cannot_be_checked_leaves_nothing_usable(
    away: Away, monkeypatch, busy: str | None
) -> None:
    """寫好之後再查一次查不到：回錯誤，這一張不能留著用；結束寫不進去、連讀都讀不到也一樣."""
    real = away_permits_db.put

    async def _then_unreadable(*args: Any) -> None:
        await real(*args)
        away.config_unreadable()
        if busy:
            patched.setattr(away_permits_db, busy, _busy)

    with monkeypatch.context() as patched:
        away.monkeypatch = patched
        patched.setattr(away_permits_db, "put", _then_unreadable)
        with pytest.raises((ToukaException, aiosqlite.Error)):
            await away.open()
    away.configure(LISTED)
    assert await away.ended() == ((False, None) if busy else (True, "not_allowed"))
    assert await away.valid() is None  # 查的時候補寫
    assert await away.ended() == (True, "not_allowed")
    assert (await away.open()).permit_id  # 可以再開


@pytest.mark.asyncio
async def test_one_whose_ending_was_never_written_can_be_replaced(away: Away, monkeypatch) -> None:
    first = await away.open()
    with monkeypatch.context() as patched, pytest.raises(aiosqlite.Error):
        patched.setattr(away_permits_db, "end", _busy)
        await away.service.end(CHAT, "closed")
    second = await away.open()
    assert (await away.valid()).permit_id == second.permit_id != first.permit_id


@pytest.mark.asyncio
async def test_opening_and_ending_leave_a_line_in_the_log(away: Away, caplog) -> None:
    """誰、哪一段、哪一張、多少、到何時；為什麼結束、花了多少。目標不寫."""

    def _lines() -> list[str]:
        shown = [r for r in caplog.records if r.levelname == "WARNING"]  # 正式環境看得到的
        found = [r.getMessage() for r in shown if r.getMessage().startswith("AUDIT")]
        caplog.clear()
        assert GOAL not in "".join(found)
        return found

    first = await away.open(max_total_usd=7)
    (line,) = _lines()
    assert all(part in line for part in (OWNER, CHAT, first.permit_id, "7.0", "opened"))
    (await away.valid()).meter.add(2.5)
    await away.service.end(CHAT, "closed")
    (line,) = _lines()
    assert all(part in line for part in (CHAT, first.permit_id, "closed", "2.5"))
    await away.service.end(CHAT, "stopped")  # 已經結束：不多寫
    assert _lines() == []
    second = await away.open()
    _lines()
    await execute(_MANUAL, int(NOW * 1000))
    await away.open()  # 上一張的那一列會被換掉：在別處結束的，原因記在這裡
    (line,) = _lines()
    assert second.permit_id in line and "manual_mode" in line


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["expired", "closed"])
async def test_the_log_says_how_the_replaced_one_ended_when_its_row_does_not(
    away: Away, monkeypatch, caplog, how: str
) -> None:
    """到期了沒人看過，或結束寫不進資料庫：那一列被換掉時，原因與花費照現在知道的記."""
    first = await away.open()
    (await away.valid()).meter.add(2.5)
    if how == "expired":
        away.now += 13 * 3600
    else:
        with monkeypatch.context() as patched, pytest.raises(aiosqlite.Error):
            patched.setattr(away_permits_db, "end", _busy)
            await away.service.end(CHAT, "closed")
    assert await away.ended() == (False, None)
    caplog.clear()
    await away.open()
    (line,) = [r.getMessage() for r in caplog.records if "opened away permit" in r.getMessage()]
    assert line.endswith(f"replaced ('{first.permit_id}', '{how}', 2.5)")


# --- 不確定：這一次拒絕，不結束 -------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "trouble",
    ["users broken", "users missing", "restoring", "restore pending", "config unreadable",
     "section broken", "database"],
)  # fmt: skip
async def test_not_knowing_refuses_once_and_ends_nothing(
    away: Away, monkeypatch, trouble: str
) -> None:
    await away.open()
    with monkeypatch.context() as patched:
        away.monkeypatch = patched
        if trouble == "users broken":

            def _broken(_self: object) -> list[User]:
                raise ToukaException(ErrorCode.PERSISTENCE_ERROR)

            patched.setattr(AuthService, "get_all_users", _broken)
        elif trouble == "users missing":
            patched.setattr(AuthService, "get_all_users", lambda _self: [])
        elif trouble == "restoring":
            patched.setattr("src.services.live_account.restore_running", lambda: True)
        elif trouble == "restore pending":
            async_db.session_service.mark_restore_pending()
        elif trouble == "config unreadable":
            away.config_unreadable()
        elif trouble == "section broken":
            away.configure({**LISTED, "typo": 1})
        else:
            patched.setattr(away_permits_db, "_READ", "SELECT nothing FROM nowhere")
        assert await away.valid() is None
        with pytest.raises(PermitUnknownError):  # 和「沒有」分得出來
            await away.service.valid(CHAT, OWNER)
    if trouble == "restore pending":
        async_db.get_restore_pending_path().unlink()
    assert await away.ended() == (False, None)
    assert await away.valid() is not None


@pytest.mark.asyncio
async def test_a_settings_file_broken_by_hand_survives_a_restart(away: Away, tmp_path) -> None:
    """整份 JSON 壞掉、Touka 重開：許可這時不能用，修好就回來."""
    config_file = tmp_path / "autonomy.json"
    await away.open()
    away.restart()
    away.monkeypatch.setattr(autonomy_mod, "CONFIG_FILE", config_file)
    away.monkeypatch.setattr(autonomy_mod, "is_bootstrap_enabled", lambda: False)
    config_file.write_text('{"away_permit": {"enabled": tru', encoding="utf-8")
    autonomy_service._load_config()
    assert await away.valid() is None
    assert await away.ended() == (False, None)
    config_file.write_text(json.dumps({"away_permit": LISTED}), encoding="utf-8")
    autonomy_service._load_config()
    assert await away.valid() is not None


# --- 管理員改設定之後 -----------------------------------------------------------------------------


async def _second_chat(away: Away) -> None:
    await seed("second", B, project_id=OTHER_PROJECT, auth_level="YOLO")
    await away.open("second", soul=B)


@pytest.mark.asyncio
async def test_after_a_change_every_permit_that_no_longer_counts_is_ended(away: Away) -> None:
    await away.open()
    await _second_chat(away)
    await away.service.end_not_allowed()
    assert [row["ended_at"] for row in await permit_rows()] == [None, None]
    away.configure({**LISTED, "enabled": False})
    await away.service.end_not_allowed()
    away.configure(LISTED)  # 馬上再打開也不復活
    assert await away.valid() is None
    assert await away.valid("second") is None
    assert {row["ended_reason"] for row in await permit_rows()} == {"not_allowed"}


@pytest.mark.asyncio
async def test_one_that_cannot_be_checked_is_reported_and_the_rest_are_ended(
    away: Away, monkeypatch
) -> None:
    await away.open()
    await _second_chat(away)
    away.configure({**LISTED, "enabled": False})
    real, asked = module.live_person, []

    def _first_fails(*args: Any) -> Any:
        asked.append(args)
        if len(asked) == 1:
            raise AccountUnknownError
        return real(*args)

    monkeypatch.setattr(module, "live_person", _first_fails)
    assert await away.service.end_not_allowed() is False
    assert sorted(row["ended_at"] is None for row in await permit_rows()) == [False, True]
    assert await away.service.end_not_allowed()  # 再存一次就會重試
    assert all(row["ended_at"] is not None for row in await permit_rows())


@pytest.mark.asyncio
async def test_not_being_able_to_list_them_is_an_error_too(away: Away, monkeypatch) -> None:
    monkeypatch.setattr(away_permits_db, "_OPEN", "SELECT nothing FROM nowhere")
    assert await away.service.end_not_allowed() is False


# --- 花費 -----------------------------------------------------------------------------------------


async def _spent() -> float:
    (row,) = await permit_rows()
    return row["spent_usd"]


@pytest.mark.asyncio
async def test_what_a_turn_spends_is_saved_and_survives_a_restart(away: Away) -> None:
    await away.open()
    rules = await away.valid()
    rules.meter.add(3.5)
    assert rules.left_usd() == 6.5
    assert await _spent() == 0  # 只在記憶體
    again = await away.valid()
    assert again.meter is rules.meter  # 同一張許可同一個計數
    assert await _spent() == 3.5
    away.restart()
    assert (await away.valid()).left_usd() == 6.5


@pytest.mark.asyncio
@pytest.mark.parametrize("cost", [10.0, 12.0, math.nan, math.inf, -1.0])
async def test_spent_or_not_countable_ends_it_for_good(away: Away, cost: float) -> None:
    await away.open()
    rules = await away.valid()
    rules.meter.add(2.0)
    assert await away.valid() is not None
    rules.meter.add(cost - 2.0 if cost in {10.0, 12.0} else cost)
    assert rules.left_usd() == 0
    assert await away.valid() is None
    assert await away.ended() == (True, "spent")
    # 算不出來的不寫金額，留原本的；結束原因照樣寫
    assert await _spent() == (cost if cost in {10.0, 12.0} else 2.0)
    away.restart()
    assert await away.valid() is None


@pytest.mark.asyncio
async def test_an_amount_that_could_not_be_saved_is_kept_and_tried_again(
    away: Away, monkeypatch
) -> None:
    await away.open()
    rules = await away.valid()
    rules.meter.add(4.0)
    with monkeypatch.context() as patched:
        patched.setattr(away_permits_db, "_SAVE_SPENT", "UPDATE nowhere SET x = ?")
        assert (await away.valid()).left_usd() == 6.0
    assert await _spent() == 0
    rules.meter.add(6.0)
    with monkeypatch.context() as patched:
        patched.setattr(away_permits_db, "_END", "UPDATE nowhere SET x = ?")
        assert await away.valid() is None  # 結束寫不進去：這次一樣拒絕
    assert await away.ended() == (False, None)
    assert await away.valid() is None
    assert await away.ended() == (True, "spent")


@pytest.mark.asyncio
async def test_a_lower_maximum_counts_at_once(away: Away) -> None:
    await away.open(max_total_usd=10)
    rules = await away.valid()
    rules.meter.add(4.0)
    away.configure({"enabled": True, "accounts": {OWNER: {"max_total_usd": 5}}})
    lowered = await away.valid()
    assert (lowered.max_usd, lowered.left_usd()) == (5.0, 1.0)
    away.configure({"enabled": True, "accounts": {OWNER: {"max_total_usd": 4}}})
    assert await away.valid() is None
    assert await away.ended() == (True, "spent")


@pytest.mark.asyncio
async def test_a_lowered_maximum_stops_the_turn_even_if_the_ending_is_not_written(
    away: Away, monkeypatch
) -> None:
    monkeypatch.setattr("src.services.turn_spend.get_current_epoch", away.clock)
    await away.open(max_total_usd=10)
    clock, ledger = fresh(), TurnSpend(None)
    clock.left = True
    ledger.follow(await away.valid(), clock)
    (await away.valid()).meter.add(6.0)
    away.configure({"enabled": True, "accounts": {OWNER: {"max_total_usd": 5}}})
    with monkeypatch.context() as patched:
        patched.setattr(away_permits_db, "end", _busy)
        ledger.follow(await away.valid(), clock)
        assert ledger.reached()
    ledger.follow(await away.valid(), clock)
    assert ledger.reached() and await away.ended() == (True, "spent")
    assert await _spent() == 6.0  # 真正花的，不是無限大也不是 0


@pytest.mark.asyncio
async def test_ending_it_while_the_amount_is_being_saved_wins(away: Away, monkeypatch) -> None:
    await away.open()
    (await away.valid()).meter.add(1.0)
    real = away_permits_db.save_spent

    async def _ended_first(db: Any, *args: Any) -> bool:
        await execute("UPDATE away_permits SET ended_at = 1, ended_reason = 'closed'")
        return await real(db, *args)

    monkeypatch.setattr(away_permits_db, "save_spent", _ended_first)
    assert await away.valid() is None


def test_an_amount_that_is_not_a_number_is_all_spent() -> None:
    """計數不會給 NaN；真的拿到也不能因為比不出大小就放行."""
    owner = User(id=OWNER, email="a@example.com", hashed_password="unused", role="admin")  # noqa: S106
    permit = away_permits_db.PermitRecord(
        *(CHAT, "p1", "ScopeA", OWNER, owner.account_mark(), PROJECT, "t", "/f", GOAL, 10.0, 200),
        opened_at=NOW,
        expires_at=NOW + HOUR,
    )
    state = away_permits_db.PermitState(
        *(OWNER, "ScopeA", PROJECT, "Auto", OWNER, "t", "/f", "/f"), permit
    )
    config = AwayPermitConfig(enabled=True)
    assert module.ending(state, permit, owner, config, 9.99, NOW) is None
    assert module.ending(state, permit, owner, config, math.nan, NOW) == "spent"


def test_the_meter_only_goes_up() -> None:
    meter = PermitMeter(1.0)
    meter.add(0.5)
    assert meter.spent_usd == 1.5
    for bad in (-0.1, math.nan, -math.inf):
        broken = PermitMeter(1.0)
        broken.add(bad)
        assert broken.spent_usd == math.inf
        broken.add(1.0)
        assert broken.spent_usd == math.inf


# --- 給畫面看的 -----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_current_permit_shows_what_was_spent_and_why_it_ended(away: Away) -> None:
    assert await away.shown() is None
    opened = await away.open(hours=1)
    (await away.valid()).meter.add(2.5)
    shown = await away.shown()
    assert (shown.opened_at, shown.spent_usd, shown.ended_at) == (opened.opened_at, 2.5, None)
    away.now += HOUR
    shown = await away.shown()  # 看的時候才發現到期
    assert (shown.ended_reason, shown.ended_at) == ("expired", away.now)
    away.now += HOUR
    assert (await away.shown()).ended_at == away.now - HOUR  # 之後再看，時間不會變
    away.now += 30 * 24 * HOUR
    assert await away.shown() is None
    assert await permit_rows() == []  # 看的時候順手刪掉


@pytest.mark.asyncio
async def test_looking_while_unsure_shows_it_as_still_open(away: Away) -> None:
    await away.open()
    away.config_unreadable()
    assert (await away.shown()).ended_at is None


@pytest.mark.asyncio
async def test_one_that_ended_only_in_memory_is_not_shown_as_open(away: Away, monkeypatch) -> None:
    """結束寫不進資料庫的那一張已經不能用：畫面不能還說開著，也不能說「已經有一張」."""
    await away.open()
    monkeypatch.setattr(away_permits_db, "end", _busy)
    with pytest.raises(aiosqlite.Error):
        await away.service.end(CHAT, "closed")
    turn = AwayTurn("Auto", BreakerScope(), A.agent_id)
    seen = await away.service.status(CHAT, OWNER, turn, replying=True)
    assert await away.ended() == (False, None)  # 資料庫還是開著的
    assert (seen.permit.ended_reason, seen.permit.ended_at) == ("closed", away.now)
    assert seen.blocked_reason is None


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", [False, True])
async def test_a_new_owner_does_not_see_the_last_ones_permit(away: Away, ended: bool) -> None:
    """對話換了主人：上一位寫的目標不給這一位看."""
    await away.open()
    if ended:
        await away.service.end(CHAT, "closed")
    await execute("UPDATE user_sessions SET owner_user_id = ?", "somebody-else")
    seen = await away.service.status(CHAT, "somebody-else", None, replying=False)
    assert seen.permit is None


# --- 這一輪能不能用（純函式）----------------------------------------------------------------------


class _Handle(PermitHandle):
    def __init__(self, session_id: str = CHAT, owner_id: str = OWNER) -> None:
        self.session_id, self.owner_id = session_id, owner_id
        self.asked = 0

    async def rules(self, _ctx: Any) -> PermitRules | None:
        self.asked += 1
        return PermitRules("p1", GOAL, "/spaces/game", 200, 10.0, NOW + HOUR, PermitMeter(0.0))

    async def flush(self) -> None:
        return None


def _ctx(**changes: Any) -> dict[str, Any]:
    return {
        "session_id": CHAT,
        "identity": A,
        "resumable_stream": True,
        TURN_STREAM_ID: STREAM,
        "ui_requester": HUMAN,
        TURN_PRESENCE: TurnPresence(last_action_at=NOW, left=True),
        "incognito": False,
        "ui_persistent_turn": True,
        "auth_level": "Auto",
        AWAY_PERMIT: _Handle(),
        **changes,
    }


_SOMEONE = AgentIdentity.for_role("other-human", "normal", is_human=True)
_NOT_THIS_TURN: dict[str, dict[str, Any]] = {
    "subagent": {"subagent_run": True},
    "dispatch": {"dispatch_run": True},
    "heartbeat": {"heartbeat_run": True},
    "no stream": {TURN_STREAM_ID: None},
    "not resumable": {"resumable_stream": False},
    "no person": {"ui_requester": None},
    "the soul itself": {"ui_requester": AgentIdentity.for_role(OWNER, "Owner")},
    "an admin acting as a soul": {
        "ui_requester": AgentIdentity(agent_id=OWNER, human_role="admin", is_human=False),
        "human_principal_id": OWNER,
    },
    "still here": {TURN_PRESENCE: TurnPresence(last_action_at=NOW)},
    "incognito": {"incognito": True},
    "incognito unknown": {"incognito": None},
    "not saved": {"ui_persistent_turn": False},
    "saved unknown": {"ui_persistent_turn": 1},
    "group member": {"group_member_run": True},
    "manual": {"auth_level": "Manual"},
    "old mode name": {"auth_level": "SafeAuto"},
    "mode missing": {"auth_level": None},
    "no object": {AWAY_PERMIT: None},
    "made up by a request": {AWAY_PERMIT: {"session_id": CHAT, "owner_id": OWNER}},
    "other conversation": {AWAY_PERMIT: _Handle(session_id="other")},
    "other person": {AWAY_PERMIT: _Handle(owner_id="other-human")},
    "someone else asks": {"ui_requester": _SOMEONE},
}


@pytest.mark.asyncio
async def test_the_owners_own_turn_after_leaving_may_use_it() -> None:
    for mode in ("Auto", "YOLO", "FullYOLO"):
        ctx = _ctx(auth_level=mode)
        assert turn_may_use_permit(ctx, NOW)
        assert (await permit_rules(ctx, NOW)).permit_id == "p1"
    hour_later = _ctx(**{TURN_PRESENCE: TurnPresence(last_action_at=NOW - HOUR)})
    assert turn_may_use_permit(hour_later, NOW)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", _NOT_THIS_TURN)
async def test_nobody_else_may_and_the_database_is_not_even_asked(name: str) -> None:
    ctx = _ctx(**_NOT_THIS_TURN[name])
    assert not turn_may_use_permit(ctx, NOW)
    assert await permit_rules(ctx, NOW) is None
    handle = ctx[AWAY_PERMIT]
    assert not isinstance(handle, PermitHandle) or handle.asked == 0


def test_a_copied_context_shares_the_same_object() -> None:
    handle = _Handle()
    assert copy.copy(handle) is handle
    assert copy.deepcopy({"x": [handle]})["x"][0] is handle


def test_what_the_open_endpoint_is_told_about_the_turn() -> None:
    scope = BreakerScope()
    ctx = _ctx(**{TURN_BREAKER_SCOPE: scope, "auth_level": "SafeAuto"})
    assert away_turn(ctx) == AwayTurn("Manual", scope, A.agent_id)
    assert away_turn(ctx | {"identity": None}).agent_id is None
    assert away_turn(_ctx(auth_level="FullYOLO")).mode == "YOLO"
    assert away_turn(_ctx(**{AWAY_PERMIT: None})) is None
    assert away_turn({}) is None


@pytest.mark.asyncio
async def test_the_real_handle_needs_the_turn_that_is_still_running(
    away: Away, monkeypatch
) -> None:
    active = {STREAM}
    monkeypatch.setattr(module, "turn_active", lambda sid, stream: sid == CHAT and stream in active)
    await away.open()
    handle = away.service.handle(CHAT, OWNER)
    ctx = _ctx(**{AWAY_PERMIT: handle})
    rules = await permit_rules(ctx, NOW)
    assert rules is not None and rules.goal == GOAL
    active.clear()
    real, asked = away.service.valid, []

    async def _counted(*args: str) -> PermitRules | None:
        asked.append(args)
        return await real(*args)

    monkeypatch.setattr(away.service, "valid", _counted)
    assert await permit_rules(ctx, NOW) is None
    assert asked == []  # 這一輪已經結束：不查
    assert await away.ended() == (False, None)  # 這一輪用不到，不是許可結束
    assert await away.valid() is not None
    active.add(STREAM)

    async def _replaced_meanwhile(*args: str) -> PermitRules | None:
        found = await real(*args)
        active.clear()
        return found

    monkeypatch.setattr(away.service, "valid", _replaced_meanwhile)
    assert await permit_rules(ctx, NOW) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("unsure", [False, True])
@pytest.mark.parametrize(("cost", "ended"), [(4.0, False), (11.0, False), (math.nan, True)])
async def test_the_end_of_a_turn_saves_the_last_amount(
    away: Away, monkeypatch, unsure: bool, cost: float, ended: bool
) -> None:
    monkeypatch.setattr(module, "turn_active", lambda *_: True)
    await away.open()
    handle = away.service.handle(CHAT, OWNER)
    await handle.flush()  # 還沒用過：什麼都不寫
    rules = await handle.rules(_ctx())
    rules.meter.add(cost)
    if unsure:
        away.config_unreadable()
    await handle.flush()
    assert await away.ended() == (ended, "spent" if ended else None)
    assert await _spent() == (0.0 if math.isnan(cost) else cost)
    away.configure(LISTED)
    away.restart()
    assert (await away.valid() is None) is (cost != 4.0)  # 該結束的，下一次查的時候結束


@pytest.mark.asyncio
async def test_the_end_of_a_turn_does_not_judge_by_an_old_maximum(away: Away, monkeypatch) -> None:
    """上限調低又調回：這一輪結束時只寫金額，不照上一次查到的上限把許可結束掉."""
    monkeypatch.setattr(module, "turn_active", lambda *_: True)
    await away.open(max_total_usd=10)
    handle = away.service.handle(CHAT, OWNER)
    away.configure({"enabled": True, "accounts": {OWNER: {"max_total_usd": 5}}})
    (await handle.rules(_ctx())).meter.add(6.0)
    away.configure(LISTED)
    await handle.flush()
    assert await away.ended() == (False, None) and await _spent() == 6.0
    assert (await away.valid()).left_usd() == 4.0


@pytest.mark.asyncio
async def test_a_flush_that_fails_is_quiet(away: Away, monkeypatch, caplog) -> None:
    monkeypatch.setattr(module, "turn_active", lambda *_: True)
    await away.open()
    handle = away.service.handle(CHAT, OWNER)
    (await handle.rules(_ctx())).meter.add(1.0)
    monkeypatch.setattr(away_permits_db, "_SAVE_SPENT", "UPDATE nowhere SET x = ?")
    await handle.flush()
    assert "permit" in caplog.text


# --- 即時讀帳號 -----------------------------------------------------------------------------------


class _Users:
    def __init__(self, *people: User) -> None:
        self.people = list(people)

    def get_all_users(self) -> list[User]:
        return self.people


def test_the_account_now_or_not_knowing(monkeypatch) -> None:
    person = User(id="u1", email="a@example.com", hashed_password="unused")  # noqa: S106
    monkeypatch.setattr("src.services.live_account.restore_running", lambda: False)
    assert live_person("u1", _Users(person)) is person
    assert live_person("gone", _Users(person)) is None
    assert live_person(None, _Users(person)) is None
    with pytest.raises(AccountUnknownError):
        live_person("u1", _Users())
    monkeypatch.setattr("src.services.live_account.restore_running", lambda: True)
    with pytest.raises(AccountUnknownError):
        live_person("u1", _Users(person))


# --- 誰用得到 -------------------------------------------------------------------------------------

_SRC = Path(module.__file__).resolve().parents[1]
_MAY_IMPORT = {
    # 端點（看、開、結束）、開始一輪時放進去，與會讓它結束的地方：存設定、改使用者、匯入設定、停止
    "away_permits": {
        "routers/admin.py",
        "routers/autonomy.py",
        "routers/away_permit.py",
        "routers/proxy.py",
        "routers/system.py",
        "routers/ui_sessions.py",
    },
    # 模型、``utils/away_permit.py``（這一輪的事實、花費照誰、指令能不能跑）與掛上端點
    "away_permit": {
        "handlers/react_core.py",
        "main.py",
        "routers/away_permit.py",
        "routers/proxy.py",
        "services/away_permits.py",
        "services/dispatcher.py",
        "services/isolation/policy.py",
        "services/isolation/status.py",
        "services/stream_buffer_service.py",
        "services/turn_spend.py",
        "tools/subagent_tools.py",
        "utils/away_permit.py",
        "utils/away_permits_db.py",
    },
}


def _imported(path: Path) -> set[str]:
    """這個檔匯入的模組與名稱的最後一段."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):
            found.add((node.module or "").rsplit(".", 1)[-1])
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            found.update(alias.name.rsplit(".", 1)[-1] for alias in node.names)
    return found


def test_only_these_files_know_about_permits() -> None:
    """多一個檔就是多一個會因為許可而改變結果的地方：要接上去的人在這裡加檔名.

    放進 ctx 的只有聊天端點，派子代理時清掉；政策只借這個名稱記同意的原因。
    """
    files = {path.relative_to(_SRC).as_posix(): _imported(path) for path in _SRC.rglob("*.py")}
    for name, allowed in _MAY_IMPORT.items():
        assert {path for path, imported in files.items() if name in imported} == allowed
    writes = {
        path.relative_to(_SRC).as_posix()
        for path in _SRC.rglob("*.py")
        if re.search(r"\[AWAY_PERMIT\] =", path.read_text(encoding="utf-8"))
    }
    assert writes == {"routers/proxy.py", "tools/subagent_tools.py"}
