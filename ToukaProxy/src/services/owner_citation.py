"""請審查員看使用者較早說過的那句（第二批 PR-B2b，ADR-0357）.

不寫清單、不放行任何東西。能用的條件和審查員的新標準一樣，只差不看動作；候選是開始這一輪時算好的
（``SentState.earlier``），這裡不再讀對話，只讀會讓它失效的狀態。每次送審還會再核對一次（``citable``）。
"""

from __future__ import annotations

import logging
from enum import StrEnum
from typing import Any

from src.services.attended_review import attended_turn_context
from src.services.stream_buffer_service import stream_buffer_service
from src.utils.async_db import session_service
from src.utils.grant_evidence import citable
from src.utils.owner_citation import (
    MAX_CITATIONS_PER_TURN,
    MAX_CITE_ATTEMPTS_PER_TURN,
    find_quote,
)
from src.utils.owner_message import SENT_STATE_KEY
from src.utils.presence import TURN_STREAM_ID

logger = logging.getLogger(__name__)


class CiteResult(StrEnum):
    """引用的結果；工具照這個回話."""

    FOUND = "found"
    UNAVAILABLE = "unavailable"
    FULL = "full"
    TOO_MANY_ATTEMPTS = "too_many_attempts"
    NOT_FOUND = "not_found"
    AMBIGUOUS = "ambiguous"


async def cite_message(ctx: Any, session_id: str | None, quote: str) -> CiteResult:
    """在這一輪那則之前找剛好一則自己說的部分含 ``quote`` 的話，記進這一輪."""
    turn = stream_buffer_service.citations(session_id, ctx.get(TURN_STREAM_ID))
    if turn is None or session_id is None:
        return CiteResult.UNAVAILABLE
    if len(turn.cited) >= MAX_CITATIONS_PER_TURN:
        return CiteResult.FULL
    if turn.attempts >= MAX_CITE_ATTEMPTS_PER_TURN:
        return CiteResult.TOO_MANY_ATTEMPTS
    turn.attempts += 1
    context = await attended_turn_context(ctx, session_id)
    if context is None:
        return CiteResult.UNAVAILABLE
    desk, earlier = context.desk, ctx[SENT_STATE_KEY].earlier
    try:
        state = await session_service.review_grant_state(session_id, desk.latest.node_id)
    except Exception:
        logger.warning("Review grants could not be read for a citation", exc_info=True)
        return CiteResult.UNAVAILABLE
    if state is None:
        return CiteResult.UNAVAILABLE
    usable = [message for message in earlier if citable(message, state, desk.requester_id)]
    found = find_quote(quote, usable)
    if len(found) != 1:
        return CiteResult.AMBIGUOUS if found else CiteResult.NOT_FOUND
    if found[0] not in turn.cited:
        # 同一則回覆的工具同時跑：等資料庫的時候別的引用可能記滿了（從這裡到記下沒有 await）
        if len(turn.cited) >= MAX_CITATIONS_PER_TURN:
            return CiteResult.FULL
        turn.cited.append(found[0])
    return CiteResult.FOUND
