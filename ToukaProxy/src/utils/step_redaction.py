"""子代理步驟與完整輸出給畫面看之前遮金鑰（ADR-0359 PR 2）；純函式（禁令 18）.

步驟是 ``ToolStepCollector`` 收的形狀。收集器先截短才輪到這裡遮，截斷處可能留下半把金鑰：樣式認不出
半把，所以截斷說明前後那一串像金鑰的字也拿掉。掃描沒做完就整格換成固定說法，不給原文。

``re`` 比對時不放 GIL，輸出又沒有長度上限：這裡的樣式都要是線性的，而且用 ``secrets.scan`` 分段
比對，不然整個 Touka 會停住。
"""

from __future__ import annotations

import re
import string
from typing import TYPE_CHECKING, Any, Final

from src.utils.command_output_buffer import OMITTED_NOTE, SKIPPED_NOTE, TRUNCATED
from src.utils.secrets import (
    MASK,
    PRIVATE_KEY,
    PRIVATE_KEY_TO_END,
    SecretScanIncompleteError,
    find_secrets,
    is_record_secret_key,
    mask_record_secret_keys,
    scan,
)
from src.utils.tool_result_cap import TRUNCATION_NOTE_TEMPLATE
from src.utils.tool_step_collector import TRUNCATED_NOTE
from src.utils.turn_notices import MAX_NOTICE_CHARS

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_Span = tuple[int, int, str]
SCAN_FAILED_NOTE: Final = "（這段沒有顯示：檢查金鑰時沒有做完）"
_CUT = re.escape(TRUNCATED_NOTE)
# 只留頭尾或只留結尾時的說明（數字不固定），連前後的換行；結果是 JSON 時換行是跳脫過的
_LINE_BREAK = r"(?:\n|\\{1,7}n)?"
_NOTES = (TRUNCATED, OMITTED_NOTE, SKIPPED_NOTE, TRUNCATION_NOTE_TEMPLATE)
_NOTE = "|".join(re.sub(r"\\{\w+\\}", "[0-9]{1,20}", re.escape(n.strip("\n"))) for n in _NOTES)
_GAP = rf"{_LINE_BREAK}(?:{_NOTE}){_LINE_BREAK}"
_CUT_RE = re.compile(f"{_CUT}|{_GAP}")
# 截斷處的半把金鑰：緊接在截斷說明前面或後面、一串 6 個以上金鑰會用的字
_KEY_CHARS = string.ascii_letters + string.digits + "_.+/=~-"
_KEY_RUN_RE = re.compile(rf"[{_KEY_CHARS}]{{6,}}+")
# 有名字的值從哪裡開始。比對只前進過名字本身，後面的等號與引號只看不算進去：一個寫法認錯了，
# 不會把下一個名字或引號吃掉。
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
    r"""|(?P<env>[A-Z][A-Z0-9_]{0,63}+)(?==[^\s"'\\=])|[ \t]{1000,}+""",  # 很長的空白一次跳過
    re.ASCII,
)
_BLANKS = re.compile(r"[ \t]*+")
_BARE_VALUE_END_RE = re.compile(rf"""[\s"\\]|{_CUT}""")
# 同一行沒有收尾引號（grep 只留關鍵字附近）時，一長串沒有空白、引號與括號的字還是當成值
_LONG_RUN_RE = re.compile(r"""[^\s"'()\[\]{}<>\\]{8,}+""")
_URL_START_RE = re.compile(r"//(?!/)")
_URL_PASSWORD_RE = re.compile(r"""(?P<before>//[^/\s:@"']*:)[^/\s"]+(?=@)""")


def _value_end(text: str, start: int, opening: str, *, one_line: bool) -> tuple[int, int | None]:
    """找值的收尾：同一種、沒有再被跳脫的引號；沒有引號的到空白為止；或截斷說明、全文結尾.

    回（看到哪裡, 值的結尾）。``one_line``：``password: "`` 的引號也可能是一句話的結尾
    （``print("password: ")``），同一行沒有收尾就不是值，結尾是 None。只留頭尾的說明不算換行：收尾的
    引號可能在它後面那一行，那裡也沒有的話值到說明為止。
    """
    stop = _BARE_VALUE_END_RE
    if opening:
        line_end = rf"|(?P<gap>{_GAP})|\n" if one_line else ""
        stop = re.compile(rf"(?<!\\){re.escape(opening)}|{_CUT}{line_end}")
    gap: int | None = None
    for found in scan(stop, text, start):
        if found.lastgroup != "gap":
            end = found.start()
            return (end, gap) if one_line and found[0] == "\n" else (end, end)
        gap = found.start() if gap is None else gap
    return len(text), gap if one_line else len(text)


def _named_values(text: str) -> Iterator[_Span]:
    """名字像密碼的值。每個名字各自找自己的值；同一種收尾只往前找、不重找（``seen``），所以是線性時間。"""
    seen: dict[tuple[str, bool], tuple[int, int | None]] = {}
    for head in scan(_VALUE_HEAD_RE, text, skip=_BLANKS):
        if not is_record_secret_key(head["key"] or head["name"] or head["env"] or ""):
            continue
        opening = head["opening"] or ""
        start = head.end("opening") if opening else head.end() + len("=")
        kind = (opening, head["name"] is not None and opening == head["mark"])
        if kind not in seen or start > seen[kind][0]:
            seen[kind] = _value_end(text, start, opening, one_line=kind[1])
        end = seen[kind][1]
        if end is None and (run := _LONG_RUN_RE.match(text, start)):
            end = run.end()
        if end is not None and end > start:
            yield start, end, MASK


def _half_keys(text: str) -> Iterator[_Span]:
    """每個截斷說明兩邊的半把金鑰；從說明往兩邊看，多長都整串拿掉。"""
    last = 0  # 往前最多看到上一個截斷說明
    for cut in scan(_CUT_RE, text):
        start = last + len(text[last : cut.start()].rstrip(_KEY_CHARS))
        halves = _KEY_RUN_RE.match(text, start, cut.start()), _KEY_RUN_RE.match(text, cut.end())
        for half in filter(None, halves):
            yield *half.span(), ""
        last = cut.start()


def _spans(text: str) -> Iterator[_Span]:
    """要遮的每一段（開頭, 結尾, 換成什麼）：都在原文上找，一種樣式不會把另一種的線索先改掉。"""
    for hit in find_secrets(text):
        if hit.kind == PRIVATE_KEY:  # 結尾標記不可靠，遮到最後（同 ``mask_found_secrets``）
            yield hit.start, len(text), PRIVATE_KEY_TO_END
        else:
            yield hit.start, hit.end, MASK
    yield from _named_values(text)
    for slashes in scan(_URL_START_RE, text):
        if url := _URL_PASSWORD_RE.match(text, slashes.start()):
            yield url.end("before"), url.end(), MASK
    yield from _half_keys(text)


def mask_text(text: str) -> str:
    """一段文字：金鑰樣式、有名字的密碼、網址裡的密碼與截斷處的半把金鑰換掉，重疊的併成一段.

    存不進 UTF-8 的字（落單的代理字元）換成 ``?``：留著的話寫檔和回應都會失敗。
    """
    try:
        spans = sorted(_spans(text))
    except SecretScanIncompleteError:
        return SCAN_FAILED_NOTE
    out: list[str] = []
    shown_to = 0
    for start, end, shown in spans:
        if start >= shown_to:
            out += [text[shown_to:start], shown]
        else:
            out[-1] = max(out[-1], shown, key=len)  # 私鑰的說明 > 遮罩 > 拿掉
        shown_to = max(shown_to, end)
    masked = "".join([*out, text[shown_to:]])
    return masked.encode("utf-8", "replace").decode("utf-8")


def mask_strings(value: Any, mask: Callable[[str], str] = mask_text) -> Any:
    """裡面的每個字串（含鍵名）都經過 ``mask``；其他值原樣。"""
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, dict):
        return {mask(str(key)): mask_strings(item, mask) for key, item in value.items()}
    if isinstance(value, list):
        return [mask_strings(item, mask) for item in value]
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
