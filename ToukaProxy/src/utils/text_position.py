"""回覆文字寫到哪裡：工具步驟的文字位置（chat-readability A2 PR A）.

網頁在工具開始時記下「這則回覆已經送出幾個字」，畫面照這個位置把文字切開、把工具放進去。
後端存檔（心跳、網頁文字版、IDE／API、SNS）用同一套規則算，存下的位置才和網頁一致：

- 哪些資料算文字：和前端 ``ToukaChat/src/lib/chat/streamText.ts`` 的 ``sseTextDelta`` 一樣
  （``reasoning_content`` 是非空字串的整塊不算；``choices[0].delta.content`` 算；
  ``content_block_delta`` 的 ``delta.text`` 算）。Touka 自己的事件都不帶這些欄位，
  所以不用抄前端的事件清單（測試釘住）。
- 字數單位是 UTF-16（和 JavaScript 字串長度一樣），表情符號這類字算 2。

純函式，沒有副作用。
"""

from __future__ import annotations

from typing import Any


def _choice_delta(payload: dict[str, Any]) -> dict[str, Any]:
    """``choices[0].delta``；沒有或格式不對回空的."""
    choices = payload.get("choices")
    first = choices[0] if isinstance(choices, list) and choices else None
    delta = first.get("delta") if isinstance(first, dict) else None
    return delta if isinstance(delta, dict) else {}


def sse_reasoning_delta(payload: dict[str, Any]) -> str:
    """一筆串流資料帶的思考（``delta.reasoning_content``）；沒有回空字串."""
    thought = _choice_delta(payload).get("reasoning_content")
    return thought if isinstance(thought, str) else ""


def sse_text_delta(payload: Any) -> str:
    """一筆串流資料帶的回覆文字；不是文字（事件、思考、格式不對）回空字串."""
    if not isinstance(payload, dict) or sse_reasoning_delta(payload):
        return ""
    content = _choice_delta(payload).get("content")
    if isinstance(content, str) and content:
        return content
    if payload.get("type") == "content_block_delta":
        delta = payload.get("delta")
        text = delta.get("text") if isinstance(delta, dict) else None
        if isinstance(text, str):
            return text
    return ""


def utf16_len(text: str) -> int:
    """字串在 JavaScript 裡的長度（UTF-16 code unit 數）.

    落單的 surrogate 和 JS 一樣算 1，不丟例外。
    """
    return len(text.encode("utf-16-le", "surrogatepass")) // 2
