"""「從 AGENTS.md 匯入」給審查員的規則（第 22 項 E3，ADR-0340）的常數與純函式.

匯入只讀專案根目錄的 ``AGENTS.md``，經 ``resource_manager.read_project_rules_file``（不跟隨連結、
只收一般檔案）。讀的上限比欄位上限大：維護者先載入、再刪到 8,000 字以內，8,000 字只在存的時候擋。
"""

from __future__ import annotations

from typing import Final

PROJECT_RULES_FILE: Final = "AGENTS.md"
IMPORT_READ_LIMIT_BYTES: Final = 256 * 1024

# read_project_rules_file 回的狀態
RULES_FILE_OK: Final = "ok"
RULES_FILE_MISSING: Final = "missing"
RULES_FILE_NOT_FILE: Final = "not_file"  # 連結、資料夾或其他不是一般檔案的東西
RULES_FILE_TOO_LARGE: Final = "too_large"

_BOM = "\ufeff"


def decode_rules_file(data: bytes) -> str:
    """UTF-8 解碼（壞位元組換成替代字元）、去掉開頭的 BOM；換行照原樣."""
    return data.decode("utf-8", errors="replace").removeprefix(_BOM)
