"""抓一個公開網頁，變成給模型看的文字（ADR-0363 PR 5）.

- 先查 DNS，每個位址都要是公網，再連到那一個查過的位址；轉址自己跟，每一跳都重查一次。
- 不帶 cookie、不讀環境的代理設定、不透露是誰在抓。
- HTML 在另一個行程裡轉成文字（和 PDF 同一支）：外面來的檔可能存心讓解析跑不完。
"""

from __future__ import annotations

import asyncio
import re
import socket
import zlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import urljoin

import httpx

from src.services.document_text import pdf_pages, read_html, sendable
from src.utils.public_url import is_public, parse_public_url

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from src.utils.public_url import PublicUrl

FETCH_SECONDS: Final = 30
MAX_BYTES: Final = 5 * 1024 * 1024
MAX_REDIRECTS: Final = 5
MAX_PAGE_TEXT: Final = 500_000  # 字；記在記憶體給下一段用
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; web reader)",
    "Accept": "text/html,application/xhtml+xml,application/pdf,text/*;q=0.9,*/*;q=0.5",
    "Accept-Encoding": "gzip",
}
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_CHARSET = re.compile(r"""charset=["']?([\w.:-]+)""", re.IGNORECASE)
_KIND = re.compile(r"[a-z0-9.+/-]{0,80}")
_HTML = frozenset({"text/html", "application/xhtml+xml"})
_TEXT = frozenset({"application/json", "application/xml", "application/javascript"})
# 網頁自己報的編碼只認這些：Python 還認得 punycode、utf-7 這類，解起來要幾十分鐘或解出半個字
_CHARSETS = frozenset(
    ["utf-8", "utf8", "utf-16", "utf-16le", "utf-16be", "us-ascii", "ascii"]
    + ["big5", "big5-hkscs", "gb2312", "gbk", "gb18030", "shift_jis", "euc-jp", "iso-2022-jp"]
    + ["euc-kr", "koi8-r", "koi8-u"]
    + [f"iso-8859-{n}" for n in (*range(1, 12), 13, 14, 15, 16)]
    + [f"windows-{n}" for n in range(1250, 1259)]
)


@dataclass(frozen=True)
class WebPage:
    """抓回來的一頁；``links`` 是頁面裡的連結（絕對網址）."""

    url: str
    title: str
    text: str
    links: tuple[str, ...] = ()


_WHY = {
    "not_found": "{host} could not be found.",
    "not_public": "{host} is not on the public internet.",
    "packed": "The page could not be unpacked.",
    "too_large": "The page is larger than {size} MB.",
    "status": "The site answered with HTTP {code}.",
    "redirect": "The page redirects to an address that cannot be read.",
    "redirects": "The page redirects more than {most} times.",
    "slow": "The page took longer than {seconds} seconds.",
    "failed": "The page could not be read ({kind}).",
    "file_type": "The address is a file of type '{kind}', which cannot be read.",
    "pdf": "{problem}",
    "unreadable": "The page could not be turned into text.",
}


class FetchRefusedError(Exception):
    """不抓或抓不到；說法只有上面那幾句，不含位址與例外原文."""

    def __init__(self, why: str, **details: object) -> None:
        super().__init__(_WHY[why].format(**details))


async def _lookup(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    found = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    return [str(entry[4][0]) for entry in found]


async def _public_address(url: PublicUrl) -> str:
    """查 DNS；有任何一個位址不是公網就不連."""
    try:
        addresses = await _lookup(url.host.strip("[]"), url.port)
    except (OSError, UnicodeError):
        raise FetchRefusedError("not_found", host=url.host) from None
    if not addresses or not all(is_public(address) for address in addresses):
        raise FetchRefusedError("not_public", host=url.host)
    return min(addresses, key=lambda address: ":" in address)  # 容器常常沒有 IPv6


async def _body(response: httpx.Response) -> AsyncIterator[bytes]:
    """解壓縮由這裡做：一小段可能解出好幾 GB，要邊解邊數."""
    encoding = response.headers.get("content-encoding", "").strip().lower()
    if encoding in ("", "identity"):
        async for chunk in response.aiter_raw():
            yield chunk
        return
    if encoding not in ("gzip", "x-gzip", "deflate"):
        raise FetchRefusedError("packed")
    unpack = zlib.decompressobj(wbits=47 if "gzip" in encoding else 15)
    async for chunk in response.aiter_raw():
        pending = chunk
        while pending and not unpack.eof:  # 結束之後還有的不看，也不留在記憶體
            yield unpack.decompress(pending, MAX_BYTES)
            pending = unpack.unconsumed_tail


async def _download(response: httpx.Response) -> bytes:
    data = bytearray()
    try:
        async for chunk in _body(response):
            data += chunk
            if len(data) > MAX_BYTES:
                raise FetchRefusedError("too_large", size=MAX_BYTES // 1024 // 1024)
    except zlib.error:
        raise FetchRefusedError("packed") from None
    return bytes(data)


async def _get(client: httpx.AsyncClient, url: PublicUrl) -> tuple[httpx.Response, bytes]:
    """連到查過的那個位址；憑證照原本的網域驗."""
    client.cookies.clear()  # 轉址前後是不同網站，網址裡的主機卻是同一個位址
    address = await _public_address(url)
    host = f"[{address}]" if ":" in address else address
    request = client.build_request(
        "GET",
        f"{url.scheme}://{host}{url.target}",
        headers={**_HEADERS, "Host": url.host},
        extensions={"sni_hostname": url.host.strip("[]")},
    )
    response = await client.send(request, stream=True)
    try:
        if response.status_code in _REDIRECTS:
            return response, b""
        if response.status_code != httpx.codes.OK:
            raise FetchRefusedError("status", code=response.status_code)
        return response, await _download(response)
    finally:
        await response.aclose()


def _next(url: PublicUrl, location: str) -> PublicUrl | None:
    try:
        return parse_public_url(urljoin(url.text, location))
    except ValueError:  # 像 ``http://[bad``
        return None


async def _follow(url: PublicUrl) -> tuple[PublicUrl, httpx.Response, bytes]:
    async with httpx.AsyncClient(
        follow_redirects=False,
        trust_env=False,
        timeout=FETCH_SECONDS,  # 每一步的上限；整次的由 fetch_page 管
        # 網址用的是位址：連線不留著，才不會拿驗過別的網域的那一條來用
        limits=httpx.Limits(max_keepalive_connections=0),
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            response, data = await _get(client, url)
            if response.status_code not in _REDIRECTS:
                return url, response, data
            following = _next(url, response.headers.get("location", ""))
            if following is None:
                raise FetchRefusedError("redirect")
            url = following
    raise FetchRefusedError("redirects", most=MAX_REDIRECTS)


async def fetch_page(url: PublicUrl, pages: object = None) -> WebPage:
    """抓一頁；不抓或抓不到丟 ``FetchRefusedError``."""
    try:
        async with asyncio.timeout(FETCH_SECONDS):
            final, response, data = await _follow(url)
    except TimeoutError:
        raise FetchRefusedError("slow", seconds=FETCH_SECONDS) from None
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise FetchRefusedError("failed", kind=type(exc).__name__) from None
    kind = response.headers.get("content-type", "").partition(";")[0].strip().lower()
    kind = kind if _KIND.fullmatch(kind) else "unknown"
    charset = _charset(response)
    if kind == "application/pdf" or data.startswith(b"%PDF-"):
        return WebPage(final.text, "", await _pdf(final.text, data, pages))
    if kind in _HTML or (not kind and data.lstrip()[:1] == b"<"):
        return _readable(final, await read_html(data, final.text, charset, MAX_PAGE_TEXT + 1))
    plain = not kind and b"\0" not in data  # 沒說是什麼，看起來是文字
    if plain or kind.startswith("text/") or kind in _TEXT or kind.endswith(("+json", "+xml")):
        text = data[: MAX_PAGE_TEXT * 4].decode(charset or "utf-8", "replace")
        return WebPage(final.text, "", _trimmed(text))
    raise FetchRefusedError("file_type", kind=kind or "unknown")


def _charset(response: httpx.Response) -> str:
    """自己從標頭讀：httpx 會照對方寫的編碼先解一次，寫壞的還會丟例外."""
    found = _CHARSET.search(response.headers.get("content-type", ""))
    name = found[1].lower() if found else ""
    return name if name in _CHARSETS else ""


async def _pdf(url: str, data: bytes, pages: object) -> str:
    text = await pdf_pages(url, data, pages, from_web=True)
    if text.startswith("Error:"):  # 讀不了要算失敗，不能當成網頁的內容
        raise FetchRefusedError("pdf", problem=text.removeprefix("Error:").strip())
    return text


def _trimmed(text: str) -> str:
    """拿掉控制字元；太長的只留前面，並說明."""
    if len(text) <= MAX_PAGE_TEXT:
        return sendable(text)
    return sendable(text[:MAX_PAGE_TEXT]) + "\n(The page is longer: the rest is not kept.)"


def _readable(final: PublicUrl, answer: dict[str, Any]) -> WebPage:
    if "error" in answer:
        raise FetchRefusedError("unreadable")
    return WebPage(
        final.text, sendable(answer["title"]), _trimmed(answer["text"]), tuple(answer["links"])
    )
