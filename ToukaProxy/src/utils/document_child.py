"""把 PDF 或網頁的文字抽出來（ADR-0363）；由 ``services/document_text.py`` 開成獨立行程跑.

這些是外面來的檔，壞掉的或存心做的可能一直占著 CPU 和記憶體，所以不在服務的行程裡解析。本檔只用
標準庫和解析套件、不匯入專案、不碰檔案：內容從 stdin 進來，結果一個 JSON 從 stdout 出去。

第一個參數是 ``pdf`` 或 ``html``，其他是各自的參數（見 ``extract`` 與 ``html_text``）。
"""

from __future__ import annotations

import io
import json
import re
import sys
from typing import Any
from urllib.parse import urldefrag, urljoin

from bs4 import BeautifulSoup
from markdownify import MarkdownConverter
from pypdf import PdfReader

try:
    import resource
except ImportError:  # Windows 沒有；只靠呼叫端的逾時
    resource = None

MEMORY_BYTES = 1024 * 1024 * 1024
CPU_SECONDS = 40  # 比呼叫端的逾時長：太慢的由呼叫端說太慢，不會變成「檔案壞了」
MAX_LINK_CHARS = 2_000  # 和 ``public_url.MAX_URL_CHARS`` 相同：再長也抓不了
MAX_LINKS = 100  # 不含同一頁的段落、``mailto:`` 這類
MAX_TITLE_CHARS = 300
_NOT_TEXT = ("script", "style", "noscript", "template", "svg", "iframe", "object", "canvas")


def _page_text(reader: PdfReader, number: int) -> str | None:
    """一頁的字；這一頁壞了回 None，其他頁照樣讀."""
    try:
        return reader.pages[number - 1].extract_text()
    except Exception:  # 壞檔的錯誤種類很多
        return None


def extract(data: bytes, first: int, last: int, max_chars: int) -> dict[str, Any]:
    """PDF：從 ``first`` 頁起抽到 ``last`` 頁或字數滿；至少抽一頁。每頁是（開頭那一段, 全長）."""
    reader = PdfReader(io.BytesIO(data))
    # 只限制列印或複製的檔也算加密，但密碼是空的就打得開
    if reader.is_encrypted and not reader.decrypt(""):
        return {"error": "encrypted"}
    total, used, texts = len(reader.pages), 0, []
    for number in range(first, min(last, total) + 1):
        text = _page_text(reader, number)
        length = len(text or "")
        if texts and used + length > max_chars:
            break
        texts.append((text and text[:max_chars], length))
        used += length
    return {"total": total, "texts": texts}


def _absolute(base: str, link: str) -> tuple[str, str]:
    """完整網址，和去掉段落之後的；寫壞的原樣留在文字裡、不算連結."""
    try:
        full = urljoin(base, link)
        return full, urldefrag(full).url
    except ValueError:
        return link, ""


def html_text(data: bytes, base: str, charset: str, max_chars: int) -> dict[str, Any]:
    """網頁：標題、Markdown 文字與連結；``base`` 是它的網址，``charset`` 沒有就自己判斷."""
    soup = BeautifulSoup(data, "html.parser", from_encoding=charset or None)
    title = " ".join(soup.title.get_text(" ").split())[:MAX_TITLE_CHARS] if soup.title else ""
    for tag in soup((*_NOT_TEXT, "title")):
        tag.decompose()
    for image in soup("img"):
        image.replace_with(str(image.get("alt") or ""))
    links: dict[str, None] = {}  # 去重，留順序
    for link in soup("a", href=True):
        link["href"], target = _absolute(base, str(link["href"]))
        usable = len(target) <= MAX_LINK_CHARS and target.startswith(("http://", "https://"))
        if usable and target != base:
            links[target] = None
    try:
        text = MarkdownConverter(heading_style="ATX").convert_soup(soup)
    except RecursionError:  # 一層包一層太深：不留格式，只拿字
        text = soup.get_text("\n")
    text = re.sub(r"\n\s*\n\s*", "\n\n", re.sub(r"(?<![ \t])[ \t]+\n", "\n", text)).strip()
    return {"title": title, "text": text[:max_chars], "links": list(links)[:MAX_LINKS]}


def main() -> None:
    """限制自己的資源、讀 stdin、寫一個 JSON."""
    if resource is not None:
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
        resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
    kind, *args = sys.argv[1:]
    try:
        data = sys.stdin.buffer.read()
        if kind == "pdf":
            answer = extract(data, int(args[0]), int(args[1]), int(args[2]))
        else:
            answer = html_text(data, args[0], args[1], int(args[2]))
    except Exception:  # 整個檔打不開；對使用者都是同一件事
        answer = {"error": "unreadable"}
    sys.stdout.write(json.dumps(answer))


if __name__ == "__main__":
    main()
