"""手動切分：較早的部分搬進舊對話庫，這段對話留下最近幾輪（ADR-0264 修訂）.

- 只有人按的那個端點（``routers/ui_split.py``）叫它，不是自動剪裁的第三個觸發點；和剪裁拿同一把鎖。
- 先歸檔、確認則數、再存回；切的、歸檔的、存回的都是鎖內讀到的同一份存檔。中途任何一步不成，
  對話一個字都沒變，重做不會多存一份。
- 讀和存都用**人**的身分（版本連身分一起算）；歸檔寫在對話綁的對象底下。
- 要留多少看大小（JSON 的 UTF-8 位元組），不只看幾輪：留下的加上網頁還沒送出去的，要放得進一次請求。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING, Any, NamedTuple

from memory_server.services.manager import VaultPathRefusedError

from src.config import MAX_REQUEST_BODY_BYTES
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.session_persistence import SavedResult, SessionChanges, SplitSessionResponse
from src.services import destructive_ops
from src.services.agent_service import agent_service
from src.services.authorization_gateway import can_access_session, can_drive_soul
from src.services.home_handover import conversation_busy
from src.services.sliding_window_service import archive_cut, sliding_window_service
from src.services.soul_prelude_service import trim_segment
from src.utils.async_db import session_service
from src.utils.soul_prelude_db import insert_segment_tx
from src.utils.time_utils import get_current_epoch_ms
from src.utils.tree_cut import cut_tree, trunk_places

if TYPE_CHECKING:
    import aiosqlite

    from src.utils.tree_cut import TreeCut

logger = logging.getLogger(__name__)

KEEP_ROUNDS = 30  # 最多留幾輪
KEEP_BYTES = 8 * 1024 * 1024  # 平常最多留這麼大，之後還有空間繼續聊
OVERHEAD_BYTES = 256 * 1024  # 一次存檔裡對話以外的欄位

# 存回時才發現的：對話沒動，照原本的說法告訴人
_SAYS_WHY = {
    ToukaException(code).error_id: code
    for code in (
        ErrorCode.SESSION_OLD_HOME_READ_ONLY,
        ErrorCode.SESSION_TURN_RUNNING,
        ErrorCode.AGENT_RESET_IN_PROGRESS,
    )
}


class _Choice(NamedTuple):
    said: SplitSessionResponse
    cut: TreeCut | None = None


def _choose(tree: dict[str, Any], pending_bytes: int) -> _Choice:
    """切在哪裡：能留幾輪留幾輪；放不下就連沒走的版本也搬；還是不行就什麼都不搬."""
    nodes = tree["messages"]
    trunk, places = trunk_places(tree)
    pairs = sliding_window_service.pair_indices([nodes[key] for key in trunk])
    sizes = {
        key: len(
            json.dumps({key: node}, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8", "replace"
            )
        )
        for key, node in nodes.items()
    }
    total, rounds = sum(sizes.values()), len(pairs)
    hard = MAX_REQUEST_BODY_BYTES - pending_bytes - OVERHEAD_BYTES
    soft = min(KEEP_BYTES, hard)
    tries = [(keep, True, soft) for keep in range(min(KEEP_ROUNDS, rounds - 1), 0, -1)]
    if rounds:
        tries += [(1, True, hard), (1, False, hard)]
    if hard <= 0 or (rounds <= KEEP_ROUNDS and total <= soft):
        tries = []
    for keep, branches, limit in tries:
        start = pairs[rounds - keep][0]
        left = sum(
            sizes[key]
            for key, place in places.items()
            if place >= start and (branches or key == trunk[place])
        )
        if left > limit:
            continue
        if left == total:  # 只有一輪、放得下：沒有東西可搬
            break
        said = SplitSessionResponse(status="split", moved_rounds=rounds - keep, kept_rounds=keep)
        return _Choice(said, cut_tree(tree, start, keep_branches=branches))
    status = "not_needed" if total <= hard else "too_large"
    return _Choice(SplitSessionResponse(status=status, moved_rounds=0, kept_rounds=rounds))


async def _read(human: AgentIdentity, session_id: str) -> tuple[str, dict[str, Any]]:
    snapshot = await session_service.read_persistence_snapshot(session_id, human)
    if snapshot.session is None:
        raise ToukaException(ErrorCode.SESSION_NOT_FOUND)
    return snapshot.revision, snapshot.session


def _archive_under(human: AgentIdentity, session: dict[str, Any]) -> tuple[AgentIdentity, bool]:
    """搬進誰的舊對話庫、是不是靈魂；對話是自己的還不夠，那個對象也要是自己能用的."""
    bound = (session["is_home"] and session["home_for_agent"]) or session["agent_id"]
    if not can_access_session(human, bound, session["owner_user_id"]):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    if not bound:
        raise ToukaException(ErrorCode.SESSION_SPLIT_UNAVAILABLE)
    passport = agent_service.identify_agent(bound) or {"agent_id": bound}
    target = AgentIdentity(agent_id=passport["agent_id"])
    soul = bool(passport.get("is_toukasoul"))
    if not can_access_session(human, target.agent_id) or (
        soul and not can_drive_soul(human, target)
    ):
        raise ToukaException(ErrorCode.SESSION_SPLIT_UNAVAILABLE)
    return target, soul


async def split_session(
    human: AgentIdentity, session_id: str, pending_bytes: int
) -> SplitSessionResponse:
    """切一次；``pending_bytes``＝網頁上還沒存進來的有多大."""
    revision, session = await _read(human, session_id)
    target, soul = _archive_under(human, session)
    if await session_service.is_old_home(session_id):
        raise ToukaException(ErrorCode.SESSION_OLD_HOME_READ_ONLY)
    since = destructive_ops.generation(target)
    if since is None:
        raise ToukaException(ErrorCode.AGENT_RESET_IN_PROGRESS)
    lock = sliding_window_service.hold(session_id)
    if conversation_busy(target, session_id) or lock.locked():  # 剪裁可能要一分鐘：不排隊
        raise ToukaException(ErrorCode.SESSION_TURN_RUNNING)
    async with lock:
        held, session = await _read(human, session_id)
        if held != revision:
            raise ToukaException(ErrorCode.SESSION_SAVE_FAILED)
        said, cut = await asyncio.to_thread(_choose, session["messages"], pending_bytes)
        if cut is None:
            return said
        now = get_current_epoch_ms()
        label = f"{target.agent_id}_split_{now}.json"
        try:
            moved, size = await asyncio.to_thread(
                archive_cut, target, session, cut, how="split", label=label
            )
        except VaultPathRefusedError as exc:  # 例如 ollama/llama3:8b：不能當資料夾名
            raise ToukaException(ErrorCode.SESSION_SPLIT_UNAVAILABLE) from exc
        except Exception as exc:
            logger.exception("Split: archive failed for %s; the chat is unchanged", session_id)
            raise ToukaException(ErrorCode.SYSTEM_ERROR) from exc

        async def _still_clear(db: aiosqlite.Connection) -> None:
            if destructive_ops.disturbed(target, since):
                raise ToukaException(ErrorCode.AGENT_RESET_IN_PROGRESS)
            if conversation_busy(target, session_id):
                raise ToukaException(ErrorCode.SESSION_TURN_RUNNING)
            if session["is_home"] and cut.trunk:  # 家：前情多一行「搬走了」，不呼叫模型
                segment = trim_segment(target, session_id, cut.trunk, None, now_ms=now)
                await insert_segment_tx(db, segment)

        result = await session_service.conditional_save_session(
            session_id,
            held,
            SessionChanges(messages=cut.kept, updatedAt=now),
            human,
            require_home=bool(session["is_home"]),
            after_write=_still_clear,
        )
    if not isinstance(result, SavedResult):
        code = getattr(result, "error_code", None)
        raise ToukaException(_SAYS_WHY.get(code, ErrorCode.SESSION_SAVE_FAILED))
    logger.info("Split: moved %d messages (%d bytes) out of %s", moved, size, session_id)
    return said.model_copy(update={"to_soul": soul})
