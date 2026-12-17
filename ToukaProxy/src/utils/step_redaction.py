"""子代理步驟與完整輸出給畫面看之前遮金鑰（ADR-0359 PR 2）；純函式（禁令 18）.

步驟是 ``ToolStepCollector`` 收的形狀。收集器先截短才輪到這裡遮，截斷處可能留下半把金鑰：樣式認不出
半把，所以截斷說明前面那一串像金鑰的字也拿掉。掃描沒做完就整格換成固定說法，不給原文。

``re`` 比對時不放 GIL，這裡的樣式都要是線性的：輸出沒有長度上限，平方時間的樣式會讓整個 Touka 停住。
"""

from __future__ import annotations

import re
from typing import Any, Final

from src.utils.secrets import (
    MASK,
    SecretScanIncompleteError,
    is_record_secret_key,
    mask_found_secrets,
    mask_record_secret_keys,
)
from src.utils.tool_step_collector import TRUNCATED_NOTE

SCAN_FAILED_NOTE: Final = "（這段沒有顯示：檢查金鑰時沒有做完）"
_CUT = re.escape(TRUNCATED_NOTE)
# 截斷處的半把金鑰：一串金鑰會用的字，後面就是截斷說明。前面的 (?<!…) 讓每一串只從頭試一次
_HALF_TOKEN_RE = re.compile(
    rf"(?<![A-Za-z0-9_.+/=~-])[A-Za-z0-9_.+/=~-]{{6,}}+(?={_CUT})", re.ASCII
)
# 有名字的值的開頭：``"password": "``、``password = "``（冒號也算）、``DB_PASSWORD=``。引號前可以有
# 反斜線：改檔工具的結果是 JSON，檔案內容在裡面再跳脫一層
_NAMED_VALUE_RE = re.compile(
    r"""(?P<quote>\\{0,7}["'])(?P<key>[A-Za-z0-9_.-]{1,64})(?P=quote)[ \t]*:[ \t]*(?P=quote)"""
    r"""|(?<![A-Za-z0-9_.-])(?P<name>[A-Za-z0-9_.-]{1,64})[ \t]*[:=][ \t]*"""
    r"""(?P<opening>\\{0,7}["'])"""
    r"""|(?P<env>[A-Z][A-Z0-9_]{0,63})=(?=[^\s"'\\=])""",
    re.ASCII,
)
_BARE_VALUE_END_RE = re.compile(rf"""[\s"'\\]|{_CUT}""")
_URL_PASSWORD_RE = re.compile(r"""(//[^/\s:@"']+:)[^/\s@"']+(?=@)""")


def _value_end(text: str, head: re.Match[str]) -> int | None:
    """值到哪裡為止：同一種、沒有再被跳脫的引號；沒有引號的到空白為止；或截斷說明、全文結尾.

    ``password: "`` 的引號也可能是一句話的結尾（``print("password: ")``）：同一行沒有收尾就不是值，
    回 None。
    """
    quote, stop = head["quote"] or head["opening"], _BARE_VALUE_END_RE
    if quote:
        line_end = r"|\n" if head["opening"] else ""
        stop = re.compile(rf"(?<!\\){re.escape(quote)}|{_CUT}{line_end}")
    found = stop.search(text, head.end())
    if head["opening"] and (found is None or found[0] == "\n"):
        return None
    return found.start() if found else len(text)


def _mask_named_values(text: str) -> str:
    """鍵名要遮的值換成 ``MASK``（認得的寫法見 ``_NAMED_VALUE_RE``）。"""
    out: list[str] = []
    shown_to = 0
    for head in _NAMED_VALUE_RE.finditer(text):
        name = head["key"] or head["name"] or head["env"]
        if head.start() < shown_to or not is_record_secret_key(name):
            continue
        end = _value_end(text, head)
        if end is not None:
            out += [text[shown_to : head.end()], MASK]
            shown_to = end
    return "".join([*out, text[shown_to:]])


def mask_text(text: str) -> str:
    """一段文字：金鑰樣式、有名字的密碼、網址裡的密碼與截斷處的半把金鑰換掉.

    存不進 UTF-8 的字（落單的代理字元）換成 ``?``：留著的話寫檔和回應都會失敗。
    """
    try:
        masked = mask_found_secrets(text)
    except SecretScanIncompleteError:
        return SCAN_FAILED_NOTE
    masked = _URL_PASSWORD_RE.sub(rf"\g<1>{MASK}", _mask_named_values(masked))
    return _HALF_TOKEN_RE.sub("", masked).encode("utf-8", "replace").decode("utf-8")


def mask_strings(value: Any) -> Any:
    """裡面的每個字串（含鍵名）都經過 ``mask_text``；其他值原樣。"""
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, dict):
        return {mask_text(str(key)): mask_strings(item) for key, item in value.items()}
    if isinstance(value, list):
        return [mask_strings(item) for item in value]
    return value


def mask_step(step: dict[str, Any]) -> dict[str, Any]:
    """一個步驟的複本：秘密鍵的值整個換掉，其他文字（工具名、編號也是模型寫的）都遮過。"""
    return mask_strings(mask_record_secret_keys(step))
