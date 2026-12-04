"""模型寫的文字進 prompt 前的單行與控制字元處理（ADR-0285，禁令 18）。純函式、沒有 I/O。

任務看板、前情摘要與家對話裡的文字是模型或舊紀錄寫的。區塊 tag 的中和在
``memory_server.utils.historical_data.neutralize_tags``；這裡只處理「看起來像換行」與
控制字元，必須在中和**之前**套用：中和之後才刪掉控制字元的話，``<``、NUL、``/tag>``
這種寫法會重組成真的 tag。
"""

from __future__ import annotations

import re

# 換行換成可見的符號：str.splitlines() 會切開的字元都算。
LINE_BREAK_MARK = chr(0x23CE)
_LINE_BREAK = re.compile("\r\n|[\n\r\x0b\x0c\x1c\x1d\x1e\x85" + chr(0x2028) + chr(0x2029) + "]")
# 其他控制字元換成空白；保留 tab、換行、\x0b、\x0c 與 \r，讓多行的舊紀錄照樣是多行。
_CONTROL_CHAR = re.compile("[\x00-\x08\x0e-\x1f\x7f]")


def blank_control_chars(text: str) -> str:
    """控制字元換成空白；tab 與 LF、CR、VT、FF 保留，檔案／群組／記錄分隔字元也換成空白。"""
    return _CONTROL_CHAR.sub(" ", text)


def single_line(text: str) -> str:
    """換行換成 ``⏎``、其他控制字元換成空白，整段只會是一行。"""
    return blank_control_chars(_LINE_BREAK.sub(LINE_BREAK_MARK, text))


def _visible_break(match: re.Match[str]) -> str:
    return "\n" if match.group() == "\n" else LINE_BREAK_MARK + "\n"


def visible_line_breaks(text: str) -> str:
    """保留多行，但每個換行字元在畫面上都真的換行（審批卡的程式與指令，ADR-0345）.

    只有單獨的 LF 照舊；CRLF、單獨的 CR、VT、FF、檔案／群組／記錄分隔字元、NEL、U+2028、U+2029
    換成 ``⏎`` 加 LF。瀏覽器的 pre-wrap 不在 LF 以外的字元斷行，Python 卻把單獨的 CR 當換行、
    JavaScript 也把 CR、U+2028、U+2029 當換行：不轉的話，畫面上像是被註解掉的那一行其實會執行。
    其他字元（VT、FF、NEL 等）轉成記號是保守做法。CRLF 也標出來：bash 會把 CR 留在那一行的結尾。
    """
    return _LINE_BREAK.sub(_visible_break, text)
