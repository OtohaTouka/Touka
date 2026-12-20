"""這段對話出現過的網址，和這一輪抓了幾次（ADR-0363 PR 5）：``web_fetch`` 只抓出現過的.

來源只有三種：人打的字、``research`` 搜尋引擎回的網址欄位、已抓網頁裡的連結。模型自己寫的字不算，
所以壞網頁叫它把資料拼進網址送出去，會因為沒出現過而抓不到。只在記憶體，重開就清空。
"""

from __future__ import annotations

import re
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from src.utils.public_url import parse_public_url

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from src.utils.public_url import PublicUrl

WEB_ACCESS_KEY = "web_access"  # ctx 的鍵；子代理沿用派它那一輪的同一份
MAX_URLS = 500  # 一段對話
MAX_CONVERSATIONS = 200
MAX_FETCHES = 20  # 一輪，含子代理
MAX_FETCHES_PER_HOST = 10
_REST = r"[^\s<>\"'`，。；、！？（）「」『』【】《》]"
_URL = re.compile(
    rf"https?://{_REST}+"
    # 人常常只寫 example.com/a；前面接著英數字、@、/ 的是信箱或路徑的一部分，接著中文的不是
    rf"|(?<![a-z0-9_@/.:\\-])(?:[a-z0-9-]{{1,63}}\.){{1,8}}[a-z]{{2,24}}(?![a-z0-9_@-])(?:/{_REST}*)?",
    re.IGNORECASE,
)
_ASCII = re.compile(r"[\x21-\x7e]*")
_TRAILING = ".,;:!?*_~"
_PAIRS = {")": "(", "]": "[", "}": "{"}


def urls_in(text: str) -> list[str]:
    """一段話裡的網址；句尾的標點和多出來的右括號不算進去.

    網址裡本來就可以有中文，中文句子也常常直接接在網址後面：分不出來，兩種都算。
    """
    found: dict[str, None] = {}
    for match in _URL.finditer(text):
        whole = match.group()
        for url in (whole, _ASCII.match(whole).group()):
            bare = _without_trailing(url)
            if not bare.endswith("://"):
                found[bare if "://" in bare else f"https://{bare}"] = None
    return list(found)


def _without_trailing(url: str) -> str:
    while url and (
        url[-1] in _TRAILING
        or (url[-1] in _PAIRS and url.count(url[-1]) > url.count(_PAIRS[url[-1]]))
    ):
        url = url[:-1]
    return url


class KnownUrls:
    """一段對話出現過的網址；滿了忘掉最舊的."""

    def __init__(self) -> None:
        self._urls: OrderedDict[str, None] = OrderedDict()

    def add(self, urls: Iterable[object]) -> None:
        """記下來；寫法不能抓的略過."""
        for url in urls:
            if (parsed := parse_public_url(url)) is None:
                continue
            self._urls[parsed.text] = None
            self._urls.move_to_end(parsed.text)
            if len(self._urls) > MAX_URLS:
                self._urls.popitem(last=False)

    def __contains__(self, url: PublicUrl) -> bool:
        return url.text in self._urls


@dataclass
class WebAccess:
    """這一輪的：網址清單是整段對話共用的，次數每一輪重算."""

    known: KnownUrls
    _fetched: Counter[str] = field(default_factory=Counter)

    def refusal(self, host: str) -> str | None:
        """還能不能再抓；可以就算一次."""
        if self._fetched.total() >= MAX_FETCHES:
            return f"{MAX_FETCHES} pages were already read in this reply."
        if self._fetched[host] >= MAX_FETCHES_PER_HOST:
            return f"{MAX_FETCHES_PER_HOST} pages of {host} were already read in this reply."
        self._fetched[host] += 1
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
