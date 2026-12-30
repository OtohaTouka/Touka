"""回覆裡有沒有答應要記住（記憶守衛用，ADR-0281）：只認靈魂自己說的，不認轉述、否定、提議和引號裡的字.

一句一句看，句子裡再看答應的那個逗號段：要有「我」或「幫你」，或整段只有「都記下來了」這種
接在「好的」後面的話。寧可少提醒：沒提醒不代表真的存了。
"""

from __future__ import annotations

import re
from typing import Final

_KEPT: Final = "記下來|記下了|[記紀]錄下來|記在心裡|存入記憶|記住了|幫[你妳您]記住"
_FILED: Final = "已經存檔|存檔了"  # 也可能是檔案
_NOT_HERS: Final = re.compile(
    r"(?m)^[ \t]*>.*$|「[^「」\n]*」|『[^『』\n]*』|“[^“”\n]*”|\"[^\"\n]*\"|`[^`\n]*`"
)
_SENTENCE: Final = re.compile(r"[^。！？!?\n]+[。！？!?]?")
_CLAUSE: Final = re.compile(r"[，,：:；;]")
_LOOK_BACK: Final = 200  # 往前看幾個字：很長又沒有句號的回覆才不會越看越慢
_SELF: Final = re.compile(r"我(?![們的])")
_FOR_YOU: Final = re.compile(r"[幫替][你妳您]")
_WHAT: Final = re.compile(r"[把將]")  # 後面是要記的內容，裡面的「不、說、以前」不算
# 沒做、做不到、以前的事、平常的做法，或是別人在記
_NOT_NOW: Final = re.compile(
    r"沒|不(?![只但])|忘|未|無法|可以|再|想|試|應該|說|那時|當時|之前|以前|先前|昨天|上次|上週|早就|本來"
    r"|平常|通常|自動|被|提的|回報的|看到|讀到|覺得|建議|(?<![幫替為給])[你妳您他她]"
)
_OFFER: Final = re.compile(
    r"如果|要是|若是|假如|只要|隨時|等你|以為|[要叫請]我|(?<![說講過])的話"
    r"|(?:^|[，,])\s*(?:告訴我|跟我說)|^(?!.*謝).*(?:告訴我|跟我說|說一聲)[，,]"
)
_DONE: Final = re.compile(r"[了啦囉]")
# 接著是「的內容」「時失敗了」，或這一段就在問
_NOT_A_PROMISE: Final = re.compile(
    r"的(?![喔哦啦呀呢])\w|時|失敗|了?[嗎沒]|[^，,：:；;？?]{0,20}[？?]"
)
_MORE: Final = re.compile(r"[^\W了啦囉喔哦的]")  # 「幫你記住順序」說的是口訣，不是答應
_BARE: Final = re.compile(r"\W*(?:這些|這個|都|也|已經|已|會|先|全部|有)*")
_YES: Final = re.compile(
    r"\W*(?:好[好的喔呀啊耶呢]*|嗯+|是的|收到|[了瞭]解|明白了?|懂了|知道了|沒問題|當然|放心"
    r"|謝謝[你妳您]?(?:告訴我)?|ok|okay)?\W*",
    re.IGNORECASE,
)


def says_it_will_remember(text: str, *, made_something: bool) -> bool:
    """有沒有答應要記住；``made_something``：這一輪寫了別的東西，「存檔了」就當成說檔案."""
    phrase = re.compile(_KEPT if made_something else f"{_KEPT}|{_FILED}")
    return any(
        _promises(sentence, found)
        for sentence in _SENTENCE.findall(_NOT_HERS.sub("□", text.replace("*", "")))
        for found in phrase.finditer(sentence)
    )


def _promises(sentence: str, found: re.Match[str]) -> bool:
    before = sentence[max(0, found.start() - _LOOK_BACK) : found.start()]
    clause = _CLAUSE.split(before)[-1]
    done = found.group().endswith("了") or _DONE.match(sentence, found.end())
    # 「如果……，我會記下來」是提議；「你說如果下雨就不去，我記下來了」不是
    if _OFFER.search(clause if done else before) or _NOT_A_PROMISE.match(sentence, found.end()):
        return False
    who = _WHAT.split(clause)[0]
    if mine := list(_SELF.finditer(who)):
        return _NOT_NOW.search(who, mine[-1].end()) is None
    if _FOR_YOU.search(who + found.group()):
        return _NOT_NOW.search(who) is None and _MORE.match(sentence, found.end()) is None
    earlier = before[: len(before) - len(clause)]
    return _BARE.fullmatch(clause) is not None and _YES.fullmatch(earlier) is not None
