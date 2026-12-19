"""工具結果算不算成功（畫面、hook、開發者通道的失敗紀錄共用；ADR-0124 決定 2、ADR-0292、ADR-0335）.

結構化結果為準（結構化的權限拒絕也算失敗）；沒有結構的：終端看結束碼、其他看開頭。
內容中段出現 ``Error:``／``❌`` 不算，不然讀到含這些字的輸出（例如 grep 找到的行）就會誤判。
"""

from __future__ import annotations

import re
from typing import Final

from src.services import tool_errors

# 終端自我修復（結果裡的 [EXIT_CODE: N]）：現在廣告的 execute_command、背景指令的結果
# get_command_result，以及舊名稱。只附提示文字給模型，下一次執行仍照常過政策。
TERMINAL_REPAIR_TOOLS: Final = frozenset(
    {"execute_command", "get_command_result", "bash", "terminal__bash", "execute_terminal"}
)
# 結束碼是輸出區塊的第一行（terminal._wrap_output）。指令文字排在它前面，
# 只比對這個位置，指令裡的同樣字串才不會被當成結果。
TERMINAL_EXIT_CODE: Final = re.compile(r"(?:\A|^```\n)\[EXIT_CODE: (-?\d+)\]", re.MULTILINE)
_LEGACY_FAILURE_PREFIXES: Final = ("Error:", "❌")


def unstructured_failure(name: str, result_text: str) -> bool:
    """沒有結構的結果算不算失敗：終端看結束碼，其他工具（含沒標 ``isError`` 的 MCP 結果）看開頭。"""
    exit_code = TERMINAL_EXIT_CODE.search(result_text) if name in TERMINAL_REPAIR_TOOLS else None
    if exit_code:
        return int(exit_code.group(1)) != 0
    return result_text.lstrip().startswith(_LEGACY_FAILURE_PREFIXES)


def result_counts_as_success(name: str, result_text: str) -> bool:
    """畫面上的成功與否（P2a-2）。"""
    return tool_errors.is_tool_success(result_text) or (
        not tool_errors.is_tool_error(result_text) and not unstructured_failure(name, result_text)
    )
