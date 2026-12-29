"""使用者原意（ADR-0246 U2c-2）：給 Auto 審查員當證據的資料，不是指令。

純函式＋常數（禁令 18）。只產生、不送出、不落地：結果只放在記憶體的 ctx（無痕也一樣）。
只收人類原話（禁令 64 ③）：SNS 外人訊息、前端內嵌的附件、子代理的派工目標都不算（R-2c）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal

from src.adapters.content_normalize import normalize_message_content
from src.utils.group_member_view import peer_marker_index

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

INTENT_MAX_MESSAGES = 3
INTENT_MAX_CHARS = 1000
BEFORE_MAX_CHARS = 2000  # 自動想起看前一則的開頭這麼多字：找的時間照字數平方長
INTENT_TRUNCATION_MARK = "…[truncated]"
# 新標準（有人在場、在專用空間的專案裡做事）看得到的範圍；每則上限仍是 INTENT_MAX_CHARS
ATTENDED_MAX_MESSAGES = 20
ATTENDED_TOTAL_CHARS = 8000
SYSTEM_SPEAKER = "System"
# 系統寫進對話的 user 訊息開頭（heartbeat.py 用同一組常數組字；前端送來時 name 會被剝掉）
PULSE_NUDGE_PREFIX = "【脈衝能量補給："
SYSTEM_NUDGE_PREFIX = "【系統】"
HEARTBEAT_INIT_PREFIX = "【目前系統時間："
# 初始提示開頭那行之後的說明（ADR-0323）：在家對話裡看起來不像人當下親口說的
HEARTBEAT_INIT_NOTE = "〔這是排程心跳的預設提示，由系統送出，不是人當下說的話〕"
# SNS 外人訊息（sns_gateway 存檔與送出時加的開頭）：外人不是這個靈魂的人類，不能替代理人授權
SNS_MESSAGE_PREFIX = "【SNS 外部訊息】"
# 前端內嵌的附件（buildTextInlinePart／buildFileRefHint 接在人類文字後面）：從第一個標記起都
# 不是人類原話，整段排除（附件內容可能偽造結束標記，所以不找結尾）
ATTACHMENT_MARKERS = ("[Attached file: ", "[Uploaded file: ")


class IntentSource(StrEnum):
    """原意來源。"""

    CHAT = "chat"  # 對話：最後 3 則人類訊息
    HEARTBEAT = "heartbeat_init_prompt"  # 心跳：排程寫的 init_prompt（已消毒）
    RETRIGGER = "retrigger_last_human"  # UI 重跑：最後一則人類節點
    AWAY_PERMIT = "away_permit"  # 離開許可：主人開許可時寫的目標，這一輪原本的原意在 parent
    SUBAGENT = "subagent"  # 子代理：沒有人類訊息，人類原意在 parent（派工目標是代理人轉述，不收）


@dataclass(frozen=True)
class UserIntent:
    """標成資料：只能放進分隔區塊當證據，任何文字都不得被當成指令。"""

    source: IntentSource
    messages: tuple[str, ...]
    parent: UserIntent | None = None
    trust: Literal["data"] = "data"


@dataclass(frozen=True)
class AttendedIntent:
    """新標準的原意：第一則、這一輪這則、中間較新的幾則，和放不下而略掉的則數."""

    first: str | None
    others: tuple[str, ...]  # 由舊到新，不含第一則與這一輪這則
    latest: str | None
    omitted_messages: int = 0
    latest_truncated: bool = False  # 這一輪這則有一段沒送：太長，或從附件標記起被截掉
    trust: Literal["data"] = "data"

    @property
    def latest_missing(self) -> bool:
        """這一輪沒有人打的字（取不到原文、只有附件）：不用新標準."""
        return self.latest is None


# 前端點擊送出時寫在 user 節點 ``origin`` 的值
TOUCH_ORIGIN = "touch"


def _truncate(text: str) -> str:
    text = text.strip()
    if len(text) > INTENT_MAX_CHARS:
        text = text[:INTENT_MAX_CHARS] + INTENT_TRUNCATION_MARK
    return text


def _field(message: Any, key: str) -> Any:
    return message.get(key) if isinstance(message, dict) else getattr(message, key, None)


def _text(content: Any) -> str:
    """只取文字；tool_result、圖片等區塊不算人說的話。"""
    if isinstance(content, str):
        return content.strip()
    blocks = content if isinstance(content, list) else []
    parts = [b.get("text") for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
    return "\n".join(p for p in parts if isinstance(p, str) and p).strip()


def _without_attachments(text: str) -> str:
    """附件與群聊成員發言（ADR-0322）都不是人類原話：從第一個標記起整段排除。"""
    cut = min((i for m in ATTACHMENT_MARKERS if (i := text.find(m)) >= 0), default=len(text))
    peer = peer_marker_index(text)
    if peer is not None:
        cut = min(cut, peer)
    return text[:cut].strip()


# 輸入框的 ``@檔案``（寫法同前端 ``lib/mentions.ts``；後引號漏了就算到行尾）：檔名可能是代理人取的
FILE_MENTION = (
    r"(?<![A-Za-z0-9_./])@"
    r"(?:\"[^\"\n]*\"?|[^\s\",()，。、！？；：（）「」『』【】〔〕《》]+)"
)


def names_a_file(text: str) -> bool:
    """這段話用 ``@檔案`` 提到檔；``@小明`` 也算，分不出來."""
    return re.search(FILE_MENTION, text) is not None


# 對話裡不算人說的話的開頭：脈衝與系統提醒、心跳寫進對話的初始提示
_CHAT_EXCLUDED = (PULSE_NUDGE_PREFIX, SYSTEM_NUDGE_PREFIX, HEARTBEAT_INIT_PREFIX)


def _human_text(content: Any, excluded: tuple[str, ...]) -> str:
    """一則內容裡人打的字（還沒截短）；附件、外人訊息、系統寫的都回空字串。"""
    text = _without_attachments(_text(content))
    return "" if text.startswith((SNS_MESSAGE_PREFIX, *excluded)) else text


def _speaker_messages(messages: Any) -> list[Any]:
    """User 角色、不是系統掛名的訊息（內容還沒過濾）。"""
    return [
        message
        for message in messages or []
        if _field(message, "role") == "user" and _field(message, "name") != SYSTEM_SPEAKER
    ]


def said_in(node: Mapping[str, Any]) -> str:
    """存下的一則裡審查員會看到的人話（還沒截短）；系統寫的、外人的、只有附件的是空的.

    「一則話寫成什麼字」只由這裡決定，只看 ``role`` 與 ``content``：送出紀錄的指紋只蓋得住文字，其他
    欄位（``name``、``interjections``、``attachment``……）別人改了對不出來，不能影響看到的字。
    """
    if node.get("role") != "user":
        return ""
    return _human_text(normalize_message_content(node.get("content")), _CHAT_EXCLUDED)


def said_whole(node: Mapping[str, Any]) -> str | None:
    """整則都是人打的字而且不超過上限才回全文：只看得到一部分，就不知道有沒有限制或例外."""
    text, content = said_in(node), node.get("content")
    whole = isinstance(content, str) and text == content.strip()
    return text if whole and 0 < len(text) <= INTENT_MAX_CHARS else None


def _human_texts(messages: Any, excluded: tuple[str, ...]) -> list[str]:
    texts = (_human_text(_field(m, "content"), excluded) for m in _speaker_messages(messages))
    return [_truncate(text) for text in texts if text]


def human_words(messages: Any, most: int) -> Iterator[str]:
    """這段對話裡人打的字，從新到舊一則一則給，合計最多 ``most`` 字（``web_fetch`` 找網址用）.

    過濾和 ``chat_intent`` 一樣；夾了圖的訊息先還原成文字。
    """
    for message in reversed(_speaker_messages(messages)):
        if most <= 0:
            return
        content = normalize_message_content(_field(message, "content"))
        if text := _human_text(content, _CHAT_EXCLUDED)[:most]:
            yield text
            most -= len(text)


def said_just_now(messages: Any) -> tuple[str, str] | None:
    """（這一則, 他緊接在前面那一則的開頭）裡人打的字；這一則不是人打的回 None（自動想起用）."""
    said = _speaker_messages(messages)[-2:]
    if not said or said[-1] is not messages[-1]:
        return None
    before, now = [
        _human_text(normalize_message_content(_field(message, "content")), _CHAT_EXCLUDED)
        for message in (said[0] if len(said) > 1 else None, said[-1])
    ]
    return (now, before[:BEFORE_MAX_CHARS]) if now else None


def chat_intent(messages: Any) -> UserIntent:
    """對話：最後 3 則人類 user 訊息；nudge 與心跳寫進對話的 init_prompt 都不算。"""
    texts = _human_texts(messages, _CHAT_EXCLUDED)[-INTENT_MAX_MESSAGES:]
    return UserIntent(IntentSource.CHAT, tuple(texts))


def chat_intent_attended(line: Sequence[Mapping[str, Any]]) -> AttendedIntent:
    """新標準的對話原意：第一則與這一輪這則必含，中間從新到舊收到則數或總字數的上限.

    ``line`` 是開始這一輪時存下的對話裡，從頭到這一輪那則（最後一則）的節點；不看請求裡的，
    那裡的字是瀏覽器送的（舊分頁連歷史都是），和伺服器核對的可能對不上（ADR-0357）。放不下就停，
    不跳過去撿更舊的。
    """
    latest_text = _truncate(said_in(line[-1])) or None
    history = [_truncate(text) for node in line[:-1] if (text := said_in(node))]
    first = history[0] if history else latest_text
    middle = history[1:]
    count = len({0, len(history)})  # 第一則就是這一輪這則時只算一次
    total = len(latest_text or "") + (len(history[0]) if history else 0)
    kept: list[str] = []
    for text in reversed(middle):
        if count >= ATTENDED_MAX_MESSAGES or total + len(text) > ATTENDED_TOTAL_CHARS:
            break
        kept.append(text)
        count += 1
        total += len(text)
    return AttendedIntent(
        first=first,
        others=tuple(reversed(kept)),
        latest=latest_text,
        omitted_messages=len(middle) - len(kept),
        latest_truncated=latest_text is not None and said_whole(line[-1]) is None,
    )


def heartbeat_intent(safe_init_prompt: str) -> UserIntent:
    """心跳：消毒後的 init_prompt（排程擁有者寫的指示）。"""
    text = _truncate(safe_init_prompt or "")
    return UserIntent(IntentSource.HEARTBEAT, (text,) if text else ())


def _heartbeat_prompt_body(text: str) -> str:
    """心跳初始提示只留排程擁有者寫的那段：開頭的時間行與系統說明行不是指示（ADR-0323）。"""
    if not text.startswith(HEARTBEAT_INIT_PREFIX):
        return text
    lines = text.split("\n")[1:]
    if lines and lines[0].startswith(HEARTBEAT_INIT_NOTE):  # 延後的那次後面多一句（ADR-0388）
        lines = lines[1:]
    return "\n".join(lines).strip()


def retrigger_intent(linear_messages: Any) -> UserIntent:
    """UI 重跑：最後一則人類節點（那次背景任務寫進去的 init_prompt 也算，只取提示本文）。"""
    texts = _human_texts(linear_messages, (PULSE_NUDGE_PREFIX, SYSTEM_NUDGE_PREFIX))
    last = [body for body in (_heartbeat_prompt_body(t) for t in texts[-1:]) if body]
    return UserIntent(IntentSource.RETRIGGER, tuple(last))


def away_permit_intent(goal: str, parent: Any, said: Sequence[str] = ()) -> UserIntent:
    """離開許可：主人離開前寫的目標，再帶這段對話最近 3 則人的話（ADR-0374；則數照禁令 64）。

    ``said`` 是這一輪進行中插的話：原意在開頭就算好了，不接上去就看不到「不要做」。
    """
    spoken = [_truncate(text) for one in said if (text := _human_text(one, _CHAT_EXCLUDED))]
    before = parent if isinstance(parent, UserIntent) else UserIntent(IntentSource.CHAT, ())
    words = replace(before, messages=(*before.messages, *spoken)[-INTENT_MAX_MESSAGES:])
    return UserIntent(IntentSource.AWAY_PERMIT, (_truncate(goal),), words)


def subagent_intent(parent: Any) -> UserIntent:
    """子代理：只帶父代理的人類原意；派工目標是代理人轉述，不送審查員（R-2c ③ #4）。"""
    parent_intent = parent if isinstance(parent, UserIntent) else None
    return UserIntent(IntentSource.SUBAGENT, (), parent_intent)
