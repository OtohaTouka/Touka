"""小幫手自己的驗證碼 App（ADR-0353 PR 3c-1）：RFC 6238，SHA-1、6 位、30 秒。

純函式：不讀時鐘、不存檔。和 Touka 的規則一樣（ADR-0352），但常數各自定義：小幫手是
獨立的 Windows 程式，匯入不到 Touka。能力邊界不准 ``struct``、``binascii``，改用
``int.from_bytes`` 與 ``base64``。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from typing import Final

TOTP_DIGITS: Final = 6
TOTP_PERIOD_SECONDS: Final = 30
# 前後各容許一步：手機和電腦的時間差一點也對得上
TOTP_WINDOW_STEPS: Final = 1
TOTP_SECRET_BYTES: Final = 20
_STEP_BYTES: Final = 8
_DYNAMIC_OFFSET_MASK: Final = 0x0F
_TRUNCATED_BYTES: Final = 4
_SIGN_MASK: Final = 0x7FFFFFFF
_GROUP: Final = 4
# 只收 ASCII 數字：str.isdecimal 會收全形與其他文字的數字
_CODE: Final = re.compile(r"[0-9]{6}")


def time_step(now: float) -> int:
    """``now``（epoch 秒）落在第幾個 30 秒。"""
    return int(now // TOTP_PERIOD_SECONDS)


def code_at(secret: bytes, step: int) -> str:
    """第 ``step`` 個時間步的 6 位碼（RFC 4226 的動態截斷）。"""
    digest = hmac.new(secret, step.to_bytes(_STEP_BYTES, "big"), hashlib.sha1).digest()
    offset = digest[-1] & _DYNAMIC_OFFSET_MASK
    value = int.from_bytes(digest[offset : offset + _TRUNCATED_BYTES], "big") & _SIGN_MASK
    return f"{value % 10**TOTP_DIGITS:0{TOTP_DIGITS}d}"


def is_code(text: object) -> bool:
    """剛好 6 個 ASCII 數字。"""
    return isinstance(text, str) and _CODE.fullmatch(text) is not None


def matching_step(secret: bytes, code: object, now: float) -> int | None:
    """``code`` 對上的時間步；對不上是 None。

    前後各一步都比完、不提早跳出，比對用 ``hmac.compare_digest``。同時對上好幾步時取最大的，
    呼叫端拿它和上次用過的時間步比，同一組碼才用不了兩次。
    """
    if not is_code(code):
        return None
    current = time_step(now)
    found = None
    for step in range(current - TOTP_WINDOW_STEPS, current + TOTP_WINDOW_STEPS + 1):
        if step >= 0 and hmac.compare_digest(code_at(secret, step), str(code)):
            found = step
    return found


def secret_text(secret: bytes) -> str:
    """給人手動輸入到手機 App 的 base32，4 個一組。"""
    text = base64.b32encode(secret).decode("ascii").rstrip("=")
    return " ".join(text[i : i + _GROUP] for i in range(0, len(text), _GROUP))
