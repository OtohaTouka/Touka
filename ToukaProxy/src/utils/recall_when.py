"""他這句是不是在問某一段時間的事（ADR-0385）：認得的說法換成台北時間的一段.

純函式（禁令 18），現在幾點由呼叫端給。要「日子＋聊、說、做這類動詞」連在一起、又在問或在指那件事，
而且日子前面同一小句只有「你、我們、還記得」這類字才算：「昨天好累」「老闆昨天說的」「去年的今天」
都不算。認不得就回 None，照一般的想起走：認錯日子比認不得糟，靈魂會拿今天的事回答去年的問題。
一天算到隔天凌晨五點：睡前那段常被叫「昨天」；凌晨五點前說的「昨天」兩種意思都有，往前多看一天。
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Final, NamedTuple

from memory_server.utils.legacy_time import format_taipei, taipei_day_start
from memory_server.utils.words import NUMBERS, lone

from src.utils.recall_select import OWN_LINE, plan

_NIGHT: Final = 5  # 幾點以前還算前一天
_DAY: Final = timedelta(days=1)
_PARTS: Final = {  # 幾點到幾點；過 24 是隔天
    "凌晨": (0, 6), "早上": (5, 12), "上午": (5, 12), "中午": (11, 14), "下午": (12, 18),
    "傍晚": (16, 20), "晚上": (18, 29), "半夜": (22, 29),
}  # fmt: skip
_SHORT: Final = {"昨晚": "昨天晚上", "今早": "今天早上", "今晚": "今天晚上"}
_RECENT: Final = {  # 往回幾天
    "前幾天": 7, "這幾天": 7, "幾天前": 7, "前兩天": 3, "這兩天": 2, "最近": 7, "前陣子": 30,
}  # fmt: skip
_N = r"[一二兩三四五六七八九十\d]{1,3}"
_PART = "|".join(_PARTS)
_IN = "[^，。！？!?;；\n]"  # 同一小句裡
_WHAT = "(?:[什甚]麼|哪些?|啥|誰|幾[點號月]|多少)"  # 「買了幾本書」不是在問
_ASKING = re.compile(rf"{_WHAT}|嗎|[？?]")
# 日子前面只能有這些：招呼、你我、想問、還記得、幫我整理。有別人（老闆）、別的日子（去年的）就不是
_BEFORE = re.compile(
    r"(?:\W|記不記得|有印象|所以|然後|不過|可是|但是?|對了|話說|其實|關於|記得|知道|突然|忽然|剛[剛才]"
    "|告訴|整理|列出|回[顧想]|一下|到底|究竟|忘[了記]|可以?|起來?|哈囉|[早午晚]安|[你妳您我們咱倆跟和想問請能"
    "再還也就那欸誒嗯喂嘿啊喔呃哦說講查找看幫是不有到])*+"
)
_SAID = (  # 後面接這些字的不是在說話：教授、提款卡、說明會、「說什麼也睡不著」
    "聊(?!天[室機群])天?|講(?![座義師價台臺究堂])|談(?![判戀話])|討論(?![區會串])|告訴|答應|推薦(?!信)|建議(?!書)|提醒"
    "|提(?![醒案款供前早示神包名升拉領])|約(?![翰瑟聘莫旦會])|決定(?!權)|問(?=了?[我你妳])"
    "|教(?![授官育室練堂材師學科條]|會(?!了?我))"
    f"|說(?![服謊話]|不定|明[書會]|[什甚]麼(?:也|{_IN}{{0,4}}都))"
)
_DID = "做|幹|忙|發生|弄|處理|完成|去|吃|買|看|玩|寫|改|跑"
_ASKED = re.compile(
    r"(?:(?:(?P<named>大前天|前天|昨天|今天)"
    rf"|(?P<recent>{'|'.join(_RECENT)})"
    rf"|(?P<n>{_N}) ?(?P<unit>天|個月|[週周]|個?禮拜|個?星期)[以之]?前"
    r"|(?P<week>上上|上|[這本])個?(?:[週周]|禮拜|星期)(?P<weekday>[一二三四五六日天末](?!起))?"
    rf"|(?P<month>上上|上|[這本])個?月(?: ?(?P<d3>{_N}) ?[號日]|(?P<third>[初中底]))?"
    rf"|(?P<year>[今去前]年|\d{{4}} ?[-/年])?的? ?"
    rf"(?:(?P<m>{_N}) ?月(?: ?(?P<d>{_N}) ?[號日]?|(?P<tenth>[初中底]))?"
    r"|(?P<m2>\d{1,2})[-/](?P<d2>\d{1,2})(?![\d/]))"
    r"|(?P<whole>[今去前]年|\d{4} ?年))"
    rf"(?: ?的?(?P<part>{_PART}))?|(?P<bare>{_PART}))"
    # 中間只能有「我們」「你」「跟」這類：有別人的「昨天老闆說」就不是在問
    r"(?P<by>(?:的時候|[的那]|那[天時次]|我們?|[你妳]們?|咱們?|兩個|[跟和]|有沒有|是不是|有"
    r"|到底|究竟|曾經|一起|[幫替][我你妳]|正?在|都|又|還|最後|[，,\s])*)"
    # 昨天聊了什麼：問的是整段時間
    rf"(?:(?P<all>(?:{_SAID})[了過到完起些在我你妳們]*{_WHAT}(?!{_IN}{{0,4}}都)"
    rf"|(?P<did>(?:{_DID})[了過到完]?(?:(?:一?些)?{_WHAT}(?!{_IN}{{0,4}}都)"
    rf"|的?事(?={_IN}*(?:{_WHAT}|嗎|[？?])))))"
    rf"|(?:{_SAID})(?:[好到過完定了起我你妳們]{{0,3}}的(?![要會是不都就很])"  # 昨天說好的那件事
    rf"|(?P<about>{_IN}{{0,12}}?)(?:{_WHAT}(?!{_IN}{{0,4}}都)|嗎|[？?]))"  # 昨天我有說要去看醫生嗎
    rf"|(?P<only>{_IN}*?)(?:嗎|[？?]))"  # 還記得上週三嗎；前面要有「記得」才算
)
_OTHER_DAY = re.compile("[今昨前明後那每]天|[週周月年]|星期|禮拜|[早晚]上|[上中下]午")
_ALREADY = re.compile("[了過的剛]")  # 「今天做什麼好」是在問等一下；還沒過完的要有這幾個字才算
_QUOTED = re.compile('「[^」]*$|“[^”]*$|^[^"]*"(?:[^"]*"[^"]*")*[^"]*$')  # 引號還沒關：是台詞


class When(NamedTuple):
    """他問的那一段：``start`` 到 ``end``（毫秒，含頭含尾），還有他是怎麼問的."""

    start: int
    end: int
    rest: str  # 問的是某件事（「說的那個案子」）：這句其他的字；問的是整段時間：空的
    words: tuple[str, ...]  # 清單先抽有這些字的
    asks: bool  # 在問以前講過的，不是閒聊、敘述：一則都沒對到時，要告訴靈魂找過了
    talk: bool  # 而且問的是兩個人講過什麼：那段時間沒有紀錄時，要告訴靈魂
    yours: bool  # 問的是靈魂說過什麼：清單抽靈魂的話

    @property
    def days(self) -> tuple[int, int]:
        """給人看的第一天、最後一天（毫秒）：凌晨五點前算前一天."""
        return self.start, max(self.start, self.end - _NIGHT * 3_600_000)


def _month(year: int, month: int, third: str | None) -> tuple[date, date]:
    """那個月，或月初（到 10 日）、月中（11～20 日）、月底（21 日起）."""
    year, month = year + (month - 1) // 12, (month - 1) % 12 + 1
    last = date(year + month // 12, month % 12 + 1, 1) - _DAY
    first = {"中": 11, "底": 21}.get(third, 1)
    return date(year, month, first), last.replace(day={"初": 10, "中": 20}.get(third, last.day))


def _days(m: re.Match[str], today: date) -> tuple[date, date]:
    """從哪一天到哪一天（含）；沒有這一天、數字認不得的丟例外."""
    if m["named"] or m["bare"]:
        return (today - "今昨前大".index((m["named"] or "今")[0]) * _DAY,) * 2
    if m["recent"]:
        return today - _RECENT[m["recent"]] * _DAY, today
    if m["unit"]:  # 「三天前」「兩個月前」多半是大概：前後放寬半個單位，最少一天
        unit = {"天": 1, "個月": 30}.get(m["unit"], 7)
        middle = today - NUMBERS[m["n"].replace("兩", "二")] * unit * _DAY
        return middle - max(1, unit // 2) * _DAY, middle + max(1, unit // 2) * _DAY
    if m["week"]:  # 從星期一算起
        monday = today - (today.weekday() + 7 * m["week"].count("上")) * _DAY
        if m["weekday"] in (None, "末"):
            return monday + 5 * bool(m["weekday"]) * _DAY, monday + 6 * _DAY
        return (monday + "一二三四五六日".index(m["weekday"].replace("天", "日")) * _DAY,) * 2
    if m["month"]:
        first, last = _month(today.year, today.month - m["month"].count("上"), m["third"])
        return (first.replace(day=NUMBERS.get(m["d3"], 0)),) * 2 if m["d3"] else (first, last)
    said = m["year"] or m["whole"] or ""
    year = int(said[:4]) if said[:1].isdigit() else today.year - "今去前".index(said[:1] or "今")
    if m["whole"]:
        return date(year, 1, 1), date(year, 12, 31)
    month, day = NUMBERS.get(m["m"] or m["m2"], 0), NUMBERS.get(m["d"] or m["d2"], 0)
    year -= not said and (month, day) > (today.month, today.day)  # 沒說哪一年，還沒到的就算去年
    return (date(year, month, day),) * 2 if m["d"] or m["d2"] else _month(year, month, m["tenth"])


def _span(m: re.Match[str], now_ms: int) -> tuple[int, int] | None:
    """那一段的頭尾（毫秒）；還沒到的、沒有那一天的回 None."""

    def at(day: date, hour: int) -> int:
        return (taipei_day_start(day.isoformat()) + hour * 3600) * 1000

    clock = format_taipei(now_ms)
    today, early = date.fromisoformat(clock[:10]), int(clock[11:13]) < _NIGHT
    try:
        first, last = _days(m, today)
    except (KeyError, ValueError, OverflowError):  # 三四天前；2 月 30 日、13 月；0000 年 12 月
        return None
    since, until = _PARTS.get(m["part"] or m["bare"], (0, 24 + _NIGHT))
    if m["bare"] and not early and at(first, since) > now_ms:  # 早上問「晚上聊了什麼」：昨晚
        first = last = first - _DAY
    elif early and (m["named"] or m["bare"]):
        first -= _DAY
    start, end = at(first, since), at(last, until) - 1
    unsure = end > now_ms or m["bare"] or (first.year < today.year and (m["m"] or m["m2"]))
    if start > now_ms or first.year < 2000 or (
        unsure and not m["year"] and not _ALREADY.search(m[0])
    ):  # 太早的不認：時間不明的訊息記的是 1970 年
        return None
    return start, min(end, now_ms)


def asked_about(said: str, now_ms: int) -> When | None:
    """他這句問的是哪一段時間；沒在問、認不得、還沒到的回 None；太長的多半在講事情的經過，不看."""
    if len(said) > OWN_LINE:
        return None
    for short, long in _SHORT.items():
        said = said.replace(short, long)
    for m in _ASKED.finditer(said):
        # 誰說的：「跟我」「和你」是說給誰聽，不算
        who = re.search("(?<![跟和幫替])[你妳我咱]", m["by"])
        before = re.split("[，。！？!?;；、：:…~～\n]", said[: m.start()])[-1]
        if who or not before[-1:].isspace():  # 「John 昨天說的」空白前面就是說的人；別的空白是斷句
            before = re.split(r"\s", before)[-1]
        only = m["by"] + m["only"] if m["only"] is not None else ""
        if _QUOTED.search(said[: m.start()]) or not _BEFORE.fullmatch(before) or (
            m["only"] is not None and ("記得" not in before or _OTHER_DAY.search(only))
        ):  # 「還記得去年的今天嗎」問的不是去年一整年
            continue
        span = _span(m, now_ms)
        rest = f"{said[: m.start() - len(before)]} {m['about'] or only} {said[m.end() :]}"
        near = re.split("[，。！？!?;；\n]", said[m.end() :])[0] if m["all"] else rest
        ask = plan(near)
        words = tuple(word for _, word in ask.words) if ask else tuple(lone(near))
        asking = bool(_ASKING.search(said, m.start()))
        if span is None or not (asking or words or said.startswith(("那", "這"), m.end())):
            continue  # 「昨天說的話讓我好難過」：沒有在問，也沒有在指哪件事
        who = who or re.search("[你妳您]$", before)
        yours = not m["did"] and who is not None and who[0] in "你妳您"
        rest, asks = "" if m["all"] else rest.strip(), asking and not m["did"]
        # 「去年說的那個颱風」沒說是誰說的，多半不是兩個人講過的
        named = m["all"] or re.search("[我你妳您咱聊]|記得", before + m[0])
        return When(*span, rest, words, asks, asks and bool(named), yours)
    return None
