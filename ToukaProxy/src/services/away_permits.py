"""離開許可的開啟、即時判斷與結束（ADR-0374）；規則在 ``ending``，花費在 ``PermitMeter``.

每次用到都重查資料庫、使用者檔與設定，結果分兩種，不能混：

- **確定不成立**（到期、花完、換了專案、停權、關掉開關……）：寫下原因，永久結束，改回來也不復活。
- **不確定**（資料庫讀錯、正在還原、使用者檔讀不到、設定讀不到）：這一次拒絕，不結束。

決定結束就先記在 ``PermitMeter.ended`` 再寫資料庫：寫不進去、別的地方正查到一半，都不再放行。所以帳
結束了也留著，到行程重開（很小，而且開一張要本人當下驗證）。

系統自己發現要結束的都帶 ``permit_id``，晚到的寫入動不到剛開的下一張。按停止、改成 Manual、
主人按結束才只照對話（``end`` 不給 ``permit_id``）。
"""

from __future__ import annotations

import asyncio
import logging
import math
import secrets
from contextlib import suppress
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import aiosqlite

from src.core.exceptions import ErrorCode, ToukaException
from src.models.autonomy import MAX_AWAY_PERMIT_USD
from src.models.away_permit import AwayPermitStatus
from src.services.auto_reviewer import MAX_TOTAL_BLOCKS, BreakerScope
from src.services.autonomy import autonomy_service
from src.services.isolation.profiles import configured_projects_root
from src.services.isolation.project_space import structural_scope
from src.services.live_account import AccountUnknownError, live_person
from src.services.parent_turn import turn_active
from src.services.project_place import place_of
from src.utils import away_permits_db
from src.utils.agent_spellings import legacy_spellings
from src.utils.async_db import guarded_db
from src.utils.auth_mode import AUTO_MODES
from src.utils.away_permit import PermitHandle, PermitMeter, PermitRules, PermitUnknownError
from src.utils.away_permits_db import PermitRecord
from src.utils.presence import TURN_PRESENCE, TURN_STREAM_ID
from src.utils.time_utils import get_current_epoch

if TYPE_CHECKING:
    from src.models.autonomy import AwayPermitConfig
    from src.models.away_permit import AwayPermitOpenRequest, EndReason
    from src.models.identity import AgentIdentity
    from src.models.user import User
    from src.utils.away_permit import AwayTurn
    from src.utils.away_permits_db import PermitState

logger = logging.getLogger(__name__)


def permit_maximum(account: User | None, config: AwayPermitConfig) -> float | None:
    """這個帳號現在一張最多能花多少；不能用許可是 None。管理員不受名單的最大值限制."""
    if account is None or not account.is_active or not config.enabled:
        return None
    if account.role == "admin":
        return float(MAX_AWAY_PERMIT_USD)
    listed = config.accounts.get(account.id)
    return None if listed is None else listed.max_total_usd


def _project(state: PermitState) -> tuple[str | None, ...]:
    return state.project_id, state.project_owner_id, state.scope_token, state.root_path


def _owns(account: User, seen: PermitState | PermitRecord) -> bool:
    """這個帳號用得到那個靈魂；admin 都可以."""
    souls = (name for soul in account.owned_agents for name in legacy_spellings(soul))
    return account.role == "admin" or seen.agent_id in souls


def _changed(state: PermitState, permit: PermitRecord, account: User | None) -> EndReason | None:
    """開啟之後對話、專案、帳號有沒有變."""
    if (state.owner_id, state.agent_id) != (permit.owner_user_id, permit.agent_id):
        return "conversation_changed"
    now, opened = _project(state), (permit.project_id, permit.owner_user_id, permit.scope_token)
    if now[:3] != opened or state.root_path != state.scope_root:
        return "project_changed"
    if state.mode not in AUTO_MODES:
        return "manual_mode"
    if account is None or not account.is_active or account.account_mark() != permit.account_mark:
        return "account_changed"
    return None if _owns(account, permit) else "account_changed"


def ending(
    state: PermitState,
    permit: PermitRecord,
    account: User | None,
    config: AwayPermitConfig,
    spent_usd: float,
    now: float,
) -> EndReason | None:
    """這張許可現在該不該結束、為什麼；還有效是 None。純函式，``now`` 是等完之後的時間（秒）."""
    if permit.ended_at is not None:
        return permit.ended_reason
    if now >= permit.expires_at:
        return "expired"
    changed = _changed(state, permit, account)
    if changed is not None:
        return changed
    maximum = permit_maximum(account, config)
    if maximum is None:
        return "not_allowed"
    # 反過來寫：算不出來（NaN）也算花完
    return None if spent_usd < min(permit.max_total_usd, maximum) else "spent"


def _config_now() -> AwayPermitConfig:
    """現在的開關與名單；讀不到或寫壞就丟例外，不能當成關."""
    config = autonomy_service.away_permit()
    if config is None:
        raise ToukaException(ErrorCode.AWAY_PERMIT_NOT_ALLOWED)
    return config


def _not_usable(reason: str) -> ToukaException:
    return ToukaException(ErrorCode.AWAY_PERMIT_NOT_USABLE, reason=reason)


def _require_usable_turn(turn: AwayTurn | None) -> None:
    """這一輪用不到就不開：不擋的話會開成功、卡片收回，整晚卻一條指令都跑不了."""
    if turn is None or not isinstance(turn.breaker, BreakerScope):
        raise _not_usable("turn_not_supported")
    if turn.mode not in AUTO_MODES:
        raise _not_usable("turn_started_manual")
    if turn.breaker.main.total >= MAX_TOTAL_BLOCKS:
        raise _not_usable("reviewer_stopped")


def _require_own_project(
    state: PermitState | None, account: User, turn: AwayTurn | None
) -> PermitState:
    """這個人自己的對話、靈魂與專案、Auto 或 YOLO，而且專案的世代、正在回覆的靈魂對得上."""
    if state is None:
        raise ToukaException(ErrorCode.SESSION_NOT_FOUND)
    if state.owner_id != account.id:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    if not state.agent_id or state.mode not in AUTO_MODES:  # 沒有綁靈魂的對話只有 Manual
        raise _not_usable("needs_auto_mode")
    if not _owns(account, state):
        raise ToukaException(ErrorCode.AWAY_PERMIT_NOT_ALLOWED)
    if turn is not None and state.agent_id not in legacy_spellings(turn.agent_id or ""):
        raise _not_usable("turn_not_supported")
    owned = state.project_owner_id == account.id and state.scope_token
    if not owned or state.root_path != state.scope_root:
        raise _not_usable("needs_project")
    return state


async def _seen(session_id: str) -> PermitState | None:
    async with guarded_db() as db:
        return await away_permits_db.read_state(db, session_id)


async def _in_use(session_id: str, owner_id: str) -> tuple[PermitState, PermitRecord] | None:
    """這個人在這段對話開著的那一張；沒有、結束了是 None."""
    state = await _seen(session_id)
    permit = None if state is None else state.permit
    if state is None or permit is None or permit.ended_at or permit.owner_user_id != owner_id:
        return None
    return state, permit


async def _space_folder(state: PermitState) -> str:
    """專案在專用空間裡的資料夾（解析路徑、查連結）；不在裡面就不能用."""
    scope = await asyncio.to_thread(structural_scope, state.root_path, configured_projects_root())
    if scope.kind != "ok" or (await place_of(state.project_id)).refusal:  # ADR-0378
        raise _not_usable("needs_project")
    return str(scope.path)


async def _allowed(person_id: str, amount: float) -> tuple[User, float]:
    """（帳號, 最多能開多少）；現在不能開這個金額、或不確定的一律拒絕."""
    try:
        account, config = await asyncio.to_thread(live_person, person_id), _config_now()
    except AccountUnknownError:
        raise ToukaException(ErrorCode.AWAY_PERMIT_NOT_ALLOWED) from None
    maximum = permit_maximum(account, config)
    if account is None or maximum is None:
        raise ToukaException(ErrorCode.AWAY_PERMIT_NOT_ALLOWED)
    if amount > maximum:
        raise ToukaException(ErrorCode.AWAY_PERMIT_OVER_MAXIMUM, maximum_usd=maximum)
    return account, maximum


def _judge(
    state: PermitState, permit: PermitRecord, account: User | None, meter: PermitMeter
) -> tuple[EndReason | None, PermitRules | None]:
    """照現在的設定與時間看一次：（該結束的原因, None）或（None, 許可給了什麼）."""
    config = _config_now()
    now = get_current_epoch()
    reason = meter.ended or ending(state, permit, account, config, meter.spent_usd, now)
    maximum = permit_maximum(account, config)
    if reason is not None or maximum is None:
        return reason, None
    return None, PermitRules(
        permit_id=permit.permit_id, goal=permit.goal, folder=permit.folder,
        max_rounds=permit.max_rounds, max_usd=min(permit.max_total_usd, maximum),
        expires_at=permit.expires_at, meter=meter,
    )  # fmt: skip


class AwayPermitService:
    """一段對話一張許可；已花多少先記在記憶體，``valid`` 與 ``flush`` 時寫進資料庫."""

    def __init__(self) -> None:
        """還沒有人用過任何許可."""
        self._meters: dict[str, PermitMeter] = {}  # 許可編號 → 已花與結束了沒

    async def open_permit(
        self,
        session_id: str,
        person: AgentIdentity,
        req: AwayPermitOpenRequest,
        turn: AwayTurn | None,
    ) -> PermitRecord:
        """開一張；不能開就丟 ``ToukaException``."""
        if not person.is_human:
            raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
        _require_usable_turn(turn)
        account, _maximum = await _allowed(person.agent_id, req.max_total_usd)
        before = _require_own_project(await _seen(session_id), account, turn)
        folder = await _space_folder(before)  # 要碰磁碟，不放在寫入鎖裡；寫入前再核對專案
        async with guarded_db() as db:
            await db.execute("BEGIN IMMEDIATE")
            seen = await away_permits_db.read_state(db, session_id)
            state = _require_own_project(seen, account, turn)
            if _project(state) != _project(before):
                raise _not_usable("needs_project")
            if (old := state.permit) is not None:
                meter = self._meter(old.permit_id, old.spent_usd)
                meter.ended = _judge(state, old, account, meter)[0]
                if meter.ended is None:
                    raise _not_usable("already_open")
            now = get_current_epoch()
            record = PermitRecord(
                session_id=session_id,
                permit_id=secrets.token_hex(16),
                agent_id=state.agent_id or "",
                owner_user_id=person.agent_id,
                account_mark=account.account_mark(),
                project_id=state.project_id or "",
                scope_token=state.scope_token or "",
                folder=folder,
                goal=req.goal,
                max_total_usd=req.max_total_usd,
                max_rounds=req.max_rounds,
                opened_at=now,
                expires_at=now + req.hours * 3600,
            )
            await away_permits_db.put(db, record)
            await db.commit()
        what = (record.permit_id, session_id, record.max_total_usd, record.expires_at)
        logger.warning(  # 上一張的那一列被換掉了：它的結局記在這裡
            "AUDIT: %s opened away permit %s in conversation %s: US$%s until %s; replaced %s",
            *(person.agent_id, *what, old and (old.permit_id, meter.ended, meter.spent_usd)),
        )
        # 寫的時候剛好被停權、關掉開關：那一邊的「結束不再成立的」可能看不到還沒寫好的這一張
        with suppress(PermitUnknownError):
            if await self.valid(session_id, person.agent_id) is not None:
                return record
        await self.end(session_id, "not_allowed", permit_id=record.permit_id)
        raise ToukaException(ErrorCode.AWAY_PERMIT_NOT_ALLOWED)

    async def valid(self, session_id: str, owner_id: str) -> PermitRules | None:
        """這個人在這段對話現在有效的許可；確定不成立就結束它，不確定丟 ``PermitUnknownError``."""
        try:
            return await self._check(session_id, owner_id)
        except Exception as exc:
            known = isinstance(exc, (AccountUnknownError, ToukaException))
            logger.warning("An away permit could not be checked: %r", exc, exc_info=not known)
            raise PermitUnknownError from exc

    async def end(
        self, session_id: str, reason: EndReason, *, permit_id: str | None = None
    ) -> None:
        """結束這段對話的許可；給了 ``permit_id`` 就只結束那一張。沒有開著的也不算錯."""
        if permit_id is not None:  # 連讀都讀不到時也不再放行；第一個原因算數
            self._meter(permit_id).ended = self._meter(permit_id).ended or reason
        async with guarded_db() as db:
            state = await away_permits_db.read_state(db, session_id)  # 先讀：沒有就不必等寫入鎖
            permit = None if state is None else state.permit
            if permit is None or permit.ended_at or permit_id not in (None, permit.permit_id):
                return
            meter = self._meter(permit.permit_id, permit.spent_usd)
            meter.ended = meter.ended or reason
            which = (session_id, permit.permit_id, meter.spent_usd, meter.ended)
            ended = await away_permits_db.end(db, *which)
            await db.commit()
        if ended:
            logger.warning("AUDIT: conversation %s, away permit %s ended after US$%s: %s", *which)

    async def end_not_allowed(self) -> bool:
        """開關、名單、帳號改了之後：不再成立的馬上結束，之後改回來也不復活.

        有查不出來的回 False（其他的照樣結束）：改的東西已經存好了，要不要當成失敗由呼叫端決定。
        """
        try:
            async with guarded_db() as db:
                found = await away_permits_db.open_permits(db)
        except (aiosqlite.Error, ToukaException):
            logger.exception("The open away permits could not be listed after a change")
            return False
        checked = True
        for session_id, owner_id in found:
            try:
                await self.valid(session_id, owner_id)
            except PermitUnknownError:
                checked = False
        return checked

    async def status(
        self, session_id: str, person_id: str, turn: AwayTurn | None, *, replying: bool
    ) -> AwayPermitStatus:
        """現在能不能開和目前或上一張；``replying`` 是 False＝沒有正在回覆的一輪，別的都行才說."""
        with suppress(PermitUnknownError):  # 看的時候順手結束不成立的、刪掉太舊的
            await self.valid(session_id, person_id)
        async with guarded_db() as db:
            state = await away_permits_db.read_state(db, session_id)
            await away_permits_db.drop_expired(db)
        permit, maximum, blocked = state and state.permit, None, None
        if permit is not None and permit.owner_user_id != person_id:
            permit = None  # 對話換過主人：上一位寫的目標不給這一位看
        if permit and not permit.ended_at and (why := self._meter(permit.permit_id).ended):
            permit = replace(permit, ended_at=get_current_epoch(), ended_reason=why)  # 還沒寫好
        try:
            account, maximum = await _allowed(person_id, 0)
            if replying:
                _require_usable_turn(turn)
            await _space_folder(_require_own_project(state, account, turn))
            if permit is not None and permit.ended_at is None:
                raise _not_usable("already_open")
            if not replying:
                raise _not_usable("no_active_turn")
        except ToukaException as exc:
            blocked = exc.detail.get("reason", "not_allowed")
        return AwayPermitStatus(blocked_reason=blocked, maximum_usd=maximum, permit=permit)

    def handle(self, session_id: str, owner_id: str) -> PermitHandle:
        """放進這一輪的物件；沒開許可也放，跑到一半才開的才看得到."""
        return _Handle(self, session_id, owner_id)

    async def save(self, session_id: str, permit_id: str) -> None:
        """把記憶體裡的已花寫進資料庫，要不要結束留給 ``valid``；寫不進去只記錄，下次再寫."""
        spent_usd = self._meter(permit_id).spent_usd
        try:
            if not math.isfinite(spent_usd):  # 寫不了的金額：直接結束
                return await self.end(session_id, "spent", permit_id=permit_id)
            async with guarded_db() as db:
                await away_permits_db.save_spent(db, session_id, permit_id, spent_usd)
                await db.commit()
        except Exception:
            logger.warning("The spending of an away permit was not saved yet", exc_info=True)

    async def _check(self, session_id: str, owner_id: str) -> PermitRules | None:
        """``valid`` 的本體；要等的都在最後一次讀許可之前，等的時候結束的才看得到."""
        if (found := await _in_use(session_id, owner_id)) is None:
            return None
        permit = found[1]
        if self._meter(permit.permit_id, permit.spent_usd).spent_usd > permit.spent_usd:
            await self.save(session_id, permit.permit_id)
        account = await asyncio.to_thread(live_person, owner_id)
        if (found := await _in_use(session_id, owner_id)) is None:
            return None
        state, permit = found
        meter = self._meter(permit.permit_id, permit.spent_usd)
        reason, rules = _judge(state, permit, account, meter)
        if reason is not None:
            await self.end(session_id, reason, permit_id=permit.permit_id)
        return rules

    def _meter(self, permit_id: str, stored_usd: float = 0.0) -> PermitMeter:
        """這一張的帳；記憶體與資料庫取大的：重開後只剩資料庫，寫不進去時只有記憶體."""
        meter = self._meters.setdefault(permit_id, PermitMeter(stored_usd))
        meter.spent_usd = max(meter.spent_usd, stored_usd)
        return meter


class _Handle(PermitHandle):
    """``PermitHandle`` 的實作：先看這一輪還在不在回覆，再查許可."""

    def __init__(self, service: AwayPermitService, session_id: str, owner_id: str) -> None:
        self.session_id, self.owner_id = session_id, owner_id
        self._service = service
        self._last: PermitRules | None = None

    async def rules(self, ctx: Any) -> PermitRules | None:
        """這一輪已結束或被取代只是用不到，不結束許可；等完再看一次（只會從真變假）."""
        stream_id, clock = ctx.get(TURN_STREAM_ID), ctx.get(TURN_PRESENCE)
        if not turn_active(self.session_id, stream_id):
            return None
        rules = await self._service.valid(self.session_id, self.owner_id)
        self._last = rules or self._last
        rules = rules and replace(rules, absence=getattr(clock, "touches", 0))
        return rules if turn_active(self.session_id, stream_id) else None

    async def flush(self) -> None:
        """寫最後一次查到的那張；不看帳號與設定，查不到它們時錢也要記."""
        if self._last is not None:
            await self._service.save(self.session_id, self._last.permit_id)


away_permits = AwayPermitService()
