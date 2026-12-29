"""完整紀錄的一筆內容（ADR-0382）：遮金鑰、截到上限、壓縮；純函式，在執行緒裡跑（禁令 18）.

- 這一份會一直留著、進備份，用的規則和子代理留 7 天的那份（``step_redaction``）一樣。只有私鑰
  遮得比較少：有結尾的只換掉那一段，後面的內容留著（認不出來的情形寫在 ADR-0382「限制」）。
- 遮不完的那一欄換成固定說明（沒掃過的不存），同一筆的其他欄照存。
- 先遮再截：先截的話，跨過截斷處的金鑰只剩半段、認不出來。
"""

from __future__ import annotations

import json
import zlib
from typing import TYPE_CHECKING, Any, Final

from src.adapters.content_normalize import normalize_message_content
from src.utils.command_output_buffer import CommandOutput
from src.utils.secrets import (
    SecretScanIncompleteError,
    cover_closed_private_keys,
    mask_record_secret_keys,
)
from src.utils.step_redaction import SCAN_FAILED_NOTE, mask_strings, mask_text
from src.utils.user_intent import ATTACHMENT_MARKERS

if TYPE_CHECKING:
    from collections.abc import Mapping

ZLIB_LEVEL: Final = 6
MAX_RECORD_BYTES: Final = 64_000_000  # 讀的時候最多解開這麼多：備份還原進來的不是我們寫的
MAX_LABEL_CHARS: Final = 200  # 工具名與編號
_FILE_OPEN, _UPLOAD_OPEN = (f"\n\n{mark}" for mark in ATTACHMENT_MARKERS)
_FILE_END: Final = "\n[End of file: "


def _mask(text: str) -> str:
    masked = mask_text(cover_closed_private_keys(text))
    if masked == SCAN_FAILED_NOTE:
        raise SecretScanIncompleteError
    return masked


def unpack(body: bytes, size: int) -> dict[str, Any] | None:
    """一筆內容；壞的、解開後比上限大的回 None（決定 16）."""
    if not 0 <= size <= MAX_RECORD_BYTES:
        return None
    opened = zlib.decompressobj()
    try:
        raw = opened.decompress(body, size + 1)  # 寫小的大小也騙不過：還有剩就是壞的
        fields = json.loads(raw) if opened.eof else None
    except (zlib.error, ValueError, RecursionError):
        return None
    return fields if isinstance(fields, dict) else None


def label(text: str | None) -> str | None:
    """工具名與編號也是模型寫的：一樣先遮，再截到固定長度."""
    return mask_text(text)[:MAX_LABEL_CHARS] if text else text


def _capped(value: Any) -> Any:
    """超過一筆的上限（5 MB）時留頭尾並註明；不是字串的先寫成 JSON 文字."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    kept = CommandOutput(text)
    return kept.text() if kept.body()[1] else value


def pack(fields: Mapping[str, Any]) -> tuple[bytes, int, bool]:
    """一筆內容 → （壓縮過的 JSON, 壓縮前的位元組數, 每一欄都在嗎）."""
    safe: dict[str, Any] = {}
    whole = True
    for key, item in fields.items():
        try:
            safe[key] = _capped(mask_strings(mask_record_secret_keys(item), _mask))
        except Exception:  # 像金鑰的字太多、巢狀太深：只少這一欄
            safe[key], whole = SCAN_FAILED_NOTE, False
    raw = json.dumps(safe, ensure_ascii=False).encode()
    return zlib.compress(raw, ZLIB_LEVEL), len(raw), whole


def sent_files(sent: Any, node: Mapping[str, Any]) -> str:
    """送出時接在他的話後面的 ``@檔案``（寫法見前端 ``lib/mentions.ts``）；沒有就是空字串.

    ``node`` 是存下的那一則：``content`` 只有他打的字（對不上開頭時從第一個標記算起，寧可多存）；
    上傳的檔接在最後，已經存在 ``attachment``，不重複存。
    """
    content = normalize_message_content(sent) or ""
    if isinstance(content, list):  # 附了圖片
        content = "".join(str(part.get("text") or "") for part in content)
    rest = content.removeprefix(str(node.get("content") or ""))
    _typed, opened, files = rest.partition(_FILE_OPEN)
    files = opened + files
    attachment = node.get("attachment") or {}
    if (text := attachment.get("text")) and opened:
        head = files.rpartition(_FILE_END)[0]
        if head.endswith(text):  # 上傳的內容裡也可能有標記，先拿掉它
            files = head.removesuffix(text)
        return files.rpartition(_FILE_OPEN)[0]
    if attachment.get("relpath") and _UPLOAD_OPEN in files:
        return files.rpartition(_UPLOAD_OPEN)[0]
    return files
