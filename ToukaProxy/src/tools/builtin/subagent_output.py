"""``read_subagent_output``：讀自己派出的子代理的完整結果（ADR-0359）；只讀."""

from __future__ import annotations

import json
from typing import Any, Final

from src.services.subagent_outputs import MEMORY_KEEP_SECONDS, load_output
from src.services.subagent_results import RESULT_RETENTION_SECONDS
from src.services.tool_errors import (
    RESOURCE_NOT_FOUND,
    VALIDATION_ERROR,
    build_tool_error,
    build_tool_success,
)

READ_CHARS: Final = 20_000  # 一次最多讀幾個字
_NOT_FOUND_HINT: Final = (
    "Copy output_id from full_output (full_outputs for a group) in the dispatch result, or from "
    f"<continuity>. Outputs are removed after {RESULT_RETENTION_SECONDS // 86400} days; those of "
    f"incognito chats after {MEMORY_KEEP_SECONDS // 3600} hours or when Touka restarts. "
    "If it is gone, dispatch the sub-agent again."
)
# 跳脫後的長度上限：比給模型的工具結果總上限小，換行和引號很多的程式碼也不會再被從中間切掉
_MAX_ENCODED_CHARS: Final = 30_000


def _part(text: str) -> str:
    """從頭取一段：最多 ``READ_CHARS`` 字，跳脫後太長就再對半縮短。"""
    part = text[:READ_CHARS]
    while len(json.dumps(part, ensure_ascii=False)) > _MAX_ENCODED_CHARS:
        part = part[: len(part) // 2]
    return part


async def read_subagent_output(output_id: str = "", offset: int = 0, **kwargs: Any) -> str:
    """從 ``offset`` 開始讀一段；``next_offset`` 是下一段的位置，讀完是 null.

    文字放在 ``preview``：畫面的工具列對結構化結果只顯示 message 與這一欄，人才看得到讀了什麼。
    """
    output = await load_output(kwargs["identity"], output_id)
    if output is None:
        return build_tool_error(
            RESOURCE_NOT_FOUND,
            "There is no sub-agent output with that output_id for you.",
            suggestion=_NOT_FOUND_HINT,
        )
    part = _part(output.text[offset:])
    if not part:
        return build_tool_error(
            VALIDATION_ERROR,
            f"offset is past the end: the stored output has {len(output.text)} characters.",
            suggestion="Start at 0 and continue with next_offset until it is null.",
        )
    end, stored = offset + len(part), len(output.text)
    more = end < stored
    return build_tool_success(
        f"Characters {offset}-{end} of {stored}; "
        + (f"continue with offset={end}" if more else "this is the end"),
        preview=part,
        offset=offset,
        next_offset=end if more else None,
        total_chars=output.total_chars,
    )
