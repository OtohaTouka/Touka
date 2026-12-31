"""排程的哪一次能不能跑、用誰的身分跑（ADR-0398）.

只看主程式自己的表（``schedules_db``）：叫醒請求、瀏覽器與 Heartbeat 自稱的都不算，它們的內容只拿來
比。不認得的、在別的地方改過的不跑，等人到排程頁確認。沒有計時器。
"""

from __future__ import annotations

import hashlib
import logging
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Final, NamedTuple

from src.core.exceptions import ErrorCode, ToukaException
from src.models.schedule_view import ScheduleView
from src.utils import schedules_db
from src.utils.async_db import guarded_db
from src.utils.auth_mode import mode_for_level
from src.utils.schedules_db import Order
from src.utils.session_scope import channel_session_id
from src.utils.time_utils import get_current_epoch_ms

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    import aiosqlite

    from src.models.heartbeat_schedule import HeartbeatSchedule

logger = logging.getLogger(__name__)

RUN_HEADER: Final = "X-Touka-Schedule-Run"  # 記下了這一次才帶，值是這次叫醒的結果
PLACEHOLDER: Final = "touka-schedule:"  # 之後的版本不把內容交給 Heartbeat 時，提示用這個開頭


class Booked(NamedTuple):
    """記下來、可以跑的這一次；``now`` 是叫醒請求帶的內容."""

    run: tuple[str, int]  # 排程編號、原定時間
    person_id: str | None  # 排的人，更新前就有的是 None
    now: Order


def content(
    schedule_id: str, soul: str, prompt: str, mode: str, session_mode: str, session_id: str,
    when: str,
) -> Order:
    """寫成表裡的樣子（還不知道是誰排的）；叫醒請求與排程頁走同一段，才不會算得不一樣."""
    not_named = {"", "home", "pulse_channel_default", channel_session_id("heartbeat", soul)}
    named = None if session_mode == "home" or session_id in not_named else session_id
    kind = "once" if '"mode":"once"' in when else "repeat"
    lost = prompt.startswith(PLACEHOLDER)  # 沒有指紋，永遠對不上
    mark = "" if lost else hashlib.sha256(prompt.encode()).hexdigest()
    return Order(schedule_id, soul, None, None, 0, None, kind, when, mark, named, mode, "on")


def content_of(one: HeartbeatSchedule) -> Order:
    """Heartbeat 那一筆現在的內容."""
    mode = mode_for_level(one.security_level)
    where = (one.session_mode, one.session_id, one.when())
    return content(str(one.id), one.agent_id, one.wake_prompt(), mode, *where)


def why_not(known: Order | None, now: Order) -> str | None:
    """不能跑的原因碼，可以跑是 ``None``；排程頁排的一定有人，更新前就有的一定沒有."""
    mine = {("page", True), ("legacy", False)}
    if known is None or (known.origin, bool(known.person_id)) not in mine:
        return "needs_confirm"
    if known.state not in ("on", "saving"):
        return known.stopped_reason or "stopped"
    was, wants = ((o.agent_id, o.prompt_mark, o.mode, o.session_id) for o in (known, now))
    same = was == wants and bool(now.prompt_mark)
    if known.state == "saving":  # 存到一半當掉：時間也一樣，才算 Heartbeat 那邊也寫好了
        return None if same and known.when_json == now.when_json else "needs_confirm"
    return None if same else "changed_outside"


def _asks(one: HeartbeatSchedule, known: Order | None, now: Order) -> bool:
    """要不要請人確認：還會到點、開著卻不會跑，而且看得到它的內容."""
    fine = (None, "conversation_gone")
    passed = one.mode == "once" and (one.once_datetime or 0) <= get_current_epoch_ms()
    asked = one.active and not passed and bool(now.prompt_mark)
    return asked and why_not(known, now) not in fine


@asynccontextmanager
async def _writing() -> AsyncIterator[aiosqlite.Connection]:
    """一個先拿寫入鎖的交易：讀到的和寫下的是同一刻."""
    async with guarded_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        yield db
        await db.commit()


async def _save(db: aiosqlite.Connection, now: Order, person_id: str, state: str) -> None:
    """記到這個人名下."""
    whose = {"person_id": person_id, "origin": "page", "from_page": 1, "content_by": person_id}
    await schedules_db.save(db, now._replace(**whose, state=state))


async def copied() -> bool:
    """更新前就有的抄過了沒有."""
    async with guarded_db() as db:
        return await schedules_db.copied(db)


async def copy_once(schedules: list[HeartbeatSchedule]) -> None:
    """第一次更新：Heartbeat 現有的抄成 ``legacy``，照舊跑；之後才出現、不認得的要人確認."""
    async with _writing() as db:
        if await schedules_db.copied(db):
            return
        book = await schedules_db.orders(db)
        for one in schedules:
            now = content_of(one)
            if now.prompt_mark and now.schedule_id not in book:
                state = "on" if one.active else "off"
                await schedules_db.save(db, now._replace(origin="legacy", state=state))
        await db.execute(schedules_db.MARK_COPIED)


async def views(schedules: list[HeartbeatSchedule], person_id: str) -> list[ScheduleView]:
    """加上誰排的、要不要確認；存到一半當掉、其實存好了的在這裡收尾."""
    found = []
    async with _writing() as db:
        book = await schedules_db.orders(db)
        for one in schedules:
            now = content_of(one)
            known = book.get(now.schedule_id)
            if known and known.state == "saving" and why_not(known, now) is None:
                await schedules_db.set_state(db, now.schedule_id, "on" if one.active else "off")
            asks, made_by = _asks(one, known, now), None
            if known and not asks:
                mine = "you" if known.person_id == person_id else "other"
                made_by = mine if known.person_id else "unknown"
            stopped = known and known.stopped_reason if now.prompt_mark else "changed_outside"
            ours = {"made_by": made_by, "needs_confirm": asks, "stopped_reason": stopped}
            found.append(ScheduleView.model_validate(one.model_dump() | ours))
    return found


async def begin(one: HeartbeatSchedule, person_id: str, *, stop: bool) -> Order | None:
    """寫 Heartbeat 之前：停用、刪除的先停，其他的記到存檔的人名下；回原本那一列給 ``put_back``."""
    now = content_of(one)
    async with _writing() as db:
        before = (await schedules_db.orders(db)).get(now.schedule_id)
        if stop:
            await schedules_db.set_state(db, now.schedule_id, "off")
        else:
            await _save(db, now, person_id, "saving" if one.active else "off")
    return before


async def settle(schedule_id: str, *, active: bool) -> None:
    """Heartbeat 說存好了."""
    async with _writing() as db:
        await schedules_db.set_state(db, schedule_id, "on" if active else "off")


async def put_back(schedule_id: str, before: Order | None) -> None:
    """Heartbeat 確定沒存：回到原本那一列；原本沒有、或 Heartbeat 那邊刪掉了是 ``None``，拿掉."""
    async with _writing() as db:
        if before is None:
            await schedules_db.drop(db, [schedule_id])
        else:
            await schedules_db.save(db, before)


async def confirm(schedules: list[HeartbeatSchedule], person_id: str) -> None:
    """他看過了，都記到他名下；有一個已經不用確認就整批不做，請他重新看."""
    async with _writing() as db:
        book = await schedules_db.orders(db)
        for one in schedules:
            now = content_of(one)
            if not _asks(one, book.get(now.schedule_id), now):
                raise ToukaException(ErrorCode.HEARTBEAT_REVISION_CONFLICT)
            await _save(db, now, person_id, "on")


async def admit(now: Order, due_at: int) -> Booked | None:
    """到點：記下這一次。同一次已經記過、或不能跑（原因也記下了）是 ``None``."""
    async with _writing() as db:
        book = await schedules_db.orders(db)
        if now.schedule_id not in book and now.prompt_mark and not await schedules_db.copied(db):
            # 還沒抄過、又讀不到 Heartbeat 的清單：更新前就有的不能因此停掉
            await schedules_db.save(db, now._replace(origin="legacy"))
            book = await schedules_db.orders(db)
        known = book.get(now.schedule_id)
        reason = why_not(known, now)
        first = await schedules_db.arrive(db, known or now, due_at, reason)
        if known and known.state == "saving" and reason is None:
            await schedules_db.set_state(db, now.schedule_id, "on")
    if first and known and reason is None:
        return Booked((now.schedule_id, due_at), known.person_id, now)
    why = reason if first else "it already came"
    logger.warning("💓 [Heartbeat] Schedule %r did not run: %s.", now.schedule_id, why)
    return None


async def start(booked: Booked, session_id: str) -> bool:
    """要開跑了，排程再看一次：等的時候停掉、改過、換了人就不跑；同一次只有一個搶得到."""
    async with _writing() as db:
        known = (await schedules_db.orders(db)).get(booked.run[0])
        reason = why_not(known, booked.now)
        if known and reason is None and known.person_id != booked.person_id:
            reason = "changed_outside"
        to = "stopped" if reason else "running"
        moved = await schedules_db.move(db, booked.run, to, reason, session_id)
    logger.info("💓 [Heartbeat] Schedule %r: %s (%s).", booked.run[0], to, reason)
    return moved and reason is None


async def note(
    booked: Booked, to: str, reason: str | None = None, session_id: str | None = None
) -> None:
    """記下這一次在等、或怎麼結束；寫不進去只記 log，不蓋掉原本的結果."""
    try:
        async with _writing() as db:
            await schedules_db.move(db, booked.run, to, reason, session_id)
    except Exception:
        logger.warning("What became of a scheduled run was not recorded.", exc_info=True)
