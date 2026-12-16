"""人開了口、對話裡卻沒有紀錄（ADR-0356、ADR-0357）：審查員看不到，之後也看不出少了一則.

主人在一段對話裡開口，不是寫下送出紀錄，就是留下資料庫的記號：這之前說的話以後不能再當長期授權的
依據。入口只有三種：網頁送出（``sent_messages_db.record_turn``，寫不出紀錄就在那裡記）、其他開始
一輪的請求（``spoke_outside_web``）、一輪進行中的插話、回答提問與拒絕核准卡（``human_spoke``，另外
讓這一輪之後用原本的標準審）。新增讓人說話的方式，都要經過其中一種。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from src.services.stream_buffer_service import stream_buffer_service
from src.utils.async_db import session_service

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity

logger = logging.getLogger(__name__)


async def human_spoke(session_id: str | None, stream_id: str | None) -> None:
    """先記計數（這之前沒有 await），再寫資料庫."""
    stream_buffer_service.note_human_input(session_id, stream_id)
    await remember_spoken(session_id, stream_id)


async def remember_spoken(session_id: str | None, stream_id: str | None) -> None:
    """只寫資料庫的記號；無痕不寫，寫不進去只記警告、不擋人說話."""
    if not session_id or not stream_id:
        return
    if stream_buffer_service.persistence_mode(session_id, stream_id) == "persistent":
        await _note(session_id)


async def spoke_outside_web(session_id: str, speaker: AgentIdentity) -> None:
    """網頁以外的路（編輯器擴充、直接呼叫端點）開始一輪：那句話不存進對話，主人說的就留下記號."""
    if speaker.is_human:
        await _note(session_id, speaker.agent_id)


async def _note(session_id: str, speaker_id: str | None = None) -> None:
    try:
        await session_service.note_human_spoke(session_id, speaker_id)
    except Exception:
        logger.warning("Words without a record were not noted", exc_info=True)
