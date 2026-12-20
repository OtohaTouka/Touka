"""把 PDF 的文字抽出來（ADR-0363 PR 3b）；由 ``services/document_text.py`` 開成獨立行程跑.

PDF 是外面來的檔，壞掉的或存心做的可能一直占著 CPU 和記憶體，所以不在服務的行程裡解析。本檔只用
標準庫和 pypdf、不匯入專案、不碰檔案：內容從 stdin 進來，結果一個 JSON 從 stdout 出去。

參數：第一頁、最後一頁（從 1 起）、最多幾個字。
"""

from __future__ import annotations

import io
import json
import sys
from typing import Any

from pypdf import PdfReader

try:
    import resource
except ImportError:  # Windows 沒有；只靠呼叫端的逾時
    resource = None

MEMORY_BYTES = 1024 * 1024 * 1024
CPU_SECONDS = 40  # 比呼叫端的逾時長：太慢的由呼叫端說太慢，不會變成「檔案壞了」


def _page_text(reader: PdfReader, number: int) -> str | None:
    """一頁的字；這一頁壞了回 None，其他頁照樣讀."""
    try:
        return reader.pages[number - 1].extract_text()
    except Exception:  # 壞檔的錯誤種類很多
        return None


def extract(data: bytes, first: int, last: int, max_chars: int) -> dict[str, Any]:
    """從 ``first`` 頁起抽到 ``last`` 頁或字數滿；至少抽一頁。每頁是（開頭那一段, 全長）."""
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


def main() -> None:
    """限制自己的資源、讀 stdin、寫一個 JSON."""
    if resource is not None:
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
        resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
    first, last, max_chars = (int(value) for value in sys.argv[1:4])
    try:
        answer = extract(sys.stdin.buffer.read(), first, last, max_chars)
    except Exception:  # 整個檔打不開；對使用者都是同一件事
        answer = {"error": "unreadable"}
    sys.stdout.write(json.dumps(answer))


if __name__ == "__main__":
    main()
