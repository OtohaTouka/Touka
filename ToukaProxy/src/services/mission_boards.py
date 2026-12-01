"""任務看板跟著代理人走（ADR-0325）.

看板在 ``<data>/missions``，內容只經 ``MissionManager`` 讀寫；這裡負責：

- 升級後第一次啟動把個人空間裡的舊看板搬一次（``import_legacy_boards``，在外部 MCP 伺服器
  開起來之前）。
- 判斷一個逐字編號屬不屬於某個既有代理人；建立新代理人時清掉不屬於任何人的殘留看板。
- 刪除、改名時刪看板、搬看板，失敗時回結果讓路由決定錯誤碼。
- 每段對話一張（ADR-0340）：刪對話一起刪、換家搬過去；資料庫準備好之後把升級的舊看板綁到家
  對話（一次）、清掉對話已經不存在的清單（每次啟動）。查對話都在這裡（ToukaMemory 不匯入 Proxy）。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from memory_server.services.mission_manager import LegacyImport, MissionManager
from memory_server.utils.zone_paths import ZoneRootsUnavailableError, is_zone_segment

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import SYSTEM_AGENT_IDS, AgentIdentity
from src.services.agent_service import agent_service
from src.services.auth_service import AuthService
from src.services.identity_service import identity_service
from src.services.resource_manager import resource_manager
from src.utils import soul_io
from src.utils.async_db import SessionPersistenceError, session_service

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

logger = logging.getLogger(__name__)

# 列不出名稱、讀不到登記表或使用者清單時丟的例外（RegistryUnreadableError 是 ValueError；
# users.json 壞掉時 AuthService 丟 ToukaException）
_LISTING_ERRORS = (OSError, ValueError, ZoneRootsUnavailableError, ToukaException)
# 清孤兒的保險：一個代理人一次要清的超過這個比例、或多於這個張數時那次不清（可能是資料庫換了、
# 用了舊備份或還原中；刪了就回不來，寧可留著，ADR-0340 DEV-B 修正）
ORPHAN_PRUNE_MAX_RATIO: Final = 0.5
ORPHAN_PRUNE_MAX_COUNT: Final = 10


# --------------------------------------------------------------------------- #
# 代理人編號的來源（列不完整一律丟例外：少列一個就等於當成沒有人用）
# --------------------------------------------------------------------------- #


def _soul_ids() -> list[str]:
    return soul_io.list_soul_ids()


def _system_ids() -> list[str]:
    return sorted(SYSTEM_AGENT_IDS)


def _registry_ids() -> list[str]:
    return sorted(agent_service.registered_ids())


def _custom_names() -> list[str]:
    """``custom/`` 第一層的資料夾名稱（不跟隨連結；含沒有 config 的個人空間，例如人類）."""
    base = Path(resource_manager.get_base_path()) / "custom"
    return sorted(resource_manager.list_child_names(base, dirs_only=True))


def _personal_names() -> list[str]:
    return sorted(soul_io.personal_drive_names())


def _human_ids() -> set[str]:
    return {user.id for user in AuthService().get_all_users()}


# --------------------------------------------------------------------------- #
# 升級後搬一次舊看板
# --------------------------------------------------------------------------- #


def _collect(sources: Iterable[Callable[[], Iterable[str]]]) -> tuple[list[str], bool]:
    """依序收集各來源的編號（去重、只收單一段）與是否列完整（列不出的來源記 log、略過）."""
    ordered: list[str] = []
    seen: set[str] = set()
    complete = True
    for source in sources:
        try:
            names = source()
        except _LISTING_ERRORS:
            logger.exception("❌ Mission boards: cannot list %s", source.__name__)
            complete = False
            continue
        for name in names:
            if name not in seen and is_zone_segment(name):
                seen.add(name)
                ordered.append(name)
    return ordered, complete


def legacy_candidates() -> tuple[list[str], bool]:
    """搬舊看板的候選編號（依序、去重、只收單一段）與是否列完整.

    順序：靈魂的正式 ID（舊版在 Windows 上可能用別的大小寫建出個人空間，用正式 ID 才搬給正式
    編號）、系統與登記表的編號（被設成 Owner 時看板在個人空間）、``custom/`` 的名稱，最後才是只
    出現在個人空間的名稱（前面已搬走的，這裡只會看到舊檔不存在）。
    """
    return _collect((_soul_ids, _system_ids, _registry_ids, _custom_names, _personal_names))


async def import_legacy_boards() -> None:
    """升級後第一次啟動：把個人空間裡的舊看板搬到 ``data/missions``（ADR-0325）.

    記號已在就什麼都不做。個別看板失敗只記 ERROR、照樣寫記號（再試就等於又信任舊位置）；
    候選列不完整時不寫記號，下次啟動再來（已搬的因為新位置已有看板而略過）。
    """
    manager = MissionManager()
    if manager.legacy_import_done():
        return
    ids, complete = legacy_candidates()
    moved = 0
    for agent_id in ids:
        try:
            result = await manager.import_legacy_board(identity_service.get_identity(agent_id))
        except Exception:
            logger.exception("❌ Old mission board of %s not moved", agent_id)
            continue
        moved += result is LegacyImport.IMPORTED
    if not complete:
        logger.error("❌ Old mission boards: listing incomplete; retrying at the next start")
        return
    manager.mark_legacy_import_done()
    logger.info("Old mission boards moved to the system folder: %d", moved)


# --------------------------------------------------------------------------- #
# 建立、刪除、改名
# --------------------------------------------------------------------------- #


def is_unclaimed(identity: AgentIdentity, *, ignore_humans: bool = False) -> bool:
    """逐字的編號不屬於任何既有代理人.

    不在靈魂清單、不是 ``custom/`` 第一層的資料夾名稱、不是系統編號、不在 agents 登記表、不是
    人類帳號。讀不到資料回 ``AGENT_ID_CHECK_FAILED``：不能確認就不建立，也不能當成「不屬於」去清。

    ``ignore_humans``：人類帳號不算（自訂模型的對話用，ADR-0326 決定 10）。自訂模型的名字可以和
    人類帳號相同，對話的 ``agent_id`` 卻不會是人類帳號本身；人類帳號算「有人用」是為了統計。
    """
    try:
        claimed = (
            set(_soul_ids())
            | set(_custom_names())
            | set(_system_ids())
            | set(_registry_ids())
            | (set() if ignore_humans else _human_ids())
        )
    except _LISTING_ERRORS as exc:
        logger.warning("🚫 Cannot tell whether %r belongs to an agent", identity.agent_id)
        raise ToukaException(ErrorCode.AGENT_ID_CHECK_FAILED) from exc
    return identity.agent_id not in claimed


async def new_board_unclaimed(identity: AgentIdentity, *, refuse_claimed: bool) -> bool:
    """新編號的看板能不能清：回編號是否不屬於任何代理人.

    ``refuse_claimed``（建立、改名自訂模型）：編號屬於別的身分而且它有看板 →
    ``MODEL_ALREADY_EXISTS``，不接手別人的看板（以前那個身分寫看板時會建出 ``custom/<id>``，
    撞名檢查就會擋）。
    """
    if is_unclaimed(identity):
        return True
    if refuse_claimed and await MissionManager().has_board(identity):
        logger.warning("🚫 %r belongs to another identity with a mission board", identity.agent_id)
        raise ToukaException(ErrorCode.MODEL_ALREADY_EXISTS, model_id=identity.agent_id)
    return False


async def prepare_new_board(
    identity: AgentIdentity, *, refuse_claimed: bool, unclaimed: bool | None = None
) -> None:
    """建立新代理人：所有會拒絕的檢查都通過之後、第一個寫入之前呼叫.

    編號不屬於任何代理人 → 清掉殘留看板（例如刪除那一刻還在跑的對話之後才寫進來的）；屬於某個
    身分 → 不清（那是它的看板）。清不掉就回錯誤、不建立。``unclaimed``：呼叫端已經判斷過
    （靈魂建立時和其他舊資料一起判斷一次，ADR-0326）就照它，不再自己判斷。
    """
    if unclaimed is None:
        unclaimed = await new_board_unclaimed(identity, refuse_claimed=refuse_claimed)
    if not unclaimed:
        return
    if not await remove_board(identity):
        raise ToukaException(ErrorCode.SYSTEM_ERROR)


async def remove_board(identity: AgentIdentity) -> bool:
    """刪掉這個編號的看板；刪不掉回 False（呼叫端回錯誤、儲存與註冊不刪）."""
    try:
        await MissionManager().delete_board(identity)
    except (OSError, ValueError):
        logger.exception("❌ Mission board of %s not removed", identity.agent_id)
        return False
    return True


async def carry_board(source: AgentIdentity, target: AgentIdentity, *, clear_target: bool) -> None:
    """自訂模型改名後看板跟著搬（``clear_target``：新編號不屬於任何人，先清殘留）；失敗往外丟."""
    manager = MissionManager()
    if clear_target:
        await manager.delete_board(target)
    await manager.move_board(source, target)


async def return_board(source: AgentIdentity, target: AgentIdentity) -> bool:
    """改名回滾時把看板搬回；搬不回回 False（呼叫端記 AUDIT）."""
    try:
        await MissionManager().move_board(source, target)
    except (OSError, ValueError):
        logger.exception(
            "❌ Mission board of %s not moved back to %s", source.agent_id, target.agent_id
        )
        return False
    return True


# --------------------------------------------------------------------------- #
# 每段對話一張（ADR-0340）：跟著對話走
# --------------------------------------------------------------------------- #


def _owner_of(bound_agent: str | None) -> AgentIdentity | None:
    """對話綁的代理人 → 清單擁有者（經 identify_agent 正規化，和工具執行時同一個編號）."""
    if not bound_agent:
        return None
    passport = agent_service.identify_agent(bound_agent)
    return AgentIdentity(agent_id=passport["agent_id"] if passport else bound_agent)


async def forget_conversation_board(bound_agent: str | None, session_id: str) -> None:
    """刪對話成功之後刪那段的清單；失敗只記 log（重開時清孤兒會再清）."""
    owner = _owner_of(bound_agent)
    if owner is None:
        return
    try:
        await MissionManager().delete_conversation_board(owner, session_id)
    except Exception:
        logger.exception("❌ Task list of a deleted conversation not removed")


async def carry_home_board(
    soul: AgentIdentity, outgoing: dict[str, Any] | None, new_home: str, *, is_home: bool
) -> None:
    """設家之後：舊家沒做完的清單搬到新家（舊家變唯讀，留著沒人能接著做）；失敗只記 log.

    條件在 ``move_conversation_board``：舊家那張已做完不搬，新家那張還沒做完也不搬。
    """
    old_home = outgoing.get("id") if outgoing else None
    if not is_home or not old_home or old_home == new_home:
        return
    try:
        moved = await MissionManager().move_conversation_board(soul, old_home, new_home)
    except Exception:
        logger.exception("❌ Task list of the old home not carried to the new home")
        return
    if moved:
        logger.info("Task list of %s carried to the new home", soul.agent_id)


async def prepare_conversation_boards() -> None:
    """啟動、資料庫準備好之後：舊看板綁到家對話（一次）、清孤兒清單（每次）；錯誤只記 log."""
    for step in (bind_legacy_boards_to_home, prune_orphan_boards):
        try:
            await step()
        except Exception:
            logger.exception("❌ Task lists: %s failed", step.__name__)


async def _bind_to_home(manager: MissionManager, soul: AgentIdentity) -> bool:
    """一個靈魂：不屬於任何對話的那張沒做完、而且有家就搬過去；回 False 表示下次再試."""
    soul_id = soul.agent_id
    try:
        home = await session_service.read_home_snapshot(soul)
    except SessionPersistenceError:
        logger.exception("❌ Task lists: home of %s unreadable; retrying next start", soul_id)
        return False
    except ToukaException:
        # 家的紀錄自相矛盾（SESSION_SCOPE_MISMATCH）：當成沒有家，那張留在 ""
        logger.warning("Task lists: home of %s is contradictory; old board stays unbound", soul_id)
        return True
    if home is None or home.session is None:
        return True
    try:
        await manager.move_conversation_board(soul, None, home.session["id"])
    except Exception:
        logger.exception("❌ Task lists: old board of %s not bound to the home", soul_id)
    return True


async def bind_legacy_boards_to_home() -> None:
    """升級後：每個靈魂不屬於任何對話的那張（舊看板）沒做完而且有家，就搬到家對話（只做一次）.

    要等舊位置搬完（``.migrated``）才做。名單列不完整、查家出錯時不寫記號，下次再試；全部做完才寫
    記號，不然之後 API 建的 ``""`` 清單會在重開時被搬走。
    """
    manager = MissionManager()
    if manager.home_binding_done() or not manager.legacy_import_done():
        return
    souls, complete = _collect((_soul_ids,))
    bound = [await _bind_to_home(manager, AgentIdentity(agent_id=soul_id)) for soul_id in souls]
    if complete and all(bound):
        manager.mark_home_binding_done()


async def _prune_owner(manager: MissionManager, owner_id: str) -> int:
    """一個代理人：對話確定不存在的清單刪掉（``""`` 不刪、查詢出錯的不刪）；回刪了幾張."""
    owner = AgentIdentity(agent_id=owner_id)
    keys = [key for key in await manager.conversation_keys(owner) if key]
    gone: list[str] = []
    for key in keys:
        try:
            if await session_service.session_binding(key) is None:
                gone.append(key)
        except SessionPersistenceError:
            logger.warning("Task lists of %s: a conversation lookup failed; kept", owner_id)
    if len(gone) > ORPHAN_PRUNE_MAX_COUNT or len(gone) > ORPHAN_PRUNE_MAX_RATIO * len(keys):
        logger.warning(
            "Task lists of %s: %d of %d conversations missing; nothing pruned this time",
            owner_id,
            len(gone),
            len(keys),
        )
        return 0
    for key in gone:
        await manager.delete_conversation_board(owner, key)
    return len(gone)


async def prune_orphan_boards() -> None:
    """每次啟動：清掉對話已經不存在的清單；只看名單裡的代理人（和 ``is_unclaimed`` 同一套來源）.

    檔名是雜湊，只能從名單算回去，名單外的檔不碰。資料庫一段對話都沒有、或讀不到時一張都不刪
    （可能是資料庫換了位置或還原中）。
    """
    try:
        if not await session_service.has_any_session():
            logger.warning("Task lists: no conversation in the database; orphans kept")
            return
    except SessionPersistenceError:
        logger.exception("❌ Task lists: the database is unreadable; orphans kept")
        return
    manager = MissionManager()
    owners, _complete = _collect(
        (_soul_ids, _custom_names, _system_ids, _registry_ids, _human_ids)
    )
    pruned = 0
    for owner_id in owners:
        try:
            pruned += await _prune_owner(manager, owner_id)
        except Exception:
            logger.exception("❌ Task lists of %s not pruned", owner_id)
    if pruned:
        logger.info("Task lists of deleted conversations removed: %d", pruned)
