"""人開了口、對話裡卻沒有紀錄（ADR-0356、ADR-0357）：審查員看不到，之後也看不出少了一則.

主人在一段對話裡開口，不是寫下送出紀錄，就是留下資料庫的記號：這之前說的話以後不能再當長期授權的
依據。入口有三種：網頁送出（``sent_messages_db.record_turn``，寫不出紀錄就在那裡記）、其他開始
一輪的請求（``spoke_outside_web``）、一輪進行中的插話、回答提問與拒絕核准卡（``human_spoke``，另外
讓這一輪之後用原本的標準審）。新增讓人說話的方式，都要經過其中一種。MCP 工具自己跳出來的表單、
審批卡以外的核准畫面不算開口（ADR-0356 已知限制）；小幫手視窗的拒絕例外。
"""

from __future__ import annotations

import logging

from src.services.interjection_queue import interjection_queue
from src.services.stream_buffer_service import stream_buffer_service
from src.utils.async_db import session_service
from src.utils.user_intent import INTENT_MAX_MESSAGES, said_whole

logger = logging.getLogger(__name__)


async def human_spoke(session_id: str | None, stream_id: str | None) -> None:
    """先記計數（這之前沒有 await），再寫資料庫."""
    stream_buffer_service.note_human_input(session_id, stream_id)
    await remember_spoken(session_id, stream_id)


async def human_refused(session_id: str | None, stream_id: str | None) -> None:
    """人說了「不」（拒絕核准、在小幫手按拒絕或停掉程式）：也算開口，另外記在這一輪（ADR-0353）."""
    answers = stream_buffer_service.answers(session_id, stream_id)
    if answers is not None:
        answers.refused = True
    await human_spoke(session_id, stream_id)


def said_this_turn(session_id: str | None, stream_id: str | None) -> tuple[list[str], bool]:
    """這一輪插的話（最後幾則），和有沒有說過列不全的（拒絕、回答提問、過期、太長）；不在了當成有."""
    items = interjection_queue.list_items(session_id or "", stream_id or "")
    said = [one for one in items if one.status != "undelivered"][-INTENT_MAX_MESSAGES:]
    spoken = stream_buffer_service.human_inputs(session_id, stream_id)
    whole = [one for one in said if said_whole({"role": "user", "content": one.text})]
    return [one.text for one in said], spoken is None or spoken > len(whole)


async def remember_spoken(session_id: str | None, stream_id: str | None) -> None:
    """只寫資料庫的記號；無痕不寫，寫不進去只記警告、不擋人說話."""
    if not session_id or not stream_id:
        return
    if stream_buffer_service.persistence_mode(session_id, stream_id) == "persistent":
        await _note(session_id)


async def spoke_outside_web(session_id: str, speaker_id: str) -> None:
    """網頁以外的路（編輯器擴充、直接呼叫端點）開始一輪：那句話不存進對話，主人說的就留下記號."""
    await _note(session_id, speaker_id)


async def _note(session_id: str, speaker_id: str | None = None) -> None:
    try:
        await session_service.note_human_spoke(session_id, speaker_id)
    except Exception:
        logger.warning("Words without a record were not noted", exc_info=True)
