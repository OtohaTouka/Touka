"""data/temp 底下系統自己用的暫存紀錄：檔名與到期清理只有這一份做法（ADR-0324、ADR-0359）.

不在任何代理人資料夾裡，代理人的檔案動詞與終端沙盒都碰不到。檔名是雜湊：磁碟上看不到編號，
別的代理人拿同一個編號也讀不到，構造上不可能路徑穿越。
"""

from __future__ import annotations

import hashlib
import logging
from typing import TYPE_CHECKING

from src.services.resource_manager import resource_manager

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

_NAME_SEPARATOR = "\0"
_NS_PER_SECOND = 1_000_000_000


def record_name(owner: str, key: str) -> str:
    """「擁有者（casefold，例如派工的靈魂）＋編號」的 SHA-256。"""
    text = f"{owner.casefold()}{_NAME_SEPARATOR}{key}"
    return f"{hashlib.sha256(text.encode('utf-8')).hexdigest()}.json"


def prune_older_than(directory: Path, cutoff_s: float) -> int:
    """刪掉資料夾頂層在 ``cutoff_s``（epoch 秒）之前寫的檔，回刪掉幾個；資料夾不存在時不建。

    頂層的檔都算（包含原子寫入中斷留下的暫存檔）；子資料夾裡的不動。

    單一檔刪不掉只記警告、繼續下一個；列不出資料夾時往外丟，由呼叫端決定（啟動時只記 log）。
    """
    cutoff_ns = int(cutoff_s * _NS_PER_SECOND)
    removed = 0
    for rel, _size, mtime_ns in resource_manager.stat_files(directory):
        if "/" in rel or mtime_ns >= cutoff_ns:
            continue
        try:
            resource_manager.remove_file(directory / rel, missing_ok=True)
        except OSError:
            logger.warning("expired temp record could not be removed: %s", rel)
        else:
            removed += 1
    return removed
