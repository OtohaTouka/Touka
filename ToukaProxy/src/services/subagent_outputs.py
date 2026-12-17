"""子代理的完整結果：結果欄只放結尾，全文存在這裡，派它的靈魂用編號一段段讀（ADR-0359）.

- 一般對話寫在 data 底下的系統暫存 ``temp/subagent_outputs``（位置與檔名的道理見
  ``temp_records``），保留期限和耐久結果一樣；啟動時、每次存與讀時清掉過期的。
- 無痕對話只放記憶體，不寫硬碟；``MEMORY_KEEP_SECONDS`` 之後、太多筆或 Touka 重啟就沒有了。

全文不遮金鑰：這是子代理交給派它的靈魂的答案，結果欄本來就沒遮，遮了會改壞程式碼。
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, ValidationError

from src.services.resource_manager import resource_manager
from src.services.subagent_results import RESULT_RETENTION_SECONDS
from src.services.temp_records import prune_older_than, record_name
from src.utils.time_utils import get_current_epoch

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity

logger = logging.getLogger(__name__)

_SUBDIR = "subagent_outputs"
_ID_BYTES = 16
MAX_OUTPUT_CHARS = 200_000
MEMORY_KEEP_SECONDS = 2 * 3600
MEMORY_KEEP = 50
_CUT_NOTE = "\n…（中間 {omitted} 字太長沒有保存）…\n"


class SubagentOutput(BaseModel):
    """一份全文；``total_chars`` 是子代理原本寫的長度（太長時中間沒有保存）。"""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    text: str
    total_chars: int


# 無痕的：檔名（雜湊）→（存的時間, 全文），舊的在前
_memory: dict[str, tuple[float, SubagentOutput]] = {}


def _outputs_dir() -> Path:
    return Path(resource_manager.get_temp_path(_SUBDIR))


def _output_path(identity: AgentIdentity, output_id: str) -> Path:
    return _outputs_dir() / record_name(identity.agent_id, output_id)


def prune_expired_outputs() -> int:
    """刪掉超過保留期限的全文，回刪掉幾個（做法與例外見 ``prune_older_than``）。"""
    return prune_older_than(_outputs_dir(), get_current_epoch() - RESULT_RETENTION_SECONDS)


def _prune_logged() -> None:
    try:
        prune_expired_outputs()
    except OSError:
        logger.warning("expired subagent outputs were not pruned", exc_info=True)


def _prune_memory(keep: int) -> None:
    """過期的拿掉，再只留最新的 ``keep`` 筆。"""
    cutoff = get_current_epoch() - MEMORY_KEEP_SECONDS
    fresh = [item for item in _memory.items() if item[1][0] > cutoff]
    _memory.clear()
    _memory.update(fresh[-keep:])


def _shortened(text: str) -> SubagentOutput:
    """太長時頭尾各留一半，中間寫明省略了幾個字。"""
    omitted = len(text) - MAX_OUTPUT_CHARS
    if omitted <= 0:
        return SubagentOutput(text=text, total_chars=len(text))
    half = MAX_OUTPUT_CHARS // 2
    kept = text[:half] + _CUT_NOTE.format(omitted=omitted) + text[-half:]
    return SubagentOutput(text=kept, total_chars=len(text))


def _write(path: Path, output: SubagentOutput) -> None:
    _prune_logged()
    resource_manager.write_json(path, output.model_dump())


def _read(path: Path) -> SubagentOutput | None:
    _prune_logged()
    try:
        return SubagentOutput.model_validate(resource_manager.read_json(path))
    except ValidationError:  # 沒有這個檔（None）或內容看不懂
        return None


async def save_output(identity: AgentIdentity, text: str, *, incognito: bool) -> str:
    """存一份全文，回讀取編號（猜不到的隨機字串）；寫不進去時往外丟，由呼叫端決定。"""
    output_id = secrets.token_urlsafe(_ID_BYTES)
    path, output = _output_path(identity, output_id), _shortened(text)
    if incognito:
        _memory[path.name] = (get_current_epoch(), output)
        _prune_memory(MEMORY_KEEP)
    else:
        await asyncio.to_thread(_write, path, output)
    return output_id


async def load_output(identity: AgentIdentity, output_id: str) -> SubagentOutput | None:
    """讀回自己派出的子代理的全文；不存在、過期或是別人的都回 None。"""
    _prune_memory(MEMORY_KEEP)
    path = _output_path(identity, output_id)
    held = _memory.get(path.name)
    return held[1] if held else await asyncio.to_thread(_read, path)


def reset_for_test() -> None:
    """測試之間清空記憶體。"""
    _memory.clear()
