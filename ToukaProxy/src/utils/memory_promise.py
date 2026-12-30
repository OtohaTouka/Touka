"""回覆裡有沒有答應要記住（記憶守衛用，ADR-0281）：只認靈魂自己說的，不認轉述、否定、提議和引號裡的字.

一句一句看，句子裡再看答應的那個逗號段：要有「我」或「幫你」，或整段只有「都記下來了」這種
接在「好的」後面的話。寧可少提醒：沒提醒不代表真的存了。
"""

from __future__ import annotations

import re
from typing import Final

_KEPT: Final = "記下來|記下了|記在心裡|存入記憶|記住了|幫[你妳您]記住"
_FILED: Final = "[記紀]錄下來|已經存檔|存檔了"  # 也可能是檔案
_ENDINGS: Final = "了啦囉喔哦唷啊呀耶喲呦嘍咯呢嘛"  # 句尾的語氣，不是接著說別的
_NOT_HERS: Final = re.compile(
    r"(?m)^[ \t]*>.*$|「[^「」\n]*」|『[^『』\n]*』|“[^“”\n]*”|\"[^\"\n]*\"|`[^`\n]*`"
)
_SENTENCE: Final = re.compile(r"[^。！？!?\n]+[。！？!?]?")
_CLAUSE: Final = re.compile(r"[，,：:；;]")
# 「好喔～」「開發者說……」也是停頓；「週一～週五」不是，所以和逗號段分開看
_PAUSE: Final = re.compile(r"[，,：:；;…—～~]")
_LOOK_BACK: Final = 200  # 往前看幾個字：很長又沒有句號的回覆才不會越看越慢
# 「告訴我、幫我、回我」的我是聽的人（「這回我」不是），「我給的意見」是別人記的東西
_SELF: Final = re.compile(
    r"(?<![覆訴知應幫替給跟])(?<!(?<![這下])回)我(?![們的]|(?:[提給說講寫]|回報)的)"
)
_FOR_YOU: Final = re.compile(r"[幫替][你妳您]")
# 別人或程式在記；「課表也幫你記下來了」的課表是要記的內容，所以後面有「會」才算
_SOMETHING_ELSE: Final = re.compile(
    r"(?:系統|程式|[它器]|開發者|團隊|那邊|客服|官方|工程師|維護者|管理員)"
    r"[^的]{0,6}[幫替][你妳您]"
    r"|(?:工具|軟體|腳本|[Aa]pp|表)[^的]{0,3}會[^的]{0,3}[幫替][你妳您]"
)
# 「你的生日、你說的、你喜歡的店」是要記的內容；「你提的、你輸入的」多半在轉述或說明，不拿掉
_YOUR_THING: Final = re.compile(r"[你妳您](?:[^，,的]{0,4}[說講歡愛怕]過?)?的")
_WHAT: Final = re.compile(r"[把將]")  # 後面是要記的內容，裡面的「不、說、以前」不算
# 沒做、做不到、以前的事、平常的做法，或是別人在記
_NOT_NOW: Final = re.compile(
    r"沒|不(?![只但僅漏])|忘|未|無法|可以|再|想|試|應該|說(?!的)|那時|當時|之前|以前|先前|昨天|上次|上週|早就|本來"
    r"|平常|通常|自動|被|提的|回報的|看到|讀到|覺得|建議|(?<![幫替為給照依按對其])[你妳您他她]"
)
_OFFER: Final = re.compile(
    r"如果|(?<!主)要是|若是|假如|只要|隨時|等你|以為|[要叫請]我|(?<![說講過你妳您])的話"
    r"|(?:^|[，,])\s*(?:告訴我|跟我說)"
    r"|^(?!.*(?:謝|(?:高興|還好|幸好)[你妳您])[^，,]*(?:告訴我|跟我說)).*(?:告訴我|跟我說|說一聲)[，,]"
)
# 「開發者說：已經幫你記下來了」；「知道～」「跟你說～」不是轉述
_RELAYING: Final = re.compile(r"(?:(?<!知)道|(?<![跟對和][你妳您])說|[寫回覆])[：:～~…—]+\s*$")
# 接著是「的內容」「時失敗了」，或這一段就在問；說完「了 😊 還有嗎？」是另一句
_NOT_A_PROMISE: Final = re.compile(
    rf"的(?![{_ENDINGS}])\w|時|失敗|了?[嗎沒]|\w{{0,20}}[？?]"
    r"|(?<!了)(?![了啦囉])[^，,：:；;？?]{0,20}[？?]"
)
_MORE: Final = re.compile(rf"[^\W的{_ENDINGS}]")  # 「幫你記住順序」說的是口訣，不是答應
_BARE: Final = re.compile(r"\W*(?:這些|這個|這件事|都|也|已經|已|會|先|全部|有)*")
_YES: Final = re.compile(
    r"\W*(?:好[好的喔呀啊耶呢]*|嗯+|是的|收到|[了瞭]解|明白了?|懂了|知道了|沒問題|(?:當然)?可以|當然|放心"
    r"|謝謝[你妳您]?(?:告訴我)?|ok|okay)?\W*",
    re.IGNORECASE,
)


def says_it_will_remember(text: str, *, made_something: bool) -> bool:
    """有沒有答應要記住；``made_something``：這一輪寫了別的東西，「存檔了、記錄下來」就當成說檔案."""
    phrase = re.compile(_KEPT if made_something else f"{_KEPT}|{_FILED}")
    return any(
        _promises(sentence, found, made_something=made_something)
        for sentence in _SENTENCE.findall(_NOT_HERS.sub("□", text.replace("*", "")))
        for found in phrase.finditer(sentence)
    )


def _promises(sentence: str, found: re.Match[str], *, made_something: bool) -> bool:
    before = sentence[max(0, found.start() - _LOOK_BACK) : found.start()]
    clause = _CLAUSE.split(before)[-1]
    *earlier, last = _PAUSE.split(before)
    done = found.group().endswith("了") or sentence.startswith("了", found.end())
    # 「如果……，我會記下來」是提議；「你說如果下雨就不去，我記下來了」不是
    if _OFFER.search(clause if done else before) or _NOT_A_PROMISE.match(sentence, found.end()):
        return False
    if _RELAYING.search(before[: len(before) - len(last)]):
        return False
    after_yes = all(_YES.fullmatch(part) for part in earlier)
    who = _WHAT.split(last if after_yes else clause)[0]
    if mine := list(_SELF.finditer(who)):
        return _NOT_NOW.search(who, mine[-1].end()) is None
    if _FOR_YOU.search(who + found.group()):
        return not (
            _SOMETHING_ELSE.search(who + found.group())
            or _NOT_NOW.search(_YOUR_THING.sub("", who))
            or _MORE.match(sentence, found.end())
        )
    # 「好的，已經把你的生日記下來了」：說完了、又接在「好的」後面，才不看要記的內容（也可能是檔案）
    if done and earlier and not made_something:
        last = _WHAT.split(last)[0]
    return after_yes and _BARE.fullmatch(last) is not None
