"""開發者通道存下前遮掉像金鑰的內容（ADR-0335；禁令 18、23）.

依序：高信心的金鑰形狀 → 紀錄專用的 ``"鍵": "值"``（同 ``tool_records._field``）→ 帳密、``key=``、
``password:``、網址裡的 ``user:pass@`` → 逐行「金鑰樣名稱＝值」（``.env`` 的寫法）。保留換行，
回報才讀得懂；最後照 code point 截斷。純函式。
"""

from __future__ import annotations

import re
from typing import Final

from src.utils.secret_text import redact_credentials
from src.utils.secrets import (
    MASK,
    is_secret_key,
    mask_record_key_values,
    redact_secrets_from_content,
)

_ENV_LINE: Final = re.compile(
    r"^(?P<lead>[ \t]*(?:export[ \t]+)?)(?P<name>[A-Za-z_][A-Za-z0-9_.-]*)(?P<eq>[ \t]*=[ \t]*)"
    r"(?P<value>\S.*)$",
    re.MULTILINE,
)
_ELLIPSIS: Final = "…"


def _mask_env_line(match: re.Match[str]) -> str:
    if not is_secret_key(match.group("name")):
        return match.group(0)
    return f"{match.group('lead')}{match.group('name')}{match.group('eq')}{MASK}"


def redact_report_text(text: str, limit: int) -> str:
    """遮掉像金鑰的片段後截到 ``limit`` 個字（超過時最後一個字換成「…」）。"""
    redacted = redact_secrets_from_content(text)[0]
    redacted = redact_credentials(mask_record_key_values(redacted))
    redacted = _ENV_LINE.sub(_mask_env_line, redacted)
    if len(redacted) <= limit:
        return redacted
    return redacted[: max(limit - 1, 0)] + _ELLIPSIS
