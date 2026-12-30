"""回覆裡有沒有答應要記住（記憶守衛用，ADR-0281）：只認靈魂自己說的，不認轉述、否定、提議和引號裡的字.

一句一句看，句子裡再看答應的那個逗號段：要有「我」或「幫你」，或整段只有「都記下來了」這種
接在「好的」後面的話。寧可少提醒：沒提醒不代表真的存了。
"""

from __future__ import annotations

import re
from typing import Final

_KEPT: Final = "記下來|[記紀]錄下來|記在心裡|存入記憶|記住了|幫[你妳您]記住"
_FILED: Final = "已經存檔|存檔了"  # 也可能是檔案
_SENTENCE: Final = re.compile(r"[^。！？!?\n]+[。！？!?]?")
_CLAUSE: Final = re.compile(r"[，,：:；;]")
_SELF: Final = re.compile(r"我(?!們)")
_FOR_YOU: Final = re.compile(r"[幫替][你妳您]")
# 沒做、做不到、說的是以前，或只是提議
_NOT_NOW: Final = re.compile(r"沒|不|忘|未|無法|可以|再|那時|當時|之前|以前|說")
_OFFER: Final = re.compile(r"如果|要是|若是|假如|想要|的話|(?:^|[，,])\s*(?:告訴我|跟我說)")
_BARE: Final = re.compile(r"\s*(?:都|也|已經|已|會|先|全部|有)*")
_YES: Final = re.compile(
    r"\s*(?:好|好的|好喔|好呀|好啊|嗯|嗯嗯|收到|了解|知道了|沒問題|放心|ok|okay)?"
    r"[，,～~\s]*",
    re.IGNORECASE,
)


def says_it_will_remember(text: str, *, did_something: bool) -> bool:
    """有沒有答應要記住；``did_something``：這一輪有工具做成了，「存檔了」就當成說檔案."""
    phrase = re.compile(_KEPT if did_something else f"{_KEPT}|{_FILED}")
    return any(
        _promises(sentence, found)
        for sentence in _SENTENCE.findall(text)
        if not sentence.lstrip().startswith(">") and not sentence.endswith(("？", "?"))
        for found in phrase.finditer(sentence)
    )


def _promises(sentence: str, found: re.Match[str]) -> bool:
    before = sentence[: found.start()]
    if before.count("「") > before.count("」") or _OFFER.search(before):
        return False
    clause = _CLAUSE.split(before)[-1]
    if mine := list(_SELF.finditer(clause)):
        return _NOT_NOW.search(clause, mine[-1].end()) is None
    if _FOR_YOU.search(clause + found.group()):
        return _NOT_NOW.search(clause) is None
    earlier = before[: len(before) - len(clause)]
    return _BARE.fullmatch(clause) is not None and _YES.fullmatch(earlier) is not None
