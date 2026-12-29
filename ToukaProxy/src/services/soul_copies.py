"""刪對話時，靈魂那裡的第二份（ADR-0388）：有沒有、誰能一起刪、怎麼刪.

第二份＝每個靈魂的舊對話庫裡這個編號（和 ``編號~branches``）的訊息，加上它當過家留下、每一輪都帶著
的摘要。對話現在用的一般模型的舊對話庫沒有誰會查、畫面也打不開：跟著對話刪，不問。其他認不出來的
資料夾（自己複製的備份）不看也不動。

讀不到都不當成沒有：問的時候回「查不出來」，選了一起刪就整個不刪。刪了什麼記一行，不寫內容。
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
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
from src.services.agent_service import agent_service
from src.services.authorization_gateway import souls_of_others
from src.services.recall_talks import viewer_of
from src.services.resource_manager import resource_manager
from src.services.soul_prelude_service import is_source_note
from src.utils.agent_spellings import LEGACY_SOUL_PREFIX
from src.utils.async_db import get_async_db, refuse_during_restore, session_service, trim_lock
from src.utils.sent_messages_db import authors_of
from src.utils.session_scope import is_retired_session, is_sns_channel
from src.utils.soul_prelude_db import forget_segments_tx, segments_beside
from src.utils.user_intent import SNS_MESSAGE_PREFIX

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    import aiosqlite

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
    souls: set[str]  # 有一份、或每一輪都帶著它的內容的靈魂
    summed_up: bool  # 真的有摘要，不只是一行「沒有摘要」的註記
    merged: bool  # 有一部分和別段的寫在一起，拿不掉


def _is_soul(name: str) -> bool:
    """資料夾還在、登記過、有人擁有的都算：設定檔壞掉、改了名、暫時搬開的，不能當成模型默默刪掉."""
    soul_root = (Path(resource_manager.get_base_path()) / "soul").resolve(strict=True)
    if name in SYSTEM_AGENT_IDS or kind_no_follow(soul_root / name) != "missing":
        return True
    known = agent_service.identify_agent(name)
    return not known["is_custom"] if known else name in souls_of_others("")  # 空的：每個人的都算


def _copies(session: Mapping[str, Any], *, of_souls: bool) -> list[_Copy]:
    """靈魂的（或它現在用的一般模型的）舊對話庫裡，有這段對話的；有一個讀不到就丟例外."""
    refuse_during_restore()
    session_id = session["id"]
    found: list[_Copy] = []
    if session_id.endswith(BRANCHES_SUFFIX):  # 這種編號底下放的是別段對話沒走的分支
        return found
    bound = (session["agent_id"] or "").removeprefix(LEGACY_SOUL_PREFIX)
    for name, path in resource_manager.legacy_archive_files():
        owner = name.removeprefix(LEGACY_SOUL_PREFIX) or name  # 舊寫法和正式名稱是同一個靈魂
        if not of_souls and owner != bound:
            continue
        if (_is_soul(owner) or _is_soul(name)) != of_souls or not path.stat().st_size:
            continue
        store = LegacyStore(str(path))
        try:
            rows = store.session_links(session_id)
            rows = rows or store.session_links(session_id + BRANCHES_SUFFIX)
        except Exception:
            logger.warning("The old conversations of %s cannot be read", name)
            raise
        if rows:
            said = frozenset(base_message_id(row[0]) for row in rows)
            found.append(_Copy(owner, path.parent, store, said))
    refuse_during_restore()  # 讀完再看一次：讀的時候資料庫可能正被換掉
    return found


def _trace(segments: Iterable[Any], session_id: str) -> tuple[set[int], set[int]]:
    """（有這段對話內容的前情, 有別段內容的前情）；併過的看它吃進哪些，一層一層算上去.

    換家標記只有編號與時間，不算誰的；內容清空過的（那段對話已經一起刪了）也不算。
    """
    mine: set[int] = set()
    others: set[int] = set()
    for one in segments:  # 照編號：合併段一定比它吃進的晚寫
        if one.kind not in {"merged", "handover"} and one.content:
            (mine if one.source_session == session_id else others).add(one.id)
        for group in (mine, others):
            if one.id in group and one.merged_into is not None:
                group.add(one.merged_into)
    return mine, others


async def _held(session: Mapping[str, Any]) -> _Held:
    session_id = session["id"]
    copies = await asyncio.to_thread(_copies, session, of_souls=True)
    async with get_async_db() as db:
        segments = await segments_beside(db, session_id)
    mine, others = _trace(segments, session_id)
    live = [one for one in segments if one.scope_version == 1]
    told = [
        one for one in live if one.source_session == session_id and one.kind in _HOME_SUMMARIES
    ]
    return _Held(
        copies,
        {copy.owner for copy in copies} | {one.agent_id for one in live if one.id in mine},
        not all(map(is_source_note, told)),
        any(one.id in mine & others and one.merged_into is None for one in live),
    )


def _his(souls: set[str], identity: AgentIdentity) -> set[str]:
    """這幾個靈魂裡，這個人能用的."""
    return {
        soul for soul in souls
        if identity.is_human and resource_manager.is_owner(AgentIdentity(agent_id=soul), identity)
    }


async def _may_drop(held: _Held, session: Mapping[str, Any], identity: AgentIdentity) -> bool:
    """對話和留著它的每個靈魂都是他的；沒記主人的對話，那些靈魂還要只有他一位主人."""
    if await asyncio.to_thread(_his, held.souls, identity) != held.souls:
        return False
    viewers = [await viewer_of(AgentIdentity(agent_id=s), identity.agent_id) for s in held.souls]
    return all(viewer.owns(session["owner_user_id"]) for viewer in viewers)


def _origins(copies: list[_Copy], session_id: str) -> tuple[bool, bool]:
    """（有外面的人經社群寫進來的話, 當初匯入的檔還在旁邊、靈魂讀得到）."""
    found = [(copy.folder, copy.store.origins(session_id, SNS_MESSAGE_PREFIX)) for copy in copies]
    return (
        any(from_outside for _folder, (_file, from_outside) in found),
        # 剪裁、切分記的檔名只是標籤，不會真的有那個檔
        any(file in resource_manager.list_child_names(folder) for folder, (file, _said) in found),
    )


async def look(
    session_id: str, session: Mapping[str, Any] | None, identity: AgentIdentity
) -> SoulCopyView:
    """按下刪除時問的：靈魂那裡有沒有另外留一份；``session`` 沒有＝對話已經不在了."""
    try:
        held = await _held(session or {"id": session_id, "agent_id": None})
        if not held.copies and not held.summed_up:
            return SoulCopyView(kind="none")
        if session is None:  # 只告訴那個靈魂的主人
            left = await asyncio.to_thread(_his, held.souls, identity)
            return SoulCopyView(kind="left_behind" if left else "none")
        async with get_async_db() as db:
            authors = {author for author, _sent in (await authors_of(db, session_id)).values()}
        from_outside, import_file = await asyncio.to_thread(_origins, held.copies, session_id)
        return SoulCopyView(
            kind="home" if held.summed_up else "split",
            messages=len(frozenset[str]().union(*(copy.said for copy in held.copies))),
            may_delete=await _may_drop(held, session, identity),
            merged=held.merged,
            others_wrote=is_sns_channel(session_id) or is_retired_session(session_id)
            or from_outside or bool(authors - {identity.agent_id}),
            import_file=import_file,
        )
    except Exception as exc:
        why = type(exc).__name__  # 例外的字可能帶著對話內容
        logger.warning("Could not tell what a soul keeps of %s (%s)", session_id, why)
        return SoulCopyView(kind="unknown")


def _drop(copies: list[_Copy], session_id: str, done: Counter[str]) -> None:
    """``done``：每個靈魂或模型已經刪了幾則；中途失敗也看得到刪到哪."""
    for copy in copies:
        for dropped in copy.store.drop_session(session_id):
            done[copy.owner] += dropped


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
            held = await _held(session)
            allowed = await _may_drop(held, session, identity)
        except Exception as exc:
            logger.warning(
                "Conversation %s: what a soul keeps cannot be read (%s); nothing was deleted",
                session_id, type(exc).__name__,
            )
            raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from exc
        if not allowed:
            raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
        done: Counter[str] = Counter()
        gone: set[int] = set()
        outcome = "not confirmed"  # 途中被取消就停在這裡

        async def forget(db: aiosqlite.Connection) -> None:
            """他的靈魂不再帶著這段的摘要；併過的，來源全部是這段才拿得掉."""
            segments = await segments_beside(db, session_id)
            mine, others = _trace(segments, session_id)
            his = _his({one.agent_id for one in segments}, identity)  # 失效的也算，別人的不動
            gone.update(s.id for s in segments if s.id in mine - others and s.agent_id in his)
            await forget_segments_tx(db, gone)

        try:
            result = await session_service.conditional_delete_session(
                session_id,
                revision,
                identity,
                erase_copy=partial(asyncio.to_thread, _drop, held.copies, session_id, done),
                after_delete=forget,
            )
            outcome = "deleted" if result.status == "saved" else "NOT deleted"
            return result
        finally:  # 取消時背景裡的那條會接著把靈魂那份刪完
            logger.log(
                logging.INFO if outcome == "deleted" else logging.WARNING,
                "Conversation %s and the soul's copy, by %s: %s; messages removed %s, %d summaries",
                session_id, identity.agent_id, outcome,
                dict(done), len(gone) if outcome != "NOT deleted" else 0,
            )


async def drop_model_copy(
    session_id: str, session: Mapping[str, Any], identity: AgentIdentity
) -> None:
    """對話刪掉之後，它用的一般模型的那份一起刪；刪不掉只記 log，和以前一樣留在那裡."""
    done: Counter[str] = Counter()
    try:
        copies = await asyncio.to_thread(_copies, session, of_souls=False)
        await asyncio.to_thread(_drop, copies, session_id, done)
    except Exception as exc:
        model, why = session["agent_id"], type(exc).__name__
        logger.warning("Conversation %s: %s still has messages of it (%s)", session_id, model, why)
    if done:
        by = identity.agent_id
        logger.info("Conversation %s, deleted by %s: also removed %s", session_id, by, dict(done))
