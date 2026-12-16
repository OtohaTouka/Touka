"""使用者原意（ADR-0246 U2c-2）：給 Auto 審查員當證據的資料，不是指令。

純函式＋常數（禁令 18）。只產生、不送出、不落地：結果只放在記憶體的 ctx（無痕也一樣）。
只收人類原話（禁令 64 ③）：SNS 外人訊息、前端內嵌的附件、子代理的派工目標都不算（R-2c）。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

from src.adapters.content_normalize import normalize_message_content
from src.utils.group_member_view import peer_marker_index

INTENT_MAX_MESSAGES = 3
INTENT_MAX_CHARS = 1000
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


@dataclass(frozen=True)
class AdmittedMessage:
    """這一輪已存檔的那則人類訊息：只由聊天端點從存下的對話建立，ctx 裡只認這個型別."""

    text: object  # 存下的原文，還沒過濾
    touch: bool  # 點對話裡的東西送出的（文字不是人打的）
    has_attachment: bool = False  # 另外夾了檔案或圖片（不在文字裡，審查員看不到）


# 前端點擊送出時寫在 user 節點 ``origin`` 的值
TOUCH_ORIGIN = "touch"


def admitted_message(session: Any, node_id: str, requester_id: str) -> AdmittedMessage | None:
    """從存下的對話讀這一輪那則；讀不到、不是人的訊息、不是請求者自己的對話回 None.

    管理員與共同擁有靈魂的人也能在別人的對話裡開一輪，但那段對話的話不是他說的。
    """
    if not isinstance(session, dict) or not requester_id:
        return None
    if session.get("owner_user_id") != requester_id:
        return None
    tree = session.get("messages")
    nodes = tree.get("messages") if isinstance(tree, dict) else None
    node = nodes.get(node_id) if isinstance(nodes, dict) else None
    if not isinstance(node, dict) or node.get("role") != "user":
        return None
    return AdmittedMessage(
        node.get("content"),
        touch=node.get("origin") == TOUCH_ORIGIN,
        has_attachment=bool(node.get("attachment")),
    )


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


def whole_human_text(content: Any) -> str | None:
    """一則存下的訊息，整則都是人打的字而且不超過上限才回全文；其他回 None.

    系統寫的、外人的、夾了附件或圖片的、太長的都不算：只看得到一部分，就不知道有沒有限制或例外。
    """
    if not isinstance(content, str):
        return None
    text = _human_text(normalize_message_content(content), _CHAT_EXCLUDED)
    return text if text == content.strip() and 0 < len(text) <= INTENT_MAX_CHARS else None


def shown_as_human_words(content: Any) -> bool:
    """審查員的原意裡會不會出現這一則（新標準）；系統寫的、外人的、只有附件的不會."""
    return bool(_human_text(normalize_message_content(content), _CHAT_EXCLUDED))


def _human_texts(messages: Any, excluded: tuple[str, ...]) -> list[str]:
    texts = (_human_text(_field(m, "content"), excluded) for m in _speaker_messages(messages))
    return [_truncate(text) for text in texts if text]


def chat_intent(messages: Any) -> UserIntent:
    """對話：最後 3 則人類 user 訊息；nudge 與心跳寫進對話的 init_prompt 都不算。"""
    texts = _human_texts(messages, _CHAT_EXCLUDED)[-INTENT_MAX_MESSAGES:]
    return UserIntent(IntentSource.CHAT, tuple(texts))


def chat_intent_attended(messages: Any, stored_text: object) -> AttendedIntent:
    """新標準的對話原意：第一則與這一輪這則必含，中間從新到舊收到則數或總字數的上限.

    ``stored_text`` 是伺服器存下的這一輪原文。messages 最後一則 user 是同一則但展開過（@ 提及的
    檔案內容、附件），所以依位置拿掉、不比對文字；放不下就停，不跳過去撿更舊的。前端把帶圖片的
    訊息組成 JSON 字串，先還原才只取得到文字（``chat_intent`` 逐字不變，不還原）。
    """
    latest = _human_text(stored_text, _CHAT_EXCLUDED)
    earlier = (
        _human_text(normalize_message_content(_field(message, "content")), _CHAT_EXCLUDED)
        for message in _speaker_messages(messages)[:-1]
    )
    history = [_truncate(text) for text in earlier if text]
    latest_text = _truncate(latest) or None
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
        latest_truncated=len(latest) > INTENT_MAX_CHARS or latest != _text(stored_text),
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
    if lines and lines[0].strip() == HEARTBEAT_INIT_NOTE:
        lines = lines[1:]
    return "\n".join(lines).strip()


def retrigger_intent(linear_messages: Any) -> UserIntent:
    """UI 重跑：最後一則人類節點（那次背景任務寫進去的 init_prompt 也算，只取提示本文）。"""
    texts = _human_texts(linear_messages, (PULSE_NUDGE_PREFIX, SYSTEM_NUDGE_PREFIX))
    last = [body for body in (_heartbeat_prompt_body(t) for t in texts[-1:]) if body]
    return UserIntent(IntentSource.RETRIGGER, tuple(last))


def subagent_intent(parent: Any) -> UserIntent:
    """子代理：只帶父代理的人類原意；派工目標是代理人轉述，不送審查員（R-2c ③ #4）。"""
    parent_intent = parent if isinstance(parent, UserIntent) else None
    return UserIntent(IntentSource.SUBAGENT, (), parent_intent)
