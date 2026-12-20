"""PDF、notebook 與網頁變成給模型看的文字（ADR-0363 PR 3b、PR 5）.

一次最多 ``MAX_PAGE_CHARS`` 字，寫明下一段怎麼看：超過 ``tool_result_cap`` 的上限會被砍掉中間，
再怎麼接著看也拿不回來。
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.services.evolution_security import EvolutionPathGuard
from src.services.execution_broker import spawn_exec

if TYPE_CHECKING:
    from src.services.tool_images import ToolImages

_MB = 1024 * 1024
MAX_PDF_BYTES = 50 * _MB
MAX_NOTEBOOK_BYTES = 10 * _MB  # 在服務的行程裡解析：太大會卡住其他請求，也會放大成好幾倍的記憶體
MAX_PAGE_CHARS = 36_000  # 加上說明仍在 tool_result_cap.MAX_TOOL_RESULT_CHARS（4 萬）以內
MAX_PDF_PAGES = 20
MAX_OUTPUT_CHARS = 8_000  # notebook 一個輸出
PDF_SECONDS = 30
_SLOTS = asyncio.Semaphore(2)  # 同時幾個行程；每個最多用 1 GB 記憶體，其他的排隊
_WEB_SLOTS = asyncio.Semaphore(2)  # 網路上抓回來的另外排：拖滿 30 秒也不會讓本機的 PDF 等
_PDF_SNIFF_BYTES = 1024  # 規格容許開頭有別的東西；副檔名不是 .pdf 的不算（程式和筆記會提到它）
_CHILD = Path(__file__).resolve().parents[1] / "utils" / "document_child.py"
_RANGE = re.compile(r"\s*(\d{1,6})\s*(?:-\s*(\d{1,6})\s*)?")
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
BAD_RANGE = "Error: 'pages' must be one number or a range such as 5-12, counted from 1."


def parse_pages(pages: object) -> tuple[int, int | None] | None:
    """``3`` 或 ``5-12`` → （第一, 最後）；沒給是（1, None），看不懂回 None."""
    if pages is None or pages == "":
        return 1, None
    found = _RANGE.fullmatch(str(pages))
    if found is None:
        return None
    first = int(found[1])
    last = int(found[2]) if found[2] else first
    return (first, last) if 1 <= first <= last else None


def sendable(text: str) -> str:
    """拿掉控制字元與半個代理字元：檔案裡的字，不一定存得起來、送得出去."""
    return _CONTROL.sub("", _ANSI.sub("", text)).encode("utf-8", "replace").decode()


def _clip(text: str, length: int, unit: str, hint: str = "") -> str:
    """太長的一頁或一格只給開頭，而且要說."""
    if length <= MAX_PAGE_CHARS:
        return text
    note = f"Only the first {MAX_PAGE_CHARS} of {length} characters of this {unit} are shown."
    return f"{text[:MAX_PAGE_CHARS]}\n({note}{hint})"


def _more(next_one: int, total: int, unit: str) -> str:
    if next_one > total:
        return ""
    return f'\n({total - next_one + 1} more {unit}. Read again with pages="{next_one}-{total}".)'


async def read_html(raw: bytes, url: str, charset: str | None, max_chars: int) -> dict[str, Any]:
    """網頁的標題、文字與連結（ADR-0363 PR 5）；讀不了時有 ``error``."""
    async with _WEB_SLOTS:
        return await _extract(raw, "html", url, charset or "", max_chars)


async def _extract(raw: bytes, *args: object) -> dict[str, Any]:
    """開一個行程抽字；逾時或這次讀取被取消都殺掉它."""
    proc = await spawn_exec(
        sys.executable, "-I", str(_CHILD), *map(str, args),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, env=EvolutionPathGuard.get_clean_env(),
    )  # fmt: skip
    try:
        async with asyncio.timeout(PDF_SECONDS):
            answer, _ = await proc.communicate(raw)
        return json.loads(answer)
    except TimeoutError:
        return {"error": "slow"}
    except ValueError:  # 記憶體或 CPU 到上限被系統殺掉，沒有寫出結果
        return {"error": "unreadable"}
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


_PDF_ERRORS = {
    "encrypted": "is encrypted, so its text cannot be read.",
    "slow": f"took longer than {PDF_SECONDS} seconds to read. Try fewer pages.",
    "unreadable": "could not be read as a PDF. It may be damaged or too complex.",
}


def _page(text: str | None, length: int) -> str:
    if text is None:
        return "(this page could not be read)"
    shown = _clip(sendable(text), length, "page").strip()
    return shown or "(no text: it may be a picture or a scan)"


async def pdf_pages(name: str, raw: bytes, pages: object, *, from_web: bool = False) -> str:
    """PDF 幾頁的文字."""
    if (wanted := parse_pages(pages)) is None:
        return BAD_RANGE
    if len(raw) > MAX_PDF_BYTES:
        return f"Error: '{name}' is larger than {MAX_PDF_BYTES // _MB} MB."
    first = wanted[0]
    last = min(wanted[1] or first + MAX_PDF_PAGES - 1, first + MAX_PDF_PAGES - 1)
    async with _WEB_SLOTS if from_web else _SLOTS:
        answer = await _extract(raw, "pdf", first, last, MAX_PAGE_CHARS)
    if problem := _PDF_ERRORS.get(answer.get("error", "")):
        return f"Error: '{name}' {problem}"
    total, texts = answer["total"], answer["texts"]
    if not texts:
        return f"Error: '{name}' has {total} pages; page {first} does not exist."
    shown = "\n".join(
        f"[Page {number}]\n{_page(*page)}" for number, page in enumerate(texts, first)
    )
    end = first + len(texts) - 1
    head = f"--- Read {name} (pages {first} to {end} of {total}) ---\n"
    return head + shown + _more(end + 1, total, "pages")


def _joined(value: object) -> str:
    """Notebook 的文字可以是一個字串或一行一個的清單."""
    if isinstance(value, list):
        return "".join(line for line in value if isinstance(line, str))
    return value if isinstance(value, str) else ""


def _output(output: object, images: ToolImages | None) -> str:
    """一個輸出：文字、錯誤，或放進收圖盒的圖."""
    if not isinstance(output, dict):
        return ""
    data = output.get("data")
    data = data if isinstance(data, dict) else {}
    parts = [_joined(output.get("text")), _joined(data.get("text/plain"))]
    if output.get("output_type") == "error":
        trace = output.get("traceback")
        shown = "\n".join(map(str, trace)) if isinstance(trace, list) else ""
        parts.append(shown or f"{output.get('ename')}: {output.get('evalue')}")
    for kind in ("image/png", "image/jpeg"):
        if kind in data:
            encoded = "".join(_joined(data[kind]).split())
            parts.append(images.take_encoded(encoded) if images else "[image not shown]")
    text = sendable("\n".join(str(part) for part in parts if part)).strip()
    if data and not text:
        text = f"[output not shown: {', '.join(map(str, data))}]"
    if len(text) > MAX_OUTPUT_CHARS:
        text = text[:MAX_OUTPUT_CHARS] + "\n(the rest of this output is not shown)"
    return text


def _cell(number: int, cell: dict[str, Any], images: ToolImages | None) -> str:
    lines = [f"[Cell {number}, {cell.get('cell_type')}]", _joined(cell.get("source"))]
    outputs = cell.get("outputs")
    for output in outputs if isinstance(outputs, list) else []:
        if shown := _output(output, images):
            lines += ["[Output]", shown]
    return "\n".join(lines)


def notebook_cells(
    name: str, raw: bytes, pages: object, images: ToolImages | None
) -> str | None:
    """Jupyter notebook 的格子；不是看得懂的 notebook 回 None（照一般文字檔讀）."""
    if len(raw) > MAX_NOTEBOOK_BYTES:
        return (
            f"Error: '{name}' is larger than {MAX_NOTEBOOK_BYTES // _MB} MB, too large to show "
            "cell by cell. Use view_range to read some lines of the file itself."
        )
    try:
        cells = json.loads(raw)["cells"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    if not isinstance(cells, list) or not all(isinstance(cell, dict) for cell in cells):
        return None
    if (wanted := parse_pages(pages)) is None:
        return BAD_RANGE
    if not cells:
        return f"--- Read {name} (a notebook without cells) ---\n"
    first, last = wanted[0], min(wanted[1] or len(cells), len(cells))
    if first > len(cells):
        return f"Error: '{name}' has {len(cells)} cells; cell {first} does not exist."
    shown: list[str] = []
    used = 0
    for number in range(first, last + 1):
        pictures = len(images.items) if images else 0
        text = sendable(_cell(number, cells[number - 1], images))
        if shown and used + len(text) > MAX_PAGE_CHARS:
            if images:
                del images.items[pictures:]  # 這一格沒顯示，它的圖也不送
            break
        shown.append(_clip(text, len(text), "cell", " view_range shows the file itself."))
        used += len(text) + 2  # 格子之間的空行
    end = first + len(shown) - 1
    head = f"--- Read {name} (cells {first} to {end} of {len(cells)}) ---\n"
    return head + "\n\n".join(shown) + _more(end + 1, len(cells), "cells")


class ReadSink:
    """``read`` 交給讀檔引擎的收件人：圖交給收圖盒，notebook 當場變文字，PDF 留到讀完再抽字.

    給了行號（``raw``）就照原文讀：要改 notebook 得先看到檔案裡真正的字。
    """

    def __init__(self, images: ToolImages | None, pages: object, *, raw: bool) -> None:
        self._images = images
        self._pages = pages
        self._raw = raw
        self._pdf: tuple[str, bytes] | None = None

    def take(self, name: str, raw: bytes) -> str | None:
        """看得懂就回給模型看的文字；不是這幾種回 None，引擎照一般檔案讀."""
        is_pdf = raw.startswith(b"%PDF-") or (
            name.lower().endswith(".pdf") and b"%PDF-" in raw[:_PDF_SNIFF_BYTES]
        )
        if is_pdf:
            self._pdf = (name, raw)
            return ""
        if name.lower().endswith(".ipynb") and not self._raw:
            return notebook_cells(name, raw, self._pages, self._images)
        return self._images.take(name, raw) if self._images else None

    async def finish(self, shown: object) -> object:
        """引擎讀完之後：是 PDF 就抽字，其他照引擎回的."""
        return await pdf_pages(*self._pdf, self._pages) if self._pdf else shown
