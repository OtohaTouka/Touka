"""啟動時清掉不該再留的完整紀錄（ADR-0382 決定 13）：對話已經不在的，和他刪掉滿 30 天的那幾則.

三件事都成立才刪：標成移除滿 30 天、現在的對話裡沒有、每個靈魂的舊對話庫都讀到了而且都沒有。後兩件
不成立時清掉標記（那一則其實還在）。讀不到、看不懂都不當成沒有：整個停在那裡、留著，下次啟動再試。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Final

from memory_server.services.legacy_store import LegacyStore

from src.services.resource_manager import resource_manager
from src.utils import turn_records_db
from src.utils.async_db import guarded_db
from src.utils.time_utils import get_current_epoch_ms

logger = logging.getLogger(__name__)

KEEP_REMOVED_MS: Final = 30 * 24 * 60 * 60 * 1000  # 刪錯了還可以放回來的期間


def _archived(nodes: set[str]) -> set[str]:
    """還在任何一個靈魂的舊對話庫裡的；有一個讀不到就丟例外."""
    found: set[str] = set()
    for _name, path in resource_manager.legacy_archive_files() if nodes else ():
        found |= LegacyStore(str(path)).stored_ids(nodes)
    return found


async def clean_turn_records() -> None:
    """啟動時在背景跑一次；不擋啟動、不往外丟."""
    try:
        cutoff = get_current_epoch_ms() - KEEP_REMOVED_MS
        async with guarded_db() as db:
            await turn_records_db.forget_strays(db)
            await db.commit()
            removed = await turn_records_db.removed_before(db, cutoff)
            # 先看對話、再看舊對話庫：剪裁先存進舊對話庫才從對話拿掉，反過來會剛好兩邊都沒看到
            present = {sid: await turn_records_db.in_tree(db, sid) for sid in removed}
        archived = await asyncio.to_thread(_archived, set().union(*removed.values()))
        for sid, nodes in removed.items():
            async with guarded_db() as db:
                await db.execute("BEGIN IMMEDIATE")
                keep = archived | present[sid] | await turn_records_db.in_tree(db, sid)
                await turn_records_db.forget_removed(db, sid, nodes, keep, cutoff)
                await db.commit()
    except Exception:
        logger.warning("Old full records were left in place until the next start", exc_info=True)
