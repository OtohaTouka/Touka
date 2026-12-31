"""一句筆記是不是他自己說的（ADR-0401）：和他最近親手打的字比，純函式（禁令 18）."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Final

from memory_server.utils.words import every_word, grams, uncommon

from src.adapters.content_normalize import message_text
from src.utils.own_words import own_words
from src.utils.user_intent import FILE_MENTION, TOUCH_ORIGIN, said_in

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

HIS_MESSAGES: Final = 6
YES: Final = frozenset(("對", "嗯", "好", "是", "可以", "對啊", "好啊"))
_SENTENCE_END: Final = re.compile(r"[。！？!?\n]|\.\s")
# 連結與 @檔案：字是別人取的，不拿來對
_NAMED_BY_OTHERS: Final = re.compile(rf"(?:https?://|www\.)[!-~]+|{FILE_MENTION}", re.IGNORECASE)
# 英文到處都會說的（中文的在 ``uncommon``）
_USUAL = "the an and or of to in on at by for from with as is are was be it this that not so if "
_USUAL += "but you your my me we he she his her they user do don have has can will would about com "
_USUAL += "all what there want get no"


def his_words(nodes: Mapping[str, Any], message_id: str | None) -> list[str]:
    """從這一則往回，他最近幾則親手打的字；最近那則只說「對」時，加上靈魂前一則的最後一個問句."""
    his: list[str] = []
    asked: list[str] = []
    seen: set[str] = set()
    while message_id in nodes and message_id not in seen and len(his) < HIS_MESSAGES:
        seen.add(message_id)
        node = nodes[message_id]
        message_id = node.get("parentId")
        words = own_words(said_in(node))
        if not words or node.get("origin") == TOUCH_ORIGIN:  # 按鈕送出的字是成品頁寫的
            continue
        if not his and words.strip("。！～!~ ") in YES:
            asked = _last_question(nodes.get(message_id) or {})
        his.append(words)
    return his + asked


def _last_question(node: Mapping[str, Any]) -> list[str]:
    text = own_words(message_text(node.get("content"))) if node.get("role") == "assistant" else ""
    end = max(text.rfind("？"), text.rfind("?"))
    return _SENTENCE_END.split(text[:end])[-1:] if end >= 0 else []


def said_by_him(content: str, his: Iterable[str]) -> bool:
    """不常見的詞至少一個在他打的字裡；整句都是到處會說的詞，就看全部的詞."""
    words = uncommon(content) or {word for _, word in grams(content)}
    words &= every_word(_NAMED_BY_OTHERS.sub(" ", content)) - {*_USUAL.split()}
    return any(words & every_word(_NAMED_BY_OTHERS.sub(" ", one)) for one in his)
