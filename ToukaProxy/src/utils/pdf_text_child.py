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
CPU_SECONDS = 30


def extract(data: bytes, first: int, last: int, max_chars: int) -> dict[str, Any]:
    """從 ``first`` 頁起抽到 ``last`` 頁或字數滿；至少抽一頁（太長就切斷）."""
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        return {"error": "encrypted"}
    total, used, texts = len(reader.pages), 0, []
    for number in range(first, min(last, total) + 1):
        text = reader.pages[number - 1].extract_text().encode("utf-8", "replace").decode()
        if texts and used + len(text) > max_chars:
            break
        texts.append(text[:max_chars])
        used += len(text)
    return {"total": total, "texts": texts}


def main() -> None:
    """限制自己的資源、讀 stdin、寫一個 JSON."""
    if resource is not None:
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
        resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
    first, last, max_chars = (int(value) for value in sys.argv[1:4])
    try:
        answer = extract(sys.stdin.buffer.read(), first, last, max_chars)
    except Exception:  # 壞檔的錯誤種類很多；對使用者都是同一件事
        answer = {"error": "unreadable"}
    sys.stdout.write(json.dumps(answer))


if __name__ == "__main__":
    main()
