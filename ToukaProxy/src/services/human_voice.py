"""人在一輪進行中開了口：插話、回答提問、拒絕核准卡（ADR-0356、ADR-0357）.

這些話不在對話的訊息裡，審查員看不到。記兩個地方：這一輪之後用原本的標準審（串流的計數），以後也
不能再引用這之前的話（資料庫的記號）。新增讓人在進行中說話的方式，都要經過這裡。
"""

from __future__ import annotations

import logging

from src.services.stream_buffer_service import stream_buffer_service
from src.utils.async_db import session_service

logger = logging.getLogger(__name__)


async def human_spoke(session_id: str | None, stream_id: str | None) -> None:
    """先記計數（這之前沒有 await），再寫資料庫；無痕不寫，寫不進去只記警告、不擋人說話."""
    stream_buffer_service.note_human_input(session_id, stream_id)
    if not session_id or not stream_id:
        return
    if stream_buffer_service.persistence_mode(session_id, stream_id) != "persistent":
        return
    try:
        await session_service.note_human_spoke(session_id)
    except Exception:
        logger.warning("The human's words in this turn were not noted", exc_info=True)
