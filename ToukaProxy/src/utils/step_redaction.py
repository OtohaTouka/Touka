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
from src.utils.turn_notices import MAX_NOTICE_CHARS

SCAN_FAILED_NOTE: Final = "（這段沒有顯示：檢查金鑰時沒有做完）"
_CUT = re.escape(TRUNCATED_NOTE)
# 截斷處的半把金鑰：一串金鑰會用的字，後面就是截斷說明。前面的 (?<!…) 讓每一串只從頭試一次
_HALF_TOKEN_RE = re.compile(
    rf"(?<![A-Za-z0-9_.+/=~-])[A-Za-z0-9_.+/=~-]{{6,}}+(?={_CUT})", re.ASCII
)
# 有名字的值從哪裡開始。比對只前進過名字本身，後面的等號與引號只看不算進去：一個寫法認錯了，
# 不會把下一個名字或引號吃掉（見 ``_secret_spans``）。
# - ``"password": "``、``["API_KEY"] = '``：鍵名有引號；引號前可以有反斜線（改檔工具的結果是 JSON，
#   檔案內容在裡面再跳脫一層）
# - ``password = "``、``password: str = "``、``password: """``：鍵名沒有引號
# - ``DB_PASSWORD=``：大寫的環境變數，值沒有引號
_QUOTE = r"""\\{0,7}["']"""
_NAME = r"[A-Za-z0-9_.-]{1,64}+"
_VALUE_HEAD_RE = re.compile(
    rf"""(?:(?P<quote>{_QUOTE})(?P<key>{_NAME})(?P=quote)|(?<![A-Za-z0-9_.-])(?P<name>{_NAME}))"""
    r"""(?=\]?[ \t]*(?::=?|=>?|:[^=:"'\\\n]{1,60}=)(?!=)[ \t]*[A-Za-z]{0,2}"""
    rf"""(?P<opening>(?P<mark>{_QUOTE})(?:(?P=mark){{2}})?))"""
    r"""|(?P<env>[A-Z][A-Z0-9_]{0,63}+)(?==[^\s"'\\=])""",
    re.ASCII,
)
_BARE_VALUE_END_RE = re.compile(rf"""[\s"\\]|{_CUT}""")
_URL_PASSWORD_RE = re.compile(r"""(//[^/\s:@"']*:)[^/\s"]+(?=@)""")


def _value_end(text: str, start: int, opening: str, *, one_line: bool) -> tuple[int, int | None]:
    """找值的收尾：同一種、沒有再被跳脫的引號；沒有引號的到空白為止；或截斷說明、全文結尾.

    回（看到哪裡, 值的結尾）。``one_line``：``password: "`` 的引號也可能是一句話的結尾
    （``print("password: ")``），同一行沒有收尾就不是值，結尾是 None。
    """
    stop = _BARE_VALUE_END_RE
    if opening:
        line_end = r"|\n" if one_line else ""
        stop = re.compile(rf"(?<!\\){re.escape(opening)}|{_CUT}{line_end}")
    found = stop.search(text, start)
    if one_line and (found is None or found[0] == "\n"):
        return found.start() if found else len(text), None
    end = found.start() if found else len(text)
    return end, end


def _secret_spans(text: str) -> list[tuple[int, int]]:
    """要遮的值在哪裡（開頭, 結尾）。每個鍵名各自找自己的值，一個寫法認錯了不會讓後面的漏掉.

    同一種收尾只往前找、不重找（``seen``），所以再多鍵名也是線性時間。
    """
    spans: list[tuple[int, int]] = []
    seen: dict[tuple[str, bool], tuple[int, int | None]] = {}
    for head in _VALUE_HEAD_RE.finditer(text):
        if not is_record_secret_key(head["key"] or head["name"] or head["env"]):
            continue
        opening = head["opening"] or ""
        start = head.end("opening") if opening else head.end() + len("=")
        kind = (opening, head["name"] is not None and opening == head["mark"])
        if kind not in seen or start > seen[kind][0]:
            seen[kind] = _value_end(text, start, opening, one_line=kind[1])
        end = seen[kind][1]
        if end is not None and end > start:
            spans.append((start, end))
    return sorted(spans)


def _mask_named_values(text: str) -> str:
    """鍵名要遮的值換成 ``MASK``；重疊的併成一段。"""
    out: list[str] = []
    shown_to = 0
    for start, end in _secret_spans(text):
        if start >= shown_to:
            out += [text[shown_to:start], MASK]
        shown_to = max(shown_to, end)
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


def mask_notice(notice: dict[str, Any]) -> dict[str, Any]:
    """一則小提示的複本。它的字截短時沒有說明，補上說明，截斷處的半把金鑰才會一起處理。"""
    params = {
        key: value + TRUNCATED_NOTE
        if isinstance(value, str) and len(value) >= MAX_NOTICE_CHARS
        else value
        for key, value in notice.get("params", {}).items()
    }
    return mask_strings({**notice, "params": params})


def mask_step(step: dict[str, Any]) -> dict[str, Any]:
    """一個步驟的複本：秘密鍵的值整個換掉，其他文字（工具名、編號也是模型寫的）都遮過。"""
    return mask_strings(mask_record_secret_keys(step))
