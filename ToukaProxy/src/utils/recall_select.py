"""自動想起的挑選規則（ADR-0385）：他這句拿哪些詞去找、找到的哪幾則值得放.

純函式（禁令 18）：``plan`` 切詞 → 呼叫端查每個詞在幾塊 → ``weigh`` 算少見度 → 呼叫端照
``match_queries`` 取候選 → ``choose`` 挑。一般的話每則一個總分，過 ``BAR`` 才放；他自己說過的限制
（過敏、怕、答應過）另外算、保留一行：天天聊的東西詞不稀奇，只看總分會被別的話擠掉。
改了規則、常數或字表一定要重考 ``tests/unit/test_recall_on_product.py``。
"""

from __future__ import annotations

import math
import re
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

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
# 限制的說法：過敏、怕、戒了、再也不、答應過。只列說法，不列過敏原、食物、病名、人名
_ACT = "吃喝碰坐搭騎開借養穿戴接賣買抽載簽抱放"
_ACTS = f"[{_ACT}去做玩帶爬剪打聞熬讓加寫拍給]"
_LIMIT = re.compile(
    # 身體不行
    "過敏|疹|暈|抽筋|昏[倒過]|心悸|休克|送醫|急診|[冒出心]汗|吐(?![司舌槽露])|發[抖麻燙癢炎作]|僵"
    "|流[血膿湯]|起水泡|脫皮|紅腫|充血|喘不過|胸[口悶]|反胃|噁心|嘔|胃[痛酸脹潰]|拉肚子|噴嚏|頭痛"
    "|肚子[^，。]{0,2}[痛絞脹]|腿[^，。]{0,3}軟|會[麻軟]|整個人|起不來|[開動]過刀|舊傷|復發|惡夢"
    "|[會就][^，。]{0,3}[痛腫喘癢抖昏]|一[聞看碰聽吃喝沾坐戴摸踩][^，。]{0,4}就(?![知好是])"
    "|[聞碰吃喝沾][到了][^，。]{0,6}[就會]|[醫藥][生師][^。]{0,14}(?:[不別只少停忌]|叫我|要我|交代)"
    # 怕、討厭
    "|受不[了住]|[待撐]不住|討厭|厭惡|抗拒|排斥|陰影|恐懼|懼高|害怕|怕[得了]|不敢|沒辦法"
    "|(?:很|最|超|好|真|就|都|會|也|從小|我)怕|天敵|地雷|罩門|剋星|無緣|絕交"
    # 不行、再也不；「我不急」「不知道」「賣不掉」不算
    "|戒(?![指心備])|忌口|禁忌|停掉|絕不|不再|免[談了]|休想|別想|拒絕|謝絕|寧[願可]|不[准許]|嚴禁"
    f"|(?<!可)不可以|[都也我]不[能行]|不能{_ACTS}|(?:不要|別)再|(?:叫我|最好|千萬|以後)(?:不要|別){_ACTS}"
    "|(?:絕對|永遠|從來?|從此|以後|再也?|一輩子|一律|一概|死|說什麼)都?[^，。]{0,4}"
    "不(?![是會知過好行同錯只])|(?:絕對|永遠|一輩子|再也|以後都?)不會"
    "|我(?:都|也|就|是|從來|已經)?不(?![是要會知過好行同錯只太想覺確懂小急用在認該能敢准得])"
    f"|不[{_ACT}](?![了到出見起完懂下得手心])|只[{_ACT}收准許](?![到得了過])|[一這]輩子|不管是?[誰多]"
    "|除非|例外|沒得|饒了|放過我|夠了|學乖|教訓|不當|黑名單|封鎖|退[光出]"
    # 答應過、自己訂的
    "|答應|約好|[跟和].{1,8}[說講談][好定]|規[定矩]|鐵[律則]|約法|堅持|底線|發誓|打勾|勾手指|擊掌|交代"
    "|保證|承諾|[說講]過[，。]|簽過|家[訓規]|原則|胸脯|一定要"
    # 沒用到上面的說法，只說了「向來這樣」（「我看到就會…」「每次都…」）；也收，分數低一點
    "|(?P<always>我(?=[^，。]{0,3}會(?![議計]))|每次(?=[^，。]{1,10}[都就])|只要(?=[^。]{1,12}[都就])"
    "|誰(?=[^，。]{0,6}[都就])|再(?=[^，。]{1,7}就)|從(?=[^，。]{1,5}[後起])|[那上]次之?後|不[收拿沾])"
)
# 上面那些裡面，沒有限制也會順口說的
_LOOSE = re.compile("暈|昏|不敢|受不|肚子|頭痛|整個人|討厭|沒辦法")
# 要緊的說法：說了以後一直算數的事；限制以外還有約定、祕密、期限、合約、傷心事這些
_MATTERS = re.compile(
    _LIMIT.pattern + "|怕|[不只]能|會讓我|[忌禁]|住院|絕對|千萬|永遠|從小|醫|開刀|手術|約定"
    "|[說講談](?:[好定完]|清楚)|偷偷|私下|[祕秘]密|保密|[沒不]跟.{0,8}[提說講]"
    "|(?:別|不要|先不|不想|誰都不|不用).{0,5}(?:[講說提]|告訴|知道)|到期|過期|期限|截止|失效"
    "|最[晚慢]|[月號日天底]以?前|[之以]前要|必須|[要得]先|都[要得]|否則|[合租契]約|簽|授權|賠|押金"
    "|條件|過世|去世|忌日|不在了|離婚|分手|最後一次|只有[這那]|捨不得|留[著給]|危險|小心"
)
# 說的是他自己；「我媽」「我們」「我同事」不算
_MINE = re.compile(
    "我(?!們|家|的?(?:[爸媽公婆姊姐哥弟妹兒女奶爺阿表堂叔舅姑姨伯嬸貓狗]"
    "|老[公婆闆師]|先生|太太|同[事學]|[男朋室]友))"
)
_CLAUSE = re.compile("[，。！？!?；;\n]")
_NUMBER = "一二三四五六七八九十兩幾半百千萬零第"
_UNIT = "隻顆條杯碗盤張把件場趟句篇封棟間本台輛支枝塊片雙份家位群堆包瓶罐盒袋箱盆株棵朵頭匹層樓"
_UNIT += "首部齣集頁行段題堂門科次回遍下種款點分秒天週年月號歲度公元"

LONG = 300  # 他這句超過這麼多字當成貼了長文：不算在問過去，只看他自己寫的頭尾
OWN_LINE = 100  # 長文的第一行、最後一行不超過這麼多字就當成他寫的；沒換行的看頭尾各這麼多字
POOL = 100  # 用 bm25 取這麼多塊再細看；有他的限制的另外再取這麼多：天天聊的東西，限制擠不進前面
MARK = "/"  # 有他的限制的那則，每個詞在索引裡多放一份，前面加這個記號
FEW = 200  # 不到這麼多塊當成這麼多算少見度：不然剛開始用時，要緊的事也過不了線
LONGER = 0.6  # 對到的段每長一字加六成（最多算到四字）；英數詞也加這一份
# 加分：照對到的最少見那一段加幾成。不加固定分數，常見的詞才不會光靠「怕」「不能」就過線
MATTERS = 0.7  # 他說的，而且那一則裡有要緊的說法
LIMIT = 0.5  # 對到的詞和限制的說法在同一小句（「蝦子」和「過敏」）
MINE = 0.3  # 旁邊還有「我」：別人同樣的限制才不會排在他自己的前面
SAID_MORE = 2.0  # 他這句的實詞越多越容易碰巧：扣 2 × ln（幾段實詞）
TEXT_MORE = 3.5  # 那一則越長越容易碰巧：扣 3.5 × ln（字數 ÷ 50）
BRIEF = 30  # 短於這麼多字的當成這麼長
GROWS = 2.4  # 以前的話越多越容易碰巧：扣 2.4 × ln（塊數 ÷ MANY）
ASK_GROWS = 0.5  # 在問過去時少扣一點：他就是要找，寧可多給
MANY = 400  # 從這麼多塊開始扣
OWN_ECHO = 0.5  # 想起過東西那一輪，靈魂說的話多半是在重講：對到的分打五折
BAR = 4.8  # 過這條線才放；在問過去或接話時是 0
# 保留給限制的那一行：從 0 分開始，扣掉對到那一段的少見度（越常聊的，他的限制越該提醒）
RULE_MORE = 2.0  # 對到的段每長一字（最多算到四字）、旁邊有「我」，各加 2 分
RULE_APART = 1.5  # 詞和說法每隔一小句扣 1.5 分，最多扣兩小句
RULE_ALWAYS = 2.0  # 只說了「向來這樣」的扣 2 分
RULE_LOOSE = 1.0  # 順口也會說的（「差點昏倒」「笑到肚子痛」）扣 1 分：讓過敏、戒了排前面
# 這個詞配過好幾種說法（「朋友」）就多半不是在講它：扣 0.7 × ln（幾種）。不能扣重：天天聊的東西
# 一定會順口配到好幾種，他用十種說法講同一個限制也是
RULE_KINDS = 0.7
RULE_BAR = -5.5  # 過這條線才保留；寧可多想起一點就調到 -6：雜話多時平常話多 0.1～0.2 行
LINES = 3  # 最多幾行
PASSAGES = 4  # 問過去時最多幾段原文
SAME_WORDS = 2  # 對到的詞完全一樣的最多幾行
ECHO = 0.8  # 那一則的詞有八成在他這句裡，就是在重複他自己
LATER_BAR = -1.0  # 後來那則自己最低要有幾分；前一則已經過線了，所以可以很低
MENTION_COUNT = 8  # 提過幾次以上才有「提過幾次」那一行
MENTION_PIECES = 2  # 他這句最多幾段實詞才有那一行
FOLLOW_LENGTH = 12  # 這麼短又沒有實詞的一句（「後來呢」），才算在接前一句的話

_RUN = re.compile(r"[㐀-鿿]+")
_WORD = re.compile(r"[a-z0-9_]{2,}")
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
# 問過去：過去的詞在前、疑問的詞在同一小句或後兩小句裡。「講過年」「聽說過」「週三以前」「以前的人」
# 「考試之前要」不算；「後來」多半在講故事，疑問的詞要在同一小句
_WHAT = r"(?:嗎|什麼|哪|誰|幾|多少|多久|怎麼|？|\?)"
_ASKS_PAST = re.compile(
    "(?:上次|之前|(?<![一二三四五六日天月號底])以前(?!的?人)|當時|那時|當初|那[次天]|最後是|去年"
    "|(?<!聽)[說講提聊問借]過(?!年)|上個月|上禮拜|上週|記得(?=[我那上]|[之以]前))"
    f"(?!要|該|先|可以|能|如果)[^，]*(?:，[^，]*){{0,2}}?{_WHAT}|(?:後來|記得)[^，]*{_WHAT}"
    "|[放收擺塞藏]在?哪|(?<!要)叫什麼|我們?都[^，。]{1,3}哪|只記得|[有沒]印象"
)
# 這些是在問現在：「去年的還能用嗎」「記得幫我帶什麼」「後來想想買哪個」
_ASKS_NOW = re.compile("還[能會可]|[能可要該]不[能可要該]|怎麼辦|記得[要幫帶去買拿叫提]|後來想")
_QUESTION = re.compile("[^。！？!?;；\n]+[。！？!?;；\n]?")  # 一句話，連同句尾的問號
_FOLLOW = re.compile("後來|然後|結果|那件事|之後|接下來|怎麼樣|怎樣|還有呢")


@dataclass(frozen=True, slots=True)
class Piece:
    """以前的一則；太長的切成幾塊，每塊一份."""

    key: tuple[str, str]  # （哪段對話, 哪一則）
    order: int  # 時間，小的在前
    by_him: bool  # 他說的（貼上的長文、不確定誰說的都不算）
    text: str
    recalled: bool = False  # 那一輪系統想起過東西
    who: str = ""  # 誰說的；挑選不看，放之前核對用


@dataclass(frozen=True, slots=True)
class Ask:
    """他這句要怎麼找."""

    query: str
    words: tuple[tuple[int, str], ...]  # （位置, 詞）
    asking: bool  # 在問過去（含接話）：放整段原文，不是一則一行


@dataclass(frozen=True, slots=True)
class Weights:
    """查過每個詞出現在幾塊以後的事；裡面是什麼由規則決定，呼叫端原樣傳回來."""

    live: dict[str, float]  # 以前出現過的詞 → 少見度
    luck: float  # ln（他這句幾段實詞）：越多越容易碰巧
    crowd: float  # 他這句越長、以前的話越多，先扣幾分
    often: str | None  # 常提到的那個詞


@dataclass(frozen=True, slots=True)
class Hit:
    """挑中的一塊."""

    piece: Piece
    score: float
    words: tuple[str, ...]
    at: int  # 限制的說法（太遠或沒有，就是對到的那一段）在第幾個字；放的時候以它為中心
    rule: tuple[float, str, str] | None  # 當成他的限制：（幾分, 對到的段, 說法）


@dataclass(frozen=True, slots=True)
class Found:
    """挑的結果，照要放的先後."""

    hits: tuple[Hit, ...] = ()
    often: str | None = None  # 常提到的那個詞；次數由呼叫端照訊息數
    rule: Hit | None = None  # ``hits`` 裡保留給限制的那一則；沒有過線的就沒有


def _dates(low: str) -> list[tuple[int, str]]:
    """日期當一個詞：4/9、2026-04-09、四月九號都是「4/9」，也都算提到「4月」."""
    out = []
    for m in _DATE.finditer(low):
        month, day = NUMBERS.get(m[1] or m[2] or m[4], 0), NUMBERS.get(m[3] or m[5], 0)
        if 1 <= month <= 12:
            out += [(m.start(), f"{month}月")] + [(m.start(), f"{month}/{day}")] * (1 <= day <= 31)
    return out


def _grams(text: str, *, content: bool = False) -> list[tuple[int, str]]:
    """中文兩字一組、英數詞、日期：[(位置, 詞)]。``content``：先拿掉到處都會說的，只留實詞."""
    low = text.lower()
    kept, out = _CUT.sub(lambda m: " " * len(m[0]), low) if content else low, _dates(low)
    for run in _RUN.finditer(kept):
        start, chars = run.start(), run.group()
        out += [(start + i, chars[i : i + 2]) for i in range(len(chars) - 1)]
    return out + [(m.start(), m.group()) for m in _WORD.finditer(kept)]


def lone(text: str) -> list[str]:
    """單獨一個字的實詞（「那隻貓」的「貓」）；索引裡都是兩字一組，只有問日期時拿來篩那幾天的話."""
    kept = _CUT.sub(lambda m: " " * len(m[0]), text.lower())
    return [one for one in _RUN.findall(kept) if len(one) == 1 and one not in _DULL]


def _join(points: Iterable[tuple[int, str]], low: str) -> list[tuple[int, str, list[str]]]:
    """相連的兩字併成一段（蕎麥＋麥麵＝蕎麥麵）：[(起點, 段, 裡面的兩字)]."""
    out: list[tuple[int, str, list[str]]] = []
    for at, word in sorted(set(points)):
        last = out[-1][1] if out else ""
        if last and min(word[0], last[0]) >= "㐀" and at < out[-1][0] + len(last):  # 都是中文
            out[-1] = (out[-1][0], low[out[-1][0] : at + 2], [*out[-1][2], word])
        else:
            out.append((at, word, [word]))
    return out


def tokens(text: str, by_him: bool) -> str:
    """放進索引的詞，用空白隔開；他說的、有限制的，每個詞多一份有記號的."""
    words = [word for _, word in _grams(text)]
    if by_him and _LIMIT.search(text.lower()):
        words += [MARK + word for word in words]
    return " ".join(words)


def plan(said: str, before: str = "") -> Ask | None:
    """他這句拿哪些詞去找；沒有實詞回 None。``before``：他緊接在前面的那一則."""
    if long := len(said) > LONG:  # 本文多半是別人寫的，字多，什麼都碰巧對得到
        lines = [one for one in said.split("\n") if one.strip()] or [""]
        ends = [one for one in (lines[0], lines[-1]) if len(one) <= OWN_LINE]
        if len(lines) == 1:  # 一口氣打完沒換行：看頭尾，要說到「我」（貼來的公告多半沒有）
            ends = [one for one in (said[:OWN_LINE], said[-OWN_LINE:]) if "我" in one]
        said = "\n".join(ends)
    words = _grams(said, content=True)
    asking = not long and any(
        _ASKS_PAST.search(one) and not _ASKS_NOW.search(one) for one in _QUESTION.findall(said)
    )
    if not words and before and len(said) <= FOLLOW_LENGTH and _FOLLOW.search(said):
        said, words, asking = before, _grams(before, content=True), True
    return Ask(said, tuple(words), asking) if words else None


def weigh(ask: Ask, seen: Mapping[str, int], total: int) -> Weights | None:
    """算每個詞的少見度；一個都沒出現過回 None。``seen``：每個詞在幾塊；``total``：共幾塊."""
    known = {word: seen[word] for _, word in ask.words if seen.get(word)}
    if not known:
        return None
    pieces = len(_join(ask.words, ask.query.lower()))
    times, often = max((count, word) for word, count in known.items())
    return Weights(
        live={word: math.log(1 + max(total, FEW) / count) for word, count in known.items()},
        luck=math.log(pieces),
        crowd=SAID_MORE * math.log(pieces)
        + (ASK_GROWS if ask.asking else GROWS) * math.log(max(total, MANY) / MANY),
        often=often if times >= MENTION_COUNT and pieces <= MENTION_PIECES else None,
    )


def match_queries(weights: Weights) -> list[tuple[str, int]]:
    """取候選的兩次查詢：（FTS5 查詢字串, 照 bm25 取幾塊）；第二次只找有他的限制的."""
    return [(" OR ".join(f'"{mark}{word}"' for word in weights.live), POOL) for mark in ("", MARK)]


def _limit(low: str, found: Mapping[str, tuple[float, int, list[int]]]) -> tuple | None:
    """這一則裡最像在說這些詞的限制：（幾分, 對到的段, 說法, 看哪裡, 在同一小句, 有「我」）."""
    spots, best = [(*m.span(), m["always"]) for m in _LIMIT.finditer(low)], None
    mine = bool(spots and _MINE.search(low))
    for segment, (rare, longer, places) in found.items() if spots else ():
        for at in places:
            if best and best[0] >= RULE_MORE * (longer + mine) - rare:
                break  # 不會更好了
            near, end = bisect_left(spots, (at,)), at + len(segment)
            for start, stop, always in spots[max(0, near - 2) : near + 2]:  # 看前後各兩個就夠
                first, last = min(at, start), max(end, stop)
                apart = len(_CLAUSE.findall(low, min(end, stop), max(at, start)))
                me = bool(_MINE.search(low, max(0, first - 6), last))
                less = rare + RULE_APART * min(apart, 2) + RULE_ALWAYS * bool(always)
                less += RULE_LOOSE * bool(_LOOSE.match(low, start))
                score = RULE_MORE * (longer + me) - less
                if best is None or score > best[0]:
                    saying, middle = "" if always else low[start:stop], start if apart < 2 else at
                    best = (score, segment, saying, middle, not apart and not always, me)
    return best


def _hit(piece: Piece, ask: Ask, weights: Weights) -> Hit | None:
    """這一塊對到哪些段、總共幾分；沒對到回 None."""
    low, live = piece.text.lower(), weights.live
    found: dict[str, tuple[float, int, list[int]]] = {}  # 段 → （少見度, 比兩個字長多少, 在哪）
    for at, segment, inside in _join([one for one in _grams(low) if one[1] in live], low):
        longer = min(len(segment), 4) - 2 if segment >= "㐀" else bool(_WORD.fullmatch(segment))
        rare = min(live[word] for word in inside)  # 照最不稀奇的那兩字算
        found.setdefault(segment, (rare, longer, []))[2].append(at)
    found = {s: one for s, one in found.items() if not any(s != o and s in o for o in found)}
    if not found:
        return None
    worth = {s: rare * (1 + LONGER * longer) for s, (rare, longer, _) in found.items()}
    top = max(worth, key=worth.get)
    score = sum(worth.values()) * (OWN_ECHO if piece.recalled and not piece.by_him else 1)
    score -= weights.crowd
    rule = _limit(low, found) if piece.by_him else None
    if not ask.asking:
        matters = bool(piece.by_him and _MATTERS.search(low))
        beside, me = rule[4:] if rule else (False, False)
        score += worth[top] * (MATTERS * matters + LIMIT * beside + MINE * (beside and me))
        score -= TEXT_MORE * math.log(max(len(low), BRIEF) / 50)
    at = rule[3] if rule else found[top][2][0]
    return Hit(piece, score, tuple(worth), at, rule and rule[:3])


def _rules(every: Iterable[Hit], luck: float) -> list[Hit]:
    """過線的限制，好的在前，一樣好的最近那次在前."""
    ruled = [hit for hit in every if hit.rule]
    kinds = Counter(segment for segment, _ in {hit.rule[1:] for hit in ruled})

    def value(hit: Hit) -> tuple[float, int]:
        less = RULE_KINDS * math.log(kinds[hit.rule[1]]) + luck
        return round(hit.rule[0] - less, 1), hit.piece.order

    return sorted((hit for hit in ruled if value(hit)[0] >= RULE_BAR), key=value, reverse=True)


def choose(
    ask: Ask, weights: Weights, pool: Iterable[Piece], shown: Callable[[str], bool]
) -> Found:
    """從候選裡挑要放的。``shown``：這段文字是不是已經在這次要送的內容裡（只問排在前面的）."""
    # 一字不差的只留最近那次
    pieces = {(one.by_him, one.text): one for one in sorted(pool, key=lambda one: one.order)}
    every = [hit for one in pieces.values() if (hit := _hit(one, ask, weights)) is not None]
    hits = [hit for hit in every if hit.score >= (0 if ask.asking else BAR)]
    hits.sort(key=lambda hit: (-round(hit.score, 1), not hit.piece.by_him, hit.piece.order))
    if rules := _rules(every, weights.luck):
        # 最好的一定有一行（問過去時是一段：「上次那家蝦子叫什麼，我想去」）；其他的等一般的放完才放
        hits = [rules[0], *hits, *rules[1:]]
    said, most = {word for _, word in _grams(ask.query)}, PASSAGES if ask.asking else LINES
    got: list[Hit] = []

    def fits(hit: Hit) -> bool:
        if len(got) >= most or hit.piece.key in {one.piece.key for one in got}:
            return False
        have = {word for _, word in _grams(hit.piece.text)}
        if len(have & said) >= ECHO * len(have) and (
            not ask.asking or _ASKS_PAST.search(hit.piece.text)
        ):  # 重複他這句；在問過去時就是要找它，只有以前也這樣問過的才不放
            return False
        return not shown(hit.piece.text)

    for hit in hits:
        alike = sum({*one.words} == {*hit.words} for one in got)
        again = hit.rule and hit.rule[1:] in {one.rule[1:] for one in got if one.rule}
        if (ask.asking or (alike < SAME_WORDS and not again)) and fits(hit):
            got.append(hit)
    for hit in [one for one in got if one.rule]:
        # 還有空位，才補他最近一次又說到同一個東西的那則：改口了，兩則都要看得到
        newer = [one for one in every if one.score >= LATER_BAR and {*one.words} >= {*hit.words}]
        later = max([hit, *newer], key=lambda one: (one.piece.by_him, one.piece.order))
        if fits(later):
            got.insert(got.index(hit) + 1, later)
    return Found(tuple(got), weights.often, next((one for one in rules if one in got), None))
