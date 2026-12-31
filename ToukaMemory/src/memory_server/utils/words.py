"""切字：他說的話、記憶與筆記都用這一份（字表與規則從自動想起搬來，ADR-0385）.

純函式。改了字表或規則，一定要重考 ``tests/unit/test_recall_on_product.py``。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

# 到處都會說的單字：拿來當分隔，不當詞。常藏在詞裡的（高跟鞋、小說、夢想）不列，不然那個詞就找不到
_FILLER = "的了是我你妳您他她它牠們這那哪就也都很嗎呢吧啊喔啦欸耶著嘛呀哦囉唷在把和不有沒還再又"
_FILLER += "才只個要去來得給讓會"
# 到處都會說的詞：認不出是哪一件事。照類別列，不照考題列；長的放最前面，免得「沒關係」只切到「沒」
_COMMON = """
不好意思 怎麼樣 越來越 差不多 沒關係 對不起 受不了 [今明昨前後當隔幾每整白天]天 [今昨明每]晚 今早
[今明去前每]年 早上 晚上 馬上 [上中下]午 傍晚 半夜 凌晨 睡前 剛[剛才好] 現在 [目以之從]前 掰掰 加油
[以之然最]後 接著 時[候間] [當那這平隨同有小]時 [平常經通非]常 每[次週] 禮拜 星期 週末 恭喜
[上下這][週次] [年月][初底] 個月 分鐘 偶爾 一[直起樣定下點些半] 已經 曾經 立刻 等[等下我] 待會
[晚早差]點 最[近早多] 開始 結束 突然 忽然 終於 永遠 生活 日子 自己 [大人]家 別人 東西 事情 地方
附近 中間 底下 到處 [裡外上下前後對]面 [旁左右那這兩]邊 [這那哪]裡 [這那怎]樣 [怎什甚]麼 多少
[這那有]些 其[他中實] 另外 全部 所有 任何 各種 整個 部分 樣子 感覺 意思 關係 問題 原因 情況 名字
因為 所以 但是 可是 不過 而且 或[者是] 如果 雖然 即使 既然 除[了非] 只[好能剩] 不管 甚至 尤其 特別
結果 反[而正] 至少 應該 [可不]能 也許 好[像多久] 似乎 大[概約] 幾乎 真的 確實 [果當竟仍依]然 比較
有點 稍微 完全 根本 直接 順便 慢慢 趕[快緊] 快要 居然 難怪 [原本後從]來 總是 老是 不[用行少] 可以
能夠 必須 需要 願意 打[算開] 乾脆 偷偷 默默 好[好笑吃看聽累] 繼續 重新 互相 到底 究竟 [為忘]了
[關對由]於 根據 覺得 知道 記得 忘記 以為 認為 發現 [看聽]到 [看聽]見 看[看著] 聽說 想[到要說起]
[遇碰收拿找回]到 [出進下回過上拿][來去] 起來 變成 成為 [放坐站躺留住]在 [說講]話 告訴 回答 [說講]過
提到 謝[謝啦] 感謝 抱歉 拜託 請問 麻煩 幫[忙我] 準備 決定 希望 進行 使用 處理 完成 帶著 喜歡 討厭
害怕 開心 高興 難過 生氣 舒服 漂亮 可愛 厲害 奇怪 有趣 無聊 重要 簡單 容易 困難 方便 清楚 乾淨 辛苦
[很許太]多 吃飯 睡覺 起床 洗澡 [上下]班 回家 出門 聊[天聊] 休息 哈囉 [哈嘿呵嗚]{2} [早午晚]安 你好
"""
_DULL = "事人話件些樣時天日月年次句字說聊講談問想看做吃買到過叫好們"  # 單獨一個字認不出是哪件事
_NUMBER = "一二三四五六七八九十兩幾半百千萬零第"
_UNIT = "隻顆條杯碗盤張把件場趟句篇封棟間本台輛支枝塊片雙份家位群堆包瓶罐盒袋箱盆株棵朵頭匹層樓"
_UNIT += "首部齣集頁行段題堂門科次回遍下種款點分秒天週年月號歲度公元"

_RUN = re.compile(r"[㐀-鿿]+")
WORD = re.compile(r"[a-z0-9_]{2,}")
_TENS = [ten + one for ten in ("", "十", "二十", "三十") for one in ("", *"一二三四五六七八九")]
# 月和日的寫法 → 數字；不在裡面的（「三四月」的「三四」）就不算
NUMBERS = {text: n for n, said in enumerate(_TENS) for text in (said, str(n), f"{n:02}")}
# 2026-04-09、2026/4/9、4/9、四月九號、4 月；「兩個月、上個月」不算
_DATE = re.compile(
    r"(?<![\d/.-])(?:\d{4}[/-](\d{1,2})[/-]|(\d{1,2})/)(\d{1,2})(?![\d/])"
    r"|(?<![個幾上下這每\d一二三四五六七八九十])([一二三四五六七八九十]{1,2}|\d{1,2}) ?月"
    r"(?: ?([一二三四五六七八九十]{1,3}|\d{1,2}) ?[號日]?)?"
)
# 數字後面接著數字或量詞才當數字切掉：「三隻」切、「百合」不切
_CUT = re.compile(
    "|".join(_COMMON.split())
    + rf"|[這那哪每{_NUMBER}\d][{_NUMBER}\d]*(?:分鐘|小時|個月|[{_UNIT}])|[{_NUMBER}\d]{{2,}}"
    rf"|[一兩幾第半{_FILLER}]"
)


def _dates(low: str) -> list[tuple[int, str]]:
    """日期當一個詞：4/9、2026-04-09、四月九號都是「4/9」，也都算提到「4月」."""
    out = []
    for m in _DATE.finditer(low):
        month, day = NUMBERS.get(m[1] or m[2] or m[4], 0), NUMBERS.get(m[3] or m[5], 0)
        if 1 <= month <= 12:
            out += [(m.start(), f"{month}月")] + [(m.start(), f"{month}/{day}")] * (1 <= day <= 31)
    return out


def grams(text: str, *, content: bool = False) -> list[tuple[int, str]]:
    """中文兩字一組、英數詞、日期：[(位置, 詞)]。``content``：先拿掉到處都會說的，只留實詞."""
    low = text.lower()
    kept, out = _CUT.sub(lambda m: " " * len(m[0]), low) if content else low, _dates(low)
    for run in _RUN.finditer(kept):
        start, chars = run.start(), run.group()
        out += [(start + i, chars[i : i + 2]) for i in range(len(chars) - 1)]
    return out + [(m.start(), m.group()) for m in WORD.finditer(kept)]


def lone(text: str) -> list[str]:
    """單獨一個字的實詞（「那隻貓」的「貓」）；索引裡都是兩字一組，只有問日期時拿來篩那幾天的話."""
    kept = _CUT.sub(lambda m: " " * len(m[0]), text.lower())
    return [one for one in _RUN.findall(kept) if len(one) == 1 and one not in _DULL]


def join(points: Iterable[tuple[int, str]], low: str) -> list[tuple[int, str, list[str]]]:
    """相連的兩字併成一段（蕎麥＋麥麵＝蕎麥麵）：[(起點, 段, 裡面的兩字)]."""
    out: list[tuple[int, str, list[str]]] = []
    for at, word in sorted(set(points)):
        last = out[-1][1] if out else ""
        if last and min(word[0], last[0]) >= "㐀" and at < out[-1][0] + len(last):  # 都是中文
            out[-1] = (out[-1][0], low[out[-1][0] : at + 2], [*out[-1][2], word])
        else:
            out.append((at, word, [word]))
    return out


def uncommon(text: str) -> set[str]:
    """不常見的詞：到處都會說的、單獨的月份不算；一組都沒有才看單獨一個字的，再沒有就是空的."""
    found = {word for _, word in grams(text, content=True) if not re.fullmatch(r"\d+月", word)}
    return found or set(lone(text))


def every_word(text: str) -> set[str]:
    """拿來對的每個詞：兩字一組、每個單字、英數、日期；一定包含同一句的 ``uncommon``."""
    both = grams(text) + grams(text, content=True)  # 「iPhone15」整串和切掉數字的「iphone」都要
    return {word for _, word in both} | set("".join(_RUN.findall(text)))
