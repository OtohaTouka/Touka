"""刪對話時，靈魂那裡的第二份（ADR-0388）：有沒有、誰能一起刪、怎麼刪.

第二份＝每個靈魂的舊對話庫裡這個編號（和 ``編號~branches``）的訊息，加上它當過家留下、每一輪都帶著
的摘要。一般模型的舊對話庫沒有誰會查、畫面也打不開：跟著對話刪，不問。

讀不到都不當成沒有：問的時候回「查不出來」，選了一起刪就整個不刪。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from memory_server.models.conversation_search import BRANCHES_SUFFIX, base_message_id
from memory_server.services.legacy_store import LegacyStore
from memory_server.utils.no_follow import kind_no_follow

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import SYSTEM_AGENT_IDS, AgentIdentity
from src.models.session_persistence import SoulCopyView
from src.services.recall_talks import viewer_of
from src.services.resource_manager import resource_manager
from src.utils.agent_spellings import LEGACY_SOUL_PREFIX
from src.utils.async_db import get_async_db, refuse_during_restore, session_service, trim_lock
from src.utils.sent_messages_db import authors_of
from src.utils.session_scope import is_sns_channel
from src.utils.soul_prelude_db import segments_from

if TYPE_CHECKING:
    from collections.abc import Mapping

    from src.models.session_persistence import SaveResult

logger = logging.getLogger(__name__)

# 當過家才有的摘要；子對話回報本來就跟著對話失效（ADR-0307），不算第二份
_HOME_SUMMARIES: Final = frozenset({"home_retired", "home_trim", "legacy_summary"})


@dataclass(frozen=True, slots=True)
class _Copy:
    """一個舊對話庫裡這段對話的部分."""

    owner: str  # 哪個靈魂或模型的
    folder: Path
    store: LegacyStore
    said: frozenset[str]  # 有哪幾則：另存的版本不重複算，沒走的分支只在沒有別的時候算


@dataclass(frozen=True, slots=True)
class _Held:
    """靈魂那裡的全部."""

    copies: list[_Copy]
    summaries: set[str]  # 哪些靈魂帶著它當過家的摘要
    merged: bool  # 有一部分已經併進別段的摘要


def _is_soul(name: str) -> bool:
    """資料夾還在就算：設定檔壞掉、暫時認不出來的，不能當成模型的默默刪掉."""
    if name in SYSTEM_AGENT_IDS:
        return True
    soul_root = (Path(resource_manager.get_base_path()) / "soul").resolve(strict=True)
    return kind_no_follow(soul_root / name) != "missing"


def _copies(session_id: str, *, of_souls: bool) -> list[_Copy]:
    """靈魂的（或一般模型的）舊對話庫裡，有這段對話的；有一個讀不到就丟例外."""
    refuse_during_restore()
    found = []
    for name, path in resource_manager.legacy_archive_files():
        store = LegacyStore(str(path))
        rows = store.session_links(session_id)
        rows = rows or store.session_links(session_id + BRANCHES_SUFFIX)
        owner = name.removeprefix(LEGACY_SOUL_PREFIX) or name  # 舊寫法和正式名稱是同一個靈魂
        if rows and (_is_soul(owner) or _is_soul(name)) == of_souls:
            said = frozenset(base_message_id(row[0]) for row in rows)
            found.append(_Copy(owner, path.parent, store, said))
    refuse_during_restore()  # 讀完再看一次：讀的時候資料庫可能正被換掉
    return found


async def _held(session_id: str) -> _Held:
    copies = await asyncio.to_thread(_copies, session_id, of_souls=True)
    async with get_async_db() as db:
        carried = await segments_from(db, session_id)
    return _Held(
        copies,
        {agent for agent, kind, _merged in carried if kind in _HOME_SUMMARIES},
        any(merged for _agent, _kind, merged in carried),
    )


async def _may_drop(held: _Held, session: Mapping[str, Any], identity: AgentIdentity) -> bool:
    """只有這段對話的主人；沒記主人的，留著它的每個靈魂都要只有他一位主人."""
    for soul in {copy.owner for copy in held.copies} | held.summaries:
        viewer = await viewer_of(AgentIdentity(agent_id=soul), identity.agent_id)
        if not viewer.owns(session["owner_user_id"]):
            return False
    return identity.is_human


def _import_left(copies: list[_Copy], session_id: str) -> bool:
    """當初匯入的檔還在旁邊（靈魂讀得到）；剪裁、切分記的檔名只是標籤，不會真的有那個檔."""
    return any(
        copy.store.source_name(session_id) in resource_manager.list_child_names(copy.folder)
        for copy in copies
    )


async def look(session: Mapping[str, Any], identity: AgentIdentity) -> SoulCopyView:
    """按下刪除時問的：靈魂那裡有沒有另外留一份."""
    session_id = session["id"]
    try:
        held = await _held(session_id)
        if not held.copies and not held.summaries:
            return SoulCopyView(kind="none")
        async with get_async_db() as db:
            authors = {author for author, _sent in (await authors_of(db, session_id)).values()}
        return SoulCopyView(
            kind="home" if held.summaries else "split",
            messages=len(frozenset[str]().union(*(copy.said for copy in held.copies))),
            may_delete=await _may_drop(held, session, identity),
            merged=held.merged,
            others_wrote=is_sns_channel(session_id) or bool(authors - {identity.agent_id}),
            import_file=await asyncio.to_thread(_import_left, held.copies, session_id),
        )
    except Exception:
        logger.warning("Could not tell whether a soul keeps a copy", exc_info=True)
        return SoulCopyView(kind="unknown")


def _drop(copies: list[_Copy], session_id: str) -> None:
    for copy in copies:
        copy.store.delete_session(session_id)


async def delete_both(
    session: Mapping[str, Any], revision: str, identity: AgentIdentity
) -> SaveResult:
    """先刪靈魂那份、再刪對話：中途不成，對話還在清單裡，再按一次就接著刪."""
    session_id = session["id"]
    lock = trim_lock(session_id)
    if lock.locked():  # 剪裁可能要一分鐘：不排隊
        raise ToukaException(ErrorCode.SESSION_TURN_RUNNING)
    async with lock:
        try:
            held = await _held(session_id)
            allowed = await _may_drop(held, session, identity)
        except Exception as exc:
            logger.exception("The soul's copy is unreadable; nothing was deleted")
            raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from exc
        if not allowed:
            raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
        return await session_service.conditional_delete_session(
            session_id,
            revision,
            identity,
            erase_copy=partial(asyncio.to_thread, _drop, held.copies, session_id),
        )


async def drop_model_copies(session_id: str) -> None:
    """對話刪掉之後，一般模型的那份一起刪；刪不掉只記 log，和以前一樣留在那裡."""
    try:
        copies = await asyncio.to_thread(_copies, session_id, of_souls=False)
        await asyncio.to_thread(_drop, copies, session_id)
    except Exception:
        logger.warning("A plain model still has the messages moved out of a chat", exc_info=True)
