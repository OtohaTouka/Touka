"""這段對話出現過的網址，和這一輪抓了幾次（ADR-0363 PR 5）：``web_fetch`` 只抓出現過的.

來源只有三種：人打的字、``research`` 搜尋引擎回的網址欄位、已抓網頁裡的連結。模型自己寫的字不算，
所以壞網頁叫它把資料拼進網址送出去，會因為沒出現過而抓不到。只在記憶體，重開就清空。
"""

from __future__ import annotations

import re
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from src.utils.public_url import parse_public_url, site_of
from src.utils.user_intent import FILE_MENTION, human_words

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping

    from src.utils.public_url import PublicUrl

WEB_ACCESS_KEY = "web_access"  # ctx 的鍵；子代理沿用派它那一輪的同一份
MAX_URLS = 500  # 一段對話；人給的與搜尋找到的一份、網頁裡的連結一份，各算各的
MAX_CONVERSATIONS = 200
MAX_TEXT_SCANNED = 100_000  # 每一輪從最近的話往回看幾個字
MAX_FETCHES = 20  # 一輪，含子代理
MAX_FETCHES_PER_SITE = 10  # 子網域合算
MAX_LINKS_FOLLOWED = 5  # 從網頁的連結來的；挑哪一個連結也能帶出一點資料，所以另外算
_REST = r"[^\s<>\"'`，。；、！？（）「」『』【】《》]"
# 沒寫 https 時只認常見的結尾：程式碼裡的 ``self.known``、``README.md`` 不是網址
_ENDINGS = (
    "com|net|org|edu|gov|info|io|dev|app|ai|co|me|tv|wiki|blog|xyz|be"
    "|tw|jp|hk|cn|sg|kr|uk|de|fr|eu|us|ca|au"
)
_URL = re.compile(
    rf"https?://{_REST}+"
    # 人常常只寫 example.com/a；前面接著英數字、@、/ 的是信箱或路徑的一部分，接著中文的不是
    rf"|(?<![a-z0-9_@/.:\\-])(?:[a-z0-9-]{{1,63}}\.){{1,8}}(?:{_ENDINGS})(?![a-z0-9_@-]|\.[a-z0-9])(?:/{_REST}*)?",
    re.IGNORECASE,
)
_ASCII = re.compile(r"[\x21-\x7e]*")
_JOINED = re.compile(r"\]\(|[,|](?=https?://)", re.IGNORECASE)  # [網址](網址)、用逗號連著的兩個
_TRAILING = ".,;:!?*_~|"
_PAIRS = {")": "(", "]": "[", "}": "{"}


_NAME = re.compile(FILE_MENTION)


def urls_in(text: str) -> list[str]:
    """一段話裡的網址；分不出哪裡結束時，幾種切法都算（都是他寫的字）.

    句尾的標點可能是網址的一部分（``…/Apple_Inc.``）；網址裡可以有中文，中文句子也常常直接接在
    網址後面；網址裡也可以包著另一個網址。
    """
    found: dict[str, None] = {}
    for whole in _outside_file_names(text):
        if len(found) >= MAX_URLS:
            break
        for part in (whole, *_JOINED.split(whole)):
            for url in (part, _ASCII.match(part).group()):
                for one in (_without_trailing(url), url):
                    if one and not one.endswith("://"):
                        found[one if "://" in one else f"https://{one}"] = None
    return list(found)


def _outside_file_names(text: str) -> Iterator[str]:
    """從 ``@檔案`` 裡面才開始的不算；網址中間的 ``?u=@bob`` 是網址的一部分."""
    names = _NAME.finditer(text)
    name = next(names, None)
    for url in _URL.finditer(text):
        while name and name.end() <= url.start():
            name = next(names, None)
        if name is None or url.start() < name.start():
            yield url.group()


def _without_trailing(url: str) -> str:
    """從尾端往前走一次：整串都是括號也不會越算越久."""
    extra = {close: url.count(close) - url.count(opening) for close, opening in _PAIRS.items()}
    end = len(url)
    while end:
        last = url[end - 1]
        if extra.get(last, 0) > 0:
            extra[last] -= 1
        elif last not in _TRAILING:
            break
        end -= 1
    return url[:end]


def typed_urls(messages: Any) -> list[str]:
    """人在對話裡打過的網址，舊的在前；太多時留最近的."""
    found: list[str] = []
    for text in human_words(messages, MAX_TEXT_SCANNED):
        found += reversed(urls_in(text))
        if len(found) >= MAX_URLS:
            break
    return found[:MAX_URLS][::-1]


class KnownUrls:
    """一段對話出現過的網址；滿了忘掉最舊的.

    網頁裡的連結另外一份：讀幾頁就有幾百個，不能把使用者貼的和搜尋找到的擠掉。
    """

    def __init__(self) -> None:
        self._given: OrderedDict[str, None] = OrderedDict()
        self._linked: OrderedDict[str, None] = OrderedDict()

    def add(self, urls: Iterable[object], *, linked: bool = False) -> None:
        """記下來；寫法不能抓的略過."""
        kept = self._linked if linked else self._given
        for url in urls:
            if (parsed := parse_public_url(url)) is None:
                continue
            kept[parsed.text] = None
            kept.move_to_end(parsed.text)
            if len(kept) > MAX_URLS:
                kept.popitem(last=False)

    def __contains__(self, url: PublicUrl) -> bool:
        return self.given(url) or url.text in self._linked

    def given(self, url: PublicUrl) -> bool:
        """人寫的或搜尋找到的；不是只在網頁的連結裡看過."""
        return url.text in self._given


@dataclass
class WebAccess:
    """這一輪的：網址清單是整段對話共用的，次數每一輪重算."""

    known: KnownUrls
    _fetched: Counter[str] = field(default_factory=Counter)
    _followed: int = 0

    def refusal(self, url: PublicUrl) -> str | None:
        """還能不能再抓；可以就算一次."""
        site, linked = site_of(url.host), not self.known.given(url)
        if self._fetched.total() >= MAX_FETCHES:
            return f"{MAX_FETCHES} pages were already read in this reply."
        if self._fetched[site] >= MAX_FETCHES_PER_SITE:
            return f"{MAX_FETCHES_PER_SITE} pages of {site} were already read in this reply."
        if linked and self._followed >= MAX_LINKS_FOLLOWED:
            return (
                f"{MAX_LINKS_FOLLOWED} links found on pages were already followed in this reply. "
                "Addresses from research or from the user can still be read."
            )
        self._fetched[site] += 1
        self._followed += linked
        return None


_CONVERSATIONS: OrderedDict[tuple[str, str], KnownUrls] = OrderedDict()


def web_access_for(conversation: tuple[str, str] | None) -> WebAccess:
    """這段對話（靈魂與對話編號）的清單；沒有對話編號的執行只記得這一次."""
    if conversation is None:
        return WebAccess(KnownUrls())
    known = _CONVERSATIONS.setdefault(conversation, KnownUrls())
    _CONVERSATIONS.move_to_end(conversation)
    if len(_CONVERSATIONS) > MAX_CONVERSATIONS:
        _CONVERSATIONS.popitem(last=False)
    return WebAccess(known)


def web_access_of(ctx: Mapping[str, Any] | None) -> WebAccess | None:
    """Ctx 裡系統放的那一份；模型塞不進來."""
    found = ctx.get(WEB_ACCESS_KEY) if ctx else None
    return found if isinstance(found, WebAccess) else None
